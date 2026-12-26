"""Tests unitarios para Fases 1 y 2 de Videos Largos (gameplay_largo.py)."""

import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

import gameplay_largo
from gameplay_largo import (
    cargar_plan_cortes,
    detectar_partidas_vod,
    generar_filter_complex_cortes,
    generar_plan_cortes,
    guardar_plan_cortes,
    renderizar_partida_larga,
)


def _escribir_jsonl(ruta: Path, lineas: list[dict], linea_truncada: str = "") -> str:
    texto = "\n".join(json.dumps(obj, ensure_ascii=False) for obj in lineas) + "\n"
    if linea_truncada:
        texto += linea_truncada
    ruta.write_text(texto, encoding="utf-8")
    return str(ruta)


def test_detectar_dos_partidas_orden_kda_campeon_rivales_y_resultado(tmp_path):
    vod_inicio = 1_700_000_000.0
    vod_duracion = 3600.0  # 60 min: [1_700_000_000, 1_700_003_600]

    # Partida fuera del VOD (día anterior) -> debe ignorarse
    p_fuera = _escribir_jsonl(
        tmp_path / "partida_vieja.jsonl",
        [
            {
                "tipo": "meta",
                "version": 1,
                "inicio_epoch": vod_inicio - 7200.0,
                "jugador": "Naruto13#LAS",
                "modo": "CLASSIC",
                "jugadores": [
                    {"nombres": ["naruto13"], "campeon": "Jax", "equipo": "ORDER"},
                    {"nombres": ["enemy1"], "campeon": "Fiora", "equipo": "CHAOS"},
                ],
            },
            {
                "tipo": "evento",
                "epoch": vod_inicio - 5800.0,
                "game_time": 1400.0,
                "ev": {"EventID": 1, "EventName": "GameEnd", "EventTime": 1400.0, "Result": "Win"},
            },
        ],
    )

    # Partida 2 (cronológicamente segunda: empieza en +1900s y termina tras fin del VOD -> fin_vod_s acotado a 3600)
    p2_ini = vod_inicio + 1900.0
    p_segunda = _escribir_jsonl(
        tmp_path / "partida_02.jsonl",
        [
            # Primera meta incompleta en pantalla de carga, completada en segunda línea meta (como lol_logger.py)
            {"tipo": "meta", "version": 1, "inicio_epoch": p2_ini, "jugador": "", "modo": "CLASSIC", "jugadores": []},
            {
                "tipo": "meta",
                "version": 1,
                "inicio_epoch": p2_ini,
                "jugador": "Naruto13#LAS",
                "modo": "CLASSIC",
                "jugadores": [
                    {"nombres": ["naruto13"], "campeon": "Wukong", "equipo": "CHAOS"},
                    {"nombres": ["aliado2"], "campeon": "Orianna", "equipo": "CHAOS"},
                    {"nombres": ["rival_top"], "campeon": "Aatrox", "equipo": "ORDER"},
                    {"nombres": ["rival_jg"], "campeon": "Lee Sin", "equipo": "ORDER"},
                ],
            },
            {
                "tipo": "evento",
                "epoch": p2_ini + 300.0,
                "game_time": 300.0,
                "ev": {
                    "EventID": 10,
                    "EventName": "ChampionKill",
                    "EventTime": 300.0,
                    "KillerName": "Rival_Top#LAS",
                    "VictimName": "Naruto13#LAS",
                    "Assisters": ["Rival_Jg"],
                },
            },
            {
                "tipo": "evento",
                "epoch": p2_ini + 900.0,
                "game_time": 900.0,
                "ev": {
                    "EventID": 11,
                    "EventName": "ChampionKill",
                    "EventTime": 900.0,
                    "KillerName": "Aliado2",
                    "VictimName": "Rival_Top",
                    "Assisters": ["Naruto13#LAS"],
                },
            },
            {
                "tipo": "evento",
                "epoch": p2_ini + 1850.0,  # rebasa vod_duracion (1900 + 1850 = 3750 > 3600)
                "game_time": 1850.0,
                "ev": {"EventID": 12, "EventName": "GameEnd", "EventTime": 1850.0, "Result": "Lose"},
            },
            {"tipo": "fin", "resultado": "Lose"},
        ],
        linea_truncada='{"tipo": "evento", "truncado...',
    )

    # Partida 1 (cronológicamente primera: empieza 20s antes del VOD -> inicio_vod_s acotado a 0.0)
    p1_ini = vod_inicio - 20.0
    p_primera = _escribir_jsonl(
        tmp_path / "partida_01.jsonl",
        [
            {
                "tipo": "meta",
                "version": 1,
                "inicio_epoch": p1_ini,
                "jugador": "Naruto13#LAS",
                "modo": "CLASSIC",
                "jugadores": [
                    {"nombres": ["naruto13"], "campeon": "Rumble", "equipo": "ORDER"},
                    {"nombres": ["jungla_amigo"], "campeon": "Vi", "equipo": "ORDER"},
                    {"nombres": ["top_enemigo"], "campeon": "Darius", "equipo": "CHAOS"},
                    {"nombres": ["jg_enemigo"], "campeon": "Viego", "equipo": "CHAOS"},
                    {"nombres": ["mid_enemigo"], "campeon": "Ahri", "equipo": "CHAOS"},
                ],
            },
            {
                "tipo": "evento",
                "epoch": p1_ini + 180.0,
                "game_time": 180.0,
                "ev": {
                    "EventID": 1,
                    "EventName": "ChampionKill",
                    "EventTime": 180.0,
                    "KillerName": "Naruto13",
                    "VictimName": "Top_Enemigo",
                    "Assisters": [],
                },
            },
            {
                "tipo": "evento",
                "epoch": p1_ini + 420.0,
                "game_time": 420.0,
                "ev": {
                    "EventID": 2,
                    "EventName": "ChampionKill",
                    "EventTime": 420.0,
                    "KillerName": "Naruto13#LAS",
                    "VictimName": "Jg_Enemigo#LAS",
                    "Assisters": ["Jungla_Amigo"],
                },
            },
            {
                "tipo": "evento",
                "epoch": p1_ini + 600.0,
                "game_time": 600.0,
                "ev": {
                    "EventID": 3,
                    "EventName": "ChampionKill",
                    "EventTime": 600.0,
                    "KillerName": "Jungla_Amigo",
                    "VictimName": "Mid_Enemigo",
                    "Assisters": ["Naruto13"],
                },
            },
            {
                "tipo": "evento",
                "epoch": p1_ini + 950.0,
                "game_time": 950.0,
                "ev": {
                    "EventID": 4,
                    "EventName": "ChampionKill",
                    "EventTime": 950.0,
                    "KillerName": "Mid_Enemigo",
                    "VictimName": "Naruto13",
                    "Assisters": [],
                },
            },
            {
                "tipo": "evento",
                "epoch": p1_ini + 1520.0,
                "game_time": 1520.0,
                "ev": {"EventID": 5, "EventName": "GameEnd", "EventTime": 1520.0, "Result": "Win"},
            },
            {"tipo": "fin", "resultado": "Win"},
        ],
    )

    # Archivo vacío -> debe tolerarse sin fallar
    p_vacio = tmp_path / "partida_vacia.jsonl"
    p_vacio.write_text("", encoding="utf-8")

    # Se pasan desordenados a propósito para verificar el orden cronológico e índices 1, 2
    partidas = detectar_partidas_vod(
        vod_inicio_epoch=vod_inicio,
        vod_duracion_s=vod_duracion,
        archivos_jsonl=[p_segunda, p_fuera, str(p_vacio), p_primera],
    )

    assert len(partidas) == 2

    g1, g2 = partidas[0], partidas[1]
    assert g1["indice"] == 1
    assert g1["archivo"] == p_primera
    assert g1["campeon"] == "Rumble"
    assert g1["rivales"] == ["Darius", "Viego", "Ahri"]
    assert g1["resultado"] == "Win"
    assert g1["kda"] == {"kills": 2, "deaths": 1, "assists": 1}
    assert g1["inicio_vod_s"] == 0.0
    assert g1["fin_vod_s"] == 1500.0

    assert g2["indice"] == 2
    assert g2["archivo"] == p_segunda
    assert g2["campeon"] == "Wukong"
    assert g2["rivales"] == ["Aatrox", "Lee Sin"]
    assert g2["resultado"] == "Lose"
    assert g2["kda"] == {"kills": 0, "deaths": 1, "assists": 1}
    assert g2["inicio_vod_s"] == 1900.0
    assert g2["fin_vod_s"] == 3600.0


