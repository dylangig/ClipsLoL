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


def test_normalizar_cortes_conserva_dos_solokills_cercanas_con_margen(monkeypatch):
    monkeypatch.setattr(main, "_cargar_config_seguro", lambda: {"score_minimo": 6.2, "separacion_minima": 25.0})
    # Solokill 1 en t=100 (86..108) y Solokill 2 en t=135 (121..143): separadas por 35s,
    # el gap entre fin1 (108) e inicio2 (121) es 13s (< 25s), pero ambas tienen ya_tiene_margen=True.
    datos = [
        {"inicio": 86.0, "fin": 108.0, "titulo": "Solokill 1", "razon": "1v1", "score": 7.8, "ya_tiene_margen": True},
        {"inicio": 121.0, "fin": 143.0, "titulo": "Solokill 2", "razon": "1v1", "score": 7.8, "ya_tiene_margen": True},
    ]
    res = main.normalizar_cortes(datos)
    assert len(res) == 2
    assert res[0]["titulo"] == "Solokill 1"
    assert res[1]["titulo"] == "Solokill 2"
    assert all(c.get("ya_tiene_margen") is True for c in res)


def test_asistencias_teamfight_vs_aislada():
    # Teamfight con 2 asistencias del jugador (sin ser KillerName) dentro de AGRUPAR_VENTANA -> genera evento.
    partida_tf = {
        "meta": {"inicio_epoch": 0, "jugador": "me#tag", "jugadores": [
            {"nombres": ["me"], "campeon": "Rumble"},
            {"nombres": ["ally"], "campeon": "LeeSin"},
            {"nombres": ["enemy1"], "campeon": "Jax"},
            {"nombres": ["enemy2"], "campeon": "Ahri"},
        ]},
        "eventos": [
            {"epoch": 100.0, "game_time": 100.0, "ev": {"EventName": "ChampionKill", "KillerName": "ally", "VictimName": "enemy1", "Assisters": ["me"]}},
            {"epoch": 112.0, "game_time": 112.0, "ev": {"EventName": "ChampionKill", "KillerName": "ally", "VictimName": "enemy2", "Assisters": ["me"]}},
        ],
        "ruta": None,
    }
    evs_tf = main._extraer_eventos_cliente(partida_tf, 0.0, 1000.0)
    asist_tf = [e for e in evs_tf if e.get("etiqueta") == "Teamfight (Asistencia)"]
    assert len(asist_tf) == 2
    assert all(abs(e["score"] - 7.2) < 1e-6 for e in asist_tf)

    # 1 asistencia aislada -> NO genera evento.
    partida_aislada = {
        "meta": {"inicio_epoch": 0, "jugador": "me#tag", "jugadores": [
            {"nombres": ["me"], "campeon": "Rumble"},
            {"nombres": ["ally"], "campeon": "LeeSin"},
            {"nombres": ["enemy1"], "campeon": "Jax"},
        ]},
        "eventos": [
            {"epoch": 200.0, "game_time": 200.0, "ev": {"EventName": "ChampionKill", "KillerName": "ally", "VictimName": "enemy1", "Assisters": ["me"]}},
        ],
        "ruta": None,
    }
    evs_aislada = main._extraer_eventos_cliente(partida_aislada, 0.0, 1000.0)
    assert evs_aislada == []


def test_limite_clips_efectivo(monkeypatch, capsys):
    import config_utils

    # Clave ausente -> 0 sin aviso
    monkeypatch.setattr(config_utils, "_AVISO_TOP_N_CLIPS_EMITIDO", False)
    assert config_utils.limite_clips_efectivo({}) == 0
    assert capsys.readouterr().out == ""

    # Ambos iguales -> devuelve el valor sin aviso
    monkeypatch.setattr(config_utils, "_AVISO_TOP_N_CLIPS_EMITIDO", False)
    assert config_utils.limite_clips_efectivo({"max_clips_por_vod": 5, "top_n_clips": 5}) == 5
    assert capsys.readouterr().out == ""

    # max_clips_por_vod=0 con top_n_clips=5 -> devuelve 0 y avisa una sola vez
    monkeypatch.setattr(config_utils, "_AVISO_TOP_N_CLIPS_EMITIDO", False)
    assert config_utils.limite_clips_efectivo({"max_clips_por_vod": 0, "top_n_clips": 5}) == 0
    out1 = capsys.readouterr().out
    assert "top_n_clips está obsoleto y se ignora" in out1
    assert config_utils.limite_clips_efectivo({"max_clips_por_vod": 0, "top_n_clips": 5}) == 0
    assert capsys.readouterr().out == ""

    # Valores inválidos (string, negativo, None, bool) -> 0
    assert config_utils.limite_clips_efectivo({"max_clips_por_vod": "invalido"}) == 0
    assert config_utils.limite_clips_efectivo({"max_clips_por_vod": -3}) == 0
    assert config_utils.limite_clips_efectivo({"max_clips_por_vod": None}) == 0
    assert config_utils.limite_clips_efectivo({"max_clips_por_vod": True}) == 0


def test_config_ignora_top_n_y_perfil_retencion_no_altera_tope(monkeypatch, tmp_path):
    import json
    import config_utils
    import gui

    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(
        json.dumps({"max_clips_por_vod": 0, "top_n_clips": 5}, indent=2),
        encoding="utf-8",
    )
    monkeypatch.setattr(gui, "_config_path", lambda: cfg_path)

    cargado = gui.cargar_config()
    assert "top_n_clips" not in cargado
    assert cargado["max_clips_por_vod"] == 0
    assert config_utils.limite_clips_efectivo(cargado) == 0

    # guardar_config no vuelve a escribir top_n_clips
    gui.guardar_config({**cargado, "top_n_clips": 5})
    en_disco = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert "top_n_clips" not in en_disco
    assert en_disco["max_clips_por_vod"] == 0

    # aplicar_perfil_retencion no altera max_clips_por_vod=0 ni reintroduce top_n_clips
    gui.aplicar_perfil_retencion()
    tras_retencion = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert tras_retencion["max_clips_por_vod"] == 0
    assert "top_n_clips" not in tras_retencion
    assert config_utils.limite_clips_efectivo(tras_retencion) == 0


