"""Overlay de habilidades (Q/W/E/R) detectadas leyendo la barra del HUD del VOD con OpenCV.

La Live Client API de LoL no informa casts, asi que se leen del video: cuando el icono de una
habilidad pasa de "lista" a "en cooldown" (se oscurece/tiñe de golpe) se registra un cast.
Cada cast se muestra como un badge (icono real recortado del HUD + letra) sobre el bloque de juego.

Modulo aislado: no toca Shorts/TikTok scheduler ni config.json. Se activa con
``config["overlay_habilidades"] = true`` o la variable de entorno ``HABILIDADES_OVERLAY=1``.
"""
from __future__ import annotations

import base64
import gc
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

try:
    import cv2
    import numpy as np
except Exception:  # pragma: no cover - OpenCV es opcional en tiempo de import
    cv2 = None
    np = None

# Region de la barra (Q..R) en un frame normalizado a 1920x1080 y posicion de cada icono dentro de ella.
REGION = (800, 988, 180, 42)  # x, y, w, h
SLOTS = {"Q": (6, 4, 36, 32), "W": (51, 4, 36, 32), "E": (95, 4, 36, 32), "R": (139, 4, 36, 32)}
FPS_ANALISIS = 15
MAX_CASTS = 12
DEBOUNCE_S = 0.85
PRE_LEAD_S = 0.08
BADGE_S = 1.85
COMBO_GAP_S = 1.80
COMBO_HOLD_MAX_S = 2.85
MAX_EN_FILA = 4
CACHE_VERSION = 2
SIDECAR_CASTS = "habilidades_casts.json"
PRE_HAB_SUFFIX = ".pre_hab.mp4"
VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".m4v", ".flv", ".webm", ".ts", ".avi"}
_STRUCT_DIRS = {"clips_listos", "clips_para_publicar", "clips_publicados", "app", "_descartados"}
_RE_FECHA_OBS = re.compile(r"^(\d{4})-(\d{2})-(\d{2})\s+(\d{2})-(\d{2})-(\d{2})$")


def _reemplazar_con_reintentos(origen: Path, destino: Path, intentos: int = 8, espera_s: float = 0.25) -> None:
    """Reemplaza ``destino`` con ``origen`` tolerando locks transitorios de libmpv en Windows."""
    ultimo: Exception | None = None
    for i in range(max(1, int(intentos))):
        try:
            os.replace(origen, destino)
            return
        except PermissionError as ex:
            ultimo = ex
            if i < intentos - 1:
                gc.collect()
                time.sleep(espera_s)
    if ultimo is not None:
        raise ultimo


def resolver_vod_origen_clip(
    clip_dir: Path | str,
    meta: dict | None = None,
    base_dir: Path | str | None = None,
) -> Path | None:
    """Intenta localizar el VOD original correspondiente a un clip en ``metadata.json``, ``VODs/`` o ``Procesados/``."""
    carpeta = Path(clip_dir)
    if meta is None:
        meta = {}
        jp = carpeta / "metadata.json"
        if jp.is_file():
            try:
                cargado = json.loads(jp.read_text(encoding="utf-8"))
                if isinstance(cargado, dict):
                    meta = cargado
            except Exception:
                meta = {}

    if isinstance(meta, dict):
        for clave in ("vod_origen", "video_origen", "vod_path"):
            raw = str(meta.get(clave) or "").strip()
            if raw:
                cand = Path(raw)
                if cand.is_file():
                    return cand

    base: Path | None = Path(base_dir) if base_dir is not None else None
    if base is None:
        for par in carpeta.parents:
            if par.name.lower() in ("clips_listos", "clips_para_publicar", "clips_publicados"):
                base = par.parent
                break
    if base is None:
        try:
            import config_utils
            base = Path(config_utils.BASE_DIR)
        except Exception:
            return None

    candidatos: list[str] = []
    for par in list(carpeta.parents)[:3]:
        nombre = par.name.strip()
        low = nombre.lower()
        if not nombre or low in _STRUCT_DIRS or low.startswith("partida_") or low.startswith("game "):
            continue
        if low not in candidatos:
            candidatos.append(low)
        m_obs = _RE_FECHA_OBS.match(nombre)
        if m_obs:
            _anio, mes, dia, hora, _min, _seg = m_obs.groups()
            ses = f"vod_{dia}-{mes}_{hora}hs"
            if ses not in candidatos:
                candidatos.append(ses)

    if not candidatos:
        return None
    cand_set = set(candidatos)

    for sub_raiz in (base / "VODs", base / "Procesados"):
        if not sub_raiz.is_dir():
            continue
        # Archivos directos
        try:
            for item in sub_raiz.iterdir():
                if item.is_file() and item.suffix.lower() in VIDEO_EXTS and item.stem.lower() in cand_set:
                    return item
        except OSError:
            pass
        # 1 nivel de subcarpeta
        try:
            for d in sub_raiz.iterdir():
                if not d.is_dir():
                    continue
                try:
                    videos_d = [
                        f for f in d.iterdir()
                        if f.is_file() and f.suffix.lower() in VIDEO_EXTS
                    ]
                except OSError:
                    continue
                for f in videos_d:
                    if f.stem.lower() in cand_set:
                        return f
                d_low = d.name.lower()
                if len(videos_d) == 1 and (d_low in cand_set or (d_low.startswith("vod_") and d_low in cand_set)):
                    return videos_d[0]
        except OSError:
            pass
    return None