def test_generar_plan_cortes_eventos_voz_silencios_muertes_y_micro_huecos():
    # Partida entre [100.0, 220.0] (120 s originales):
    # - [100.0, 114.0]: 14 s de silencio inicial (> 10 s) -> SE CORTA (inactividad)
    # - Evento kill en t=120.0 -> conserva [114.0, 124.0]
    # - Voz en [126.5, 130.5] -> con ±0.5s protege [126.0, 131.0];
    #   el micro-hueco [124.0, 126.0] es de 2.0 s (< 4.0 s) -> SE FUSIONA en [114.0, 131.0]
    # - [131.0, 164.0]: 33 s sin eventos ni voz (> 10 s) -> SE CORTA (inactividad)
    # - Evento objetivo en t=170.0 -> conserva [164.0, 174.0]
    # - Tramo de muerte en [174.0, 200.0] con reacción de voz en [176.0, 178.0] (±0.5 -> [175.5, 178.5]):
    #   * [174.0, 175.5] mide 1.5 s (< 4.0 s) -> SE FUSIONA para no meter salto robótico antes de la voz
    #   * [178.5, 200.0] mide 21.5 s sin voz -> SE CORTA (motivo="muerte")
    # - Evento final en t=206.0 -> conserva [200.0, 210.0]
    # - Cola [210.0, 218.0] mide 8.0 s (<= 10.0 s, no supera min_corte_s) -> SE CONSERVA hasta 218.0
    eventos = [
        {"vod_s": 120.0, "EventName": "ChampionKill"},
        {"vod_s": 170.0, "EventName": "DragonKill"},
        {"vod_s": 206.0, "EventName": "ChampionKill"},
    ]
    srt = [
        {"inicio": 126.5, "fin": 130.5, "texto": "Buena kill en top"},
        {"inicio": 176.0, "fin": 178.0, "texto": "Uh me cazaron sin flash"},
    ]
    muertes = [(174.0, 200.0)]

    plan = generar_plan_cortes(
        inicio_vod_s=100.0,
        fin_vod_s=218.0,
        eventos_vod_s=eventos,
        segmentos_srt=srt,
        config={
            "muertes_vod_s": muertes,
            "pre_evento_s": 6.0,
            "post_evento_s": 4.0,
            "min_corte_s": 10.0,
            "min_hueco_fusion_s": 4.0,
            "early_game_protegido_s": 0.0,
            "voz_sola_mantiene_tramo": True,
        },
    )

    assert plan["duracion_original_s"] == 118.0
    assert plan["tramos_conservar"] == [
        {"inicio": 114.0, "fin": 131.0, "duracion_s": 17.0},
        {"inicio": 164.0, "fin": 178.5, "duracion_s": 14.5},
        {"inicio": 200.0, "fin": 218.0, "duracion_s": 18.0},
    ]
    assert plan["tramos_cortar"] == [
        {"inicio": 100.0, "fin": 114.0, "duracion_s": 14.0, "motivo": "inactividad"},
        {"inicio": 131.0, "fin": 164.0, "duracion_s": 33.0, "motivo": "inactividad"},
        {"inicio": 178.5, "fin": 200.0, "duracion_s": 21.5, "motivo": "muerte"},
    ]
    assert plan["duracion_estimada_s"] == 49.5
    total_cortado = sum(c["duracion_s"] for c in plan["tramos_cortar"])
    assert round(plan["duracion_estimada_s"] + total_cortado, 3) == plan["duracion_original_s"]


