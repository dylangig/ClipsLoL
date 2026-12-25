import json
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import titulos_ia


def _fake_urlopen(payload):
    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return json.dumps(payload).encode("utf-8")

    return _Resp()


def test_limpieza_comillas_hashtags():
    payload = {
        "candidates": [
            {"content": {"parts": [{"text": '\"#viral Título con #lol"\\n"Opción 2 #x"\\nOpción 3'}]}}
        ]
    }
    with patch("urllib.request.urlopen", return_value=_fake_urlopen(payload)):
        ops = titulos_ia.generar_opciones_titulo("el adc entra y se muere", api_key="KEY", cantidad=3)
    assert len(ops) == 3
    for op in ops:
        assert "#" not in op
        assert '"' not in op
        assert len(op) <= 52


def test_limite_estricto_52():
    largo = "A" * 80
    payload = {"candidates": [{"content": {"parts": [{"text": f"{largo}\\nSegunda opcion\\nTercera opcion"}]}}]}
    with patch("urllib.request.urlopen", return_value=_fake_urlopen(payload)):
        ops = titulos_ia.generar_opciones_titulo("nota", api_key="KEY", cantidad=3)
    assert all(len(o) <= 52 for o in ops)


def test_notas_cortas():
    payload = {"candidates": [{"content": {"parts": [{"text": "Cuando tu ADC entra 1v4 sin avisar\\nOpcion B\\nOpcion C"}]}}]}
    with patch("urllib.request.urlopen", return_value=_fake_urlopen(payload)):
        ops = titulos_ia.generar_opciones_titulo("el adc entra y se muere", api_key="KEY", cantidad=3)
    assert len(ops) == 3
    assert all(isinstance(o, str) and o for o in ops)


def test_fallback_sin_api_key():
    ops = titulos_ia.generar_opciones_titulo("el adc entra y se muere", api_key="", cantidad=3)
    assert len(ops) == 3
    assert all(len(o) <= 52 for o in ops)
    # unicidad
    assert len({o.lower() for o in ops}) == 3


def test_normalizar_transcripcion_lol():
    txt = "viene taliza y sajen a ganquear al llone en top"
    norm = titulos_ia.normalizar_transcripcion_lol(txt)
    assert "Taliyah" in norm
    assert "Zaahen" in norm
    assert "gankear" in norm
    assert "Yone" in norm


def test_construir_caption_tiktok_sin_duplicados_ni_parati():
    cap = titulos_ia.construir_caption_tiktok(
        gancho_o_titulo="Lo borró en un segundo.",
        descripcion="Duelo en top con Zaahen",
        cta="Seguime para más jugadas y streams en vivo",
        link_canal="https://www.twitch.tv/mi_canal",
        campeon="Zaahen",
        hashtags="#leagueoflegends #lol #parati #Shorts",
    )
    lineas = cap.splitlines()
    assert lineas[0] == "Lo borró en un segundo."
    assert "Duelo en top con Zaahen" in lineas[1]
    assert "en vivo Streams en vivo" not in cap
    assert "#parati" not in cap.lower()
    assert "#shorts" not in cap.lower()
    assert "#zaahen" in cap.lower()
    assert "mi_canal" in cap

    cap_sin_link = titulos_ia.construir_caption_tiktok(
        gancho_o_titulo="Lo borró en un segundo.",
        cta="¿Lo peleabas o te ibas?",
        link_canal="",
        campeon="Yone",
    )
    assert "twitch" not in cap_sin_link.lower()
    assert "#yone" in cap_sin_link.lower()


def test_construir_descripcion_youtube_sin_emojis():
    desc = titulos_ia.construir_descripcion_youtube(
        descripcion="🎮 Jugada limpia en top 💬",
        cta="Seguime para más jugadas 🔴",
        link_canal="https://twitch.tv/mi_canal",
        campeon="Taliyah",
    )
    for em in ("🎮", "💬", "🔴"):
        assert em not in desc
    assert "Streams en vivo: https://twitch.tv/mi_canal" in desc
    assert "#taliyah" in desc.lower()
    assert "#Shorts" in desc
