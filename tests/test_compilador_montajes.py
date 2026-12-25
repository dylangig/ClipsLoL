import json
import pytest
import subprocess
from pathlib import Path

from PIL import Image

import compilador
import config_utils
import render_graficos


def _crear_clip_sintetico(destino: Path, color_gp: str = "0x00AA00", duracion_s: float = 6.0, freq_hz: int = 440) -> Path:
    ffmpeg_bin = str(config_utils.FFMPEG_PATH or "ffmpeg")
    fc = (
        f"color=c=0x0000FF:s=1080x640:d={duracion_s}:r=30[top];"
        f"color=c={color_gp}:s=1080x1280:d={duracion_s}:r=30[gp];"
        f"[top][gp]vstack=inputs=2,format=yuv420p[v]"
    )
    cmd = [
        ffmpeg_bin, "-y",
        "-f", "lavfi", "-i", f"sine=frequency={freq_hz}:duration={duracion_s}",
        "-filter_complex", fc,
        "-map", "[v]", "-map", "0:a",
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "24",
        "-c:a", "aac", "-b:a", "128k",
        "-loglevel", "error",
        str(destino),
    ]
    r = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=60,
        creationflags=config_utils.SUBPROCESS_CREATIONFLAGS,
    )
    assert r.returncode == 0, f"FFmpeg error: {r.stderr}"
    return destino


def test_fusion_ventanas_solapadas_y_cercanas():
    # Solapadas (2..8.5 y 6..12.5) y cercanas (<1.5s: 12.5 -> 13.8) se fusionan en 1 tramo; 22..28 queda aparte
    ventanas = [(2.0, 8.5), (6.0, 12.5), (13.8, 17.0), (22.0, 28.0)]
    res = compilador.fusionar_ventanas(ventanas, margen_fusion_s=1.5)
    assert res == [(2.0, 17.0), (22.0, 28.0)]

    # Desde momentos_rel: dos kills cercanas (6.0 y 9.0) se fusionan; sin momentos -> centro del clip
    v_kills = compilador.construir_ventanas_clip(duracion=25.0, momentos_rel=[6.0, 9.0])
    assert v_kills == [(1.5, 11.0)]

    v_fallback = compilador.construir_ventanas_clip(duracion=20.0, momentos_rel=[])
    assert v_fallback == [(5.5, 12.0)]


def test_normalizacion_victimas_y_filtrado_partida(tmp_path):
    assert compilador.normalizar_nombre_victima("  Kalista ") == "kalista"
    assert compilador.normalizar_nombre_victima("KÁLISTA") == "kalista"
    assert compilador.normalizar_nombre_victima("Cho'Gath") == "cho gath"
    assert compilador.coincide_victima("Cho'Gath", "chogath") is True
    assert compilador.coincide_victima("Jhin", "  JHIN ") is True

    partida = tmp_path / "Partida_01_Wukong"
    c1 = partida / "Clip_01_Kalista"
    c2 = partida / "Clip_02_Jhin"
    c1.mkdir(parents=True)
    c2.mkdir(parents=True)
    (c1 / "video.mp4").write_bytes(b"mp4")
    (c2 / "video.mp4").write_bytes(b"mp4")
    (c1 / "metadata.json").write_text(
        json.dumps({"titulo": "Kill a Kalista", "campeon": "Wukong", "victimas": ["Kalista"], "inicio": 100.0, "fin": 115.0, "duracion": 15.0, "momentos_rel": [8.0]}),
        encoding="utf-8",
    )
    (c2 / "metadata.json").write_text(
        json.dumps({"titulo": "Kill a Jhin", "campeon": "Wukong", "victimas": ["Jhin"], "inicio": 200.0, "fin": 215.0, "duracion": 15.0, "momentos_rel": [7.0]}),
        encoding="utf-8",
    )

    assert compilador.listar_victimas_partida(partida) == ["Jhin", "Kalista"]

    segs_kalista = compilador.recolectar_segmentos_partida(partida, victima_filtro=" KALISTA ")
    assert len(segs_kalista) == 1
    assert segs_kalista[0]["clip_nombre"] == "Clip_01_Kalista"
    assert "Kalista" in compilador.sugerir_gancho_montaje(segs_kalista, victima_filtro="kalista")


