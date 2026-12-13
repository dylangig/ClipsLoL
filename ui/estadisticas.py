"""ui/estadisticas.py — Vista Estadísticas (dashboard Hextech de métricas YouTube y TikTok Analytics)."""

import threading
import time

import flet as ft

try:
    import banco_estilo as _banco_estilo
except Exception:
    _banco_estilo = None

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
    boton,
    titulo_seccion,
)

TIKTOK_ANALYTICS_URL = "https://www.tiktok.com/tiktokstudio/analytics"


def construir_vista_estadisticas(
    page,
    publicador,
    cargar_registro_fn,
    dispatch_ui_fn,
    abrir_url_fn,
) -> ft.Column:
    """Construye y devuelve la vista de Estadísticas."""
    est_valores = {
        "vistas": ft.Text("--", size=26, weight=ft.FontWeight.BOLD, color=TEXT),
        "likes": ft.Text("--", size=26, weight=ft.FontWeight.BOLD, color=TEXT),
        "comentarios": ft.Text("--", size=26, weight=ft.FontWeight.BOLD, color=TEXT),
        "videos": ft.Text("--", size=26, weight=ft.FontWeight.BOLD, color=TEXT),
    }
    est_subtitulos = {
        "vistas": ft.Text("Promedio por video", size=11.5, color=MUTED),
        "likes": ft.Text("% de likes sobre vistas", size=11.5, color=MUTED),
        "comentarios": ft.Text("Promedio por video", size=11.5, color=MUTED),
        "videos": ft.Text("YouTube Shorts", size=11.5, color=MUTED),
    }
    est_estado = ft.Text(
        "Pulsá 'Actualizar métricas' para consultar YouTube.",
        size=12,
        color=MUTED,
    )
    est_lista = ft.ListView(expand=True, spacing=6, padding=0)
    estado_cache = {"data": None, "orden": "recientes"}

    def _num(n) -> str:
        try:
            return f"{int(n):,}".replace(",", ".")
        except (TypeError, ValueError):
            return "0"

    def _tarjeta_kpi(titulo: str, clave: str, icono, color_acento: str) -> ft.Container:
        chip_icono = ft.Container(
            width=36,
            height=36,
            border_radius=10,
            bgcolor=ft.Colors.with_opacity(0.14, color_acento),
            border=ft.Border.all(1, ft.Colors.with_opacity(0.32, color_acento)),
            alignment=ft.Alignment.CENTER,
            content=ft.Icon(icono, size=18, color=color_acento),
        )
        return ft.Container(
            expand=True,
            bgcolor=SURFACE,
            border=ft.Border.all(1, BORDER),
            border_radius=12,
            padding=ft.Padding.symmetric(horizontal=14, vertical=12),
            content=ft.Column(
                [
                    ft.Row(
                        [
                            ft.Text(titulo, size=12, color=MUTED, weight=ft.FontWeight.W_500, expand=True),
                            chip_icono,
                        ],
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    est_valores[clave],
                    est_subtitulos[clave],
                ],
                spacing=6,
                tight=True,
            ),
        )

    def _construir_estado_vacio(titulo_vacio: str, descripcion: str) -> ft.Container:
        return ft.Container(
            expand=True,
            bgcolor=SURFACE,
            border=ft.Border.all(1, BORDER),
            border_radius=12,
            padding=32,
            alignment=ft.Alignment.CENTER,
            content=ft.Column(
                [
                    ft.Container(
                        width=56,
                        height=56,
                        border_radius=16,
                        bgcolor=ft.Colors.with_opacity(0.12, GOLD),
                        border=ft.Border.all(1, ft.Colors.with_opacity(0.35, GOLD)),
                        alignment=ft.Alignment.CENTER,
                        content=ft.Icon(ft.Icons.INSIGHTS, size=28, color=GOLD),
                    ),
                    ft.Text(
                        titulo_vacio,
                        size=15,
                        weight=ft.FontWeight.BOLD,
                        color=TEXT,
                        text_align=ft.TextAlign.CENTER,
                    ),
                    ft.Text(
                        descripcion,
                        size=12,
                        color=MUTED,
                        text_align=ft.TextAlign.CENTER,
                        width=420,
                    ),
                    ft.Container(height=4),
                    boton(
                        "Consultar métricas ahora",
                        icono=ft.Icons.REFRESH,
                        primario=True,
                        on_click=actualizar_estadisticas,
                    ),
                ],
                spacing=8,
                tight=True,
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

    def _ordenar_videos(videos: list[dict], criterio: str) -> list[dict]:
        lista = list(videos or [])
        if criterio == "vistas":
            lista.sort(key=lambda v: int(v.get("vistas") or 0), reverse=True)
        elif criterio == "likes":
            lista.sort(key=lambda v: int(v.get("likes") or 0), reverse=True)
        return lista

    def _fila_video(v: dict, max_vistas: int, es_top: bool) -> ft.Container:
        vistas = int(v.get("vistas") or 0)
        likes = int(v.get("likes") or 0)
        ratio = (vistas / max_vistas) if max_vistas > 0 else 0.0
        ratio = max(0.0, min(1.0, ratio))
        color_barra = GOLD if es_top else CYAN

        fila_ref = ft.Container(
            bgcolor=SURFACE,
            border=ft.Border.all(1, BORDER),
            border_radius=10,
            padding=ft.Padding.symmetric(horizontal=12, vertical=8),
            content=ft.Row(
                [
                    ft.Column(
                        [
                            ft.Text(
                                v.get("titulo") or v.get("id") or "Sin título",
                                size=12.5,
                                weight=ft.FontWeight.W_600 if es_top else ft.FontWeight.W_500,
                                color=TEXT,
                                max_lines=1,
                                overflow=ft.TextOverflow.ELLIPSIS,
                            ),
                            ft.ProgressBar(
                                value=ratio,
                                height=4,
                                color=color_barra,
                                bgcolor=SURFACE_ALT,
                                border_radius=2,
                            ),
                        ],
                        spacing=5,
                        expand=True,
                        tight=True,
                    ),
                    ft.Text(
                        str(v.get("fecha") or "--"),
                        size=12,
                        color=MUTED,
                        width=90,
                        text_align=ft.TextAlign.CENTER,
                    ),
                    ft.Text(
                        _num(vistas),
                        size=12.5,
                        weight=ft.FontWeight.BOLD if es_top else ft.FontWeight.W_600,
                        color=GOLD if es_top else TEXT,
                        width=95,
                        text_align=ft.TextAlign.RIGHT,
                    ),
                    ft.Text(
                        _num(likes),
                        size=12,
                        weight=ft.FontWeight.W_500,
                        color=CYAN,
                        width=75,
                        text_align=ft.TextAlign.RIGHT,
                    ),
                    ft.Container(
                        width=48,
                        alignment=ft.Alignment.CENTER,
                        content=ft.IconButton(
                            icon=ft.Icons.OPEN_IN_NEW,
                            icon_size=16,
                            icon_color=CYAN,
                            tooltip="Abrir Short",
                            on_click=lambda ev, u=v.get("url", ""): abrir_url_fn(u),
                        ),
                    ),
                ],
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

        def _on_hover(ev):
            encima = str(getattr(ev, "data", "")).lower() == "true"
            fila_ref.bgcolor = SURFACE_ALT if encima else SURFACE
            fila_ref.border = ft.Border.all(
                1,
                ft.Colors.with_opacity(0.45, GOLD) if encima else BORDER,
            )
            try:
                fila_ref.update()
            except Exception:
                pass

        fila_ref.on_hover = _on_hover
        return fila_ref

    encabezado_tabla = ft.Container(
        bgcolor=SURFACE_ALT,
        border=ft.Border.all(1, BORDER),
        border_radius=10,
        padding=ft.Padding.symmetric(horizontal=12, vertical=8),
        content=ft.Row(
            [
                ft.Text("Clip", size=11.5, weight=ft.FontWeight.BOLD, color=MUTED, expand=True),
                ft.Text("Fecha", size=11.5, weight=ft.FontWeight.BOLD, color=MUTED, width=90, text_align=ft.TextAlign.CENTER),
                ft.Text("Vistas", size=11.5, weight=ft.FontWeight.BOLD, color=MUTED, width=95, text_align=ft.TextAlign.RIGHT),
                ft.Text("Likes", size=11.5, weight=ft.FontWeight.BOLD, color=MUTED, width=75, text_align=ft.TextAlign.RIGHT),
                ft.Text("Abrir", size=11.5, weight=ft.FontWeight.BOLD, color=MUTED, width=48, text_align=ft.TextAlign.CENTER),
            ],
            spacing=8,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
    )

    tabla_bloque = ft.Column(
        [encabezado_tabla, est_lista],
        spacing=8,
        expand=True,
    )
    contenido_tabla_host = ft.Container(expand=True)

    def _renderizar_tabla() -> None:
        data = estado_cache.get("data")
        if data is None:
            contenido_tabla_host.content = _construir_estado_vacio(
                "Todavía no consultaste tus métricas",
                "Conectá con YouTube para ver el rendimiento de tus Shorts, comparar vistas y detectar tus mejores jugadas.",
            )
            return

        videos = data.get("videos") or []
        if not videos:
            contenido_tabla_host.content = _construir_estado_vacio(
                "No se encontraron Shorts publicados",
                "Cuando publiques clips en YouTube desde el Publicador, sus estadísticas van a aparecer automáticamente acá.",
            )
            return

        ordenados = _ordenar_videos(videos, estado_cache.get("orden", "recientes"))
        max_vistas = max((int(v.get("vistas") or 0) for v in ordenados), default=0)
        est_lista.controls.clear()
        for v in ordenados:
            es_top = max_vistas > 0 and int(v.get("vistas") or 0) == max_vistas
            est_lista.controls.append(_fila_video(v, max_vistas, es_top))
        contenido_tabla_host.content = tabla_bloque

    def _mostrar_estadisticas(data: dict) -> None:
        estado_cache["data"] = data or {}
        tot = (data or {}).get("totales", {})
        vistas_tot = int(tot.get("vistas") or 0)
        likes_tot = int(tot.get("likes") or 0)
        comentarios_tot = int(tot.get("comentarios") or 0)
        videos_tot = int(tot.get("videos") or 0)

        for k in est_valores:
            est_valores[k].value = _num(tot.get(k, 0))

        prom_vistas = round(vistas_tot / videos_tot) if videos_tot > 0 else 0
        pct_likes = (likes_tot / vistas_tot * 100.0) if vistas_tot > 0 else 0.0
        prom_com = round(comentarios_tot / videos_tot, 1) if videos_tot > 0 else 0.0
        max_v = max((int(v.get("vistas") or 0) for v in ((data or {}).get("videos") or [])), default=0)

        est_subtitulos["vistas"].value = f"Prom. {_num(prom_vistas)} / video"
        est_subtitulos["likes"].value = f"{pct_likes:.1f}% de vistas"
        est_subtitulos["comentarios"].value = f"Prom. {prom_com:.1f} / video"
        est_subtitulos["videos"].value = f"Top: {_num(max_v)} vistas" if max_v > 0 else "YouTube Shorts"

        _renderizar_tabla()
        n_sync = 0
        if _banco_estilo is not None and hasattr(_banco_estilo, "sincronizar_top_shorts_propios"):
            try:
                top_sync = _banco_estilo.sincronizar_top_shorts_propios((data or {}).get("videos") or [])
                n_sync = len(top_sync or [])
            except Exception:
                n_sync = 0
        sufijo_sync = f" · Top {n_sync} aprendidos en Biblioteca" if n_sync else ""
        est_estado.value = f"Actualizado {time.strftime('%H:%M:%S')} · {videos_tot} videos{sufijo_sync}."
        est_estado.color = GREEN
        btn_est_actualizar.disabled = False
        try:
            page.update()
        except Exception:
            pass

    def _error_estadisticas(msg: str) -> None:
        est_estado.value = f"No se pudieron obtener las métricas: {msg}"
        est_estado.color = RED
        btn_est_actualizar.disabled = False
        try:
            page.update()
        except Exception:
            pass

    def actualizar_estadisticas(e=None) -> None:
        if publicador is None or not hasattr(publicador, "obtener_estadisticas_youtube"):
            _error_estadisticas("módulo publicador no disponible")
            return
        btn_est_actualizar.disabled = True
        est_estado.value = "Consultando YouTube..."
        est_estado.color = MUTED
        try:
            page.update()
        except Exception:
            pass

        def _worker():
            try:
                reg = cargar_registro_fn(reconciliar=False)
                data = publicador.obtener_estadisticas_youtube(reg)
                dispatch_ui_fn(lambda: _mostrar_estadisticas(data))
            except Exception as ex:
                msg = str(ex)
                dispatch_ui_fn(lambda: _error_estadisticas(msg))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_orden_change(e=None) -> None:
        val = None
        if e is not None:
            val = getattr(e, "data", None) or getattr(getattr(e, "control", None), "value", None)
        estado_cache["orden"] = str(val or orden_dropdown.value or "recientes")
        _renderizar_tabla()
        try:
            page.update()
        except Exception:
            pass

    orden_dropdown = ft.Dropdown(
        value="recientes",
        width=160,
        height=40,
        dense=True,
        filled=True,
        fill_color=SURFACE_ALT,
        border={
            ft.ControlState.DEFAULT: ft.OutlineInputBorder(border_radius=10, side=ft.BorderSide(1, BORDER)),
            ft.ControlState.FOCUSED: ft.OutlineInputBorder(border_radius=10, side=ft.BorderSide(1.5, GOLD)),
        },
        text_size=12,
        options=[
            ft.DropdownOption(key="recientes", text="Más recientes"),
            ft.DropdownOption(key="vistas", text="Más vistos"),
            ft.DropdownOption(key="likes", text="Más likes"),
        ],
        on_select=_on_orden_change,
    )

    btn_est_actualizar = boton(
        "Actualizar métricas",
        icono=ft.Icons.REFRESH,
        primario=True,
        on_click=actualizar_estadisticas,
    )
    btn_tiktok_studio = boton(
        "TikTok Studio",
        icono=ft.Icons.INSIGHTS,
        on_click=lambda e: abrir_url_fn(TIKTOK_ANALYTICS_URL),
    )

    # Inicializar estado vacío
    _renderizar_tabla()

    cabecera = ft.Row(
        [
            ft.Column(
                [
                    titulo_seccion("Métricas del canal", ft.Icons.BAR_CHART),
                    est_estado,
                ],
                spacing=3,
                tight=True,
            ),
            ft.Row(
                [
                    orden_dropdown,
                    btn_tiktok_studio,
                    btn_est_actualizar,
                ],
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        ],
        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
    )

    fila_kpis = ft.Row(
        [
            _tarjeta_kpi("Vistas totales", "vistas", ft.Icons.VISIBILITY, GOLD),
            _tarjeta_kpi("Me gusta", "likes", ft.Icons.THUMB_UP, CYAN),
            _tarjeta_kpi("Comentarios", "comentarios", ft.Icons.CHAT_BUBBLE_OUTLINE, GREEN),
            _tarjeta_kpi("Videos publicados", "videos", ft.Icons.SMART_DISPLAY, GOLD),
        ],
        spacing=10,
    )

    vista_estadisticas = ft.Column(
        [
            cabecera,
            fila_kpis,
            contenido_tabla_host,
        ],
        spacing=14,
        expand=True,
    )
    return vista_estadisticas


__all__ = ["TIKTOK_ANALYTICS_URL", "construir_vista_estadisticas"]