def _flags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if os.name == "nt" else 0


def activo(config: dict | None = None) -> bool:
    if os.environ.get("HABILIDADES_OVERLAY", "") == "1":
        return True
    return bool((config or {}).get("overlay_habilidades", False))


def _leer_frames(
    video: Path,
    inicio: float,
    dur: float,
    ffmpeg_bin: str,
    region: tuple[int, int, int, int] = REGION,
):
    x, y, w, h = region
    vf = f"scale=1920:1080:flags=bilinear,fps={FPS_ANALISIS},crop={w}:{h}:{x}:{y}"
    cmd = [ffmpeg_bin, "-v", "error", "-ss", f"{max(0.0, inicio):.3f}", "-t", f"{dur:.3f}", "-i", str(video),
           "-an", "-vf", vf, "-f", "rawvideo", "-pix_fmt", "bgr24", "-"]
    r = subprocess.run(cmd, capture_output=True, timeout=180, creationflags=_flags())
    if r.returncode != 0 or not r.stdout:
        return np.empty((0, h, w, 3), dtype=np.uint8)
    buf = np.frombuffer(r.stdout, dtype=np.uint8)
    n = buf.size // (w * h * 3)
    return buf[: n * w * h * 3].reshape(n, h, w, 3)


def _serie_lista(hsv, slot) -> "np.ndarray":
    """Fraccion del borde del icono con color dorado: habilidad lista (el borde dorado desaparece en cooldown)."""
    sx, sy, sw, sh = slot
    banda = np.zeros(hsv.shape[1:3], dtype=bool)
    banda[sy:sy + sh - 4, sx:sx + 3] = True
    banda[sy:sy + sh - 4, sx + sw - 3:sx + sw] = True
    banda[sy:sy + 3, sx:sx + sw] = True
    z = hsv[:, banda]
    oro = (z[..., 0] >= 10) & (z[..., 0] <= 32) & (z[..., 1] >= 80) & (z[..., 2] >= 110)
    return oro.mean(axis=1)


def _tinte_rojo(hsv_frame, slot) -> float:
    sx, sy, sw, sh = slot
    z = hsv_frame[sy + 4:sy + sh - 4, sx + 4:sx + sw - 4].reshape(-1, 3)
    return float((((z[:, 0] < 8) | (z[:, 0] > 172)) & (z[:, 1] > 100) & (z[:, 2] > 80)).mean())


def _icono_a_b64(icono) -> str:
    if cv2 is None or icono is None:
        return ""
    try:
        ok, buf = cv2.imencode(".png", icono)
        if not ok:
            return ""
        return base64.b64encode(buf.tobytes()).decode("ascii")
    except Exception:
        return ""


def _b64_a_icono(b64: str):
    if cv2 is None or np is None or not b64:
        return None
    try:
        raw = base64.b64decode(b64.encode("ascii"))
        arr = np.frombuffer(raw, dtype=np.uint8)
        img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        return img
    except Exception:
        return None


