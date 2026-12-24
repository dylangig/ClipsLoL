"""ui/publicador.py — Vista Publicador (cola de publicación, programador, inspector de copy y portada 9:16)."""

import gc
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import webbrowser
from pathlib import Path

import flet as ft

try:
    import banco_estilo as _banco_estilo
except Exception:
    _banco_estilo = None

from ui.tema import (
    AMBER,
    BORDER,
    CYAN,
    GOLD,
    GREEN,
    MUTED,
    RED,
    SURFACE,
    SURFACE_ALT,
    TEXT,
    abrir_dialogo,
    badge_estado,
    boton,
    campo,
    cerrar_dialogo,
    mostrar_toast,
    tarjeta,
    titulo_seccion,
)

_ESTADOS_COMPLETADOS_UI = ("publicado", "programado", "published", "scheduled")


def normalizar_plataformas_objetivo_ui(plataformas_objetivo=None) -> set[str]:
    """Devuelve el conjunto de plataformas objetivo activas ('youtube', 'tiktok' o ambas)."""
    if isinstance(plataformas_objetivo, (list, tuple, set)):
        req = set()
        for it in plataformas_objetivo:
            s = str(it or "").lower().strip()
            if "youtube" in s or s == "yt":
                req.add("youtube")
            if "tiktok" in s or s == "tt":
                req.add("tiktok")
        return req or {"youtube", "tiktok"}
    txt = str(plataformas_objetivo or "").lower().strip()
    if "youtube" in txt and "tiktok" not in txt:
        return {"youtube"}
    if "tiktok" in txt and "youtube" not in txt:
        return {"tiktok"}
    if txt in ("yt", "solo_youtube", "solo-youtube"):
        return {"youtube"}
    if txt in ("tt", "solo_tiktok", "solo-tiktok"):
        return {"tiktok"}
    return {"youtube", "tiktok"}


def clip_completado_en_plataformas(clave: str, clips_reg: dict, plataformas_objetivo=None) -> bool:
    """True únicamente cuando TODAS las plataformas objetivo están publicadas o programadas."""
    entrada = clips_reg.get(clave, {}) if isinstance(clips_reg, dict) else {}
    if not isinstance(entrada, dict):
        return False
    req = normalizar_plataformas_objetivo_ui(plataformas_objetivo)
    for plat in req:
        info = entrada.get(plat)
        est = str(info.get("estado") or "").lower().strip() if isinstance(info, dict) else ""
        if est not in _ESTADOS_COMPLETADOS_UI:
            return False
    return True


def calcular_estado_badge_cola(clave: str, clips_reg: dict, plataformas_objetivo=None) -> tuple[str, str]:
    """Calcula (texto_badge, color) para un clip de la cola según el registro y las plataformas activas."""
    entrada = clips_reg.get(clave, {}) if isinstance(clips_reg, dict) else {}
    if not isinstance(entrada, dict):
        entrada = {}
    req = normalizar_plataformas_objetivo_ui(plataformas_objetivo)
    yt = entrada.get("youtube") if isinstance(entrada.get("youtube"), dict) else None
    tt = entrada.get("tiktok") if isinstance(entrada.get("tiktok"), dict) else None
    est_yt = str(yt.get("estado") or "").lower().strip() if yt else ""
    est_tt = str(tt.get("estado") or "").lower().strip() if tt else ""
    estados_map = {"youtube": est_yt, "tiktok": est_tt}
    estados_req = [estados_map[p] for p in ("youtube", "tiktok") if p in req and estados_map[p]]

    if any(s == "error" for s in estados_req):
        return "Error", RED
    if any(s == "en_progreso" for s in estados_req):
        return "En progreso", GOLD

    if clip_completado_en_plataformas(clave, clips_reg, req):
        for plat_key, plat_lbl, info in (("youtube", "YT", yt), ("tiktok", "TT", tt)):
            if plat_key not in req or not isinstance(info, dict):
                continue
            if str(info.get("estado") or "").lower().strip() in ("programado", "scheduled"):
                prog_date = info.get("programado_para")
                if prog_date:
                    try:
                        from datetime import datetime as _dt
                        dt = _dt.fromisoformat(str(prog_date).replace("Z", "+00:00"))
                        local = dt.astimezone()
                        return f"Programado {plat_lbl} ({local.strftime('%d/%m %H:%M')})", CYAN
                    except Exception:
                        pass
                return f"Programado {plat_lbl}", CYAN
        return "Publicado", GREEN

    yt_done = est_yt in _ESTADOS_COMPLETADOS_UI
    tt_done = est_tt in _ESTADOS_COMPLETADOS_UI
    if tt_done and "youtube" in req and not yt_done:
        return "Parcial (falta YT)", AMBER
    if yt_done and "tiktok" in req and not tt_done:
        return "Parcial (falta TT)", AMBER

    return "Pendiente", MUTED


