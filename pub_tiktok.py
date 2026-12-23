"""pub_tiktok.py — Automatización Playwright de TikTok Studio, programación, visibilidad y subida API."""

from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path


def _pub():
    """Referencia tardía al módulo publicador para preservar monkeypatch en tests."""
    return sys.modules.get("publicador") or sys.modules.get("__main__")


# ------------------------------------------------------------------ TikTok
def _abrir_contexto_tiktok(p):
    """Abre (y devuelve) un contexto persistente de Chromium para TikTok."""
    _pub().PERFIL_TIKTOK.mkdir(parents=True, exist_ok=True)
    last_err = None
    for channel in ("msedge", "chrome", None):
        try:
            kwargs = {
                "user_data_dir": str(_pub().PERFIL_TIKTOK),
                "headless": False,
                "no_viewport": True,  # viewport=None: usa toda la ventana maximizada
                "args": ["--disable-blink-features=AutomationControlled", "--start-maximized"],
            }
            if channel:
                kwargs["channel"] = channel
            context = p.chromium.launch_persistent_context(**kwargs)
            return context
        except Exception as e:
            last_err = e
    raise RuntimeError(f"No se pudo abrir el navegador para TikTok: {last_err}")


def _esperar_sin_captcha(page, timeout_s: int = 120) -> None:
    """Espera a que desaparezcan los captchas de TikTok (si los hay)."""
    selectores = ("#captcha-verify-image", "div[id*='captcha']", "iframe[src*='captcha']")
    deadline = time.time() + max(1, int(timeout_s))
    while time.time() < deadline:
        detectado = None
        for sel in selectores:
            try:
                if page.locator(sel).count() > 0:
                    detectado = sel
                    break
            except Exception:
                continue
        if detectado is None:
            return
        print(f"   ⚠️ Captcha detectado en TikTok ({detectado}). Resuélvelo en el navegador...")
        try:
            page.wait_for_timeout(2000)
        except Exception:
            time.sleep(2)
    for sel in selectores:
        try:
            if page.locator(sel).count() > 0:
                raise RuntimeError("Captcha no resuelto en TikTok.")
        except RuntimeError:
            raise
        except Exception:
            continue


def _esperar_indicador_subida_tiktok(page, timeout_s: int = 120) -> None:
    """Espera a que la tarjeta del video muestre el indicador 'Cargado' o 'Uploaded'.

    Busca tanto en la página principal como en todos los iframes.
    """
    deadline = time.time() + max(1, int(timeout_s))
    while time.time() < deadline:
        try:
            owners = [page] + list(getattr(page, "frames", []) or [])
            for owner in owners:
                try:
                    if (owner.locator("text=Cargado").count() > 0
                            or owner.locator("text=Uploaded").count() > 0):
                        return
                except Exception:
                    continue
        except Exception:
            pass
        try:
            page.wait_for_timeout(1000)
        except Exception:
            time.sleep(1)
    raise RuntimeError("TikTok Studio no mostró el indicador 'Cargado'/'Uploaded' en la tarjeta del video.")


def _borrar_editor_hasta_vacio(page, editor, max_pasos: int = 50) -> None:
    """Borra el editor de descripción con Backspace hasta dejarlo vacío."""
    for _ in range(max_pasos):
        try:
            texto_actual = editor.inner_text()
        except Exception:
            break
        if not (texto_actual or "").strip():
            return
        try:
            page.keyboard.press("Backspace")
        except Exception:
            break
        try:
            page.wait_for_timeout(50)
        except Exception:
            pass


def _texto_boton_publicacion(btn, selector=None) -> str:
    """Obtiene el texto visible de un botón de publicación/programación."""
    texto = ""
    for attr in ("inner_text", "text_content"):
        try:
            fn = getattr(btn, attr, None)
            if callable(fn):
                valor = fn()
                if valor is not None:
                    texto = str(valor)
                    break
        except Exception:
            continue
    if not texto.strip():
        try:
            valor = btn.get_attribute("aria-label")
            if valor is not None:
                texto = str(valor)
        except Exception:
            pass
    if not texto.strip() and selector:
        low = str(selector).lower()
        if "programar" in low or "schedule" in low:
            texto = "Programar"
        elif "publicar" in low or "post" in low or "publish" in low:
            texto = "Publicar"
    return str(texto or "").strip()


def _es_boton_programar(texto) -> bool:
    low = str(texto or "").lower()
    if any(tok in low for tok in ("publicar", "post", "publish")):
        return False
    return ("programar" in low) or ("schedule" in low)


_TT_ESTADO = {"paso": "", "diag_guardado": False}


def _tt_paso(msg):
    """Registra el paso actual del flujo TikTok (consola + estado para publicaciones.json)."""
    _TT_ESTADO["paso"] = str(msg)
    try:
        print(f"[TikTok] Paso: {msg}")
    except Exception:
        pass


def _guardar_diag_tiktok_schedule(page):
    if page is None or _TT_ESTADO.get("diag_guardado"):
        return
    _TT_ESTADO["diag_guardado"] = True
    try:
        logs_dir = _pub().BASE_DIR / "logs"
        logs_dir.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(logs_dir / "error_tiktok_schedule.png"))
    except Exception:
        pass
    try:
        page.wait_for_timeout(3000)
    except Exception:
        pass


def _esperar_fin_subida_tiktok(page, timeout_s=180):
    """Espera a que desaparezca el indicador de subida en curso (NN%)."""
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        hay = False
        for owner in [page] + list(getattr(page, "frames", []) or []):
            try:
                loc = owner.locator(r"text=/^\s*(\d{1,2})%\s*$/")
                if loc.count() > 0 and loc.first.is_visible():
                    hay = True
                    break
            except Exception:
                continue
        if not hay:
            return True
        try:
            page.wait_for_timeout(1500)
        except Exception:
            time.sleep(1.5)
    raise RuntimeError("La subida del video no llegó al 100% a tiempo.")


def _scroll_a_cuando_publicar(page, owners):
    """Ubica 'Cuándo publicar' / 'When to post' y hace scroll_into_view_if_needed una sola vez."""
    for owner in owners:
        for sel in ('text=/Cuándo publicar/i', 'text=/When to post/i'):
            try:
                loc = owner.locator(sel)
                if loc.count() > 0:
                    loc.first.scroll_into_view_if_needed(timeout=5000)
                    return True
            except Exception:
                continue
    return False


def _activar_radio_programar(page, owners, hacer_scroll=True):
    """Ubica 'Cuándo publicar' una sola vez y hace clic físico sobre 'Programación'/'Schedule'."""
    if hacer_scroll:
        _scroll_a_cuando_publicar(page, owners)
        _esperar_ms(page, 250)
    if _radio_programar_activo(owners):
        return True
    textos = ("Programación", "Programacion", "Schedule")
    for owner in owners:
        for txt in textos:
            try:
                loc = owner.get_by_text(txt, exact=True)
                cnt = loc.count()
                for i in range(cnt - 1, -1, -1):
                    el = loc.nth(i)
                    try:
                        if not el.is_visible():
                            continue
                        box = el.bounding_box()
                    except Exception:
                        continue
                    if not box:
                        continue
                    x = box["x"] + box["width"] / 2
                    y = box["y"] + box["height"] / 2
                    page.mouse.click(x, y)
                    _esperar_ms(page, 700)
                    if _radio_programar_activo(owners):
                        return True
            except Exception:
                continue
    ok_dom = _activar_radio_programar_dom(owners)
    _esperar_ms(page, 700)
    return ok_dom or _radio_programar_activo(owners)


