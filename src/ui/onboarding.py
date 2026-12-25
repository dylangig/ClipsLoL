"""ui/onboarding.py — Asistente de bienvenida de 3 pasos para nuevos usuarios de Kira Clips."""

from __future__ import annotations

import os
import sys
import webbrowser
from pathlib import Path
from typing import Any, Callable

import flet as ft

from ui.tema import (
    BORDER,
    GOLD,
    GREEN,
    MUTED,
    PRIMARY_BTN_BG,
    PRIMARY_BTN_TEXT,
    SURFACE,
    SURFACE_ALT,
    TEXT,
    abrir_dialogo,
    boton,
    cerrar_dialogo,
    mostrar_toast,
)


def _tiene_alguna_api_key(config: dict[str, Any] | None) -> bool:
    cfg = config if isinstance(config, dict) else {}
    provs = cfg.get("proveedores") if isinstance(cfg.get("proveedores"), dict) else {}
    if any(str(v or "").strip() for v in provs.values()):
        return True
    for env_k in ("GEMINI_API_KEY", "GROQ_API_KEY", "OPENAI_API_KEY", "MISTRAL_API_KEY"):
        if str(os.environ.get(env_k, "")).strip():
            return True
    return False


def debe_mostrar_onboarding(config: dict[str, Any] | None) -> bool:
    """Muestra el asistente solo la primera vez cuando no hay ninguna API key configurada."""
    cfg = config if isinstance(config, dict) else {}
    if bool(cfg.get("onboarding_completado", False)):
        return False
    return not _tiene_alguna_api_key(cfg)


def _resolver_logo_kira() -> str | None:
    for cand in (
        Path(__file__).resolve().parent.parent.parent / "assets" / "kira_logo.png",
        Path(__file__).resolve().parent.parent / "assets" / "kira_logo.png",
        Path(getattr(sys, "_MEIPASS", "")) / "assets" / "kira_logo.png",
    ):
        if cand.is_file():
            return str(cand)
    return None


