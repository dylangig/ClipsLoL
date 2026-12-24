"""ui/tema.py — Paleta de colores y componentes reutilizables de la GUI."""

import sys

import flet as ft

# ------------------------------------------------------------------ Paleta (Klyp — Deep Indigo)
BG = "#0A0A0F"
SURFACE = "#111118"
SURFACE_ALT = "#181821"
CONSOLA_BG = "#07070B"
BORDER = "#25252F"
ACCENT = "#5B5BD6"
ACCENT_HOVER = "#6C6CE0"
ACCENT_SOFT = "#B1A9FF"
PRIMARY_BTN_BG = "#5B5BD6"
PRIMARY_BTN_TEXT = "#FFFFFF"
GOLD = ACCENT  # Alias retrocompatible usado en todas las vistas
CYAN = "#9D9DAD"
TEXT = "#EDEDF2"
MUTED = "#9D9DAD"
GREEN = "#4CC38A"
RED = "#F2555A"
AMBER = "#E8A33D"


def _resolver_page(page=None):
    """Obtiene la instancia activa de ft.Page si no se pasó explícitamente."""
    if page is not None:
        return page
    p = globals().get("PAGE") or globals().get("_PAGE")
    if p is not None:
        return p
    for mod_name in ("gui", "__main__"):
        mod = sys.modules.get(mod_name)
        if mod is not None:
            p = getattr(mod, "PAGE", None) or getattr(mod, "_PAGE", None)
            if p is not None:
                return p
    return None


# ------------------------------------------------------------------ Componentes
def campo(label: str, **kwargs) -> ft.TextField:
    normal = ft.OutlineInputBorder(border_radius=10, side=ft.BorderSide(1, BORDER))
    enfocado = ft.OutlineInputBorder(border_radius=10, side=ft.BorderSide(1.5, GOLD))
    return ft.TextField(
        label=label,
        dense=True,
        height=40,
        filled=True,
        fill_color=SURFACE_ALT,
        border={ft.ControlState.DEFAULT: normal, ft.ControlState.FOCUSED: enfocado},
        text_size=13,
        label_style=ft.TextStyle(size=12, color=MUTED),
        content_padding=ft.Padding.symmetric(horizontal=14, vertical=8),
        **kwargs,
    )


def boton(texto: str, icono=None, primario: bool = False, **kwargs) -> ft.Button:
    icon_col = kwargs.pop("icon_color", PRIMARY_BTN_TEXT if primario else MUTED)
    return ft.Button(
        content=texto,
        icon=icono,
        icon_color=icon_col,
        bgcolor=PRIMARY_BTN_BG if primario else SURFACE_ALT,
        color=PRIMARY_BTN_TEXT if primario else TEXT,
        style=ft.ButtonStyle(
            shape=ft.RoundedRectangleBorder(radius=10),
            side=None if primario else ft.BorderSide(1, BORDER),
            elevation=0,
            padding=ft.Padding.symmetric(horizontal=16, vertical=11),
        ),
        **kwargs,
    )


def tarjeta(*contenido: ft.Control, padding: int = 18, max_width: int | None = None) -> ft.Container:
    return ft.Container(
        bgcolor=SURFACE,
        border=ft.Border.all(1, BORDER),
        border_radius=14,
        padding=padding,
        max_width=max_width,
        content=ft.Column(list(contenido), spacing=12, tight=True),
    )


def badge_estado(texto: str, color: str, icono=None) -> ft.Container:
    items: list[ft.Control] = []
    if icono is not None:
        items.append(ft.Icon(icono, size=16, color=color))
    items.append(ft.Text(texto, size=11, weight=ft.FontWeight.W_600, color=color))
    return ft.Container(
        bgcolor=ft.Colors.with_opacity(0.14, color),
        border=ft.Border.all(1, ft.Colors.with_opacity(0.32, color)),
        border_radius=10,
        padding=ft.Padding.symmetric(horizontal=8, vertical=3),
        content=ft.Row(items, spacing=5, tight=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
    )


def titulo_seccion(texto: str, icono=None) -> ft.Row:
    controles: list[ft.Control] = []
    if icono is not None:
        controles.append(ft.Icon(icono, size=17, color=GOLD))
    controles.append(ft.Text(texto, size=14, weight=ft.FontWeight.BOLD, color=TEXT))
    return ft.Row(controles, spacing=8)


def subtitulo(texto: str) -> ft.Text:
    return ft.Text(texto, size=11.5, color=MUTED)


def abrir_dialogo(dlg, page=None) -> None:
    """Abre un AlertDialog o SnackBar compatible con Flet 0.80+."""
    page = _resolver_page(page)
    if page is None or dlg is None:
        return
    # 1) Flet 0.80+: page.show_dialog(dlg)
    show_fn = getattr(page, "show_dialog", None)
    if callable(show_fn):
        try:
            show_fn(dlg)
            try:
                page.update()
            except Exception:
                pass
            return
        except Exception:
            pass
    # 2) Fallback universal vía page.overlay
    try:
        if hasattr(page, "overlay") and dlg not in page.overlay:
            page.overlay.append(dlg)
        dlg.open = True
        page.update()
    except Exception:
        pass


def cerrar_dialogo(dlg=None, page=None) -> None:
    """Cierra un AlertDialog compatible con Flet 0.80+."""
    page = _resolver_page(page)
    if dlg is not None:
        try:
            dlg.open = False
        except Exception:
            pass
    if page is None:
        return
    for fn_name in ("pop_dialog", "close_dialog"):
        fn = getattr(page, fn_name, None)
        if callable(fn):
            try:
                fn()
                break
            except Exception:
                pass
    else:
        close_fn = getattr(page, "close", None)
        if callable(close_fn) and dlg is not None:
            try:
                close_fn(dlg)
            except Exception:
                pass
    try:
        if dlg is not None and hasattr(page, "overlay") and dlg in page.overlay:
            page.overlay.remove(dlg)
    except Exception:
        pass
    try:
        page.update()
    except Exception:
        pass


def mostrar_toast(mensaje, tipo="ok", page=None) -> None:
    """Muestra un SnackBar global (3 s). Verde/dorado para éxito, rojo para error."""
    page = _resolver_page(page)
    if page is None:
        return None
    tipo_norm = str(tipo or "ok").strip().lower()
    es_error = tipo_norm in ("error", "err", "danger", "fail", "fallo")
    bgcolor = RED if es_error else GREEN
    try:
        snack = ft.SnackBar(
            ft.Text(str(mensaje)),
            bgcolor=bgcolor,
            duration=3000,
        )
        abrir_dialogo(snack, page)
        return snack
    except Exception:
        return None


__all__ = [
    "BG",
    "SURFACE",
    "SURFACE_ALT",
    "CONSOLA_BG",
    "BORDER",
    "GOLD",
    "CYAN",
    "TEXT",
    "MUTED",
    "GREEN",
    "RED",
    "AMBER",
    "campo",
    "boton",
    "tarjeta",
    "badge_estado",
    "titulo_seccion",
    "subtitulo",
    "abrir_dialogo",
    "cerrar_dialogo",
    "mostrar_toast",
]
