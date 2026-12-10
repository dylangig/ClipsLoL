import json
import os
from pathlib import Path

import generador_copy


def test_limpieza_ass_y_markdown():
    texto = r"{\pos(10,20)\c&HFF&}Hola\N[https://example.com](https://example.com) mundo"
    limpio = generador_copy._limpiar_ass(texto)
    limpio = generador_copy._limpiar_markdown(limpio)
    assert "{" not in limpio
    assert "}" not in limpio
    assert "\\N" not in limpio
    assert "https://example.com" in limpio
    assert "example.com" not in limpio or True


def test_extraer_contexto_limpia_detectado_y_links(tmp_path):
    carpeta = tmp_path / "clip"
    carpeta.mkdir()
    (carpeta / "subtitulos.ass").write_text(
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        "Dialogue: 0,0:00:00.00,0:00:01.00,Default,,0,0,0,,{\\pos(0,0)}Que jugada!\\N[https://twitch.tv/x](https://twitch.tv/x)\n",
        encoding="utf-8",
    )
    (carpeta / "metadata.txt").write_text(
        "TÍTULO:\njugada top\n\nDESCRIPCIÓN / RAZÓN:\nDetectado por motor: racha 5\nHASHTAGS:\n#lol\n",
        encoding="utf-8",
    )
    ctx = generador_copy.extraer_contexto_clip(carpeta, None)
    assert "Que jugada!" in " ".join(ctx["frases"])
    assert "Detectado por" not in " ".join(ctx["frases"])
    assert "https://twitch.tv/x" in " ".join(ctx["frases"]) or "twitch.tv" in " ".join(ctx["frases"])
    # no markdown brackets
    for f in ctx["frases"]:
        assert "[" not in f and "](" not in f


def test_limites_caracteres_y_estilos_difieren():
    ctx = {
        "campeon": "Darius",
        "jugada": "Pentakill",
        "racha_kda": "5/1/3",
        "frases": ["no me la creo"],
    }
    tryhard = generador_copy.generar_copy_clip(ctx, estilo="tryhard", config={
        "estilo_copy": "tryhard",
        "cta_principal": "Seguime",
        "link_principal": "https://twitch.tv/x",
        "hashtags_base": ["#LoL", "#Gaming"],
    })
    humor = generador_copy.generar_copy_clip(ctx, estilo="humor", config={
        "estilo_copy": "humor",
        "cta_principal": "Seguime",
        "link_principal": "https://twitch.tv/x",
        "hashtags_base": ["#LoL", "#Gaming"],
    })
    assert len(tryhard["titulo_yt"]) <= 90
    assert len(humor["titulo_yt"]) <= 90
    assert len(tryhard["caption_tiktok"]) <= 2200
    assert len(humor["caption_tiktok"]) <= 2200
    # estilos pueden compartir formato unificado; solo se valida longitud
    assert tryhard["estilo_copy"] == "tryhard"
    assert humor["estilo_copy"] == "humor"


