"""ui/galeria.py — Vista Galería, reproductor flet_video, recorte y editor de Gancho/CTA con preview 9:16."""

import gc
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import flet as ft

try:
    import render_graficos as _rg_mod
except Exception:
    _rg_mod = None

try:
    import compilador as _comp_mod
except Exception:
    _comp_mod = None

from ui.tema import (
    AMBER,
    BORDER,
    CONSOLA_BG,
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
    subtitulo,
    tarjeta,
    titulo_seccion,
)


def calcular_foco_desde_evento(e, ancho: float, alto: float) -> tuple[float, float] | None:
    """Extrae y normaliza ``(fx, fy)`` en ``[0.0, 1.0]`` desde un evento de toque/arrastre de Flet."""
    if e is None or not ancho or not alto or float(ancho) <= 0 or float(alto) <= 0:
        return None
    lx = ly = None
    lp = getattr(e, "local_position", None)
    if lp is not None:
        if isinstance(lp, dict):
            lx = lp.get("x", lp.get("dx"))
            ly = lp.get("y", lp.get("dy"))
        else:
            lx = getattr(lp, "x", getattr(lp, "dx", None))
            ly = getattr(lp, "y", getattr(lp, "dy", None))
    if lx is None or ly is None:
        lx = getattr(e, "local_x", getattr(e, "x", None))
        ly = getattr(e, "local_y", getattr(e, "y", None))
    if lx is None or ly is None:
        return None
    try:
        fx = max(0.0, min(1.0, float(lx) / float(ancho)))
        fy = max(0.0, min(1.0, float(ly) / float(alto)))
    except (TypeError, ValueError):
        return None
    return (round(fx, 4), round(fy, 4))


