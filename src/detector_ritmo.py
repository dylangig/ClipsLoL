"""Bloque 3: detección de "arranque muerto" y recorte fino al resolverse la jugada.

Funciones puras (sin ffmpeg ni archivos de video): trabajan con señales ya calculadas
(momentos, segmentos de subtítulos, niveles RMS / actividad visual por segundo).
Todos los tiempos de ``evaluar_arranque_clip`` / ``sugerir_corte_cierre`` son segundos
RELATIVOS al inicio del clip tal como se generó (misma línea de tiempo para ambas funciones).
"""

from __future__ import annotations

import math
import re
from pathlib import Path

LEAD_IN_S = 2.5                 # segundos de aire que se dejan antes de la actividad relevante
MAX_ADELANTO_EVENTO_S = 1.5     # nunca arrancar más cerca que esto del primer evento clave
ARRANQUE_MUERTO_MIN_S = 3.0     # recorte mínimo que justifica tocar el inicio
ARRANQUE_EXCESO_MIN_S = 1.5     # recorte mínimo si el clip ya supera la duración objetivo
VENTANA_DIALOGO_PREVIO_S = 6.0  # el diálogo solo cuenta si arranca poco antes del primer evento
UMBRAL_ACTIVIDAD_REL = 0.35     # fracción del pico para considerar "actividad" en RMS / visual

POST_ROLL_CIERRE_S = 2.0        # aire tras la resolución (rango pedido: 1.0–2.5 s)
POST_ROLL_MIN_S = 1.0
POST_ROLL_MAX_S = 2.5
RETENCION_MIN_S = 14.0          # piso del rango de retención ideal (14–22 s)
MIN_COLA_MUERTA_S = 2.5         # cola mínima para justificar un recorte final


def _num(valor, default=None):
    try:
        v = float(valor)
    except (TypeError, ValueError):
        return default
    if math.isnan(v) or math.isinf(v):
        return default
    return v


def _limpiar_momentos(momentos, duracion: float) -> list[float]:
    out: list[float] = []
    for m in (momentos or []):
        v = _num(m)
        if v is not None and 0.0 <= v <= duracion:
            out.append(v)
    return sorted(set(round(v, 3) for v in out))


def _primer_indice_activo(serie, umbral_rel: float = UMBRAL_ACTIVIDAD_REL):
    """Primer índice (= segundo, 1 muestra/s) cuyo nivel supera ``umbral_rel`` * pico. None si no hay señal."""
    vals = [_num(v, 0.0) for v in (serie or [])]
    if not vals:
        return None
    pico = max(vals)
    if pico <= 0.0:
        return None
    for i, v in enumerate(vals):
        if v >= pico * umbral_rel:
            return float(i)
    return None


def _inicio_dialogo(segmentos, duracion: float):
    primero = None
    for seg in (segmentos or []):
        if not isinstance(seg, dict):
            continue
        texto = str(seg.get("texto", seg.get("text", "")) or "").strip()
        ini = _num(seg.get("inicio", seg.get("start")))
        fin = _num(seg.get("fin", seg.get("end")))
        if not texto or ini is None or (fin is not None and fin <= 0.0):
            continue
        ini = max(0.0, ini)
        if ini > duracion:
            continue
        primero = ini if primero is None else min(primero, ini)
    return primero


