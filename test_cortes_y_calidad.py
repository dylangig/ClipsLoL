import os
from pathlib import Path

import main


def test_pelea_arranca_temprano_y_tope_mantiene_t_start():
    eventos = [
        {"vod_sec": 100.0, "game_sec": 100.0, "etiqueta": "Kill (aliado)", "prioridad": 1, "score": 7.0, "champion": "X"},
        {"vod_sec": 114.0, "game_sec": 114.0, "etiqueta": "Solokill", "prioridad": 2, "score": 8.0, "champion": "X"},
    ]
    cortes = main._agrupar_eventos_riot(eventos)
    assert cortes, "deberia agrupar la pelea"
    c = cortes[0]
    t_start = c.get("t_start", c["inicio"])
    assert t_start <= 86.0, f"t_start={t_start} > 86"
    # duracion maxima: recortar solo final
    c2 = dict(c)
    c2["fin"] = c["inicio"] + 100.0
    main.recortar_duracion_maxima(c2, tope=45.0)
    assert c2["t_end"] == c["inicio"] + 100.0
    assert c2["t_start"] == c["inicio"] + 55.0
    assert (c2["t_end"] - c2["t_start"]) <= 45.0


def test_objetivo_solo_se_descarta_con_kill_se_conserva():
    partida_sin = {
        "meta": {"inicio_epoch": 0, "jugador": "me#tag", "jugadores": [{"nombres": ["me"], "campeon": "X"}]},
        "eventos": [
            {"epoch": 50.0, "game_time": 50.0, "ev": {"EventName": "DragonKill", "KillerName": "me", "Stolen": "False"}},
        ],
        "ruta": None,
    }
    evs_sin = main._extraer_eventos_cliente(partida_sin, 0.0, 1000.0)
    assert not any("Dragón" in (e.get("etiqueta") or "") or "Dragon" in (e.get("etiqueta") or "") for e in evs_sin)

    partida_con = {
        "meta": {"inicio_epoch": 0, "jugador": "me#tag", "jugadores": [{"nombres": ["me"], "campeon": "X"}]},
        "eventos": [
            {"epoch": 50.0, "game_time": 50.0, "ev": {"EventName": "DragonKill", "KillerName": "me", "Stolen": "False"}},
            {"epoch": 60.0, "game_time": 60.0, "ev": {"EventName": "ChampionKill", "KillerName": "other"}},
        ],
        "ruta": None,
    }
    evs_con = main._extraer_eventos_cliente(partida_con, 0.0, 1000.0)
    assert any("Dragón" in (e.get("etiqueta") or "") or "Dragon" in (e.get("etiqueta") or "") for e in evs_con)

    # BaronKill sin kill ni voz se descarta
    partida_baron = {
        "meta": {"inicio_epoch": 0, "jugador": "me#tag", "jugadores": [{"nombres": ["me"], "campeon": "X"}]},
        "eventos": [
            {"epoch": 10.0, "game_time": 10.0, "ev": {"EventName": "BaronKill", "KillerName": "me", "Stolen": "False"}},
        ],
        "ruta": None,
    }
    evs_baron = main._extraer_eventos_cliente(partida_baron, 0.0, 1000.0)
    assert not any("Baron" in (e.get("etiqueta") or "") for e in evs_baron)


def test_reaccion_graciosa_genera_candidato():
    segs = [{"inicio": 50.0, "fin": 52.0, "texto": "jajajaja que jugada"}]
    cands = main._detectar_reacciones_graciosas(None, segs, [])
    assert any(c.get("categoria") == "reaccion_graciosa" or c.get("categoria_evento") == "reaccion_graciosa" for c in cands)


def test_top_n_cero_pasa_todos_mayores_6_2():
    clips = [
        {"inicio": 10.0, "fin": 30.0, "score": 6.2},
        {"inicio": 100.0, "fin": 120.0, "score": 7.0},
        {"inicio": 200.0, "fin": 220.0, "score": 5.0},
        {"inicio": 300.0, "fin": 320.0, "score": 9.0},
    ]
    sel = main.seleccionar_top_clips(clips, top_n=0, score_minimo=6.2)
    assert len(sel) == 3
    assert all((c.get("score_vision") if c.get("score_vision") is not None else c.get("score")) >= 6.2 for c in sel)


def test_timestamp_obs_tiene_prioridad_sobre_mtime_e_info_json(tmp_path):
    from datetime import datetime
    import detector_jugadas

    vod = tmp_path / "2026-12-07 23-23-00.mp4"
    vod.write_bytes(b"fake")
    # Incluso con un .info.json y mtime distinto, debe usar el timestamp OBS del nombre.
    (tmp_path / "2026-12-07 23-23-00.info.json").write_text('{"timestamp": 1700000000}', encoding="utf-8")
    os.utime(vod, (1800000000, 1800000000))

    ts, fuente = detector_jugadas._obtener_inicio_vod_epoch(vod, 3600.0)
    esperado = datetime(2026, 12, 7, 23, 23, 0).timestamp()
    assert abs(ts - esperado) < 1.0
    assert "OBS" in fuente