def _activar_radio_programar_dom(owners):
    """Activa el radio 'Programar'/'Schedule' con clic forzado si el input está oculto."""
    candidatos = (
        'input[type="radio"][value="schedule"]',
        'input[type="radio"][value*="schedule" i]',
        'label:has-text("Programación")',
        'label:has-text("Programacion")',
        '[role="radio"]:has-text("Programación")',
        '[role="radio"]:has-text("Programacion")',
        'label:has-text("Programar")',
        'label:has-text("Schedule")',
        '[role="radio"]:has-text("Programar")',
        '[role="radio"]:has-text("Schedule")',
        '[data-e2e*="schedule"]',
        '[role="radiogroup"] [role="radio"] >> nth=1',
        'input[type="radio"] >> nth=1',
    )
    for owner in owners:
        for sel in candidatos:
            try:
                loc = owner.locator(sel)
                if loc.count() == 0:
                    continue
                el = loc.first
                for intento in (
                    lambda: el.click(timeout=3000),
                    lambda: el.click(force=True, timeout=3000),
                    lambda: el.locator("xpath=..").click(force=True, timeout=3000),
                    lambda: el.evaluate("e => e.click()"),
                ):
                    try:
                        intento()
                        return True
                    except Exception:
                        continue
            except Exception:
                continue
    return False


def _esperar_ms(page, ms):
    try:
        page.wait_for_timeout(ms)
    except Exception:
        time.sleep(ms / 1000.0)


_SEL_CAMPOS_FECHA = (
    'input[type="date"]',
    'input[placeholder*="date" i]',
    'input[placeholder*="fecha" i]',
    '[data-e2e*="date" i] input',
)
_SEL_CAMPOS_HORA = (
    'input[aria-label*="hora" i]',
    'input[aria-label*="hour" i]',
    'select[aria-label*="hora" i]',
    'select[aria-label*="hour" i]',
    'input[aria-label*="minuto" i]',
    'input[aria-label*="minute" i]',
    'select[aria-label*="minuto" i]',
    'select[aria-label*="minute" i]',
    '[data-e2e*="time" i] input',
    'input[placeholder*="hora" i]',
    'input[placeholder*="time" i]',
)


_RE_FECHA_TXT = re.compile(
    r"\b\d{1,2}\s+[a-zA-Z\u00e1\u00e9\u00ed\u00f3\u00fa]{3,4}\.?\s+20\d{2}\b|\b20\d{2}-\d{2}-\d{2}\b",
    re.I,
)
_RE_FECHA_HOJA = re.compile(
    r"^\s*(\d{1,2}\s+[a-zA-Z\u00e1\u00e9\u00ed\u00f3\u00fa]{3,4}\.?\s+20\d{2}|20\d{2}-\d{2}-\d{2})\s*$",
    re.I,
)
_RE_HORA_TXT = re.compile(r"^\s*\d{1,2}:\d{2}\s*$")
_RE_ZONA_TXT = re.compile(r"(Hora local|Local time|\bGMT\b|\bGMT[+-]\d+)", re.I)
_SEL_HOJAS_FH = "div, span, button"
_SEL_ANY_FH = "div, span, button, input"
_MESES_ES = ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic")
_MESES_EN = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")


def _y_cuando_publicar(owners):
    """Coordenada Y del encabezado 'Cu\u00e1ndo publicar' / 'When to post' (None si no se ve)."""
    for owner in owners:
        for sel in ('text=/Cu\u00e1ndo publicar/i', 'text=/When to post/i'):
            try:
                loc = owner.locator(sel)
                for i in range(min(loc.count(), 3)):
                    box = loc.nth(i).bounding_box()
                    if box:
                        return box["y"]
            except Exception:
                continue
    return None


def _texto_control(el) -> str:
    """Texto visible del control (input_value si es <input>, si no inner_text)."""
    try:
        v = el.input_value(timeout=1000)
        if v:
            return str(v)
    except Exception:
        pass
    try:
        return str(el.inner_text(timeout=1000) or "")
    except Exception:
        return ""


def _buscar_hoja_fecha_hora(owners, patrones, exigir_bajo_seccion=True):
    """Busca en div, span, button el nodo hoja visible (.last) cuyo texto coincide con ``patrones``."""
    y_min = _y_cuando_publicar(owners) if exigir_bajo_seccion else None
    lista_patrones = patrones if isinstance(patrones, (tuple, list)) else (patrones,)
    for patron in lista_patrones:
        for owner in owners:
            try:
                loc = owner.locator(_SEL_HOJAS_FH).filter(has_text=patron)
                cnt = loc.count()
                if cnt <= 0:
                    continue
                # Empezar desde .last (cnt - 1) para tomar el nodo hoja interno y no el contenedor padre.
                for i in range(cnt - 1, max(-1, cnt - 25), -1):
                    el = loc.nth(i) if i < cnt - 1 else loc.last
                    try:
                        if not el.is_visible():
                            continue
                        if y_min is not None:
                            box = el.bounding_box()
                            if box and box["y"] < y_min - 5:
                                continue
                        return owner, el
                    except Exception:
                        continue
            except Exception:
                continue
    return None, None


def _primer_control_fecha_hora(owners, tipo):
    """Devuelve (owner, control) de fecha ('fecha') u hora ('hora').

    Busca primero <input> (compatibilidad con tests) y, si no hay, el elemento hoja visible
    (div, span, button) cuyo texto coincida con el patr\u00f3n de fecha u hora (.last)."""
    selectores = _SEL_CAMPOS_FECHA if tipo == "fecha" else _SEL_CAMPOS_HORA
    owner, el = _primer_input(owners, selectores)
    if el is not None:
        return owner, el
    if tipo == "fecha":
        return _buscar_hoja_fecha_hora(owners, (_RE_FECHA_HOJA, _RE_FECHA_TXT))
    return _buscar_hoja_fecha_hora(owners, (_RE_HORA_TXT,))


def _campos_fecha_hora_visibles(owners):
    for owner in owners:
        for sel in _SEL_CAMPOS_FECHA + _SEL_CAMPOS_HORA:
            try:
                loc = owner.locator(sel)
                if loc.count() > 0:
                    el = loc.first
                    if not hasattr(el, "is_visible") or el.is_visible():
                        return True
            except Exception:
                continue
    # Detectar Hora local / Local time / GMT en cualquier etiqueta visible (div, span, button, input)
    for owner in owners:
        try:
            loc_z = owner.locator(_SEL_ANY_FH).filter(has_text=_RE_ZONA_TXT)
            if loc_z.count() > 0 and loc_z.last.is_visible():
                return True
        except Exception:
            continue
    # Detectar cajas div/span/button visibles con fecha ('9 dic 2026' / '2026-12-09') u hora ('20:10')
    for tipo in ("fecha", "hora"):
        try:
            if _primer_control_fecha_hora(owners, tipo)[1] is not None:
                return True
        except Exception:
            continue
    return False