def test_generar_plan_cortes_fusiona_micro_hueco_aunque_min_corte_sea_menor():
    # Si se configura min_corte_s=2.0 pero min_hueco_fusion_s=4.0, un hueco de 3.0 s entre dos voces
    # se fusiona para evitar un corte robótico menor a 4.0 s.
    srt = [
        {"inicio": 10.5, "fin": 14.5, "texto": "Primera frase"},   # -> [10.0, 15.0]
        {"inicio": 18.5, "fin": 21.5, "texto": "Segunda frase"},   # -> [18.0, 22.0] (hueco 3.0 s < 4.0 s)
    ]
    plan = generar_plan_cortes(
        inicio_vod_s=10.0,
        fin_vod_s=22.0,
        eventos_vod_s=[],
        segmentos_srt=srt,
        config={"min_corte_s": 2.0, "min_hueco_fusion_s": 4.0},
    )
    assert plan["tramos_cortar"] == []
    assert plan["tramos_conservar"] == [{"inicio": 10.0, "fin": 22.0, "duracion_s": 12.0}]
    assert plan["duracion_estimada_s"] == 12.0


def test_guardar_y_cargar_plan_cortes_crea_carpeta_y_preserva_utf8(tmp_path):
    ruta_json = tmp_path / "planes" / "sesion_17_12" / "plan_partida_01.json"
    partida = {
        "indice": 1,
        "campeon": "Cho'Gath",
        "rivales": ["K'Sante", "Viego"],
        "resultado": "Win",
        "kda": {"kills": 6, "deaths": 2, "assists": 9},
    }
    plan = {
        "duracion_original_s": 1500.0,
        "duracion_estimada_s": 620.5,
        "tramos_conservar": [{"inicio": 12.5, "fin": 633.0, "duracion_s": 620.5}],
        "tramos_cortar": [{"inicio": 0.0, "fin": 12.5, "duracion_s": 12.5, "motivo": "inactividad"}],
    }

    guardado = guardar_plan_cortes(str(ruta_json), partida, plan)
    assert Path(guardado).is_file()

    cargado = cargar_plan_cortes(guardado)
    assert cargado["version"] == 1
    assert cargado["partida"] == partida
    assert cargado["plan"] == plan


