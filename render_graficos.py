import os
import sys
import re
import json
import subprocess
from pathlib import Path

from config_utils import *
from config_utils import FFPROBE_PATH, SUBPROCESS_CREATIONFLAGS, _RES_CACHE


def _resolucion_video(video_path: Path) -> tuple[int, int] | None:
    """Devuelve (ancho, alto) de un archivo de video usando ffprobe con caché."""
    key = str(video_path)
    if key in _RES_CACHE:
        return _RES_CACHE[key]
    try:
        r = subprocess.run(
            [
                str(FFPROBE_PATH or "ffprobe"),
                "-v", "error",
                "-select_streams", "v:0",
                "-show_entries", "stream=width,height",
                "-of", "csv=p=0:s=x",
                str(video_path),
            ],
            capture_output=True,
            text=True,
            timeout=15,
            creationflags=SUBPROCESS_CREATIONFLAGS,
        )
        if r.returncode == 0 and "x" in (r.stdout or ""):
            w_s, h_s = r.stdout.strip().splitlines()[0].split("x", 1)
            res = (int(w_s), int(h_s))
            _RES_CACHE[key] = res
            return res
    except Exception:
        pass
    return None

_ENCODER_ARGS_MAP = {
    "h264_nvenc": ["-c:v", "h264_nvenc", "-preset", "p4", "-cq", "21"],
    "h264_amf": ["-c:v", "h264_amf", "-quality", "balanced", "-rc", "cqp", "-qp_i", "20", "-qp_p", "22"],
    "h264_qsv": ["-c:v", "h264_qsv", "-preset", "veryfast", "-global_quality", "21"],
    "libx264": ["-c:v", "libx264", "-preset", "veryfast", "-crf", "21"],
}


def _detectar_encoder_video(ffmpeg_bin):
    """Autodetecta el encoder de video disponible probando un encode real de 0.1s."""
    cached = getattr(_detectar_encoder_video, "_cache", None)
    if cached is not None:
        return cached
    orden = ["h264_nvenc", "h264_amf", "h264_qsv", "libx264"]
    resultado = None
    for enc in orden:
        try:
            enc_args = list(_ENCODER_ARGS_MAP.get(enc, ["-c:v", enc]))
            pix_fmt = "nv12" if enc == "h264_qsv" else "yuv420p"
            cmd = [str(ffmpeg_bin), "-y", "-f", "lavfi", "-i", "color=c=black:s=1080x1920:d=0.1",
                   *enc_args, "-pix_fmt", pix_fmt, "-f", "null", "-"]
            r = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=15,
                               creationflags=SUBPROCESS_CREATIONFLAGS)
            if r.returncode == 0:
                resultado = enc
                break
        except Exception:
            continue
    if resultado is None:
        resultado = "libx264"
    try:
        try:
            _detectar_encoder_video._cache = resultado
        except Exception:
            pass
    except Exception:
        pass
    try:
        _detectar_encoder_video._cache = resultado
    except Exception:
        pass
    return resultado
# --- IA: varios proveedores gratuitos apilados con respaldo automático (ver .env.example) ---
def _logos_plataforma_dir() -> Path:
    """Devuelve la carpeta donde viven los PNGs empaquetados de plataformas."""
    candidatos = []
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            mp = Path(meipass)
            candidatos.extend([
                mp / "fuente" / "assets" / "logos",
                mp / "assets" / "logos",
                mp / "logos",
            ])
        try:
            candidatos.append(Path(sys.executable).resolve().parent / "assets" / "logos")
            candidatos.append(Path(sys.executable).resolve().parent / "fuente" / "assets" / "logos")
        except Exception:
            pass
    else:
        try:
            candidatos.append(Path(__file__).resolve().parent / "assets" / "logos")
        except Exception:
            pass
    for c in candidatos:
        try:
            if c.exists() and c.is_dir():
                return c
        except Exception:
            continue
    # fallback: carpeta fuente por defecto
    try:
        return Path(__file__).resolve().parent / "assets" / "logos"
    except Exception:
        return Path("fuente/assets/logos")


_NOMBRE_LOGO_PLATAFORMA = {
    "twitch": "twitch.png",
    "kick": "kick.png",
    "youtube": "youtube.png",
    "tiktok": "tiktok.png",
}

_COLOR_PLATAFORMA = {
    "twitch": (145, 70, 255),
    "kick": (83, 252, 24),
    "youtube": (255, 0, 0),
    "tiktok": (255, 255, 255),
}