def _radio_programar_activo(owners):
    """True si el radio 'Programación' está marcado o ya aparecen fecha/hora."""
    for owner in owners:
        try:
            radios = owner.locator('input[type="radio"]')
            if radios.count() >= 2 and radios.nth(1).is_checked():
                return True
        except Exception:
            pass
        try:
            roles = owner.locator('[role="radio"]')
            if roles.count() >= 2 and str(roles.nth(1).get_attribute("aria-checked") or "").lower() == "true":
                return True
        except Exception:
            pass
    return _campos_fecha_hora_visibles(owners)


def _clic_texto_exacto(scope, texto, usar_last=False):
    """Clic sobre un elemento visible cuyo texto es exactamente ``texto``."""
    try:
        loc = scope.get_by_text(str(texto), exact=True)
        cnt = loc.count()
        if cnt <= 0:
            return False
        if usar_last:
            indices = range(cnt - 1, max(-1, cnt - 15), -1)
        else:
            indices = range(min(cnt, 10))
        for i in indices:
            el = loc.last if (usar_last and i == cnt - 1) else loc.nth(i)
            try:
                if el.is_visible():
                    try:
                        el.scroll_into_view_if_needed(timeout=2000)
                    except Exception:
                        pass
                    el.click(force=True, timeout=3000)
                    return True
            except Exception:
                continue
    except Exception:
        pass
    return False


def _primer_input(owners, selectores):
    for owner in owners:
        for sel in selectores:
            try:
                loc = owner.locator(sel)
                if loc.count() > 0:
                    return owner, loc.first
            except Exception:
                continue
    return None, None


def _fecha_texto_coincide(texto, fecha_norm) -> bool:
    t = str(texto or "")
    if fecha_norm.strftime("%Y-%m-%d") in t:
        return True
    m = re.search(r"\b(\d{1,2})\s+([a-zA-Z\u00e1\u00e9\u00ed\u00f3\u00fa]{3,})\.?\s+(\d{4})\b", t)
    if not m:
        return False
    mes3 = m.group(2)[:3].lower()
    idx = fecha_norm.month - 1
    return (int(m.group(1)) == fecha_norm.day and int(m.group(3)) == fecha_norm.year
            and mes3 in (_MESES_ES[idx], _MESES_EN[idx]))


def _fijar_fecha_tiktok(page, owners, fecha_norm):
    date_str = fecha_norm.strftime("%Y-%m-%d")
    owner, ctl = _primer_control_fecha_hora(owners, "fecha")
    if ctl is None:
        return False
    if _fecha_texto_coincide(_texto_control(ctl), fecha_norm):
        return True  # ya muestra el d\u00eda objetivo: no abrir el calendario
    try:
        ctl.click(force=True, timeout=3000)
    except Exception:
        pass
    _esperar_ms(page, 400)
    hoy = datetime.now()
    meses = (fecha_norm.year - hoy.year) * 12 + (fecha_norm.month - hoy.month)
    for _ in range(max(meses, 0)):
        for sel in ('button[aria-label*="next" i]', 'button[aria-label*="siguiente" i]',
                    '.arrow:last-of-type', '[data-e2e*="next" i]', 'button:has-text(">")'):
            try:
                loc = owner.locator(sel)
                if loc.count() > 0:
                    loc.last.click(force=True, timeout=3000)
                    _esperar_ms(page, 200)
                    break
            except Exception:
                continue
    day = str(fecha_norm.day)
    ok = False
    try:
        cand = owner.locator('.calendar-wrapper .day.valid, [role="gridcell"], td, button').filter(
            has_text=re.compile(rf"^\s*{day}\s*$"))
        cnt_cand = cand.count()
        for i in range(cnt_cand - 1, -1, -1):
            el = cand.nth(i)
            try:
                if el.is_visible() and el.is_enabled():
                    el.click(force=True, timeout=3000)
                    ok = True
                    break
            except Exception:
                continue
    except Exception:
        pass
    if not ok:
        ok = _clic_texto_exacto(owner, day, usar_last=True)
    _esperar_ms(page, 300)
    valor = _texto_control(ctl)
    if not _fecha_texto_coincide(valor, fecha_norm):
        try:
            if (ctl.evaluate("e => e.tagName") or "").lower() == "input":
                ctl.fill(date_str)
        except Exception:
            pass
    return ok


def _hora_ui_aceptable(texto_hora, fecha_norm, ahora=None) -> bool:
    """True si ``texto_hora`` (HH:MM) difiere en < 10 min de ``fecha_norm`` y es >= 15 min a futuro."""
    m = re.match(r"^\s*(\d{1,2}):(\d{2})\s*$", str(texto_hora or ""))
    if not m:
        return False
    h_ui, min_ui = int(m.group(1)), int(m.group(2))
    if not (0 <= h_ui <= 23 and 0 <= min_ui <= 59):
        return False
    if ahora is None:
        if getattr(fecha_norm, "tzinfo", None) is not None:
            ahora = datetime.now(fecha_norm.tzinfo)
        else:
            ahora = datetime.now()
    dt_ui = fecha_norm.replace(hour=h_ui, minute=min_ui, second=0, microsecond=0)
    diff_min = abs((dt_ui - fecha_norm).total_seconds()) / 60.0
    futuro_min = (dt_ui - ahora).total_seconds() / 60.0
    return diff_min < 10.0 and futuro_min >= 15.0


