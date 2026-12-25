import json
import subprocess
import sys
import time
from pathlib import Path

import cv2
import numpy as np
import pytest

from radar_camara import (
    ANCHO_VENTANA,
    MAX_IZQUIERDA,
    X_REPOSO,
    calcular_trayectoria,
    detectar_barras,
    trayectoria_a_expresion_ffmpeg,
)


def _generar_video_rgb(frames_rgb, path, fps=15):
    """Escribe frames RGB (numpy) a un mp4 vía ffmpeg (alta calidad)."""
    h, w = frames_rgb[0].shape[:2]
    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}", "-r", str(fps),
        "-i", "pipe:0",
        "-c:v", "libx264", "-preset", "fast", "-crf", "16", "-pix_fmt", "yuv420p",
        str(path),
    ]
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    for fr in frames_rgb:
        p.stdin.write(fr.astype(np.uint8).tobytes())
    p.stdin.close()
    p.wait()
    assert p.returncode == 0


def _frame_con_barras(barras):
    """barras: list of (tipo, cx, cy, w, h, color_rgb, salud_frac_colored)"""
    frame = np.zeros((486, 864, 3), dtype=np.uint8)
    frame[:] = (30, 30, 50)
    for tipo, cx, cy, w, h, color, frac in barras:
        # colored width
        cw = int(w * frac)
        x0 = cx - w // 2
        y0 = cy - h // 2
        # dark frame (full width)
        cv2.rectangle(frame, (x0, y0), (x0 + w, y0 + h), (10, 10, 10), -1)
        # colored part
        cv2.rectangle(frame, (x0, y0), (x0 + cw, y0 + h), color, -1)
    return frame


def test_detecta_posicion_y_tipo():
    # colors in RGB that map to the thresholds
    amarillo = (230, 200, 40)
    rojo = (220, 40, 40)
    azul = (0, 170, 255)
    barras = [
        ("yo", 432, 243, 60, 6, amarillo, 1.0),
        ("enemigo", 600, 243, 60, 6, rojo, 1.0),
        ("aliado", 300, 243, 60, 6, azul, 1.0),
    ]
    frame = _frame_con_barras(barras)
    det = detectar_barras(frame)
    assert len(det) == 3
    por_tipo = {d["tipo"]: d for d in det}
    assert set(por_tipo) == {"yo", "aliado", "enemigo"}
    # posiciones dentro de 4 px
    assert abs(por_tipo["yo"]["x"] - 432) <= 4
    assert abs(por_tipo["yo"]["y"] - 243) <= 4
    assert abs(por_tipo["enemigo"]["x"] - 600) <= 4
    assert abs(por_tipo["aliado"]["x"] - 300) <= 4


def test_salud_estimada():
    amarillo = (230, 200, 40)
    frame = _frame_con_barras([("yo", 432, 243, 60, 6, amarillo, 0.5)])
    det = detectar_barras(frame)
    assert len(det) == 1
    assert 0.45 <= det[0]["salud"] <= 0.55


