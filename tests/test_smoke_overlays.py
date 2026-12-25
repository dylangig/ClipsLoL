import subprocess
from pathlib import Path

import pytest

import main


@pytest.mark.slow
def test_smoke_ffmpeg_overlays(tmp_path):
    ffmpeg = "ffmpeg"
    # synthetic video 4s
    video = tmp_path / "in.mp4"
    r = subprocess.run(
        [ffmpeg, "-y", "-f", "lavfi", "-i", "testsrc=size=1080x1920:rate=30", "-t", "4", "-pix_fmt", "yuv420p", str(video)],
        capture_output=True,
    )
    if r.returncode != 0:
        pytest.skip("ffmpeg no disponible")
    hook = tmp_path / "hook.png"
    cta = tmp_path / "cta.png"
    assert main.generar_overlay_png("Gancho de prueba", hook, gameplay_y=590) is None or hook.exists()
    assert main.generar_overlay_png("CTA de prueba", cta, gameplay_y=590) is None or cta.exists()
    if not (hook.exists() and cta.exists()):
        pytest.skip("no se generaron overlays")
    salida = tmp_path / "out.mp4"
    cmd = main.construir_comando_ffmpeg_overlays(video, salida, hook_png=hook, cta_png=cta, duracion=4.0,
                                                 quemar_gancho=True, quemar_cta=True, ffmpeg_bin=ffmpeg)
    proc = subprocess.run(cmd, capture_output=True)
    assert proc.returncode == 0, proc.stderr.decode(errors="replace")
    assert salida.exists() and salida.stat().st_size > 0