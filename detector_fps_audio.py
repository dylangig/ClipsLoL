"""detector_fps_audio.py — Detección rápida de momentos destacados por energía de audio (sin transcribir todo el VOD).

Pensado para Valorant y otros juegos donde no existe logger local del cliente:
  1. Decodifica únicamente la pista de audio en mono 16 kHz vía FFmpeg (streaming, RAM constante).
  2. Calcula la energía RMS en ventanas cortas (0.5 s) con NumPy.
  3. Selecciona los picos de emoción/acción más altos respetando separación mínima y sin solapes.
  4. Devuelve ventanas [(inicio_s, fin_s), ...] listas para transcribir en batch con transcribir_ventanas().
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import numpy as np

from config_utils import FFMPEG_PATH, SUBPROCESS_CREATIONFLAGS


def calcular_energia_rms_ventanas(
    samples_i16: np.ndarray,
    sr: int = 16000,
    ventana_s: float = 0.5,
) -> np.ndarray:
    """Devuelve un vector float32 con la energía RMS por cada ventana de `ventana_s` segundos."""
    if samples_i16 is None or samples_i16.size == 0 or sr <= 0:
        return np.zeros(0, dtype=np.float32)
    tam = max(1, int(round(sr * max(0.1, float(ventana_s)))))
    n_bloques = samples_i16.size // tam
    if n_bloques <= 0:
        return np.zeros(0, dtype=np.float32)
    matriz = samples_i16[: n_bloques * tam].reshape(n_bloques, tam).astype(np.float32) / 32768.0
    return np.sqrt(np.mean(matriz * matriz, axis=1) + 1e-12)


def seleccionar_ventanas_desde_energia(
    rms: np.ndarray,
    duracion_total: float,
    *,
    ventana_s: float = 0.5,
    pre_s: float = 20.0,
    post_s: float = 10.0,
    min_sep_s: float = 35.0,
    max_ventanas: int = 24,
    umbral_sigma: float = 1.1,
    omitir_inicio_s: float = 0.0,
) -> list[tuple[float, float]]:
    """Convierte el perfil de energía RMS en ventanas candidatas ordenadas cronológicamente."""
    if rms is None or rms.size == 0 or duracion_total <= 0.0:
        return []
    # Descartar tramos de silencio total antes de calcular estadísticas
    activos = rms[rms > 1e-4]
    if activos.size == 0:
        return []

    med = float(np.median(activos))
    p75 = float(np.percentile(activos, 75))
    iqr = max(p75 - med, float(np.std(activos)) * 0.5, 1e-4)
    umbral = med + max(0.0, float(umbral_sigma)) * iqr

    idx_min = int(max(0.0, float(omitir_inicio_s)) / max(0.1, float(ventana_s)))
    candidatos: list[tuple[float, float]] = []
    n = rms.size
    for i in range(idx_min, n):
        val = float(rms[i])
        if val < umbral:
            continue
        izq = float(rms[i - 1]) if i > 0 else 0.0
        der = float(rms[i + 1]) if i + 1 < n else 0.0
        if val >= izq and val >= der:
            t_pico = (i + 0.5) * float(ventana_s)
            candidatos.append((val, t_pico))

    if not candidatos:
        # Respaldo: tomar directamente los máximos más altos separados
        orden_idx = np.argsort(rms)[::-1]
        for i in orden_idx:
            if int(i) < idx_min:
                continue
            val = float(rms[int(i)])
            if val <= 1e-4:
                break
            t_pico = (int(i) + 0.5) * float(ventana_s)
            candidatos.append((val, t_pico))
            if len(candidatos) >= max_ventanas * 4:
                break

    # Selección greedy por mayor energía respetando separación mínima
    candidatos.sort(key=lambda x: x[0], reverse=True)
    elegidos_t: list[float] = []
    for _val, t_pico in candidatos:
        if all(abs(t_pico - t_prev) >= float(min_sep_s) for t_prev in elegidos_t):
            elegidos_t.append(t_pico)
            if len(elegidos_t) >= max(1, int(max_ventanas)):
                break

    elegidos_t.sort()
    ventanas: list[tuple[float, float]] = []
    for t_pico in elegidos_t:
        ini = max(0.0, t_pico - float(pre_s))
        fin = min(float(duracion_total), t_pico + float(post_s))
        if fin - ini < 4.0:
            continue
        if ventanas and ini < ventanas[-1][1]:
            # Fusionar si las ventanas quedaron ligeramente solapadas
            ventanas[-1] = (ventanas[-1][0], max(ventanas[-1][1], fin))
        else:
            ventanas.append((round(ini, 2), round(fin, 2)))
    return ventanas


def detectar_ventanas_energia_audio(
    video_path: Path | str,
    duracion_total: float,
    *,
    ffmpeg_bin: str | None = None,
    ventana_s: float = 0.5,
    pre_s: float = 20.0,
    post_s: float = 10.0,
    min_sep_s: float = 35.0,
    max_ventanas: int = 24,
    umbral_sigma: float = 1.1,
) -> list[tuple[float, float]]:
    """Escanea en streaming el audio de `video_path` y devuelve ventanas candidatas de acción/emoción."""
    vp = Path(video_path)
    if not vp.is_file() or duracion_total <= 0.0:
        return []

    ff = str(ffmpeg_bin or FFMPEG_PATH or "ffmpeg")
    sr = 8000  # 8 kHz mono sobra para energía/volumen y corre 2x más rápido que 16 kHz
    tam_bloque = max(1, int(round(sr * max(0.1, float(ventana_s)))))
    bytes_bloque = tam_bloque * 2  # int16 mono

    cmd = [
        ff, "-hide_banner", "-loglevel", "error",
        "-i", str(vp),
        "-vn", "-ac", "1", "-ar", str(sr),
        "-f", "s16le", "pipe:1",
    ]
    flags = SUBPROCESS_CREATIONFLAGS if os.name == "nt" else 0
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        creationflags=flags,
    )
    valores_rms: list[float] = []
    try:
        stdout = proc.stdout
        while stdout is not None:
            buf = stdout.read(bytes_bloque * 16)
            if not buf:
                break
            n_full = (len(buf) // bytes_bloque) * bytes_bloque
            if n_full <= 0:
                break
            arr = np.frombuffer(buf[:n_full], dtype=np.int16)
            rms_lote = calcular_energia_rms_ventanas(arr, sr=sr, ventana_s=ventana_s)
            valores_rms.extend(float(x) for x in rms_lote)
    finally:
        try:
            if proc.stdout is not None:
                proc.stdout.close()
        except Exception:
            pass
        if proc.poll() is None:
            try:
                proc.kill()
            except Exception:
                pass
        try:
            proc.wait(timeout=5)
        except Exception:
            pass

    if not valores_rms:
        return []
    rms_arr = np.asarray(valores_rms, dtype=np.float32)
    return seleccionar_ventanas_desde_energia(
        rms_arr,
        duracion_total,
        ventana_s=ventana_s,
        pre_s=pre_s,
        post_s=post_s,
        min_sep_s=min_sep_s,
        max_ventanas=max_ventanas,
        umbral_sigma=umbral_sigma,
    )


__all__ = [
    "calcular_energia_rms_ventanas",
    "detectar_ventanas_energia_audio",
    "seleccionar_ventanas_desde_energia",
]
