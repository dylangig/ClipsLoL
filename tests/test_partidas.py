import json
from pathlib import Path

import main


def _setup(tmp_path, monkeypatch):
    base = tmp_path / "App"
    clips = base / "Clips_Listos"
    clips.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(main, "BASE_DIR", base)
    monkeypatch.setattr(main, "CLIPS_DIR", clips)
    return base, clips


def test_dos_partidas_distintas_mismo_dia(tmp_path, monkeypatch):
    base, clips = _setup(tmp_path, monkeypatch)
    c1 = main.resolver_carpeta_partida("Zaahen", "05-12", "game1", campeon_fuente="riot")
    c2 = main.resolver_carpeta_partida("Zaahen", "05-12", "game2", campeon_fuente="riot")
    assert c1.name == "Zaahen Game 1 05-12"
    assert c2.name == "Zaahen Game 2 05-12"
    # metadata con game_id
    assert (c1 / "metadata.json").exists()
    meta = json.loads((c1 / "metadata.json").read_text(encoding="utf-8"))
    assert meta.get("game_id") == "game1"


def test_reutiliza_carpeta_con_mismo_game_id(tmp_path, monkeypatch):
    base, clips = _setup(tmp_path, monkeypatch)
    c1 = main.resolver_carpeta_partida("Zaahen", "05-12", "game1", campeon_fuente="riot")
    c1b = main.resolver_carpeta_partida("Zaahen", "05-12", "game1", campeon_fuente="riot")
    assert c1b == c1
    assert c1b.name == "Zaahen Game 1 05-12"


def test_segundo_vod_continua_en_partida_3(tmp_path, monkeypatch):
    base, clips = _setup(tmp_path, monkeypatch)
    main.resolver_carpeta_partida("Zaahen", "05-12", "game1", campeon_fuente="riot")
    main.resolver_carpeta_partida("Zaahen", "05-12", "game2", campeon_fuente="riot")
    c3 = main.resolver_carpeta_partida("Zaahen", "05-12", "game3", campeon_fuente="riot")
    assert c3.name == "Zaahen Game 3 05-12"


def test_nombre_partida_devuelve_str(tmp_path, monkeypatch):
    base, clips = _setup(tmp_path, monkeypatch)
    video = tmp_path / "2026-12-05 10-00-00.mp4"
    video.write_bytes(b"x")
    corte = {"champion": "Zaahen", "game_id": "gX"}
    name = main.nombre_partida(video, corte)
    assert name == "Zaahen Game 1 05-12"
    assert isinstance(name, str)


def test_carpeta_partida_vision_usa_partida(tmp_path, monkeypatch):
    base, clips = _setup(tmp_path, monkeypatch)
    c = main.resolver_carpeta_partida("Zaahen", "05-12", "g1", campeon_fuente="vision")
    assert c.name == "Partida 1 05-12"
    c2 = main.resolver_carpeta_partida("Zaahen", "05-12", "g2", campeon_fuente="")
    assert c2.name == "Partida 2 05-12"


def test_subcarpetas_por_partida_y_escanear_galeria_anidada(tmp_path, monkeypatch):
    import gui

    base, clips = _setup(tmp_path, monkeypatch)
    monkeypatch.setattr(gui, "CLIPS_DIR", clips, raising=False)
    monkeypatch.setenv("CLIPS_DIR", str(clips))

    cortes = [
        {"inicio": 40.0, "fin": 68.0, "titulo": "Solo Jax 1", "champion": "Jax", "game_id": "partida_1"},
        {"inicio": 120.0, "fin": 150.0, "titulo": "Solo Jax 2", "champion": "Jax", "game_id": "partida_1"},
        {"inicio": 900.0, "fin": 940.0, "titulo": "Doble Aurora", "champion": "Aurora", "game_id": "partida_2"},
        {"inicio": 1800.0, "fin": 1850.0, "titulo": "Triple Zaahen", "champion": "Zaahen", "game_id": "partida_3"},
    ]
    plan = main._planificar_subcarpetas_partidas(cortes)
    assert [(sub, idx) for _, sub, idx in plan] == [
        ("Partida_01_Jax", 1),
        ("Partida_01_Jax", 2),
        ("Partida_02_Aurora", 1),
        ("Partida_03_Zaahen", 1),
    ]

    # Simular carpetas generadas en Clips_Listos/<vod>/Partida_XX_<Campeon>/Clip_YY_...
    vod_id = "2026-12-07 23-23-00"
    for corte, sub, idx in plan:
        cdir = clips / vod_id / sub / f"Clip_{idx:02d}_{corte['champion']}"
        cdir.mkdir(parents=True, exist_ok=True)
        (cdir / "video.mp4").write_bytes(b"mp4")

    grupos = gui.escanear_clips()
    nombres_grupos = {g[0] for g in grupos}
    assert f"{vod_id} / Partida_01_Jax" in nombres_grupos
    assert f"{vod_id} / Partida_02_Aurora" in nombres_grupos
    assert f"{vod_id} / Partida_03_Zaahen" in nombres_grupos
    jax_clips = dict(grupos)[f"{vod_id} / Partida_01_Jax"]
    assert [n for n, _ in jax_clips] == ["Clip_01_Jax", "Clip_02_Jax"]