def test_embudo_recorte_max_por_vod_y_sin_recortes(capsys):
    import detector_jugadas

    cortes = [
        {"inicio": 10.0, "fin": 30.0, "score": 9.5, "titulo": "Penta"},
        {"inicio": 50.0, "fin": 70.0, "score": 8.5, "titulo": "Triple"},
        {"inicio": 90.0, "fin": 110.0, "score": 8.0, "titulo": "Doble 1"},
        {"inicio": 130.0, "fin": 150.0, "score": 8.0, "titulo": "Doble 2"},
        {"inicio": 170.0, "fin": 190.0, "score": 8.0, "titulo": "Doble 3"},
        {"inicio": 210.0, "fin": 230.0, "score": 7.5, "titulo": "Solo A"},
        {"inicio": 250.0, "fin": 270.0, "score": 7.2, "titulo": "Solo B"},
        {"inicio": 290.0, "fin": 310.0, "score": 7.0, "titulo": "Solo C"},
        {"inicio": 330.0, "fin": 350.0, "score": 6.5, "titulo": "Solo D"},
    ]
    out_cortes = detector_jugadas._recortar_cortes_max_por_vod(cortes, 3)
    assert len(out_cortes) == 3
    assert [c["titulo"] for c in out_cortes] == ["Penta", "Triple", "Doble 1"]
    salida = capsys.readouterr().out
    assert "Jugadas detectadas: 9 → 3 (max_clips_por_vod=3, orden por score)" in salida
    assert "'Doble 2' (8.0)" in salida
    assert "'Doble 3' (8.0)" in salida
    assert "'Solo C' (7.0)" in salida
    assert "'Solo D' (6.5)" not in salida
    assert "empatados con puntaje de corte (8.0): 2" in salida

    # Sin recortes (max_clips_por_vod=0)
    sin_recorte = detector_jugadas._recortar_cortes_max_por_vod(cortes[:3], 0)
    assert len(sin_recorte) == 3
    salida_sr = capsys.readouterr().out
    assert "Jugadas detectadas: 3 → 3 (max_clips_por_vod=0, orden por score, sin recortes)" in salida_sr


def test_embudo_seleccionar_top_clips_conteos_y_sin_recortes(capsys):
    clips = [
        {"inicio": 10.0, "fin": 30.0, "score": 9.0, "titulo": "C1"},
        {"inicio": 40.0, "fin": 60.0, "score": 8.0, "titulo": "C2"},
        {"inicio": 70.0, "fin": 90.0, "score": 7.0, "titulo": "C3"},
        {"inicio": 100.0, "fin": 120.0, "score": 6.5, "titulo": "C4"},
        {"inicio": 130.0, "fin": 150.0, "score": 5.9, "titulo": "C5"},
        {"inicio": 160.0, "fin": 180.0, "score": 4.0, "titulo": "C6"},
    ]
    sel = main.seleccionar_top_clips(clips, top_n=3, score_minimo=6.2)
    assert len(sel) == 3
    out1 = capsys.readouterr().out
    assert "Selección final: 6 → 3" in out1
    assert "score_minimo=6.2: -2" in out1
    assert "tope=3: -1" in out1
    assert "sin recortes" not in out1

    sel_sr = main.seleccionar_top_clips(clips[:3], top_n=0, score_minimo=6.2)
    assert len(sel_sr) == 3
    out2 = capsys.readouterr().out
    assert "Selección final: 3 → 3" in out2
    assert "score_minimo=6.2: -0" in out2
    assert "tope=0: -0" in out2
    assert "sin recortes" in out2


def test_parsear_max_clips_por_vod():
    from ui.config import parsear_max_clips_por_vod

    # Enteros válidos
    assert parsear_max_clips_por_vod("0") == (0, None)
    assert parsear_max_clips_por_vod("15") == (15, None)
    assert parsear_max_clips_por_vod(" 20 ") == (20, None)
    assert parsear_max_clips_por_vod(12) == (12, None)

    # Negativos -> 0 (sin límite)
    assert parsear_max_clips_por_vod("-1") == (0, None)
    assert parsear_max_clips_por_vod("-25") == (0, None)

    # Vacío o None -> mantiene fallback de 20
    assert parsear_max_clips_por_vod("") == (20, None)
    assert parsear_max_clips_por_vod("   ") == (20, None)
    assert parsear_max_clips_por_vod(None) == (20, None)

    # No enteros -> error y valor None
    for invalido in ("abc", "2.5", "10a", "--3", True, False):
        val, err = parsear_max_clips_por_vod(invalido)
        assert val is None
        assert err and "entero" in err.lower()


