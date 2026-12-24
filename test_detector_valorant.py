"""Tests unitarios para detector_valorant, Whisper auto, clamp de burbujas y layouts por perfil."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import numpy as np

import detector_valorant
import perfiles_juego
import render_graficos


def _frame_gameplay(seed: int = 0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    # Gameplay colorido con brillo medio-alto y alta saturación
    img = np.zeros((180, 320, 3), dtype=np.uint8)
    img[:, :, 0] = rng.integers(80, 220, size=(180, 320), dtype=np.uint8)
    img[:, :, 1] = rng.integers(40, 140, size=(180, 320), dtype=np.uint8)
    img[:, :, 2] = rng.integers(120, 240, size=(180, 320), dtype=np.uint8)
    return img


def _frame_scoreboard() -> np.ndarray:
    # Fondo oscuro translúcido desaturado en ROI central con líneas finas de texto blanco
    img = np.full((180, 320, 3), 38, dtype=np.uint8)
    for row in range(42, 132, 12):
        img[row : row + 2, 65:255, :] = 210
    return img


def _frame_negro() -> np.ndarray:
    return np.zeros((180, 320, 3), dtype=np.uint8)


def test_es_scoreboard_valorant_distingue_scoreboard_negro_y_gameplay():
    assert detector_valorant.es_scoreboard_valorant(_frame_scoreboard()) is True
    assert detector_valorant.es_scoreboard_valorant(_frame_negro()) is False
    assert detector_valorant.es_scoreboard_valorant(_frame_gameplay(1)) is False


def test_analizar_frames_valorant_recorta_arranque_estatico_y_cola_scoreboard():
    fps = 2.0
    # 5 s estáticos (10 frames iguales) + 13 s acción (26 frames cambiantes) + 6 s scoreboard (12 frames)
    estatico = _frame_gameplay(99)
    frames = [estatico.copy() for _ in range(10)]
    frames.extend(_frame_gameplay(i + 1) for i in range(26))
    frames.extend(_frame_scoreboard() for _ in range(12))

    res = detector_valorant.analizar_frames_valorant(frames, fps=fps, min_duracion_s=8.0)
    assert res["ajustar_inicio"] is True
    assert res["recorte_inicio_s"] >= 3.5
    assert res["ajustar_fin"] is True
    assert res["recorte_fin_s"] >= 5.0
    assert any("scoreboard" in m.lower() for m in res["motivos"])
    assert any("estático" in m.lower() for m in res["motivos"])


def test_analizar_frames_valorant_no_recorta_clip_muy_corto():
    frames = [_frame_scoreboard() for _ in range(12)]  # 6 s < min_duracion_s
    res = detector_valorant.analizar_frames_valorant(frames, fps=2.0, min_duracion_s=8.0)
    assert res["ajustar_inicio"] is False
    assert res["ajustar_fin"] is False


def test_idioma_whisper_por_perfil():
    assert perfiles_juego.obtener_idioma_whisper({"perfil_juego": "lol"}) == "es"
    assert perfiles_juego.obtener_idioma_whisper({"perfil_juego": "valorant"}) == "auto"
    assert perfiles_juego.obtener_idioma_whisper({"perfil_juego": "generico"}) == "auto"


def test_layouts_recordados_por_perfil_ida_y_vuelta():
    cfg = {
        "perfil_juego": "lol",
        "layout_preset": "clasico",
        "preset_encuadre": "clasico",
        "mostrar_camara": True,
        "mostrar_kda": True,
        "camara": {"x": 2, "y": 795, "w": 471, "h": 277},
        "kda": {"x": 1535, "y": 4, "w": 372, "h": 22},
    }
    # Cambiar a Valorant: guarda LoL, aún no había layout de Valorant
    assert perfiles_juego.cambiar_perfil_con_layout(cfg, "valorant") is False
    assert cfg["perfil_juego"] == "valorant"
    assert cfg["layouts_por_perfil"]["lol"]["mostrar_kda"] is True

    # Usuario ajusta encuadre en Valorant y guarda
    cfg["mostrar_kda"] = False
    cfg["camara"] = {"x": 120, "y": 700, "w": 400, "h": 240}
    perfiles_juego.guardar_layout_perfil(cfg, "valorant")

    # Vuelve a LoL -> restaura KDA True y cámara x=2
    assert perfiles_juego.cambiar_perfil_con_layout(cfg, "lol") is True
    assert cfg["mostrar_kda"] is True
    assert cfg["camara"]["x"] == 2

    # Vuelve a Valorant -> restaura KDA False y cámara x=120
    assert perfiles_juego.cambiar_perfil_con_layout(cfg, "valorant") is True
    assert cfg["mostrar_kda"] is False
    assert cfg["camara"]["x"] == 120


def test_burbujas_subtitulo_no_se_solapan_en_ffmpeg(tmp_path: Path, monkeypatch):
    video_in = tmp_path / "in.mp4"
    video_in.write_bytes(b"fake")
    png1 = tmp_path / "b1.png"
    png2 = tmp_path / "b2.png"
    png1.write_bytes(b"png1")
    png2.write_bytes(b"png2")
    video_out = tmp_path / "out.mp4"

    capturado: dict[str, list[str]] = {}

    def _fake_encode(ffmpeg_bin, args_base, args_tail, **_kwargs):
        capturado["args"] = list(args_base)
        Path(args_tail[-1]).write_bytes(b"ok")
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(render_graficos, "_ejecutar_ffmpeg_encode_auto", _fake_encode)

    render_graficos.aplicar_burbujas_subtitulo_clip(
        video_in,
        video_out,
        burbujas=[
            {"inicio": 0.0, "fin": 2.5, "png_path": str(png1)},
            {"inicio": 2.2, "fin": 4.0, "png_path": str(png2)},
        ],
    )
    args = capturado["args"]
    fc_idx = args.index("-filter_complex") + 1
    filtro = args[fc_idx]
    # La primera burbuja debe haberse recortado a 2.2 - 0.04 = 2.160s
    assert "between(t,0.000,2.160)" in filtro
    assert "between(t,2.200,4.000)" in filtro


def test_iconos_agentes_valorant_y_entidad_por_perfil(tmp_path: Path):
    import subtitulos_ass

    assert subtitulos_ass._normalizar_clave_agente_valorant("KAY/O") == "kayo"
    assert "jett" in subtitulos_ass._AGENTES_VALORANT_UUID_FALLBACK

    # Caché local sin descarga de red
    val_png = tmp_path / "val_jett.png"
    val_png.write_bytes(b"\x89PNG\r\n\x1a\nfake")
    lol_png = tmp_path / "Sylas.png"
    lol_png.write_bytes(b"\x89PNG\r\n\x1a\nfake")

    assert subtitulos_ass.obtener_icono_entidad_png("Jett", perfil_juego="valorant", cache_dir=tmp_path, permitir_descarga=False) == val_png
    assert subtitulos_ass.obtener_icono_entidad_png("Sylas", perfil_juego="lol", cache_dir=tmp_path, permitir_descarga=False) == lol_png
    assert subtitulos_ass.obtener_icono_entidad_png("Jett", perfil_juego="generico", cache_dir=tmp_path, permitir_descarga=False) is None


def test_presets_valorant_killfeed_y_puro():
    presets = render_graficos.DEFAULT_LAYOUT_PRESETS
    assert "Valorant (Killfeed + Cámara)" in presets
    assert "Valorant (Solo Killfeed + Gameplay)" in presets
    assert "Valorant Puro (Solo Gameplay)" in presets
    p_kf = presets["Valorant (Killfeed + Cámara)"]
    assert p_kf["mostrar_kda"] is True
    assert p_kf["kda"]["x"] == 1460
    assert p_kf["kda"]["w"] == 440


def test_filtro_anti_cliches_en_ganchos():
    import titulos_ia

    assert titulos_ia.validar_texto_overlay("Mira esta jugada en Valorant!", comparar_fallback=False, historial=[]) is False
    assert titulos_ia.validar_texto_overlay("Ronda épica en site C!", comparar_fallback=False, historial=[]) is False
    assert titulos_ia.validar_texto_overlay("¿Cómo entra ese one tap en Haven?", comparar_fallback=False, historial=[]) is True