def serializar_casts(casts: list[dict]) -> list[dict]:
    out: list[dict] = []
    for c in casts or []:
        if not isinstance(c, dict):
            continue
        try:
            t_val = round(float(c["t"]), 2)
        except (KeyError, TypeError, ValueError):
            continue
        tecla = str(c.get("tecla") or "").strip().upper()
        if not tecla:
            continue
        b64 = c.get("icono_b64") or _icono_a_b64(c.get("icono"))
        if not b64:
            continue
        out.append({"t": t_val, "tecla": tecla, "icono_b64": str(b64)})
    return out


def deserializar_casts(items: list[dict]) -> list[dict]:
    if cv2 is None or np is None:
        return []
    out: list[dict] = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        try:
            t_val = round(float(item["t"]), 2)
        except (KeyError, TypeError, ValueError):
            continue
        tecla = str(item.get("tecla") or "").strip().upper()
        if not tecla:
            continue
        icono = _b64_a_icono(str(item.get("icono_b64") or ""))
        if icono is None:
            continue
        out.append({"t": t_val, "tecla": tecla, "icono": icono})
    out.sort(key=lambda c: c["t"])
    return out


def guardar_casts_clip(clip_dir: Path | str, casts: list[dict]) -> Path | None:
    """Guarda los casts detectados en ``<clip_dir>/habilidades_casts.json`` para ediciones ``_vN``."""
    carpeta = Path(clip_dir)
    dest = carpeta / SIDECAR_CASTS
    tmp = dest.with_name(f"{dest.name}.{os.getpid()}.tmp")
    payload = {"version": 1, "casts": serializar_casts(casts)}
    try:
        carpeta.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, dest)
        return dest
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        return None


def cargar_casts_clip(clip_dir: Path | str) -> list[dict]:
    """Lee ``<clip_dir>/habilidades_casts.json`` y devuelve los casts deserializados."""
    if cv2 is None or np is None:
        return []
    ruta = Path(clip_dir) / SIDECAR_CASTS
    if not ruta.is_file():
        return []
    try:
        data = json.loads(ruta.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("casts"), list):
            return deserializar_casts(data["casts"])
    except (OSError, json.JSONDecodeError, ValueError):
        pass
    return []


def detectar_casts(
    video: Path,
    inicio: float,
    fin: float,
    ffmpeg_bin: str = "ffmpeg",
    *,
    usar_cache: bool = True,
    region: tuple[int, int, int, int] | None = None,
) -> list[dict]:
    """Devuelve ``[{'t': seg_relativo_al_clip, 'tecla': 'Q', 'icono': ndarray BGR}, ...]`` ordenado por t.

    Analiza el interior de cada icono (evita sangrado de bordes vecinos y numeros de cooldown):
    registra un cast cuando una habilidad pasa de "lista" a cooldown azul o a estado atenuado/activo.
    """
    if cv2 is None or np is None or fin <= inicio:
        return []
    reg = tuple(int(v) for v in (region if region is not None else REGION))
    try:
        import cache_analisis as _cache_analisis
    except Exception:
        _cache_analisis = None

    clave = None
    if usar_cache and _cache_analisis is not None:
        clave = _cache_analisis.clave_analisis(
            "habilidades_hud",
            video,
            inicio,
            fin,
            extra={"region": list(reg), "fps": FPS_ANALISIS},
            version=CACHE_VERSION,
        )
        hit = _cache_analisis.cargar_cache_analisis(clave)
        if isinstance(hit, dict) and isinstance(hit.get("casts"), list):
            return deserializar_casts(hit["casts"])

    frames = _leer_frames(Path(video), inicio, fin - inicio, ffmpeg_bin, region=reg)
    if len(frames) < 12:
        if usar_cache and _cache_analisis is not None and clave is not None:
            _cache_analisis.guardar_cache_analisis(clave, {"casts": []})
        return []
    hsv = np.array([cv2.cvtColor(f, cv2.COLOR_BGR2HSV) for f in frames])
    min_lista, min_cd = 2, 4
    casts: list[dict] = []
    for tecla, (sx, sy, sw, sh) in SLOTS.items():
        z = hsv[:, sy + 4:sy + sh - 4, sx + 4:sx + sw - 4]
        v_mean = z[..., 2].mean(axis=(1, 2))
        blue_cd = ((z[..., 0] >= 92) & (z[..., 0] <= 128) & (z[..., 1] >= 55) & (z[..., 2] <= 180)).mean(axis=(1, 2))
        red_mask = (((z[..., 0] < 8) | (z[..., 0] > 172)) & (z[..., 1] > 100) & (z[..., 2] > 80)).mean(axis=(1, 2))

        no_cd = (blue_cd < 0.45) & (red_mask < 0.15)
        if not no_cd.any():
            continue
        v_ready_ref = float(np.percentile(v_mean[no_cd], 75))
        en_cd = blue_cd >= 0.52
        en_dim = (~en_cd) & (v_ready_ref >= 60.0) & (v_mean < v_ready_ref * 0.65)
        lista = (~en_cd) & (~en_dim) & (red_mask < 0.15)

        ultimo = -999.0
        for i in range(min_lista, len(lista) - min_cd):
            if lista[i - min_lista:i].all() and not lista[i:i + min_cd].any():
                if red_mask[i + 1] > 0.15 or red_mask[i + 2] > 0.15:
                    continue
                salto_azul = (blue_cd[i:i + min_cd].mean() - blue_cd[i - min_lista:i].mean()) >= 0.30
                caida_v = (v_mean[i - min_lista:i].mean() - v_mean[i:i + min_cd].mean()) >= max(20.0, v_ready_ref * 0.28)
                if not (salto_azul or caida_v):
                    continue
                t = i / FPS_ANALISIS
                if t - ultimo >= DEBOUNCE_S:
                    icono = frames[max(0, i - 2), sy:sy + sh, sx:sx + sw].copy()
                    casts.append({"t": round(t, 2), "tecla": tecla, "icono": icono})
                    ultimo = t
    casts.sort(key=lambda c: c["t"])
    resultado = casts[:MAX_CASTS]
    if usar_cache and _cache_analisis is not None and clave is not None:
        _cache_analisis.guardar_cache_analisis(clave, {"casts": serializar_casts(resultado)})
    return resultado


