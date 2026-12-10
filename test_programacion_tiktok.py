import os
from datetime import datetime, timedelta, timezone

import pytest

import publicador


def test_normalizar_margen_minimo_20_minutos():
    ahora = datetime(2026, 1, 1, 10, 0, 0)
    dt = datetime(2026, 1, 1, 10, 5, 0)  # menos de 20 min
    res = publicador.normalizar_fecha_programada_tiktok(dt, ahora=ahora)
    assert res >= ahora + timedelta(minutes=20)
    assert res.minute % 5 == 0
    assert res.second == 0 and res.microsecond == 0


def test_normalizar_redondeo_minutos_multiplo_5():
    ahora = datetime(2026, 1, 1, 8, 0, 0)
    # 04:32 -> 04:35 (usamos hora 10)
    dt = datetime(2026, 1, 1, 10, 32, 0)
    res = publicador.normalizar_fecha_programada_tiktok(dt, ahora=ahora)
    assert res.hour == 10 and res.minute == 35

    dt2 = datetime(2026, 1, 1, 15, 58, 0)
    res2 = publicador.normalizar_fecha_programada_tiktok(dt2, ahora=ahora)
    assert res2.hour == 16 and res2.minute == 0


def test_normalizar_con_segundos_redondea_arriba():
    ahora = datetime(2026, 1, 1, 8, 0, 0)
    dt = datetime(2026, 1, 1, 10, 30, 10)
    res = publicador.normalizar_fecha_programada_tiktok(dt, ahora=ahora)
    # 10:30:10 -> 10:35
    assert res.hour == 10 and res.minute == 35


def _fake_page():
    class _Loc:
        def __init__(self, selector=None, page=None):
            self.selector = selector or ""
            self._page = page

        def count(self):
            s = self.selector.lower()
            if "captcha" in s:
                return 0
            if ("programar" in s or "schedule" in s or "schedule_radio" in s):
                return 1
            if ("publicar" in s or "post" in s or "publish" in s):
                return 1
            if "input[type='file']" in s:
                return 1
            if any(tok in s for tok in ("date", "fecha", "hour", "hora", "minute", "minuto", "gridcell", "has-text(")):
                return 1
            return 0

        @property
        def first(self):
            return self

        def get_attribute(self, name):
            return None

        def click(self, *a, **k):
            if self._page is not None:
                s = self.selector.lower()
                if ("programar" in s or "schedule" in s or "publicar" in s
                        or "post" in s or "publish" in s):
                    self._page.url = "https://www.tiktok.com/tiktokstudio/manage"
                self._page.clicked.append(self.selector)

        def set_input_files(self, *a, **k):
            return None

        def fill(self, *a, **k):
            return None

        def select_option(self, *a, **k):
            return None

    class _Keyboard:
        def press(self, *a, **k):
            return None

        def insert_text(self, *a, **k):
            return None

    class _Page:
        def __init__(self):
            self.url = "https://www.tiktok.com/tiktokstudio/upload"
            self.clicked = []
            self.frames = []

        def goto(self, *a, **k):
            return None

        def wait_for_timeout(self, *a, **k):
            return None

        def locator(self, sel=None, *a, **k):
            return _Loc(sel, page=self)

        def screenshot(self, *a, **k):
            return None

        @property
        def keyboard(self):
            return _Keyboard()

    page = _Page()
    # agregar un frame mock
    frame = _Page()
    frame.clicked = page.clicked
    page.frames = [frame]
    # monkey: frame.locator debe registrar en la misma lista
    orig_locator = frame.locator

    def frame_locator(sel=None, *a, **k):
        return _Loc(sel, page=page)

    frame.locator = frame_locator
    return page


def test_publicar_tiktok_selecciona_programar_y_confirma():
    page = _fake_page()
    future = datetime.now(timezone.utc) + timedelta(hours=2)
    # normalizar para asegurar margen
    res = publicador._publicar_tiktok(page, fecha_programada=future)
    assert res["estado"] == "programado"
    clicked = " ".join(page.clicked).lower()
    assert ("programar" in clicked or "schedule" in clicked), clicked
    assert ("publicar" in clicked or "post" in clicked or "publish" in clicked
            or "programar" in clicked), clicked