def test_resumen_tiempos_transcripcion_y_etapas_vod():
    import transcripcion

    res_w = transcripcion.formatear_resumen_transcripcion({
        "audio_s": 2550.0,       # 42.5 min
        "total_s": 300.0,        # 5m 00s -> 8.5x
        "extraccion_s": 36.0,    # 12.0%
        "carga_modelo_s": 54.0,  # 18.0%
        "inferencia_s": 195.0,   # 65.0%
        "ventanas": 53,
    })
    assert "42.5 min" in res_w
    assert "8.5x" in res_w
    assert "53 ventana(s)" in res_w
    assert "extracción 12.0%" in res_w
    assert "carga de modelo 18.0%" in res_w
    assert "inferencia 65.0%" in res_w
    assert "otros 5.0%" in res_w

    # Caso borde: total_s == 0 (no división por cero)
    res_cero = transcripcion.formatear_resumen_transcripcion({"audio_s": 0.0, "total_s": 0.0, "ventanas": 0})
    assert "0.0x" in res_cero

    res_vod = main.formatear_resumen_etapas_vod(
        {"Whisper": 120.0, "Eventos": 5.0, "Visión": 60.0, "Cortes": 15.0, "Render": 200.0},
        total_s=400.0,
    )
    assert "Whisper 2m 00s (30.0%)" in res_vod
    assert "Eventos 5s (1.2%)" in res_vod or "Eventos 5s (1.3%)" in res_vod
    assert "Visión 1m 00s (15.0%)" in res_vod
    assert "Cortes 15s (3.8%)" in res_vod or "Cortes 15s (3.7%)" in res_vod
    assert "Render 3m 20s (50.0%)" in res_vod


def test_procesar_vod_reinicia_acumulador_tiempos_cliente(monkeypatch, tmp_path):
    import detector_jugadas

    vod = tmp_path / "vod_corto.mp4"
    vod.write_bytes(b"fake")
    # Ensuciamos el acumulador como si quedara de un VOD previo.
    detector_jugadas.ULTIMOS_TIEMPOS_CLIENTE.update(
        {"Whisper": 99.0, "Eventos": 88.0, "Visión": 77.0, "Cortes": 66.0}
    )
    monkeypatch.setattr(main, "obtener_duracion_video", lambda p: 10.0)
    monkeypatch.setattr(main, "generar_clip_ffmpeg", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("stop")))

    main.procesar_vod({"video": vod, "srt": None, "url": None})
    assert all(v == 0.0 for v in detector_jugadas.ULTIMOS_TIEMPOS_CLIENTE.values())


def test_parser_progreso_whisper_y_stream_bytes():
    import io
    from ui.procesar import iterar_lineas_stream_bytes, parsear_linea_progreso

    # Líneas válidas
    ev = parsear_linea_progreso("@@PROGRESS etapa=whisper ventana=46/53 pct=85")
    assert ev == {"etapa": "whisper", "unidad": "ventana", "actual": 46, "total": 53, "pct": 85}
    ev_ini = parsear_linea_progreso("@@PROGRESS etapa=eventos estado=inicio")
    assert ev_ini == {"etapa": "eventos", "estado": "inicio"}
    ev_clip = parsear_linea_progreso("@@PROGRESS etapa=render clip=3/10 pct=30")
    assert ev_clip == {"etapa": "render", "unidad": "clip", "actual": 3, "total": 10, "pct": 30}

    # Línea con \r embebido (toma el último segmento no vacío)
    ev_cr = parsear_linea_progreso("ruido previo\r@@PROGRESS etapa=whisper ventana=4/10 pct=50")
    assert ev_cr == {"etapa": "whisper", "unidad": "ventana", "actual": 4, "total": 10, "pct": 50}

    # Truncadas / malformadas / inválidas -> None
    for mala in (
        "@@PROGRESS ",
        "@@PROGRESS etapa=whisper",
        "@@PROGRESS etapa=whisper ventana=46/",
        "@@PROGRESS etapa=whisper ventana=60/53 pct=10",
        "@@PROGRESS etapa=whisper pct=999",
        "@@PROGRESS etapa=desconocida estado=inicio",
        "Ventana 46/53 sin prefijo",
    ):
        assert parsear_linea_progreso(mala) is None, f"debió rechazar: {mala!r}"

    # Stream binario separando por \r y \n
    raw = io.BytesIO(b"linea1\rlinea2\r\nlinea3\nlinea4")
    assert list(iterar_lineas_stream_bytes(raw, chunk_size=3)) == ["linea1", "linea2", "linea3", "linea4"]


def test_stepper_explicito_trampas_fuera_de_orden_y_whisper_incompleto():
    from ui.procesar import siguiente_estado_stepper

    estados = ["pendiente"] * 6
    prog = None

    # 1) Eventos arranca primero: NO debe marcar Audio/Whisper (idx 0) como hecho.
    estados, prog, _ = siguiente_estado_stepper(estados, "@@PROGRESS etapa=eventos estado=inicio", prog)
    assert estados == ["pendiente", "activo", "pendiente", "pendiente", "pendiente", "pendiente"]
    estados, prog, _ = siguiente_estado_stepper(estados, "@@PROGRESS etapa=eventos estado=fin", prog)
    assert estados == ["pendiente", "hecho", "pendiente", "pendiente", "pendiente", "pendiente"]

    # 2) Líneas trampa con 'visi' ('revisión', 'división', 'supervisión', 'aviso'): NO tocan ningún estado.
    for trampa in (
        "Aviso: revisión de parámetros",
        "División de partida detectada",
        "Supervisión completada sin errores",
    ):
        estados, prog, _ = siguiente_estado_stepper(estados, trampa, prog)
        assert estados == ["pendiente", "hecho", "pendiente", "pendiente", "pendiente", "pendiente"]

    # 3) Whisper arranca y emite ventanas; se ignoran líneas fuera de orden.
    estados, prog, _ = siguiente_estado_stepper(estados, "@@PROGRESS etapa=whisper estado=inicio", prog)
    assert estados[0] == "activo"
    estados, prog, _ = siguiente_estado_stepper(estados, "@@PROGRESS etapa=whisper ventana=46/53 pct=85", prog)
    assert prog["visible"] is True
    assert prog["actual"] == 46 and prog["total"] == 53 and prog["pct"] == 85
    assert "46/53" in prog["texto"]

    # Fuera de orden (ventana menor o pct menor en misma ventana) -> se ignora.
    estados, prog, _ = siguiente_estado_stepper(estados, "@@PROGRESS etapa=whisper ventana=40/53 pct=95", prog)
    assert prog["actual"] == 46 and prog["pct"] == 85
    estados, prog, _ = siguiente_estado_stepper(estados, "@@PROGRESS etapa=whisper ventana=46/53 pct=20", prog)
    assert prog["actual"] == 46 and prog["pct"] == 85

    # 4) Whisper nunca llega a 53/53, pero termina el proceso con estado=fin -> pasa a hecho y resetea widget.
    assert estados[0] == "activo"
    estados, prog, _ = siguiente_estado_stepper(estados, "@@PROGRESS etapa=whisper estado=fin", prog)
    assert estados[0] == "hecho"
    assert prog["visible"] is False

    # 5) Visión arranca sin alterar pasos futuros.
    estados, prog, _ = siguiente_estado_stepper(estados, "@@PROGRESS etapa=vision estado=inicio", prog)
    assert estados == ["hecho", "hecho", "activo", "pendiente", "pendiente", "pendiente"]


