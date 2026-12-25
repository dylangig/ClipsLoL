import sys
import pytest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import generador_portada
from PIL import Image


def test_parsear_frame_vision():
    assert generador_portada.parsear_frame_vision("3") == 3
    assert generador_portada.parsear_frame_vision("El mejor es 6") == 6
    assert generador_portada.parsear_frame_vision("sin numero") is None
    assert generador_portada.parsear_frame_vision(None) is None


def test_deducir_texto_portada():
    meta = {"titulo_youtube": "Doble kill en top", "evento": "Double Kill", "campeon": "Yasuo"}
    texto = generador_portada.deducir_texto_portada(meta)
    assert isinstance(texto, str)
    assert 2 <= len(texto.split()) <= 4
    assert texto == texto.upper()


def test_renderizar_portada(tmp_path):
    img = Image.new("RGB", (640, 480), (10, 20, 30))
    salida = tmp_path / "portada.jpg"
    generador_portada.renderizar_portada(img, "AMBESSA 1V3", salida)
    assert salida.exists()
    with Image.open(salida) as im:
        assert im.format == "JPEG"
        assert im.size == (1080, 1920)


@pytest.mark.slow
def test_generar_portada_png_e_inyeccion_frame0_upload(tmp_path):
    import subprocess
    import publicador
    import render_graficos

    clip_dir = tmp_path / "Clip_Test"
    clip_dir.mkdir()
    video_orig = clip_dir / "video.mp4"

    ffmpeg_bin = publicador._resolver_ffmpeg_bin()
    r = subprocess.run(
        [
            ffmpeg_bin,
            "-y",
            "-f", "lavfi", "-i", "testsrc=size=1080x1920:rate=30",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
            "-t", "1.0",
            "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-ar", "48000", "-ac", "2",
            str(video_orig),
        ],
        capture_output=True,
        creationflags=render_graficos.SUBPROCESS_CREATIONFLAGS,
    )
    assert r.returncode == 0 and video_orig.exists()
    bytes_orig = video_orig.read_bytes()

    portada_png = clip_dir / "portada.png"
    res_png = render_graficos.generar_portada_png(video_orig, "No podía escapar de esto", salida_png=portada_png)
    assert res_png == str(portada_png)
    assert portada_png.exists()
    with Image.open(portada_png) as im_p:
        assert im_p.format == "PNG"
        assert im_p.size == (1080, 1920)

    upload_mp4 = publicador.preparar_video_con_portada(video_orig, portada_png)
    assert upload_mp4 is not None
    assert upload_mp4.name == "video.upload.mp4"
    assert upload_mp4.exists()
    # El original permanece intacto byte a byte
    assert video_orig.read_bytes() == bytes_orig

    # Verificar que tiene 34 frames (4 frames de portada + 30 frames del clip de 1.0s a 30fps) y pista de audio
    ffprobe_bin = publicador._resolver_ffprobe_bin()
    pr = subprocess.run(
        [
            ffprobe_bin, "-v", "error",
            "-count_frames", "-select_streams", "v:0",
            "-show_entries", "stream=nb_read_frames,width,height",
            "-of", "csv=p=0",
            str(upload_mp4),
        ],
        capture_output=True,
        text=True,
        creationflags=render_graficos.SUBPROCESS_CREATIONFLAGS,
    )
    assert pr.returncode == 0
    assert "1080,1920,34" in pr.stdout.strip()

    publicador.limpiar_video_upload(upload_mp4, video_original=video_orig)
    assert not upload_mp4.exists()
    assert video_orig.exists()


def test_tiktok_init_payload_y_youtube_espera_procesamiento(tmp_path, monkeypatch, capsys):
    import publicador

    payload = publicador.construir_payload_tiktok_init("Caption prueba", video_size=102400)
    assert payload["post_info"]["video_cover_timestamp_ms"] == 0

    monkeypatch.setattr(publicador.time, "sleep", lambda *_: None)

    estados = iter(["processing", "processing", "succeeded"])

    class _FakeYT:
        def __init__(self):
            self.list_calls = 0
            self.thumb_calls = 0

        def videos(self):
            yt = self

            class _V:
                def list(self, part=None, id=None):
                    assert part == "processingDetails"
                    yt.list_calls += 1
                    st = next(estados, "succeeded")
                    return type("Req", (), {"execute": lambda self: {"items": [{"processingDetails": {"processingStatus": st}}]}})()

            return _V()

        def thumbnails(self):
            yt = self

            class _T:
                def set(self, videoId=None, media_body=None):
                    yt.thumb_calls += 1
                    if yt.thumb_calls == 1:
                        err = RuntimeError("processing not ready")
                        err.resp = type("Resp", (), {"status": 400, "reason": "Bad Request"})()
                        err.content = b'{"error":"badRequest"}'
                        raise err
                    return type("Req", (), {"execute": lambda self: {"items": [{}]}})()

            return _T()

    fake_yt = _FakeYT()
    st_final = publicador._esperar_procesamiento_youtube(fake_yt, "vid123", intervalo_s=5.0, timeout_s=90.0)
    assert st_final == "succeeded"
    assert fake_yt.list_calls == 3

    png = tmp_path / "portada.png"
    Image.new("RGB", (1080, 1920), (10, 20, 30)).save(png, format="PNG")
    ok = publicador._aplicar_miniatura_youtube(fake_yt, "vid123", png, max_reintentos=2)
    assert ok is True
    assert fake_yt.thumb_calls == 2
    out = capsys.readouterr().out
    assert "HTTP 400" in out
    assert "[YouTube] Portada aplicada correctamente" in out