def _fijar_hora_tiktok(page, owners, fecha_norm):
    hour_str = f"{fecha_norm.hour:02d}"
    minute_str = f"{fecha_norm.minute:02d}"
    objetivo = f"{hour_str}:{minute_str}"
    owner, ctl = _pub()._primer_control_fecha_hora(owners, "hora")
    if ctl is None:
        return False
    txt_actual = _texto_control(ctl).strip()
    if _hora_ui_aceptable(txt_actual, fecha_norm):
        try:
            print(f"[TikTok] Hora en UI ({txt_actual}) aceptada sin abrir timepicker (objetivo {objetivo})")
        except Exception:
            pass
        return True
    # Campos <select> / <input> clásicos (compatibilidad con tests y variantes)
    try:
        tag = (ctl.evaluate("e => e.tagName") or "").lower()
    except Exception:
        tag = ""
    if tag == "select":
        for fn in (lambda: ctl.select_option(hour_str), lambda: ctl.select_option(label=hour_str)):
            try:
                fn()
                break
            except Exception:
                continue
    try:
        ctl.click(timeout=3000)
    except Exception:
        try:
            ctl.click(force=True, timeout=3000)
        except Exception:
            pass
    _esperar_ms(page, 400)
    ok_h = ok_m = False
    def _clic_en_columna_timepicker(scope, texto_obj, columna="hora"):
        """Hace clic en un valor del timepicker distinguiendo columna izquierda (hora) vs derecha (minuto).

        Evita que horas múltiplos de 5 (00, 05, 10, 15, 20) hagan clic en la columna de minutos.
        """
        try:
            loc = scope.get_by_text(str(texto_obj), exact=True)
            cnt = loc.count()
            if cnt <= 0:
                return False
            visibles = []
            for i in range(cnt):
                el = loc.nth(i)
                try:
                    if not el.is_visible():
                        continue
                    box = None
                    try:
                        box = el.bounding_box()
                    except Exception:
                        box = None
                    visibles.append((el, box))
                except Exception:
                    continue
            if not visibles:
                return False
            con_box = [(el, box) for el, box in visibles if isinstance(box, dict) and "x" in box]
            if len(con_box) >= 2:
                # Ordenar por X: izquierda = horas, derecha = minutos
                con_box.sort(key=lambda item: (float(item[1]["x"]), float(item[1].get("y", 0.0))))
                elegido = con_box[0][0] if columna == "hora" else con_box[-1][0]
            else:
                elegido = visibles[0][0] if columna == "hora" else visibles[-1][0]
            try:
                elegido.scroll_into_view_if_needed(timeout=2000)
            except Exception:
                pass
            elegido.click(force=True, timeout=3000)
            return True
        except Exception:
            return False

    cols = (
        ('.tiktok-timepicker-left', '.tiktok-timepicker-right'),
        ('[class*="timepicker" i] [class*="left" i]', '[class*="timepicker" i] [class*="right" i]'),
        ('[class*="time-picker" i] ul >> nth=0', '[class*="time-picker" i] ul >> nth=1'),
        ('[class*="TUXTime" i] [role="listbox"] >> nth=0', '[class*="TUXTime" i] [role="listbox"] >> nth=1'),
        ('[role="listbox"] >> nth=0', '[role="listbox"] >> nth=1'),
    )
    for col_h, col_m in cols:
        try:
            hl, ml = owner.locator(col_h), owner.locator(col_m)
            if hl.count() > 0 and ml.count() > 0:
                ok_h = _clic_texto_exacto(hl.last, hour_str, usar_last=False)
                _esperar_ms(page, 250)
                ok_m = _clic_texto_exacto(ml.last, minute_str, usar_last=True)
                if ok_h and ok_m:
                    break
        except Exception:
            continue
    if not (ok_h and ok_m):
        if not ok_h:
            ok_h = _clic_en_columna_timepicker(owner, hour_str, columna="hora")
            _esperar_ms(page, 250)
        if not ok_m:
            ok_m = _clic_en_columna_timepicker(owner, minute_str, columna="minuto")
    # Respaldo para mocks de <input>/<select> sin popover DOM
    if not (ok_h and ok_m):
        for sel_m in ('input[aria-label*="minuto" i]', 'input[aria-label*="minute" i]',
                      'select[aria-label*="minuto" i]', 'select[aria-label*="minute" i]'):
            try:
                loc_m = owner.locator(sel_m)
                if loc_m.count() > 0:
                    try:
                        loc_m.first.select_option(minute_str)
                    except Exception:
                        try:
                            loc_m.first.fill(minute_str)
                        except Exception:
                            pass
                    ok_m = True
                    break
            except Exception:
                continue
    # Confirmar con Listo/Done o cerrar el popover haciendo clic en el encabezado.
    cerrado = False
    for nombre in ("Listo", "Done", "OK", "Aceptar"):
        try:
            btn = owner.get_by_role("button", name=re.compile(rf"^\s*{nombre}\s*$", re.I))
            if btn.count() > 0 and btn.last.is_visible():
                btn.last.click(force=True, timeout=3000)
                cerrado = True
                break
        except Exception:
            continue
    if not cerrado:
        for sel in ('text=/Cu\u00e1ndo publicar/i', 'text=/When to post/i'):
            try:
                loc = owner.locator(sel)
                if loc.count() > 0:
                    loc.first.click(force=True, timeout=3000)
                    break
            except Exception:
                continue
    _esperar_ms(page, 300)
    return ok_h and ok_m


_SEL_MODAL_TIKTOK = '[role="dialog"], [aria-modal="true"], [class*="modal" i], [class*="TUXModal" i]'
_RE_BTN_MODAL_TIKTOK = re.compile(
    r"^\s*(Continuar|Continue|Programar|Schedule|Confirmar|Confirm|Aceptar|Permitir|Allow|Publicar ahora|Post now)\s*$",
    re.I,
)


def _buscar_boton_final_programar(owners):
    """Busca [data-e2e='post_video_button'] visible o button/[role='button'] visible con texto exacto Programar/Schedule."""
    patron = re.compile(r"^\s*(Programar|Schedule)\s*$", re.I)
    for owner in owners:
        try:
            loc = owner.locator('[data-e2e="post_video_button"]')
            cnt = loc.count()
            for i in range(cnt - 1, -1, -1):
                el = loc.nth(i)
                if el.is_visible():
                    return el
        except Exception:
            continue
    for owner in owners:
        try:
            loc = owner.locator('button, [role="button"]').filter(has_text=patron)
            cnt = loc.count()
            for i in range(cnt - 1, -1, -1):
                el = loc.nth(i)
                try:
                    if not el.is_visible():
                        continue
                    if (el.get_attribute("role") or "").lower() == "radio":
                        continue
                    txt = _texto_control(el).strip()
                    if txt and not patron.match(txt):
                        continue
                    return el
                except Exception:
                    continue
        except Exception:
            continue
    for owner in owners:
        try:
            loc = owner.get_by_text(patron)
            if loc.count() > 0:
                cand = loc.last
                if cand.is_visible():
                    try:
                        if cand.locator("xpath=ancestor-or-self::*[@role='radio' or self::label]").count() > 0:
                            continue
                    except Exception:
                        pass
                    try:
                        btn_anc = cand.locator("xpath=ancestor-or-self::button[1]")
                        if btn_anc.count() > 0 and btn_anc.first.is_visible():
                            return btn_anc.first
                    except Exception:
                        pass
                    return cand
        except Exception:
            continue
    return None


def _programar_tiktok(page, fecha_programada, log_fn=None) -> bool:
    """Activa 'Programación' en TikTok Studio y fija fecha/hora normalizadas."""
    if log_fn is None:
        log_fn = print
    fecha_norm = _pub().normalizar_fecha_programada_tiktok(fecha_programada)
    if getattr(fecha_norm, "tzinfo", None) is not None:
        fecha_norm = fecha_norm.astimezone().replace(tzinfo=None)
    owners = [page] + list(getattr(page, "frames", []) or [])

    _tt_paso("esperando fin de subida (100%)")
    _esperar_fin_subida_tiktok(page)
    _tt_paso("ubicando 'Cuándo publicar' y clic físico en Programación/Schedule")
    _activar_radio_programar(page, owners, hacer_scroll=True)

    # Verificar radio / controles de fecha-hora (no abortar si ya está marcado).
    _tt_paso("verificando radio Programación")
    activo = _radio_programar_activo(owners)
    if not activo:
        _activar_radio_programar(page, owners, hacer_scroll=False)
        activo = _radio_programar_activo(owners)
    if not activo:
        try:
            logs_dir = _pub().BASE_DIR / "logs"
            logs_dir.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(logs_dir / "error_programacion_tiktok.png"))
        except Exception:
            pass
        _guardar_diag_tiktok_schedule(page)
        try:
            log_fn("Error: no se pudo activar la opción Programación/Schedule en TikTok Studio")
        except Exception:
            pass
        return False

    _tt_paso(f"fijando fecha {fecha_norm.strftime('%Y-%m-%d')}")
    _fijar_fecha_tiktok(page, owners, fecha_norm)
    _tt_paso(f"fijando hora {fecha_norm.hour:02d}:{fecha_norm.minute:02d}")
    _fijar_hora_tiktok(page, owners, fecha_norm)

    try:
        log_fn(f"[TikTok] Programado para {fecha_norm.strftime('%d/%m %H:%M')}")
    except Exception:
        pass
    return True


