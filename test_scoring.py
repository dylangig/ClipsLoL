import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import main


def test_baron_sin_pelea_bajo():
    score = main.calcular_score_evento("BARON_KILL", stolen=False, kills_ventana=0, enemigos_muertos=0)
    assert score < 6.5


def test_double_kill_1v3_supera_nashor():
    baron = main.calcular_score_evento("BARON_KILL", stolen=False, kills_ventana=0)
    dk = main.calcular_score_evento("Double Kill", aliados=0, enemigos=3)
    assert dk > 8.5
    assert dk > baron


def test_baron_robo_con_pelea():
    score = main.calcular_score_evento("BARON_KILL", stolen=True, kills_ventana=3)
    assert score >= 8.5