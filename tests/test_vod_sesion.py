import os
import time
from datetime import datetime, timezone
from pathlib import Path

import main


def _setup_dirs(tmp_path, monkeypatch):
    base = tmp_path / "App"
    vods = base / "VODs"
    vods.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(main, "BASE_DIR", base)
    monkeypatch.setattr(main, "VOD_DIR", vods)
    return base, vods


def test_nombre_carpeta_vod_desde_obs():
    p = Path("2026-12-05 15-20-10.mp4")
    assert main.nombre_carpeta_vod(p) == "VOD_05-12_15hs"


def test_nombre_carpeta_vod_desde_metadata(tmp_path, monkeypatch):
    base, vods = _setup_dirs(tmp_path, monkeypatch)
    video = vods / "clip_sin_timestamp.mp4"
    video.write_bytes(b"x")
    objetivo = datetime(2024, 3, 14, 9, 0, 0, tzinfo=timezone.utc).timestamp()
    os.utime(video, (objetivo, objetivo))
    esperado = datetime.fromtimestamp(objetivo)
    nombre = main.nombre_carpeta_vod(video)
    assert nombre == f"VOD_{esperado.day:02d}-{esperado.month:02d}_{esperado.hour:02d}hs"


def test_no_doble_anidado_si_ya_en_vod(tmp_path, monkeypatch):
    base, vods = _setup_dirs(tmp_path, monkeypatch)
    carpeta = vods / "VOD_05-12_15hs"
    carpeta.mkdir()
    video = carpeta / "video.mp4"
    video.write_bytes(b"x")
    resuelta = main.resolver_carpeta_vod(video, mover=False)
    assert resuelta == carpeta
    assert not (carpeta / "VOD_05-12_15hs").exists()


def test_subproductos_dentro_de_carpeta_vod(tmp_path, monkeypatch):
    base, vods = _setup_dirs(tmp_path, monkeypatch)
    video = vods / "2026-12-05 15-20-10.mp4"
    video.write_bytes(b"x")
    sidecar = vods / "2026-12-05 15-20-10.srt"
    sidecar.write_text("1\n00:00:00,000 --> 00:00:01,000\nhola\n", encoding="utf-8")
    carpeta = main.resolver_carpeta_vod(video, mover=True)
    assert carpeta.name.startswith("VOD_")
    assert (carpeta / video.name).exists()
    assert (carpeta / sidecar.name).exists()
    # No queda suelto en VODs.
    assert not video.exists()
    assert not sidecar.exists()
