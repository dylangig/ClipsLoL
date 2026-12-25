import json
from pathlib import Path

import pytest

import publicador


def _make_clip(listos: Path, name: str, score) -> Path:
    clip = listos / name
    clip.mkdir(parents=True, exist_ok=True)
    (clip / "video.mp4").write_bytes(b"fake")
    (clip / "metadata.json").write_text(
        json.dumps({"score": score}, ensure_ascii=False), encoding="utf-8"
    )
    (clip / "subtitulos.srt").write_text(
        "1\n00:00:00,000 --> 00:00:01,000\nhola\n", encoding="utf-8"
    )
    return clip


def test_auto_relleno_selecciona_mejor(monkeypatch, tmp_path):
    base = tmp_path
    listos = base / "Clips_Listos"
    cola = base / "Clips_Para_Publicar"
    listos.mkdir(parents=True)
    cola.mkdir(parents=True)

    _make_clip(listos, "low", 3)
    _make_clip(listos, "high", 9)

    config = {"auto_rellenar_cola": True, "puntaje_minimo_auto": 0}
    (base / "config.json").write_text(json.dumps(config), encoding="utf-8")

    import generador_copy

    monkeypatch.setattr(generador_copy, "extraer_contexto_clip", lambda clip: {"clip": str(clip)})
    monkeypatch.setattr(
        generador_copy,
        "generar_opciones_copy",
        lambda ctx, estilo="mixto", config=None: [
            {"titulo_yt": "TITULO", "descripcion_yt": "DESC", "caption_tiktok": "CAP"}
        ],
    )
    monkeypatch.setattr(publicador, "generador_copy", generador_copy)

    monkeypatch.setattr(publicador, "BASE_DIR", base)
    monkeypatch.setattr(publicador, "REGISTRO_PATH", base / "publicaciones.json")

    res = publicador.auto_rellenar_cola_desde_listos(base, config)
    assert res is not None
    assert (cola / "high").exists()
    assert not (listos / "high").exists()

    meta = json.loads((cola / "high" / "metadata.json").read_text(encoding="utf-8"))
    assert meta["titulo_yt"] == "TITULO"
    assert meta["descripcion_yt"] == "DESC"
    assert meta["caption_tiktok"] == "CAP"


def test_auto_relleno_ignora_publicados(monkeypatch, tmp_path):
    base = tmp_path
    listos = base / "Clips_Listos"
    cola = base / "Clips_Para_Publicar"
    publicados = base / "Clips_Publicados"
    listos.mkdir(parents=True)
    cola.mkdir(parents=True)
    publicados.mkdir(parents=True)

    _make_clip(listos, "already", 10)
    reg = {
        "clips": {
            "already": {
                "youtube": {"estado": "publicado"},
                "tiktok": {"estado": "publicado"},
            }
        },
        "youtube_hoy": {"fecha": publicador._fecha_hoy(), "cantidad": 0},
    }
    (base / "publicaciones.json").write_text(json.dumps(reg), encoding="utf-8")

    _make_clip(listos, "moved", 9)
    import shutil

    shutil.copytree(listos / "moved", publicados / "moved")

    _make_clip(listos, "fresh", 8)

    config = {"auto_rellenar_cola": True, "puntaje_minimo_auto": 0}
    (base / "config.json").write_text(json.dumps(config), encoding="utf-8")

    import generador_copy

    monkeypatch.setattr(generador_copy, "extraer_contexto_clip", lambda clip: {})
    monkeypatch.setattr(
        generador_copy,
        "generar_opciones_copy",
        lambda *a, **k: [{"titulo_yt": "T", "descripcion_yt": "D", "caption_tiktok": "C"}],
    )
    monkeypatch.setattr(publicador, "generador_copy", generador_copy)

    monkeypatch.setattr(publicador, "BASE_DIR", base)
    monkeypatch.setattr(publicador, "REGISTRO_PATH", base / "publicaciones.json")

    res = publicador.auto_rellenar_cola_desde_listos(base, config)
    assert res is not None
    assert (cola / "fresh").exists()
    assert not (cola / "already").exists()
    assert not (cola / "moved").exists()


def test_auto_relleno_respeta_umbral(monkeypatch, tmp_path):
    base = tmp_path
    listos = base / "Clips_Listos"
    cola = base / "Clips_Para_Publicar"
    listos.mkdir(parents=True)
    cola.mkdir(parents=True)

    _make_clip(listos, "low1", 2)
    _make_clip(listos, "low2", 3)

    config = {"auto_rellenar_cola": True, "puntaje_minimo_auto": 5}
    (base / "config.json").write_text(json.dumps(config), encoding="utf-8")

    monkeypatch.setattr(publicador, "BASE_DIR", base)
    monkeypatch.setattr(publicador, "REGISTRO_PATH", base / "publicaciones.json")

    res = publicador.auto_rellenar_cola_desde_listos(base, config)
    assert res is None
    assert not any(cola.iterdir())
    assert (listos / "low1").exists()
    assert (listos / "low2").exists()
