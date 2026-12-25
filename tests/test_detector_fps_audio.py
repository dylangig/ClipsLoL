"""Tests unitarios para detector_fps_audio.py y dedup/hashtags por perfil en main.py."""

import json

import numpy as np

import detector_fps_audio as dfa
import main


def test_seleccionar_ventanas_desde_energia_detecta_picos_y_separa():
    # 200 s de audio a ventanas de 0.5 s -> 400 muestras
    rms = np.full(400, 0.05, dtype=np.float32)
    # Dos picos fuertes bien separados (t=40s y t=130s) y uno pegado al primero (t=45s)
    rms[80] = 0.85   # 40.25s
    rms[90] = 0.65   # 45.25s (debe descartarse por min_sep_s=35)
    rms[260] = 0.90  # 130.25s

    ventanas = dfa.seleccionar_ventanas_desde_energia(
        rms,
        duracion_total=200.0,
        ventana_s=0.5,
        pre_s=20.0,
        post_s=10.0,
        min_sep_s=35.0,
        max_ventanas=10,
    )
    assert len(ventanas) == 2
    assert ventanas[0][0] <= 21.0 and ventanas[0][1] >= 49.0
    assert ventanas[1][0] <= 111.0 and ventanas[1][1] >= 139.0


def test_calcular_energia_rms_ventanas():
    sr = 8000
    silencio = np.zeros(sr, dtype=np.int16)
    fuerte = np.full(sr, 16000, dtype=np.int16)
    rms = dfa.calcular_energia_rms_ventanas(np.concatenate([silencio, fuerte]), sr=sr, ventana_s=0.5)
    assert rms.size == 4
    assert rms[0] < 0.01 and rms[1] < 0.01
    assert rms[2] > 0.45 and rms[3] > 0.45


def test_buscar_clip_existente_por_tiempo_evita_duplicados(tmp_path):
    c3 = tmp_path / "Clip_03_Ronda_limpia_en_Valorant"
    c3.mkdir()
    vp3 = c3 / "video.mp4"
    vp3.write_bytes(b"fake-video")
    (c3 / "metadata.json").write_text(
        json.dumps({"inicio": 775.45, "fin": 811.25}),
        encoding="utf-8",
    )

    # Mismo tramo con otro título -> detecta duplicado
    assert main._buscar_clip_existente_por_tiempo(tmp_path, 775.45, 811.25) == vp3
    # Solape grande -> detecta duplicado
    assert main._buscar_clip_existente_por_tiempo(tmp_path, 780.0, 816.0) == vp3
    # Otro momento distinto -> no es duplicado
    assert main._buscar_clip_existente_por_tiempo(tmp_path, 1000.0, 1030.0) is None


def test_hashtags_para_perfil_activo(monkeypatch):
    monkeypatch.setattr(main, "_cargar_config_seguro", lambda: {"perfil_juego": "valorant"})
    tags_val = main._hashtags_para_perfil_activo()
    assert "#valorant" in tags_val
    assert "#leagueoflegends" not in tags_val

    monkeypatch.setattr(main, "_cargar_config_seguro", lambda: {"perfil_juego": "lol"})
    tags_lol = main._hashtags_para_perfil_activo()
    assert "#leagueoflegends" in tags_lol