def test_reordenamiento_y_recorte_por_segmento():
    segs = [
        {"id": "A", "inicio": 1.0, "fin": 6.0, "duracion_clip": 15.0},
        {"id": "B", "inicio": 2.0, "fin": 8.0, "duracion_clip": 15.0},
        {"id": "C", "inicio": 3.0, "fin": 9.0, "duracion_clip": 15.0},
    ]
    mov = compilador.reordenar_segmento(segs, 2, -1)
    assert [s["id"] for s in mov] == ["A", "C", "B"]

    rec = compilador.actualizar_recorte_segmento(mov, 1, inicio=4.5, fin=20.0)
    assert rec[1]["inicio"] == 4.5
    assert rec[1]["fin"] == 15.0  # acotado a duracion_clip


@pytest.mark.slow
def test_compilador_montaje_ffmpeg_real_con_contador_png(tmp_path):
    # 1) Validar PNG transparente 1/3
    badge_png = compilador.generar_contador_png(1, 3, tmp_path / "badge.png")
    assert badge_png.is_file()
    with Image.open(badge_png) as im:
        assert im.mode == "RGBA"
        assert im.size[0] >= 96 and im.size[1] >= 56

    # 2) Crear dos clips sintéticos 1080x1920 (el primero con video.orig.mp4 limpio + video.mp4 dummy)
    clips_root = tmp_path / "Clips_Listos"
    partida = clips_root / "VOD_01" / "Partida_01_Wukong"
    c1 = partida / "Clip_01_Kalista"
    c2 = partida / "Clip_02_Kalista"
    c1.mkdir(parents=True)
    c2.mkdir(parents=True)

    _crear_clip_sintetico(c1 / "video.orig.mp4", color_gp="0x00AA00", duracion_s=5.0)
    (c1 / "video.mp4").write_bytes(b"NO_DEBE_LEERSE_SI_EXISTE_ORIG")
    _crear_clip_sintetico(c2 / "video.mp4", color_gp="0xAA2200", duracion_s=5.0, freq_hz=880)

    for c, ini_vod in ((c1, 100.0), (c2, 220.0)):
        (c / "metadata.json").write_text(
            json.dumps({
                "titulo": "Kill a Kalista",
                "campeon": "Wukong",
                "victimas": ["Kalista"],
                "inicio": ini_vod,
                "fin": ini_vod + 5.0,
                "momentos_rel": [2.5],
            }),
            encoding="utf-8",
        )

    segs = compilador.recolectar_segmentos_partida(partida, victima_filtro="kalista")
    assert len(segs) == 2

    out_dir = compilador.compilar_montaje(
        segs,
        nombre_montaje="Montaje_Kalista",
        gancho_texto="Arruinandole la partida a Kalista",
        cta_texto="Lo peleabas o te ibas?",
        mostrar_contador=True,
        aplicar_overlays=False,
        clips_dir=clips_root,
        victima_filtro="Kalista",
        config={"layout_preset": "Clásico LoL v2 (Gameplay 69%)"},
    )
    assert out_dir.parent.name == "Montajes"
    video_out = out_dir / "video.mp4"
    assert video_out.is_file() and video_out.stat().st_size > 0
    assert render_graficos._resolucion_video(video_out) == (1080, 1920)

    meta = json.loads((out_dir / "metadata.json").read_text(encoding="utf-8"))
    assert meta["es_montaje"] is True
    assert meta["cantidad_segmentos"] == 2
    assert meta["victimas"] == ["Kalista"]
    assert meta["gancho_overlay"] == "Arruinandole la partida a Kalista"

    # Verificar que el audio del segundo segmento (t > 5s) existe y no quedó cortado/congelado
    ffprobe_bin = str(config_utils.FFPROBE_PATH or "ffprobe")
    r_aud = subprocess.run(
        [
            ffprobe_bin, "-v", "error", "-select_streams", "a:0",
            "-show_entries", "stream=codec_name,sample_rate,duration",
            "-of", "default=noprint_wrappers=1", str(video_out),
        ],
        capture_output=True, text=True, check=True,
        creationflags=config_utils.SUBPROCESS_CREATIONFLAGS,
    )
    assert "codec_name=aac" in r_aud.stdout
    assert "sample_rate=48000" in r_aud.stdout
