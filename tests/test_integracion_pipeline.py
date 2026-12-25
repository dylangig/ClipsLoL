import json
from pathlib import Path

import pytest

import main


def _make_video(tmp_path):
    video = tmp_path / "vod.mp4"
    r = __import__("subprocess").run(
        ["ffmpeg", "-y", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=10",
         "-t", "50", "-pix_fmt", "yuv420p", str(video)],
        capture_output=True,
    )
    if r.returncode != 0:
        pytest.skip("ffmpeg no disponible")
    return video


@pytest.mark.slow
def test_pipeline_wiring(tmp_path, monkeypatch):
    video = _make_video(tmp_path)

    clips_dir = tmp_path / "Clips_Listos"
    clips_dir.mkdir()
    eventos_dir = tmp_path / "Eventos_LoL"
    eventos_dir.mkdir()
    monkeypatch.setattr(main, "CLIPS_DIR", clips_dir)
    monkeypatch.setattr(main, "EVENTOS_LOL_DIR", eventos_dir)
    monkeypatch.setattr(main, "EVENTOS_DIR", eventos_dir)
    monkeypatch.setenv("EVENTOS_DIR", str(eventos_dir))
    monkeypatch.setattr(main, "resolver_carpeta_vod", lambda p, mover=True: Path(p).parent)
    monkeypatch.setattr(main, "buscar_srt", lambda *a, **k: None)
    monkeypatch.setattr(main, "cargar_cortes_cache", lambda *a, **k: [{"inicio": 0.0, "fin": 2.0, "titulo": "jugada", "score": 9.0}])
    monkeypatch.setattr(main, "obtener_duracion_video", lambda *a, **k: 50.0)
    monkeypatch.setattr(main, "asignar_game_ids_a_cortes", lambda *a, **k: None)

    # spy Top-N
    orig_top = main.seleccionar_top_clips
    calls = {"top": 0}

    def spy_top(clips, *a, **k):
        calls["top"] += 1
        return orig_top(clips, *a, **k)

    monkeypatch.setattr(main, "seleccionar_top_clips", spy_top)

    # render mock
    rendered = {"n": 0}

    def fake_render(video_path, corte, i, layout_preset=None):
        rendered["n"] += 1
        out_dir = clips_dir / f"clip_{i}"
        out_dir.mkdir(parents=True, exist_ok=True)
        out = out_dir / "video.mp4"
        out.write_bytes(b"x")
        return out

    monkeypatch.setattr(main, "generar_clip_ffmpeg", fake_render)
    monkeypatch.setattr(main, "titulos_ia", None)
    monkeypatch.setattr(main, "generador_copy", None)
    monkeypatch.setattr(main, "generador_portada", None)

    # config
    monkeypatch.setattr(main, "_cargar_config_seguro", lambda: main.merge_config_defaults({}))

    logs_dir = tmp_path / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    metricas_path = logs_dir / "metricas_clips.jsonl"
    monkeypatch.setattr(main, "LOGS_DIR", logs_dir)
    monkeypatch.setattr(main, "METRICAS_CLIPS_PATH", metricas_path)
    monkeypatch.setenv("LOGS_DIR", str(logs_dir))
    monkeypatch.setenv("METRICAS_CLIPS_PATH", str(metricas_path))

    entry = {"video": video, "srt": None}
    before = 0
    if metricas_path.exists():
        before = sum(1 for _ in metricas_path.open(encoding="utf-8"))
    main.procesar_vod(entry)
    after = 0
    if metricas_path.exists():
        after = sum(1 for _ in metricas_path.open(encoding="utf-8"))

    assert calls["top"] >= 1
    assert rendered["n"] >= 1
    assert after > before
