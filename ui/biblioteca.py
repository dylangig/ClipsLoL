"""ui/biblioteca.py — Vista Biblioteca de Estilo (estética Hextech oscura: perfil de voz, ganchos, CTAs y referencias)."""

import threading

import flet as ft

from ui.tema import (
    BORDER,
    CYAN,
    GOLD,
    GREEN,
    MUTED,
    RED,
    SURFACE,
    SURFACE_ALT,
    TEXT,
    badge_estado,
    boton,
    campo,
    mostrar_toast,
    subtitulo,
    tarjeta,
    titulo_seccion,
)

_TONO_LABELS = {
    "mixto": "Mixto",
    "tryhard": "Tryhard",
    "humor": "Humor",
    "picante": "Picante",
}


def construir_vista_biblioteca(
    page,
    banco_estilo,
    log_fn,
    capturar_salida_fn,
    dispatch_ui_fn,
):
    """Construye y devuelve la tupla ``(vista_biblioteca, cargar_biblioteca_ui)``."""
    bib_tono = ft.Dropdown(
        label="Tono del canal",
        value="mixto",
        filled=True,
        fill_color=SURFACE_ALT,
        border={
            ft.ControlState.DEFAULT: ft.OutlineInputBorder(border_radius=10, side=ft.BorderSide(1, BORDER)),
            ft.ControlState.FOCUSED: ft.OutlineInputBorder(border_radius=10, side=ft.BorderSide(1.5, GOLD)),
        },
        text_size=13,
        label_style=ft.TextStyle(size=12, color=MUTED),
        options=[
            ft.DropdownOption(key="mixto", text="Mixto (equilibrado)"),
            ft.DropdownOption(key="tryhard", text="Tryhard / Competitivo"),
            ft.DropdownOption(key="humor", text="Humor / Reacción"),
            ft.DropdownOption(key="picante", text="Picante / Debate"),
        ],
        width=200,
    )
    bib_muletillas = campo(
        "Muletillas / expresiones propias",
        hint_text="Ej: amigo, qué locura, gap de top, ni me pegó...",
        expand=True,
    )
    bib_mains = campo(
        "Campeones main (separados por coma)",
        hint_text="Ej: Rumble, Jax, Zaahen, Ambessa, Aatrox",
        expand=True,
    )
    bib_canales_input = campo(
        "Canales referentes de YouTube (separados por coma)",
        hint_text="Ej: @Werlyb, @AloisNL, @Th3Antonio, @Makkro, @Aatreuslol",
        expand=True,
    )

    bib_resumen_chips = ft.Row(spacing=6, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER)
    bib_info_actualizado = ft.Text("", size=11, color=MUTED)
    bib_investigar_ring = ft.ProgressRing(width=14, height=14, stroke_width=2, color=CYAN, visible=False)
    bib_investigar_estado = ft.Text("", size=11.5, color=CYAN, visible=False)

    bib_gancho_cnt = ft.Text("0/34", size=11, weight=ft.FontWeight.W_600, color=MUTED)

    def _on_bib_gancho_change(e=None):
        n = len((bib_nuevo_gancho.value or "").strip())
        bib_gancho_cnt.value = f"{n}/34"
        bib_gancho_cnt.color = RED if n > 34 else MUTED
        try:
            page.update()
        except Exception:
            pass

    bib_nuevo_gancho = campo(
        "Nuevo gancho propio (<=34 chars)",
        hint_text="Ej: me divean a 1 de vida en top",
        expand=True,
        on_change=_on_bib_gancho_change,
    )
    bib_nuevo_cta = campo(
        "Nuevo CTA / pregunta de cierre",
        hint_text="Ej: ¿Adivinás el elo de este top?",
        expand=True,
    )
    bib_nueva_ref = campo(
        "Título o ejemplo de creador referente",
        hint_text="Ej: Asi juegan los masters de LAS",
        expand=True,
    )

    bib_lista_ganchos = ft.ListView(expand=True, spacing=6, padding=0)
    bib_lista_ctas = ft.ListView(expand=True, spacing=6, padding=0)
    bib_lista_refs = ft.ListView(expand=True, spacing=6, padding=0)

    bib_cnt_ganchos_host = ft.Container()
    bib_cnt_ctas_host = ft.Container()
    bib_cnt_refs_host = ft.Container()

    def _item_biblioteca(texto: str, on_delete) -> ft.Container:
        return ft.Container(
            bgcolor=SURFACE_ALT,
            border=ft.Border.all(1, ft.Colors.with_opacity(0.32, GOLD)),
            border_radius=9,
            padding=ft.Padding.symmetric(horizontal=10, vertical=6),
            content=ft.Row(
                [
                    ft.Container(
                        width=3,
                        height=18,
                        border_radius=2,
                        bgcolor=GOLD,
                    ),
                    ft.Text(
                        texto,
                        size=12,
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
                        style=ft.ButtonStyle(color={ft.ControlState.HOVERED: RED, ft.ControlState.DEFAULT: MUTED}),
                        tooltip="Eliminar",
                        on_click=lambda e, t=texto: on_delete(t),
                    ),
                ],
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

    def _item_investigado(texto: str) -> ft.Container:
        return ft.Container(
            bgcolor=ft.Colors.with_opacity(0.07, CYAN),
            border=ft.Border.all(1, ft.Colors.with_opacity(0.24, CYAN)),
            border_radius=9,
            padding=ft.Padding.symmetric(horizontal=10, vertical=7),
            content=ft.Row(
                [
                    ft.Icon(ft.Icons.AUTO_AWESOME, size=13, color=CYAN),
                    ft.Text(
                        texto,
                        size=11.5,
                        color="#B8C9DF",
                        expand=True,
                        max_lines=2,
                        overflow=ft.TextOverflow.ELLIPSIS,
                    ),
                ],
                spacing=7,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

    def _encabezado_grupo(titulo_grp: str, icono_grp, color_grp: str) -> ft.Container:
        return ft.Container(
            padding=ft.Padding.only(top=6, bottom=2, left=2),
            content=ft.Row(
                [
                    ft.Icon(icono_grp, size=13, color=color_grp),
                    ft.Text(titulo_grp, size=11, weight=ft.FontWeight.BOLD, color=color_grp),
                ],
                spacing=5,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

    def _estado_vacio_columna(icono, titulo_v: str, detalle: str) -> ft.Container:
        return ft.Container(
            padding=ft.Padding.symmetric(horizontal=12, vertical=24),
            alignment=ft.Alignment.CENTER,
            content=ft.Column(
                [
                    ft.Container(
                        width=38,
                        height=38,
                        border_radius=10,
                        bgcolor=ft.Colors.with_opacity(0.10, MUTED),
                        border=ft.Border.all(1, BORDER),
                        alignment=ft.Alignment.CENTER,
                        content=ft.Icon(icono, size=18, color=MUTED),
                    ),
                    ft.Text(titulo_v, size=12, weight=ft.FontWeight.W_600, color=MUTED, text_align=ft.TextAlign.CENTER),
                    ft.Text(detalle, size=11, color=ft.Colors.with_opacity(0.75, MUTED), text_align=ft.TextAlign.CENTER),
                ],
                spacing=5,
                tight=True,
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

    def _poblar_columna(
        list_view: ft.ListView,
        cnt_host: ft.Container,
        propios: list,
        investigados: list,
        on_delete,
        icono_vacio,
        titulo_vacio: str,
        detalle_vacio: str,
    ) -> None:
        list_view.controls.clear()
        n_p = len(propios)
        n_i = len(investigados)
        if n_p or n_i:
            cnt_host.content = ft.Row(
                [
                    *([badge_estado(f"{n_p} propios", GOLD)] if n_p else []),
                    *([badge_estado(f"{n_i} inv.", CYAN)] if n_i else []),
                ],
                spacing=4,
                tight=True,
            )
        else:
            cnt_host.content = badge_estado("0", MUTED)

        if not propios and not investigados:
            list_view.controls.append(_estado_vacio_columna(icono_vacio, titulo_vacio, detalle_vacio))
            return

        if propios:
            list_view.controls.append(_encabezado_grupo(f"Mis ejemplos ({n_p})", ft.Icons.STAR_ROUNDED, GOLD))
            for item in propios:
                list_view.controls.append(_item_biblioteca(item, on_delete))

        if investigados:
            list_view.controls.append(
                _encabezado_grupo(f"Patrones investigados ({n_i})", ft.Icons.TRAVEL_EXPLORE, CYAN)
            )
            for item in investigados:
                list_view.controls.append(_item_investigado(item))

    def cargar_biblioteca_ui(e=None) -> None:
        if banco_estilo is None:
            bib_info_actualizado.value = "Módulo banco_estilo no disponible."
            return
        try:
            data = banco_estilo.cargar_banco_estilo()
        except Exception as ex:
            bib_info_actualizado.value = f"Error leyendo banco_estilo.json: {ex}"
            return

        pv = data.get("perfil_voz") or {}
        tono_key = str(pv.get("tono") or "mixto")
        bib_tono.value = tono_key
        bib_muletillas.value = str(pv.get("muletillas") or "")
        bib_mains.value = ", ".join(pv.get("campeones_main") or [])
        bib_canales_input.value = ", ".join(data.get("canales") or [])
        act = str(data.get("actualizado") or "").strip()

        ej_u = data.get("ejemplos_usuario") or {}
        inv = data.get("investigados") or {}

        ganchos_u = ej_u.get("ganchos") or []
        ganchos_inv = inv.get("ganchos") or []
        ctas_u = ej_u.get("ctas") or []
        ctas_inv = inv.get("ctas") or []
        refs_u = ej_u.get("referencias") or []
        refs_inv = inv.get("titulos_referencia") or []

        tono_lbl = _TONO_LABELS.get(tono_key, tono_key.capitalize())
        total_propios = len(ganchos_u) + len(ctas_u) + len(refs_u)
        total_inv = len(ganchos_inv) + len(ctas_inv) + len(refs_inv)

        bib_resumen_chips.controls = [
            badge_estado(f"Tono: {tono_lbl}", GOLD, ft.Icons.RECORD_VOICE_OVER),
            badge_estado(f"{total_propios} propios", GREEN, ft.Icons.BOOKMARK_ADDED),
            badge_estado(f"{total_inv} investigados", CYAN, ft.Icons.TRAVEL_EXPLORE),
        ]
        bib_info_actualizado.value = f"Actualizado: {act or 'sin cambios'}"

        _poblar_columna(
            bib_lista_ganchos,
            bib_cnt_ganchos_host,
            ganchos_u,
            ganchos_inv,
            lambda t: (banco_estilo.eliminar_gancho_usuario(t), cargar_biblioteca_ui(), mostrar_toast("Gancho eliminado", page=page)),
            ft.Icons.AUTO_AWESOME,
            "Sin ganchos todavía",
            "Agregá ganchos cortos (≤34 chars) o investigá canales referentes.",
        )
        _poblar_columna(
            bib_lista_ctas,
            bib_cnt_ctas_host,
            ctas_u,
            ctas_inv,
            lambda t: (banco_estilo.eliminar_cta_usuario(t), cargar_biblioteca_ui(), mostrar_toast("CTA eliminado", page=page)),
            ft.Icons.FORUM,
            "Sin CTAs todavía",
            "Sumá preguntas o cierres para fomentar comentarios.",
        )
        _poblar_columna(
            bib_lista_refs,
            bib_cnt_refs_host,
            refs_u,
            refs_inv,
            lambda t: (banco_estilo.eliminar_referencia_usuario(t), cargar_biblioteca_ui(), mostrar_toast("Referencia eliminada", page=page)),
            ft.Icons.BOOKMARK,
            "Sin referencias todavía",
            "Guardá títulos exitosos de otros creadores como guía.",
        )

        try:
            page.update()
        except Exception:
            pass

    def _guardar_perfil_biblioteca(e=None) -> None:
        if banco_estilo is None:
            return
        try:
            banco_estilo.actualizar_perfil_voz(
                tono=bib_tono.value or "mixto",
                muletillas=bib_muletillas.value or "",
                campeones_main=bib_mains.value or "",
            )
            banco_estilo.actualizar_canales_referencia(bib_canales_input.value or "")
            cargar_biblioteca_ui()
            mostrar_toast("Perfil de voz y canales guardados", page=page)
        except Exception as ex:
            mostrar_toast(f"Error guardando perfil: {ex}", tipo="error", page=page)

    def _agregar_gancho_bib(e=None) -> None:
        val = (bib_nuevo_gancho.value or "").strip()
        if not val or banco_estilo is None:
            return
        banco_estilo.agregar_gancho_usuario(val)
        bib_nuevo_gancho.value = ""
        bib_gancho_cnt.value = "0/34"
        bib_gancho_cnt.color = MUTED
        cargar_biblioteca_ui()
        mostrar_toast("Gancho agregado a tu biblioteca", page=page)

    def _agregar_cta_bib(e=None) -> None:
        val = (bib_nuevo_cta.value or "").strip()
        if not val or banco_estilo is None:
            return
        banco_estilo.agregar_cta_usuario(val)
        bib_nuevo_cta.value = ""
        cargar_biblioteca_ui()
        mostrar_toast("CTA agregado a tu biblioteca", page=page)

    def _agregar_ref_bib(e=None) -> None:
        val = (bib_nueva_ref.value or "").strip()
        if not val or banco_estilo is None:
            return
        banco_estilo.agregar_referencia_usuario(val)
        bib_nueva_ref.value = ""
        cargar_biblioteca_ui()
        mostrar_toast("Referencia agregada a tu biblioteca", page=page)

    def _investigar_canales_bib_click(e=None) -> None:
        if banco_estilo is None:
            return
        canales_raw = (bib_canales_input.value or "").strip()
        canales_lst = [c.strip() for c in canales_raw.replace(";", ",").split(",") if c.strip()]
        if not canales_lst:
            mostrar_toast("Agregá al menos un canal de YouTube (ej. @AloisNL)", tipo="error", page=page)
            return
        btn_bib_investigar.disabled = True
        btn_bib_investigar.content = "Investigando..."
        btn_bib_guardar.disabled = True
        bib_investigar_ring.visible = True
        bib_investigar_estado.value = f"Analizando {len(canales_lst)} canal(es) con yt-dlp..."
        bib_investigar_estado.visible = True
        try:
            page.update()
        except Exception:
            pass

        def _worker():
            try:
                banco_estilo.actualizar_canales_referencia(canales_lst)
                with capturar_salida_fn(log_fn):
                    banco_estilo.investigar_canales_youtube(canales=canales_lst, max_por_canal=30)
                dispatch_ui_fn(lambda: (
                    cargar_biblioteca_ui(),
                    mostrar_toast("Canales investigados y patrones guardados", page=page),
                ))
            except Exception as ex:
                dispatch_ui_fn(lambda ex=ex: (
                    log_fn(f"[ERROR] Error investigando canales: {ex}"),
                    mostrar_toast(f"Error investigando canales: {ex}", tipo="error", page=page),
                ))
            finally:
                def _fin():
                    btn_bib_investigar.disabled = False
                    btn_bib_investigar.content = "Investigar canales (yt-dlp)"
                    btn_bib_guardar.disabled = False
                    bib_investigar_ring.visible = False
                    bib_investigar_estado.visible = False
                    try:
                        page.update()
                    except Exception:
                        pass
                dispatch_ui_fn(_fin)

        threading.Thread(target=_worker, daemon=True).start()

    btn_bib_guardar = boton(
        "Guardar perfil",
        icono=ft.Icons.SAVE,
        primario=True,
        on_click=_guardar_perfil_biblioteca,
    )
    btn_bib_investigar = boton(
        "Investigar canales (yt-dlp)",
        icono=ft.Icons.TRAVEL_EXPLORE,
        on_click=_investigar_canales_bib_click,
    )

    tarjeta_bib_perfil = tarjeta(
        ft.Row(
            [
                ft.Column(
                    [
                        titulo_seccion("Perfil de voz y canales referentes", ft.Icons.RECORD_VOICE_OVER),
                        subtitulo("Entrená tu estilo en App/banco_estilo.json. La IA usa estos ejemplos al generar ganchos, títulos y CTAs."),
                    ],
                    spacing=2,
                    tight=True,
                    expand=True,
                ),
                ft.Column(
                    [
                        bib_resumen_chips,
                        bib_info_actualizado,
                    ],
                    spacing=4,
                    tight=True,
                    horizontal_alignment=ft.CrossAxisAlignment.END,
                ),
            ],
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            vertical_alignment=ft.CrossAxisAlignment.START,
            spacing=12,
        ),
        ft.Row([bib_tono, bib_mains, bib_muletillas], spacing=10),
        ft.Row(
            [
                bib_canales_input,
                btn_bib_guardar,
                btn_bib_investigar,
            ],
            spacing=8,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        ft.Row(
            [bib_investigar_ring, bib_investigar_estado],
            spacing=8,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        padding=14,
    )

    def _columna_lista_bib(titulo_txt, icono_col, campo_in, on_add, list_view, cnt_host) -> ft.Container:
        return ft.Container(
            expand=True,
            bgcolor=SURFACE,
            border=ft.Border.all(1, BORDER),
            border_radius=12,
            padding=12,
            content=ft.Column(
                [
                    ft.Row(
                        [
                            titulo_seccion(titulo_txt, icono_col),
                            cnt_host,
                        ],
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Row(
                        [
                            campo_in,
                            *(
                                [
                                    ft.Container(
                                        bgcolor=SURFACE_ALT,
                                        border=ft.Border.all(1, BORDER),
                                        border_radius=6,
                                        padding=ft.Padding.symmetric(horizontal=6, vertical=3),
                                        content=bib_gancho_cnt,
                                    )
                                ]
                                if campo_in is bib_nuevo_gancho
                                else []
                            ),
                            ft.IconButton(
                                icon=ft.Icons.ADD_CIRCLE,
                                icon_size=24,
                                icon_color=GOLD,
                                tooltip="Agregar",
                                on_click=on_add,
                            ),
                        ],
                        spacing=6,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Divider(height=1, color=BORDER),
                    list_view,
                ],
                spacing=8,
                expand=True,
            ),
        )

    vista_biblioteca = ft.Column(
        [
            tarjeta_bib_perfil,
            ft.Row(
                [
                    _columna_lista_bib(
                        "Mis ganchos",
                        ft.Icons.AUTO_AWESOME,
                        bib_nuevo_gancho,
                        _agregar_gancho_bib,
                        bib_lista_ganchos,
                        bib_cnt_ganchos_host,
                    ),
                    _columna_lista_bib(
                        "Mis CTAs / preguntas",
                        ft.Icons.FORUM,
                        bib_nuevo_cta,
                        _agregar_cta_bib,
                        bib_lista_ctas,
                        bib_cnt_ctas_host,
                    ),
                    _columna_lista_bib(
                        "Referencias / títulos",
                        ft.Icons.BOOKMARK,
                        bib_nueva_ref,
                        _agregar_ref_bib,
                        bib_lista_refs,
                        bib_cnt_refs_host,
                    ),
                ],
                spacing=12,
                expand=True,
            ),
        ],
        spacing=12,
        expand=True,
    )
    return vista_biblioteca, cargar_biblioteca_ui


__all__ = ["construir_vista_biblioteca"]