def _fallback_icono_plataforma(plataforma, size_px=128):
    """Genera un PNG RGBA de plataforma con supersampling 4x (polígonos vectoriales)."""
    try:
        from PIL import Image as _I, ImageDraw as _D
    except Exception:
        return None
    p = str(plataforma or "").strip().lower()
    supersample = 4
    big = size_px * supersample
    m = big
    img = _I.new("RGBA", (big, big), (0, 0, 0, 0))
    draw = _D.Draw(img)
    color = _COLOR_PLATAFORMA.get(p, (200, 200, 200))
    if p == "twitch":
        # Glitch de Twitch aproximado como polígono.
        m = big
        # cuadrado redondeado base
        draw.rounded_rectangle([(m // 8, m // 8), (m - m // 8, m - m // 8)], radius=m // 6, fill=color + (255,))
        # muesca tipo glitch (esquina superior derecha)
        draw.polygon([(m - m // 8, m // 8), (m - m // 3, m // 8), (m - m // 8, m // 3)], fill=(0, 0, 0, 0))
        # ojo / brillo
        draw.rectangle([(m // 3, m // 3), (m // 3 + m // 8, m // 3 + m // 8)], fill=(255, 255, 255, 200))
    elif p == "kick":
        m = big
        draw.rounded_rectangle([(m // 8, m // 8), (m - m // 8, m - m // 8)], radius=m // 6, fill=(11, 14, 15, 255))
        # K geométrica
        w = m // 12
        # vertical
        draw.rectangle([(m // 3, m // 4), (m // 3 + w, m - m // 4)], fill=color + (255,))
        # brazo superior
        draw.polygon([(m // 3 + w, m // 2), (m - m // 3, m // 4), (m - m // 3 + w, m // 4), (m // 3 + w * 2, m // 2)], fill=color + (255,))
        # brazo inferior
        draw.polygon([(m // 3 + w, m // 2), (m - m // 3, m - m // 4), (m - m // 3 + w, m - m // 4), (m // 3 + w * 2, m // 2)], fill=color + (255,))
    elif p == "youtube":
        m = big
        draw.rounded_rectangle([(m // 16, m // 4), (m - m // 16, m - m // 4)], radius=m // 6, fill=color + (255,))
        # botón play blanco
        cx, cy = m // 2, m // 2
        r = m // 6
        draw.polygon([(cx - r // 2, cy - r), (cx - r // 2, cy + r), (cx + r, cy)], fill=(255, 255, 255, 255))
    elif p == "tiktok":
        m = big
        draw.rounded_rectangle([(m // 8, m // 8), (m - m // 8, m - m // 8)], radius=m // 6, fill=(0, 0, 0, 255))
        # nota musical (blanco) con acentos cyan/magenta
        cx, cy = m // 2, m // 2
        draw.ellipse([(cx - m // 6, cy + m // 8), (cx + m // 6, cy + m // 3)], fill=(255, 255, 255, 255))
        draw.rectangle([(cx + m // 8, cy - m // 3), (cx + m // 6, cy + m // 5)], fill=(255, 255, 255, 255))
        draw.ellipse([(cx + m // 10, cy - m // 3 - m // 12), (cx + m // 4, cy - m // 3 + m // 12)], fill=(255, 255, 255, 255))
        # acentos
        try:
            draw.ellipse([(cx - m // 6 + 4, cy + m // 8 + 4), (cx + m // 6 - 4, cy + m // 3 - 4)], fill=(0, 242, 234, 200))
        except Exception:
            pass
    else:
        draw.rounded_rectangle([(m // 8, m // 8), (m - m // 8, m - m // 8)], radius=m // 6, fill=(180, 180, 180, 255))
    # downscale con LANCZOS
    img = img.resize((size_px, size_px), _I.LANCZOS)
    return img


def obtener_icono_plataforma_watermark(plataforma, salida_png):
    """Busca primero PNGs empaquetados en assets/logos (soportando sys._MEIPASS);
    si no existen, genera un PNG 128x128 rasterizado con supersampling 4x."""
    try:
        from PIL import Image as _PILImage
    except Exception:
        return None
    plataforma = str(plataforma or "").strip()
    clave = plataforma.lower()
    nombre_archivo = _NOMBRE_LOGO_PLATAFORMA.get(clave)
    out = Path(salida_png)
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass

    # 1) PNG empaquetado
    if nombre_archivo:
        carpeta = _logos_plataforma_dir()
        candidato = carpeta / nombre_archivo
        if candidato.exists():
            try:
                img = _PILImage.open(candidato).convert("RGBA")
                if img.size != (128, 128):
                    img = img.resize((128, 128), _PILImage.LANCZOS)
                img.save(out, format="PNG")
                return str(out)
            except Exception:
                pass

    # 2) Fallback rasterizado
    try:
        img = _fallback_icono_plataforma(plataforma, 128)
        if img is not None:
            img.save(out, format="PNG")
            return str(out)
    except Exception:
        pass
    return None


def generar_icono_plataforma_watermark(plataforma, salida_png):
    """Compatibilidad: genera ícono 48x48 (usa el logo PNG 128x128)."""
    try:
        from PIL import Image as _PILImage
    except Exception:
        return None
    out = Path(salida_png)
    tmp = out.with_name(out.stem + "_128" + out.suffix)
    res = obtener_icono_plataforma_watermark(plataforma, tmp)
    if not res:
        # fallback directo
        return None
    try:
        img = _PILImage.open(tmp).convert("RGBA")
        img = img.resize((48, 48), _PILImage.NEAREST)
        out.parent.mkdir(parents=True, exist_ok=True)
        img.save(out, format="PNG")
        try:
            tmp.unlink()
        except Exception:
            pass
        return str(out)
    except Exception:
        try:
            tmp.unlink()
        except Exception:
            pass
        return None


def _coord_base(x, y, w, h):
    return {"x": int(x), "y": int(y), "w": int(w), "h": int(h),
            "ancho": int(w), "alto": int(h), "width": int(w), "height": int(h)}


def _preset_base(mostrar_camara, mostrar_kda, cam, kda):
    if mostrar_camara:
        _upper_h = UPPER_H
    elif mostrar_kda:
        _upper_h = 128
    else:
        _upper_h = 0
    _alto_gameplay = OUTPUT_H - _upper_h
    if _alto_gameplay <= 0:
        _alto_gameplay = OUTPUT_H
    _gameplay_aspect = OUTPUT_W / float(_alto_gameplay)
    _gp_w = int(round(BASE_LAYOUT_H * _gameplay_aspect))
    _gp_x = int(round((BASE_LAYOUT_W - _gp_w) / 2.0))
    return {
        "mostrar_camara": bool(mostrar_camara),
        "mostrar_kda": bool(mostrar_kda),
        "camara": _coord_base(*cam),
        "kda": _coord_base(*kda),
        "gameplay": _coord_base(_gp_x, 0, _gp_w, BASE_LAYOUT_H),
        "gameplay_y": int(_upper_h),
        "gameplay_height": int(_alto_gameplay),
    }


DEFAULT_LAYOUT_PRESETS = {
    "Clásico LoL v1": {
        "mostrar_camara": True,
        "mostrar_kda": True,
        "camara": _coord_base(* (CAM_X, CAM_Y, CAM_W, CAM_H)),
        "kda": _coord_base(* (KDA_X, KDA_Y, KDA_W, KDA_H)),
        "gameplay": _coord_base(504, 0, 911, 1080),
        "gameplay_y": 640,
        "gameplay_height": 1280,
    },
    "Clásico LoL v2 (Gameplay 69%)": _preset_base(
        True, True, (CAM_X, CAM_Y, CAM_W, CAM_H), (KDA_X, KDA_Y, KDA_W, KDA_H)
    ),
    "SoloBoom (Cámara + KDA + Gameplay)": _preset_base(
        True, True, (CAM_X, CAM_Y, CAM_W, CAM_H), (KDA_X, KDA_Y, KDA_W, KDA_H)
    ),
    "Stream Estándar (Cámara + Gameplay)": _preset_base(
        True, False, (CAM_X, CAM_Y, CAM_W, CAM_H), (KDA_X, KDA_Y, KDA_W, KDA_H)
    ),
    "Solo Gameplay + KDA (Sin Cámara)": _preset_base(
        False, True, (CAM_X, CAM_Y, CAM_W, CAM_H), (KDA_X, KDA_Y, KDA_W, KDA_H)
    ),
    "Full Gameplay Vertical (Limpio)": _preset_base(
        False, False, (CAM_X, CAM_Y, CAM_W, CAM_H), (KDA_X, KDA_Y, KDA_W, KDA_H)
    ),
}


def _resolver_resolucion_fuente(fuente=None, video_path=None, resolucion=None):
    """Devuelve (ancho, alto) de la fuente o None."""
    if resolucion is not None:
        try:
            if isinstance(resolucion, (tuple, list)) and len(resolucion) >= 2:
                return (int(resolucion[0]), int(resolucion[1]))
            if isinstance(resolucion, dict):
                return (int(resolucion.get("ancho") or resolucion.get("w") or resolucion.get("width")),
                        int(resolucion.get("alto") or resolucion.get("h") or resolucion.get("height")))
        except (TypeError, ValueError):
            return None
    for cand in (fuente, video_path):
        if cand is None:
            continue
        if isinstance(cand, (tuple, list)) and len(cand) >= 2:
            try:
                return (int(cand[0]), int(cand[1]))
            except (TypeError, ValueError):
                continue
        if isinstance(cand, dict):
            try:
                return (int(cand.get("ancho") or cand.get("w") or cand.get("width") or cand.get("resolucion", [0, 0])[0]),
                        int(cand.get("alto") or cand.get("h") or cand.get("height") or cand.get("resolucion", [0, 0])[1]))
            except (TypeError, ValueError, IndexError):
                continue
        try:
            p = Path(cand)
            if p.exists():
                r = _resolucion_video(p)
                if r:
                    return r
        except Exception:
            pass
    return None


def _escalar_coord(coord, sx, sy):
    if not isinstance(coord, dict):
        return coord
    out = dict(coord)
    for kx in ("x",):
        if kx in out:
            try:
                out[kx] = int(round(float(out[kx]) * sx))
            except (TypeError, ValueError):
                pass
    for ky in ("y",):
        if ky in out:
            try:
                out[ky] = int(round(float(out[ky]) * sy))
            except (TypeError, ValueError):
                pass
    for kw in ("w", "ancho", "width"):
        if kw in out:
            try:
                out[kw] = int(round(float(out[kw]) * sx))
            except (TypeError, ValueError):
                pass
    for kh in ("h", "alto", "height"):
        if kh in out:
            try:
                out[kh] = int(round(float(out[kh]) * sy))
            except (TypeError, ValueError):
                pass
    return out


def _leer_layout_presets_config(config):
    cfg = config if isinstance(config, dict) else {}
    presets = cfg.get("layout_presets")
    if not isinstance(presets, dict) or not presets:
        presets = {k: (v if isinstance(v, dict) else {}) for k, v in DEFAULT_LAYOUT_PRESETS.items()}
    # completar faltantes
    for k, v in DEFAULT_LAYOUT_PRESETS.items():
        if k not in presets or not isinstance(presets.get(k), dict):
            presets[k] = dict(v)
    return presets


def obtener_layout_activo(config=None, fuente=None, video_path=None, resolucion=None,
                         preset=None, escalar=True, **kwargs):
    """Devuelve el layout activo (preset + toggles + coords) normalizado a 1920x1080.

    Acepta `config` (dict) y, opcionalmente, la fuente de video para escalar las
    coordenadas proporcionalmente si no es 1920x1080.
    """
    cfg = config if isinstance(config, dict) else {}
    # aliases de kwargs
    if fuente is None:
        fuente = kwargs.get("video") or kwargs.get("video_path") or kwargs.get("fuente")
    if video_path is None:
        video_path = kwargs.get("path") or kwargs.get("archivo")
    if resolucion is None:
        resolucion = kwargs.get("resolution") or kwargs.get("res")

    presets = _leer_layout_presets_config(cfg)

    _alias_preset = {"Clásico LoL": "Clásico LoL v1", "Clasico LoL": "Clásico LoL v1"}
    nombre_preset = (preset if preset is not None else
                     cfg.get("layout_preset") or cfg.get("preset_encuadre") or
                     cfg.get("preset_pantalla") or cfg.get("preset_de_pantalla") or
                     cfg.get("preset") or "Clásico LoL v2 (Gameplay 69%)")
    nombre_preset = _alias_preset.get(str(nombre_preset), nombre_preset)
    if nombre_preset not in presets and nombre_preset != "Personalizado":
        # intentar match por nombre parcial
        for k in presets:
            if str(k).lower() == str(nombre_preset).lower():
                nombre_preset = k
                break
        else:
            nombre_preset = "Personalizado"

    if nombre_preset == "Personalizado" or nombre_preset not in presets:
        preset_data = {}
        for k in ("mostrar_camara", "mostrar_kda"):
            if k in cfg:
                preset_data[k] = cfg.get(k)
        for k in ("camara", "kda", "gameplay"):
            if isinstance(cfg.get(k), dict):
                preset_data[k] = cfg.get(k)
        if "camara" not in preset_data:
            preset_data["camara"] = dict(DEFAULT_LAYOUT_PRESETS["SoloBoom (Cámara + KDA + Gameplay)"]["camara"])
        if "kda" not in preset_data:
            preset_data["kda"] = dict(DEFAULT_LAYOUT_PRESETS["SoloBoom (Cámara + KDA + Gameplay)"]["kda"])
        if "gameplay" not in preset_data:
            preset_data["gameplay"] = dict(DEFAULT_LAYOUT_PRESETS["SoloBoom (Cámara + KDA + Gameplay)"]["gameplay"])
        if "mostrar_camara" not in preset_data:
            preset_data["mostrar_camara"] = bool(cfg.get("mostrar_camara", True))
        if "mostrar_kda" not in preset_data:
            preset_data["mostrar_kda"] = bool(cfg.get("mostrar_kda", True))
    else:
        preset_data = presets[nombre_preset] if isinstance(presets.get(nombre_preset), dict) else {}

    mostrar_camara = bool(preset_data.get("mostrar_camara",
                                          cfg.get("mostrar_camara", True)))
    mostrar_kda = bool(preset_data.get("mostrar_kda",
                                       cfg.get("mostrar_kda", True)))

    camara = preset_data.get("camara") if isinstance(preset_data.get("camara"), dict) else cfg.get("camara")
    kda = preset_data.get("kda") if isinstance(preset_data.get("kda"), dict) else cfg.get("kda")
    gameplay = preset_data.get("gameplay") if isinstance(preset_data.get("gameplay"), dict) else cfg.get("gameplay")
    if not isinstance(camara, dict):
        camara = dict(DEFAULT_LAYOUT_PRESETS["SoloBoom (Cámara + KDA + Gameplay)"]["camara"])
    if not isinstance(kda, dict):
        kda = dict(DEFAULT_LAYOUT_PRESETS["SoloBoom (Cámara + KDA + Gameplay)"]["kda"])
    if not isinstance(gameplay, dict):
        gameplay = dict(DEFAULT_LAYOUT_PRESETS["SoloBoom (Cámara + KDA + Gameplay)"]["gameplay"])

    # Coordenadas base (copias)
    camara = {kk: vv for kk, vv in camara.items()}
    kda = {kk: vv for kk, vv in kda.items()}
    gameplay = {kk: vv for kk, vv in gameplay.items()}

    # Alturas de salida
    if isinstance(preset_data, dict) and preset_data.get("gameplay_y") is not None:
        try:
            upper_h = int(preset_data.get("gameplay_y"))
        except (TypeError, ValueError):
            upper_h = UPPER_H if mostrar_camara else (128 if mostrar_kda else 0)
    elif mostrar_camara:
        upper_h = UPPER_H
    elif mostrar_kda:
        upper_h = 128
    else:
        upper_h = 0
    game_h = OUTPUT_H - upper_h

    # Escalado proporcional si la fuente no es 1920x1080
    res = _resolver_resolucion_fuente(fuente, video_path, resolucion) if escalar else None
    scale = (1.0, 1.0)
    if escalar and res is not None and res != (BASE_LAYOUT_W, BASE_LAYOUT_H):
        sx = res[0] / BASE_LAYOUT_W
        sy = res[1] / BASE_LAYOUT_H
        scale = (sx, sy)
        camara = _escalar_coord(camara, sx, sy)
        kda = _escalar_coord(kda, sx, sy)
        gameplay = _escalar_coord(gameplay, sx, sy)

    layout = {
        "preset": nombre_preset,
        "nombre_preset": nombre_preset,
        "layout_preset": nombre_preset,
        "mostrar_camara": mostrar_camara,
        "mostrar_kda": mostrar_kda,
        "camara": camara,
        "kda": kda,
        "gameplay": gameplay,
        "upper_h": upper_h,
        "altura_superior": upper_h,
        "gameplay_y": int(upper_h),
        "game_h": game_h,
        "altura_gameplay": game_h,
        "gameplay_h": game_h,
        "gameplay_height": game_h,
        "altura_total": OUTPUT_H,
        "total_h": OUTPUT_H,
        "output_h": OUTPUT_H,
        "output_w": OUTPUT_W,
        "scale": scale,
        "escalado": scale,
        "resolucion_fuente": res,
    }
    # aliases planos para coordenadas (sin sobrescribir claves reservadas del layout)
    for pref, d in (("cam", camara), ("camara", camara), ("kda", kda), ("game", gameplay), ("gameplay", gameplay)):
        for k, v in d.items():
            key = f"{pref}_{k}"
            if key not in layout:
                layout[key] = v
    return layout


# --- Construcción blindada de filter_complex (layout vertical 1080x1920) ---

def _rect_numerico(rect):
    """Devuelve (x, y, w, h) de un rect de layout, o None si no es válido."""
    if not isinstance(rect, dict):
        return None
    try:
        x = float(rect.get("x", 0) or 0)
        y = float(rect.get("y", 0) or 0)
        w = float(rect.get("w") or rect.get("ancho") or rect.get("width") or 0)
        h = float(rect.get("h") or rect.get("alto") or rect.get("height") or 0)
    except (TypeError, ValueError):
        return None
    if w <= 0 or h <= 0:
        return None
    return x, y, w, h


def _crop_normalizado(rect, fallback, escala=(1.0, 1.0)):
    """Convierte un rect de layout (posiblemente escalado a la fuente) a crop 1920x1080.

    El filter_complex normaliza primero la entrada con ``scale=1920:1080``. Por eso
    las coordenadas deben quedar expresadas sobre esa grilla, sin importar si el
    usuario grabó en 720p, 1080p o 1440p.
    """
    valores = _rect_numerico(rect)
    if valores is None:
        return fallback
    x, y, w, h = valores
    try:
        sx, sy = escala or (1.0, 1.0)
        sx = float(sx) or 1.0
        sy = float(sy) or 1.0
    except (TypeError, ValueError):
        sx = sy = 1.0
    if sx <= 0 or sy <= 0:
        sx = sy = 1.0
    x, y, w, h = x / sx, y / sy, w / sx, h / sy
    x = max(0, min(BASE_LAYOUT_W - 1, int(round(x))))
    y = max(0, min(BASE_LAYOUT_H - 1, int(round(y))))
    w = max(1, min(BASE_LAYOUT_W - x, int(round(w))))
    h = max(1, min(BASE_LAYOUT_H - y, int(round(h))))
    return f"{w}:{h}:{x}:{y}"


def _crop_constante(nombre, default):
    try:
        return str(globals().get(nombre) or default)
    except Exception:
        return default


def construir_filtro_layout(*a, layout=None, ass_path=None, crop_x_expr=None, **kw):
    """Construye un filter_complex robusto para el layout vertical 1080x1920.

    Puntos clave:
    * Normaliza la entrada a 1920x1080 (LANCZOS) antes de cualquier ``crop``, así
      funciona con VODs en 720p/1080p/1440p.
    * Calcula dinámicamente las salidas de ``split`` según las capas activas.
    * Nunca declara etiquetas como ``[kda_src]`` si la capa no está conectada.
    * Acepta la firma histórica ``filtro_ffmpeg(mostrar_camara, mostrar_kda, ...)``.
    """
    # Firma histórica posicional: (mostrar_camara, mostrar_kda, ...)
    if layout is None and len(a) >= 2 and isinstance(a[0], bool) and isinstance(a[1], bool):
        mostrar_camara_pos = bool(a[0])
        mostrar_kda_pos = bool(a[1])
        layout = {
            "mostrar_camara": mostrar_camara_pos,
            "mostrar_kda": mostrar_kda_pos,
            "upper_h": UPPER_H if mostrar_camara_pos else (128 if mostrar_kda_pos else 0),
        }
    if not isinstance(layout, dict):
        try:
            cfg = kw.get("config") if isinstance(kw.get("config"), dict) else {}
            layout = obtener_layout_activo(cfg)
        except Exception:
            layout = {}

    mostrar_camara = bool(layout.get("mostrar_camara", False))
    mostrar_kda = bool(layout.get("mostrar_kda", False))
    if kw.get("mostrar_camara") is not None:
        mostrar_camara = bool(kw.get("mostrar_camara"))
    if kw.get("mostrar_kda") is not None:
        mostrar_kda = bool(kw.get("mostrar_kda"))

    if mostrar_camara:
        upper_h = int(UPPER_H)
    elif mostrar_kda:
        upper_h = 128
    else:
        upper_h = 0
    if mostrar_camara or mostrar_kda:
        try:
            upper_h_layout = int(layout.get("upper_h") or layout.get("altura_superior") or 0)
            if upper_h_layout > 0:
                upper_h = upper_h_layout
        except (TypeError, ValueError):
            pass
    upper_h = max(0, min(OUTPUT_H - 1, upper_h))

    escala = layout.get("escalado") or layout.get("scale") or (1.0, 1.0)
    cam_crop = _crop_normalizado(layout.get("camara"),
                                 _crop_constante("CAM_CROP", "471:277:2:795"), escala)
    kda_crop = _crop_normalizado(layout.get("kda"),
                                 _crop_constante("KDA_CROP", "372:22:1535:4"), escala)
    stat_crop = _crop_constante("STAT_CROP", "390:76:1530:691")
    game_crop = _crop_constante("GAME_CROP", "1728:972:96:50")

    # Capas que realmente necesitan una copia de la entrada normalizada.
    nombre_preset_low = str(layout.get("layout_preset") or layout.get("preset") or "").lower()
    mostrar_stat = bool(layout.get("mostrar_stat", "soloboom" in nombre_preset_low))
    fuentes = ["game"]
    if upper_h > 0:
        fuentes.insert(0, "bg")
    if mostrar_camara:
        fuentes.append("cam")
        if mostrar_stat:
            fuentes.append("stat")
    if mostrar_kda:
        fuentes.append("kda")

    partes = ["[0:v]scale=1920:1080:flags=lanczos,setsar=1[base]"]
    if len(fuentes) > 1:
        etiquetas = "".join(f"[{nombre}_src]" for nombre in fuentes)
        partes.append(f"[base]split={len(fuentes)}{etiquetas}")
    else:
        # Una sola salida: no hace falta split (y split=1 no aporta nada).
        partes.append("[base]null[game_src]")

    if upper_h > 0:
        partes.append(
            f"[bg_src]scale=270:160:force_original_aspect_ratio=increase:flags=fast_bilinear,"
            f"crop=270:160,boxblur=8:2,scale=1080:{upper_h}:flags=fast_bilinear[upper_bg]"
        )
        actual = "upper_bg"
        if mostrar_camara:
            partes.append(f"[cam_src]crop={cam_crop},scale=680:-1[cam_scaled]")
            partes.append(f"[{actual}][cam_scaled]overlay=(W-w)/2:24[cam_block]")
            actual = "cam_block"
            if mostrar_stat:
                partes.append(f"[stat_src]crop={stat_crop},scale=620:-1[stat_scaled]")
                partes.append(f"[{actual}][stat_scaled]overlay=(W-w)/2:448[stat_block]")
                actual = "stat_block"
        if mostrar_kda:
            kda_y = (575 if mostrar_stat else 460) if mostrar_camara else 24
            partes.append(f"[kda_src]crop={kda_crop},scale=620:-1[kda_scaled]")
            partes.append(f"[{actual}][kda_scaled]overlay=(W-w)/2:{kda_y}[hud_block]")
            actual = "hud_block"

    altura_game = OUTPUT_H - upper_h
    if altura_game <= 0:
        altura_game = OUTPUT_H
    expr_limpia = str(crop_x_expr).strip().replace("'", "") if crop_x_expr else ""
    if expr_limpia:
        ancho_v = 820
        alto_v = int(globals().get("GAME_H", 972))
        try:
            import radar_camara as _rc
            ancho_v = int(getattr(_rc, "ANCHO_VENTANA", 820))
        except Exception:
            pass
        partes.append(
            f"[game_src]crop={game_crop},"
            f"crop={ancho_v}:{alto_v}:'{expr_limpia}':0,"
            f"scale=1080:{altura_game}:force_original_aspect_ratio=increase,"
            f"crop=1080:{altura_game}[game_block]"
        )
    else:
        partes.append(
            f"[game_src]crop={game_crop},"
            f"scale=1080:{altura_game}:force_original_aspect_ratio=increase,"
            f"crop=1080:{altura_game}[game_block]"
        )
    if upper_h > 0:
        partes.append(f"[{actual}][game_block]vstack=inputs=2[vtmp]")
        partes.append("[vtmp]scale=1080:1920[vout]")
    else:
        partes.append("[game_block]scale=1080:1920[vout]")

    return ";".join(partes) + ";"


# aliases para consumidores/tests
filtro_ffmpeg_layout = construir_filtro_layout
generar_filtro_layout = construir_filtro_layout
filtro_layout = construir_filtro_layout
construir_filtro_ffmpeg = construir_filtro_layout
filtro_ffmpeg = construir_filtro_layout


# --- Ventana del clip alrededor de la jugada (pre = antes del evento, post = después) ---
# Son el fallback: si la visión está disponible, ella elige el corte exacto (ver CORTE_VISION).
CLIP_PREROLL_S = 8.0
CLIP_POSTROLL_S = 5.0

# --- Corte variable decidido por visión ---
# En vez de recortar siempre 6 s antes / 5 s después del evento, se le muestran a la IA capturas de una
# ventana amplia (por defecto 20 s antes y 20 s después) y elige dónde arrancar y terminar: que se entienda
# cómo llegó a la jugada y que no se corte la frase/reacción del streamer. Si no hay visión, se usa el
# pre-roll/post-roll de arriba. CORTE_VISION=0 lo apaga y vuelve al corte fijo.
CORTE_VISION = os.environ.get("CORTE_VISION", "1") == "1"
CORTE_VISION_ANTES_S = float(os.environ.get("CORTE_VISION_ANTES_S", "20"))
CORTE_VISION_DESPUES_S = float(os.environ.get("CORTE_VISION_DESPUES_S", "20"))
CORTE_VISION_CUADROS = int(os.environ.get("CORTE_VISION_CUADROS", "14"))   # capturas de la tira
CORTE_VISION_ANCHO = int(os.environ.get("CORTE_VISION_ANCHO", "360"))      # ancho de cada captura
CORTE_VISION_MIN_S = float(os.environ.get("CORTE_VISION_MIN_S", "20"))      # duración mínima del clip
DURACION_MIN = 20
DURACION_MAX = 38
DURACION_TOPE = 45
DURACION_TOPE_MANUAL = 45.0
DURACION_TOPE_AUTO = 28.0
TOP_N_CLIPS = 0


def resolver_preset_ab(cfg=None, fecha=None, log=True):
    """Resuelve el preset según ab_layout. Devuelve (nombre_preset, variante)."""
    if not isinstance(cfg, dict):
        cfg = {}
    ab = cfg.get("ab_layout", "off")
    if ab == "alternar_por_dia":
        if fecha is None:
            fecha = datetime.now().date()
        try:
            dia = fecha.day if hasattr(fecha, "day") else int(str(fecha)[8:10])
        except Exception:
            dia = datetime.now().day
        if dia % 2 == 0:
            variante = "v2"
            preset = "Clásico LoL v2 (Gameplay 69%)"
        else:
            variante = "v1"
            preset = "Clásico LoL v1"
        if log:
            print(f"[A/B] variante={variante} preset={preset} fecha={fecha}")
        return preset, variante
    preset = cfg.get("layout_preset") or cfg.get("preset") or "Clásico LoL v2 (Gameplay 69%)"
    variante = "v2" if "v2" in str(preset) else "v1"
    return preset, variante
MAX_PUBLICACIONES_DIA = 2
QUEMAR_GANCHO_VIDEO = True
QUEMAR_CTA_CIERRE = True
AB_LAYOUT = "off"
PRE_ROLL = 8.0
POST_ROLL = 5.0
MODO_MARGEN_MANUAL = True


def construir_comando_ffmpeg_overlays(video_entrada, salida, hook_png=None, cta_png=None, duracion=10.0, quemar_gancho=True, quemar_cta=True, ffmpeg_bin="ffmpeg"):
    """Construye comando FFmpeg con overlays encadenados (sin ejecutar)."""
    try:
        dur = float(duracion)
    except Exception:
        dur = 10.0
    T = round(dur - 2.2, 2)
    D = round(dur, 2)
    cmd = [str(ffmpeg_bin), "-y", "-i", str(video_entrada)]
    inputs = []
    if quemar_gancho and hook_png:
        cmd += ["-i", str(hook_png)]
        inputs.append("hook")
    if quemar_cta and cta_png:
        cmd += ["-i", str(cta_png)]
        inputs.append("cta")
    # filter complex
    parts = []
    # base label
    last = "0:v"
    idx = 1
    if quemar_gancho and hook_png:
        out_lbl = "v1" if (quemar_cta and cta_png) else "vout"
        parts.append(f"[{last}][{idx}:v]overlay=0:0:enable='between(t,0,2.5)':format=auto[{out_lbl}]")
        last = out_lbl
        idx += 1
    if quemar_cta and cta_png:
        if last == "0:v":
            parts.append(f"[0:v][{idx}:v]overlay=0:0:enable='between(t,{T:.2f},{D:.2f})':format=auto[vout]")
        else:
            parts.append(f"[{last}][{idx}:v]overlay=0:0:enable='between(t,{T:.2f},{D:.2f})':format=auto[vout]")
        last = "vout"
        idx += 1
    if not parts:
        filter_complex = "[0:v]copy[vout]"
    else:
        filter_complex = ";".join(parts)
    # ensure final label vout
    if "[vout]" not in filter_complex:
        filter_complex += ";[0:v]copy[vout]"
    cmd += [
        "-filter_complex", filter_complex,
        "-map", "[vout]",
        "-map", "0:a?",
        "-c:v", "libx264",
        "-pix_fmt", "yuv420p",
        "-c:a", "copy",
        str(salida),
    ]
    return cmd


# aliases
construir_cmd_ffmpeg_overlays = construir_comando_ffmpeg_overlays
ffmpeg_cmd_overlays = construir_comando_ffmpeg_overlays
comando_ffmpeg_overlays = construir_comando_ffmpeg_overlays

# Overlay hooks/CTA
OVERLAY_MAX_ANCHO = 740
OVERLAY_CENTRO_X = 540
OVERLAY_X_MIN = 170
OVERLAY_X_MAX = 910
OVERLAY_MAX_LINEAS = 2

_EMOJI_RE = None

def _re_emoji():
    global _EMOJI_RE
    if _EMOJI_RE is None:
        try:
            import re as _r
            _EMOJI_RE = _r.compile(
                "["
                "\U0001F000-\U0001FAFF"
                "\U00002300-\U000023FF"
                "\U000025A0-\U000027BF"
                "\U00002B00-\U00002BFF"
                "\U0000FE00-\U0000FE0F"
                "\U000E0020-\U000E007F"
                "\u200d\u20e3"
                "]+",
                flags=_r.UNICODE,
            )
        except Exception:
            _EMOJI_RE = re.compile(r"")
    return _EMOJI_RE


def _es_char_emoji_render(ch: str) -> bool:
    cp = ord(ch)
    return (
        0x1F000 <= cp <= 0x1FAFF
        or 0x2300 <= cp <= 0x23FF
        or 0x25A0 <= cp <= 0x27BF
        or 0x2B00 <= cp <= 0x2BFF
        or 0xFE00 <= cp <= 0xFE0F
        or 0xE0020 <= cp <= 0xE007F
        or cp in (0x200D, 0x20E3)
    )


def sanitizar_texto_overlay(texto):
    s = str(texto or "")
    try:
        s = _re_emoji().sub("", s)
    except Exception:
        pass
    s = "".join(ch for ch in s if not _es_char_emoji_render(ch))
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _cargar_fuente_overlay(size):
    candidatos = [
        "segoeuib.ttf",
        "Segoe UI Bold.ttf",
        "arialbd.ttf",
        "Arial Bold.ttf",
        "calibrib.ttf",
        "DejaVuSans-Bold.ttf",
        "DejaVuSans-Bold",
    ]
    for cand in candidatos:
        try:
            from PIL import ImageFont
            return ImageFont.truetype(cand, int(size))
        except Exception:
            continue
    for cand in (
        "C:/Windows/Fonts/segoeuib.ttf",
        "C:/Windows/Fonts/arialbd.ttf",
        "C:/Windows/Fonts/calibrib.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ):
        try:
            from PIL import ImageFont
            return ImageFont.truetype(cand, int(size))
        except Exception:
            continue
    try:
        from PIL import ImageFont
        return ImageFont.load_default()
    except Exception:
        return None


def _dividir_overlay(texto, font, max_ancho=OVERLAY_MAX_ANCHO, max_lineas=3):
    from PIL import Image, ImageDraw
    dummy = Image.new("RGBA", (10, 10))
    d = ImageDraw.Draw(dummy)
    palabras = str(texto or "").split()
    limite_lineas = max(1, int(max_lineas or OVERLAY_MAX_LINEAS))
    lineas = []
    actual = ""
    for idx_p, p in enumerate(palabras):
        prueba = (actual + " " + p).strip() if actual else p
        try:
            bbox = d.textbbox((0, 0), prueba, font=font)
            ancho = bbox[2] - bbox[0]
        except Exception:
            ancho = len(prueba) * 20
        if actual and ancho > max_ancho:
            if len(lineas) + 1 >= limite_lineas:
                resto = " ".join([actual] + palabras[idx_p:])
                while len(resto) > 4:
                    try:
                        bb = d.textbbox((0, 0), resto + "...", font=font)
                        w_r = bb[2] - bb[0]
                    except Exception:
                        w_r = len(resto) * 20
                    if w_r <= max_ancho or " " not in resto:
                        break
                    resto = resto.rsplit(" ", 1)[0]
                lineas.append(resto.rstrip(" .,;:-") + ("..." if idx_p < len(palabras) else ""))
                actual = ""
                break
            lineas.append(actual)
            actual = p
        else:
            actual = prueba
    if actual and len(lineas) < limite_lineas:
        lineas.append(actual)
    if not lineas:
        lineas = [str(texto or "")]
    return lineas[:limite_lineas]


def _crear_imagen_overlay_rgba(texto, gameplay_y=590, font_size=None, estilo="gancho"):
    """Construye en memoria la imagen PIL RGBA 1080x1920 del overlay (gancho superior o píldora CTA)."""
    from PIL import Image, ImageDraw

    texto_limpio = sanitizar_texto_overlay(texto)
    if not texto_limpio:
        return None

    es_cta = str(estilo or "gancho").strip().lower() in ("cta", "pildora", "inferior")
    tam_fuente = int(font_size if font_size is not None else (40 if es_cta else 44))

    w_canvas = int(globals().get("WIDTH_V", 1080))
    h_canvas = int(globals().get("HEIGHT_V", 1920))
    img = Image.new("RGBA", (w_canvas, h_canvas), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    font = _cargar_fuente_overlay(tam_fuente)
    if font is None:
        raise RuntimeError("No se pudo cargar fuente overlay")

    # Verificar soporte de glifos latinos sobre canvas auxiliar
    _dummy = Image.new("RGBA", (10, 10))
    ImageDraw.Draw(_dummy).text((0, 0), "¿¡áéíóúñÑ", font=font)

    max_ancho_texto = 760 if es_cta else 780
    lineas = _dividir_overlay(texto_limpio, font, max_ancho=max_ancho_texto, max_lineas=3)

    bboxes = []
    anchos = []
    alturas = []
    for ln in lineas:
        try:
            bb = draw.textbbox((0, 0), ln, font=font)
        except Exception:
            bb = (0, 0, len(ln) * (tam_fuente // 2), tam_fuente)
        bboxes.append(bb)
        anchos.append(max(1, bb[2] - bb[0]))
        alturas.append(max(1, bb[3] - bb[1]))

    espaciado = 10 if es_cta else 12
    alto_texto = sum(alturas) + espaciado * (len(lineas) - 1)
    ancho_max_linea = max(anchos) if anchos else 200

    if es_cta:
        # Píldora de CTA de cierre: radius ~ 36-44 px, fondo (14, 17, 24, 230), borde dorado (212, 175, 55, 240) de 3 px
        pad_x, pad_y = 46, 20
        box_w = min(w_canvas - 96, ancho_max_linea + pad_x * 2)
        box_h = alto_texto + pad_y * 2
        bx0 = (w_canvas - box_w) // 2
        y_base = int(gameplay_y) if int(gameplay_y) >= 1100 else 1540
        by0 = max(60, min(h_canvas - box_h - 210, y_base))
        radio = max(36, min(44, box_h // 2))
        fill_col = (14, 17, 24, 230)
        outline_col = (212, 175, 55, 240)
        outline_w = 3
    else:
        # Tarjeta de Gancho inicial: radius ~ 18-22 px, fondo (14, 17, 24, 225), borde sutil (255, 255, 255, 70) de 2 px
        pad_x, pad_y = 40, 24
        box_w = min(w_canvas - 96, ancho_max_linea + pad_x * 2)
        box_h = alto_texto + pad_y * 2
        bx0 = (w_canvas - box_w) // 2
        by0 = max(28, min(h_canvas - box_h - 60, int(gameplay_y) + 115))
        radio = 20
        fill_col = (14, 17, 24, 225)
        outline_col = (255, 255, 255, 70)
        outline_w = 2

    bx1 = bx0 + box_w
    by1 = by0 + box_h
    draw.rounded_rectangle(
        [bx0, by0, bx1, by1],
        radius=radio,
        fill=fill_col,
        outline=outline_col,
        width=outline_w,
    )

    y_cursor = by0 + (box_h - alto_texto) // 2
    for i, ln in enumerate(lineas):
        bb = bboxes[i]
        w_ln = anchos[i]
        h_ln = alturas[i]
        tx = (w_canvas - w_ln) // 2 - bb[0]
        ty = y_cursor - bb[1]
        draw.text(
            (tx, ty),
            ln,
            font=font,
            fill=(255, 255, 255, 255),
            stroke_width=1,
            stroke_fill=(0, 0, 0, 160),
        )
        y_cursor += h_ln + espaciado

    return img


def generar_overlay_png(texto, salida, gameplay_y=590, font_size=None, log=True, estilo="gancho", **kw):
    """Genera PNG RGBA 1080x1920 idéntico a la vista previa 9:16 (tarjeta superior o píldora CTA inferior)."""
    try:
        from PIL import Image  # noqa: F401
    except Exception as e:
        if log:
            print(f"[Overlay] PIL no disponible: {e}")
        return None
    try:
        salida = Path(salida)
        salida.parent.mkdir(parents=True, exist_ok=True)
        img = _crear_imagen_overlay_rgba(
            texto,
            gameplay_y=gameplay_y,
            font_size=font_size,
            estilo=estilo,
        )
        if img is None:
            return None
        img.save(salida, format="PNG")
        return str(salida)
    except Exception as e:
        if log:
            print(f"[Overlay] error generando overlay, se omite: {e}")
        try:
            if Path(salida).exists():
                Path(salida).unlink()
        except Exception:
            pass
        return None


def generar_portada_png(ruta_video, texto, salida_png=None, gameplay_y=None, config=None, log=True, **kw):
    """Genera el PNG 1080x1920 completo de portada (frame vertical + tarjeta de gancho 9:16)."""
    try:
        from PIL import Image
    except Exception as e:
        if log:
            print(f"[Portada] PIL no disponible: {e}")
        return None

    texto_limpio = sanitizar_texto_overlay(texto)
    if not texto_limpio:
        return None

    video = Path(ruta_video) if ruta_video is not None else None
    if salida_png is not None:
        salida = Path(salida_png)
    elif video is not None:
        if video.is_dir():
            salida = video / "portada.png"
            video = video / "video.mp4"
        elif video.name.lower() == "video.mp4":
            salida = video.parent / "portada.png"
        else:
            salida = video.with_name(f"{video.stem}_portada.png")
    else:
        return None

    if video is not None and video.is_dir():
        video = video / "video.mp4"

    try:
        salida.parent.mkdir(parents=True, exist_ok=True)
        if gameplay_y is None:
            try:
                cfg_eff = config if isinstance(config, dict) else {}
                lay = obtener_layout_activo(cfg_eff)
                gp_y = int(lay.get("gameplay_y", 590) or 590)
            except Exception:
                gp_y = 590
            gameplay_y_eff = min(gp_y, 620)
        else:
            gameplay_y_eff = min(int(gameplay_y), 620)

        overlay_rgba = _crear_imagen_overlay_rgba(
            texto_limpio,
            gameplay_y=gameplay_y_eff,
            estilo="gancho",
        )
        if overlay_rgba is None:
            return None

        w_canvas, h_canvas = overlay_rgba.size
        base_rgba = None

        if video is not None and video.exists():
            fuente_frame = video
            usando_orig = False
            try:
                orig = video.with_name(video.stem + ".orig" + video.suffix)
                if orig.exists() and orig.stat().st_size > 0:
                    fuente_frame = orig
                    usando_orig = True
            except Exception:
                fuente_frame = video

            ffmpeg_bin = str(globals().get("FFMPEG_PATH") or "ffmpeg")
            tmp_frame = salida.with_name(f"_tmp_portada_frame_{os.getpid()}_{salida.stem}.png")
            # Muestrear cerca del clímax del clip (55%, 40%, 70%) y evitar frames con el marcador TAB abierto.
            dur_vid_p = 0.0
            try:
                dur_vid_p = float(obtener_duracion_video(fuente_frame) or 0.0)
            except Exception:
                dur_vid_p = 0.0
            if dur_vid_p >= 6.0:
                seeks = (
                    f"{dur_vid_p * 0.55:.2f}",
                    f"{dur_vid_p * 0.40:.2f}",
                    f"{dur_vid_p * 0.70:.2f}",
                    "3.5",
                    "1.0",
                )
            else:
                seeks = ("1.0", "0.2", "0.0") if usando_orig else ("3.5", "1.0", "0.2", "0.0")

            def _parece_scoreboard_tab(im_rgba) -> bool:
                """Detecta si el tercio medio del gameplay está tapado por el scoreboard oscuro de TAB."""
                try:
                    iw, ih = im_rgba.size
                    zona = im_rgba.crop((int(iw * 0.08), int(ih * 0.48), int(iw * 0.92), int(ih * 0.74))).resize((96, 48)).convert("RGB")
                    pix = list(zona.getdata())
                    if not pix:
                        return False
                    oscuros = sum(1 for r, g, b in pix if r < 38 and g < 48 and b < 62)
                    return (oscuros / len(pix)) > 0.42
                except Exception:
                    return False

            try:
                mejor_fallback = None
                for t_seek in seeks:
                    try:
                        cmd = [
                            ffmpeg_bin,
                            "-y",
                            "-loglevel", "error",
                            "-ss", t_seek,
                            "-i", str(fuente_frame),
                            "-frames:v", "1",
                            "-vf", f"scale={w_canvas}:{h_canvas}:force_original_aspect_ratio=increase,crop={w_canvas}:{h_canvas}",
                            str(tmp_frame),
                        ]
                        r = subprocess.run(
                            cmd,
                            stdin=subprocess.DEVNULL,
                            capture_output=True,
                            timeout=20,
                            creationflags=SUBPROCESS_CREATIONFLAGS,
                        )
                        if r.returncode == 0 and tmp_frame.exists() and tmp_frame.stat().st_size > 0:
                            with Image.open(tmp_frame) as im_f:
                                cand_rgba = im_f.convert("RGBA").copy()
                            if mejor_fallback is None:
                                mejor_fallback = cand_rgba
                            if not _parece_scoreboard_tab(cand_rgba):
                                base_rgba = cand_rgba
                                break
                    except Exception:
                        continue
                if base_rgba is None and mejor_fallback is not None:
                    base_rgba = mejor_fallback
            finally:
                try:
                    tmp_frame.unlink(missing_ok=True)
                except Exception:
                    pass

        if base_rgba is None:
            base_rgba = Image.new("RGBA", (w_canvas, h_canvas), (14, 18, 28, 255))
        elif base_rgba.size != (w_canvas, h_canvas):
            base_rgba = base_rgba.resize((w_canvas, h_canvas), Image.LANCZOS)

        # V3: Composición en zona segura 3:4 de TikTok (y=240..1680) para que la grilla del perfil
        # nunca corte la cara arriba ni recorte mal el gameplay abajo.
        cfg_port = config if isinstance(config, dict) else {}
        usar_zona_segura = bool(cfg_port.get("portada_zona_segura_3_4", True))
        try:
            lay_port = obtener_layout_activo(cfg_port)
        except Exception:
            lay_port = {}
        mostrar_cam_port = bool(lay_port.get("mostrar_camara", cfg_port.get("mostrar_camara", True)))
        upper_h_port = int(lay_port.get("upper_h", UPPER_H) or UPPER_H)

        if usar_zona_segura and mostrar_cam_port and w_canvas == 1080 and h_canvas == 1920 and upper_h_port >= 420:
            try:
                from PIL import ImageDraw as _IDraw, ImageFilter as _IFilter, ImageOps as _IOps

                # Fondo desenfocado completo para las franjas 0..240 y 1680..1920 (fuera del 3:4)
                bg_blur = base_rgba.convert("RGB").resize((270, 480), Image.LANCZOS).filter(
                    _IFilter.GaussianBlur(radius=8)
                ).resize((w_canvas, h_canvas), Image.LANCZOS).convert("RGBA")
                oscuro = Image.new("RGBA", (w_canvas, h_canvas), (8, 12, 20, 110))
                lienzo = Image.alpha_composite(bg_blur, oscuro)

                # 1) Bloque de cámara extraído del tercio superior del frame (x=200..880, y=24..424)
                cam_top_src = 24
                cam_bot_src = min(upper_h_port, 424)
                cam_crop_img = base_rgba.crop((200, cam_top_src, 880, cam_bot_src))
                cam_dst_w, cam_dst_h = 720, 420
                cam_resized = _IOps.fit(cam_crop_img.convert("RGB"), (cam_dst_w, cam_dst_h), method=Image.LANCZOS).convert("RGBA")
                cam_x_dst = (w_canvas - cam_dst_w) // 2
                cam_y_dst = 252  # Arranca debajo de y=240 -> 100% visible en grilla 3:4 de TikTok

                # Marco sutil alrededor de la cámara
                draw_bg = _IDraw.Draw(lienzo)
                draw_bg.rounded_rectangle(
                    [cam_x_dst - 4, cam_y_dst - 4, cam_x_dst + cam_dst_w + 4, cam_y_dst + cam_dst_h + 4],
                    radius=16,
                    fill=(14, 17, 24, 235),
                    outline=(200, 170, 110, 210),
                    width=3,
                )
                lienzo.paste(cam_resized, (cam_x_dst, cam_y_dst), cam_resized)

                # 2) Gameplay limpio debajo de la cámara (y=684..1680 en zona segura 3:4, extendido hasta 1920)
                gp_src = base_rgba.crop((0, upper_h_port, w_canvas, h_canvas))
                gp_y_dst = cam_y_dst + cam_dst_h + 12  # y=684
                gp_h_dst = h_canvas - gp_y_dst         # 1236 px (cubre hasta 1680 y continúa hasta 1920)
                gp_fitted = _IOps.fit(gp_src.convert("RGB"), (w_canvas, gp_h_dst), method=Image.LANCZOS).convert("RGBA")
                lienzo.paste(gp_fitted, (0, gp_y_dst), gp_fitted)

                # Re-renderizar la tarjeta del gancho justo debajo de la cámara (zona segura 3:4, sin tapar la cara)
                ov_seguro = _crear_imagen_overlay_rgba(
                    texto_limpio,
                    gameplay_y=gp_y_dst - 16,
                    estilo="gancho",
                )
                if ov_seguro is not None:
                    overlay_rgba = ov_seguro
                base_rgba = lienzo
            except Exception as e_zs:
                if log:
                    print(f"[Portada] Aviso en composición zona segura 3:4: {e_zs}")

        comp = Image.alpha_composite(base_rgba, overlay_rgba).convert("RGB")
        comp.save(salida, format="PNG", optimize=True)

        # YouTube Data API rechaza miniaturas > 2 MB: cuantizar PNG si supera 1.95 MB
        try:
            if salida.stat().st_size > 1_950_000:
                comp_q = comp.quantize(colors=256)
                comp_q.save(salida, format="PNG", optimize=True)
        except Exception:
            pass

        return str(salida)
    except Exception as e:
        if log:
            print(f"[Portada] Error generando portada PNG: {e}")
        return None


def generar_hook_overlay_png(texto, salida, gameplay_y=590, **kw):
    kw.pop("estilo", None)
    return generar_overlay_png(texto, salida, gameplay_y=gameplay_y, estilo="gancho", **kw)


def generar_cta_overlay_png(texto, salida, gameplay_y=1540, **kw):
    kw.pop("estilo", None)
    return generar_overlay_png(texto, salida, gameplay_y=gameplay_y, estilo="cta", **kw)


# aliases
crear_overlay_png = generar_overlay_png
render_overlay_png = generar_overlay_png
generar_overlay = generar_overlay_png
hook_overlay_png = generar_hook_overlay_png
cta_overlay_png = generar_cta_overlay_png




def generar_watermark_overlay_png(plataforma, nombre, salida, gameplay_y=640, log=True):
    """Genera un PNG RGBA 1080x1920 con la marca de agua (ícono de plataforma + usuario) arriba a la derecha del gameplay."""
    try:
        from PIL import Image, ImageDraw
    except Exception as e:
        if log:
            print(f"[Watermark] PIL no disponible: {e}")
        return None
    texto = sanitizar_texto_overlay(nombre)
    if not texto:
        return None
    try:
        salida = Path(salida)
        salida.parent.mkdir(parents=True, exist_ok=True)
        w_canvas = int(globals().get("WIDTH_V", 1080))
        h_canvas = int(globals().get("HEIGHT_V", 1920))
        img = Image.new("RGBA", (w_canvas, h_canvas), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        font = _cargar_fuente_overlay(30)

        plat_str = str(plataforma or "Twitch").strip()
        icono = None
        if plat_str.lower() not in ("", "sin icono", "ninguno", "none"):
            tmp_ico = salida.with_name(f"_tmp_wm_ico_{os.getpid()}.png")
            try:
                res_ico = obtener_icono_plataforma_watermark(plat_str, tmp_ico)
                if res_ico and tmp_ico.exists():
                    with Image.open(tmp_ico) as im_i:
                        icono = im_i.convert("RGBA").resize((36, 36), Image.LANCZOS)
            except Exception:
                icono = None
            finally:
                try:
                    tmp_ico.unlink(missing_ok=True)
                except Exception:
                    pass

        try:
            bb = draw.textbbox((0, 0), texto, font=font)
            tw, th = max(1, bb[2] - bb[0]), max(1, bb[3] - bb[1])
        except Exception:
            tw, th = len(texto) * 18, 30

        pad_x, pad_y = 16, 10
        gap = 10 if icono is not None else 0
        ico_w = icono.width if icono is not None else 0
        ico_h = icono.height if icono is not None else 0
        box_w = pad_x * 2 + ico_w + gap + tw
        box_h = max(ico_h, th) + pad_y * 2

        margen_x = 24
        y_top = max(20, int(gameplay_y) + 18)
        bx1 = w_canvas - margen_x
        bx0 = max(20, bx1 - box_w)
        by0 = y_top
        by1 = by0 + box_h

        draw.rounded_rectangle(
            [bx0, by0, bx1, by1],
            radius=box_h // 2,
            fill=(10, 14, 22, 175),
            outline=(255, 255, 255, 55),
            width=1,
        )

        cx = bx0 + pad_x
        if icono is not None:
            iy = by0 + (box_h - ico_h) // 2
            img.paste(icono, (cx, iy), icono)
            cx += ico_w + gap

        ty = by0 + (box_h - th) // 2 - (bb[1] if 'bb' in locals() else 0)
        draw.text(
            (cx, ty),
            texto,
            font=font,
            fill=(255, 255, 255, 240),
            stroke_width=1,
            stroke_fill=(0, 0, 0, 180),
        )
        img.save(salida, format="PNG")
        return str(salida)
    except Exception as e:
        if log:
            print(f"[Watermark] Error generando PNG de marca de agua: {e}")
        return None