def test_enfriamiento_429_reloj_simulado_backoff_retry_after_y_cuota_diaria(capsys):
    import ia_clientes

    ahora = [1000.0]
    enf = ia_clientes.EnfriamientoModelos429(clock=lambda: ahora[0])

    # 1er 429 sin Retry-After -> 120s, log único al entrar
    w1 = enf.registrar_429(("gemini", "m1"), cuerpo="rate limit", retry_after=None)
    assert w1 == 120.0
    out1 = capsys.readouterr().out
    assert "modelo gemini/m1 en pausa 120 s" in out1
    assert enf.en_enfriamiento(("gemini", "m1")) is True

    # Avanza 60s -> sigue en enfriamiento
    ahora[0] += 60.0
    assert enf.en_enfriamiento(("gemini", "m1")) is True

    # Avanza a 120s -> se recupera y loguea una sola vez
    ahora[0] += 60.0
    assert enf.en_enfriamiento(("gemini", "m1")) is False
    out_rec = capsys.readouterr().out
    assert "modelo gemini/m1 recuperado" in out_rec
    assert enf.en_enfriamiento(("gemini", "m1")) is False
    assert capsys.readouterr().out == ""

    # Backoff exponencial consecutivo: 240s -> 480s -> tope 600s
    assert enf.registrar_429(("gemini", "m1")) == 240.0
    ahora[0] += 240.0
    assert enf.en_enfriamiento(("gemini", "m1")) is False
    assert enf.registrar_429(("gemini", "m1")) == 480.0
    ahora[0] += 480.0
    assert enf.en_enfriamiento(("gemini", "m1")) is False
    assert enf.registrar_429(("gemini", "m1")) == 600.0

    # Éxito resetea el backoff
    enf.registrar_exito(("gemini", "m1"))
    assert enf.registrar_429(("gemini", "m1"), retry_after=45.0) == 45.0

    # Cuota diaria (PerDay) -> pausa larga (>= 3600s) en vez de backoff corto
    w_dia = enf.registrar_429(
        ("gemini", "m2"),
        cuerpo='{"error":{"message":"Quota exceeded for metric: GenerateRequestsPerDayPerProjectPerModel-FreeTier"}}',
        retry_after=30.0,
    )
    assert w_dia >= 3600.0
    assert enf.en_enfriamiento(("gemini", "m2")) is True
    ahora[0] += 600.0
    assert enf.en_enfriamiento(("gemini", "m2")) is True


def test_llm_chat_saltea_enfriado_y_espera_si_todos_en_429(monkeypatch, capsys):
    import io
    import urllib.error
    import ia_clientes

    ahora = [5000.0]
    enf = ia_clientes.EnfriamientoModelos429(clock=lambda: ahora[0])
    monkeypatch.setattr(ia_clientes, "_ENFRIAMIENTO_429", enf)
    monkeypatch.setattr(ia_clientes, "_LLM_BLOQUEOS", {})
    monkeypatch.setattr(ia_clientes, "_reservar_cupo", lambda *a, **k: True)
    monkeypatch.setattr(ia_clientes, "_registrar_uso", lambda *a, **k: None)

    provs = [{
        "name": "gemini",
        "key": "FAKE",
        "models": ["m1", "m2"],
        "limits": {},
        "limits_modelo": {},
    }]
    monkeypatch.setattr(ia_clientes, "_construir_proveedores_llm", lambda: (provs, provs))

    sleeps = []
    def fake_sleep(seg):
        sleeps.append(seg)
        ahora[0] += seg
    monkeypatch.setattr(ia_clientes.time, "sleep", fake_sleep)

    llamadas = []
    def fake_http(prov, modelo, *a, **k):
        llamadas.append((modelo, ahora[0]))
        if modelo == "m1" and ahora[0] < 5025.0:
            raise urllib.error.HTTPError(
                "http://test", 429, "Too Many Requests",
                hdrs={"Retry-After": "25"},
                fp=io.BytesIO(b"rate limit per minute"),
            )
        if modelo == "m2" and ahora[0] < 5010.0:
            raise urllib.error.HTTPError(
                "http://test", 429, "Too Many Requests",
                hdrs={"Retry-After": "10"},
                fp=io.BytesIO(b"rate limit per minute"),
            )
        return "respuesta ok", "stop", 100

    monkeypatch.setattr(ia_clientes, "_llm_http_chat", fake_http)

    texto, fuente = ia_clientes._llm_chat("hola", etiqueta="test429")
    assert texto == "respuesta ok"
    assert fuente == "gemini/m2"
    # Esperó exactamente 10s al modelo que se liberaba antes (m2) y luego respondió
    assert sleeps == [10.0]
    out = capsys.readouterr().out
    assert "Todos los modelos de la cadena están en enfriamiento por 429" in out
    assert "esperando 10 s a que se libere gemini/m2" in out
    # m1 sigue en enfriamiento (faltan 15s), m2 ya no
    assert enf.en_enfriamiento(("gemini", "m1")) is True
    assert enf.en_enfriamiento(("gemini", "m2")) is False


