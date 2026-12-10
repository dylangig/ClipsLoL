"""
radar_camara.py — Radar de acción y cámara dirigida (fase 1: herramienta de depuración)
========================================================================================

Dado un clip de video original (recorte de juego 1920x1080), analiza cuadro por cuadro:
  - detecta barras de vida (yo / aliado / enemigo) por color en HSV,
  - detecta eventos de daño sobre enemigos y saltos de cámara (barra espaciadora),
  - propone una trayectoria de ventana visible (820 px) sin zoom,
  - genera detecciones.json, camino_camara.json, radar_debug.mp4 y resumen.txt.

Uso:
    python radar_camara.py corte.mp4 --salida radar_out/corte1
    python radar_camara.py corte.mp4 --salida radar_out/corte1 --fps 15 --calibrar
"""

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import cv2
import numpy as np

# --- Reutilizar constantes de config_utils.py (sin ciclo de importación con main.py) ---
try:
    from config_utils import FFMPEG, GAME_CROP, GAME_H, GAME_W, SUBPROCESS_CREATIONFLAGS
except Exception:  # pragma: no cover - fallback para ejecución aislada
    FFMPEG = os.environ.get("FFMPEG_BIN") or "ffmpeg"
    GAME_W, GAME_H = 1728, 972
    GAME_X = (1920 - GAME_W) // 2
    GAME_Y = 50
    GAME_CROP = f"{GAME_W}:{GAME_H}:{GAME_X}:{GAME_Y}"
    SUBPROCESS_CREATIONFLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if os.name == "nt" else 0

# ------------------------------------------------------------------ Constantes (calibrables)
# Escala de análisis: el cuadro original se reduce a la mitad para ir rápido.
ESCALA_ANALISIS = 0.5
ANCHO_ANALISIS = int(GAME_W * ESCALA_ANALISIS)   # 864
ALTO_ANALISIS = int(GAME_H * ESCALA_ANALISIS)    # 486

FPS_ANALISIS_DEF = 15

# Ventana visible del clip final (píxeles del recorte original).
ANCHO_VENTANA = 820
MAX_IZQUIERDA = 760                              # borde derecho evita widget de overlay
X_REPOSO = 454                                   # ancla fija de reposo (centro del rango)

# Umbrales HSV (OpenCV: H 0-179). A calibrar con --calibrar.
# Enemigo (rojo)
H_ENEMIGO_1 = 10
H_ENEMIGO_2 = 168
S_ENEMIGO_MIN = 110
V_ENEMIGO_MIN = 100
# Aliado (azul/cian)
H_ALIADO_MIN = 85
H_ALIADO_MAX = 105
S_ALIADO_MIN = 120
V_ALIADO_MIN = 120
# Yo (amarillo)
H_YO_MIN = 18
H_YO_MAX = 32
S_YO_MIN = 140
V_YO_MIN = 150

# Filtros de tamaño de barra (a escala de análisis).
ANCHO_BAR_MIN = 30
ANCHO_BAR_MAX = 90
ALTO_BAR_MIN = 3
ALTO_BAR_MAX = 10
ASPECTO_MIN = 4.0
AREA_MIN = 60
# Ancho mínimo por tipo (escala de análisis). Enemigo más permisivo por partículas.
ANCHO_BAR_MIN_POR_TIPO = {"yo": 30, "aliado": 30, "enemigo": 18}
# Cierre morfológico horizontal por tipo (px a escala de análisis).
KERNEL_CIERRE_POR_TIPO = {"yo": 5, "aliado": 5, "enemigo": 11}
# Descartar barras en el HUD inferior (fracción de alto del cuadro).
HUD_FRACCION_INFERIOR = 0.85

# Seguimiento / daño.
UMBRAL_DANO = 0.03          # caída sostenida del ancho coloreado
SMOOTHING_ALFA = 0.4        # EMA para suavizar salud
DIST_ASOC_PX = 55           # distancia máxima para asociar barras (px originales)
SALTOS_UMBRAL_PX = 180      # desplazamiento global que marca un salto (px originales)

# Cámara dirigida.
ANTICIPACION_S = 0.75
DURACION_MOVIMIENTO_S = 0.35
MANTENER_S = 2.5
DURACION_VUELTA_S = 0.8
UMBRAL_TRANSICION_S = 0.45                       # duración mínima de una transición
UMBRAL_MICRO_PX = 60                             # descartar micro-ajustes menores a este
MARGEN_FUERA_VENTANA = 40   # px originales
UMBRAL_FUSION_S = 1.5       # eventos separados por menos que esto se fusionan

# Banda muerta en REPOSO: si yo se mueve menos de esto, la cámara no se mueve.
BANDA_MUERTA_YO_PX = 120

# Daño real (sostenido): evita falsos disparos al caminar.
DANO_REAL_MIN_CUADROS = 2     # cuadros consecutivos con baja de vida
DANO_REAL_CAIDA_MIN = 0.06    # caída acumulada mínima (fracción)
DANO_REAL_CAIDA_FRAME_MIN = 0.01  # caída mínima por cuadro para contar

# Ventanas de prioridad por momento (kill/jugada) en segundos relativos.
# Casteo: [m - CASTEO_INICIO_S, m - CASTEO_FIN_S] → ventana centrada en yo
# Movimiento a destino: arranca en m - CASTEO_FIN_S, dura DURACION_MOVIMIENTO_S
# → llega al destino en m - CASTEO_FIN_S + DURACION_MOVIMIENTO_S ≈ m - 0.3s
CASTEO_INICIO_S = 1.3   # m - 1.3  (inicio de ventana de casteo)
CASTEO_FIN_S = 0.65     # m - 0.65 (fin de casteo / inicio de smoothstep a destino)
IMPACTO_FIN_S = 1.5     # m + 1.5  (fin de impacto)

TIPOS = ("yo", "aliado", "enemigo")

# --- Zonas de interfaz fija dentro de GAME_CROP (px originales) a enmascarar ---
ZONA_SUPERIOR_Y = int(90 * ESCALA_ANALISIS)
ZONA_INFERIOR_Y = int(822 * ESCALA_ANALISIS)
ZONA_II_X = int(520 * ESCALA_ANALISIS)
ZONA_II_Y = int(720 * ESCALA_ANALISIS)
ZONA_ID_X = int(1350 * ESCALA_ANALISIS)
ZONA_ID_Y = int(680 * ESCALA_ANALISIS)


