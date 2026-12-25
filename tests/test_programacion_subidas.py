import pytest
from pathlib import Path

import publicador
from datetime import datetime, timedelta


def test_sin_subidas_previas_o_12h():
    ahora = datetime(2026, 1, 1, 10, 0, 0)
    for ultimo in (None, ahora - timedelta(hours=12)):
        plan = publicador.calcular_plan_publicacion(3, ahora, 4, True, ultimo)
        assert len(plan) == 3
        assert plan[0]["modo"] == "inmediato"
        assert plan[0]["fecha_programada"] is None
        assert plan[1]["modo"] == "programado"
        assert plan[1]["fecha_programada"] == ahora + timedelta(hours=4)
        assert plan[2]["modo"] == "programado"
        assert plan[2]["fecha_programada"] == ahora + timedelta(hours=8)


def test_cruce_medianoche():
    ahora = datetime(2026, 1, 1, 22, 30, 0)
    plan = publicador.calcular_plan_publicacion(3, ahora, 4, True, None)
    assert plan[1]["fecha_programada"] == datetime(2026, 1, 2, 2, 30, 0)
    assert plan[2]["fecha_programada"] == datetime(2026, 1, 2, 6, 30, 0)


def test_segunda_tanda_encadena():
    ahora0 = datetime(2026, 1, 1, 10, 0, 0)
    ultimo = ahora0 + timedelta(hours=8)  # clip programado a +8h
    ahora2 = ahora0 + timedelta(minutes=30)
    plan = publicador.calcular_plan_publicacion(3, ahora2, 4, True, ultimo)
    # base = max(ahora2, ultimo) = ultimo; primer clip a +4h desde ultimo
    assert plan[0]["modo"] == "programado"
    assert plan[0]["fecha_programada"] == ultimo + timedelta(hours=4)
    assert plan[1]["fecha_programada"] == ultimo + timedelta(hours=8)
    assert plan[2]["fecha_programada"] == ultimo + timedelta(hours=12)


def test_programar_inactivo_todos_inmediato():
    ahora = datetime(2026, 1, 1, 10, 0, 0)
    plan = publicador.calcular_plan_publicacion(3, ahora, 4, False, ahora - timedelta(hours=1))
    assert all(p["modo"] == "inmediato" for p in plan)
    assert all(p["fecha_programada"] is None for p in plan)


def test_intervalo_cero_todos_inmediato():
    ahora = datetime(2026, 1, 1, 10, 0, 0)
    plan = publicador.calcular_plan_publicacion(3, ahora, 0, True, None)
    assert all(p["modo"] == "inmediato" for p in plan)


def test_ultimo_slot_str_iso():
    ahora = datetime(2026, 1, 1, 10, 0, 0)
    ultimo = (ahora - timedelta(hours=1)).isoformat()
    plan = publicador.calcular_plan_publicacion(2, ahora, 4, True, ultimo)
    # menos de 4h -> programado
    assert plan[0]["modo"] == "programado"
    assert plan[1]["modo"] == "programado"


# ------------------------------------------------------------------ Portada / fallback FFmpeg
def test_detectar_portada_existente(tmp_path):
    carpeta = tmp_path / "clip"
    carpeta.mkdir()
    (carpeta / "portada.jpg").write_bytes(b"jpg")
    assert publicador._detectar_portada(carpeta) == carpeta / "portada.jpg"


def test_detectar_portada_inexistente(tmp_path):
    carpeta = tmp_path / "clip"
    carpeta.mkdir()
    assert publicador._detectar_portada(carpeta) is None


def test_fallback_sin_portada_no_llama_ffmpeg(tmp_path, monkeypatch):
    video = tmp_path / "video.mp4"
    video.write_bytes(b"v")
    portada = tmp_path / "nope.jpg"
    calls = {"n": 0}

    def fake_run(*a, **k):
        calls["n"] += 1
        return None

    monkeypatch.setattr(publicador.subprocess, "run", fake_run)
    res = publicador.preparar_video_con_portada_fallback(video, portada)
    assert res is None
    assert calls["n"] == 0


def test_construccion_comando_ffmpeg_fallback(tmp_path):
    video = tmp_path / "video.mp4"
    portada = tmp_path / "portada.jpg"
    video.write_bytes(b"v")
    portada.write_bytes(b"p")
    cmd = publicador._construir_comando_ffmpeg_fallback(video, portada)
    assert isinstance(cmd, list)
    texto = " ".join(str(x) for x in cmd)
    assert "ffmpeg" in cmd[0].lower()
    assert str(portada) in cmd
    assert str(video) in cmd
    assert "scale=1080:1920" in texto
    assert "0.05" in texto
    assert cmd[-1].endswith(".mp4")


def test_preparar_video_con_portada_fallback_ok(tmp_path, monkeypatch):
    video = tmp_path / "video.mp4"
    portada = tmp_path / "portada.jpg"
    video.write_bytes(b"v")
    portada.write_bytes(b"p")

    def fake_run(cmd, *a, **k):
        Path(cmd[-1]).write_bytes(b"out")
        return type("R", (), {"returncode": 0})()

    monkeypatch.setattr(publicador.subprocess, "run", fake_run)
    res = publicador.preparar_video_con_portada_fallback(video, portada)
    assert res is not None
    assert Path(res).suffix == ".mp4"
    assert Path(res).exists()


def test_aplicar_portada_tiktok_falla_sin_tab_usa_fallback(monkeypatch, tmp_path):
    # Fake page sin pestaña de subida de portada.
    class _Loc:
        def __init__(self, selector=None):
            self.selector = selector or ""

        def count(self):
            s = self.selector.lower()
            if "cover" in s and "button" in s:
                return 1
            return 0

        @property
        def first(self):
            return self

        def click(self, *a, **k):
            return None

        def set_input_files(self, *a, **k):
            return None

    class _Page:
        def __init__(self):
            self.frames = []

        def locator(self, sel=None, *a, **k):
            return _Loc(sel)

        def wait_for_timeout(self, *a, **k):
            return None

        @property
        def expect_file_chooser(self):
            class _Ctx:
                def __enter__(self):
                    return self

                def __exit__(self, *a):
                    return False

                @property
                def value(self):
                    class _V:
                        def set_files(self, *a, **k):
                            return None

                    return _V()

            return _Ctx()

    page = _Page()
    portada = tmp_path / "portada.jpg"
    portada.write_bytes(b"p")
    called = {"n": 0}

    def fake_fallback(*a, **k):
        called["n"] += 1
        return tmp_path / "fb.mp4"

    monkeypatch.setattr(publicador, "preparar_video_con_portada_fallback", fake_fallback)
    with pytest.raises(RuntimeError):
        publicador._aplicar_portada_tiktok(page, portada, lambda *a, **k: None)