def abrir_asistente_bienvenida(
    page: ft.Page,
    config: dict[str, Any],
    guardar_config_fn: Callable[[dict[str, Any]], Any],
    aplicar_perfil_fn: Callable[[str, bool], Any] | None = None,
    log_fn: Callable[[str], Any] | None = None,
) -> ft.AlertDialog:
    """Abre el modal interactivo de bienvenida de 3 pasos (Juego -> API key gratis -> Estilo)."""
    import render_graficos as rg

    estado_w: dict[str, Any] = {
        "paso": 0,
        "perfil": str(config.get("perfil_juego") or "lol").strip().lower(),
    }
    if estado_w["perfil"] not in ("lol", "valorant", "tft", "generico"):
        estado_w["perfil"] = "lol"

    lbl_paso = ft.Text("Paso 1 de 3 · Elegí tu juego principal", size=12, color="#B1A9FF", weight=ft.FontWeight.W_600)

    # --- Paso 1: Selector de juego ---
    juegos_meta = [
        ("lol", "League of Legends", "Logger local + radar de cámara + campeones", ft.Icons.SPORTS_ESPORTS),
        ("valorant", "Valorant", "Picos de audio + Killfeed + avatares de Agentes", ft.Icons.GPS_FIXED),
        ("tft", "Teamfight Tactics (TFT)", "Encuadre al tablero + vocabulario TFT + campeones", ft.Icons.GRID_VIEW),
        ("generico", "Otro juego", "Shooters, variedad o reacciones (sin tocar anti-cheats)", ft.Icons.VIDEOGAME_ASSET),
    ]
    tarjetas_juego: dict[str, ft.Container] = {}

    def _seleccionar_juego(pid: str) -> None:
        estado_w["perfil"] = pid
        for k, card in tarjetas_juego.items():
            sel = k == pid
            card.bgcolor = ft.Colors.with_opacity(0.14, GOLD) if sel else SURFACE_ALT
            card.border = ft.Border.all(1.5 if sel else 1, GOLD if sel else BORDER)
        try:
            page.update()
        except Exception:
            pass

    for pid, titulo_j, desc_j, ico_j in juegos_meta:
        sel0 = pid == estado_w["perfil"]
        c_j = ft.Container(
            bgcolor=ft.Colors.with_opacity(0.14, GOLD) if sel0 else SURFACE_ALT,
            border=ft.Border.all(1.5 if sel0 else 1, GOLD if sel0 else BORDER),
            border_radius=10,
            padding=ft.Padding.symmetric(horizontal=12, vertical=10),
            on_click=lambda _e, p=pid: _seleccionar_juego(p),
            content=ft.Row(
                [
                    ft.Icon(ico_j, size=20, color="#B1A9FF" if sel0 else MUTED),
                    ft.Column(
                        [
                            ft.Text(titulo_j, size=13, weight=ft.FontWeight.W_600, color=TEXT),
                            ft.Text(desc_j, size=11, color=MUTED),
                        ],
                        spacing=2,
                        tight=True,
                        expand=True,
                    ),
                ],
                spacing=10,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )
        tarjetas_juego[pid] = c_j

    vista_paso_1 = ft.Column(
        [
            ft.Text("Podés cambiar de juego en 1 clic en cualquier momento desde la barra superior.", size=12, color=MUTED),
            *tarjetas_juego.values(),
        ],
        spacing=8,
        tight=True,
    )

    # --- Paso 2: API key gratis (BYOK) ---
    provs_ini = config.get("proveedores") if isinstance(config.get("proveedores"), dict) else {}
    tf_groq = ft.TextField(
        label="API Key de Groq (gratis y rápida — recomendada)",
        value=str(provs_ini.get("groq") or ""),
        password=True,
        can_reveal_password=True,
        dense=True,
        filled=True,
        fill_color=SURFACE_ALT,
        border_radius=9,
    )
    tf_gemini = ft.TextField(
        label="API Key de Google Gemini (opcional / respaldo gratis)",
        value=str(provs_ini.get("gemini") or ""),
        password=True,
        can_reveal_password=True,
        dense=True,
        filled=True,
        fill_color=SURFACE_ALT,
        border_radius=9,
    )

    def _abrir_url_seguro(url: str) -> None:
        try:
            webbrowser.open(url)
        except Exception:
            pass

    vista_paso_2 = ft.Column(
        [
            ft.Text(
                "Kira Clips corre 100% local y gratis usando tu propia clave gratuita de IA. Pegá al menos una (o saltá este paso y cargala luego en Configuración).",
                size=12,
                color=MUTED,
            ),
            tf_groq,
            tf_gemini,
            ft.Row(
                [
                    ft.OutlinedButton(
                        content="Obtener clave Groq gratis",
                        icon=ft.Icons.OPEN_IN_NEW,
                        on_click=lambda _e: _abrir_url_seguro("https://console.groq.com/keys"),
                    ),
                    ft.OutlinedButton(
                        content="Obtener clave Gemini gratis",
                        icon=ft.Icons.OPEN_IN_NEW,
                        on_click=lambda _e: _abrir_url_seguro("https://aistudio.google.com/apikey"),
                    ),
                ],
                spacing=8,
                wrap=True,
            ),
        ],
        spacing=10,
        tight=True,
    )

    # --- Paso 3: Estilo visual con vista previa en vivo ---
    est_ini = rg.obtener_estilo_texto_activo(config)
    dd_fuente_w = ft.Dropdown(
        label="Fuente",
        value=est_ini["fuente"] if est_ini["fuente"] != "custom" else "montserrat",
        options=[
            ft.DropdownOption(key=k, text=lbl)
            for k, lbl in rg.listar_fuentes_texto()
            if k != "custom"
        ],
        width=235,
        dense=True,
    )
    dd_estilo_w = ft.Dropdown(
        label="Estilo de texto",
        value=est_ini["estilo_tarjeta"],
        options=[ft.DropdownOption(key=k, text=lbl) for k, lbl in rg.listar_estilos_tarjeta()],
        width=250,
        dense=True,
    )
    img_prev_w = ft.Image(src="", width=470, height=250, fit=ft.BoxFit.CONTAIN, border_radius=10)

    def _refrescar_prev_w(_e=None) -> None:
        if _e is not None:
            ctrl_e = getattr(_e, "control", None)
            data_e = getattr(_e, "data", None)
            if ctrl_e in (dd_fuente_w, dd_estilo_w) and data_e:
                try:
                    ctrl_e.value = str(data_e)
                except Exception:
                    pass
        est_now = rg.normalizar_estilo_texto({
            **est_ini,
            "fuente": dd_fuente_w.value,
            "estilo_tarjeta": dd_estilo_w.value,
        })
        try:
            b64 = rg.generar_preview_estilo_texto_base64(est_now)
            if b64:
                img_prev_w.src = f"data:image/png;base64,{b64}"
        except Exception:
            pass
        try:
            page.update()
        except Exception:
            pass

    dd_fuente_w.on_select = _refrescar_prev_w
    dd_estilo_w.on_select = _refrescar_prev_w
    _refrescar_prev_w()

    vista_paso_3 = ft.Column(
        [
            ft.Text("Así se verán tus ganchos y subtítulos. Después podés personalizar tamaño, colores y logo en Configuración.", size=12, color=MUTED),
            ft.Row([dd_fuente_w, dd_estilo_w], spacing=10, wrap=True),
            ft.Container(
                bgcolor="#07070B",
                border=ft.Border.all(1, BORDER),
                border_radius=10,
                padding=6,
                alignment=ft.Alignment.CENTER,
                content=img_prev_w,
            ),
        ],
        spacing=10,
        tight=True,
    )

    vistas_w = [vista_paso_1, vista_paso_2, vista_paso_3]
    titulos_paso = [
        "Paso 1 de 3 · Elegí tu juego principal",
        "Paso 2 de 3 · Conectá tu IA gratis",
        "Paso 3 de 3 · Estilo de tus clips",
    ]
    cuerpo_w = ft.Container(width=510, content=vista_paso_1)

    def _saltar(_e=None) -> None:
        config["onboarding_completado"] = True
        try:
            import updater as _upd_ob
            config["ultima_version_vista"] = str(getattr(_upd_ob, "APP_VERSION", "") or "").strip()
        except Exception:
            pass
        try:
            guardar_config_fn(config)
        except Exception:
            pass
        cerrar_dialogo(dlg, page)

    def _finalizar(_e=None) -> None:
        pid = estado_w["perfil"]
        config["perfil_juego"] = pid
        provs = dict(config.get("proveedores") or {}) if isinstance(config.get("proveedores"), dict) else {}
        if (tf_groq.value or "").strip():
            provs["groq"] = (tf_groq.value or "").strip()
        if (tf_gemini.value or "").strip():
            provs["gemini"] = (tf_gemini.value or "").strip()
        config["proveedores"] = provs
        est_final = rg.normalizar_estilo_texto({
            **rg.obtener_estilo_texto_activo(config),
            "fuente": dd_fuente_w.value,
            "estilo_tarjeta": dd_estilo_w.value,
        })
        config["estilo_texto"] = est_final
        config["onboarding_completado"] = True
        try:
            import updater as _upd_ob
            config["ultima_version_vista"] = str(getattr(_upd_ob, "APP_VERSION", "") or "").strip()
        except Exception:
            pass
        try:
            guardar_config_fn(config)
        except Exception:
            pass
        if callable(aplicar_perfil_fn):
            try:
                aplicar_perfil_fn(pid, False)
            except Exception:
                pass
        if callable(log_fn):
            try:
                log_fn(f"[BIENVENIDA] Configuración inicial guardada (perfil={pid}, fuente={est_final['fuente']}).")
            except Exception:
                pass
        cerrar_dialogo(dlg, page)
        mostrar_toast("¡Listo! Ya podés procesar tu primer VOD en Kira Clips.", page=page)

    btn_atras = ft.TextButton(content="Atrás", visible=False)
    btn_sig = ft.Button(
        content="Siguiente",
        bgcolor=PRIMARY_BTN_BG,
        color=PRIMARY_BTN_TEXT,
        style=ft.ButtonStyle(shape=ft.RoundedRectangleBorder(radius=9), elevation=0),
    )

    def _ir_paso_w(nuevo: int) -> None:
        p = max(0, min(2, nuevo))
        estado_w["paso"] = p
        cuerpo_w.content = vistas_w[p]
        lbl_paso.value = titulos_paso[p]
        btn_atras.visible = p > 0
        btn_sig.content = "Empezar a usar Kira Clips" if p == 2 else "Siguiente"
        try:
            page.update()
        except Exception:
            pass

    btn_atras.on_click = lambda _e: _ir_paso_w(estado_w["paso"] - 1)
    btn_sig.on_click = lambda _e: (_finalizar() if estado_w["paso"] == 2 else _ir_paso_w(estado_w["paso"] + 1))

    logo_p = _resolver_logo_kira()
    icono_hdr: ft.Control = (
        ft.Image(src=logo_p, width=28, height=28, border_radius=7)
        if logo_p
        else ft.Icon(ft.Icons.AUTO_AWESOME, size=24, color=GOLD)
    )

    dlg = ft.AlertDialog(
        modal=True,
        bgcolor=SURFACE,
        title=ft.Column(
            [
                ft.Row(
                    [icono_hdr, ft.Text("Bienvenido a Kira Clips", size=17, weight=ft.FontWeight.BOLD, color=TEXT)],
                    spacing=10,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                lbl_paso,
            ],
            spacing=4,
            tight=True,
        ),
        content=cuerpo_w,
        actions=[
            ft.TextButton(content="Saltar por ahora", style=ft.ButtonStyle(color=MUTED), on_click=_saltar),
            btn_atras,
            btn_sig,
        ],
        actions_alignment=ft.MainAxisAlignment.END,
    )
    abrir_dialogo(dlg, page)
    return dlg


def debe_mostrar_novedades(config: dict[str, Any] | None, version_actual: str) -> bool:
    """Devuelve True solo una vez por cada versión nueva instalada."""
    ver = str(version_actual or "").strip().lstrip("vV")
    if not ver:
        return False
    cfg = config if isinstance(config, dict) else {}
    vista = str(cfg.get("ultima_version_vista") or "").strip().lstrip("vV")
    return vista != ver


def abrir_dialogo_novedades(
    page: ft.Page,
    config: dict[str, Any],
    version_actual: str,
    guardar_config_fn: Callable[[dict[str, Any]], Any],
) -> ft.AlertDialog:
    """Muestra un modal de Novedades estilo patch notes (banner + NUEVAS + CORREGIDO)."""
    ver = str(version_actual or "").strip().lstrip("vV")
    try:
        import updater as _upd_nov
        notas = _upd_nov.obtener_notas_patch(ver)
    except Exception:
        notas = {
            "version": ver or "4.6.1",
            "fecha": "",
            "nuevas": [("Mejoras generales.", "Nuevos ajustes visuales y de rendimiento en Kira Clips.")],
            "corregido": [],
            "url_releases": "https://github.com/dylangig/kira-clips/releases",
        }

    ver_mostrar = str(notas.get("version") or ver or "4.6.1")
    fecha_txt = str(notas.get("fecha") or "").strip()
    nuevas = list(notas.get("nuevas") or [])
    corregido = list(notas.get("corregido") or [])
    url_releases = str(notas.get("url_releases") or "https://github.com/dylangig/kira-clips/releases")

    def _cerrar_y_marcar(_e=None) -> None:
        if ver:
            config["ultima_version_vista"] = ver
            try:
                guardar_config_fn(config)
            except Exception:
                pass
        cerrar_dialogo(dlg, page)

    def _abrir_todos_los_cambios(_e=None) -> None:
        try:
            webbrowser.open(url_releases)
        except Exception:
            pass

    def _bloque_seccion(titulo_sec: str, color_sec: str, items: list[tuple[str, str]]) -> list[ft.Control]:
        if not items:
            return []
        controles: list[ft.Control] = [
            ft.Row(
                [
                    ft.Text(
                        titulo_sec,
                        size=11.5,
                        weight=ft.FontWeight.BOLD,
                        color=color_sec,
                    ),
                    ft.Container(
                        expand=True,
                        height=1,
                        bgcolor=ft.Colors.with_opacity(0.28, color_sec),
                    ),
                ],
                spacing=10,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            )
        ]
        for tit, desc in items:
            spans: list[ft.TextSpan] = [
                ft.TextSpan("•  ", style=ft.TextStyle(color=TEXT, weight=ft.FontWeight.BOLD)),
            ]
            if str(tit or "").strip():
                spans.append(
                    ft.TextSpan(
                        str(tit).strip() + " ",
                        style=ft.TextStyle(color="#FFFFFF", weight=ft.FontWeight.BOLD),
                    )
                )
            if str(desc or "").strip():
                spans.append(
                    ft.TextSpan(
                        str(desc).strip(),
                        style=ft.TextStyle(color="#D4D4DC", weight=ft.FontWeight.W_400),
                    )
                )
            controles.append(
                ft.Container(
                    padding=ft.Padding.only(left=4),
                    content=ft.Text(spans=spans, size=12.8),
                )
            )
        return controles

    logo_p = _resolver_logo_kira()
    logo_banner: ft.Control = ft.Icon(ft.Icons.BOLT_ROUNDED, size=44, color="#FFFFFF")
    if logo_p:
        try:
            import base64 as _b64_nov
            b64_logo = _b64_nov.b64encode(Path(logo_p).read_bytes()).decode("ascii")
            logo_banner = ft.Image(
                src=f"data:image/png;base64,{b64_logo}",
                width=50,
                height=50,
                border_radius=12,
                fit=ft.BoxFit.CONTAIN,
            )
        except Exception:
            logo_banner = ft.Image(src=logo_p, width=50, height=50, border_radius=12)

    banner_hero = ft.Container(
        height=110,
        border_radius=12,
        clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
        gradient=ft.LinearGradient(
            begin=ft.Alignment(-1.0, -0.6),
            end=ft.Alignment(1.0, 0.8),
            colors=["#5865F2", "#6C6CE0", "#4E56D8"],
        ),
        content=ft.Stack(
            [
                # Aros decorativos sutiles al estilo Discord
                ft.Container(
                    width=140,
                    height=140,
                    border_radius=70,
                    left=-38,
                    top=18,
                    border=ft.Border.all(14, ft.Colors.with_opacity(0.10, "#FFFFFF")),
                ),
                ft.Container(
                    width=130,
                    height=130,
                    border_radius=65,
                    right=-26,
                    top=-32,
                    border=ft.Border.all(14, ft.Colors.with_opacity(0.10, "#FFFFFF")),
                ),
                ft.Container(
                    alignment=ft.Alignment.CENTER,
                    content=ft.Row(
                        [
                            logo_banner,
                            ft.Text(
                                ver_mostrar,
                                size=32,
                                weight=ft.FontWeight.BOLD,
                                color="#FFFFFF",
                            ),
                        ],
                        spacing=14,
                        alignment=ft.MainAxisAlignment.CENTER,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                ),
            ]
        ),
    )

    cuerpo_items: list[ft.Control] = [banner_hero]
    if nuevas:
        cuerpo_items.append(ft.Container(height=4))
        cuerpo_items.extend(_bloque_seccion("NUEVAS", GREEN, nuevas))
    if corregido:
        cuerpo_items.append(ft.Container(height=6))
        cuerpo_items.extend(_bloque_seccion("CORREGIDO", "#F87171", corregido))

    dlg = ft.AlertDialog(
        modal=False,
        bgcolor="#181922",
        shape=ft.RoundedRectangleBorder(radius=14),
        title_padding=ft.Padding.only(left=22, right=14, top=18, bottom=8),
        content_padding=ft.Padding.symmetric(horizontal=22, vertical=6),
        actions_padding=ft.Padding.only(left=18, right=22, top=10, bottom=18),
        title=ft.Row(
            [
                ft.Column(
                    [
                        ft.Text("Novedades", size=19, weight=ft.FontWeight.BOLD, color="#FFFFFF"),
                        *(
                            [ft.Text(fecha_txt, size=12.5, color=MUTED)]
                            if fecha_txt
                            else []
                        ),
                    ],
                    spacing=2,
                    tight=True,
                ),
                ft.IconButton(
                    icon=ft.Icons.CLOSE,
                    icon_size=18,
                    icon_color=MUTED,
                    tooltip="Cerrar",
                    on_click=_cerrar_y_marcar,
                ),
            ],
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            vertical_alignment=ft.CrossAxisAlignment.START,
        ),
        content=ft.Container(
            width=450,
            content=ft.Column(
                cuerpo_items,
                spacing=9,
                tight=True,
                scroll=ft.ScrollMode.AUTO,
            ),
        ),
        actions=[
            ft.Row(
                [
                    ft.TextButton(
                        content="Ver todos los cambios",
                        style=ft.ButtonStyle(
                            color="#60A5FA",
                            padding=ft.Padding.symmetric(horizontal=4, vertical=4),
                            text_style=ft.TextStyle(size=12.5, weight=ft.FontWeight.W_500),
                        ),
                        on_click=_abrir_todos_los_cambios,
                    ),
                    ft.Button(
                        content="Entiendo",
                        bgcolor="#5865F2",
                        color="#FFFFFF",
                        height=38,
                        style=ft.ButtonStyle(
                            shape=ft.RoundedRectangleBorder(radius=8),
                            padding=ft.Padding.symmetric(horizontal=20, vertical=8),
                            elevation=0,
                            text_style=ft.TextStyle(size=13, weight=ft.FontWeight.W_600),
                        ),
                        on_click=_cerrar_y_marcar,
                    ),
                ],
                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            )
        ],
        on_dismiss=_cerrar_y_marcar,
    )
    abrir_dialogo(dlg, page)
    return dlg


__all__ = [
    "abrir_asistente_bienvenida",
    "abrir_dialogo_novedades",
    "debe_mostrar_novedades",
    "debe_mostrar_onboarding",
]
