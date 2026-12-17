"""Tests del Bloque 2: importador de CSV de analytics + motor de insights."""
import io
import json
import zipfile
from pathlib import Path

import pytest

import analytics_csv as ac

TIKTOK_CONTENT = (
    "Video title,Video link,Post time,Total likes,Total comments,Total shares,Total views\n"
    "Total,,,100,10,5,10000\n"
    "Se le fue de las manos. #lol,https://www.tiktok.com/@user/video/7300000000000000001,2026-12-04 10:00,1.2K,30,12,4.4K\n"
    "¿Flash o te quedabas?,https://www.tiktok.com/@user/video/7300000000000000002,2026-12-04 18:00,300,5,2,1.6K\n"
)
YT_TABLA = (
    "Contenido,Título del video,Hora de publicación del video,Duración,Vistas,Vistas interesadas,"
    "Suscriptores,Impresiones,Porcentaje de clics de las impresiones (%)\n"
    "Total,,,,6200,5000,12,0,\n"
    "6OKQ0wcJOa8,Aurora Double Kill: doble impacto | LoL,\"4 dic 2026\",0:00:20,\"2,1 K\",1800,5,9000,\"4,5\"\n"
)


def _preparar(tmp_path: Path) -> Path:
    base = tmp_path / "App"
    (base / "logs").mkdir(parents=True)
    pub = {
        "clips": {
            "Aurora 02-12/Clip_15_Double_Kill_con_Aurora_doble_impacto": {
                "youtube": {"estado": "publicado", "video_id": "6OKQ0wcJOa8", "fecha": "2026-12-04T08:00:00+00:00"},
                "tiktok": {"estado": "publicado", "url": "https://www.tiktok.com/@user/video/7300000000000000001",
                           "fecha": "2026-12-04T10:00:00+00:00"},
            }
        }
    }
    (base / "publicaciones.json").write_text(json.dumps(pub), encoding="utf-8")
    ev = {
        "tipo": "generado",
        "clip_archivo": str(base / "Clips_Listos" / "Aurora 02-12" / "Clip_15_Double_Kill_con_Aurora_doble_impacto" / "video.mp4"),
        "campeon": "Aurora", "duracion_s": 19.5, "gancho_overlay": "Se le fue de las manos.",
        "cta_overlay": "¿Flash o te quedabas?", "titulo_yt": "Aurora Double Kill: doble impacto | LoL",
        "fecha": "2026-12-04T07:00:00", "metricas": {},
    }
    (base / "logs" / "metricas_clips.jsonl").write_text(json.dumps(ev, ensure_ascii=False) + "\n", encoding="utf-8")
    return base


# ---------------------------------------------------------------- a) parseo
def test_parse_valores():
    assert ac.parse_numero("1.6K") == 1600
    assert ac.parse_numero("4,4 K") == 4400
    assert ac.parse_numero("1.234") == 1234
    assert ac.parse_numero("1,234.5") == 1234.5
    assert ac.parse_numero("-") is None
    assert ac.parse_porcentaje("12,5%") == 12.5
    assert ac.parse_duracion("0:00:20") == 20
    assert ac.parse_duracion("1:05") == 65
    assert ac.parse_fecha("4 dic 2026") == "2026-12-04"
    assert ac.parse_fecha("Dec 4, 2026") == "2026-12-04"
    assert ac.parse_fecha("04/12/2026") == "2026-12-04"


def test_parse_tiktok_content_excluye_total():
    r = ac.parsear_csv_texto(TIKTOK_CONTENT, "Content.csv")
    assert r["fuente"] == "tiktok"
    assert len(r["clips"]) == 2
    c = r["clips"][0]
    assert c["vistas"] == 4400 and c["likes"] == 1200 and c["compartidos"] == 12
    assert c["fecha_publicacion"] == "2026-12-04"


def test_parse_youtube_tabla():
    r = ac.parsear_csv_texto(YT_TABLA, "Datos de la tabla.csv")
    assert r["fuente"] == "youtube"
    assert len(r["clips"]) == 1
    c = r["clips"][0]
    assert c["video_id"] == "6OKQ0wcJOa8" and c["vistas"] == 2100 and c["duracion_s"] == 20
    assert c["vistas_interesadas"] == 1800 and c["ctr_pct"] == 4.5 and c["suscriptores"] == 5


def test_parse_overview_diario():
    txt = "Date,Video Views,Profile Views,Likes,Comments,Shares\nTotal,10,5,1,1,1\n2026-12-04,10,5,1,1,1\n"
    r = ac.parsear_csv_texto(txt, "Overview.csv")
    assert r["clips"] == [] and len(r["diario"]) == 1 and r["diario"][0]["vistas"] == 10


