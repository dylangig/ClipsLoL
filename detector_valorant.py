"""detector_valorant.py — Refinamiento visual liviano para clips de Valorant.

Módulo independiente (no modifica ni depende de lol_logger ni radar_camara):
- Detecta scoreboard abierto (tecla Tab) en la segunda mitad del clip para recortar cola muerta.
- Detecta arranque estático / mapa táctico prolongado al principio del clip para entrar directo a la acción.
"""

from __future__ import annotations

import math
import os
import subprocess
from pathlib import Path
from typing import Any

import numpy as np

SUBPROCESS_CREATIONFLAGS = (
    getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if os.name == "nt" else 0
)

FRAME_W = 320
FRAME_H = 180


def es_scoreboard_valorant(frame_rgb: np.ndarray) -> bool:
    """Heurística rápida en RGB para detectar el scoreboard (Tab) de Valorant.

    El scoreboard ocupa gran parte del centro de la pantalla con un panel
    translúcido oscuro y desaturado sobre el que destacan filas de texto/íconos.
    """
    if frame_rgb is None or getattr(frame_rgb, "ndim", 0) != 3 or frame_rgb.shape[2] < 3:
        return False
    h, w = frame_rgb.shape[:2]
    if h < 40 or w < 60:
        return False

    y0, y1 = int(h * 0.20), int(h * 0.76)
    x0, x1 = int(w * 0.16), int(w * 0.84)
    roi = frame_rgb[y0:y1, x0:x1, :3].astype(np.float32)
    if roi.size == 0:
        return False

    brillo = roi.mean(axis=2)
    sat = roi.max(axis=2) - roi.min(axis=2)

    mean_brillo = float(brillo.mean())
    std_brillo = float(brillo.std())
    mean_sat = float(sat.mean())

    # Panel oscuro/grisáceo translúcido con texto claro encima (descarta negro puro y gameplay vivo)
    ratio_panel_oscuro = float(np.mean((brillo < 88.0) & (sat < 38.0)))
    ratio_texto_claro = float(np.mean(brillo > 115.0))

    return (
        12.0 <= mean_brillo <= 95.0
        and mean_sat <= 34.0
        and ratio_panel_oscuro >= 0.56
        and std_brillo >= 10.0
        and 0.015 <= ratio_texto_claro <= 0.36
    )