def _seleccionar_visibilidad_tiktok(page, owners, visibilidad) -> bool:
    """Elige en 'Quién puede ver esta publicación' Todo el mundo / Amigos / Solo yo."""
    vis = _pub()._normalizar_visibilidad(visibilidad)
    if vis == "publico":
        return True
    opciones = _pub().VISIBILIDADES[vis]["tiktok"]
    _tt_paso(f"seleccionando visibilidad {opciones[0]}/{opciones[1]}")
    etiquetas = re.compile(r"Quién puede ver|Who can (view|watch)", re.I)
    todas_opts = re.compile(
        r"^\s*(Todo el mundo|Todos|Everyone|Amigos|Friends|Solo yo|Only you|Only me)\s*$",
        re.I,
    )

    def _y_quien_puede_ver():
        for owner in owners:
            try:
                lab = owner.get_by_text(etiquetas)
                if lab.count() > 0:
                    try:
                        lab.first.scroll_into_view_if_needed(timeout=3000)
                    except Exception:
                        pass
                    box = lab.first.bounding_box()
                    if box:
                        return box["y"]
            except Exception:
                continue
        return None

    def _buscar_desplegable():
        y_ref = _y_quien_puede_ver()
        # 1) Botón o combobox que hoy muestra 'Todo el mundo' / opción actual de privacidad
        selectores_directos = (
            'button:has-text("Todo el mundo")',
            'button:has-text("Todos")',
            'button:has-text("Everyone")',
            '[role="combobox"]:has-text("Todo el mundo")',
            '[role="combobox"]:has-text("Todos")',
            '[role="combobox"]:has-text("Everyone")',
            '[role="button"]:has-text("Todo el mundo")',
            '[role="combobox"]',
        )
        for owner in owners:
            for sel in selectores_directos:
                try:
                    loc = owner.locator(sel)
                    cnt = loc.count()
                    for i in range(cnt):
                        el = loc.nth(i)
                        if not el.is_visible():
                            continue
                        if y_ref is not None:
                            box = el.bounding_box()
                            if box and not (y_ref - 10 <= box["y"] <= y_ref + 180):
                                continue
                        return el
                except Exception:
                    continue
        # 2) Contenedor relativo a 'Quién puede ver esta publicación' o nodo div/span con 'Todo el mundo'
        for owner in owners:
            try:
                loc_txt = owner.locator("button, [role='combobox'], [role='button'], div, span").filter(
                    has_text=todas_opts
                )
                cnt = loc_txt.count()
                for i in range(cnt - 1, -1, -1):
                    el = loc_txt.nth(i)
                    if not el.is_visible():
                        continue
                    if y_ref is not None:
                        box = el.bounding_box()
                        if box and not (y_ref - 5 <= box["y"] <= y_ref + 180):
                            continue
                    return el
            except Exception:
                continue
        return None

    def _ya_seleccionada(dd0):
        if dd0 is None:
            return False
        txt = _texto_control(dd0).strip().lower()
        return any(txt == o.lower() or o.lower() in txt for o in opciones)

    dd = _buscar_desplegable()
    if dd is None:
        for owner in owners:
            if _clic_texto_exacto(owner, "Mostrar más") or _clic_texto_exacto(owner, "Show more"):
                _esperar_ms(page, 500)
                break
        dd = _buscar_desplegable()
    if dd is None:
        return False
    if _ya_seleccionada(dd):
        return True
    abierto = False
    try:
        dd.click(timeout=3000)
        abierto = True
    except Exception:
        try:
            dd.click(force=True, timeout=3000)
            abierto = True
        except Exception:
            pass
    if not abierto or True:
        # Si el clic DOM no desplegó opciones, asegurar con clic físico si aún no aparecen opciones
        _esperar_ms(page, 400)
        hay_opcion = False
        for nombre in opciones:
            for owner in owners:
                try:
                    loc_op = owner.get_by_text(nombre, exact=True)
                    if loc_op.count() > 0 and loc_op.last.is_visible():
                        hay_opcion = True
                        break
                except Exception:
                    continue
            if hay_opcion:
                break
        if not hay_opcion:
            try:
                box = dd.bounding_box()
                if box:
                    page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
                    _esperar_ms(page, 500)
            except Exception:
                pass
    for nombre in opciones:
        for owner in owners:
            if _clic_texto_exacto(owner, nombre, usar_last=True):
                _esperar_ms(page, 400)
                return True
    return False


def _hay_modal_tiktok_visible(owners) -> bool:
    for owner in owners:
        try:
            loc = owner.locator(_SEL_MODAL_TIKTOK)
            cnt = loc.count()
            for i in range(cnt - 1, -1, -1):
                if loc.nth(i).is_visible():
                    return True
        except Exception:
            continue
    return False


def _confirmar_modal_tiktok(page, owners) -> bool:
    """Busca y pulsa confirmación ÚNICAMENTE dentro de contenedores de modal visibles."""
    for owner in owners:
        try:
            modales = owner.locator(_SEL_MODAL_TIKTOK)
            m_cnt = modales.count()
            for m_idx in range(m_cnt - 1, -1, -1):
                modal = modales.nth(m_idx)
                try:
                    if not modal.is_visible():
                        continue
                except Exception:
                    continue
                botones = modal.locator('button, [role="button"]').filter(has_text=_RE_BTN_MODAL_TIKTOK)
                b_cnt = botones.count()
                for b_idx in range(b_cnt - 1, -1, -1):
                    cand = botones.nth(b_idx)
                    try:
                        if not cand.is_visible():
                            continue
                        if (cand.get_attribute("data-e2e") or "") == "post_video_button":
                            continue
                        try:
                            cand.click(timeout=3000)
                        except Exception:
                            box = cand.bounding_box()
                            if box:
                                page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
                            else:
                                cand.click(force=True, timeout=3000)
                        return True
                    except Exception:
                        continue
        except Exception:
            continue
    return False


def _hay_mensaje_confirmacion_tiktok(owners, mensajes_confirmacion) -> bool:
    for owner in owners:
        for sel in mensajes_confirmacion:
            try:
                loc = owner.locator(sel)
                if loc.count() > 0:
                    el = loc.last if hasattr(loc, "last") else loc.first
                    if not hasattr(el, "is_visible") or el.is_visible():
                        return True
            except Exception:
                continue
    return False


def _publicar_tiktok(page, *args, **kwargs):
    """Envuelve el flujo: ante error guarda captura y anota el paso exacto."""
    _TT_ESTADO["paso"] = "inicio"
    _TT_ESTADO["diag_guardado"] = False
    try:
        return _publicar_tiktok_impl(page, *args, **kwargs)
    except Exception as e:
        _guardar_diag_tiktok_schedule(page)
        raise RuntimeError(f"[paso: {_TT_ESTADO['paso']}] {e}") from e


