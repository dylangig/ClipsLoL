"""Tests unitarios para las mejoras v41 de ClipsLoL."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import banco_estilo
import config_utils
import generador_copy
import gui
import publicador
import titulos_ia
from ui.procesar import (
    eliminar_vod_seguro,
    formatear_tamano_archivo,
    validar_ruta_vod_eliminable,
)


def test_eliminar_vod_dentro_de_vods_y_limpia_subcarpeta_vacia(tmp_path):
    vods = tmp_path / "VODs"
    sesion = vods / "VOD_2026-12-17_20-00"
    sesion.mkdir(parents=True)
    archivo = sesion / "partida.mp4"
    archivo.write_bytes(b"0" * (2 * 1024 * 1024))

    assert validar_ruta_vod_eliminable(archivo, vods) == archivo.resolve()
    res = eliminar_vod_seguro(archivo, vods, reintentos=2, espera_s=0.0)
    assert res["ok"] is True
    assert not archivo.exists()
    assert res["bytes_liberados"] == 2 * 1024 * 1024
    assert res["carpeta_eliminada"] == sesion.resolve()
    assert not sesion.exists()
    assert vods.exists()
    assert "MB" in formatear_tamano_archivo(res["bytes_liberados"])


def test_eliminar_vod_no_borra_subcarpeta_si_quedan_archivos(tmp_path):
    vods = tmp_path / "VODs"
    sesion = vods / "VOD_2026-12-17_21-00"
    sesion.mkdir(parents=True)
    v1 = sesion / "parte1.mp4"
    v2 = sesion / "parte2.mp4"
    v1.write_bytes(b"abc")
    v2.write_bytes(b"def")

    res = eliminar_vod_seguro(v1, vods, reintentos=2, espera_s=0.0)
    assert res["ok"] is True
    assert not v1.exists()
    assert v2.exists()
    assert sesion.exists()
    assert res["carpeta_eliminada"] is None


def test_eliminar_vod_rechaza_rutas_fuera_de_vods(tmp_path):
    vods = tmp_path / "VODs"
    vods.mkdir()
    fuera = tmp_path / "secreto.mp4"
    fuera.write_bytes(b"no tocar")
    traversal = vods / ".." / "secreto.mp4"

    assert validar_ruta_vod_eliminable(fuera, vods) is None
    assert validar_ruta_vod_eliminable(traversal, vods) is None
    assert validar_ruta_vod_eliminable(vods, vods) is None
    assert validar_ruta_vod_eliminable("https://www.twitch.tv/videos/123", vods) is None

    res_fuera = eliminar_vod_seguro(fuera, vods, reintentos=1, espera_s=0.0)
    assert res_fuera["ok"] is False
    assert fuera.exists()

    res_trav = eliminar_vod_seguro(traversal, vods, reintentos=1, espera_s=0.0)
    assert res_trav["ok"] is False
    assert fuera.exists()


def test_descripcion_youtube_sin_duplicados_seguime_ni_streams(tmp_path, monkeypatch):
    texto_dup = (
        "¿Skill issue o champ roto?\n"
        "Seguime para más contenido\n"
        "Seguime para más jugadas y streams en vivo\n"
        "Streams en vivo en Twitch: mi_canal\n"
        "Streams en vivo: https://www.twitch.tv/mi_canal\n\n"
        "#leagueoflegends #lol #Shorts"
    )
    limpio = titulos_ia.deduplicar_descripcion_youtube(texto_dup)
    low = limpio.lower()
    assert low.count("seguime para") == 1
    assert "seguime para más contenido" not in low
    assert "seguime para más jugadas y streams en vivo" in low
    assert low.count("streams en vivo:") == 1
    assert "streams en vivo en twitch:" not in low
    assert "https://www.twitch.tv/mi_canal" in limpio

    # construir_descripcion_youtube también deduplica
    desc_built = titulos_ia.construir_descripcion_youtube(
        descripcion="",
        cta="Seguime para más contenido\nSeguime para más jugadas y streams en vivo",
        link_canal="https://www.twitch.tv/mi_canal",
        campeon="Aatrox",
    )
    assert desc_built.lower().count("seguime para") == 1
    assert desc_built.lower().count("streams en vivo:") == 1

    # generador_copy.generar_descripcion_yt_unificada también deduplica
    desc_gc = generador_copy.generar_descripcion_yt_unificada(
        "Seguime para más contenido\nSeguime para más jugadas y streams en vivo",
        "Aatrox",
        "Solo Kill",
        "https://www.twitch.tv/mi_canal",
    )
    assert desc_gc.lower().count("seguime para") == 1

    # publicador.leer_metadata deduplica descripcion_yt previa de metadata.json
    clip_dir = tmp_path / "Clip_01"
    clip_dir.mkdir()
    (clip_dir / "metadata.json").write_text(
        json.dumps(
            {
                "titulo": "Aatrox 1v2",
                "descripcion_yt": texto_dup,
                "campeon": "Aatrox",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(publicador, "BASE_DIR", tmp_path)
    meta = publicador.leer_metadata(clip_dir)
    yt_low = meta["descripcion_youtube"].lower()
    assert yt_low.count("seguime para") == 1
    assert yt_low.count("streams en vivo:") == 1


def test_registrar_metricas_generado_persiste_metadatos(tmp_path):
    metricas_file = tmp_path / "metricas_clips.jsonl"
    config_utils.registrar_metricas_generado(
        metricas_path=metricas_file,
        clip_archivo=str(tmp_path / "Clip_01" / "video.mp4"),
        campeon="Aatrox",
        categoria_evento="solokill",
        evento_texto="Solo Kill",
        duracion_s=18.5,
        pre_roll=1.5,
        post_roll=1.0,
        score_vision=8.7,
        gancho_overlay="¿Skill issue o champ roto?",
        cta_overlay="¿La peleabas o te ibas?",
        titulo_yt="Aatrox: ¿Skill issue o champ roto? | LoL",
    )
    lineas = [json.loads(ln) for ln in metricas_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(lineas) == 1
    reg = lineas[0]
    assert reg["tipo"] == "generado"
    assert reg["duracion_s"] == 18.5
    assert reg["campeon"] == "Aatrox"
    assert reg["gancho_overlay"] == "¿Skill issue o champ roto?"
    assert reg["cta_overlay"] == "¿La peleabas o te ibas?"
    assert reg["categoria_evento"] == "solokill"
    assert reg["evento_texto"] == "Solo Kill"
    assert reg["pre_roll"] == 1.5
    assert reg["post_roll"] == 1.0
    assert reg["score_vision"] == 8.7
    assert reg["titulo_yt"] == "Aatrox: ¿Skill issue o champ roto? | LoL"
    assert "metricas_path" not in reg


def test_perfil_retencion_y_pools_debate(tmp_path, monkeypatch):
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(json.dumps({"proveedores": {"gemini": "test"}}), encoding="utf-8")
    monkeypatch.setattr(gui, "_config_path", lambda: cfg_path)

    data = gui.aplicar_perfil_retencion()
    assert data["duracion_min"] == 14
    assert data["duracion_max"] == 22
    assert data["duracion_tope"] == 26
    assert data["pre_roll"] == 1.5
    assert data["post_roll"] == 1.0

    # Pools de fallback sin frases pasivas ni "Campeón vs Campeón"
    pool_g = banco_estilo.obtener_pool_ganchos_fallback(path=tmp_path / "banco_vacio.json")
    pool_c = banco_estilo.obtener_pool_ctas_fallback(path=tmp_path / "banco_vacio.json")
    assert any("?" in g for g in pool_g)
    assert any("?" in c for c in pool_c)
    for txt in pool_g + pool_c:
        low = txt.lower()
        assert "seguime para" not in low
        assert " vs " not in low


def test_aprender_de_mejores_clips_promueve_ganchos_y_ctas(tmp_path):
    banco_p = tmp_path / "banco_estilo.json"
    clip_dir = tmp_path / "Clips_Publicados" / "Clip_Top_Aatrox"
    clip_dir.mkdir(parents=True)
    (clip_dir / "metadata.json").write_text(
        json.dumps(
            {
                "gancho_overlay": "1v3 bajo torre con 50 de vida",
                "cta_overlay": "¿Qué elo le das a este jungla?",
                "campeon": "Aatrox",
                "duracion": 19.5,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    reg_pub = {
        "clips": {
            "Clip_Top_Aatrox": {"youtube": {"estado": "publicado", "video_id": "VID_TOP_1"}},
        }
    }
    videos_yt = [
        {"id": "VID_TOP_1", "titulo": "Aatrox 1v3 imposible | LoL", "vistas": 12500, "likes": 800, "comentarios": 45},
    ]
    res = banco_estilo.aprender_de_mejores_clips(
        videos_yt,
        registro_pub=reg_pub,
        base_dir=tmp_path,
        top_n=5,
        path=banco_p,
    )
    assert res["ganchos_nuevos"] == 1
    assert res["ctas_nuevos"] == 1
    assert res["campeon_top"] == "Aatrox"
    assert res["duracion_prom_s"] == 19.5
    cargado = banco_estilo.cargar_banco_estilo(banco_p)
    assert "1v3 bajo torre con 50 de vida" in cargado["ejemplos_usuario"]["ganchos"]
    assert "¿Qué elo le das a este jungla?" in cargado["ejemplos_usuario"]["ctas"]