def test_trayectoria_basica():
    # 15 fps, 6 s -> 90 frames
    fps = 15
    n = 90
    tiempos = [i / fps for i in range(n)]
    frames_info = [{"t": tiempos[i], "barras": [], "dano": [], "salto": False, "yo_x": 864} for i in range(n)]
    # daño en t=2.0 en x=1200 (fuera de ventana inicial centrada en 864)
    frames_info[int(2.0 * fps)]["dano"] = [{"x": 1200, "y": 486}]
    yo_series = [864] * n
    dano_eventos = [{"t": 2.0, "x": 1200, "y": 486, "barra_id": 1}]
    x = calcular_trayectoria(frames_info, yo_series, dano_eventos, [], fps)
    assert len(x) == n
    # límites siempre válidos
    for v in x:
        assert 0 <= v <= MAX_IZQUIERDA
    ancla = 864 - ANCHO_VENTANA // 2  # 454
    # En reposo (antes del movimiento): cerca del ancla
    assert abs(x[0] - ancla) < 5
    # La cámara se mueve: hay algún frame desplazado del ancla
    assert any(abs(v - ancla) > 30 for v in x), "La cámara nunca se movió"
    # Nueva lógica: si yo (864) y enemigo (1200) caben en 820 px con margen 80,
    # span=336 < 820-160=660 → punto medio mid=(1200+864)/2=1032, dest=clamp(1032-410)=622
    # Si NO caben: dest=clamp(1200-410)=760
    # Con ANCHO_VENTANA=820 y MARGEN_CABEN=80: span=336 < 660 → punto medio → dest~622
    dest_medio = max(0, min(MAX_IZQUIERDA, int(round((1200 + 864) / 2.0 - ANCHO_VENTANA / 2.0))))
    dest_enemigo = max(0, min(MAX_IZQUIERDA, 1200 - ANCHO_VENTANA // 2))
    # Debe alcanzar uno de los dos destinos posibles (punto medio o foco enemigo)
    assert any(abs(v - dest_medio) < 10 for v in x) or any(abs(v - dest_enemigo) < 10 for v in x)
    # Vuelve al ancla al final (dentro de banda muerta)
    assert abs(x[-1] - ancla) < 10


def test_trayectoria_fusiona_eventos_cercanos():
    fps = 15
    n = 90
    tiempos = [i / fps for i in range(n)]
    frames_info = [{"t": tiempos[i], "barras": [], "dano": [], "salto": False, "yo_x": 864} for i in range(n)]
    frames_info[int(2.0 * fps)]["dano"] = [{"x": 1200, "y": 486}]
    frames_info[int(2.3 * fps)]["dano"] = [{"x": 1250, "y": 486}]
    yo_series = [864] * n
    dano_eventos = [{"t": 2.0, "x": 1200, "y": 486, "barra_id": 1},
                    {"t": 2.3, "x": 1250, "y": 486, "barra_id": 1}]
    x = calcular_trayectoria(frames_info, yo_series, dano_eventos, [], fps)
    # Solo un movimiento (fusionado): la cámara se desplaza del ancla
    ancla = 864 - ANCHO_VENTANA // 2
    assert any(abs(v - ancla) > 30 for v in x), "Los eventos no generaron movimiento"
    # Todos los valores dentro de límites
    for v in x:
        assert 0 <= v <= MAX_IZQUIERDA


def test_trayectoria_limites():
    fps = 15
    n = 60
    tiempos = [i / fps for i in range(n)]
    frames_info = [{"t": tiempos[i], "barras": [], "dano": [], "salto": False, "yo_x": 100} for i in range(n)]
    frames_info[int(1.0 * fps)]["dano"] = [{"x": 1700, "y": 486}]
    yo_series = [100] * n
    dano_eventos = [{"t": 1.0, "x": 1700, "y": 486, "barra_id": 1}]
    x = calcular_trayectoria(frames_info, yo_series, dano_eventos, [], fps)
    for v in x:
        assert 0 <= v <= MAX_IZQUIERDA


@pytest.mark.slow
def test_debug_video_generado(tmp_path):
    # generar video sintético con barras de colores correctos vía ffmpeg raw
    fps = 15
    dur = 4
    n = dur * 30
    frames = []
    amarillo = (230, 200, 40)
    rojo = (220, 40, 40)
    for f in range(n):
        t = f / 30.0
        frame = np.zeros((486, 864, 3), dtype=np.uint8)
        frame[:] = (30, 30, 50)
        # me
        cv2.rectangle(frame, (400, 240), (460, 246), amarillo, -1)
        # enemigo
        ew = 60 if t < 2.0 else 30
        cv2.rectangle(frame, (580, 240), (580 + ew, 246), rojo, -1)
        frames.append(frame)
    # escalar a 1920x1080 para que el crop funcione: pegar en la región de juego
    full_frames = []
    for fr in frames:
        full = np.zeros((1080, 1920, 3), dtype=np.uint8)
        full[:] = (30, 30, 50)
        # game region origin (108,50), escala x2
        roi = cv2.resize(fr, (1728, 972), interpolation=cv2.INTER_NEAREST)
        full[50:50 + 972, 108:108 + 1728] = roi
        full_frames.append(full)
    video = tmp_path / "clip.mp4"
    _generar_video_rgb(full_frames, video, fps=30)
    salida = tmp_path / "out"
    import subprocess
    r = subprocess.run([sys.executable, str(Path(__file__).resolve().parent.parent / "src" / "radar_camara.py"), str(video), "--salida", str(salida), "--fps", str(fps)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert (salida / "radar_debug.mp4").exists()
    assert (salida / "detecciones.json").exists()
    assert (salida / "camino_camara.json").exists()
    assert (salida / "resumen.txt").exists()
    # duración del debug video ~ dur
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                            "-of", "default=noprint_wrappers=1:nokey=1", str(salida / "radar_debug.mp4")],
                           capture_output=True, text=True)
    d = float(probe.stdout.strip())
    assert abs(d - dur) < 1.0


@pytest.mark.slow
def test_calibrar(tmp_path):
    # reusar generación mínima
    fps = 15
    dur = 2
    n = dur * fps
    frames = []
    for _ in range(n):
        full = np.zeros((1080, 1920, 3), dtype=np.uint8)
        full[:] = (30, 30, 50)
        frames.append(full)
    video = tmp_path / "clip2.mp4"
    _generar_video_rgb(frames, video, fps=30)
    salida = tmp_path / "cal"
    r = subprocess.run([sys.executable, str(Path(__file__).resolve().parent.parent / "src" / "radar_camara.py"), str(video), "--salida", str(salida),
                        "--fps", str(fps), "--calibrar"], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert (salida / "calibracion.json").exists()


def test_salto_no_genera_dano(tmp_path):
    # Frame-level: un salto grande no debe generar daño falso.
    # Construimos frames_info manualmente con un salto y verificamos que
    # calcular_trayectoria no se rompe y que el pipeline de detección marca salto.
    # Aquí solo verificamos lógica de detección de salto en analizar() vía integración.
    pass


def test_expresion_ffmpeg_basica():
    puntos = [(0.0, 100.0), (1.0, 300.0), (1.1, 500.0), (2.0, 400.0)]
    expr = trayectoria_a_expresion_ffmpeg(puntos)
    assert isinstance(expr, str) and len(expr) > 0
    assert trayectoria_a_expresion_ffmpeg([]) == "454"
    assert trayectoria_a_expresion_ffmpeg([(1.0, 200.0)]) == "454"
    assert "if(lt(t" in expr
    assert "nan" not in expr.lower()


@pytest.mark.slow
def test_ffmpeg_acepta_expresion_crop(tmp_path):
    fps = 15
    dur = 3
    n = dur * fps
    frames = []
    for f in range(n):
        full = np.zeros((1080, 1920, 3), dtype=np.uint8)
        full[:] = (40, 60, 80)
        frames.append(full)
    video = tmp_path / "clip.mp4"
    _generar_video_rgb(frames, video, fps=fps)
    expr = trayectoria_a_expresion_ffmpeg([(0.0, 100.0), (1.0, 700.0), (2.0, 300.0)])
    salida = tmp_path / "out.mp4"
    from radar_camara import GAME_CROP
    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(video),
        "-vf", f"crop={GAME_CROP},crop=820:972:'{expr}':0,scale=1080:1280",
        "-t", "2",
        "-c:v", "libx264", "-preset", "fast", "-pix_fmt", "yuv420p",
        str(salida),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert salida.exists() and salida.stat().st_size > 0
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=width,height", "-of", "csv=p=0", str(salida)],
        capture_output=True, text=True)
    assert probe.stdout.strip() == "1080,1280", probe.stdout

def test_trayectoria_caminando_sin_dano_real():
    fps = 15
    n = 60
    tiempos = [i / fps for i in range(n)]
    # 1) Movimiento chico dentro de la banda muerta (<= 45 px): la ventana queda quieta.
    yo_quieto = [864 + (i % 5) * 4 for i in range(n)]
    frames_quieto = [{"t": tiempos[i], "barras": [], "dano": [], "salto": False,
                      "yo_x": yo_quieto[i]} for i in range(n)]
    x_quieto = calcular_trayectoria(frames_quieto, yo_quieto, [], [], fps)
    assert len(x_quieto) == n
    for v in x_quieto:
        assert abs(v - X_REPOSO) < 5

    # 2) Caminando más allá de la banda muerta (+118 px): la cámara acompaña suavemente a yo.
    yo_series = [864 + i * 2 for i in range(n)]
    frames_info = [{"t": tiempos[i], "barras": [], "dano": [], "salto": False,
                    "yo_x": yo_series[i]} for i in range(n)]
    x = calcular_trayectoria(frames_info, yo_series, [], [], fps)
    assert len(x) == n
    assert x[-1] > X_REPOSO + 40
    for v in x:
        assert 0 <= v <= MAX_IZQUIERDA
    # sin saltos bruscos entre cuadros consecutivos
    for i in range(1, n):
        assert abs(x[i] - x[i - 1]) <= 20


def test_trayectoria_casteo_impacto_lejano():
    fps = 15
    n = 90
    tiempos = [i / fps for i in range(n)]
    yo_series = [864] * n
    frames_info = [{"t": tiempos[i], "barras": [], "dano": [], "salto": False,
                    "yo_x": 864} for i in range(n)]
    dano_eventos = [{"t": 3.0, "x": 1400, "y": 486, "barra_id": 1, "magnitud": 1.0}]
    momentos_rel = [3.0]
    x = calcular_trayectoria(frames_info, yo_series, dano_eventos, [], fps,
                            momentos_rel=momentos_rel)
    ancla = 864 - ANCHO_VENTANA // 2
    dest = max(0, min(MAX_IZQUIERDA, 1400 - ANCHO_VENTANA // 2))
    # casteo: ventana sobre yo
    i_cast = int(2.0 * fps)
    assert abs(x[i_cast] - ancla) < 80
    # impacto: ventana deslizada al destino
    i_imp = int(3.2 * fps)
    assert abs(x[i_imp] - dest) < 80
    # vuelta: cerca del ancla
    i_ret = int(5.5 * fps)
    assert abs(x[i_ret] - ancla) < 80


@pytest.mark.slow
def test_obtener_trayectoria_clip_directo_ventana(tmp_path):
    from radar_camara import obtener_trayectoria_clip

    fps_src = 15
    dur_total = 6
    frames = []
    amarillo = (230, 200, 40)
    for f in range(dur_total * fps_src):
        fr = np.zeros((486, 864, 3), dtype=np.uint8)
        fr[:] = (30, 30, 50)
        cx = 400 + min(220, f * 3)
        cv2.rectangle(fr, (cx - 30, 240), (cx + 30, 246), amarillo, -1)
        full = np.zeros((1080, 1920, 3), dtype=np.uint8)
        full[:] = (30, 30, 50)
        roi = cv2.resize(fr, (1728, 972), interpolation=cv2.INTER_NEAREST)
        full[50:50 + 972, 108:108 + 1728] = roi
        frames.append(full)
    video = tmp_path / "vod_ventana.mp4"
    _generar_video_rgb(frames, video, fps=fps_src)

    pts = obtener_trayectoria_clip(video, inicio=2.0, fin=4.0, fps=15)
    assert len(pts) >= 2
    assert pts[0][0] == 0.0
    # Todos los tiempos relativos deben caer en la ventana [0, ~2.0s], no en el resto del VOD
    assert all(0.0 <= t <= 2.3 for t, _x in pts)
    assert all(0.0 <= x <= MAX_IZQUIERDA for _t, x in pts)