def test_generar_filter_complex_cortes_dos_tramos_y_validacion_vacio():
    grafo = generar_filter_complex_cortes(
        [
            {"inicio": 10.0, "fin": 25.5},
            (40.25, 60.0),
        ]
    )
    assert "[0:v]trim=start=10:end=25.5,setpts=PTS-STARTPTS[v0];" in grafo
    assert "[0:a]atrim=start=10:end=25.5,asetpts=PTS-STARTPTS[a0];" in grafo
    assert "[0:v]trim=start=40.25:end=60,setpts=PTS-STARTPTS[v1];" in grafo
    assert "[0:a]atrim=start=40.25:end=60,asetpts=PTS-STARTPTS[a1];" in grafo
    assert "[v0][a0][v1][a1]concat=n=2:v=1:a=1[outv][outa]" in grafo

    with pytest.raises(ValueError):
        generar_filter_complex_cortes([])

    with pytest.raises(ValueError):
        generar_filter_complex_cortes([{"inicio": 15.0, "fin": 15.0}])


def test_renderizar_partida_larga_usa_filter_complex_script_y_limpia_temporal(monkeypatch, tmp_path):
    vod = tmp_path / "vod.mp4"
    vod.write_bytes(b"fake_vod")
    salida = tmp_path / "export" / "partida_01.mp4"
    tramos = [
        {"inicio": 5.0, "fin": 18.0},
        {"inicio": 32.5, "fin": 50.0},
    ]

    captura = {}

    def _fake_run(cmd, **kwargs):
        captura["cmd"] = list(cmd)
        captura["kwargs"] = dict(kwargs)
        idx_script = cmd.index("-filter_complex_script") + 1
        script_path = Path(cmd[idx_script])
        captura["script_path"] = script_path
        captura["script_existia_durante_run"] = script_path.is_file()
        captura["script_contenido"] = script_path.read_text(encoding="utf-8")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(gameplay_largo.subprocess, "run", _fake_run)

    res = renderizar_partida_larga(
        vod_path=str(vod),
        tramos_conservar=tramos,
        salida_mp4=str(salida),
        ffmpeg_bin="ffmpeg_custom",
        preset="fast",
        crf=20,
    )

    assert res == str(salida)
    assert salida.parent.is_dir()
    cmd = captura["cmd"]
    assert cmd[0] == "ffmpeg_custom"
    assert "-filter_complex_script" in cmd
    assert "-map" in cmd and "[outv]" in cmd and "[outa]" in cmd
    assert "libx264" in cmd and "aac" in cmd
    assert "-movflags" in cmd and "+faststart" in cmd
    assert cmd[-1] == str(salida)
    assert captura["script_existia_durante_run"] is True
    assert "concat=n=2:v=1:a=1[outv][outa]" in captura["script_contenido"]
    if os.name == "nt":
        expected_flag = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        assert captura["kwargs"].get("creationflags") == expected_flag
    # El archivo temporal del grafo debe haberse borrado en el finally
    assert not captura["script_path"].exists()

    # Si FFmpeg devuelve código != 0, lanza RuntimeError claro y también limpia el temporal
    def _fake_run_fail(cmd, **kwargs):
        idx_script = cmd.index("-filter_complex_script") + 1
        captura["fail_script_path"] = Path(cmd[idx_script])
        return SimpleNamespace(returncode=1, stdout="", stderr="Error simulado de FFmpeg")

    monkeypatch.setattr(gameplay_largo.subprocess, "run", _fake_run_fail)
    with pytest.raises(RuntimeError, match="Error simulado de FFmpeg"):
        renderizar_partida_larga(str(vod), tramos, str(salida))
    assert not captura["fail_script_path"].exists()