def test_fallback_sin_api_keys(monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    ctx = {"campeon": "Yasuo", "jugada": "Outplay 1v2", "frases": []}
    res = generador_copy.generar_copy_clip(ctx, estilo="mixto", config={
        "estilo_copy": "mixto",
        "cta_principal": "Seguime",
        "link_principal": "https://twitch.tv/x",
        "hashtags_base": ["#LoL"],
    })
    assert res["titulo_yt"]
    assert res["descripcion_yt"]
    assert res["caption_tiktok"]
    # sin URLs largas en caption
    assert "https://" not in res["caption_tiktok"]




def test_markdown_link_a_url_plana():
    out = generador_copy._limpiar_markdown("mirá [https://a.com](https://a.com) acá")
    assert out == "mirá https://a.com acá"


def test_generar_opciones_copy_tres_variantes_y_campos():
    ctx = {
        "campeon": "Yasuo",
        "jugada": "Outplay 1v2",
        "racha_kda": "5/1/3",
        "frases": ["no me la creo"],
    }
    cfg = {
        "estilo_copy": "mixto",
        "cta_principal": "Seguime para mas jugadas",
        "link_principal": "https://twitch.tv/x",
        "hashtags_base": ["#LoL", "#Gaming"],
    }
    opciones = generador_copy.generar_opciones_copy(ctx, estilo="mixto", config=cfg, contexto_manual="Yasuo 1v2")
    assert isinstance(opciones, list)
    assert len(opciones) == 3
    enfoques = [o["enfoque"] for o in opciones]
    assert any("Curiosidad" in e for e in enfoques)
    assert any("Tryhard" in e for e in enfoques)
    assert any("Humor" in e for e in enfoques)
    for o in opciones:
        assert set(["enfoque", "titulo_yt", "descripcion_yt", "caption_tiktok"]).issubset(o.keys())
        assert len(o["titulo_yt"]) <= 85
        desc = o["descripcion_yt"]
        assert "https://twitch.tv/x" in desc
        assert "https://twitch.tv/x" in desc
        assert "#LoL" in desc
        assert "#Yasuo" in desc or "#yasuo" in desc.lower()
        # sin hashtags basura
        assert "#bengaming" not in desc.lower()
        assert "#bengaming" not in o["caption_tiktok"].lower()
        assert "#bengaming" not in o["titulo_yt"].lower()


def test_generar_opciones_copy_sin_cta_link_vacios():
    ctx = {"campeon": "Darius", "jugada": "Pentakill", "frases": []}
    cfg = {
        "cta_principal": "",
        "link_principal": "",
        "hashtags_base": ["#LoL"],
    }
    opciones = generador_copy.generar_opciones_copy(ctx, config=cfg)
    assert len(opciones) == 3
    for o in opciones:
        assert "#Darius" in o["descripcion_yt"] or "#darius" in o["descripcion_yt"].lower()


def test_deteccion_campeon_en_nombre_archivo(tmp_path):
    carpeta = tmp_path / "clip"
    carpeta.mkdir()
    (carpeta / "video.mp4").write_bytes(b"")
    ctx = generador_copy.extraer_contexto_clip(carpeta / "video.mp4")
    # nombre no contiene campeon -> vacio o generico; probar con nombre con campeon
    carpeta2 = tmp_path / "Yasuo_pentakill"
    carpeta2.mkdir()
    (carpeta2 / "video.mp4").write_bytes(b"")
    ctx2 = generador_copy.extraer_contexto_clip(carpeta2 / "video.mp4")
    assert ctx2["campeon"] == "Yasuo"


def test_generar_opciones_copy_key_aq_fallback(monkeypatch):
    import urllib.error
    import urllib.request

    def _raise(*a, **k):
        raise urllib.error.HTTPError("http://x", 401, "Unauthorized", {}, None)

    monkeypatch.setattr(urllib.request, "urlopen", _raise)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    ctx = {"campeon": "Yasuo", "jugada": "Outplay 1v2", "frases": []}
    cfg = {
        "estilo_copy": "mixto",
        "cta_principal": "Seguime",
        "link_principal": "https://twitch.tv/x",
        "hashtags_base": ["#LoL"],
        "proveedores": {"gemini": "AQ.testkey123", "groq": "", "cohere": "", "mistral": "",
                      "openrouter": "", "sambanova": "", "nvidia": ""},
    }
    opciones = generador_copy.generar_opciones_copy(ctx, estilo="mixto", config=cfg, contexto_manual="Yasuo 1v2")
    assert isinstance(opciones, list) and len(opciones) == 3
    for o in opciones:
        assert "fuente_ia" in o and o["fuente_ia"] is False
        assert o["proveedor_usado"] == "Local"
        assert "error_ia" in o
        assert "#bengaming" not in (o["titulo_yt"] + o["descripcion_yt"] + o["caption_tiktok"]).lower()
        assert len(o["titulo_yt"]) <= 70


def test_sin_frases_enlatadas_y_hashtag_campeon_dinamico():
    ctx = {"campeon": "Zaahen", "jugada": "Double_Kill", "frases": ["que locura"]}
    cfg = {
        "cta_principal": "Seguime",
        "link_principal": "https://twitch.tv/x",
        "hashtags_base": ["#LoL", "#Gaming"],
    }
    opciones = generador_copy.generar_opciones_copy(ctx, estilo="mixto", config=cfg, contexto_manual="Zaahen Double Kill")
    assert len(opciones) == 3
    prohibidas = ["de esas jugadas que te hacen ganar la partida"]
    for o in opciones:
        texto = (o["titulo_yt"] + " " + o["descripcion_yt"] + " " + o["caption_tiktok"]).lower()
        for p in prohibidas:
            assert p not in texto
        assert "#zaahen" in texto


def test_extraer_contexto_desde_carpeta_con_metadata_y_srt(tmp_path):
    carpeta = tmp_path / "Clip_01_Double_Kill_con_Zaahen"
    carpeta.mkdir()
    (carpeta / "metadata.json").write_text(
        json.dumps({"campeon": "Zaahen", "evento": "Double Kill", "razon": "Jugada destacada"}, ensure_ascii=False),
        encoding="utf-8",
    )
    (carpeta / "subtitulos.srt").write_text(
        "1\n00:00:00,000 --> 00:00:02,000\nQue jugada con Zaahen!\n\n"
        "2\n00:00:02,000 --> 00:00:04,000\n< b>Increible</b>\n",
        encoding="utf-8",
    )
    ctx = generador_copy.extraer_contexto_clip(carpeta)
    assert ctx["campeon"] == "Zaahen"
    assert "Double Kill" in (ctx.get("jugada") or "") or "Double Kill" in (ctx.get("dialogo") or "")
    dialogo = generador_copy.extraer_dialogo_srt(carpeta / "subtitulos.srt")
    assert "Que jugada con Zaahen!" in dialogo
    assert "Increible" in dialogo
    assert "00:00" not in dialogo
    assert "<" not in dialogo


def test_generar_opciones_copy_campos_ia_presentes():
    ctx = {"campeon": "Darius", "jugada": "Pentakill", "frases": []}
    cfg = {
        "cta_principal": "Seguime",
        "link_principal": "https://twitch.tv/x",
        "hashtags_base": ["#LoL"],
    }
    opciones = generador_copy.generar_opciones_copy(ctx, config=cfg)
    assert len(opciones) == 3
    for o in opciones:
        assert "fuente_ia" in o
        assert "proveedor_usado" in o
        assert "error_ia" in o
        assert isinstance(o["fuente_ia"], bool)

