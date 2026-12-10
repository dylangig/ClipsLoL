import concurrent.futures
import subprocess
from pathlib import Path

import main


def _reset_encoder_cache():
    try:
        del main._detectar_encoder_video._cache
    except Exception:
        main._detectar_encoder_video._cache = None


def test_encoder_cascade_nvenc_fail_amf_ok(monkeypatch):
    _reset_encoder_cache()

    def fake_run(cmd, *a, **k):
        enc = None
        if "-c:v" in cmd:
            enc = cmd[cmd.index("-c:v") + 1]
        if enc == "h264_nvenc":
            return subprocess.CompletedProcess(cmd, 1)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(main.subprocess, "run", fake_run)
    assert main._detectar_encoder_video("ffmpeg") == "h264_amf"
    _reset_encoder_cache()


def test_encoder_cascade_total_fail_libx264(monkeypatch):
    _reset_encoder_cache()

    def fake_run(cmd, *a, **k):
        return subprocess.CompletedProcess(cmd, 1)

    monkeypatch.setattr(main.subprocess, "run", fake_run)
    assert main._detectar_encoder_video("ffmpeg") == "libx264"
    _reset_encoder_cache()


def test_campeon_unico_propagacion(tmp_path):
    cortes = [
        {"inicio": 10.0, "campeon": None, "game_id": "g1"},
        {"inicio": 20.0, "campeon": "Zaahen", "campeon_fuente": "vision", "game_id": "g1"},
        {"inicio": 30.0, "campeon": None, "game_id": "g1"},
    ]
    main._resolver_campeon_unico(cortes)
    for c in cortes:
        assert c["campeon"] == "Zaahen"
        assert c["campeon_fuente"] == "vision"
        assert c["champion"] == "Zaahen"


def test_grilla_gris_descarte(tmp_path):
    from PIL import Image
    gray = tmp_path / "gray.jpg"
    Image.new("RGB", (20, 20), (128, 128, 128)).save(gray)
    color = tmp_path / "color.jpg"
    Image.new("RGB", (20, 20), (255, 0, 0)).save(color)
    assert main._grilla_es_gris(gray) is True
    assert main._grilla_es_gris(color) is False


def test_vision_concurrente(monkeypatch, tmp_path):
    # Preparar imagen de grilla no gris
    from PIL import Image
    img_path = tmp_path / "g.jpg"
    Image.new("RGB", (20, 20), (255, 0, 0)).save(img_path)

    monkeypatch.setattr(main, "VISION_ACTIVADA", True)
    monkeypatch.setattr(main, "VISION_PROVIDERS", [object()])
    monkeypatch.setattr(main, "_extraer_grilla", lambda *a, **k: img_path)
    monkeypatch.setattr(main, "_grilla_es_gris", lambda *a, **k: False)

    calls = {"n": 0}

    def fake_pedir(*a, **k):
        calls["n"] += 1
        return [{"id": 1, "pantalla": "partida", "score_final": 8, "titulo": "t", "campeon_jugador": "Zaahen"}]

    monkeypatch.setattr(main, "_pedir_json_ia", fake_pedir)

    cands = [{"id": 1, "t": 5.0, "audio": 0.0, "kw": [], "sin_habla": False, "prio": 5}]
    res = main.verificar_con_vision(tmp_path / "v.mp4", cands, {}, 10.0, tmp_path, tmp_path / "cache.json")
    assert calls["n"] >= 1
    assert 1 in res