def test_generar_capitulos_youtube_mapea_timeline_y_reglas_oficiales():
    # Dos tramos conservados: [100..220] (120s) y [300..420] (120s) -> duracion final 240s
    tramos = [
        {"inicio": 100.0, "fin": 220.0},
        {"inicio": 300.0, "fin": 420.0},
    ]
    eventos = [
        {"vod_s": 140.0, "EventName": "FirstBlood"},        # -> ~37s en final
        {"vod_s": 250.0, "EventName": "DragonKill"},        # en tramo cortado -> se ignora
        {"vod_s": 330.0, "EventName": "DragonKill"},        # -> 120 + 30 - 3 = 147s
        {"vod_s": 395.0, "EventName": "BaronKill"},         # -> 120 + 95 - 3 = 212s
    ]
    caps, desc = gameplay_largo.generar_capitulos_youtube(
        tramos,
        eventos,
        campeon="Aatrox",
        rival="Darius",
        kda_str="8/2/5",
    )
    assert len(caps) == 4
    assert caps[0]["marca"] == "00:00"
    titulos = [c["titulo"] for c in caps]
    assert "First Blood" in titulos
    assert "Dragón" in titulos
    assert "Barón Nashor" in titulos
    # Separación >= 10s entre capítulos consecutivos
    for prev, nxt in zip(caps, caps[1:]):
        assert nxt["tiempo_s"] - prev["tiempo_s"] >= 10.0
    assert "Capítulos:" in desc
    assert "00:00 Inicio / Fase de líneas" in desc
    assert "Aatrox vs Darius" in desc