def test_normalizar_cruce_medianoche():
    ahora = datetime(2026, 1, 1, 23, 40, 0)
    dt = datetime(2026, 1, 1, 23, 58, 0)
    res = publicador.normalizar_fecha_programada_tiktok(dt, ahora=ahora)
    assert res == datetime(2026, 1, 2, 0, 0, 0)


def test_freno_seguridad_publicar_aborta(monkeypatch):
    page = _fake_page()
    monkeypatch.setattr(publicador, "_texto_boton_publicacion", lambda *a, **k: "Publicar")
    future = datetime.now(timezone.utc) + timedelta(hours=2)
    res = publicador._publicar_tiktok(page, fecha_programada=future)
    assert res is False

def test_dos_clips_encadenados_persiste_slot_y_fecha_programada(monkeypatch, tmp_path):
    import json
    import publicador

    clips = []
    for i in range(2):
        d = tmp_path / f"clip{i}"
        d.mkdir()
        (d / "video.mp4").write_bytes(b"")
        clips.append(d)

    reg_path = tmp_path / "publicaciones.json"
    publicador.BASE_DIR = tmp_path
    publicador.REGISTRO_PATH = reg_path

    monkeypatch.setattr(publicador, "descubrir_clips", lambda ruta: list(clips))
    monkeypatch.setattr(publicador, "leer_metadata", lambda c: {
        "tiktok_texto": "cap",
        "youtube_titulo": "t",
        "youtube_descripcion": "d",
    })

    class _FakeCtx:
        def new_page(self):
            return object()

    monkeypatch.setattr(publicador, "_abrir_contexto_tiktok", lambda p: _FakeCtx())

    class _FakePW:
        def start(self):
            return self

        def stop(self):
            pass

    monkeypatch.setattr("playwright.sync_api.sync_playwright", lambda: _FakePW())

    capturados = []
    slot_antes_segundo = {}

    def fake_subir_tiktok(carpeta_clip, metadata=None, page=None, fecha_programada=None,
                          programar=None, cada_horas=0, indice=0, programado_para=None):
        if len(capturados) == 1:
            try:
                data = json.loads(reg_path.read_text(encoding="utf-8"))
                slot_antes_segundo["valor"] = data.get("ultimo_slot_tiktok")
            except Exception:
                slot_antes_segundo["valor"] = None
        capturados.append(fecha_programada)
        if fecha_programada is None:
            return {"estado": "publicado", "video_id": None, "url": "u", "fecha": "f", "plataforma": "tiktok"}
        return {"estado": "programado", "video_id": None, "url": "u", "fecha": "f",
                "plataforma": "tiktok", "programado_para": fecha_programada.isoformat()}

    monkeypatch.setattr(publicador, "subir_tiktok", fake_subir_tiktok)

    publicador.publicar_clips(ruta=tmp_path, solo_tiktok=True, cada_horas=4, dry_run=False)

    assert len(capturados) == 2
    assert capturados[0] is None
    assert capturados[1] is not None
    assert slot_antes_segundo.get("valor") is not None


def test_caption_tiktok_sin_url_ni_frases_duplicadas(tmp_path):
    import publicador

    clip = tmp_path / "clip"
    clip.mkdir()
    (clip / "video.mp4").write_bytes(b"")

    publicador.BASE_DIR = tmp_path
    publicador.REGISTRO_PATH = tmp_path / "publicaciones.json"

    meta = publicador.leer_metadata(clip)
    caption = meta["caption_tiktok"]
    assert "http://" not in caption
    assert "https://" not in caption
    # sin frases duplicadas exactas
    lineas = [l.strip() for l in caption.splitlines() if l.strip()]
    assert len(lineas) == len(set(l.lower() for l in lineas))