def test_flag_pausa_espera_y_reanuda(tmp_path, capsys):
    import threading
    import time
    import config_utils

    fp = tmp_path / "cache" / ".pausa_motor.flag"
    # Sin flag -> no espera
    assert config_utils.esperar_si_pausado("clip 1", flag_path=fp, intervalo_s=0.05) is False

    # Flag huérfano más antiguo que el inicio del motor -> se ignora sin pausar
    fp.parent.mkdir(parents=True, exist_ok=True)
    fp.write_text("viejo", encoding="utf-8")
    ahora_ts = time.time()
    os.utime(fp, (ahora_ts - 60.0, ahora_ts - 60.0))
    assert config_utils.esperar_si_pausado(
        "clip viejo", flag_path=fp, intervalo_s=0.05, inicio_proceso_ts=ahora_ts
    ) is False

    # Con flag reciente -> espera hasta que otro hilo lo borre
    fp.write_text("pausa", encoding="utf-8")
    os.utime(fp, (ahora_ts + 1.0, ahora_ts + 1.0))

    def _soltar():
        time.sleep(0.15)
        fp.unlink(missing_ok=True)

    t = threading.Thread(target=_soltar, daemon=True)
    t.start()
    t0 = time.perf_counter()
    pauso = config_utils.esperar_si_pausado(
        "clip 2", flag_path=fp, intervalo_s=0.05, inicio_proceso_ts=ahora_ts
    )
    dt = time.perf_counter() - t0
    t.join(timeout=2.0)

    assert pauso is True
    assert dt >= 0.10
    out = capsys.readouterr().out
    assert "Proceso pausado (clip 2)" in out
    assert "Proceso reanudado (clip 2)" in out


def test_snapshot_descartar_parciales_cronometro_y_cierre_stepper(tmp_path):
    import transcripcion
    from ui.procesar import (
        CronometroPausable,
        cerrar_stepper_al_finalizar,
        detectar_clips_nuevos_corrida,
        limpiar_parciales_corrida,
        mover_clips_a_descartados,
        tomar_foto_salida,
    )

    clips_root = tmp_path / "Clips_Listos"
    vod_dir = clips_root / "VOD_01"
    otro_vod = clips_root / "VOD_OTRO"
    c_viejo = vod_dir / "Clip_01_viejo"
    c_viejo.mkdir(parents=True)
    otro_vod.mkdir(parents=True)

    part_viejo = c_viejo / "video.part.mp4"
    vid_viejo = c_viejo / "video.mp4"
    part_viejo.write_bytes(b"viejo")
    vid_viejo.write_bytes(b"viejo")

    # Foto ANTES de lanzar la corrida
    foto = tomar_foto_salida(clips_root, vod_dir)

    # Durante la corrida: se modifica el clip preexistente y se crea un clip nuevo + parcial nuevo + parcial en otro VOD
    vid_viejo.write_bytes(b"modificado_en_corrida")
    c_nuevo = vod_dir / "Clip_02_nuevo"
    c_nuevo.mkdir(parents=True)
    (c_nuevo / "video.mp4").write_bytes(b"nuevo")
    part_nuevo = c_nuevo / "video.part.mp4"
    part_nuevo.write_bytes(b"parcial_nuevo")
    part_otro_vod = otro_vod / "video.part.mp4"
    part_otro_vod.write_bytes(b"otro_vod")

    # Parciales: solo borra el nuevo dentro de vod_dir (conserva el viejo y el de otro VOD)
    parciales = limpiar_parciales_corrida(vod_dir, foto)
    assert parciales == [part_nuevo]
    assert part_viejo.exists() and not part_nuevo.exists() and part_otro_vod.exists()

    # Clips nuevos: el preexistente modificado NO se incluye; el nuevo sí y se MUEVE a _descartados
    nuevos = detectar_clips_nuevos_corrida(clips_root, foto, clips_vod_dir=vod_dir)
    assert nuevos == [c_nuevo]
    movidos = mover_clips_a_descartados(nuevos, vod_dir)
    assert len(movidos) == 1
    assert c_viejo.exists() and (c_viejo / "video.mp4").read_bytes() == b"modificado_en_corrida"
    assert not c_nuevo.exists()
    assert (vod_dir / "_descartados" / "Clip_02_nuevo" / "video.mp4").exists()

    # Cronómetro pausable con reloj simulado
    t_sim = [100.0]
    crono = CronometroPausable(clock=lambda: t_sim[0])
    t_sim[0] += 10.0
    assert crono.formatear() == "00:10"
    crono.pausar()
    t_sim[0] += 50.0  # 50s en pausa: no debe avanzar
    assert crono.formatear() == "00:10"
    crono.reanudar()
    t_sim[0] += 5.0
    assert crono.formatear() == "00:15"

    # Limpieza de .tmp huérfanos y .srt vacíos (0 bytes) en .ventanas
    vent_dir = tmp_path / "vod.ventanas"
    vent_dir.mkdir()
    f_tmp = vent_dir / "v_001.tmp"
    f_tmp_srt = vent_dir / "v_002.tmp.srt"
    f_srt_vacio = vent_dir / "v_003.srt"
    f_srt_ok = vent_dir / "v_004.srt"
    f_tmp.write_text("parcial", encoding="utf-8")
    f_tmp_srt.write_text("parcial", encoding="utf-8")
    f_srt_vacio.write_text("", encoding="utf-8")
    f_srt_ok.write_text("1\n00:00:00,000 --> 00:00:01,000\nhola\n", encoding="utf-8")

    eliminados = transcripcion.limpiar_temporales_ventanas(vent_dir)
    assert eliminados == 3
    assert not f_tmp.exists() and not f_tmp_srt.exists() and not f_srt_vacio.exists()
    assert f_srt_ok.exists()

    # Cierre del stepper al finalizar
    est_activo = ["hecho", "activo", "pendiente", "pendiente", "pendiente", "pendiente"]
    assert cerrar_stepper_al_finalizar(est_activo, rc=-1, cancelado=True) == [
        "hecho", "pendiente", "pendiente", "pendiente", "pendiente", "pendiente"
    ]
    assert cerrar_stepper_al_finalizar(est_activo, rc=1, cancelado=False) == [
        "hecho", "error", "pendiente", "pendiente", "pendiente", "pendiente"
    ]
    assert cerrar_stepper_al_finalizar(est_activo, rc=0, cancelado=False) == [
        "hecho", "hecho", "pendiente", "pendiente", "pendiente", "hecho"
    ]