def evaluar_arranque_clip(duracion_s, momentos_rel=None, segmentos_srt=None, niveles_rms=None,
                          actividad_visual=None, duracion_objetivo_max: float = 22.0,
                          margen_min_s: float = 12.0) -> dict:
    """Detecta arranque muerto / pre-roll excesivo y sugiere un nuevo inicio (segundos relativos).

    - ``niveles_rms`` / ``actividad_visual``: una muestra por segundo desde el inicio del clip.
    - El diálogo solo cuenta como "inicio de acción" si no hay eventos o arranca <= 6 s antes del primero.
    - ``inicio_sugerido_s`` <= primer evento - 1.5 s y <= ``duracion_s - margen_min_s``.
    """
    dur = _num(duracion_s, 0.0) or 0.0
    margen = max(0.0, _num(margen_min_s, 12.0))
    objetivo = _num(duracion_objetivo_max, 22.0)
    res = {
        "ajustar_inicio": False,
        "inicio_sugerido_s": 0.0,
        "motivo": "",
        "primer_evento_s": None,
        "inicio_actividad_s": None,
    }
    if dur <= margen:
        res["motivo"] = "clip demasiado corto para recortar el inicio"
        return res

    momentos = _limpiar_momentos(momentos_rel, dur)
    primer = momentos[0] if momentos else None
    res["primer_evento_s"] = primer

    candidatos = []
    if primer is not None:
        candidatos.append(primer)
    for serie in (niveles_rms, actividad_visual):
        t = _primer_indice_activo(serie)
        if t is not None and (primer is None or t <= primer):
            candidatos.append(t)
    t_dialogo = _inicio_dialogo(segmentos_srt, dur)
    if t_dialogo is not None and (primer is None or primer - VENTANA_DIALOGO_PREVIO_S <= t_dialogo <= primer):
        candidatos.append(t_dialogo)

    if not candidatos:
        res["motivo"] = "sin señales para evaluar el arranque"
        return res

    onset = min(candidatos)
    res["inicio_actividad_s"] = round(onset, 2)

    inicio = onset - LEAD_IN_S
    if primer is not None:
        inicio = min(inicio, primer - MAX_ADELANTO_EVENTO_S)
    inicio = min(inicio, dur - margen)
    inicio = max(0.0, inicio)

    exceso = objetivo is not None and dur > objetivo
    if inicio >= ARRANQUE_MUERTO_MIN_S:
        res["ajustar_inicio"] = True
        res["motivo"] = f"arranque muerto: la acción empieza recién en {onset:.1f}s"
    elif exceso and inicio >= ARRANQUE_EXCESO_MIN_S:
        res["ajustar_inicio"] = True
        res["motivo"] = f"pre-roll excesivo: clip de {dur:.1f}s supera el objetivo de {objetivo:.0f}s"
    else:
        res["motivo"] = "arranque correcto"
        return res
    res["inicio_sugerido_s"] = round(inicio, 2)
    return res


def _inicio_cola_muerta(colas, duracion: float):
    """Inicio de la cola muerta que llega hasta el final del clip (acepta tuplas, dicts o un float)."""
    if colas is None:
        return None
    if isinstance(colas, (int, float)):
        v = _num(colas)
        return v if v is not None and 0.0 <= v <= duracion else None
    mejor = None
    for c in colas:
        if isinstance(c, dict):
            ini, fin = _num(c.get("inicio", c.get("start"))), _num(c.get("fin", c.get("end")), duracion)
        elif isinstance(c, (tuple, list)) and len(c) >= 2:
            ini, fin = _num(c[0]), _num(c[1])
        else:
            continue
        if ini is None or fin is None or fin < duracion - 1.0:
            continue
        mejor = ini if mejor is None else min(mejor, ini)
    return mejor