def _mascara_regiones_validas(shape):
    """Máscara bool (True = zona válida) sobre el cuadro a escala de análisis."""
    alto, ancho = shape[:2]
    m = np.ones((alto, ancho), dtype=bool)
    m[:ZONA_SUPERIOR_Y, :] = False
    m[ZONA_INFERIOR_Y:, :] = False
    m[ZONA_II_Y:, :ZONA_II_X] = False
    m[ZONA_ID_Y:, ZONA_ID_X:] = False
    return m


def es_scoreboard(frame_rgb):
    """Detecta el scoreboard (Tab): gran bloque oscuro centrado."""
    hsv = cv2.cvtColor(frame_rgb, cv2.COLOR_RGB2HSV)
    v = hsv[:, :, 2]
    alto, ancho = frame_rgb.shape[:2]
    x0, x1 = ancho // 4, 3 * ancho // 4
    y0, y1 = alto // 4, 3 * alto // 4
    region = v[y0:y1, x0:x1]
    if region.size == 0:
        return False
    oscuros = int((region < 50).sum())
    return (oscuros / float(region.size)) > 0.5


# ------------------------------------------------------------------ Lectura de frames vía ffmpeg
def duracion_video(video_path: Path) -> float:
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", str(video_path)],
            capture_output=True, text=True, check=True,
            creationflags=SUBPROCESS_CREATIONFLAGS,
        )
        return float(r.stdout.strip())
    except (subprocess.SubprocessError, ValueError):
        return 0.0


def leer_frames(video_path: Path, fps: int):
    """Genera (t, frame_rgb) a escala de análisis, recortados con GAME_CROP, a `fps` fps."""
    cmd = [
        FFMPEG, "-hide_banner", "-loglevel", "error",
        "-i", str(video_path),
        "-vf", f"crop={GAME_CROP},scale={ANCHO_ANALISIS}:{ALTO_ANALISIS},fps={fps}",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1",
    ]
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        creationflags=SUBPROCESS_CREATIONFLAGS,
    )
    frame_bytes = ANCHO_ANALISIS * ALTO_ANALISIS * 3
    idx = 0
    while True:
        data = proc.stdout.read(frame_bytes)
        if len(data) < frame_bytes:
            break
        arr = np.frombuffer(data, dtype=np.uint8).reshape(ALTO_ANALISIS, ANCHO_ANALISIS, 3)
        t = idx / float(fps)
        yield t, arr.copy()
        idx += 1
    proc.wait()


# ------------------------------------------------------------------ Detección de barras
def _mascaras_color(hsv, region_mask=None):
    h = hsv[:, :, 0]
    s = hsv[:, :, 1]
    v = hsv[:, :, 2]
    if region_mask is None:
        region_mask = np.ones(h.shape, dtype=bool)
    return {
        "enemigo": (((h <= H_ENEMIGO_1) | (h >= H_ENEMIGO_2)) & (s > S_ENEMIGO_MIN) & (v > V_ENEMIGO_MIN)) & region_mask,
        "aliado": ((h >= H_ALIADO_MIN) & (h <= H_ALIADO_MAX) & (s > S_ALIADO_MIN) & (v > V_ALIADO_MIN)) & region_mask,
        "yo": ((h >= H_YO_MIN) & (h <= H_YO_MAX) & (s > S_YO_MIN) & (v > V_YO_MIN)) & region_mask,
    }


