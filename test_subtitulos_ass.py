import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import main
from subtitulos_ass import (
    corregir_srt_con_ia,
    generar_ass,
    segmentar_en_bloques,
)


def test_segmentacion_conserva_tiempo_total():
    bloques = [{"inicio": 0.0, "fin": 2.0, "texto": "hola mundo esto es una frase larga para segmentar bien"}]
    seg = segmentar_en_bloques(bloques)
    assert seg
    assert all(len(b["texto"].split()) <= 4 for b in seg)
    assert abs(seg[0]["inicio"] - 0.0) < 1e-6
    assert abs(seg[-1]["fin"] - 2.0) < 1e-6
    # duración total conservada
    total = sum(b["fin"] - b["inicio"] for b in seg)
    assert abs(total - 2.0) < 1e-6


def test_generar_ass_valido_karaoke_escape():
    bloques = [{"inicio": 0.0, "fin": 1.5, "texto": "hola {mundo}"}]
    seg = segmentar_en_bloques(bloques)
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "sub.ass"
        generar_ass(seg, p)
        content = p.read_text(encoding="utf-8")
    assert "PlayResX: 1080" in content
    assert "PlayResY: 1920" in content
    assert "\\k" in content
    assert "\\{" in content
    # mayúsculas
    assert "HOLA" in content


def test_corregir_srt_con_ia_ok_y_fallback():
    bloques = [{"inicio": 0.0, "fin": 1.0, "texto": "rumbo"}]

    def ia_ok(contenido):
        return [{"i": 0, "texto": "Rumble"}]

    out = corregir_srt_con_ia(bloques, "Rumble", ia_ok)
    assert out[0]["texto"] == "Rumble"

    def ia_none(contenido):
        return None

    out2 = corregir_srt_con_ia(bloques, "Rumble", ia_none)
    assert out2[0]["texto"] == "rumbo"

    def ia_invalida(contenido):
        return "no es json"

    out3 = corregir_srt_con_ia(bloques, "Rumble", ia_invalida)
    assert out3[0]["texto"] == "rumbo"


def test_render_real_ass_windows(tmp_path):
    video = tmp_path / "in.mp4"
    subprocess.run(
        [main.FFMPEG, "-y", "-f", "lavfi", "-i", "testsrc=size=1920x1080:rate=30",
         "-t", "2", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(video)],
        check=True, capture_output=True,
    )
    ass = tmp_path / "sub.ass"
    bloques = [{"inicio": 0.0, "fin": 2.0, "texto": "hola mundo esto es una prueba"}]
    seg = segmentar_en_bloques(bloques)
    generar_ass(seg, ass)
    assert ass.exists()
    filtro = main.filtro_ffmpeg(False, False, None, 30, ass_path=ass)
    out = tmp_path / "out.mp4"
    cmd = [main.FFMPEG, "-y", "-i", str(video), "-t", "2",
           "-filter_complex", filtro, "-map", "[vout]",
           "-c:v", "libx264", "-pix_fmt", "yuv420p", str(out)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert out.exists() and out.stat().st_size > 0
