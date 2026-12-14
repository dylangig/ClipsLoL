"""compilador.py — Compilador de montajes verticales 1080x1920 por partida y víctima."""

import json
import os
import re
import shutil
import subprocess
import tempfile
import unicodedata
from pathlib import Path

from config_utils import (
    CLIPS_DIR,
    FFMPEG_PATH,
    HEIGHT_V,
    SUBPROCESS_CREATIONFLAGS,
    WIDTH_V,
    _cargar_config_seguro,
    obtener_duracion_video,
)
from render_graficos import (
    _cargar_fuente_overlay,
    _resolver_inyectar_overlays_clip,
    _tiene_audio_video,
    nombre_base_familia_clip,
    obtener_layout_activo,
    sanitizar_texto_overlay,
)

VENTANA_ANTES_S = 4.5
VENTANA_DESPUES_S = 2.0
MARGEN_FUSION_S = 1.5

_ALIAS_VICTIMAS = {
    "monkeyking": "wukong",
    "chogath": "cho gath",
    "cho'gath": "cho gath",
    "drmundo": "dr mundo",
    "dr. mundo": "dr mundo",
    "kaisa": "kai sa",
    "kai'sa": "kai sa",
    "khazix": "kha zix",
    "kha'zix": "kha zix",
    "kogmaw": "kog maw",
    "kog'maw": "kog maw",
    "reksai": "rek sai",
    "rek'sai": "rek sai",
    "velkoz": "vel koz",
    "vel'koz": "vel koz",
    "belveth": "bel veth",
    "bel'veth": "bel veth",
    "ksante": "k sante",
    "k'sante": "k sante",
    "nunu & willump": "nunu",
    "nunu y willump": "nunu",
}