def _publicar_tiktok_impl(page, fecha_programada=None, programar=None,
                          cada_horas=0, indice=0, programado_para=None, **kwargs) -> dict:
    """Fase de publicación/programación en TikTok Studio sobre una ``page`` ya cargada.

    Selecciona la opción "Programar"/"Schedule" cuando corresponde, fija fecha/hora
    normalizadas y pulsa el botón de confirmación (Publicar/Programar)."""
    owners = [page] + list(getattr(page, "frames", []) or [])

    if programar is None:
        programar = (fecha_programada is not None
                    or (cada_horas and int(cada_horas) > 0 and int(indice) > 0))

    fecha_norm = None
    _vis = _pub()._visibilidad_actual()
    if _vis != "publico":
        if not _seleccionar_visibilidad_tiktok(page, owners, _vis):
            raise RuntimeError(f"No se pudo fijar la visibilidad '{_vis}' en TikTok Studio; se cancela para no publicar en público.")
    if programar:
        if fecha_programada is None and programado_para is not None:
            fecha_programada = programado_para
        if fecha_programada is None:
            base = datetime.now(timezone.utc)
            if cada_horas and int(cada_horas) > 0:
                base = base + timedelta(hours=int(cada_horas) * max(int(indice), 1))
            fecha_programada = base
        fecha_norm = _pub().normalizar_fecha_programada_tiktok(fecha_programada)
        # Activar 'Programar' y fijar fecha/hora (delegado en _programar_tiktok).
        _ok_programar = False
        try:
            _ok_programar = bool(_programar_tiktok(page, fecha_norm, print))
        except Exception as e:
            print(f"⚠️ No se pudo programar en TikTok Studio: {e}")
        if not _ok_programar:
            try:
                logs_dir = _pub().BASE_DIR / "logs"
                logs_dir.mkdir(parents=True, exist_ok=True)
                page.screenshot(path=str(logs_dir / "error_programacion_tiktok.png"))
            except Exception:
                pass
            _guardar_diag_tiktok_schedule(page)
            print(f"Error: TikTok Studio no activó el modo Programar (paso: {_TT_ESTADO['paso']}); se cancela el envío para evitar publicación inmediata")
            return False
        print(f"[TikTok] Programado para {fecha_norm.strftime('%d/%m %H:%M')}")
    else:
        print("[TikTok] Al instante")

    # Buscar botón de publicar / programar
    if programar:
        button_selectors = (
            "button:has-text('Programar')",
            "button:has-text('Schedule')",
            "[data-e2e='post_video_button']",
            "button:has-text('Publicar')",
            "button:has-text('Post')",
        )
    else:
        button_selectors = (
            "button:has-text('Publicar')",
            "button:has-text('Post')",
            "button:has-text('Programar')",
            "button:has-text('Schedule')",
            "[data-e2e='post_video_button']",
        )
    publish_btn = None
    publish_selector = None
    _tt_paso("buscando botón final Programar/Schedule")
    if programar:
        publish_btn = _buscar_boton_final_programar(owners)
        if publish_btn is not None:
            publish_selector = "button:has-text('Programar')"
    for owner in ([] if publish_btn is not None else owners):
        for selector in button_selectors:
            try:
                loc = owner.locator(selector)
                if loc.count() > 0:
                    publish_btn = loc.first
                    publish_selector = selector
                    break
            except Exception:
                continue
        if publish_btn is not None:
            break
    if publish_btn is None:
        raise RuntimeError("No se encontró el botón de publicar/programar en TikTok.")

    try:
        publish_btn.scroll_into_view_if_needed(timeout=5000)
    except Exception:
        pass

    # Freno de seguridad: en modo programado el botón final debe decir Programar/Schedule.
    if programar and fecha_norm is not None:
        _fn_txt_btn = getattr(_pub(), "_texto_boton_publicacion", _texto_boton_publicacion)
        _fn_es_prog = getattr(_pub(), "_es_boton_programar", _es_boton_programar)
        btn_text = _fn_txt_btn(publish_btn, publish_selector)
        if not _fn_es_prog(btn_text):
            logs_dir = _pub().BASE_DIR / "logs"
            try:
                logs_dir.mkdir(parents=True, exist_ok=True)
            except Exception:
                pass
            try:
                page.screenshot(path=str(logs_dir / "error_programacion_tiktok.png"))
            except Exception:
                pass
            _guardar_diag_tiktok_schedule(page)
            print("Error: TikTok Studio no activó el modo Programar; se cancela el envío para evitar publicación inmediata")
            return False

    # Esperar habilitación (tolerante)
    _tt_paso("esperando botón final habilitado")
    deadline = time.time() + 120
    while time.time() < deadline:
        try:
            disabled = publish_btn.get_attribute("disabled")
            aria_disabled = publish_btn.get_attribute("aria-disabled")
            classes = (publish_btn.get_attribute("class") or "")
        except Exception:
            disabled = None
            aria_disabled = None
            classes = ""
        if (not disabled and aria_disabled not in ("true", True)
                and "disabled" not in str(classes).lower()):
            break
        try:
            page.wait_for_timeout(2000)
        except Exception:
            time.sleep(2)
    else:
        raise RuntimeError("El botón de publicar no se habilitó (subida no terminó).")

    mensajes_confirmacion = (
        "text=/se program/i",
        "text=/programado/i",
        "text=/scheduled/i",
        "text=/gestionar publicaciones/i",
        "text=/manage posts/i",
        "text=/publicado/i",
        "text=/uploaded/i",
        "text=/your video/i",
        "text=/video is being/i",
    )

    _tt_paso("clic en botón final")
    try:
        publish_btn.scroll_into_view_if_needed(timeout=5000)
    except Exception:
        pass
    try:
        publish_btn.click(timeout=5000)
    except Exception:
        try:
            publish_btn.click()
        except Exception:
            pass
    _esperar_ms(page, 1000)

    # Si tras 1 s sigue en /upload sin modal ni toast, respaldo con clic físico por bounding_box.
    _url_post_clic = str(getattr(page, "url", "") or "")
    if ("/upload" in _url_post_clic.lower()
            and not _hay_modal_tiktok_visible(owners)
            and not _hay_mensaje_confirmacion_tiktok(owners, mensajes_confirmacion)):
        try:
            box = publish_btn.bounding_box()
            if box:
                page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
                _esperar_ms(page, 1200)
        except Exception:
            pass

    # Confirmar diálogos emergentes únicamente dentro de contenedores de modal.
    _tt_paso("confirmando modal emergente si aparece")
    for _ in range(3):
        if _confirmar_modal_tiktok(page, owners):
            _esperar_ms(page, 1500)
        else:
            break

    # Confirmación real (redirección fuera de /upload o toast de éxito)
    _tt_paso("esperando confirmación/redirección")
    deadline = time.time() + 35
    confirmado = False
    while time.time() < deadline:
        try:
            url_actual = page.url or ""
        except Exception:
            url_actual = ""
        if "/upload" not in str(url_actual).lower():
            confirmado = True
            break
        if _hay_mensaje_confirmacion_tiktok(owners, mensajes_confirmacion):
            confirmado = True
            break
        if _confirmar_modal_tiktok(page, owners):
            _esperar_ms(page, 1200)
            continue
        _esperar_ms(page, 1000)

    if not confirmado and "/upload" in str(getattr(page, "url", "") or "").lower():
        raise RuntimeError("La publicación no se confirmó: la página sigue en /upload.")

    estado = "programado" if programar else "publicado"
    result = {
        "estado": estado,
        "video_id": None,
        "url": getattr(page, "url", "") or "",
        "fecha": _pub()._ahora_iso(),
        "plataforma": "tiktok",
    }
    if programar and fecha_norm is not None:
        result["programado_para"] = fecha_norm.isoformat()
    return result