def sugerir_corte_cierre(duracion_s, inicio_s: float = 0.0, momentos_rel=None, ultimo_evento_rel=None,
                         colas_muertas=None, duracion_ideal_max: float = 22.0,
                         duracion_tope_s: float = 26.0, margen_min_s: float = 12.0) -> dict:
    """Sugiere ``fin_sugerido_s`` (misma línea de tiempo que ``duracion_s``) cerca de la resolución.

    Resolución = max(último evento, inicio de la cola muerta final). Se deja ~2 s de aire, se garantiza
    una duración efectiva >= max(14 s, ``margen_min_s``) y <= ``duracion_tope_s``.
    """
    dur = _num(duracion_s, 0.0) or 0.0
    ini = min(max(0.0, _num(inicio_s, 0.0) or 0.0), dur)
    margen = max(0.0, _num(margen_min_s, 12.0))
    ideal = _num(duracion_ideal_max, 22.0)
    tope = max(_num(duracion_tope_s, 26.0), margen)
    res = {
        "ajustar_fin": False,
        "fin_sugerido_s": round(dur, 2),
        "motivo": "",
        "resolucion_s": None,
        "cola_muerta_s": 0.0,
    }
    if dur - ini <= margen:
        res["motivo"] = "clip demasiado corto para recortar el final"
        return res

    resoluciones = []
    ultimo = _num(ultimo_evento_rel)
    if ultimo is None:
        moms = _limpiar_momentos(momentos_rel, dur)
        ultimo = moms[-1] if moms else None
    if ultimo is not None and 0.0 <= ultimo <= dur:
        resoluciones.append(ultimo)
    cola_ini = _inicio_cola_muerta(colas_muertas, dur)
    if cola_ini is not None:
        resoluciones.append(cola_ini)
    if not resoluciones:
        res["motivo"] = "sin señales para evaluar el cierre"
        return res

    resolucion = max(resoluciones)
    res["resolucion_s"] = round(resolucion, 2)
    if resolucion <= ini:
        res["motivo"] = "la resolución cae antes del inicio del clip"
        return res

    post = min(max(POST_ROLL_CIERRE_S, POST_ROLL_MIN_S), POST_ROLL_MAX_S)
    fin = resolucion + post
    fin = max(fin, ini + RETENCION_MIN_S, ini + margen)
    if resolucion + POST_ROLL_MIN_S > ini + tope:
        res["motivo"] = f"la acción excede el tope de {tope:.0f}s: no se recorta el cierre"
        return res
    fin = min(fin, ini + tope, dur)

    cola = dur - fin
    res["cola_muerta_s"] = round(max(0.0, cola), 2)
    if cola >= MIN_COLA_MUERTA_S:
        res["ajustar_fin"] = True
        res["fin_sugerido_s"] = round(fin, 2)
        extra = ""
        if ideal is not None and (fin - ini) > ideal:
            extra = f" (duración {fin - ini:.1f}s sobre el ideal de {ideal:.0f}s)"
        res["motivo"] = f"cola muerta de {cola:.1f}s tras resolverse la jugada en {resolucion:.1f}s{extra}"
    else:
        res["motivo"] = "cierre correcto"
    return res


def leer_srt_segmentos(ruta) -> list[dict]:
    """Lee un .srt simple a ``[{inicio, fin, texto}]`` (segundos). Tolerante a archivos faltantes/rotos."""
    try:
        texto = Path(ruta).read_text(encoding="utf-8-sig")
    except Exception:
        return []
    patron = re.compile(
        r"(\d+):(\d{2}):(\d{2})[,.](\d{1,3})\s*-->\s*(\d+):(\d{2}):(\d{2})[,.](\d{1,3})\s*\n(.*?)(?:\n\s*\n|\Z)",
        re.DOTALL,
    )
    out = []
    for m in patron.finditer(texto.replace("\r\n", "\n")):
        g = m.groups()
        ini = int(g[0]) * 3600 + int(g[1]) * 60 + int(g[2]) + int(g[3].ljust(3, "0")) / 1000.0
        fin = int(g[4]) * 3600 + int(g[5]) * 60 + int(g[6]) + int(g[7].ljust(3, "0")) / 1000.0
        out.append({"inicio": ini, "fin": fin, "texto": " ".join(g[8].split())})
    return out


def evaluar_ritmo_clip(duracion_s, momentos_rel=None, segmentos_srt=None, niveles_rms=None,
                       actividad_visual=None, ultimo_evento_rel=None, colas_muertas=None,
                       duracion_ideal_max: float = 22.0, duracion_tope_s: float = 26.0,
                       margen_min_s: float = 12.0) -> dict:
    """Combina ambas evaluaciones (inicio y luego cierre) sobre la misma línea de tiempo relativa."""
    ini = evaluar_arranque_clip(
        duracion_s, momentos_rel=momentos_rel, segmentos_srt=segmentos_srt, niveles_rms=niveles_rms,
        actividad_visual=actividad_visual, duracion_objetivo_max=duracion_ideal_max, margen_min_s=margen_min_s,
    )
    inicio_s = ini["inicio_sugerido_s"] if ini["ajustar_inicio"] else 0.0
    fin = sugerir_corte_cierre(
        duracion_s, inicio_s=inicio_s, momentos_rel=momentos_rel, ultimo_evento_rel=ultimo_evento_rel,
        colas_muertas=colas_muertas, duracion_ideal_max=duracion_ideal_max,
        duracion_tope_s=duracion_tope_s, margen_min_s=margen_min_s,
    )
    return {
        "ajustar_inicio": bool(ini["ajustar_inicio"]),
        "inicio_sugerido_s": round(inicio_s, 2),
        "motivo_inicio": ini["motivo"],
        "ajustar_fin": bool(fin["ajustar_fin"]),
        "fin_sugerido_s": fin["fin_sugerido_s"],
        "motivo_fin": fin["motivo"],
    }