def test_arbol_procesos_suspender_reanudar_y_detener_real():
    import subprocess
    import sys
    import time
    import psutil
    import config_utils
    from ui.procesar import (
        detener_arbol_procesos,
        reanudar_arbol_procesos,
        suspender_arbol_procesos,
    )

    script_padre = (
        "import subprocess, sys, time; "
        "h = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], "
        f"creationflags={config_utils.SUBPROCESS_CREATIONFLAGS}); "
        "print(h.pid, flush=True); "
        "time.sleep(60)"
    )
    padre = subprocess.Popen(
        [sys.executable, "-c", script_padre],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        creationflags=config_utils.SUBPROCESS_CREATIONFLAGS,
    )
    hijo_pid = None
    try:
        linea_pid = padre.stdout.readline().strip()
        assert linea_pid.isdigit(), f"PID hijo inválido: {linea_pid!r}"
        hijo_pid = int(linea_pid)

        p_padre = psutil.Process(padre.pid)
        p_hijo = psutil.Process(hijo_pid)
        assert p_padre.is_running() and p_hijo.is_running()

        # 1) Suspender padre + hijo
        assert suspender_arbol_procesos(padre.pid) is True
        time.sleep(0.15)
        assert p_padre.status() == psutil.STATUS_STOPPED
        assert p_hijo.status() == psutil.STATUS_STOPPED

        # 2) Reanudar hijo + padre
        assert reanudar_arbol_procesos(padre.pid) is True
        time.sleep(0.15)
        assert p_padre.status() != psutil.STATUS_STOPPED
        assert p_hijo.status() != psutil.STATUS_STOPPED

        # 3) Volver a suspender (pausa inmediata activa) y Detener directamente estando suspendidos
        assert suspender_arbol_procesos(padre.pid) is True
        time.sleep(0.15)
        assert p_padre.status() == psutil.STATUS_STOPPED
        assert p_hijo.status() == psutil.STATUS_STOPPED

        assert detener_arbol_procesos(padre, creationflags=config_utils.SUBPROCESS_CREATIONFLAGS) is True
        padre.wait(timeout=5)
        for _ in range(30):
            if not psutil.pid_exists(hijo_pid):
                break
            time.sleep(0.1)
        assert not psutil.pid_exists(hijo_pid)
    finally:
        detener_arbol_procesos(padre, creationflags=config_utils.SUBPROCESS_CREATIONFLAGS)
        if hijo_pid and psutil.pid_exists(hijo_pid):
            try:
                psutil.Process(hijo_pid).kill()
            except Exception:
                pass


def test_carpetas_guion_bajo_ignoradas_en_galeria_y_publicador(monkeypatch, tmp_path):
    import gui
    import publicador

    clips_dir = tmp_path / "Clips_Listos"
    c_ok = clips_dir / "VOD_01" / "Clip_01_valido"
    c_desc_root = clips_dir / "_descartados" / "Clip_99_desc"
    c_desc_vod = clips_dir / "VOD_01" / "_descartados" / "Clip_98_desc"
    for d in (c_ok, c_desc_root, c_desc_vod):
        d.mkdir(parents=True)
        (d / "video.mp4").write_bytes(b"fake")

    monkeypatch.setattr(gui, "_clips_dir", lambda: clips_dir)
    grupos = gui.escanear_clips()
    rutas_gal = [carp for _, items in grupos for _, carp in items]
    assert rutas_gal == [c_ok]

    por_champ = gui.escanear_clips_por_campeon()
    total_por_champ = sum(len(p["clips"]) for g in por_champ for p in g["partidas"])
    assert total_por_champ == 1

    desc_pub = publicador.descubrir_clips(clips_dir)
    assert desc_pub == [c_ok]


