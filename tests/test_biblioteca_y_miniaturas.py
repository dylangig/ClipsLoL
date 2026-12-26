"""Tests herméticos para Biblioteca (A+B+C), miniaturas y galería de portadas referentes."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path


def _jpeg_sintetico_bytes(color=(30, 120, 210), size=(320, 180)) -> bytes:
    from PIL import Image

    buf = BytesIO()
    Image.new("RGB", size, color).save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def test_banco_estilo_miniaturas_crud_promover_y_ocultar(tmp_path):
    import banco_estilo

    banco_p = tmp_path / "banco_estilo.json"
    banco_estilo.agregar_miniatura_usuario("build rota!!", path=banco_p)
    banco_estilo.agregar_miniatura_usuario("dano absurdo", path=banco_p)
    d = banco_estilo.cargar_banco_estilo(banco_p)
    assert "BUILD ROTA!!" in d["ejemplos_usuario"]["miniaturas"]
    assert "DANO ABSURDO" in d["ejemplos_usuario"]["miniaturas"]

    banco_estilo.eliminar_miniatura_usuario("BUILD ROTA!!", path=banco_p)
    d = banco_estilo.cargar_banco_estilo(banco_p)
    assert "BUILD ROTA!!" not in d["ejemplos_usuario"]["miniaturas"]

    # Cargar investigados y probar promover + ocultar
    d["investigados"]["ganchos"] = ["¿Me regalé ahí?"]
    d["investigados"]["miniaturas"] = ["FULL AP ROTO"]
    d["investigados"]["titulos_referencia"] = ["@AloisNL: Asi se juega Jax", "@AloisNL: Vlog IRL"]
    banco_estilo.guardar_banco_estilo(d, banco_p)

    banco_estilo.promover_investigado_a_usuario("ganchos", "¿Me regalé ahí?", path=banco_p)
    banco_estilo.promover_investigado_a_usuario("miniaturas", "FULL AP ROTO", path=banco_p)
    banco_estilo.promover_investigado_a_usuario("referencias", "@AloisNL: Asi se juega Jax", path=banco_p)
    banco_estilo.eliminar_investigado("referencias", "@AloisNL: Vlog IRL", path=banco_p)

    d2 = banco_estilo.cargar_banco_estilo(banco_p)
    assert "¿Me regalé ahí?" in d2["ejemplos_usuario"]["ganchos"]
    assert "¿Me regalé ahí?" not in d2["investigados"]["ganchos"]
    assert "FULL AP ROTO" in d2["ejemplos_usuario"]["miniaturas"]
    assert "FULL AP ROTO" not in d2["investigados"]["miniaturas"]
    assert "@AloisNL: Asi se juega Jax" in d2["ejemplos_usuario"]["referencias"]
    assert d2["investigados"]["titulos_referencia"] == []


def test_construir_bloque_estilo_miniaturas_incluye_voz_y_insights(tmp_path):
    import banco_estilo

    banco_p = tmp_path / "banco_estilo.json"
    banco_estilo.actualizar_perfil_voz(
        tono="picante",
        muletillas="ni me pegó, gap total",
        campeones_main=["Akali", "Rumble"],
        path=banco_p,
    )
    banco_estilo.agregar_miniatura_usuario("NO ME TOCAN", path=banco_p)
    d = banco_estilo.cargar_banco_estilo(banco_p)
    d["investigados"]["insights_portadas"] = "Alto contraste amarillo/blanco con campeón grande a la derecha."
    banco_estilo.guardar_banco_estilo(d, banco_p)

    bloque = banco_estilo.construir_bloque_estilo_miniaturas(path=banco_p)
    assert "tono=picante" in bloque
    assert "ni me pegó" in bloque
    assert "Akali" in bloque
    assert "NO ME TOCAN" in bloque
    assert "Alto contraste amarillo/blanco" in bloque


def test_sugerir_textos_pack_dinamico_inyecta_estilo_biblioteca(tmp_path, monkeypatch):
    import banco_estilo
    import generador_miniatura_yt as gmy
    import ia_clientes

    banco_p = tmp_path / "banco_estilo.json"
    banco_estilo.actualizar_perfil_voz(
        tono="humor",
        muletillas="qué locura",
        campeones_main=["Akali"],
        path=banco_p,
    )
    banco_estilo.agregar_miniatura_usuario("SIN MANOS", path=banco_p)

    capturado: dict[str, str] = {}
    monkeypatch.setattr(gmy, "_tiene_clave_ia_pack", lambda *a, **k: True)

    def _fake_pedir(partes, **_kwargs):
        capturado["prompt"] = str(partes[0].get("text", "") if isinstance(partes[0], dict) else partes[0])
        return [{"A": "QUÉ LOCURA", "B": "DAÑO LETAL", "C": "¿GANA EL 1V1?"}]

    monkeypatch.setattr(ia_clientes, "_pedir_json_ia", _fake_pedir)

    res = gmy.sugerir_textos_pack_dinamico(
        campeon="Akali",
        rival="Gwen",
        kda_str="10/1/5",
        usar_ia=True,
        usar_biblioteca=True,
        banco_estilo_path=banco_p,
    )
    assert res == {"A": "QUÉ LOCURA", "B": "DAÑO LETAL", "C": "¿GANA EL 1V1?"}
    assert "Estilo del canal (Biblioteca" in capturado["prompt"]
    assert "SIN MANOS" in capturado["prompt"]
    assert "qué locura" in capturado["prompt"]


def test_descargar_y_analizar_portadas_referencia_offline(tmp_path, monkeypatch):
    import urllib.request
    import banco_estilo
    import ia_clientes

    banco_p = tmp_path / "banco_estilo.json"
    raw_jpg = _jpeg_sintetico_bytes()

    class _FakeResp:
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def read(self):
            return raw_jpg

    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: _FakeResp())

    portadas = [
        {
            "canal": "@AloisNL",
            "titulo": "How to Carry Top Lane",
            "vistas": 120000,
            "video_id": "abc12345",
            "thumbnail_url": "https://example.com/thumb.jpg",
        }
    ]
    desc = banco_estilo.descargar_portadas_referencia(portadas, base_dir=tmp_path, limite=4)
    assert len(desc) == 1
    assert desc[0]["archivo_local"] == "abc12345.jpg"
    assert (banco_estilo.carpeta_portadas_referencia(tmp_path) / "abc12345.jpg").is_file()

    d = banco_estilo.cargar_banco_estilo(banco_p)
    d["investigados"]["portadas_referencia"] = desc
    banco_estilo.guardar_banco_estilo(d, banco_p)

    monkeypatch.setattr(
        ia_clientes,
        "_pedir_json_ia",
        lambda *_a, **_k: [
            {
                "patrones_visuales": "Fondo oscuro, texto amarillo de 2 palabras y campeón a la derecha.",
                "frases_portada": ["GAP DE TOP", "UNTOCCABLE", "1V9 REAL"],
            }
        ],
    )

    res = banco_estilo.analizar_portadas_referencia_ia(path=banco_p, base_dir=tmp_path, max_imgs=2)
    assert res["analizadas"] == 1
    assert res["frases_nuevas"] == 3
    d_post = banco_estilo.cargar_banco_estilo(banco_p)
    assert "Fondo oscuro" in d_post["investigados"]["insights_portadas"]
    assert "GAP DE TOP" in d_post["investigados"]["miniaturas"]


def test_construir_vista_biblioteca_y_cargar_ui_smoke(tmp_path, monkeypatch):
    import contextlib
    import flet as ft
    import banco_estilo
    from ui.biblioteca import construir_vista_biblioteca

    banco_p = tmp_path / "banco_estilo.json"
    monkeypatch.setattr(banco_estilo, "BANCO_ESTILO_PATH", banco_p)

    carpeta_p = banco_estilo.carpeta_portadas_referencia(tmp_path)
    carpeta_p.mkdir(parents=True, exist_ok=True)
    (carpeta_p / "vid1.jpg").write_bytes(_jpeg_sintetico_bytes())

    banco_estilo.actualizar_perfil_voz(tono="tryhard", muletillas="buenardo", campeones_main=["Jax"], path=banco_p)
    banco_estilo.agregar_gancho_usuario("Me gankean 3 veces", path=banco_p)
    banco_estilo.agregar_miniatura_usuario("BUILD ROTA", path=banco_p)
    d = banco_estilo.cargar_banco_estilo(banco_p)
    d["investigados"]["ganchos"] = ["¿Así juegan en Master?"]
    d["investigados"]["miniaturas"] = ["¿ESTÁ ROTO?"]
    d["investigados"]["insights_portadas"] = "Tipografía gruesa con contorno negro."
    d["investigados"]["portadas_referencia"] = [
        {
            "canal": "@AloisNL",
            "titulo": "Jax Top Guide",
            "vistas": 85000,
            "video_id": "vid1",
            "thumbnail_url": "https://example.com/v1.jpg",
            "archivo_local": "vid1.jpg",
        }
    ]
    banco_estilo.guardar_banco_estilo(d, banco_p)

    class _FakePage:
        def update(self):
            pass

        def show_dialog(self, dlg):
            pass

        def pop_dialog(self):
            pass

    @contextlib.contextmanager
    def _cap(_fn):
        yield

    vista, cargar_ui = construir_vista_biblioteca(
        _FakePage(),
        banco_estilo,
        lambda _m: None,
        _cap,
        lambda fn: fn(),
    )
    cargar_ui()
    assert vista.scroll == ft.ScrollMode.ALWAYS
    assert vista.expand is True

    def _assert_sin_expand_en_wrap(ctrl, ruta="vista"):
        if isinstance(ctrl, ft.Row) and bool(getattr(ctrl, "wrap", False)):
            for i, ch in enumerate(ctrl.controls or []):
                assert not bool(getattr(ch, "expand", False)), (
                    f"Hijo con expand=True dentro de ft.Row(wrap=True) en {ruta}[{i}]: {type(ch).__name__}"
                )
        for ch in getattr(ctrl, "controls", None) or []:
            _assert_sin_expand_en_wrap(ch, f"{ruta}.{type(ch).__name__}")
        inner = getattr(ctrl, "content", None)
        if inner is not None and not isinstance(inner, str):
            _assert_sin_expand_en_wrap(inner, f"{ruta}.content")

    # Verificar las 4 pestañas con portadas cargadas
    _assert_sin_expand_en_wrap(vista)
    # Buscar botones de pestañas y recorrerlos todos
    tab_row = vista.controls[0].content.controls[1]
    for bt in tab_row.controls:
        if callable(getattr(bt, "on_click", None)):
            bt.on_click(None)
            _assert_sin_expand_en_wrap(vista, f"tab_{bt.content}")

    # Verificar también estado vacío (sin portadas)
    d["investigados"]["portadas_referencia"] = []
    banco_estilo.guardar_banco_estilo(d, banco_p)
    cargar_ui()
    for bt in tab_row.controls:
        if callable(getattr(bt, "on_click", None)):
            bt.on_click(None)
            _assert_sin_expand_en_wrap(vista, f"tab_vacio_{bt.content}")


def test_extraer_metadatos_y_portadas_usa_yt_dlp_integrado(monkeypatch):
    import subprocess
    import sys
    import types
    import banco_estilo

    def _no_subprocess(*_a, **_kw):
        raise FileNotFoundError("yt-dlp no deberia ejecutarse por subprocess")

    monkeypatch.setattr(subprocess, "run", _no_subprocess)

    class _FakeYDL:
        def __init__(self, opts):
            self.opts = opts

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def extract_info(self, url, download=False):
            assert download is False
            return {
                "entries": [
                    {
                        "id": "vid1",
                        "title": "El dive mas ilegal del parche",
                        "view_count": 50000,
                        "thumbnails": [{"url": "https://i.ytimg.com/vi/vid1/hqdefault.jpg"}],
                    },
                    {
                        "id": "vid2",
                        "title": "No podes perder esta lane",
                        "view_count": 90000,
                        "thumbnails": [{"url": "https://i.ytimg.com/vi/vid2/hqdefault.jpg"}],
                    },
                ]
            }

    fake_yt = types.ModuleType("yt_dlp")
    fake_yt.YoutubeDL = _FakeYDL
    monkeypatch.setitem(sys.modules, "yt_dlp", fake_yt)

    metas = banco_estilo.extraer_metadatos_canal_ytdlp("@Werlyb", max_videos=5)
    assert len(metas) == 2
    assert metas[0]["video_id"] == "vid2"
    assert metas[0]["vistas"] == 90000

    portadas = banco_estilo.extraer_portadas_videos_ytdlp("@Werlyb", max_videos=5)
    assert len(portadas) == 2
    assert portadas[0]["video_id"] == "vid2"
    assert "vid2" in portadas[0]["thumbnail_url"]


def test_main_entrada_desde_url_usa_yt_dlp_integrado(monkeypatch):
    import subprocess
    import sys
    import types
    import main

    def _no_subprocess(*_a, **_kw):
        raise FileNotFoundError("yt-dlp no deberia ejecutarse por subprocess")

    monkeypatch.setattr(subprocess, "run", _no_subprocess)

    class _FakeYDL:
        def __init__(self, opts):
            self.opts = opts

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def extract_info(self, url, download=False):
            assert download is False
            return {"id": "abc123XYZ"}

    fake_yt = types.ModuleType("yt_dlp")
    fake_yt.YoutubeDL = _FakeYDL
    monkeypatch.setitem(sys.modules, "yt_dlp", fake_yt)

    entrada = main.entrada_desde_url("https://www.youtube.com/watch?v=abc123XYZ")
    assert entrada["video"].name == "abc123XYZ.mp4"
    assert entrada["srt"].name == "abc123XYZ.srt"