# ---------------------------------------------------------------- b) cruce + idempotencia
def test_importar_cruza_e_idempotente(tmp_path):
    base = _preparar(tmp_path)
    zpath = tmp_path / "export.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("Content.csv", TIKTOK_CONTENT)
        zf.writestr("Datos de la tabla.csv", YT_TABLA)
    r1 = ac.importar_csv(zpath, base_dir=base)
    assert r1["ok"] and r1["registros"] == 3 and r1["nuevos"] == 3
    assert r1["vinculados"] >= 2
    por_clave = {d["clave"]: d for d in r1["detalle"]}
    yt = por_clave["youtube:6OKQ0wcJOa8"]
    assert yt["vinculo"] == "video_id" and yt["campeon"] == "Aurora"
    assert yt["gancho_overlay"] == "Se le fue de las manos."
    tk = por_clave["tiktok:7300000000000000001"]
    assert tk["vinculo"] == "url" and tk["duracion_s"] == 19.5
    destino = base / "logs" / ac.ARCHIVO_IMPORTADO
    n_lineas = len(destino.read_text(encoding="utf-8").splitlines())
    r2 = ac.importar_csv(zpath, base_dir=base)
    assert r2["nuevos"] == 0 and r2["actualizados"] == 0 and r2["sin_cambios"] == 3
    assert len(destino.read_text(encoding="utf-8").splitlines()) == n_lineas == 3
    # La ruta real de métricas nunca se toca
    assert len((base / "logs" / "metricas_clips.jsonl").read_text(encoding="utf-8").splitlines()) == 1


def test_importar_ruta_inexistente(tmp_path):
    r = ac.importar_csv(tmp_path / "nada.csv", base_dir=tmp_path)
    assert not r["ok"] and r["errores"]


# ---------------------------------------------------------------- c) insights
def _reg(vistas, dur, gancho, dia, campeon="Ahri", fuente="tiktok", n=[0]):
    n[0] += 1
    return {"tipo": ac.TIPO_CLIP, "fuente": fuente, "clave": f"{fuente}:{n[0]}", "vistas": vistas,
            "likes": vistas // 10, "comentarios": vistas // 100, "compartidos": vistas // 50,
            "duracion_s": dur, "gancho_overlay": gancho, "fecha_publicacion": dia, "campeon": campeon}


def test_insights_duracion_pregunta_y_ritmo():
    regs = [
        _reg(5000, 20, "¿La peleabas?", "2026-12-01"),
        _reg(4800, 21, "¿Flash o no?", "2026-12-02"),
        _reg(1000, 33, "Se definió rápido.", "2026-12-03", "Zed"),
        _reg(1200, 35, "Todo se descontroló.", "2026-12-04", "Zed"),
        _reg(900, 31, "Pelea enorme.", "2026-12-05", "Zed"),
        _reg(700, 30, "Jugada limpia.", "2026-12-06", "Zed"),
    ]
    # Tres clips el mismo día con peores resultados
    regs += [_reg(300, 30, "Otra más.", "2026-12-10", "Zed") for _ in range(3)]
    ins = ac.generar_insights_analytics(registros=regs)
    assert ins["hay_datos"] and ins["n_clips"] == len(regs)
    grupos_dur = {g["grupo"]: g for g in ins["por_duracion"]}
    assert grupos_dur["<=20s"]["n"] == 1 and grupos_dur["21-29s"]["n"] == 1
    grupos_gancho = {g["grupo"]: g for g in ins["por_gancho"]}
    assert grupos_gancho["pregunta"]["prom_vistas"] > grupos_gancho["descriptivo"]["prom_vistas"]
    frec = {g["grupo"]: g for g in ins["por_frecuencia"]}
    assert frec["3+/día"]["prom_vistas"] < frec["1-2/día"]["prom_vistas"]
    texto = " ".join(ins["recomendaciones"])
    assert "≤22 s" in texto and "pregunta" in texto and "3+ clips" in texto
    assert ins["resumen"]["engagement_pct"] > 0


def test_insights_sin_datos_fallback(tmp_path):
    ins = ac.generar_insights_analytics(base_dir=tmp_path)
    assert ins["hay_datos"] is False
    assert ins["recomendaciones"] and "importá" in ins["recomendaciones"][0].lower()
    pesos = ac.obtener_pesos_analytics(base_dir=tmp_path)
    assert pesos["hay_datos"] is False
    assert all(v == 1.0 for v in pesos["pesos_angulo"].values())


def test_pesos_y_conexion_con_estilo(tmp_path):
    regs = [_reg(5000, 20, "¿La peleabas?", "2026-12-01"), _reg(4000, 21, "¿Flash?", "2026-12-02"),
            _reg(500, 33, "Se definió.", "2026-12-03"), _reg(600, 34, "Se acabó.", "2026-12-04")]
    pesos = ac.obtener_pesos_analytics(registros=regs)
    assert pesos["hay_datos"] and pesos["pesos_gancho"]["pregunta"] > 1.0 > pesos["pesos_gancho"]["descriptivo"]
    import banco_estilo
    import titulos_ia
    assert banco_estilo.obtener_pesos_analytics(tmp_path)["hay_datos"] is False
    base = titulos_ia.puntuar_candidato_copy("¿La peleabas?", {}, angulo_objetivo="reaccion")
    con = titulos_ia.puntuar_candidato_copy("¿La peleabas?", {}, angulo_objetivo="reaccion", pesos_analytics=pesos)
    assert con > base
    assert titulos_ia.puntuar_candidato_copy("¿La peleabas?", {}, angulo_objetivo="reaccion",
                                              pesos_analytics=ac.pesos_neutros()) == base
