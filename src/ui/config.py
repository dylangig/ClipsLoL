"""ui/config.py — Vista Configuración (Proveedores de IA, Parámetros de corte, Encuadre y overlay, Avanzado)."""

import base64
import copy
import io
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

import flet as ft

from ui.tema import (
    AMBER,
    BG,
    BORDER,
    CONSOLA_BG,
    GOLD,
    GREEN,
    MUTED,
    RED,
    SURFACE,
    SURFACE_ALT,
    TEXT,
    abrir_dialogo,
    boton,
    campo,
    cerrar_dialogo,
    mostrar_toast,
    subtitulo,
    tarjeta,
    titulo_seccion,
)


def parsear_max_clips_por_vod(raw, fallback: int = 20) -> tuple[int | None, str | None]:
    """Valida y parsea el campo 'Máximo de clips por VOD'.

    - Vacío o None -> usa ``fallback`` (por defecto 20).
    - Entero negativo -> devuelve ``0`` (sin límite).
    - Entero >= 0 -> devuelve ese entero.
    - No entero (texto, decimal, bool) -> devuelve ``(None, mensaje_error)``.
    """
    if raw is None:
        return int(fallback), None
    if isinstance(raw, bool):
        return None, "Máximo de clips por VOD debe ser un número entero (0 = sin límite)."
    texto = str(raw).strip()
    if texto == "":
        return int(fallback), None
    if not re.fullmatch(r"[+-]?\d+", texto):
        return None, "Máximo de clips por VOD debe ser un número entero (0 = sin límite)."
    val = int(texto)
    return (0 if val < 0 else val), None