def test_desempate_2b_impacto_partidas_sin_game_id_solapes_y_score_estricto(capsys):
    import detector_jugadas

    # 1) Solapes > 50% en la misma partida -> se fusionan conservando mayor score sin cambiar tiempos
    solapados = [
        {"inicio": 100.0, "fin": 130.0, "score": 7.5, "titulo": "Menor", "game_id": "g1", "tipo_evento": "Solokill", "victimas": ["Jax"]},
        {"inicio": 105.0, "fin": 135.0, "score": 8.2, "titulo": "Mayor", "game_id": "g1", "tipo_evento": "Solokill", "victimas": ["Jax"]},
        {"inicio": 300.0, "fin": 330.0, "score": 7.8, "titulo": "Otro", "game_id": "g1", "tipo_evento": "Solokill", "victimas": ["Ahri"]},
    ]
    res_sol = detector_jugadas._recortar_cortes_max_por_vod(solapados, 10)
    assert [c["titulo"] for c in res_sol] == ["Mayor", "Otro"]
    assert res_sol[0]["inicio"] == 105.0 and res_sol[0]["fin"] == 135.0
    assert "Solapados fusionados: 1" in capsys.readouterr().out

    # 2) Empate con distintos impactos (kills propias > tipo > asistencias)
    emp_imp = [
        {"inicio": 10.0, "fin": 30.0, "score": 7.8, "titulo": "Asist", "game_id": "g1", "tipo_evento": "Teamfight (Asistencia)", "victimas": ["Jax"], "asistencias_count": 2},
        {"inicio": 50.0, "fin": 70.0, "score": 7.8, "titulo": "Solo", "game_id": "g1", "tipo_evento": "Solokill", "victimas": ["Jax"]},
        {"inicio": 90.0, "fin": 110.0, "score": 7.8, "titulo": "Triple", "game_id": "g1", "tipo_evento": "Triple Kill", "victimas": ["Jax", "Ahri", "Lee"]},
    ]
    res_imp = detector_jugadas._recortar_cortes_max_por_vod(emp_imp, 2)
    assert [c["titulo"] for c in res_imp] == ["Solo", "Triple"]  # orden cronológico
    out_imp = capsys.readouterr().out
    assert "Empates en score 7.8: resueltos por impacto" in out_imp

    # 3) Empate repartido entre 3 partidas (round-robin)
    emp_part = [
        {"inicio": 10.0, "fin": 30.0, "score": 7.8, "titulo": "G1_A", "game_id": "g1", "tipo_evento": "Solokill", "victimas": ["A"]},
        {"inicio": 50.0, "fin": 70.0, "score": 7.8, "titulo": "G1_B", "game_id": "g1", "tipo_evento": "Solokill", "victimas": ["B"]},
        {"inicio": 100.0, "fin": 120.0, "score": 7.8, "titulo": "G2_A", "game_id": "g2", "tipo_evento": "Solokill", "victimas": ["C"]},
        {"inicio": 150.0, "fin": 170.0, "score": 7.8, "titulo": "G2_B", "game_id": "g2", "tipo_evento": "Solokill", "victimas": ["D"]},
        {"inicio": 200.0, "fin": 220.0, "score": 7.8, "titulo": "G3_A", "game_id": "g3", "tipo_evento": "Solokill", "victimas": ["E"]},
        {"inicio": 250.0, "fin": 270.0, "score": 7.8, "titulo": "G3_B", "game_id": "g3", "tipo_evento": "Solokill", "victimas": ["F"]},
    ]
    res_part = detector_jugadas._recortar_cortes_max_por_vod(emp_part, 3)
    assert [c["titulo"] for c in res_part] == ["G1_A", "G2_A", "G3_A"]
    out_part = capsys.readouterr().out
    assert "por partida" in out_part

    # 4) Cortes sin game_id -> determinista por inicio sin romper
    sin_gid = [
        {"inicio": 200.0, "fin": 220.0, "score": 7.5, "titulo": "T200", "tipo_evento": "Solokill", "victimas": ["A"]},
        {"inicio": 50.0, "fin": 70.0, "score": 7.5, "titulo": "T50", "tipo_evento": "Solokill", "victimas": ["B"]},
        {"inicio": 120.0, "fin": 140.0, "score": 7.5, "titulo": "T120", "tipo_evento": "Solokill", "victimas": ["C"]},
    ]
    res_sg = detector_jugadas._recortar_cortes_max_por_vod(sin_gid, 2)
    assert [c["titulo"] for c in res_sg] == ["T50", "T120"]

    # 5) Un clip de mayor score nunca es desplazado por uno de menor score de otra partida
    estricto = [
        {"inicio": 10.0, "fin": 30.0, "score": 8.5, "titulo": "G1_Alto1", "game_id": "g1", "tipo_evento": "Solokill", "victimas": ["A"]},
        {"inicio": 50.0, "fin": 70.0, "score": 8.5, "titulo": "G1_Alto2", "game_id": "g1", "tipo_evento": "Solokill", "victimas": ["B"]},
        {"inicio": 100.0, "fin": 120.0, "score": 7.8, "titulo": "G2_Bajo", "game_id": "g2", "tipo_evento": "Triple Kill", "victimas": ["C", "D", "E"]},
    ]
    res_est = detector_jugadas._recortar_cortes_max_por_vod(estricto, 2)
    assert [c["titulo"] for c in res_est] == ["G1_Alto1", "G1_Alto2"]


def test_iterar_lineas_stream_bytes_chunks_aleatorios_utf8_y_crlf():
    import random
    from ui.procesar import iterar_lineas_stream_bytes

    esperadas = [
        "🎙️ Whisper: 10/53 ventanas procesadas...",
        "@@PROGRESS etapa=whisper ventana=46/53 pct=85",
        "✅ Whisper completado: 53/53 ventanas listas",
        "👁️ Visión analizó 'Zaahen - Solokill'",
        "🎞️ Clip 1/10 generado con éxito",
    ]
    raw_bytes = (
        f"{esperadas[0]}\r\n"
        f"{esperadas[1]}\r"
        f"{esperadas[2]}\n"
        f"{esperadas[3]}\r\n"
        f"{esperadas[4]}"
    ).encode("utf-8")

    class _StreamTroceado:
        def __init__(self, data: bytes, rng: random.Random):
            self._data = data
            self._pos = 0
            self._rng = rng

        def read(self, _n: int = 256) -> bytes:
            if self._pos >= len(self._data):
                return b""
            tam = self._rng.randint(1, 7)
            chunk = self._data[self._pos:self._pos + tam]
            self._pos += len(chunk)
            return chunk

    for seed in range(15):
        rng = random.Random(seed)
        obtenidas = list(iterar_lineas_stream_bytes(_StreamTroceado(raw_bytes, rng)))
        assert obtenidas == esperadas, f"falló con seed={seed}: {obtenidas}"


