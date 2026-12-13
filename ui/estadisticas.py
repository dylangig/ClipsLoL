"""ui/estadisticas.py — Vista Estadísticas (métricas de YouTube y acceso a TikTok Analytics)."""

import threading
import time

import flet as ft

from ui.tema import (
    BORDER,
    CYAN,
    GOLD,
    GREEN,
    MUTED,
    RED,
    SURFACE,
    TEXT,
    boton,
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
        k: ft.Text("--", size=24, weight=ft.FontWeight.BOLD, color=GOLD)
        for k in ("vistas", "likes", "comentarios", "videos")
    }
    est_estado = ft.Text("Pulsá 'Actualizar métricas' para consultar YouTube.", size=12, color=MUTED)
    est_lista = ft.ListView(expand=True, spacing=4, padding=0)

    def _tarjeta_stat(titulo: str, clave: str) -> ft.Container:
        return ft.Container(
            expand=True,
            bgcolor=SURFACE,
            border=ft.Border.all(1, BORDER),
            border_radius=12,
            padding=ft.Padding.symmetric(horizontal=14, vertical=12),
            content=ft.Column([ft.Text(titulo, size=12, color=MUTED), est_valores[clave]], spacing=4, tight=True),
        )

    def _num(n) -> str:
        return f"{int(n):,}".replace(",", ".")

    def _mostrar_estadisticas(data: dict) -> None:
        tot = data.get("totales", {})
        for k in est_valores:
            est_valores[k].value = _num(tot.get(k, 0))
        est_lista.controls.clear()
        est_lista.controls.append(ft.Row(
            [ft.Text("Clip", size=11, color=MUTED, expand=True),
             ft.Text("Fecha", size=11, color=MUTED, width=80),
             ft.Text("Vistas", size=11, color=MUTED, width=70),
             ft.Text("Likes", size=11, color=MUTED, width=60),
             ft.Container(width=40)],
        ))
        for v in data.get("videos", []):
            est_lista.controls.append(ft.Container(
                bgcolor=SURFACE, border_radius=8, padding=ft.Padding.symmetric(horizontal=10, vertical=2),
                content=ft.Row(
                    [ft.Text(v["titulo"] or v["id"], size=12, color=TEXT, expand=True, max_lines=1,
                             overflow=ft.TextOverflow.ELLIPSIS),
                     ft.Text(v["fecha"], size=12, color=MUTED, width=80),
                     ft.Text(_num(v["vistas"]), size=12, color=TEXT, width=70),
                     ft.Text(_num(v["likes"]), size=12, color=TEXT, width=60),
                     ft.IconButton(icon=ft.Icons.OPEN_IN_NEW, icon_size=16, icon_color=CYAN, width=40,
                                   tooltip="Abrir Short", on_click=lambda ev, u=v["url"]: abrir_url_fn(u))],
                    spacing=4,
                ),
            ))
        est_estado.value = f"Actualizado {time.strftime('%H:%M:%S')} · {tot.get('videos', 0)} videos."
        est_estado.color = GREEN
        btn_est_actualizar.disabled = False
        page.update()

    def _error_estadisticas(msg: str) -> None:
        est_estado.value = f"No se pudieron obtener las métricas: {msg}"
        est_estado.color = RED
        btn_est_actualizar.disabled = False
        page.update()

    def actualizar_estadisticas(e=None) -> None:
        if publicador is None or not hasattr(publicador, "obtener_estadisticas_youtube"):
            _error_estadisticas("módulo publicador no disponible")
            return
        btn_est_actualizar.disabled = True
        est_estado.value = "Consultando YouTube..."
        est_estado.color = MUTED
        page.update()

        def _worker():
            try:
                reg = cargar_registro_fn(reconciliar=False)
                data = publicador.obtener_estadisticas_youtube(reg)
                dispatch_ui_fn(lambda: _mostrar_estadisticas(data))
            except Exception as ex:
                msg = str(ex)
                dispatch_ui_fn(lambda: _error_estadisticas(msg))

        threading.Thread(target=_worker, daemon=True).start()

    btn_est_actualizar = boton("Actualizar métricas", icono=ft.Icons.REFRESH, primario=True,
                               on_click=actualizar_estadisticas)
    vista_estadisticas = ft.Column(
        [
            ft.Row(
                [
                    ft.Row([btn_est_actualizar, est_estado], spacing=12),
                    boton("Abrir TikTok Studio Analytics", icono=ft.Icons.INSIGHTS,
                          on_click=lambda e: abrir_url_fn(TIKTOK_ANALYTICS_URL)),
                ],
                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            ),
            ft.Row(
                [
                    _tarjeta_stat("Vistas totales (YouTube)", "vistas"),
                    _tarjeta_stat("Me gusta", "likes"),
                    _tarjeta_stat("Comentarios", "comentarios"),
                    _tarjeta_stat("Videos publicados", "videos"),
                ],
                spacing=10,
            ),
            ft.Container(content=est_lista, expand=True),
        ],
        spacing=12,
        expand=True,
    )
    return vista_estadisticas


__all__ = ["TIKTOK_ANALYTICS_URL", "construir_vista_estadisticas"]
