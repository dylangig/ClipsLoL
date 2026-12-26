"""ui/biblioteca.py — Vista Biblioteca de Estilo (UX clara para streamers de LoL + Miniaturas + Portadas)."""

from __future__ import annotations

import threading
import webbrowser
from pathlib import Path
from typing import Any

import flet as ft

from ui.tema import (
    ACCENT_SOFT,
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

_TONOS_UI: tuple[tuple[str, str], ...] = (
    ("mixto", "Equilibrado"),
    ("tryhard", "Tryhard"),
    ("humor", "Humor"),
    ("picante", "Picante"),
)
_TONO_LABELS = dict(_TONOS_UI)


def _fmt_vistas_corto(n: int) -> str:
    v = max(0, int(n or 0))
    if v >= 1_000_000:
        return f"{v / 1_000_000:.1f}M"
    if v >= 1_000:
        return f"{v / 1_000:.1f}k"
    return str(v)


def construir_vista_biblioteca(
    page,
    banco_estilo,
    log_fn,
    capturar_salida_fn,
    dispatch_ui_fn,
):
    """Construye y devuelve la tupla ``(vista_biblioteca, cargar_biblioteca_ui)``."""
    estado: dict[str, Any] = {
        "tono": "mixto",
        "tab_activa": 0,
        "ayuda_abierta": False,
        "analizando_canales": False,
        "analizando_portadas": False,
        "data_cache": {},
        "filtros": {"ganchos": "", "ctas": "", "miniaturas": "", "referencias": ""},
    }

    def _base_dir_bib() -> Path | None:
        try:
            bp = getattr(banco_estilo, "BANCO_ESTILO_PATH", None)
            if bp:
                return Path(bp).parent
        except Exception:
            pass
        return None

    # ---------------------------------------------------------- Controles superiores: Tu estilo
    bib_mains = campo(
        "Tus campeones main",
        hint_text="Ej: Akali, Jax, Rumble, Aatrox",
        expand=True,
    )
    bib_muletillas = campo(
        "Frases o muletillas que usás",
        hint_text="Ej: amigo, qué locura, gap de top...",
        expand=True,
    )
    bib_canales_input = campo(
        "Canales de YouTube que te inspiran",
        hint_text="Ej: @Werlyb, @AloisNL, @Th3Antonio, @Makkro",
        expand=True,
    )

    bib_resumen_chips = ft.Row(spacing=6, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER)
    bib_info_actualizado = ft.Text("", size=11, color=MUTED)

    botones_tono: dict[str, ft.Button] = {}

    def _pintar_botones_tono() -> None:
        sel = estado["tono"]
        for key, bt in botones_tono.items():
            act = key == sel
            bt.bgcolor = ft.Colors.with_opacity(0.20, GOLD) if act else SURFACE_ALT
            bt.color = ACCENT_SOFT if act else MUTED
            bt.style = ft.ButtonStyle(
                shape=ft.RoundedRectangleBorder(radius=16),
                side=ft.BorderSide(1.5 if act else 1, GOLD if act else BORDER),
                elevation=0,
                padding=ft.Padding.symmetric(horizontal=14, vertical=6),
            )

    def _elegir_tono(key: str) -> None:
        estado["tono"] = key
        _pintar_botones_tono()
        try:
            page.update()
        except Exception:
            pass

    for t_key, t_lbl in _TONOS_UI:
        bt = ft.Button(
            content=t_lbl,
            height=32,
            on_click=lambda _e, k=t_key: _elegir_tono(k),
        )
        botones_tono[t_key] = bt
    _pintar_botones_tono()

    row_tonos = ft.Row(
        [
            ft.Text("Tono:", size=12, weight=ft.FontWeight.W_600, color=MUTED),
            *[botones_tono[k] for k, _l in _TONOS_UI],
        ],
        spacing=6,
        wrap=True,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
    )

    # Guía colapsable de 3 pasos para usuarios nuevos
    panel_ayuda = ft.Container(
        visible=False,
        bgcolor=SURFACE_ALT,
        border=ft.Border.all(1, ft.Colors.with_opacity(0.35, GOLD)),
        border_radius=10,
        padding=12,
        content=ft.Row(
            [
                ft.Container(
                    expand=True,
                    content=ft.Column(
                        [
                            badge_estado("1 · Definí tu voz", GOLD),
                            ft.Text("Elegí tu tono, tus campeones y expresiones propias.", size=11.5, color=MUTED),
                        ],
                        spacing=4,
                        tight=True,
                    ),
                ),
                ft.Container(
                    expand=True,
                    content=ft.Column(
                        [
                            badge_estado("2 · Guardá ejemplos", GREEN),
                            ft.Text("Tus frases siempre tienen prioridad sobre las sugerencias.", size=11.5, color=MUTED),
                        ],
                        spacing=4,
                        tight=True,
                    ),
                ),
                ft.Container(
                    expand=True,
                    content=ft.Column(
                        [
                            badge_estado("3 · Inspirate en canales", AMBER),
                            ft.Text("Traé ideas y portadas top, marcá las que te gusten y ocultá el resto.", size=11.5, color=MUTED),
                        ],
                        spacing=4,
                        tight=True,
                    ),
                ),
            ],
            spacing=12,
            vertical_alignment=ft.CrossAxisAlignment.START,
        ),
    )

    def _toggle_ayuda(_e=None) -> None:
        estado["ayuda_abierta"] = not estado["ayuda_abierta"]
        panel_ayuda.visible = estado["ayuda_abierta"]
        btn_ayuda.content = "Ocultar guía" if estado["ayuda_abierta"] else "¿Cómo funciona?"
        try:
            page.update()
        except Exception:
            pass

    btn_ayuda = ft.TextButton(
        content="¿Cómo funciona?",
        icon=ft.Icons.HELP_OUTLINE,
        style=ft.ButtonStyle(padding=ft.Padding.symmetric(horizontal=8, vertical=2)),
        on_click=_toggle_ayuda,
    )

    def _guardar_perfil_biblioteca(_e=None) -> None:
        if banco_estilo is None:
            return
        try:
            banco_estilo.actualizar_perfil_voz(
                tono=estado["tono"] or "mixto",
                muletillas=bib_muletillas.value or "",
                campeones_main=bib_mains.value or "",
            )
            cargar_biblioteca_ui()
            mostrar_toast("Estilo guardado · la IA ya lo usa en Shorts y miniaturas", page=page)
        except Exception as ex:
            mostrar_toast(f"Error guardando estilo: {ex}", tipo="error", page=page)

    btn_bib_guardar = boton(
        "Guardar estilo",
        icono=ft.Icons.SAVE,
        primario=True,
        on_click=_guardar_perfil_biblioteca,
    )

    # ---------------------------------------------------------- Helpers de items y curación
    def _item_usuario(texto: str, on_delete) -> ft.Container:
        return ft.Container(
            bgcolor=SURFACE_ALT,
            border=ft.Border.all(1, ft.Colors.with_opacity(0.35, GOLD)),
            border_radius=9,
            padding=ft.Padding.symmetric(horizontal=10, vertical=7),
            content=ft.Row(
                [
                    ft.Container(width=3, height=18, border_radius=2, bgcolor=GOLD),
                    ft.Text(
                        texto,
                        size=12.5,
                        color=TEXT,
                        expand=True,
                        max_lines=2,
                        overflow=ft.TextOverflow.ELLIPSIS,
                    ),
                    ft.IconButton(
                        icon=ft.Icons.DELETE_OUTLINE,
                        icon_size=16,
                        width=28,
                        height=28,
                        padding=0,
                        style=ft.ButtonStyle(color={ft.ControlState.HOVERED: RED, ft.ControlState.DEFAULT: MUTED}),
                        tooltip="Eliminar",
                        on_click=lambda _e, t=texto: on_delete(t),
                    ),
                ],
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

    def _item_investigado(categoria: str, texto: str) -> ft.Container:
        def _promover(_e=None, t=texto, cat=categoria) -> None:
            if banco_estilo is None:
                return
            try:
                banco_estilo.promover_investigado_a_usuario(cat, t)
                cargar_biblioteca_ui()
                mostrar_toast("Guardado en tus ejemplos", page=page)
            except Exception as ex:
                mostrar_toast(f"No se pudo guardar: {ex}", tipo="error", page=page)

        def _ocultar(_e=None, t=texto, cat=categoria) -> None:
            if banco_estilo is None:
                return
            try:
                banco_estilo.eliminar_investigado(cat, t)
                cargar_biblioteca_ui()
                mostrar_toast("Idea ocultada", page=page)
            except Exception as ex:
                mostrar_toast(f"No se pudo ocultar: {ex}", tipo="error", page=page)

        return ft.Container(
            bgcolor=CONSOLA_BG,
            border=ft.Border.all(1, BORDER),
            border_radius=9,
            padding=ft.Padding.symmetric(horizontal=10, vertical=6),
            content=ft.Row(
                [
                    ft.Icon(ft.Icons.AUTO_AWESOME, size=14, color=CYAN),
                    ft.Text(
                        texto,
                        size=12,
                        color="#D0D3DF",
                        expand=True,
                        max_lines=2,
                        overflow=ft.TextOverflow.ELLIPSIS,
                    ),
                    ft.TextButton(
                        content="Hacer mío",
                        icon=ft.Icons.STAR_OUTLINE,
                        style=ft.ButtonStyle(padding=ft.Padding.symmetric(horizontal=8, vertical=0)),
                        tooltip="Pasar a tus ejemplos (prioridad alta)",
                        on_click=_promover,
                    ),
                    ft.IconButton(
                        icon=ft.Icons.DELETE_OUTLINE,
                        icon_size=15,
                        width=26,
                        height=26,
                        padding=0,
                        style=ft.ButtonStyle(color={ft.ControlState.HOVERED: RED, ft.ControlState.DEFAULT: MUTED}),
                        tooltip="Ocultar esta idea",
                        on_click=_ocultar,
                    ),
                ],
                spacing=6,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

    def _estado_vacio(icono, titulo_v: str, detalle: str) -> ft.Container:
        return ft.Container(
            bgcolor=CONSOLA_BG,
            border=ft.Border.all(1, BORDER),
            border_radius=10,
            padding=ft.Padding.symmetric(horizontal=16, vertical=24),
            alignment=ft.Alignment.CENTER,
            content=ft.Column(
                [
                    ft.Icon(icono, size=24, color=MUTED),
                    ft.Text(titulo_v, size=12.5, weight=ft.FontWeight.W_600, color=TEXT, text_align=ft.TextAlign.CENTER),
                    ft.Text(detalle, size=11.5, color=MUTED, text_align=ft.TextAlign.CENTER),
                ],
                spacing=4,
                tight=True,
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

    def _encabezado_grupo(titulo_grp: str, icono_grp, color_grp: str, extra_chip: str = "") -> ft.Row:
        controles = [
            ft.Icon(icono_grp, size=14, color=color_grp),
            ft.Text(titulo_grp, size=12, weight=ft.FontWeight.BOLD, color=TEXT),
        ]
        if extra_chip:
            controles.append(badge_estado(extra_chip, color_grp))
        return ft.Row(controles, spacing=6, vertical_alignment=ft.CrossAxisAlignment.CENTER)

    # ---------------------------------------------------------- Pestañas de texto (Ganchos / Cierre / Miniaturas)
    listas_ui: dict[str, dict[str, ft.Column]] = {}
    badges_tab_cnt: dict[str, ft.Container] = {}

    def _renderizar_lista_categoria(categoria: str, propios: list[str], investigados: list[str], on_delete, icono_vacio, vacio_tit: str, vacio_det: str) -> None:
        cont_u = listas_ui[categoria]["propios"]
        cont_i = listas_ui[categoria]["investigados"]
        cont_u.controls.clear()
        cont_i.controls.clear()

        filtro = str(estado["filtros"].get(categoria) or "").strip().lower()
        prop_f = [x for x in propios if not filtro or filtro in x.lower()]
        inv_f = [x for x in investigados if not filtro or filtro in x.lower()]

        badges_tab_cnt[categoria].content = ft.Row(
            [
                badge_estado(f"{len(propios)} tuyos", GREEN),
                badge_estado(f"{len(investigados)} de canales", CYAN),
            ],
            spacing=6,
            tight=True,
        )

        if not prop_f:
            cont_u.controls.append(
                _estado_vacio(
                    icono_vacio,
                    "Sin coincidencias" if (filtro and propios) else vacio_tit,
                    "Probá otra búsqueda." if (filtro and propios) else vacio_det,
                )
            )
        else:
            for item in prop_f:
                cont_u.controls.append(_item_usuario(item, on_delete))

        if not inv_f:
            cont_i.controls.append(
                _estado_vacio(
                    ft.Icons.TRAVEL_EXPLORE,
                    "Sin ideas para mostrar" if filtro else "Todavía no hay ideas de canales",
                    "Probá borrar el filtro." if filtro else "Andá a «Canales de inspiración» y tocá «Analizar canales».",
                )
            )
        else:
            for item in inv_f:
                cont_i.controls.append(_item_investigado(categoria, item))

    def _construir_tab_textos(
        *,
        categoria: str,
        titulo_tab: str,
        badge_destino: str,
        color_destino: str,
        explicacion: str,
        label_input: str,
        hint_input: str,
        on_add_fn,
        max_chars: int | None = None,
        mayusculas_tip: bool = False,
    ) -> ft.Container:
        cnt_lbl = ft.Text(f"0/{max_chars}" if max_chars else "", size=11, weight=ft.FontWeight.W_600, color=MUTED)

        def _on_in_change(_e=None) -> None:
            if max_chars:
                n = len((txt_in.value or "").strip())
                cnt_lbl.value = f"{n}/{max_chars}"
                cnt_lbl.color = RED if n > max_chars else MUTED
                try:
                    page.update()
                except Exception:
                    pass

        def _submit(_e=None) -> None:
            val = (txt_in.value or "").strip()
            if not val:
                return
            if mayusculas_tip:
                val = val.upper()
            on_add_fn(val)
            txt_in.value = ""
            if max_chars:
                cnt_lbl.value = f"0/{max_chars}"
                cnt_lbl.color = MUTED
            try:
                page.update()
            except Exception:
                pass

        txt_in = campo(
            label_input,
            hint_text=hint_input,
            expand=True,
            on_change=_on_in_change if max_chars else None,
            on_submit=_submit,
        )

        def _on_filter_change(_e=None) -> None:
            estado["filtros"][categoria] = (txt_buscar.value or "").strip()
            _refrescar_listas_desde_cache()
            try:
                page.update()
            except Exception:
                pass

        txt_buscar = campo(
            "Filtrar...",
            hint_text="Buscar",
            width=210,
            on_change=_on_filter_change,
        )

        btn_add = boton("Agregar", icono=ft.Icons.ADD, primario=True, on_click=_submit)

        col_propios = ft.Column(spacing=6, tight=True)
        col_inv = ft.Column(spacing=6, tight=True)
        listas_ui[categoria] = {"propios": col_propios, "investigados": col_inv}
        badges_tab_cnt[categoria] = ft.Container()

        fila_input_items: list[ft.Control] = [txt_in]
        if max_chars:
            fila_input_items.append(
                ft.Container(
                    bgcolor=SURFACE_ALT,
                    border=ft.Border.all(1, BORDER),
                    border_radius=7,
                    padding=ft.Padding.symmetric(horizontal=8, vertical=6),
                    content=cnt_lbl,
                )
            )
        fila_input_items.extend([btn_add, txt_buscar])

        return ft.Container(
            bgcolor=SURFACE,
            border=ft.Border.all(1, BORDER),
            border_radius=12,
            padding=16,
            content=ft.Column(
                [
                    ft.Row(
                        [
                            ft.Column(
                                [
                                    ft.Row(
                                        [
                                            ft.Text(titulo_tab, size=14, weight=ft.FontWeight.BOLD, color=TEXT),
                                            badge_estado(badge_destino, color_destino),
                                        ],
                                        spacing=8,
                                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                    ),
                                    subtitulo(explicacion),
                                ],
                                spacing=2,
                                tight=True,
                                expand=True,
                            ),
                            badges_tab_cnt[categoria],
                        ],
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        spacing=12,
                    ),
                    ft.Row(fila_input_items, spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                    ft.Divider(height=1, color=BORDER),
                    _encabezado_grupo("Tus ejemplos", ft.Icons.STAR_ROUNDED, GOLD, "Prioridad alta"),
                    col_propios,
                    ft.Divider(height=8, color=BORDER),
                    _encabezado_grupo("Ideas sacadas de canales", ft.Icons.TRAVEL_EXPLORE, CYAN),
                    col_inv,
                ],
                spacing=10,
                tight=True,
            ),
        )

    tab_ganchos = _construir_tab_textos(
        categoria="ganchos",
        titulo_tab="Ganchos de inicio",
        badge_destino="Shorts / TikTok",
        color_destino=GOLD,
        explicacion="Es la frase grande que aparece arriba en los primeros segundos del clip para frenar el scroll.",
        label_input="Agregá un gancho propio (Enter para guardar)",
        hint_input="Ej: Me divean a 1 de vida en top",
        on_add_fn=lambda v: (
            banco_estilo.agregar_gancho_usuario(v),
            cargar_biblioteca_ui(),
            mostrar_toast("Gancho guardado en tus ejemplos", page=page),
        ) if banco_estilo else None,
        max_chars=34,
    )

    tab_ctas = _construir_tab_textos(
        categoria="ctas",
        titulo_tab="Preguntas de cierre",
        badge_destino="Shorts / TikTok",
        color_destino=GREEN,
        explicacion="Frase final pensada para disparar comentarios reales (evita encuestas robóticas tipo 1 o 2).",
        label_input="Agregá una pregunta de cierre (Enter para guardar)",
        hint_input="Ej: ¿Acá me regalé o durmió el jungla?",
        on_add_fn=lambda v: (
            banco_estilo.agregar_cta_usuario(v),
            cargar_biblioteca_ui(),
            mostrar_toast("Pregunta guardada en tus ejemplos", page=page),
        ) if banco_estilo else None,
        max_chars=40,
    )

    tab_miniaturas = _construir_tab_textos(
        categoria="miniaturas",
        titulo_tab="Textos para miniaturas",
        badge_destino="Videos Largos · Portadas",
        color_destino=AMBER,
        explicacion="Frases cortas de 2 a 3 palabras en mayúsculas que la IA toma como guía al sugerir portadas A/B/C.",
        label_input="Agregá una frase de portada (Enter para guardar)",
        hint_input="Ej: BUILD ROTA, DAÑO ABSURDO, 1V9 PURO",
        on_add_fn=lambda v: (
            banco_estilo.agregar_miniatura_usuario(v),
            cargar_biblioteca_ui(),
            mostrar_toast("Frase de miniatura guardada", page=page),
        ) if banco_estilo else None,
        max_chars=22,
        mayusculas_tip=True,
    )

    # ---------------------------------------------------------- Pestaña 4: Canales de inspiración + Portadas
    ring_canales = ft.ProgressRing(width=14, height=14, stroke_width=2, color=GOLD, visible=False)
    lbl_estado_canales = ft.Text("", size=11.5, color=MUTED)
    row_estado_canales = ft.Row(
        [ring_canales, ft.Container(content=lbl_estado_canales, expand=True)],
        spacing=8,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
        visible=False,
    )

    def _set_estado_canales(texto: str, color: str = MUTED, cargando: bool = False) -> None:
        lbl_estado_canales.value = texto
        lbl_estado_canales.color = color
        ring_canales.visible = cargando
        row_estado_canales.visible = bool(texto) or cargando

    def _guardar_canales_rapido(_e=None) -> None:
        if banco_estilo is None:
            return
        try:
            banco_estilo.actualizar_canales_referencia(bib_canales_input.value or "")
            mostrar_toast("Canales guardados", page=page)
        except Exception as ex:
            mostrar_toast(f"Error guardando canales: {ex}", tipo="error", page=page)

    bib_canales_input.on_submit = _guardar_canales_rapido

    def _analizar_canales_click(_e=None) -> None:
        if banco_estilo is None or estado["analizando_canales"]:
            return
        canales_raw = (bib_canales_input.value or "").strip()
        canales_lst = [c.strip() for c in canales_raw.replace(";", ",").split(",") if c.strip()]
        if not canales_lst:
            mostrar_toast("Escribí al menos un canal de YouTube (ej. @AloisNL).", tipo="error", page=page)
            return
        estado["analizando_canales"] = True
        btn_analizar_canales.disabled = True
        btn_analizar_portadas.disabled = True
        _set_estado_canales(f"Analizando {len(canales_lst)} canal(es) y trayendo portadas top...", GOLD, cargando=True)
        try:
            page.update()
        except Exception:
            pass

        def _worker() -> None:
            err = ""
            try:
                banco_estilo.actualizar_canales_referencia(canales_lst)
                with capturar_salida_fn(log_fn):
                    banco_estilo.investigar_canales_youtube(canales=canales_lst, max_por_canal=30)
            except Exception as ex:
                err = str(ex)

            def _fin() -> None:
                estado["analizando_canales"] = False
                btn_analizar_canales.disabled = False
                btn_analizar_portadas.disabled = False
                if err:
                    _set_estado_canales(f"No se pudo completar: {err[:110]}", RED)
                    log_fn(f"[ERROR] Analizando canales: {err}")
                    mostrar_toast(f"Error: {err[:80]}", tipo="error", page=page)
                else:
                    cargar_biblioteca_ui()
                    _set_estado_canales("Listo · actualizamos tus ideas de texto y portadas de referencia.", GREEN)
                    mostrar_toast("Canales analizados correctamente", page=page)
                try:
                    page.update()
                except Exception:
                    pass

            dispatch_ui_fn(_fin)

        threading.Thread(target=_worker, daemon=True).start()

    def _analizar_portadas_click(_e=None) -> None:
        if banco_estilo is None or estado["analizando_portadas"]:
            return
        estado["analizando_portadas"] = True
        btn_analizar_portadas.disabled = True
        btn_analizar_canales.disabled = True
        _set_estado_canales("Analizando estilo visual de las portadas con IA...", GOLD, cargando=True)
        try:
            page.update()
        except Exception:
            pass

        def _worker_vis() -> None:
            err = ""
            res_vis: dict[str, Any] = {}
            try:
                res_vis = banco_estilo.analizar_portadas_referencia_ia(base_dir=_base_dir_bib())
            except Exception as ex:
                err = str(ex)

            def _fin_vis() -> None:
                estado["analizando_portadas"] = False
                btn_analizar_portadas.disabled = False
                btn_analizar_canales.disabled = False
                if err:
                    _set_estado_canales(f"No se pudieron analizar las portadas: {err[:100]}", RED)
                    mostrar_toast(f"Error: {err[:80]}", tipo="error", page=page)
                else:
                    cargar_biblioteca_ui()
                    n_f = int(res_vis.get("frases_nuevas") or 0)
                    _set_estado_canales(
                        f"Análisis visual listo · {n_f} frases nuevas sumadas a Miniaturas.",
                        GREEN,
                    )
                    mostrar_toast(f"Portadas analizadas ({n_f} ideas nuevas)", page=page)
                try:
                    page.update()
                except Exception:
                    pass

            dispatch_ui_fn(_fin_vis)

        threading.Thread(target=_worker_vis, daemon=True).start()

    btn_analizar_canales = boton(
        "Analizar canales",
        icono=ft.Icons.TRAVEL_EXPLORE,
        primario=True,
        on_click=_analizar_canales_click,
    )
    btn_analizar_portadas = boton(
        "Analizar portadas con IA",
        icono=ft.Icons.AUTO_AWESOME,
        primario=False,
        on_click=_analizar_portadas_click,
    )

    banner_insights_portadas = ft.Container(
        visible=False,
        bgcolor=ft.Colors.with_opacity(0.10, GOLD),
        border=ft.Border.all(1, ft.Colors.with_opacity(0.35, GOLD)),
        border_radius=10,
        padding=12,
    )
    grid_portadas_ref = ft.Row(wrap=True, spacing=12, run_spacing=12)
    portadas_vacio_host = ft.Container(visible=False)

    def _abrir_zoom_portada(item: dict[str, Any], raw_bytes: bytes | None) -> None:
        vid = str(item.get("video_id") or "").strip()
        titulo_v = str(item.get("titulo") or "Portada de referencia")
        canal_v = str(item.get("canal") or "")
        vistas_v = _fmt_vistas_corto(int(item.get("vistas") or 0))
        url_yt = f"https://www.youtube.com/watch?v={vid}" if vid else ""

        preview_ctrl: ft.Control = (
            ft.Image(src=raw_bytes, width=760, height=428, fit=ft.BoxFit.CONTAIN)
            if raw_bytes
            else ft.Text("Imagen no disponible en disco", size=12, color=MUTED)
        )
        acciones: list[ft.Control] = []
        if url_yt:
            acciones.append(
                boton("Abrir en YouTube", icono=ft.Icons.OPEN_IN_NEW, primario=True, on_click=lambda _e, u=url_yt: webbrowser.open(u))
            )
        dlg = ft.AlertDialog(
            modal=False,
            bgcolor=SURFACE,
            title=ft.Column(
                [
                    ft.Text(f"{canal_v} · {vistas_v} vistas" if canal_v else f"{vistas_v} vistas", size=12, color=ACCENT_SOFT, weight=ft.FontWeight.W_600),
                    ft.Text(titulo_v, size=14, weight=ft.FontWeight.BOLD, color=TEXT, max_lines=2, overflow=ft.TextOverflow.ELLIPSIS),
                ],
                spacing=2,
                tight=True,
            ),
            content=ft.Container(
                width=760,
                height=428,
                bgcolor=CONSOLA_BG,
                border=ft.Border.all(1, BORDER),
                border_radius=10,
                clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
                alignment=ft.Alignment.CENTER,
                content=preview_ctrl,
            ),
            actions=acciones + [ft.TextButton(content="Cerrar", on_click=lambda _e: cerrar_dialogo(dlg, page=page))],
            actions_alignment=ft.MainAxisAlignment.END,
        )
        abrir_dialogo(dlg, page=page)

    def _renderizar_portadas_galeria(data: dict) -> None:
        inv = data.get("investigados") or {}
        insights = str(inv.get("insights_portadas") or "").strip()
        if insights:
            banner_insights_portadas.visible = True
            banner_insights_portadas.content = ft.Row(
                [
                    ft.Icon(ft.Icons.AUTO_AWESOME, size=18, color=GOLD),
                    ft.Column(
                        [
                            ft.Text("Qué están haciendo bien estas portadas", size=12, weight=ft.FontWeight.BOLD, color=TEXT),
                            ft.Text(insights, size=11.5, color="#D8DAE6"),
                        ],
                        spacing=2,
                        tight=True,
                        expand=True,
                    ),
                ],
                spacing=10,
                vertical_alignment=ft.CrossAxisAlignment.START,
            )
        else:
            banner_insights_portadas.visible = False

        grid_portadas_ref.controls.clear()
        portadas = list(inv.get("portadas_referencia") or [])
        if not portadas:
            grid_portadas_ref.visible = False
            portadas_vacio_host.visible = True
            portadas_vacio_host.content = _estado_vacio(
                ft.Icons.COLLECTIONS_OUTLINED,
                "Sin portadas todavía",
                "Tocá «Analizar canales» para traer las portadas más vistas y sacar ideas de texto y estilo.",
            )
            return
        portadas_vacio_host.visible = False
        grid_portadas_ref.visible = True

        carpeta_p = (
            banco_estilo.carpeta_portadas_referencia(_base_dir_bib())
            if banco_estilo is not None and hasattr(banco_estilo, "carpeta_portadas_referencia")
            else None
        )
        for item in portadas:
            raw_b: bytes | None = None
            nom_loc = str(item.get("archivo_local") or "").strip()
            if carpeta_p is not None and nom_loc:
                ruta_loc = carpeta_p / nom_loc
                if ruta_loc.is_file():
                    try:
                        raw_b = ruta_loc.read_bytes()
                    except OSError:
                        raw_b = None

            canal_v = str(item.get("canal") or "")
            vistas_v = _fmt_vistas_corto(int(item.get("vistas") or 0))
            tit_v = str(item.get("titulo") or "")

            img_box = ft.Container(
                aspect_ratio=16 / 9,
                bgcolor=CONSOLA_BG,
                border_radius=8,
                border=ft.Border.all(1, BORDER),
                clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
                alignment=ft.Alignment.CENTER,
                ink=True,
                tooltip="Clic para ver en grande",
                on_click=lambda _e, it=item, rb=raw_b: _abrir_zoom_portada(it, rb),
                content=(
                    ft.Image(src=raw_b, fit=ft.BoxFit.CONTAIN, expand=True)
                    if raw_b
                    else ft.Column(
                        [
                            ft.Icon(ft.Icons.IMAGE_OUTLINED, size=22, color=MUTED),
                            ft.Text("Sin caché local", size=10.5, color=MUTED),
                        ],
                        spacing=2,
                        tight=True,
                        horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                    )
                ),
            )
            grid_portadas_ref.controls.append(
                ft.Container(
                    width=256,
                    bgcolor=SURFACE_ALT,
                    border=ft.Border.all(1, BORDER),
                    border_radius=10,
                    padding=8,
                    content=ft.Column(
                        [
                            img_box,
                            ft.Row(
                                [
                                    badge_estado(canal_v or "YouTube", CYAN),
                                    ft.Text(f"{vistas_v} vistas", size=10.5, color=MUTED),
                                ],
                                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            ),
                            ft.Text(tit_v, size=11.5, color=TEXT, max_lines=2, overflow=ft.TextOverflow.ELLIPSIS),
                        ],
                        spacing=6,
                        tight=True,
                    ),
                )
            )

    bloque_refs_titulos = _construir_tab_textos(
        categoria="referencias",
        titulo_tab="Títulos de referencia",
        badge_destino="Estilo general",
        color_destino=CYAN,
        explicacion="Títulos exitosos que le sirven a la IA para captar tu ritmo. Ocultá los que no sean de LoL.",
        label_input="Agregá un título que te guste (Enter para guardar)",
        hint_input="Ej: Así juegan los masters de LAS",
        on_add_fn=lambda v: (
            banco_estilo.agregar_referencia_usuario(v),
            cargar_biblioteca_ui(),
            mostrar_toast("Referencia guardada", page=page),
        ) if banco_estilo else None,
    )

    tab_canales = ft.Column(
        [
            ft.Container(
                bgcolor=SURFACE,
                border=ft.Border.all(1, BORDER),
                border_radius=12,
                padding=16,
                content=ft.Column(
                    [
                        ft.Row(
                            [
                                ft.Column(
                                    [
                                        ft.Text("Canales de inspiración", size=14, weight=ft.FontWeight.BOLD, color=TEXT),
                                        subtitulo("Elegí referentes de LoL para traer ideas de frases, títulos y portadas reales."),
                                    ],
                                    spacing=2,
                                    tight=True,
                                    expand=True,
                                ),
                            ],
                        ),
                        ft.Row(
                            [bib_canales_input, btn_analizar_canales, btn_analizar_portadas],
                            spacing=8,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                        row_estado_canales,
                    ],
                    spacing=10,
                    tight=True,
                ),
            ),
            ft.Container(
                bgcolor=SURFACE,
                border=ft.Border.all(1, BORDER),
                border_radius=12,
                padding=16,
                content=ft.Column(
                    [
                        titulo_seccion("Portadas top de canales referentes", ft.Icons.COLLECTIONS_OUTLINED),
                        subtitulo("Hacé clic en cualquier portada para ampliarla o abrir el video en YouTube."),
                        banner_insights_portadas,
                        portadas_vacio_host,
                        grid_portadas_ref,
                    ],
                    spacing=10,
                    tight=True,
                ),
            ),
            bloque_refs_titulos,
        ],
        spacing=12,
        tight=True,
    )

    # ---------------------------------------------------------- Navegación de 4 pestañas
    panel_tab_bib = ft.Container(content=tab_ganchos)
    vistas_tabs_bib = [tab_ganchos, tab_ctas, tab_miniaturas, tab_canales]
    botones_tabs_bib: list[ft.Button] = []

    def _ir_tab_bib(idx_t: int) -> None:
        estado["tab_activa"] = idx_t
        panel_tab_bib.content = vistas_tabs_bib[idx_t]
        for j, bt in enumerate(botones_tabs_bib):
            act = j == idx_t
            bt.bgcolor = GOLD if act else SURFACE_ALT
            bt.color = "#FFFFFF" if act else MUTED
            bt.icon_color = "#FFFFFF" if act else MUTED
        try:
            page.update()
        except Exception:
            pass

    for idx_t, (etq_t, ico_t) in enumerate(
        (
            ("Ganchos", ft.Icons.FLASH_ON),
            ("Preguntas de cierre", ft.Icons.FORUM),
            ("Miniaturas", ft.Icons.IMAGE),
            ("Canales de inspiración", ft.Icons.TRAVEL_EXPLORE),
        )
    ):
        act_ini = idx_t == 0
        botones_tabs_bib.append(
            ft.Button(
                content=etq_t,
                icon=ico_t,
                icon_color="#FFFFFF" if act_ini else MUTED,
                height=36,
                bgcolor=GOLD if act_ini else SURFACE_ALT,
                color="#FFFFFF" if act_ini else MUTED,
                on_click=lambda _e, j=idx_t: _ir_tab_bib(j),
                style=ft.ButtonStyle(
                    shape=ft.RoundedRectangleBorder(radius=9),
                    elevation=0,
                    padding=ft.Padding.symmetric(horizontal=14, vertical=6),
                ),
            )
        )

    # ---------------------------------------------------------- Carga y refresco desde banco_estilo
    def _refrescar_listas_desde_cache() -> None:
        data = estado.get("data_cache") or {}
        ej_u = data.get("ejemplos_usuario") or {}
        inv = data.get("investigados") or {}

        _renderizar_lista_categoria(
            "ganchos",
            list(ej_u.get("ganchos") or []),
            list(inv.get("ganchos") or []),
            lambda t: (banco_estilo.eliminar_gancho_usuario(t), cargar_biblioteca_ui(), mostrar_toast("Gancho eliminado", page=page)),
            ft.Icons.FLASH_ON,
            "Todavía no cargaste ganchos",
            "Escribí una frase corta arriba y apretá Enter.",
        )
        _renderizar_lista_categoria(
            "ctas",
            list(ej_u.get("ctas") or []),
            list(inv.get("ctas") or []),
            lambda t: (banco_estilo.eliminar_cta_usuario(t), cargar_biblioteca_ui(), mostrar_toast("Pregunta eliminada", page=page)),
            ft.Icons.FORUM,
            "Todavía no cargaste preguntas de cierre",
            "Sumá preguntas que inviten a comentar al final del clip.",
        )
        _renderizar_lista_categoria(
            "miniaturas",
            list(ej_u.get("miniaturas") or []),
            list(inv.get("miniaturas") or []),
            lambda t: (banco_estilo.eliminar_miniatura_usuario(t), cargar_biblioteca_ui(), mostrar_toast("Frase eliminada", page=page)),
            ft.Icons.IMAGE,
            "Todavía no cargaste frases de portada",
            "Ejemplos: BUILD ROTA, DAÑO ABSURDO, 1V9 PURO.",
        )
        _renderizar_lista_categoria(
            "referencias",
            list(ej_u.get("referencias") or []),
            list(inv.get("titulos_referencia") or []),
            lambda t: (banco_estilo.eliminar_referencia_usuario(t), cargar_biblioteca_ui(), mostrar_toast("Referencia eliminada", page=page)),
            ft.Icons.BOOKMARK,
            "Todavía no guardaste referencias",
            "Agregá títulos de otros creadores que te gusten.",
        )

    def cargar_biblioteca_ui(_e=None) -> None:
        if banco_estilo is None:
            bib_info_actualizado.value = "Biblioteca no disponible."
            return
        try:
            data = banco_estilo.cargar_banco_estilo()
        except Exception as ex:
            bib_info_actualizado.value = f"No se pudo leer tu Biblioteca: {ex}"
            return

        estado["data_cache"] = data
        pv = data.get("perfil_voz") or {}
        tono_key = str(pv.get("tono") or "mixto")
        estado["tono"] = tono_key if tono_key in _TONO_LABELS else "mixto"
        _pintar_botones_tono()

        bib_muletillas.value = str(pv.get("muletillas") or "")
        bib_mains.value = ", ".join(pv.get("campeones_main") or [])
        bib_canales_input.value = ", ".join(data.get("canales") or [])
        act = str(data.get("actualizado") or "").strip()

        ej_u = data.get("ejemplos_usuario") or {}
        inv = data.get("investigados") or {}
        total_propios = sum(len(ej_u.get(k) or []) for k in ("ganchos", "ctas", "miniaturas", "referencias"))
        total_inv = sum(len(inv.get(k) or []) for k in ("ganchos", "ctas", "miniaturas", "titulos_referencia"))

        bib_resumen_chips.controls = [
            badge_estado(f"Tono: {_TONO_LABELS.get(estado['tono'], 'Equilibrado')}", GOLD, ft.Icons.RECORD_VOICE_OVER),
            badge_estado(f"{total_propios} tuyos", GREEN, ft.Icons.BOOKMARK_ADDED),
            badge_estado(f"{total_inv} de canales", CYAN, ft.Icons.TRAVEL_EXPLORE),
        ]
        bib_info_actualizado.value = f"Último cambio: {act.replace('T', ' ')}" if act else ""

        _refrescar_listas_desde_cache()
        _renderizar_portadas_galeria(data)

        try:
            page.update()
        except Exception:
            pass

    tarjeta_estilo = tarjeta(
        ft.Row(
            [
                ft.Column(
                    [
                        titulo_seccion("Tu estilo de contenido", ft.Icons.RECORD_VOICE_OVER),
                        subtitulo("La IA usa esto para escribir como vos en Shorts, títulos y miniaturas."),
                    ],
                    spacing=2,
                    tight=True,
                    expand=True,
                ),
                ft.Column(
                    [
                        ft.Row([bib_resumen_chips, btn_ayuda], spacing=8, tight=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                        bib_info_actualizado,
                    ],
                    spacing=2,
                    tight=True,
                    horizontal_alignment=ft.CrossAxisAlignment.END,
                ),
            ],
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            vertical_alignment=ft.CrossAxisAlignment.START,
            spacing=12,
        ),
        row_tonos,
        ft.Row([bib_mains, bib_muletillas, btn_bib_guardar], spacing=10, vertical_alignment=ft.CrossAxisAlignment.CENTER),
        panel_ayuda,
        padding=16,
    )

    vista_biblioteca = ft.Column(
        [
            ft.Container(
                padding=ft.Padding.only(right=12, bottom=16),
                content=ft.Column(
                    [
                        tarjeta_estilo,
                        ft.Row(botones_tabs_bib, spacing=8, wrap=True),
                        panel_tab_bib,
                    ],
                    spacing=12,
                    tight=True,
                ),
            ),
        ],
        scroll=ft.ScrollMode.ALWAYS,
        expand=True,
    )
    return vista_biblioteca, cargar_biblioteca_ui


__all__ = ["construir_vista_biblioteca"]
