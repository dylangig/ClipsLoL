import os
import sys
import re
import json
import subprocess
import time
from pathlib import Path
from typing import Any

from config_utils import *
from config_utils import FFPROBE_PATH, SUBPROCESS_CREATIONFLAGS, _RES_CACHE, _cargar_config_seguro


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


def _ejecutar_ffmpeg_encode_auto(
    ffmpeg_bin: str | Path,
    cmd_antes_enc: list[str],
    cmd_despues_enc: list[str],
    *,
    crf: int = 20,
    preset: str = "veryfast",
    timeout: int | None = None,
    creationflags: int | None = None,
) -> subprocess.CompletedProcess:
    """Ejecuta FFmpeg usando el encoder GPU detectado (NVENC/AMF/QSV) con fallback automático a libx264."""
    flags = SUBPROCESS_CREATIONFLAGS if creationflags is None else creationflags
    enc_det = _detectar_encoder_video(str(ffmpeg_bin))
    candidatos = [enc_det] if enc_det == "libx264" else [enc_det, "libx264"]
    ultimo_r = None
    for enc in candidatos:
        if enc == "libx264":
            enc_args = ["-c:v", "libx264", "-preset", str(preset), "-crf", str(int(crf)), "-pix_fmt", "yuv420p"]
        else:
            pix_fmt = "nv12" if enc == "h264_qsv" else "yuv420p"
            enc_args = [*_ENCODER_ARGS_MAP.get(enc, ["-c:v", enc]), "-pix_fmt", pix_fmt]
        cmd = [str(ffmpeg_bin), *cmd_antes_enc, *enc_args, *cmd_despues_enc]
        r = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=flags,
        )
        ultimo_r = r
        if r.returncode == 0:
            return r
    return ultimo_r  # type: ignore[return-value]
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
            candidatos.append(Path(__file__).resolve().parent.parent / "assets" / "logos")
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
        return Path(__file__).resolve().parent.parent / "assets" / "logos"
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
    "Valorant (Killfeed + Cámara)": _preset_base(
        True, True, (CAM_X, CAM_Y, CAM_W, CAM_H), (1460, 55, 440, 175)
    ),
    "Valorant (Solo Killfeed + Gameplay)": _preset_base(
        False, True, (CAM_X, CAM_Y, CAM_W, CAM_H), (1460, 55, 440, 175)
    ),
    "Valorant Puro (Solo Gameplay)": _preset_base(
        False, False, (CAM_X, CAM_Y, CAM_W, CAM_H), (1460, 55, 440, 175)
    ),
    "TFT (Tablero + Cámara)": _preset_base(
        True, False, (CAM_X, CAM_Y, CAM_W, CAM_H), (KDA_X, KDA_Y, KDA_W, KDA_H)
    ),
    "TFT Puro (Solo Tablero)": _preset_base(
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

    # Ajustes opcionales de cámara en salida 9:16 (retrocompatibles)
    cam_out_w = 680
    cam_blur_fondo = 8
    cam_alto_bloque_cfg = None
    kda_pos = "debajo_camara"
    if isinstance(config, dict):
        try:
            if config.get("camara_ancho_salida") is not None:
                cam_out_w = max(540, min(1080, int(round(float(config.get("camara_ancho_salida"))))))
        except (TypeError, ValueError):
            cam_out_w = 680
        try:
            if config.get("camara_blur_fondo") is not None:
                cam_blur_fondo = max(0, min(12, int(round(float(config.get("camara_blur_fondo"))))))
        except (TypeError, ValueError):
            cam_blur_fondo = 8
        try:
            raw_alt = config.get("camara_alto_bloque")
            if raw_alt is not None and int(round(float(raw_alt))) > 0:
                cam_alto_bloque_cfg = max(420, min(860, int(round(float(raw_alt)))))
        except (TypeError, ValueError):
            cam_alto_bloque_cfg = None
        _kda_pos_raw = str(config.get("kda_posicion") or "debajo_camara").strip().lower()
        if _kda_pos_raw in ("debajo_camara", "en_corte", "abajo_corte"):
            kda_pos = _kda_pos_raw

    # Alturas de salida
    if mostrar_camara and cam_alto_bloque_cfg is not None:
        upper_h = cam_alto_bloque_cfg
    elif isinstance(preset_data, dict) and preset_data.get("gameplay_y") is not None:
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
        "camara_ancho_salida": cam_out_w,
        "camara_alto_bloque": int(upper_h) if mostrar_camara else 0,
        "camara_blur_fondo": cam_blur_fondo,
        "kda_posicion": kda_pos,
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


def _escapar_ruta_ffmpeg_sub(ruta: Path) -> str:
    s = ruta.resolve().as_posix()
    s = s.replace(":", "\\:")
    s = s.replace("'", "\\'")
    return s


def construir_filtro_iconos_subtitulo(
    eventos_iconos: list[dict] | None,
    *,
    lado: str = "izq",
    tamano_px: int = 80,
    y_px: int = 640,
    margen_x: int = 72,
    etiqueta_entrada: str = "[sub_v]",
    etiqueta_salida: str = "[vout]",
) -> tuple[list[str], str]:
    """Construye inputs extra y cadena FFmpeg overlay para iconos PNG al lado del subtitulo."""
    evs = [e for e in (eventos_iconos or []) if e.get("icono_path") and Path(e["icono_path"]).is_file()]
    if not evs:
        return [], ""

    sz = max(32, min(180, int(tamano_px)))
    x_pos = int(margen_x) if str(lado).lower() != "der" else f"W-{sz + int(margen_x)}"
    y_pos = int(y_px)

    # Deduplicar inputs por icono_path para no abrir el mismo PNG decenas de veces
    rutas_unicas: list[str] = []
    idx_por_ruta: dict[str, int] = {}
    for ev in evs:
        rp = str(ev["icono_path"])
        if rp not in idx_por_ruta:
            idx_por_ruta[rp] = len(rutas_unicas) + 1  # input 0 es el video
            rutas_unicas.append(rp)

    inputs_args: list[str] = []
    for rp in rutas_unicas:
        inputs_args.extend(["-i", rp])

    # Agrupar rangos de tiempo por input de icono
    rangos_por_input: dict[int, list[tuple[float, float]]] = {}
    for ev in evs:
        idx_in = idx_por_ruta[str(ev["icono_path"])]
        ini = max(0.0, float(ev.get("inicio", 0.0)))
        fin = max(ini + 0.05, float(ev.get("fin", ini)))
        rangos_por_input.setdefault(idx_in, []).append((ini, fin))

    partes: list[str] = []
    actual = etiqueta_entrada
    orden_inputs = list(rangos_por_input.items())
    for step, (idx_in, rangos) in enumerate(orden_inputs):
        es_ultimo = step == len(orden_inputs) - 1
        out_lbl = etiqueta_salida if es_ultimo else f"[ic_v{step}]"
        ic_lbl = f"[ic_s{step}]"
        partes.append(f"[{idx_in}:v]scale={sz}:{sz}:flags=lanczos,format=rgba{ic_lbl}")
        cond = "+".join(f"between(t,{ini:.3f},{fin:.3f})" for ini, fin in rangos)
        partes.append(f"{actual}{ic_lbl}overlay=x={x_pos}:y={y_pos}:enable='{cond}':format=auto{out_lbl}")
        actual = out_lbl

    return inputs_args, ";".join(partes)


def aplicar_subtitulos_e_iconos_clip(
    video_entrada: str | Path,
    video_salida: str | Path,
    *,
    ass_path: str | Path,
    eventos_iconos: list[dict] | None = None,
    lado_icono: str = "izq",
    tamano_icono_px: int = 80,
    y_icono_px: int = 640,
    ffmpeg_bin: str = "ffmpeg",
) -> Path:
    """Quema un .ass (y opcionalmente iconos PNG de campeon) sobre un clip vertical."""
    vin = Path(video_entrada)
    vout = Path(video_salida)
    ap = Path(ass_path)
    if not vin.is_file():
        raise FileNotFoundError(f"Video no encontrado: {vin}")
    if not ap.is_file():
        raise FileNotFoundError(f"Archivo ASS no encontrado: {ap}")

    vout.parent.mkdir(parents=True, exist_ok=True)
    sub_esc = _escapar_ruta_ffmpeg_sub(ap)
    inputs_ic, filtro_ic = construir_filtro_iconos_subtitulo(
        eventos_iconos,
        lado=lado_icono,
        tamano_px=tamano_icono_px,
        y_px=y_icono_px,
        etiqueta_entrada="[sub_v]",
        etiqueta_salida="[vout]",
    )
    if filtro_ic:
        fc = f"[0:v]subtitles='{sub_esc}'[sub_v];{filtro_ic}"
    else:
        fc = f"[0:v]subtitles='{sub_esc}'[vout]"

    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if os.name == "nt" else 0
    r = _ejecutar_ffmpeg_encode_auto(
        ffmpeg_bin,
        [
            "-y",
            "-i",
            str(vin),
            *inputs_ic,
            "-filter_complex",
            fc,
            "-map",
            "[vout]",
            "-map",
            "0:a?",
        ],
        [
            "-c:a",
            "copy",
            "-movflags",
            "+faststart",
            str(vout),
        ],
        crf=20,
        preset="veryfast",
        creationflags=creationflags,
    )
    if r.returncode != 0:
        det = (r.stderr or r.stdout or "").strip()[-500:]
        raise RuntimeError(f"FFmpeg fallo al quemar subtitulos/iconos: {det}")
    return vout


def limitar_picos_audio_clip(
    video_entrada: str | Path,
    video_salida: str | Path | None = None,
    *,
    limite_db: float = -1.5,
    ffmpeg_bin: str = "ffmpeg",
) -> Path:
    """Limita picos de audio (alimiter) sin re-codificar el video (~1s)."""
    vin = Path(video_entrada)
    if not vin.is_file():
        raise FileNotFoundError(f"Video no encontrado: {vin}")
    vout = Path(video_salida) if video_salida else vin
    reemplazar = vout.resolve() == vin.resolve()
    dest = vin.with_name(vin.stem + ".lim_tmp" + vin.suffix) if reemplazar else vout
    dest.parent.mkdir(parents=True, exist_ok=True)
    lim_lin = 10.0 ** (float(limite_db) / 20.0)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if os.name == "nt" else 0
    cmd = [
        str(ffmpeg_bin),
        "-y",
        "-i",
        str(vin),
        "-c:v",
        "copy",
        "-af",
        f"alimiter=limit={lim_lin:.4f}:level=false",
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-movflags",
        "+faststart",
        str(dest),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=flags)
    if r.returncode != 0 or not dest.is_file() or dest.stat().st_size == 0:
        dest.unlink(missing_ok=True)
        raise RuntimeError(f"FFmpeg no pudo limitar picos: {(r.stderr or r.stdout or '')[-300:]}")
    if reemplazar:
        import gc as _gc
        last_err = None
        for i in range(8):
            try:
                os.replace(dest, vout)
                last_err = None
                break
            except OSError as ex:
                last_err = ex
                _gc.collect()
                time.sleep(0.3 if i < 4 else 0.5)
        if last_err is not None:
            dest.unlink(missing_ok=True)
            raise last_err
    return vout


def quemar_warning_volumen_clip(
    video_entrada: str | Path,
    video_salida: str | Path,
    *,
    inicio_s: float = 0.0,
    duracion_s: float = 1.6,
    texto: str = "BAJA EL VOLUMEN",
    ffmpeg_bin: str = "ffmpeg",
) -> Path:
    """Quema un cartelito comico de advertencia de volumen (estilo marca #C8AA6E)."""
    vin = Path(video_entrada)
    vout = Path(video_salida)
    if not vin.is_file():
        raise FileNotFoundError(f"Video no encontrado: {vin}")
    vout.parent.mkdir(parents=True, exist_ok=True)
    tmp_png = Path(tempfile.gettempdir()) / f"clipslol_volwarn_{os.getpid()}.png"
    try:
        from PIL import Image, ImageDraw, ImageFont
        try:
            fnt = ImageFont.truetype("C:/Windows/Fonts/segoeuib.ttf", 38)
        except Exception:
            fnt = ImageFont.load_default()
        dummy = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
        txt_full = f"⚠  {texto.upper().strip()}"
        bb = dummy.textbbox((0, 0), txt_full, font=fnt)
        tw, th = bb[2] - bb[0], bb[3] - bb[1]
        pw, ph = tw + 56, th + 30
        img = Image.new("RGBA", (pw, ph), (0, 0, 0, 0))
        d = ImageDraw.Draw(img, "RGBA")
        d.rounded_rectangle((0, 0, pw - 1, ph - 1), radius=ph // 2, fill=(14, 16, 24, 226), outline=(200, 170, 110, 235), width=4)
        d.text(((pw - tw) // 2 - bb[0], (ph - th) // 2 - bb[1]), txt_full, font=fnt, fill=(255, 220, 120, 255))
        img.save(tmp_png, format="PNG")

        ini = max(0.0, float(inicio_s))
        dur_w = max(0.8, float(duracion_s))
        fin = ini + dur_w
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if os.name == "nt" else 0
        fc = (
            f"[1:v]format=rgba,fade=t=in:st={ini:.2f}:d=0.10:alpha=1,"
            f"fade=t=out:st={max(ini, fin - 0.15):.2f}:d=0.15:alpha=1[warn];"
            f"[0:v][warn]overlay=x=(W-w)/2:y=1180-h/2:eof_action=pass:enable='between(t,{ini:.2f},{fin:.2f})':format=auto[vout]"
        )
        r = _ejecutar_ffmpeg_encode_auto(
            ffmpeg_bin,
            [
                "-y", "-i", str(vin),
                "-itsoffset", f"{ini:.2f}", "-loop", "1", "-t", f"{dur_w + 0.15:.2f}", "-i", str(tmp_png),
                "-filter_complex", fc, "-map", "[vout]", "-map", "0:a?",
            ],
            [
                "-c:a", "copy", "-movflags", "+faststart", str(vout),
            ],
            crf=20,
            preset="veryfast",
            creationflags=flags,
        )
        if r.returncode != 0:
            raise RuntimeError(f"FFmpeg no pudo quemar warning de volumen: {(r.stderr or r.stdout or '')[-300:]}")
        return vout
    finally:
        tmp_png.unlink(missing_ok=True)


def aplicar_burbujas_subtitulo_clip(
    video_entrada: str | Path,
    video_salida: str | Path,
    *,
    burbujas: list[dict],
    y_centro_px: int = 1340,
    fade_in_s: float = 0.09,
    fade_out_s: float = 0.12,
    ffmpeg_bin: str = "ffmpeg",
    barra_progreso: bool | None = None,
    color_barra: str | None = None,
) -> Path:
    """Superpone burbujas PNG (texto + avatar circular) con fade sutil de entrada/salida."""
    vin = Path(video_entrada)
    vout = Path(video_salida)
    if not vin.is_file():
        raise FileNotFoundError(f"Video no encontrado: {vin}")
    items = [b for b in (burbujas or []) if b.get("png_path") and Path(b["png_path"]).is_file()]
    if not items:
        raise ValueError("No hay burbujas PNG validas para superponer.")

    vout.parent.mkdir(parents=True, exist_ok=True)
    # Ordenar y recortar solapamientos entre burbujas consecutivas para que los fades nunca se superpongan.
    items_norm: list[dict[str, Any]] = []
    for b in sorted(items, key=lambda x: float(x.get("inicio", 0.0))):
        ini = max(0.0, float(b.get("inicio", 0.0)))
        fin = max(ini + 0.25, float(b.get("fin", ini)))
        items_norm.append({**b, "inicio": ini, "fin": fin})
    for i in range(len(items_norm) - 1):
        prox_ini = float(items_norm[i + 1]["inicio"])
        fin_clamp = prox_ini - 0.04
        if items_norm[i]["fin"] > fin_clamp:
            items_norm[i]["fin"] = max(items_norm[i]["inicio"] + 0.20, fin_clamp)

    est_activo_b = obtener_estilo_texto_activo()
    usar_barra = bool(est_activo_b.get("barra_progreso", False)) if barra_progreso is None else bool(barra_progreso)
    col_barra = str(color_barra or est_activo_b.get("color_acento") or "#C8AA6E")

    inputs_args: list[str] = []
    partes: list[str] = []
    actual = "[0:v]"
    for idx, b in enumerate(items_norm, start=1):
        ini = float(b["inicio"])
        fin = float(b["fin"])
        dur_b = fin - ini
        dur_in = min(float(fade_in_s), dur_b * 0.35)
        dur_out = min(float(fade_out_s), dur_b * 0.35)
        st_out = max(ini, fin - dur_out)
        inputs_args.extend(["-itsoffset", f"{ini:.3f}", "-loop", "1", "-t", f"{dur_b + 0.15:.3f}", "-i", str(b["png_path"])])
        bf_lbl = f"[bf_{idx}]"
        es_ultimo = (idx == len(items_norm))
        out_lbl = ("[vb_pre]" if usar_barra else "[vout]") if es_ultimo else f"[bv_{idx}]"
        partes.append(
            f"[{idx}:v]format=rgba,"
            f"fade=t=in:st={ini:.3f}:d={dur_in:.3f}:alpha=1,"
            f"fade=t=out:st={st_out:.3f}:d={dur_out:.3f}:alpha=1{bf_lbl}"
        )
        partes.append(
            f"{actual}{bf_lbl}overlay=x=(W-w)/2:y={int(y_centro_px)}-h/2:"
            f"eof_action=pass:enable='between(t,{ini:.3f},{fin:.3f})':format=auto{out_lbl}"
        )
        actual = out_lbl

    if usar_barra:
        dur_v_b = 0.0
        try:
            dur_v_b = float(obtener_duracion_video(vin) or 0.0)
        except Exception:
            dur_v_b = 0.0
        if dur_v_b <= 0.5:
            dur_v_b = max((float(x["fin"]) for x in items_norm), default=15.0)
        partes.append(f"{actual}{construir_filtro_barra_progreso(dur_v_b, col_barra)}[vout]")

    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if os.name == "nt" else 0
    r = _ejecutar_ffmpeg_encode_auto(
        ffmpeg_bin,
        [
            "-y",
            "-i",
            str(vin),
            *inputs_args,
            "-filter_complex",
            ";".join(partes),
            "-map",
            "[vout]",
            "-map",
            "0:a?",
        ],
        [
            "-c:a",
            "copy",
            "-movflags",
            "+faststart",
            str(vout),
        ],
        crf=20,
        preset="veryfast",
        creationflags=creationflags,
    )
    if r.returncode != 0:
        det = (r.stderr or r.stdout or "").strip()[-500:]
        raise RuntimeError(f"FFmpeg fallo al superponer burbujas de subtitulo: {det}")
    return vout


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

    cam_out_w = 680
    try:
        if layout.get("camara_ancho_salida") is not None:
            cam_out_w = max(540, min(1080, int(round(float(layout.get("camara_ancho_salida"))))))
    except (TypeError, ValueError):
        cam_out_w = 680
    cam_blur_raw = layout.get("camara_blur_fondo")
    try:
        cam_blur = 8 if cam_blur_raw is None else max(0, min(12, int(round(float(cam_blur_raw)))))
    except (TypeError, ValueError):
        cam_blur = 8
    _kda_pos_raw = str(layout.get("kda_posicion") or "debajo_camara").strip().lower()
    kda_pos = _kda_pos_raw if _kda_pos_raw in ("debajo_camara", "en_corte", "abajo_corte") else "debajo_camara"
    kda_sobre_vstack = bool(mostrar_camara and mostrar_kda and kda_pos in ("en_corte", "abajo_corte"))
    kda_en_upper = bool(mostrar_kda and not kda_sobre_vstack)

    if upper_h > 0:
        if cam_blur > 0:
            partes.append(
                f"[bg_src]scale=270:160:force_original_aspect_ratio=increase:flags=fast_bilinear,"
                f"crop=270:160,boxblur={cam_blur}:2,scale=1080:{upper_h}:flags=fast_bilinear,setsar=1[upper_bg]"
            )
        else:
            partes.append(
                f"[bg_src]scale=1080:{upper_h}:force_original_aspect_ratio=increase:flags=fast_bilinear,"
                f"crop=1080:{upper_h},eq=brightness=-0.38:saturation=0.45,setsar=1[upper_bg]"
            )
        actual = "upper_bg"
        if mostrar_camara:
            if cam_out_w >= 1060:
                partes.append(
                    f"[cam_src]crop={cam_crop},scale=1080:{upper_h}:force_original_aspect_ratio=increase,"
                    f"crop=1080:{upper_h},setsar=1[cam_scaled]"
                )
                partes.append(f"[{actual}][cam_scaled]overlay=0:0[cam_block]")
            elif cam_out_w == 680 and upper_h == int(UPPER_H):
                partes.append(f"[cam_src]crop={cam_crop},scale=680:-1[cam_scaled]")
                partes.append(f"[{actual}][cam_scaled]overlay=(W-w)/2:24[cam_block]")
            else:
                reservar_kda = kda_en_upper
                cam_max_h = max(120, upper_h - (84 if reservar_kda else 24))
                y_off = 64 if reservar_kda else 0
                partes.append(
                    f"[cam_src]crop={cam_crop},scale={cam_out_w}:{cam_max_h}:force_original_aspect_ratio=decrease[cam_scaled]"
                )
                partes.append(f"[{actual}][cam_scaled]overlay=(W-w)/2:max(12\\,(H-h-{y_off})/2)[cam_block]")
            actual = "cam_block"
            if mostrar_stat:
                stat_y = min(448, max(24, upper_h - 140))
                partes.append(f"[stat_src]crop={stat_crop},scale=620:-1[stat_scaled]")
                partes.append(f"[{actual}][stat_scaled]overlay=(W-w)/2:{stat_y}[stat_block]")
                actual = "stat_block"
        if kda_en_upper:
            kda_y = (
                (min(575, max(24, upper_h - 65)) if mostrar_stat else max(20, upper_h - 58))
                if mostrar_camara
                else 24
            )
            partes.append(f"[kda_src]crop={kda_crop},scale=620:-1:flags=lanczos[kda_scaled]")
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
            f"crop=1080:{altura_game},setsar=1[game_block]"
        )
    else:
        partes.append(
            f"[game_src]crop={game_crop},"
            f"scale=1080:{altura_game}:force_original_aspect_ratio=increase,"
            f"crop=1080:{altura_game},setsar=1[game_block]"
        )
    if upper_h > 0:
        partes.append(f"[{actual}][game_block]vstack=inputs=2[vtmp]")
        if kda_sobre_vstack:
            kda_w_ff = 520 if kda_pos == "abajo_corte" else 620
            partes.append(f"[kda_src]crop={kda_crop},scale={kda_w_ff}:-1:flags=lanczos[kda_scaled]")
            kda_y_expr = f"{upper_h}-h/2" if kda_pos == "en_corte" else f"{upper_h}"
            partes.append(f"[vtmp][kda_scaled]overlay=(W-w)/2:{kda_y_expr}[vtmp_kda]")
            partes.append("[vtmp_kda]scale=1080:1920,setsar=1[vout]")
        else:
            partes.append("[vtmp]scale=1080:1920,setsar=1[vout]")
    else:
        partes.append("[game_block]scale=1080:1920,setsar=1[vout]")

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


MAX_PUBLICACIONES_DIA = 2
QUEMAR_GANCHO_VIDEO = True
QUEMAR_CTA_CIERRE = True
AB_LAYOUT = "off"
PRE_ROLL = 8.0
POST_ROLL = 5.0
MODO_MARGEN_MANUAL = False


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


FUENTES_TEXTO_CATALOGO: dict[str, tuple[str, str | None]] = {
    "sistema": ("Sistema (Segoe UI Bold)", None),
    "montserrat": ("Montserrat ExtraBold (Moderna)", "Montserrat-ExtraBold.ttf"),
    "poppins": ("Poppins ExtraBold (Redondeada)", "Poppins-ExtraBold.ttf"),
    "anton": ("Anton (Impacto Shooter)", "Anton-Regular.ttf"),
    "bebas": ("Bebas Neue (Condensada Pro)", "BebasNeue-Regular.ttf"),
    "bangers": ("Bangers (Cómic / Reacción)", "Bangers-Regular.ttf"),
    "custom": ("Personalizada (.ttf / .otf)", None),
}

ESTILOS_TARJETA_CATALOGO: dict[str, str] = {
    "clasico": "Clásico oscuro (tarjeta redondeada)",
    "blanco_clean": "Blanco limpio (estilo TikTok)",
    "oscuro_neon": "Oscuro Neón (borde color acento)",
    "sin_fondo": "Sin fondo — Contorno Pro (PNG sobre el mapa)",
    "shooter_impacto": "Shooter Impacto (mayúsculas + acento sin caja)",
}

COLORES_ACENTO_TEXTO: list[tuple[str, str]] = [
    ("#C8AA6E", "Dorado LoL"),
    ("#FACC15", "Amarillo Viral"),
    ("#FF4655", "Rojo Valorant"),
    ("#22D3EE", "Cian Neón"),
    ("#4ADE80", "Verde Neón"),
    ("#FFFFFF", "Blanco Puro"),
]


def listar_fuentes_texto() -> list[tuple[str, str]]:
    """Devuelve [(id, etiqueta), ...] de fuentes disponibles para ganchos/CTA/subtítulos."""
    return [(k, v[0]) for k, v in FUENTES_TEXTO_CATALOGO.items()]


def listar_estilos_tarjeta() -> list[tuple[str, str]]:
    """Devuelve [(id, etiqueta), ...] de estilos visuales para textos."""
    return list(ESTILOS_TARJETA_CATALOGO.items())


def normalizar_estilo_texto(raw: Any = None) -> dict[str, Any]:
    """Normaliza la configuración de estilo de texto a valores seguros."""
    d = raw if isinstance(raw, dict) else {}
    fuente = str(d.get("fuente") or "sistema").strip().lower()
    if fuente not in FUENTES_TEXTO_CATALOGO:
        fuente = "sistema"
    custom_path = str(d.get("fuente_custom_path") or "").strip()
    try:
        escala = float(d.get("escala", 1.0))
    except (TypeError, ValueError):
        escala = 1.0
    escala = round(max(0.70, min(1.40, escala)), 2)
    estilo_tarjeta = str(d.get("estilo_tarjeta") or "clasico").strip().lower()
    if estilo_tarjeta not in ESTILOS_TARJETA_CATALOGO:
        estilo_tarjeta = "clasico"
    color_acento = str(d.get("color_acento") or "#C8AA6E").strip()
    if not re.match(r"^#[0-9A-Fa-f]{6}$", color_acento):
        color_acento = "#C8AA6E"
    ritmo_sub = str(d.get("ritmo_subtitulos") or "normal").strip().lower()
    if ritmo_sub not in ("normal", "rapido"):
        ritmo_sub = "normal"
    return {
        "fuente": fuente,
        "fuente_custom_path": custom_path,
        "escala": escala,
        "estilo_tarjeta": estilo_tarjeta,
        "color_acento": color_acento.upper(),
        "ritmo_subtitulos": ritmo_sub,
        "barra_progreso": bool(d.get("barra_progreso", False)),
        "resaltar_keywords": bool(d.get("resaltar_keywords", True)),
        "micro_zoom_auto": bool(d.get("micro_zoom_auto", False)),
    }


def construir_filtro_barra_progreso(duracion_s: float, color_hex: str = "#C8AA6E") -> str:
    """Devuelve filtro FFmpeg liviano de barra de progreso 0%->100% en el borde inferior."""
    dur = max(1.0, float(duracion_s or 10.0))
    hx = str(color_hex or "#C8AA6E").strip().lstrip("#")
    if not re.match(r"^[0-9A-Fa-f]{6}$", hx):
        hx = "C8AA6E"
    return (
        f"drawbox=x=0:y=ih-12:w=iw:h=8:color=black@0.45:t=fill,"
        f"drawbox=x=0:y=ih-12:w='iw*min(1,t/{dur:.3f})':h=8:color=0x{hx}@0.95:t=fill"
    )


def construir_filtro_micro_zoom(
    momento_s: float,
    duracion_s: float,
    *,
    factor: float = 1.15,
    antes_s: float = 0.35,
    despues_s: float = 0.85,
) -> str | None:
    """Devuelve filtro FFmpeg de punch-in (micro-zoom 1.15x) sobre el momento clave del clip."""
    dur = float(duracion_s or 0.0)
    if dur < 3.0 or factor <= 1.02:
        return None
    t0 = max(0.3, float(momento_s) - float(antes_s))
    t1 = min(dur - 0.2, float(momento_s) + float(despues_s))
    if t1 - t0 < 0.4:
        return None
    f_val = max(1.05, min(1.35, float(factor)))
    return (
        f"crop=w='if(between(t,{t0:.2f},{t1:.2f}),iw/{f_val:.2f},iw)':"
        f"h='if(between(t,{t0:.2f},{t1:.2f}),ih/{f_val:.2f},ih)':"
        f"x='(iw-ow)/2':y='(ih-oh)/2',scale={int(globals().get('WIDTH_V', 1080))}:{int(globals().get('HEIGHT_V', 1920))}:flags=bilinear"
    )


def obtener_estilo_texto_activo(config: dict | None = None) -> dict[str, Any]:
    """Lee y normaliza `config['estilo_texto']` (con fallback a config.json si `config` es None)."""
    raw = None
    if isinstance(config, dict):
        raw = config.get("estilo_texto")
    if raw is None:
        try:
            cfg = _cargar_config_seguro()
            if isinstance(cfg, dict):
                raw = cfg.get("estilo_texto")
        except Exception:
            raw = None
    return normalizar_estilo_texto(raw)


def _hex_a_rgb_texto(hx: str, fallback: tuple[int, int, int] = (200, 170, 110)) -> tuple[int, int, int]:
    c = str(hx or "").strip().lstrip("#")
    if len(c) == 6:
        try:
            return (int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16))
        except ValueError:
            pass
    return fallback


def _resolver_ruta_fuente_texto(fuente_id: str, custom_path: str = "") -> str | None:
    """Resuelve la ruta real al archivo .ttf/.otf según el ID del catálogo o ruta personalizada."""
    fid = str(fuente_id or "sistema").strip().lower()
    if fid == "custom":
        cp = Path(str(custom_path or "").strip())
        if cp.is_file() and cp.suffix.lower() in (".ttf", ".otf", ".ttc"):
            return str(cp)
        return None
    meta = FUENTES_TEXTO_CATALOGO.get(fid)
    archivo = meta[1] if meta else None
    if not archivo:
        return None
    raices: list[Path] = [
        Path(__file__).resolve().parent.parent / "assets" / "fonts",
        Path(__file__).resolve().parent / "assets" / "fonts",
    ]
    try:
        raices.append(Path(BASE_DIR) / "assets" / "fonts")
        raices.append(Path(BASE_DIR) / "fuente" / "assets" / "fonts")
    except Exception:
        pass
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        raices.append(Path(meipass) / "assets" / "fonts")
        raices.append(Path(meipass) / "fuente" / "assets" / "fonts")
    for raiz in raices:
        cand = raiz / archivo
        if cand.is_file():
            return str(cand)
    return None


def _cargar_fuente_overlay(size, estilo_texto: dict | None = None):
    est = normalizar_estilo_texto(estilo_texto) if isinstance(estilo_texto, dict) else obtener_estilo_texto_activo()
    ruta_elegida = _resolver_ruta_fuente_texto(est["fuente"], est.get("fuente_custom_path", ""))
    candidatos: list[str] = []
    if ruta_elegida:
        candidatos.append(ruta_elegida)
    candidatos.extend([
        "segoeuib.ttf",
        "Segoe UI Bold.ttf",
        "arialbd.ttf",
        "Arial Bold.ttf",
        "calibrib.ttf",
        "DejaVuSans-Bold.ttf",
        "DejaVuSans-Bold",
    ])
    for cand in candidatos:
        try:
            from PIL import ImageFont
            return ImageFont.truetype(cand, max(10, int(size)))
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
            return ImageFont.truetype(cand, max(10, int(size)))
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


def _crear_imagen_overlay_rgba(texto, gameplay_y=590, font_size=None, estilo="gancho", estilo_texto: dict | None = None):
    """Construye en memoria la imagen PIL RGBA 1080x1920 del overlay (gancho superior o píldora CTA)."""
    from PIL import Image, ImageDraw

    texto_limpio = sanitizar_texto_overlay(texto)
    if not texto_limpio:
        return None

    est_txt = normalizar_estilo_texto(estilo_texto) if isinstance(estilo_texto, dict) else obtener_estilo_texto_activo()
    modo_tarjeta = est_txt["estilo_tarjeta"]
    escala = float(est_txt["escala"])
    ac_rgb = _hex_a_rgb_texto(est_txt["color_acento"], (200, 170, 110))

    if modo_tarjeta == "shooter_impacto":
        texto_limpio = texto_limpio.upper()

    es_cta = str(estilo or "gancho").strip().lower() in ("cta", "pildora", "inferior")
    base_size = int(font_size if font_size is not None else (40 if es_cta else 44))
    tam_fuente = max(22, min(84, int(round(base_size * escala))))

    w_canvas = int(globals().get("WIDTH_V", 1080))
    h_canvas = int(globals().get("HEIGHT_V", 1920))
    img = Image.new("RGBA", (w_canvas, h_canvas), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    font = _cargar_fuente_overlay(tam_fuente, estilo_texto=est_txt)
    if font is None:
        raise RuntimeError("No se pudo cargar fuente overlay")

    # Verificar soporte de glifos latinos sobre canvas auxiliar
    _dummy = Image.new("RGBA", (10, 10))
    ImageDraw.Draw(_dummy).text((0, 0), "¿¡áéíóúñÑ", font=font)

    max_ancho_texto = 820 if modo_tarjeta in ("sin_fondo", "shooter_impacto") else (760 if es_cta else 780)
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

    espaciado = max(8, int(round((10 if es_cta else 12) * escala)))
    alto_texto = sum(alturas) + espaciado * (len(lineas) - 1)
    ancho_max_linea = max(anchos) if anchos else 200

    sin_caja = modo_tarjeta in ("sin_fondo", "shooter_impacto")

    if es_cta:
        pad_x, pad_y = 46, 20
        box_w = min(w_canvas - 96, ancho_max_linea + pad_x * 2)
        box_h = alto_texto + pad_y * 2
        bx0 = (w_canvas - box_w) // 2
        y_base = int(gameplay_y) if int(gameplay_y) >= 1100 else 1540
        by0 = max(60, min(h_canvas - box_h - 210, y_base))
        radio = max(36, min(44, box_h // 2))
    else:
        pad_x, pad_y = 40, 24
        box_w = min(w_canvas - 96, ancho_max_linea + pad_x * 2)
        box_h = alto_texto + pad_y * 2
        bx0 = (w_canvas - box_w) // 2
        by0 = max(28, min(h_canvas - box_h - 60, int(gameplay_y) + 115))
        radio = 20

    bx1 = bx0 + box_w
    by1 = by0 + box_h

    if sin_caja:
        # Halo difuso muy sutil detrás del texto para mantener 100% de legibilidad sobre flashes o teamfights
        try:
            from PIL import ImageFilter
            halo = Image.new("RGBA", (w_canvas, h_canvas), (0, 0, 0, 0))
            dh = ImageDraw.Draw(halo, "RGBA")
            dh.rounded_rectangle(
                [max(0, bx0 + 16), max(0, by0 + 10), min(w_canvas, bx1 - 16), min(h_canvas, by1 - 10)],
                radius=28,
                fill=(0, 0, 0, 118),
            )
            halo = halo.filter(ImageFilter.GaussianBlur(radius=18))
            img = Image.alpha_composite(img, halo)
            draw = ImageDraw.Draw(img)
        except Exception:
            pass
    else:
        if modo_tarjeta == "blanco_clean":
            fill_col = (255, 255, 255, 242)
            outline_col = (210, 214, 224, 220) if not es_cta else (ac_rgb + (245,))
            outline_w = 3 if es_cta else 2
        elif modo_tarjeta == "oscuro_neon":
            fill_col = (10, 14, 24, 232)
            outline_col = ac_rgb + (245,)
            outline_w = 4
        else:
            # clasico
            fill_col = (14, 17, 24, 230 if es_cta else 225)
            outline_col = (212, 175, 55, 240) if es_cta else (255, 255, 255, 70)
            outline_w = 3 if es_cta else 2
        draw.rounded_rectangle(
            [bx0, by0, bx1, by1],
            radius=radio,
            fill=fill_col,
            outline=outline_col,
            width=outline_w,
        )

    if modo_tarjeta == "blanco_clean":
        text_fill = (16, 18, 26, 255)
        stroke_w = 0
        stroke_col = (0, 0, 0, 0)
    elif modo_tarjeta == "sin_fondo":
        text_fill = (255, 255, 255, 255)
        stroke_w = max(3, tam_fuente // 10)
        stroke_col = (0, 0, 0, 235)
    elif modo_tarjeta == "shooter_impacto":
        text_fill = (ac_rgb + (255,)) if not es_cta else (255, 255, 255, 255)
        stroke_w = max(4, tam_fuente // 9)
        stroke_col = (0, 0, 0, 245)
    else:
        text_fill = (255, 255, 255, 255)
        stroke_w = 1
        stroke_col = (0, 0, 0, 160)

    y_cursor = by0 + (box_h - alto_texto) // 2
    for i, ln in enumerate(lineas):
        bb = bboxes[i]
        w_ln = anchos[i]
        h_ln = alturas[i]
        tx = (w_canvas - w_ln) // 2 - bb[0]
        ty = y_cursor - bb[1]
        if sin_caja:
            draw.text(
                (tx + 3, ty + 4),
                ln,
                font=font,
                fill=(0, 0, 0, 195),
                stroke_width=stroke_w,
                stroke_fill=(0, 0, 0, 195),
            )
        draw.text(
            (tx, ty),
            ln,
            font=font,
            fill=text_fill,
            stroke_width=stroke_w,
            stroke_fill=stroke_col,
        )
        y_cursor += h_ln + espaciado

    return img


def generar_preview_estilo_texto_base64(
    estilo_texto: dict | None = None,
    *,
    texto_gancho: str = "ESTE 1v3 NO TIENE SENTIDO",
    texto_subtitulo: str = "Mirá ese CLUTCH con ONE TAP",
    watermark_preview: tuple[str, str, str] | None = None,
) -> str:
    """Genera una vista previa PNG en base64 (540x320) mostrando gancho, subtítulo y watermark en vivo."""
    import base64
    import io
    from PIL import Image, ImageDraw

    est = normalizar_estilo_texto(estilo_texto) if isinstance(estilo_texto, dict) else obtener_estilo_texto_activo()
    w, h = 540, 320
    bg = Image.new("RGBA", (w, h), (16, 24, 34, 255))
    d_bg = ImageDraw.Draw(bg, "RGBA")
    # Fondo tipo mapa/gameplay estilizado para comprobar contraste con y sin caja
    for y in range(h):
        t = y / max(1, h - 1)
        r = int(18 + 22 * t)
        g = int(34 + 30 * (1.0 - abs(t - 0.5) * 1.4))
        b = int(48 + 34 * (1.0 - t))
        d_bg.line([(0, y), (w, y)], fill=(r, g, b, 255))
    for gx in range(0, w, 45):
        d_bg.line([(gx, 0), (gx, h)], fill=(255, 255, 255, 14), width=1)
    for gy in range(0, h, 45):
        d_bg.line([(0, gy), (w, gy)], fill=(255, 255, 255, 14), width=1)
    d_bg.ellipse((150, 60, 390, 260), fill=(42, 92, 118, 65))

    # 0) Watermark de ejemplo arriba a la derecha (si se solicitó)
    if watermark_preview:
        try:
            wm_plat, wm_nom, wm_est = watermark_preview
            if str(wm_nom or "").strip():
                tmp_wm = Path(tempfile.gettempdir()) / f"clipslol_prev_wm_{os.getpid()}.png"
                try:
                    res_wm = generar_watermark_overlay_png(
                        wm_plat,
                        wm_nom,
                        tmp_wm,
                        gameplay_y=20,
                        log=False,
                        estilo_watermark=wm_est,
                        color_acento=est["color_acento"],
                    )
                    if res_wm and tmp_wm.is_file():
                        with Image.open(tmp_wm) as im_wm:
                            wm_rgba = im_wm.convert("RGBA")
                        bb_wm = wm_rgba.getbbox()
                        if bb_wm:
                            crop_wm = wm_rgba.crop(bb_wm)
                            ratio_w = min(210 / max(1, crop_wm.width), 36 / max(1, crop_wm.height), 0.58)
                            ww = max(1, int(crop_wm.width * ratio_w))
                            wh = max(1, int(crop_wm.height * ratio_w))
                            crop_wm = crop_wm.resize((ww, wh), Image.Resampling.LANCZOS)
                            bg.alpha_composite(crop_wm, (w - ww - 12, 10))
                finally:
                    tmp_wm.unlink(missing_ok=True)
        except Exception:
            pass

    # 1) Gancho arriba (escalado desde el renderer real 1080x1920)
    ov_gancho = _crear_imagen_overlay_rgba(texto_gancho, gameplay_y=200, estilo="gancho", estilo_texto=est)
    if ov_gancho is not None:
        bbox = ov_gancho.getbbox()
        if bbox:
            crop_g = ov_gancho.crop(bbox)
            ratio = min((w - 36) / max(1, crop_g.width), 108 / max(1, crop_g.height), 0.54)
            nw, nh = max(1, int(crop_g.width * ratio)), max(1, int(crop_g.height * ratio))
            crop_g = crop_g.resize((nw, nh), Image.Resampling.LANCZOS)
            bg.alpha_composite(crop_g, ((w - nw) // 2, 52 if watermark_preview else 26))

    # 2) Burbuja de subtítulo abajo (con avatar sintético de ejemplo)
    try:
        import subtitulos_ass as _sa
        tmp_av = Path(tempfile.gettempdir()) / f"clipslol_prev_av_{os.getpid()}.png"
        tmp_bub = Path(tempfile.gettempdir()) / f"clipslol_prev_bub_{os.getpid()}.png"
        try:
            av = Image.new("RGBA", (96, 96), (34, 52, 78, 255))
            da = ImageDraw.Draw(av, "RGBA")
            ac_rgb = _hex_a_rgb_texto(est["color_acento"], (200, 170, 110))
            da.ellipse((6, 6, 90, 90), fill=(26, 38, 58, 255), outline=ac_rgb + (255,), width=5)
            da.ellipse((32, 22, 64, 54), fill=ac_rgb + (235,))
            da.pieslice((18, 52, 78, 102), 180, 360, fill=ac_rgb + (215,))
            av.save(tmp_av, format="PNG")
            _sa.renderizar_burbuja_subtitulo_png(
                texto_subtitulo,
                tmp_bub,
                icono_path=tmp_av,
                color_acento=est["color_acento"],
                estilo_texto=est,
            )
            with Image.open(tmp_bub) as im_b:
                bub = im_b.convert("RGBA")
            ratio_b = min((w - 36) / max(1, bub.width), 118 / max(1, bub.height), 0.56)
            bw, bh = max(1, int(bub.width * ratio_b)), max(1, int(bub.height * ratio_b))
            bub = bub.resize((bw, bh), Image.Resampling.LANCZOS)
            bg.alpha_composite(bub, ((w - bw) // 2, h - bh - 28))
        finally:
            tmp_av.unlink(missing_ok=True)
            tmp_bub.unlink(missing_ok=True)
    except Exception:
        pass

    if est.get("barra_progreso"):
        ac_rgb_b = _hex_a_rgb_texto(est["color_acento"], (200, 170, 110))
        d_bg.rectangle((0, h - 8, w, h), fill=(0, 0, 0, 140))
        d_bg.rectangle((0, h - 8, int(w * 0.68), h), fill=ac_rgb_b + (245,))

    buf = io.BytesIO()
    bg.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def generar_overlay_png(texto, salida, gameplay_y=590, font_size=None, log=True, estilo="gancho", **kw):
    """Genera PNG RGBA 1080x1920 idéntico a la vista previa 9:16 (tarjeta superior o píldora CTA inferior)."""
    try:
        from PIL import Image  # noqa: F401
    except Exception as e:
        if log:
            print(f"[Overlay] PIL no disponible: {e}")
        return None
    try:
        try:
            from titulos_ia import normalizar_ortografia_overlay
            texto = normalizar_ortografia_overlay(texto, log=log)
        except Exception:
            pass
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


def _seleccionar_seeks_portada(
    duracion: float,
    puntos_zoom: list[float] | None = None,
    usando_orig: bool = False,
) -> tuple[str, ...]:
    """Calcula timestamps candidatos para la portada evitando tramos con zoom activo en clips _vN."""
    dur = max(0.0, float(duracion or 0.0))
    pts: list[float] = []
    for p in (puntos_zoom or []):
        try:
            v = float(p)
            if 0.0 <= v <= max(dur, v):
                pts.append(v)
        except (TypeError, ValueError):
            continue
    pts.sort()

    if dur >= 6.0:
        base_seeks = [dur * 0.55, dur * 0.40, dur * 0.70, 3.5, 1.0]
    else:
        base_seeks = [1.0, 0.2, 0.0] if usando_orig else [3.5, 1.0, 0.2, 0.0]

    if not pts or dur <= 0.2:
        return tuple(f"{max(0.0, min(dur, t)):.2f}" if dur > 0 else f"{t:.2f}" for t in base_seeks)

    ant = float(globals().get("ZOOM_EDICION_ANTES_S", 0.55))
    desp = float(globals().get("ZOOM_EDICION_DESPUES_S", 0.95))
    sal = float(globals().get("ZOOM_EDICION_SALIDA_S", 0.35))
    margen = 0.25
    ventanas_zoom = [
        (max(0.0, tk - ant - margen), min(dur, tk + desp + sal + margen))
        for tk in pts
    ]

    def _en_zoom(t_val: float) -> bool:
        return any(a <= t_val <= b for a, b in ventanas_zoom)

    t_max = max(0.0, dur - 0.15)
    candidatos: list[float] = []
    # 1) Momentos justo antes del primer zoom (setup limpio de la jugada sin recorte)
    candidatos.extend([pts[0] - ant - 0.70, pts[0] - ant - 1.50])
    # 2) Momentos estándar de clímax + puntos distribuidos fuera de zoom
    candidatos.extend(base_seeks)
    candidatos.extend([dur * 0.25, dur * 0.82, dur * 0.15, pts[-1] + desp + sal + 0.55])
    # 3) Muestreo fino cada 1.0s como red de seguridad
    t_cur = 0.5
    while t_cur <= t_max:
        candidatos.append(t_cur)
        t_cur += 1.0

    sin_zoom_limpios: list[float] = []
    sin_zoom_cualquiera: list[float] = []

    def _agregar_unico(lista: list[float], val: float) -> None:
        v = round(max(0.0, min(t_max, val)), 2)
        if all(abs(v - x) >= 0.35 for x in lista):
            lista.append(v)

    for cand in candidatos:
        if cand < 0.0 or cand > t_max:
            continue
        if _en_zoom(cand):
            continue
        # Si no hay video.orig.mp4, evitar t < 2.7s (gancho quemado) y t > dur - 2.3s (CTA quemado)
        if not usando_orig and dur >= 6.0 and (cand < 2.7 or cand > dur - 2.3):
            _agregar_unico(sin_zoom_cualquiera, cand)
        else:
            _agregar_unico(sin_zoom_limpios, cand)

    elegidos = sin_zoom_limpios + [x for x in sin_zoom_cualquiera if all(abs(x - y) >= 0.35 for y in sin_zoom_limpios)]
    if not elegidos:
        elegidos = [round(max(0.0, min(t_max, t)), 2) for t in base_seeks]
    return tuple(f"{t:.2f}" for t in elegidos[:8])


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
                    usar_orig = True
                    try:
                        d_v = float(obtener_duracion_video(video) or 0.0)
                        d_o = float(obtener_duracion_video(orig) or 0.0)
                        if d_v > 0 and d_o > 0 and abs(d_v - d_o) > 1.5:
                            usar_orig = False
                    except Exception:
                        pass
                    if usar_orig:
                        fuente_frame = orig
                        usando_orig = True
            except Exception:
                fuente_frame = video

            # Detectar puntos de zoom en metadata.json (clips _vN) para no sacar el frame en pleno zoom
            puntos_zoom_portada: list[float] = []
            try:
                jp_port = video.parent / "metadata.json"
                if jp_port.is_file():
                    meta_p = json.loads(jp_port.read_text(encoding="utf-8"))
                    if isinstance(meta_p, dict):
                        rec_p = meta_p.get("edicion_receta")
                        if isinstance(rec_p, dict):
                            fac_p = float(rec_p.get("factor_zoom") or 1.0)
                            if fac_p > 1.001:
                                raw_pts = rec_p.get("puntos_zoom_eff") or rec_p.get("puntos_zoom_orig") or []
                                if isinstance(raw_pts, list):
                                    puntos_zoom_portada = [
                                        float(t) for t in raw_pts if isinstance(t, (int, float))
                                    ]
            except Exception:
                puntos_zoom_portada = []

            ffmpeg_bin = str(globals().get("FFMPEG_PATH") or "ffmpeg")
            tmp_frame = salida.with_name(f"_tmp_portada_frame_{os.getpid()}_{salida.stem}.png")
            # Muestrear cerca del clímax del clip (evitando ventanas con zoom y el marcador TAB abierto).
            dur_vid_p = 0.0
            try:
                dur_vid_p = float(obtener_duracion_video(fuente_frame) or 0.0)
            except Exception:
                dur_vid_p = 0.0
            seeks = _seleccionar_seeks_portada(
                dur_vid_p,
                puntos_zoom=puntos_zoom_portada,
                usando_orig=usando_orig,
            )

            def _parece_scoreboard_tab(im_rgba) -> bool:
                """Detecta si el tercio medio del gameplay está tapado por el scoreboard oscuro de TAB."""
                try:
                    iw, ih = im_rgba.size
                    zona = im_rgba.crop((int(iw * 0.08), int(ih * 0.48), int(iw * 0.92), int(ih * 0.74))).resize((96, 48)).convert("RGB")
                    pix = list(zona.get_flattened_data() if hasattr(zona, "get_flattened_data") else zona.getdata())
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




ESTILOS_WATERMARK_CATALOGO: dict[str, str] = {
    "original": "Original (logo color + cápsula oscura)",
    "sin_fondo": "Sin fondo (logo color flotando)",
    "minimal_blanco": "Minimal blanco (logo blanco sin fondo)",
    "dorado": "Dorado Pro (logo dorado + cápsula)",
    "color_acento": "Color acento (logo tintado + borde)",
    "solo_texto": "Solo texto (sin logo ni fondo)",
}


def listar_estilos_watermark() -> list[tuple[str, str]]:
    """Devuelve [(id, etiqueta), ...] de estilos visuales para la marca de agua."""
    return list(ESTILOS_WATERMARK_CATALOGO.items())


def obtener_estilo_watermark_activo(config: dict | None = None) -> str:
    """Devuelve el ID del estilo de watermark activo (default 'original')."""
    raw = None
    if isinstance(config, dict):
        raw = config.get("estilo_watermark")
    if raw is None:
        try:
            cfg = _cargar_config_seguro()
            if isinstance(cfg, dict):
                raw = cfg.get("estilo_watermark")
        except Exception:
            raw = None
    val = str(raw or "original").strip().lower()
    return val if val in ESTILOS_WATERMARK_CATALOGO else "original"


def _tintar_icono_rgba(icono_rgba, rgb: tuple[int, int, int]):
    """Tinta un icono RGBA al color `rgb` preservando intacto su canal alfa."""
    from PIL import Image
    alpha = icono_rgba.getchannel("A")
    solido = Image.new("RGBA", icono_rgba.size, (int(rgb[0]), int(rgb[1]), int(rgb[2]), 255))
    solido.putalpha(alpha)
    return solido


def generar_watermark_overlay_png(
    plataforma,
    nombre,
    salida,
    gameplay_y=640,
    log=True,
    estilo_watermark: str | None = None,
    color_acento: str | None = None,
):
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
        try:
            from titulos_ia import normalizar_ortografia_overlay
            texto = normalizar_ortografia_overlay(texto, log=log)
        except Exception:
            pass
        salida = Path(salida)
        salida.parent.mkdir(parents=True, exist_ok=True)
        w_canvas = int(globals().get("WIDTH_V", 1080))
        h_canvas = int(globals().get("HEIGHT_V", 1920))
        img = Image.new("RGBA", (w_canvas, h_canvas), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        font = _cargar_fuente_overlay(30)

        est_wm = str(estilo_watermark or obtener_estilo_watermark_activo()).strip().lower()
        if est_wm not in ESTILOS_WATERMARK_CATALOGO:
            est_wm = "original"
        est_txt_cfg = obtener_estilo_texto_activo()
        ac_hex = str(color_acento or est_txt_cfg.get("color_acento") or "#C8AA6E")
        ac_rgb = _hex_a_rgb_texto(ac_hex, (200, 170, 110))

        plat_str = str(plataforma or "Twitch").strip()
        icono = None
        if est_wm != "solo_texto" and plat_str.lower() not in ("", "sin icono", "ninguno", "none"):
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

        if icono is not None:
            if est_wm == "minimal_blanco":
                icono = _tintar_icono_rgba(icono, (255, 255, 255))
            elif est_wm == "dorado":
                icono = _tintar_icono_rgba(icono, (200, 170, 110))
            elif est_wm == "color_acento":
                icono = _tintar_icono_rgba(icono, ac_rgb)

        try:
            bb = draw.textbbox((0, 0), texto, font=font)
            tw, th = max(1, bb[2] - bb[0]), max(1, bb[3] - bb[1])
        except Exception:
            tw, th = len(texto) * 18, 30

        sin_caja = est_wm in ("sin_fondo", "minimal_blanco", "solo_texto")
        pad_x = 10 if sin_caja else 16
        pad_y = 6 if sin_caja else 10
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

        if not sin_caja:
            if est_wm == "dorado":
                fill_wm = (14, 16, 24, 195)
                out_wm = (200, 170, 110, 235)
                out_w = 2
            elif est_wm == "color_acento":
                fill_wm = (10, 14, 22, 195)
                out_wm = ac_rgb + (235,)
                out_w = 2
            else:
                fill_wm = (10, 14, 22, 175)
                out_wm = (255, 255, 255, 55)
                out_w = 1
            draw.rounded_rectangle(
                [bx0, by0, bx1, by1],
                radius=box_h // 2,
                fill=fill_wm,
                outline=out_wm,
                width=out_w,
            )

        cx = bx0 + pad_x
        if icono is not None:
            iy = by0 + (box_h - ico_h) // 2
            if sin_caja:
                sombra_ico = _tintar_icono_rgba(icono, (0, 0, 0))
                img.paste(sombra_ico, (cx + 2, iy + 2), sombra_ico)
            img.paste(icono, (cx, iy), icono)
            cx += ico_w + gap

        ty = by0 + (box_h - th) // 2 - (bb[1] if 'bb' in locals() else 0)
        fill_txt_wm = (255, 230, 165, 248) if est_wm == "dorado" else (255, 255, 255, 245)
        stroke_wm = 2 if sin_caja else 1
        if sin_caja:
            draw.text((cx + 2, ty + 2), texto, font=font, fill=(0, 0, 0, 195), stroke_width=stroke_wm, stroke_fill=(0, 0, 0, 195))
        draw.text(
            (cx, ty),
            texto,
            font=font,
            fill=fill_txt_wm,
            stroke_width=stroke_wm,
            stroke_fill=(0, 0, 0, 210 if sin_caja else 180),
        )
        img.save(salida, format="PNG")
        return str(salida)
    except Exception as e:
        if log:
            print(f"[Watermark] Error generando PNG de marca de agua: {e}")
        return None


# ==================================================================
# EDICIÓN NO DESTRUCTIVA DE CLIPS (_vN): REMAPEO TEMPORAL Y ZOOM
# ==================================================================

def _normalizar_tramos_velocidad(
    duracion: float,
    tramos_velocidad: list[tuple[float, float, float]] | None,
) -> list[tuple[float, float, float]]:
    """Normaliza tramos (inicio, fin, velocidad) en segmentos contiguos no solapados sobre [0, duracion]."""
    dur = max(0.0, float(duracion or 0.0))
    if dur <= 0.0:
        return []
    limpios: list[tuple[float, float, float]] = []
    for item in sorted(tramos_velocidad or [], key=lambda x: float(x[0])):
        try:
            a, b, vel = float(item[0]), float(item[1]), float(item[2])
        except (TypeError, ValueError, IndexError):
            continue
        if vel <= 0.0:
            continue
        a = max(0.0, min(dur, a))
        b = max(0.0, min(dur, b))
        if b <= a + 1e-4:
            continue
        if limpios and a < limpios[-1][1]:
            a = limpios[-1][1]
            if b <= a + 1e-4:
                continue
        limpios.append((a, b, vel))

    segmentos: list[tuple[float, float, float]] = []
    cursor = 0.0
    for a, b, vel in limpios:
        if a > cursor + 1e-4:
            segmentos.append((cursor, a, 1.0))
        segmentos.append((a, b, vel))
        cursor = b
    if cursor < dur - 1e-4 or not segmentos:
        segmentos.append((cursor, dur, 1.0))
    return segmentos


def construir_mapeo_tiempo(
    duracion: float,
    tramos_velocidad: list[tuple[float, float, float]] | None,
):
    """Construye una función continua y monótona ``mapear(t_orig) -> t_nuevo``.

    Cada tramo es ``(inicio, fin, velocidad)`` (velocidad > 1 acelera, < 1 ralentiza).
    Los huecos fuera de los tramos se mapean a velocidad 1.0.
    """
    dur = max(0.0, float(duracion or 0.0))
    segmentos = _normalizar_tramos_velocidad(dur, tramos_velocidad)
    tabla: list[tuple[float, float, float, float, float]] = []
    out_cursor = 0.0
    for a, b, vel in segmentos:
        out_fin = out_cursor + (b - a) / vel
        tabla.append((a, b, vel, out_cursor, out_fin))
        out_cursor = out_fin
    dur_final = out_cursor

    def mapear(t_orig: float) -> float:
        t = float(t_orig)
        if t <= 0.0:
            return 0.0
        if not tabla:
            return t
        if t >= dur:
            return round(dur_final + (t - dur), 4)
        for a, b, vel, out_a, _out_b in tabla:
            if t <= b + 1e-9:
                return round(out_a + max(0.0, t - a) / vel, 4)
        return round(dur_final, 4)

    return mapear


_RE_MARCA_SRT_LINEA = re.compile(
    r"^(\d{1,2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{1,2}):(\d{2}):(\d{2})[,.](\d{3})(.*)$"
)


def remapear_srt(srt_origen: Path, srt_destino: Path, mapear_fn) -> Path:
    """Copia y reescribe los timestamps de un archivo .srt usando ``mapear_fn``."""
    src = Path(srt_origen)
    dst = Path(srt_destino)
    dst.parent.mkdir(parents=True, exist_ok=True)
    texto = src.read_text(encoding="utf-8-sig")
    lineas_out: list[str] = []
    for linea in texto.splitlines():
        m = _RE_MARCA_SRT_LINEA.match(linea.strip())
        if m:
            h1, m1, s1, ms1, h2, m2, s2, ms2, resto = m.groups()
            t1 = int(h1) * 3600 + int(m1) * 60 + int(s1) + int(ms1) / 1000.0
            t2 = int(h2) * 3600 + int(m2) * 60 + int(s2) + int(ms2) / 1000.0
            n1 = max(0.0, float(mapear_fn(t1)))
            n2 = max(n1 + 0.05, float(mapear_fn(t2)))
            lineas_out.append(f"{formato_tiempo_srt(n1)} --> {formato_tiempo_srt(n2)}{resto}")
        else:
            lineas_out.append(linea)
    dst.write_text("\n".join(lineas_out) + ("\n" if lineas_out else ""), encoding="utf-8")
    return dst


def _siguiente_carpeta_version(clip_dir: Path) -> Path:
    """Calcula la siguiente carpeta hermana no destructiva ``<base>_vN`` (n >= 2) sin encadenar _v2_v2."""
    clip_dir = Path(clip_dir)
    m = re.match(r"^(.*)_v(\d+)$", clip_dir.name)
    base_name = m.group(1) if m else clip_dir.name
    n = 2
    while True:
        cand = clip_dir.parent / f"{base_name}_v{n}"
        if not cand.exists():
            return cand
        n += 1


def _resolver_foco_zoom(foco) -> tuple[float, float]:
    """Convierte foco normalizado (fx, fy), string 'fx,fy' o nombre de ZOOM_ZONAS a (fx, fy) en [0, 1]."""
    if isinstance(foco, str):
        clave = foco.strip().lower()
        alias = ZOOM_ZONAS_ALIAS.get(clave)
        if alias and alias in ZOOM_ZONAS:
            fx, fy = ZOOM_ZONAS[alias]
            return (max(0.0, min(1.0, float(fx))), max(0.0, min(1.0, float(fy))))
        if "," in clave:
            partes = clave.split(",", 1)
            try:
                fx, fy = float(partes[0].strip()), float(partes[1].strip())
                return (max(0.0, min(1.0, fx)), max(0.0, min(1.0, fy)))
            except ValueError:
                pass
    elif isinstance(foco, (tuple, list)) and len(foco) >= 2:
        try:
            fx, fy = float(foco[0]), float(foco[1])
            return (max(0.0, min(1.0, fx)), max(0.0, min(1.0, fy)))
        except (TypeError, ValueError):
            pass
    return (0.5, 0.5)


def _resolver_parametros_zoom(intensidad) -> tuple[float, float]:
    """Devuelve (factor_zoom, mantener_s) desde ZOOM_NIVELES o un factor numérico directo."""
    if isinstance(intensidad, str):
        clave = intensidad.strip().lower()
        if clave in ZOOM_NIVELES:
            fac, mant = ZOOM_NIVELES[clave]
            return (float(fac), float(mant))
        try:
            fac_f = float(clave)
            return (max(1.0, min(2.2, fac_f)), float(ZOOM_MANTENER_S))
        except ValueError:
            pass
    elif isinstance(intensidad, (int, float)) and not isinstance(intensidad, bool):
        return (max(1.0, min(2.2, float(intensidad))), float(ZOOM_MANTENER_S))
    fac, mant = ZOOM_NIVELES.get("medio", (1.40, 1.20))
    return (float(fac), float(mant))


def _tiene_audio_video(video_path: Path) -> bool:
    """Devuelve True si el archivo contiene al menos una pista de audio."""
    try:
        r = subprocess.run(
            [
                str(FFPROBE_PATH or "ffprobe"),
                "-v", "error",
                "-select_streams", "a:0",
                "-show_entries", "stream=codec_type",
                "-of", "csv=p=0",
                str(video_path),
            ],
            capture_output=True,
            text=True,
            timeout=15,
            creationflags=SUBPROCESS_CREATIONFLAGS,
        )
        return r.returncode == 0 and bool((r.stdout or "").strip())
    except Exception:
        return False


def _construir_tramos_velocidad(
    duracion: float,
    puntos_zoom: list[float],
    acelerar_setup: bool = False,
    slowmo_impacto: bool = False,
) -> list[tuple[float, float, float]]:
    tramos: list[tuple[float, float, float]] = []
    pts = sorted(t for t in (puntos_zoom or []) if 0.0 <= float(t) <= duracion)
    if acelerar_setup and pts:
        primer_z = pts[0]
        if primer_z >= 4.5:
            tramos.append((0.0, primer_z - 2.0, 1.3))
    if slowmo_impacto and pts:
        for tk in pts:
            a = max(0.0, tk - 0.15)
            b = min(duracion, tk + 0.25)
            if b > a + 0.05:
                tramos.append((a, b, 0.5))
    return tramos


def _cadena_atempo(vel: float) -> str:
    """Construye una cadena válida de filtros atempo (cada uno en [0.5, 2.0])."""
    v = max(0.25, min(4.0, float(vel)))
    partes: list[str] = []
    while v > 2.0:
        partes.append("atempo=2.0")
        v /= 2.0
    while v < 0.5:
        partes.append("atempo=0.5")
        v /= 0.5
    partes.append(f"atempo={v:.4f}")
    return ",".join(partes)


ZOOM_EDICION_ANTES_S = 0.55
ZOOM_EDICION_ENTRADA_S = 0.22
ZOOM_EDICION_DESPUES_S = 0.95
ZOOM_EDICION_SALIDA_S = 0.35
ZOOM_MARGEN_SUP_RATIO = 0.08

PRESETS_EDICION_DEFECTO: dict[str, dict] = {
    "Zoom clásico (limpio)": {
        "intensidad": "medio",
        "pulso_impacto": False,
        "slowmo_impacto": False,
        "acelerar_setup": False,
    },
    "Impacto TikTok": {
        "intensidad": "medio",
        "pulso_impacto": True,
        "slowmo_impacto": True,
        "acelerar_setup": False,
    },
    "Ritmo rápido": {
        "intensidad": "fuerte",
        "pulso_impacto": True,
        "slowmo_impacto": False,
        "acelerar_setup": True,
    },
}


def ruta_presets_edicion(base_dir: Path | str | None = None) -> Path:
    """Devuelve la ruta del archivo independiente de presets de edición (App/presets_edicion.json)."""
    base = Path(base_dir) if base_dir is not None else BASE_DIR
    return base / "presets_edicion.json"


def cargar_presets_edicion(base_dir: Path | str | None = None) -> dict[str, dict]:
    """Lee presets de edición desde ``presets_edicion.json`` (con los 3 defaults si no existe)."""
    presets: dict[str, dict] = {k: dict(v) for k, v in PRESETS_EDICION_DEFECTO.items()}
    ruta = ruta_presets_edicion(base_dir)
    if ruta.is_file():
        try:
            raw = json.loads(ruta.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                for nombre, vals in raw.items():
                    if isinstance(nombre, str) and nombre.strip() and isinstance(vals, dict):
                        presets[nombre.strip()] = {
                            "intensidad": str(vals.get("intensidad", "medio")).strip().lower() or "medio",
                            "pulso_impacto": bool(vals.get("pulso_impacto", False)),
                            "slowmo_impacto": bool(vals.get("slowmo_impacto", False)),
                            "acelerar_setup": bool(vals.get("acelerar_setup", False)),
                        }
        except Exception:
            pass
    return presets


def guardar_preset_edicion(
    nombre: str,
    valores: dict,
    base_dir: Path | str | None = None,
) -> dict[str, dict]:
    """Guarda un preset de edición en ``presets_edicion.json`` (NUNCA modifica config.json)."""
    nombre_limpio = str(nombre or "").strip()
    if not nombre_limpio:
        raise ValueError("El nombre del preset no puede estar vacío.")
    presets = cargar_presets_edicion(base_dir)
    presets[nombre_limpio] = {
        "intensidad": str((valores or {}).get("intensidad", "medio")).strip().lower() or "medio",
        "pulso_impacto": bool((valores or {}).get("pulso_impacto", False)),
        "slowmo_impacto": bool((valores or {}).get("slowmo_impacto", False)),
        "acelerar_setup": bool((valores or {}).get("acelerar_setup", False)),
    }
    ruta = ruta_presets_edicion(base_dir)
    ruta.parent.mkdir(parents=True, exist_ok=True)
    ruta.write_text(json.dumps(presets, indent=2, ensure_ascii=False), encoding="utf-8")
    return presets


def nombre_base_familia_clip(nombre: str) -> tuple[str, int]:
    """Extrae ``(nombre_base, numero_version)`` de un nombre de carpeta de clip (original = 1)."""
    m = re.match(r"^(.*)_v(\d+)$", str(nombre or ""))
    if m:
        return m.group(1), max(2, int(m.group(2)))
    return str(nombre or ""), 1


def listar_variantes_familia_clip(clip_dir: Path | str) -> list[Path]:
    """Lista todas las variantes hermanas (original + _v2/_v3...) de una misma familia en clip_dir.parent."""
    carpeta = Path(clip_dir)
    padre = carpeta.parent
    if not padre.is_dir():
        return [carpeta] if carpeta.is_dir() else []

    base_ref, _ = nombre_base_familia_clip(carpeta.name)
    meta_ref = carpeta / "metadata.json"
    if meta_ref.is_file():
        try:
            d_ref = json.loads(meta_ref.read_text(encoding="utf-8"))
            if isinstance(d_ref, dict) and d_ref.get("clip_origen"):
                base_ref, _ = nombre_base_familia_clip(str(d_ref["clip_origen"]))
        except Exception:
            pass

    variantes: list[tuple[int, str, Path]] = []
    for cand in padre.iterdir():
        if not cand.is_dir() or cand.name.startswith("_"):
            continue
        base_c, ver_c = nombre_base_familia_clip(cand.name)
        es_familia = (base_c == base_ref)
        if not es_familia:
            jp = cand / "metadata.json"
            if jp.is_file():
                try:
                    d_c = json.loads(jp.read_text(encoding="utf-8"))
                    if isinstance(d_c, dict) and d_c.get("clip_origen"):
                        orig_base, _ = nombre_base_familia_clip(str(d_c["clip_origen"]))
                        if orig_base == base_ref:
                            es_familia = True
                except Exception:
                    pass
        if es_familia:
            variantes.append((ver_c, cand.name, cand))

    variantes.sort(key=lambda x: (x[0], x[1]))
    return [p for _, _, p in variantes]


def quedarse_con_version_clip(clip_dir: Path | str) -> list[Path]:
    """Mueve todas las demás variantes hermanas de ``clip_dir`` a ``_descartados/`` conservando ``clip_dir``."""
    carpeta = Path(clip_dir)
    variantes = listar_variantes_familia_clip(carpeta)
    try:
        ref_res = carpeta.resolve()
    except OSError:
        ref_res = carpeta
    otras = []
    for v in variantes:
        try:
            if v.resolve() != ref_res:
                otras.append(v)
        except OSError:
            if v != carpeta:
                otras.append(v)
    if not otras:
        return []
    desc_dir = carpeta.parent / "_descartados"
    desc_dir.mkdir(parents=True, exist_ok=True)
    movidas: list[Path] = []
    for v in otras:
        if not v.exists():
            continue
        dest = desc_dir / v.name
        n = 1
        while dest.exists():
            dest = desc_dir / f"{v.name}_{n}"
            n += 1
        try:
            shutil.move(str(v), str(dest))
            movidas.append(dest)
        except OSError:
            continue
    return movidas


def _resolver_inyectar_overlays_clip():
    """Resuelve ``inyectar_overlays_clip`` desde render_graficos o main sin ciclos rígidos ni NameError."""
    fn = globals().get("inyectar_overlays_clip")
    if callable(fn):
        return fn
    mod_main = sys.modules.get("main")
    if mod_main is None:
        try:
            import main as mod_main
        except Exception:
            mod_main = None
    if mod_main is not None:
        fn = getattr(mod_main, "inyectar_overlays_clip", None)
        if callable(fn):
            return fn
    return None


def _normalizar_puntos_zoom_con_foco(
    puntos_zoom,
    foco_default: tuple[float, float],
    duracion: float | None = None,
) -> list[tuple[float, float, float]]:
    """Normaliza puntos de zoom a lista ordenada ``[(t, fx, fy), ...]``.

    Acepta floats simples, tuplas ``(t, fx, fy)`` o dicts ``{"t": ..., "fx": ..., "fy": ...}``.
    """
    fx_def, fy_def = foco_default
    out: list[tuple[float, float, float]] = []
    for item in (puntos_zoom or []):
        t_val = None
        fx_v, fy_v = fx_def, fy_def
        if isinstance(item, dict):
            try:
                t_val = float(item.get("t", item.get("tiempo", item.get("sec"))))
                if "foco" in item:
                    fx_v, fy_v = _resolver_foco_zoom(item["foco"])
                else:
                    fx_v = float(item.get("fx", fx_def))
                    fy_v = float(item.get("fy", fy_def))
            except (TypeError, ValueError):
                continue
        elif isinstance(item, (tuple, list)) and len(item) >= 3:
            try:
                t_val = float(item[0])
                fx_v = float(item[1])
                fy_v = float(item[2])
            except (TypeError, ValueError):
                continue
        else:
            try:
                t_val = float(item)
            except (TypeError, ValueError):
                continue
        if t_val is None or t_val < 0.0:
            continue
        if duracion is not None and t_val > duracion:
            continue
        out.append((
            round(t_val, 3),
            max(0.0, min(1.0, float(fx_v))),
            max(0.0, min(1.0, float(fy_v))),
        ))
    out.sort(key=lambda p: p[0])
    return out


def _expr_coord_suave(puntos_coord: list[tuple[float, float]]) -> str:
    """Construye una expresión FFmpeg continua (sin saltos bruscos) que interpola una coordenada entre puntos."""
    if not puntos_coord:
        return "0.5000"
    vals = [c for _, c in puntos_coord]
    if len(puntos_coord) == 1 or max(vals) - min(vals) < 1e-4:
        return f"{vals[0]:.4f}"
    # Suma acumulada de transiciones suaves entre puntos consecutivos
    partes = [f"{puntos_coord[0][1]:.4f}"]
    for i in range(len(puntos_coord) - 1):
        t0, c0 = puntos_coord[i]
        t1, c1 = puntos_coord[i + 1]
        dc = c1 - c0
        if abs(dc) < 1e-4:
            continue
        dt = max(0.35, t1 - t0)
        partes.append(f"{dc:+.4f}*clip((t-{t0:.3f})/{dt:.3f}\\,0\\,1)")
    return "".join(partes)


def _construir_filtro_edicion_clip(
    duracion: float,
    puntos_zoom_eff: list,
    gameplay_y: int,
    factor_zoom: float,
    mantener_s: float,
    fx: float,
    fy: float,
    pulso_impacto: bool = False,
    tramos_velocidad: list[tuple[float, float, float]] | None = None,
    tiene_audio: bool = True,
    out_w: int = 1080,
    out_h: int = 1920,
    margen_superior_px: int | None = None,
) -> tuple[str, str, str | None]:
    """Construye el filter_complex de edición: velocidad opcional + zoom solo en gameplay + pulso opcional.

    - Curva ágil sin tirones (smoothstep): entra en ~0.22 s, acompaña de -0.55 s a +0.95 s, sale en ~0.35 s.
    - Resguarda un margen superior sobre la franja de gameplay (``gameplay_y + margen``) al calcular ``y``
      del ``crop`` para no recortar campeones en la parte superior.
    - Suaviza transiciones entre múltiples puntos cercanos sin saltos bruscos de coordenadas.
    Devuelve ``(filter_complex, vout_label, aout_label_o_None)``.
    """
    out_w = max(64, (int(out_w) // 2) * 2)
    out_h = max(64, (int(out_h) // 2) * 2)
    gp_y = max(0, min(out_h - 64, (int(gameplay_y) // 2) * 2))
    gp_h = out_h - gp_y
    margen_sup = (
        max(0, int(margen_superior_px))
        if margen_superior_px is not None
        else int(round(gp_h * ZOOM_MARGEN_SUP_RATIO))
    )
    margen_frac = min(0.25, margen_sup / max(float(gp_h), 1.0))

    partes_fc: list[str] = []
    segmentos = _normalizar_tramos_velocidad(duracion, tramos_velocidad) if tramos_velocidad else []
    hay_vel = any(abs(v - 1.0) > 1e-3 for _, _, v in segmentos)

    if hay_vel:
        v_labels = []
        a_labels = []
        for idx_s, (a, b, vel) in enumerate(segmentos):
            vl = f"vs{idx_s}"
            partes_fc.append(
                f"[0:v]trim=start={a:.4f}:end={b:.4f},setpts=(PTS-STARTPTS)/{vel:.4f},"
                f"scale={out_w}:{out_h}:flags=lanczos,setsar=1[{vl}]"
            )
            v_labels.append(f"[{vl}]")
            if tiene_audio:
                al = f"as{idx_s}"
                atempo_str = f",{_cadena_atempo(vel)}" if abs(vel - 1.0) > 1e-3 else ""
                partes_fc.append(
                    f"[0:a]atrim=start={a:.4f}:end={b:.4f},asetpts=PTS-STARTPTS{atempo_str}[{al}]"
                )
                a_labels.append(f"[{al}]")
        if tiene_audio:
            interleaved = "".join(v_labels[i] + a_labels[i] for i in range(len(segmentos)))
            partes_fc.append(f"{interleaved}concat=n={len(segmentos)}:v=1:a=1[vbase][aout]")
            aout_label: str | None = "[aout]"
        else:
            partes_fc.append(f"{''.join(v_labels)}concat=n={len(segmentos)}:v=1:a=0[vbase]")
            aout_label = None
    else:
        partes_fc.append(f"[0:v]setpts=PTS-STARTPTS,scale={out_w}:{out_h}:flags=lanczos,setsar=1[vbase]")
        aout_label = "0:a:0?" if tiene_audio else None

    pts_norm = _normalizar_puntos_zoom_con_foco(puntos_zoom_eff, (fx, fy))
    pts_tiempos = [p[0] for p in pts_norm]
    aplicar_zoom = bool(pts_norm and factor_zoom > 1.001)

    if gp_y > 0 and (aplicar_zoom or (pulso_impacto and pts_tiempos)):
        partes_fc.append("[vbase]split=2[top_src][gp_src]")
        partes_fc.append(f"[top_src]crop={out_w}:{gp_y}:0:0[top]")
        partes_fc.append(f"[gp_src]crop={out_w}:{gp_h}:0:{gp_y}[gp]")
        gp_in = "gp"
    elif aplicar_zoom or (pulso_impacto and pts_tiempos):
        gp_in = "vbase"
    else:
        partes_fc.append("[vbase]format=yuv420p[vout]")
        return ";".join(partes_fc), "[vout]", aout_label

    gp_cur = gp_in
    if aplicar_zoom:
        ent = ZOOM_EDICION_ENTRADA_S
        sal = ZOOM_EDICION_SALIDA_S
        ant = ZOOM_EDICION_ANTES_S
        desp = ZOOM_EDICION_DESPUES_S
        curvas = []
        for tk, _fx_k, _fy_k in pts_norm:
            t_ini = max(0.0, tk - ant)
            t_out_end = max(t_ini + ent + 0.20 + sal, tk + desp + sal)
            curvas.append(
                f"clip((t-{t_ini:.3f})/{ent:.3f}\\,0\\,1)*clip(({t_out_end:.3f}-t)/{sal:.3f}\\,0\\,1)"
            )
        p_sum = "+".join(curvas)
        delta = factor_zoom - 1.0
        # Smoothstep u*u*(3-2*u) sobre la envolvente clipeada (sin ';' para filter_complex)
        z_expr = f"1+{delta:.4f}*pow(st(0\\,clip({p_sum}\\,0\\,1))\\,2)*(3-2*ld(0))"

        # Coordenadas con resguardo superior sobre gameplay (evita recortar campeones arriba)
        # y transición continua entre múltiples puntos consecutivos.
        fx_pts = [(t, x_k) for t, x_k, _ in pts_norm]
        fy_pts = [(t, max(0.0, min(0.78, y_k - margen_frac))) for t, _, y_k in pts_norm]
        fx_expr = _expr_coord_suave(fx_pts)
        fy_expr = _expr_coord_suave(fy_pts)

        # Usar las dimensiones escaladas actuales (cw, ch) en x/y del crop:
        # en FFmpeg, iw/ih dentro de crop se congelan al tamaño del frame t=0 (cuando z=1 -> iw-out_w=0).
        cw_expr = f"trunc({out_w}*({z_expr})/2)*2"
        ch_expr = f"trunc({gp_h}*({z_expr})/2)*2"
        partes_fc.append(
            f"[{gp_cur}]scale=w='{cw_expr}':h='{ch_expr}'"
            f":eval=frame:flags=bilinear,"
            f"crop=w={out_w}:h={gp_h}"
            f":x='max(0\\,min(({cw_expr})-{out_w}\\,({cw_expr})*({fx_expr})-{out_w}/2))'"
            f":y='max(0\\,min(({ch_expr})-{gp_h}\\,({ch_expr})*({fy_expr})-{gp_h}/2))'[gp_z]"
        )
        gp_cur = "gp_z"

    if pulso_impacto and pts_tiempos:
        pulsos = [
            f"between(t\\,{max(0.0, tk - 0.075):.3f}\\,{tk + 0.075:.3f})"
            for tk in pts_tiempos
        ]
        p_expr = f"min(1\\,{'+'.join(pulsos)})"
        partes_fc.append(
            f"[{gp_cur}]eq=brightness='0.14*({p_expr})':contrast='1+0.18*({p_expr})':eval=frame[gp_fx]"
        )
        gp_cur = "gp_fx"

    if gp_y > 0:
        partes_fc.append(f"[top][{gp_cur}]vstack=inputs=2,format=yuv420p[vout]")
    else:
        partes_fc.append(f"[{gp_cur}]format=yuv420p[vout]")

    return ";".join(partes_fc), "[vout]", aout_label


def _resolver_fuente_edicion_clip(clip_dir: Path) -> tuple[Path, bool, bool]:
    """Resuelve el video fuente para edición/preview evitando leer respaldos desfasados en duración.

    Devuelve ``(fuente_video, es_base_limpia, orig_desfasado)``:
    - Usa ``video.orig.mp4`` solo si existe, pesa > 0 y su duración coincide con ``video.mp4`` (±1.5 s)
      (o si ``video.mp4`` no es legible por ffprobe).
    - Si ``video.orig.mp4`` tiene otra duración (ej. clip recortado con respaldo viejo sin recortar),
      devuelve ``video.mp4`` con ``es_base_limpia=False, orig_desfasado=True`` para respetar el recorte.
    """
    vid_mp4 = clip_dir / "video.mp4"
    orig_limpio = clip_dir / "video.orig.mp4"
    tiene_orig = orig_limpio.is_file() and orig_limpio.stat().st_size > 0
    tiene_vid = vid_mp4.is_file() and vid_mp4.stat().st_size > 0

    if tiene_orig:
        if not tiene_vid:
            return orig_limpio, True, False
        try:
            dur_orig = float(obtener_duracion_video(orig_limpio))
        except Exception:
            dur_orig = None
        try:
            dur_vid = float(obtener_duracion_video(vid_mp4))
        except Exception:
            dur_vid = None
        if dur_orig is not None and dur_vid is not None and abs(dur_orig - dur_vid) > 1.5:
            return vid_mp4, False, True
        return orig_limpio, True, False

    if tiene_vid:
        return vid_mp4, False, False
    raise FileNotFoundError(f"No se encontró video fuente válido en: {clip_dir}")


def generar_version_editada_clip(
    clip_dir: Path | str,
    puntos_zoom: list[float] | None = None,
    intensidad: str | float = "medio",
    foco: tuple[float, float] | str = (0.5, 0.5),
    pulso_impacto: bool = False,
    slowmo_impacto: bool = False,
    acelerar_setup: bool = False,
    aplicar_overlays: bool = True,
    config: dict | None = None,
) -> Path:
    """Genera una versión editada no destructiva ``<clip_dir>_vN`` con zoom solo en gameplay y efectos opcionales.

    Nunca sobrescribe ``clip_dir``; prioriza ``video.orig.mp4`` como base limpia y aplica overlays al final.
    Devuelve la ruta a la nueva carpeta ``_vN``.
    """
    clip_dir = Path(clip_dir)
    if not clip_dir.is_dir():
        raise FileNotFoundError(f"No existe la carpeta del clip: {clip_dir}")

    fuente_video, es_base_limpia, orig_desfasado = _resolver_fuente_edicion_clip(clip_dir)

    meta_origen: dict = {}
    meta_json_src = clip_dir / "metadata.json"
    if meta_json_src.is_file():
        try:
            cargado = json.loads(meta_json_src.read_text(encoding="utf-8"))
            if isinstance(cargado, dict):
                meta_origen = cargado
        except Exception:
            meta_origen = {}

    cfg = config if isinstance(config, dict) else _cargar_config_seguro()
    dur_orig = obtener_duracion_video(fuente_video)
    tiene_audio = _tiene_audio_video(fuente_video)

    if puntos_zoom is None:
        pts_raw = meta_origen.get("momentos_rel") or []
    else:
        pts_raw = list(puntos_zoom)
    pts_orig = sorted(
        round(float(t), 3)
        for t in pts_raw
        if isinstance(t, (int, float)) and 0.0 <= float(t) <= dur_orig
    )

    fx, fy = _resolver_foco_zoom(foco)
    factor_zoom, mantener_s = _resolver_parametros_zoom(intensidad)
    lay = obtener_layout_activo(cfg)
    gameplay_y = int(lay.get("gameplay_y", 640) or 640)

    tramos_vel = _construir_tramos_velocidad(
        dur_orig, pts_orig, acelerar_setup=acelerar_setup, slowmo_impacto=slowmo_impacto
    )
    mapear = construir_mapeo_tiempo(dur_orig, tramos_vel)
    pts_eff = [round(float(mapear(t)), 3) for t in pts_orig]
    nueva_dur_est = round(float(mapear(dur_orig)), 3)

    fc, vout_label, aout_label = _construir_filtro_edicion_clip(
        duracion=dur_orig,
        puntos_zoom_eff=pts_eff,
        gameplay_y=gameplay_y,
        factor_zoom=factor_zoom,
        mantener_s=mantener_s,
        fx=fx,
        fy=fy,
        pulso_impacto=pulso_impacto,
        tramos_velocidad=tramos_vel,
        tiene_audio=tiene_audio,
        out_w=WIDTH_V,
        out_h=HEIGHT_V,
    )

    destino_dir = _siguiente_carpeta_version(clip_dir)
    destino_dir.mkdir(parents=True, exist_ok=False)
    video_out = destino_dir / "video.mp4"
    tmp_out = destino_dir / "video.part.mp4"

    ffmpeg_bin = str(FFMPEG_PATH or "ffmpeg")
    cmd_antes = [
        "-y",
        "-i", str(fuente_video),
        "-filter_complex", fc,
        "-map", vout_label,
    ]
    if aout_label is not None:
        cmd_antes += ["-map", aout_label, "-c:a", "aac", "-b:a", "192k", "-ac", "2"]
    else:
        cmd_antes += ["-an"]
    cmd_despues = [
        "-movflags", "+faststart",
        "-loglevel", "error",
        str(tmp_out),
    ]

    r = _ejecutar_ffmpeg_encode_auto(
        ffmpeg_bin,
        cmd_antes,
        cmd_despues,
        crf=20,
        preset="veryfast",
        timeout=300,
        creationflags=SUBPROCESS_CREATIONFLAGS,
    )
    if r.returncode != 0 or not tmp_out.is_file() or tmp_out.stat().st_size == 0:
        tmp_out.unlink(missing_ok=True)
        shutil.rmtree(destino_dir, ignore_errors=True)
        raise RuntimeError(f"FFmpeg falló al generar versión editada: {(r.stderr or '').strip()}")

    os.replace(tmp_out, video_out)

    # Overlays al final (respaldando antes video.orig.mp4 limpio dentro de _vN).
    # Si no había base limpia (video.orig.mp4) y el video origen ya tenía overlays quemados,
    # omitimos re-quemarlos para evitar duplicar gancho/CTA sobre el video con zoom.
    gancho_ov = str(meta_origen.get("gancho_overlay") or meta_origen.get("texto_portada") or "").strip()
    cta_ov = str(meta_origen.get("cta_overlay") or meta_origen.get("cta") or "").strip()
    evitar_duplicar_ov = (not es_base_limpia) and (bool(meta_origen.get("overlays_quemados")) or orig_desfasado)
    overlays_aplicados_ahora = False
    if aplicar_overlays and (gancho_ov or cta_ov) and not evitar_duplicar_ov:
        try:
            shutil.copy2(video_out, destino_dir / "video.orig.mp4")
        except OSError:
            pass
        fn_ov = _resolver_inyectar_overlays_clip()
        if fn_ov is not None:
            try:
                try:
                    fn_ov(
                        video_out,
                        gancho_texto=gancho_ov or None,
                        cta_texto=cta_ov or None,
                        config=cfg,
                        forzar=True,
                    )
                except TypeError:
                    fn_ov(
                        video_out,
                        gancho_texto=gancho_ov or None,
                        cta_texto=cta_ov or None,
                        config=cfg,
                    )
                overlays_aplicados_ahora = True
            except Exception as e_ov:
                print(f"⚠️ Aviso aplicando overlays en {destino_dir.name}: {e_ov}")
        else:
            print(f"⚠️ Aviso: inyectar_overlays_clip no disponible al generar {destino_dir.name}.")
    elif evitar_duplicar_ov:
        print(f"⚠️ Aviso: se omitió re-quemar Gancho/CTA en {destino_dir.name} porque el clip origen no tenía base limpia sincronizada.")

    if aplicar_overlays and not evitar_duplicar_ov and (clip_dir / "habilidades_casts.json").is_file():
        try:
            import habilidades_hud as _hab_hud
            casts_hab = _hab_hud.cargar_casts_clip(clip_dir)
            casts_rem = _hab_hud.remapear_casts(casts_hab, mapear, duracion_max=nueva_dur_est)
            if casts_rem:
                _hab_hud.guardar_casts_clip(destino_dir, casts_rem)
                try:
                    _enc_hab = _detectar_encoder_video(ffmpeg_bin)
                except Exception:
                    _enc_hab = "libx264"
                _args_hab = list(_ENCODER_ARGS_MAP.get(_enc_hab, []))
                _hab_hud.renderizar_casts_en_clip(
                    video_out,
                    casts_rem,
                    ffmpeg_bin=ffmpeg_bin,
                    enc_args=_args_hab or None,
                    config=cfg,
                )
        except Exception as e_hab:
            print(f"⚠️ Aviso aplicando habilidades en {destino_dir.name}: {e_hab}")

    # Copiar metadata.txt y copiar/remapear subtitulos.srt
    meta_txt_src = clip_dir / "metadata.txt"
    if meta_txt_src.is_file():
        try:
            shutil.copy2(meta_txt_src, destino_dir / "metadata.txt")
        except OSError:
            pass

    srt_src = clip_dir / "subtitulos.srt"
    if srt_src.is_file():
        try:
            remapear_srt(srt_src, destino_dir / "subtitulos.srt", mapear)
        except Exception:
            try:
                shutil.copy2(srt_src, destino_dir / "subtitulos.srt")
            except OSError:
                pass

    try:
        dur_real = round(obtener_duracion_video(video_out), 2)
    except Exception:
        dur_real = round(nueva_dur_est, 2)

    moms_orig = meta_origen.get("momentos_rel") if isinstance(meta_origen.get("momentos_rel"), list) else pts_orig
    moms_remapeados = [round(float(mapear(float(t))), 2) for t in moms_orig if isinstance(t, (int, float))]

    meta_nueva = {
        **meta_origen,
        "version_editada": True,
        "clip_origen": clip_dir.name,
        "duracion": dur_real,
        "momentos_rel": moms_remapeados,
        "overlays_quemados": bool(overlays_aplicados_ahora or meta_origen.get("overlays_quemados")),
        "edicion_receta": {
            "puntos_zoom_orig": pts_orig,
            "puntos_zoom_eff": pts_eff,
            "foco": [round(fx, 4), round(fy, 4)],
            "intensidad": intensidad,
            "factor_zoom": round(factor_zoom, 3),
            "mantener_s": round(mantener_s, 3),
            "pulso_impacto": bool(pulso_impacto),
            "slowmo_impacto": bool(slowmo_impacto),
            "acelerar_setup": bool(acelerar_setup),
            "aplicar_overlays": bool(aplicar_overlays),
            "gameplay_y": gameplay_y,
        },
    }
    (destino_dir / "metadata.json").write_text(
        json.dumps(meta_nueva, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return destino_dir


def mapear_foco_canvas_a_gameplay(
    fx: float,
    fy: float,
    gameplay_y: int = 640,
    canvas_h: int = 1920,
) -> tuple[float, float]:
    """Convierte un clic (fx, fy) sobre el canvas completo 9:16 a coordenadas relativas al gameplay."""
    fx_c = max(0.0, min(1.0, float(fx)))
    fy_c = max(0.0, min(1.0, float(fy)))
    gp_frac = max(0.0, min(0.95, float(gameplay_y) / max(float(canvas_h), 1.0)))
    if gp_frac <= 0.0:
        return (round(fx_c, 4), round(fy_c, 4))
    fy_gp = max(0.0, min(1.0, (fy_c - gp_frac) / (1.0 - gp_frac)))
    return (round(fx_c, 4), round(fy_gp, 4))


def generar_preview_edicion_clip(
    clip_dir: Path | str,
    puntos_zoom: list[float] | None = None,
    intensidad: str | float = "medio",
    foco: tuple[float, float] | str = (0.5, 0.5),
    pulso_impacto: bool = False,
    slowmo_impacto: bool = False,
    salida_path: Path | str | None = None,
    config: dict | None = None,
) -> Path:
    """Renderiza un preview rápido (6–8 s alrededor del primer zoom, 540x960, preset ultrafast)."""
    clip_dir = Path(clip_dir)
    fuente_video, _es_limpia_prev, _desf_prev = _resolver_fuente_edicion_clip(clip_dir)

    cfg = config if isinstance(config, dict) else _cargar_config_seguro()
    dur_orig = obtener_duracion_video(fuente_video)
    tiene_audio = _tiene_audio_video(fuente_video)

    pts = sorted(float(t) for t in (puntos_zoom or []) if 0.0 <= float(t) <= dur_orig)
    centro = pts[0] if pts else min(dur_orig / 2.0, 3.0)
    win_ini = max(0.0, centro - 3.0)
    win_fin = min(dur_orig, win_ini + 7.0)
    if win_fin - win_ini < 2.0:
        win_ini = max(0.0, dur_orig - 7.0)
        win_fin = dur_orig
    win_dur = max(1.0, win_fin - win_ini)
    pts_rel = [round(t - win_ini, 3) for t in pts if win_ini <= t <= win_fin]

    fx, fy = _resolver_foco_zoom(foco)
    factor_zoom, mantener_s = _resolver_parametros_zoom(intensidad)
    lay = obtener_layout_activo(cfg)
    gameplay_y_full = int(lay.get("gameplay_y", 640) or 640)
    prev_w, prev_h = 540, 960
    gp_y_prev = int(round(gameplay_y_full * (prev_h / float(HEIGHT_V))))

    tramos_prev = _construir_tramos_velocidad(
        win_dur, pts_rel, acelerar_setup=False, slowmo_impacto=bool(slowmo_impacto)
    )
    mapear_prev = construir_mapeo_tiempo(win_dur, tramos_prev)
    pts_rel_eff = [round(float(mapear_prev(t)), 3) for t in pts_rel]

    fc, vout_label, aout_label = _construir_filtro_edicion_clip(
        duracion=win_dur,
        puntos_zoom_eff=pts_rel_eff,
        gameplay_y=gp_y_prev,
        factor_zoom=factor_zoom,
        mantener_s=mantener_s,
        fx=fx,
        fy=fy,
        pulso_impacto=pulso_impacto,
        tramos_velocidad=tramos_prev or None,
        tiene_audio=tiene_audio,
        out_w=prev_w,
        out_h=prev_h,
    )

    if salida_path is not None:
        out_path = Path(salida_path)
    else:
        for viejo_p in clip_dir.glob("_preview_edicion*.mp4"):
            try:
                viejo_p.unlink(missing_ok=True)
            except OSError:
                pass
        out_path = clip_dir / f"_preview_edicion_{int(time.time() * 1000)}.mp4"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg_bin = str(FFMPEG_PATH or "ffmpeg")
    cmd = [
        ffmpeg_bin, "-y",
        "-ss", f"{win_ini:.3f}",
        "-t", f"{win_dur:.3f}",
        "-i", str(fuente_video),
        "-filter_complex", fc,
        "-map", vout_label,
    ]
    if aout_label is not None:
        cmd += ["-map", aout_label, "-c:a", "aac", "-b:a", "128k", "-ac", "2"]
    else:
        cmd += ["-an"]
    cmd += [
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "28",
        "-pix_fmt", "yuv420p",
        "-movflags", "+faststart",
        "-loglevel", "error",
        str(out_path),
    ]
    r = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        creationflags=SUBPROCESS_CREATIONFLAGS,
    )
    if r.returncode != 0 or not out_path.is_file() or out_path.stat().st_size == 0:
        raise RuntimeError(f"FFmpeg falló generando preview: {(r.stderr or '').strip()}")
    return out_path


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="CLI de prueba rápida para edición no destructiva de clips (_vN).")
    parser.add_argument("--editar-clip", required=True, help="Carpeta del clip a editar (ej. App/Clips_Listos/.../Clip_01_...)")
    parser.add_argument("--puntos", default="", help="Timestamps en segundos separados por coma (ej. 10.5,16.2). Vacío = momentos_rel")
    parser.add_argument("--intensidad", default="medio", help="suave | medio | fuerte | factor numérico (ej. 1.45)")
    parser.add_argument("--foco", default="0.5,0.5", help="Coordenadas fx,fy en [0,1] o nombre de zona (ej. centro, arriba-derecha)")
    parser.add_argument("--pulso", action="store_true", help="Activar pulso breve de brillo/contraste en el impacto")
    parser.add_argument("--slowmo", action="store_true", help="Activar micro slow-mo 0.5x en el impacto")
    parser.add_argument("--acelerar-setup", action="store_true", help="Acelerar el setup inicial a 1.3x")
    parser.add_argument("--sin-overlays", action="store_true", help="No re-aplicar gancho/CTA de metadata.json")
    parser.add_argument("--preview", action="store_true", help="Generar solo preview rápido (6-8s, 540x960)")
    args = parser.parse_args()

    pts_cli = [float(x.strip()) for x in args.puntos.split(",") if x.strip()] if args.puntos.strip() else None
    if args.preview:
        res = generar_preview_edicion_clip(
            args.editar_clip,
            puntos_zoom=pts_cli,
            intensidad=args.intensidad,
            foco=args.foco,
            pulso_impacto=args.pulso,
        )
        print(f"✅ Preview generado: {res}")
    else:
        res = generar_version_editada_clip(
            args.editar_clip,
            puntos_zoom=pts_cli,
            intensidad=args.intensidad,
            foco=args.foco,
            pulso_impacto=args.pulso,
            slowmo_impacto=args.slowmo,
            acelerar_setup=args.acelerar_setup,
            aplicar_overlays=not args.sin_overlays,
        )
        print(f"✅ Versión editada generada: {res}")
