import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import generador_copy
import main
import titulos_ia


_EMOJI_RE = re.compile(r"[\U0001F000-\U0001FAFF\U00002600-\U000027BF]")


def test_lote_5_ganchos_distintos_sin_repetir():
    titulos_ia.ganchos_usados_lote.clear()
    hooks = []
    for _ in range(5):
        h = titulos_ia.generar_texto_portada(
            "Zaahen double kill", campeon="Zaahen", evento="Double Kill",
            categoria="multikill", api_key="",
        )
        hooks.append(h)
    assert len(set(hooks)) == 5
    assert "Se le fue de las manos." not in hooks


def test_generador_ideas_formato_y_gancho_personalizado():
    ideas = titulos_ia.generar_ideas_gancho("Zaahen double kill", campeon="Zaahen", cantidad=4)
    assert len(ideas) == 4
    for idea in ideas:
        assert 3 <= len(idea.split()) <= 6
        assert len(idea) <= 34
        assert _EMOJI_RE.search(idea) is None
    custom = ideas[0]
    ctx = {"campeon": "Zaahen", "jugada": "Double Kill", "gancho_overlay": custom}
    copy = generador_copy.generar_copy_clip(ctx, config={})
    assert copy["gancho_overlay"] == custom


def test_carpetas_por_campeon_y_titulo_limpio(tmp_path):
    clips = tmp_path / "Clips_Listos"
    clips.mkdir()
    c1 = main.resolver_carpeta_partida(campeon="Zaahen", fecha="06-12", clips_dir=clips, crear=True, campeon_fuente="riot")
    c2 = main.resolver_carpeta_partida(campeon="Zaahen", fecha="06-12", clips_dir=clips, crear=True, campeon_fuente="riot")
    c3 = main.resolver_carpeta_partida(campeon="Wukong", fecha="06-12", clips_dir=clips, crear=True, campeon_fuente="riot")
    assert c1.name == "Zaahen Game 1 06-12"
    assert c2.name == "Zaahen Game 2 06-12"
    assert c3.name == "Wukong Game 1 06-12"
    tyt = generador_copy.generar_titulo_yt_unificado("Zaahen", "Double Kill", "Hook corto.")
    assert "Game" not in tyt