def _crear_splash_sintetico(color_a, color_b, size=(1215, 717)):
    from PIL import Image, ImageDraw
    img = Image.new("RGB", size, color_a)
    d = ImageDraw.Draw(img)
    d.rectangle((size[0] // 2, 0, size[0], size[1]), fill=color_b)
    d.ellipse((size[0] // 3, size[1] // 4, size[0] * 2 // 3, size[1] * 3 // 4), fill=(240, 200, 90))
    return img


def test_sugerir_textos_pack_dinamico_fallback_tres_angulos_distintos():
    import generador_miniatura_yt as gmy

    res = gmy.sugerir_textos_pack_dinamico(
        campeon="Akali",
        rival="Gwen",
        kda_str="11/1/3",
        texto_base="",
        usar_ia=False,
    )
    assert set(res.keys()) == {"A", "B", "C"}
    assert all(isinstance(v, str) and v and v == v.upper() for v in res.values())
    assert len(set(res.values())) == 3

    res_sin_rival = gmy.sugerir_textos_pack_dinamico(
        campeon="Yasuo",
        rival=None,
        kda_str="9/2/4",
        texto_base="NO ME LA CREO",
        usar_ia=True,  # conftest aísla todas las API keys -> fallback local sin red
        config={},
    )
    assert len(set(res_sin_rival.values())) == 3
    assert "YASUO" in res_sin_rival["C"]


def test_generar_pack_miniaturas_dinamicas_tres_variantes_distintas_y_manifiesto(tmp_path, monkeypatch):
    from PIL import Image, ImageChops
    import generador_miniatura_yt as gmy

    splash_a = _crear_splash_sintetico((25, 35, 95), (190, 50, 70))
    splash_b = _crear_splash_sintetico((15, 95, 70), (40, 200, 180))
    icono_item = Image.new("RGBA", (64, 64), (220, 160, 40, 255))

    monkeypatch.setattr(
        gmy,
        "descargar_splash_campeon",
        lambda camp, *a, **k: splash_b.copy() if str(camp).lower() == "gwen" else splash_a.copy(),
    )
    monkeypatch.setattr(gmy, "descargar_icono_item", lambda *a, **k: icono_item.copy())

    reaccion_png = tmp_path / "reaccion.png"
    reac = Image.new("RGBA", (400, 500), (20, 200, 240, 255))
    reac.save(reaccion_png)

    out_dir = tmp_path / "pack"
    items = gmy.generar_pack_miniaturas_dinamicas(
        out_dir,
        "01_Akali",
        campeon="Akali",
        rival="Gwen",
        badge_texto="11/1/3",
        item_ids=[3157, 3089],
        reaccion_png=reaccion_png,
        cache_dir=tmp_path / "cache",
        usar_ia=False,
    )
    assert len(items) == 3
    imgs = {}
    for it in items:
        p = Path(it["path"])
        assert p.is_file()
        assert it["preview_path"] is not None and Path(it["preview_path"]).is_file()
        assert it["tamano_bytes"] <= gmy.YOUTUBE_THUMB_MAX_BYTES
        with Image.open(p) as im:
            assert im.size == (1280, 720)
            imgs[it["angulo"]] = im.convert("RGB")

    # Las 3 variantes deben diferir visualmente entre sí
    for x, y in (("A", "B"), ("B", "C"), ("A", "C")):
        diff = ImageChops.difference(imgs[x], imgs[y]).getbbox()
        assert diff is not None, f"Variantes {x} y {y} son idénticas"

    manifiesto = out_dir / "01_Akali_pack_dinamico.json"
    assert manifiesto.is_file()
    data = json.loads(manifiesto.read_text(encoding="utf-8"))
    assert len(data["variantes"]) == 3


def test_generar_pack_miniaturas_sin_rival_sigue_diferenciando_angulo_c(tmp_path, monkeypatch):
    from PIL import Image, ImageChops
    import generador_miniatura_yt as gmy

    splash = _crear_splash_sintetico((20, 40, 120), (220, 110, 30))
    monkeypatch.setattr(gmy, "descargar_splash_campeon", lambda *a, **k: splash.copy())
    monkeypatch.setattr(gmy, "descargar_icono_item", lambda *a, **k: Image.new("RGBA", (64, 64), (200, 150, 50, 255)))

    items = gmy.generar_pack_miniaturas_dinamicas(
        tmp_path / "pack_no_rival",
        "02_Yasuo",
        campeon="Yasuo",
        rival=None,
        badge_texto="9/2/4",
        item_ids=[3031],
        cache_dir=tmp_path / "cache",
        usar_ia=False,
    )
    imgs = {it["angulo"]: Image.open(it["path"]).convert("RGB") for it in items}
    for x, y in (("A", "B"), ("B", "C"), ("A", "C")):
        assert ImageChops.difference(imgs[x], imgs[y]).getbbox() is not None


def test_generar_variante_miniatura_dinamica_actualiza_una_sola_y_preserva_manifiesto(tmp_path, monkeypatch):
    from PIL import Image
    import generador_miniatura_yt as gmy

    splash_a = _crear_splash_sintetico((25, 35, 95), (190, 50, 70))
    splash_b = _crear_splash_sintetico((15, 95, 70), (40, 200, 180))
    monkeypatch.setattr(
        gmy,
        "descargar_splash_campeon",
        lambda camp, *a, **k: splash_b.copy() if str(camp).lower() == "gwen" else splash_a.copy(),
    )
    monkeypatch.setattr(gmy, "descargar_icono_item", lambda *a, **k: Image.new("RGBA", (64, 64), (200, 150, 50, 255)))

    out_dir = tmp_path / "pack_ind"
    pack = gmy.generar_pack_miniaturas_dinamicas(
        out_dir,
        "01_Akali",
        campeon="Akali",
        rival="Gwen",
        badge_texto="12/1/4",
        item_ids=[3157],
        textos={"A": "TEXTO A", "B": "TEXTO B", "C": "TEXTO C"},
        cache_dir=tmp_path / "cache",
        usar_ia=False,
    )
    assert [it["angulo"] for it in pack] == ["A", "B", "C"]

    actualizada = gmy.generar_variante_miniatura_dinamica(
        out_dir,
        "01_Akali",
        "c",
        campeon="Akali",
        rival="Gwen",
        badge_texto="12/1/4",
        item_ids=[3157],
        texto="DUELO IMPOSIBLE",
        cache_dir=tmp_path / "cache",
    )
    assert actualizada["angulo"] == "C"
    assert actualizada["texto"] == "DUELO IMPOSIBLE"
    assert actualizada["tamano_bytes"] <= gmy.YOUTUBE_THUMB_MAX_BYTES

    manifiesto = json.loads((out_dir / "01_Akali_pack_dinamico.json").read_text(encoding="utf-8"))
    vars_m = manifiesto["variantes"]
    assert [v["angulo"] for v in vars_m] == ["A", "B", "C"]
    assert vars_m[0]["texto"] == "TEXTO A"
    assert vars_m[1]["texto"] == "TEXTO B"
    assert vars_m[2]["texto"] == "DUELO IMPOSIBLE"


def test_banco_reacciones_favoritas_guardar_listar_y_eliminar(tmp_path):
    from PIL import Image
    import generador_miniatura_yt as gmy

    cache = tmp_path / "cache"
    externo = tmp_path / "no_tocar.png"
    Image.new("RGBA", (32, 32), (255, 0, 0, 255)).save(externo)

    origen = tmp_path / "mi cara feliz.PNG"
    Image.new("RGBA", (64, 64), (10, 180, 220, 255)).save(origen)

    guardada = gmy.guardar_reaccion_favorita(origen, cache)
    assert guardada.is_file()
    assert guardada.parent == gmy.carpeta_reacciones_favoritas(cache)
    assert guardada.suffix == ".png"

    favs = gmy.listar_reacciones_favoritas(cache, limite=5)
    assert [p.name for p in favs] == [guardada.name]

    # Seguridad: no debe borrar archivos fuera de reacciones_favoritas/
    assert gmy.eliminar_reaccion_favorita(externo, cache) is False
    assert externo.is_file()

    assert gmy.eliminar_reaccion_favorita(guardada, cache) is True
    assert not guardada.exists()
    assert gmy.listar_reacciones_favoritas(cache, limite=5) == []


def test_pack_sin_foto_diferencia_a_de_b_y_duelo_c_es_distinto(tmp_path, monkeypatch):
    from PIL import Image, ImageChops
    import generador_miniatura_yt as gmy

    splash_a = _crear_splash_sintetico((25, 35, 95), (190, 50, 70))
    splash_b = _crear_splash_sintetico((15, 95, 70), (40, 200, 180))
    monkeypatch.setattr(
        gmy,
        "descargar_splash_campeon",
        lambda camp, *a, **k: splash_b.copy() if str(camp).lower() == "gwen" else splash_a.copy(),
    )
    monkeypatch.setattr(gmy, "descargar_icono_item", lambda *a, **k: Image.new("RGBA", (64, 64), (200, 150, 50, 255)))

    items = gmy.generar_pack_miniaturas_dinamicas(
        tmp_path / "pack_sin_foto",
        "03_Akali",
        campeon="Akali",
        rival="Gwen",
        badge_texto="12/1/4",
        item_ids=[3157, 3089],
        reaccion_png=None,
        cache_dir=tmp_path / "cache",
        usar_ia=False,
    )
    assert len(items) == 3
    imgs = {}
    for it in items:
        assert it["tamano_bytes"] <= gmy.YOUTUBE_THUMB_MAX_BYTES
        with Image.open(it["path"]) as im:
            assert im.size == (1280, 720)
            imgs[it["angulo"]] = im.convert("RGB")
    for x, y in (("A", "B"), ("B", "C"), ("A", "C")):
        assert ImageChops.difference(imgs[x], imgs[y]).getbbox() is not None


def test_sugerir_textos_pack_dinamico_envia_contexto_items_y_badge_sin_mezclar_kda(monkeypatch):
    import generador_miniatura_yt as gmy
    import ia_clientes

    capturado: dict[str, str] = {}
    monkeypatch.setattr(gmy, "_tiene_clave_ia_pack", lambda *a, **k: True)

    def _fake_pedir_json(partes, **_kwargs):
        capturado["prompt"] = str(partes[0].get("text", "") if isinstance(partes[0], dict) else partes[0])
        return [{"A": "ME VOLVÍ LOCO", "B": "DAÑO PURO", "C": "¿GANA EL 1V1?"}]

    monkeypatch.setattr(ia_clientes, "_pedir_json_ia", _fake_pedir_json)

    res = gmy.sugerir_textos_pack_dinamico(
        campeon="Akali",
        rival="Gwen",
        kda_str="12/1/4",
        badge_texto="ES LEGAL?",
        items_nombres=["Llamasombría", "Sombrero Mortífero de Rabadon"],
        contexto="Victoria (28 min) | Eventos: 12 kills/participaciones, 2 multikills",
        usar_ia=True,
        config={},
    )
    assert res == {"A": "ME VOLVÍ LOCO", "B": "DAÑO PURO", "C": "¿GANA EL 1V1?"}
    prompt = capturado["prompt"]
    assert "KDA real: 12/1/4" in prompt
    assert "Llamasombría" in prompt
    assert "Sombrero Mortífero de Rabadon" in prompt
    assert 'Recuadro inferior ya visible en B: "ES LEGAL?"' in prompt
    assert "Victoria (28 min)" in prompt
    assert "2 multikills" in prompt


def test_variante_a_sin_foto_no_extrae_frame_vod(tmp_path, monkeypatch):
    from PIL import Image
    import generador_miniatura_yt as gmy

    splash = _crear_splash_sintetico((25, 35, 95), (190, 50, 70))
    monkeypatch.setattr(gmy, "descargar_splash_campeon", lambda *a, **k: splash.copy())
    monkeypatch.setattr(gmy, "descargar_icono_item", lambda *a, **k: Image.new("RGBA", (64, 64), (200, 150, 50, 255)))

    def _no_llamar(*_a, **_k):
        raise AssertionError("No debería extraer frame del VOD para la variante A sin foto")

    monkeypatch.setattr(gmy, "extraer_frame_vod", _no_llamar)

    entry = gmy.generar_variante_miniatura_dinamica(
        tmp_path / "pack_a_limpio",
        "01_Akali",
        "A",
        campeon="Akali",
        rival="Gwen",
        badge_texto="12/1/4",
        vod_path=tmp_path / "vod.mp4",
        reaccion_png=None,
        cache_dir=tmp_path / "cache",
    )
    assert entry["angulo"] == "A"
    with Image.open(entry["path"]) as im:
        assert im.size == (1280, 720)


def test_variante_a_con_foto_rectangular_opaca_conserva_campeon_y_no_tapa_todo(tmp_path, monkeypatch):
    from PIL import Image, ImageChops
    import generador_miniatura_yt as gmy

    splash = _crear_splash_sintetico((25, 35, 95), (220, 60, 70))
    monkeypatch.setattr(gmy, "descargar_splash_campeon", lambda *a, **k: splash.copy())
    monkeypatch.setattr(gmy, "descargar_icono_item", lambda *a, **k: Image.new("RGBA", (64, 64), (200, 150, 50, 255)))

    foto_opaca = Image.new("RGBA", (640, 360), (20, 25, 30, 255))
    assert gmy._tiene_fondo_transparente(foto_opaca) is False
    foto_path = tmp_path / "webcam.png"
    foto_opaca.save(foto_path)

    entry = gmy.generar_variante_miniatura_dinamica(
        tmp_path / "pack_opaca",
        "01_Akali",
        "A",
        campeon="Akali",
        texto="QUÉ PARTIDA",
        reaccion_png=foto_path,
        cache_dir=tmp_path / "cache",
    )
    assert entry["tamano_bytes"] <= gmy.YOUTUBE_THUMB_MAX_BYTES
    with Image.open(entry["path"]) as im:
        assert im.size == (1280, 720)
        mitad_der = im.convert("RGB").crop((720, 0, 1280, 720))
        sola_foto = Image.new("RGB", mitad_der.size, (20, 25, 30))
        assert ImageChops.difference(mitad_der, sola_foto).getbbox() is not None


def test_variante_a_con_png_recortado_transparente_detecta_transparencia_y_renderiza(tmp_path, monkeypatch):
    from PIL import Image, ImageDraw
    import generador_miniatura_yt as gmy

    splash = _crear_splash_sintetico((25, 35, 95), (220, 60, 70))
    monkeypatch.setattr(gmy, "descargar_splash_campeon", lambda *a, **k: splash.copy())
    monkeypatch.setattr(gmy, "descargar_icono_item", lambda *a, **k: Image.new("RGBA", (64, 64), (200, 150, 50, 255)))

    recorte = Image.new("RGBA", (400, 500), (0, 0, 0, 0))
    ImageDraw.Draw(recorte).ellipse((110, 80, 290, 440), fill=(240, 200, 170, 255))
    assert gmy._tiene_fondo_transparente(recorte) is True
    recorte_path = tmp_path / "recorte.png"
    recorte.save(recorte_path)

    entry = gmy.generar_variante_miniatura_dinamica(
        tmp_path / "pack_recorte",
        "01_Akali",
        "A",
        campeon="Akali",
        texto="QUÉ PARTIDA",
        reaccion_png=recorte_path,
        cache_dir=tmp_path / "cache",
    )
    assert entry["tamano_bytes"] <= gmy.YOUTUBE_THUMB_MAX_BYTES
    with Image.open(entry["path"]) as im:
        assert im.size == (1280, 720)


def test_miniatura_eco_detras_del_campeon_y_panel_opaco(tmp_path, monkeypatch):
    from PIL import Image, ImageChops
    import generador_miniatura_yt as gmy

    splash = _crear_splash_sintetico((18, 28, 82), (225, 75, 65))
    monkeypatch.setattr(gmy, "descargar_splash_campeon", lambda *a, **k: splash.copy())
    monkeypatch.setattr(gmy, "descargar_icono_item", lambda *a, **k: Image.new("RGBA", (64, 64), (200, 150, 50, 255)))

    out_eco = tmp_path / "eco_on.jpg"
    out_no_eco = tmp_path / "eco_off.jpg"
    gmy.renderizar_miniatura_yt(
        out_eco,
        campeon="Yone",
        texto="STOMPEO CON YONE",
        usar_eco=True,
        cache_dir=tmp_path / "cache",
    )
    gmy.renderizar_miniatura_yt(
        out_no_eco,
        campeon="Yone",
        texto="STOMPEO CON YONE",
        usar_eco=False,
        cache_dir=tmp_path / "cache",
    )
    assert out_eco.stat().st_size <= gmy.YOUTUBE_THUMB_MAX_BYTES
    assert out_no_eco.stat().st_size <= gmy.YOUTUBE_THUMB_MAX_BYTES
    with Image.open(out_eco) as ie, Image.open(out_no_eco) as ine:
        assert ie.size == (1280, 720)
        assert ine.size == (1280, 720)
        assert ImageChops.difference(ie.convert("RGB"), ine.convert("RGB")).getbbox() is not None

    # El panel del campeón con fade_ratio=0.22 debe ser 100% opaco en la mitad derecha del sujeto
    panel = gmy._panel_fundido_lateral(splash, ancho=820, alto=gmy.MINIATURA_H, lado="derecha", fade_ratio=0.22)
    alpha = panel.getchannel("A")
    assert alpha.getpixel((600, 360)) == 255
    assert alpha.getpixel((250, 360)) == 255
    assert alpha.getpixel((10, 360)) < 20