def construir_vista_galeria(ctx: dict) -> dict:
    """Construye la vista Galería y devuelve sus controles/callbacks compartidos."""
    page = ctx["page"]
    config = ctx["config"]
    log = ctx["log_fn"]
    _dispatch_ui = ctx["dispatch_ui_fn"]
    main_mod = ctx.get("main_mod")
    publicador = ctx.get("publicador")
    titulos_ia = ctx.get("titulos_ia")
    guardar_config_fn = ctx.get("guardar_config")
    seleccionar_archivo_nativo_windows = ctx.get("seleccionar_archivo_nativo_windows")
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
    sugerir_recorte_clip = ctx.get("sugerir_recorte_clip")
    aplicar_sugerencia_recorte_clip = ctx.get("aplicar_sugerencia_recorte_clip")
    enviar_clip_a_cola_fn = ctx["enviar_clip_a_cola_fn"]
    _mtime = ctx["mtime_fn"]
    _leer_json_dict = ctx["leer_json_dict"]
    _leer_titulo_metadata_txt = ctx["leer_titulo_metadata_txt"]
    _extraer_campeon_clip_galeria = ctx["extraer_campeon_clip_galeria"]
    _formatear_clip_legible = ctx["formatear_clip_legible"]
    _es_vista_activa = ctx.get("es_vista_activa_fn")

    _gal_focus_state = {"count": 0}

    def _vincular_foco_texto_gal(ctrl) -> None:
        if ctrl is None or getattr(ctrl, "_gal_focus_bound", False):
            return
        if not isinstance(ctrl, ft.TextField):
            return
        ctrl._gal_focus_bound = True
        prev_focus = getattr(ctrl, "on_focus", None)
        prev_blur = getattr(ctrl, "on_blur", None)

        def _on_f(ev, _pf=prev_focus):
            _gal_focus_state["count"] = int(_gal_focus_state["count"]) + 1
            if callable(_pf):
                _pf(ev)

        def _on_b(ev, _pb=prev_blur):
            _gal_focus_state["count"] = max(0, int(_gal_focus_state["count"]) - 1)
            if callable(_pb):
                _pb(ev)

        ctrl.on_focus = _on_f
        ctrl.on_blur = _on_b

    def _vincular_foco_arbol_gal(raiz) -> None:
        if raiz is None:
            return
        pila = [raiz]
        vistos: set[int] = set()
        while pila:
            nodo = pila.pop()
            if nodo is None or id(nodo) in vistos:
                continue
            vistos.add(id(nodo))
            if isinstance(nodo, ft.TextField):
                _vincular_foco_texto_gal(nodo)
            c = getattr(nodo, "content", None)
            if c is not None:
                pila.append(c)
            ctrls = getattr(nodo, "controls", None)
            if isinstance(ctrls, (list, tuple)):
                pila.extend(ctrls)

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
                    try:
                        ed_foco_bg_host.content = ft.Image(
                            src=str(dest),
                            width=ed_foco_w,
                            height=ed_foco_h,
                            fit=ft.BoxFit.COVER,
                        )
                    except Exception:
                        pass
                else:
                    preview_916_bg_host.content = _placeholder_preview_916()
                    try:
                        ed_foco_bg_host.content = _placeholder_foco_edicion()
                    except Exception:
                        pass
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
                volume=float(_vol_state["val"]),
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

        # Liberar el archivo MP4 del reproductor (libmpv) antes de correr FFmpeg en Windows
        btn_rerender_gancho.disabled = True
        btn_rerender_gancho.content = "Aplicando..."
        _liberar_reproductor_galeria("Aplicando overlay...")

        def _worker() -> None:
            err_msg = ""
            ok = False
            try:
                time.sleep(0.35)
                if main_mod is not None and hasattr(main_mod, "inyectar_overlays_clip"):
                    # Garantizar base limpia video.orig.mp4 sincronizada con la duración actual de video.mp4
                    # antes de quemar Gancho/CTA, para que ni "Aplicar al video" ni "_vN" vuelvan a la duración
                    # sin recortar ni zoomeen/dupliquen textos quemados.
                    orig_p = vp.with_name(vp.stem + ".orig" + vp.suffix)
                    full_p = vp.with_name(vp.stem + ".full.orig" + vp.suffix)
                    try:
                        if orig_p.is_file() and orig_p.stat().st_size > 0:
                            try:
                                d_vp = float(_obtener_duracion_video_edicion(vp))
                                d_or = float(_obtener_duracion_video_edicion(orig_p))
                                if abs(d_or - d_vp) > 0.5:
                                    if not full_p.exists():
                                        try:
                                            shutil.copy2(orig_p, full_p)
                                        except Exception:
                                            pass
                                    shutil.copy2(vp, orig_p)
                            except Exception:
                                if not full_p.exists():
                                    try:
                                        shutil.copy2(orig_p, full_p)
                                    except Exception:
                                        pass
                                try:
                                    shutil.copy2(vp, orig_p)
                                except Exception:
                                    pass
                        else:
                            shutil.copy2(vp, orig_p)
                    except Exception:
                        pass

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
                        meta_d["overlays_quemados"] = True
                        # Sincronizar caption_tiktok y primer comentario para que Publicador use los nuevos gancho/CTA
                        try:
                            import titulos_ia as _ti_sync
                            desc_base_sync = str(
                                meta_d.get("descripcion_corta")
                                or meta_d.get("razon")
                                or meta_d.get("descripcion")
                                or ""
                            ).strip()
                            tags_sync = config.get("hashtags_base") if isinstance(config, dict) else None
                            if not tags_sync:
                                tags_raw = str(meta_d.get("hashtags") or "").replace(",", " ").split()
                                tags_sync = [t for t in tags_raw if t]
                            champ_sync = str(meta_d.get("campeon") or "").strip()
                            nuevo_cap = _ti_sync.construir_caption_tiktok(
                                gancho_o_titulo=gancho_clean or str(meta_d.get("titulo") or ""),
                                descripcion=desc_base_sync,
                                cta=cta_clean,
                                campeon=champ_sync,
                                hashtags=tags_sync,
                            )
                            if nuevo_cap:
                                meta_d["caption_tiktok"] = nuevo_cap
                                meta_d["caption"] = nuevo_cap
                        except Exception:
                            pass
                        if cta_clean:
                            meta_d["comentario_youtube"] = cta_clean
                            meta_d["primer_comentario"] = cta_clean
                            meta_d["comentar_youtube"] = cta_clean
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
                        ft.Row([btn_generar_ideas_edit, btn_rerender_gancho], spacing=8, run_spacing=8, wrap=True),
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

    # ---------------------------------------- Burbujas de subtítulos línea por línea con avatar circular
    sub_dd_posicion = ft.Dropdown(
        label="Posición vertical",
        value="1340",
        options=[
            ft.DropdownOption(key="1340", text="Abajo seguro"),
            ft.DropdownOption(key="1180", text="Centro del juego"),
            ft.DropdownOption(key="960", text="Arriba (bajo gancho)"),
        ],
        width=210,
        dense=True,
        filled=True,
        fill_color=SURFACE_ALT,
        border={
            ft.ControlState.DEFAULT: ft.OutlineInputBorder(border_radius=8, side=ft.BorderSide(1, BORDER)),
            ft.ControlState.FOCUSED: ft.OutlineInputBorder(border_radius=8, side=ft.BorderSide(1.5, GOLD)),
        },
        text_size=12,
        label_style=ft.TextStyle(size=11, color=MUTED),
    )
    import render_graficos as _rg_gal_sub
    _est_sub_gal = _rg_gal_sub.obtener_estilo_texto_activo(config)
    sub_fuente_custom_state = {"path": str(_est_sub_gal.get("fuente_custom_path") or "")}

    _dd_border_sub = {
        ft.ControlState.DEFAULT: ft.OutlineInputBorder(border_radius=8, side=ft.BorderSide(1, BORDER)),
        ft.ControlState.FOCUSED: ft.OutlineInputBorder(border_radius=8, side=ft.BorderSide(1.5, GOLD)),
    }

    sub_dd_fuente = ft.Dropdown(
        label="Fuente",
        value=str(_est_sub_gal.get("fuente") or "montserrat"),
        options=[ft.DropdownOption(key=k, text=lbl) for k, lbl in _rg_gal_sub.listar_fuentes_texto()],
        width=260,
        dense=True,
        filled=True,
        fill_color=SURFACE_ALT,
        border=_dd_border_sub,
        text_size=12,
        label_style=ft.TextStyle(size=11, color=MUTED),
    )
    sub_dd_estilo = ft.Dropdown(
        label="Estilo visual",
        value=str(_est_sub_gal.get("estilo_tarjeta") or "clasico"),
        options=[ft.DropdownOption(key=k, text=lbl) for k, lbl in _rg_gal_sub.listar_estilos_tarjeta()],
        width=335,
        dense=True,
        filled=True,
        fill_color=SURFACE_ALT,
        border=_dd_border_sub,
        text_size=12,
        label_style=ft.TextStyle(size=11, color=MUTED),
    )
    sub_dd_color = ft.Dropdown(
        label="Color acento",
        value=str(_est_sub_gal.get("color_acento") or "#FACC15"),
        options=[ft.DropdownOption(key=hx, text=nom) for hx, nom in _rg_gal_sub.COLORES_ACENTO_TEXTO],
        width=180,
        dense=True,
        filled=True,
        fill_color=SURFACE_ALT,
        border=_dd_border_sub,
        text_size=12,
        label_style=ft.TextStyle(size=11, color=MUTED),
    )

    def _elegir_fuente_custom_sub(_e=None) -> None:
        if not callable(seleccionar_archivo_nativo_windows):
            mostrar_toast("Elegí una fuente .ttf/.otf desde Configuración > Textos y fuentes.", page=page)
            return

        def _worker_f() -> None:
            ruta = seleccionar_archivo_nativo_windows("Fuentes (*.ttf;*.otf)\0*.ttf;*.otf\0")
            if not ruta:
                return

            def _upd_f() -> None:
                sub_fuente_custom_state["path"] = str(ruta)
                sub_btn_fuente_custom.tooltip = str(ruta)
                sub_estado_lbl.value = f"Fuente seleccionada: {Path(ruta).name}"
                sub_estado_lbl.color = GREEN
                try:
                    page.update()
                except Exception:
                    pass

            _dispatch_ui(_upd_f)

        threading.Thread(target=_worker_f, daemon=True).start()

    sub_btn_fuente_custom = ft.TextButton(
        content="Elegir .ttf/.otf",
        icon=ft.Icons.UPLOAD_FILE,
        visible=(str(sub_dd_fuente.value or "") == "custom"),
        tooltip=sub_fuente_custom_state["path"] or "Seleccionar archivo de fuente propio",
        on_click=_elegir_fuente_custom_sub,
    )

    def _on_sub_fuente_change(_e=None) -> None:
        sub_btn_fuente_custom.visible = (str(sub_dd_fuente.value or "") == "custom")
        try:
            page.update()
        except Exception:
            pass

    sub_dd_fuente.on_select = _on_sub_fuente_change

    def _estilo_sub_actual() -> dict[str, Any]:
        base_est = _rg_gal_sub.obtener_estilo_texto_activo(config)
        return _rg_gal_sub.normalizar_estilo_texto(
            {
                **base_est,
                "fuente": str(sub_dd_fuente.value or base_est.get("fuente") or "montserrat"),
                "fuente_custom_path": str(sub_fuente_custom_state.get("path") or base_est.get("fuente_custom_path") or ""),
                "estilo_tarjeta": str(sub_dd_estilo.value or base_est.get("estilo_tarjeta") or "clasico"),
                "color_acento": str(sub_dd_color.value or base_est.get("color_acento") or "#FACC15"),
                "ritmo_subtitulos": str(sub_dd_ritmo.value or base_est.get("ritmo_subtitulos") or "normal"),
                "barra_progreso": bool(sub_sw_barra.value),
            }
        )

    def _guardar_estilo_sub_default(_e=None) -> None:
        est = _estilo_sub_actual()
        if isinstance(config, dict):
            config["estilo_texto"] = est
        if callable(guardar_config_fn):
            try:
                guardar_config_fn(config)
            except Exception as ex_g:
                mostrar_toast(f"No se pudo guardar: {ex_g}", tipo="error", page=page)
                return
        mostrar_toast("Fuente y estilo guardados como predeterminados ✓", page=page)

    sub_btn_guardar_default = ft.TextButton(
        content="Usar como default",
        icon=ft.Icons.BOOKMARK_ADDED_OUTLINED,
        tooltip="Guardar esta fuente y estilo para futuros clips y ganchos",
        on_click=_guardar_estilo_sub_default,
        visible=callable(guardar_config_fn),
    )

    sub_dd_ritmo = ft.Dropdown(
        label="Ritmo",
        value=str(_est_sub_gal.get("ritmo_subtitulos") or "normal"),
        options=[
            ft.DropdownOption(key="normal", text="Normal (4–6 pal.)"),
            ft.DropdownOption(key="rapido", text="Rápido (2–3 pal.)"),
        ],
        width=185,
        dense=True,
        filled=True,
        fill_color=SURFACE_ALT,
        border=_dd_border_sub,
        text_size=12,
        label_style=ft.TextStyle(size=11, color=MUTED),
    )
    sub_sw_barra = ft.Switch(
        label="Barra progreso",
        value=bool(_est_sub_gal.get("barra_progreso", False)),
        active_color=GOLD,
    )
    sub_txt_todos_camp = ft.TextField(
        label="Campeón para todas las líneas",
        hint_text="Ej: Sylas",
        width=185,
        dense=True,
        filled=True,
        fill_color=SURFACE_ALT,
        border=ft.OutlineInputBorder(border_radius=8, side=ft.BorderSide(1, BORDER)),
        border_color=BORDER,
        focused_border_color=GOLD,
        text_size=12,
        label_style=ft.TextStyle(size=11, color=MUTED),
    )
    sub_lista_bloques_col = ft.Column(spacing=6, scroll=ft.ScrollMode.AUTO)
    sub_estado_lbl = ft.Text("Cargá el .srt para elegir el campeón y editar cada línea por separado.", size=11.5, color=MUTED)
    sub_ring = ft.ProgressRing(width=14, height=14, stroke_width=2, color=GOLD, visible=False)
    sub_state: dict[str, Any] = {
        "bloques": [],       # list[dict]
        "filas_ui": [],      # list[tuple[dict, ft.TextField, ft.TextField]] (bloque, champ_tf, texto_tf)
        "srt_path": None,
        "opciones_champ": [],
    }

    def _aplicar_camp_a_todos(_e=None) -> None:
        val = str(sub_txt_todos_camp.value or "").strip()
        for _b, tf_c, _tf_t in sub_state["filas_ui"]:
            tf_c.value = val
        try:
            page.update()
        except Exception:
            pass

    def _poblar_filas_subtitulos(bloques: list[dict[str, Any]], asignaciones: list[str] | None = None) -> None:
        sub_lista_bloques_col.controls.clear()
        sub_state["filas_ui"] = []
        perfil_sub = str((config or {}).get("perfil_juego") or "lol").strip().lower()
        usa_avatar_entidad = perfil_sub in ("lol", "valorant", "tft")
        lbl_entidad = "Agente" if perfil_sub == "valorant" else "Campeón"
        hint_todos = "Ej: Jett" if perfil_sub == "valorant" else "Ej: Sylas"
        try:
            sub_txt_todos_camp.visible = usa_avatar_entidad
            sub_txt_todos_camp.label = f"{lbl_entidad} para todas las líneas"
            sub_txt_todos_camp.hint_text = hint_todos
        except Exception:
            pass
        if not bloques:
            sub_lista_bloques_col.controls.append(
                ft.Text("No hay bloques cargados. Tocá 'Cargar .srt'.", size=12, color=MUTED, italic=True)
            )
            return

        for idx, b in enumerate(bloques):
            ini, fin = float(b["inicio"]), float(b["fin"])
            camp_ini = (
                (asignaciones[idx] if asignaciones and idx < len(asignaciones) else str(b.get("campeon") or ""))
                if usa_avatar_entidad
                else ""
            )
            tf_camp = ft.TextField(
                label=lbl_entidad,
                hint_text="Sin icono",
                value=camp_ini,
                width=140,
                visible=usa_avatar_entidad,
                dense=True,
                filled=True,
                fill_color=SURFACE,
                border=ft.OutlineInputBorder(border_radius=8, side=ft.BorderSide(1, BORDER)),
                border_color=BORDER,
                focused_border_color=GOLD,
                text_size=12,
                label_style=ft.TextStyle(size=10, color=MUTED),
            )
            tf_txt = ft.TextField(
                value=str(b.get("texto") or ""),
                expand=True,
                dense=True,
                filled=True,
                fill_color=CONSOLA_BG,
                border=ft.OutlineInputBorder(border_radius=8, side=ft.BorderSide(1, BORDER)),
                border_color=BORDER,
                focused_border_color=GOLD,
                text_size=12,
            )
            _vincular_foco_texto_gal(tf_camp)
            _vincular_foco_texto_gal(tf_txt)
            sub_state["filas_ui"].append((b, tf_camp, tf_txt))

            def _eliminar_linea(_e=None, target_idx: int = idx) -> None:
                nuevos_b: list[dict[str, Any]] = []
                nuevos_c: list[str] = []
                for j, (bj, tfc, tft) in enumerate(sub_state["filas_ui"]):
                    if j == target_idx:
                        continue
                    nbj = dict(bj)
                    nbj["texto"] = str(tft.value or "")
                    nuevos_b.append(nbj)
                    nuevos_c.append(str(tfc.value or "").strip())
                sub_state["bloques"] = nuevos_b
                _poblar_filas_subtitulos(nuevos_b, asignaciones=nuevos_c)
                sub_estado_lbl.value = f"Línea eliminada ({len(nuevos_b)} restantes). Tocá 'Aplicar burbujas al video' para guardar."
                sub_estado_lbl.color = AMBER
                try:
                    page.update()
                except Exception:
                    pass

            btn_del_linea = ft.IconButton(
                icon=ft.Icons.DELETE_OUTLINE,
                icon_size=18,
                icon_color=RED,
                tooltip="Eliminar esta frase",
                on_click=_eliminar_linea,
            )
            sub_lista_bloques_col.controls.append(
                ft.Container(
                    bgcolor=SURFACE_ALT,
                    border=ft.Border.all(1, BORDER),
                    border_radius=8,
                    padding=ft.Padding.symmetric(horizontal=8, vertical=6),
                    content=ft.Row(
                        [
                            badge_estado(f"{_fmt_seg(ini)}-{_fmt_seg(fin)}", GOLD),
                            tf_camp,
                            tf_txt,
                            btn_del_linea,
                        ],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                )
            )

    def _cargar_srt_clip_editor(_e=None, *, silencioso: bool = False) -> None:
        carp = clip_actual.get("carpeta")
        if not carp:
            if not silencioso:
                mostrar_toast("Seleccioná primero un clip en la galería.", tipo="error", page=page)
            return
        carp_p = Path(carp)
        srt_cand = None
        for nom in ("subtitulos.srt", "subtitles.srt"):
            p = carp_p / nom
            if p.is_file():
                srt_cand = p
                break
        if srt_cand is None:
            sub_state["bloques"] = []
            sub_state["srt_path"] = None
            _poblar_filas_subtitulos([])
            sub_estado_lbl.value = (
                "Este clip no tiene subtítulos (.srt) todavía."
                if silencioso
                else "Este clip no tiene subtitulos.srt en su carpeta."
            )
            sub_estado_lbl.color = MUTED if silencioso else AMBER
            if not silencioso:
                try:
                    page.update()
                except Exception:
                    pass
            return
        import re as _re_sub
        raw = srt_cand.read_text(encoding="utf-8", errors="replace")
        pat = _re_sub.compile(r"(\d+):(\d+):(\d+)[,.](\d+)\s*-->\s*(\d+):(\d+):(\d+)[,.](\d+)")
        bloques: list[dict[str, Any]] = []
        for blk in _re_sub.split(r"\r?\n\s*\r?\n", raw.strip()):
            ls = [x.strip() for x in blk.splitlines() if x.strip()]
            if len(ls) < 2:
                continue
            m = pat.search(ls[1] if len(ls) >= 3 and pat.search(ls[1]) else ls[0])
            if not m:
                continue
            g = [int(x) for x in m.groups()]
            ini = g[0] * 3600 + g[1] * 60 + g[2] + g[3] / 1000.0
            fin = g[4] * 3600 + g[5] * 60 + g[6] + g[7] / 1000.0
            txt = " ".join(ls[2:] if pat.search(ls[1]) else ls[1:]).strip()
            if txt and fin > ini:
                bloques.append({"inicio": ini, "fin": fin, "texto": txt})
        sub_state["bloques"] = bloques
        sub_state["srt_path"] = srt_cand
        meta_c = _leer_json_dict(carp_p / "metadata.json")
        sc = meta_c.get("subtitulos_config") if isinstance(meta_c.get("subtitulos_config"), dict) else {}
        if sc.get("y_centro_px"):
            sub_dd_posicion.value = str(sc["y_centro_px"])
        est_sync = _rg_gal_sub.obtener_estilo_texto_activo(config)
        sub_dd_fuente.value = str(sc.get("fuente") or est_sync.get("fuente") or "montserrat")
        sub_fuente_custom_state["path"] = str(sc.get("fuente_custom_path") or est_sync.get("fuente_custom_path") or "")
        sub_btn_fuente_custom.visible = (sub_dd_fuente.value == "custom")
        sub_dd_estilo.value = str(sc.get("estilo_tarjeta") or est_sync.get("estilo_tarjeta") or "clasico")
        sub_dd_color.value = str(sc.get("color_acento") or est_sync.get("color_acento") or "#FACC15")
        asignaciones = sc.get("campeones_por_linea") if isinstance(sc.get("campeones_por_linea"), list) else None
        _poblar_filas_subtitulos(bloques, asignaciones=asignaciones)
        sub_estado_lbl.value = f"Cargadas {len(bloques)} líneas desde {srt_cand.name}."
        sub_estado_lbl.color = GREEN
        if not silencioso:
            try:
                page.update()
            except Exception:
                pass

    def _aplicar_subtitulos_iconos_click(_e=None) -> None:
        carp = clip_actual.get("carpeta")
        if not carp:
            mostrar_toast("Seleccioná primero un clip.", tipo="error", page=page)
            return
        carp_p = Path(carp)
        vp = carp_p / "video.mp4"
        if not vp.is_file():
            mp4s = sorted(carp_p.glob("*.mp4"))
            if not mp4s:
                mostrar_toast("No se encontró video.mp4 en la carpeta del clip.", tipo="error", page=page)
                return
            vp = mp4s[0]
        if not sub_state["filas_ui"] or sub_state["srt_path"] is None:
            _cargar_srt_clip_editor()
        if not sub_state["filas_ui"] or sub_state["srt_path"] is None:
            mostrar_toast("No hay subtitulos.srt para aplicar.", tipo="error", page=page)
            return

        bloques_edit: list[dict[str, Any]] = []
        campeones_linea: list[str] = []
        for b, tf_c, tf_t in sub_state["filas_ui"]:
            nuevo_txt = str(tf_t.value or "").strip()
            camp_val = str(tf_c.value or "").strip()
            if nuevo_txt:
                bloques_edit.append({"inicio": b["inicio"], "fin": b["fin"], "texto": nuevo_txt, "campeon": camp_val})
                campeones_linea.append(camp_val)

        y_centro = int(str(sub_dd_posicion.value or "1340"))
        estilo_sub_elegido = _estilo_sub_actual()
        cfg_sub = {
            "modo": "burbujas",
            "y_centro_px": y_centro,
            "campeones_por_linea": campeones_linea,
            "fuente": estilo_sub_elegido["fuente"],
            "fuente_custom_path": estilo_sub_elegido["fuente_custom_path"],
            "estilo_tarjeta": estilo_sub_elegido["estilo_tarjeta"],
            "color_acento": estilo_sub_elegido["color_acento"],
        }
        sub_ring.visible = True
        sub_estado_lbl.value = "Generando burbujas PNG y aplicando al video..."
        sub_estado_lbl.color = GOLD
        _liberar_reproductor_galeria("Aplicando subtítulos...")

        def _worker_sub() -> None:
            import gc
            import shutil
            import tempfile
            err = ""
            out_mp4 = carp_p / f"{vp.stem}_sub.tmp.mp4"
            tmp_dir = Path(tempfile.mkdtemp(prefix="clipslol_burbujas_"))
            try:
                import subtitulos_ass as sa
                import render_graficos as rg

                time.sleep(0.3)

                srt_dest = Path(sub_state["srt_path"])
                sa.guardar_bloques_srt(bloques_edit, srt_dest)
                glos = sa.cargar_glosario_lol(_base_dir_edicion() / "glosario_lol.json")
                cache_ic = _base_dir_edicion() / "cache_riot" / "champ_icons"
                ffmpeg_bin = _ubicar_binario_edicion("ffmpeg") if callable(_ubicar_binario_edicion) else "ffmpeg"
                ffprobe_bin = _ubicar_binario_edicion("ffprobe") if callable(_ubicar_binario_edicion) else "ffprobe"
                try:
                    samples_clip, sr_clip, _pista_desc = sa.extraer_audio_clip_16k_mono(vp, ffmpeg_bin=ffmpeg_bin, ffprobe_bin=ffprobe_bin)
                    bloques_voz = sa.ajustar_cues_a_voz_real(
                        bloques_edit,
                        samples_clip,
                        sr_clip,
                        descartar_cues_sin_voz=False,
                    )
                    adelanto_ritmo = 0.0  # ya se aplico un unico adelanto de 0.08 s en ajustar_cues_a_voz_real
                    dur_clip_s = len(samples_clip) / float(sr_clip) if sr_clip > 0 else None
                except Exception:
                    bloques_voz = bloques_edit
                    adelanto_ritmo = 0.08
                    dur_clip_s = None

                es_ritmo_rapido = (str(sub_dd_ritmo.value or "normal").strip().lower() == "rapido")
                bloques_partidos = sa.partir_bloques_para_burbujas(
                    bloques_voz,
                    max_palabras=3 if es_ritmo_rapido else 6,
                    max_chars=22 if es_ritmo_rapido else 38,
                    max_dur_s=2.0 if es_ritmo_rapido else 3.2,
                )
                bloques_ritmo = sa.ajustar_ritmo_bloques(
                    bloques_partidos,
                    adelanto_s=adelanto_ritmo,
                    cola_s=0.18,
                    dur_min_s=0.7,
                    duracion_clip_s=dur_clip_s,
                ) or bloques_partidos

                burbujas: list[dict[str, Any]] = []
                iconos_resueltos: dict[str, Path | None] = {}
                perfil_burbuja = str((config or {}).get("perfil_juego") or "lol").strip().lower()
                for idx_b, b in enumerate(bloques_ritmo):
                    txt_corr = sa.aplicar_glosario_lol(b["texto"], glosario=glos) if perfil_burbuja == "lol" else str(b["texto"] or "")
                    camp_b = str(b.get("campeon") or "").strip()
                    ic_p: Path | None = None
                    if camp_b:
                        k_c = f"{perfil_burbuja}:{camp_b.lower()}"
                        if k_c not in iconos_resueltos:
                            iconos_resueltos[k_c] = sa.obtener_icono_entidad_png(
                                camp_b, perfil_juego=perfil_burbuja, cache_dir=cache_ic, permitir_descarga=True
                            )
                        ic_p = iconos_resueltos[k_c]
                    png_p = tmp_dir / f"b_{idx_b:03d}.png"
                    sa.renderizar_burbuja_subtitulo_png(
                        txt_corr,
                        png_p,
                        icono_path=ic_p,
                        tamano_icono=84,
                        font_size=42,
                        estilo_texto=estilo_sub_elegido,
                    )
                    burbujas.append({"inicio": b["inicio"], "fin": b["fin"], "png_path": png_p})

                # Usar respaldo limpio (.orig.mp4) si ya existe para poder probar distintas fuentes sin encimar subtítulos
                orig_sub_bak = vp.with_name(vp.stem + ".orig" + vp.suffix)
                if not orig_sub_bak.exists():
                    try:
                        shutil.copy2(vp, orig_sub_bak)
                    except Exception:
                        pass
                video_fuente_sub = orig_sub_bak if orig_sub_bak.is_file() else vp

                ffmpeg_bin = _ubicar_binario_edicion("ffmpeg") if callable(_ubicar_binario_edicion) else "ffmpeg"
                rg.aplicar_burbujas_subtitulo_clip(
                    video_fuente_sub,
                    out_mp4,
                    burbujas=burbujas,
                    y_centro_px=y_centro,
                    ffmpeg_bin=ffmpeg_bin,
                    barra_progreso=bool(sub_sw_barra.value),
                    color_barra=estilo_sub_elegido["color_acento"],
                )

                # Reemplazar video.mp4 atómicamente para que Publicador suba el clip con subtítulos
                ultimo_err_rep: Exception | None = None
                for _intento in range(10):
                    try:
                        os.replace(out_mp4, vp)
                        ultimo_err_rep = None
                        break
                    except PermissionError as ex_p:
                        ultimo_err_rep = ex_p
                        gc.collect()
                        time.sleep(0.25)
                if ultimo_err_rep is not None:
                    raise ultimo_err_rep

                jp = carp_p / "metadata.json"
                meta_d = _leer_json_dict(jp)
                meta_d["subtitulos_config"] = cfg_sub
                jp.write_text(json.dumps(meta_d, ensure_ascii=False, indent=2), encoding="utf-8")
            except Exception as ex:
                err = str(ex)
                try:
                    out_mp4.unlink(missing_ok=True)
                except Exception:
                    pass
            finally:
                shutil.rmtree(tmp_dir, ignore_errors=True)

            def _ui_fin() -> None:
                sub_ring.visible = False
                if err:
                    sub_estado_lbl.value = f"Error: {err[:110]}"
                    sub_estado_lbl.color = RED
                    mostrar_toast(f"Error subtítulos: {err[:80]}", tipo="error", page=page)
                    try:
                        _recargar_video_player_galeria(vp)
                    except Exception:
                        pass
                else:
                    sub_estado_lbl.value = f"✅ Listo: {vp.name} actualizado ({len(bloques_edit)} burbujas)"
                    sub_estado_lbl.color = GREEN
                    mostrar_toast("Subtítulos aplicados a video.mp4 ✓", page=page)
                    try:
                        _recargar_video_player_galeria(vp)
                    except Exception:
                        pass
                try:
                    page.update()
                except Exception:
                    pass

            if callable(_dispatch_ui):
                _dispatch_ui(_ui_fin)
            else:
                _ui_fin()

        threading.Thread(target=_worker_sub, daemon=True).start()

    sub_txt_glosario = ft.TextField(
        label="Glosario LoL personalizado (formato: mal=bien, uno por línea)",
        hint_text="Ej:\nyaso=Yasuo\ncasante=K'Sante\nbork=Hoja del Rey",
        multiline=True,
        min_lines=2,
        max_lines=5,
        filled=True,
        fill_color=CONSOLA_BG,
        border=ft.OutlineInputBorder(border_radius=8, side=ft.BorderSide(1, BORDER)),
        border_color=BORDER,
        focused_border_color=GOLD,
        text_size=11.5,
        label_style=ft.TextStyle(size=11, color=MUTED),
    )

    def _cargar_glosario_ui(_e=None) -> None:
        gp = _base_dir_edicion() / "glosario_lol.json"
        try:
            import subtitulos_ass as sa
            mapa = sa.cargar_glosario_lol(gp)
            sub_txt_glosario.value = "\n".join(f"{k}={v}" for k, v in mapa.items())
            if gp.is_file():
                sub_estado_lbl.value = f"Glosario cargado ({len(mapa)} reglas incl. glosario_lol.json)."
                sub_estado_lbl.color = GREEN
            else:
                sub_estado_lbl.value = f"Glosario base cargado ({len(mapa)} reglas). Guardá para crear glosario_lol.json."
                sub_estado_lbl.color = MUTED
        except Exception as ex:
            sub_estado_lbl.value = f"Error cargando glosario: {ex}"
            sub_estado_lbl.color = RED
        try:
            page.update()
        except Exception:
            pass

    def _guardar_glosario_ui(_e=None) -> None:
        gp = _base_dir_edicion() / "glosario_lol.json"
        mapa: dict[str, str] = {}
        for ln in str(sub_txt_glosario.value or "").splitlines():
            ls = ln.strip()
            if not ls or "=" not in ls:
                continue
            k, v = ls.split("=", 1)
            k_clean, v_clean = k.strip().lower(), v.strip()
            if k_clean and v_clean:
                mapa[k_clean] = v_clean
        try:
            gp.parent.mkdir(parents=True, exist_ok=True)
            tmp_g = gp.with_suffix(".tmp")
            tmp_g.write_text(json.dumps(mapa, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp_g, gp)
            sub_estado_lbl.value = f"✅ Glosario guardado: {len(mapa)} regla(s) en {gp.name}"
            sub_estado_lbl.color = GREEN
            mostrar_toast(f"Glosario LoL guardado ({len(mapa)} reglas)", page=page)
        except Exception as ex:
            sub_estado_lbl.value = f"Error guardando glosario: {ex}"
            sub_estado_lbl.color = RED
        try:
            page.update()
        except Exception:
            pass

    _poblar_filas_subtitulos([])

    tarjeta_subtitulos_iconos = tarjeta(
        titulo_seccion("Subtítulos tipo burbuja con avatar de campeón", ft.Icons.CLOSED_CAPTION),
        subtitulo("Elegí fuente, estilo, qué campeón dice cada línea y aplicá directo para verlo en el clip."),
        ft.Row(
            [
                sub_dd_fuente,
                sub_btn_fuente_custom,
                sub_dd_estilo,
                sub_dd_color,
                sub_btn_guardar_default,
            ],
            spacing=8,
            wrap=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        ft.Row(
            [
                sub_dd_posicion,
                sub_dd_ritmo,
                sub_sw_barra,
                sub_txt_todos_camp,
                boton("Aplicar a todos", icono=ft.Icons.DONE_ALL, on_click=_aplicar_camp_a_todos),
            ],
            spacing=8,
            wrap=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        ft.Container(
            height=220,
            bgcolor=CONSOLA_BG,
            border=ft.Border.all(1, BORDER),
            border_radius=10,
            padding=8,
            content=sub_lista_bloques_col,
        ),
        ft.Row(
            [
                boton("Cargar .srt", icono=ft.Icons.DOWNLOAD, on_click=_cargar_srt_clip_editor),
                boton("Aplicar burbujas al video", icono=ft.Icons.AUTO_FIX_HIGH, primario=True, on_click=_aplicar_subtitulos_iconos_click),
                sub_ring,
                ft.Container(content=sub_estado_lbl, expand=True),
            ],
            spacing=8,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        ft.Divider(height=1, color=BORDER),
        sub_txt_glosario,
        ft.Row(
            [
                boton("Cargar glosario", icono=ft.Icons.MENU_BOOK, on_click=_cargar_glosario_ui),
                boton("Guardar glosario_lol.json", icono=ft.Icons.SAVE, on_click=_guardar_glosario_ui),
            ],
            spacing=8,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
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

    def _liberar_reproductor_galeria(mensaje: str | None = None) -> None:
        """Libera el handle de libmpv/MediaKit sobre video.mp4 antes de reemplazarlo en Windows."""
        placeholder = (
            ft.Text(mensaje, size=12, color=MUTED)
            if mensaje
            else ft.Column(
                [
                    ft.Icon(ft.Icons.PLAY_CIRCLE_OUTLINE, size=18, color=MUTED),
                    ft.Text("Elegí un clip de la lista", color=MUTED, size=12.5),
                ],
                spacing=8,
                tight=True,
                alignment=ft.MainAxisAlignment.CENTER,
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            )
        )
        try:
            if TIENE_VIDEO and Video is not None and isinstance(player_host.content, Video):
                player_ref = player_host.content
                try:
                    player_ref.playlist = []
                    player_ref.update()
                except Exception:
                    pass
                player_host.content = placeholder
                try:
                    page.update()
                except Exception:
                    pass
                try:
                    page.run_task(_pausar_video_async, player_ref)
                except Exception:
                    pass
            elif mensaje:
                player_host.content = placeholder
                try:
                    page.update()
                except Exception:
                    pass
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
            volume=float(_vol_state["val"]),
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
        try:
            _actualizar_estado_habilidades_gal(carpeta)
        except Exception:
            pass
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
        try:
            _sincronizar_edicion_rapida(carpeta, meta_clip_d)
        except Exception:
            pass
        try:
            _cargar_srt_clip_editor(silencioso=True)
        except Exception:
            pass
        page.update()

        def _cargar_duracion_worker() -> None:
            dur_val: float | None = None
            try:
                vp = carpeta / "video.mp4"
                dur_val = float(_obtener_duracion_video_edicion(vp) or 0.0)
            except Exception:
                dur_val = None

            def _ui_dur(d_res=dur_val, carp_esp=carpeta) -> None:
                if clip_actual.get("carpeta") != carp_esp:
                    return
                if d_res is None:
                    gal_duracion.value = ""
                else:
                    gal_duracion.value = f"Duración: {d_res:.1f} s"
                    gal_range_slider.min = 0
                    gal_range_slider.max = d_res if d_res > 0 else 1
                    gal_range_slider.start_value = 0
                    gal_range_slider.end_value = d_res if d_res > 0 else 1
                    gal_range_slider.divisions = max(1, int(d_res * 2)) if d_res > 0 else 1
                    gal_inicio_lbl.value = "Inicio: 00:00.0"
                    gal_sel_lbl.value = f"Duración seleccionada: {d_res:.1f} s"
                    gal_fin_lbl.value = f"Fin: {_fmt_seg(d_res)}"
                    gal_range_slider._prev = (0.0, float(d_res))
                    if not (ed_puntos_field.value or "").strip() and d_res > 0:
                        ed_puntos_field.value = str(max(3.0, round(d_res - 8.0, 1)))
                try:
                    page.update()
                except Exception:
                    pass

            _dispatch_ui(_ui_dur)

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
                    lineas_meta = meta_path.read_text(encoding="utf-8").splitlines()
                    en_tags = False
                    acum_tags: list[str] = []
                    for linea in lineas_meta:
                        ls = linea.strip()
                        up = ls.upper()
                        if up.startswith("HASHTAGS:"):
                            en_tags = True
                            resto = ls.split(":", 1)[1].strip()
                            if resto:
                                acum_tags.append(resto)
                            continue
                        if en_tags:
                            if ls.endswith(":") and up == ls and len(ls) <= 32:
                                break
                            if ls:
                                acum_tags.append(ls)
                    hashtags = " ".join(acum_tags).strip()
                except Exception:
                    hashtags = ""
            if not hashtags:
                tags_json = data.get("hashtags")
                if isinstance(tags_json, list):
                    hashtags = " ".join(str(x).strip() for x in tags_json if str(x).strip())
                elif isinstance(tags_json, str):
                    hashtags = tags_json.strip()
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
        meta_it = _leer_json_dict(carpeta / "metadata.json")
        badge_ver: list[ft.Control] = []
        if meta_it.get("version_editada"):
            if _rg_mod is not None:
                _, ver_n = _rg_mod.nombre_base_familia_clip(carpeta.name)
            else:
                ver_n = 2
            badge_ver.append(
                ft.Container(
                    bgcolor=ft.Colors.with_opacity(0.14, CYAN),
                    border=ft.Border.all(1, ft.Colors.with_opacity(0.35, CYAN)),
                    border_radius=6,
                    padding=ft.Padding.symmetric(horizontal=5, vertical=1),
                    content=ft.Text(f"v{max(2, ver_n)}", size=9.5, weight=ft.FontWeight.W_600, color=CYAN),
                )
            )
        _thumb_path = None
        for _cand_th in ("portada.png", "miniatura.png", "thumb.jpg"):
            _p_th = carpeta / _cand_th
            if _p_th.is_file() and _p_th.stat().st_size > 200:
                _thumb_path = _p_th
                break
        if _thumb_path is not None:
            _thumb_ctrl: ft.Control = ft.Container(
                width=30,
                height=40,
                border_radius=6,
                clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
                border=ft.Border.all(1, BORDER),
                bgcolor=CONSOLA_BG,
                content=ft.Image(src=str(_thumb_path), width=30, height=40, fit=ft.BoxFit.COVER),
            )
        else:
            _thumb_ctrl = ft.Container(
                width=30,
                height=40,
                border_radius=6,
                clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
                border=ft.Border.all(1, BORDER),
                bgcolor=ft.Colors.with_opacity(0.14, GOLD),
                alignment=ft.Alignment.CENTER,
                content=ft.Icon(ft.Icons.PLAY_ARROW, size=16, color=GOLD),
            )
            _vid_th = carpeta / "video.mp4"
            _dst_th = carpeta / "thumb.jpg"
            if _vid_th.is_file() and not _dst_th.exists():
                def _gen_thumb_bg(vp_t=_vid_th, dp_t=_dst_th, box_t=_thumb_ctrl) -> None:
                    try:
                        ff_t = _ubicar_binario_edicion("ffmpeg") if callable(_ubicar_binario_edicion) else "ffmpeg"
                        flags_t = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if os.name == "nt" else 0
                        subprocess.run(
                            [str(ff_t), "-y", "-ss", "1.5", "-i", str(vp_t), "-vframes", "1",
                             "-vf", "scale=90:-1", "-q:v", "6", "-loglevel", "error", str(dp_t)],
                            capture_output=True,
                            timeout=10,
                            creationflags=flags_t,
                        )
                        if dp_t.is_file() and dp_t.stat().st_size > 200:
                            def _swap_ui() -> None:
                                try:
                                    box_t.bgcolor = CONSOLA_BG
                                    box_t.content = ft.Image(src=str(dp_t), width=30, height=40, fit=ft.BoxFit.COVER)
                                    box_t.update()
                                except Exception:
                                    pass
                            _dispatch_ui(_swap_ui)
                    except Exception:
                        pass
                threading.Thread(target=_gen_thumb_bg, daemon=True).start()
        return ft.Container(
            border_radius=8,
            ink=True,
            padding=ft.Padding.symmetric(horizontal=6, vertical=5),
            on_click=lambda e, c=carpeta, g=grupo, h=etiqueta_header: seleccionar_clip(c, g, h),
            content=ft.Row(
                [
                    _thumb_ctrl,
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
                                    *badge_ver,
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
                        style=ft.ButtonStyle(color={ft.ControlState.HOVERED: RED, ft.ControlState.DEFAULT: MUTED}),
                        tooltip="Eliminar clip",
                        on_click=lambda e, c=carpeta, n=nombre: confirmar_eliminar_galeria(c, n, es_carpeta=False),
                    ),
                ],
                spacing=2,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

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
        clip_actual["rutas_partidas"] = {
            c["grupo_raw"]: c["ruta_dir"]
            for c in carpetas_ui
            if c["nombre"].lower() != "montajes"
        }
        try:
            _refrescar_partidas_compilador()
        except Exception:
            pass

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
                                style=ft.ButtonStyle(color={ft.ControlState.HOVERED: RED, ft.ControlState.DEFAULT: MUTED}),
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
        backup_full = vp.with_name(vp.stem + ".full.orig" + vp.suffix)
        backup_orig = vp.with_name(vp.stem + ".orig" + vp.suffix)
        btn_restaurar_gal.visible = bool(backup_full.exists() or backup_orig.exists())

    _sugerencia_gal: dict = {"sug": None, "vp": None}

    def sugerir_corte_galeria(e=None) -> None:
        """Bloque 3: pre-carga en el slider el recorte sugerido (arranque/cola muerta); no toca archivos."""
        vp = _video_path_galeria()
        if vp is None or sugerir_recorte_clip is None:
            log("[AVISO] Seleccioná un clip primero.")
            page.update()
            return

        def worker_sug():
            try:
                sug = sugerir_recorte_clip(vp)
            except Exception as ex:
                _dispatch_ui(lambda: (log(f"[ERROR] No se pudo evaluar el ritmo del clip: {ex}"), page.update()))
                return

            def _ui_sug():
                if not sug.get("hay_sugerencia"):
                    _sugerencia_gal["sug"] = None
                    log("[OK] Ritmo correcto: sin arranque ni cola muerta que recortar.")
                    page.update()
                    return
                dur = float(gal_range_slider.max or 0.0)
                ini = min(max(0.0, round(float(sug["inicio_s"]) * 2) / 2), dur)
                fin = min(max(ini, round(float(sug["fin_s"]) * 2) / 2), dur)
                if fin - ini < 3.0:
                    log("[AVISO] La sugerencia dejaría un clip demasiado corto; se ignora.")
                    page.update()
                    return
                _sugerencia_gal.update({"sug": {**sug, "inicio_s": ini, "fin_s": fin}, "vp": vp})
                gal_range_slider.start_value = ini
                gal_range_slider.end_value = fin
                _on_gal_range_change()
                motivos = " | ".join(m for m in (
                    sug.get("motivo_inicio") if sug.get("ajustar_inicio") else "",
                    sug.get("motivo_fin") if sug.get("ajustar_fin") else "",
                ) if m)
                log(f"[OK] Corte sugerido {_fmt_seg(ini)} → {_fmt_seg(fin)}: {motivos}. Usá «Recortar Video» para aplicarlo.")
                page.update()

            _dispatch_ui(_ui_sug)

        threading.Thread(target=worker_sug, daemon=True).start()

    def recortar_clip_galeria(e=None) -> None:
        vp = _video_path_galeria()
        if vp is None:
            log("[AVISO] Seleccioná un clip primero.")
            page.update()
            return
        # Descargar el reproductor para liberar el archivo en Windows
        _liberar_reproductor_galeria("Recortando clip...")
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
                time.sleep(0.3)
                sug_v = _sugerencia_gal.get("sug")
                if (
                    sug_v and aplicar_sugerencia_recorte_clip is not None and _sugerencia_gal.get("vp") == vp
                    and abs(inicio - float(sug_v["inicio_s"])) <= 0.3 and abs(fin - float(sug_v["fin_s"])) <= 0.3
                ):
                    # Sugerencia vigente: recorta y re-sincroniza Gancho/CTA desde video.orig.mp4 (sin duplicar).
                    aplicar_sugerencia_recorte_clip(vp, {**sug_v, "inicio_s": inicio, "fin_s": fin})
                else:
                    recortar_video_clip(vp, inicio, fin)
                _sugerencia_gal["sug"] = None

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
                        _sincronizar_edicion_rapida(vp.parent)
                    except Exception:
                        pass
                    log(f"[OK] Clip recortado: {vp.name}")
                    try:
                        _recargar_video_player_galeria(vp)
                        _cargar_frame_preview_916(vp)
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
                    try:
                        _recargar_video_player_galeria(vp)
                    except Exception:
                        pass
                _dispatch_ui(_err_gal)

            def _fin_gal():
                _actualizar_restaurar_gal()
                try:
                    _actualizar_estado_habilidades_gal(vp.parent)
                except Exception:
                    pass
                page.update()

            _dispatch_ui(_fin_gal)

        threading.Thread(target=worker, daemon=True).start()

    def restaurar_original_galeria(e=None) -> None:
        vp = _video_path_galeria()
        if vp is None:
            return
        backup_full = vp.with_name(vp.stem + ".full.orig" + vp.suffix)
        backup_orig = vp.with_name(vp.stem + ".orig" + vp.suffix)
        if not backup_full.exists() and not backup_orig.exists():
            log("[AVISO] No hay respaldo original.")
            page.update()
            return
        # Descargar reproductor y restaurar en worker con espera + reintentos (Windows libmpv lock)
        _liberar_reproductor_galeria("Restaurando original...")

        def _worker_restaurar_gal() -> None:
            err_msg = ""
            dur = 0.0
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
                pre_hab_bak = vp.with_name(vp.stem + ".pre_hab.mp4")
                if pre_hab_bak.exists():
                    try:
                        pre_hab_bak.unlink(missing_ok=True)
                    except OSError:
                        pass
                try:
                    dur = float(_obtener_duracion_video_edicion(vp) or 0.0)
                    jp_meta = vp.parent / "metadata.json"
                    if jp_meta.is_file():
                        d_m = json.loads(jp_meta.read_text(encoding="utf-8"))
                        if isinstance(d_m, dict):
                            cambio_m = False
                            if "duracion" in d_m:
                                d_m["duracion"] = round(dur, 2)
                                cambio_m = True
                            if d_m.get("habilidades_aplicadas"):
                                d_m["habilidades_aplicadas"] = False
                                cambio_m = True
                            if cambio_m:
                                jp_meta.write_text(json.dumps(d_m, indent=2, ensure_ascii=False), encoding="utf-8")
                except Exception:
                    pass
            except Exception as ex:
                err_msg = str(ex)

            def _ui_fin_restaurar() -> None:
                if err_msg:
                    log(f"[ERROR] Error restaurando: {err_msg}")
                    try:
                        mostrar_toast(f"Error restaurando: {err_msg}", tipo="error", page=page)
                    except Exception:
                        pass
                    try:
                        _recargar_video_player_galeria(vp)
                    except Exception:
                        pass
                else:
                    log(f"[OK] Original restaurado: {vp.name}")
                    try:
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
                    try:
                        mostrar_toast("Original restaurado", page=page)
                    except Exception:
                        pass
                _actualizar_restaurar_gal()
                try:
                    _actualizar_estado_habilidades_gal(vp.parent)
                except Exception:
                    pass
                page.update()

            _dispatch_ui(_ui_fin_restaurar)

        threading.Thread(target=_worker_restaurar_gal, daemon=True).start()

    gal_inicio_lbl = ft.Text("Inicio: 00:00.0", size=11, color=MUTED)
    gal_sel_lbl = ft.Text("Duración seleccionada: 0.0 s", size=11, color=MUTED)
    gal_fin_lbl = ft.Text("Fin: 00:00.0", size=11, color=MUTED)
    gal_range_slider = ft.RangeSlider(min=0, max=1, start_value=0, end_value=1, divisions=1, active_color=GOLD, inactive_color=BORDER)
    gal_range_slider.on_change = lambda e: _on_gal_range_change(e)
    gal_duracion = ft.Text("", size=11, color=MUTED)
    # ---------------------------------------------------------- Edición rápida (v2)
    def _base_dir_edicion() -> Path:
        try:
            return _clips_dir().parent
        except Exception:
            return Path(".")

    ed_foco_w, ed_foco_h = 114, 202
    ed_foco_state = {"fx": 0.5, "fy": 0.5}
    ed_presets_cache = (
        _rg_mod.cargar_presets_edicion(_base_dir_edicion())
        if _rg_mod is not None
        else {}
    )

    ed_preset_dd = ft.Dropdown(
        label="Preset de edición",
        value=next(iter(ed_presets_cache.keys()), "Zoom clásico (limpio)"),
        options=[ft.DropdownOption(key=k, text=k) for k in ed_presets_cache.keys()],
        filled=True,
        fill_color=SURFACE_ALT,
        border={
            ft.ControlState.DEFAULT: ft.OutlineInputBorder(border_radius=8, side=ft.BorderSide(1, BORDER)),
            ft.ControlState.FOCUSED: ft.OutlineInputBorder(border_radius=8, side=ft.BorderSide(1.5, GOLD)),
        },
        text_size=12,
        label_style=ft.TextStyle(size=11.5, color=MUTED),
        dense=True,
        height=40,
        expand=True,
    )
    ed_puntos_field = campo(
        "Puntos de zoom (segundos, separados por coma)",
        hint_text="ej. 8.5, 14.2",
        expand=True,
    )
    ed_intensidad_dd = ft.Dropdown(
        label="Intensidad",
        value="medio",
        options=[
            ft.DropdownOption(key="suave", text="Suave"),
            ft.DropdownOption(key="medio", text="Medio"),
            ft.DropdownOption(key="fuerte", text="Fuerte"),
        ],
        filled=True,
        fill_color=SURFACE_ALT,
        border={
            ft.ControlState.DEFAULT: ft.OutlineInputBorder(border_radius=8, side=ft.BorderSide(1, BORDER)),
            ft.ControlState.FOCUSED: ft.OutlineInputBorder(border_radius=8, side=ft.BorderSide(1.5, GOLD)),
        },
        text_size=12,
        label_style=ft.TextStyle(size=11.5, color=MUTED),
        dense=True,
        height=40,
        width=150,
    )
    ed_pulso_sw = ft.Switch(label="Pulso de impacto", value=False, active_color=GOLD)
    ed_slowmo_sw = ft.Switch(label="Slow-mo (0.5x)", value=False, active_color=GOLD)
    ed_setup_sw = ft.Switch(label="Acelerar setup (1.3x)", value=False, active_color=GOLD)
    ed_estado_lbl = ft.Text("", size=11.5, color=MUTED)
    ed_foco_lbl = ft.Text("Foco: (0.50, 0.50)", size=11, color=MUTED)

    def _reintentar_frame_foco(e=None) -> None:
        carp = clip_actual.get("carpeta")
        if not carp:
            mostrar_toast("Seleccioná un clip primero", tipo="error", page=page)
            return
        vp = carp / "video.mp4"
        if not vp.is_file():
            mostrar_toast("No se encontró video.mp4 del clip", tipo="error", page=page)
            return
        pts = _parsear_puntos_edicion()
        seg_obj = pts[0] if pts else None
        if seg_obj is None:
            try:
                p_ctrl = player_host.content
                pos = getattr(p_ctrl, "position", None)
                if isinstance(pos, (int, float)) and pos >= 0:
                    seg_obj = float(pos)
                elif hasattr(pos, "in_milliseconds"):
                    seg_obj = float(pos.in_milliseconds) / 1000.0
            except Exception:
                seg_obj = None
        if seg_obj is None:
            seg_obj = 2.0

        def _worker_frame_foco() -> None:
            ffmpeg_bin = _ubicar_binario_edicion("ffmpeg")
            tmp_dir_foco = Path(tempfile.gettempdir())
            for viejo_f in tmp_dir_foco.glob(f"clipslol_foco_{os.getpid()}_*.jpg"):
                try:
                    viejo_f.unlink()
                except OSError:
                    pass
            dest = tmp_dir_foco / f"clipslol_foco_{os.getpid()}_{int(time.time() * 1000)}.jpg"
            ok_ext = False
            for t_cand in (max(0.0, float(seg_obj)), 1.0, 0.2):
                try:
                    r_f = subprocess.run(
                        [
                            ffmpeg_bin, "-y",
                            "-ss", f"{t_cand:.3f}",
                            "-i", str(vp),
                            "-frames:v", "1",
                            "-q:v", "4",
                            "-loglevel", "error",
                            str(dest),
                        ],
                        capture_output=True,
                        timeout=15,
                        creationflags=SIN_VENTANA,
                    )
                    if r_f.returncode == 0 and dest.is_file() and dest.stat().st_size > 0:
                        ok_ext = True
                        break
                except Exception:
                    continue

            def _ui_frame():
                if ok_ext and dest.is_file():
                    ed_foco_bg_host.content = ft.Image(
                        src=str(dest),
                        width=ed_foco_w,
                        height=ed_foco_h,
                        fit=ft.BoxFit.COVER,
                    )
                    try:
                        ed_foco_stack.update()
                    except Exception:
                        try:
                            page.update()
                        except Exception:
                            pass
                else:
                    mostrar_toast("No se pudo extraer el frame del clip", tipo="error", page=page)

            _dispatch_ui(_ui_frame)

        threading.Thread(target=_worker_frame_foco, daemon=True).start()

    def _placeholder_foco_edicion() -> ft.Control:
        return ft.Container(
            width=ed_foco_w,
            height=ed_foco_h,
            bgcolor="#070C14",
            alignment=ft.Alignment.CENTER,
            padding=8,
            content=ft.Column(
                [
                    ft.Icon(ft.Icons.IMAGE_SEARCH, size=24, color=MUTED),
                    ft.Text(
                        "Sin frame cargado.\nClic para fijar foco.",
                        size=10.5,
                        color=MUTED,
                        text_align=ft.TextAlign.CENTER,
                    ),
                ],
                spacing=6,
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                alignment=ft.MainAxisAlignment.CENTER,
                tight=True,
            ),
        )

    ed_foco_bg_host = ft.Container(
        width=ed_foco_w,
        height=ed_foco_h,
        content=_placeholder_foco_edicion(),
    )
    ed_foco_marker = ft.Container(
        width=22,
        height=22,
        border_radius=11,
        border=ft.Border.all(2.5, GOLD),
        bgcolor=ft.Colors.with_opacity(0.30, GOLD),
        alignment=ft.Alignment.CENTER,
        content=ft.Container(width=6, height=6, border_radius=3, bgcolor=RED),
        left=ed_foco_w * 0.5 - 11,
        top=ed_foco_h * 0.5 - 11,
    )
    ed_foco_stack = ft.Stack(
        [
            ed_foco_bg_host,
            ed_foco_marker,
        ],
        width=ed_foco_w,
        height=ed_foco_h,
    )

    def _actualizar_marcador_foco(fx: float, fy: float) -> None:
        fx_c = max(0.0, min(1.0, float(fx)))
        fy_c = max(0.0, min(1.0, float(fy)))
        ed_foco_state["fx"] = round(fx_c, 4)
        ed_foco_state["fy"] = round(fy_c, 4)
        ed_foco_marker.left = fx_c * ed_foco_w - 11
        ed_foco_marker.top = fy_c * ed_foco_h - 11
        ed_foco_lbl.value = f"Foco: ({fx_c:.2f}, {fy_c:.2f})"
        try:
            ed_foco_stack.update()
            ed_foco_lbl.update()
            return
        except Exception:
            pass
        try:
            page.update()
        except Exception:
            pass

    def _on_tap_foco(e) -> None:
        coords = calcular_foco_desde_evento(e, ed_foco_w, ed_foco_h)
        if coords is None:
            return
        _actualizar_marcador_foco(coords[0], coords[1])

    ed_foco_selector = ft.Container(
        width=ed_foco_w,
        height=ed_foco_h,
        border_radius=10,
        border=ft.Border.all(1, BORDER),
        bgcolor="#070C14",
        clip_behavior=ft.ClipBehavior.HARD_EDGE,
        content=ft.GestureDetector(
            width=ed_foco_w,
            height=ed_foco_h,
            mouse_cursor=ft.MouseCursor.CLICK,
            on_tap_down=_on_tap_foco,
            on_tap_up=_on_tap_foco,
            on_pan_down=_on_tap_foco,
            on_pan_start=_on_tap_foco,
            on_pan_update=_on_tap_foco,
            content=ed_foco_stack,
        ),
    )

    def _aplicar_preset_edicion(e=None) -> None:
        nombre_p = ed_preset_dd.value
        vals = ed_presets_cache.get(nombre_p)
        if not isinstance(vals, dict):
            return
        ed_intensidad_dd.value = str(vals.get("intensidad", "medio")).lower()
        ed_pulso_sw.value = bool(vals.get("pulso_impacto", False))
        ed_slowmo_sw.value = bool(vals.get("slowmo_impacto", False))
        ed_setup_sw.value = bool(vals.get("acelerar_setup", False))
        try:
            page.update()
        except Exception:
            pass

    ed_preset_dd.on_select = _aplicar_preset_edicion

    def _abrir_guardar_preset_edicion(e=None) -> None:
        if _rg_mod is None:
            return
        nombre_tf = campo("Nombre del preset", hint_text="ej. Mi zoom toplane")

        def _confirmar_guardar(ev=None):
            nom = (nombre_tf.value or "").strip()
            if not nom:
                mostrar_toast("Ingresá un nombre para el preset", tipo="error", page=page)
                return
            try:
                nuevos = _rg_mod.guardar_preset_edicion(
                    nom,
                    {
                        "intensidad": ed_intensidad_dd.value or "medio",
                        "pulso_impacto": bool(ed_pulso_sw.value),
                        "slowmo_impacto": bool(ed_slowmo_sw.value),
                        "acelerar_setup": bool(ed_setup_sw.value),
                    },
                    base_dir=_base_dir_edicion(),
                )
                ed_presets_cache.clear()
                ed_presets_cache.update(nuevos)
                ed_preset_dd.options = [ft.DropdownOption(key=k, text=k) for k in ed_presets_cache.keys()]
                ed_preset_dd.value = nom
                cerrar_dialogo(dlg_pre, page)
                mostrar_toast(f"Preset '{nom}' guardado en presets_edicion.json", page=page)
            except Exception as ex:
                mostrar_toast(f"Error guardando preset: {ex}", tipo="error", page=page)

        dlg_pre = ft.AlertDialog(
            modal=True,
            title=ft.Text("Guardar preset de edición"),
            content=nombre_tf,
            actions=[
                ft.TextButton(content="Cancelar", on_click=lambda ev: cerrar_dialogo(dlg_pre, page)),
                boton("Guardar", icono=ft.Icons.SAVE, primario=True, on_click=_confirmar_guardar),
            ],
        )
        abrir_dialogo(dlg_pre, page)

    def _parsear_puntos_edicion() -> list[float]:
        raw = (ed_puntos_field.value or "").strip()
        pts: list[float] = []
        for tok in raw.split(","):
            tok = tok.strip()
            if not tok:
                continue
            try:
                v = float(tok)
                if v >= 0.0:
                    pts.append(round(v, 2))
            except ValueError:
                pass
        return sorted(set(pts))

    def _auto_puntos_kills(e=None) -> None:
        carp = clip_actual.get("carpeta")
        if not carp:
            return
        meta_c = _leer_json_dict(carp / "metadata.json")
        moms = meta_c.get("momentos_rel")
        if isinstance(moms, list) and moms:
            ed_puntos_field.value = ", ".join(f"{float(t):.1f}" for t in moms if isinstance(t, (int, float)))
        else:
            dur_val = float(getattr(gal_range_slider, "max", 0) or 0)
            ed_puntos_field.value = str(max(3.0, round(dur_val - 8.0, 1))) if dur_val > 0 else "5.0"
        try:
            page.update()
        except Exception:
            pass

    def _usar_segundo_actual(e=None) -> None:
        seg = None
        try:
            p_ctrl = player_host.content
            pos = getattr(p_ctrl, "position", None)
            if isinstance(pos, (int, float)) and pos >= 0:
                seg = float(pos)
            elif hasattr(pos, "in_milliseconds"):
                seg = float(pos.in_milliseconds) / 1000.0
        except Exception:
            seg = None
        if seg is None:
            try:
                seg = float(gal_range_slider.start_value or 0.0)
            except Exception:
                seg = 5.0
        actuales = _parsear_puntos_edicion()
        seg_r = round(max(0.0, seg), 1)
        if seg_r not in actuales:
            actuales.append(seg_r)
            actuales.sort()
        ed_puntos_field.value = ", ".join(f"{x:.1f}" for x in actuales)
        try:
            page.update()
        except Exception:
            pass

    def _sincronizar_edicion_rapida(carpeta: Path, meta_d: dict | None = None) -> None:
        meta_c = meta_d if isinstance(meta_d, dict) else _leer_json_dict(carpeta / "metadata.json")
        moms = meta_c.get("momentos_rel")
        if isinstance(moms, list) and moms:
            ed_puntos_field.value = ", ".join(f"{float(t):.1f}" for t in moms if isinstance(t, (int, float)))
        else:
            ed_puntos_field.value = ""
        receta = meta_c.get("edicion_receta") if isinstance(meta_c.get("edicion_receta"), dict) else None
        if receta:
            foco_r = receta.get("foco")
            if isinstance(foco_r, (list, tuple)) and len(foco_r) >= 2:
                _actualizar_marcador_foco(float(foco_r[0]), float(foco_r[1]))
            ed_intensidad_dd.value = str(receta.get("intensidad", "medio")).lower()
            ed_pulso_sw.value = bool(receta.get("pulso_impacto", False))
            ed_slowmo_sw.value = bool(receta.get("slowmo_impacto", False))
            ed_setup_sw.value = bool(receta.get("acelerar_setup", False))
        variantes = _rg_mod.listar_variantes_familia_clip(carpeta) if _rg_mod is not None else []
        btn_ed_quedarse.visible = len(variantes) > 1
        ed_estado_lbl.value = ""

    def _foco_gameplay_actual() -> tuple[float, float]:
        fx_c, fy_c = float(ed_foco_state["fx"]), float(ed_foco_state["fy"])
        if _rg_mod is not None and hasattr(_rg_mod, "mapear_foco_canvas_a_gameplay"):
            try:
                gp_y = int(_rg_mod.obtener_layout_activo(config).get("gameplay_y", 640) or 640)
            except Exception:
                gp_y = 640
            return _rg_mod.mapear_foco_canvas_a_gameplay(fx_c, fy_c, gameplay_y=gp_y, canvas_h=1920)
        return (fx_c, fy_c)

    def _lanzar_preview_edicion(e=None) -> None:
        carp = clip_actual.get("carpeta")
        if not carp or _rg_mod is None:
            mostrar_toast("Seleccioná un clip primero", tipo="error", page=page)
            return
        pts = _parsear_puntos_edicion()
        foco_gp = _foco_gameplay_actual()
        btn_ed_preview.disabled = True
        btn_ed_generar.disabled = True
        ed_estado_lbl.value = "Generando preview rápido (6–8 s)..."
        page.update()

        def _worker():
            try:
                prev_path = _rg_mod.generar_preview_edicion_clip(
                    carp,
                    puntos_zoom=pts or None,
                    intensidad=ed_intensidad_dd.value or "medio",
                    foco=foco_gp,
                    pulso_impacto=bool(ed_pulso_sw.value),
                    slowmo_impacto=bool(ed_slowmo_sw.value),
                    config=config,
                )

                def _ok():
                    btn_ed_preview.disabled = False
                    btn_ed_generar.disabled = False
                    ed_estado_lbl.value = f"Preview listo: {prev_path.name}"
                    _recargar_video_player_galeria(prev_path)
                    mostrar_toast("Preview rápido listo", page=page)
                    page.update()

                _dispatch_ui(_ok)
            except Exception as ex:
                def _err(msg=str(ex)):
                    btn_ed_preview.disabled = False
                    btn_ed_generar.disabled = False
                    ed_estado_lbl.value = f"Error preview: {msg}"
                    mostrar_toast(f"Error en preview: {msg}", tipo="error", page=page)
                    page.update()

                _dispatch_ui(_err)

        threading.Thread(target=_worker, daemon=True).start()

    def _lanzar_generar_version(e=None) -> None:
        carp = clip_actual.get("carpeta")
        if not carp or _rg_mod is None:
            mostrar_toast("Seleccioná un clip primero", tipo="error", page=page)
            return
        pts = _parsear_puntos_edicion()
        foco_gp = _foco_gameplay_actual()
        btn_ed_preview.disabled = True
        btn_ed_generar.disabled = True
        ed_estado_lbl.value = "Renderizando versión editada _vN..."
        page.update()

        def _worker():
            try:
                nueva_carp = _rg_mod.generar_version_editada_clip(
                    carp,
                    puntos_zoom=pts or None,
                    intensidad=ed_intensidad_dd.value or "medio",
                    foco=foco_gp,
                    pulso_impacto=bool(ed_pulso_sw.value),
                    slowmo_impacto=bool(ed_slowmo_sw.value),
                    acelerar_setup=bool(ed_setup_sw.value),
                    aplicar_overlays=True,
                    config=config,
                )

                def _ok():
                    btn_ed_preview.disabled = False
                    btn_ed_generar.disabled = False
                    ed_estado_lbl.value = f"Versión generada: {nueva_carp.name}"
                    cargar_galeria()
                    seleccionar_clip(nueva_carp)
                    mostrar_toast(f"Versión creada: {nueva_carp.name}", page=page)
                    page.update()

                _dispatch_ui(_ok)
            except Exception as ex:
                def _err(msg=str(ex)):
                    btn_ed_preview.disabled = False
                    btn_ed_generar.disabled = False
                    ed_estado_lbl.value = f"Error generando versión: {msg}"
                    mostrar_toast(f"Error generando versión: {msg}", tipo="error", page=page)
                    page.update()

                _dispatch_ui(_err)

        threading.Thread(target=_worker, daemon=True).start()

    def _confirmar_quedarse_version(e=None) -> None:
        carp = clip_actual.get("carpeta")
        if not carp or _rg_mod is None:
            return
        variantes = _rg_mod.listar_variantes_familia_clip(carp)
        otras = [v for v in variantes if v.resolve() != carp.resolve()]
        if not otras:
            btn_ed_quedarse.visible = False
            page.update()
            return
        lista_txt = "\n".join(f"  • {v.name}" for v in otras)

        def _aceptar(ev=None):
            cerrar_dialogo(dlg_ver, page)
            try:
                movidas = _rg_mod.quedarse_con_version_clip(carp)
                cargar_galeria()
                seleccionar_clip(carp)
                mostrar_toast(
                    f"Se movieron {len(movidas)} variante(s) a _descartados",
                    page=page,
                )
            except Exception as ex:
                mostrar_toast(f"Error moviendo variantes: {ex}", tipo="error", page=page)

        dlg_ver = ft.AlertDialog(
            modal=True,
            title=ft.Text("Quedarme con esta versión"),
            content=ft.Text(
                f"Se conservará '{carp.name}' y se moverán a _descartados/ las siguientes variantes:\n\n{lista_txt}",
                size=12.5,
            ),
            actions=[
                ft.TextButton(content="Cancelar", on_click=lambda ev: cerrar_dialogo(dlg_ver, page)),
                boton("Confirmar", icono=ft.Icons.CHECK_CIRCLE, primario=True, on_click=_aceptar),
            ],
        )
        abrir_dialogo(dlg_ver, page)

    btn_ed_preview = boton(
        "Preview rápido (6–8 s)",
        icono=ft.Icons.PREVIEW,
        on_click=_lanzar_preview_edicion,
    )
    btn_ed_generar = boton(
        "Generar versión _vN",
        icono=ft.Icons.AUTO_FIX_HIGH,
        primario=True,
        on_click=_lanzar_generar_version,
    )
    btn_ed_quedarse = boton(
        "Quedarme con esta versión",
        icono=ft.Icons.CHECK_CIRCLE_OUTLINE,
        on_click=_confirmar_quedarse_version,
        visible=False,
    )

    tarjeta_edicion_rapida = ft.Container(
        bgcolor=SURFACE,
        border=ft.Border.all(1, BORDER),
        border_radius=12,
        padding=ft.Padding.symmetric(horizontal=8, vertical=2),
        content=ft.ExpansionTile(
            title=titulo_seccion("Edición rápida (v2)", ft.Icons.ZOOM_IN),
            subtitle=ft.Text("Zoom de impacto, foco interactivo y efectos no destructivos (_vN)", size=11, color=MUTED),
            expanded=True,
            dense=True,
            icon_color=GOLD,
            collapsed_icon_color=MUTED,
            controls_padding=ft.Padding.only(left=8, right=8, bottom=12, top=6),
            controls=[
                ft.Column(
                    [
                        ft.Row(
                            [
                                ed_preset_dd,
                                boton("Guardar preset", icono=ft.Icons.BOOKMARK_ADD, on_click=_abrir_guardar_preset_edicion),
                            ],
                            spacing=8,
                        ),
                        ft.Row([ed_puntos_field], spacing=6),
                        ft.Row(
                            [
                                ft.TextButton(content="Usar segundo actual", icon=ft.Icons.SCHEDULE, on_click=_usar_segundo_actual),
                                ft.TextButton(content="Auto (kills)", icon=ft.Icons.AUTO_AWESOME, on_click=_auto_puntos_kills),
                            ],
                            spacing=6,
                            wrap=True,
                        ),
                        ft.Row(
                            [
                                ft.Column(
                                    [
                                        ed_foco_selector,
                                        ed_foco_lbl,
                                        ft.Row(
                                            [
                                                ft.TextButton(
                                                    content="Centrar",
                                                    style=ft.ButtonStyle(padding=ft.Padding.symmetric(horizontal=6, vertical=2)),
                                                    on_click=lambda ev: _actualizar_marcador_foco(0.5, 0.5),
                                                ),
                                                ft.TextButton(
                                                    content="Capturar frame",
                                                    style=ft.ButtonStyle(padding=ft.Padding.symmetric(horizontal=6, vertical=2)),
                                                    on_click=_reintentar_frame_foco,
                                                ),
                                            ],
                                            spacing=2,
                                            wrap=True,
                                            tight=True,
                                        ),
                                    ],
                                    spacing=4,
                                    horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                                    tight=True,
                                ),
                                ft.Column(
                                    [
                                        ed_intensidad_dd,
                                        ed_pulso_sw,
                                        ed_slowmo_sw,
                                        ed_setup_sw,
                                    ],
                                    spacing=4,
                                    tight=True,
                                    expand=True,
                                ),
                            ],
                            spacing=10,
                            vertical_alignment=ft.CrossAxisAlignment.START,
                        ),
                        ft.Row([btn_ed_preview, btn_ed_generar, btn_ed_quedarse], spacing=8, run_spacing=8, wrap=True),
                        ed_estado_lbl,
                    ],
                    spacing=10,
                    tight=True,
                ),
            ],
        ),
    )

    # ---------------------------------------------------------- Compilador de montajes
    comp_state = {"segmentos": []}
    comp_partida_dd = ft.Dropdown(
        label="Partida",
        options=[],
        filled=True,
        fill_color=SURFACE_ALT,
        border={
            ft.ControlState.DEFAULT: ft.OutlineInputBorder(border_radius=8, side=ft.BorderSide(1, BORDER)),
            ft.ControlState.FOCUSED: ft.OutlineInputBorder(border_radius=8, side=ft.BorderSide(1.5, GOLD)),
        },
        text_size=12,
        label_style=ft.TextStyle(size=11.5, color=MUTED),
        dense=True,
        height=40,
        expand=True,
    )
    comp_victima_field = campo(
        "Filtrar por víctima (opcional)",
        hint_text="ej. Kalista, Jhin... vacío = toda la partida",
        expand=True,
    )
    comp_gancho_field = campo(
        "Gancho del montaje",
        hint_text="Sugerido automáticamente según la partida o víctima",
        expand=True,
    )
    comp_cta_field = campo(
        "CTA final (opcional)",
        hint_text="ej. ¿Seguís bancando a este champ?",
        expand=True,
    )
    comp_contador_sw = ft.Switch(label="Mostrar contador 1/N", value=True, active_color=GOLD)
    comp_victimas_chips = ft.Row(wrap=True, spacing=6, run_spacing=6)
    comp_lista_col = ft.Column([], spacing=6, tight=True)
    comp_estado_lbl = ft.Text("", size=11.5, color=MUTED)

    def _refrescar_partidas_compilador() -> None:
        rutas_p = clip_actual.get("rutas_partidas") or {}
        comp_partida_dd.options = [ft.DropdownOption(key=k, text=k) for k in rutas_p.keys()]
        if rutas_p and comp_partida_dd.value not in rutas_p:
            comp_partida_dd.value = next(iter(rutas_p.keys()))

    def _renderizar_segmentos_compilador() -> None:
        comp_lista_col.controls.clear()
        segs = comp_state["segmentos"]
        if not segs:
            comp_lista_col.controls.append(
                ft.Text("No hay segmentos cargados. Elegí una partida y tocá 'Cargar segmentos'.", size=11.5, color=MUTED)
            )
            return
        total = len(segs)
        for idx, seg in enumerate(segs):
            ini_tf = ft.TextField(
                value=f"{seg['inicio']:.1f}",
                label="Ini",
                width=72,
                dense=True,
                text_size=11.5,
                content_padding=ft.Padding.symmetric(horizontal=6, vertical=4),
            )
            fin_tf = ft.TextField(
                value=f"{seg['fin']:.1f}",
                label="Fin",
                width=72,
                dense=True,
                text_size=11.5,
                content_padding=ft.Padding.symmetric(horizontal=6, vertical=4),
            )

            _vincular_foco_texto_gal(ini_tf)
            _vincular_foco_texto_gal(fin_tf)

            def _on_recorte_blur(ev, i=idx, tf_i=ini_tf, tf_f=fin_tf):
                if _comp_mod is None:
                    return
                try:
                    v_i = float((tf_i.value or "0").replace(",", "."))
                    v_f = float((tf_f.value or "0").replace(",", "."))
                except ValueError:
                    return
                comp_state["segmentos"] = _comp_mod.actualizar_recorte_segmento(comp_state["segmentos"], i, v_i, v_f)
                _renderizar_segmentos_compilador()
                page.update()

            ini_tf.on_blur = _on_recorte_blur
            fin_tf.on_blur = _on_recorte_blur

            def _mover(ev, i=idx, d=-1):
                if _comp_mod is None:
                    return
                comp_state["segmentos"] = _comp_mod.reordenar_segmento(comp_state["segmentos"], i, d)
                _renderizar_segmentos_compilador()
                page.update()

            def _quitar(ev, i=idx):
                if 0 <= i < len(comp_state["segmentos"]):
                    comp_state["segmentos"].pop(i)
                    _renderizar_segmentos_compilador()
                    page.update()

            v_txt = f" · vs {', '.join(seg.get('victimas') or [])}" if seg.get("victimas") else ""
            comp_lista_col.controls.append(
                ft.Container(
                    bgcolor=SURFACE_ALT,
                    border=ft.Border.all(1, BORDER),
                    border_radius=8,
                    padding=ft.Padding.symmetric(horizontal=8, vertical=6),
                    content=ft.Row(
                        [
                            ft.Text(f"{idx + 1}/{total}", size=11, weight=ft.FontWeight.BOLD, color=GOLD, width=32),
                            ft.Column(
                                [
                                    ft.Text(seg.get("titulo") or seg.get("clip_nombre"), size=11.5, color=TEXT, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                                    ft.Text(f"{seg.get('clip_nombre')}{v_txt}", size=10, color=MUTED, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                                ],
                                spacing=1,
                                tight=True,
                                expand=True,
                            ),
                            ini_tf,
                            fin_tf,
                            ft.IconButton(icon=ft.Icons.ARROW_UPWARD, icon_size=15, width=26, height=26, tooltip="Subir", on_click=lambda ev, i=idx: _mover(ev, i, -1)),
                            ft.IconButton(icon=ft.Icons.ARROW_DOWNWARD, icon_size=15, width=26, height=26, tooltip="Bajar", on_click=lambda ev, i=idx: _mover(ev, i, 1)),
                            ft.IconButton(icon=ft.Icons.CLOSE, icon_size=15, width=26, height=26, icon_color=RED, tooltip="Quitar", on_click=_quitar),
                        ],
                        spacing=4,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                )
            )

    def _cargar_segmentos_compilador(e=None) -> None:
        if _comp_mod is None:
            mostrar_toast("Módulo compilador.py no disponible", tipo="error", page=page)
            return
        rutas_p = clip_actual.get("rutas_partidas") or {}
        clave = comp_partida_dd.value
        pdir = rutas_p.get(clave)
        if not pdir:
            mostrar_toast("Elegí una partida primero", tipo="error", page=page)
            return
        v_filtro = (comp_victima_field.value or "").strip()
        comp_estado_lbl.value = "Analizando segmentos de la partida..."
        page.update()

        def _worker():
            try:
                victimas_disp = _comp_mod.listar_victimas_partida(pdir)
                segs = _comp_mod.recolectar_segmentos_partida(pdir, victima_filtro=v_filtro or None)
                gancho_sug = _comp_mod.sugerir_gancho_montaje(segs, victima_filtro=v_filtro or None)

                def _ok():
                    comp_state["segmentos"] = segs
                    comp_gancho_field.value = gancho_sug
                    comp_victimas_chips.controls.clear()
                    for v_nom in victimas_disp[:8]:
                        comp_victimas_chips.controls.append(
                            ft.TextButton(
                                content=v_nom,
                                on_click=lambda ev, vn=v_nom: (
                                    setattr(comp_victima_field, "value", vn),
                                    _cargar_segmentos_compilador(),
                                ),
                                style=ft.ButtonStyle(text_style=ft.TextStyle(size=11), padding=ft.Padding.symmetric(horizontal=8, vertical=2)),
                            )
                        )
                    _renderizar_segmentos_compilador()
                    comp_estado_lbl.value = f"{len(segs)} segmento(s) listos para compilar."
                    page.update()

                _dispatch_ui(_ok)
            except Exception as ex:
                _dispatch_ui(lambda msg=str(ex): (setattr(comp_estado_lbl, "value", f"Error: {msg}"), page.update()))

        threading.Thread(target=_worker, daemon=True).start()

    def _lanzar_compilar_montaje(e=None) -> None:
        if _comp_mod is None or not comp_state["segmentos"]:
            mostrar_toast("Cargá al menos un segmento primero", tipo="error", page=page)
            return
        segs_snap = [dict(s) for s in comp_state["segmentos"]]
        gancho_v = (comp_gancho_field.value or "").strip()
        cta_v = (comp_cta_field.value or "").strip()
        v_filtro = (comp_victima_field.value or "").strip()
        clave_p = str(comp_partida_dd.value or "Montaje")
        vod_nom = clave_p.split(" / ", 1)[0] if " / " in clave_p else ""
        nom_base = f"Montaje_{v_filtro or clave_p.split(' / ')[-1]}"

        btn_comp_generar.disabled = True
        comp_estado_lbl.value = f"Compilando montaje ({len(segs_snap)} segmentos)..."
        page.update()

        def _worker():
            try:
                out_dir = _comp_mod.compilar_montaje(
                    segs_snap,
                    nombre_montaje=nom_base,
                    gancho_texto=gancho_v or None,
                    cta_texto=cta_v or None,
                    mostrar_contador=bool(comp_contador_sw.value),
                    aplicar_overlays=True,
                    config=config,
                    clips_dir=_clips_dir(),
                    vod_nombre=vod_nom or None,
                    victima_filtro=v_filtro or None,
                )

                def _ok():
                    btn_comp_generar.disabled = False
                    comp_estado_lbl.value = f"Montaje creado: {out_dir.name}"
                    cargar_galeria()
                    seleccionar_clip(out_dir)
                    mostrar_toast(f"Montaje creado: {out_dir.name}", page=page)
                    page.update()

                _dispatch_ui(_ok)
            except Exception as ex:
                def _err(msg=str(ex)):
                    btn_comp_generar.disabled = False
                    comp_estado_lbl.value = f"Error compilando: {msg}"
                    mostrar_toast(f"Error compilando montaje: {msg}", tipo="error", page=page)
                    page.update()

                _dispatch_ui(_err)

        threading.Thread(target=_worker, daemon=True).start()

    btn_comp_generar = boton(
        "Generar montaje",
        icono=ft.Icons.MOVIE_FILTER,
        primario=True,
        on_click=_lanzar_compilar_montaje,
    )

    tarjeta_compilador_montajes = ft.Container(
        bgcolor=SURFACE,
        border=ft.Border.all(1, BORDER),
        border_radius=12,
        padding=ft.Padding.symmetric(horizontal=8, vertical=2),
        content=ft.ExpansionTile(
            title=titulo_seccion("Compilador de montajes", ft.Icons.VIDEO_COLLECTION),
            subtitle=ft.Text("Uní jugadas de una partida o contra una víctima con contador 1/N y gancho único", size=11, color=MUTED),
            expanded=True,
            dense=True,
            icon_color=GOLD,
            collapsed_icon_color=MUTED,
            controls_padding=ft.Padding.only(left=8, right=8, bottom=12, top=6),
            controls=[
                ft.Column(
                    [
                        ft.Row(
                            [
                                comp_partida_dd,
                                boton("Cargar segmentos", icono=ft.Icons.SEARCH, on_click=_cargar_segmentos_compilador),
                            ],
                            spacing=8,
                        ),
                        ft.Row([comp_victima_field], spacing=6),
                        comp_victimas_chips,
                        comp_lista_col,
                        ft.Row([comp_gancho_field], spacing=6),
                        ft.Row([comp_cta_field], spacing=6),
                        ft.Row([comp_contador_sw, btn_comp_generar], spacing=10, wrap=True),
                        comp_estado_lbl,
                    ],
                    spacing=8,
                    tight=True,
                ),
            ],
        ),
    )

    btn_recortar_gal = boton("Recortar Video", icono=ft.Icons.CONTENT_CUT, primario=True, on_click=lambda e: recortar_clip_galeria())
    btn_restaurar_gal = boton("Restaurar", icono=ft.Icons.RESTORE, on_click=lambda e: restaurar_original_galeria())
    btn_sugerir_gal = boton("Sugerir corte", icono=ft.Icons.AUTO_FIX_HIGH, on_click=lambda e: sugerir_corte_galeria())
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

    _vol_ini = 50.0
    try:
        if isinstance(config, dict) and config.get("volumen_player") is not None:
            _vol_ini = max(0.0, min(100.0, float(config["volumen_player"])))
    except Exception:
        _vol_ini = 50.0
    _vol_state: dict[str, Any] = {
        "val": _vol_ini,
        "muted": False,
        "prev": _vol_ini or 50.0,
        "ultimo_pos_ms": 0,
        "dur_ms": 0,
        "dragging_seek": False,
        "last_ui_t": 0.0,
    }

    def _fmt_mmss_ms(ms_val: float) -> str:
        s = max(0, int(float(ms_val) // 1000))
        mm, ss = divmod(s, 60)
        return f"{mm:02d}:{ss:02d}"

    def _parse_dur_ms(val: Any) -> int:
        if val is None:
            return 0
        if isinstance(val, (int, float)):
            return max(0, int(val))
        if hasattr(val, "in_milliseconds"):
            return max(0, int(val.in_milliseconds))
        if hasattr(val, "total_seconds"):
            return max(0, int(val.total_seconds() * 1000))
        try:
            return max(0, int(float(str(val).strip())))
        except Exception:
            return 0

    lbl_tiempo_pos = ft.Text("00:00 / 00:00", size=11, color=GOLD, weight=ft.FontWeight.W_600)
    slider_tiempo = ft.Slider(
        min=0,
        max=1000,
        value=0,
        active_color=GOLD,
        inactive_color=SURFACE_ALT,
        height=24,
        on_change_start=lambda _e: _vol_state.__setitem__("dragging_seek", True),
        on_change=lambda e: (
            lbl_tiempo_pos.__setattr__(
                "value",
                f"{_fmt_mmss_ms(e.control.value or 0)} / {_fmt_mmss_ms(_vol_state['dur_ms'])}",
            ),
            page.update(),
        ),
        on_change_end=lambda e: (
            _vol_state.__setitem__("dragging_seek", False),
            page.run_task(_seek_abs_ms_async, int(float(e.control.value or 0))),
        ),
    )

    async def _seek_abs_ms_async(ms: int) -> None:
        pl = player_host.content
        if pl is None:
            return
        ms_c = max(0, int(ms))
        _vol_state["ultimo_pos_ms"] = ms_c
        try:
            await pl.seek(ft.Duration(milliseconds=ms_c))
        except Exception:
            try:
                await pl.seek(ms_c)
            except Exception:
                pass

    def _on_dur_change_gal(e) -> None:
        dur_ms = _parse_dur_ms(getattr(e, "data", None))
        if dur_ms > 0:
            _vol_state["dur_ms"] = dur_ms
            slider_tiempo.max = float(dur_ms)
            lbl_tiempo_pos.value = f"{_fmt_mmss_ms(_vol_state['ultimo_pos_ms'])} / {_fmt_mmss_ms(dur_ms)}"
            try:
                slider_tiempo.update()
                lbl_tiempo_pos.update()
            except Exception:
                pass

    def _on_pos_change_gal(e) -> None:
        pos_ms = _parse_dur_ms(getattr(e, "data", None))
        _vol_state["ultimo_pos_ms"] = pos_ms
        if _vol_state.get("dragging_seek"):
            return
        ahora = time.monotonic()
        if ahora - float(_vol_state.get("last_ui_t", 0.0)) < 0.25:
            return
        _vol_state["last_ui_t"] = ahora
        dur_ms = int(_vol_state.get("dur_ms") or 0)
        if dur_ms > 0:
            slider_tiempo.value = float(min(pos_ms, dur_ms))
        lbl_tiempo_pos.value = f"{_fmt_mmss_ms(pos_ms)} / {_fmt_mmss_ms(dur_ms)}"
        try:
            slider_tiempo.update()
            lbl_tiempo_pos.update()
        except Exception:
            pass

    def _guardar_volumen_cfg(val: float) -> None:
        if not isinstance(config, dict):
            return
        config["volumen_player"] = round(float(val), 1)
        try:
            guardar_fn = ctx.get("guardar_config")
            if callable(guardar_fn):
                guardar_fn(config)
        except Exception:
            pass

    def _aplicar_vol_player(val: float, persistir: bool = False) -> None:
        v = max(0.0, min(100.0, float(val)))
        _vol_state["val"] = v
        _vol_state["muted"] = (v <= 0.01)
        if v > 0.01:
            _vol_state["prev"] = v
        ico_mute.icon = ft.Icons.VOLUME_OFF if _vol_state["muted"] else (ft.Icons.VOLUME_DOWN if v < 50 else ft.Icons.VOLUME_UP)
        lbl_vol_pct.value = f"{int(round(v))}%"
        pl = player_host.content
        if pl is not None and hasattr(pl, "volume"):
            try:
                pl.volume = v
                pl.update()
            except Exception:
                pass
        if persistir:
            _guardar_volumen_cfg(v)

    async def _toggle_play_async() -> None:
        pl = player_host.content
        if pl is None:
            return
        for fn_name in ("play_or_pause",):
            fn = getattr(pl, fn_name, None)
            if callable(fn):
                try:
                    await fn()
                    return
                except Exception:
                    pass

    async def _seek_rel_async(delta_s: float) -> None:
        pl = player_host.content
        if pl is None or not hasattr(pl, "get_current_position"):
            return
        try:
            cur_ms = int(await pl.get_current_position() or 0)
        except Exception:
            cur_ms = int(_vol_state.get("ultimo_pos_ms", 0))
        nuevo_ms = max(0, cur_ms + int(round(delta_s * 1000)))
        _vol_state["ultimo_pos_ms"] = nuevo_ms
        try:
            await pl.seek(ft.Duration(milliseconds=nuevo_ms))
        except Exception:
            try:
                await pl.seek(nuevo_ms)
            except Exception:
                pass

    ico_mute = ft.IconButton(
        icon=ft.Icons.VOLUME_DOWN if _vol_ini < 50 else ft.Icons.VOLUME_UP,
        icon_size=17,
        icon_color=GOLD,
        width=28,
        height=28,
        padding=0,
        tooltip="Silenciar / reactivar audio",
        on_click=lambda _e: (
            _aplicar_vol_player(0.0 if not _vol_state["muted"] else float(_vol_state["prev"] or 50.0), persistir=True),
            page.update(),
        ),
    )
    lbl_vol_pct = ft.Text(f"{int(round(_vol_ini))}%", size=11, color=MUTED, width=32)
    slider_vol = ft.Slider(
        min=0,
        max=100,
        value=_vol_ini,
        active_color=GOLD,
        inactive_color=SURFACE_ALT,
        expand=True,
        on_change=lambda e: (_aplicar_vol_player(float(e.control.value or 0.0), persistir=False), page.update()),
        on_change_end=lambda e: _guardar_volumen_cfg(float(e.control.value or 0.0)),
    )

    barra_player_custom = ft.Container(
        bgcolor=SURFACE,
        border=ft.Border.all(1, BORDER),
        border_radius=10,
        padding=ft.Padding.symmetric(horizontal=8, vertical=2),
        content=ft.Row(
            [ico_mute, slider_vol, lbl_vol_pct],
            spacing=4,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
    )

    _prev_kb_handler = getattr(page, "on_keyboard_event", None)

    def _on_key_galeria(e) -> None:
        if callable(_prev_kb_handler):
            try:
                _prev_kb_handler(e)
            except Exception:
                pass
        # Solo actuar si Galería está activa, hay reproductor montado y el usuario no está escribiendo ni en un modal
        if callable(_es_vista_activa):
            try:
                if not _es_vista_activa():
                    return
            except Exception:
                pass
        if int(_gal_focus_state.get("count", 0)) > 0:
            return
        try:
            for ov in (getattr(page, "overlay", None) or []):
                if isinstance(ov, ft.AlertDialog) and getattr(ov, "open", False):
                    return
        except Exception:
            pass
        if not (TIENE_VIDEO and Video is not None and isinstance(player_host.content, Video)):
            return
        key_n = str(getattr(e, "key", "") or "")
        if key_n == "Arrow Right":
            page.run_task(_seek_rel_async, 3.0)
        elif key_n == "Arrow Left":
            page.run_task(_seek_rel_async, -3.0)
        elif key_n == " ":
            page.run_task(_toggle_play_async)

    page.on_keyboard_event = _on_key_galeria

    # ---------------------------------------- Warning de gritos y limitador de picos (Fase 2)
    lbl_audio_gritos = ft.Text("Audio: sin analizar.", size=11.5, color=MUTED)
    _gritos_state: dict[str, Any] = {"primer_pico_s": None}

    def _resolver_vp_gal() -> Path | None:
        c = clip_actual.get("carpeta")
        if not c:
            return None
        cp = Path(c)
        vp = cp / "video.mp4"
        if vp.is_file():
            return vp
        mp4s = sorted(cp.glob("*.mp4"))
        return mp4s[0] if mp4s else None

    def _detectar_gritos_click(_e=None) -> None:
        vp = _resolver_vp_gal()
        if vp is None:
            mostrar_toast("Seleccioná primero un clip.", tipo="error", page=page)
            return
        lbl_audio_gritos.value = "Analizando picos de audio..."
        lbl_audio_gritos.color = GOLD
        page.update()

        def _w() -> None:
            info = {}
            err = ""
            try:
                import subtitulos_ass as sa
                ff = _ubicar_binario_edicion("ffmpeg") if callable(_ubicar_binario_edicion) else "ffmpeg"
                fp = _ubicar_binario_edicion("ffprobe") if callable(_ubicar_binario_edicion) else "ffprobe"
                smp, sr, _ = sa.extraer_audio_clip_16k_mono(vp, ffmpeg_bin=ff, ffprobe_bin=fp)
                info = sa.detectar_gritos_audio(smp, sr)
            except Exception as ex:
                err = str(ex)

            def _ui() -> None:
                if err:
                    lbl_audio_gritos.value = f"Error: {err[:80]}"
                    lbl_audio_gritos.color = RED
                elif info.get("tiene_grito"):
                    _gritos_state["primer_pico_s"] = info.get("primer_pico_s")
                    lbl_audio_gritos.value = f"⚠ Grito/saturación detectada ({info['pico_db']} dB en ~{info['primer_pico_s']}s)"
                    lbl_audio_gritos.color = AMBER
                else:
                    _gritos_state["primer_pico_s"] = None
                    lbl_audio_gritos.value = f"Audio OK (pico {info.get('pico_db', -96)} dB)"
                    lbl_audio_gritos.color = GREEN
                try:
                    page.update()
                except Exception:
                    pass

            _dispatch_ui(_ui)

        threading.Thread(target=_w, daemon=True).start()

    def _limitar_picos_click(_e=None) -> None:
        vp = _resolver_vp_gal()
        if vp is None:
            mostrar_toast("Seleccioná primero un clip.", tipo="error", page=page)
            return
        lbl_audio_gritos.value = "Limitando picos de audio (sin re-codificar video)..."
        lbl_audio_gritos.color = GOLD
        _liberar_reproductor_galeria("Limitando audio...")

        def _w() -> None:
            err = ""
            try:
                import render_graficos as rg
                time.sleep(0.3)
                ff = _ubicar_binario_edicion("ffmpeg") if callable(_ubicar_binario_edicion) else "ffmpeg"
                rg.limitar_picos_audio_clip(vp, limite_db=-1.5, ffmpeg_bin=ff)
            except Exception as ex:
                err = str(ex)

            def _ui() -> None:
                if err:
                    lbl_audio_gritos.value = f"Error: {err[:80]}"
                    lbl_audio_gritos.color = RED
                else:
                    lbl_audio_gritos.value = "✅ Picos limitados a −1.5 dB"
                    lbl_audio_gritos.color = GREEN
                    mostrar_toast("Audio limitado a −1.5 dB ✓", page=page)
                    _recargar_video_player_galeria(vp)
                try:
                    page.update()
                except Exception:
                    pass

            _dispatch_ui(_ui)

        threading.Thread(target=_w, daemon=True).start()

    def _quemar_warning_click(_e=None) -> None:
        vp = _resolver_vp_gal()
        if vp is None:
            mostrar_toast("Seleccioná primero un clip.", tipo="error", page=page)
            return
        ini_w = max(0.0, float(_gritos_state.get("primer_pico_s") or 0.0) - 0.6)
        out_w = vp.with_name(f"{vp.stem}_volwarn.tmp.mp4")
        lbl_audio_gritos.value = f"Quemando warning 'BAJÁ EL VOLUMEN' en {ini_w:.1f}s..."
        lbl_audio_gritos.color = GOLD
        _liberar_reproductor_galeria("Aplicando warning de volumen...")

        def _w() -> None:
            import gc
            err = ""
            try:
                import render_graficos as rg
                time.sleep(0.3)
                ff = _ubicar_binario_edicion("ffmpeg") if callable(_ubicar_binario_edicion) else "ffmpeg"
                rg.quemar_warning_volumen_clip(vp, out_w, inicio_s=ini_w, duracion_s=1.6, texto="BAJA EL VOLUMEN", ffmpeg_bin=ff)
                orig_w_bak = vp.with_name(vp.stem + ".orig" + vp.suffix)
                if not orig_w_bak.exists():
                    try:
                        shutil.copy2(vp, orig_w_bak)
                    except Exception:
                        pass
                ultimo_err_w: Exception | None = None
                for _intento in range(10):
                    try:
                        os.replace(out_w, vp)
                        ultimo_err_w = None
                        break
                    except PermissionError as ex_p:
                        ultimo_err_w = ex_p
                        gc.collect()
                        time.sleep(0.25)
                if ultimo_err_w is not None:
                    raise ultimo_err_w
            except Exception as ex:
                err = str(ex)
                try:
                    out_w.unlink(missing_ok=True)
                except Exception:
                    pass

            def _ui() -> None:
                if err:
                    lbl_audio_gritos.value = f"Error: {err[:80]}"
                    lbl_audio_gritos.color = RED
                    _recargar_video_player_galeria(vp)
                else:
                    lbl_audio_gritos.value = f"✅ Warning aplicado a {vp.name}"
                    lbl_audio_gritos.color = GREEN
                    mostrar_toast("Warning quemado en video.mp4 ✓", page=page)
                    _recargar_video_player_galeria(vp)
                try:
                    page.update()
                except Exception:
                    pass

            _dispatch_ui(_ui)

        threading.Thread(target=_w, daemon=True).start()

    # ---------------------------------------------------------- Habilidades por clip (tab Corte)
    lbl_hab_estado = ft.Text(
        "Elegí un clip para aplicar habilidades (Q/W/E/R).",
        size=11.5,
        color=MUTED,
    )

    def _actualizar_estado_habilidades_gal(carpeta: Path | None) -> None:
        if carpeta is None:
            lbl_hab_estado.value = "Elegí un clip para aplicar habilidades (Q/W/E/R)."
            lbl_hab_estado.color = MUTED
            btn_quitar_hab.visible = False
            btn_elegir_vod_hab.visible = False
            return
        carpeta_p = Path(carpeta)
        meta_h = _leer_json_dict(carpeta_p / "metadata.json")
        if not isinstance(meta_h, dict):
            meta_h = {}
        pre_hab_ok = (carpeta_p / "video.pre_hab.mp4").is_file()
        sidecar_ok = (carpeta_p / "habilidades_casts.json").is_file()
        aplicadas = bool(meta_h.get("habilidades_aplicadas"))
        n_casts = int(meta_h.get("habilidades_casts") or 0)
        tiene_rango = meta_h.get("inicio") is not None and meta_h.get("fin") is not None

        vod_res = None
        try:
            import habilidades_hud as _hab_hud
            vod_res = _hab_hud.resolver_vod_origen_clip(carpeta_p, meta_h, _clips_dir().parent)
        except Exception:
            vod_res = None

        if aplicadas or pre_hab_ok:
            det_c = f" ({n_casts} casts)" if n_casts > 0 else ""
            lbl_hab_estado.value = f"Habilidades aplicadas en este clip{det_c}."
            lbl_hab_estado.color = GREEN
        elif sidecar_ok:
            lbl_hab_estado.value = "Casts ya detectados y listos para aplicar."
            lbl_hab_estado.color = GOLD
        elif vod_res is not None and tiene_rango:
            lbl_hab_estado.value = f"Listo para detectar desde {vod_res.name}."
            lbl_hab_estado.color = MUTED
        elif vod_res is None:
            lbl_hab_estado.value = "VOD original no encontrado automáticamente. Podés elegirlo manualmente."
            lbl_hab_estado.color = AMBER
        else:
            lbl_hab_estado.value = "Este clip no tiene rango inicio/fin en metadata.json."
            lbl_hab_estado.color = AMBER

        btn_quitar_hab.visible = pre_hab_ok
        btn_elegir_vod_hab.visible = (
            not sidecar_ok
            and vod_res is None
            and callable(seleccionar_archivo_nativo_windows)
        )

    def _elegir_vod_habilidades_click(_e=None) -> None:
        carpeta = clip_actual.get("carpeta")
        if not carpeta:
            mostrar_toast("Seleccioná primero un clip.", tipo="error", page=page)
            return
        if not callable(seleccionar_archivo_nativo_windows):
            mostrar_toast("Selector de archivos no disponible.", tipo="error", page=page)
            return
        ruta = seleccionar_archivo_nativo_windows(
            "Videos (*.mp4;*.mkv;*.mov;*.flv;*.webm;*.ts;*.avi)\0*.mp4;*.mkv;*.mov;*.flv;*.webm;*.ts;*.avi\0"
        )
        if not ruta:
            return
        carpeta_p = Path(carpeta)
        jp = carpeta_p / "metadata.json"
        data_m: dict = {}
        if jp.is_file():
            try:
                cargado = json.loads(jp.read_text(encoding="utf-8"))
                if isinstance(cargado, dict):
                    data_m = cargado
            except Exception:
                data_m = {}
        data_m["vod_origen"] = str(ruta)
        try:
            jp.write_text(json.dumps(data_m, indent=2, ensure_ascii=False), encoding="utf-8")
        except OSError as ex:
            mostrar_toast(f"No se pudo guardar VOD: {ex}", tipo="error", page=page)
            return
        _actualizar_estado_habilidades_gal(carpeta_p)
        mostrar_toast("VOD vinculado al clip ✓", page=page)
        try:
            page.update()
        except Exception:
            pass

    def _set_botones_hab_disabled(disabled: bool) -> None:
        btn_aplicar_hab.disabled = disabled
        btn_quitar_hab.disabled = disabled
        btn_elegir_vod_hab.disabled = disabled

    def _aplicar_habilidades_clip_click(_e=None) -> None:
        vp = _video_path_galeria()
        if vp is None:
            mostrar_toast("Seleccioná primero un clip.", tipo="error", page=page)
            return
        carpeta_p = vp.parent
        _set_botones_hab_disabled(True)
        lbl_hab_estado.value = "Detectando y aplicando habilidades..."
        lbl_hab_estado.color = GOLD
        _liberar_reproductor_galeria("Aplicando habilidades (Q/W/E/R)...")

        def _worker() -> None:
            err = ""
            n_casts = 0
            aplicado = False
            try:
                import habilidades_hud as _hab_hud
                time.sleep(0.3)
                ff = _ubicar_binario_edicion("ffmpeg") if callable(_ubicar_binario_edicion) else "ffmpeg"
                casts = _hab_hud.cargar_casts_clip(carpeta_p)
                if not casts:
                    meta_h = _leer_json_dict(carpeta_p / "metadata.json")
                    if not isinstance(meta_h, dict):
                        meta_h = {}
                    vod = _hab_hud.resolver_vod_origen_clip(carpeta_p, meta_h, _clips_dir().parent)
                    if vod is None:
                        raise FileNotFoundError("No se encontró el VOD original. Usá «Elegir VOD».")
                    ini_raw = meta_h.get("inicio")
                    fin_raw = meta_h.get("fin")
                    if ini_raw is None or fin_raw is None:
                        raise ValueError("El clip no tiene rango inicio/fin en metadata.json.")
                    ini_f, fin_f = float(ini_raw), float(fin_raw)
                    if fin_f <= ini_f:
                        raise ValueError("Rango inicio/fin inválido en metadata.json.")
                    casts = _hab_hud.detectar_casts(vod, ini_f, fin_f, ffmpeg_bin=ff)
                    if casts:
                        _hab_hud.guardar_casts_clip(carpeta_p, casts)

                n_casts = len(casts)
                if casts:
                    enc_args = None
                    try:
                        import render_graficos as _rg_h
                        enc_nom = _rg_h._detectar_encoder_video(ff)
                        enc_args = list(_rg_h._ENCODER_ARGS_MAP.get(enc_nom, [])) or None
                    except Exception:
                        enc_args = None
                    res_h = _hab_hud.renderizar_casts_en_clip(
                        vp,
                        casts,
                        ffmpeg_bin=ff,
                        enc_args=enc_args,
                        config=config,
                        guardar_backup_pre_hab=True,
                    )
                    aplicado = bool(res_h.get("aplicado"))
                    if not aplicado and res_h.get("error"):
                        raise RuntimeError(str(res_h["error"]))
                    if aplicado:
                        jp = carpeta_p / "metadata.json"
                        data_m: dict = {}
                        if jp.is_file():
                            try:
                                cargado = json.loads(jp.read_text(encoding="utf-8"))
                                if isinstance(cargado, dict):
                                    data_m = cargado
                            except Exception:
                                data_m = {}
                        data_m["habilidades_aplicadas"] = True
                        data_m["habilidades_casts"] = int(n_casts)
                        try:
                            jp.write_text(json.dumps(data_m, indent=2, ensure_ascii=False), encoding="utf-8")
                        except OSError:
                            pass
            except Exception as ex:
                err = str(ex)

            def _ui() -> None:
                _set_botones_hab_disabled(False)
                _recargar_video_player_galeria(vp)
                if err:
                    lbl_hab_estado.value = f"Error: {err[:120]}"
                    lbl_hab_estado.color = RED
                    mostrar_toast(err[:120], tipo="error", page=page)
                elif n_casts == 0:
                    lbl_hab_estado.value = "No se detectaron casts Q/W/E/R en este clip."
                    lbl_hab_estado.color = MUTED
                    mostrar_toast("Sin casts detectados en este clip.", page=page)
                else:
                    _actualizar_estado_habilidades_gal(carpeta_p)
                    mostrar_toast(f"Habilidades aplicadas ({n_casts} casts) ✓", page=page)
                try:
                    page.update()
                except Exception:
                    pass

            _dispatch_ui(_ui)

        threading.Thread(target=_worker, daemon=True).start()

    def _quitar_habilidades_clip_click(_e=None) -> None:
        vp = _video_path_galeria()
        if vp is None:
            mostrar_toast("Seleccioná primero un clip.", tipo="error", page=page)
            return
        carpeta_p = vp.parent
        _set_botones_hab_disabled(True)
        lbl_hab_estado.value = "Quitando habilidades..."
        lbl_hab_estado.color = GOLD
        _liberar_reproductor_galeria("Quitando habilidades...")

        def _worker() -> None:
            res_q: dict = {}
            try:
                import habilidades_hud as _hab_hud
                time.sleep(0.3)
                res_q = _hab_hud.quitar_overlay_habilidades(vp)
            except Exception as ex:
                res_q = {"quitado": False, "error": str(ex)}

            def _ui() -> None:
                _set_botones_hab_disabled(False)
                _recargar_video_player_galeria(vp)
                if res_q.get("quitado"):
                    _actualizar_estado_habilidades_gal(carpeta_p)
                    mostrar_toast("Habilidades quitadas ✓", page=page)
                else:
                    msg_e = str(res_q.get("error") or "No se pudo quitar el overlay.")
                    lbl_hab_estado.value = f"Error: {msg_e[:120]}"
                    lbl_hab_estado.color = RED
                    mostrar_toast(msg_e[:120], tipo="error", page=page)
                try:
                    page.update()
                except Exception:
                    pass

            _dispatch_ui(_ui)

        threading.Thread(target=_worker, daemon=True).start()

    btn_aplicar_hab = boton(
        "Aplicar habilidades",
        icono=ft.Icons.AUTO_FIX_HIGH,
        on_click=_aplicar_habilidades_clip_click,
    )
    btn_quitar_hab = boton(
        "Quitar",
        icono=ft.Icons.UNDO,
        on_click=_quitar_habilidades_clip_click,
    )
    btn_quitar_hab.visible = False
    btn_elegir_vod_hab = boton(
        "Elegir VOD",
        icono=ft.Icons.VIDEO_FILE,
        on_click=_elegir_vod_habilidades_click,
    )
    btn_elegir_vod_hab.visible = False

    tarjeta_habilidades_corte = tarjeta(
        titulo_seccion("Habilidades del HUD (Q/W/E/R)", ft.Icons.SPORTS_ESPORTS),
        lbl_hab_estado,
        ft.Row([btn_aplicar_hab, btn_quitar_hab, btn_elegir_vod_hab], spacing=8, wrap=True),
        padding=12,
    )

    gal_tab_corte = ft.Column(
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
                            primario=False,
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
                        ft.Row([gal_duracion, btn_sugerir_gal, btn_recortar_gal, btn_restaurar_gal], spacing=8, wrap=True),
                    ],
                    spacing=4,
                ),
                ft.Divider(height=1, color=BORDER),
                ft.Row(
                    [
                        boton("Detectar gritos", icono=ft.Icons.VOLUME_UP, on_click=_detectar_gritos_click),
                        boton("Limitar picos", icono=ft.Icons.EQUALIZER, on_click=_limitar_picos_click),
                        boton("Warning 'Bajá el vol'", icono=ft.Icons.WARNING_AMBER, on_click=_quemar_warning_click),
                    ],
                    spacing=8,
                    wrap=True,
                ),
                lbl_audio_gritos,
                padding=12,
            ),
            tarjeta_habilidades_corte,
        ],
        spacing=10,
        scroll=ft.ScrollMode.AUTO,
        expand=True,
    )
    gal_tab_gancho = ft.Column([tarjeta_editar_gancho], spacing=10, scroll=ft.ScrollMode.AUTO, expand=True)
    gal_tab_sub = ft.Column([tarjeta_subtitulos_iconos], spacing=10, scroll=ft.ScrollMode.AUTO, expand=True)
    gal_tab_zoom = ft.Column([tarjeta_edicion_rapida], spacing=10, scroll=ft.ScrollMode.AUTO, expand=True)
    gal_tab_montaje = ft.Column([tarjeta_compilador_montajes], spacing=10, scroll=ft.ScrollMode.AUTO, expand=True)
    gal_vistas_flujo = [gal_tab_corte, gal_tab_gancho, gal_tab_sub, gal_tab_zoom, gal_tab_montaje]
    gal_host_flujo = ft.Container(content=gal_tab_corte, expand=True)
    gal_btns_flujo: list[ft.Button] = []

    def _ir_paso_galeria(idx_g: int) -> None:
        gal_host_flujo.content = gal_vistas_flujo[idx_g]
        for j, bt in enumerate(gal_btns_flujo):
            act = j == idx_g
            bt.bgcolor = ft.Colors.with_opacity(0.14, GOLD) if act else SURFACE_ALT
            bt.color = "#B1A9FF" if act else MUTED
            bt.icon_color = "#B1A9FF" if act else MUTED
            bt.style = ft.ButtonStyle(
                shape=ft.RoundedRectangleBorder(radius=8),
                side=ft.BorderSide(1, ft.Colors.with_opacity(0.35, GOLD) if act else BORDER),
                elevation=0,
                padding=ft.Padding.symmetric(horizontal=8, vertical=4),
                text_style=ft.TextStyle(size=11.5, weight=ft.FontWeight.W_600 if act else ft.FontWeight.W_500),
            )
        try:
            page.update()
        except Exception:
            pass

    for idx_g, (etq_g, ico_g) in enumerate(
        (
            ("Corte", ft.Icons.CONTENT_CUT),
            ("Gancho", ft.Icons.AUTO_AWESOME),
            ("Subtítulos", ft.Icons.CLOSED_CAPTION),
            ("Zoom", ft.Icons.ZOOM_IN),
            ("Montaje", ft.Icons.VIDEO_LIBRARY),
        )
    ):
        act_ini = idx_g == 0
        gal_btns_flujo.append(
            ft.Button(
                content=etq_g,
                icon=ico_g,
                icon_color="#B1A9FF" if act_ini else MUTED,
                height=31,
                bgcolor=ft.Colors.with_opacity(0.14, GOLD) if act_ini else SURFACE_ALT,
                color="#B1A9FF" if act_ini else MUTED,
                on_click=lambda _e, j=idx_g: _ir_paso_galeria(j),
                style=ft.ButtonStyle(
                    shape=ft.RoundedRectangleBorder(radius=8),
                    side=ft.BorderSide(1, ft.Colors.with_opacity(0.35, GOLD) if act_ini else BORDER),
                    elevation=0,
                    padding=ft.Padding.symmetric(horizontal=7, vertical=4),
                    text_style=ft.TextStyle(size=11.5, weight=ft.FontWeight.W_600 if act_ini else ft.FontWeight.W_500),
                ),
            )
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
                            icon_color=MUTED,
                            style=ft.ButtonStyle(color=MUTED),
                            on_click=lambda e: abrir_en_explorador(clip_actual["carpeta"] or _clips_dir()),
                        ),
                        ft.TextButton(
                            content="Copiar metadata",
                            icon=ft.Icons.CONTENT_COPY,
                            icon_color=MUTED,
                            style=ft.ButtonStyle(color=MUTED),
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
                                    ft.Row(gal_btns_flujo, spacing=6, wrap=True),
                                    gal_host_flujo,
                                ],
                                spacing=10,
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
    _vincular_foco_arbol_gal(vista_galeria)

    return {
        "vista": vista_galeria,
        "cargar_galeria": cargar_galeria,
        "player_host": player_host,
        "clip_actual": clip_actual,
        "pausar_video_async": _pausar_video_async,
        "seek_player_async": _seek_player_async,
        "borrar_ruta_con_reintentos": _borrar_ruta_con_reintentos,
        "fmt_seg": _fmt_seg,
        "edicion_rapida": {
            "foco_state": ed_foco_state,
            "foco_lbl": ed_foco_lbl,
            "foco_marker": ed_foco_marker,
            "on_tap_foco": _on_tap_foco,
            "lanzar_preview": _lanzar_preview_edicion,
            "lanzar_generar": _lanzar_generar_version,
        },
        "habilidades_corte": {
            "tarjeta": tarjeta_habilidades_corte,
            "lbl_estado": lbl_hab_estado,
            "btn_aplicar": btn_aplicar_hab,
            "btn_quitar": btn_quitar_hab,
            "btn_elegir_vod": btn_elegir_vod_hab,
            "actualizar_estado": _actualizar_estado_habilidades_gal,
        },
    }


__all__ = ["calcular_foco_desde_evento", "construir_vista_galeria"]
