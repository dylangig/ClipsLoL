"""ui/biblioteca.py — Vista Biblioteca de Estilo (perfil de voz, ganchos, CTAs y referencias)."""

import threading

import flet as ft

from ui.tema import (
    BORDER,
    CYAN,
    GOLD,
    MUTED,
    RED,
    SURFACE,
    SURFACE_ALT,
    TEXT,
    boton,
    campo,
    mostrar_toast,
    subtitulo,
    tarjeta,
    titulo_seccion,
)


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
        width=210,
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
    bib_info_actualizado = ft.Text("", size=11.5, color=MUTED)

    bib_gancho_cnt = ft.Text("0/34", size=11, color=MUTED)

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
    bib_nuevo_cta = campo("Nuevo CTA / pregunta de cierre", hint_text="Ej: ¿Adivinás el elo de este top?", expand=True)
    bib_nueva_ref = campo("Título o ejemplo de creador referente", hint_text="Ej: Asi juegan los masters de LAS", expand=True)

    bib_lista_ganchos = ft.ListView(expand=True, spacing=4, padding=0)
    bib_lista_ctas = ft.ListView(expand=True, spacing=4, padding=0)
    bib_lista_refs = ft.ListView(expand=True, spacing=4, padding=0)

    def _item_biblioteca(texto: str, on_delete) -> ft.Container:
        return ft.Container(
            bgcolor=SURFACE_ALT,
            border=ft.Border.all(1, BORDER),
            border_radius=8,
            padding=ft.Padding.symmetric(horizontal=10, vertical=4),
            content=ft.Row(
                [
                    ft.Text(texto, size=12, color=TEXT, expand=True, max_lines=2, overflow=ft.TextOverflow.ELLIPSIS),
                    ft.IconButton(
                        icon=ft.Icons.DELETE_OUTLINE,
                        icon_size=16,
                        width=28,
                        height=28,
                        icon_color=RED,
                        tooltip="Eliminar",
                        on_click=lambda e, t=texto: on_delete(t),
                    ),
                ],
                spacing=6,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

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
        bib_tono.value = str(pv.get("tono") or "mixto")
        bib_muletillas.value = str(pv.get("muletillas") or "")
        bib_mains.value = ", ".join(pv.get("campeones_main") or [])
        bib_canales_input.value = ", ".join(data.get("canales") or [])
        act = str(data.get("actualizado") or "").strip()
        n_inv_g = len((data.get("investigados") or {}).get("ganchos") or [])
        n_inv_c = len((data.get("investigados") or {}).get("ctas") or [])
        bib_info_actualizado.value = (
            f"Última actualización: {act or 'sin cambios'} · Investigados: {n_inv_g} ganchos / {n_inv_c} CTAs"
        )

        ej_u = data.get("ejemplos_usuario") or {}
        inv = data.get("investigados") or {}

        def _item_investigado(texto: str) -> ft.Container:
            return ft.Container(
                bgcolor=ft.Colors.with_opacity(0.06, CYAN),
                border=ft.Border.all(1, ft.Colors.with_opacity(0.22, CYAN)),
                border_radius=8,
                padding=ft.Padding.symmetric(horizontal=10, vertical=6),
                content=ft.Text(texto, size=11.5, color=MUTED, max_lines=2, overflow=ft.TextOverflow.ELLIPSIS),
            )

        bib_lista_ganchos.controls.clear()
        ganchos_u = ej_u.get("ganchos") or []
        ganchos_inv = inv.get("ganchos") or []
        if not ganchos_u and not ganchos_inv:
            bib_lista_ganchos.controls.append(ft.Text("Sin ganchos todavía.", size=11.5, color=MUTED, italic=True))
        else:
            for g in ganchos_u:
                bib_lista_ganchos.controls.append(
                    _item_biblioteca(g, lambda t: (banco_estilo.eliminar_gancho_usuario(t), cargar_biblioteca_ui(), mostrar_toast("Gancho eliminado", page=page)))
                )
            if ganchos_inv:
                bib_lista_ganchos.controls.append(
                    ft.Container(
                        padding=ft.Padding.only(top=6, bottom=2),
                        content=ft.Text(f"Investigados ({len(ganchos_inv)})", size=11, weight=ft.FontWeight.BOLD, color=CYAN),
                    )
                )
                for g in ganchos_inv:
                    bib_lista_ganchos.controls.append(_item_investigado(g))

        bib_lista_ctas.controls.clear()
        ctas_u = ej_u.get("ctas") or []
        ctas_inv = inv.get("ctas") or []
        if not ctas_u and not ctas_inv:
            bib_lista_ctas.controls.append(ft.Text("Sin CTAs todavía.", size=11.5, color=MUTED, italic=True))
        else:
            for c in ctas_u:
                bib_lista_ctas.controls.append(
                    _item_biblioteca(c, lambda t: (banco_estilo.eliminar_cta_usuario(t), cargar_biblioteca_ui(), mostrar_toast("CTA eliminado", page=page)))
                )
            if ctas_inv:
                bib_lista_ctas.controls.append(
                    ft.Container(
                        padding=ft.Padding.only(top=6, bottom=2),
                        content=ft.Text(f"Investigados ({len(ctas_inv)})", size=11, weight=ft.FontWeight.BOLD, color=CYAN),
                    )
                )
                for c in ctas_inv:
                    bib_lista_ctas.controls.append(_item_investigado(c))

        bib_lista_refs.controls.clear()
        refs_u = ej_u.get("referencias") or []
        refs_inv = inv.get("titulos_referencia") or []
        if not refs_u and not refs_inv:
            bib_lista_refs.controls.append(ft.Text("Sin referencias todavía.", size=11.5, color=MUTED, italic=True))
        else:
            for r in refs_u:
                bib_lista_refs.controls.append(
                    _item_biblioteca(r, lambda t: (banco_estilo.eliminar_referencia_usuario(t), cargar_biblioteca_ui(), mostrar_toast("Referencia eliminada", page=page)))
                )
            if refs_inv:
                bib_lista_refs.controls.append(
                    ft.Container(
                        padding=ft.Padding.only(top=6, bottom=2),
                        content=ft.Text(f"Investigados ({len(refs_inv)})", size=11, weight=ft.FontWeight.BOLD, color=CYAN),
                    )
                )
                for r in refs_inv:
                    bib_lista_refs.controls.append(_item_investigado(r))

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
        page.update()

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
                    try:
                        page.update()
                    except Exception:
                        pass
                dispatch_ui_fn(_fin)

        threading.Thread(target=_worker, daemon=True).start()

    btn_bib_investigar = boton(
        "Investigar canales (yt-dlp)",
        icono=ft.Icons.TRAVEL_EXPLORE,
        on_click=_investigar_canales_bib_click,
    )

    tarjeta_bib_perfil = tarjeta(
        ft.Row(
            [
                titulo_seccion("Perfil de voz y canales referentes", ft.Icons.RECORD_VOICE_OVER),
                bib_info_actualizado,
            ],
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
        ),
        subtitulo("Cada tester entrena su propio estilo en App/banco_estilo.json. La IA usa estos ejemplos al generar ganchos, títulos y CTAs."),
        ft.Row([bib_tono, bib_mains], spacing=10),
        bib_muletillas,
        ft.Row(
            [
                bib_canales_input,
                boton("Guardar perfil", icono=ft.Icons.SAVE, primario=True, on_click=_guardar_perfil_biblioteca),
                btn_bib_investigar,
            ],
            spacing=8,
        ),
        padding=14,
    )

    def _columna_lista_bib(titulo_txt, icono_col, campo_in, on_add, list_view) -> ft.Container:
        return ft.Container(
            expand=True,
            bgcolor=SURFACE,
            border=ft.Border.all(1, BORDER),
            border_radius=12,
            padding=12,
            content=ft.Column(
                [
                    titulo_seccion(titulo_txt, icono_col),
                    ft.Row(
                        [
                            campo_in,
                            *([bib_gancho_cnt] if campo_in is bib_nuevo_gancho else []),
                            ft.IconButton(
                                icon=ft.Icons.ADD_CIRCLE,
                                icon_size=22,
                                icon_color=GOLD,
                                tooltip="Agregar",
                                on_click=on_add,
                            ),
                        ],
                        spacing=4,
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
                    _columna_lista_bib("Mis ganchos", ft.Icons.AUTO_AWESOME, bib_nuevo_gancho, _agregar_gancho_bib, bib_lista_ganchos),
                    _columna_lista_bib("Mis CTAs / preguntas", ft.Icons.FORUM, bib_nuevo_cta, _agregar_cta_bib, bib_lista_ctas),
                    _columna_lista_bib("Referencias / títulos", ft.Icons.BOOKMARK, bib_nueva_ref, _agregar_ref_bib, bib_lista_refs),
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