def test_ventanas_elasticas_teamfight_vs_solokill():
    import detector_jugadas

    # Solokill aislada: ventana <= 35 s
    ev_solo = [{"vod_sec": 100.0, "game_sec": 300.0, "etiqueta": "Solokill", "prioridad": 2, "score": 8.0, "champion": "Zaahen"}]
    c_solo = detector_jugadas._agrupar_eventos_riot(ev_solo)[0]
    assert c_solo["es_teamfight"] is False
    assert 20.0 <= (c_solo["fin"] - c_solo["inicio"]) <= 35.0
    assert not str(c_solo["razon"]).startswith("Detectado por")
    assert len(c_solo["ganchos"]) == 3

    # Teamfight extendida (35 s entre primera y última kill): 20s pre + 35s + 10s post = 65s (<= 70s)
    ev_tf = [
        {"vod_sec": 200.0, "game_sec": 600.0, "etiqueta": "Kill", "prioridad": 1, "score": 7.0, "champion": "Jax", "victima_campeon": "Darius"},
        {"vod_sec": 218.0, "game_sec": 618.0, "etiqueta": "Double Kill", "prioridad": 3, "score": 8.5, "champion": "Jax"},
        {"vod_sec": 235.0, "game_sec": 635.0, "etiqueta": "Triple Kill", "prioridad": 4, "score": 9.2, "champion": "Jax"},
    ]
    c_tf = detector_jugadas._agrupar_eventos_riot(ev_tf)[0]
    assert c_tf["es_teamfight"] is True
    assert abs(c_tf["inicio"] - 180.0) < 0.01
    assert abs(c_tf["fin"] - 245.0) < 0.01
    assert (c_tf["fin"] - c_tf["inicio"]) <= 70.0


def test_enriquecer_jugadas_ia_lote_y_fallback(monkeypatch):
    import json
    import detector_jugadas

    cortes = detector_jugadas._agrupar_eventos_riot([
        {"vod_sec": 50.0, "game_sec": 200.0, "etiqueta": "Solokill", "prioridad": 2, "score": 8.0, "champion": "Zaahen", "victima_campeon": "Jax"},
        {"vod_sec": 150.0, "game_sec": 300.0, "etiqueta": "Double Kill", "prioridad": 3, "score": 8.8, "champion": "Aurora", "victima_campeon": "Ahri"},
    ])
    monkeypatch.setattr(detector_jugadas, "_hay_api_key_ia_configurada", lambda: True)
    fake_resp = json.dumps([
        {
            "id": 0,
            "titulo_corto": "Outplay bajo torre vs Jax",
            "descripcion": "Zaahen castiga el diveo de Jax al minuto 03:20 y se queda con la solokill.",
            "ganchos": ["Diveo castigado vs Jax", "No respetó a Zaahen", "1v1 al límite bajo torre"],
        },
        {
            "id": 1,
            "titulo_corto": "Doble explosiva con Aurora en rio",
            "descripcion": "Aurora borra a Ahri y da vuelta el 2v2 en el río con la ulti.",
            "ganchos": ["Doble limpia con Aurora", "Esa ulti de Aurora cerró todo", "2v2 dado vuelta en segundos"],
        },
    ])
    monkeypatch.setattr(detector_jugadas, "_llm_chat", lambda *a, **k: (fake_resp, "gemini/test"))

    out = detector_jugadas.enriquecer_jugadas_con_ia(cortes)
    assert out[0]["titulo_corto"] == "Outplay bajo torre vs Jax"
    assert out[1]["titulo_corto"] == "Doble explosiva con Aurora en rio"
    assert "Detectado por" not in out[0]["descripcion"]
    assert len(out[0]["ganchos"]) == 3
    assert out[0]["titulo_corto"] != out[1]["titulo_corto"]


def test_refinar_ventana_teamfight_gemini_mock(monkeypatch, tmp_path):
    import ia_clientes

    vod = tmp_path / "vod.mp4"
    vod.write_bytes(b"fake")
    grilla_falsa = tmp_path / "grilla.jpg"
    grilla_falsa.write_bytes(b"\xff\xd8\xff\xd9")

    tiempos = [float(100 + i * 2) for i in range(25)]  # 100s..148s (48s)
    monkeypatch.setattr(ia_clientes, "extraer_grilla_vision_pelea", lambda *a, **k: (grilla_falsa, tiempos))
    monkeypatch.setattr(
        ia_clientes,
        "_llm_http_chat",
        lambda *a, **k: ('{"frame_inicio": 4, "frame_fin": 20, "motivo": "engage y cierre"}', "stop", 500),
    )
    monkeypatch.setattr(ia_clientes, "_registrar_uso", lambda *a, **k: None)

    corte = {"inicio": 100.0, "fin": 148.0, "momentos": [116.0, 134.0], "es_teamfight": True}
    cfg = {"proveedores": {"gemini": "FAKE_KEY"}, "duracion_max_teamfight": 70.0}
    ref = ia_clientes.refinar_ventana_teamfight_gemini(vod, corte, 500.0, config=cfg, margen_seguro_s=2.0)
    assert ref.get("refinado_vision") is True
    assert 100.0 < ref["inicio"] <= 110.0
    assert 138.0 <= ref["fin"] < 148.0