def planificar_layout_combo(
    casts: list[dict],
    *,
    ancho_canvas: int = 1080,
    ancho_badge: int = 116,
    sep: int = 14,
    max_en_fila: int = MAX_EN_FILA,
    badge_s: float = BADGE_S,
    pre_lead_s: float = PRE_LEAD_S,
    combo_gap_s: float = COMBO_GAP_S,
    combo_hold_max_s: float = COMBO_HOLD_MAX_S,
) -> list[dict]:
    """Agrupa casts consecutivos en filas compactas centradas (sin huecos) y calcula ``x, t0, t1``."""
    ordenados = sorted(
        (dict(c) for c in (casts or []) if isinstance(c, dict) and "t" in c),
        key=lambda c: float(c["t"]),
    )
    if not ordenados:
        return []

    grupos: list[list[dict]] = []
    for c in ordenados:
        if not grupos or len(grupos[-1]) >= max_en_fila or (float(c["t"]) - float(grupos[-1][-1]["t"])) > combo_gap_s:
            grupos.append([c])
        else:
            grupos[-1].append(c)

    plan: list[dict] = []
    for g_idx, grupo in enumerate(grupos):
        m = len(grupo)
        total_w = m * ancho_badge + (m - 1) * sep
        x_ini = (ancho_canvas - total_w) // 2
        chunk_last_t0 = max(0.0, float(grupo[-1]["t"]) - pre_lead_s)
        next_t0: float | None = None
        if g_idx + 1 < len(grupos):
            next_t0 = max(0.0, float(grupos[g_idx + 1][0]["t"]) - pre_lead_s)

        for k, c in enumerate(grupo):
            t0 = max(0.0, float(c["t"]) - pre_lead_s)
            t1 = max(t0 + badge_s, min(chunk_last_t0 + 1.15, t0 + combo_hold_max_s))
            if next_t0 is not None:
                t1 = min(t1, max(t0 + 0.55, next_t0 - 0.12))
            x = x_ini + k * (ancho_badge + sep)
            plan.append({
                **c,
                "x": int(x),
                "t0": round(t0, 2),
                "t1": round(t1, 2),
                "slot_idx": k,
                "grupo_len": m,
            })
    return plan


