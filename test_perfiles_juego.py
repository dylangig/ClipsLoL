"""Tests unitarios para perfiles_juego.py (LoL, Valorant, Otro juego)."""

import config_utils
import main
import perfiles_juego as pj


def test_normalizar_perfil_juego():
    assert pj.normalizar_perfil_juego(None) == "lol"
    assert pj.normalizar_perfil_juego("") == "lol"
    assert pj.normalizar_perfil_juego("LoL") == "lol"
    assert pj.normalizar_perfil_juego("valorant") == "valorant"
    assert pj.normalizar_perfil_juego("VAL") == "valorant"
    assert pj.normalizar_perfil_juego("generico") == "generico"
    assert pj.normalizar_perfil_juego("Otro") == "generico"
    assert pj.normalizar_perfil_juego("desconocido") == "lol"


def test_flags_y_prompts_por_perfil():
    assert pj.usa_logger_cliente({"perfil_juego": "lol"}) is True
    assert pj.usa_radar_camara({"perfil_juego": "lol"}) is True

    assert pj.usa_logger_cliente({"perfil_juego": "valorant"}) is False
    assert pj.usa_radar_camara({"perfil_juego": "valorant"}) is False

    assert pj.usa_logger_cliente({"perfil_juego": "generico"}) is False
    assert pj.usa_radar_camara({"perfil_juego": "generico"}) is False

    cpp_val, fw_val = pj.obtener_whisper_prompts({"perfil_juego": "valorant"})
    assert "Valorant" in cpp_val and "clutch" in cpp_val.lower()
    assert "Valorant" in fw_val and "spike" in fw_val.lower()


def test_prompt_cortes_se_adapta_al_perfil():
    p_lol = main._prompt_cortes("[00:01:00] hola", 1, 1, perfil_juego=pj.PERFILES_JUEGO["lol"])
    assert "League of Legends" in p_lol
    assert "Grieta del Invocador" in p_lol

    p_val = main._prompt_cortes("[00:01:00] clutch!", 1, 1, perfil_juego=pj.PERFILES_JUEGO["valorant"])
    assert "Valorant" in p_val
    assert "Clutches" in p_val
    assert "Grieta del Invocador" not in p_val

    p_gen = main._prompt_cortes("[00:01:00] vamos!", 1, 1, perfil_juego=pj.PERFILES_JUEGO["generico"])
    assert "videojuegos" in p_gen
    assert "Grieta del Invocador" not in p_gen


def test_default_config_incluye_perfil_lol():
    merged = config_utils.merge_config_defaults({})
    assert merged["perfil_juego"] == "lol"
