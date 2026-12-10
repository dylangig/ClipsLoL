"""generador_portada.py — Portada inteligente (portada.jpg) para clips verticales.

Extrae frames candidatos del clip, elige el mejor con Visión IA (Gemini) y renderiza
una portada 1080x1920 con texto superpuesto usando Pillow.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

try:
    from config_utils import CONFIG_PATH
except Exception:
    CONFIG_PATH = Path(__file__).resolve().parent / "config.json"

try:
    import cv2
except Exception:  # pragma: no cover
    cv2 = None

try:
    from PIL import Image, ImageDraw, ImageFont
except Exception:  # pragma: no cover
    Image = None
    ImageDraw = None
    ImageFont = None


def _gemini_key(config: Any = None) -> str:
    if isinstance(config, dict):
        provs = config.get("proveedores")
        if isinstance(provs, dict) and provs.get("gemini"):
            return str(provs.get("gemini")).strip()
    env = os.environ.get("GEMINI_API_KEY", "").strip()
    if env:
        return env
    # Intentar config.json resuelto desde config_utils (soporta sys.frozen / PyInstaller).
    for cfg in (Path(CONFIG_PATH), Path(__file__).resolve().parent / "config.json"):
        if cfg.exists():
            try:
                data = json.loads(cfg.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    val = (data.get("proveedores") or {}).get("gemini")
                    if val:
                        return str(val).strip()
            except Exception:
                pass
    return ""


def parsear_frame_vision(texto: Any) -> int | None:
    """Parsea la respuesta de Visión IA y devuelve un número 1..6 o None (fallback)."""
    if texto is None:
        return None
    m = re.search(r"[1-6]", str(texto))
    if not m:
        return None
    try:
        n = int(m.group(0))
    except (TypeError, ValueError):
        return None
    return n if 1 <= n <= 6 else None


def deducir_texto_portada(metadata: Any) -> str:
    """Deduce una frase corta (2-4 palabras) en mayúsculas desde metadata.json."""
    if not isinstance(metadata, dict):
        metadata = {}
    titulo = str(metadata.get("titulo_youtube") or metadata.get("titulo") or metadata.get("title_yt") or "").strip()
    evento = str(metadata.get("evento") or metadata.get("jugada") or metadata.get("play_type") or "").strip()
    campeon = str(metadata.get("campeon") or metadata.get("champion") or "").strip()
    gancho = str(metadata.get("gancho_overlay") or metadata.get("gancho") or metadata.get("hook_texto") or metadata.get("texto_portada") or "").strip()

    # Preferir gancho o campeon · jugada.
    if gancho:
        return gancho
    if campeon and evento:
        return f"{campeon} · {evento}".upper()

    # Limpiar prefijos tipo "Robo de " etc. conservando.
    candidatos = []
    if evento:
        # Tomar hasta 3 palabras del evento.
        palabras_evento = re.findall(r"[A-Za-zÁ-ÿ0-9]+", evento)
        if palabras_evento:
            candidatos.append(" ".join(palabras_evento[:3]))
    if campeon:
        # campeon puede ser "Zaahen - Double Kill", tomar primer token.
        champ_token = campeon.split()[0] if campeon.split() else campeon
        if evento:
            ev_token = evento.split()[0] if evento.split() else evento
            candidatos.append(f"{champ_token} {ev_token}")
    if titulo:
        palabras_titulo = re.findall(r"[A-Za-zÁ-ÿ0-9]+", titulo)
        if palabras_titulo:
            candidatos.append(" ".join(palabras_titulo[:4]))

    texto = ""
    if candidatos:
        texto = candidatos[0]
    if not texto:
        texto = "CLIP DESTACADO"
    # Normalizar a 2-4 palabras.
    palabras = texto.split()
    if len(palabras) > 4:
        palabras = palabras[:4]
    if len(palabras) < 2:
        palabras = (palabras + ["CLIP"])[:2]
    return " ".join(palabras).upper()


def extraer_frames_candidatos(video_path, n: int = 6):
    """Extrae n frames distribuidos a lo largo del video (evita primer/último 0.5s)."""
    if cv2 is None:
        return []
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        return []
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
    if fps <= 0:
        fps = 30.0
    if total <= 0:
        cap.release()
        return []
    start_idx = max(0, int(0.5 * fps))
    end_idx = max(start_idx + 1, total - int(0.5 * fps))
    if n <= 1:
        positions = [start_idx]
    else:
        positions = [int(start_idx + (end_idx - start_idx) * i / (n - 1)) for i in range(n)]
    frames = []
    for idx in positions:
        idx = max(0, min(total - 1, idx))
        cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
        ret, frame = cap.read()
        if ret and frame is not None:
            frames.append(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
    cap.release()
    return frames


def crear_grilla(frames, thumb_size=(320, 180)):
    """Arma una grilla 2x3 numerada 1..6 a partir de frames (PIL images o arrays)."""
    if Image is None:
        return None
    pil_frames = []
    for f in frames:
        if isinstance(f, Image.Image):
            pil_frames.append(f.convert("RGB"))
        else:
            pil_frames.append(Image.fromarray(f).convert("RGB"))
    # Rellenar hasta 6.
    while len(pil_frames) < 6:
        if pil_frames:
            pil_frames.append(pil_frames[-1].copy())
        else:
            pil_frames.append(Image.new("RGB", thumb_size, (0, 0, 0)))
    pil_frames = pil_frames[:6]
    resized = [im.resize(thumb_size) for im in pil_frames]
    cols = 3
    rows = 2
    w, h = thumb_size
    grid = Image.new("RGB", (w * cols, h * rows), (0, 0, 0))
    draw = ImageDraw.Draw(grid)
    for i, im in enumerate(resized):
        r = i // cols
        c = i % cols
        x = c * w
        y = r * h
        grid.paste(im, (x, y))
        # número
        try:
            font = ImageFont.truetype("arial.ttf", 36)
        except Exception:
            font = ImageFont.load_default()
        draw.text((x + 8, y + 8), str(i + 1), fill=(255, 255, 0), font=font, stroke_width=2, stroke_fill=(0, 0, 0))
    return grid


def _llamar_gemini_vision(grid_img, config=None):
    """Consulta Gemini Vision vía REST (:generateContent) sin depender del paquete deprecado google.generativeai."""
    import base64
    import io
    import urllib.request

    key = _gemini_key(config)
    if not key or Image is None:
        return None

    try:
        buf = io.BytesIO()
        grid_img.convert("RGB").save(buf, format="JPEG", quality=80)
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception:
        return None

    modelos = []
    if isinstance(config, dict):
        ms = config.get("gemini_models")
        if isinstance(ms, list):
            modelos.extend([str(m).strip() for m in ms if str(m).strip()])
    env_models = os.environ.get("GEMINI_MODELS", "")
    if env_models:
        modelos.extend([m.strip() for m in env_models.split(",") if m.strip()])
    for default_m in ("gemini-3.6-flash", "gemini-3.5-flash-lite", "gemini-3.8-flash", "gemini-flash-latest"):
        if default_m not in modelos:
            modelos.append(default_m)

    prompt = (
        "Responde únicamente con el número (1 a 6) del frame con mayor claridad visual, "
        "silueta de campeón reconocible y menor saturación de explosiones/partículas."
    )
    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": key,
        "User-Agent": "ClipsLoL-Portada/1.0",
    }
    parts = [
        {"text": prompt},
        {"inline_data": {"mime_type": "image/jpeg", "data": b64}},
    ]
    for modelo in modelos:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent"
        for usar_thinking in (True, False):
            gen_cfg = {"temperature": 0.1, "maxOutputTokens": 128}
            if usar_thinking and "flash" in modelo.lower() and "1.5" not in modelo and "2.0" not in modelo:
                gen_cfg["thinking_config"] = {"thinking_budget": 0}
            elif usar_thinking:
                continue
            payload = json.dumps({"contents": [{"parts": parts}], "generationConfig": gen_cfg}).encode("utf-8")
            req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=20) as resp:
                    data = json.loads(resp.read().decode("utf-8", errors="replace"))
                cands = data.get("candidates") or []
                if cands:
                    c_parts = (cands[0].get("content") or {}).get("parts") or []
                    trozos = [
                        str(p.get("text"))
                        for p in c_parts
                        if isinstance(p, dict) and not p.get("thought") and p.get("text")
                    ]
                    if trozos:
                        return "".join(trozos)
            except Exception:
                continue
    return None


PORTADA_MAX_ANCHO_TEXTO = 880
PORTADA_LIENZO_W = 1080
PORTADA_LIENZO_H = 1920
PORTADA_FUENTES_CANDIDATAS = ("arialbd.ttf", "DejaVuSans-Bold.ttf", "LiberationSans-Bold.ttf", "Arial Bold.ttf")


def _cargar_fuente_portada(size: int):
    """Carga una fuente bold del tamaño indicado (fallback a default)."""
    for cand in PORTADA_FUENTES_CANDIDATAS:
        try:
            return ImageFont.truetype(cand, int(size))
        except Exception:
            continue
    try:
        return ImageFont.load_default()
    except Exception:
        return None


def _bbox_texto_portada(texto: str, font, stroke_width: int = 4):
    """Devuelve el bbox (x0, y0, x1, y1) del texto usando textbbox."""
    try:
        dummy = Image.new("RGB", (10, 10))
        d = ImageDraw.Draw(dummy)
        return d.textbbox((0, 0), str(texto), font=font, stroke_width=int(stroke_width))
    except Exception:
        size = getattr(font, "size", 12) or 12
        return (0, 0, len(str(texto)) * max(6, int(size * 0.6)), size)


def dividir_texto_portada(texto, max_ancho: int = PORTADA_MAX_ANCHO_TEXTO, font_size: int = 96):
    """Divide el texto en líneas.

    Soporta cortes manuales con ``|`` o ``\n`` y, para un solo bloque, envuelve
    por palabras sin superar ``max_ancho`` px (medido con la fuente indicada).
    """
    texto = str(texto or "").strip().upper()
    if not texto:
        texto = "CLIP DESTACADO"
    segmentos = [s.strip() for s in re.split(r"[\n|]", texto) if s.strip()]
    if not segmentos:
        segmentos = [texto]
    font = _cargar_fuente_portada(font_size)
    lineas: list[str] = []
    for seg in segmentos:
        palabras = seg.split()
        actual = ""
        for palabra in palabras:
            prueba = (actual + " " + palabra).strip() if actual else palabra
            bbox_prueba = _bbox_texto_portada(prueba, font, 4)
            ancho = bbox_prueba[2] - bbox_prueba[0]
            if actual and ancho > int(max_ancho):
                lineas.append(actual)
                actual = palabra
            else:
                actual = prueba
        if actual:
            lineas.append(actual)
    if not lineas:
        lineas = [texto]
    return lineas


def ajustar_texto_portada(texto, max_ancho: int = PORTADA_MAX_ANCHO_TEXTO,
                         alto_seguro: int = 520, stroke_width: int = 4):
    """Reduce progresivamente la fuente hasta que el bloque quepa en ancho/alto.

    Devuelve (lineas, font, size, alto_total, espaciado).
    """
    texto = str(texto or "").strip().upper()
    if not texto:
        texto = "CLIP DESTACADO"
    for size in range(96, 43, -4):
        font = _cargar_fuente_portada(size)
        lineas = dividir_texto_portada(texto, max_ancho=max_ancho, font_size=size)
        anchos = [(_bbox_texto_portada(l, font, stroke_width)[2]
                   - _bbox_texto_portada(l, font, stroke_width)[0]) for l in lineas]
        altos = [(_bbox_texto_portada(l, font, stroke_width)[3]
                  - _bbox_texto_portada(l, font, stroke_width)[1]) for l in lineas]
        espaciado = max(8, int(size * 0.15))
        alto_total = sum(altos) + espaciado * max(0, len(lineas) - 1)
        if all(w <= int(max_ancho) for w in anchos) and alto_total <= int(alto_seguro):
            return lineas, font, size, alto_total, espaciado
    size = 44
    font = _cargar_fuente_portada(size)
    lineas = dividir_texto_portada(texto, max_ancho=max_ancho, font_size=size)
    altos = [(_bbox_texto_portada(l, font, stroke_width)[3]
              - _bbox_texto_portada(l, font, stroke_width)[1]) for l in lineas]
    espaciado = max(8, int(size * 0.15))
    alto_total = sum(altos) + espaciado * max(0, len(lineas) - 1)
    return lineas, font, size, alto_total, espaciado


def renderizar_portada(frame, texto, salida_path, max_ancho: int = PORTADA_MAX_ANCHO_TEXTO):
    """Renderiza portada.jpg 1080x1920 sobre un frame (array o PIL).

    El texto se divide en múltiples líneas centradas y balanceadas dentro de
    ``max_ancho`` px (880 por defecto), reduciendo la fuente si hace falta.
    """
    if Image is None:
        raise RuntimeError("Pillow no disponible")
    if isinstance(frame, Image.Image):
        img = frame.convert("RGB")
    else:
        img = Image.fromarray(frame).convert("RGB")

    # Ajustar a 9:16 por recorte central.
    w, h = img.size
    target_ratio = 1080 / 1920
    if w / h > target_ratio:
        new_w = int(h * target_ratio)
        left = (w - new_w) // 2
        img = img.crop((left, 0, left + new_w, h))
    else:
        new_h = int(w / target_ratio)
        top = (h - new_h) // 2
        img = img.crop((0, top, w, top + new_h))
    img = img.resize((1080, 1920))

    draw = ImageDraw.Draw(img, "RGBA")
    # Degradado oscuro sutil en tercio inferior.
    grad_h = 1920 // 3
    for i in range(grad_h):
        alpha = int(160 * (i / max(1, grad_h - 1)))
        y = 1920 - grad_h + i
        draw.line([(0, y), (1080, y)], fill=(0, 0, 0, alpha))

    texto = str(texto or "").strip().upper()
    if not texto:
        texto = "CLIP DESTACADO"

    lineas, font, _size, alto_total, espaciado = ajustar_texto_portada(
        texto, max_ancho=int(max_ancho), alto_seguro=520, stroke_width=4)
    if font is None:
        try:
            font = ImageFont.load_default()
        except Exception:
            font = None

    # Ubicar en zona del gancho (660-780), sin pisar chat inferior.
    y_text = 660
    if y_text + int(alto_total) > 780:
        y_text = max(660, 780 - int(alto_total))

    for i, linea in enumerate(lineas):
        bbox = _bbox_texto_portada(linea, font, 4)
        tw = bbox[2] - bbox[0]
        th = bbox[3] - bbox[1]
        x_text = (1080 - tw) // 2
        yy = y_text + i * (th + espaciado)
        draw.text(
            (x_text, yy),
            linea,
            font=font,
            fill=(255, 215, 0, 255),
            stroke_width=4,
            stroke_fill=(0, 0, 0, 255),
        )

    salida_path = Path(salida_path)
    salida_path.parent.mkdir(parents=True, exist_ok=True)
    img.convert("RGB").save(salida_path, format="JPEG", quality=92)
    return salida_path


def generar_portada_clip(clip_dir, texto_portada=None, config=None):
    """Genera portada.jpg en clip_dir. Devuelve Path o None."""
    clip_dir = Path(clip_dir)
    video_path = clip_dir / "video.mp4"
    if not video_path.exists():
        # Permitir imagen de prueba.
        pass

    frames = extraer_frames_candidatos(video_path) if video_path.exists() else []
    idx = 1  # fallback frame #2 (1-based) -> index 1
    if frames:
        grid = crear_grilla(frames)
        respuesta = _llamar_gemini_vision(grid, config) if grid is not None else None
        n = parsear_frame_vision(respuesta)
        if n is not None and 1 <= n <= len(frames):
            idx = n
        else:
            # fallback ~35% del clip
            idx = max(1, min(len(frames), int(round(len(frames) * 0.35)) + 1))
            if idx < 1:
                idx = 1
            if idx > len(frames):
                idx = len(frames)
    frame = frames[idx - 1] if frames and idx - 1 < len(frames) else None

    # metadata
    metadata = {}
    json_path = clip_dir / "metadata.json"
    if json_path.exists():
        try:
            metadata = json.loads(json_path.read_text(encoding="utf-8"))
            if not isinstance(metadata, dict):
                metadata = {}
        except Exception:
            metadata = {}

    if texto_portada is None:
        texto_portada = deducir_texto_portada(metadata)

    if frame is None:
        # Crear frame negro de fallback.
        if Image is not None:
            frame = Image.new("RGB", (1920, 1080), (20, 20, 30))
        else:
            return None

    salida = clip_dir / "portada.jpg"
    renderizar_portada(frame, texto_portada, salida)

    # Actualizar metadata.
    metadata["texto_portada"] = texto_portada
    metadata["portada"] = "portada.jpg"
    try:
        json_path.write_text(json.dumps(metadata, indent=2, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass
    return salida


# Aliases de compatibilidad.
generar_portada = generar_portada_clip
renderizar_portada_multilinea = renderizar_portada
envolver_texto_portada = dividir_texto_portada
wrap_texto_portada = dividir_texto_portada
partir_texto_portada = dividir_texto_portada
calcular_lineas_portada = dividir_texto_portada
dividir_texto = dividir_texto_portada
ajustar_fuente_portada = ajustar_texto_portada
render_portada = renderizar_portada
parsear_respuesta_vision = parsear_frame_vision
texto_portada_desde_metadata = deducir_texto_portada
