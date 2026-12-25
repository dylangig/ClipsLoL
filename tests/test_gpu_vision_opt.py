import concurrent.futures
import pytest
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


@pytest.mark.slow
def test_generar_clip_ffmpeg_watermark_respeta_duracion_y_yuv420p(monkeypatch, tmp_path):
    """Regresión: con mostrar_watermark=True, -t no debe quedar asociado al PNG de watermark
    (lo que antes renderizaba hasta el final del VOD en yuv444p)."""
    import io
    import json

    ff = str(main.FFMPEG_PATH or "ffmpeg")
    fp = str(main.FFPROBE_PATH or "ffprobe")
    vod = tmp_path / "vod_largo.mp4"
    r = subprocess.run(
        [
            ff, "-y",
            "-f", "lavfi", "-i", "testsrc=size=1280x720:rate=30",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
            "-t", "18",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", str(vod),
        ],
        capture_output=True,
        creationflags=main.SUBPROCESS_CREATIONFLAGS,
    )
    if r.returncode != 0:
        import pytest
        pytest.skip("ffmpeg no disponible")

    clips_dir = tmp_path / "Clips_Listos"
    monkeypatch.setattr(main, "CLIPS_DIR", clips_dir)
    monkeypatch.setattr(
        main,
        "_cargar_config_seguro",
        lambda: {
            "mostrar_watermark": True,
            "plataforma_watermark": "Twitch",
            "nombre_watermark": "TesterCPU",
            "camara_dirigida": False,
            "mostrar_camara": True,
            "mostrar_kda": False,
        },
    )
    monkeypatch.setattr(main.render_graficos, "_detectar_encoder_video", lambda _bin: "libx264")

    corte = {"inicio": 4.0, "fin": 7.0, "titulo": "solokill_test"}
    out = main.generar_clip_ffmpeg(vod, corte, 1, "vod_largo")
    assert out.exists() and out.stat().st_size > 0
    # No deben quedar PNGs temporales de watermark en la carpeta del clip
    assert not list(out.parent.glob("_tmp_wm_*.png"))

    probe = subprocess.run(
        [
            fp, "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=pix_fmt,width,height",
            "-show_entries", "format=duration",
            "-of", "json", str(out),
        ],
        capture_output=True,
        text=True,
        creationflags=main.SUBPROCESS_CREATIONFLAGS,
    )
    assert probe.returncode == 0
    info = json.loads(probe.stdout)
    dur_out = float(info["format"]["duration"])
    assert 2.5 <= dur_out <= 3.6, f"Duración desbordada ({dur_out}s en lugar de ~3.0s)"
    assert info["streams"][0]["pix_fmt"] == "yuv420p"
    assert info["streams"][0]["width"] == 1080
    assert info["streams"][0]["height"] == 1920


def test_generar_clip_ffmpeg_drena_stderr_y_fallback_libx264(monkeypatch, tmp_path):
    """Regresión: si falla un encoder de hardware (ej. h264_qsv) emitiendo mucho stderr,
    no debe bloquear el pipe de 64 KB y debe reintentar con libx264."""
    import io

    clips_dir = tmp_path / "Clips_Listos"
    monkeypatch.setattr(main, "CLIPS_DIR", clips_dir)
    monkeypatch.setattr(main, "_cargar_config_seguro", lambda: {"camara_dirigida": False, "mostrar_watermark": False})
    monkeypatch.setattr(main.render_graficos, "_detectar_encoder_video", lambda _bin: "h264_qsv")

    intentos = []

    class _FakePopen:
        def __init__(self, cmd, **kw):
            intentos.append(list(cmd))
            es_qsv = "h264_qsv" in cmd
            if es_qsv:
                # Más de 128 KB en stderr para comprobar que el drenaje evita bloqueos
                payload = (b"QSV surface allocation warning line\n" * 4000)
                self.stderr = io.BytesIO(payload)
                self.returncode = 1
            else:
                # Simular escritura del archivo temporal de salida
                Path(cmd[-1]).parent.mkdir(parents=True, exist_ok=True)
                Path(cmd[-1]).write_bytes(b"mp4ok")
                self.stderr = io.BytesIO(b"")
                self.returncode = 0

        def poll(self):
            return self.returncode

        def wait(self, timeout=None):
            return self.returncode

        def kill(self):
            self.returncode = -9

    monkeypatch.setattr(main.subprocess, "Popen", _FakePopen)
    out = main.generar_clip_ffmpeg(tmp_path / "vod.mp4", {"inicio": 10.0, "fin": 15.0, "titulo": "clip_fb"}, 1, "vod")
    assert out.exists() and out.read_bytes() == b"mp4ok"
    assert len(intentos) == 2
    assert "h264_qsv" in intentos[0]
    assert "libx264" in intentos[1]


def test_tee_omite_progreso_cr_en_archivo():
    """Regresión: print(..., end='\\r') no debe concatenar miles de líneas de progreso en log.txt."""
    import io

    consola = io.StringIO()
    archivo = io.StringIO()
    tee = main._Tee(consola, archivo)

    print("Inicio render", file=tee)
    print("⏱️  Renderizando clip 'x'... 1s", end="\r", file=tee)
    print("⏱️  Renderizando clip 'x'... 2s", end="\r", file=tee)
    tee.write("⏱️  Renderizando clip 'x'... 3s\r")
    tee.write("\n")
    print("✅ Clip 'x' generado en 3.1s", file=tee)

    contenido_log = archivo.getvalue()
    assert "Renderizando clip" not in contenido_log
    assert contenido_log.splitlines() == ["Inicio render", "✅ Clip 'x' generado en 3.1s"]