def analizar_frames_valorant(
    frames: list[np.ndarray],
    fps: float = 2.0,
    min_duracion_s: float = 8.0,
    min_scoreboard_s: float = 1.5,
    min_estatico_inicio_s: float = 3.0,
    umbral_diff_estatico: float = 4.5,
) -> dict[str, Any]:
    """Analiza una secuencia de frames RGB de un clip de Valorant y sugiere recortes de inicio/fin."""
    fps = max(0.5, float(fps))
    n = len(frames)
    dur_total = n / fps
    res: dict[str, Any] = {
        "ajustar_inicio": False,
        "recorte_inicio_s": 0.0,
        "ajustar_fin": False,
        "recorte_fin_s": 0.0,
        "motivos": [],
        "frames_analizados": n,
    }
    if n < 4 or dur_total <= min_duracion_s + 1.0:
        return res

    # 1) Cola con scoreboard (Tab) en la segunda mitad del clip
    min_sb_frames = max(2, int(math.ceil(min_scoreboard_s * fps)))
    mitad = max(1, n // 2)
    racha = 0
    inicio_racha: int | None = None
    for idx in range(mitad, n):
        if es_scoreboard_valorant(frames[idx]):
            if racha == 0:
                inicio_racha = idx
            racha += 1
            if racha >= min_sb_frames and inicio_racha is not None:
                t_sb = inicio_racha / fps
                nuevo_fin_rel = max(0.0, t_sb - 0.5)
                if nuevo_fin_rel >= min_duracion_s and (dur_total - nuevo_fin_rel) >= 1.5:
                    res["ajustar_fin"] = True
                    res["recorte_fin_s"] = round(dur_total - nuevo_fin_rel, 2)
                    res["motivos"].append(f"scoreboard Tab detectado en {t_sb:.1f}s")
                break
        else:
            racha = 0
            inicio_racha = None

    # 2) Arranque estático / mapa táctico prolongado al inicio del clip
    dur_tras_fin = dur_total - res["recorte_fin_s"]
    min_est_frames = max(3, int(math.ceil(min_estatico_inicio_s * fps)))
    estaticos = 0
    for idx in range(1, min(n, int(math.ceil((dur_tras_fin - min_duracion_s) * fps)) + 1)):
        f0 = frames[idx - 1].astype(np.float32)
        f1 = frames[idx].astype(np.float32)
        diff = float(np.mean(np.abs(f1 - f0)))
        if diff < umbral_diff_estatico:
            estaticos += 1
        else:
            break

    if estaticos >= min_est_frames:
        t_accion = estaticos / fps
        recorte_ini = max(0.0, t_accion - 0.5)
        if recorte_ini >= 2.0 and (dur_tras_fin - recorte_ini) >= min_duracion_s:
            res["ajustar_inicio"] = True
            res["recorte_inicio_s"] = round(recorte_ini, 2)
            res["motivos"].append(f"arranque estático ({t_accion:.1f}s)")

    return res


def _extraer_frames_rgb(
    video_path: str | Path,
    inicio: float,
    duracion: float,
    ffmpeg_bin: str = "ffmpeg",
    fps: float = 2.0,
) -> list[np.ndarray]:
    """Extrae frames RGB 320x180 a `fps` mediante un único subproceso FFmpeg."""
    if duracion <= 0.5:
        return []
    cmd = [
        str(ffmpeg_bin or "ffmpeg"),
        "-hide_banner",
        "-loglevel",
        "error",
        "-ss",
        f"{max(0.0, float(inicio)):.3f}",
        "-t",
        f"{float(duracion):.3f}",
        "-i",
        str(video_path),
        "-vf",
        f"fps={fps:.2f},scale={FRAME_W}:{FRAME_H}",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-",
    ]
    proc = subprocess.run(
        cmd,
        capture_output=True,
        timeout=30,
        creationflags=SUBPROCESS_CREATIONFLAGS,
    )
    if proc.returncode != 0 or not proc.stdout:
        return []
    frame_bytes = FRAME_W * FRAME_H * 3
    n_frames = len(proc.stdout) // frame_bytes
    if n_frames <= 0:
        return []
    arr = np.frombuffer(proc.stdout[: n_frames * frame_bytes], dtype=np.uint8)
    arr = arr.reshape((n_frames, FRAME_H, FRAME_W, 3))
    return [arr[i] for i in range(n_frames)]


def refinar_corte_valorant(
    video_path: str | Path,
    corte: dict[str, Any],
    ffmpeg_bin: str | None = None,
    min_duracion_s: float = 8.0,
    fps: float = 2.0,
) -> dict[str, Any]:
    """Refina in-place `corte['inicio']` y `corte['fin']` para clips de Valorant."""
    try:
        ini = float(corte.get("inicio", 0.0))
        fin = float(corte.get("fin", 0.0))
    except (TypeError, ValueError):
        return {"aplicado": False}

    dur = fin - ini
    if dur <= min_duracion_s + 1.0:
        return {"aplicado": False}

    try:
        frames = _extraer_frames_rgb(
            video_path, ini, dur, ffmpeg_bin=str(ffmpeg_bin or "ffmpeg"), fps=fps
        )
    except Exception:
        return {"aplicado": False}

    analisis = analizar_frames_valorant(frames, fps=fps, min_duracion_s=min_duracion_s)
    aplicado = False
    if analisis["ajustar_inicio"] and analisis["recorte_inicio_s"] > 0:
        ini = round(ini + analisis["recorte_inicio_s"], 2)
        aplicado = True
    if analisis["ajustar_fin"] and analisis["recorte_fin_s"] > 0:
        fin = round(fin - analisis["recorte_fin_s"], 2)
        aplicado = True

    if aplicado and (fin - ini) >= min_duracion_s:
        corte["inicio"] = ini
        corte["fin"] = fin
        analisis["aplicado"] = True
        corte["refinado_valorant"] = analisis
        return analisis

    analisis["aplicado"] = False
    return analisis


__all__ = [
    "analizar_frames_valorant",
    "es_scoreboard_valorant",
    "refinar_corte_valorant",
]