def normalizar_nombre_victima(nombre: str | None) -> str:
    """Normaliza nombres de campeones/víctimas: minúsculas, sin tildes, espacios colapsados y alias."""
    s = str(nombre or "").strip().lower()
    if not s:
        return ""
    s = unicodedata.normalize("NFD", s)
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    s = re.sub(r"['’._\-]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    if s in _ALIAS_VICTIMAS:
        return _ALIAS_VICTIMAS[s]
    compacto = s.replace(" ", "")
    if compacto in _ALIAS_VICTIMAS:
        return _ALIAS_VICTIMAS[compacto]
    return s


def coincide_victima(victima: str, filtro: str) -> bool:
    """Compara una víctima contra un filtro ya normalizando espacios, tildes y puntuación."""
    f_norm = normalizar_nombre_victima(filtro)
    if not f_norm:
        return True
    v_norm = normalizar_nombre_victima(victima)
    if not v_norm:
        return False
    if v_norm == f_norm:
        return True
    return v_norm.replace(" ", "") == f_norm.replace(" ", "")


def resolver_video_base_limpia(clip_dir: Path | str) -> Path:
    """Prioriza ``video.orig.mp4`` (sin gancho/CTA quemado) si existe y pesa > 0; si no, ``video.mp4``."""
    carpeta = Path(clip_dir)
    orig = carpeta / "video.orig.mp4"
    if orig.is_file() and orig.stat().st_size > 0:
        return orig
    vid = carpeta / "video.mp4"
    if vid.is_file() and vid.stat().st_size > 0:
        return vid
    raise FileNotFoundError(f"No se encontró video fuente válido en: {carpeta}")


def fusionar_ventanas(
    ventanas: list[tuple[float, float]],
    margen_fusion_s: float = MARGEN_FUSION_S,
) -> list[tuple[float, float]]:
    """Fusiona ventanas solapadas o separadas por menos de ``margen_fusion_s`` segundos."""
    limpias: list[tuple[float, float]] = []
    for item in ventanas or []:
        try:
            a, b = float(item[0]), float(item[1])
        except (TypeError, ValueError, IndexError):
            continue
        if b <= a + 0.05:
            continue
        limpias.append((max(0.0, a), b))
    if not limpias:
        return []
    limpias.sort(key=lambda x: (x[0], x[1]))
    margen = max(0.0, float(margen_fusion_s))
    fusionadas: list[tuple[float, float]] = [limpias[0]]
    for a, b in limpias[1:]:
        prev_a, prev_b = fusionadas[-1]
        if a <= prev_b + margen:
            fusionadas[-1] = (prev_a, max(prev_b, b))
        else:
            fusionadas.append((a, b))
    return [(round(a, 2), round(b, 2)) for a, b in fusionadas]


def construir_ventanas_clip(
    duracion: float,
    momentos_rel: list[float] | None,
    antes_s: float = VENTANA_ANTES_S,
    despues_s: float = VENTANA_DESPUES_S,
    margen_fusion_s: float = MARGEN_FUSION_S,
) -> list[tuple[float, float]]:
    """Construye y fusiona ventanas de impacto acotadas a ``[0, duracion]``.

    Si ``momentos_rel`` está vacío, usa el centro del clip como fallback.
    """
    dur = max(0.0, float(duracion or 0.0))
    if dur <= 0.0:
        return []
    moms = sorted(
        float(t)
        for t in (momentos_rel or [])
        if isinstance(t, (int, float)) and 0.0 <= float(t) <= dur
    )
    if not moms:
        if dur <= (antes_s + despues_s):
            return [(0.0, round(dur, 2))]
        centro = dur / 2.0
        return [(round(max(0.0, centro - antes_s), 2), round(min(dur, centro + despues_s), 2))]

    crudas = [(max(0.0, t - antes_s), min(dur, t + despues_s)) for t in moms]
    return fusionar_ventanas(crudas, margen_fusion_s=margen_fusion_s)


def _leer_meta_clip(clip_dir: Path) -> dict:
    jp = clip_dir / "metadata.json"
    if not jp.is_file():
        return {}
    try:
        data = json.loads(jp.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def extraer_victimas_clip(clip_dir: Path | str, meta: dict | None = None) -> list[str]:
    """Extrae la lista de víctimas de ``metadata.json`` (soportando lista o string)."""
    data = meta if isinstance(meta, dict) else _leer_meta_clip(Path(clip_dir))
    raw = data.get("victimas")
    if raw is None:
        raw = data.get("victima")
    out: list[str] = []
    if isinstance(raw, list):
        for v in raw:
            s = str(v or "").strip()
            if s:
                out.append(s)
    elif isinstance(raw, str) and raw.strip():
        for tok in re.split(r"[,;/]+", raw):
            s = tok.strip()
            if s:
                out.append(s)
    return out


def _listar_carpetas_clips_partida(partida_dir: Path, incluir_variantes_vN: bool = False) -> list[Path]:
    """Lista carpetas de clips válidas dentro de una partida evitando duplicar originales + _vN."""
    if not partida_dir.is_dir():
        return []
    candidatos: list[Path] = []
    for p in partida_dir.iterdir():
        if not p.is_dir():
            continue
        if p.name.startswith("_") or p.name.lower() == "montajes":
            continue
        if (p / "video.orig.mp4").is_file() or (p / "video.mp4").is_file():
            candidatos.append(p)

    if incluir_variantes_vN:
        return candidatos

    # Agrupar por familia y priorizar el clip original (base limpia) para no repetir jugadas
    por_familia: dict[str, list[tuple[int, Path]]] = {}
    for c in candidatos:
        base, ver = nombre_base_familia_clip(c.name)
        meta = _leer_meta_clip(c)
        if meta.get("clip_origen"):
            base, _ = nombre_base_familia_clip(str(meta["clip_origen"]))
        por_familia.setdefault(base, []).append((ver, c))

    elegidos: list[Path] = []
    for _base, grupo in por_familia.items():
        grupo.sort(key=lambda x: (x[0], x[1].name.lower()))
        elegidos.append(grupo[0][1])
    return elegidos


def listar_victimas_partida(partida_dir: Path | str) -> list[str]:
    """Devuelve nombres legibles únicos de víctimas presentes en los clips de una partida."""
    pdir = Path(partida_dir)
    vistos: dict[str, str] = {}
    for clip_dir in _listar_carpetas_clips_partida(pdir):
        for v in extraer_victimas_clip(clip_dir):
            clave = normalizar_nombre_victima(v)
            if clave and clave not in vistos:
                vistos[clave] = v
    return sorted(vistos.values(), key=lambda x: normalizar_nombre_victima(x))


def recolectar_segmentos_partida(
    partida_dir: Path | str,
    victima_filtro: str | None = None,
    antes_s: float = VENTANA_ANTES_S,
    despues_s: float = VENTANA_DESPUES_S,
    margen_fusion_s: float = MARGEN_FUSION_S,
    incluir_variantes_vN: bool = False,
) -> list[dict]:
    """Recolecta y ordena cronológicamente los segmentos fusionados de una partida."""
    pdir = Path(partida_dir)
    filtro_norm = normalizar_nombre_victima(victima_filtro)
    clips = _listar_carpetas_clips_partida(pdir, incluir_variantes_vN=incluir_variantes_vN)

    def _clave_crono(c: Path):
        m = _leer_meta_clip(c)
        ini = m.get("inicio")
        try:
            ini_f = float(ini) if ini is not None else float("inf")
        except (TypeError, ValueError):
            ini_f = float("inf")
        return (ini_f, c.name.lower())

    clips.sort(key=_clave_crono)
    segmentos: list[dict] = []
    for clip_dir in clips:
        meta = _leer_meta_clip(clip_dir)
        victimas = extraer_victimas_clip(clip_dir, meta)

        if filtro_norm:
            match_v = any(coincide_victima(v, filtro_norm) for v in victimas)
            if not match_v and not victimas:
                # Fallback suave sobre título/carpeta si el clip viejo no tenía lista 'victimas'
                texto_busq = normalizar_nombre_victima(
                    f"{meta.get('titulo', '')} {meta.get('descripcion', '')} {clip_dir.name}"
                )
                match_v = filtro_norm in texto_busq
            if not match_v:
                continue

        try:
            video_base = resolver_video_base_limpia(clip_dir)
        except FileNotFoundError:
            continue

        dur = 0.0
        try:
            dur = float(obtener_duracion_video(video_base))
        except Exception:
            try:
                dur = float(meta.get("duracion") or 0.0)
            except (TypeError, ValueError):
                dur = 0.0
            if dur <= 0.0 and meta.get("inicio") is not None and meta.get("fin") is not None:
                try:
                    dur = max(0.0, float(meta["fin"]) - float(meta["inicio"]))
                except (TypeError, ValueError):
                    dur = 0.0
        if dur <= 0.1:
            continue

        ventanas = construir_ventanas_clip(
            duracion=dur,
            momentos_rel=meta.get("momentos_rel"),
            antes_s=antes_s,
            despues_s=despues_s,
            margen_fusion_s=margen_fusion_s,
        )
        campeon = str(meta.get("campeon") or meta.get("champion") or "").strip()
        titulo = str(meta.get("titulo_corto") or meta.get("titulo") or clip_dir.name).strip()
        for idx_w, (w_ini, w_fin) in enumerate(ventanas, start=1):
            segmentos.append(
                {
                    "id": f"{clip_dir.name}#{idx_w}",
                    "clip_dir": str(clip_dir),
                    "clip_nombre": clip_dir.name,
                    "video_base": str(video_base),
                    "inicio": round(w_ini, 2),
                    "fin": round(w_fin, 2),
                    "duracion_clip": round(dur, 2),
                    "campeon": campeon,
                    "victimas": list(victimas),
                    "titulo": titulo,
                    "minuto_partida": str(meta.get("minuto_partida") or ""),
                    "inicio_vod": meta.get("inicio"),
                }
            )
    return segmentos


def reordenar_segmento(segmentos: list[dict], indice: int, delta: int) -> list[dict]:
    """Mueve el segmento en ``indice`` hacia arriba (``delta=-1``) o abajo (``delta=+1``)."""
    copia = [dict(s) for s in (segmentos or [])]
    n = len(copia)
    if not (0 <= indice < n):
        return copia
    nuevo = max(0, min(n - 1, indice + int(delta)))
    if nuevo == indice:
        return copia
    item = copia.pop(indice)
    copia.insert(nuevo, item)
    return copia


def actualizar_recorte_segmento(
    segmentos: list[dict],
    indice: int,
    inicio: float,
    fin: float,
) -> list[dict]:
    """Actualiza y acota ``inicio`` y ``fin`` de un segmento específico."""
    copia = [dict(s) for s in (segmentos or [])]
    if not (0 <= indice < len(copia)):
        return copia
    seg = copia[indice]
    dur_max = float(seg.get("duracion_clip") or 0.0)
    ini = max(0.0, float(inicio))
    fin_v = float(fin)
    if dur_max > 0.0:
        ini = min(ini, max(0.0, dur_max - 0.2))
        fin_v = min(dur_max, fin_v)
    if fin_v <= ini + 0.2:
        fin_v = min(dur_max, ini + 0.5) if dur_max > 0.0 else (ini + 0.5)
    seg["inicio"] = round(ini, 2)
    seg["fin"] = round(fin_v, 2)
    return copia


def sugerir_gancho_montaje(
    segmentos: list[dict],
    victima_filtro: str | None = None,
    campeon: str | None = None,
) -> str:
    """Genera un gancho sugerido sin emojis a partir de la víctima filtrada o los segmentos."""
    n = len(segmentos or [])
    v_raw = str(victima_filtro or "").strip()
    if v_raw:
        # Preservar capitalización linda si coincide con alguna víctima de los segmentos
        v_disp = v_raw
        for seg in segmentos or []:
            for v in seg.get("victimas") or []:
                if coincide_victima(v, v_raw):
                    v_disp = v
                    break
        texto = f"Arruinándole la partida a {v_disp}"
        return sanitizar_texto_overlay(texto)

    champ = str(campeon or "").strip()
    if not champ:
        for seg in segmentos or []:
            if seg.get("campeon"):
                champ = str(seg["campeon"]).strip()
                break
    if champ and n >= 2:
        return sanitizar_texto_overlay(f"Domando la partida con {champ} ({n} jugadas)")
    if champ:
        return sanitizar_texto_overlay(f"Lo mejor de {champ} en esta partida")
    return sanitizar_texto_overlay(f"Las {max(1, n)} mejores jugadas de la partida")


def generar_contador_png(
    indice: int,
    total: int,
    salida: Path | str,
    font_size: int = 38,
) -> Path:
    """Genera un PNG RGBA compacto y transparente con el contador ``indice/total`` (sin drawtext)."""
    from PIL import Image, ImageDraw

    texto = f"{int(indice)}/{max(1, int(total))}"
    font = _cargar_fuente_overlay(font_size)
    dummy = Image.new("RGBA", (10, 10), (0, 0, 0, 0))
    d0 = ImageDraw.Draw(dummy)
    try:
        bb = d0.textbbox((0, 0), texto, font=font)
        tw = max(1, bb[2] - bb[0])
        th = max(1, bb[3] - bb[1])
    except Exception:
        bb = (0, 0, len(texto) * 22, font_size)
        tw, th = bb[2], bb[3]

    pad_x, pad_y = 26, 14
    w = max(96, tw + pad_x * 2)
    h = max(56, th + pad_y * 2)
    # Asegurar dimensiones pares para FFmpeg
    w += w % 2
    h += h % 2

    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle(
        [2, 2, w - 3, h - 3],
        radius=h // 2,
        fill=(14, 17, 24, 215),
        outline=(212, 175, 55, 240),
        width=3,
    )
    tx = (w - tw) // 2 - bb[0]
    ty = (h - th) // 2 - bb[1]
    draw.text(
        (tx, ty),
        texto,
        font=font,
        fill=(255, 255, 255, 255),
        stroke_width=1,
        stroke_fill=(0, 0, 0, 180),
    )
    out = Path(salida)
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out, format="PNG")
    return out


def _sanitizar_nombre_carpeta(nombre: str) -> str:
    s = unicodedata.normalize("NFD", str(nombre or "Montaje"))
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    s = re.sub(r"[^A-Za-z0-9_\- ]+", "", s).strip()
    s = re.sub(r"\s+", "_", s)
    return s[:64] or "Montaje"


def _resolver_carpeta_salida_montaje(
    segmentos: list[dict],
    salida_dir: Path | str | None = None,
    nombre_montaje: str | None = None,
    clips_dir: Path | str | None = None,
    vod_nombre: str | None = None,
) -> Path:
    if salida_dir is not None:
        base = Path(salida_dir)
        base.mkdir(parents=True, exist_ok=True)
        return base

    raiz_clips = Path(clips_dir) if clips_dir is not None else CLIPS_DIR
    vod_carp = str(vod_nombre or "").strip()
    if not vod_carp and segmentos:
        try:
            c0 = Path(segmentos[0]["clip_dir"]).resolve()
            rel = c0.relative_to(raiz_clips.resolve())
            if len(rel.parts) >= 2:
                vod_carp = rel.parts[0]
        except Exception:
            vod_carp = ""

    montajes_root = (raiz_clips / vod_carp / "Montajes") if vod_carp else (raiz_clips / "Montajes")
    montajes_root.mkdir(parents=True, exist_ok=True)
    base_name = _sanitizar_nombre_carpeta(nombre_montaje or "Montaje_Partida")
    cand = montajes_root / base_name
    n = 2
    while cand.exists():
        cand = montajes_root / f"{base_name}_{n}"
        n += 1
    cand.mkdir(parents=True, exist_ok=False)
    return cand


def compilar_montaje(
    segmentos: list[dict],
    salida_dir: Path | str | None = None,
    nombre_montaje: str | None = None,
    gancho_texto: str | None = None,
    cta_texto: str | None = None,
    mostrar_contador: bool = True,
    aplicar_overlays: bool = True,
    config: dict | None = None,
    clips_dir: Path | str | None = None,
    vod_nombre: str | None = None,
    victima_filtro: str | None = None,
) -> Path:
    """Compila segmentos ordenados en un montaje 1080x1920 con contador PNG 1/N y gancho/CTA único.

    Devuelve la carpeta destino del montaje (con ``video.mp4`` y ``metadata.json``).
    """
    if not segmentos:
        raise ValueError("No hay segmentos para compilar el montaje.")

    cfg = config if isinstance(config, dict) else _cargar_config_seguro()
    lay = obtener_layout_activo(cfg)
    gameplay_y = int(lay.get("gameplay_y", 640) or 640)
    y_badge = max(20, min(HEIGHT_V - 120, gameplay_y + 20))

    dest_dir = _resolver_carpeta_salida_montaje(
        segmentos=segmentos,
        salida_dir=salida_dir,
        nombre_montaje=nombre_montaje,
        clips_dir=clips_dir,
        vod_nombre=vod_nombre,
    )
    video_out = dest_dir / "video.mp4"
    ffmpeg_bin = str(FFMPEG_PATH or "ffmpeg")
    total = len(segmentos)

    tmp_root = Path(tempfile.mkdtemp(prefix="clipslol_montaje_"))
    try:
        rutas_partes: list[Path] = []
        segmentos_meta: list[dict] = []

        for idx, seg in enumerate(segmentos, start=1):
            clip_dir_s = seg.get("clip_dir")
            if clip_dir_s and Path(clip_dir_s).is_dir():
                video_src = resolver_video_base_limpia(clip_dir_s)
            else:
                video_src = Path(seg["video_base"])
                if not video_src.is_file():
                    raise FileNotFoundError(f"Video base no encontrado: {video_src}")

            ini = max(0.0, float(seg.get("inicio", 0.0)))
            fin = float(seg.get("fin", 0.0))
            if fin <= ini + 0.05:
                dur_v = obtener_duracion_video(video_src)
                fin = max(ini + 0.5, dur_v)
            seg_dur = max(0.2, fin - ini)
            tiene_audio = _tiene_audio_video(video_src)

            cmd = [
                ffmpeg_bin, "-y",
                "-ss", f"{ini:.3f}",
                "-t", f"{seg_dur:.3f}",
                "-i", str(video_src),
            ]
            next_idx = 1
            badge_idx = None
            if mostrar_contador:
                png_badge = generar_contador_png(idx, total, tmp_root / f"badge_{idx}.png")
                cmd += ["-i", str(png_badge)]
                badge_idx = next_idx
                next_idx += 1

            anull_idx = None
            if not tiene_audio:
                cmd += [
                    "-f", "lavfi",
                    "-t", f"{seg_dur:.3f}",
                    "-i", "anullsrc=channel_layout=stereo:sample_rate=48000",
                ]
                anull_idx = next_idx
                next_idx += 1

            vf_partes = [
                f"[0:v]scale={WIDTH_V}:{HEIGHT_V}:force_original_aspect_ratio=increase,"
                f"crop={WIDTH_V}:{HEIGHT_V},fps=30,setsar=1,"
                f"trim=duration={seg_dur:.3f},setpts=PTS-STARTPTS[vbase]"
            ]
            if badge_idx is not None:
                vf_partes.append(f"[vbase][{badge_idx}:v]overlay=28:{y_badge}:format=auto,format=yuv420p[vout]")
            else:
                vf_partes.append("[vbase]format=yuv420p[vout]")

            if tiene_audio:
                vf_partes.append(
                    f"[0:a:0]asetpts=PTS-STARTPTS,atrim=duration={seg_dur:.3f},"
                    f"asetpts=PTS-STARTPTS,aresample=async=1:first_pts=0[aout]"
                )
            else:
                vf_partes.append(
                    f"[{anull_idx}:a:0]asetpts=PTS-STARTPTS,atrim=duration={seg_dur:.3f},"
                    f"asetpts=PTS-STARTPTS[aout]"
                )

            parte_mp4 = tmp_root / f"seg_{idx:03d}.mp4"
            cmd += [
                "-filter_complex", ";".join(vf_partes),
                "-map", "[vout]",
                "-map", "[aout]",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                "-pix_fmt", "yuv420p", "-r", "30",
                "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
                "-loglevel", "error",
                str(parte_mp4),
            ]
            r = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=240,
                creationflags=SUBPROCESS_CREATIONFLAGS,
            )
            if r.returncode != 0 or not parte_mp4.is_file() or parte_mp4.stat().st_size == 0:
                raise RuntimeError(f"FFmpeg falló en segmento {idx}/{total}: {(r.stderr or '').strip()}")

            rutas_partes.append(parte_mp4)
            segmentos_meta.append(
                {
                    "orden": idx,
                    "clip_nombre": str(seg.get("clip_nombre") or video_src.parent.name),
                    "inicio": round(ini, 2),
                    "fin": round(fin, 2),
                    "duracion": round(seg_dur, 2),
                    "victimas": list(seg.get("victimas") or []),
                }
            )

        # Concatenar segmentos ya normalizados
        concat_txt = tmp_root / "concat_list.txt"
        lineas_concat = []
        for p_seg in rutas_partes:
            ruta_ok = p_seg.resolve().as_posix().replace("'", "'\\''")
            lineas_concat.append(f"file '{ruta_ok}'")
        concat_txt.write_text("\n".join(lineas_concat) + "\n", encoding="utf-8")

        tmp_final = dest_dir / "video.part.mp4"
        cmd_concat = [
            ffmpeg_bin, "-y",
            "-f", "concat", "-safe", "0",
            "-i", str(concat_txt),
            "-c:v", "copy",
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
            "-af", "aresample=async=1:first_pts=0",
            "-movflags", "+faststart",
            "-loglevel", "error",
            str(tmp_final),
        ]
        rc = subprocess.run(
            cmd_concat,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=240,
            creationflags=SUBPROCESS_CREATIONFLAGS,
        )
        if rc.returncode != 0 or not tmp_final.is_file() or tmp_final.stat().st_size == 0:
            raise RuntimeError(f"FFmpeg falló concatenando montaje: {(rc.stderr or '').strip()}")

        os.replace(tmp_final, video_out)

        # Respaldar base limpia y aplicar gancho/CTA único al final
        gancho_clean = sanitizar_texto_overlay(gancho_texto) if gancho_texto else ""
        cta_clean = sanitizar_texto_overlay(cta_texto) if cta_texto else ""
        if aplicar_overlays and (gancho_clean or cta_clean):
            try:
                shutil.copy2(video_out, dest_dir / "video.orig.mp4")
            except OSError:
                pass
            fn_ov = _resolver_inyectar_overlays_clip()
            if fn_ov is not None:
                try:
                    fn_ov(
                        video_out,
                        gancho_texto=gancho_clean or None,
                        cta_texto=cta_clean or None,
                        config=cfg,
                    )
                except Exception as e_ov:
                    print(f"⚠️ Aviso aplicando overlays en montaje {dest_dir.name}: {e_ov}")

        try:
            dur_final = round(obtener_duracion_video(video_out), 2)
        except Exception:
            dur_final = round(sum(s["duracion"] for s in segmentos_meta), 2)

        campeon_ref = next((str(s.get("campeon") or "").strip() for s in segmentos if s.get("campeon")), "")
        victimas_unicas: list[str] = []
        vistos_v: set[str] = set()
        for s in segmentos:
            for v in s.get("victimas") or []:
                nv = normalizar_nombre_victima(v)
                if nv and nv not in vistos_v:
                    vistos_v.add(nv)
                    victimas_unicas.append(v)

        titulo_final = gancho_clean or nombre_montaje or f"Montaje ({total} jugadas)"
        meta_montaje = {
            "titulo": titulo_final,
            "titulo_corto": titulo_final,
            "titulo_yt": titulo_final,
            "es_montaje": True,
            "campeon": campeon_ref,
            "victimas": victimas_unicas,
            "victima_filtro": str(victima_filtro or "").strip(),
            "mostrar_contador": bool(mostrar_contador),
            "cantidad_segmentos": total,
            "segmentos": segmentos_meta,
            "duracion": dur_final,
            "gancho": gancho_clean,
            "gancho_overlay": gancho_clean,
            "texto_portada": gancho_clean,
            "cta": cta_clean,
            "cta_overlay": cta_clean,
        }
        (dest_dir / "metadata.json").write_text(
            json.dumps(meta_montaje, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        (dest_dir / "metadata.txt").write_text(
            f"TÍTULO:\n{titulo_final}\n\nDESCRIPCIÓN / RAZÓN:\nMontaje de {total} jugadas.\n",
            encoding="utf-8",
        )
        return dest_dir
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)