def detectar_barras(frame_rgb):
    """Devuelve lista de barras detectadas en el cuadro (coords a escala del cuadro)."""
    if es_scoreboard(frame_rgb):
        return []
    hsv = cv2.cvtColor(frame_rgb, cv2.COLOR_RGB2HSV)
    region_mask = _mascara_regiones_validas(frame_rgb.shape)
    mascaras = _mascaras_color(hsv, region_mask)
    alto, ancho = frame_rgb.shape[:2]
    resultado = []
    for tipo, mask in mascaras.items():
        mask_u8 = (mask.astype(np.uint8)) * 255
        kw = KERNEL_CIERRE_POR_TIPO.get(tipo, 5)
        kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (kw, 1))
        closed = cv2.morphologyEx(mask_u8, cv2.MORPH_CLOSE, kernel, iterations=1)
        num, _labels, stats, _cent = cv2.connectedComponentsWithStats(closed, connectivity=8)
        ancho_min = ANCHO_BAR_MIN_POR_TIPO.get(tipo, ANCHO_BAR_MIN)
        for i in range(1, num):
            x, y, w, h, area = stats[i]
            if w < ancho_min or w > ANCHO_BAR_MAX:
                continue
            if h < ALTO_BAR_MIN or h > ALTO_BAR_MAX:
                continue
            if (w / max(1, h)) < ASPECTO_MIN:
                continue
            if area < AREA_MIN:
                continue
            if y + h > alto * HUD_FRACCION_INFERIOR:
                continue
            roi = mask[y:y + h, x:x + w]
            col_counts = roi.sum(axis=0)
            colored_cols = col_counts > 0
            if not colored_cols.any():
                continue
            left = int(np.argmax(colored_cols))
            right = int(len(colored_cols) - 1 - np.argmax(colored_cols[::-1]))
            colored_w = right - left + 1
            # Ancho total de la barra (incluye marco oscuro): expandir sobre pixeles
            # que difieren del fondo.
            def _es_barra(px):
                return (abs(int(px[0]) - 30) + abs(int(px[1]) - 30) + abs(int(px[2]) - 50)) > 40
            row = min(alto - 1, y + h // 2)
            li = x
            while li > 0 and _es_barra(frame_rgb[row, li - 1]):
                li -= 1
            ri = x + w
            while ri < ancho - 1 and _es_barra(frame_rgb[row, ri + 1]):
                ri += 1
            total_w = max(colored_w, ri - li + 1)
            salud = colored_w / float(total_w) if total_w > 0 else 0.0
            salud = min(1.0, max(0.0, salud))
            resultado.append({
                "tipo": tipo,
                "x": int(x + w // 2),
                "y": int(y + h // 2),
                "w": int(w),
                "h": int(h),
                "salud": float(salud),
                "colored_w": int(colored_w),
                "bbox": (int(x), int(y), int(w), int(h)),
            })
    # Deduplicar solapamientos muy cercanos del mismo tipo (quedarse con el mayor).
    filtradas = []
    for b in sorted(resultado, key=lambda r: r["w"], reverse=True):
        solapa = False
        for f in filtradas:
            if f["tipo"] == b["tipo"] and abs(f["x"] - b["x"]) < 8 and abs(f["y"] - b["y"]) < 8:
                solapa = True
                break
        if not solapa:
            filtradas.append(b)
    return filtradas


# ------------------------------------------------------------------ Calibración
def calibrar(video_path: Path, fps: int, salida: Path):
    salida.mkdir(parents=True, exist_ok=True)
    hist_h = np.zeros(180, dtype=np.int64)
    hist_s = np.zeros(256, dtype=np.int64)
    n_frames = 0
    for t, frame in leer_frames(video_path, fps):
        if n_frames >= 30:
            break
        hsv = cv2.cvtColor(frame, cv2.COLOR_RGB2HSV)
        h = hsv[:, :, 0]
        s = hsv[:, :, 1]
        # Píxeles que caen en alguna de las máscaras de color de barra.
        mascaras = _mascaras_color(hsv, _mascara_regiones_validas(frame.shape))
        mask = mascaras["enemigo"] | mascaras["aliado"] | mascaras["yo"]
        hist_h += np.bincount(h[mask].ravel(), minlength=180)[:180]
        hist_s += np.bincount(s[mask].ravel(), minlength=256)[:256]
        n_frames += 1
    datos = {
        "frames_analizados": n_frames,
        "histograma_H": [int(x) for x in hist_h],
        "histograma_S": [int(x) for x in hist_s],
    }
    (salida / "calibracion.json").write_text(json.dumps(datos, indent=1), encoding="utf-8")
    # Resumen textual.
    top_h = sorted(range(180), key=lambda i: hist_h[i], reverse=True)[:10]
    top_s = sorted(range(256), key=lambda i: hist_s[i], reverse=True)[:10]
    print(f"Calibración sobre {n_frames} cuadros.")
    print("Top H:", [(int(i), int(hist_h[i])) for i in top_h])
    print("Top S:", [(int(i), int(hist_s[i])) for i in top_s])
    print(f"Guardado en {salida / 'calibracion.json'}")


# ------------------------------------------------------------------ Seguimiento y daño
def a_escala_original(v):
    return int(round(v / ESCALA_ANALISIS))


def analizar(video_path: Path, salida: Path, fps: int, momentos_rel=None):
    salida.mkdir(parents=True, exist_ok=True)
    dur = duracion_video(video_path)
    t0 = time.time()

    # Estado de seguimiento.
    tracked = {}          # id -> dict con tipo, x, y, salud_suave, colored_w, ultimo_t, perdido
    siguiente_id = 0
    historial_barras = [] # por cuadro: lista de barras (coords originales) + meta
    dano_eventos = []     # lista de dict {t, x, y, barra_id}
    saltos = []           # tiempos
    posiciones_yo = []    # por cuadro: x original o None
    my_smoothed = None    # x original suavizado (para ancla)

    frames_info = []      # lista de dict por cuadro analizado
    idx_frame = 0
    prev_global = None    # (dx_med, dy_med) del cuadro anterior

    for t, frame in leer_frames(video_path, fps):
        barras = detectar_barras(frame)
        # Convertir coords a escala original.
        for b in barras:
            b["x"] = a_escala_original(b["x"])
            b["y"] = a_escala_original(b["y"])
            b["w"] = a_escala_original(b["w"])
            b["h"] = a_escala_original(b["h"])
            b["colored_w"] = a_escala_original(b["colored_w"])
            bx, by, bw, bh = b["bbox"]
            b["bbox"] = (a_escala_original(bx), a_escala_original(by),
                         a_escala_original(bw), a_escala_original(bh))

        # Posición de "yo" en este cuadro.
        mis_barras = [b for b in barras if b["tipo"] == "yo"]
        if mis_barras:
            yo_x = mis_barras[0]["x"]
        else:
            yo_x = None
        posiciones_yo.append(yo_x)

        if not barras:
            # Mantener estado anterior; no saltar.
            frames_info.append({"t": t, "barras": [], "dano": [], "salto": False, "yo_x": yo_x})
            historial_barras.append([])
            idx_frame += 1
            prev_global = None
            continue

        # --- Paso A: detección de salto (sin límite de 40 px) ---
        dano_cuadro = []
        salto = False
        # Posición de yo previo.
        yo_prev = None
        for tid, tb in tracked.items():
            if tb["tipo"] == "yo":
                yo_prev = tb
                break
        yo_actual = mis_barras[0] if mis_barras else None
        desp_salto = None
        # Prioridad: barra "yo" presente en ambos cuadros consecutivos.
        if yo_prev is not None and yo_prev.get("perdido", 0) == 0 and yo_actual is not None:
            desp_salto = ((yo_actual["x"] - yo_prev["x"]) ** 2 +
                          (yo_actual["y"] - yo_prev["y"]) ** 2) ** 0.5
        elif (tracked and barras and len(tracked) >= 3 and len(barras) >= 3
              and abs(len(tracked) - len(barras)) <= 1):
            cx_act = float(np.mean([b["x"] for b in barras]))
            cy_act = float(np.mean([b["y"] for b in barras]))
            cx_prev = float(np.mean([tb["x"] for tb in tracked.values()]))
            cy_prev = float(np.mean([tb["y"] for tb in tracked.values()]))
            desp_salto = ((cx_act - cx_prev) ** 2 + (cy_act - cy_prev) ** 2) ** 0.5
        if desp_salto is not None and desp_salto > SALTOS_UMBRAL_PX:
            salto = True

        if salto:
            saltos.append(t)
            tracked.clear()
            siguiente_id = 0
            prev_global = None
            # saltar al siguiente cuadro sin evaluar daño
            frames_info.append({"t": round(t, 4), "barras": barras_out if False else [],
                              "dano": [], "salto": True, "yo_x": yo_x})
            # barras_out se construye más abajo; reconstruir aquí mínimo
            # Guardar barras con coords originales para detecciones.
            barras_out_salto = []
            for b in barras:
                barras_out_salto.append({
                    "tipo": b["tipo"],
                    "x": b["x"], "y": b["y"], "w": b["w"], "h": b["h"],
                    "salud": round(b["salud"], 3),
                })
            # sobrescribir último frames_info
            frames_info[-1] = {"t": round(t, 4), "barras": barras_out_salto,
                               "dano": [], "salto": True, "yo_x": yo_x}
            historial_barras.append(barras_out_salto)
            idx_frame += 1
            prev_global = None
            continue

        # --- Paso B: seguimiento normal (asociación con DIST_ASOC_PX) ---
        ids_prev = list(tracked.keys())
        candidatos_desp = []
        if ids_prev:
            for b in barras:
                mejor = None
                mejor_d = 1e9
                for tid, tb in tracked.items():
                    d = (b["x"] - tb["x"]) ** 2 + (b["y"] - tb["y"]) ** 2
                    if d < mejor_d:
                        mejor_d = d
                        mejor = tb
                if mejor is not None and mejor_d ** 0.5 < DIST_ASOC_PX * 3:
                    candidatos_desp.append((b["x"] - mejor["x"], b["y"] - mejor["y"]))
        if candidatos_desp:
            dxs = sorted(d[0] for d in candidatos_desp)
            dys = sorted(d[1] for d in candidatos_desp)
            med_dx = dxs[len(dxs) // 2]
            med_dy = dys[len(dys) // 2]
        else:
            med_dx, med_dy = 0, 0

        # asociar
        asignaciones = {}
        usados = set()
        pares = []
        for bi, b in enumerate(barras):
            for tid, tb in tracked.items():
                d = ((b["x"] - (tb["x"] + med_dx)) ** 2 +
                     (b["y"] - (tb["y"] + med_dy)) ** 2) ** 0.5
                pares.append((d, bi, tid))
        pares.sort()
        for d, bi, tid in pares:
            if bi in asignaciones or tid in usados:
                continue
            if d > DIST_ASOC_PX:
                continue
            asignaciones[bi] = tid
            usados.add(tid)

        nuevos_tracked = {}
        for bi, b in enumerate(barras):
            if bi in asignaciones:
                tid = asignaciones[bi]
                tb = tracked[tid]
                tb["x"] = b["x"]
                tb["y"] = b["y"]
                tb["w"] = b["w"]
                tb["h"] = b["h"]
                tb["colored_w"] = b["colored_w"]
                tb["ultimo_t"] = t
                tb["perdido"] = 0
                tb.setdefault("racha_dano", 0)
                tb.setdefault("caida_acum", 0.0)
                prev_s = tb.get("salud_suave", b["salud"])
                if b["salud"] >= prev_s:
                    tb["salud_suave"] = b["salud"]
                    # Sin baja: reiniciar racha de daño.
                    tb["racha_dano"] = 0
                    tb["caida_acum"] = 0.0
                else:
                    nuevo_s = SMOOTHING_ALFA * b["salud"] + (1 - SMOOTHING_ALFA) * prev_s
                    caida = prev_s - nuevo_s
                    if caida > DANO_REAL_CAIDA_FRAME_MIN and prev_s > 0:
                        tb["racha_dano"] = tb.get("racha_dano", 0) + 1
                        tb["caida_acum"] = tb.get("caida_acum", 0.0) + float(caida)
                    else:
                        tb["racha_dano"] = 0
                        tb["caida_acum"] = 0.0
                    # Daño real y sostenido: >=2 cuadros consecutivos y caída acum >= 0.06
                    if (tb["tipo"] == "enemigo" and prev_s > 0 and
                            tb.get("racha_dano", 0) >= DANO_REAL_MIN_CUADROS and
                            tb.get("caida_acum", 0.0) >= DANO_REAL_CAIDA_MIN):
                        dano_eventos.append({"t": t, "x": b["x"], "y": b["y"], "barra_id": tid,
                                           "magnitud": float(tb.get("caida_acum", caida))})
                        dano_cuadro.append({"x": b["x"], "y": b["y"]})
                        # Reiniciar racha para no duplicar el mismo episodio.
                        tb["racha_dano"] = 0
                        tb["caida_acum"] = 0.0
                    tb["salud_suave"] = nuevo_s
                tb["salud"] = b["salud"]
                nuevos_tracked[tid] = tb
            else:
                tb = {
                    "id": siguiente_id,
                    "tipo": b["tipo"],
                    "x": b["x"],
                    "y": b["y"],
                    "w": b["w"],
                    "h": b["h"],
                    "colored_w": b["colored_w"],
                    "salud": b["salud"],
                    "salud_suave": b["salud"],
                    "ultimo_t": t,
                    "perdido": 0,
                    "racha_dano": 0,
                    "caida_acum": 0.0,
                }
                siguiente_id += 1
                nuevos_tracked[tb["id"]] = tb
        for tid, tb in tracked.items():
            if tid not in nuevos_tracked:
                tb["perdido"] = tb.get("perdido", 0) + 1
                if tb["perdido"] <= 3:
                    nuevos_tracked[tid] = tb
        tracked = nuevos_tracked

        # Guardar barras con coords originales para detecciones.
        barras_out = []
        for b in barras:
            barras_out.append({
                "tipo": b["tipo"],
                "x": b["x"], "y": b["y"], "w": b["w"], "h": b["h"],
                "salud": round(b["salud"], 3),
            })
        frames_info.append({
            "t": round(t, 4),
            "barras": barras_out,
            "dano": dano_cuadro,
            "salto": bool(salto),
            "yo_x": yo_x,
        })
        historial_barras.append(barras_out)
        idx_frame += 1
        prev_global = (med_dx, med_dy) if not salto else None

    # Ancla suavizada de "yo" por cuadro (para trayectoria).
    # Construir serie de x de yo (interpolando huecos con último valor).
    yo_series = []
    ultimo_yo = None
    for fi in frames_info:
        if fi["yo_x"] is not None:
            ultimo_yo = fi["yo_x"]
        yo_series.append(ultimo_yo)
    # Si nunca se detectó, usar centro.
    if all(v is None for v in yo_series):
        yo_series = [GAME_W // 2] * len(frames_info)

    # ------------------------------------------------------------------ Trayectoria
    trayectoria = calcular_trayectoria(frames_info, yo_series, dano_eventos, saltos, fps, momentos_rel)

    # ------------------------------------------------------------------ Guardar detecciones.json
    detecciones = {
        "video": str(video_path),
        "fps_analisis": fps,
        "duracion_s": round(dur, 3),
        "n_cuadros": len(frames_info),
        "frames": frames_info,
    }
    (salida / "detecciones.json").write_text(
        json.dumps(detecciones, ensure_ascii=False, indent=1), encoding="utf-8")

    # camino_camara.json
    camino = {
        "fps_analisis": fps,
        "ancho_ventana": ANCHO_VENTANA,
        "max_izquierda": MAX_IZQUIERDA,
        "trayectoria": [{"t": round(frames_info[i]["t"], 4), "x": int(trayectoria[i])}
                        for i in range(len(frames_info))],
        "eventos_dano": dano_eventos,
        "saltos": [round(s, 4) for s in saltos],
    }
    (salida / "camino_camara.json").write_text(
        json.dumps(camino, ensure_ascii=False, indent=1), encoding="utf-8")

    # ------------------------------------------------------------------ Video de depuración
    generar_debug_video(video_path, salida, frames_info, trayectoria, fps, dur)

    # ------------------------------------------------------------------ Resumen
    n_barras_tipo = {"yo": 0, "aliado": 0, "enemigo": 0}
    for fi in frames_info:
        for b in fi["barras"]:
            n_barras_tipo[b["tipo"]] = n_barras_tipo.get(b["tipo"], 0) + 1
    # Porcentaje del tiempo con acción fuera de la ventana visible.
    tiempo_fuera = 0
    for i, fi in enumerate(frames_info):
        for d in fi["dano"]:
            # si el daño cae fuera de la ventana propuesta en ese cuadro
            xw = trayectoria[i]
            if d["x"] < xw + MARGEN_FUERA_VENTANA or d["x"] > xw + ANCHO_VENTANA - MARGEN_FUERA_VENTANA:
                tiempo_fuera += 1
                break
    pct_fuera = (tiempo_fuera / max(1, len(frames_info))) * 100.0
    resumen = []
    resumen.append("=== Radar de cámara — resumen ===")
    resumen.append(f"Video: {video_path}")
    resumen.append(f"Duración: {dur:.2f} s")
    resumen.append(f"FPS análisis: {fps}")
    resumen.append(f"Cuadros analizados: {len(frames_info)}")
    resumen.append(f"Barras detectadas (acumulado por cuadro): yo={n_barras_tipo['yo']}, "
                  f"aliado={n_barras_tipo['aliado']}, enemigo={n_barras_tipo['enemigo']}")
    resumen.append(f"Eventos de daño: {len(dano_eventos)}")
    resumen.append(f"Saltos de cámara: {len(saltos)}")
    resumen.append(f"Cuadros con acción fuera de ventana visible: {tiempo_fuera} "
                  f"({pct_fuera:.1f}%)")
    resumen.append(f"Tiempo de análisis: {time.time() - t0:.2f} s")
    resumen.append("")
    resumen.append("Parámetros usados:")
    for k in ("ESCALA_ANALISIS", "ANCHO_VENTANA", "UMBRAL_DANO", "SALTOS_UMBRAL_PX",
              "ANTICIPACION_S", "DURACION_MOVIMIENTO_S", "MANTENER_S", "DURACION_VUELTA_S"):
        resumen.append(f"  {k} = {globals()[k]}")
    (salida / "resumen.txt").write_text("\n".join(resumen), encoding="utf-8")
    print("\n".join(resumen))


# ------------------------------------------------------------------ Trayectoria
def calcular_trayectoria(frames_info, yo_series, dano_eventos, saltos, fps, momentos_rel=None):
    """Devuelve lista x[i] (posición izquierda de la ventana) por cuadro analizado.

    Máquina de 3 estados: REPOSO → ACCION → RETORNO → REPOSO
    ─────────────────────────────────────────────────────────
    REPOSO:   sigue suavemente a yo con banda muerta BANDA_MUERTA_YO_PX.
              La ventana solo se mueve si yo sale de la banda; en ese caso
              hace EMA muy lenta para absorber caminar sin oscilar.
    ACCION:   un único destino estable calculado al inicio del episodio.
              • Punto medio si yo y enemigo caben juntos en la ventana (con margen).
              • Destino en el enemigo (clamped a [0, MAX_IZQUIERDA]) si no caben.
              Llega al destino con smoothstep; se mantiene quieto hasta t_fin.
    RETORNO:  smoothstep de vuelta a yo_left_actual (no X_REPOSO fijo) en
              DURACION_VUELTA_S para evitar salto si yo caminó durante la pelea.

    Reglas adicionales
    ──────────────────
    • momentos_rel dispara primero ACCION-casteo (yo encuadrado) luego ACCION-impacto.
    • Los saltos de cámara del juego congelan la máquina 2 frames y no disparan retorno.
    • Sin VELOCIDAD_MAX_PX_S: las únicas transiciones son los smoothstep definidos.
    • yo_x siempre en coords de GAME_W (1728 px); dest acotado a [0, MAX_IZQUIERDA=760].
    """
    n = len(frames_info)
    if n == 0:
        return []

    tiempos = [fi["t"] for fi in frames_info]
    saltos_set = set(round(s, 4) for s in (saltos or []))

    def clamp(v, lo=0.0, hi=float(MAX_IZQUIERDA)):
        return max(lo, min(hi, v))

    def smoothstep(s):
        s = min(1.0, max(0.0, s))
        return s * s * (3.0 - 2.0 * s)

    def idx_de_tiempo(t):
        for i in range(n):
            if tiempos[i] >= t - 1e-9:
                return i
        return n - 1

    # ── Serie yo_left: centrar yo en la ventana, siempre en coords originales ──
    if yo_series is None or len(yo_series) != n:
        yo_series = [None] * n
    yo_left = []
    ultimo_yo_x = None
    for i in range(n):
        # yo_series ya viene en coords originales (GAME_W=1728) desde analizar()
        raw = yo_series[i]
        if raw is None:
            raw = frames_info[i].get("yo_x")
        if raw is not None:
            # Asegurar que esté en rango válido del juego
            raw = max(0.0, min(float(GAME_W), float(raw)))
            ultimo_yo_x = raw
        if ultimo_yo_x is None:
            ultimo_yo_x = float(GAME_W) / 2.0
        yo_left.append(clamp(ultimo_yo_x - ANCHO_VENTANA / 2.0))

    # Ancla inicial: primer yo_left válido del clip (no X_REPOSO fijo si hay yo)
    ancla_inicial = yo_left[0] if yo_left else float(X_REPOSO)

    # ── Daño enemigo ponderado por magnitud ──
    def centroide_eventos(evs):
        if not evs:
            return None
        xs = [float(e["x"]) for e in evs]
        mags = [float(e.get("magnitud", 1.0)) for e in evs]
        s = sum(mags)
        return sum(xv * m for xv, m in zip(xs, mags)) / s if s > 0 else float(np.mean(xs))

    # ── Destino estable para un episodio o momento ──
    def calcular_destino(target_x, yo_x_actual):
        """Punto medio si caben juntos con margen; si no, foco en enemigo."""
        MARGEN_CABEN = 80  # px de margen en cada lado
        if yo_x_actual is not None:
            span = abs(target_x - yo_x_actual)
            if span <= ANCHO_VENTANA - 2 * MARGEN_CABEN:
                mid = (target_x + yo_x_actual) / 2.0
                return int(round(clamp(mid - ANCHO_VENTANA / 2.0)))
        return int(round(clamp(target_x - ANCHO_VENTANA / 2.0)))

    # ── Fusionar eventos de daño en episodios (sin cruzar saltos de cámara) ──
    eventos_ord = sorted(dano_eventos or [], key=lambda e: e["t"])
    episodios = []
    for ev in eventos_ord:
        fusionar = False
        if episodios:
            gap_ok = ev["t"] - episodios[-1]["ultimo_t"] <= UMBRAL_FUSION_S
            hubo_salto = any(
                episodios[-1]["ultimo_t"] < s <= ev["t"]
                for s in (saltos or [])
            )
            fusionar = gap_ok and not hubo_salto
        if fusionar:
            episodios[-1]["eventos"].append(ev)
            episodios[-1]["ultimo_t"] = ev["t"]
            episodios[-1]["t_fin"] = ev["t"]
        else:
            episodios.append({"eventos": [ev], "t_ini": ev["t"], "t_fin": ev["t"],
                              "ultimo_t": ev["t"]})

    # ── Construir segmentos de trayectoria (lista de tramos con tipo y parámetros) ──
    # Cada tramo: {"t_ini", "t_fin", "tipo": "casteo"|"accion"|"retorno",
    #              "origen", "dest", "yo_x_en_disparo"}
    # Se procesan en orden; los momentos tienen prioridad sobre episodios.

    tramos = []  # lista de (t_ini, t_fin, fn_valor) donde fn_valor(t) → float

    def _agregar_tramo_completo(t_move_start, origen_x, dest_x, t_mantener_fin,
                                t_return_fin, yo_left_retorno):
        """Añade tramos de movimiento, mantenimiento y retorno."""
        t_arrive = t_move_start + DURACION_MOVIMIENTO_S

        def fn_mover(t):
            dur = max(1e-9, t_arrive - t_move_start)
            return origen_x + (dest_x - origen_x) * smoothstep((t - t_move_start) / dur)

        def fn_mantener(_t):
            return float(dest_x)

        def fn_retornar(t):
            dur = max(1e-9, t_return_fin - t_mantener_fin)
            return dest_x + (yo_left_retorno - dest_x) * smoothstep((t - t_mantener_fin) / dur)

        tramos.append((t_move_start, t_arrive, fn_mover))
        tramos.append((t_arrive, t_mantener_fin, fn_mantener))
        tramos.append((t_mantener_fin, t_return_fin, fn_retornar))

    # 1. Momentos (prioridad máxima)
    momentos_intervals = []  # lista de (t_ini, t_fin) cubiertos por momentos
    for m_raw in (momentos_rel or []):
        try:
            m = float(m_raw)
        except (TypeError, ValueError):
            continue
        t_cast_start = m - CASTEO_INICIO_S
        t_cast_end = m - CASTEO_FIN_S       # inicio del smoothstep a destino
        t_imp_end = m + IMPACTO_FIN_S
        t_return_end = t_imp_end + DURACION_VUELTA_S

        momentos_intervals.append((t_cast_start, t_return_end))

        # Centroide del daño en ventana de impacto
        evs_imp = [e for e in (dano_eventos or [])
                   if (t_cast_end - 0.5) <= float(e.get("t", 0)) <= (t_imp_end + 0.5)]
        centroid = centroide_eventos(evs_imp)

        # yo en el momento del casteo
        i_cast = max(0, min(n - 1, idx_de_tiempo(t_cast_start)))
        yo_x_cast = ultimo_yo_x  # fallback
        for ii in range(i_cast, min(i_cast + 5, n)):
            if yo_series[ii] is not None:
                yo_x_cast = float(yo_series[ii])
                break
        yo_left_cast = clamp(yo_x_cast - ANCHO_VENTANA / 2.0)

        # Fase casteo: ventana fija en yo (smoothstep suave desde posición actual)
        # Se inserta como tramo de "mantenimiento en yo_left_cast"
        def _make_fn_casteo(ylc):
            def fn(_t):
                return float(ylc)
            return fn
        tramos.append((t_cast_start, t_cast_end, _make_fn_casteo(yo_left_cast)))

        # Fase impacto
        if centroid is not None:
            yo_x_en_impacto = yo_x_cast  # simplificación: usar yo del casteo
            dest = calcular_destino(centroid, yo_x_en_impacto)
            # yo_left al final del retorno: usar yo_left del frame de retorno
            i_ret = max(0, min(n - 1, idx_de_tiempo(t_imp_end)))
            yo_left_ret = yo_left[i_ret]
            # origen = yo_left_cast (posición al terminar casteo)
            _agregar_tramo_completo(t_cast_end, yo_left_cast, dest,
                                    t_imp_end, t_return_end, yo_left_ret)
        else:
            # Sin daño detectado: mantener yo encuadrado durante todo el momento
            def _fn_yo_momento(t):
                ii = idx_de_tiempo(t)
                return float(yo_left[ii])
            tramos.append((t_cast_end, t_return_end, _fn_yo_momento))

    def _cubierto_por_momento(t):
        for a, b in momentos_intervals:
            if a <= t <= b:
                return True
        return False

    # 2. Episodios de daño (solo si no cubiertos por momento)
    ultimo_t_ret_ep = -1e9
    for ep in episodios:
        t0 = ep["t_ini"]
        t_ult = ep["t_fin"]
        if _cubierto_por_momento(t0) or _cubierto_por_momento(t_ult):
            continue
        target_x = centroide_eventos(ep["eventos"])
        if target_x is None:
            continue

        # yo en el frame del primer evento
        i0 = max(0, min(n - 1, idx_de_tiempo(t0)))
        yo_x_ep = None
        for ii in range(i0, min(i0 + 5, n)):
            if yo_series[ii] is not None:
                yo_x_ep = float(yo_series[ii])
                break
        if yo_x_ep is None:
            yo_x_ep = float(GAME_W) / 2.0

        dest = calcular_destino(target_x, yo_x_ep)

        # Si el destino es igual a donde ya está yo (misma ventana), ignorar
        yo_left_ep = clamp(yo_x_ep - ANCHO_VENTANA / 2.0)
        if abs(dest - yo_left_ep) < 40:
            continue

        t_move_start = max(t0 - ANTICIPACION_S, ultimo_t_ret_ep)
        t_mantener_fin = t_ult + MANTENER_S
        t_return_fin = t_mantener_fin + DURACION_VUELTA_S
        ultimo_t_ret_ep = t_return_fin

        # yo_left al final del retorno
        i_ret = max(0, min(n - 1, idx_de_tiempo(t_mantener_fin)))
        yo_left_ret = yo_left[i_ret]

        # origen: posición en t_move_start
        i_orig = max(0, min(n - 1, idx_de_tiempo(t_move_start)))
        # El origen se resolverá evaluando los tramos previos en ese tiempo;
        # para simplificar, usamos yo_left_ep como punto de partida en REPOSO
        _agregar_tramo_completo(t_move_start, yo_left_ep, dest,
                                t_mantener_fin, t_return_fin, yo_left_ret)

    # ── Evaluar tramos sobre el array de frames ──
    # Prioridad: el último tramo agregado que cubre un frame gana (momentos van
    # antes en la lista que episodios, pero los episodios se agregan después →
    # para respetar prioridad de momentos, los ordenamos: momentos al final
    # (mayor prioridad al sobrescribir).
    # En realidad los momentos se agregan PRIMERO en tramos[]; queremos que
    # momentos ganen → los evaluamos después (sobreescriben episodios).
    # Reordenar: episodios primero, momentos después.
    # Como los momentos se añadieron antes de los episodios en tramos[],
    # simplemente evaluamos TODO en orden y el último valor gana:
    # → invertimos: evaluar episodios, luego sobreescribir con momentos.
    # La lista actual tiene [momentos_tramos..., episodios_tramos...].
    # Para que momentos ganen, los movemos al final.
    n_tramos_momentos = sum(1 for m_raw in (momentos_rel or [])
                           if _es_momento_valido(m_raw)) * 3  # 3 tramos por momento

    # Separar tramos de momentos y episodios
    # (momentos se añadieron primero, episodios después)
    # Contar tramos de momentos: cada momento válido generó hasta 3 tramos
    n_mom = 0
    for m_raw in (momentos_rel or []):
        try:
            float(m_raw)
            n_mom += 1
        except (TypeError, ValueError):
            pass
    tramos_mom = tramos[:n_mom * 3]   # 3 tramos por momento (casteo + accion + retorno)
    tramos_ep = tramos[n_mom * 3:]    # episodios
    tramos_ordenados = tramos_ep + tramos_mom  # episodios primero, momentos encima

    # ── Inicializar x con reposo suave siguiendo a yo ──
    # En REPOSO: banda muerta real. Partimos del primer yo_left válido.
    x = [0.0] * n
    x_reposo = ancla_inicial
    for i in range(n):
        # Solo actualizar el ancla de reposo si yo salió de la banda
        yl = yo_left[i]
        if abs(yl - x_reposo) > BANDA_MUERTA_YO_PX:
            # EMA muy lenta hacia yo (no instantáneo)
            x_reposo = x_reposo + 0.08 * (yl - x_reposo)
        x[i] = x_reposo

    # ── Aplicar tramos encima del reposo ──
    # Para cada tramo, calcular el valor y sobreescribir x[i] si el frame cae en él.
    # El origen de cada tramo de movimiento (smoothstep) necesita conocer el valor
    # real de x justo antes del tramo; lo calculamos al momento de aplicar.
    tramos_act = []  # (t_ini, t_fin, tipo, params)
    # Reconstruir con origen resuelto
    # Estrategia: re-evaluar tramos en orden temporal, resolviendo origen dinámicamente

    # Aplanar todos los tramos a segmentos con valor fijo o función
    # Evaluar en orden temporal para resolver orígenes encadenados
    tramos_sorted = sorted(tramos_ordenados, key=lambda tr: tr[0])

    for t_ini, t_fin, fn_val in tramos_sorted:
        if t_fin <= t_ini:
            continue
        for i in range(n):
            t = tiempos[i]
            if t < t_ini:
                continue
            if t >= t_fin:
                break
            # Para tramos de movimiento (fn depende de t), fn_val ya es closure correcto
            val = fn_val(t)
            x[i] = clamp(val)

    # ── Suavizar discontinuidades en transiciones entre tramos ──
    # Si entre frame i y i+1 hay un salto brusco que NO es parte de un smoothstep,
    # ignorarlo (los smoothstep ya manejan sus propias rampas).
    # Solo suavizar si el salto es en un frame marcado como salto del juego
    # (en ese caso, congelar 2 frames antes de retomar).
    saltos_frames = set()
    for s in (saltos or []):
        ii = idx_de_tiempo(s)
        for jj in range(max(0, ii - 1), min(n, ii + 3)):
            saltos_frames.add(jj)

    # En frames de salto: interpolar desde el frame anterior para evitar zig-zag
    for i in sorted(saltos_frames):
        if i == 0:
            continue
        if i >= n:
            continue
        # Mantener el valor del frame anterior durante el salto
        x[i] = x[i - 1]
    # Un frame después del salto: EMA hacia el nuevo valor calculado
    for i in sorted(saltos_frames):
        after = i + 1
        if after < n and after not in saltos_frames:
            x[after] = x[i] + 0.4 * (x[after] - x[i])

    # ── Clamp final ──
    return [max(0, min(MAX_IZQUIERDA, int(round(v)))) for v in x]


def _es_momento_valido(m_raw):
    try:
        float(m_raw)
        return True
    except (TypeError, ValueError):
        return False


# ------------------------------------------------------------------ Video de depuración
def generar_debug_video(video_path, salida, frames_info, trayectoria, fps, dur):
    salida.mkdir(parents=True, exist_ok=True)
    debug_path = salida / "radar_debug.mp4"
    # Escala de visualización: 960x540.
    disp_w, disp_h = 960, 540
    scale_x = disp_w / GAME_W
    scale_y = disp_h / GAME_H

    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    writer = cv2.VideoWriter(str(debug_path), fourcc, fps, (disp_w, disp_h))
    if not writer.isOpened():
        # Fallback a ffmpeg pipe.
        writer = None

    # Re-leer frames a escala de display.
    cmd = [
        FFMPEG, "-hide_banner", "-loglevel", "error",
        "-i", str(video_path),
        "-vf", f"crop={GAME_CROP},scale={disp_w}:{disp_h},fps={fps}",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1",
    ]
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        creationflags=SUBPROCESS_CREATIONFLAGS,
    )
    frame_bytes = disp_w * disp_h * 3
    i = 0
    n = len(frames_info)
    while True:
        data = proc.stdout.read(frame_bytes)
        if len(data) < frame_bytes:
            break
        if i >= n:
            break
        frame = np.frombuffer(data, dtype=np.uint8).reshape(disp_h, disp_w, 3)
        bgr = cv2.cvtColor(frame, cv2.COLOR_RGB2BGR)
        fi = frames_info[i]
        xw = trayectoria[i] if i < len(trayectoria) else 0
        # Barras.
        for b in fi["barras"]:
            bx = int(b["x"] * scale_x)
            by = int(b["y"] * scale_y)
            bw = int(b["w"] * scale_x)
            bh = int(b["h"] * scale_y)
            color = {"yo": (0, 255, 255), "aliado": (255, 200, 0), "enemigo": (0, 0, 255)}[b["tipo"]]
            x0 = bx - bw // 2
            y0 = by - bh // 2
            cv2.rectangle(bgr, (x0, y0), (x0 + bw, y0 + bh), color, 2)
        # Ventana visible.
        wx = int(xw * scale_x)
        ww = int(ANCHO_VENTANA * scale_x)
        cv2.rectangle(bgr, (wx, 0), (wx + ww, disp_h), (255, 255, 255), 2)
        # Daño: destello.
        if fi["dano"]:
            for d in fi["dano"]:
                dx = int(d["x"] * scale_x)
                dy = int(d["y"] * scale_y)
                cv2.circle(bgr, (dx, dy), 12, (0, 255, 255), -1)
        # Texto.
        estado = "centrado"
        if fi["salto"]:
            estado = "salto"
        elif fi["dano"]:
            estado = "en la accion"
        cv2.putText(bgr, f"t={fi['t']:.2f}s  {estado}", (10, 24),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 2)
        if writer is not None:
            writer.write(bgr)
        i += 1
    proc.wait()
    if writer is not None:
        writer.release()


# ------------------------------------------------------------------ Fase 2: helper de trayectoria para render
def obtener_trayectoria_clip(video_path: Path, inicio: float, fin: float, fps: int = 15, momentos_rel=None):
    """Analiza el segmento [inicio, fin] del video original y devuelve puntos clave
    [(t_rel, x_izq), ...] con t_rel en segundos relativos al inicio del clip."""
    import json as _json
    import tempfile
    from pathlib import Path as _Path

    dur = max(float(fin) - float(inicio), 0.1)
    with tempfile.TemporaryDirectory() as td:
        td = _Path(td)
        seg = td / "segmento.mp4"
        salida = td / "radar"
        salida.mkdir(parents=True, exist_ok=True)
        # Extraer segmento re-codificado para alinear frames.
        cmd = [
            FFMPEG, "-y", "-hide_banner", "-loglevel", "error",
            "-ss", f"{float(inicio):.3f}",
            "-t", f"{dur:.3f}",
            "-i", str(video_path),
            "-an",
            "-c:v", "libx264", "-preset", "fast", "-crf", "18",
            "-pix_fmt", "yuv420p",
            str(seg),
        ]
        subprocess.run(cmd, check=True, capture_output=True, creationflags=SUBPROCESS_CREATIONFLAGS)
        analizar(seg, salida, int(fps), momentos_rel=momentos_rel)
        camino = _json.loads((salida / "camino_camara.json").read_text(encoding="utf-8"))
        puntos = []
        for item in camino.get("trayectoria", []):
            t_rel = float(item["t"])
            x = float(item["x"])
            x = max(0.0, min(float(MAX_IZQUIERDA), x))
            puntos.append((t_rel, x))
    # Simplificar a puntos clave (cambios >= 5 px o >= 0.5 s).
    if not puntos:
        return []
    puntos.sort(key=lambda p: p[0])
    # Estabilidad: un punto se considera estable si los siguientes cuadros
    # permanecen dentro de 10 px (meseta), no un punto en plena rampa.
    def es_estable(idx):
        if idx >= len(puntos) - 1:
            return True
        x0 = puntos[idx][1]
        ventana = min(3, len(puntos) - 1 - idx)
        if ventana <= 0:
            return True
        for j in range(1, ventana + 1):
            if abs(puntos[idx + j][1] - x0) > 10.0:
                return False
        return True

    clave = [puntos[0]]
    last_t, last_x = clave[-1]
    # índice del último punto añadido (para estabilidad)
    for idx in range(1, len(puntos)):
        t, x = puntos[idx]
        # Solo considerar puntos estables (mesetas) o el último.
        if not es_estable(idx) and idx != len(puntos) - 1:
            continue
        if (t - last_t) < UMBRAL_TRANSICION_S:
            continue
        if abs(x - last_x) >= UMBRAL_MICRO_PX:
            clave.append((float(t), float(x)))
            last_t, last_x = t, x
    if (clave[-1][0], clave[-1][1]) != (puntos[-1][0], puntos[-1][1]):
        if abs(puntos[-1][1] - clave[-1][1]) >= UMBRAL_MICRO_PX:
            clave.append((float(puntos[-1][0]), float(puntos[-1][1])))
    # Limitar número de puntos para no exceder límites de FFmpeg.
    MAX_PUNTOS = 30
    if len(clave) > MAX_PUNTOS:
        paso = max(1, (len(clave) - 1) // (MAX_PUNTOS - 1))
        reducida = [clave[0]]
        i = paso
        while i < len(clave) - 1:
            reducida.append(clave[i])
            i += paso
        if reducida[-1] != clave[-1]:
            reducida.append(clave[-1])
        clave = reducida
    return clave


def trayectoria_a_expresion_ffmpeg(puntos):
    """Convierte puntos clave [(t, x), ...] en expresión FFmpeg para crop x."""
    if not puntos or len(puntos) < 2:
        return "454"
    pts = sorted((float(t), float(x)) for t, x in puntos)
    # deduplicar tiempos
    dedup = []
    for t, x in pts:
        if dedup and abs(t - dedup[-1][0]) < 1e-9:
            dedup[-1] = (t, x)
        else:
            dedup.append((t, x))
    pts = dedup
    if len(pts) < 2:
        return "454"
    def r3(v):
        return f"{round(float(v), 3):.3f}"
    def r1(v):
        return f"{round(float(v), 1):.1f}"
    expr = r1(pts[-1][1])
    for i in range(len(pts) - 2, -1, -1):
        t0, x0 = pts[i]
        t1, x1 = pts[i + 1]
        dt = t1 - t0
        if dt < UMBRAL_TRANSICION_S:
            # transición demasiado corta: paso directo (sin rampa)
            seg = r1(x1)
        else:
            uexpr = f"min(1,max(0,(t-{r3(t0)})/{r3(dt)}))"
            ease = f"({uexpr})*({uexpr})*(3-2*({uexpr}))"
            seg = f"{r1(x0)}+({r1(x1)}-{r1(x0)})*{ease}"
        expr = f"if(lt(t,{r3(t1)}),{seg},{expr})"
    expr = f"min({MAX_IZQUIERDA},max(0,{expr}))"
    return expr


# ------------------------------------------------------------------ CLI
def main():
    parser = argparse.ArgumentParser(description="Radar de cámara para clips de LoL")
    parser.add_argument("video", help="Clip de video original")
    parser.add_argument("--salida", required=True, help="Carpeta de salida")
    parser.add_argument("--fps", type=int, default=FPS_ANALISIS_DEF, help="FPS de análisis")
    parser.add_argument("--calibrar", action="store_true", help="Modo calibración (histogramas)")
    args = parser.parse_args()

    video_path = Path(args.video)
    salida = Path(args.salida)
    salida.mkdir(parents=True, exist_ok=True)

    if args.calibrar:
        calibrar(video_path, args.fps, salida)
        return

    analizar(video_path, salida, args.fps)


if __name__ == "__main__":
    main()