def construir_vista_config(ctx: dict) -> dict:
    """Construye la vista de Configuración y devuelve controles/callbacks compartidos."""
    page = ctx["page"]
    config = ctx["config"]
    main_mod = ctx.get("main_mod")
    updater = ctx.get("updater")
    cargar_config_fn = ctx["cargar_config"]
    guardar_config_fn = ctx["guardar_config"]
    aplicar_perfil_retencion_fn = ctx["aplicar_perfil_retencion"]
    limpiar_respaldos_recorte_fn = ctx["limpiar_respaldos_recorte"]
    abrir_en_explorador_fn = ctx["abrir_en_explorador"]
    base_dir_fn = ctx["base_dir_fn"]
    clips_dir_fn = ctx["clips_dir_fn"]
    eventos_dir_fn = ctx["eventos_dir_fn"]
    log_fn = ctx["log_fn"]
    dispatch_ui_fn = ctx["dispatch_ui_fn"]
    ir_a_fn = ctx["ir_a_fn"]
    idx_config = ctx["idx_config"]
    ControladorDiagramaEncuadre = ctx["ControladorDiagramaEncuadre"]
    generar_imagen_ref_lol_base64 = ctx["generar_imagen_ref_lol_base64"]
    renderizar_preview_encuadre_base64 = ctx["renderizar_preview_encuadre_base64"]
    seleccionar_imagen_nativa_windows = ctx["seleccionar_imagen_nativa_windows"]
    notificar_escritorio_fn = ctx.get("notificar_escritorio")

    campos_proveedor: dict[str, ft.TextField] = {}
    etiquetas = {
        "gemini": "Google Gemini — API Key",
        "cloudflare_account": "Cloudflare — Account ID",
        "cloudflare_token": "Cloudflare — API Token",
        "cohere": "Cohere — API Key",
        "groq": "Groq — API Key",
        "sambanova": "SambaNova — API Key",
        "nvidia": "NVIDIA — API Key",
        "mistral": "Mistral — API Key",
        "openrouter": "OpenRouter — API Key",
    }
    for clave, etiqueta in etiquetas.items():
        campos_proveedor[clave] = campo(
            etiqueta,
            value=config["proveedores"].get(clave, ""),
            password=True,
            can_reveal_password=True,
            expand=True,
        )

    score_slider = ft.Slider(
        min=1,
        max=10,
        divisions=18,
        value=float(config.get("score_minimo", 6.5)),
        label="{value}",
        active_color=GOLD,
        inactive_color=BORDER,
        thumb_color=GOLD,
    )
    separacion_slider = ft.Slider(
        min=5,
        max=120,
        divisions=23,
        value=float(config.get("separacion_minima", 25.0)),
        label="{value} s",
        active_color=GOLD,
        inactive_color=BORDER,
        thumb_color=GOLD,
    )
    modo_dropdown = ft.Dropdown(
        label="Modo de análisis sin datos de partida",
        value=config.get("modo_analisis", "candidatos"),
        filled=True,
        fill_color=SURFACE_ALT,
        border={
            ft.ControlState.DEFAULT: ft.OutlineInputBorder(
                border_radius=12, side=ft.BorderSide(1, BORDER)
            ),
            ft.ControlState.FOCUSED: ft.OutlineInputBorder(
                border_radius=12, side=ft.BorderSide(1.5, GOLD)
            ),
        },
        text_size=13,
        label_style=ft.TextStyle(size=12, color=MUTED),
        options=[
            ft.DropdownOption(key="candidatos", text="Candidatos (rápido y barato)"),
            ft.DropdownOption(key="completo", text="Completo (toda la transcripción)"),
        ],
        expand=True,
    )
    vision_switch = ft.Switch(
        label="Verificar jugadas con visión",
        value=bool(config.get("vision", True)),
        active_color=GOLD,
        active_track_color=ft.Colors.with_opacity(0.4, GOLD),
    )
    max_clips_field = campo(
        "Máx. clips por VOD",
        value=str(config.get("max_clips_por_vod", 20)),
        width=185,
    )
    max_clips_ayuda = ft.Text("0 = sin límite", size=11, color=MUTED)
    perfil_juego_dropdown = ft.Dropdown(
        label="Perfil de juego",
        value=str(config.get("perfil_juego", "lol") or "lol"),
        filled=True,
        fill_color=SURFACE_ALT,
        border={
            ft.ControlState.DEFAULT: ft.OutlineInputBorder(
                border_radius=12, side=ft.BorderSide(1, BORDER)
            ),
            ft.ControlState.FOCUSED: ft.OutlineInputBorder(
                border_radius=12, side=ft.BorderSide(1.5, GOLD)
            ),
        },
        text_size=13,
        label_style=ft.TextStyle(size=12, color=MUTED),
        options=[
            ft.DropdownOption(key="lol", text="League of Legends"),
            ft.DropdownOption(key="valorant", text="Valorant"),
            ft.DropdownOption(key="generico", text="Otro juego (genérico)"),
        ],
        width=260,
    )
    campeon_manual_field = campo(
        "Campeón manual (opcional)",
        value=str(config.get("campeon_manual", "") or ""),
        width=260,
    )
    quemar_gancho_switch = ft.Switch(
        label="Quemar gancho video",
        value=bool(config.get("quemar_gancho_video", True)),
        active_color=GOLD,
        active_track_color=ft.Colors.with_opacity(0.4, GOLD),
    )
    quemar_cta_switch = ft.Switch(
        label="Quemar CTA cierre",
        value=bool(config.get("quemar_cta_cierre", True)),
        active_color=GOLD,
        active_track_color=ft.Colors.with_opacity(0.4, GOLD),
    )
    modo_margen_manual_switch = ft.Switch(
        label="Modo margen manual (exportar limpio sin textos para recortar primero)",
        value=bool(config.get("modo_margen_manual", False)),
        active_color=GOLD,
        active_track_color=ft.Colors.with_opacity(0.4, GOLD),
    )

    _quemar_previo = {
        "gancho": True if bool(config.get("modo_margen_manual", False)) and not bool(config.get("quemar_gancho_video", True)) else bool(config.get("quemar_gancho_video", True)),
        "cta": True if bool(config.get("modo_margen_manual", False)) and not bool(config.get("quemar_cta_cierre", True)) else bool(config.get("quemar_cta_cierre", True)),
    }
    lbl_margen_bloqueo = ft.Row(
        [
            ft.Icon(ft.Icons.INFO_OUTLINE, size=14, color=AMBER),
            ft.Text("Desactivado por el modo margen manual.", size=11.5, color=AMBER),
        ],
        spacing=6,
        visible=False,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
    )
    fila_quemar_textos = ft.Row(
        [quemar_gancho_switch, quemar_cta_switch],
        spacing=10,
        opacity=1.0,
    )

    def _sincronizar_margen_manual(actualizar_ui: bool = True, desde_toggle: bool = False) -> None:
        activo = bool(modo_margen_manual_switch.value)
        if activo:
            if desde_toggle:
                _quemar_previo["gancho"] = bool(quemar_gancho_switch.value)
                _quemar_previo["cta"] = bool(quemar_cta_switch.value)
            quemar_gancho_switch.disabled = True
            quemar_cta_switch.disabled = True
            quemar_gancho_switch.value = False
            quemar_cta_switch.value = False
            fila_quemar_textos.opacity = 0.42
            lbl_margen_bloqueo.visible = True
            tip = "Desactivado por el modo margen manual (exporta limpio sin textos)."
            quemar_gancho_switch.tooltip = tip
            quemar_cta_switch.tooltip = tip
        else:
            quemar_gancho_switch.disabled = False
            quemar_cta_switch.disabled = False
            if desde_toggle:
                quemar_gancho_switch.value = bool(_quemar_previo["gancho"])
                quemar_cta_switch.value = bool(_quemar_previo["cta"])
            fila_quemar_textos.opacity = 1.0
            lbl_margen_bloqueo.visible = False
            quemar_gancho_switch.tooltip = None
            quemar_cta_switch.tooltip = None
        if actualizar_ui:
            try:
                page.update()
            except Exception:
                pass

    modo_margen_manual_switch.on_change = lambda _e: _sincronizar_margen_manual(True, desde_toggle=True)
    _sincronizar_margen_manual(False, desde_toggle=False)
    normalizar_audio_switch = ft.Switch(
        label="Normalizar volumen de clips (-14 LUFS para Shorts/TikTok)",
        value=bool(config.get("normalizar_audio_clips", False)),
        active_color=GOLD,
        active_track_color=ft.Colors.with_opacity(0.4, GOLD),
    )
    overlay_habilidades_switch = ft.Switch(
        label="Mostrar habilidades (Q/W/E/R) detectadas del HUD sobre el clip",
        value=bool(config.get("overlay_habilidades", False)),
        active_color=GOLD,
        active_track_color=ft.Colors.with_opacity(0.4, GOLD),
    )
    ab_layout_dropdown = ft.Dropdown(
        label="Variante de diseño A/B",
        value=config.get("ab_layout", "off"),
        filled=True,
        fill_color=SURFACE_ALT,
        border={
            ft.ControlState.DEFAULT: ft.OutlineInputBorder(
                border_radius=12, side=ft.BorderSide(1, BORDER)
            ),
            ft.ControlState.FOCUSED: ft.OutlineInputBorder(
                border_radius=12, side=ft.BorderSide(1.5, GOLD)
            ),
        },
        text_size=13,
        label_style=ft.TextStyle(size=12, color=MUTED),
        options=[
            ft.DropdownOption(key="off", text="off"),
            ft.DropdownOption(key="alternar_por_dia", text="alternar_por_dia"),
        ],
        width=220,
    )
    estado_config = ft.Text("", size=12, color=GREEN)

    def aplicar_perfil_retencion_click(e=None) -> None:
        try:
            aplicar_perfil_retencion_fn(config)
            cfg2 = cargar_config_fn()
            quemar_gancho_switch.value = bool(cfg2.get("quemar_gancho_video", True))
            quemar_cta_switch.value = bool(cfg2.get("quemar_cta_cierre", True))
            ab_layout_dropdown.value = cfg2.get("ab_layout", "off")
            estado_config.value = "Perfil Retención aplicado"
            mostrar_toast("Perfil Retención aplicado", page=page)
        except Exception as ex:
            estado_config.value = f"Error: {ex}"
            log_fn(f"[ERROR] Error aplicando perfil: {ex}")
        try:
            page.update()
        except Exception:
            pass

    def guardar_configuracion(e=None) -> None:
        max_clips_val, max_clips_err = parsear_max_clips_por_vod(max_clips_field.value, fallback=20)
        if max_clips_err is not None:
            try:
                estado_config.value = max_clips_err
            except Exception:
                pass
            mostrar_toast(max_clips_err, tipo="error", page=page)
            try:
                page.update()
            except Exception:
                pass
            return
        max_clips_field.value = str(max_clips_val)
        config["proveedores"] = {k: (v.value or "").strip() for k, v in campos_proveedor.items()}
        config["score_minimo"] = round(float(score_slider.value), 1)
        manual_activo = bool(modo_margen_manual_switch.value)
        config["modo_margen_manual"] = manual_activo
        config["quemar_gancho_video"] = False if manual_activo else bool(quemar_gancho_switch.value)
        config["quemar_cta_cierre"] = False if manual_activo else bool(quemar_cta_switch.value)
        config["normalizar_audio_clips"] = bool(normalizar_audio_switch.value)
        config["overlay_habilidades"] = bool(overlay_habilidades_switch.value)
        config["ab_layout"] = ab_layout_dropdown.value or "off"
        config["separacion_minima"] = round(float(separacion_slider.value), 1)
        config["modo_analisis"] = modo_dropdown.value
        config["vision"] = bool(vision_switch.value)
        config["max_clips_por_vod"] = max_clips_val
        config["perfil_juego"] = str(perfil_juego_dropdown.value or "lol").strip().lower()
        config["campeon_manual"] = str(campeon_manual_field.value or "").strip()
        # Encuadre y overlay
        try:
            config["layout_preset"] = preset_dropdown.value
            config["preset_encuadre"] = preset_dropdown.value
            config["mostrar_camara"] = bool(cam_switch.value)
            config["mostrar_kda"] = bool(kda_switch.value)
            _watermark_to_config()
            config["camara"] = {
                "x": _int_or(cam_x.value, 2), "y": _int_or(cam_y.value, 795),
                "w": _int_or(cam_w.value, 471), "h": _int_or(cam_h.value, 277),
                "ancho": _int_or(cam_w.value, 471), "alto": _int_or(cam_h.value, 277),
                "width": _int_or(cam_w.value, 471), "height": _int_or(cam_h.value, 277),
            }
            config["kda"] = {
                "x": _int_or(kda_x.value, 1535), "y": _int_or(kda_y.value, 4),
                "w": _int_or(kda_w.value, 372), "h": _int_or(kda_h.value, 22),
                "ancho": _int_or(kda_w.value, 372), "alto": _int_or(kda_h.value, 22),
                "width": _int_or(kda_w.value, 372), "height": _int_or(kda_h.value, 22),
            }
            config["estilo_texto"] = _estilo_texto_actual()
            if not isinstance(config.get("layout_presets"), dict):
                config["layout_presets"] = presets_cfg
            try:
                from perfiles_juego import guardar_layout_perfil
                guardar_layout_perfil(config, config.get("perfil_juego"))
            except Exception:
                pass
        except Exception:
            pass
        guardar_config_fn(config)
        try:
            estado_config.value = "Configuración guardada"
        except Exception:
            pass
        log_fn("Configuración guardada en config.json")
        mostrar_toast("Configuración guardada", page=page)
        try:
            unsaved_indicator.visible = False
        except Exception:
            pass
        try:
            page.update()
        except Exception:
            pass

    # Badges de estado por proveedor
    badges_proveedor: dict[str, ft.Text] = {}

    def _badge_texto(clave: str) -> str:
        val = (campos_proveedor[clave].value or "").strip() if clave in campos_proveedor else ""
        return "Cargada" if val else "Vacía"

    def _actualizar_badge(clave: str) -> None:
        if clave in badges_proveedor:
            badges_proveedor[clave].value = _badge_texto(clave)
            badges_proveedor[clave].color = GREEN if (campos_proveedor[clave].value or "").strip() else MUTED
            try:
                page.update()
            except Exception:
                pass

    def _probar_proveedor(clave: str) -> None:
        def _worker():
            try:
                key = (campos_proveedor[clave].value or "").strip()
                if not key:
                    if clave in badges_proveedor:
                        badges_proveedor[clave].value = "Error"
                    mostrar_toast(f"{clave}: key vacía", tipo="error", page=page)
                else:
                    if clave in badges_proveedor:
                        badges_proveedor[clave].value = "OK"
                    mostrar_toast(f"{clave}: OK", page=page)
            except Exception as ex:
                if clave in badges_proveedor:
                    badges_proveedor[clave].value = "Error"
                mostrar_toast(f"{clave}: {ex}", tipo="error", page=page)
            try:
                page.update()
            except Exception:
                pass

        threading.Thread(target=_worker, daemon=True).start()

    def _abrir_link_key(url: str) -> None:
        try:
            import webbrowser as _wb
            _wb.open(url)
        except Exception:
            pass

    def _fila_proveedor(
        clave: str,
        nombre: str,
        orden: int,
        *,
        url_key: str = "",
        recomendada: bool = False,
    ) -> ft.Container:
        campos_proveedor[clave].height = 40
        campos_proveedor[clave].password = True
        campos_proveedor[clave].can_reveal_password = True
        try:
            campos_proveedor[clave].on_change = lambda e, c=clave: _actualizar_badge(c)
        except Exception:
            pass
        badge = ft.Text(_badge_texto(clave), size=11, color=GREEN if (campos_proveedor[clave].value or "").strip() else MUTED)
        badges_proveedor[clave] = badge
        btn_probar = ft.Button(
            content="Probar",
            height=32,
            style=ft.ButtonStyle(shape=ft.RoundedRectangleBorder(radius=8), padding=ft.Padding.symmetric(horizontal=12, vertical=6)),
            on_click=lambda e, c=clave: _probar_proveedor(c),
        )
        controles_fila: list[ft.Control] = [
            ft.Text(str(orden), width=20, size=12, color=MUTED),
            ft.Row(
                [
                    ft.Text(nombre, size=12, color=TEXT, weight=ft.FontWeight.W_600 if recomendada else ft.FontWeight.W_400),
                    *(
                        [
                            ft.Container(
                                bgcolor=ft.Colors.with_opacity(0.16, GOLD),
                                border=ft.Border.all(1, ft.Colors.with_opacity(0.35, GOLD)),
                                border_radius=6,
                                padding=ft.Padding.symmetric(horizontal=6, vertical=2),
                                content=ft.Text("Recomendada", size=10, color="#B1A9FF", weight=ft.FontWeight.W_600),
                            )
                        ]
                        if recomendada
                        else []
                    ),
                ],
                spacing=6,
                width=148,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            campos_proveedor[clave],
            badge,
            btn_probar,
        ]
        if url_key:
            controles_fila.append(
                ft.TextButton(
                    content="Obtener key gratis" if recomendada or clave == "groq" else "Obtener key",
                    icon=ft.Icons.OPEN_IN_NEW,
                    icon_color="#B1A9FF",
                    style=ft.ButtonStyle(
                        color="#B1A9FF",
                        padding=ft.Padding.symmetric(horizontal=8, vertical=4),
                        text_style=ft.TextStyle(size=11.5, weight=ft.FontWeight.W_600),
                    ),
                    on_click=lambda _e, u=url_key: _abrir_link_key(u),
                )
            )
        return ft.Container(
            height=44,
            content=ft.Row(
                controles_fila,
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

    # Proveedores principales (Gemini recomendada + Groq respaldo gratis + Cohere)
    filas_principales = [
        _fila_proveedor("gemini", "Gemini", 1, url_key="https://aistudio.google.com/apikey", recomendada=True),
        _fila_proveedor("groq", "Groq", 2, url_key="https://console.groq.com/keys"),
        _fila_proveedor("cohere", "Cohere", 3, url_key="https://dashboard.cohere.com/api-keys"),
    ]

    # Secundarios agrupados
    fila_cf = ft.Row(
        [campos_proveedor["cloudflare_account"], campos_proveedor["cloudflare_token"]],
        spacing=8,
    )
    for _c in ("cloudflare_account", "cloudflare_token", "sambanova", "nvidia", "mistral", "openrouter"):
        try:
            campos_proveedor[_c].height = 40
        except Exception:
            pass
    filas_secundarias = [
        fila_cf,
        _fila_proveedor("sambanova", "SambaNova", 4),
        _fila_proveedor("nvidia", "NVIDIA", 5),
        _fila_proveedor("mistral", "Mistral", 6),
        _fila_proveedor("openrouter", "OpenRouter", 7),
    ]
    expansion_secundarios = ft.ExpansionTile(
        title=ft.Text("Agregar más proveedores (Cloudflare, SambaNova, NVIDIA, Mistral, OpenRouter)", size=12, color=MUTED),
        expanded=False,
        controls=filas_secundarias,
    )

    tarjeta_proveedores = tarjeta(
        titulo_seccion("Proveedores de IA", ft.Icons.BOLT),
        subtitulo(
            "Con una sola key gratis alcanza para usar Kira Clips. Te recomendamos Google Gemini; "
            "si cargás otra (como Groq), sirve de respaldo automático si la primera llega al límite."
        ),
        *filas_principales,
        expansion_secundarios,
        max_width=940,
    )

    score_label = ft.Text(
        f"Score mínimo de viralidad: {float(score_slider.value):.1f} / 10",
        size=12,
        color=MUTED,
    )
    separacion_label = ft.Text(
        f"Separación mínima entre clips: {int(round(float(separacion_slider.value)))} s",
        size=12,
        color=MUTED,
    )

    def _upd_score_label(e=None):
        try:
            score_label.value = f"Score mínimo de viralidad: {float(score_slider.value):.1f} / 10"
        except Exception:
            pass
        try:
            page.update()
        except Exception:
            pass

    def _upd_sep_label(e=None):
        try:
            separacion_label.value = f"Separación mínima entre clips: {int(round(float(separacion_slider.value)))} s"
        except Exception:
            pass
        try:
            page.update()
        except Exception:
            pass

    try:
        score_slider.on_change = _upd_score_label
    except Exception:
        pass
    try:
        separacion_slider.on_change = _upd_sep_label
    except Exception:
        pass

    max_clips_field.width = 185
    max_clips_field.height = 46
    vision_switch.active_color = GOLD

    btn_perfil_retencion = boton(
        "Aplicar perfil Retención (15-27s)",
        icono=ft.Icons.AUTO_AWESOME,
        on_click=lambda e: aplicar_perfil_retencion_click(),
    )
    tarjeta_parametros = tarjeta(
        titulo_seccion("Parámetros de corte", ft.Icons.TUNE),
        score_label,
        score_slider,
        separacion_label,
        separacion_slider,
        ft.Row(
            [
                modo_dropdown,
                ft.Column([max_clips_field, max_clips_ayuda], spacing=2),
            ],
            spacing=10,
            vertical_alignment=ft.CrossAxisAlignment.START,
        ),
        ft.Row(
            [perfil_juego_dropdown, campeon_manual_field],
            spacing=10,
            wrap=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        vision_switch,
        ft.Column([fila_quemar_textos, lbl_margen_bloqueo], spacing=2, tight=True),
        modo_margen_manual_switch,
        normalizar_audio_switch,
        overlay_habilidades_switch,
        ab_layout_dropdown,
        btn_perfil_retencion,
        max_width=880,
    )

    estado_respaldos = ft.Text("", size=12, color=GREEN)

    def limpiar_respaldos_click(e=None) -> None:
        def confirmar(ev=None) -> None:
            try:
                mb = limpiar_respaldos_recorte_fn()
                estado_respaldos.value = f"{mb:.2f} MB liberados"
                log_fn(f"Respaldos de recorte eliminados: {mb:.2f} MB liberados")
            except Exception as ex:
                estado_respaldos.value = f"Error: {ex}"
                log_fn(f"[ERROR] Error limpiando respaldos: {ex}")
            try:
                dlg.open = False
            except Exception:
                pass
            page.update()

        dlg = ft.AlertDialog(
            title=ft.Text("Limpiar respaldos de recorte"),
            content=ft.Text(
                "¿Eliminar todos los archivos *.orig.mp4 de Clips_Listos y Clips_Para_Publicar?"
            ),
            actions=[
                ft.TextButton(
                    "Cancelar",
                    on_click=lambda ev: (setattr(dlg, "open", False), page.update()),
                ),
                ft.Button(
                    content="Limpiar",
                    bgcolor=RED,
                    color=TEXT,
                    on_click=confirmar,
                ),
            ],
        )
        abrir_dialogo(dlg, page)

    btn_limpiar_respaldos = boton(
        "Limpiar respaldos de recorte (.orig.mp4)",
        icono=ft.Icons.DELETE_SWEEP,
        on_click=lambda e: limpiar_respaldos_click(),
    )
    auto_logger_switch = ft.Switch(
        label="Auto-iniciar logger al abrir Kira Clips",
        value=bool(config.get("auto_iniciar_logger", False)),
        active_color=GOLD,
        active_track_color=ft.Colors.with_opacity(0.4, GOLD),
    )

    def _on_auto_logger(e=None) -> None:
        config["auto_iniciar_logger"] = bool(auto_logger_switch.value)
        try:
            guardar_config_fn(config)
        except Exception:
            pass

    auto_logger_switch.on_change = _on_auto_logger

    tarjeta_respaldos = tarjeta(
        titulo_seccion("Respaldos de recorte", ft.Icons.HISTORY),
        subtitulo("Elimina los archivos *.orig.mp4 generados al recortar clips."),
        ft.Row([btn_limpiar_respaldos, estado_respaldos], spacing=14),
        max_width=880,
    )
    tarjeta_avanzado_general = tarjeta(
        titulo_seccion("Logger y carpetas", ft.Icons.FOLDER_SPECIAL),
        auto_logger_switch,
        ft.Row(
            [
                boton(
                    "Abrir Clips_Listos",
                    icono=ft.Icons.FOLDER_OPEN,
                    on_click=lambda e: (abrir_en_explorador_fn(clips_dir_fn()), page.update()),
                ),
                boton(
                    "Abrir Eventos_LoL",
                    icono=ft.Icons.FOLDER_OPEN,
                    on_click=lambda e: (abrir_en_explorador_fn(eventos_dir_fn()), page.update()),
                ),
            ],
            spacing=10,
            wrap=True,
        ),
        max_width=880,
    )

    # ---------------------------------------------------------- Encuadre y overlay
    # Fusionar siempre DEFAULT_LAYOUT_PRESETS (main.py) con config.layout_presets
    # para que configs antiguos sin la clave carguen todos los presets con coords.
    def _fusionar_presets_layout(cfg):
        base = {}
        try:
            dp = getattr(main_mod, "DEFAULT_LAYOUT_PRESETS", None) if main_mod is not None else None
        except Exception:
            dp = None
        if not isinstance(dp, dict):
            dp = {
                "SoloBoom (Cámara + KDA + Gameplay)": {"mostrar_camara": True, "mostrar_kda": True},
                "Stream Estándar (Cámara + Gameplay)": {"mostrar_camara": True, "mostrar_kda": False},
                "Solo Gameplay + KDA (Sin Cámara)": {"mostrar_camara": False, "mostrar_kda": True},
                "Full Gameplay Vertical (Limpio)": {"mostrar_camara": False, "mostrar_kda": False},
            }
        for k, v in (dp or {}).items():
            base[k] = copy.deepcopy(v) if isinstance(v, dict) else {}
        user = cfg.get("layout_presets") if isinstance(cfg, dict) else None
        if isinstance(user, dict):
            for k, v in user.items():
                if isinstance(v, dict):
                    merged = copy.deepcopy(base.get(k, {}))
                    # merge superficial + profundo para coords
                    for kk, vv in v.items():
                        if isinstance(vv, dict) and isinstance(merged.get(kk), dict):
                            sub = dict(merged[kk])
                            sub.update(vv)
                            merged[kk] = sub
                        else:
                            merged[kk] = copy.deepcopy(vv) if isinstance(vv, (dict, list)) else vv
                    base[k] = merged
                else:
                    base[k] = v
        # asegurar coords base
        _cam_base = {"x": 2, "y": 795, "w": 471, "h": 277, "ancho": 471, "alto": 277, "width": 471, "height": 277}
        _kda_base = {"x": 1535, "y": 4, "w": 372, "h": 22, "ancho": 372, "alto": 22, "width": 372, "height": 22}
        for k, p in list(base.items()):
            if not isinstance(p, dict):
                base[k] = {}
                p = base[k]
            p.setdefault("mostrar_camara", True)
            p.setdefault("mostrar_kda", False)
            if not isinstance(p.get("camara"), dict):
                p["camara"] = dict(_cam_base)
            else:
                for kk, vv in _cam_base.items():
                    p["camara"].setdefault(kk, vv)
            if not isinstance(p.get("kda"), dict):
                p["kda"] = dict(_kda_base)
            else:
                for kk, vv in _kda_base.items():
                    p["kda"].setdefault(kk, vv)
            if not isinstance(p.get("gameplay"), dict):
                p["gameplay"] = {"x": 168, "y": 50, "w": 1728, "h": 972, "ancho": 1728, "alto": 972, "width": 1728, "height": 972}
        return base

    try:
        _presets_fusionados = _fusionar_presets_layout(config)
        config["layout_presets"] = _presets_fusionados
    except Exception:
        if not isinstance(config.get("layout_presets"), dict) or not config.get("layout_presets"):
            config["layout_presets"] = {}
    presets_cfg = config["layout_presets"] if isinstance(config.get("layout_presets"), dict) else {}
    if not presets_cfg:
        presets_cfg = _fusionar_presets_layout({})
        config["layout_presets"] = presets_cfg

    _preset_inicial = config.get("layout_preset") or config.get("preset_encuadre") or "Stream Estándar (Cámara + Gameplay)"
    if _preset_inicial not in presets_cfg and _preset_inicial != "Personalizado":
        _preset_inicial = "Stream Estándar (Cámara + Gameplay)" if "Stream Estándar (Cámara + Gameplay)" in presets_cfg else (list(presets_cfg.keys())[0] if presets_cfg else "Personalizado")
    _preset_inicial = config.get("layout_preset") or config.get("preset_encuadre") or "Stream Estándar (Cámara + Gameplay)"
    if _preset_inicial not in presets_cfg and _preset_inicial != "Personalizado":
        _preset_inicial = "Stream Estándar (Cámara + Gameplay)" if "Stream Estándar (Cámara + Gameplay)" in presets_cfg else (list(presets_cfg.keys())[0] if presets_cfg else "Personalizado")

    preset_dropdown = ft.Dropdown(
        label="Preset de pantalla",
        value=_preset_inicial,
        filled=True,
        fill_color=SURFACE_ALT,
        border={
            ft.ControlState.DEFAULT: ft.OutlineInputBorder(border_radius=12, side=ft.BorderSide(1, BORDER)),
            ft.ControlState.FOCUSED: ft.OutlineInputBorder(border_radius=12, side=ft.BorderSide(1.5, GOLD)),
        },
        text_size=13,
        label_style=ft.TextStyle(size=12, color=MUTED),
        options=[ft.DropdownOption(key=n, text=n) for n in list(presets_cfg.keys())] + [ft.DropdownOption(key="Personalizado", text="Personalizado")],
        expand=True,
    )

    cam_switch = ft.Switch(label="Incluir cámara", value=bool(config.get("mostrar_camara", True)), active_color=GOLD)
    kda_switch = ft.Switch(label="Incluir barra KDA", value=bool(config.get("mostrar_kda", True)), active_color=GOLD)

    def _int_or(v, d=0):
        try:
            return int(float(v))
        except (TypeError, ValueError):
            return d

    _cam0 = config.get("camara") if isinstance(config.get("camara"), dict) else {}
    _kda0 = config.get("kda") if isinstance(config.get("kda"), dict) else {}
    cam_x = campo("X", value=str(_cam0.get("x", 2)), width=80)
    cam_y = campo("Y", value=str(_cam0.get("y", 795)), width=80)
    cam_w = campo("Ancho", value=str(_cam0.get("w", _cam0.get("ancho", 471))), width=90)
    cam_h = campo("Alto", value=str(_cam0.get("h", _cam0.get("alto", 277))), width=90)
    kda_x = campo("X", value=str(_kda0.get("x", 1535)), width=80)
    kda_y = campo("Y", value=str(_kda0.get("y", 4)), width=80)
    kda_w = campo("Ancho", value=str(_kda0.get("w", _kda0.get("ancho", 372))), width=90)
    kda_h = campo("Alto", value=str(_kda0.get("h", _kda0.get("alto", 22))), width=90)
    for _cf in (cam_x, cam_y, cam_w, cam_h, kda_x, kda_y, kda_w, kda_h):
        try:
            _cf.color = TEXT
            _cf.label_style = ft.TextStyle(size=11, color=MUTED, weight=ft.FontWeight.BOLD)
            _cf.fill_color = SURFACE_ALT
            try:
                _cf.border = {
                    ft.ControlState.DEFAULT: ft.OutlineInputBorder(border_radius=8, side=ft.BorderSide(1, BORDER)),
                    ft.ControlState.FOCUSED: ft.OutlineInputBorder(border_radius=8, side=ft.BorderSide(1.5, GOLD)),
                }
            except TypeError:
                _cf.border = ft.OutlineInputBorder(border_radius=8, border_side=ft.BorderSide(1, BORDER))
        except Exception:
            pass

    _personalizado_inicial = (_preset_inicial == "Personalizado")
    for _f in (cam_x, cam_y, cam_w, cam_h, kda_x, kda_y, kda_w, kda_h):
        _f.disabled = not _personalizado_inicial

    def _aplicar_preset_a_campos(nombre):
        if nombre == "Personalizado" or nombre not in presets_cfg:
            return
        p = presets_cfg.get(nombre, {})
        if isinstance(p, dict):
            cam_switch.value = bool(p.get("mostrar_camara", cam_switch.value))
            kda_switch.value = bool(p.get("mostrar_kda", kda_switch.value))
            c = p.get("camara") if isinstance(p.get("camara"), dict) else None
            k = p.get("kda") if isinstance(p.get("kda"), dict) else None
            if c:
                cam_x.value = str(c.get("x", cam_x.value))
                cam_y.value = str(c.get("y", cam_y.value))
                cam_w.value = str(c.get("w", c.get("ancho", cam_w.value)))
                cam_h.value = str(c.get("h", c.get("alto", cam_h.value)))
            if k:
                kda_x.value = str(k.get("x", kda_x.value))
                kda_y.value = str(k.get("y", kda_y.value))
                kda_w.value = str(k.get("w", k.get("ancho", kda_w.value)))
                kda_h.value = str(k.get("h", k.get("alto", kda_h.value)))

    def _ruta_captura_obs_ref() -> Path:
        try:
            import config_utils as _cu
            base_p = Path(_cu.BASE_DIR)
        except Exception:
            base_p = Path(__file__).resolve().parent.parent.parent
        return base_p / "cache_riot" / "captura_obs_ref.png"

    def _imagen_a_b64_640x360(im_obj) -> str:
        from PIL import Image as _I
        resample = getattr(_I, "Resampling", None)
        lanczos = resample.LANCZOS if resample is not None else getattr(_I, "LANCZOS", 1)
        im_r = im_obj.convert("RGB").resize((640, 360), lanczos)
        buf = io.BytesIO()
        im_r.save(buf, format="PNG")
        return base64.b64encode(buf.getvalue()).decode("ascii")

    def _obtener_ref_encuadre_base64() -> str:
        ruta_obs = _ruta_captura_obs_ref()
        if ruta_obs.is_file():
            try:
                from PIL import Image as _I
                with _I.open(ruta_obs) as im_obs:
                    return _imagen_a_b64_640x360(im_obs)
            except Exception:
                pass
        return generar_imagen_ref_lol_base64()

    def _obtener_ref_encuadre_hd_base64() -> str:
        ruta_obs = _ruta_captura_obs_ref()
        if ruta_obs.is_file():
            try:
                return base64.b64encode(ruta_obs.read_bytes()).decode("ascii")
            except Exception:
                pass
        return generar_imagen_ref_lol_base64()

    def _guardar_captura_obs_ref(origen) -> str:
        from PIL import Image as _I
        ruta_obs = _ruta_captura_obs_ref()
        ruta_obs.parent.mkdir(parents=True, exist_ok=True)
        resample = getattr(_I, "Resampling", None)
        lanczos = resample.LANCZOS if resample is not None else getattr(_I, "LANCZOS", 1)
        with _I.open(origen) as im_orig:
            im_hd = im_orig.convert("RGB").resize((1280, 720), lanczos)
            tmp_obs = ruta_obs.with_name(ruta_obs.name + ".tmp")
            im_hd.save(tmp_obs, format="PNG")
            os.replace(tmp_obs, ruta_obs)
            return _imagen_a_b64_640x360(im_hd)

    def _quitar_captura_obs_ref() -> bool:
        ruta_obs = _ruta_captura_obs_ref()
        if ruta_obs.is_file():
            try:
                ruta_obs.unlink(missing_ok=True)
                return True
            except OSError:
                return False
        return False

    def _wm_payload():
        try:
            est_val = str(watermark_estilo.value or config.get("estilo_watermark", "original") or "original")
            plat_val = str(watermark_platform.value or config.get("plataforma_watermark", "Twitch") or "Twitch")
            nom_val = str(watermark_name.value or "")
            sw_val = bool(watermark_switch.value)
        except Exception:
            est_val = str(config.get("estilo_watermark", "original") or "original")
            plat_val = str(config.get("plataforma_watermark", "Twitch") or "Twitch")
            nom_val = str(config.get("nombre_watermark", "") or "")
            sw_val = bool(config.get("mostrar_watermark", True))
        return (sw_val, plat_val, nom_val, est_val, str(config.get("estilo_texto_color_acento") or ""))

    def _cam_layout_payload(override=None):
        src = override if isinstance(override, dict) else config
        try:
            ancho_v = int(round(float(src.get("camara_ancho_salida", 680) or 680)))
        except (TypeError, ValueError):
            ancho_v = 680
        try:
            alto_v = int(round(float(src.get("camara_alto_bloque", 640) or 640)))
        except (TypeError, ValueError):
            alto_v = 640
        raw_bl = src.get("camara_blur_fondo")
        try:
            blur_v = 8 if raw_bl is None else int(round(float(raw_bl)))
        except (TypeError, ValueError):
            blur_v = 8
        kda_pos_raw = str(src.get("kda_posicion") or "debajo_camara").strip().lower()
        kda_pos_v = kda_pos_raw if kda_pos_raw in ("debajo_camara", "en_corte", "abajo_corte") else "debajo_camara"
        return {
            "camara_ancho_salida": max(540, min(1080, ancho_v)),
            "camara_alto_bloque": max(420, min(860, alto_v)),
            "camara_blur_fondo": max(0, min(12, blur_v)),
            "kda_posicion": kda_pos_v,
        }

    def _actualizar_preview_encuadre():
        try:
            def _d3(v, d=0):
                try:
                    return int(round(float(v) / 3.0))
                except (TypeError, ValueError):
                    return d
            cam = _cam_dict()
            kda = _kda_dict()
            gp = config.get("gameplay") if isinstance(config.get("gameplay"), dict) else {"x": 96, "y": 50, "w": 1728, "h": 972}
            boxes = {
                "cam": {"left": _d3(cam.get("x", 2)), "top": _d3(cam.get("y", 795)),
                        "width": _d3(cam.get("w", cam.get("ancho", 471))), "height": _d3(cam.get("h", cam.get("alto", 277)))},
                "kda": {"left": _d3(kda.get("x", 1535)), "top": _d3(kda.get("y", 4)),
                        "width": _d3(kda.get("w", kda.get("ancho", 372))), "height": _d3(kda.get("h", kda.get("alto", 22)))},
                "gp": {"left": _d3(gp.get("x", 96)), "top": _d3(gp.get("y", 50)),
                       "width": _d3(gp.get("w", gp.get("ancho", 1728))), "height": _d3(gp.get("h", gp.get("alto", 972)))},
            }
            src_b64 = _obtener_ref_encuadre_hd_base64()
            b64 = renderizar_preview_encuadre_base64(
                src_b64, boxes, bool(cam_switch.value), bool(kda_switch.value),
                _wm_payload(), (270, 480), cam_layout=_cam_layout_payload(),
            )
            if b64:
                try:
                    preview_img_control.src = base64.b64decode(b64)
                    preview_img_control.update()
                except Exception:
                    pass
        except Exception:
            pass
        try:
            page.update()
        except Exception:
            pass

    def _on_preset_change(e=None):
        val_ev = None
        if e is not None:
            val_ev = getattr(e, "data", None) or getattr(getattr(e, "control", None), "value", None)
        nombre = str(val_ev or preset_dropdown.value or "Personalizado")
        preset_dropdown.value = nombre
        config["layout_preset"] = nombre
        config["preset_encuadre"] = nombre
        _aplicar_preset_a_campos(nombre)
        editable = (nombre == "Personalizado")
        for _f in (cam_x, cam_y, cam_w, cam_h, kda_x, kda_y, kda_w, kda_h):
            _f.disabled = not editable
        _actualizar_preview_encuadre()
        try:
            marcar_cambios_sin_guardar()
        except Exception:
            pass
        try:
            page.update()
        except Exception:
            pass

    preset_dropdown.on_select = _on_preset_change
    try:
        preset_dropdown.on_change = _on_preset_change
    except Exception:
        pass

    def _on_toggle_change(e=None):
        config["layout_preset"] = "Personalizado"
        preset_dropdown.value = "Personalizado"
        for _f in (cam_x, cam_y, cam_w, cam_h, kda_x, kda_y, kda_w, kda_h):
            _f.disabled = False
        _actualizar_preview_encuadre()
        try:
            page.update()
        except Exception:
            pass

    cam_switch.on_change = _on_toggle_change
    kda_switch.on_change = _on_toggle_change

    # preview en vivo al editar coordenadas
    def _on_coord_change(e=None):
        _actualizar_preview_encuadre()

    for _f in (cam_x, cam_y, cam_w, cam_h, kda_x, kda_y, kda_w, kda_h):
        try:
            _f.on_change = _on_coord_change
        except Exception:
            pass

    def _cam_dict():
        return {"x": _int_or(cam_x.value, 2), "y": _int_or(cam_y.value, 795),
                "w": _int_or(cam_w.value, 471), "h": _int_or(cam_h.value, 277),
                "ancho": _int_or(cam_w.value, 471), "alto": _int_or(cam_h.value, 277),
                "width": _int_or(cam_w.value, 471), "height": _int_or(cam_h.value, 277)}

    def _kda_dict():
        return {"x": _int_or(kda_x.value, 1535), "y": _int_or(kda_y.value, 4),
                "w": _int_or(kda_w.value, 372), "h": _int_or(kda_h.value, 22),
                "ancho": _int_or(kda_w.value, 372), "alto": _int_or(kda_h.value, 22),
                "width": _int_or(kda_w.value, 372), "height": _int_or(kda_h.value, 22)}

    # --- Controles de marca de agua ---
    watermark_switch = ft.Switch(
        label="Mostrar marca de agua",
        value=bool(config.get("mostrar_watermark", True)),
        active_color=GOLD,
    )
    watermark_platform = ft.Dropdown(
        label="Plataforma",
        width=155,
        dense=True,
        options=[ft.DropdownOption(k) for k in ("Twitch", "Kick", "YouTube", "TikTok", "Sin icono")],
        value=str(config.get("plataforma_watermark", "Twitch") or "Twitch"),
    )
    watermark_name = campo(
        "Usuario / Canal",
        value=str(config.get("nombre_watermark", "") or ""),
        width=210,
    )
    import render_graficos as _rg_wm_init
    watermark_estilo = ft.Dropdown(
        label="Estilo del logo / marca",
        width=320,
        dense=True,
        options=[ft.DropdownOption(k, lbl) for k, lbl in _rg_wm_init.listar_estilos_watermark()],
        value=_rg_wm_init.obtener_estilo_watermark_activo(config),
    )

    def _watermark_to_config():
        try:
            config["mostrar_watermark"] = bool(watermark_switch.value)
            config["plataforma_watermark"] = str(watermark_platform.value or "Twitch")
            config["nombre_watermark"] = str(watermark_name.value or "")
            config["estilo_watermark"] = str(watermark_estilo.value or "original")
        except Exception:
            pass

    _PLAT_VALIDAS_WM = {"Twitch", "Kick", "YouTube", "TikTok", "Sin icono"}
    _ESTILOS_VALIDOS_WM = {k for k, _lbl in _rg_wm_init.listar_estilos_watermark()}

    def _on_watermark_change(e=None):
        if e is not None and getattr(e, "control", None) is watermark_platform:
            val_ev = getattr(e, "data", None)
            if val_ev in _PLAT_VALIDAS_WM:
                watermark_platform.value = str(val_ev)
            elif getattr(watermark_platform, "value", None) in _PLAT_VALIDAS_WM:
                watermark_platform.value = str(watermark_platform.value)
        if e is not None and getattr(e, "control", None) is watermark_estilo:
            val_ev = getattr(e, "data", None)
            if val_ev in _ESTILOS_VALIDOS_WM:
                watermark_estilo.value = str(val_ev)
            elif getattr(watermark_estilo, "value", None) in _ESTILOS_VALIDOS_WM:
                watermark_estilo.value = str(watermark_estilo.value)
        _watermark_to_config()
        _actualizar_preview_encuadre()
        try:
            _actualizar_preview_estilo_texto()
        except Exception:
            pass
        try:
            marcar_cambios_sin_guardar()
        except Exception:
            pass

    for _c in (watermark_switch, watermark_platform, watermark_name, watermark_estilo):
        try:
            _c.on_change = _on_watermark_change
        except Exception:
            pass
        if hasattr(_c, "on_select"):
            try:
                _c.on_select = _on_watermark_change
            except Exception:
                pass

    # Vista previa en vivo (miniatura)
    def _d3_init(v, d=0):
        try:
            return int(round(float(v) / 3.0))
        except (TypeError, ValueError):
            return d

    _cam0 = config.get("camara") if isinstance(config.get("camara"), dict) else {}
    _kda0 = config.get("kda") if isinstance(config.get("kda"), dict) else {}
    _gp0 = config.get("gameplay") if isinstance(config.get("gameplay"), dict) else {"x": 96, "y": 50, "w": 1728, "h": 972}
    _boxes_init = {
        "cam": {"left": _d3_init(_cam0.get("x", 2)), "top": _d3_init(_cam0.get("y", 795)),
                "width": _d3_init(_cam0.get("w", _cam0.get("ancho", 471))), "height": _d3_init(_cam0.get("h", _cam0.get("alto", 277)))},
        "kda": {"left": _d3_init(_kda0.get("x", 1535)), "top": _d3_init(_kda0.get("y", 4)),
                "width": _d3_init(_kda0.get("w", _kda0.get("ancho", 372))), "height": _d3_init(_kda0.get("h", _kda0.get("alto", 22)))},
        "gp": {"left": _d3_init(_gp0.get("x", 96)), "top": _d3_init(_gp0.get("y", 50)),
               "width": _d3_init(_gp0.get("w", _gp0.get("ancho", 1728))), "height": _d3_init(_gp0.get("h", _gp0.get("alto", 972)))},
    }
    _b64_init = renderizar_preview_encuadre_base64(
        _obtener_ref_encuadre_hd_base64(),
        _boxes_init,
        bool(config.get("mostrar_camara", True)),
        bool(config.get("mostrar_kda", True)),
        _wm_payload(),
        (270, 480),
        cam_layout=_cam_layout_payload(),
    )
    preview_img_control = ft.Image(
        src=(base64.b64decode(_b64_init) if _b64_init else b""),
        width=186,
        height=330,
        fit=ft.BoxFit.CONTAIN,
    )

    def guardar_preset_click(e=None):
        nombre_actual = preset_dropdown.value or "Personalizado"
        if nombre_actual != "Personalizado":
            nombre = nombre_actual
        else:
            nombre = "Personalizado"
        # Pedir nombre mediante dialogo
        campo_nombre = campo("Nombre del preset", value=(nombre if nombre != "Personalizado" else ""), expand=True)

        def confirmar(ev=None):
            nom = (campo_nombre.value or "").strip() or nombre_actual
            if nom == "Personalizado":
                nom = "Preset personalizado"
            presets_cfg[nom] = {
                "mostrar_camara": bool(cam_switch.value),
                "mostrar_kda": bool(kda_switch.value),
                "camara": _cam_dict(),
                "kda": _kda_dict(),
            }
            config["layout_presets"] = presets_cfg
            config["layout_preset"] = nom
            preset_dropdown.options = [ft.DropdownOption(key=n, text=n) for n in list(presets_cfg.keys())] + [ft.DropdownOption(key="Personalizado", text="Personalizado")]
            preset_dropdown.value = nom
            guardar_config_fn(config)
            try:
                dlg.open = False
            except Exception:
                pass
            page.update()

        dlg = ft.AlertDialog(
            title=ft.Text("Guardar preset"),
            content=ft.Column([ft.Text("Nombre del preset", size=12, color=MUTED), campo_nombre], spacing=8, tight=True),
            actions=[
                ft.TextButton("Cancelar", on_click=lambda ev: cerrar_dialogo(dlg, page)),
                ft.Button(content="Guardar", bgcolor=GOLD, color="#FFFFFF", on_click=confirmar),
            ],
        )
        abrir_dialogo(dlg, page)

    btn_guardar_preset = boton("Guardar Preset", icono=ft.Icons.SAVE, on_click=guardar_preset_click)

    def vista_previa_click(e=None):
        try:
            _watermark_to_config()

            # Estado inicial de los recuadros (escala 1:3 -> 640x360)
            def _to_preview_coord(v):
                try:
                    return int(round(float(v) / 3.0))
                except (TypeError, ValueError):
                    return 0

            cam = _cam_dict()
            kda = _kda_dict()
            gp = {}
            try:
                gp = dict(config.get("gameplay") or {})
            except Exception:
                gp = {}
            if not gp:
                gp = {"x": 96, "y": 50, "w": 1728, "h": 972}

            _cam_layout0 = _cam_layout_payload()
            cam_out_state = {
                "ancho": int(_cam_layout0["camara_ancho_salida"]),
                "alto": int(_cam_layout0["camara_alto_bloque"]),
                "blur": int(_cam_layout0["camara_blur_fondo"]),
                "kda_pos": str(_cam_layout0["kda_posicion"]),
            }

            # Relación de aspecto real del destino de Gameplay (vertical 9:16)
            if bool(cam_switch.value):
                _upper_h = int(cam_out_state["alto"])
            elif bool(kda_switch.value):
                _upper_h = 128
            else:
                _upper_h = 0
            _alto_gameplay = max(1, 1920 - int(_upper_h or 0))
            gameplay_aspect = 1080.0 / float(_alto_gameplay)

            # Preservar último config["gameplay"] si existe y es válido
            _gp_h_raw = _to_preview_coord(gp.get("h", gp.get("alto", 0)))
            _gp_w_raw = _to_preview_coord(gp.get("w", gp.get("ancho", 0)))
            if _gp_h_raw >= 140 and _gp_w_raw >= 60:
                _gp_h = min(350, int(_gp_h_raw))
                _gp_w = min(640, max(80, int(round(_gp_h * gameplay_aspect))))
                if _gp_w > 640:
                    _gp_w = 640
                    _gp_h = max(140, int(round(_gp_w / gameplay_aspect)))
                _gp_left = max(0, min(640 - _gp_w, _to_preview_coord(gp.get("x", 0))))
                _gp_top = max(0, min(360 - _gp_h, _to_preview_coord(gp.get("y", 0))))
            else:
                _gp_h = 340
                _gp_w = min(640, int(round(_gp_h * gameplay_aspect)))
                _gp_left = max(0, int(round((640 - _gp_w) / 2.0)))
                _gp_top = 10

            _cam_box_state = {
                "left": _to_preview_coord(cam.get("x", 2)),
                "top": _to_preview_coord(cam.get("y", 795)),
                "width": _to_preview_coord(cam.get("w", cam.get("ancho", 471))),
                "height": _to_preview_coord(cam.get("h", cam.get("alto", 277))),
            }
            try:
                _cam_aspect_state = (float(_cam_box_state["width"]) / float(_cam_box_state["height"])) if _cam_box_state.get("height") else 0.0
                if _cam_aspect_state < 0.8 or _cam_aspect_state > 2.5:
                    _cam_box_state["width"] = 160
                    _cam_box_state["height"] = 90
            except Exception:
                pass
            box_state = {
                "cam": _cam_box_state,
                "kda": {"left": _to_preview_coord(kda.get("x", 1536)), "top": _to_preview_coord(kda.get("y", 3)),
                        "width": max(80, _to_preview_coord(kda.get("w", kda.get("ancho", 372)))),
                        "height": max(7, _to_preview_coord(kda.get("h", kda.get("alto", 21))))},
                "gp": {"left": _gp_left, "top": _gp_top,
                       "width": _gp_w, "height": _gp_h},
            }

            # Etiqueta de error visible dentro del modal
            modal_error_text = ft.Text("", color=RED, size=12, visible=False)
            ref_state = {
                "b64": _obtener_ref_encuadre_base64(),
                "b64_hd": _obtener_ref_encuadre_hd_base64(),
            }
            ref_img = ft.Image(
                src=(base64.b64decode(ref_state["b64"]) if ref_state["b64"] else b""),
                width=640,
                height=360,
                fit=ft.BoxFit.COVER,
            )

            # Diálogo nativo de Windows para cargar captura OBS y persistirla
            def _cargar_captura_obs():
                def _worker():
                    path = seleccionar_imagen_nativa_windows()
                    if not path:
                        return
                    try:
                        b64i = _guardar_captura_obs_ref(path)
                        b64hd = _obtener_ref_encuadre_hd_base64()

                        def _upd():
                            ref_state["b64"] = b64i
                            ref_state["b64_hd"] = b64hd
                            ref_img.src = base64.b64decode(b64i)
                            btn_quitar_captura.visible = True
                            try:
                                ref_img.update()
                                btn_quitar_captura.update()
                            except Exception:
                                pass
                            _render_preview()
                            _actualizar_preview_encuadre()
                            mostrar_toast("Captura de OBS guardada como referencia", page=page)

                        dispatch_ui_fn(_upd)
                    except Exception as ex_c:
                        dispatch_ui_fn(lambda ex=ex_c: mostrar_toast(f"No se pudo cargar la captura: {ex}", tipo="error", page=page))

                threading.Thread(target=_worker, daemon=True).start()

            def _quitar_captura_click(_e=None):
                _quitar_captura_obs_ref()
                b64_def = generar_imagen_ref_lol_base64()
                ref_state["b64"] = b64_def
                ref_state["b64_hd"] = b64_def
                ref_img.src = base64.b64decode(b64_def) if b64_def else b""
                btn_quitar_captura.visible = False
                try:
                    page.update()
                except Exception:
                    pass
                _render_preview()
                _actualizar_preview_encuadre()
                mostrar_toast("Captura quitada · usando guía predeterminada", page=page)

            btn_cargar = boton(
                "Cargar captura OBS",
                icono=ft.Icons.ADD_PHOTO_ALTERNATE_OUTLINED,
                primario=False,
                on_click=lambda ev: _cargar_captura_obs(),
            )
            btn_quitar_captura = ft.TextButton(
                content="Quitar captura",
                icon=ft.Icons.DELETE_OUTLINE,
                visible=_ruta_captura_obs_ref().is_file(),
                style=ft.ButtonStyle(color={ft.ControlState.HOVERED: RED, ft.ControlState.DEFAULT: MUTED}),
                on_click=_quitar_captura_click,
            )
            btn_reset = ft.TextButton(
                content="Restablecer recuadros",
                icon=ft.Icons.RESTART_ALT,
                on_click=lambda ev: _restablecer_recuadros(),
            )

            _BOX_COLORS = {"cam": "#E040FB", "kda": "#F5B800", "gp": "#00E5FF"}
            _BOX_LABELS = {"cam": "CÁMARA", "kda": "KDA", "gp": "GAMEPLAY"}
            _BOX_NOMBRES = {"camara": "Cámara", "kda": "Barra KDA", "gameplay": "Gameplay"}
            _FILL_POR_CAJA = {
                "cam": ft.Colors.with_opacity(0.10, "#E040FB"),
                "kda": ft.Colors.with_opacity(0.12, "#F5B800"),
                "gp": ft.Colors.with_opacity(0.06, "#00E5FF"),
            }

            def _make_box(key, color, aspect=None):
                st = box_state[key]
                if aspect is None and key == "gp":
                    aspect = gameplay_aspect
                if key == "gp" and aspect:
                    try:
                        st["width"] = int(round(st["height"] * aspect))
                    except Exception:
                        pass
                return ft.Container(
                    width=st["width"],
                    height=st["height"],
                    border_radius=4,
                    border=ft.Border.all(2, color),
                    bgcolor=_FILL_POR_CAJA.get(key, ft.Colors.with_opacity(0.08, color)),
                    left=st["left"],
                    top=st["top"],
                )

            def _make_tag(key, color):
                return ft.Container(
                    bgcolor=color,
                    border_radius=4,
                    padding=ft.Padding.symmetric(horizontal=5, vertical=1),
                    left=0,
                    top=0,
                    content=ft.Text(
                        _BOX_LABELS[key],
                        size=9,
                        weight=ft.FontWeight.BOLD,
                        color="#0A0A0F",
                    ),
                )

            boxes = {}
            tags = {}
            left_stack_controls = [ref_img]
            for _k_ord, _vis_ord in (
                ("gp", True),
                ("cam", bool(cam_switch.value)),
                ("kda", bool(kda_switch.value)),
            ):
                if not _vis_ord:
                    continue
                _col_k = _BOX_COLORS[_k_ord]
                _b_k = _make_box(_k_ord, _col_k)
                _t_k = _make_tag(_k_ord, _col_k)
                boxes[_k_ord] = (_b_k, _b_k)
                tags[_k_ord] = _t_k
                left_stack_controls.append(_b_k)
                left_stack_controls.append(_t_k)

            # 4 tiradores de esquina visibles solo en la capa activa
            handles_activos = [
                ft.Container(
                    width=10,
                    height=10,
                    border_radius=3,
                    bgcolor="#FFFFFF",
                    border=ft.Border.all(2, GOLD),
                    left=0,
                    top=0,
                    visible=False,
                )
                for _ in range(4)
            ]
            left_stack_controls.extend(handles_activos)

            lbl_coords_modal = ft.Text("", size=11.5, weight=ft.FontWeight.W_600, color=TEXT)

            def _restablecer_recuadros(ev=None):
                try:
                    if "cam" in boxes:
                        w, b = boxes["cam"]
                        w.width = 160; w.height = 90
                        w.left = max(0, min(640 - 160, int(w.left or 0)))
                        w.top = max(0, min(360 - 90, int(w.top or 0)))
                        b.width = 160; b.height = 90
                    if "kda" in boxes:
                        w, b = boxes["kda"]
                        w.width = 124; w.height = 7
                        w.left = 512
                        w.top = 1
                        b.width = 124; b.height = 7
                    if "gp" in boxes:
                        w, b = boxes["gp"]
                        _gp_h = 340
                        _gp_w = int(round(_gp_h * gameplay_aspect))
                        _gp_left = max(0, int(round((640 - _gp_w) / 2.0)))
                        _gp_top = 10
                        w.left = _gp_left; w.top = _gp_top; w.width = _gp_w; w.height = _gp_h
                        b.width = _gp_w; b.height = _gp_h
                    for _gk, _ck in _KEY_MAP.items():
                        if _gk in boxes:
                            _w, _b = boxes[_gk]
                            diagrama_ctrl.rects[_ck]["x"] = int(_w.left or 0)
                            diagrama_ctrl.rects[_ck]["y"] = int(_w.top or 0)
                            diagrama_ctrl.rects[_ck]["w"] = int(_w.width or 0)
                            diagrama_ctrl.rects[_ck]["h"] = int(_w.height or 0)
                            diagrama_ctrl.rects[_ck]["left"] = diagrama_ctrl.rects[_ck]["x"]
                            diagrama_ctrl.rects[_ck]["top"] = diagrama_ctrl.rects[_ck]["y"]
                            diagrama_ctrl.rects[_ck]["width"] = diagrama_ctrl.rects[_ck]["w"]
                            diagrama_ctrl.rects[_ck]["height"] = diagrama_ctrl.rects[_ck]["h"]
                    _sync_boxes_from_ctrl()
                    _render_preview()
                except Exception as ex:
                    try:
                        modal_error_text.value = f"Error: {ex}"
                        modal_error_text.visible = True
                        page.update()
                    except Exception:
                        pass

            # Controlador de diagrama (escala 640x360) + GestureDetector único
            _KEY_MAP = {"cam": "camara", "kda": "kda", "gp": "gameplay"}
            _REV_MAP = {v: k for k, v in _KEY_MAP.items()}
            _ctrl_rects = {}
            for _gk, _ck in _KEY_MAP.items():
                if _gk in boxes:
                    _w, _b = boxes[_gk]
                    _ctrl_rects[_ck] = {
                        "x": int(_w.left or 0), "y": int(_w.top or 0),
                        "w": int(_w.width or 0), "h": int(_w.height or 0),
                    }
            diagrama_ctrl = ControladorDiagramaEncuadre(
                rects=_ctrl_rects,
                gameplay_aspect=gameplay_aspect,
                visible={"camara": "cam" in boxes, "kda": "kda" in boxes, "gameplay": "gp" in boxes},
                capa_activa=("camara" if "cam" in boxes else ("kda" if "kda" in boxes else "gameplay")),
                corner_radius=20.0,
                bloquear_resize_kda=True,
                umbral_movimiento=3.0,
            )

            layer_btns: dict[str, ft.Button] = {}

            def _pintar_pills_capa():
                act_ck = diagrama_ctrl.capa_activa
                for _gk, _bt in layer_btns.items():
                    _ck = _KEY_MAP[_gk]
                    _col = _BOX_COLORS[_gk]
                    _en = _gk in boxes
                    _act = (_ck == act_ck) and _en
                    _bt.disabled = not _en
                    _bt.bgcolor = ft.Colors.with_opacity(0.18, _col) if _act else SURFACE_ALT
                    _bt.color = TEXT if _act else MUTED
                    _bt.style = ft.ButtonStyle(
                        shape=ft.RoundedRectangleBorder(radius=14),
                        side=ft.BorderSide(1.5 if _act else 1, _col if _act else BORDER),
                        elevation=0,
                        padding=ft.Padding.symmetric(horizontal=10, vertical=4),
                    )

            def _sync_boxes_from_ctrl():
                _active_ck = diagrama_ctrl.capa_activa
                _active_gk = _REV_MAP.get(_active_ck, "")
                for _gk, _ck in _KEY_MAP.items():
                    if _gk not in boxes:
                        continue
                    _r = diagrama_ctrl.rects[_ck]
                    _w, _b = boxes[_gk]
                    _col = _BOX_COLORS[_gk]
                    rx, ry, rw, rh = int(_r["x"]), int(_r["y"]), int(_r["w"]), int(_r["h"])
                    _w.left, _w.top, _w.width, _w.height = rx, ry, rw, rh
                    _b.width, _b.height = rw, rh
                    _b.border = ft.Border.all(2.5 if _ck == _active_ck else 1.5, _col)
                    _t = tags.get(_gk)
                    if _t is not None:
                        _t.left = max(2, min(640 - 66, rx))
                        _t.top = (ry - 16) if ry >= 18 else min(360 - 16, ry + rh + 2)
                if _active_gk in boxes and _active_gk != "kda":
                    _ra = diagrama_ctrl.rects[_active_ck]
                    ax, ay, aw, ah = int(_ra["x"]), int(_ra["y"]), int(_ra["w"]), int(_ra["h"])
                    _col_a = _BOX_COLORS[_active_gk]
                    esquinas = ((ax, ay), (ax + aw, ay), (ax, ay + ah), (ax + aw, ay + ah))
                    for _hd, (_ex, _ey) in zip(handles_activos, esquinas):
                        _hd.width = 12
                        _hd.height = 12
                        _hd.left = max(0, min(628, _ex - 6))
                        _hd.top = max(0, min(348, _ey - 6))
                        _hd.border = ft.Border.all(2, _col_a)
                        _hd.visible = True
                else:
                    for _hd in handles_activos:
                        _hd.visible = False
                if _active_gk in boxes:
                    _ra = diagrama_ctrl.rects[_active_ck]
                    ax, ay, aw, ah = int(_ra["x"]), int(_ra["y"]), int(_ra["w"]), int(_ra["h"])
                    hint_kda = "  (solo mover)" if _active_gk == "kda" else ""
                    lbl_coords_modal.value = (
                        f"{_BOX_NOMBRES.get(_active_ck, _active_ck)}{hint_kda}  ·  "
                        f"X: {ax * 3}  Y: {ay * 3}  ·  {aw * 3}×{ah * 3} px"
                    )
                else:
                    lbl_coords_modal.value = ""
                _pintar_pills_capa()
                try:
                    left_stack.update()
                except Exception:
                    pass
                try:
                    lbl_coords_modal.update()
                    layer_selector.update()
                except Exception:
                    pass

            def _subir_capa_visual(gk: str) -> None:
                if gk not in boxes:
                    return
                w, _b = boxes[gk]
                t = tags.get(gk)
                if w in left_stack.controls:
                    left_stack.controls.remove(w)
                left_stack.controls.append(w)
                if t is not None:
                    if t in left_stack.controls:
                        left_stack.controls.remove(t)
                    left_stack.controls.append(t)
                for _hd in handles_activos:
                    if _hd in left_stack.controls:
                        left_stack.controls.remove(_hd)
                    left_stack.controls.append(_hd)

            def _gd_pan_start(e):
                lp = getattr(e, "local_position", None)
                mx = 0.0 if lp is None else getattr(lp, "x", None)
                my = 0.0 if lp is None else getattr(lp, "y", None)
                diagrama_ctrl.iniciar_arrastre(0.0 if mx is None else mx, 0.0 if my is None else my)
                _gk_hit = _REV_MAP.get(diagrama_ctrl.capa_activa, "")
                if _gk_hit in boxes:
                    _subir_capa_visual(_gk_hit)
                _sync_boxes_from_ctrl()

            def _gd_pan_update(e):
                lp = getattr(e, "local_position", None)
                mx = 0.0 if lp is None else getattr(lp, "x", None)
                my = 0.0 if lp is None else getattr(lp, "y", None)
                diagrama_ctrl.actualizar_arrastre(0.0 if mx is None else mx, 0.0 if my is None else my)
                _sync_boxes_from_ctrl()

            def _gd_pan_end(e):
                diagrama_ctrl.finalizar_arrastre()
                try:
                    _render_preview()
                except Exception:
                    pass

            left_stack = ft.Stack(controls=left_stack_controls, width=640, height=360)
            canvas_frame = ft.Container(
                width=640,
                height=360,
                border_radius=10,
                border=ft.Border.all(1, BORDER),
                bgcolor=CONSOLA_BG,
                clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
                content=ft.GestureDetector(
                    on_pan_start=_gd_pan_start,
                    on_pan_update=_gd_pan_update,
                    on_pan_end=_gd_pan_end,
                    content=left_stack,
                    width=640,
                    height=360,
                ),
            )
            canvas_gd = canvas_frame

            right_img = ft.Image(
                src=b"",
                width=220,
                height=392,
                fit=ft.BoxFit.CONTAIN,
            )

            # Barra divisoria arrastrable Cámara / Gameplay sobre la salida 9:16
            def _top_divisor_px() -> int:
                return max(4, min(374, int(round(392.0 * float(cam_out_state["alto"]) / 1920.0)) - 7))

            divisor_drag_ref = {"start_y": 0.0, "alto0": int(cam_out_state["alto"])}

            def _div_pan_start(e):
                gp_pos = getattr(e, "global_position", None)
                divisor_drag_ref["start_y"] = float(getattr(gp_pos, "y", 0.0) or 0.0) if gp_pos is not None else 0.0
                divisor_drag_ref["alto0"] = int(cam_out_state["alto"])

            def _aplicar_altura_bloque(nuevo_alto: int, rerender: bool = True) -> None:
                alt = max(420, min(860, int(round(nuevo_alto))))
                cam_out_state["alto"] = alt
                barra_divisor.top = _top_divisor_px()
                sl_cam_alto.value = alt
                lbl_cam_alto.value = f"Altura cámara: {int(round(alt * 100.0 / 1920.0))}%"
                if bool(cam_switch.value):
                    nuevo_asp = 1080.0 / float(max(1, 1920 - alt))
                    diagrama_ctrl.actualizar_aspecto_gameplay(nuevo_asp)
                    _sync_boxes_from_ctrl()
                try:
                    barra_divisor.update()
                    sl_cam_alto.update()
                    lbl_cam_alto.update()
                except Exception:
                    pass
                if rerender:
                    _render_preview()

            def _div_pan_update(e):
                gp_pos = getattr(e, "global_position", None)
                cy = float(getattr(gp_pos, "y", 0.0) or 0.0) if gp_pos is not None else divisor_drag_ref["start_y"]
                dy = cy - divisor_drag_ref["start_y"]
                nuevo_alto = divisor_drag_ref["alto0"] + dy * (1920.0 / 392.0)
                _aplicar_altura_bloque(int(round(nuevo_alto)), rerender=False)

            def _div_pan_end(e):
                _render_preview()

            barra_divisor = ft.Container(
                left=0,
                top=_top_divisor_px(),
                width=220,
                height=14,
                visible=bool(cam_switch.value),
                tooltip="Arrastrá arriba o abajo para ajustar la división Cámara / Gameplay",
                content=ft.GestureDetector(
                    on_pan_start=_div_pan_start,
                    on_pan_update=_div_pan_update,
                    on_pan_end=_div_pan_end,
                    mouse_cursor=ft.MouseCursor.RESIZE_UP_DOWN,
                    content=ft.Stack(
                        [
                            ft.Container(
                                top=6,
                                left=0,
                                right=0,
                                height=2,
                                bgcolor=ft.Colors.with_opacity(0.85, "#00E5FF"),
                            ),
                            ft.Container(
                                top=1,
                                left=91,
                                width=38,
                                height=12,
                                border_radius=6,
                                bgcolor="#141824",
                                border=ft.Border.all(1.5, "#00E5FF"),
                                alignment=ft.Alignment.CENTER,
                                content=ft.Icon(ft.Icons.DRAG_HANDLE, size=10, color="#FFFFFF"),
                            ),
                        ],
                        width=220,
                        height=14,
                    ),
                ),
            )

            right_phone_frame = ft.Container(
                width=224,
                height=398,
                bgcolor=CONSOLA_BG,
                border=ft.Border.all(2, BORDER),
                border_radius=18,
                clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
                alignment=ft.Alignment.CENTER,
                content=ft.Stack(
                    [right_img, barra_divisor],
                    width=220,
                    height=392,
                ),
            )

            def _render_preview():
                try:
                    src_b64 = ref_state.get("b64_hd") or _obtener_ref_encuadre_hd_base64()
                    box_dict = {}
                    for key, (w, _b) in boxes.items():
                        box_dict[key] = {
                            "left": int(w.left or 0),
                            "top": int(w.top or 0),
                            "width": int(w.width or 10),
                            "height": int(w.height or 10),
                        }
                    cl_mod = {
                        "camara_ancho_salida": int(cam_out_state["ancho"]),
                        "camara_alto_bloque": int(cam_out_state["alto"]),
                        "camara_blur_fondo": int(cam_out_state["blur"]),
                        "kda_posicion": str(cam_out_state["kda_pos"]),
                    }
                    b64o = renderizar_preview_encuadre_base64(
                        src_b64, box_dict, bool(cam_switch.value), bool(kda_switch.value),
                        _wm_payload(), (220, 392), cam_layout=cl_mod,
                    )
                    if b64o:
                        right_img.src = base64.b64decode(b64o)
                        right_img.update()
                except Exception:
                    pass

            # Sliders de salida 9:16 para cámara
            lbl_cam_ancho = ft.Text(f"Ancho cámara: {int(round(cam_out_state['ancho'] * 100.0 / 1080.0))}%", size=11, color=MUTED)
            lbl_cam_alto = ft.Text(f"Altura cámara: {int(round(cam_out_state['alto'] * 100.0 / 1920.0))}%", size=11, color=MUTED)
            lbl_cam_blur = ft.Text(
                "Difuminado: Sin bordes" if cam_out_state["ancho"] >= 1060 else f"Difuminado fondo: {cam_out_state['blur']}",
                size=11,
                color=MUTED,
            )

            def _on_sl_ancho(e):
                v = max(540, min(1080, int(round(float(e.control.value)))))
                cam_out_state["ancho"] = v
                lbl_cam_ancho.value = f"Ancho cámara: {int(round(v * 100.0 / 1080.0))}%"
                lbl_cam_blur.value = "Difuminado: Sin bordes" if v >= 1060 else f"Difuminado fondo: {cam_out_state['blur']}"
                sl_cam_blur.disabled = (v >= 1060)
                try:
                    lbl_cam_ancho.update()
                    lbl_cam_blur.update()
                    sl_cam_blur.update()
                except Exception:
                    pass
                _render_preview()

            def _llenar_ancho_click(_e=None):
                cam_out_state["ancho"] = 1080
                sl_cam_ancho.value = 1080
                lbl_cam_ancho.value = "Ancho cámara: 100%"
                lbl_cam_blur.value = "Difuminado: Sin bordes"
                sl_cam_blur.disabled = True
                try:
                    sl_cam_ancho.update()
                    lbl_cam_ancho.update()
                    lbl_cam_blur.update()
                    sl_cam_blur.update()
                except Exception:
                    pass
                _render_preview()

            def _on_sl_alto(e):
                _aplicar_altura_bloque(int(round(float(e.control.value))), rerender=True)

            def _on_sl_blur(e):
                v = max(0, min(12, int(round(float(e.control.value)))))
                cam_out_state["blur"] = v
                lbl_cam_blur.value = f"Difuminado fondo: {v}"
                try:
                    lbl_cam_blur.update()
                except Exception:
                    pass
                _render_preview()

            sl_cam_ancho = ft.Slider(
                min=540, max=1080, value=cam_out_state["ancho"], divisions=27,
                active_color=GOLD, on_change=_on_sl_ancho, height=24,
            )
            sl_cam_alto = ft.Slider(
                min=420, max=860, value=cam_out_state["alto"], divisions=44,
                active_color="#00E5FF", on_change=_on_sl_alto, height=24,
            )
            sl_cam_blur = ft.Slider(
                min=0, max=12, value=cam_out_state["blur"], divisions=12,
                active_color=GOLD, disabled=(cam_out_state["ancho"] >= 1060),
                on_change=_on_sl_blur, height=24,
            )
            btn_llenar_ancho = ft.TextButton(
                content="Llenar ancho",
                style=ft.ButtonStyle(padding=ft.Padding.symmetric(horizontal=6, vertical=0)),
                on_click=_llenar_ancho_click,
            )
            kda_pos_btns: dict[str, ft.Container] = {}
            _KDA_POS_OPCIONES = (
                ("debajo_camara", "Debajo cám."),
                ("en_corte", "En el corte"),
                ("abajo_corte", "Abajo corte"),
            )

            def _pintar_kda_pos_pills():
                act_p = str(cam_out_state["kda_pos"])
                for _kp, _cont in kda_pos_btns.items():
                    _es_act = (_kp == act_p)
                    _cont.bgcolor = ft.Colors.with_opacity(0.20, GOLD) if _es_act else SURFACE
                    _cont.border = ft.Border.all(1.5 if _es_act else 1, GOLD if _es_act else BORDER)
                    if isinstance(_cont.content, ft.Text):
                        _cont.content.color = TEXT if _es_act else MUTED
                        _cont.content.weight = ft.FontWeight.W_600 if _es_act else ft.FontWeight.W_400

            def _set_kda_pos(nueva_pos: str):
                if nueva_pos not in ("debajo_camara", "en_corte", "abajo_corte"):
                    return
                cam_out_state["kda_pos"] = nueva_pos
                _pintar_kda_pos_pills()
                try:
                    kda_pos_row.update()
                except Exception:
                    pass
                _render_preview()

            for _kp, _klbl in _KDA_POS_OPCIONES:
                kda_pos_btns[_kp] = ft.Container(
                    expand=True,
                    border_radius=8,
                    padding=ft.Padding.symmetric(horizontal=4, vertical=5),
                    alignment=ft.Alignment.CENTER,
                    ink=True,
                    on_click=lambda _e, kp=_kp: _set_kda_pos(kp),
                    content=ft.Text(_klbl, size=10.5, text_align=ft.TextAlign.CENTER, max_lines=1),
                )
            _pintar_kda_pos_pills()
            kda_pos_row = ft.Row(
                [kda_pos_btns["debajo_camara"], kda_pos_btns["en_corte"], kda_pos_btns["abajo_corte"]],
                spacing=5,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            )
            bloque_kda_pos = ft.Column(
                [
                    ft.Divider(height=6, color=BORDER),
                    ft.Text("Posición barra KDA", size=11, color=MUTED),
                    kda_pos_row,
                ],
                spacing=4,
                tight=True,
                visible=bool(cam_switch.value) and bool(kda_switch.value),
            )

            controles_cam_salida = ft.Container(
                visible=bool(cam_switch.value),
                width=264,
                bgcolor=SURFACE_ALT,
                border=ft.Border.all(1, BORDER),
                border_radius=10,
                padding=ft.Padding.symmetric(horizontal=10, vertical=8),
                content=ft.Column(
                    [
                        ft.Row([lbl_cam_ancho, btn_llenar_ancho], alignment=ft.MainAxisAlignment.SPACE_BETWEEN, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                        sl_cam_ancho,
                        lbl_cam_alto,
                        sl_cam_alto,
                        lbl_cam_blur,
                        sl_cam_blur,
                        bloque_kda_pos,
                    ],
                    spacing=2,
                    tight=True,
                ),
            )

            def _cerrar_modal_preview(ev=None):
                try:
                    page.overlay.remove(modal_container)
                except Exception:
                    pass
                try:
                    page.update()
                except Exception:
                    pass

            def _aplicar_guardar(ev=None):
                try:
                    if "cam" in boxes:
                        w, _b = boxes["cam"]
                        cam_x.value = str(int((w.left or 0) * 3))
                        cam_y.value = str(int((w.top or 0) * 3))
                        cam_w.value = str(int((w.width or 0) * 3))
                        cam_h.value = str(int((w.height or 0) * 3))
                    if "kda" in boxes:
                        w, _b = boxes["kda"]
                        kda_x.value = str(int((w.left or 0) * 3))
                        kda_y.value = str(int((w.top or 0) * 3))
                        kda_w.value = str(int((w.width or 0) * 3))
                        kda_h.value = str(int((w.height or 0) * 3))
                    if "gp" in boxes:
                        w, _b = boxes["gp"]
                        gp_dict = {"x": int((w.left or 0) * 3), "y": int((w.top or 0) * 3),
                                   "w": int((w.width or 0) * 3), "h": int((w.height or 0) * 3)}
                        for k in ("ancho", "alto", "width", "height"):
                            gp_dict[k] = gp_dict["w"] if k in ("ancho", "width") else gp_dict["h"]
                        config["gameplay"] = gp_dict
                    config["camara_ancho_salida"] = int(cam_out_state["ancho"])
                    config["camara_alto_bloque"] = int(cam_out_state["alto"])
                    config["camara_blur_fondo"] = int(cam_out_state["blur"])
                    config["kda_posicion"] = str(cam_out_state["kda_pos"])
                    _watermark_to_config()
                    config["mostrar_camara"] = bool(cam_switch.value)
                    config["mostrar_kda"] = bool(kda_switch.value)
                    guardar_config_fn(config)
                    try:
                        _actualizar_preview_encuadre()
                    except Exception:
                        pass
                    try:
                        page.overlay.remove(modal_container)
                    except Exception:
                        pass
                    mostrar_toast("Encuadre guardado", page=page)
                    page.update()
                except Exception:
                    pass

            def _bring_to_front(key):
                if key not in boxes:
                    return
                try:
                    _subir_capa_visual(key)
                    _ck = _KEY_MAP.get(key, key)
                    diagrama_ctrl.capa_activa = _ck
                    diagrama_ctrl.active_layer = _ck
                    diagrama_ctrl.layer = _ck
                    _sync_boxes_from_ctrl()
                except Exception:
                    pass

            for _gk_lbl, _txt_lbl in (("cam", "Cámara"), ("kda", "KDA (mover)"), ("gp", "Gameplay")):
                layer_btns[_gk_lbl] = ft.Button(
                    height=30,
                    on_click=lambda _e, gk=_gk_lbl: _bring_to_front(gk),
                    content=ft.Row(
                        [
                            ft.Container(width=8, height=8, border_radius=4, bgcolor=_BOX_COLORS[_gk_lbl]),
                            ft.Text(_txt_lbl, size=11.5, weight=ft.FontWeight.W_600),
                        ],
                        spacing=6,
                        tight=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                )

            layer_selector = ft.Row(
                [
                    ft.Text("Recuadros:", size=11.5, color=MUTED),
                    layer_btns["cam"],
                    layer_btns["kda"],
                    layer_btns["gp"],
                ],
                spacing=6,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            )

            _sync_boxes_from_ctrl()

            btn_render = ft.IconButton(
                icon=ft.Icons.REFRESH,
                icon_size=19,
                icon_color=MUTED,
                tooltip="Actualizar vista previa",
                width=42,
                height=42,
                style=ft.ButtonStyle(
                    bgcolor=SURFACE_ALT,
                    shape=ft.RoundedRectangleBorder(radius=10),
                    side=ft.BorderSide(1, BORDER),
                ),
                on_click=lambda ev: _render_preview(),
            )
            btn_aplicar = boton("Aplicar y Guardar", icono=ft.Icons.CHECK, primario=True, expand=True, on_click=_aplicar_guardar)

            modal_container = ft.Container(
                bgcolor=ft.Colors.with_opacity(0.65, "#000000"),
                alignment=ft.Alignment.CENTER,
                expand=True,
                content=ft.Container(
                    width=980,
                    bgcolor=SURFACE,
                    border=ft.Border.all(1, BORDER),
                    border_radius=16,
                    padding=18,
                    content=ft.Column(
                        [
                            ft.Row(
                                [
                                    ft.Column(
                                        [
                                            ft.Text("Editor de Encuadre", size=16, weight=ft.FontWeight.BOLD, color=TEXT),
                                            ft.Text(
                                                "Arrastrá cualquier recuadro directo · Usá las esquinas en Cámara y Gameplay · Ajustá la cámara 9:16 a la derecha.",
                                                size=11.5,
                                                color=MUTED,
                                            ),
                                        ],
                                        spacing=2,
                                        tight=True,
                                    ),
                                    ft.IconButton(icon=ft.Icons.CLOSE, icon_color=MUTED, on_click=_cerrar_modal_preview),
                                ],
                                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                                vertical_alignment=ft.CrossAxisAlignment.START,
                            ),
                            modal_error_text,
                            ft.Row(
                                [
                                    ft.Column(
                                        [
                                            layer_selector,
                                            canvas_gd,
                                            lbl_coords_modal,
                                            ft.Row([btn_cargar, btn_quitar_captura, btn_reset], spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                                        ],
                                        spacing=8,
                                        tight=True,
                                    ),
                                    ft.Container(
                                        width=268,
                                        content=ft.Column(
                                            [
                                                ft.Text("Salida 9:16 (en vivo)", size=12, weight=ft.FontWeight.W_600, color=MUTED),
                                                right_phone_frame,
                                                controles_cam_salida,
                                                ft.Row(
                                                    [btn_render, btn_aplicar],
                                                    width=264,
                                                    spacing=8,
                                                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                                ),
                                            ],
                                            spacing=8,
                                            tight=True,
                                            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                                        ),
                                    ),
                                ],
                                spacing=20,
                                vertical_alignment=ft.CrossAxisAlignment.START,
                            ),
                        ],
                        spacing=12,
                        tight=True,
                    ),
                ),
            )
            try:
                page.overlay.append(modal_container)
                page.update()
                _render_preview()
            except Exception as ex_modal:
                try:
                    page.overlay.remove(modal_container)
                except Exception:
                    pass
                try:
                    sb = ft.SnackBar(content=ft.Text(f"Error en vista previa: {ex_modal}"), bgcolor=ft.Colors.RED)
                    abrir_dialogo(sb, page)
                except Exception:
                    pass
                try:
                    preview_error_text.value = f"Error en vista previa: {ex_modal}"
                    preview_error_text.visible = True
                    page.update()
                except Exception:
                    pass
                raise
        except Exception as ex:
            try:
                sb = ft.SnackBar(content=ft.Text(f"Error en vista previa: {ex}"), bgcolor=ft.Colors.RED)
                abrir_dialogo(sb, page)
            except Exception:
                pass
            try:
                preview_error_text.value = f"Error en vista previa: {ex}"
                preview_error_text.visible = True
                page.update()
            except Exception:
                pass

    btn_vista_previa = boton("Vista Previa de Encuadre", icono=ft.Icons.PREVIEW, on_click=vista_previa_click)

    preview_error_text = ft.Text("", color=RED, size=12, visible=False)

    tarjeta_encuadre = tarjeta(
        titulo_seccion("Encuadre y Overlay (1080p)", ft.Icons.VIDEO_SETTINGS),
        preview_error_text,
        subtitulo("Preset de pantalla, toggles de cámara/KDA y coordenadas editables."),
        preset_dropdown,
        ft.Row([cam_switch, kda_switch, watermark_switch], spacing=16),
        ft.Row([watermark_platform, watermark_name, watermark_estilo], spacing=12, wrap=True),
        ft.Row(
            [
                ft.Column(
                    [
                        ft.Text("Cámara (X, Y, Ancho, Alto)", size=12, color=MUTED),
                        ft.Row([cam_x, cam_y, cam_w, cam_h], spacing=8),
                        ft.Text("Barra KDA (X, Y, Ancho, Alto)", size=12, color=MUTED),
                        ft.Row([kda_x, kda_y, kda_w, kda_h], spacing=8),
                        ft.Row([btn_guardar_preset, btn_vista_previa], spacing=10),
                    ],
                    expand=5,
                    spacing=8,
                ),
                ft.Column(
                    [
                        ft.Container(
                            content=preview_img_control,
                            width=192,
                            height=336,
                            bgcolor=CONSOLA_BG,
                            border=ft.Border.all(1.5, BORDER),
                            border_radius=16,
                            clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
                            alignment=ft.Alignment.CENTER,
                            ink=True,
                            tooltip="Clic para abrir el editor de encuadre",
                            on_click=vista_previa_click,
                        ),
                        ft.Text("Vista previa 9:16", size=11, color=MUTED),
                    ],
                    spacing=4,
                    tight=True,
                    horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            ],
            spacing=12,
            vertical_alignment=ft.CrossAxisAlignment.START,
        ),
        max_width=880,
    )

    # Indicador de cambios sin guardar
    unsaved_indicator = ft.Text("Cambios sin guardar", size=12, color=AMBER, visible=False)

    config_dirty = {"v": False}

    def marcar_cambios_sin_guardar(e=None) -> None:
        config_dirty["v"] = True
        try:
            unsaved_indicator.visible = True
        except Exception:
            pass
        try:
            page.update()
        except Exception:
            pass

    def descartar_config(e=None) -> None:
        try:
            nuevo = cargar_config_fn()
            if isinstance(nuevo, dict):
                config.clear()
                config.update(nuevo)
        except Exception:
            pass
        try:
            for _k, _tf in campos_proveedor.items():
                try:
                    _tf.value = (config.get("proveedores", {}) or {}).get(_k, _tf.value)
                except Exception:
                    pass
            score_slider.value = config.get("score_minimo", 6.5)
            separacion_slider.value = config.get("separacion_minima", separacion_slider.value)
            modo_dropdown.value = config.get("modo_analisis", modo_dropdown.value)
            vision_switch.value = bool(config.get("vision", vision_switch.value))
            max_clips_field.value = str(config.get("max_clips_por_vod", max_clips_field.value))
            watermark_switch.value = bool(config.get("mostrar_watermark", watermark_switch.value))
            watermark_platform.value = str(config.get("plataforma_watermark", watermark_platform.value) or watermark_platform.value)
            watermark_name.value = str(config.get("nombre_watermark", watermark_name.value) or "")
            try:
                watermark_estilo.value = str(config.get("estilo_watermark", "original") or "original")
            except Exception:
                pass
            try:
                perfil_juego_dropdown.value = str(config.get("perfil_juego", "lol") or "lol")
            except Exception:
                pass
            try:
                _est_rev = _rg_cfg.obtener_estilo_texto_activo(config)
                dd_fuente_texto.value = _est_rev["fuente"]
                txt_fuente_custom.value = _est_rev["fuente_custom_path"]
                dd_estilo_tarjeta.value = _est_rev["estilo_tarjeta"]
                dd_color_acento_texto.value = _est_rev["color_acento"]
                dd_ritmo_subtitulos.value = _est_rev["ritmo_subtitulos"]
                slider_escala_texto.value = float(_est_rev["escala"])
                sw_resaltar_kw.value = bool(_est_rev["resaltar_keywords"])
                sw_barra_progreso.value = bool(_est_rev["barra_progreso"])
                sw_micro_zoom_auto.value = bool(_est_rev["micro_zoom_auto"])
                _actualizar_preview_estilo_texto()
            except Exception:
                pass
            cam_switch.value = bool(config.get("mostrar_camara", cam_switch.value))
            kda_switch.value = bool(config.get("mostrar_kda", kda_switch.value))
            preset_dropdown.value = config.get("layout_preset", preset_dropdown.value)
            _cam = config.get("camara") if isinstance(config.get("camara"), dict) else {}
            _kda = config.get("kda") if isinstance(config.get("kda"), dict) else {}
            if _cam:
                cam_x.value = str(_cam.get("x", cam_x.value))
                cam_y.value = str(_cam.get("y", cam_y.value))
                cam_w.value = str(_cam.get("w", _cam.get("ancho", cam_w.value)))
                cam_h.value = str(_cam.get("h", _cam.get("alto", cam_h.value)))
            if _kda:
                kda_x.value = str(_kda.get("x", kda_x.value))
                kda_y.value = str(_kda.get("y", kda_y.value))
                kda_w.value = str(_kda.get("w", _kda.get("ancho", kda_w.value)))
                kda_h.value = str(_kda.get("h", _kda.get("alto", kda_h.value)))
        except Exception:
            pass
        config_dirty["v"] = False
        try:
            unsaved_indicator.visible = False
        except Exception:
            pass
        mostrar_toast("Cambios descartados", page=page)
        try:
            page.update()
        except Exception:
            pass

    # Envolver on_change de controles para marcar cambios
    def _wrap_on_change(ctrl) -> None:
        for attr in ("on_change", "on_select"):
            if not hasattr(ctrl, attr):
                continue
            try:
                prev = getattr(ctrl, attr, None)

                def _nuevo(ev=None, _p=prev):
                    if callable(_p):
                        try:
                            _p(ev)
                        except Exception:
                            pass
                    marcar_cambios_sin_guardar()

                setattr(ctrl, attr, _nuevo)
            except Exception:
                pass

    for _c in (score_slider, separacion_slider, modo_dropdown, vision_switch, max_clips_field, perfil_juego_dropdown,
               quemar_gancho_switch, quemar_cta_switch, modo_margen_manual_switch, normalizar_audio_switch, overlay_habilidades_switch, ab_layout_dropdown,
               preset_dropdown, cam_switch, kda_switch, watermark_switch, watermark_platform,
               watermark_name, cam_x, cam_y, cam_w, cam_h, kda_x, kda_y, kda_w, kda_h):
        _wrap_on_change(_c)
    for _k, _tf in campos_proveedor.items():
        _wrap_on_change(_tf)

    # Tarjeta Actualizaciones
    _ver_actual = getattr(updater, "APP_VERSION", "1.0.0") if updater else "1.0.0"
    _upd_estado_info = {"disponible": False, "url_zip": "", "version_nueva": _ver_actual, "notas": ""}
    upd_texto_estado = ft.Text(f"Versión instalada: v{_ver_actual}", size=12, color=MUTED)
    upd_progreso = ft.ProgressBar(value=0, visible=False, color=GOLD, bgcolor=BG)

    def _ir_a_actualizaciones(e=None):
        ir_a_fn(idx_config)
        _ir_seccion_config("Avanzado")

    _upd_alerta_state = {"version_alertada": ""}

    def _accion_banner_actualizar(_e=None):
        if _upd_estado_info.get("url_zip"):
            _descargar_e_instalar_click()
        else:
            _ir_a_actualizaciones()

    def _ocultar_banner_update(_e=None):
        chip_actualizacion.visible = False
        try:
            page.update()
        except Exception:
            pass

    chip_actualizacion_texto = ft.Text("", size=12, color=GREEN, weight=ft.FontWeight.W_600)
    btn_banner_actualizar = ft.Button(
        "Actualizar ahora",
        icon=ft.Icons.DOWNLOAD,
        bgcolor=GREEN,
        color="#0B1310",
        height=30,
        style=ft.ButtonStyle(
            shape=ft.RoundedRectangleBorder(radius=8),
            padding=ft.Padding.symmetric(horizontal=12, vertical=0),
            text_style=ft.TextStyle(size=11.5, weight=ft.FontWeight.BOLD),
            elevation=0,
        ),
        on_click=_accion_banner_actualizar,
    )
    btn_banner_ver = ft.TextButton(
        "Ver",
        style=ft.ButtonStyle(
            color=TEXT,
            text_style=ft.TextStyle(size=11.5, weight=ft.FontWeight.W_500),
            padding=ft.Padding.symmetric(horizontal=8, vertical=0),
        ),
        on_click=_ir_a_actualizaciones,
    )
    btn_banner_cerrar = ft.IconButton(
        icon=ft.Icons.CLOSE,
        icon_size=16,
        icon_color=MUTED,
        tooltip="Más tarde",
        on_click=_ocultar_banner_update,
        style=ft.ButtonStyle(padding=ft.Padding.all(4)),
    )
    chip_actualizacion = ft.Container(
        visible=False,
        bgcolor=ft.Colors.with_opacity(0.12, GREEN),
        border=ft.Border.all(1, ft.Colors.with_opacity(0.50, GREEN)),
        border_radius=10,
        padding=ft.Padding.symmetric(horizontal=14, vertical=6),
        tooltip="Nueva versión disponible — instalala en 1 clic sin perder tus datos",
        content=ft.Row(
            [
                ft.Icon(ft.Icons.DOWNLOAD_FOR_OFFLINE, size=18, color=GREEN),
                chip_actualizacion_texto,
                ft.Container(expand=True),
                btn_banner_actualizar,
                btn_banner_ver,
                btn_banner_cerrar,
            ],
            spacing=8,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
    )

    def _aplicar_resultado_update(res: dict, *, desde_monitor: bool = False) -> None:
        _upd_estado_info.update(res or {})
        if res.get("disponible"):
            vn = str(res.get("version_nueva") or "").strip()
            upd_texto_estado.value = f"Versión instalada: v{_ver_actual} — Nueva versión disponible: v{vn}"
            upd_texto_estado.color = GOLD
            btn_descargar_update.visible = bool(res.get("url_zip"))
            chip_actualizacion_texto.value = f"Nueva actualización lista: v{vn}"
            btn_banner_actualizar.visible = True
            btn_banner_actualizar.disabled = False
            chip_actualizacion.visible = True
            if desde_monitor and vn and vn != _upd_alerta_state["version_alertada"]:
                _upd_alerta_state["version_alertada"] = vn
                try:
                    mostrar_toast(
                        f"Nueva versión v{vn} disponible — hacé clic en «Actualizar ahora»",
                        tipo="ok",
                        page=page,
                    )
                except Exception:
                    pass
                if callable(notificar_escritorio_fn):
                    try:
                        notificar_escritorio_fn(
                            "Kira Clips — Actualización disponible",
                            f"Ya salió la versión v{vn}. Hacé clic en Actualizar ahora.",
                        )
                    except Exception:
                        pass
        elif res.get("error"):
            upd_texto_estado.value = f"Versión instalada: v{_ver_actual} (no se pudo comprobar: {res.get('error')})"
            upd_texto_estado.color = MUTED
            btn_descargar_update.visible = False
        else:
            upd_texto_estado.value = f"Versión instalada: v{_ver_actual} (estás al día)"
            upd_texto_estado.color = GREEN
            btn_descargar_update.visible = False
        try:
            page.update()
        except Exception:
            pass

    def _buscar_actualizaciones_click(e=None) -> None:
        if not updater:
            return
        btn_buscar_update.disabled = True
        upd_texto_estado.value = f"Versión instalada: v{_ver_actual} — Buscando actualizaciones..."
        upd_texto_estado.color = MUTED
        try:
            page.update()
        except Exception:
            pass

        def _worker():
            res = updater.verificar_actualizacion(repo=config.get("github_repo"))

            def _ui():
                btn_buscar_update.disabled = False
                _aplicar_resultado_update(res)

            dispatch_ui_fn(_ui)

        threading.Thread(target=_worker, daemon=True).start()

    def _descargar_e_instalar_click(e=None) -> None:
        if not updater or not _upd_estado_info.get("url_zip"):
            return
        btn_buscar_update.disabled = True
        btn_descargar_update.disabled = True
        btn_banner_actualizar.disabled = True
        upd_progreso.visible = True
        upd_progreso.value = 0
        upd_texto_estado.value = "Descargando actualización..."
        upd_texto_estado.color = GOLD
        chip_actualizacion_texto.value = "Descargando actualización... 0%"
        try:
            page.update()
        except Exception:
            pass

        def _on_prog(pct: int) -> None:
            def _ui_prog():
                upd_progreso.value = max(0.0, min(1.0, pct / 100.0))
                upd_texto_estado.value = f"Descargando actualización... {pct}%"
                chip_actualizacion_texto.value = f"Descargando actualización... {pct}%"
                try:
                    page.update()
                except Exception:
                    pass

            dispatch_ui_fn(_ui_prog)

        def _worker():
            try:
                updater.descargar_e_instalar_actualizacion(
                    _upd_estado_info["url_zip"],
                    base_dir_fn(),
                    callback_progreso=_on_prog,
                )

                def _ui_ok():
                    upd_texto_estado.value = "Instalando actualización y reiniciando..."
                    chip_actualizacion_texto.value = "Instalando actualización y reiniciando..."
                    try:
                        page.update()
                    except Exception:
                        pass

                dispatch_ui_fn(_ui_ok)
                time.sleep(0.3)
                threading.Timer(1.2, lambda: os._exit(0)).start()
                try:
                    page.window.close()
                except Exception:
                    os._exit(0)
            except Exception as exc:
                msg_err = str(exc)

                def _ui_err():
                    btn_buscar_update.disabled = False
                    btn_descargar_update.disabled = False
                    btn_banner_actualizar.disabled = False
                    upd_progreso.visible = False
                    upd_texto_estado.value = f"Error al actualizar: {msg_err}"
                    upd_texto_estado.color = RED
                    chip_actualizacion_texto.value = f"Error al actualizar: {msg_err}"
                    try:
                        page.update()
                    except Exception:
                        pass

                dispatch_ui_fn(_ui_err)

        threading.Thread(target=_worker, daemon=True).start()

    diag_texto_estado = ft.Text("", size=11.5, color=MUTED, selectable=True)

    def _copiar_diagnostico_click(_e=None) -> None:
        btn_diagnostico.disabled = True
        diag_texto_estado.value = "Recolectando diagnóstico (sin claves)..."
        diag_texto_estado.color = GOLD
        try:
            page.update()
        except Exception:
            pass

        def _worker_diag() -> None:
            import platform
            import shutil as _sh
            import subprocess as _sp
            import sys as _sys

            lineas: list[str] = []
            try:
                base_p = Path(base_dir_fn())
                lineas.append(f"Kira Clips v{_ver_actual} | frozen={bool(getattr(_sys, 'frozen', False))}")
                lineas.append(f"OS: {platform.platform()} | Python: {platform.python_version()} | CPUs: {os.cpu_count()}")
                try:
                    uso_d = _sh.disk_usage(str(base_p))
                    lineas.append(f"Disco libre ({base_p.drive or base_p}): {uso_d.free / (1024**3):.1f} GB")
                except Exception:
                    pass
                # FFmpeg + GPU encoder
                try:
                    import render_graficos as _rg_d
                    from config_utils import FFMPEG_PATH as _FFP
                    ff_b = str(_FFP or "ffmpeg")
                    enc_d = _rg_d._detectar_encoder_video(ff_b)
                    lineas.append(f"FFmpeg: {Path(ff_b).name} | Encoder GPU/CPU: {enc_d}")
                except Exception as ex_ff:
                    lineas.append(f"FFmpeg/Encoder: error ({ex_ff})")
                # Whisper
                try:
                    from config_utils import WHISPER_CPP_CLI as _WCLI, WHISPER_CPP_DIR as _WDIR
                    modelos_bin = sorted(p.name for p in Path(_WDIR).glob("ggml-*.bin")) if Path(_WDIR).is_dir() else []
                    fw_ok = False
                    try:
                        import faster_whisper  # noqa: F401
                        fw_ok = True
                    except Exception:
                        fw_ok = False
                    lineas.append(
                        f"Whisper: cli={'OK' if Path(_WCLI).is_file() else 'NO'} | "
                        f"modelos={modelos_bin or 'ninguno'} | faster-whisper={'OK' if fw_ok else 'NO'}"
                    )
                except Exception as ex_w:
                    lineas.append(f"Whisper: error ({ex_w})")
                # Proveedores (SOLO nombres configurados, NUNCA valores/claves)
                provs_cfg = config.get("proveedores") if isinstance(config.get("proveedores"), dict) else {}
                provs_ok = [str(k) for k, v in provs_cfg.items() if str(v or "").strip()]
                lineas.append(f"Proveedores IA activos: {', '.join(provs_ok) if provs_ok else 'ninguno'}")
                # Tokens y logger (solo existencia)
                ev_dir = Path(eventos_dir_fn())
                n_jsonl = len(list(ev_dir.glob("partida_*.jsonl"))) if ev_dir.is_dir() else 0
                lineas.append(
                    f"Eventos_LoL: {n_jsonl} partidas | "
                    f"YT Shorts token={'OK' if (base_p / 'token_youtube.json').is_file() else 'NO'} | "
                    f"YT Largos token={'OK' if (base_p / 'token_youtube_largos.json').is_file() else 'NO'} | "
                    f"TikTok perfil={'OK' if (base_p / 'perfil_tiktok').is_dir() else 'NO'}"
                )
            except Exception as ex_d:
                lineas.append(f"Error diagnóstico: {ex_d}")

            reporte = "\n".join(lineas)
            copiado = False
            if os.name == "nt":
                try:
                    flags_nw = getattr(_sp, "CREATE_NO_WINDOW", 0x08000000)
                    _sp.run(
                        ["clip"],
                        input=reporte,
                        text=True,
                        encoding="utf-8",
                        check=False,
                        creationflags=flags_nw,
                    )
                    copiado = True
                except Exception:
                    copiado = False

            def _ui_diag() -> None:
                nonlocal copiado
                if not copiado:
                    try:
                        page.set_clipboard(reporte)
                        copiado = True
                    except Exception:
                        pass
                btn_diagnostico.disabled = False
                diag_texto_estado.value = reporte
                diag_texto_estado.color = GREEN if copiado else CYAN
                mostrar_toast(
                    "Diagnóstico copiado al portapapeles (sin claves)" if copiado else "Diagnóstico generado abajo",
                    page=page,
                )
                try:
                    page.update()
                except Exception:
                    pass

            dispatch_ui_fn(_ui_diag)

        threading.Thread(target=_worker_diag, daemon=True).start()

    btn_buscar_update = ft.OutlinedButton(
        content="Buscar actualizaciones",
        icon=ft.Icons.REFRESH,
        on_click=_buscar_actualizaciones_click,
    )
    btn_diagnostico = ft.OutlinedButton(
        content="Diagnóstico (copiar reporte)",
        icon=ft.Icons.BUG_REPORT_OUTLINED,
        on_click=_copiar_diagnostico_click,
    )
    btn_descargar_update = ft.Button(
        content="Descargar e instalar",
        icon=ft.Icons.DOWNLOAD,
        bgcolor=GOLD,
        color="#FFFFFF",
        visible=False,
        on_click=_descargar_e_instalar_click,
    )
    def _reabrir_onboarding_click(_e=None) -> None:
        try:
            from ui.onboarding import abrir_asistente_bienvenida
            abrir_asistente_bienvenida(page, config, guardar_config_fn, log_fn=log_fn)
        except Exception as ex_ob:
            log_fn(f"[ERROR] No se pudo abrir el asistente inicial: {ex_ob}")

    def _ver_novedades_click(_e=None) -> None:
        try:
            from ui.onboarding import abrir_dialogo_novedades
            ver_act = str(getattr(updater, "APP_VERSION", "4.5.2") if updater is not None else "4.5.2")
            abrir_dialogo_novedades(page, config, ver_act, guardar_config_fn)
        except Exception as ex_nv:
            log_fn(f"[ERROR] No se pudieron abrir las novedades: {ex_nv}")

    btn_reabrir_onboarding = ft.OutlinedButton(
        content="Asistente inicial",
        icon=ft.Icons.WAVING_HAND_OUTLINED,
        on_click=_reabrir_onboarding_click,
    )
    btn_ver_novedades = ft.OutlinedButton(
        content="Ver novedades",
        icon=ft.Icons.NEW_RELEASES_OUTLINED,
        on_click=_ver_novedades_click,
    )
    tarjeta_actualizaciones = ft.Container(
        bgcolor=SURFACE,
        border=ft.Border.all(1, BORDER),
        border_radius=12,
        padding=16,
        content=ft.Column(
            [
                ft.Text("Actualizaciones y diagnóstico", size=14, weight=ft.FontWeight.BOLD, color=TEXT),
                upd_texto_estado,
                upd_progreso,
                ft.Row([btn_buscar_update, btn_descargar_update, btn_diagnostico, btn_reabrir_onboarding, btn_ver_novedades], spacing=10, wrap=True),
                diag_texto_estado,
            ],
            spacing=8,
            tight=True,
        ),
    )

    # ---------------------------------------- Selector / Descargador de modelo Whisper
    _MODELOS_WHISPER = [
        ("ggml-base.bin", "base (~142 MB · PCs muy humildes / CPU)"),
        ("ggml-small.bin", "small (~466 MB · Recomendado CPU / integrados)"),
        ("ggml-medium.bin", "medium (~1.5 GB · Balance)"),
        ("ggml-large-v3-turbo.bin", "large-v3-turbo (~1.6 GB · GPU dedicada)"),
    ]

    def _dir_whisper_modelos() -> Path:
        try:
            from config_utils import WHISPER_CPP_DIR
            return Path(WHISPER_CPP_DIR)
        except Exception:
            return Path(base_dir_fn()) / "whisper_cpp"

    _modelo_actual_nombre = os.environ.get("WHISPER_CPP_MODEL", "ggml-small.bin")
    _claves_wm = {k for k, _ in _MODELOS_WHISPER}
    if _modelo_actual_nombre not in _claves_wm:
        _modelo_actual_nombre = "ggml-small.bin"

    dd_whisper_modelo = ft.Dropdown(
        label="Modelo de Whisper (whisper.cpp)",
        value=_modelo_actual_nombre,
        options=[ft.DropdownOption(key=k, text=t) for k, t in _MODELOS_WHISPER],
        filled=True,
        fill_color=SURFACE_ALT,
        border={
            ft.ControlState.DEFAULT: ft.OutlineInputBorder(border_radius=10, side=ft.BorderSide(1, BORDER)),
            ft.ControlState.FOCUSED: ft.OutlineInputBorder(border_radius=10, side=ft.BorderSide(1.5, GOLD)),
        },
        text_size=12.5,
        label_style=ft.TextStyle(size=11.5, color=MUTED),
        expand=True,
        dense=True,
    )
    bar_whisper_dl = ft.ProgressBar(value=0.0, visible=False, color=GOLD, bgcolor=SURFACE_ALT)
    lbl_whisper_estado = ft.Text("", size=11.5, color=MUTED)
    estado_wm: dict[str, Any] = {"descargando": False}

    def _refrescar_estado_whisper(_e=None) -> None:
        nom = str(dd_whisper_modelo.value or "ggml-small.bin")
        destino = _dir_whisper_modelos() / nom
        if destino.is_file() and destino.stat().st_size > 10_000_000:
            mb = destino.stat().st_size / (1024 * 1024)
            lbl_whisper_estado.value = f"Instalado ✓ ({mb:.0f} MB) en {destino.parent.name}/"
            lbl_whisper_estado.color = GREEN
        else:
            lbl_whisper_estado.value = f"No descargado en {destino.parent.name}/{nom}"
            lbl_whisper_estado.color = AMBER
        try:
            page.update()
        except Exception:
            pass

    def _descargar_whisper_click(_e=None) -> None:
        if estado_wm["descargando"]:
            return
        import urllib.request

        nom = str(dd_whisper_modelo.value or "ggml-small.bin")
        destino = _dir_whisper_modelos() / nom
        url = f"https://huggingface.co/ggerganov/whisper.cpp/resolve/main/{nom}"
        estado_wm["descargando"] = True
        btn_descargar_wm.disabled = True
        bar_whisper_dl.visible = True
        bar_whisper_dl.value = 0.0
        lbl_whisper_estado.value = f"Descargando {nom}..."
        lbl_whisper_estado.color = GOLD
        try:
            page.update()
        except Exception:
            pass

        def _worker_dl() -> None:
            err = ""
            tmp_p = destino.with_suffix(".tmp")
            try:
                destino.parent.mkdir(parents=True, exist_ok=True)
                req = urllib.request.Request(url, headers={"User-Agent": "ClipsLoL/4.2"})
                with urllib.request.urlopen(req, timeout=30) as resp:
                    total = int(resp.headers.get("Content-Length") or 0)
                    bajado = 0
                    ultimo_pct = -1
                    with open(tmp_p, "wb") as fh:
                        while True:
                            chunk = resp.read(512 * 1024)
                            if not chunk:
                                break
                            fh.write(chunk)
                            bajado += len(chunk)
                            if total > 0:
                                pct = int(bajado * 100 / total)
                                if pct != ultimo_pct and (pct % 2 == 0 or pct == 100):
                                    ultimo_pct = pct
                                    def _ui_p(p=pct, b=bajado, t=total) -> None:
                                        bar_whisper_dl.value = p / 100.0
                                        lbl_whisper_estado.value = f"Descargando {nom}... {p}% ({b/(1024*1024):.0f}/{t/(1024*1024):.0f} MB)"
                                        try:
                                            page.update()
                                        except Exception:
                                            pass
                                    dispatch_ui_fn(_ui_p)
                os.replace(tmp_p, destino)
            except Exception as ex:
                err = str(ex)
                try:
                    tmp_p.unlink(missing_ok=True)
                except OSError:
                    pass

            def _ui_fin() -> None:
                estado_wm["descargando"] = False
                btn_descargar_wm.disabled = False
                bar_whisper_dl.visible = False
                if err:
                    lbl_whisper_estado.value = f"Error descarga: {err[:100]}"
                    lbl_whisper_estado.color = RED
                    mostrar_toast(f"Error descargando {nom}", tipo="error", page=page)
                else:
                    os.environ["WHISPER_CPP_MODEL"] = nom
                    mostrar_toast(f"Modelo {nom} descargado ✓", page=page)
                    _refrescar_estado_whisper()
                try:
                    page.update()
                except Exception:
                    pass

            dispatch_ui_fn(_ui_fin)

        threading.Thread(target=_worker_dl, daemon=True).start()

    def _activar_whisper_click(_e=None) -> None:
        nom = str(dd_whisper_modelo.value or "ggml-small.bin")
        destino = _dir_whisper_modelos() / nom
        if not destino.is_file():
            mostrar_toast(f"Primero descargá {nom}.", tipo="error", page=page)
            return
        os.environ["WHISPER_CPP_MODEL"] = nom
        cfg_p = Path(base_dir_fn()) / "config.json"
        try:
            data = json.loads(cfg_p.read_text(encoding="utf-8")) if cfg_p.is_file() else {}
            if not isinstance(data, dict):
                data = {}
            data["whisper_modelo"] = nom
            tmp_c = cfg_p.with_suffix(".tmp")
            tmp_c.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp_c, cfg_p)
        except Exception:
            pass
        mostrar_toast(f"Modelo activo: {nom} (aplicá al reiniciar si ya cargó).", page=page)
        log_fn(f"[CONFIG] Modelo Whisper seleccionado: {nom}")

    dd_whisper_modelo.on_select = _refrescar_estado_whisper
    btn_descargar_wm = boton("Descargar", icono=ft.Icons.DOWNLOAD, on_click=_descargar_whisper_click)
    btn_usar_wm = boton("Usar este modelo", icono=ft.Icons.CHECK_CIRCLE, primario=True, on_click=_activar_whisper_click)
    _refrescar_estado_whisper()

    tarjeta_whisper_modelo = tarjeta(
        titulo_seccion("Modelo de Whisper", ft.Icons.MIC),
        subtitulo("Elegí y descargá el modelo acorde a tu PC (small recomendado para CPU/integrados, large-v3-turbo para GPU dedicada)."),
        ft.Row([dd_whisper_modelo, btn_descargar_wm, btn_usar_wm], spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
        bar_whisper_dl,
        lbl_whisper_estado,
    )

    # ---------------------------------------------------------- Estilo de textos (Ganchos, CTA y Subtítulos)
    import render_graficos as _rg_cfg
    _est_txt_ini = _rg_cfg.obtener_estilo_texto_activo(config)
    seleccionar_archivo_nativo_windows = ctx.get("seleccionar_archivo_nativo_windows")

    dd_fuente_texto = ft.Dropdown(
        label="Fuente de ganchos y subtítulos",
        value=_est_txt_ini["fuente"],
        options=[ft.DropdownOption(key=k, text=lbl) for k, lbl in _rg_cfg.listar_fuentes_texto()],
        width=310,
        dense=True,
    )
    txt_fuente_custom = ft.TextField(
        label="Ruta fuente personalizada (.ttf / .otf)",
        value=_est_txt_ini["fuente_custom_path"],
        hint_text="Elegí un archivo .ttf o .otf",
        expand=True,
        dense=True,
        visible=(_est_txt_ini["fuente"] == "custom"),
    )
    dd_estilo_tarjeta = ft.Dropdown(
        label="Estilo visual del texto",
        value=_est_txt_ini["estilo_tarjeta"],
        options=[ft.DropdownOption(key=k, text=lbl) for k, lbl in _rg_cfg.listar_estilos_tarjeta()],
        width=340,
        dense=True,
    )
    dd_color_acento_texto = ft.Dropdown(
        label="Color de acento / borde",
        value=_est_txt_ini["color_acento"],
        options=[ft.DropdownOption(key=hx, text=nom) for hx, nom in _rg_cfg.COLORES_ACENTO_TEXTO],
        width=220,
        dense=True,
    )
    dd_ritmo_subtitulos = ft.Dropdown(
        label="Ritmo de subtítulos (todos los juegos)",
        value=_est_txt_ini["ritmo_subtitulos"],
        options=[
            ft.DropdownOption(key="normal", text="Normal (4–6 palabras)"),
            ft.DropdownOption(key="rapido", text="Rápido (2–3 palabras)"),
        ],
        width=240,
        dense=True,
    )
    sw_resaltar_kw = ft.Switch(
        label="Resaltar palabras clave",
        value=bool(_est_txt_ini["resaltar_keywords"]),
        active_color=GOLD,
    )
    sw_barra_progreso = ft.Switch(
        label="Barra de progreso (0 a 100%)",
        value=bool(_est_txt_ini["barra_progreso"]),
        active_color=GOLD,
    )
    sw_micro_zoom_auto = ft.Switch(
        label="Micro-zoom 1.15x en momento clave",
        value=bool(_est_txt_ini["micro_zoom_auto"]),
        active_color=GOLD,
    )
    lbl_escala_texto = ft.Text(f"Tamaño del texto: {int(round(_est_txt_ini['escala'] * 100))}%", size=12, color=TEXT)
    slider_escala_texto = ft.Slider(
        min=0.70,
        max=1.40,
        divisions=14,
        value=float(_est_txt_ini["escala"]),
        width=240,
    )
    img_preview_estilo_texto = ft.Image(
        src="",
        width=480,
        height=284,
        fit=ft.BoxFit.CONTAIN,
        border_radius=10,
    )

    def _estilo_texto_actual() -> dict[str, Any]:
        return _rg_cfg.normalizar_estilo_texto({
            "fuente": dd_fuente_texto.value,
            "fuente_custom_path": txt_fuente_custom.value,
            "escala": slider_escala_texto.value,
            "estilo_tarjeta": dd_estilo_tarjeta.value,
            "color_acento": dd_color_acento_texto.value,
            "ritmo_subtitulos": dd_ritmo_subtitulos.value,
            "barra_progreso": bool(sw_barra_progreso.value),
            "resaltar_keywords": bool(sw_resaltar_kw.value),
            "micro_zoom_auto": bool(sw_micro_zoom_auto.value),
        })

    def _wm_preview_tuple() -> tuple[str, str, str] | None:
        if not bool(watermark_switch.value):
            return None
        nom_w = str(watermark_name.value or "").strip() or "@TuCanal"
        return (str(watermark_platform.value or "Twitch"), nom_w, str(watermark_estilo.value or "original"))

    def _actualizar_preview_estilo_texto(_e=None) -> None:
        if _e is not None:
            ctrl_e = getattr(_e, "control", None)
            data_e = getattr(_e, "data", None)
            if ctrl_e in (dd_fuente_texto, dd_estilo_tarjeta, dd_color_acento_texto, dd_ritmo_subtitulos) and data_e:
                try:
                    ctrl_e.value = str(data_e)
                except Exception:
                    pass
        est_now = _estilo_texto_actual()
        es_custom = est_now["fuente"] == "custom"
        txt_fuente_custom.visible = es_custom
        btn_elegir_fuente_custom.visible = es_custom
        lbl_escala_texto.value = f"Tamaño del texto: {int(round(est_now['escala'] * 100))}%"
        try:
            b64_txt = _rg_cfg.generar_preview_estilo_texto_base64(
                est_now, watermark_preview=_wm_preview_tuple()
            )
            if b64_txt:
                img_preview_estilo_texto.src = f"data:image/png;base64,{b64_txt}"
        except Exception:
            pass
        try:
            unsaved_indicator.visible = True
        except Exception:
            pass
        try:
            page.update()
        except Exception:
            pass

    def _elegir_fuente_custom_click(_e=None) -> None:
        if not callable(seleccionar_archivo_nativo_windows):
            mostrar_toast("Pegá la ruta del archivo .ttf o .otf en el campo.", tipo="info", page=page)
            return
        try:
            ruta_f = seleccionar_archivo_nativo_windows(
                filtro="Fuentes (*.ttf;*.otf;*.ttc)|*.ttf;*.otf;*.ttc|Todos (*.*)|*.*"
            )
        except Exception:
            ruta_f = None
        if ruta_f:
            txt_fuente_custom.value = str(ruta_f)
            dd_fuente_texto.value = "custom"
            _actualizar_preview_estilo_texto()

    btn_elegir_fuente_custom = boton(
        "Cargar .ttf/.otf",
        icono=ft.Icons.UPLOAD_FILE,
        on_click=_elegir_fuente_custom_click,
    )
    btn_elegir_fuente_custom.visible = (_est_txt_ini["fuente"] == "custom")

    dd_fuente_texto.on_select = _actualizar_preview_estilo_texto
    dd_estilo_tarjeta.on_select = _actualizar_preview_estilo_texto
    dd_color_acento_texto.on_select = _actualizar_preview_estilo_texto
    dd_ritmo_subtitulos.on_select = _actualizar_preview_estilo_texto
    sw_resaltar_kw.on_change = _actualizar_preview_estilo_texto
    sw_barra_progreso.on_change = _actualizar_preview_estilo_texto
    sw_micro_zoom_auto.on_change = _actualizar_preview_estilo_texto
    slider_escala_texto.on_change = _actualizar_preview_estilo_texto
    txt_fuente_custom.on_change = _actualizar_preview_estilo_texto

    try:
        _b64_ini_txt = _rg_cfg.generar_preview_estilo_texto_base64(
            _est_txt_ini, watermark_preview=_wm_preview_tuple()
        )
        if _b64_ini_txt:
            img_preview_estilo_texto.src = f"data:image/png;base64,{_b64_ini_txt}"
    except Exception:
        pass

    tarjeta_estilo_texto = tarjeta(
        titulo_seccion("Estilo de textos, fuentes y subtítulos", ft.Icons.FONT_DOWNLOAD),
        subtitulo("Personalizá fuentes (también se usa en miniaturas de Videos Largos), estilos sin fondo, ritmo de subtítulos y extras de retención."),
        ft.Row([dd_fuente_texto, dd_estilo_tarjeta], spacing=10, wrap=True),
        ft.Row([txt_fuente_custom, btn_elegir_fuente_custom], spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
        ft.Row(
            [
                dd_color_acento_texto,
                dd_ritmo_subtitulos,
                ft.Column([lbl_escala_texto, slider_escala_texto], spacing=2, tight=True),
            ],
            spacing=14,
            wrap=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        ft.Row(
            [sw_resaltar_kw, sw_barra_progreso, sw_micro_zoom_auto],
            spacing=16,
            wrap=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        ft.Container(
            bgcolor="#0B111A",
            border=ft.Border.all(1, BORDER),
            border_radius=12,
            padding=8,
            alignment=ft.Alignment.CENTER,
            content=img_preview_estilo_texto,
        ),
    )

    # Secciones de contenido (5 pestañas horizontales — elimina doble sidebar para ganar +210px de ancho)
    sec_proveedores = ft.Column([tarjeta_proveedores], scroll=ft.ScrollMode.AUTO, expand=True, spacing=14)
    sec_parametros = ft.Column([tarjeta_parametros], scroll=ft.ScrollMode.AUTO, expand=True, spacing=14)
    sec_encuadre = ft.Column([tarjeta_encuadre], scroll=ft.ScrollMode.AUTO, expand=True, spacing=14)
    sec_textos = ft.Column([tarjeta_estilo_texto], scroll=ft.ScrollMode.AUTO, expand=True, spacing=14)
    sec_avanzado = ft.Column([tarjeta_avanzado_general, tarjeta_whisper_modelo, tarjeta_respaldos, tarjeta_actualizaciones], scroll=ft.ScrollMode.AUTO, expand=True, spacing=14)

    config_content = ft.Container(expand=True, content=sec_proveedores)
    _TABS_CONFIG = [
        ("Proveedores de IA", ft.Icons.BOLT, sec_proveedores),
        ("Parámetros de corte", ft.Icons.TUNE, sec_parametros),
        ("Encuadre y overlay", ft.Icons.CROP, sec_encuadre),
        ("Textos y fuentes", ft.Icons.FONT_DOWNLOAD, sec_textos),
        ("Avanzado", ft.Icons.SETTINGS_APPLICATIONS, sec_avanzado),
    ]
    _btns_tabs_cfg: dict[str, ft.Button] = {}

    def _ir_seccion_config(nombre: str) -> None:
        mapa = {nom: sec for nom, _ico, sec in _TABS_CONFIG}
        objetivo = nombre if nombre in mapa else "Proveedores de IA"
        try:
            config_content.content = mapa[objetivo]
        except Exception:
            pass
        for nom, bt in _btns_tabs_cfg.items():
            act = nom == objetivo
            bt.bgcolor = ft.Colors.with_opacity(0.14, GOLD) if act else SURFACE_ALT
            bt.color = "#B1A9FF" if act else MUTED
            bt.icon_color = "#B1A9FF" if act else MUTED
            bt.style = ft.ButtonStyle(
                shape=ft.RoundedRectangleBorder(radius=9),
                side=ft.BorderSide(1, ft.Colors.with_opacity(0.35, GOLD) if act else BORDER),
                elevation=0,
                padding=ft.Padding.symmetric(horizontal=12, vertical=6),
                text_style=ft.TextStyle(size=12, weight=ft.FontWeight.W_600 if act else ft.FontWeight.W_500),
            )
        try:
            page.update()
        except Exception:
            pass

    for idx_tc, (nom_tc, ico_tc, _sec_tc) in enumerate(_TABS_CONFIG):
        act0 = idx_tc == 0
        _btns_tabs_cfg[nom_tc] = ft.Button(
            content=nom_tc,
            icon=ico_tc,
            icon_color="#B1A9FF" if act0 else MUTED,
            height=34,
            bgcolor=ft.Colors.with_opacity(0.14, GOLD) if act0 else SURFACE_ALT,
            color="#B1A9FF" if act0 else MUTED,
            style=ft.ButtonStyle(
                shape=ft.RoundedRectangleBorder(radius=9),
                side=ft.BorderSide(1, ft.Colors.with_opacity(0.35, GOLD) if act0 else BORDER),
                elevation=0,
                padding=ft.Padding.symmetric(horizontal=12, vertical=6),
                text_style=ft.TextStyle(size=12, weight=ft.FontWeight.W_600 if act0 else ft.FontWeight.W_500),
            ),
            on_click=lambda e, t=nom_tc: _ir_seccion_config(t),
        )

    config_tabs_bar = ft.Container(
        bgcolor=SURFACE,
        border=ft.Border.all(1, BORDER),
        border_radius=12,
        padding=ft.Padding.symmetric(horizontal=10, vertical=8),
        content=ft.Row(
            list(_btns_tabs_cfg.values()),
            spacing=8,
            wrap=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
    )

    config_bottom_bar = ft.Container(
        bgcolor=SURFACE,
        border=ft.Border.all(1, BORDER),
        border_radius=12,
        padding=ft.Padding.symmetric(horizontal=14, vertical=8),
        content=ft.Row(
            [
                unsaved_indicator,
                ft.Container(expand=True),
                ft.Button(
                    content="Descartar",
                    height=36,
                    bgcolor=SURFACE_ALT,
                    color=TEXT,
                    style=ft.ButtonStyle(
                        shape=ft.RoundedRectangleBorder(radius=8),
                        side=ft.BorderSide(1, BORDER),
                        elevation=0,
                        padding=ft.Padding.symmetric(horizontal=14, vertical=6),
                    ),
                    on_click=descartar_config,
                ),
                ft.Button(
                    content="Guardar configuración",
                    icon=ft.Icons.SAVE,
                    bgcolor=GOLD,
                    color="#FFFFFF",
                    height=36,
                    style=ft.ButtonStyle(
                        shape=ft.RoundedRectangleBorder(radius=8),
                        elevation=0,
                        padding=ft.Padding.symmetric(horizontal=14, vertical=6),
                    ),
                    on_click=guardar_configuracion,
                ),
            ],
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
    )

    vista_config = ft.Column(
        [
            config_tabs_bar,
            config_content,
            config_bottom_bar,
        ],
        spacing=10,
        expand=True,
    )

    def _sincronizar_layout_desde_config() -> None:
        try:
            preset_val = config.get("layout_preset") or config.get("preset_encuadre")
            if preset_val:
                preset_dropdown.value = str(preset_val)
            if "mostrar_camara" in config:
                cam_switch.value = bool(config.get("mostrar_camara"))
            if "mostrar_kda" in config:
                kda_switch.value = bool(config.get("mostrar_kda"))
            c_cam = config.get("camara") if isinstance(config.get("camara"), dict) else {}
            if c_cam:
                cam_x.value = str(c_cam.get("x", cam_x.value))
                cam_y.value = str(c_cam.get("y", cam_y.value))
                cam_w.value = str(c_cam.get("w", c_cam.get("ancho", cam_w.value)))
                cam_h.value = str(c_cam.get("h", c_cam.get("alto", cam_h.value)))
            c_kda = config.get("kda") if isinstance(config.get("kda"), dict) else {}
            if c_kda:
                kda_x.value = str(c_kda.get("x", kda_x.value))
                kda_y.value = str(c_kda.get("y", kda_y.value))
                kda_w.value = str(c_kda.get("w", c_kda.get("ancho", kda_w.value)))
                kda_h.value = str(c_kda.get("h", c_kda.get("alto", kda_h.value)))
        except Exception:
            pass

    return {
        "vista": vista_config,
        "chip_actualizacion": chip_actualizacion,
        "aplicar_resultado_update": _aplicar_resultado_update,
        "ir_seccion": _ir_seccion_config,
        "perfil_juego_dropdown": perfil_juego_dropdown,
        "sincronizar_layout_desde_config": _sincronizar_layout_desde_config,
    }


__all__ = ["construir_vista_config"]
