"""ui/galeria.py — Vista Galería, reproductor flet_video, recorte y editor de Gancho/CTA con preview 9:16."""

import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import flet as ft

from ui.tema import (
    AMBER,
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


def construir_vista_galeria(ctx: dict) -> dict:
    """Construye la vista Galería y devuelve sus controles/callbacks compartidos."""
    page = ctx["page"]
    config = ctx["config"]
    log = ctx["log_fn"]
    _dispatch_ui = ctx["dispatch_ui_fn"]
    main_mod = ctx.get("main_mod")
    publicador = ctx.get("publicador")
    titulos_ia = ctx.get("titulos_ia")
    banco_estilo = ctx.get("banco_estilo")
    TIENE_VIDEO = ctx["TIENE_VIDEO"]
    Video = ctx.get("Video")
    VideoMedia = ctx.get("VideoMedia")
    PlaylistMode = ctx.get("PlaylistMode")
    SIN_VENTANA = ctx["SIN_VENTANA"]
    escanear_clips = ctx["escanear_clips"]
    _clips_dir = ctx["clips_dir_fn"]
    _cola_dir = ctx["cola_dir_fn"]
    _registro_path = ctx["registro_path_fn"]
    abrir_en_explorador = ctx["abrir_en_explorador"]
    _ubicar_binario_edicion = ctx["ubicar_binario_edicion"]
    _obtener_duracion_video_edicion = ctx["obtener_duracion_video_edicion"]
    recortar_video_clip = ctx["recortar_video_clip"]
    enviar_clip_a_cola_fn = ctx["enviar_clip_a_cola_fn"]
    _mtime = ctx["mtime_fn"]
    _leer_json_dict = ctx["leer_json_dict"]
    _leer_titulo_metadata_txt = ctx["leer_titulo_metadata_txt"]
    _extraer_campeon_clip_galeria = ctx["extraer_campeon_clip_galeria"]
    _formatear_clip_legible = ctx["formatear_clip_legible"]

    clip_listo_dropdown = ft.Dropdown(
        label="Clip objetivo",
        hint_text="Usa el clip seleccionado o elegí uno de la lista",
        options=[],
        filled=True,
        fill_color=SURFACE_ALT,
        border={
            ft.ControlState.DEFAULT: ft.OutlineInputBorder(border_radius=8, side=ft.BorderSide(1, BORDER)),
            ft.ControlState.FOCUSED: ft.OutlineInputBorder(border_radius=8, side=ft.BorderSide(1.5, GOLD)),
        },
        text_size=12.5,
        label_style=ft.TextStyle(size=12, color=MUTED),
        dense=True,
        height=40,
        expand=True,
    )
    gancho_edit_input = campo(
        "Gancho inicial (video)",
        hint_text="Texto que aparece al principio del video (sin emojis)",
    )
    cta_edit_input = campo(
        "CTA de cierre (video)",
        hint_text="Texto que aparece al final del video (sin emojis)",
    )
    gal_chips_overlay_lbl = ft.Text("Ideas de gancho:", size=11, color=MUTED, visible=False)
    gal_chips_overlay = ft.Row(wrap=True, spacing=6, run_spacing=6)
    gal_chips_cta_lbl = ft.Text("Ideas de CTA:", size=11, color=MUTED, visible=False)
    gal_chips_cta = ft.Row(wrap=True, spacing=6, run_spacing=6)

    # --- Vista previa overlay 9:16 en vivo (~170x300 px) ---
    _PREV916_W = 170
    _PREV916_H = 300
    _preview_916_state = {"seq": 0}

    def _placeholder_preview_916() -> ft.Control:
        return ft.Column(
            [
                ft.Icon(ft.Icons.MOVIE_OUTLINED, size=22, color=MUTED),
                ft.Text(
                    "Elegí un clip\npara ver el frame",
                    size=10.5,
                    color=MUTED,
                    text_align=ft.TextAlign.CENTER,
                ),
            ],
            spacing=4,
            tight=True,
            alignment=ft.MainAxisAlignment.CENTER,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
        )

    preview_916_bg_host = ft.Container(
        width=_PREV916_W,
        height=_PREV916_H,
        bgcolor="#090E16",
        alignment=ft.Alignment.CENTER,
        content=_placeholder_preview_916(),
    )
    preview_916_gancho_txt = ft.Text(
        "",
        size=10,
        weight=ft.FontWeight.BOLD,
        color="#FFFFFF",
        text_align=ft.TextAlign.CENTER,
        max_lines=3,
        overflow=ft.TextOverflow.ELLIPSIS,
    )
    preview_916_gancho_banner = ft.Container(
        top=100,
        left=8,
        right=8,
        visible=False,
        bgcolor=ft.Colors.with_opacity(0.88, "#0E1118"),
        border=ft.Border.all(1, ft.Colors.with_opacity(0.28, "#FFFFFF")),
        border_radius=6,
        padding=ft.Padding.symmetric(horizontal=7, vertical=5),
        alignment=ft.Alignment.CENTER,
        content=preview_916_gancho_txt,
    )
    preview_916_cta_txt = ft.Text(
        "",
        size=9.5,
        weight=ft.FontWeight.BOLD,
        color="#FFFFFF",
        text_align=ft.TextAlign.CENTER,
        max_lines=2,
        overflow=ft.TextOverflow.ELLIPSIS,
    )
    preview_916_cta_pill = ft.Container(
        bottom=28,
        left=10,
        right=10,
        visible=False,
        bgcolor=ft.Colors.with_opacity(0.90, "#0E1118"),
        border=ft.Border.all(1.3, "#D4AF37"),
        border_radius=999,
        padding=ft.Padding.symmetric(horizontal=9, vertical=4),
        alignment=ft.Alignment.CENTER,
        content=preview_916_cta_txt,
    )
    preview_916_box = ft.Container(
        width=_PREV916_W,
        height=_PREV916_H,
        border_radius=10,
        border=ft.Border.all(1, BORDER),
        clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
        bgcolor="#090E16",
        content=ft.Stack(
            [
                preview_916_bg_host,
                preview_916_gancho_banner,
                preview_916_cta_pill,
            ],
            width=_PREV916_W,
            height=_PREV916_H,
        ),
    )
    panel_preview_916 = ft.Column(
        [
            ft.Text("Vista previa overlay (9:16)", size=11, weight=ft.FontWeight.BOLD, color=MUTED),
            preview_916_box,
        ],
        spacing=6,
        tight=True,
        horizontal_alignment=ft.CrossAxisAlignment.CENTER,
    )

    def _actualizar_preview_overlay_916(e=None) -> None:
        g_val = (gancho_edit_input.value or "").strip()
        c_val = (cta_edit_input.value or "").strip()
        if titulos_ia is not None:
            g_val = titulos_ia.sanitizar_texto_overlay_ti(g_val) if g_val else ""
            c_val = titulos_ia.sanitizar_texto_overlay_ti(c_val) if c_val else ""
        preview_916_gancho_txt.value = g_val
        preview_916_gancho_banner.visible = bool(g_val)
        preview_916_cta_txt.value = c_val
        preview_916_cta_pill.visible = bool(c_val)
        if e is not None:
            try:
                page.update()
            except Exception:
                pass

    gancho_edit_input.on_change = _actualizar_preview_overlay_916
    cta_edit_input.on_change = _actualizar_preview_overlay_916

    def _resolver_cta_inicial_clip(meta_d: dict | None = None) -> str:
        cta_res = ""
        if isinstance(meta_d, dict):
            for k_meta in ("cta_overlay", "cta", "cta_cierre", "cta_texto"):
                v = meta_d.get(k_meta)
                if isinstance(v, str) and v.strip():
                    cta_res = v.strip()
                    break
        if not cta_res and isinstance(config, dict):
            for k_cfg in ("cta_overlay", "cta_cierre", "cta_default"):
                v = config.get(k_cfg)
                if isinstance(v, str) and v.strip():
                    cta_res = v.strip()
                    break
        if not cta_res and titulos_ia is not None:
            quemar_cfg = True
            if isinstance(config, dict) and "quemar_cta_cierre" in config:
                quemar_cfg = bool(config.get("quemar_cta_cierre", True))
            if quemar_cfg:
                ev_ref = ""
                if isinstance(meta_d, dict):
                    ev_ref = str(meta_d.get("evento") or meta_d.get("titulo") or "")
                try:
                    cta_res = titulos_ia.cta_por_evento(ev_ref, rotar=True)
                except TypeError:
                    cta_res = titulos_ia.cta_por_evento(ev_ref)
                except Exception:
                    cta_res = ""
        if titulos_ia is not None and cta_res:
            cta_res = titulos_ia.sanitizar_texto_overlay_ti(cta_res)
        return cta_res

    def _cargar_frame_preview_916(video_path: Path | None) -> None:
        _preview_916_state["seq"] += 1
        seq_actual = _preview_916_state["seq"]
        if video_path is None or not Path(video_path).exists():
            preview_916_bg_host.content = _placeholder_preview_916()
            return

        vp = Path(video_path)

        def _frame_worker() -> None:
            fuente_frame = vp
            try:
                orig = vp.with_name(vp.stem + ".orig" + vp.suffix)
                if orig.exists() and orig.stat().st_size > 0:
                    fuente_frame = orig
            except Exception:
                fuente_frame = vp

            tmp_dir = Path(tempfile.gettempdir())
            for viejo in tmp_dir.glob("clipslol_prev916_*.jpg"):
                try:
                    viejo.unlink()
                except Exception:
                    pass
            dest = tmp_dir / f"clipslol_prev916_{int(time.time() * 1000)}_{seq_actual}.jpg"
            ff_bin = _ubicar_binario_edicion("ffmpeg")
            extraido = False
            for t_seek in ("1.0", "0.0"):
                try:
                    cmd_f = [
                        ff_bin, "-y", "-loglevel", "error",
                        "-ss", t_seek, "-i", str(fuente_frame),
                        "-frames:v", "1", "-vf", "scale=340:600",
                        "-q:v", "4", str(dest),
                    ]
                    r_f = subprocess.run(
                        cmd_f,
                        capture_output=True,
                        timeout=12,
                        creationflags=SIN_VENTANA,
                    )
                    if r_f.returncode == 0 and dest.exists() and dest.stat().st_size > 0:
                        extraido = True
                        break
                except Exception:
                    continue

            def _aplicar_frame_ui() -> None:
                if _preview_916_state["seq"] != seq_actual:
                    return
                if extraido and dest.exists():
                    preview_916_bg_host.content = ft.Image(
                        src=str(dest),
                        width=_PREV916_W,
                        height=_PREV916_H,
                        fit=ft.BoxFit.COVER,
                    )
                else:
                    preview_916_bg_host.content = _placeholder_preview_916()
                try:
                    page.update()
                except Exception:
                    pass

            _dispatch_ui(_aplicar_frame_ui)

        threading.Thread(target=_frame_worker, daemon=True).start()

    def _on_select_clip_dropdown(e=None) -> None:
        sel = (clip_listo_dropdown.value or "").strip()
        if not sel:
            return
        p = Path(sel)
        vp = (p / "video.mp4") if p.is_dir() else p
        carp = vp.parent
        meta_d = {}
        try:
            jp = carp / "metadata.json"
            if jp.exists():
                cargado = json.loads(jp.read_text(encoding="utf-8"))
                if isinstance(cargado, dict):
                    meta_d = cargado
        except Exception:
            meta_d = {}
        g_guard = str(
            meta_d.get("gancho_overlay") or meta_d.get("texto_portada") or meta_d.get("gancho") or ""
        ).strip()
        if titulos_ia is not None and g_guard:
            g_guard = titulos_ia.sanitizar_texto_overlay_ti(g_guard)
        gancho_edit_input.value = g_guard
        cta_edit_input.value = _resolver_cta_inicial_clip(meta_d)
        _actualizar_preview_overlay_916()
        _cargar_frame_preview_916(vp)
        try:
            page.update()
        except Exception:
            pass

    clip_listo_dropdown.on_select = _on_select_clip_dropdown

    def _aplicar_chip_a_gancho_video(texto_chip: str) -> None:
        limpio = (texto_chip or "").strip()
        if titulos_ia is not None and limpio:
            limpio = titulos_ia.sanitizar_texto_overlay_ti(limpio)
        gancho_edit_input.value = limpio
        _actualizar_preview_overlay_916()
        try:
            page.update()
        except Exception:
            pass

    def _aplicar_chip_a_cta_video(texto_chip: str) -> None:
        limpio = (texto_chip or "").strip()
        if titulos_ia is not None and limpio:
            limpio = titulos_ia.sanitizar_texto_overlay_ti(limpio)
        cta_edit_input.value = limpio
        _actualizar_preview_overlay_916()
        try:
            page.update()
        except Exception:
            pass

    def _generar_ideas_edit_ui(e=None) -> None:
        contexto_base = (gal_desc_input.value or "").strip()
        if not contexto_base:
            contexto_base = (gancho_edit_input.value or "").strip()

        btn_generar_ideas_edit.disabled = True
        btn_generar_ideas_edit.content = "Generando..."
        page.update()

        def worker():
            ideas = []
            ideas_cta = []
            try:
                campeon = ""
                evento_meta = ""
                ctx_meta = ""
                try:
                    vp_sel = _resolver_video_editar_overlay()
                    if vp_sel is not None:
                        jp = vp_sel.parent / "metadata.json"
                        if jp.exists():
                            d = json.loads(jp.read_text(encoding="utf-8"))
                            if isinstance(d, dict):
                                campeon = str(d.get("campeon") or d.get("champion") or "").strip()
                                evento_meta = str(d.get("evento") or d.get("tipo_evento") or "").strip()
                                ctx_meta = str(d.get("descripcion") or d.get("titulo") or "").strip()
                except Exception:
                    campeon = ""

                ctx_final = " | ".join(p for p in (contexto_base, ctx_meta) if p) or "clip de LoL"
                if titulos_ia is not None:
                    ideas = titulos_ia.generar_ideas_gancho(
                        ctx_final, campeon=campeon, cantidad=3
                    )
                    if hasattr(titulos_ia, "generar_ideas_cta"):
                        ideas_cta = titulos_ia.generar_ideas_cta(
                            ctx_final, campeon=campeon, evento=evento_meta, cantidad=3
                        )
            except Exception as ex:
                log(f"[ERROR] Error ideas overlay: {ex}")
                ideas = []
                ideas_cta = []
            finally:
                def ui():
                    try:
                        gal_chips_overlay.controls.clear()
                        for idea in (ideas or [])[:3]:
                            gal_chips_overlay.controls.append(
                                ft.Button(
                                    idea,
                                    on_click=lambda ev, t=idea: _aplicar_chip_a_gancho_video(t),
                                    style=ft.ButtonStyle(
                                        text_style=ft.TextStyle(size=12),
                                        padding=ft.Padding.symmetric(horizontal=10, vertical=6),
                                    ),
                                )
                            )
                        gal_chips_overlay_lbl.visible = bool(gal_chips_overlay.controls)

                        gal_chips_cta.controls.clear()
                        for cta_op in (ideas_cta or [])[:3]:
                            gal_chips_cta.controls.append(
                                ft.Button(
                                    cta_op,
                                    on_click=lambda ev, t=cta_op: _aplicar_chip_a_cta_video(t),
                                    style=ft.ButtonStyle(
                                        text_style=ft.TextStyle(size=12),
                                        padding=ft.Padding.symmetric(horizontal=10, vertical=6),
                                    ),
                                )
                            )
                        gal_chips_cta_lbl.visible = bool(gal_chips_cta.controls)

                        if ideas and not (gancho_edit_input.value or "").strip():
                            gancho_edit_input.value = ideas[0]
                        cta_actual_low = (cta_edit_input.value or "").strip().lower()
                        if ideas_cta and (not cta_actual_low or "lo peleabas o te ibas" in cta_actual_low):
                            cta_edit_input.value = ideas_cta[0]
                        _actualizar_preview_overlay_916()
                    finally:
                        btn_generar_ideas_edit.disabled = False
                        btn_generar_ideas_edit.content = "Generar ideas"
                        try:
                            page.update()
                        except Exception:
                            pass

                _dispatch_ui(ui)

        threading.Thread(target=worker, daemon=True).start()

    btn_generar_ideas_edit = boton(
        "Generar ideas",
        icono=ft.Icons.AUTO_AWESOME,
        on_click=_generar_ideas_edit_ui,
    )

    def _resolver_video_editar_overlay() -> Path | None:
        sel_drop = (clip_listo_dropdown.value or "").strip()
        if sel_drop:
            p = Path(sel_drop)
            if p.is_dir() and (p / "video.mp4").exists():
                return p / "video.mp4"
            if p.exists():
                return p
        carp = clip_actual.get("carpeta")
        if carp:
            vp = Path(carp) / "video.mp4"
            if vp.exists():
                return vp
        return None

    def _recargar_video_player_galeria(video_path: Path) -> None:
        """Recarga ft.Video vaciando playlist + update() y reasignando VideoMedia + update()."""
        if not TIENE_VIDEO:
            return
        try:
            actual = player_host.content
            if isinstance(actual, Video):
                try:
                    actual.playlist = []
                    actual.update()
                except Exception:
                    pass
                try:
                    page.update()
                except Exception:
                    pass
            nuevo_player = Video(
                key=f"gal_vid_{int(time.time() * 1000)}",
                playlist=[],
                autoplay=True,
                expand=True,
                fit=ft.BoxFit.CONTAIN,
                fill_color=CONSOLA_BG,
                playlist_mode=PlaylistMode.NONE,
            )
            player_host.content = nuevo_player
            page.update()
            nuevo_player.playlist = [VideoMedia(resource=video_path.resolve().as_uri())]
            try:
                nuevo_player.update()
            except Exception:
                pass
            page.update()
        except Exception as ex_vid:
            log(f"[AVISO] Recarga directa de reproductor falló, reintentando: {ex_vid}")
            reproducir(video_path.parent)

    def _rerender_gancho_clip_ui(e=None) -> None:
        vp = _resolver_video_editar_overlay()
        if vp is None:
            log("[AVISO] Seleccioná un clip en Galería primero.")
            mostrar_toast("Seleccioná un clip primero", tipo="error", page=page)
            page.update()
            return
        gancho_raw = (gancho_edit_input.value or "").strip()
        cta_raw = (cta_edit_input.value or "").strip()
        if titulos_ia is not None:
            gancho_clean = titulos_ia.sanitizar_texto_overlay_ti(gancho_raw) if gancho_raw else ""
            cta_clean = titulos_ia.sanitizar_texto_overlay_ti(cta_raw) if cta_raw else ""
        else:
            gancho_clean = gancho_raw
            cta_clean = cta_raw

        if not gancho_clean and not cta_clean:
            log("[AVISO] Ingresá un Gancho o un CTA antes de aplicar al video.")
            mostrar_toast("Escribí un gancho o CTA para quemar en el video", tipo="error", page=page)
            page.update()
            return

        # Liberar el archivo MP4 del reproductor antes de correr FFmpeg en Windows
        try:
            if TIENE_VIDEO and isinstance(player_host.content, Video):
                player_ref = player_host.content
                try:
                    player_ref.playlist = []
                    player_ref.update()
                except Exception:
                    pass
                player_host.content = None
                page.update()
                page.run_task(_pausar_video_async, player_ref)
        except Exception:
            pass

        btn_rerender_gancho.disabled = True
        btn_rerender_gancho.content = "Aplicando..."
        page.update()

        def _worker() -> None:
            err_msg = ""
            ok = False
            try:
                time.sleep(0.15)
                if main_mod is not None and hasattr(main_mod, "inyectar_overlays_clip"):
                    main_mod.inyectar_overlays_clip(
                        vp,
                        gancho_texto=gancho_clean or None,
                        cta_texto=cta_clean or None,
                        config=config,
                        forzar=True,
                    )
                    jp = vp.parent / "metadata.json"
                    try:
                        meta_d = json.loads(jp.read_text(encoding="utf-8")) if jp.exists() else {}
                        if not isinstance(meta_d, dict):
                            meta_d = {}
                        meta_d["gancho"] = gancho_clean
                        meta_d["gancho_overlay"] = gancho_clean
                        meta_d["texto_portada"] = gancho_clean
                        meta_d["cta"] = cta_clean
                        meta_d["cta_overlay"] = cta_clean
                        jp.write_text(json.dumps(meta_d, indent=2, ensure_ascii=False), encoding="utf-8")
                        if banco_estilo is not None:
                            try:
                                banco_estilo.registrar_ejemplo_usuario(gancho=gancho_clean, cta=cta_clean)
                            except Exception:
                                pass
                    except Exception as ex_meta:
                        log(f"[AVISO] No se pudo guardar metadata.json: {ex_meta}")
                    ok = True
                else:
                    err_msg = "Función inyectar_overlays_clip no disponible."
            except Exception as ex:
                err_msg = str(ex)
            finally:
                def _ui_final():
                    try:
                        if ok:
                            gancho_edit_input.value = gancho_clean
                            cta_edit_input.value = cta_clean
                            _actualizar_preview_overlay_916()
                            _actualizar_restaurar_gal()
                            log(
                                f"[OK] Gancho/CTA quemados en {vp.parent.name}: "
                                f"gancho='{gancho_clean}' | cta='{cta_clean}'"
                            )
                            mostrar_toast("Gancho y CTA quemados en el video", page=page)
                            if clip_actual.get("carpeta") == vp.parent or clip_actual.get("carpeta") is None:
                                clip_actual["carpeta"] = vp.parent
                                _recargar_video_player_galeria(vp)
                        else:
                            log(f"[ERROR] Error aplicando overlay: {err_msg}")
                            mostrar_toast(f"Error aplicando overlay: {err_msg}", tipo="error", page=page)
                            if clip_actual.get("carpeta") == vp.parent:
                                _recargar_video_player_galeria(vp)
                    finally:
                        btn_rerender_gancho.disabled = False
                        btn_rerender_gancho.content = "Aplicar al video"
                        try:
                            page.update()
                        except Exception:
                            pass

                _dispatch_ui(_ui_final)

        threading.Thread(target=_worker, daemon=True).start()

    btn_rerender_gancho = boton(
        "Aplicar al video",
        icono=ft.Icons.MOVIE_CREATION,
        primario=True,
        on_click=_rerender_gancho_clip_ui,
    )

    gal_desc_input = campo(
        "Contexto para generar Gancho y CTA con IA",
        hint_text="¿Qué pasó? Ej: oneshot a Zed, 1vs2 en top...",
        expand=True,
    )

    tarjeta_editar_gancho = tarjeta(
        titulo_seccion("Gancho y CTA en video", ft.Icons.SUBTITLES),
        subtitulo("Escribí qué pasó en el clip para generar ideas de Gancho y CTA, o editalos a mano y usá 'Aplicar al video'."),
        ft.Row(
            [
                ft.Column(
                    [
                        gal_desc_input,
                        gancho_edit_input,
                        gal_chips_overlay_lbl,
                        gal_chips_overlay,
                        cta_edit_input,
                        gal_chips_cta_lbl,
                        gal_chips_cta,
                        ft.Row([btn_generar_ideas_edit, btn_rerender_gancho], spacing=8),
                    ],
                    spacing=10,
                    expand=True,
                ),
                panel_preview_916,
            ],
            spacing=14,
            vertical_alignment=ft.CrossAxisAlignment.START,
        ),
        padding=12,
    )

    # ---------------------------------------------------------- Vista 2: Galería
    lista_clips = ft.ListView(expand=True, spacing=4, padding=0)
    player_host = ft.Container(
        width=252,
        height=448,
        bgcolor=CONSOLA_BG,
        border_radius=12,
        border=ft.Border.all(1, BORDER),
        alignment=ft.Alignment.CENTER,
        clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
        content=ft.Column(
            [
                ft.Icon(ft.Icons.PLAY_CIRCLE_OUTLINE, size=18, color=MUTED),
                ft.Text("Elegí un clip de la lista", color=MUTED, size=12.5),
            ],
            spacing=8,
            tight=True,
            alignment=ft.MainAxisAlignment.CENTER,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
        ),
    )
    clip_actual = {"carpeta": None, "grupo": None, "todos": []}
    gal_titulo_edit = campo("Título del clip", value="", expand=True)
    gal_sin_guardar = ft.Container(
        visible=False,
        content=ft.Row(
            [
                ft.Icon(ft.Icons.EDIT_NOTE, size=16, color=AMBER),
                ft.Text("Sin guardar", size=11, color=AMBER),
            ],
            spacing=4,
            tight=True,
        ),
    )
    btn_ganchos = boton(
        "Ganchos",
        icono=ft.Icons.AUTO_AWESOME,
        height=40,
        on_click=lambda e: generar_ganchos_galeria(),
    )
    gal_chips = ft.Row(wrap=True, spacing=6, run_spacing=6)
    titulo_clip = ft.Text("Ningún clip seleccionado", size=15, weight=ft.FontWeight.BOLD, color=TEXT)
    metadata_texto = ft.Text(
        "Elegí un clip para ver su título, descripción y hashtags.",
        size=12.5,
        color=MUTED,
        selectable=True,
    )
    metadata_panel = ft.Container(
        height=135,
        bgcolor=SURFACE,
        border=ft.Border.all(1, BORDER),
        border_radius=12,
        padding=12,
        content=ft.Column(
            [
                ft.Row(
                    [
                        ft.Icon(ft.Icons.DESCRIPTION, size=16, color=GOLD),
                        ft.Text(
                            "Metadata para TikTok",
                            size=12.5,
                            weight=ft.FontWeight.BOLD,
                            color=TEXT,
                        ),
                    ],
                    spacing=6,
                    tight=True,
                ),
                ft.Column([metadata_texto], scroll=ft.ScrollMode.AUTO, expand=True),
            ],
            spacing=6,
            tight=True,
            expand=True,
        ),
    )

    def _fmt_seg(v) -> str:
        try:
            v = float(v)
        except (TypeError, ValueError):
            v = 0.0
        m = int(v // 60)
        s = v - m * 60
        return f"{m:02d}:{s:04.1f}"

    async def _pausar_video_async(player) -> None:
        try:
            await player.pause()
        except Exception:
            pass
        try:
            await player.stop()
        except Exception:
            pass

    async def _seek_player_async(player, seconds) -> None:
        try:
            sec = float(seconds)
            s = int(sec)
            us = int(round((sec - s) * 1_000_000))
            await player.seek(ft.Duration(seconds=s, microseconds=us))
        except Exception:
            try:
                await player.seek(int(seconds))
            except Exception:
                pass

    def _on_gal_range_change(e=None) -> None:
        try:
            s = float(gal_range_slider.start_value)
            en = float(gal_range_slider.end_value)
        except Exception:
            return
        gal_inicio_lbl.value = f"Inicio: {_fmt_seg(s)}"
        gal_sel_lbl.value = f"Duración seleccionada: {max(0.0, en - s):.1f} s"
        gal_fin_lbl.value = f"Fin: {_fmt_seg(en)}"
        prev = getattr(gal_range_slider, "_prev", None)
        moved_start = prev is None or abs(prev[0] - s) > 1e-9
        moved_end = prev is None or abs(prev[1] - en) > 1e-9
        gal_range_slider._prev = (s, en)
        player = player_host.content if (TIENE_VIDEO) else None
        if isinstance(player, Video):
            if moved_start and not moved_end:
                page.run_task(_seek_player_async, player, s)
            elif moved_end and not moved_start:
                page.run_task(_seek_player_async, player, en)
            elif moved_start and moved_end:
                page.run_task(_seek_player_async, player, s)
        try:
            page.update()
        except Exception:
            pass

    clipboard = ft.Clipboard()
    page.services.append(clipboard)

    def reproducir(carpeta: Path, playlist: list[Path] | None = None) -> None:
        video_path = carpeta / "video.mp4"
        if not TIENE_VIDEO:
            abrir_en_explorador(video_path)
            return
        rutas = playlist or [video_path]
        player_host.content = Video(
            playlist=[VideoMedia(resource=p.as_uri()) for p in rutas],
            autoplay=True,
            expand=True,
            fit=ft.BoxFit.CONTAIN,
            fill_color=CONSOLA_BG,
            playlist_mode=PlaylistMode.NONE,
        )
        page.update()

    async def copiar_metadata(e) -> None:
        if metadata_texto.value:
            await clipboard.set(metadata_texto.value)
            mostrar_toast("Metadata copiada al portapapeles", page=page)
            page.update()

    _etiquetas_galeria: dict[str, dict] = {}

    def seleccionar_clip(carpeta: Path, grupo: str | None = None, etiqueta_header: str | None = None) -> None:
        clip_actual["carpeta"] = carpeta
        info_etq = _etiquetas_galeria.get(str(carpeta.resolve()), {})
        if grupo is None:
            grupo = info_etq.get("partida_lbl")
        clip_actual["grupo"] = grupo
        header_legible = etiqueta_header or info_etq.get("etiqueta_header")
        if not header_legible:
            meta_tmp = _leer_json_dict(carpeta / "metadata.json")
            meta_pad = _leer_json_dict(carpeta.parent / "metadata.json")
            ch_tmp = _extraer_campeon_clip_galeria(carpeta, meta_tmp, meta_pad)
            _, tag_tmp, tit_tmp = _formatear_clip_legible(carpeta, meta_tmp, ch_tmp)
            header_legible = f"{grupo} — {tag_tmp} {tit_tmp}" if grupo else f"{tag_tmp} {tit_tmp}"
        titulo_clip.value = header_legible
        try:
            vp_sel = str(carpeta / "video.mp4")
            if any(opt.key == vp_sel for opt in (clip_listo_dropdown.options or [])):
                clip_listo_dropdown.value = vp_sel
        except Exception:
            pass
        meta = carpeta / "metadata.txt"
        metadata_texto.value = meta.read_text(encoding="utf-8") if meta.exists() else "Sin metadata."
        metadata_texto.color = TEXT
        gancho_guardado = ""
        meta_clip_d: dict = {}
        try:
            jp = carpeta / "metadata.json"
            if jp.exists():
                d = json.loads(jp.read_text(encoding="utf-8"))
                if isinstance(d, dict):
                    meta_clip_d = d
                    gal_titulo_edit.value = str(d.get("titulo") or d.get("titulo_yt") or carpeta.name)
                    gancho_guardado = str(
                        d.get("gancho_overlay") or d.get("texto_portada") or d.get("gancho") or ""
                    ).strip()
                else:
                    gal_titulo_edit.value = carpeta.name
            else:
                gal_titulo_edit.value = carpeta.name
        except Exception:
            gal_titulo_edit.value = carpeta.name
        if titulos_ia is not None and gancho_guardado:
            gancho_guardado = titulos_ia.sanitizar_texto_overlay_ti(gancho_guardado)
        gancho_edit_input.value = gancho_guardado
        cta_edit_input.value = _resolver_cta_inicial_clip(meta_clip_d)
        _actualizar_preview_overlay_916()
        _cargar_frame_preview_916(carpeta / "video.mp4")
        gal_sin_guardar.visible = False
        gal_desc_input.value = ""
        gal_chips.controls.clear()
        gal_chips_overlay.controls.clear()
        gal_chips_overlay_lbl.visible = False
        gal_chips_cta.controls.clear()
        gal_chips_cta_lbl.visible = False
        try:
            if isinstance(meta_clip_d.get("ganchos"), list):
                for op in [str(g).strip() for g in meta_clip_d["ganchos"] if str(g).strip()][:3]:
                    op_clean = (
                        titulos_ia.sanitizar_texto_overlay_ti(op)
                        if titulos_ia is not None
                        else op
                    )
                    if not op_clean:
                        continue
                    gal_chips.controls.append(
                        ft.Button(
                            op_clean,
                            on_click=lambda ev, t=op_clean: seleccionar_gancho(t),
                            style=ft.ButtonStyle(
                                text_style=ft.TextStyle(size=12),
                                padding=ft.Padding.symmetric(horizontal=10, vertical=6),
                            ),
                        )
                    )
        except Exception:
            pass
        reproducir(carpeta)
        _actualizar_restaurar_gal()
        page.update()

        def _cargar_duracion_worker() -> None:
            try:
                vp = carpeta / "video.mp4"
                dur = _obtener_duracion_video_edicion(vp)
                if clip_actual.get("carpeta") != carpeta:
                    return
                gal_duracion.value = f"Duración: {dur:.1f} s"
                gal_range_slider.min = 0
                gal_range_slider.max = dur if dur > 0 else 1
                gal_range_slider.start_value = 0
                gal_range_slider.end_value = dur if dur > 0 else 1
                gal_range_slider.divisions = max(1, int(dur * 2)) if dur > 0 else 1
                gal_inicio_lbl.value = "Inicio: 00:00.0"
                gal_sel_lbl.value = f"Duración seleccionada: {dur:.1f} s"
                gal_fin_lbl.value = f"Fin: {_fmt_seg(dur)}"
                gal_range_slider._prev = (0.0, float(dur))
            except Exception:
                gal_duracion.value = ""
            try:
                page.update()
            except Exception:
                pass

        threading.Thread(target=_cargar_duracion_worker, daemon=True).start()

    def _guardar_titulo_galeria(texto: str) -> None:
        carpeta = clip_actual.get("carpeta")
        if not carpeta:
            return
        carpeta = Path(carpeta)
        json_path = carpeta / "metadata.json"
        data = {}
        if json_path.exists():
            try:
                data = json.loads(json_path.read_text(encoding="utf-8"))
            except Exception:
                data = {}
        if not isinstance(data, dict):
            data = {}
        t = (texto or "").strip()
        data["titulo"] = t
        data["titulo_yt"] = t
        data["title_yt"] = t
        data["titulo_youtube"] = t
        try:
            json_path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
            mostrar_toast("Copy guardado")
            try:
                gal_sin_guardar.visible = False
            except Exception:
                pass
        except Exception:
            pass
        try:
            meta_path = carpeta / "metadata.txt"
            hashtags = ""
            if meta_path.exists():
                try:
                    for linea in meta_path.read_text(encoding="utf-8").splitlines():
                        pass
                except Exception:
                    hashtags = ""
            contenido = f"TÍTULO:\n{t}\n\nDESCRIPCIÓN / RAZÓN:\n{str(data.get('razon') or '').strip()}\n\nHASHTAGS:\n{hashtags}\n"
            meta_path.write_text(contenido, encoding="utf-8")
        except Exception:
            pass

    def seleccionar_gancho(gancho_video: str) -> None:
        """Carga el chip elegido en 'Gancho inicial (video)' y actualiza la vista previa 9:16."""
        _aplicar_chip_a_gancho_video(gancho_video)

    gal_titulo_edit.on_change = lambda e: (setattr(gal_sin_guardar, "visible", True), page.update())

    def generar_ganchos_galeria(e=None) -> None:
        carpeta = clip_actual.get("carpeta")
        if not carpeta:
            vp_alt = _resolver_video_editar_overlay()
            if vp_alt is not None:
                carpeta = vp_alt.parent
        if not carpeta:
            mostrar_toast("Seleccioná un clip primero", tipo="error", page=page)
            page.update()
            return
        btn_ganchos.disabled = True
        btn_ganchos.content = "Generando..."
        page.update()

        def worker():
            opciones = []
            try:
                contexto = (gal_desc_input.value or "").strip()
                if not contexto:
                    contexto = (gal_titulo_edit.value or "").strip()
                campeon = ""
                jp = Path(carpeta) / "metadata.json"
                meta_d = {}
                try:
                    if jp.exists():
                        cargado = json.loads(jp.read_text(encoding="utf-8"))
                        if isinstance(cargado, dict):
                            meta_d = cargado
                            campeon = str(meta_d.get("campeon") or meta_d.get("champion") or "").strip()
                except Exception:
                    campeon = ""

                if titulos_ia is not None:
                    opciones = titulos_ia.generar_opciones_titulo(
                        contexto,
                        titulo_actual=gal_titulo_edit.value or "",
                        campeon=campeon,
                        cantidad=3,
                    )
                else:
                    opciones = []

                if opciones:
                    try:
                        meta_d["ganchos"] = [str(x).strip() for x in opciones[:3] if str(x).strip()]
                        jp.write_text(json.dumps(meta_d, indent=2, ensure_ascii=False), encoding="utf-8")
                    except Exception:
                        pass
            except Exception as ex:
                log(f"[ERROR] Falló generación de ganchos: {ex}")
                opciones = []
            finally:
                def ui():
                    try:
                        gal_chips.controls.clear()
                        for op in (opciones or [])[:3]:
                            gal_chips.controls.append(
                                ft.Button(
                                    op,
                                    on_click=lambda ev, t=op: seleccionar_gancho(t),
                                    style=ft.ButtonStyle(
                                        text_style=ft.TextStyle(size=12),
                                        padding=ft.Padding.symmetric(horizontal=10, vertical=6),
                                    ),
                                )
                            )
                    finally:
                        btn_ganchos.disabled = False
                        btn_ganchos.content = "Ganchos"
                        try:
                            page.update()
                        except Exception:
                            pass

                _dispatch_ui(ui)

        threading.Thread(target=worker, daemon=True).start()

    def enviar_clip_a_cola(carpeta: Path) -> None:
        def _worker() -> None:
            try:
                enviar_clip_a_cola_fn(carpeta, page)
            except Exception as ex:
                log(f"[ERROR] Error enviando a cola: {ex}")
                try:
                    page.update()
                except Exception:
                    pass

        threading.Thread(target=_worker, daemon=True).start()

    def _estado_clip_galeria(carpeta: Path, clips_reg: dict, nombres_en_cola: set[str]) -> tuple[str, str]:
        claves = [carpeta.name]
        try:
            if publicador is not None:
                c_pub = publicador._clave_clip(carpeta)
                if c_pub and c_pub not in claves:
                    claves.insert(0, c_pub)
        except Exception:
            pass
        for cl in claves:
            entrada = clips_reg.get(cl) if isinstance(clips_reg, dict) else None
            if isinstance(entrada, dict):
                estados = [
                    (entrada.get(plat) or {}).get("estado")
                    for plat in ("youtube", "tiktok")
                    if isinstance(entrada.get(plat), dict)
                ]
                if any(s == "publicado" for s in estados):
                    return "Publicado", GREEN
                if any(s in ("programado", "en_progreso", "en_cola") for s in estados):
                    return "En cola", GOLD
        if carpeta.name in nombres_en_cola:
            return "En cola", GOLD
        return "Pendiente", MUTED

    def item_clip(
        nombre: str,
        carpeta: Path,
        grupo: str,
        estado_lbl: str = "Pendiente",
        estado_col: str = MUTED,
        tooltip_texto: str | None = None,
        etiqueta_header: str | None = None,
    ) -> ft.Container:
        return ft.Container(
            border_radius=8,
            ink=True,
            padding=ft.Padding.symmetric(horizontal=6, vertical=5),
            on_click=lambda e, c=carpeta, g=grupo, h=etiqueta_header: seleccionar_clip(c, g, h),
            content=ft.Row(
                [
                    ft.Container(
                        width=22,
                        height=22,
                        border_radius=6,
                        bgcolor=ft.Colors.with_opacity(0.14, GOLD),
                        alignment=ft.Alignment.CENTER,
                        content=ft.Icon(ft.Icons.PLAY_ARROW, size=15, color=GOLD),
                    ),
                    ft.Column(
                        [
                            ft.Text(
                                nombre,
                                size=11.5,
                                color=TEXT,
                                max_lines=1,
                                overflow=ft.TextOverflow.ELLIPSIS,
                                tooltip=tooltip_texto or nombre,
                            ),
                            ft.Row(
                                [
                                    ft.Container(
                                        width=6,
                                        height=6,
                                        border_radius=3,
                                        bgcolor=estado_col,
                                    ),
                                    ft.Text(estado_lbl, size=10, color=estado_col),
                                ],
                                spacing=4,
                                tight=True,
                            ),
                        ],
                        spacing=1,
                        tight=True,
                        expand=True,
                    ),
                    ft.IconButton(
                        icon=ft.Icons.UPLOAD,
                        icon_size=15,
                        width=26,
                        height=26,
                        icon_color=GOLD,
                        tooltip="Enviar a Cola",
                        on_click=lambda e, c=carpeta: enviar_clip_a_cola(c),
                    ),
                    ft.IconButton(
                        icon=ft.Icons.DELETE_OUTLINE,
                        icon_size=15,
                        width=26,
                        height=26,
                        icon_color=RED,
                        tooltip="Eliminar clip",
                        on_click=lambda e, c=carpeta, n=nombre: confirmar_eliminar_galeria(c, n, es_carpeta=False),
                    ),
                ],
                spacing=2,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

    def _liberar_reproductor_galeria() -> None:
        try:
            if TIENE_VIDEO and isinstance(player_host.content, Video):
                player_ref = player_host.content
                try:
                    player_ref.playlist = []
                    player_ref.update()
                except Exception:
                    pass
                player_host.content = ft.Column(
                    [
                        ft.Icon(ft.Icons.PLAY_CIRCLE_OUTLINE, size=18, color=MUTED),
                        ft.Text("Elegí un clip de la lista", color=MUTED, size=12.5),
                    ],
                    spacing=8,
                    tight=True,
                    alignment=ft.MainAxisAlignment.CENTER,
                    horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                )
                try:
                    page.update()
                except Exception:
                    pass
                try:
                    page.run_task(_pausar_video_async, player_ref)
                except Exception:
                    pass
        except Exception:
            pass

    def _borrar_ruta_con_reintentos(ruta: Path) -> None:
        ultimo_err = None
        for _ in range(12):
            try:
                if not ruta.exists():
                    return
                if ruta.is_dir():
                    shutil.rmtree(str(ruta))
                else:
                    ruta.unlink()
                return
            except Exception as ex:
                ultimo_err = ex
                time.sleep(0.2)
        if ultimo_err is not None:
            raise ultimo_err

    def confirmar_eliminar_galeria(ruta_obj: Path, etiqueta: str, es_carpeta: bool = False) -> None:
        ruta_obj = Path(ruta_obj)
        base_clips = _clips_dir().resolve()
        try:
            res_obj = ruta_obj.resolve()
        except Exception:
            res_obj = ruta_obj
        if res_obj == base_clips or base_clips not in res_obj.parents:
            mostrar_toast("Ruta inválida para eliminar", tipo="error", page=page)
            return

        tipo_txt = "la carpeta completa" if es_carpeta else "el clip"

        def _confirmar(ev=None):
            cerrar_dialogo(dlg, page)

            # Liberar reproductor si el clip actual coincide o está dentro de la carpeta
            sel_actual = clip_actual.get("carpeta")
            limpiar_sel = False
            if sel_actual is not None:
                try:
                    res_sel = Path(sel_actual).resolve()
                    if res_sel == res_obj or res_obj in res_sel.parents:
                        limpiar_sel = True
                except Exception:
                    limpiar_sel = True
            if limpiar_sel:
                _liberar_reproductor_galeria()

            def _worker():
                try:
                    if limpiar_sel:
                        time.sleep(0.25)
                    _borrar_ruta_con_reintentos(ruta_obj)
                    # Limpiar carpeta padre si quedó vacía (nunca Clips_Listos)
                    try:
                        padre = ruta_obj.parent
                        if padre.resolve() != base_clips and base_clips in padre.resolve().parents:
                            if padre.exists() and not any(padre.iterdir()):
                                padre.rmdir()
                    except Exception:
                        pass

                    def _ui_ok():
                        if limpiar_sel:
                            clip_actual["carpeta"] = None
                            clip_actual["grupo"] = None
                            titulo_clip.value = "Ningún clip seleccionado"
                            metadata_texto.value = "Elegí un clip para ver su título, descripción y hashtags."
                            metadata_texto.color = MUTED
                            gal_titulo_edit.value = ""
                            gancho_edit_input.value = ""
                            cta_edit_input.value = ""
                            _actualizar_preview_overlay_916()
                            _cargar_frame_preview_916(None)
                        log(f"[GALERÍA] Eliminado: {etiqueta}")
                        mostrar_toast(f"Eliminado: {etiqueta}", page=page)
                        cargar_galeria()

                    _dispatch_ui(_ui_ok)
                except Exception as ex:
                    _dispatch_ui(lambda: (
                        log(f"[ERROR] No se pudo eliminar '{etiqueta}': {ex}"),
                        mostrar_toast(f"No se pudo eliminar: {ex}", tipo="error", page=page),
                    ))

            threading.Thread(target=_worker, daemon=True).start()

        dlg = ft.AlertDialog(
            modal=True,
            title=ft.Text("Eliminar carpeta" if es_carpeta else "Eliminar clip"),
            content=ft.Text(
                f"¿Querés eliminar definitivamente {tipo_txt} '{etiqueta}'?\n"
                "Esta acción no se puede deshacer."
            ),
            actions=[
                ft.TextButton("Cancelar", on_click=lambda ev: cerrar_dialogo(dlg, page)),
                ft.Button(content="Eliminar", bgcolor=RED, color=TEXT, on_click=_confirmar),
            ],
        )
        abrir_dialogo(dlg, page)

    _orden_galeria = {"modo": "asc"}  # 'asc' (1°->Último), 'desc' (Último->1°), 'reciente'

    def _clave_orden_natural(texto: str):
        return [int(tok) if tok.isdigit() else tok.lower() for tok in re.split(r"(\d+)", str(texto or ""))]

    def _etiqueta_orden_galeria() -> str:
        m = _orden_galeria.get("modo", "asc")
        if m == "desc":
            return "Último → 1°"
        if m == "reciente":
            return "Recientes"
        return "1° → Último"

    def _cambiar_orden_galeria(e=None) -> None:
        ciclo = ("asc", "desc", "reciente")
        actual = _orden_galeria.get("modo", "asc")
        sig = ciclo[(ciclo.index(actual) + 1) % len(ciclo)] if actual in ciclo else "asc"
        _orden_galeria["modo"] = sig
        try:
            btn_orden_gal.content = _etiqueta_orden_galeria()
        except Exception:
            pass
        cargar_galeria()

    btn_orden_gal = ft.TextButton(
        content=_etiqueta_orden_galeria(),
        icon=ft.Icons.SORT,
        tooltip="Cambiar orden de carpetas (1°→Último / Último→1° / Recientes)",
        on_click=_cambiar_orden_galeria,
        style=ft.ButtonStyle(
            text_style=ft.TextStyle(size=11),
            padding=ft.Padding.symmetric(horizontal=6, vertical=2),
        ),
    )

    def cargar_galeria(e=None) -> None:
        grupos_planos = escanear_clips()
        _etiquetas_galeria.clear()
        todos_ordenados: list[Path] = []
        opciones_dropdown: list[ft.DropdownOption] = []
        clips_por_partida_lbl: dict[str, list[Path]] = {}

        # Armar carpetas directas estilo Explorador de Windows (1 solo nivel, sin agrupar por campeón)
        carpetas_ui: list[dict] = []
        for grupo_raw, lista_c in grupos_planos:
            # Si viene como "<VOD> / Partida_01_Rumble", mostrar el nombre limpio de la carpeta ("Partida_01_Rumble")
            if " / " in grupo_raw:
                vod_pref, nombre_carpeta = grupo_raw.split(" / ", 1)
            else:
                vod_pref, nombre_carpeta = "", grupo_raw

            clips_fmt = []
            max_mtime = 0.0
            for idx_c, (_nom_c, carpeta_c) in enumerate(lista_c, start=1):
                ts_c = _mtime(carpeta_c / "video.mp4") or _mtime(carpeta_c)
                if ts_c > max_mtime:
                    max_mtime = ts_c
                meta_clip = _leer_json_dict(carpeta_c / "metadata.json")
                meta_padre = _leer_json_dict(carpeta_c.parent / "metadata.json")
                champ_c = _extraer_campeon_clip_galeria(carpeta_c, meta_clip, meta_padre)
                num_int, num_tag, tit_limpio = _formatear_clip_legible(carpeta_c, meta_clip, champ_c, idx_fallback=idx_c)
                tit_completo = (
                    str(meta_clip.get("titulo_corto") or meta_clip.get("titulo") or "").strip()
                    or _leer_titulo_metadata_txt(carpeta_c)
                    or carpeta_c.name
                )
                etiqueta_lista = f"{num_tag} · {tit_limpio}"
                etiqueta_header = f"{nombre_carpeta} — {num_tag} {tit_limpio}"
                tooltip_txt = f"{grupo_raw}\n{num_tag} · {tit_completo}\nCarpeta: {carpeta_c.name}"
                clips_fmt.append({
                    "num_orden": num_int,
                    "carpeta": carpeta_c,
                    "etiqueta_lista": etiqueta_lista,
                    "etiqueta_header": etiqueta_header,
                    "tooltip": tooltip_txt,
                    "partida_lbl": nombre_carpeta,
                })

            clips_fmt.sort(key=lambda c: (c["num_orden"], c["carpeta"].name.lower()))
            ruta_carpeta_dir = (_clips_dir() / vod_pref / nombre_carpeta) if vod_pref else (_clips_dir() / nombre_carpeta)
            carpetas_ui.append({
                "nombre": nombre_carpeta,
                "vod_pref": vod_pref,
                "grupo_raw": grupo_raw,
                "ruta_dir": ruta_carpeta_dir,
                "mtime": max_mtime,
                "clips": clips_fmt,
            })

        modo_ord = _orden_galeria.get("modo", "asc")
        if modo_ord == "desc":
            carpetas_ui.sort(key=lambda x: (_clave_orden_natural(x["nombre"]), x["mtime"]), reverse=True)
        elif modo_ord == "reciente":
            carpetas_ui.sort(key=lambda x: x["mtime"], reverse=True)
        else:
            # Default: 1° -> Último (igual que Explorador de Windows: Partida_01, Partida_02, ..., Partida_10)
            carpetas_ui.sort(key=lambda x: (_clave_orden_natural(x["nombre"]), x["mtime"]))

        for carp_info in carpetas_ui:
            p_lbl = carp_info["nombre"]
            lista_p_paths: list[Path] = []
            for c_info in carp_info["clips"]:
                carp_c = c_info["carpeta"]
                todos_ordenados.append(carp_c)
                lista_p_paths.append(carp_c)
                _etiquetas_galeria[str(carp_c.resolve())] = c_info
                opciones_dropdown.append(
                    ft.DropdownOption(
                        key=str(carp_c / "video.mp4"),
                        text=c_info["etiqueta_header"],
                    )
                )
            clips_por_partida_lbl[p_lbl] = lista_p_paths

        clip_actual["todos"] = todos_ordenados
        clip_actual["por_partida"] = clips_por_partida_lbl

        # Registro y cola para indicadores discretos de estado por clip
        clips_reg: dict = {}
        try:
            rp = _registro_path()
            if rp.exists():
                reg_d = json.loads(rp.read_text(encoding="utf-8"))
                if isinstance(reg_d, dict) and isinstance(reg_d.get("clips"), dict):
                    clips_reg = reg_d["clips"]
        except Exception:
            clips_reg = {}
        nombres_en_cola: set[str] = set()
        try:
            cd_cola = _cola_dir()
            if cd_cola.exists():
                if publicador is not None:
                    for p_cola in publicador.descubrir_clips(cd_cola):
                        nombres_en_cola.add(p_cola.stem if p_cola.is_file() else p_cola.name)
                else:
                    for p_cola in cd_cola.rglob("*"):
                        if p_cola.is_dir() and (p_cola / "video.mp4").exists():
                            nombres_en_cola.add(p_cola.name)
                        elif p_cola.is_file() and p_cola.suffix.lower() == ".mp4" and p_cola.name != "video.mp4":
                            nombres_en_cola.add(p_cola.stem)
        except Exception:
            pass

        try:
            clip_listo_dropdown.options = opciones_dropdown
        except Exception:
            pass

        lista_clips.controls.clear()
        if not carpetas_ui:
            lista_clips.controls.append(
                ft.Container(
                    padding=16,
                    content=ft.Text(
                        "Todavía no hay clips en Clips_Listos/.",
                        color=MUTED,
                        size=12,
                        italic=True,
                    ),
                )
            )

        for idx_carp, carp_info in enumerate(carpetas_ui):
            p_lbl = carp_info["nombre"]
            c_list = carp_info["clips"]
            sub_txt = f"{len(c_list)} clip{'s' if len(c_list) != 1 else ''}"
            if carp_info["vod_pref"]:
                sub_txt += f" · {carp_info['vod_pref']}"
            ruta_dir_c = carp_info["ruta_dir"]
            lista_clips.controls.append(
                ft.ExpansionTile(
                    title=ft.Row(
                        [
                            ft.Text(
                                p_lbl,
                                size=12,
                                weight=ft.FontWeight.W_600,
                                color=TEXT,
                                max_lines=1,
                                overflow=ft.TextOverflow.ELLIPSIS,
                                tooltip=carp_info["grupo_raw"],
                                expand=True,
                            ),
                            ft.IconButton(
                                icon=ft.Icons.DELETE_OUTLINE,
                                icon_size=15,
                                width=26,
                                height=26,
                                icon_color=RED,
                                tooltip="Eliminar carpeta completa",
                                on_click=lambda e, d=ruta_dir_c, n=p_lbl: confirmar_eliminar_galeria(d, n, es_carpeta=True),
                            ),
                        ],
                        spacing=2,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    subtitle=ft.Text(
                        sub_txt,
                        size=10,
                        color=MUTED,
                        max_lines=1,
                        overflow=ft.TextOverflow.ELLIPSIS,
                    ),
                    leading=ft.Icon(ft.Icons.FOLDER, size=16, color=GOLD),
                    controls=[
                        item_clip(
                            c_it["etiqueta_lista"],
                            c_it["carpeta"],
                            p_lbl,
                            *_estado_clip_galeria(c_it["carpeta"], clips_reg, nombres_en_cola),
                            tooltip_texto=c_it["tooltip"],
                            etiqueta_header=c_it["etiqueta_header"],
                        )
                        for c_it in c_list
                    ],
                    dense=True,
                    expanded=(idx_carp == 0),
                    maintain_state=True,
                    text_color=TEXT,
                    icon_color=GOLD,
                    collapsed_icon_color=MUTED,
                    collapsed_text_color=TEXT,
                    tile_padding=ft.Padding.symmetric(horizontal=6, vertical=0),
                    controls_padding=ft.Padding.only(left=6, right=2, bottom=4),
                    shape=ft.RoundedRectangleBorder(radius=8),
                    collapsed_shape=ft.RoundedRectangleBorder(radius=8),
                )
            )
        page.update()

    def reproducir_todos(e) -> None:
        todos = clip_actual["todos"]
        if not todos:
            return
        lista = todos
        grupo = clip_actual.get("grupo")
        por_part = clip_actual.get("por_partida") or {}
        if grupo and grupo in por_part and por_part[grupo]:
            lista = por_part[grupo]
        reproducir(lista[0], playlist=[c / "video.mp4" for c in lista])
        titulo_clip.value = f"{grupo} — Reproduciendo {len(lista)} clips" if grupo else f"Reproduciendo {len(lista)} clips seguidos"
        page.update()

    def _video_path_galeria() -> Path | None:
        carpeta = clip_actual.get("carpeta")
        if not carpeta:
            return None
        return Path(carpeta) / "video.mp4"

    def _actualizar_restaurar_gal() -> None:
        vp = _video_path_galeria()
        if vp is None:
            btn_restaurar_gal.visible = False
            return
        backup = vp.with_name(vp.stem + ".orig" + vp.suffix)
        btn_restaurar_gal.visible = bool(backup.exists())

    def recortar_clip_galeria(e=None) -> None:
        vp = _video_path_galeria()
        if vp is None:
            log("[AVISO] Seleccioná un clip primero.")
            page.update()
            return
        # Descargar el reproductor para liberar el archivo en Windows
        try:
            if TIENE_VIDEO and isinstance(player_host.content, Video):
                player_ref = player_host.content
                player_host.content = None
                page.update()
                page.run_task(_pausar_video_async, player_ref)
        except Exception:
            pass
        try:
            inicio = float(gal_range_slider.start_value)
        except (TypeError, ValueError):
            inicio = 0.0
        try:
            fin = float(gal_range_slider.end_value)
        except (TypeError, ValueError):
            fin = 0.0

        def worker():
            try:
                recortar_video_clip(vp, inicio, fin)

                def _ok_gal():
                    try:
                        dur = _obtener_duracion_video_edicion(vp)
                        gal_duracion.value = f"Duración: {dur:.1f} s"
                        gal_range_slider.min = 0
                        gal_range_slider.max = dur if dur > 0 else 1
                        gal_range_slider.start_value = 0
                        gal_range_slider.end_value = dur if dur > 0 else 1
                        gal_range_slider.divisions = max(1, int(dur * 2)) if dur > 0 else 1
                        gal_inicio_lbl.value = "Inicio: 00:00.0"
                        gal_sel_lbl.value = f"Duración seleccionada: {dur:.1f} s"
                        gal_fin_lbl.value = f"Fin: {_fmt_seg(dur)}"
                        gal_range_slider._prev = (0.0, float(dur))
                    except Exception:
                        pass
                    log(f"[OK] Clip recortado: {vp.name}")
                    try:
                        if TIENE_VIDEO:
                            player_host.content = Video(
                                playlist=[VideoMedia(resource=vp.as_uri())],
                                autoplay=True,
                                expand=True,
                                fit=ft.BoxFit.CONTAIN,
                                fill_color=CONSOLA_BG,
                                playlist_mode=PlaylistMode.NONE,
                            )
                            page.update()
                    except Exception:
                        pass
                    try:
                        mostrar_toast("Clip recortado", page=page)
                    except Exception:
                        pass

                _dispatch_ui(_ok_gal)
            except Exception as ex:
                def _err_gal():
                    try:
                        mostrar_toast(f"Error recortando clip: {ex}", tipo="error", page=page)
                    except Exception:
                        pass
                    log(f"[ERROR] Error recortando clip: {ex}")
                _dispatch_ui(_err_gal)

            def _fin_gal():
                _actualizar_restaurar_gal()
                page.update()

            _dispatch_ui(_fin_gal)

        threading.Thread(target=worker, daemon=True).start()

    def restaurar_original_galeria(e=None) -> None:
        vp = _video_path_galeria()
        if vp is None:
            return
        backup = vp.with_name(vp.stem + ".orig" + vp.suffix)
        if not backup.exists():
            log("[AVISO] No hay respaldo original.")
            page.update()
            return
        # Descargar reproductor
        try:
            if TIENE_VIDEO and isinstance(player_host.content, Video):
                player_ref = player_host.content
                player_host.content = None
                page.update()
                page.run_task(_pausar_video_async, player_ref)
        except Exception:
            pass
        try:
            os.replace(backup, vp)
            log(f"[OK] Original restaurado: {vp.name}")
        except Exception as ex:
            log(f"[ERROR] Error restaurando: {ex}")
        # Recargar reproductor y resetear barra
        try:
            dur = _obtener_duracion_video_edicion(vp)
            gal_duracion.value = f"Duración: {dur:.1f} s"
            gal_range_slider.min = 0
            gal_range_slider.max = dur if dur > 0 else 1
            gal_range_slider.start_value = 0
            gal_range_slider.end_value = dur if dur > 0 else 1
            gal_range_slider.divisions = max(1, int(dur * 2)) if dur > 0 else 1
            gal_inicio_lbl.value = "Inicio: 00:00.0"
            gal_sel_lbl.value = f"Duración seleccionada: {dur:.1f} s"
            gal_fin_lbl.value = f"Fin: {_fmt_seg(dur)}"
            gal_range_slider._prev = (0.0, float(dur))
            _recargar_video_player_galeria(vp)
            _cargar_frame_preview_916(vp)
        except Exception:
            pass
        _actualizar_restaurar_gal()
        page.update()

    gal_inicio_lbl = ft.Text("Inicio: 00:00.0", size=11, color=MUTED)
    gal_sel_lbl = ft.Text("Duración seleccionada: 0.0 s", size=11, color=MUTED)
    gal_fin_lbl = ft.Text("Fin: 00:00.0", size=11, color=MUTED)
    gal_range_slider = ft.RangeSlider(min=0, max=1, start_value=0, end_value=1, divisions=1, active_color=GOLD, inactive_color=BORDER)
    gal_range_slider.on_change = lambda e: _on_gal_range_change(e)
    gal_duracion = ft.Text("", size=11, color=MUTED)
    btn_recortar_gal = boton("Recortar Video", icono=ft.Icons.CONTENT_CUT, primario=True, on_click=lambda e: recortar_clip_galeria())
    btn_restaurar_gal = boton("Restaurar Original", icono=ft.Icons.RESTORE, on_click=lambda e: restaurar_original_galeria())
    _actualizar_restaurar_gal()

    panel_lista = ft.Container(
        width=288,
        bgcolor=SURFACE,
        border=ft.Border.all(1, BORDER),
        border_radius=12,
        padding=10,
        content=ft.Column(
            [
                ft.Row(
                    [
                        titulo_seccion("Clips listos", ft.Icons.VIDEO_LIBRARY),
                        ft.Row(
                            [
                                btn_orden_gal,
                                ft.IconButton(
                                    icon=ft.Icons.REFRESH,
                                    icon_size=17,
                                    icon_color=MUTED,
                                    tooltip="Actualizar lista",
                                    on_click=cargar_galeria,
                                ),
                            ],
                            spacing=2,
                            tight=True,
                        ),
                    ],
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                ),
                ft.Divider(height=1, color=BORDER),
                lista_clips,
            ],
            spacing=8,
            expand=True,
        ),
    )

    panel_reproductor = ft.Container(
        expand=True,
        padding=ft.Padding.only(left=14),
        content=ft.Column(
            [
                ft.Row(
                    [
                        ft.Column([titulo_clip], spacing=0, tight=True, expand=True),
                        ft.TextButton(
                            content="Abrir carpeta",
                            icon=ft.Icons.FOLDER_OPEN,
                            on_click=lambda e: abrir_en_explorador(clip_actual["carpeta"] or _clips_dir()),
                        ),
                        ft.TextButton(
                            content="Copiar metadata",
                            icon=ft.Icons.CONTENT_COPY,
                            on_click=copiar_metadata,
                        ),
                        ft.TextButton(
                            content="Eliminar",
                            icon=ft.Icons.DELETE_OUTLINE,
                            style=ft.ButtonStyle(color=RED),
                            on_click=lambda e: (
                                confirmar_eliminar_galeria(
                                    clip_actual["carpeta"],
                                    titulo_clip.value or Path(clip_actual["carpeta"]).name,
                                    es_carpeta=False,
                                )
                                if clip_actual.get("carpeta")
                                else mostrar_toast("Seleccioná un clip primero", tipo="error", page=page)
                            ),
                        ),
                    ],
                    spacing=8,
                ),
                ft.Row(
                    [
                        ft.Column(
                            [
                                player_host,
                                ft.Row(
                                    [
                                        boton("Ver todos seguidos", icono=ft.Icons.QUEUE_PLAY_NEXT, on_click=reproducir_todos),
                                    ],
                                    spacing=8,
                                ),
                            ],
                            spacing=8,
                            width=256,
                        ),
                        ft.Container(
                            expand=True,
                            content=ft.Column(
                                [
                                    tarjeta(
                                        titulo_seccion("Título y recorte del clip", ft.Icons.CONTENT_CUT),
                                        ft.Row(
                                            [
                                                gal_titulo_edit,
                                                gal_sin_guardar,
                                                boton(
                                                    "Guardar",
                                                    icono=ft.Icons.SAVE,
                                                    primario=True,
                                                    on_click=lambda e: (
                                                        _guardar_titulo_galeria(gal_titulo_edit.value),
                                                        page.update(),
                                                    ),
                                                ),
                                            ],
                                            spacing=8,
                                        ),
                                        ft.Column(
                                            [
                                                ft.Row([gal_inicio_lbl, gal_sel_lbl, gal_fin_lbl], spacing=12),
                                                gal_range_slider,
                                                ft.Row([gal_duracion, btn_recortar_gal, btn_restaurar_gal], spacing=8),
                                            ],
                                            spacing=4,
                                        ),
                                        padding=12,
                                    ),
                                    metadata_panel,
                                    tarjeta_editar_gancho,
                                ],
                                spacing=10,
                                scroll=ft.ScrollMode.AUTO,
                                expand=True,
                            ),
                        ),
                    ],
                    expand=True,
                    spacing=14,
                    vertical_alignment=ft.CrossAxisAlignment.START,
                ),
            ],
            spacing=10,
            expand=True,
        ),
    )

    vista_galeria = ft.Row([panel_lista, panel_reproductor], expand=True, spacing=0)

    return {
        "vista": vista_galeria,
        "cargar_galeria": cargar_galeria,
        "player_host": player_host,
        "clip_actual": clip_actual,
        "pausar_video_async": _pausar_video_async,
        "seek_player_async": _seek_player_async,
        "borrar_ruta_con_reintentos": _borrar_ruta_con_reintentos,
        "fmt_seg": _fmt_seg,
    }


__all__ = ["construir_vista_galeria"]