def construir_vista_publicador(ctx: dict) -> dict:
    """Construye la vista Publicador y devuelve sus controles/callbacks compartidos."""
    page = ctx["page"]
    config = ctx["config"]
    log = ctx["log_fn"]
    _dispatch_ui = ctx["dispatch_ui_fn"]
    publicador = ctx.get("publicador")
    generador_copy = ctx.get("generador_copy")
    generador_portada = ctx.get("generador_portada")
    titulos_ia = ctx.get("titulos_ia")
    render_graficos = ctx.get("render_graficos")
    BASE_DIR = ctx["BASE_DIR"]
    SCRIPT_DIR = ctx["SCRIPT_DIR"]
    SIN_VENTANA = ctx["SIN_VENTANA"]
    TIENE_VIDEO = ctx["TIENE_VIDEO"]
    Video = ctx.get("Video")
    player_host = ctx["player_host"]
    _seek_player_async = ctx["seek_player_async"]
    _borrar_ruta_con_reintentos = ctx["borrar_ruta_con_reintentos"]
    _fmt_seg = ctx["fmt_seg"]
    comando_publicador = ctx["comando_publicador"]
    guardar_config = ctx["guardar_config"]
    abrir_en_explorador = ctx["abrir_en_explorador"]
    _obtener_duracion_video_edicion = ctx["obtener_duracion_video_edicion"]
    recortar_video_clip = ctx["recortar_video_clip"]
    actualizar_preview_portada = ctx["actualizar_preview_portada"]
    _base_dir = ctx["base_dir_fn"]
    _config_path = ctx["config_path_fn"]
    _clips_dir = ctx["clips_dir_fn"]
    _cola_dir = ctx["cola_dir_fn"]
    _registro_path = ctx["registro_path_fn"]
    chip_proxima_pub = ctx["chip_proxima_pub"]

    def _on_pub_range_change(e=None) -> None:
        try:
            s = float(pub_range_slider.start_value)
            en = float(pub_range_slider.end_value)
        except Exception:
            return
        pub_inicio_lbl.value = f"Inicio: {_fmt_seg(s)}"
        pub_sel_lbl.value = f"Duración seleccionada: {max(0.0, en - s):.1f} s"
        pub_fin_lbl.value = f"Fin: {_fmt_seg(en)}"
        pub_range_slider._prev = (s, en)
        # Si hubiera reproductor visible, seek
        try:
            if TIENE_VIDEO and isinstance(player_host.content, Video):
                page.run_task(_seek_player_async, player_host.content, s)
        except Exception:
            pass
        try:
            page.update()
        except Exception:
            pass


    # ---------------------------------------------------------- Vista Publicador
    estado_pub = {"proceso": None, "running": False, "cancelado": False}
    clip_pub_actual = {"path": None}
    _cola_dur_cache: dict[tuple[str, float, int], float] = {}
    _cola_gen_state = {"id": 0}

    def _publicador_en_ejecucion() -> bool:
        if estado_pub.get("running") or estado_pub.get("proceso") is not None:
            return True
        if publicador is not None and hasattr(publicador, "_lock_activo"):
            try:
                return bool(publicador._lock_activo())
            except Exception:
                return False
        return False

    def _env_subproceso_pub() -> dict[str, str]:
        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        return env

    async def _pausar_player_pub_async(player_obj) -> None:
        try:
            if player_obj is not None and hasattr(player_obj, "pause"):
                await player_obj.pause()
        except Exception:
            pass

    def _liberar_reproductor_pub() -> None:
        try:
            if TIENE_VIDEO and Video is not None and isinstance(player_host.content, Video):
                player_ref = player_host.content
                try:
                    player_ref.playlist = []
                    player_ref.update()
                except Exception:
                    pass
                player_host.content = None
                try:
                    page.update()
                except Exception:
                    pass
                try:
                    page.run_task(_pausar_player_pub_async, player_ref)
                except Exception:
                    pass
        except Exception:
            pass

    pub_intervalo = campo(
        "Intervalo (horas)",
        value=str(config.get("intervalo_horas", 4)),
        width=140,
    )
    pub_plataformas = ft.Dropdown(
        label="Plataformas",
        value="Ambas (YouTube + TikTok)",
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
            ft.DropdownOption(key="Ambas (YouTube + TikTok)", text="Ambas (YouTube + TikTok)"),
            ft.DropdownOption(key="Solo YouTube", text="Solo YouTube"),
            ft.DropdownOption(key="Solo TikTok", text="Solo TikTok"),
        ],
        width=260,
    )
    pub_estilo = ft.Dropdown(
        label="Estilo de gancho",
        value=str(config.get("estilo_copy", "mixto")),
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
            ft.DropdownOption(key="mixto", text="mixto"),
            ft.DropdownOption(key="tryhard", text="tryhard"),
            ft.DropdownOption(key="humor", text="humor"),
        ],
        width=160,
    )
    pub_visibilidad = ft.Dropdown(
        label="Visibilidad",
        value=(publicador._normalizar_visibilidad(config.get("visibilidad", "publico"))
               if publicador is not None else str(config.get("visibilidad", "publico"))),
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
            ft.DropdownOption(key="publico", text="Público"),
            ft.DropdownOption(key="no_listado", text="No listado / Amigos"),
            ft.DropdownOption(key="privado", text="Privado / Solo yo"),
        ],
        width=200,
    )
    pub_cta = campo(
        "CTA principal",
        value=str(config.get("cta_principal", "Seguime para más jugadas y streams en vivo")),
        expand=True,
    )
    pub_link = campo(
        "Link principal",
        value=str(config.get("link_principal", "")),
        expand=True,
    )
    pub_hashtags = campo(
        "Hashtags base (separados por comas o espacios)",
        value=" ".join(config.get("hashtags_base", []) or []),
        expand=True,
    )

    def _guardar_hashtags_base_rapido(e=None, notificar: bool = False) -> None:
        raw_tags = (pub_hashtags.value or "").replace(",", " ").split()
        nuevos = [t if t.startswith("#") else f"#{t}" for t in raw_tags if t]
        if config.get("hashtags_base") == nuevos and not notificar:
            return
        config["hashtags_base"] = nuevos
        guardar_config(config)
        if notificar:
            mostrar_toast("Hashtags guardados ✓", page=page)
            log(f"Hashtags base guardados: {' '.join(nuevos)}")

    pub_hashtags.on_blur = lambda e: _guardar_hashtags_base_rapido(e, notificar=False)
    btn_guardar_hashtags = boton(
        "Guardar #",
        icono=ft.Icons.SAVE,
        on_click=lambda e: _guardar_hashtags_base_rapido(e, notificar=True),
    )
    pub_mover = ft.Checkbox(
        label="Mover al publicar",
        value=bool(config.get("mover_al_publicar", True)),
        fill_color=GOLD,
    )
    pub_auto_rellenar = ft.Switch(
        label="Auto-rellenar desde Clips_Listos si la cola está vacía",
        value=bool(config.get("auto_rellenar_cola", True)),
        active_color=GOLD,
    )
    pub_auto_comentar_yt = ft.Switch(
        label="Primer comentario automático en YouTube (pregunta de interacción)",
        value=bool(config.get("auto_comentar_youtube", True)),
        active_color=GOLD,
    )
    pub_puntaje_minimo_auto = campo(
        "Puntaje mínimo",
        value=str(config.get("puntaje_minimo_auto", 0)),
        width=140,
    )
    pub_max_yt_dia = campo(
        "Tope diario YT (0=sin tope)",
        value=str(config.get("max_publicaciones_dia", 2)),
        width=185,
    )
    pub_max_tt_dia = campo(
        "Tope diario TikTok (0=sin tope)",
        value=str(config.get("max_publicaciones_tiktok_dia", config.get("max_publicaciones_dia", 2))),
        width=205,
    )
    pub_estado = ft.Text("", size=12, color=GREEN)

    pub_progress_ring = ft.ProgressRing(width=16, height=16, stroke_width=2, visible=False)
    pub_estado_cola = ft.Text(
        "Iniciando motor y abriendo navegador...",
        size=12,
        color=MUTED,
        visible=False,
    )
    pub_progress_bar = ft.ProgressBar(visible=False)
    pub_progress_row = ft.Row(
        [pub_progress_ring, pub_estado_cola, pub_progress_bar],
        spacing=10,
        visible=False,
    )

    lista_cola = ft.ListView(expand=True, spacing=6, padding=0)
    lista_prog = ft.ListView(expand=True, spacing=4, padding=0)
    lista_hist = ft.ListView(expand=True, spacing=4, padding=0)
    pub_prog_titulo = ft.Text("Próximos programados (0)", size=12, weight=ft.FontWeight.W_600, color=TEXT)
    pub_hist_titulo = ft.Text("Historial ya subidos (0)", size=12, weight=ft.FontWeight.W_600, color=MUTED)

    pub_titulo = campo("Título YouTube", expand=True)
    pub_contador = ft.Text("0/90", size=11, weight=ft.FontWeight.W_600, color=MUTED)
    pub_sin_guardar = ft.Text("Sin guardar", size=11, weight=ft.FontWeight.W_600, color=AMBER, visible=False)
    pub_descripcion = ft.TextField(
        label="Descripción YouTube",
        multiline=True,
        min_lines=4,
        max_lines=8,
        expand=True,
        content_padding=ft.Padding.symmetric(horizontal=12, vertical=10),
        filled=True,
        fill_color=SURFACE_ALT,
        text_size=13,
        border={
            ft.ControlState.DEFAULT: ft.OutlineInputBorder(
                border_radius=12, side=ft.BorderSide(1, BORDER)
            ),
            ft.ControlState.FOCUSED: ft.OutlineInputBorder(
                border_radius=12, side=ft.BorderSide(1.5, GOLD)
            ),
        },
    )
    pub_caption = ft.TextField(
        label="Caption TikTok",
        multiline=True,
        min_lines=4,
        max_lines=8,
        expand=True,
        content_padding=ft.Padding.symmetric(horizontal=12, vertical=10),
        filled=True,
        fill_color=SURFACE_ALT,
        text_size=13,
        border={
            ft.ControlState.DEFAULT: ft.OutlineInputBorder(
                border_radius=12, side=ft.BorderSide(1, BORDER)
            ),
            ft.ControlState.FOCUSED: ft.OutlineInputBorder(
                border_radius=12, side=ft.BorderSide(1.5, GOLD)
            ),
        },
    )
    pub_comentario_yt = campo(
        "1er comentario (YouTube auto / TikTok copiar)",
        hint_text="Pregunta corta de debate (ej. ¿Skill issue o champ roto?)",
        expand=True,
    )
    pub_comentar_yt = ft.Checkbox(
        label="Auto-comentar en YT",
        value=True,
        active_color=GOLD,
        check_color="#FFFFFF",
    )
    _clipboard_pub = ft.Clipboard()
    try:
        page.services.append(_clipboard_pub)
    except Exception:
        pass
    _sug_comentario_idx = {"i": 0}

    pub_campeon = campo(
        "Campeón / Contexto del clip",
        expand=True,
    )

    pub_texto_portada = campo(
        "Texto de portada",
        expand=True,
    )
    pub_portada_placeholder = ft.Container(
        width=216,
        height=384,
        bgcolor="#080D16",
        border_radius=12,
        padding=16,
        alignment=ft.Alignment.CENTER,
        content=ft.Column(
            [
                ft.Container(
                    width=44,
                    height=44,
                    border_radius=12,
                    bgcolor=ft.Colors.with_opacity(0.12, GOLD),
                    border=ft.Border.all(1, ft.Colors.with_opacity(0.32, GOLD)),
                    alignment=ft.Alignment.CENTER,
                    content=ft.Icon(ft.Icons.IMAGE_OUTLINED, size=22, color=GOLD),
                ),
                ft.Text(
                    "Sin portada",
                    size=12,
                    weight=ft.FontWeight.W_600,
                    color=TEXT,
                    text_align=ft.TextAlign.CENTER,
                ),
                ft.Text(
                    "Pulsá Regenerar Portada para generarla",
                    size=11,
                    color=MUTED,
                    text_align=ft.TextAlign.CENTER,
                ),
            ],
            spacing=6,
            tight=True,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
        ),
    )
    contenedor_preview_portada = ft.Container(
        width=216,
        height=384,
        bgcolor="#080D16",
        border=ft.Border.all(1.5, ft.Colors.with_opacity(0.35, GOLD)),
        border_radius=14,
        clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
        content=pub_portada_placeholder,
    )
    pub_portada_aviso = ft.Text("La portada no coincide con el texto · Regenerar", size=11, color=AMBER, visible=False)

    pub_opciones_row = ft.Row(wrap=True, spacing=6)
    pub_opciones_actuales: list = []
    pub_badge_ia = ft.Text("Modo local", size=11.5, color=AMBER, tooltip="")

    def actualizar_contador_pub(e=None) -> None:
        n = len(pub_titulo.value or "")
        pub_contador.value = f"{n}/90"
        pub_contador.color = RED if n > 90 else MUTED
        try:
            page.update()
        except Exception:
            pass

    pub_inicio_lbl = ft.Text("Inicio: 00:00.0", size=11, color=MUTED)
    pub_sel_lbl = ft.Text("Duración seleccionada: 0.0 s", size=11, color=MUTED)
    pub_fin_lbl = ft.Text("Fin: 00:00.0", size=11, color=MUTED)
    pub_range_slider = ft.RangeSlider(min=0, max=1, start_value=0, end_value=1, divisions=1, active_color=GOLD, inactive_color=BORDER)
    pub_range_slider.on_change = lambda e: _on_pub_range_change(e)
    pub_duracion = ft.Text("", size=11, color=MUTED)

    def _video_path_pub(clip=None) -> Path | None:
        if clip is None:
            clip = clip_pub_actual.get("path")
        if not clip:
            return None
        p = Path(clip)
        if p.is_file():
            return p
        return p / "video.mp4"

    def _actualizar_restaurar_pub() -> None:
        vp = _video_path_pub()
        if vp is None:
            btn_restaurar_pub.visible = False
            return
        backup_full = vp.with_name(vp.stem + ".full.orig" + vp.suffix)
        backup_orig = vp.with_name(vp.stem + ".orig" + vp.suffix)
        btn_restaurar_pub.visible = bool(backup_full.exists() or backup_orig.exists())

    def recortar_clip_pub(e=None) -> None:
        clip = clip_pub_actual.get("path")
        if not clip:
            log("[AVISO] Seleccioná un clip primero.")
            page.update()
            return
        vp = _video_path_pub(clip)
        if vp is None:
            return
        try:
            inicio = float(pub_range_slider.start_value)
        except (TypeError, ValueError):
            inicio = 0.0
        try:
            fin = float(pub_range_slider.end_value)
        except (TypeError, ValueError):
            fin = 0.0

        _liberar_reproductor_pub()

        def worker():
            try:
                time.sleep(0.25)
                recortar_video_clip(vp, inicio, fin)

                def _ok_pub():
                    try:
                        dur = _obtener_duracion_video_edicion(vp)
                        pub_duracion.value = f"Duración: {dur:.1f} s"
                        pub_range_slider.min = 0
                        pub_range_slider.max = dur if dur > 0 else 1
                        pub_range_slider.start_value = 0
                        pub_range_slider.end_value = dur if dur > 0 else 1
                        pub_range_slider.divisions = max(1, int(dur * 2)) if dur > 0 else 1
                        pub_inicio_lbl.value = "Inicio: 00:00.0"
                        pub_sel_lbl.value = f"Duración seleccionada: {dur:.1f} s"
                        pub_fin_lbl.value = f"Fin: {_fmt_seg(dur)}"
                        pub_range_slider._prev = (0.0, float(dur))
                    except Exception:
                        pass
                    log(f"[OK] Clip recortado: {vp.name}")
                    try:
                        seleccionar_clip_cola(clip)
                    except Exception:
                        pass
                    try:
                        mostrar_toast("Clip recortado", page=page)
                    except Exception:
                        pass

                _dispatch_ui(_ok_pub)
            except Exception as ex:
                def _err_pub():
                    try:
                        mostrar_toast(f"Error recortando clip: {ex}", tipo="error", page=page)
                    except Exception:
                        pass
                    log(f"[ERROR] Error recortando clip: {ex}")
                _dispatch_ui(_err_pub)

            def _fin_pub2():
                _actualizar_restaurar_pub()
                page.update()

            _dispatch_ui(_fin_pub2)

        threading.Thread(target=worker, daemon=True).start()

    def restaurar_original_pub(e=None) -> None:
        clip = clip_pub_actual.get("path")
        vp = _video_path_pub(clip)
        if vp is None:
            return
        backup_full = vp.with_name(vp.stem + ".full.orig" + vp.suffix)
        backup_orig = vp.with_name(vp.stem + ".orig" + vp.suffix)
        if not backup_full.exists() and not backup_orig.exists():
            log("[AVISO] No hay respaldo original.")
            page.update()
            return
        _liberar_reproductor_pub()
        try:
            btn_restaurar_pub.disabled = True
            page.update()
        except Exception:
            pass

        def _worker_restaurar() -> None:
            err_msg = ""
            try:
                time.sleep(0.3)
                gc.collect()
                origen = backup_full if backup_full.exists() else backup_orig
                es_full = origen == backup_full
                ultimo_err: Exception | None = None
                for intento in range(6):
                    try:
                        os.replace(origen, vp)
                        ultimo_err = None
                        break
                    except (PermissionError, OSError) as ex_rep:
                        ultimo_err = ex_rep
                        if intento < 5:
                            gc.collect()
                            time.sleep(0.25)
                if ultimo_err is not None:
                    raise ultimo_err
                if es_full:
                    try:
                        backup_orig.unlink(missing_ok=True)
                    except OSError:
                        pass
            except Exception as ex:
                err_msg = str(ex)

            def _fin_restaurar() -> None:
                try:
                    btn_restaurar_pub.disabled = False
                except Exception:
                    pass
                if err_msg:
                    log(f"[ERROR] Error restaurando: {err_msg}")
                    try:
                        mostrar_toast(f"Error restaurando: {err_msg}", tipo="error", page=page)
                    except Exception:
                        pass
                else:
                    log(f"Original restaurado: {vp.name}")
                    try:
                        dur = _obtener_duracion_video_edicion(vp)
                        pub_duracion.value = f"Duración: {dur:.1f} s"
                        pub_range_slider.min = 0
                        pub_range_slider.max = dur if dur > 0 else 1
                        pub_range_slider.start_value = 0
                        pub_range_slider.end_value = dur if dur > 0 else 1
                        pub_range_slider.divisions = max(1, int(dur * 2)) if dur > 0 else 1
                        pub_inicio_lbl.value = "Inicio: 00:00.0"
                        pub_sel_lbl.value = f"Duración seleccionada: {dur:.1f} s"
                        pub_fin_lbl.value = f"Fin: {_fmt_seg(dur)}"
                        pub_range_slider._prev = (0.0, float(dur))
                    except Exception:
                        pass
                    try:
                        mostrar_toast("Original restaurado", page=page)
                    except Exception:
                        pass
                _actualizar_restaurar_pub()
                page.update()

            _dispatch_ui(_fin_restaurar)

        threading.Thread(target=_worker_restaurar, daemon=True).start()

    btn_recortar_pub = boton("Recortar Video", icono=ft.Icons.CONTENT_CUT, on_click=lambda e: recortar_clip_pub())
    btn_restaurar_pub = boton("Restaurar Original", icono=ft.Icons.RESTORE, on_click=lambda e: restaurar_original_pub())

    pub_titulo.on_change = actualizar_contador_pub

    def _marcar_sin_guardar_pub(e=None) -> None:
        try:
            pub_sin_guardar.visible = True
        except Exception:
            pass
        try:
            page.update()
        except Exception:
            pass

    pub_titulo.on_change = lambda e: (actualizar_contador_pub(e), _marcar_sin_guardar_pub(e))
    pub_texto_portada.on_change = lambda e: (setattr(pub_portada_aviso, "visible", True), page.update())
    pub_comentario_yt.on_change = _marcar_sin_guardar_pub
    pub_comentar_yt.on_change = _marcar_sin_guardar_pub

    def _pool_comentarios_debate() -> list[str]:
        pool: list[str] = []
        vistos: set[str] = set()
        if _banco_estilo is not None and hasattr(_banco_estilo, "obtener_pool_ctas_fallback"):
            try:
                for c in (_banco_estilo.obtener_pool_ctas_fallback() or []):
                    s = str(c or "").strip()
                    if s and s.lower() not in vistos:
                        vistos.add(s.lower())
                        pool.append(s)
            except Exception:
                pass
        if titulos_ia is not None and hasattr(titulos_ia, "_BANCO_CTA_POR_EVENTO"):
            try:
                for vals in titulos_ia._BANCO_CTA_POR_EVENTO.values():
                    for c in vals:
                        s = str(c or "").strip()
                        if s and s.lower() not in vistos:
                            vistos.add(s.lower())
                            pool.append(s)
            except Exception:
                pass
        if not pool:
            pool = [
                "¿Acá me regalé o el jungla durmió?",
                "¿Qué elo le das a esto?",
                "¿Skill issue o champ roto?",
                "¿La peleabas o te ibas?",
                "¿Flasheabas ahí o te la bancabas?",
            ]
        return pool

    def _sugerir_comentario_clip(e=None) -> None:
        pool = _pool_comentarios_debate()
        actual = (pub_comentario_yt.value or "").strip().lower()
        elegido = ""
        for paso in range(len(pool)):
            idx = (_sug_comentario_idx["i"] + paso) % len(pool)
            cand = pool[idx]
            if cand.lower() != actual or len(pool) == 1:
                elegido = cand
                _sug_comentario_idx["i"] = (idx + 1) % len(pool)
                break
        if not elegido and pool:
            elegido = pool[0]
        pub_comentario_yt.value = elegido
        _marcar_sin_guardar_pub()

    async def _copiar_comentario_tiktok(e=None) -> None:
        texto = (pub_comentario_yt.value or "").strip()
        if not texto:
            mostrar_toast("Escribí o sugerí un comentario primero.", tipo="aviso", page=page)
            return
        copiado = False
        try:
            await _clipboard_pub.set(texto)
            copiado = True
        except Exception:
            pass
        if not copiado:
            try:
                page.set_clipboard(texto)
                copiado = True
            except Exception:
                pass
        if not copiado and os.name == "nt":
            try:
                subprocess.run(
                    ["clip"],
                    input=texto,
                    text=True,
                    encoding="utf-8",
                    check=False,
                    creationflags=SIN_VENTANA,
                )
                copiado = True
            except Exception:
                pass
        if copiado:
            mostrar_toast("Comentario copiado para TikTok", page=page)
        else:
            mostrar_toast("No se pudo copiar al portapapeles.", tipo="error", page=page)

    btn_sugerir_comentario = boton(
        "Sugerir",
        icono=ft.Icons.AUTO_AWESOME,
        on_click=_sugerir_comentario_clip,
        height=38,
    )
    btn_copiar_comentario = boton(
        "Copiar comentario",
        icono=ft.Icons.CONTENT_COPY,
        on_click=_copiar_comentario_tiktok,
        height=38,
    )

    def _plataformas_objetivo_ui() -> set[str]:
        val = getattr(pub_plataformas, "value", None) or config.get("plataformas_publicacion") or "ambas"
        return normalizar_plataformas_objetivo_ui(val)

    def _estado_badge(clave: str, clips_reg: dict, plataformas_objetivo=None):
        eff = _plataformas_objetivo_ui() if plataformas_objetivo is None else plataformas_objetivo
        return calcular_estado_badge_cola(clave, clips_reg, eff)

    def _error_de_clip(clave: str) -> str:
        """Mensaje exacto del error registrado en publicaciones.json para la clave."""
        try:
            path = _registro_path()
            if not path.exists():
                return ""
            data = json.loads(path.read_text(encoding="utf-8"))
            clips = data.get("clips", {}) if isinstance(data, dict) else {}
            entrada = clips.get(clave) if isinstance(clips, dict) else None
            if not isinstance(entrada, dict):
                return ""
            for plat in ("youtube", "tiktok"):
                e = entrada.get(plat)
                if isinstance(e, dict) and e.get("estado") == "error":
                    msg = str(e.get("error") or e.get("mensaje") or "").strip()
                    if not msg:
                        msg = f"El clip falló en {plat}."
                    return msg
            return ""
        except Exception:
            return ""

    def _badge_elemento(clave: str, texto: str, color) -> ft.Container:
        cont = ft.Container(
            bgcolor=ft.Colors.with_opacity(0.18, color),
            border_radius=8,
            padding=ft.Padding.symmetric(horizontal=8, vertical=3),
            content=ft.Text(texto, size=10, color=color),
        )
        if texto == "Error":
            motivo = _error_de_clip(clave)
            if motivo:
                cont.tooltip = motivo
        elif texto == "Parcial (falta YT)":
            cont.tooltip = "Ya subido/programado en TikTok. Pendiente de subir a YouTube."
        elif texto == "Parcial (falta TT)":
            cont.tooltip = "Ya subido/programado en YouTube. Pendiente de subir a TikTok."
        return cont

    def _guardar_registro_gui(reg: dict) -> None:
        path = _registro_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path: Path | None = None
        try:
            fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
            tmp_path = Path(tmp_name)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(json.dumps(reg, ensure_ascii=False, indent=2))
                f.flush()
                os.fsync(f.fileno())
            ultimo_err: OSError | None = None
            for intento in range(5):
                try:
                    os.replace(tmp_path, path)
                    tmp_path = None
                    ultimo_err = None
                    break
                except OSError as e_rep:
                    ultimo_err = e_rep
                    if intento < 4:
                        time.sleep(0.08 * (intento + 1))
            if ultimo_err is not None:
                raise ultimo_err
        finally:
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass

    def _cargar_registro_gui(reconciliar: bool = True) -> dict:
        """Lee publicaciones.json y pasa a 'publicado' los programados ya vencidos."""
        reg: dict = {}
        try:
            if _registro_path().exists():
                reg = json.loads(_registro_path().read_text(encoding="utf-8"))
        except Exception:
            reg = {}
        if not isinstance(reg, dict):
            reg = {}
        if reconciliar and publicador is not None and hasattr(publicador, "reconciliar_programados"):
            try:
                if publicador.reconciliar_programados(reg) and not _publicador_en_ejecucion():
                    _guardar_registro_gui(reg)
            except Exception:
                pass
        return reg

    def _fmt_dt(dt) -> str:
        try:
            return dt.astimezone().strftime("%d/%m %H:%M") if dt else "--"
        except Exception:
            return "--"

    def _confirmar_cancelar_programado(item: dict) -> None:
        plat = item["plataforma"]
        extra = ("Se eliminará el video programado en YouTube." if plat == "youtube" and item.get("video_id")
                 else "En TikTok la programación hay que borrarla a mano en TikTok Studio.")

        def _hacer(ev=None):
            cerrar_dialogo(dlg, page)

            def _worker():
                try:
                    if plat == "youtube" and item.get("video_id") and publicador is not None:
                        publicador.cancelar_video_youtube(item["video_id"])
                    reg = _cargar_registro_gui(reconciliar=False)
                    if publicador is not None:
                        publicador.cancelar_programacion_registro(reg, item["clave"], plat)
                    _guardar_registro_gui(reg)
                    log(f"[PUBLICADOR] Programación cancelada: {item['clave']} ({plat})")
                except Exception as ex:
                    log(f"[ERROR] No se pudo cancelar la programación: {ex}")
                _dispatch_ui(lambda: (cargar_cola(), refrescar_estado_plataformas(), page.update()))

            threading.Thread(target=_worker, daemon=True).start()

        dlg = ft.AlertDialog(
            modal=True,
            title=ft.Text("Quitar programación"),
            content=ft.Text(f"{item['clave']} ({plat}, {_fmt_dt(item.get('dt'))}).\n{extra}"),
            actions=[
                ft.TextButton("Cancelar", on_click=lambda ev: cerrar_dialogo(dlg, page)),
                ft.Button(content="Quitar", bgcolor=RED, color=TEXT, on_click=_hacer),
            ],
        )
        abrir_dialogo(dlg, page)

    def _abrir_url(url: str) -> None:
        try:
            webbrowser.open(url)
        except Exception as ex:
            log(f"[AVISO] No se pudo abrir el enlace: {ex}")

    def _refrescar_listas_pub(reg: dict) -> None:
        lista_prog.controls.clear()
        lista_hist.controls.clear()
        if publicador is None or not hasattr(publicador, "resumen_publicaciones"):
            return
        res = publicador.resumen_publicaciones(reg)
        nombre_plat = {"youtube": "YT", "tiktok": "TT"}
        for it in res["programados"]:
            lista_prog.controls.append(ft.Row(
                [
                    ft.Text(f"{_fmt_dt(it['dt'])} · {nombre_plat.get(it['plataforma'], '')} · {it['clave']}",
                            size=11, color=TEXT, expand=True, max_lines=2, overflow=ft.TextOverflow.ELLIPSIS),
                    ft.IconButton(icon=ft.Icons.CANCEL, icon_size=16, icon_color=RED,
                                  tooltip="Quitar / cancelar programación",
                                  on_click=lambda ev, i=it: _confirmar_cancelar_programado(i)),
                ],
                spacing=2,
            ))
        if not lista_prog.controls:
            lista_prog.controls.append(ft.Text("Sin programados próximos.", size=11, color=MUTED, italic=True))
        # Aviso de comentarios pendientes de YouTube (Shorts programados esperando publicación)
        clips_map = reg.get("clips") if isinstance(reg, dict) else {}
        n_com_pend = 0
        if isinstance(clips_map, dict):
            for _ent in clips_map.values():
                _yt = _ent.get("youtube") if isinstance(_ent, dict) else None
                if isinstance(_yt, dict) and not _yt.get("comentario_publicado") and str(_yt.get("comentario_pendiente") or "").strip():
                    n_com_pend += 1
        if n_com_pend > 0:
            def _forzar_com_pend(_ev=None) -> None:
                if _publicador_en_ejecucion():
                    mostrar_toast("Esperá a que termine el publicador antes de revisar comentarios.", tipo="aviso", page=page)
                    return
                def _w_com() -> None:
                    n_ok = 0
                    try:
                        if not _publicador_en_ejecucion():
                            publicador.reconciliar_y_guardar()
                        reg_act = _cargar_registro_gui()
                        clips_act = reg_act.get("clips") if isinstance(reg_act, dict) else {}
                        rest = sum(
                            1 for _e in (clips_act or {}).values()
                            if isinstance(_e, dict)
                            and isinstance(_e.get("youtube"), dict)
                            and not _e["youtube"].get("comentario_publicado")
                            and str(_e["youtube"].get("comentario_pendiente") or "").strip()
                        )
                        n_ok = max(0, n_com_pend - rest)
                    except Exception:
                        n_ok = 0
                    def _ui_com() -> None:
                        try:
                            _refrescar_listas_pub(_cargar_registro_gui())
                            msg = (
                                f"Se publicaron {n_ok} comentario(s) en YouTube ✓"
                                if n_ok > 0
                                else "Aún no venció ningún Short programado con comentario pendiente."
                            )
                            mostrar_toast(msg, page=page)
                            page.update()
                        except Exception:
                            pass
                    _dispatch_ui(_ui_com)
                threading.Thread(target=_w_com, daemon=True).start()

            lista_prog.controls.append(ft.Row(
                [
                    ft.Text(f"💬 {n_com_pend} comentario(s) YT pendiente(s)", size=11, color=GOLD, expand=True),
                    ft.TextButton("Revisar ahora", on_click=_forzar_com_pend),
                ],
                spacing=4,
            ))
        for it in res["historial"][:60]:
            fila = [ft.Text(f"{_fmt_dt(it['dt'])} · {nombre_plat.get(it['plataforma'], '')} · {it['clave']}",
                            size=11, color=MUTED, expand=True, max_lines=2, overflow=ft.TextOverflow.ELLIPSIS)]
            if it.get("video_id") or (it["plataforma"] == "youtube" and it.get("url")):
                url = it.get("url") or f"https://www.youtube.com/shorts/{it['video_id']}"
                fila.append(ft.IconButton(icon=ft.Icons.OPEN_IN_NEW, icon_size=16, icon_color=CYAN,
                                          tooltip="Abrir en YouTube",
                                          on_click=lambda ev, u=url: _abrir_url(u)))
            lista_hist.controls.append(ft.Row(fila, spacing=2))
        if not lista_hist.controls:
            lista_hist.controls.append(ft.Text("Sin historial aún.", size=11, color=MUTED, italic=True))
        try:
            pub_prog_titulo.value = f"Próximos programados ({len(res.get('programados') or [])})"
            pub_hist_titulo.value = f"Historial ya subidos ({len(res.get('historial') or [])})"
        except Exception:
            pass

    _reconciliar_state: dict = {"ts": 0.0, "corriendo": False}

    def _lanzar_reconciliar_yt_bg() -> None:
        if publicador is None or not hasattr(publicador, "reconciliar_y_guardar"):
            return
        if _publicador_en_ejecucion():
            return
        ahora_t = time.time()
        if _reconciliar_state["corriendo"] or (ahora_t - float(_reconciliar_state["ts"])) < 30.0:
            return
        _reconciliar_state["corriendo"] = True
        _reconciliar_state["ts"] = ahora_t

        def _w_rec() -> None:
            n_camb = 0
            try:
                if not _publicador_en_ejecucion():
                    n_camb = int(publicador.reconciliar_y_guardar() or 0)
            except Exception:
                n_camb = 0
            finally:
                _reconciliar_state["corriendo"] = False
            if n_camb > 0:
                def _ui_rec() -> None:
                    try:
                        _refrescar_listas_pub(_cargar_registro_gui())
                        page.update()
                    except Exception:
                        pass
                _dispatch_ui(_ui_rec)

        threading.Thread(target=_w_rec, daemon=True).start()

    def cargar_cola(e=None) -> None:
        lista_cola.controls.clear()
        reg = _cargar_registro_gui()
        _lanzar_reconciliar_yt_bg()
        try:
            _refrescar_listas_pub(reg)
        except Exception:
            pass
        clips_reg = reg.get("clips", {}) if isinstance(reg, dict) else {}
        encontrados = []
        try:
            if publicador is not None:
                encontrados = publicador.descubrir_clips(_cola_dir())
            else:
                _cola_dir().mkdir(parents=True, exist_ok=True)
                for p in sorted(_cola_dir().iterdir(), key=lambda x: x.stat().st_mtime if x.exists() else 0):
                    if (p.is_dir() and (p / "video.mp4").exists()) or (p.is_file() and p.suffix.lower() == ".mp4"):
                        encontrados.append(p)
        except Exception:
            encontrados = []
        def _vacio_cola(titulo_v: str, detalle_v: str) -> ft.Container:
            return ft.Container(
                padding=ft.Padding.symmetric(horizontal=14, vertical=28),
                alignment=ft.Alignment.CENTER,
                content=ft.Column(
                    [
                        ft.Container(
                            width=40,
                            height=40,
                            border_radius=10,
                            bgcolor=ft.Colors.with_opacity(0.10, MUTED),
                            border=ft.Border.all(1, BORDER),
                            alignment=ft.Alignment.CENTER,
                            content=ft.Icon(ft.Icons.QUEUE, size=20, color=MUTED),
                        ),
                        ft.Text(titulo_v, color=TEXT, size=12, weight=ft.FontWeight.W_600, text_align=ft.TextAlign.CENTER),
                        ft.Text(detalle_v, color=MUTED, size=11, text_align=ft.TextAlign.CENTER),
                    ],
                    spacing=5,
                    tight=True,
                    horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            )

        if not encontrados:
            lista_cola.controls.append(
                _vacio_cola(
                    "No hay clips en la cola",
                    "Enviá clips desde la Galería para editar su copy y programarlos.",
                )
            )
            page.update()
            return
        _cola_gen_state["id"] += 1
        gen_actual = _cola_gen_state["id"]
        plat_obj = _plataformas_objetivo_ui()
        pendientes_dur: list[tuple[Path, tuple[str, float, int], ft.Text]] = []
        for clip in encontrados:
            clave = (publicador._clave_clip(clip) if publicador is not None
                     else (clip.stem if clip.is_file() else clip.name))
            badge_texto, badge_color = _estado_badge(clave, clips_reg, plat_obj)
            if clip_completado_en_plataformas(clave, clips_reg, plat_obj):
                continue  # ya subido/programado en todas las redes objetivo: se ve en sus secciones propias
            dur_lbl_txt = ""
            dur_ctrl: ft.Text | None = None
            try:
                vp_fila = _video_path_pub(clip)
                if vp_fila is not None and vp_fila.is_file():
                    st_f = vp_fila.stat()
                    cache_k = (str(vp_fila), float(st_f.st_mtime), int(st_f.st_size))
                    d_fila = _cola_dur_cache.get(cache_k)
                    if d_fila is None:
                        # Intentar lectura rápida de metadata.json sin lanzar ffprobe en el hilo UI
                        jp_f = (vp_fila.parent / "metadata.json")
                        if jp_f.is_file():
                            try:
                                dm_f = json.loads(jp_f.read_text(encoding="utf-8"))
                                if isinstance(dm_f, dict) and dm_f.get("duracion"):
                                    d_cand = float(dm_f["duracion"])
                                    if d_cand > 0:
                                        d_fila = d_cand
                                        _cola_dur_cache[cache_k] = d_fila
                            except Exception:
                                pass
                    if d_fila is not None and d_fila > 0:
                        dur_lbl_txt = f"{d_fila:.1f} s"
                        dur_ctrl = ft.Text(dur_lbl_txt, size=10.5, color=MUTED)
                    else:
                        dur_ctrl = ft.Text("", size=10.5, color=MUTED, visible=False)
                        pendientes_dur.append((vp_fila, cache_k, dur_ctrl))
            except Exception:
                dur_ctrl = None
            fila_meta_cola: list[ft.Control] = [_badge_elemento(clave, badge_texto, badge_color)]
            if dur_ctrl is not None:
                fila_meta_cola.append(dur_ctrl)
            item = ft.Container(
                bgcolor=SURFACE_ALT,
                border=ft.Border.all(1, BORDER),
                border_radius=10,
                ink=True,
                padding=ft.Padding.symmetric(horizontal=10, vertical=8),
                on_click=lambda e, c=clip: seleccionar_clip_cola(c),
                content=ft.Row(
                    [
                        ft.Container(
                            width=28,
                            height=28,
                            border_radius=8,
                            bgcolor=ft.Colors.with_opacity(0.14, CYAN),
                            border=ft.Border.all(1, ft.Colors.with_opacity(0.28, CYAN)),
                            alignment=ft.Alignment.CENTER,
                            content=ft.Icon(ft.Icons.MOVIE, size=15, color=CYAN),
                        ),
                        ft.Column(
                            [
                                ft.Text(
                                    clave,
                                    size=12,
                                    weight=ft.FontWeight.W_500,
                                    color=TEXT,
                                    max_lines=2,
                                    overflow=ft.TextOverflow.ELLIPSIS,
                                ),
                                ft.Row(fila_meta_cola, spacing=6, tight=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                            ],
                            spacing=4,
                            tight=True,
                            expand=True,
                        ),
                        ft.IconButton(
                            icon=ft.Icons.UNDO,
                            icon_size=16,
                            width=28,
                            height=28,
                            icon_color=GOLD,
                            tooltip="Devolver clip a Galería",
                            on_click=lambda e, c=clip: quitar_de_cola(e, clip_obj=c),
                        ),
                        ft.IconButton(
                            icon=ft.Icons.DELETE_OUTLINE,
                            icon_size=16,
                            width=28,
                            height=28,
                            icon_color=RED,
                            tooltip="Eliminar clip definitivamente",
                            on_click=lambda e, c=clip: eliminar_definitivo_cola(c),
                        ),
                    ],
                    spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            )

            def _hover_item(ev, cont=item):
                encima = str(getattr(ev, "data", "")).lower() == "true"
                cont.border = ft.Border.all(
                    1,
                    ft.Colors.with_opacity(0.45, GOLD) if encima else BORDER,
                )
                try:
                    cont.update()
                except Exception:
                    pass

            item.on_hover = _hover_item
            lista_cola.controls.append(item)
        if not lista_cola.controls:
            lista_cola.controls.append(
                _vacio_cola(
                    "No hay clips pendientes",
                    "Todos los clips de la cola ya están programados o publicados.",
                )
            )
        page.update()
        if pendientes_dur:
            def _worker_duraciones_cola(lote=list(pendientes_dur), gen=gen_actual) -> None:
                actualizados: list[tuple[ft.Text, str]] = []
                for vp_f, cache_k, ctrl_f in lote:
                    if _cola_gen_state["id"] != gen:
                        return
                    try:
                        d_val = float(_obtener_duracion_video_edicion(vp_f) or 0.0)
                        if d_val > 0:
                            _cola_dur_cache[cache_k] = d_val
                            actualizados.append((ctrl_f, f"{d_val:.1f} s"))
                    except Exception:
                        continue
                if actualizados and _cola_gen_state["id"] == gen:
                    def _aplicar_durs() -> None:
                        if _cola_gen_state["id"] != gen:
                            return
                        for ctrl_f, txt_d in actualizados:
                            ctrl_f.value = txt_d
                            ctrl_f.visible = True
                        try:
                            page.update()
                        except Exception:
                            pass
                    _dispatch_ui(_aplicar_durs)

            threading.Thread(target=_worker_duraciones_cola, daemon=True).start()

    def reintentar_errores() -> None:
        """Pone en 'pendiente' los clips marcados en 'error' en publicaciones.json."""
        if _publicador_en_ejecucion():
            log("[AVISO] Detén o esperá a que termine el publicador antes de reintentar errores.")
            try:
                mostrar_toast("El publicador está activo; esperá a que finalice.", tipo="aviso", page=page)
            except Exception:
                pass
            page.update()
            return
        try:
            path = _registro_path()
            if not path.exists():
                log("[AVISO] No hay registro de publicaciones.")
                return
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or not isinstance(data.get("clips"), dict):
                return
            cambiados = False
            for _clave, _entrada in data["clips"].items():
                if not isinstance(_entrada, dict):
                    continue
                for _plat in ("youtube", "tiktok"):
                    _e = _entrada.get(_plat)
                    if isinstance(_e, dict) and _e.get("estado") == "error":
                        _e["estado"] = "pendiente"
                        _e.pop("error", None)
                        _e.pop("mensaje", None)
                        cambiados = True
            if not cambiados:
                log("ℹ️ No hay clips en error.")
                return
            _guardar_registro_gui(data)
            log("Clips en error marcados como pendientes de nuevo.")
            cargar_cola()
            try:
                page.update()
            except Exception:
                pass
        except Exception as ex:
            log(f"[ERROR] No se pudieron reintentar los errores: {ex}")

    def _actualizar_visibilidad_inspector_pub() -> None:
        hay_clip = clip_pub_actual.get("path") is not None
        try:
            pub_inspector_vacio.visible = not hay_clip
            pub_inspector_cuerpo.visible = hay_clip
        except Exception:
            pass

    def seleccionar_clip_cola(clip) -> None:
        clip_pub_actual["path"] = Path(clip)
        _actualizar_visibilidad_inspector_pub()
        # Si el clip está marcado en error en el registro, mostrar el motivo como tooltip
        try:
            _clave_sel = publicador._clave_clip(clip) if publicador is not None else (clip.stem if clip.is_file() else clip.name)
        except Exception:
            _clave_sel = None
        if _clave_sel is not None:
            pub_titulo.tooltip = _error_de_clip(_clave_sel)
        meta = {}
        if publicador is not None:
            try:
                meta = publicador.leer_metadata(clip)
            except Exception:
                meta = {}
        p = Path(clip)
        carpeta = p.parent if p.is_file() else p
        base = p.stem if p.is_file() else p.name
        json_path = carpeta / "metadata.json"
        if p.is_file() and p.name.lower() != "video.mp4" and not json_path.exists():
            json_path = carpeta / f"{base}.json"

        def _limpiar_titulo_gui(t: str) -> str:
            s = re.sub(r"_+", " ", str(t or "")).strip()
            return re.sub(r"\s+", " ", s)

        d: dict = {}
        if json_path.exists():
            try:
                cargado = json.loads(json_path.read_text(encoding="utf-8"))
                if isinstance(cargado, dict):
                    d = cargado
            except Exception:
                d = {}

        # Leer config.json para CTA / link (nunca hardcodeado)
        cfg_actual = config if isinstance(config, dict) else {}
        if not cfg_actual and generador_copy is not None:
            try:
                cfg_actual = generador_copy.config_copy() or {}
            except Exception:
                cfg_actual = {}

        titulo_raw = (
            d.get("titulo")
            or d.get("titulo_yt")
            or d.get("title_yt")
            or d.get("titulo_youtube")
            or (meta.get("titulo") or meta.get("titulo_yt") or meta.get("youtube_titulo") if isinstance(meta, dict) else "")
            or ""
        )
        titulo_val = _limpiar_titulo_gui(str(titulo_raw))

        gancho_val = str(
            d.get("gancho") or d.get("gancho_overlay") or d.get("texto_portada") or ""
        ).strip()
        if titulos_ia is not None and gancho_val:
            gancho_val = titulos_ia.sanitizar_texto_overlay_ti(gancho_val)

        campeon_meta = str(d.get("campeon") or d.get("champion") or "").strip()
        cta_meta = str(d.get("cta") or d.get("cta_overlay") or cfg_actual.get("cta_principal") or "").strip()
        link_cfg = str(cfg_actual.get("link_principal") or "").strip()
        desc_base_meta = str(d.get("descripcion") or d.get("razon") or "").strip()
        hashtags_meta = d.get("hashtags") or (meta.get("hashtags") if isinstance(meta, dict) else "") or ""

        desc_val = str(
            d.get("descripcion_yt") or d.get("description_yt") or d.get("descripcion_youtube") or ""
        ).strip()
        if desc_val and titulos_ia is not None:
            desc_val = "\n".join(titulos_ia._limpiar_emojis_overlay(ln) for ln in desc_val.splitlines()).strip()
        if not desc_val:
            if titulos_ia is not None:
                desc_val = titulos_ia.construir_descripcion_youtube(
                    descripcion=desc_base_meta,
                    cta=cta_meta,
                    link_canal=link_cfg,
                    campeon=campeon_meta,
                    hashtags=hashtags_meta,
                    titulo=titulo_val,
                )
            elif isinstance(meta, dict):
                desc_val = str(meta.get("descripcion_yt") or meta.get("youtube_descripcion") or meta.get("descripcion") or "")

        caption_val = str(d.get("caption_tiktok") or d.get("caption") or "").strip()
        if caption_val and publicador is not None and hasattr(publicador, "_limpiar_url_caption"):
            caption_val = publicador._limpiar_url_caption(caption_val)
        if not caption_val:
            if titulos_ia is not None:
                caption_val = titulos_ia.construir_caption_tiktok(
                    gancho_o_titulo=gancho_val or titulo_val,
                    descripcion=desc_base_meta,
                    cta=cta_meta,
                    link_canal=link_cfg,
                    campeon=campeon_meta,
                    hashtags=hashtags_meta,
                )
            elif isinstance(meta, dict):
                caption_val = str(meta.get("caption_tiktok") or meta.get("tiktok_texto") or "")

        pub_titulo.value = str(titulo_val or "")
        pub_descripcion.value = str(desc_val or "")
        pub_caption.value = str(caption_val or "")

        com_yt_val = str(
            d.get("comentario_youtube")
            or d.get("primer_comentario")
            or (meta.get("comentario_youtube") if isinstance(meta, dict) else "")
            or ""
        ).strip()
        if "comentar_youtube" in d and d.get("comentar_youtube") is not None:
            comentar_yt_val = bool(d.get("comentar_youtube"))
        elif isinstance(meta, dict) and "comentar_youtube" in meta:
            comentar_yt_val = bool(meta.get("comentar_youtube"))
        else:
            comentar_yt_val = True

        if not com_yt_val:
            if publicador is not None and hasattr(publicador, "_elegir_texto_comentario_youtube"):
                try:
                    meta_sug = dict(meta) if isinstance(meta, dict) else {}
                    meta_sug["comentar_youtube"] = True
                    com_yt_val = str(publicador._elegir_texto_comentario_youtube(meta_sug, cfg_actual) or "").strip()
                except Exception:
                    com_yt_val = ""
            if not com_yt_val:
                pool_sug = _pool_comentarios_debate()
                com_yt_val = pool_sug[0] if pool_sug else ""

        pub_comentario_yt.value = com_yt_val
        pub_comentar_yt.value = comentar_yt_val

        # Campeón / Contexto del clip: priorizar metadata["contexto"] editado en Galería
        contexto_editado = str(d.get("contexto") or "").strip()
        campeon_val = campeon_meta
        evento_val = str(d.get("evento") or d.get("jugada") or d.get("play_type") or "").strip()
        dialogo_val = str(d.get("dialogo") or d.get("dialogo_limpio") or d.get("transcripcion") or "").strip()
        if dialogo_val and titulos_ia is not None and hasattr(titulos_ia, "normalizar_transcripcion_lol"):
            dialogo_val = titulos_ia.normalizar_transcripcion_lol(dialogo_val)

        if contexto_editado:
            pub_campeon.value = contexto_editado
        else:
            pub_campeon.value = campeon_val

            def _cargar_contexto_cola_worker() -> None:
                nonlocal campeon_val, evento_val, dialogo_val
                if generador_copy is not None:
                    try:
                        ctx = generador_copy.extraer_contexto_clip(Path(clip))
                        if not campeon_val:
                            campeon_val = str(ctx.get("campeon") or ctx.get("contexto_manual") or "").strip()
                        if not evento_val:
                            evento_val = str(ctx.get("jugada") or "").strip()
                        if not dialogo_val:
                            dialogo_val = str(ctx.get("dialogo") or ctx.get("dialogo_limpio") or " ".join(ctx.get("frases") or [])).strip()
                    except Exception:
                        pass
                if not campeon_val:
                    # extraer del nombre de archivo/carpeta: Clip_01_Double_Kill_con_Zaahen -> "Zaahen - Double Kill"
                    try:
                        nombre = (p.stem if p.is_file() else p.name)
                        m = re.search(r"con[_\s]+([A-Za-zÁ-ÿ0-9']+)", nombre, re.IGNORECASE)
                        champ = m.group(1).strip() if m else ""
                        m2 = re.search(r"(Double_Kill|Triple_Kill|Quadra_Kill|Pentakill|Solokill|Ace|Outplay|Exterminio_ACE|Exterminio)", nombre, re.IGNORECASE)
                        jugada = m2.group(1).replace("_", " ").strip() if m2 else ""
                        if champ and jugada:
                            campeon_val = f"{champ} - {jugada}"
                        elif champ:
                            campeon_val = champ
                        elif jugada:
                            campeon_val = jugada
                    except Exception:
                        campeon_val = campeon_val or ""
                if dialogo_val and titulos_ia is not None and hasattr(titulos_ia, "normalizar_transcripcion_lol"):
                    dialogo_val = titulos_ia.normalizar_transcripcion_lol(dialogo_val)
                # Autocompletar "Campeón / Contexto del clip": "<Campeón> - <Evento> | <Diálogo limpio del .srt>"
                partes = []
                if campeon_val:
                    if evento_val and evento_val.lower() not in campeon_val.lower():
                        partes.append(f"{campeon_val} - {evento_val}")
                    else:
                        partes.append(campeon_val)
                elif evento_val:
                    partes.append(evento_val)
                contexto = " ".join(partes).strip()
                if dialogo_val:
                    contexto = (contexto + " | " + dialogo_val).strip() if contexto else dialogo_val
                if contexto:
                    campeon_val = contexto
                if clip_pub_actual.get("path") == Path(clip):
                    val_final = campeon_val
                    def _ui_ctx_cola(v=val_final, c_esperado=Path(clip)) -> None:
                        if clip_pub_actual.get("path") == c_esperado:
                            pub_campeon.value = v
                            try:
                                page.update()
                            except Exception:
                                pass
                    _dispatch_ui(_ui_ctx_cola)

            threading.Thread(target=_cargar_contexto_cola_worker, daemon=True).start()

        # Portada (precargada con metadata["gancho"] y reflejada en Portada 9:16 como PNG 1080x1920)
        pub_texto_portada.value = gancho_val
        try:
            pub_portada_aviso.visible = False
            pub_sin_guardar.visible = False
        except Exception:
            pass
        portada_png_target = (
            (carpeta / f"{p.stem}_portada.png")
            if (p.is_file() and p.name.lower() != "video.mp4")
            else (carpeta / "portada.png")
        )
        portada_path = portada_png_target if portada_png_target.exists() else (carpeta / "portada.jpg")
        actualizar_preview_portada(
            contenedor_preview_portada,
            portada_path=portada_path,
            placeholder=pub_portada_placeholder,
            page=None,
        )
        if (
            gancho_val
            and render_graficos is not None
            and hasattr(render_graficos, "generar_portada_png")
            and (not portada_png_target.exists() or str(d.get("texto_portada") or "").strip() != gancho_val)
        ):
            def _refrescar_portada_desde_gancho_worker() -> None:
                try:
                    vp_clip = _video_path_pub(clip)
                    generada = render_graficos.generar_portada_png(
                        vp_clip,
                        gancho_val,
                        salida_png=portada_png_target,
                        config=config,
                    )
                    if generada and portada_png_target.exists() and portada_png_target.stat().st_size > 0:
                        try:
                            jp_act = carpeta / "metadata.json"
                            if p.is_file() and p.name.lower() != "video.mp4" and not jp_act.exists():
                                jp_act = carpeta / f"{p.stem}.json"
                            d_act = json.loads(jp_act.read_text(encoding="utf-8")) if jp_act.exists() else {}
                            if isinstance(d_act, dict):
                                d_act["texto_portada"] = gancho_val
                                d_act["portada"] = portada_png_target.name
                                jp_act.write_text(json.dumps(d_act, indent=2, ensure_ascii=False), encoding="utf-8")
                        except Exception:
                            pass
                        if clip_pub_actual.get("path") == Path(clip):
                            def _ui_portada():
                                actualizar_preview_portada(
                                    contenedor_preview_portada,
                                    portada_path=portada_png_target,
                                    placeholder=pub_portada_placeholder,
                                    page=page,
                                )
                            _dispatch_ui(_ui_portada)
                except Exception:
                    pass

            threading.Thread(target=_refrescar_portada_desde_gancho_worker, daemon=True).start()
        actualizar_contador_pub()
        try:
            vp = _video_path_pub(clip)
            dur = _obtener_duracion_video_edicion(vp)
            pub_duracion.value = f"Duración: {dur:.1f} s"
            pub_range_slider.min = 0
            pub_range_slider.max = dur if dur > 0 else 1
            pub_range_slider.start_value = 0
            pub_range_slider.end_value = dur if dur > 0 else 1
            pub_range_slider.divisions = max(1, int(dur * 2)) if dur > 0 else 1
            pub_inicio_lbl.value = "Inicio: 00:00.0"
            pub_sel_lbl.value = f"Duración seleccionada: {dur:.1f} s"
            pub_fin_lbl.value = f"Fin: {_fmt_seg(dur)}"
            pub_range_slider._prev = (0.0, float(dur))
        except Exception:
            pub_duracion.value = ""
        _actualizar_restaurar_pub()
        page.update()

    def _extraer_hashtags_txt(texto: str) -> str:
        actual = None
        hashtags = ""
        for linea in (texto or "").splitlines():
            ls = linea.strip()
            up = ls.upper()
            if up.startswith("HASHTAG"):
                actual = "HASHTAGS:"
                resto = ls.split(":", 1)
                if len(resto) == 2 and resto[1].strip():
                    hashtags = resto[1].strip()
                continue
            if actual == "HASHTAGS:":
                if ls:
                    hashtags = (hashtags + " " + ls).strip() if hashtags else ls
        return hashtags

    def guardar_texto_cola(e=None, silencioso: bool = False) -> None:
        clip = clip_pub_actual.get("path")
        if not clip:
            if not silencioso:
                log("[AVISO] Seleccioná un clip primero.")
                page.update()
            return
        p = Path(clip)
        carpeta = p.parent if p.is_file() else p
        base = p.stem if p.is_file() else p.name
        json_path = carpeta / "metadata.json"
        if p.is_file() and p.name.lower() != "video.mp4" and not json_path.exists():
            json_path = carpeta / f"{base}.json"
        data = {}
        if json_path.exists():
            try:
                data = json.loads(json_path.read_text(encoding="utf-8"))
            except Exception:
                data = {}
        if not isinstance(data, dict):
            data = {}
        titulo_val = (pub_titulo.value or "").strip()
        gancho_val = (pub_texto_portada.value or "").strip()
        desc_val = (pub_descripcion.value or "").strip()
        caption_val = (pub_caption.value or "").strip()
        comentario_yt_val = (pub_comentario_yt.value or "").strip()
        comentar_yt_val = bool(pub_comentar_yt.value)
        contexto_val = (pub_campeon.value or "").strip()
        estilo_val = pub_estilo.value or config.get("estilo_copy", "mixto")
        data["titulo_youtube"] = titulo_val
        data["titulo"] = titulo_val
        data["titulo_yt"] = titulo_val
        data["title_yt"] = titulo_val
        data["gancho"] = gancho_val
        data["gancho_overlay"] = gancho_val
        data["texto_portada"] = gancho_val
        data["descripcion"] = desc_val
        data["descripcion_youtube"] = desc_val
        data["descripcion_yt"] = desc_val
        data["description_youtube"] = desc_val
        data["caption_tiktok"] = caption_val
        data["comentario_youtube"] = comentario_yt_val
        data["primer_comentario"] = comentario_yt_val
        data["comentar_youtube"] = comentar_yt_val
        data["contexto"] = contexto_val
        data["contexto_manual"] = contexto_val
        if not str(data.get("campeon") or "").strip() and contexto_val:
            champ_det = ""
            if generador_copy is not None:
                try:
                    champ_det = generador_copy.extraer_campeon_de_contexto(contexto_val)
                except Exception:
                    champ_det = ""
            if champ_det:
                data["campeon"] = champ_det
                data["champion"] = champ_det
        data["estilo_copy"] = estilo_val
        try:
            json_path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
            if not silencioso:
                log(f"Texto guardado en {json_path.name}")
                mostrar_toast("Copy guardado")
            try:
                pub_sin_guardar.visible = False
            except Exception:
                pass
        except Exception as ex:
            if not silencioso:
                log(f"[ERROR] Error guardando texto: {ex}")
        # Sincronizar metadata.txt
        try:
            meta_path = carpeta / "metadata.txt"
            hashtags = ""
            if meta_path.exists():
                try:
                    hashtags = _extraer_hashtags_txt(meta_path.read_text(encoding="utf-8"))
                except Exception:
                    hashtags = ""
            if not hashtags:
                hashtags = str(data.get("hashtags") or "").strip()
            contenido = (
                f"TÍTULO:\n{titulo_val}\n\n"
                f"DESCRIPCIÓN / RAZÓN:\n{desc_val}\n\n"
                f"HASHTAGS:\n{hashtags}\n"
            )
            meta_path.write_text(contenido, encoding="utf-8")
        except Exception as ex:
            if not silencioso:
                log(f"[ERROR] Error guardando metadata.txt: {ex}")
        if not silencioso:
            page.update()

    def _preparar_portada_png_clip_gui(clip_ref, texto_override: str | None = None) -> Path | None:
        """Genera/actualiza portada PNG 1080x1920 con render_graficos.py idéntica a Portada 9:16."""
        if not clip_ref or render_graficos is None or not hasattr(render_graficos, "generar_portada_png"):
            return None
        p_ref = Path(clip_ref)
        carp_ref = p_ref.parent if p_ref.is_file() else p_ref
        vp_ref = p_ref if (p_ref.is_file() and p_ref.suffix.lower() in (".mp4", ".mkv", ".webm", ".mov")) else (carp_ref / "video.mp4")
        if not vp_ref.exists():
            for base_cand in (_cola_dir(), _clips_dir()):
                try:
                    cand_vp = base_cand / carp_ref.name / "video.mp4"
                    if cand_vp.exists():
                        vp_ref = cand_vp
                        break
                    for f_mp4 in base_cand.rglob("*.mp4"):
                        if f_mp4.parent.name == carp_ref.name or f_mp4.stem == carp_ref.name:
                            vp_ref = f_mp4
                            break
                    if vp_ref.exists():
                        break
                except Exception:
                    continue

        jp_ref = carp_ref / "metadata.json"
        if p_ref.is_file() and p_ref.name.lower() != "video.mp4" and not jp_ref.exists():
            jp_ref = carp_ref / f"{p_ref.stem}.json"
        meta_ref = {}
        if jp_ref.exists():
            try:
                raw_m = json.loads(jp_ref.read_text(encoding="utf-8"))
                if isinstance(raw_m, dict):
                    meta_ref = raw_m
            except Exception:
                meta_ref = {}

        txt_port = str(texto_override or "").strip()
        if not txt_port:
            txt_port = str(
                meta_ref.get("texto_portada")
                or meta_ref.get("gancho")
                or meta_ref.get("gancho_overlay")
                or ""
            ).strip()
        if not txt_port:
            return None

        salida_png = (
            (carp_ref / f"{p_ref.stem}_portada.png")
            if (p_ref.is_file() and p_ref.name.lower() != "video.mp4")
            else (carp_ref / "portada.png")
        )
        res_png = render_graficos.generar_portada_png(
            vp_ref,
            txt_port,
            salida_png=salida_png,
            config=config,
        )
        if res_png and salida_png.exists() and salida_png.stat().st_size > 0:
            try:
                meta_ref["texto_portada"] = txt_port
                meta_ref["portada"] = salida_png.name
                jp_ref.write_text(json.dumps(meta_ref, indent=2, ensure_ascii=False), encoding="utf-8")
            except Exception:
                pass
            return salida_png
        return None

    def regenerar_portada(e=None) -> None:
        clip = clip_pub_actual.get("path")
        if not clip:
            log("[AVISO] Seleccioná un clip primero.")
            page.update()
            return
        if render_graficos is None and generador_portada is None:
            log("[AVISO] render_graficos / generador_portada no disponible.")
            page.update()
            return
        p = Path(clip)
        carpeta = p.parent if p.is_file() else p
        try:
            guardar_texto_cola(silencioso=True)
        except Exception:
            pass
        texto = (pub_texto_portada.value or "").strip() or None
        try:
            btn_regen_portada.disabled = True
            btn_regen_portada.content = "Regenerando..."
            if hasattr(pub_portada_aviso, "visible"):
                pub_portada_aviso.visible = False
            page.update()
        except Exception:
            pass

        def worker():
            try:
                texto_eff = texto
                if not texto_eff and generador_portada is not None:
                    try:
                        jp_m = carpeta / "metadata.json"
                        d_m = json.loads(jp_m.read_text(encoding="utf-8")) if jp_m.exists() else {}
                        texto_eff = generador_portada.deducir_texto_portada(d_m)
                    except Exception:
                        texto_eff = None

                portada_path = _preparar_portada_png_clip_gui(clip, texto_override=texto_eff)
                if portada_path is None and generador_portada is not None:
                    generador_portada.generar_portada_clip(carpeta, texto_portada=texto_eff)
                    portada_path = carpeta / "portada.jpg"

                if portada_path is not None and portada_path.exists() and portada_path.stat().st_size > 0:
                    def ui_ok():
                        if texto_eff and not (pub_texto_portada.value or "").strip():
                            pub_texto_portada.value = texto_eff
                        actualizar_preview_portada(
                            contenedor_preview_portada,
                            portada_path=portada_path,
                            placeholder=pub_portada_placeholder,
                            page=None,
                        )
                        try:
                            btn_regen_portada.disabled = False
                            btn_regen_portada.content = "Regenerar Portada"
                        except Exception:
                            pass
                        mostrar_toast("Portada actualizada")
                        page.update()

                    _dispatch_ui(ui_ok)
                else:
                    def ui_nofile():
                        actualizar_preview_portada(
                            contenedor_preview_portada,
                            portada_path=portada_path,
                            placeholder=pub_portada_placeholder,
                            page=None,
                        )
                        try:
                            btn_regen_portada.disabled = False
                            btn_regen_portada.content = "Regenerar Portada"
                        except Exception:
                            pass
                        page.update()

                    _dispatch_ui(ui_nofile)
            except Exception as ex:
                def ui_err():
                    try:
                        btn_regen_portada.disabled = False
                        btn_regen_portada.content = "Regenerar Portada"
                    except Exception:
                        pass
                    mostrar_toast(str(ex), tipo="error")
                    page.update()

                _dispatch_ui(ui_err)

        threading.Thread(target=worker, daemon=True).start()

    def regenerar_gancho(e=None) -> None:
        clip = clip_pub_actual.get("path")
        if not clip:
            log("[AVISO] Seleccioná un clip primero.")
            page.update()
            return
        if generador_copy is None:
            log("[AVISO] generador_copy no disponible.")
            page.update()
            return
        if getattr(btn_regen_gancho, "disabled", False):
            return
        # Capturar snapshot de los campos UI en el hilo principal
        clip_path = Path(clip)
        raw_tags_ui = pub_hashtags.value or ""
        cta_ui = (pub_cta.value or "").strip()
        link_ui = (pub_link.value or "").strip()
        estilo_ui = pub_estilo.value
        manual_ui = (pub_campeon.value or "").strip()
        portada_ui = (pub_texto_portada.value or "").strip()

        # feedback visual inmediato
        try:
            btn_regen_gancho.disabled = True
            btn_regen_gancho.content = "Generando..."
            page.update()
        except Exception:
            pass

        def _worker_regen_gancho() -> None:
            opciones: list[dict] = []
            err_msg = ""
            try:
                cfg = dict(generador_copy.config_copy())
                raw_tags = raw_tags_ui.replace(",", " ").split()
                tags = [t for t in raw_tags if t]
                if not tags:
                    tags = cfg.get("hashtags_base") or []
                cfg["cta_principal"] = cta_ui or cfg.get("cta_principal", "")
                cfg["link_principal"] = link_ui or cfg.get("link_principal", "")
                cfg["hashtags_base"] = tags
                cfg["estilo_copy"] = estilo_ui or cfg.get("estilo_copy", "mixto")
                estilo = cfg["estilo_copy"]
                ctx = generador_copy.extraer_contexto_clip(clip_path)
                manual = manual_ui
                if manual:
                    ctx["contexto_manual"] = manual
                    ctx["campeon"] = ctx.get("campeon") or generador_copy._detectar_campeon_en_texto(manual)
                meta_clip_d = {}
                try:
                    p = clip_path
                    carpeta = p.parent if p.is_file() else p
                    base = p.stem if p.is_file() else p.name
                    json_path = carpeta / "metadata.json"
                    if p.is_file() and p.name.lower() != "video.mp4" and not json_path.exists():
                        json_path = carpeta / f"{base}.json"
                    if json_path.exists():
                        d = json.loads(json_path.read_text(encoding="utf-8"))
                        if isinstance(d, dict):
                            meta_clip_d = d
                            for key in ("transcripcion", "transcript", "frases", "descripcion"):
                                val = d.get(key)
                                if isinstance(val, str) and val.strip():
                                    val_norm = (
                                        titulos_ia.normalizar_transcripcion_lol(val)
                                        if titulos_ia is not None and hasattr(titulos_ia, "normalizar_transcripcion_lol")
                                        else val.strip()
                                    )
                                    ctx.setdefault("frases", [])
                                    if val_norm and val_norm not in ctx["frases"]:
                                        ctx["frases"].append(val_norm)
                                elif isinstance(val, list):
                                    ctx.setdefault("frases", [])
                                    for v in val:
                                        vs = str(v).strip()
                                        if vs and titulos_ia is not None and hasattr(titulos_ia, "normalizar_transcripcion_lol"):
                                            vs = titulos_ia.normalizar_transcripcion_lol(vs)
                                        if vs and vs not in ctx["frases"]:
                                            ctx["frases"].append(vs)
                except Exception:
                    pass
                if ctx.get("frases") and titulos_ia is not None and hasattr(titulos_ia, "normalizar_transcripcion_lol"):
                    ctx["frases"] = [titulos_ia.normalizar_transcripcion_lol(f) for f in ctx["frases"] if str(f).strip()]
                opciones = generador_copy.generar_opciones_copy(ctx, estilo=estilo, config=cfg, contexto_manual=manual)
                cta_unica = str(meta_clip_d.get("cta") or meta_clip_d.get("cta_overlay") or cfg.get("cta_principal") or "").strip()
                link_cfg = str(cfg.get("link_principal") or "").strip()
                champ_op = str(ctx.get("campeon") or meta_clip_d.get("campeon") or "").strip()
                if titulos_ia is not None:
                    for op in opciones:
                        tit_op = str(op.get("titulo_yt") or "").strip()
                        desc_op = str(op.get("descripcion_corta") or "").strip()
                        cta_op = str(op.get("cta_sugerido") or cta_unica).strip()
                        cta_yt_op = cta_op
                        cta_cfg_op = str(cfg.get("cta_principal") or "").strip()
                        if cta_cfg_op and cta_cfg_op.lower() not in cta_yt_op.lower():
                            cta_yt_op = f"{cta_yt_op}\n{cta_cfg_op}".strip() if cta_yt_op else cta_cfg_op
                        gancho_tk_op = str(op.get("gancho_tiktok") or portada_ui or tit_op).strip()
                        op["descripcion_yt"] = titulos_ia.construir_descripcion_youtube(
                            descripcion=desc_op,
                            cta=cta_yt_op,
                            link_canal=link_cfg,
                            campeon=champ_op,
                            hashtags=tags,
                            titulo=tit_op,
                        )
                        op["caption_tiktok"] = titulos_ia.construir_caption_tiktok(
                            gancho_o_titulo=gancho_tk_op,
                            descripcion="",
                            cta=cta_op or cta_unica,
                            link_canal=link_cfg,
                            campeon=champ_op,
                            hashtags=tags,
                        )
                        if publicador is not None and hasattr(publicador, "asegurar_hashtags_usuario"):
                            op["descripcion_yt"] = publicador.asegurar_hashtags_usuario(
                                op["descripcion_yt"], tags, champ_op, incluir_shorts=True)
                            op["caption_tiktok"] = publicador.asegurar_hashtags_usuario(
                                op["caption_tiktok"], tags, champ_op, incluir_shorts=False)[:2200]
            except Exception as ex:
                err_msg = str(ex)

            def _ui_fin_regen() -> None:
                try:
                    if err_msg:
                        log(f"[ERROR] Error regenerando gancho: {err_msg}")
                    elif clip_pub_actual.get("path") == clip_path:
                        pub_opciones_actuales.clear()
                        pub_opciones_actuales.extend(opciones)
                        pub_opciones_row.controls.clear()
                        for idx, op in enumerate(opciones):
                            def _make_click(i):
                                def _cb(e=None):
                                    o = pub_opciones_actuales[i]
                                    pub_titulo.value = o.get("titulo_yt", "")
                                    pub_descripcion.value = o.get("descripcion_yt", "")
                                    pub_caption.value = o.get("caption_tiktok", "")
                                    actualizar_contador_pub()
                                    guardar_texto_cola(silencioso=True)
                                    page.update()
                                return _cb
                            chip = ft.Button(
                                content=op.get("titulo_yt", op.get("enfoque", f"Opción {idx+1}")),
                                tooltip=op.get("enfoque", ""),
                                on_click=_make_click(idx),
                                style=ft.ButtonStyle(shape=ft.RoundedRectangleBorder(radius=16)),
                            )
                            pub_opciones_row.controls.append(chip)
                        try:
                            first = opciones[0] if opciones else {}
                            if first.get("fuente_ia"):
                                pub_badge_ia.value = f"IA activa ({first.get('proveedor_usado')})"
                                pub_badge_ia.color = GREEN
                                pub_badge_ia.tooltip = ""
                            else:
                                pub_badge_ia.value = "Modo local"
                                pub_badge_ia.color = AMBER
                                pub_badge_ia.tooltip = first.get("error_ia") or ""
                        except Exception:
                            pass
                        if opciones:
                            first = opciones[0]
                            pub_titulo.value = first.get("titulo_yt", "")
                            pub_descripcion.value = first.get("descripcion_yt", "")
                            pub_caption.value = first.get("caption_tiktok", "")
                        actualizar_contador_pub()
                        log("Ganchos regenerados. Elegí una opción.")
                finally:
                    try:
                        btn_regen_gancho.disabled = False
                        btn_regen_gancho.content = "Regenerar Gancho"
                        page.update()
                    except Exception:
                        pass

            _dispatch_ui(_ui_fin_regen)

        threading.Thread(target=_worker_regen_gancho, daemon=True).start()
        page.update()

    def rellenar_cta_hashtags(e=None) -> None:
        try:
            cfg = generador_copy.config_copy() if generador_copy is not None else {}
            if not isinstance(cfg, dict):
                cfg = {}
            meta_clip_d = {}
            clip = clip_pub_actual.get("path")
            if clip:
                try:
                    p = Path(clip)
                    carpeta = p.parent if p.is_file() else p
                    base = p.stem if p.is_file() else p.name
                    jp = carpeta / "metadata.json"
                    if p.is_file() and p.name.lower() != "video.mp4" and not jp.exists():
                        jp = carpeta / f"{base}.json"
                    if jp.exists():
                        carg = json.loads(jp.read_text(encoding="utf-8"))
                        if isinstance(carg, dict):
                            meta_clip_d = carg
                except Exception:
                    meta_clip_d = {}

            cta = str(
                meta_clip_d.get("cta")
                or meta_clip_d.get("cta_overlay")
                or (pub_cta.value or "").strip()
                or cfg.get("cta_principal")
                or ""
            ).strip()
            link = str((pub_link.value or "").strip() or cfg.get("link_principal") or "").strip()
            campeon_contexto = (pub_campeon.value or "").strip()
            # Extraer campeón del contexto
            campeon = str(meta_clip_d.get("campeon") or meta_clip_d.get("champion") or "").strip()
            if not campeon and generador_copy is not None:
                try:
                    campeon = generador_copy.extraer_campeon_de_contexto(campeon_contexto)
                except Exception:
                    campeon = ""
            if not campeon:
                base_c = campeon_contexto.split("|")[0].split("-")[0].strip()
                campeon = base_c.split()[0] if base_c else ""

            titulo_actual = (pub_titulo.value or "").strip()
            gancho_actual = (pub_texto_portada.value or "").strip()
            hook = gancho_actual or titulo_actual
            if not hook:
                desc_actual = (pub_descripcion.value or "").strip()
                hook = desc_actual.splitlines()[0].strip() if desc_actual else ""

            desc_base_raw = str(meta_clip_d.get("descripcion") or meta_clip_d.get("razon") or "").strip()
            if titulos_ia is not None and hasattr(titulos_ia, "_limpiar_desc_base"):
                desc_base = titulos_ia._limpiar_desc_base(desc_base_raw)
                # Si la descripción vieja ya tenía un párrafo largo (>80 chars) o pregunta vieja, no arrastrarla
                if len(desc_base) > 80 or "?" in desc_base:
                    desc_base = ""
            else:
                desc_base = ""
            raw_tags = (pub_hashtags.value or "").replace(",", " ").split()
            tags_extra = [t for t in raw_tags if t] or (cfg.get("hashtags_base") if isinstance(cfg, dict) else None)

            if titulos_ia is not None:
                cta_yt_full = cta
                cta_cfg_val = str(cfg.get("cta_principal") or "").strip()
                if cta_cfg_val and cta_cfg_val.lower() not in cta_yt_full.lower():
                    cta_yt_full = f"{cta_yt_full}\n{cta_cfg_val}".strip() if cta_yt_full else cta_cfg_val
                pub_descripcion.value = titulos_ia.construir_descripcion_youtube(
                    descripcion=desc_base,
                    cta=cta_yt_full,
                    link_canal=link,
                    campeon=campeon,
                    hashtags=tags_extra,
                    titulo=titulo_actual or hook,
                )
                pub_caption.value = titulos_ia.construir_caption_tiktok(
                    gancho_o_titulo=hook,
                    descripcion="",
                    cta=cta,
                    link_canal=link,
                    campeon=campeon,
                    hashtags=tags_extra,
                )
            else:
                tags_yt = ["#leagueoflegends", "#lol", "#toplane"]
                if campeon:
                    tags_yt.append("#" + re.sub(r"[^A-Za-z0-9Á-ÿ]", "", campeon).lower())
                tags_yt.extend(["#lollatam", "#Shorts"])
                partes_yt = []
                if desc_base and not desc_base.lower().startswith("detectado por"):
                    partes_yt.append(desc_base)
                if cta:
                    partes_yt.append(cta)
                if link:
                    partes_yt.append(f"Streams en vivo: {link}")
                pub_descripcion.value = ("\n".join(partes_yt) + "\n\n" + " ".join(tags_yt)).strip()

                tags_tt = [t for t in tags_yt if t.lower() not in ("#shorts", "#parati")]
                bloques_tt = [hook]
                if desc_base and desc_base.lower() != hook.lower():
                    bloques_tt.append(desc_base)
                if cta:
                    bloques_tt.append(cta)
                bloques_tt.append(" ".join(tags_tt))
                pub_caption.value = "\n".join(b for b in bloques_tt if b).strip()[:2200]
            # Nunca perder los hashtags_base escritos por el usuario (sin tope), filtrando basura tipo #67
            if publicador is not None and hasattr(publicador, "asegurar_hashtags_usuario"):
                pub_descripcion.value = publicador.asegurar_hashtags_usuario(
                    pub_descripcion.value, tags_extra, campeon, incluir_shorts=True)
                pub_caption.value = publicador.asegurar_hashtags_usuario(
                    pub_caption.value, tags_extra, campeon, incluir_shorts=False)[:2200]
            # Guardar
            guardar_texto_cola(silencioso=True)
            log("CTA, título y hashtags actualizados.")
            try:
                mostrar_toast("CTA, título y hashtags actualizados", page=page)
            except Exception:
                pass
        except Exception as ex:
            log(f"[ERROR] Error actualizando CTA/hashtags: {ex}")
        page.update()

    def quitar_de_cola(e=None, clip_obj=None) -> None:
        clip = clip_obj if clip_obj is not None else clip_pub_actual.get("path")
        if not clip:
            log("[AVISO] Seleccioná un clip primero.")
            page.update()
            return

        def confirmar(ev=None):
            try:
                p = Path(clip)
                _cola_dir().mkdir(parents=True, exist_ok=True)
                _clips_dir().mkdir(parents=True, exist_ok=True)
                base_dest = _clips_dir()
                meta_p = (p / "metadata.json") if p.is_dir() else p.with_suffix(".json")
                if meta_p.is_file():
                    try:
                        m_obj = json.loads(meta_p.read_text(encoding="utf-8"))
                        orig = m_obj.get("carpeta_origen") or m_obj.get("origen_galeria")
                        if orig and Path(orig).parent.is_dir():
                            base_dest = Path(orig).parent
                    except Exception:
                        pass
                dest = base_dest / p.name
                if dest.exists():
                    sufijo = f"_{int(time.time())}"
                    if p.is_file():
                        dest = base_dest / f"{p.stem}{sufijo}{p.suffix}"
                    else:
                        dest = base_dest / f"{p.name}{sufijo}"
                if p.is_dir():
                    shutil.move(str(p), str(dest))
                else:
                    shutil.move(str(p), str(dest))
                    json_src = p.with_suffix(".json")
                    if json_src.exists():
                        try:
                            shutil.move(str(json_src), str(base_dest / json_src.name))
                        except Exception:
                            pass
                log(f"Clip devuelto a Galería: {p.name}")
                mostrar_toast(f"Devuelto a Galería: {p.name}", page=page)
                if clip_pub_actual.get("path") and Path(clip_pub_actual["path"]) == p:
                    clip_pub_actual["path"] = None
                    _actualizar_visibilidad_inspector_pub()
                try:
                    dlg.open = False
                except Exception:
                    pass
                page.update()
                cargar_cola()
                if callable(ctx.get("cargar_galeria")):
                    try:
                        ctx["cargar_galeria"]()
                    except Exception:
                        pass
            except Exception as ex:
                log(f"[ERROR] Error devolviendo clip: {ex}")
                page.update()

        dlg = ft.AlertDialog(
            title=ft.Text("Devolver clip a Galería"),
            content=ft.Text(f"¿Querés devolver '{Path(clip).name}' a Galería y sacarlo de la cola?"),
            actions=[
                ft.TextButton(
                    "Cancelar",
                    on_click=lambda ev: (setattr(dlg, "open", False), page.update()),
                ),
                ft.Button(
                    content="Devolver",
                    bgcolor=GOLD,
                    color="#FFFFFF",
                    on_click=confirmar,
                ),
            ],
        )
        abrir_dialogo(dlg, page)

    def eliminar_definitivo_cola(clip_obj=None) -> None:
        clip = clip_obj if clip_obj is not None else clip_pub_actual.get("path")
        if not clip:
            mostrar_toast("Seleccioná un clip primero", tipo="error", page=page)
            return
        p = Path(clip)
        base_cola = _cola_dir().resolve()
        try:
            res_p = p.resolve()
        except Exception:
            res_p = p
        if res_p == base_cola or base_cola not in res_p.parents:
            mostrar_toast("Ruta inválida para eliminar", tipo="error", page=page)
            return
        clave = (
            publicador._clave_clip(p)
            if publicador is not None
            else (p.stem if p.is_file() else p.name)
        )

        def _confirmar(ev=None):
            cerrar_dialogo(dlg, page)

            def _worker():
                try:
                    _borrar_ruta_con_reintentos(p)
                    if p.suffix.lower() == ".mp4":
                        for side in (p.with_suffix(".json"), p.with_name(f"{p.stem}_portada.png"), p.with_name(f"{p.stem}_portada.jpg")):
                            if side.exists():
                                try:
                                    side.unlink()
                                except Exception:
                                    pass
                    # Limpiar carpeta padre si quedó vacía dentro de la cola
                    try:
                        padre = p.parent
                        if padre.resolve() != base_cola and base_cola in padre.resolve().parents:
                            if padre.exists() and not any(padre.iterdir()):
                                padre.rmdir()
                    except Exception:
                        pass
                    # Limpiar entrada del registro si existía
                    try:
                        rp = _registro_path()
                        if rp.exists():
                            reg_d = json.loads(rp.read_text(encoding="utf-8"))
                            if isinstance(reg_d, dict) and isinstance(reg_d.get("clips"), dict):
                                if clave in reg_d["clips"]:
                                    reg_d["clips"].pop(clave, None)
                                    _guardar_registro_gui(reg_d)
                    except Exception:
                        pass

                    def _ui_ok():
                        if clip_pub_actual.get("path") == p:
                            clip_pub_actual["path"] = None; _actualizar_visibilidad_inspector_pub()
                            pub_titulo.value = ""
                            pub_descripcion.value = ""
                            pub_caption.value = ""
                            pub_texto_portada.value = ""
                            pub_campeon.value = ""
                            actualizar_contador_pub()
                            actualizar_preview_portada(
                                contenedor_preview_portada,
                                portada_path=None,
                                placeholder=pub_portada_placeholder,
                                page=None,
                            )
                        log(f"[PUBLICADOR] Clip eliminado definitivamente: {clave}")
                        mostrar_toast(f"Eliminado: {clave}", page=page)
                        cargar_cola()
                        refrescar_estado_plataformas()

                    _dispatch_ui(_ui_ok)
                except Exception as ex:
                    _dispatch_ui(lambda: (
                        log(f"[ERROR] No se pudo eliminar '{clave}': {ex}"),
                        mostrar_toast(f"No se pudo eliminar: {ex}", tipo="error", page=page),
                    ))

            threading.Thread(target=_worker, daemon=True).start()

        dlg = ft.AlertDialog(
            modal=True,
            title=ft.Text("Eliminar clip definitivamente"),
            content=ft.Text(
                f"¿Querés borrar definitivamente '{clave}' de la cola de publicación?\n"
                "Esta acción elimina los archivos del disco y no se puede deshacer."
            ),
            actions=[
                ft.TextButton("Cancelar", on_click=lambda ev: cerrar_dialogo(dlg, page)),
                ft.Button(content="Eliminar definitivo", bgcolor=RED, color=TEXT, on_click=_confirmar),
            ],
        )
        abrir_dialogo(dlg, page)

    def vaciar_cola_publicador(e=None) -> None:
        base_cola = _cola_dir()
        if not base_cola.exists() or not any(base_cola.iterdir()):
            mostrar_toast("La cola ya está vacía", page=page)
            return

        def _confirmar(ev=None):
            cerrar_dialogo(dlg, page)

            def _worker():
                try:
                    for item_c in list(base_cola.iterdir()):
                        _borrar_ruta_con_reintentos(item_c)

                    def _ui_ok():
                        clip_pub_actual["path"] = None; _actualizar_visibilidad_inspector_pub()
                        pub_titulo.value = ""
                        pub_descripcion.value = ""
                        pub_caption.value = ""
                        pub_texto_portada.value = ""
                        pub_campeon.value = ""
                        actualizar_contador_pub()
                        log("[PUBLICADOR] Carpeta de cola vaciada.")
                        mostrar_toast("Cola vaciada", page=page)
                        cargar_cola()
                        refrescar_estado_plataformas()

                    _dispatch_ui(_ui_ok)
                except Exception as ex:
                    _dispatch_ui(lambda: (
                        log(f"[ERROR] Error vaciando cola: {ex}"),
                        mostrar_toast(f"Error vaciando cola: {ex}", tipo="error", page=page),
                    ))

            threading.Thread(target=_worker, daemon=True).start()

        dlg = ft.AlertDialog(
            modal=True,
            title=ft.Text("Vaciar carpeta de cola"),
            content=ft.Text(
                "¿Querés eliminar TODOS los clips y carpetas dentro de Clips_Para_Publicar?\n"
                "Esta acción no se puede deshacer."
            ),
            actions=[
                ft.TextButton("Cancelar", on_click=lambda ev: cerrar_dialogo(dlg, page)),
                ft.Button(content="Vaciar todo", bgcolor=RED, color=TEXT, on_click=_confirmar),
            ],
        )
        abrir_dialogo(dlg, page)

    def guardar_config_pub(e=None) -> None:
        try:
            config["intervalo_horas"] = int(pub_intervalo.value or 4)
        except (TypeError, ValueError):
            config["intervalo_horas"] = 4
        config["estilo_copy"] = pub_estilo.value or "mixto"
        config["visibilidad"] = pub_visibilidad.value or "publico"
        config["cta_principal"] = (pub_cta.value or "").strip()
        config["link_principal"] = (pub_link.value or "").strip()
        raw_tags = (pub_hashtags.value or "").replace(",", " ").split()
        config["hashtags_base"] = [t for t in raw_tags if t]
        config["mover_al_publicar"] = bool(pub_mover.value)
        config["auto_rellenar_cola"] = bool(pub_auto_rellenar.value)
        config["auto_comentar_youtube"] = bool(pub_auto_comentar_yt.value)
        try:
            config["puntaje_minimo_auto"] = float(pub_puntaje_minimo_auto.value)
        except (TypeError, ValueError):
            config["puntaje_minimo_auto"] = 0
        try:
            config["max_publicaciones_dia"] = max(0, int(pub_max_yt_dia.value if pub_max_yt_dia.value not in (None, "") else 2))
        except (TypeError, ValueError):
            config["max_publicaciones_dia"] = 2
        try:
            config["max_publicaciones_tiktok_dia"] = max(
                0,
                int(pub_max_tt_dia.value if pub_max_tt_dia.value not in (None, "") else config["max_publicaciones_dia"]),
            )
        except (TypeError, ValueError):
            config["max_publicaciones_tiktok_dia"] = config["max_publicaciones_dia"]
        guardar_config(config)
        mostrar_toast("Configuración guardada")
        pub_estado.value = "Configuración guardada"
        log("Configuración de publicador guardada")
        try:
            cargar_cola()
            refrescar_estado_plataformas()
        except Exception:
            pass
        page.update()

    def lanzar_publicador() -> None:
        try:
            guardar_texto_cola(silencioso=True)
        except Exception:
            pass
        if _publicador_en_ejecucion():
            log("[AVISO] El publicador ya está en ejecución.")
            page.update()
            return
        estado_pub["running"] = True
        estado_pub["cancelado"] = False
        # Feedback inmediato
        btn_arrancar.disabled = True
        btn_arrancar.content = "Publicando cola..."
        btn_detener.bgcolor = RED
        btn_detener.color = "#FFFFFF"
        pub_progress_ring.visible = True
        pub_progress_bar.visible = True
        pub_estado_cola.visible = True
        pub_estado_cola.value = "Iniciando motor y abriendo navegador..."
        pub_progress_row.visible = True
        page.update()
        try:
            mostrar_toast("Iniciando cola de publicación...", page=page)
        except Exception:
            pass
        try:
            horas = int(pub_intervalo.value or config.get("intervalo_horas", 4))
        except (TypeError, ValueError):
            horas = int(config.get("intervalo_horas", 4) or 4)
        args = ["--cada-horas", str(horas)]
        plat = pub_plataformas.value
        if plat == "Solo YouTube":
            args.append("--solo-youtube")
        elif plat == "Solo TikTok":
            args.append("--solo-tiktok")
        try:
            _cola_dir().mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
        cmd = comando_publicador(*args)
        if not cmd:
            estado_pub["running"] = False
            msg = "[ERROR] No se pudo iniciar el publicador: motor.exe no encontrado."
            log(msg)
            try:
                mostrar_toast(msg, tipo="error", page=page)
            except Exception:
                pass
            btn_arrancar.disabled = False
            btn_arrancar.content = "Arrancar / Programar Cola"
            btn_detener.bgcolor = None
            btn_detener.color = TEXT
            pub_progress_ring.visible = False
            pub_progress_bar.visible = False
            pub_estado_cola.visible = False
            pub_progress_row.visible = False
            page.update()
            return
        # Antes de lanzar el publicador, actualizar portada PNG 1080x1920 del clip seleccionado y de la cola
        clip_sel_pub = clip_pub_actual.get("path")
        texto_sel_pub = (pub_texto_portada.value or "").strip()

        def _preparar_y_lanzar() -> None:
            try:
                if clip_sel_pub and not estado_pub.get("cancelado"):
                    png_sel = _preparar_portada_png_clip_gui(clip_sel_pub, texto_override=texto_sel_pub or None)
                    if png_sel is not None and clip_pub_actual.get("path") == clip_sel_pub:
                        def _upd_prev_sel():
                            if hasattr(pub_portada_aviso, "visible"):
                                pub_portada_aviso.visible = False
                            actualizar_preview_portada(
                                contenedor_preview_portada,
                                portada_path=png_sel,
                                placeholder=pub_portada_placeholder,
                                page=page,
                            )
                        _dispatch_ui(_upd_prev_sel)
                if publicador is not None and hasattr(publicador, "descubrir_clips"):
                    for c_cola in publicador.descubrir_clips(_cola_dir()):
                        if estado_pub.get("cancelado"):
                            break
                        if clip_sel_pub and Path(c_cola) == Path(clip_sel_pub):
                            continue
                        try:
                            _preparar_portada_png_clip_gui(c_cola)
                        except Exception:
                            pass
            except Exception:
                pass

            if estado_pub.get("cancelado"):
                estado_pub["running"] = False
                return

            try:
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                    cwd=str(BASE_DIR),
                    env=_env_subproceso_pub(),
                    creationflags=SIN_VENTANA,
                )
            except Exception as ex:
                def _ui_err_spawn():
                    estado_pub["running"] = False
                    estado_pub["proceso"] = None
                    msg = f"[ERROR] No se pudo iniciar el publicador: {ex}"
                    log(msg)
                    try:
                        mostrar_toast(msg, tipo="error", page=page)
                    except Exception:
                        pass
                    btn_arrancar.disabled = False
                    btn_arrancar.content = "Arrancar / Programar Cola"
                    btn_detener.bgcolor = None
                    btn_detener.color = TEXT
                    pub_progress_ring.visible = False
                    pub_progress_bar.visible = False
                    pub_estado_cola.visible = False
                    pub_progress_row.visible = False
                    page.update()
                _dispatch_ui(_ui_err_spawn)
                return

            estado_pub["proceso"] = proc
            _dispatch_ui(lambda: (log("[PUBLICADOR] Iniciado."), page.update()))

            try:
                for linea in proc.stdout:
                    texto = linea.rstrip()
                    log(f"[publicador] {texto}")
                    if texto.strip():
                        def _upd(t=texto[:90]):
                            pub_estado_cola.value = t
                            page.update()
                        _dispatch_ui(_upd)
            except Exception:
                pass
            try:
                proc.wait()
            except Exception:
                pass

            def _fin_leer_pub():
                estado_pub["proceso"] = None
                estado_pub["running"] = False
                btn_arrancar.disabled = False
                btn_arrancar.content = "Arrancar / Programar Cola"
                btn_detener.bgcolor = None
                btn_detener.color = TEXT
                pub_progress_ring.visible = False
                pub_progress_bar.visible = False
                pub_estado_cola.visible = False
                pub_progress_row.visible = False
                codigo = proc.returncode
                if not estado_pub.get("cancelado"):
                    if codigo != 0:
                        msg = f"[ERROR] El publicador finalizó con código {codigo}."
                        log(msg)
                        try:
                            mostrar_toast(msg, tipo="error", page=page)
                        except Exception:
                            pass
                    else:
                        log(f"[PUBLICADOR] Finalizado (código {codigo}).")
                        try:
                            mostrar_toast("Cola de publicación finalizada", page=page)
                        except Exception:
                            pass
                try:
                    cargar_cola()
                except Exception:
                    pass
                page.update()

            _dispatch_ui(_fin_leer_pub)

        log("Iniciando cola de publicación...")
        log("Comando ejecutado: " + " ".join(cmd))
        threading.Thread(target=_preparar_y_lanzar, daemon=True).start()

    def detener_publicador() -> None:
        proc = estado_pub.get("proceso")
        estaba_activo = bool(estado_pub.get("running") or proc is not None)
        if not estaba_activo:
            return
        estado_pub["cancelado"] = True
        estado_pub["running"] = False
        estado_pub["proceso"] = None
        if proc is not None:
            try:
                if os.name == "nt" and getattr(proc, "pid", None):
                    subprocess.run(
                        ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=5,
                        creationflags=SIN_VENTANA,
                    )
                else:
                    proc.terminate()
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        btn_arrancar.disabled = False
        btn_arrancar.content = "Arrancar / Programar Cola"
        btn_detener.bgcolor = None
        btn_detener.color = TEXT
        pub_progress_ring.visible = False
        pub_progress_bar.visible = False
        pub_estado_cola.visible = False
        pub_progress_row.visible = False
        log("[PUBLICADOR] Detenido por el usuario.")
        try:
            mostrar_toast("Publicación detenida", page=page)
        except Exception:
            pass
        try:
            cargar_cola()
        except Exception:
            pass
        page.update()

    def conectar_tiktok() -> None:
        if _publicador_en_ejecucion():
            log("[AVISO] Detén el publicador antes de conectar TikTok.")
            page.update()
            return
        log("Abriendo navegador para iniciar sesión en TikTok...")
        page.update()
        try:
            proc = subprocess.Popen(
                comando_publicador("--login-tiktok"),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                cwd=str(BASE_DIR),
                env=_env_subproceso_pub(),
                creationflags=SIN_VENTANA,
            )
        except Exception as ex:
            log(f"[ERROR] No se pudo abrir TikTok: {ex}")
            page.update()
            return
        log("[TIKTOK] Conectando...")
        page.update()

        def leer():
            try:
                for linea in proc.stdout:
                    log(f"[tiktok] {linea.rstrip()}")
            except Exception:
                pass
            try:
                proc.wait()
            except Exception:
                pass
            def _fin_leer_tt():
                if proc.returncode != 0:
                    log(f"[ERROR] TikTok finalizó con código {proc.returncode}.")
                else:
                    log(f"[TIKTOK] Finalizado (código {proc.returncode}).")
                page.update()

            _dispatch_ui(_fin_leer_tt)

        threading.Thread(target=leer, daemon=True).start()

    def conectar_youtube() -> None:
        if _publicador_en_ejecucion():
            log("[AVISO] Detén el publicador antes de conectar YouTube.")
            page.update()
            return
        log("Abriendo navegador para iniciar sesión en YouTube...")
        page.update()
        try:
            proc = subprocess.Popen(
                comando_publicador("--login-youtube"),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                cwd=str(BASE_DIR),
                env=_env_subproceso_pub(),
                creationflags=SIN_VENTANA,
            )
        except Exception as ex:
            log(f"[ERROR] No se pudo abrir YouTube: {ex}")
            page.update()
            return
        log("[YOUTUBE] Conectando...")
        page.update()

        def leer():
            try:
                for linea in proc.stdout:
                    log(f"[youtube] {linea.rstrip()}")
            except Exception:
                pass
            try:
                proc.wait()
            except Exception:
                pass

            def _fin_leer_yt():
                if proc.returncode != 0:
                    log(f"[ERROR] YouTube finalizó con código {proc.returncode}.")
                else:
                    log("[YOUTUBE] Conectado correctamente.")
                page.update()

            _dispatch_ui(_fin_leer_yt)

        threading.Thread(target=leer, daemon=True).start()

    btn_arrancar = boton(
        "Arrancar / Programar Cola",
        icono=ft.Icons.PLAY_ARROW,
        on_click=lambda e: lanzar_publicador(),
    )
    btn_arrancar.bgcolor = GOLD
    btn_arrancar.color = "#FFFFFF"
    btn_arrancar.icon_color = "#FFFFFF"
    btn_detener = boton(
        "Detener",
        icono=ft.Icons.STOP,
        on_click=lambda e: detener_publicador(),
    )

    btn_regen_portada = boton("Regenerar Portada", icono=ft.Icons.IMAGE, on_click=lambda e: regenerar_portada())

    # Ajustes del Publicador: se abre como panel lateral derecho (no empuja la cola ni el Inspector).
    # Nota: pub_estado ya vive en la barra de acciones; un control no puede tener dos padres,
    # por eso NO se repite acá (el guardado avisa por toast).
    def _contenido_ajustes_pub() -> ft.Control:
        return ft.Column(
            [
                ft.Text("Programación y estilo de copy", size=12, weight=ft.FontWeight.BOLD, color=GOLD),
                ft.Row([pub_intervalo, pub_plataformas], spacing=10),
                ft.Row([pub_max_yt_dia, pub_max_tt_dia], spacing=10),
                ft.Row([pub_estilo, pub_visibilidad], spacing=10),
                ft.Row([pub_cta], spacing=10),
                ft.Row([pub_link], spacing=10),
                ft.Row([pub_hashtags, btn_guardar_hashtags], spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                ft.Divider(height=1, color=BORDER),
                ft.Text("Automatización", size=12, weight=ft.FontWeight.BOLD, color=GOLD),
                pub_mover,
                pub_auto_rellenar,
                ft.Row([pub_puntaje_minimo_auto], spacing=10),
                pub_auto_comentar_yt,
            ],
            spacing=11,
            tight=True,
            scroll=ft.ScrollMode.AUTO,
        )

    def abrir_ajustes_pub(e=None) -> None:
        ancho = int(min(520, max(400, (page.width or 1200) * 0.42)))
        alto = int(max(360, (page.height or 800) - 190))

        def _guardar(ev=None):
            guardar_config_pub()
            cerrar_dialogo(dlg, page)

        dlg = ft.AlertDialog(
            modal=False,
            bgcolor=SURFACE,
            alignment=ft.Alignment.CENTER_RIGHT,
            inset_padding=ft.Padding.symmetric(horizontal=16, vertical=16),
            shape=ft.RoundedRectangleBorder(radius=14),
            title=titulo_seccion("Ajustes de publicación", ft.Icons.TUNE),
            content=ft.Container(width=ancho, height=alto, content=_contenido_ajustes_pub()),
            actions=[
                ft.TextButton("Cerrar", on_click=lambda ev: cerrar_dialogo(dlg, page)),
                boton("Guardar", icono=ft.Icons.SAVE, primario=True, on_click=_guardar),
            ],
            actions_alignment=ft.MainAxisAlignment.END,
        )
        abrir_dialogo(dlg, page)

    btn_ajustes_pub = ft.IconButton(
        icon=ft.Icons.TUNE,
        icon_color=GOLD,
        tooltip="Ajustes de publicación (intervalo, plataformas, estilo, CTA, hashtags)",
        on_click=abrir_ajustes_pub,
    )
    menu_mas_pub = ft.PopupMenuButton(
        icon=ft.Icons.MORE_VERT,
        icon_color=MUTED,
        tooltip="Más acciones",
        items=[
            ft.PopupMenuItem(content="Conectar / reconectar YouTube", icon=ft.Icons.PLAY_CIRCLE_OUTLINE,
                             on_click=lambda e: conectar_youtube()),
            ft.PopupMenuItem(content="Conectar / reconectar TikTok", icon=ft.Icons.LINK,
                             on_click=lambda e: conectar_tiktok()),
            ft.PopupMenuItem(content="Abrir carpeta de la cola", icon=ft.Icons.FOLDER_OPEN,
                             on_click=lambda e: (abrir_en_explorador(_cola_dir()), page.update())),
            ft.PopupMenuItem(content="Reintentar errores", icon=ft.Icons.REDO,
                             on_click=lambda e: reintentar_errores()),
        ],
    )

    panel_cola_lista = ft.Container(
        width=340,
        bgcolor=SURFACE,
        border=ft.Border.all(1, BORDER),
        border_radius=16,
        padding=10,
        content=ft.Column(
            [
                ft.Row(
                    [
                        ft.Container(content=titulo_seccion("Cola pendiente / errores", ft.Icons.QUEUE), expand=True),
                        ft.Row(
                            [
                                ft.IconButton(
                                    icon=ft.Icons.REFRESH,
                                    icon_size=16,
                                    width=28,
                                    height=28,
                                    padding=0,
                                    icon_color=MUTED,
                                    tooltip="Actualizar cola",
                                    on_click=cargar_cola,
                                ),
                                ft.IconButton(
                                    icon=ft.Icons.REDO,
                                    icon_size=16,
                                    width=28,
                                    height=28,
                                    padding=0,
                                    icon_color=MUTED,
                                    tooltip="Reintentar errores",
                                    on_click=reintentar_errores,
                                ),
                                ft.IconButton(
                                    icon=ft.Icons.DELETE_SWEEP,
                                    icon_size=16,
                                    width=28,
                                    height=28,
                                    padding=0,
                                    style=ft.ButtonStyle(color={ft.ControlState.HOVERED: RED, ft.ControlState.DEFAULT: MUTED}),
                                    tooltip="Vaciar carpeta de cola",
                                    on_click=vaciar_cola_publicador,
                                ),
                            ],
                            spacing=2,
                            tight=True,
                        ),
                    ],
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                ft.Divider(height=1, color=BORDER),
                ft.Container(content=lista_cola, expand=True),
                ft.Divider(height=1, color=BORDER),
                ft.ExpansionTile(
                    title=ft.Row([ft.Icon(ft.Icons.EVENT_AVAILABLE, size=15, color=GOLD), pub_prog_titulo], spacing=6, tight=True),
                    expanded=False,
                    dense=True,
                    tile_padding=ft.Padding.symmetric(horizontal=4, vertical=0),
                    controls_padding=ft.Padding.only(left=4, right=4, bottom=6),
                    icon_color=GOLD,
                    collapsed_icon_color=MUTED,
                    controls=[ft.Container(content=lista_prog, height=140)],
                ),
                ft.ExpansionTile(
                    title=ft.Row([ft.Icon(ft.Icons.HISTORY, size=15, color=MUTED), pub_hist_titulo], spacing=6, tight=True),
                    expanded=False,
                    dense=True,
                    tile_padding=ft.Padding.symmetric(horizontal=4, vertical=0),
                    controls_padding=ft.Padding.only(left=4, right=4, bottom=6),
                    icon_color=GOLD,
                    collapsed_icon_color=MUTED,
                    controls=[ft.Container(content=lista_hist, height=150)],
                ),
            ],
            spacing=10,
            expand=True,
        ),
    )

    pub_inspector_vacio = ft.Container(
        expand=True,
        alignment=ft.Alignment.CENTER,
        padding=24,
        visible=True,
        content=ft.Column(
            [
                ft.Container(
                    width=54,
                    height=54,
                    border_radius=14,
                    bgcolor=ft.Colors.with_opacity(0.12, GOLD),
                    border=ft.Border.all(1, ft.Colors.with_opacity(0.32, GOLD)),
                    alignment=ft.Alignment.CENTER,
                    content=ft.Icon(ft.Icons.EDIT_NOTE, size=28, color=GOLD),
                ),
                ft.Text(
                    "Elegí un clip de la cola para editar su copy y portada",
                    size=14,
                    weight=ft.FontWeight.BOLD,
                    color=TEXT,
                    text_align=ft.TextAlign.CENTER,
                ),
                ft.Text(
                    "Ajustá el título de YouTube, descripción, caption de TikTok y vista previa 9:16 antes de publicar.",
                    size=12,
                    color=MUTED,
                    text_align=ft.TextAlign.CENTER,
                    width=420,
                ),
            ],
            spacing=8,
            tight=True,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
        ),
    )

    pub_inspector_cuerpo = ft.Column(
            [
                ft.Row([titulo_seccion("Inspector de Copy", ft.Icons.EDIT), pub_badge_ia], alignment=ft.MainAxisAlignment.SPACE_BETWEEN),
                ft.Row(
                    [
                        ft.Column(
                            [
                                ft.Row(
                                    [
                                        pub_titulo,
                                        ft.Container(
                                            bgcolor=SURFACE_ALT,
                                            border=ft.Border.all(1, BORDER),
                                            border_radius=6,
                                            padding=ft.Padding.symmetric(horizontal=7, vertical=3),
                                            content=pub_contador,
                                        ),
                                        pub_sin_guardar,
                                    ],
                                    spacing=8,
                                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                ),
                                pub_texto_portada,
                                pub_campeon,
                                ft.Row([pub_descripcion, pub_caption], spacing=10, expand=True),
                                ft.Row(
                                    [
                                        pub_comentario_yt,
                                        btn_sugerir_comentario,
                                        btn_copiar_comentario,
                                        pub_comentar_yt,
                                    ],
                                    spacing=8,
                                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                ),
                                pub_opciones_row,
                                pub_portada_aviso,
                            ],
                            expand=6,
                            spacing=10,
                        ),
                        ft.Container(
                            width=244,
                            bgcolor=SURFACE_ALT,
                            border=ft.Border.all(1, BORDER),
                            border_radius=14,
                            padding=12,
                            content=ft.Column(
                                [
                                    ft.Row(
                                        [
                                            ft.Icon(ft.Icons.SMARTPHONE, size=16, color=GOLD),
                                            ft.Text("Portada 9:16", size=12.5, weight=ft.FontWeight.BOLD, color=TEXT),
                                        ],
                                        spacing=6,
                                        tight=True,
                                    ),
                                    contenedor_preview_portada,
                                    btn_regen_portada,
                                ],
                                spacing=10,
                                tight=True,
                                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                            ),
                        ),
                    ],
                    spacing=12,
                    expand=True,
                    vertical_alignment=ft.CrossAxisAlignment.START,
                ),
                ft.Divider(height=1, color=BORDER),
                ft.Row(
                    [
                        ft.Row(
                            [
                                boton("Guardar Texto", icono=ft.Icons.SAVE, primario=True, on_click=guardar_texto_cola),
                                (btn_regen_gancho := boton("Regenerar Gancho", icono=ft.Icons.AUTO_AWESOME, on_click=regenerar_gancho)),
                                boton("Rellenar CTA y Hashtags", icono=ft.Icons.TAG, on_click=rellenar_cta_hashtags),
                            ],
                            spacing=10, run_spacing=8, wrap=True, expand=True,
                        ),
                        ft.Row(
                            [
                                boton("Devolver a Galería", icono=ft.Icons.UNDO, on_click=quitar_de_cola),
                                (btn_eliminar_def := boton("Eliminar definitivo", icono=ft.Icons.DELETE_FOREVER, icon_color=RED, on_click=lambda e: eliminar_definitivo_cola())),
                            ],
                            spacing=10, run_spacing=8, wrap=True,
                        ),
                    ],
                    spacing=16,
                    vertical_alignment=ft.CrossAxisAlignment.START,
                ),
            ],
            spacing=10,
            expand=True,
            scroll=ft.ScrollMode.AUTO,
            visible=False,
    )

    panel_inspector = ft.Container(
        expand=True,
        bgcolor=SURFACE,
        border=ft.Border.all(1, BORDER),
        border_radius=16,
        padding=12,
        content=ft.Column([pub_inspector_vacio, pub_inspector_cuerpo], expand=True, spacing=0),
    )

    # --- Panel de estado de plataformas (barra superior compacta) ---
    def _estado_plataformas():
        base = _base_dir()
        yt_ok = False
        tt_ok = False
        try:
            tk = base / "token_youtube.json"
            yt_ok = tk.exists() and tk.stat().st_size > 0
        except Exception:
            pass
        try:
            pf = base / "perfil_tiktok"
            if pf.is_dir():
                tt_ok = any(pf.rglob("Cookies")) or any(pf.rglob("cookies*")) or any(pf.rglob("Login Data"))
        except Exception:
            pass
        prog, hoy_yt, hoy_tt, proxima, proxima_clip = 0, 0, 0, None, ""
        fecha_ref = None
        if publicador is not None and hasattr(publicador, "_fecha_hoy"):
            try:
                fecha_ref = publicador._fecha_hoy()
            except Exception:
                fecha_ref = None
        try:
            rp = _registro_path()
            if rp.exists():
                d = json.loads(rp.read_text(encoding="utf-8"))
                if isinstance(d, dict):
                    yt_info = d.get("youtube_hoy") or {}
                    if isinstance(yt_info, dict) and (not fecha_ref or yt_info.get("fecha") == fecha_ref):
                        hoy_yt = int(yt_info.get("cantidad", 0) or 0)
                    tt_info = d.get("tiktok_hoy") or {}
                    if isinstance(tt_info, dict) and (not fecha_ref or tt_info.get("fecha") == fecha_ref):
                        hoy_tt = int(tt_info.get("cantidad", 0) or 0)
                    if publicador is not None and hasattr(publicador, "resumen_publicaciones"):
                        if publicador.reconciliar_programados(d) and not _publicador_en_ejecucion():
                            _guardar_registro_gui(d)
                        futuros = [i for i in publicador.resumen_publicaciones(d)["programados"] if i["dt"] is not None]
                        prog = len(futuros)
                        if futuros:
                            proxima = futuros[0]["dt"]
                            proxima_clip = str(futuros[0]["clave"])
        except Exception:
            pass
        try:
            max_yt = int(config.get("max_publicaciones_dia", 2) if config.get("max_publicaciones_dia") is not None else 2)
        except (TypeError, ValueError):
            max_yt = 2
        try:
            raw_tt = config.get("max_publicaciones_tiktok_dia")
            if raw_tt is not None:
                max_tt = int(raw_tt)
            elif publicador is not None and hasattr(publicador, "_max_publicaciones_tiktok_dia"):
                max_tt = int(publicador._max_publicaciones_tiktok_dia())
            else:
                max_tt = max_yt
        except (TypeError, ValueError):
            max_tt = 2
        return yt_ok, tt_ok, prog, hoy_yt, max_yt, hoy_tt, max_tt, proxima, proxima_clip

    pub_status_host = ft.Row(spacing=10, run_spacing=8, wrap=True)

    def refrescar_estado_plataformas() -> None:
        yt_ok, tt_ok, prog, hoy_yt, max_yt, hoy_tt, max_tt, proxima, proxima_clip = _estado_plataformas()
        cupo_yt_txt = f"{hoy_yt}/{max_yt}" if max_yt > 0 else f"{hoy_yt}/∞"
        cupo_tt_txt = f"{hoy_tt}/{max_tt}" if max_tt > 0 else f"{hoy_tt}/∞"
        yt_tope_alcanzado = max_yt > 0 and hoy_yt >= max_yt
        tt_tope_alcanzado = max_tt > 0 and hoy_tt >= max_tt

        def _card(nombre, icono, ok):
            acento = GREEN if ok else MUTED
            return ft.Container(
                bgcolor=SURFACE,
                border=ft.Border.all(
                    1,
                    ft.Colors.with_opacity(0.35, GREEN) if ok else BORDER,
                ),
                border_radius=12,
                padding=ft.Padding.symmetric(horizontal=12, vertical=8),
                content=ft.Row(
                    [
                        ft.Container(
                            width=28,
                            height=28,
                            border_radius=8,
                            bgcolor=ft.Colors.with_opacity(0.14, acento),
                            alignment=ft.Alignment.CENTER,
                            content=ft.Icon(icono, size=16, color=acento),
                        ),
                        ft.Text(nombre, size=12.5, weight=ft.FontWeight.BOLD, color=TEXT),
                        badge_estado("Conectado" if ok else "Desconectado", acento,
                                     ft.Icons.CHECK_CIRCLE if ok else ft.Icons.LINK_OFF),
                    ],
                    spacing=8,
                    tight=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            )

        prox_txt = proxima.astimezone().strftime("%d/%m %H:%M") if proxima else "--"
        prox_largo = prox_txt
        if proxima and proxima_clip:
            _corto = proxima_clip if len(proxima_clip) <= 32 else proxima_clip[:31] + "…"
            prox_largo = f"{prox_txt} · {_corto}"
        resumen = ft.Container(
            bgcolor=SURFACE,
            border=ft.Border.all(1, BORDER),
            border_radius=12,
            padding=ft.Padding.symmetric(horizontal=12, vertical=8),
            content=ft.Row(
                [
                    ft.Container(
                        width=28,
                        height=28,
                        border_radius=8,
                        bgcolor=ft.Colors.with_opacity(0.14, GOLD),
                        alignment=ft.Alignment.CENTER,
                        content=ft.Icon(ft.Icons.EVENT_AVAILABLE, size=16, color=GOLD),
                    ),
                    ft.Row(
                        [
                            ft.Text("Programados:", size=11.5, color=MUTED),
                            ft.Text(str(prog), size=12.5, weight=ft.FontWeight.BOLD, color=TEXT),
                        ],
                        spacing=4,
                        tight=True,
                    ),
                    ft.Container(width=1, height=16, bgcolor=BORDER),
                    ft.Row(
                        [
                            ft.Text("Hoy YT:", size=11.5, color=MUTED),
                            ft.Text(
                                cupo_yt_txt,
                                size=12.5,
                                weight=ft.FontWeight.BOLD,
                                color=AMBER if yt_tope_alcanzado else (GREEN if hoy_yt > 0 else TEXT),
                            ),
                        ],
                        spacing=4,
                        tight=True,
                    ),
                    ft.Container(width=1, height=16, bgcolor=BORDER),
                    ft.Row(
                        [
                            ft.Text("Hoy TikTok:", size=11.5, color=MUTED),
                            ft.Text(
                                cupo_tt_txt,
                                size=12.5,
                                weight=ft.FontWeight.BOLD,
                                color=AMBER if tt_tope_alcanzado else (GREEN if hoy_tt > 0 else TEXT),
                            ),
                        ],
                        spacing=4,
                        tight=True,
                    ),
                    ft.Container(width=1, height=16, bgcolor=BORDER),
                    ft.Row(
                        [
                            ft.Text("Próxima salida:", size=11.5, color=MUTED),
                            ft.Text(
                                prox_largo,
                                size=12,
                                weight=ft.FontWeight.W_600 if proxima else ft.FontWeight.NORMAL,
                                color=GOLD if proxima else MUTED,
                            ),
                        ],
                        spacing=4,
                        tight=True,
                    ),
                ],
                spacing=10,
                tight=True,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )
        pub_status_host.controls = [
            _card("YouTube", ft.Icons.SMART_DISPLAY, yt_ok),
            _card("TikTok", ft.Icons.MUSIC_NOTE, tt_ok),
            resumen,
        ]
        try:
            chip_proxima_pub.content = ft.Row(
                [ft.Icon(ft.Icons.SCHEDULE, size=16, color=GOLD if proxima else MUTED),
                 ft.Text(f"Próxima pub. {prox_txt}", size=11, color=GOLD if proxima else MUTED)],
                spacing=5, tight=True)
            chip_proxima_pub.visible = bool(proxima)
        except Exception:
            pass

    try:
        refrescar_estado_plataformas()
    except Exception:
        pass

    barra_acciones_pub = ft.Container(
        bgcolor=SURFACE,
        border=ft.Border.all(1, BORDER),
        border_radius=12,
        padding=ft.Padding.symmetric(horizontal=12, vertical=8),
        content=ft.Row(
            [
                ft.Row(
                    [btn_arrancar, btn_detener, pub_estado],
                    spacing=10,
                    wrap=True,
                    run_spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                ft.Row(
                    [btn_ajustes_pub, menu_mas_pub],
                    spacing=2,
                    tight=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            ],
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
    )

    vista_publicador = ft.Column(
        [
            barra_acciones_pub,
            pub_status_host,
            pub_progress_row,
            ft.Row([panel_cola_lista, panel_inspector], expand=True, spacing=10),
        ],
        spacing=10,
        expand=True,
    )


    return {
        "vista": vista_publicador,
        "cargar_cola": cargar_cola,
        "refrescar_estado_plataformas": refrescar_estado_plataformas,
        "cargar_registro_gui": _cargar_registro_gui,
        "abrir_url": _abrir_url,
        "estado_pub": estado_pub,
        "estado_badge": _estado_badge,
        "lista_cola": lista_cola,
        "pub_plataformas": pub_plataformas,
    }


__all__ = [
    "construir_vista_publicador",
    "normalizar_plataformas_objetivo_ui",
    "clip_completado_en_plataformas",
    "calcular_estado_badge_cola",
]
