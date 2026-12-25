import sys
from pathlib import Path
from unittest.mock import MagicMock

import flet as ft

sys.path.insert(0, str(Path(__file__).resolve().parent))

import gui


def test_main_instancia_widgets_sin_errores_de_parametros():
    """Simula main(page) con un mock de ft.Page para detectar TypeError
    por argumentos no soportados en widgets (ej. RangeSlider.thumb_color)
    antes de compilar."""
    page = MagicMock()
    page.window = MagicMock()
    page.run_task = lambda *a, **k: None
    page.update = lambda *a, **k: None

    # No debe lanzar TypeError ni otro error al construir las vistas.
    gui.main(page)

    # Se agregó el árbol principal a la página.
    assert page.add.called


def test_arranque_interfaz_cuatro_pestanas():
    """Arranque completo de la GUI (4 pestañas) sin NameError/AttributeError."""
    page = MagicMock()
    page.window = MagicMock()
    page.overlay = []
    page.controls = []
    page.run_task = lambda *a, **k: None
    page.update = lambda *a, **k: None
    page.open = lambda *a, **k: None
    page.snack_bar = None

    # No debe lanzar NameError, UnboundLocalError ni AttributeError.
    gui.main(page)

    assert page.add.called


def test_actualizar_preview_portada_ruta_real(tmp_path):
    import os
    portada = tmp_path / "portada.jpg"
    portada.write_bytes(b"datos-de-portada")

    container = ft.Container()
    gui.actualizar_preview_portada(container, portada_path=portada)
    assert isinstance(container.content, ft.Image)
    assert container.content.src
    assert os.path.isfile(container.content.src)

    container2 = ft.Container()
    gui.actualizar_preview_portada(container2, portada_path=tmp_path / "no_existe.jpg")
    assert not isinstance(container2.content, ft.Image)


def test_consola_filtrado_y_limpieza():
    page = MagicMock()
    page.window = MagicMock()
    page.run_task = lambda *a, **k: None
    page.update = lambda *a, **k: None
    page.open = lambda *a, **k: None
    page.overlay = []
    page.controls = []
    page.snack_bar = None
    page.set_clipboard = MagicMock()

    gui.main(page)

    consola = getattr(gui, "_CONSOLA_ACTUAL", None)
    assert consola is not None
    hist = consola["historial"]
    hist.clear()
    hist.extend([
        {"nivel": "info", "texto": "linea info", "repeticiones": 1},
        {"nivel": "aviso", "texto": "⚠️ linea aviso", "repeticiones": 1},
        {"nivel": "error", "texto": "❌ linea error", "repeticiones": 1},
    ])

    # Clasificación
    assert gui.clasificar_log("❌ boom") == "error"
    assert gui.clasificar_log("Error: x") == "error"
    assert gui.clasificar_log("HTTP 503 x") == "error"
    assert gui.clasificar_log("HTTP 429 x") == "error"
    assert gui.clasificar_log("Exception: x") == "error"
    assert gui.clasificar_log("Traceback (most recent call last)") == "error"
    assert gui.clasificar_log("⚠️ cuidado") == "aviso"
    assert gui.clasificar_log("Aviso: x") == "aviso"
    assert gui.clasificar_log("hola") == "info"

    # Filtrado (helper)
    assert len(gui.filtrar_entradas_consola(hist, "todo")) == 3
    assert len(gui.filtrar_entradas_consola(hist, "aviso")) == 1
    assert len(gui.filtrar_entradas_consola(hist, "error")) == 1

    # Botones de filtro actualizan modo y re-renderizan
    consola["set_filtro"]("todo")
    assert consola["filtro"]["modo"] == "todo"
    assert len(consola["log_view"].controls) == 3

    consola["set_filtro"]("aviso")
    assert consola["filtro"]["modo"] == "aviso"
    assert len(consola["log_view"].controls) == 1

    consola["set_filtro"]("error")
    assert consola["filtro"]["modo"] == "error"
    assert len(consola["log_view"].controls) == 1

    # Limpiar
    consola["limpiar"]()
    assert hist == []
    assert len(consola["log_view"].controls) >= 1


def test_diagnosticar_requisitos_proceso_detecta_faltantes(tmp_path):
    from ui.procesar import diagnosticar_requisitos_proceso

    # Sin key, sin whisper.cpp, sin faster_whisper y sin VOD -> 3 bloqueantes
    falt = diagnosticar_requisitos_proceso(
        {"proveedores": {"gemini": ""}},
        tmp_path,
        fuente_vod="",
        env={},
        tiene_faster_whisper=False,
    )
    ids = [f["id"] for f in falt]
    assert ids == ["api_key", "whisper", "vod"]
    assert all(f["bloqueante"] for f in falt)

    # Con key + modelo ggml > 1MB + VOD -> sin faltantes
    wdir = tmp_path / "whisper.cpp"
    wdir.mkdir()
    (wdir / "ggml-small.bin").write_bytes(b"0" * 1_100_000)
    ok = diagnosticar_requisitos_proceso(
        {"proveedores": {"gemini": "test-key"}},
        tmp_path,
        fuente_vod="VODs/demo.mp4",
        env={},
        tiene_faster_whisper=False,
    )
    assert ok == []


def test_modo_margen_manual_apagado_por_defecto():
    import config_utils

    assert config_utils.modo_margen_manual_activo({}) is False
    assert config_utils.modo_margen_manual_activo({"modo_margen_manual": True}) is True