def test_consola_append_only_multihilo_filtros_y_copiar():
    import threading
    from ui.procesar import ControladorConsola

    class _ListaObservada(list):
        def __init__(self):
            super().__init__()
            self.clears = 0

        def clear(self):
            self.clears += 1
            super().clear()

    class _FakeListView:
        def __init__(self):
            self.controls = _ListaObservada()
            self.updates = 0

        def update(self):
            self.updates += 1

    placeholder = object()
    lv = _FakeListView()
    lv.controls.append(placeholder)
    ctrl = ControladorConsola(lv, placeholder, max_visibles=5)

    secuencia = [
        ("🎙️ Whisper: 10/53 ventanas procesadas...", "info"),
        ("🎙️ Whisper: 20/53 ventanas procesadas...", "info"),
        ("🎙️ Whisper: 30/53 ventanas procesadas...", "info"),
        ("🎙️ Whisper: 40/53 ventanas procesadas...", "info"),
        ("🎙️ Whisper: 50/53 ventanas procesadas...", "info"),
        ("✅ Whisper completado: 53/53 ventanas listas", "info"),
        ("⚠️ Aviso: modelo gemini/m1 en pausa", "aviso"),
        ("❌ Error: timeout en red", "error"),
        ("🎞️ Clip 1/5 generado", "info"),
    ]
    for msg, niv in secuencia[:4]:
        ctrl.agregar_mensaje(msg, niv)

    # Intercalar [PAUSA] desde otro hilo
    t_pausa = threading.Thread(
        target=lambda: ctrl.agregar_mensaje("[PAUSA] Pausa solicitada", "info"),
        daemon=True,
    )
    t_pausa.start()
    t_pausa.join(timeout=2.0)

    for msg, niv in secuencia[4:]:
        ctrl.agregar_mensaje(msg, niv)

    # Repetir la última línea -> actualiza solo .value del último control, sin agregar otro ni clear
    n_antes = len(lv.controls)
    ctrl.agregar_mensaje("🎞️ Clip 1/5 generado", "info")
    assert len(lv.controls) == n_antes
    assert lv.controls[-1].value == "🎞️ Clip 1/5 generado (×2)"

    # Nunca hizo clear() después de quitar el placeholder inicial
    assert lv.controls.clears == 1  # solo la vez que quitó el placeholder
    # Keys únicas y estrictamente crecientes
    keys = [c.key for c in lv.controls]
    assert len(keys) == len(set(keys))
    seqs = [int(k.split("_")[1]) for k in keys]
    assert seqs == sorted(seqs)

    # Copiar toma TODO el historial filtrado, no solo los 5 controles visibles
    copia_todo = ctrl.texto_para_copiar().splitlines()
    assert len(copia_todo) == 10
    assert copia_todo[0] == "🎙️ Whisper: 10/53 ventanas procesadas..."
    assert "[PAUSA] Pausa solicitada" in copia_todo
    assert copia_todo[-1] == "🎞️ Clip 1/5 generado (×2)"

    # Filtros reconstruyen correctamente
    ctrl.filtro["modo"] = "aviso"
    ctrl.reconstruir()
    assert len(lv.controls) == 1 and "Aviso" in lv.controls[0].value
    assert ctrl.texto_para_copiar() == "⚠️ Aviso: modelo gemini/m1 en pausa"

    ctrl.filtro["modo"] = "error"
    ctrl.reconstruir()
    assert len(lv.controls) == 1 and "Error" in lv.controls[0].value


def test_cuota_429_violacion_por_minuto_con_perday_secundario_vs_diaria_real(capsys):
    import json
    import ia_clientes

    ahora = [2000.0]
    enf = ia_clientes.EnfriamientoModelos429(clock=lambda: ahora[0])

    # Violación por minuto, pero texto secundario menciona PerDay -> debe usar backoff corto (120s)
    cuerpo_minuto = json.dumps({
        "error": {
            "code": 429,
            "message": "Quota exceeded. See limits for PerMinute and PerDay in docs.",
            "details": [{
                "@type": "type.googleapis.com/google.rpc.QuotaFailure",
                "violations": [{
                    "quotaId": "GenerateRequestsPerMinutePerProjectPerModel-FreeTier",
                    "quotaMetric": "generativelanguage.googleapis.com/generate_content_free_tier_requests",
                }],
            }],
        }
    })
    es_dia_m, qid_m = ia_clientes.analizar_cuota_429(cuerpo_minuto)
    assert es_dia_m is False
    assert qid_m == "GenerateRequestsPerMinutePerProjectPerModel-FreeTier"
    w_min = enf.registrar_429(("gemini", "flash"), cuerpo=cuerpo_minuto)
    assert w_min == 120.0
    out_m = capsys.readouterr().out
    assert "GenerateRequestsPerMinutePerProjectPerModel-FreeTier" in out_m
    assert "cuota diaria" not in out_m.lower()

    # Violación diaria real en quotaId -> debe activar pausa larga (>= 3600s) y loguear quotaId
    cuerpo_diario = json.dumps({
        "error": {
            "code": 429,
            "message": "Quota exceeded",
            "details": [{
                "@type": "type.googleapis.com/google.rpc.QuotaFailure",
                "violations": [{
                    "quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier",
                }],
            }],
        }
    })
    es_dia_d, qid_d = ia_clientes.analizar_cuota_429(cuerpo_diario)
    assert es_dia_d is True
    assert qid_d == "GenerateRequestsPerDayPerProjectPerModel-FreeTier"
    w_dia = enf.registrar_429(("gemini", "pro"), cuerpo=cuerpo_diario)
    assert w_dia >= 3600.0
    out_d = capsys.readouterr().out
    assert "cuota diaria" in out_d.lower()
    assert "GenerateRequestsPerDayPerProjectPerModel-FreeTier" in out_d
