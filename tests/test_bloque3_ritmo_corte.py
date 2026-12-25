"""Tests del Bloque 3: arranque muerto y corte fino al resolverse la jugada (funciones puras + enganches)."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import detector_ritmo as dr


# ---------------------------------------------------------------- a) arranque muerto
def test_arranque_muerto_primer_evento_tardio_adelanta_inicio():
    r = dr.evaluar_arranque_clip(30.0, momentos_rel=[11.0, 16.0])
    assert r["ajustar_inicio"] is True
    # lead-in de 2.5 s antes de la acción y nunca más cerca de 1.5 s del primer evento
    assert r["inicio_sugerido_s"] == 8.5
    assert r["inicio_sugerido_s"] <= 11.0 - 1.5
    assert r["motivo"]


def test_arranque_respeta_margen_minimo_de_duracion():
    r = dr.evaluar_arranque_clip(20.0, momentos_rel=[17.0], margen_min_s=12.0)
    assert r["ajustar_inicio"] is True
    assert r["inicio_sugerido_s"] <= 20.0 - 12.0
    assert r["inicio_sugerido_s"] <= 17.0 - 1.5


def test_arranque_usa_rms_visual_y_dialogo_cercano():
    rms = [0.01] * 9 + [0.9] * 10          # la acción suena desde el segundo 9
    r = dr.evaluar_arranque_clip(25.0, niveles_rms=rms)
    assert r["ajustar_inicio"] is True and abs(r["inicio_sugerido_s"] - 6.5) < 1e-6

    visual = [0.0] * 8 + [1.0] * 10
    r = dr.evaluar_arranque_clip(25.0, actividad_visual=visual, momentos_rel=[12.0])
    assert r["inicio_actividad_s"] == 8.0 and r["inicio_sugerido_s"] == 5.5

    # Charla de relleno al inicio (lejos del evento) no cuenta como acción
    segs = [{"inicio": 0.5, "fin": 3.0, "texto": "buenas gente"}]
    r = dr.evaluar_arranque_clip(30.0, momentos_rel=[12.0], segmentos_srt=segs)
    assert r["inicio_sugerido_s"] == 9.5
    # Diálogo que arma la jugada justo antes del evento sí adelanta el límite
    segs = [{"inicio": 8.0, "fin": 11.0, "texto": "ahi voy"}]
    r = dr.evaluar_arranque_clip(30.0, momentos_rel=[12.0], segmentos_srt=segs)
    assert r["inicio_sugerido_s"] == 5.5


def test_preroll_excesivo_sobre_objetivo_con_poco_margen():
    # Clip de 28 s (> 22 s objetivo) con primer evento a 4.2 s: recorte chico pero justificado
    r = dr.evaluar_arranque_clip(28.0, momentos_rel=[4.2], duracion_objetivo_max=22.0)
    assert r["ajustar_inicio"] is True
    assert r["inicio_sugerido_s"] == 1.7


# ---------------------------------------------------------------- b) cola muerta
def test_cola_muerta_recorta_cerca_de_la_resolucion():
    r = dr.sugerir_corte_cierre(30.0, inicio_s=0.0, momentos_rel=[8.0, 14.0], ultimo_evento_rel=14.0)
    assert r["ajustar_fin"] is True
    assert r["fin_sugerido_s"] == 16.0            # ultimo evento + 2.0 s
    assert 14.0 <= r["fin_sugerido_s"] - 0.0 <= 22.0
    assert r["fin_sugerido_s"] >= 14.0 + 1.0


def test_cola_muerta_extiende_a_retencion_minima_y_respeta_tope():
    # Resolución temprana: no se baja de 14 s efectivos
    r = dr.sugerir_corte_cierre(30.0, inicio_s=2.0, momentos_rel=[6.0])
    assert r["ajustar_fin"] is True and r["fin_sugerido_s"] == 16.0
    # Acción larguísima: nunca supera el tope; si la resolución no entra, no recorta
    r = dr.sugerir_corte_cierre(40.0, inicio_s=0.0, ultimo_evento_rel=30.0, duracion_tope_s=26.0)
    assert r["ajustar_fin"] is False and r["fin_sugerido_s"] == 40.0
    r = dr.sugerir_corte_cierre(40.0, inicio_s=0.0, ultimo_evento_rel=22.0, duracion_tope_s=26.0)
    assert r["ajustar_fin"] is True and r["fin_sugerido_s"] <= 26.0 and r["fin_sugerido_s"] >= 22.0 + 1.0


def test_cola_muerta_explicita_marca_resolucion():
    r = dr.sugerir_corte_cierre(28.0, colas_muertas=[(16.0, 28.0)], momentos_rel=[10.0])
    assert r["ajustar_fin"] is True and r["resolucion_s"] == 16.0 and r["fin_sugerido_s"] == 18.0
    # Una pausa en medio del clip (no llega al final) no cuenta
    r = dr.sugerir_corte_cierre(28.0, colas_muertas=[(5.0, 9.0)], momentos_rel=[26.0])
    assert r["ajustar_fin"] is False


# ---------------------------------------------------------------- c) sin cambios
def test_clip_ya_ajustado_no_se_altera():
    ini = dr.evaluar_arranque_clip(18.0, momentos_rel=[3.5, 12.0])
    assert ini["ajustar_inicio"] is False and ini["inicio_sugerido_s"] == 0.0
    fin = dr.sugerir_corte_cierre(18.0, momentos_rel=[3.5, 15.5])
    assert fin["ajustar_fin"] is False and fin["fin_sugerido_s"] == 18.0


def test_sin_senales_o_datos_invalidos_no_rompe():
    assert dr.evaluar_arranque_clip(25.0)["ajustar_inicio"] is False
    assert dr.sugerir_corte_cierre(25.0)["ajustar_fin"] is False
    assert dr.evaluar_arranque_clip(None, momentos_rel=["x", None, float("nan")])["ajustar_inicio"] is False
    assert dr.sugerir_corte_cierre("abc")["ajustar_fin"] is False
    assert dr.evaluar_arranque_clip(10.0, momentos_rel=[9.0])["ajustar_inicio"] is False  # <= margen_min


# ---------------------------------------------------------------- pipeline (tiempos absolutos)
def _corte(inicio=100.0, fin=130.0, momentos=(112.0, 116.0), ultimo=116.0):
    return {"inicio": inicio, "fin": fin, "momentos": list(momentos), "ultimo_evento_clave": ultimo}


def test_aplicar_ritmo_ajusta_bordes_y_mantiene_momentos_coherentes():
    c = _corte()
    sug = dr.aplicar_ritmo_a_corte(c, aplicar=True, duracion_vod=500.0)
    assert sug["aplicado"] is True and c["ritmo_aplicado"] is True
    assert c["inicio"] == 109.5 and c["fin"] == 123.5
    assert c["inicio"] <= 112.0 - 1.5 and c["fin"] >= 116.0 + 1.0
    assert c["t_start"] == c["inicio"] and c["t_end"] == c["fin"]
    assert c["momentos"] == [112.0, 116.0]           # absolutos intactos -> momentos_rel sigue válido
    assert 0.0 <= 112.0 - c["inicio"] <= c["fin"] - c["inicio"]


def test_aplicar_ritmo_modo_manual_solo_guarda_sugerencia():
    c = _corte()
    sug = dr.aplicar_ritmo_a_corte(c, aplicar=False)
    assert sug["aplicado"] is False
    assert (c["inicio"], c["fin"]) == (100.0, 130.0) and "ritmo_aplicado" not in c
    assert c["sugerencia_ritmo"]["ajustar_inicio"] is True


def test_guardar_metadatos_persiste_sugerencia_y_momentos_rel(tmp_path):
    import main
    c = _corte()
    dr.aplicar_ritmo_a_corte(c, aplicar=False)
    c.update({"titulo": "t", "champion": "Zed"})
    main.guardar_metadatos(tmp_path / "Clip_01", "t", "r", corte=c)
    meta = json.loads((tmp_path / "Clip_01" / "metadata.json").read_text(encoding="utf-8"))
    assert meta["sugerencia_ritmo"]["ajustar_inicio"] is True
    assert meta["momentos_rel"] == [12.0, 16.0]


def test_leer_srt_segmentos(tmp_path):
    p = tmp_path / "s.srt"
    p.write_text("1\n00:00:01,500 --> 00:00:03,000\nhola\nmundo\n\n2\n00:00:10,000 --> 00:00:11,250\nkill\n", encoding="utf-8")
    segs = dr.leer_srt_segmentos(p)
    assert segs[0] == {"inicio": 1.5, "fin": 3.0, "texto": "hola mundo"}
    assert segs[1]["inicio"] == 10.0
    assert dr.leer_srt_segmentos(tmp_path / "no_existe.srt") == []


# ---------------------------------------------------------------- GUI (sin video real)
def test_gui_sugerir_y_aplicar_recorte_con_resync_de_overlays(tmp_path, monkeypatch):
    import gui
    clip = tmp_path / "Clip_01"
    clip.mkdir()
    (clip / "video.mp4").write_bytes(b"x")
    (clip / "video.orig.mp4").write_bytes(b"x")
    (clip / "metadata.json").write_text(json.dumps(
        {"momentos_rel": [14.0], "gancho_overlay": "GANCHO", "cta_overlay": "CTA"}), encoding="utf-8")
    monkeypatch.setattr(gui, "_obtener_duracion_video_edicion", lambda *a, **k: 30.0)

    sug = gui.sugerir_recorte_clip(clip / "video.mp4")
    assert sug["hay_sugerencia"] and sug["ajustar_inicio"] and sug["ajustar_fin"]
    assert sug["inicio_s"] == 11.5 and sug["fin_s"] == 25.5

    llamadas = {}
    monkeypatch.setattr(gui, "recortar_video_clip", lambda vp, i, f: llamadas.setdefault("recorte", (i, f)))

    class _M:
        @staticmethod
        def inyectar_overlays_clip(video, **kw):
            llamadas["overlay"] = (Path(video).name, kw)
    monkeypatch.setattr(gui, "main_mod", _M)
    out = gui.aplicar_sugerencia_recorte_clip(clip / "video.mp4", sug)
    assert out["aplicado"] is True
    assert llamadas["recorte"] == (sug["inicio_s"], sug["fin_s"])
    assert llamadas["overlay"][0] == "video.mp4" and llamadas["overlay"][1]["forzar"] is True
    assert llamadas["overlay"][1]["gancho_texto"] == "GANCHO"

    # sin video.orig.mp4 sincronizado no se re-quema nada
    (clip / "video.orig.mp4").unlink()
    llamadas.pop("overlay")
    assert gui.resincronizar_overlays_clip(clip / "video.mp4") is False
    assert "overlay" not in llamadas
