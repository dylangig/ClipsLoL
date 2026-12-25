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


@pytest.mark.slow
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


def _audio_sintetico_sylas(duracion_s: float = 26.5, sr: int = 16000):
    """Silencio/ruido grave + rafagas en banda vocal (300-3400 Hz) en los tramos reales del clip."""
    import numpy as np

    n = int(round(duracion_s * sr))
    t = np.arange(n, dtype=np.float32) / float(sr)
    # Fondo suave en baja frecuencia (<150 Hz) durante todo el clip
    samples = 0.015 * np.sin(2.0 * np.pi * 100.0 * t)
    # Fondo un poco mas alto en 18.6 - 26.5 s (fuera de la banda vocal 300-3400 Hz)
    mask_bg = (t >= 18.6) & (t <= 26.5)
    samples[mask_bg] += 0.04 * np.sin(2.0 * np.pi * 120.0 * t[mask_bg])
    # Rafagas de voz (800 Hz + 1600 Hz, dentro de 300-3400 Hz)
    for ini, fin in ((0.0, 1.0), (2.5, 3.6), (11.5, 13.0), (17.0, 18.5)):
        m = (t >= ini) & (t < fin)
        samples[m] += 0.25 * np.sin(2.0 * np.pi * 800.0 * t[m]) + 0.15 * np.sin(2.0 * np.pi * 1600.0 * t[m])
    return samples.astype(np.float32), sr


def test_ajustar_ritmo_no_excluye_gancho_por_defecto():
    from subtitulos_ass import ajustar_ritmo_bloques

    cues = [
        {"inicio": 0.0, "fin": 0.95, "texto": "¿Podemos pelear acá?"},
        {"inicio": 1.95, "fin": 2.95, "texto": "Si."},
    ]
    res = ajustar_ritmo_bloques(cues, adelanto_s=0.08, cola_s=0.18, dur_min_s=0.7)
    assert len(res) == 2
    assert res[0]["texto"] == "¿Podemos pelear acá?"
    assert abs(res[0]["inicio"] - 0.0) < 1e-3
    assert abs(res[1]["inicio"] - 1.87) < 1e-3  # su propio tiempo (no recortado a 2.5s)

    # Si comparten zona vertical explicitamente, recorta bajo evitar_gancho_hasta_s
    res_col = ajustar_ritmo_bloques(
        cues, adelanto_s=0.0, cola_s=0.0, evitar_gancho_hasta_s=2.5, comparten_zona_vertical=True
    )
    assert len(res_col) == 1
    assert abs(res_col[0]["inicio"] - 2.5) < 1e-3

    # dur_min_s no debe pisar a la siguiente si ya empezo
    cues_pegados = [
        {"inicio": 1.0, "fin": 1.1, "texto": "uno"},
        {"inicio": 1.3, "fin": 2.0, "texto": "dos"},
    ]
    res_p = ajustar_ritmo_bloques(cues_pegados, adelanto_s=0.0, cola_s=0.0, dur_min_s=0.7)
    assert res_p[0]["fin"] <= res_p[1]["inicio"]


def test_ajuste_voz_real_regresion_sylas(caplog):
    import logging
    from subtitulos_ass import ajustar_cues_a_voz_real, detectar_tramos_voz

    samples, sr = _audio_sintetico_sylas(26.5, 16000)
    tramos = detectar_tramos_voz(samples, sr)
    assert len(tramos) == 4
    assert abs(tramos[0][0] - 0.0) < 0.08
    assert abs(tramos[1][0] - 2.5) < 0.08
    assert abs(tramos[2][0] - 11.5) < 0.08
    assert abs(tramos[3][0] - 17.0) < 0.08

    cues_sylas = [
        {"inicio": 0.00, "fin": 0.95, "texto": "¿Podemos pelear acá?"},
        {"inicio": 1.95, "fin": 2.95, "texto": "Si."},
        {"inicio": 2.95, "fin": 3.95, "texto": "Tengo ulti si me dan vision."},
        {"inicio": 10.95, "fin": 12.95, "texto": "Amigo, ¿qué ulti robé?"},
        {"inicio": 14.95, "fin": 18.73, "texto": "¿Qué ulti robé?"},
        {"inicio": 18.73, "fin": 37.67, "texto": "No, me parece una locura que se los haya matado a todos"},
        {"inicio": 28.00, "fin": 30.00, "texto": "Fuera del clip"},
    ]
    with caplog.at_level(logging.INFO):
        res = ajustar_cues_a_voz_real(cues_sylas, samples, sr, duracion_clip_s=26.5, descartar_cues_sin_voz=False)

    # Cue 7 (inicio 28.0 >= 26.5) descartado
    assert len(res) == 6
    # Cues 1 y 2 conservados
    assert res[0]["sin_voz"] is False and abs(res[0]["inicio"] - 0.0) < 0.08
    assert res[1]["sin_voz"] is False
    # Cue 4 -> ~11.5 s (onset - 0.08)
    assert abs(res[3]["inicio"] - 11.42) < 0.10
    # Cue 5 -> ~17.0 s (onset - 0.08)
    assert abs(res[4]["inicio"] - 16.92) < 0.10
    # Cue 6 -> marcado sin_voz, logueado y recortado a 26.5 s
    assert res[5]["sin_voz"] is True
    assert res[5]["fin"] == 26.5
    assert "cue sin voz detectada" in caplog.text.lower()

    # Con descartar_cues_sin_voz=True, cue 6 se descarta
    res_drop = ajustar_cues_a_voz_real(cues_sylas, samples, sr, duracion_clip_s=26.5, descartar_cues_sin_voz=True)
    assert len(res_drop) == 5