def calcular_y_pos(config: dict | None = None, y_pos: int | None = None) -> int:
    """Calcula la altura ``y`` de la fila de badges según el layout activo."""
    if y_pos is not None:
        return max(40, min(1680, int(y_pos)))
    if isinstance(config, dict) and config.get("overlay_habilidades_y") is not None:
        try:
            return max(40, min(1680, int(config["overlay_habilidades_y"])))
        except (TypeError, ValueError):
            pass
    gameplay_y = 640
    if isinstance(config, dict):
        try:
            import render_graficos as _rg
            lay = _rg.obtener_layout_activo(config)
            if isinstance(lay, dict) and lay.get("gameplay_y") is not None:
                gameplay_y = int(lay["gameplay_y"])
        except Exception:
            gameplay_y = 640
    gameplay_y = max(0, min(1600, gameplay_y))
    return max(gameplay_y + 40, min(1460, gameplay_y + int(round((1920 - gameplay_y) * 0.54))))


def remapear_casts(
    casts: list[dict],
    mapear,
    duracion_max: float | None = None,
) -> list[dict]:
    """Remapea los timestamps de los casts tras cambios de velocidad en ediciones ``_vN``."""
    out: list[dict] = []
    for c in casts or []:
        if not isinstance(c, dict) or "t" not in c:
            continue
        try:
            t_nuevo = round(float(mapear(float(c["t"]))), 2)
        except Exception:
            continue
        if t_nuevo < 0.0:
            t_nuevo = 0.0
        if duracion_max is not None and t_nuevo >= float(duracion_max) - 0.1:
            continue
        copia = dict(c)
        copia["t"] = t_nuevo
        out.append(copia)
    out.sort(key=lambda c: c["t"])
    return out


def _badge_png(icono, tecla: str, ruta: Path, lado: int = 104) -> bool:
    try:
        from PIL import Image, ImageDraw, ImageFont
    except Exception:
        return False
    rgb = cv2.cvtColor(icono, cv2.COLOR_BGR2RGB)
    ic = Image.fromarray(rgb).resize((lado, lado), Image.LANCZOS).convert("RGBA")
    marco = 6
    tam = lado + marco * 2
    img = Image.new("RGBA", (tam, tam + 26), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((0, 0, tam - 1, tam - 1), radius=18, fill=(10, 14, 22, 235), outline=(200, 170, 110, 255), width=3)
    mask = Image.new("L", ic.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, lado - 1, lado - 1), radius=12, fill=255)
    img.paste(ic, (marco, marco), mask)
    try:
        fuente = ImageFont.truetype("arialbd.ttf" if os.name == "nt" else "DejaVuSans-Bold.ttf", 30)
    except Exception:
        fuente = ImageFont.load_default()
    cx = tam // 2
    d.rounded_rectangle((cx - 24, tam - 10, cx + 24, tam + 24), radius=10, fill=(200, 170, 110, 255))
    d.text((cx, tam + 7), tecla, font=fuente, fill=(15, 15, 20, 255), anchor="mm")
    img.save(ruta)
    return True