TIKTOK_PUBLISH_INIT_URL = "https://open.tiktokapis.com/v2/post/publish/video/init/"


def construir_payload_tiktok_init(caption, video_size: int, chunk_size: int | None = None,
                                  total_chunk_count: int | None = None,
                                  privacy_level: str = "PUBLIC_TO_EVERYONE",
                                  disable_duet: bool = False,
                                  disable_comment: bool = False,
                                  disable_stitch: bool = False) -> dict:
    """Construye el payload para /v2/post/publish/video/init/ forzando video_cover_timestamp_ms=0 en post_info."""
    v_size = max(1, int(video_size))
    c_size = int(chunk_size) if chunk_size is not None else v_size
    t_chunks = int(total_chunk_count) if total_chunk_count is not None else max(1, (v_size + c_size - 1) // c_size)
    return {
        "post_info": {
            "title": str(caption or "")[:2200],
            "privacy_level": str(privacy_level or "PUBLIC_TO_EVERYONE"),
            "disable_duet": bool(disable_duet),
            "disable_comment": bool(disable_comment),
            "disable_stitch": bool(disable_stitch),
            "video_cover_timestamp_ms": 0,
        },
        "source_info": {
            "source": "FILE_UPLOAD",
            "video_size": v_size,
            "chunk_size": c_size,
            "total_chunk_count": t_chunks,
        },
    }


def _obtener_token_tiktok_api() -> str:
    tok = str(os.environ.get("TIKTOK_ACCESS_TOKEN") or "").strip()
    if tok:
        return tok
    try:
        cfg = _pub()._config_publicador()
        tok = str(cfg.get("tiktok_access_token") or (cfg.get("proveedores") or {}).get("tiktok_access_token") or "").strip()
    except Exception:
        tok = ""
    return tok


def subir_tiktok_api(video_path, caption: str, access_token: str | None = None,
                     privacy_level: str = "PUBLIC_TO_EVERYONE") -> dict:
    """Publica un video mediante TikTok Content Posting API (/v2/post/publish/video/init/) con frame 0 de portada."""
    token = str(access_token or _obtener_token_tiktok_api() or "").strip()
    if not token:
        raise RuntimeError("No hay TIKTOK_ACCESS_TOKEN configurado para Content Posting API.")
    vp = Path(video_path)
    video_size = vp.stat().st_size
    chunk_size = video_size if video_size <= 64 * 1024 * 1024 else 10 * 1024 * 1024
    total_chunks = max(1, video_size // chunk_size) if video_size > chunk_size else 1
    if total_chunks == 1:
        chunk_size = video_size

    payload = construir_payload_tiktok_init(
        caption=caption,
        video_size=video_size,
        chunk_size=chunk_size,
        total_chunk_count=total_chunks,
        privacy_level=privacy_level,
    )
    req_init = urllib.request.Request(
        TIKTOK_PUBLISH_INIT_URL,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json; charset=UTF-8",
        },
        method="POST",
    )
    with urllib.request.urlopen(req_init, timeout=45) as resp_init:
        init_data = json.loads(resp_init.read().decode("utf-8", errors="replace"))

    err_obj = (init_data.get("error") or {}) if isinstance(init_data, dict) else {}
    err_code = str(err_obj.get("code") or "ok").lower()
    if err_code not in ("ok", "", "0"):
        raise RuntimeError(f"TikTok API init error ({err_code}): {err_obj.get('message')}")

    data_obj = (init_data.get("data") or {}) if isinstance(init_data, dict) else {}
    upload_url = data_obj.get("upload_url")
    publish_id = data_obj.get("publish_id")
    if not upload_url:
        raise RuntimeError(f"TikTok API init no devolvió upload_url: {init_data}")

    with vp.open("rb") as fh:
        for idx_c in range(total_chunks):
            start_b = idx_c * chunk_size
            if idx_c == total_chunks - 1:
                trozo = fh.read()
            else:
                trozo = fh.read(chunk_size)
            end_b = start_b + len(trozo) - 1
            req_put = urllib.request.Request(
                upload_url,
                data=trozo,
                headers={
                    "Content-Type": "video/mp4",
                    "Content-Length": str(len(trozo)),
                    "Content-Range": f"bytes {start_b}-{end_b}/{video_size}",
                },
                method="PUT",
            )
            with urllib.request.urlopen(req_put, timeout=180):
                pass

    print(f"[TikTok] Video subido por API (publish_id={publish_id}, video_cover_timestamp_ms=0)")
    return {
        "estado": "publicado",
        "video_id": publish_id,
        "url": "",
        "fecha": _pub()._ahora_iso(),
        "plataforma": "tiktok",
    }


def _instalar_interceptor_cover_tiktok(page) -> None:
    """Fuerza post_info.video_cover_timestamp_ms = 0 si el cliente web invoca /v2/post/publish/video/init/."""
    if not hasattr(page, "route"):
        return
    try:
        def _handler(route, request):
            try:
                raw = request.post_data
                if raw:
                    body = json.loads(raw)
                    if isinstance(body, dict):
                        pi = body.get("post_info")
                        if isinstance(pi, dict):
                            pi["video_cover_timestamp_ms"] = 0
                            route.continue_(post_data=json.dumps(body, ensure_ascii=False))
                            return
            except Exception:
                pass
            route.continue_()

        page.route("**/v2/post/publish/video/init*", _handler)
    except Exception:
        pass


def subir_tiktok(carpeta_clip, metadata=None, page=None, fecha_programada=None,
                programar=None, cada_horas=0, indice=0, programado_para=None,
                ruta_portada_png=None, ruta_video_subida=None) -> dict:
    """Sube un clip a TikTok usando <clip>.upload.mp4 con portada incrustada en frame 0."""
    entrada = Path(carpeta_clip)
    if entrada.is_file():
        carpeta = entrada.parent
        video_path = entrada
    else:
        carpeta = entrada
        video_path = carpeta / "video.mp4"
    if metadata is None:
        metadata = _pub().leer_metadata(entrada)
    if not video_path.exists():
        raise FileNotFoundError(f"No existe video en {entrada}")

    texto = metadata["tiktok_texto"]

    if programar is None:
        programar = (fecha_programada is not None
                    or (cada_horas and int(cada_horas) > 0 and int(indice) > 0))

    # Trazabilidad del turno antes de abrir TikTok Studio.
    try:
        if programar:
            _fp = fecha_programada if fecha_programada is not None else programado_para
            if _fp is None:
                _base = datetime.now(timezone.utc)
                if cada_horas and int(cada_horas) > 0:
                    _base = _base + timedelta(hours=int(cada_horas) * max(int(indice), 1))
                _fp = _base
            _fn = _pub().normalizar_fecha_programada_tiktok(_fp)
            _fn_disp = _fn.astimezone() if getattr(_fn, "tzinfo", None) is not None else _fn
            _horas = int(cada_horas) if int(cada_horas or 0) > 0 else 4
            print(f"[TikTok] Turno calculado: PROGRAMADO para {_fn_disp.strftime('%Y-%m-%d %H:%M')} (+{_horas}h)")
        else:
            print("[TikTok] Turno calculado: INMEDIATO (primer clip tras inactividad)")
    except Exception:
        pass

    video_para_subir, portada_path, upload_propio = _pub()._obtener_recursos_subida_clip(
        entrada,
        video_path,
        metadata=metadata,
        ruta_portada_png=ruta_portada_png,
        ruta_video_subida=ruta_video_subida,
    )

    own_context = page is None
    context = None
    p = None
    try:
        token_api = _obtener_token_tiktok_api()
        if token_api and own_context and not programar:
            _priv_api = {"publico": "PUBLIC_TO_EVERYONE", "no_listado": "MUTUAL_FOLLOW_FRIENDS",
                         "privado": "SELF_ONLY"}[_pub()._visibilidad_actual()]
            return subir_tiktok_api(video_para_subir, texto, access_token=token_api, privacy_level=_priv_api)

        if own_context:
            pw_fn = (getattr(_pub(), "sync_playwright", None) if _pub() is not None else globals().get("sync_playwright"))
            if pw_fn is None:
                try:
                    from playwright.sync_api import sync_playwright as pw_fn
                except ImportError as e:
                    raise RuntimeError("Playwright no está instalado") from e
            p = pw_fn().start()
            context = _abrir_contexto_tiktok(p)
            page = context.new_page()

        _instalar_interceptor_cover_tiktok(page)
        page.goto("https://www.tiktok.com/tiktokstudio/upload", wait_until="domcontentloaded")
        page.wait_for_timeout(4000)

        _esperar_sin_captcha(page, timeout_s=30)

        if "login" in page.url.lower():
            raise RuntimeError(
                "TikTok redirigió a login. Inicia sesión en el perfil persistente "
                f"({_pub().PERFIL_TIKTOK}) y vuelve a intentar."
            )

        # Cargar <clip>.upload.mp4 con la portada en frame 0 (buscar input en page y frames)
        file_input = None
        for owner in [page] + list(getattr(page, "frames", []) or []):
            try:
                loc = owner.locator("input[type='file']")
                if loc.count() > 0:
                    file_input = loc.first
                    break
            except Exception:
                continue
        if file_input is None:
            raise RuntimeError("No se encontró input[type='file'] en TikTok Studio.")
        file_input.set_input_files(str(video_para_subir))

        # Esperar a que aparezca el <video> de vista previa o el editor (page o frames)
        deadline = time.time() + 180
        video_encontrado = False
        while time.time() < deadline:
            _esperar_sin_captcha(page, timeout_s=2)
            for owner in [page] + list(getattr(page, "frames", []) or []):
                try:
                    if owner.locator("video").count() > 0:
                        video_encontrado = True
                        break
                except Exception:
                    continue
            if video_encontrado:
                break
            for owner in [page] + list(getattr(page, "frames", []) or []):
                try:
                    if owner.locator("div[contenteditable='true'], .public-DraftEditor-content, [data-e2e='caption_editor']").count() > 0:
                        video_encontrado = True
                        break
                except Exception:
                    continue
            if video_encontrado:
                break
            try:
                page.wait_for_timeout(2000)
            except Exception:
                time.sleep(2)
        if not video_encontrado:
            raise RuntimeError("Timeout 180000ms exceeded: no apareció el video/editor en TikTok Studio.")
        print("[TikTok] Video cargado")

        # Buscar el editor de descripción en page o frames
        editor_selectors = ("div[contenteditable='true']", ".public-DraftEditor-content", "[data-e2e='caption_editor']")
        deadline = time.time() + 180
        editor = None
        editor_owner = None
        while time.time() < deadline:
            for owner in [page] + list(getattr(page, "frames", []) or []):
                for sel in editor_selectors:
                    try:
                        loc = owner.locator(sel)
                        if loc.count() > 0:
                            editor = loc.first
                            editor_owner = owner
                            break
                    except Exception:
                        continue
                if editor is not None:
                    break
            if editor is not None:
                break
            try:
                page.wait_for_timeout(1000)
            except Exception:
                time.sleep(1)
        if editor is None:
            raise RuntimeError("No se encontró el editor de descripción en TikTok Studio.")
        print("[TikTok] Editor encontrado")

        # Esperar a que la tarjeta del video muestre el indicador "Cargado"/"Uploaded"
        _esperar_indicador_subida_tiktok(page)

        # Cargar portada en TikTok Studio (el frame 0 de <clip>.upload.mp4 ya lleva la portada incrustada).
        if portada_path is not None and Path(portada_path).exists():
            try:
                _pub()._aplicar_portada_tiktok(page, Path(portada_path), print)
            except Exception as e:
                print(f"   [TikTok] Selector UI de portada omitido ({e}); se usa portada incrustada en frame 0.")

        _esperar_sin_captcha(page, timeout_s=30)

        # Rellenar caption (sin autocompletado de @/#): limpiar "video" por defecto
        try:
            editor.click()
        except Exception:
            pass
        page.keyboard.press("Control+A")
        page.keyboard.press("Backspace")
        _borrar_editor_hasta_vacio(page, editor)
        try:
            if (editor.inner_text() or "").strip():
                page.keyboard.press("Control+A")
                page.keyboard.press("Backspace")
                _borrar_editor_hasta_vacio(page, editor)
        except Exception:
            pass
        try:
            page.keyboard.type(texto, delay=15)
        except Exception:
            page.keyboard.insert_text(texto)
        page.keyboard.press("Escape")
        page.wait_for_timeout(1000)
        print("[TikTok] Texto ingresado")

        _esperar_sin_captcha(page, timeout_s=30)

        # Publicar / programar (Fase 6): delegar en _publicar_tiktok
        return _publicar_tiktok(
            page,
            fecha_programada=fecha_programada,
            programar=programar,
            cada_horas=cada_horas,
            indice=indice,
            programado_para=programado_para,
        )
    except Exception:
        try:
            if page is not None:
                debug_dir = _pub().BASE_DIR / "debug_tiktok"
                debug_dir.mkdir(parents=True, exist_ok=True)
                page.screenshot(path=str(debug_dir / f"error_{int(time.time())}.png"))
                _guardar_diag_tiktok_schedule(page)
        except Exception:
            pass
        raise
    finally:
        if own_context:
            try:
                if page is not None:
                    page.close()
            except Exception:
                pass
            try:
                if context is not None:
                    context.close()
            except Exception:
                pass
            try:
                if p is not None:
                    p.stop()
            except Exception:
                pass
        if upload_propio is not None:
            _pub().limpiar_video_upload(upload_propio, video_original=video_path)