def aplicar_ritmo_a_corte(corte: dict, bloques=None, aplicar: bool = True, duracion_vod=None,
                          niveles_rms=None, actividad_visual=None, duracion_ideal_max: float = 22.0,
                          duracion_tope_s: float = 26.0, margen_min_s: float = 12.0) -> dict | None:
    """Evalúa un corte del pipeline (tiempos ABSOLUTOS del VOD) y, si ``aplicar``, ajusta inicio/fin.

    Siempre deja ``corte['sugerencia_ritmo']`` (tiempos relativos al clip original del pipeline) para
    guardarla en metadata.json. Los ``momentos`` absolutos no se tocan, así ``momentos_rel`` queda
    coherente al calcularse luego contra el nuevo ``inicio``.
    """
    if not isinstance(corte, dict):
        return None
    ini = _num(corte.get("inicio"))
    fin = _num(corte.get("fin"))
    if ini is None or fin is None or fin <= ini:
        return None
    dur = fin - ini

    abs_moms = list(corte.get("momentos") or [])
    ultimo_abs = _num(corte.get("ultimo_evento_clave"))
    if ultimo_abs is not None:
        abs_moms.append(ultimo_abs)
    momentos_rel = _limpiar_momentos([(_num(m, -1.0) - ini) for m in abs_moms if _num(m) is not None], dur)
    ultimo_rel = (ultimo_abs - ini) if ultimo_abs is not None and 0.0 <= ultimo_abs - ini <= dur else None

    segmentos = []
    for b in (bloques or []):
        if not isinstance(b, dict):
            continue
        b_ini, b_fin = _num(b.get("inicio")), _num(b.get("fin"))
        if b_ini is None or b_fin is None or b_fin <= ini or b_ini >= fin:
            continue
        segmentos.append({"inicio": b_ini - ini, "fin": b_fin - ini, "texto": b.get("texto", "")})

    tope = max(_num(duracion_tope_s, 26.0), _num(corte.get("tope_duracion"), 0.0) or 0.0)
    ideal = _num(duracion_ideal_max, 22.0)
    if corte.get("es_teamfight"):
        ideal = max(ideal, tope)

    sug = evaluar_ritmo_clip(
        dur, momentos_rel=momentos_rel, segmentos_srt=segmentos, niveles_rms=niveles_rms,
        actividad_visual=actividad_visual, ultimo_evento_rel=ultimo_rel,
        duracion_ideal_max=ideal, duracion_tope_s=tope, margen_min_s=margen_min_s,
    )
    sug["aplicado"] = False
    corte["sugerencia_ritmo"] = sug

    if aplicar and (sug["ajustar_inicio"] or sug["ajustar_fin"]):
        nuevo_ini = ini + (sug["inicio_sugerido_s"] if sug["ajustar_inicio"] else 0.0)
        nuevo_fin = ini + (sug["fin_sugerido_s"] if sug["ajustar_fin"] else dur)
        vod = _num(duracion_vod)
        if vod is not None:
            nuevo_fin = min(nuevo_fin, vod)
        nuevo_ini = max(0.0, nuevo_ini)
        if nuevo_fin - nuevo_ini >= margen_min_s:
            corte["inicio"] = round(nuevo_ini, 3)
            corte["fin"] = round(nuevo_fin, 3)
            corte["t_start"] = corte["inicio"]
            corte["t_end"] = corte["fin"]
            corte["ritmo_aplicado"] = True
            sug["aplicado"] = True
    return sug