def renderizar_casts_en_clip(
    clip: Path | str,
    casts: list[dict],
    *,
    ffmpeg_bin: str = "ffmpeg",
    enc_args: list[str] | None = None,
    y_pos: int | None = None,
    config: dict | None = None,
    guardar_backup_pre_hab: bool = False,
) -> dict:
    """Superpone badges de casts ya detectados sobre ``clip`` (1080x1920)."""
    res = {"aplicado": False, "casts": len(casts or [])}
    clip = Path(clip)
    if cv2 is None or not clip.exists() or not casts:
        return res

    fuente_render = clip
    pre_hab = clip.with_name(clip.stem + PRE_HAB_SUFFIX)
    if guardar_backup_pre_hab and clip.name == "video.mp4":
        try:
            if pre_hab.is_file() and pre_hab.stat().st_size > 1024:
                fuente_render = pre_hab
        except OSError:
            fuente_render = clip

    y_eff = calcular_y_pos(config, y_pos)
    plan = planificar_layout_combo(casts, ancho_badge=104 + 12, sep=14)
    tmp_png: list[Path] = []
    cmd = [ffmpeg_bin, "-y", "-i", str(fuente_render)]
    partes: list[str] = []
    last = "0:v"
    n = 0
    for c in plan:
        png = clip.parent / f"_hab_{clip.stem}_{n}.png"
        if not _badge_png(c["icono"], c["tecla"], png):
            continue
        tmp_png.append(png)
        t0 = float(c["t0"])
        t1 = float(c["t1"])
        dur_in = max(0.4, (t1 - t0) + 0.2)
        fade_out_st = max(t0 + 0.08, t1 - 0.22)
        cmd += ["-itsoffset", f"{t0:.2f}", "-loop", "1", "-t", f"{dur_in:.2f}", "-i", str(png)]
        n += 1
        x = int(c["x"])
        out = "vout" if n == len(plan) else f"vh{n}"
        partes.append(
            f"[{n}:v]format=rgba,fade=t=in:st={t0:.2f}:d=0.06:alpha=1,fade=t=out:st={fade_out_st:.2f}:d=0.22:alpha=1[hb{n}]"
        )
        partes.append(f"[{last}][hb{n}]overlay={x}:{y_eff}:eof_action=pass:enable='between(t,{t0:.2f},{t1:.2f})':format=auto[{out}]")
        last = out
    if n == 0:
        return res
    if last != "vout":  # si algun badge fallo, cerrar la cadena
        partes[-1] = partes[-1].rsplit("[", 1)[0] + "[vout]"
    salida = clip.with_name(clip.stem + ".hab_tmp" + clip.suffix)
    cmd += ["-filter_complex", ";".join(partes), "-map", "[vout]", "-map", "0:a?"]
    cmd += list(enc_args or ["-c:v", "libx264", "-preset", "veryfast", "-crf", "21"])
    cmd += ["-c:a", "copy", "-movflags", "+faststart", str(salida)]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=600, creationflags=_flags())
        if r.returncode == 0 and salida.exists() and salida.stat().st_size > 1024:
            if clip.name == "video.mp4":
                if guardar_backup_pre_hab and not pre_hab.exists():
                    try:
                        shutil.copy2(clip, pre_hab)
                    except OSError:
                        pass
                orig = clip.parent / "video.orig.mp4"
                if not orig.exists():
                    try:
                        shutil.copy2(clip, orig)
                    except OSError:
                        pass
            _reemplazar_con_reintentos(salida, clip)
            res["aplicado"] = True
        else:
            res["error"] = (r.stderr or "")[-300:]
    finally:
        for p in tmp_png + [salida]:
            try:
                p.unlink(missing_ok=True)
            except Exception:
                pass
    return res


def quitar_overlay_habilidades(clip: Path | str) -> dict:
    """Restaura ``clip`` desde ``video.pre_hab.mp4`` y actualiza ``metadata.json``."""
    clip = Path(clip)
    pre_hab = clip.with_name(clip.stem + PRE_HAB_SUFFIX)
    if not pre_hab.is_file():
        return {"quitado": False, "error": "No hay respaldo previo a habilidades."}
    try:
        _reemplazar_con_reintentos(pre_hab, clip)
    except Exception as exc:
        return {"quitado": False, "error": str(exc)}
    jp = clip.parent / "metadata.json"
    if jp.is_file():
        try:
            d = json.loads(jp.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                d["habilidades_aplicadas"] = False
                jp.write_text(json.dumps(d, indent=2, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass
    return {"quitado": True}


def aplicar_overlay_habilidades(
    clip: Path,
    video_vod: Path,
    inicio: float,
    fin: float,
    *,
    ffmpeg_bin: str = "ffmpeg",
    enc_args: list[str] | None = None,
    y_pos: int | None = None,
    config: dict | None = None,
    usar_cache: bool = True,
) -> dict:
    """Detecta casts en el VOD (con caché), guarda sidecar y los superpone sobre ``clip`` (1080x1920)."""
    clip = Path(clip)
    if cv2 is None or not clip.exists():
        return {"aplicado": False, "casts": 0}
    casts = detectar_casts(video_vod, inicio, fin, ffmpeg_bin, usar_cache=usar_cache)
    if not casts:
        return {"aplicado": False, "casts": 0}
    guardar_casts_clip(clip.parent, casts)
    return renderizar_casts_en_clip(
        clip,
        casts,
        ffmpeg_bin=ffmpeg_bin,
        enc_args=enc_args,
        y_pos=y_pos,
        config=config,
    )


if __name__ == "__main__":  # depuracion: python habilidades_hud.py <vod> <inicio> <fin>
    for c in detectar_casts(Path(sys.argv[1]), float(sys.argv[2]), float(sys.argv[3])):
        print(f"{c['t']:6.2f}s  {c['tecla']}")
