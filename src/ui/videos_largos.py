"""ui/videos_largos.py — Pestaña 'Videos Largos' (detección de partidas por VOD, edición de cortes y render MP4)."""

from __future__ import annotations

import gc
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import unicodedata
import webbrowser
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from typing import Any

import flet as ft

from gameplay_largo import (
    EARLY_GAME_PROTEGIDO_DEFAULT_S,
    MIN_CORTE_DEFAULT_S,
    MIN_HUECO_FUSION_DEFAULT_S,
    POST_EVENTO_DEFAULT_S,
    PRE_EVENTO_DEFAULT_S,
    analizar_actividad_tramos,
    cargar_plan_cortes,
    detectar_partidas_vod,
    evaluar_tramo_dudoso_ia,
    generar_capitulos_youtube,
    generar_plan_cortes,
    guardar_plan_cortes,
    renderizar_partida_larga,
)
from generador_miniatura_yt import (
    PLANTILLAS_ESTILO,
    buscar_items_bilingue,
    cargar_catalogo_items,
    eliminar_reaccion_favorita,
    generar_pack_miniaturas_dinamicas,
    generar_variante_miniatura_dinamica,
    guardar_reaccion_favorita,
    listar_campeones_ddragon,
    listar_reacciones_favoritas,
    listar_skins_campeon,
    renderizar_miniatura_yt,
    sugerir_textos_pack_dinamico,
)
from subir_video_largo import (
    TOKEN_LARGOS_DEFAULT,
    obtener_ultima_subida,
    subir_video_largo,
)
from ui.tema import (
    AMBER,
    BORDER,
    CONSOLA_BG,
    CYAN,
    GOLD,
    GREEN,
    MUTED,
    RED,
    SURFACE,
    SURFACE_ALT,
    TEXT,
    abrir_dialogo,
    badge_estado,
    boton,
    cerrar_dialogo,
    mostrar_toast,
    subtitulo,
    tarjeta,
    titulo_seccion,
)

_VIDEO_EXTS = {".mp4", ".mkv", ".webm", ".mov", ".flv", ".ts", ".m4v"}
_RE_FECHA_VOD = re.compile(
    r"(20\d{2})[-_]?(\d{2})[-_]?(\d{2})[ _T-](\d{2})[-_:](\d{2})[-_:](\d{2})"
)
_RE_SRT_TIEMPO = re.compile(
    r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})\s*-->\s*(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})"
)
_EVENTOS_CLAVE_PARTIDA = frozenset(
    {
        "ChampionKill",
        "Multikill",
        "Ace",
        "DragonKill",
        "BaronKill",
        "HeraldKill",
        "AtakhanKill",
        "TurretKilled",
        "InhibKilled",
        "FirstBlood",
        "FirstBrick",
        "GameEnd",
    }
)


def _fmt_mmss(segundos: float) -> str:
    s = max(0, int(round(float(segundos))))
    mm, ss = divmod(s, 60)
    return f"{mm:02d}:{ss:02d}"


def _sanitizar_slug(texto: str, fallback: str = "Partida") -> str:
    limpio = re.sub(r"[^\wÁ-ÿ-]+", "_", str(texto or "").strip())
    limpio = re.sub(r"_+", "_", limpio).strip("_")
    return limpio or fallback


def _nombre_vod_salida(vod_path: Path) -> str:
    padre = vod_path.parent.name
    if padre.startswith("VOD_"):
        return _sanitizar_slug(padre, fallback="VOD")
    return _sanitizar_slug(vod_path.stem, fallback="VOD")


def _nombre_mp4_partida(indice: int, campeon: str, rival: str) -> str:
    camp = _sanitizar_slug(campeon, fallback="Campeon")
    riv = _sanitizar_slug(rival, fallback="") if str(rival or "").strip() else ""
    if riv:
        return f"{int(indice):02d}_{camp}_vs_{riv}.mp4"
    return f"{int(indice):02d}_{camp}.mp4"


def _listar_vods_completos(vods_dir: Path, escanear_vods_fn=None) -> list[tuple[Path, str]]:
    vistos: set[Path] = set()
    encontrados: list[tuple[float, Path, str]] = []

    def _registrar(p: Path, etiqueta: str) -> None:
        try:
            res = p.resolve()
        except OSError:
            res = p
        if res in vistos or not p.is_file() or p.suffix.lower() not in _VIDEO_EXTS:
            return
        vistos.add(res)
        try:
            mt = float(p.stat().st_mtime)
        except OSError:
            mt = 0.0
        encontrados.append((mt, p, etiqueta))

    if callable(escanear_vods_fn):
        try:
            for ruta_v, etiq_v in escanear_vods_fn(vods_dir):
                _registrar(Path(ruta_v), str(etiq_v))
        except Exception:
            pass

    if vods_dir.is_dir():
        try:
            for item in vods_dir.iterdir():
                if item.is_file() and item.suffix.lower() in _VIDEO_EXTS:
                    _registrar(item, item.name)
                elif item.is_dir() and not item.name.startswith("_"):
                    for sub in sorted(item.iterdir(), key=lambda x: x.name.lower()):
                        if sub.is_file() and sub.suffix.lower() in _VIDEO_EXTS:
                            _registrar(sub, f"{item.name} / {sub.name}")
        except OSError:
            pass

    encontrados.sort(key=lambda t: (t[0], t[2]), reverse=True)
    return [(p, etiq) for _, p, etiq in encontrados]


def _extraer_epoch_nombre(vod_path: Path) -> float | None:
    for texto in (vod_path.stem, vod_path.parent.name):
        m = _RE_FECHA_VOD.search(str(texto or ""))
        if not m:
            continue
        try:
            yy, mo, dd, hh, mi, ss = (int(g) for g in m.groups())
            return datetime(yy, mo, dd, hh, mi, ss).timestamp()
        except ValueError:
            continue
    return None


def _extraer_creation_time_ffprobe(vod_path: Path, ffprobe_bin: str, sin_ventana: int) -> float | None:
    try:
        r = subprocess.run(
            [
                ffprobe_bin,
                "-v",
                "error",
                "-show_entries",
                "format_tags=creation_time",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(vod_path),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
            creationflags=sin_ventana,
        )
        if r.returncode == 0:
            raw = (r.stdout or "").strip()
            if raw:
                dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                return dt.timestamp()
    except Exception:
        pass
    return None


def _inferir_inicio_y_duracion_vod(
    vod_path: Path,
    obtener_duracion_fn,
    ffprobe_bin: str,
    sin_ventana: int,
) -> tuple[float, float]:
    duracion_s = float(obtener_duracion_fn(vod_path))
    if duracion_s <= 0.0:
        raise RuntimeError(f"Duración inválida para el VOD: {vod_path.name}")

    ep_nombre = _extraer_epoch_nombre(vod_path)
    if ep_nombre is not None:
        return ep_nombre, duracion_s

    ep_probe = _extraer_creation_time_ffprobe(vod_path, ffprobe_bin, sin_ventana)
    if ep_probe is not None:
        return ep_probe, duracion_s

    st = vod_path.stat()
    return float(st.st_mtime) - duracion_s, duracion_s


def _nombre_base_jugador(nombre: Any) -> str:
    return str(nombre or "").split("#")[0].strip().lower()


def _extraer_eventos_y_muertes_partida(
    archivo_jsonl: str,
    vod_inicio_epoch: float,
    inicio_vod_s: float,
    fin_vod_s: float,
) -> tuple[list[dict], list[tuple[float, float]]]:
    """Extrae los eventos clave en segundos del VOD y las ventanas estimadas de pantalla gris por muerte."""
    p = Path(archivo_jsonl)
    if not p.is_file():
        return [], []
    try:
        lineas = p.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return [], []

    inicio_partida_epoch: float | None = None
    jugador_raw = ""
    jugadores: list[dict] = []
    eventos_raw: list[dict] = []
    vistos: set[Any] = set()

    for ln in lineas:
        ls = ln.strip()
        if not ls:
            continue
        try:
            obj = json.loads(ls)
        except (ValueError, json.JSONDecodeError):
            continue
        if not isinstance(obj, dict):
            continue
        tipo = obj.get("tipo")
        if tipo == "meta":
            if obj.get("inicio_epoch") is not None:
                try:
                    inicio_partida_epoch = float(obj["inicio_epoch"])
                except (TypeError, ValueError):
                    pass
            if obj.get("jugador"):
                jugador_raw = str(obj["jugador"]).strip()
            if isinstance(obj.get("jugadores"), list) and obj["jugadores"]:
                jugadores = obj["jugadores"]
        elif tipo == "evento" and isinstance(obj.get("ev"), dict):
            eid = obj["ev"].get("EventID")
            if eid is not None:
                if eid in vistos:
                    continue
                vistos.add(eid)
            eventos_raw.append(obj)

    yo_base = _nombre_base_jugador(jugador_raw)
    yo_aliases: set[str] = {yo_base} if yo_base else set()
    for j in jugadores:
        if not isinstance(j, dict):
            continue
        noms = {_nombre_base_jugador(n) for n in (j.get("nombres") or [])}
        noms.discard("")
        if yo_base and yo_base in noms:
            yo_aliases |= noms
            break

    eventos_vod: list[dict] = []
    tiempos_acciones_propias: list[float] = []
    muertes_detectadas: list[tuple[float, float]] = []

    for item in eventos_raw:
        ev = item["ev"]
        nombre_ev = str(ev.get("EventName") or "").strip()
        ep_val: float | None = None
        if item.get("epoch") is not None:
            try:
                ep_val = float(item["epoch"])
            except (TypeError, ValueError):
                ep_val = None
        if ep_val is None and inicio_partida_epoch is not None:
            gt_raw = item.get("game_time") if item.get("game_time") is not None else ev.get("EventTime")
            if gt_raw is not None:
                try:
                    ep_val = inicio_partida_epoch + max(0.0, float(gt_raw))
                except (TypeError, ValueError):
                    ep_val = None
        if ep_val is None:
            continue

        t_vod = ep_val - float(vod_inicio_epoch)
        if t_vod < inicio_vod_s - 10.0 or t_vod > fin_vod_s + 10.0:
            continue

        gt_s = 0.0
        try:
            gt_s = float(item.get("game_time") if item.get("game_time") is not None else ev.get("EventTime", 0.0))
        except (TypeError, ValueError):
            gt_s = 0.0

        if nombre_ev == "ChampionKill":
            killer = _nombre_base_jugador(ev.get("KillerName"))
            victim = _nombre_base_jugador(ev.get("VictimName"))
            assisters = {_nombre_base_jugador(a) for a in (ev.get("Assisters") or [])} - {""}
            participa = not yo_aliases or (killer in yo_aliases) or (victim in yo_aliases) or bool(assisters & yo_aliases)
            if participa:
                eventos_vod.append({"vod_s": round(t_vod, 3), "EventName": nombre_ev})
            if yo_aliases and ((killer in yo_aliases) or bool(assisters & yo_aliases)):
                tiempos_acciones_propias.append(t_vod)
            if yo_aliases and victim in yo_aliases:
                # Estimación de pantalla gris según minuto de partida (10s early -> ~52s late)
                respawn_s = min(54.0, 10.0 + (max(0.0, gt_s) / 60.0) * 1.2)
                muertes_detectadas.append((t_vod, respawn_s))
        elif nombre_ev in _EVENTOS_CLAVE_PARTIDA:
            eventos_vod.append({"vod_s": round(t_vod, 3), "EventName": nombre_ev})

    tiempos_acciones_propias.sort()
    muertes_vod_s: list[tuple[float, float]] = []
    for t_muerte, respawn_s in muertes_detectadas:
        ini_gris = max(inicio_vod_s, t_muerte + 1.5)
        fin_gris = min(fin_vod_s, t_muerte + respawn_s)
        for t_acc in tiempos_acciones_propias:
            if t_acc > t_muerte + 2.5:
                fin_gris = min(fin_gris, t_acc - 2.0)
                break
        if fin_gris - ini_gris >= 4.0:
            muertes_vod_s.append((round(ini_gris, 3), round(fin_gris, 3)))

    return eventos_vod, muertes_vod_s


_ALUCINACIONES_WHISPER_RE = re.compile(
    r"(?i)(?:cc\s+por\s+antarctica|amara\.org|subt[íi]tulos\s+(?:realizados|por|de)|"
    r"gracias\s+por\s+ver|suscr[íi]bete\s+al\s+canal|transcripci[óo]n\s+por|"
    r"^\s*(?:gracias|muchas\s+gracias|suscr[íi]bete|m[úu]sica|aplausos|risas)\.?\s*$)"
)


def _es_alucinacion_whisper(texto: str) -> bool:
    t = str(texto or "").strip()
    if not t:
        return True
    return bool(_ALUCINACIONES_WHISPER_RE.search(t))


def _parsear_srt_texto(contenido: str) -> list[dict]:
    segmentos: list[dict] = []
    bloques = re.split(r"\r?\n\s*\r?\n", str(contenido or "").strip())
    for bloque in bloques:
        lineas = [ln.strip() for ln in bloque.splitlines() if ln.strip()]
        if len(lineas) < 2:
            continue
        idx_t = 0
        m = _RE_SRT_TIEMPO.search(lineas[0])
        if not m and len(lineas) >= 3:
            idx_t = 1
            m = _RE_SRT_TIEMPO.search(lineas[1])
        if not m:
            continue
        h1, m1, s1, ms1, h2, m2, s2, ms2 = m.groups()
        ini = int(h1) * 3600 + int(m1) * 60 + int(s1) + int(ms1.ljust(3, "0")[:3]) / 1000.0
        fin = int(h2) * 3600 + int(m2) * 60 + int(s2) + int(ms2.ljust(3, "0")[:3]) / 1000.0
        texto = " ".join(lineas[idx_t + 1 :]).strip()
        if texto and fin > ini and not _es_alucinacion_whisper(texto):
            segmentos.append({"inicio": round(ini, 3), "fin": round(fin, 3), "texto": texto})
    return segmentos


def _cargar_segmentos_srt_vod(vod_path: Path, base_dir: Path) -> list[dict]:
    ventanas_dir = vod_path.with_suffix(".ventanas")
    candidatos = [
        vod_path.with_suffix(".srt"),
        ventanas_dir / "ventanas.srt",
        vod_path.parent / "subtitulos.srt",
        vod_path.parent / "transcripcion.srt",
        vod_path.parent / "audio.srt",
        base_dir / "cache" / f"{vod_path.stem}.srt",
    ]
    for cand in candidatos:
        if cand.is_file():
            try:
                segs = _parsear_srt_texto(cand.read_text(encoding="utf-8", errors="replace"))
                if segs:
                    return segs
            except OSError:
                continue
    if ventanas_dir.is_dir():
        segs_vent: list[dict] = []
        for cand_v in sorted(ventanas_dir.glob("v_*.srt")):
            try:
                segs_vent.extend(_parsear_srt_texto(cand_v.read_text(encoding="utf-8", errors="replace")))
            except OSError:
                continue
        if segs_vent:
            return sorted(segs_vent, key=lambda s: float(s.get("inicio", 0.0)))
    return []


def _complemento_cortes(
    inicio_s: float,
    fin_s: float,
    cortes_activos: list[dict],
) -> list[dict]:
    """Reconstruye tramos_conservar como complemento exacto de los tramos_cortar tildados."""
    if fin_s <= inicio_s:
        return []
    ordenados = sorted(
        (
            (max(inicio_s, float(c["inicio"])), min(fin_s, float(c["fin"])))
            for c in cortes_activos
            if float(c["fin"]) > float(c["inicio"])
        ),
        key=lambda x: (x[0], x[1]),
    )
    conservar: list[dict] = []
    cursor = float(inicio_s)
    for c_ini, c_fin in ordenados:
        if c_fin <= cursor + 1e-6:
            continue
        if c_ini > cursor + 1e-6:
            tramo_fin = min(fin_s, c_ini)
            conservar.append(
                {
                    "inicio": round(cursor, 3),
                    "fin": round(tramo_fin, 3),
                    "duracion_s": round(tramo_fin - cursor, 3),
                }
            )
        cursor = max(cursor, c_fin)
        if cursor >= fin_s - 1e-6:
            break
    if fin_s - cursor > 1e-6:
        conservar.append(
            {
                "inicio": round(cursor, 3),
                "fin": round(fin_s, 3),
                "duracion_s": round(fin_s - cursor, 3),
            }
        )
    return conservar


def _construir_panel_subida_yt(
    *,
    page: Any,
    dispatch_ui_fn: Any,
    log_fn: Any,
    base_dir: Path,
    carpeta_salida_vod: Path,
    ruta_plan_especifico: Path,
    indice: int,
    campeon: str,
    camp_slug: str,
    rival_fn: Any,
    kda_str: str,
    on_subido_ok: Any,
    descripcion_fn: Any = None,
    abrir_en_explorador: Any = None,
    embebido: bool = False,
) -> ft.Control:
    """Panel aislado para subir únicamente el video largo renderizado a YouTube."""
    ultima_prev = obtener_ultima_subida(ruta_plan_especifico)
    estado_s: dict[str, Any] = {"subiendo": False, "desc_editada": False}

    riv_ini = str(rival_fn() or "").strip()
    titulo_default = f"{campeon} vs {riv_ini} ({kda_str}) | Gameplay LoL" if riv_ini else f"{campeon} ({kda_str}) | Gameplay LoL"
    desc_inicial = ""
    if callable(descripcion_fn):
        try:
            desc_inicial = str(descripcion_fn() or "").strip()
        except Exception:
            desc_inicial = ""

    txt_yt_titulo = ft.TextField(
        label="Título de YouTube",
        value=titulo_default,
        max_length=100,
        filled=True,
        fill_color=SURFACE_ALT,
        border=ft.OutlineInputBorder(border_radius=8, side=ft.BorderSide(1, BORDER)),
        border_color=BORDER,
        focused_border_color=GOLD,
        border_radius=8,
        text_size=12.5,
        label_style=ft.TextStyle(size=11.5, color=MUTED),
        dense=True,
        expand=True,
    )

    def _on_desc_change(_e=None) -> None:
        estado_s["desc_editada"] = True

    txt_yt_descripcion = ft.TextField(
        label="Descripción y capítulos automáticos de YouTube",
        value=desc_inicial,
        multiline=True,
        min_lines=4,
        max_lines=7,
        filled=True,
        fill_color=SURFACE_ALT,
        border=ft.OutlineInputBorder(border_radius=8, side=ft.BorderSide(1, BORDER)),
        border_color=BORDER,
        focused_border_color=GOLD,
        border_radius=8,
        text_size=11.5,
        label_style=ft.TextStyle(size=11, color=MUTED),
        dense=True,
        expand=True,
        on_change=_on_desc_change,
    )

    def _refrescar_capitulos_desc(forzar: bool = False) -> None:
        if not callable(descripcion_fn):
            return
        if not forzar and estado_s.get("desc_editada") and str(txt_yt_descripcion.value or "").strip():
            return
        try:
            nueva_desc = str(descripcion_fn() or "").strip()
        except Exception:
            nueva_desc = ""
        if nueva_desc:
            txt_yt_descripcion.value = nueva_desc
            if forzar:
                estado_s["desc_editada"] = False
                mostrar_toast("Capítulos actualizados según los cortes activos", page=page)
            try:
                page.update()
            except Exception:
                pass

    btn_refrescar_caps = ft.TextButton(
        content="Actualizar capítulos",
        on_click=lambda _e: _refrescar_capitulos_desc(forzar=True),
    )

    dd_privacidad = ft.Dropdown(
        label="Privacidad",
        value="private",
        options=[
            ft.DropdownOption(key="private", text="Privado"),
            ft.DropdownOption(key="unlisted", text="Oculto (link)"),
            ft.DropdownOption(key="public", text="Público"),
        ],
        filled=True,
        fill_color=SURFACE_ALT,
        border={
            ft.ControlState.DEFAULT: ft.OutlineInputBorder(border_radius=8, side=ft.BorderSide(1, BORDER)),
            ft.ControlState.FOCUSED: ft.OutlineInputBorder(border_radius=8, side=ft.BorderSide(1.5, GOLD)),
        },
        text_size=12.5,
        label_style=ft.TextStyle(size=11.5, color=MUTED),
        width=165,
        dense=True,
    )

    txt_publish_at = ft.TextField(
        label="Programar (opcional, fuerza Privado)",
        hint_text="YYYY-MM-DD HH:MM (ej: 2026-12-20 18:00)",
        filled=True,
        fill_color=SURFACE_ALT,
        border=ft.OutlineInputBorder(border_radius=8, side=ft.BorderSide(1, BORDER)),
        border_color=BORDER,
        focused_border_color=GOLD,
        border_radius=8,
        text_size=12,
        label_style=ft.TextStyle(size=11.5, color=MUTED),
        width=260,
        dense=True,
    )

    txt_token_path = ft.TextField(
        label="Token OAuth aislado (opcional)",
        value=str(base_dir / TOKEN_LARGOS_DEFAULT.name),
        filled=True,
        fill_color=SURFACE_ALT,
        border=ft.OutlineInputBorder(border_radius=8, side=ft.BorderSide(1, BORDER)),
        border_color=BORDER,
        focused_border_color=GOLD,
        border_radius=8,
        text_size=11.5,
        label_style=ft.TextStyle(size=11, color=MUTED),
        dense=True,
        expand=True,
    )

    barra_subida = ft.ProgressBar(value=0.0, visible=False, color=GOLD, bgcolor=SURFACE)
    ring_subida = ft.ProgressRing(width=14, height=14, stroke_width=2, color=GOLD, visible=False)
    lbl_estado_subida = ft.Text(
        f"Ya subido: {ultima_prev.get('url', '')}" if ultima_prev else "No mezcla la cola de Shorts ni TikTok.",
        size=11.5,
        color=GREEN if ultima_prev else MUTED,
        selectable=True,
    )

    btn_ver_yt = ft.TextButton(
        content="Abrir en YouTube",
        visible=bool(ultima_prev and ultima_prev.get("url")),
        on_click=lambda _e: webbrowser.open(str((ultima_prev or {}).get("url") or "")),
    )

    _vid_id_ini = str((ultima_prev or {}).get("video_id") or "").strip()
    btn_studio_exp = ft.TextButton(
        content="Experimentos Studio",
        icon=ft.Icons.SCIENCE,
        tooltip="Abre YouTube Studio para cargar las 3 miniaturas en Miniaturas dinámicas / Prueba A/B",
        visible=bool(_vid_id_ini),
        on_click=lambda _e, vid=_vid_id_ini: webbrowser.open(f"https://studio.youtube.com/video/{vid}/edit"),
    )
    btn_carpeta_mini = ft.TextButton(
        content="Carpeta miniaturas",
        icon=ft.Icons.FOLDER_OPEN,
        visible=callable(abrir_en_explorador),
        on_click=lambda _e: abrir_en_explorador(carpeta_salida_vod) if callable(abrir_en_explorador) else None,
    )

    btn_subir = boton(
        "Subir solo video largo",
        icono=ft.Icons.CLOUD_UPLOAD,
        primario=False,
    )

    def _lanzar_subida(_e=None) -> None:
        if estado_s["subiendo"]:
            return
        rival_sel = str(rival_fn() or "").strip()
        nom_mp4 = _nombre_mp4_partida(indice, campeon, rival_sel)
        video_mp4 = carpeta_salida_vod / nom_mp4
        if not video_mp4.is_file():
            mostrar_toast(f"Primero renderizá {nom_mp4} antes de subirlo.", tipo="error", page=page)
            lbl_estado_subida.value = f"Falta el MP4 renderizado: {nom_mp4}"
            lbl_estado_subida.color = AMBER
            try:
                page.update()
            except Exception:
                pass
            return

        miniatura_jpg = carpeta_salida_vod / f"{indice:02d}_{camp_slug}_miniatura.jpg"
        thumb_arg = miniatura_jpg if miniatura_jpg.is_file() else None
        tok_str = str(txt_token_path.value or "").strip()
        tok_arg = Path(tok_str) if tok_str else (base_dir / TOKEN_LARGOS_DEFAULT.name)
        secrets_arg = base_dir / "client_secrets.json"

        titulo_sub = str(txt_yt_titulo.value or titulo_default).strip()
        desc_sub = str(txt_yt_descripcion.value or "").strip()
        if not desc_sub and callable(descripcion_fn):
            try:
                desc_sub = str(descripcion_fn() or "").strip()
            except Exception:
                desc_sub = ""
        priv_sub = str(dd_privacidad.value or "private")
        pub_at_sub = str(txt_publish_at.value or "").strip() or None

        estado_s["subiendo"] = True
        btn_subir.disabled = True
        btn_subir.content = "Subiendo..."
        barra_subida.visible = True
        barra_subida.value = 0.02
        ring_subida.visible = True
        lbl_estado_subida.value = "Preparando subida aislada..."
        lbl_estado_subida.color = GOLD
        try:
            page.update()
        except Exception:
            pass

        def _on_prog(pct: float, msg: str) -> None:
            def _ui_prog() -> None:
                barra_subida.value = pct
                lbl_estado_subida.value = msg
                lbl_estado_subida.color = GOLD
                try:
                    page.update()
                except Exception:
                    pass
            dispatch_ui_fn(_ui_prog)

        def _worker() -> None:
            reg: dict[str, Any] | None = None
            err = ""
            try:
                reg = subir_video_largo(
                    video_mp4,
                    titulo=titulo_sub,
                    descripcion=desc_sub,
                    privacy_status=priv_sub,
                    publish_at=pub_at_sub,
                    miniatura_path=thumb_arg,
                    token_path=tok_arg,
                    client_secrets_path=secrets_arg,
                    plan_json_path=ruta_plan_especifico,
                    progress_callback=_on_prog,
                )
                log_fn(f"[YT LARGO] Subido {video_mp4.name} -> {reg.get('url')}")
            except Exception as ex:
                err = str(ex)

            def _fin() -> None:
                estado_s["subiendo"] = False
                btn_subir.disabled = False
                btn_subir.content = "Subir solo video largo"
                barra_subida.visible = False
                ring_subida.visible = False
                if err:
                    lbl_estado_subida.value = f"Error subida: {err[:120]}"
                    lbl_estado_subida.color = RED
                    log_fn(f"[ERROR] Subida YT largo Partida {indice}: {err}")
                    mostrar_toast(f"Error al subir: {err[:80]}", tipo="error", page=page)
                elif reg:
                    url_ok = str(reg.get("url") or "")
                    aviso_th = f" (miniatura falló: {reg['miniatura_error'][:50]})" if reg.get("miniatura_error") else ""
                    lbl_estado_subida.value = f"Subido ✓ {url_ok}{aviso_th}"
                    lbl_estado_subida.color = GREEN
                    btn_ver_yt.visible = bool(url_ok)
                    btn_ver_yt.on_click = lambda _ev, u=url_ok: webbrowser.open(u)
                    vid_ok = str(reg.get("video_id") or "").strip()
                    if vid_ok:
                        btn_studio_exp.visible = True
                        btn_studio_exp.on_click = lambda _ev, v=vid_ok: webbrowser.open(
                            f"https://studio.youtube.com/video/{v}/edit"
                        )
                    on_subido_ok(url_ok)
                    mostrar_toast(f"Video largo subido: {url_ok}", page=page)
                try:
                    page.update()
                except Exception:
                    pass

            dispatch_ui_fn(_fin)

        threading.Thread(target=_worker, daemon=True).start()

    btn_subir.on_click = _lanzar_subida

    preview_vl_host = ft.Container(
        width=400,
        height=225,
        bgcolor=CONSOLA_BG,
        border=ft.Border.all(1, BORDER),
        border_radius=10,
        alignment=ft.Alignment.CENTER,
        clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
        content=ft.Text("Tocá 'Cargar preview' para revisar el MP4 antes de subir", size=11.5, color=MUTED, text_align=ft.TextAlign.CENTER),
    )

    async def _pausar_preview_vl_async(player_obj) -> None:
        try:
            if player_obj is not None and hasattr(player_obj, "pause"):
                await player_obj.pause()
        except Exception:
            pass
        try:
            if player_obj is not None and hasattr(player_obj, "stop"):
                await player_obj.stop()
        except Exception:
            pass

    def _liberar_preview_vl(mensaje: str | None = None) -> None:
        try:
            prev_ctrl = preview_vl_host.content
            if prev_ctrl is not None and hasattr(prev_ctrl, "playlist"):
                try:
                    prev_ctrl.playlist = []
                    prev_ctrl.update()
                except Exception:
                    pass
                preview_vl_host.content = ft.Text(
                    mensaje or "Tocá 'Cargar preview MP4' para ver el video renderizado.",
                    size=11.5,
                    color=MUTED,
                    text_align=ft.TextAlign.CENTER,
                )
                try:
                    page.update()
                except Exception:
                    pass
                try:
                    page.run_task(_pausar_preview_vl_async, prev_ctrl)
                except Exception:
                    pass
        except Exception:
            pass

    def _cargar_preview_mp4(_e=None) -> None:
        rival_sel = str(rival_fn() or "").strip()
        nom_mp4 = _nombre_mp4_partida(indice, campeon, rival_sel)
        video_mp4 = carpeta_salida_vod / nom_mp4
        if not video_mp4.is_file():
            mostrar_toast(f"Todavía no existe {nom_mp4}. Renderizalo en '1. Cortes'.", tipo="error", page=page)
            return
        try:
            from flet_video import PlaylistMode, Video, VideoMedia
            _liberar_preview_vl()
            preview_vl_host.content = Video(
                key=f"vl_prev_{indice}_{int(time.time() * 1000)}",
                playlist=[VideoMedia(resource=video_mp4.resolve().as_uri())],
                autoplay=False,
                volume=50.0,
                expand=True,
                fit=ft.BoxFit.CONTAIN,
                fill_color=CONSOLA_BG,
                playlist_mode=PlaylistMode.NONE,
            )
            page.update()
        except Exception as ex_v:
            mostrar_toast(f"No se pudo abrir preview: {ex_v}", tipo="error", page=page)

    btn_cargar_prev_vl = boton(
        "Cargar preview MP4",
        icono=ft.Icons.PLAY_CIRCLE_OUTLINE,
        on_click=_cargar_preview_mp4,
    )

    cuerpo_subida = ft.Row(
        [
            ft.Container(
                width=400,
                content=ft.Column(
                    [preview_vl_host, btn_cargar_prev_vl],
                    spacing=8,
                    tight=True,
                ),
            ),
            ft.Container(
                expand=True,
                content=ft.Column(
                    [
                        ft.Row([txt_yt_titulo], spacing=8),
                        ft.Row([txt_yt_descripcion], spacing=8),
                        ft.Row([dd_privacidad, txt_publish_at, btn_refrescar_caps], spacing=8, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                        ft.Row([txt_token_path], spacing=8),
                        barra_subida,
                        ft.Row(
                            [
                                btn_subir,
                                btn_ver_yt,
                                btn_studio_exp,
                                btn_carpeta_mini,
                                ring_subida,
                                ft.Container(content=lbl_estado_subida, expand=True),
                            ],
                            spacing=8,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                    ],
                    spacing=10,
                    tight=True,
                ),
            ),
        ],
        spacing=16,
        vertical_alignment=ft.CrossAxisAlignment.START,
    )

    if embebido:
        return ft.Container(
            data={"liberar_preview": _liberar_preview_vl, "refrescar_capitulos": _refrescar_capitulos_desc},
            bgcolor=SURFACE_ALT,
            border=ft.Border.all(1, BORDER),
            border_radius=10,
            padding=16,
            content=ft.Column(
                [
                    ft.Row(
                        [
                            ft.Icon(ft.Icons.CLOUD_UPLOAD, size=18, color=GOLD),
                            ft.Text("Subida aislada a YouTube", size=14, weight=ft.FontWeight.BOLD, color=TEXT),
                        ],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Text(
                        "Sube únicamente este video largo usando OAuth propio (`token_youtube_largos.json`) sin mezclar Shorts ni TikTok.",
                        size=12,
                        color=MUTED,
                    ),
                    ft.Divider(height=1, color=BORDER),
                    cuerpo_subida,
                ],
                spacing=10,
                tight=True,
            ),
        )

    return ft.Container(
        data={"liberar_preview": _liberar_preview_vl},
        bgcolor=SURFACE_ALT,
        border=ft.Border.all(1, BORDER),
        border_radius=10,
        content=ft.ExpansionTile(
            title=ft.Row(
                [
                    ft.Icon(ft.Icons.CLOUD_UPLOAD, size=16, color=GOLD),
                    ft.Text("Subida aislada a YouTube", size=12.5, weight=ft.FontWeight.W_600, color=TEXT),
                ],
                spacing=6,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            subtitle=ft.Text("Sube solo este video largo con OAuth propio (`token_youtube_largos.json`).", size=11, color=MUTED),
            expanded=False,
            tile_padding=ft.Padding.symmetric(horizontal=12, vertical=2),
            controls_padding=ft.Padding.only(left=12, right=12, bottom=12),
            icon_color=GOLD,
            collapsed_icon_color=MUTED,
            controls=[cuerpo_subida],
        ),
    )


def _color_motivo_corte(motivo: str) -> str:
    low = str(motivo or "").lower()
    if "muerte" in low and "inactividad" in low:
        return AMBER
    if "muerte" in low:
        return RED
    return CYAN


def _normalizar_busqueda(texto: str) -> str:
    """Quita tildes y pasa a minúsculas para buscar ítems en español sin fricción."""
    norm = unicodedata.normalize("NFKD", str(texto or "").strip().lower())
    return "".join(ch for ch in norm if not unicodedata.combining(ch))


def _construir_panel_miniatura_partida(
    *,
    page: Any,
    dispatch_ui_fn: Any,
    log_fn: Any,
    cache_dir: Path,
    carpeta_salida_vod: Path,
    indice: int,
    campeon: str,
    camp_slug: str,
    kda_str: str,
    permitir_elegir_campeon: bool = False,
    titulo_panel: str = "Miniatura de YouTube (1280×720)",
    subtitulo_panel: str = "Elegí texto grande, recuadro inferior (KDA / FULL BUILD / CTA), skin e ítems.",
    expandido_inicial: bool = False,
    embebido: bool = False,
    cargar_al_iniciar: bool = True,
    rival_fn: Any = None,
    abrir_en_explorador: Any = None,
    seleccionar_imagen_fn: Any = None,
    config: dict | None = None,
    vod_path: Path | None = None,
    vod_segundo: float = 120.0,
    url_studio_fn: Any = None,
    contexto_fn: Any = None,
) -> ft.Control:
    """Panel desplegable para armar y exportar la miniatura 1280x720 de una partida o libre (sin VOD)."""
    ruta_cfg = carpeta_salida_vod / f"{indice:02d}_{camp_slug}_miniatura.json"
    ruta_salida_jpg = carpeta_salida_vod / f"{indice:02d}_{camp_slug}_miniatura.jpg"

    cfg_prev: dict[str, Any] = {}
    if ruta_cfg.is_file():
        try:
            loaded = json.loads(ruta_cfg.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                cfg_prev = loaded
        except Exception:
            cfg_prev = {}

    estado_m: dict[str, Any] = {
        "timer": None,
        "seq": 0,
        "campeon": str(cfg_prev.get("campeon") or campeon),
        "campeones_map": {},  # dict[cid, nombre]
        "campeones_por_texto": {},  # dict[lower, cid]
        "catalogo_items": {},  # dict[str, str]
        "catalogo_items_en": {},  # dict[str, str] (busqueda bilingue)
        "texto_x": cfg_prev.get("texto_x"),
        "texto_y": cfg_prev.get("texto_y"),
        "plantilla_estilo": str(cfg_prev.get("plantilla_estilo") or "clasica"),
        "color_texto": str(cfg_prev.get("color_texto") or "auto"),
        "color_texto2": str(cfg_prev.get("color_texto2") or "auto"),
        "item_ids": [str(x) for x in (cfg_prev.get("item_ids") or [])][:4],
        "assets_cargados": False,
        "generando": False,
    }

    dd_campeon = ft.Dropdown(
        label="Campeón",
        hint_text="Buscar campeón...",
        leading_icon=ft.Icons.SEARCH,
        value=str(estado_m["campeon"]),
        options=[ft.DropdownOption(key=str(estado_m["campeon"]), text=str(estado_m["campeon"]))],
        editable=True,
        enable_filter=True,
        enable_search=True,
        menu_height=280,
        filled=True,
        fill_color=SURFACE_ALT,
        border={
            ft.ControlState.DEFAULT: ft.OutlineInputBorder(border_radius=8, side=ft.BorderSide(1, BORDER)),
            ft.ControlState.FOCUSED: ft.OutlineInputBorder(border_radius=8, side=ft.BorderSide(1.5, GOLD)),
        },
        text_size=12.5,
        label_style=ft.TextStyle(size=11.5, color=MUTED),
        width=215,
        dense=True,
        visible=permitir_elegir_campeon,
    )

    txt_titulo = ft.TextField(
        label="Texto grande (título / CTA / hook)",
        hint_text="Ej: BUILD ROTA, SOLO KILL LVL 3, INMATABLE...",
        value=str(cfg_prev.get("texto", "BUILD ROTA")),
        filled=True,
        fill_color=SURFACE_ALT,
        border=ft.OutlineInputBorder(border_radius=8, side=ft.BorderSide(1, BORDER)),
        border_color=BORDER,
        focused_border_color=GOLD,
        border_radius=8,
        text_size=12.5,
        label_style=ft.TextStyle(size=11.5, color=MUTED),
        dense=True,
        expand=3,
    )

    txt_badge = ft.TextField(
        label="Recuadro (KDA / dato)",
        hint_text=f"Ej: {kda_str}, FULL BUILD, 1V9...",
        value=str(cfg_prev.get("badge_texto", kda_str)),
        filled=True,
        fill_color=SURFACE_ALT,
        border=ft.OutlineInputBorder(border_radius=8, side=ft.BorderSide(1, BORDER)),
        border_color=BORDER,
        focused_border_color=GOLD,
        border_radius=8,
        text_size=12.5,
        label_style=ft.TextStyle(size=11.5, color=MUTED),
        dense=True,
        expand=2,
    )

    dd_skin = ft.Dropdown(
        label="Skin",
        value=str(cfg_prev.get("skin_id", 0)),
        options=[ft.DropdownOption(key="0", text="Base")],
        menu_height=280,
        filled=True,
        fill_color=SURFACE_ALT,
        border={
            ft.ControlState.DEFAULT: ft.OutlineInputBorder(border_radius=8, side=ft.BorderSide(1, BORDER)),
            ft.ControlState.FOCUSED: ft.OutlineInputBorder(border_radius=8, side=ft.BorderSide(1.5, GOLD)),
        },
        text_size=12.5,
        label_style=ft.TextStyle(size=11.5, color=MUTED),
        width=210,
        dense=True,
    )

    _estilo_dd = dict(
        filled=True,
        fill_color=SURFACE_ALT,
        border={
            ft.ControlState.DEFAULT: ft.OutlineInputBorder(border_radius=8, side=ft.BorderSide(1, BORDER)),
            ft.ControlState.FOCUSED: ft.OutlineInputBorder(border_radius=8, side=ft.BorderSide(1.5, GOLD)),
        },
        text_size=12,
        label_style=ft.TextStyle(size=11, color=MUTED),
        dense=True,
    )
    _COLORES_TXT = (
        ("#FFD400", "Amarillo"),
        ("#FFFFFF", "Blanco"),
        ("#00E5FF", "Cian"),
        ("#FF3B30", "Rojo"),
        ("#39FF14", "Verde neón"),
        ("#B388FF", "Violeta"),
        ("#FF8A00", "Naranja"),
    )

    # Selector visual compacto de las 7 plantillas (pills limpios con icono en 1 sola fila)
    _PLANTILLAS_META = (
        ("clasica", "Clásica", ft.Icons.VIEW_SIDEBAR_OUTLINED, "Campeón lateral + texto + ítems"),
        ("bicolor_abajo", "Bicolor", ft.Icons.TEXT_FIELDS, "Campeón centrado + texto grande en 2 colores abajo"),
        ("globo_dialogo", "Globo", ft.Icons.CHAT_BUBBLE_OUTLINE, "Bocadillo de diálogo estilo meme / reacción"),
        ("item_heroe", "Ítem", ft.Icons.AUTO_AWESOME, "Ítem gigante con halo neón + número"),
        ("stats_laterales", "Stats", ft.Icons.VIEW_COLUMN_OUTLINED, "Dos cápsulas de stats a los costados"),
        ("momento_clave", "VOD", ft.Icons.PLAY_CIRCLE_OUTLINE, "Frame real de tu partida de fondo"),
        ("placa_dorada", "FINAL", ft.Icons.WORKSPACE_PREMIUM_OUTLINED, "Placa metálica dorada abajo"),
    )

    tarjetas_plantilla: dict[str, ft.Container] = {}
    _iconos_plantilla: dict[str, ft.Icon] = {}
    _textos_plantilla: dict[str, ft.Text] = {}

    def _pintar_galeria_plantillas() -> None:
        actual_pl = str(estado_m.get("plantilla_estilo") or "clasica")
        for kp, card_pl in tarjetas_plantilla.items():
            sel = kp == actual_pl
            card_pl.border = ft.Border.all(1.5 if sel else 1, GOLD if sel else BORDER)
            card_pl.bgcolor = ft.Colors.with_opacity(0.16, GOLD) if sel else SURFACE_ALT
            if kp in _iconos_plantilla:
                _iconos_plantilla[kp].color = GOLD if sel else MUTED
            if kp in _textos_plantilla:
                _textos_plantilla[kp].color = TEXT if sel else MUTED
                _textos_plantilla[kp].weight = ft.FontWeight.W_600 if sel else ft.FontWeight.W_400

    def _elegir_plantilla(clave_pl: str) -> None:
        estado_m["plantilla_estilo"] = clave_pl
        _pintar_galeria_plantillas()
        _programar_preview(inmediato=True)

    for _kp, _nom_pl, _ico_pl, _tip_pl in _PLANTILLAS_META:
        _ic_w = ft.Icon(_ico_pl, size=14, color=MUTED)
        _tx_w = ft.Text(_nom_pl, size=11.5, color=MUTED)
        _iconos_plantilla[_kp] = _ic_w
        _textos_plantilla[_kp] = _tx_w
        tarjetas_plantilla[_kp] = ft.Container(
            padding=ft.Padding.symmetric(horizontal=10, vertical=6),
            border_radius=16,
            ink=True,
            tooltip=_tip_pl,
            data=f"plantilla:{_kp}",
            on_click=lambda _e, kp=_kp: _elegir_plantilla(kp),
            content=ft.Row([_ic_w, _tx_w], spacing=5, tight=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
        )
    _pintar_galeria_plantillas()

    galeria_plantillas = ft.Column(
        [
            ft.Text("Estilo de portada", size=11, color=MUTED),
            ft.Row(list(tarjetas_plantilla.values()), spacing=6, run_spacing=6, wrap=True),
        ],
        spacing=5,
        tight=True,
    )

    _modo_fondo_prev = str(cfg_prev.get("modo_fondo") or ("eco" if cfg_prev.get("usar_eco") else "limpio"))
    dd_fondo = ft.Dropdown(
        label="Fondo",
        value=_modo_fondo_prev,
        options=[
            ft.DropdownOption(key="limpio", text="Limpio (desenfocado)"),
            ft.DropdownOption(key="eco", text="Eco clásico"),
            ft.DropdownOption(key="eco_espejado", text="Eco espejado"),
            ft.DropdownOption(key="eco_otra_skin", text="Eco otra skin"),
            ft.DropdownOption(key="eco_rival", text="Eco del rival"),
            ft.DropdownOption(key="eco_neon", text="Eco neón (contornos)"),
            ft.DropdownOption(key="zoom_cara", text="Zoom a la cara"),
            ft.DropdownOption(key="frame_vod", text="Frame del VOD"),
        ],
        width=205,
        **_estilo_dd,
    )
    dd_eco_skin = ft.Dropdown(
        label="Skin del eco",
        value=str(cfg_prev.get("eco_skin_id") or "auto"),
        options=[ft.DropdownOption(key="auto", text="Automática")],
        menu_height=260,
        width=195,
        visible=(_modo_fondo_prev == "eco_otra_skin"),
        **_estilo_dd,
    )
    try:
        _eco_sc_prev = float(cfg_prev.get("eco_escala", 0.90))
    except (TypeError, ValueError):
        _eco_sc_prev = 0.90
    try:
        _eco_op_prev = float(cfg_prev.get("eco_opacidad", 0.52))
    except (TypeError, ValueError):
        _eco_op_prev = 0.52
    try:
        _eco_ox_prev = int(cfg_prev.get("eco_offset_x", 0))
    except (TypeError, ValueError):
        _eco_ox_prev = 0
    try:
        _eco_oy_prev = int(cfg_prev.get("eco_offset_y", 0))
    except (TypeError, ValueError):
        _eco_oy_prev = 0
    sl_eco_escala = ft.Slider(
        min=0.5, max=1.4, divisions=18, value=min(max(_eco_sc_prev, 0.5), 1.4), label="{value}x",
        active_color=GOLD, inactive_color=BORDER, thumb_color=GOLD, expand=True,
    )
    sl_eco_opacidad = ft.Slider(
        min=0.15, max=0.95, divisions=16, value=min(max(_eco_op_prev, 0.15), 0.95), label="{value}",
        active_color=GOLD, inactive_color=BORDER, thumb_color=GOLD, expand=True,
    )
    sl_eco_ox = ft.Slider(
        min=-300, max=300, divisions=60, value=min(max(float(_eco_ox_prev), -300.0), 300.0), label="{value}px",
        active_color=GOLD, inactive_color=BORDER, thumb_color=GOLD, expand=True,
    )
    sl_eco_oy = ft.Slider(
        min=-200, max=200, divisions=40, value=min(max(float(_eco_oy_prev), -200.0), 200.0), label="{value}px",
        active_color=GOLD, inactive_color=BORDER, thumb_color=GOLD, expand=True,
    )
    row_ajustes_eco = ft.Container(
        bgcolor=SURFACE,
        border=ft.Border.all(1, BORDER),
        border_radius=8,
        padding=ft.Padding.symmetric(horizontal=10, vertical=6),
        visible=_modo_fondo_prev.startswith("eco"),
        content=ft.Column(
            [
                ft.Row(
                    [
                        dd_eco_skin,
                        ft.Container(expand=True, content=ft.Row([ft.Text("Escala", size=11, color=MUTED, width=48), sl_eco_escala], spacing=2)),
                        ft.Container(expand=True, content=ft.Row([ft.Text("Opacidad", size=11, color=MUTED, width=54), sl_eco_opacidad], spacing=2)),
                    ],
                    spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                ft.Row(
                    [
                        ft.Container(expand=True, content=ft.Row([ft.Text("Mover X", size=11, color=MUTED, width=48), sl_eco_ox], spacing=2)),
                        ft.Container(expand=True, content=ft.Row([ft.Text("Mover Y", size=11, color=MUTED, width=54), sl_eco_oy], spacing=2)),
                    ],
                    spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            ],
            spacing=2,
            tight=True,
        ),
    )
    dd_estilo_txt = ft.Dropdown(
        label="Estilo de letra",
        value=str(cfg_prev.get("estilo_texto") or "bicolor"),
        options=[
            ft.DropdownOption(key="bicolor", text="Bicolor (2ª línea)"),
            ft.DropdownOption(key="solido", text="Sólido"),
            ft.DropdownOption(key="degradado", text="Degradado"),
        ],
        width=175,
        **_estilo_dd,
    )

    # Paleta visual de circulos clicables para Color 1 y Color 2 (mas simple que 2 dropdowns de texto)
    swatches_color: dict[str, dict[str, ft.Container]] = {"color_texto": {}, "color_texto2": {}}

    def _pintar_swatches(clave_col: str) -> None:
        actual_c = str(estado_m.get(clave_col) or "auto")
        for val_c, circ in swatches_color[clave_col].items():
            sel = val_c.lower() == actual_c.lower()
            circ.border = ft.Border.all(2.5 if sel else 1, GOLD if sel else BORDER)

    def _elegir_color(clave_col: str, valor_c: str) -> None:
        estado_m[clave_col] = valor_c
        _pintar_swatches(clave_col)
        _programar_preview(inmediato=True)

    def _construir_fila_colores(etiqueta: str, clave_col: str, tip_auto: str) -> ft.Row:
        controles_c: list[ft.Control] = [ft.Text(etiqueta, size=11, color=MUTED, width=76)]
        c_auto = ft.Container(
            height=22,
            padding=ft.Padding.symmetric(horizontal=7, vertical=0),
            bgcolor=SURFACE,
            border_radius=11,
            alignment=ft.Alignment.CENTER,
            ink=True,
            tooltip=tip_auto,
            on_click=lambda _e, kc=clave_col: _elegir_color(kc, "auto"),
            content=ft.Text("Auto", size=10, color=TEXT),
        )
        swatches_color[clave_col]["auto"] = c_auto
        controles_c.append(c_auto)
        for hx, nom_c in _COLORES_TXT:
            circ = ft.Container(
                width=22,
                height=22,
                bgcolor=hx,
                border_radius=11,
                ink=True,
                tooltip=nom_c,
                on_click=lambda _e, kc=clave_col, val=hx: _elegir_color(kc, val),
            )
            swatches_color[clave_col][hx] = circ
            controles_c.append(circ)
        _pintar_swatches(clave_col)
        return ft.Row(controles_c, spacing=6, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER)

    row_color1 = _construir_fila_colores("Color texto", "color_texto", "Usar color por defecto de la plantilla")
    row_color2 = _construir_fila_colores("Color 2ª línea", "color_texto2", "Automático según estilo")

    try:
        _esc_prev = float(cfg_prev.get("texto_escala", 1.0))
    except (TypeError, ValueError):
        _esc_prev = 1.0
    sl_escala = ft.Slider(
        min=0.7, max=1.3, divisions=12, value=min(max(_esc_prev, 0.7), 1.3), label="{value}x",
        active_color=GOLD, inactive_color=BORDER, thumb_color=GOLD, expand=True,
    )

    sw_espejar = ft.Switch(
        label="Voltear imagen",
        value=bool(cfg_prev.get("espejar_fondo", False)),
        active_color=GOLD,
    )

    txt_buscar_item = ft.TextField(
        label="Buscar ítem en español o inglés (0 a 4)",
        hint_text="Ej: Zhonya, Rabadon, bork, dcap, Infinity Edge...",
        filled=True,
        fill_color=SURFACE_ALT,
        border=ft.OutlineInputBorder(border_radius=8, side=ft.BorderSide(1, BORDER)),
        border_color=BORDER,
        focused_border_color=GOLD,
        border_radius=8,
        text_size=12,
        label_style=ft.TextStyle(size=11.5, color=MUTED),
        dense=True,
    )
    row_resultados_items = ft.Row(spacing=6, wrap=True)
    row_items_elegidos = ft.Row(spacing=6, wrap=True)

    ring_prev = ft.ProgressRing(width=14, height=14, stroke_width=2, color=GOLD, visible=False)
    lbl_estado_m = ft.Text("Abrí el panel para cargar vista previa y skins.", size=11.5, color=MUTED)

    _PREV_W, _PREV_H = 368, 207
    _estado_feed = {"activo": False, "raw": None}
    preview_img_slot = ft.Container(
        width=_PREV_W,
        height=_PREV_H,
        alignment=ft.Alignment.CENTER,
        content=ft.Text("Vista previa 16:9", size=12, color=MUTED),
    )

    def _pintar_preview_bytes(raw_img: bytes) -> None:
        _estado_feed["raw"] = raw_img
        if _estado_feed["activo"]:
            # Simular escala real en el feed de YouTube (240x135) con chip de duracion
            preview_img_slot.content = ft.Container(
                width=240,
                height=135,
                border_radius=8,
                clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
                border=ft.Border.all(1, BORDER),
                content=ft.Stack(
                    [
                        ft.Image(src=raw_img, width=240, height=135, fit=ft.BoxFit.CONTAIN),
                        ft.Container(
                            right=6,
                            bottom=6,
                            bgcolor=ft.Colors.with_opacity(0.82, "#000000"),
                            border_radius=4,
                            padding=ft.Padding.symmetric(horizontal=4, vertical=1),
                            content=ft.Text("18:42", size=9.5, color="#FFFFFF", weight=ft.FontWeight.W_600),
                        ),
                    ],
                    width=240,
                    height=135,
                ),
            )
        else:
            preview_img_slot.content = ft.Image(
                src=raw_img,
                width=_PREV_W,
                height=_PREV_H,
                fit=ft.BoxFit.CONTAIN,
            )

    def _on_toggle_vista_feed(_e=None) -> None:
        _estado_feed["activo"] = bool(sw_vista_feed.value)
        if _estado_feed["raw"]:
            _pintar_preview_bytes(_estado_feed["raw"])
            try:
                page.update()
            except Exception:
                pass

    sw_vista_feed = ft.Switch(
        label="Vista feed (YouTube)",
        value=False,
        active_color=GOLD,
        scale=0.82,
        on_change=_on_toggle_vista_feed,
    )
    _ghost_lbl = ft.Text("TEXTO", size=10, weight=ft.FontWeight.BOLD, color=GOLD)
    drag_ghost_box = ft.Container(
        width=116,
        height=38,
        left=126,
        top=84,
        bgcolor=ft.Colors.with_opacity(0.45, CONSOLA_BG),
        border=ft.Border.all(1.5, GOLD),
        border_radius=6,
        alignment=ft.Alignment.CENTER,
        visible=False,
        content=_ghost_lbl,
    )
    lbl_hint_arrastre = ft.Text("Arrastrá sobre la preview para mover el texto", size=10.5, color=MUTED)
    btn_reset_pos_libre = ft.TextButton(
        content="Restablecer posición",
        style=ft.ButtonStyle(padding=ft.Padding.symmetric(horizontal=4, vertical=0)),
        visible=(estado_m.get("texto_x") is not None and estado_m.get("texto_y") is not None),
    )

    def _sync_hint_arrastre() -> None:
        tx_l = estado_m.get("texto_x")
        ty_l = estado_m.get("texto_y")
        libre = tx_l is not None and ty_l is not None
        btn_reset_pos_libre.visible = libre
        lbl_hint_arrastre.value = (
            "Texto movido · arrastrá para ajustar"
            if libre
            else "Arrastrá sobre la preview para mover el texto"
        )

    def _reset_pos_libre(_e=None) -> None:
        estado_m["texto_x"] = None
        estado_m["texto_y"] = None
        _sync_hint_arrastre()
        _programar_preview(inmediato=True)

    _sync_hint_arrastre()
    btn_reset_pos_libre.on_click = _reset_pos_libre

    _drag_ref = {"x": _PREV_W / 2.0, "y": _PREV_H / 2.0}

    def _clamp_prev_xy(e: Any) -> tuple[float, float]:
        lp = getattr(e, "local_position", None)
        mx = getattr(lp, "x", None) if lp is not None else None
        my = getattr(lp, "y", None) if lp is not None else None
        px = _drag_ref["x"] if mx is None else float(mx)
        py = _drag_ref["y"] if my is None else float(my)
        return min(max(px, 24.0), _PREV_W - 24.0), min(max(py, 18.0), _PREV_H - 18.0)

    def _on_prev_pan_start(e: Any) -> None:
        px, py = _clamp_prev_xy(e)
        _drag_ref["x"], _drag_ref["y"] = px, py
        _ghost_lbl.value = (str(txt_titulo.value or "TEXTO").strip().upper()[:14] or "TEXTO")
        drag_ghost_box.left = max(4, min(_PREV_W - 120, int(px - 58)))
        drag_ghost_box.top = max(4, min(_PREV_H - 42, int(py - 19)))
        drag_ghost_box.visible = True
        try:
            drag_ghost_box.update()
        except Exception:
            pass

    def _on_prev_pan_update(e: Any) -> None:
        px, py = _clamp_prev_xy(e)
        _drag_ref["x"], _drag_ref["y"] = px, py
        drag_ghost_box.left = max(4, min(_PREV_W - 120, int(px - 58)))
        drag_ghost_box.top = max(4, min(_PREV_H - 42, int(py - 19)))
        try:
            drag_ghost_box.update()
        except Exception:
            pass

    def _on_prev_pan_end(_e: Any) -> None:
        drag_ghost_box.visible = False
        tx_1280 = int(round(_drag_ref["x"] * 1280.0 / _PREV_W))
        ty_720 = int(round(_drag_ref["y"] * 720.0 / _PREV_H))
        estado_m["texto_x"] = min(max(tx_1280, 80), 1200)
        estado_m["texto_y"] = min(max(ty_720, 60), 660)
        _sync_hint_arrastre()
        _programar_preview(inmediato=True)

    preview_host = ft.Container(
        width=_PREV_W,
        height=_PREV_H,
        bgcolor=CONSOLA_BG,
        border=ft.Border.all(1, BORDER),
        border_radius=10,
        alignment=ft.Alignment.CENTER,
        clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
        content=ft.GestureDetector(
            width=_PREV_W,
            height=_PREV_H,
            on_pan_start=_on_prev_pan_start,
            on_pan_update=_on_prev_pan_update,
            on_pan_end=_on_prev_pan_end,
            content=ft.Stack([preview_img_slot, drag_ghost_box], width=_PREV_W, height=_PREV_H),
        ),
    )

    def _leer_cfg_actual() -> dict[str, Any]:
        try:
            skin_val = int(str(dd_skin.value or "0"))
        except ValueError:
            skin_val = 0
        champ_val = str(estado_m["campeon"] or campeon)
        return {
            "campeon": champ_val,
            "texto": str(txt_titulo.value or "").strip(),
            "badge_texto": str(txt_badge.value or "").strip(),
            "skin_id": skin_val,
            "item_ids": list(estado_m["item_ids"])[:4],
            "posicion_texto": "auto",
            "texto_x": estado_m.get("texto_x"),
            "texto_y": estado_m.get("texto_y"),
            "plantilla_estilo": str(estado_m.get("plantilla_estilo") or "clasica"),
            "espejar_fondo": bool(sw_espejar.value),
            "usar_eco": str(dd_fondo.value or "limpio").startswith("eco"),
            "modo_fondo": str(dd_fondo.value or "limpio"),
            "estilo_texto": str(dd_estilo_txt.value or "bicolor"),
            "color_texto": str(estado_m.get("color_texto") or "auto"),
            "color_texto2": str(estado_m.get("color_texto2") or "auto"),
            "texto_escala": round(float(sl_escala.value or 1.0), 2),
            "eco_skin_id": str(dd_eco_skin.value or "auto"),
            "eco_escala": round(float(sl_eco_escala.value if sl_eco_escala.value is not None else 0.90), 2),
            "eco_opacidad": round(float(sl_eco_opacidad.value if sl_eco_opacidad.value is not None else 0.52), 2),
            "eco_offset_x": int(round(float(sl_eco_ox.value or 0.0))),
            "eco_offset_y": int(round(float(sl_eco_oy.value or 0.0))),
        }

    _CLAVES_ESTILO = (
        "posicion_texto", "texto_x", "texto_y", "plantilla_estilo", "espejar_fondo",
        "modo_fondo", "estilo_texto", "color_texto", "color_texto2",
        "texto_escala", "eco_skin_id", "eco_escala", "eco_opacidad", "eco_offset_x", "eco_offset_y",
    )

    def _estilo_global(cfg: dict[str, Any]) -> dict[str, Any]:
        """Estilo del creador de arriba que heredan las miniaturas dinámicas (A/B/C)."""
        return {k: cfg.get(k) for k in _CLAVES_ESTILO}

    def _kw_render(cfg: dict[str, Any]) -> dict[str, Any]:
        kw = _estilo_global(cfg)
        kw["usar_eco"] = bool(cfg.get("usar_eco"))
        es_raw = kw.get("eco_skin_id")
        try:
            kw["eco_skin_id"] = int(es_raw) if es_raw is not None and str(es_raw).strip().lower() not in ("", "auto") else None
        except (TypeError, ValueError):
            kw["eco_skin_id"] = None
        riv_now = str(rival_fn() or "").strip() if callable(rival_fn) else ""
        if riv_now:
            kw["rival"] = riv_now
        if vod_path and (cfg.get("modo_fondo") == "frame_vod" or cfg.get("plantilla_estilo") == "momento_clave"):
            kw["vod_path"] = vod_path
            kw["vod_segundo"] = vod_segundo
        return kw

    def _guardar_cfg(cfg: dict[str, Any]) -> None:
        try:
            carpeta_salida_vod.mkdir(parents=True, exist_ok=True)
            fd, tmp_cfg = tempfile.mkstemp(prefix=ruta_cfg.stem + "_", suffix=".tmp", dir=str(carpeta_salida_vod))
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump(cfg, f, ensure_ascii=False, indent=2)
                os.replace(tmp_cfg, ruta_cfg)
            except Exception:
                Path(tmp_cfg).unlink(missing_ok=True)
                raise
        except OSError:
            pass

    def _render_preview_async(seq: int, cfg: dict[str, Any]) -> None:
        fd, tmp_name = tempfile.mkstemp(prefix="clipslol_prev_", suffix=".jpg")
        os.close(fd)
        tmp_path = Path(tmp_name)
        raw_bytes: bytes | None = None
        err = ""
        try:
            renderizar_miniatura_yt(
                tmp_path,
                campeon=cfg["campeon"],
                texto=cfg["texto"],
                skin_id=cfg["skin_id"],
                badge_texto=cfg["badge_texto"] or None,
                item_ids=cfg["item_ids"],
                cache_dir=cache_dir,
                guardar_preview_feed=False,
                **_kw_render(cfg),
            )
            if tmp_path.is_file():
                raw_bytes = tmp_path.read_bytes()
        except Exception as ex:
            err = str(ex)
        finally:
            tmp_path.unlink(missing_ok=True)

        def _aplicar_prev() -> None:
            if seq != estado_m["seq"]:
                return
            ring_prev.visible = False
            if err:
                lbl_estado_m.value = f"Error vista previa: {err[:90]}"
                lbl_estado_m.color = RED
            elif raw_bytes:
                _pintar_preview_bytes(raw_bytes)
                lbl_estado_m.value = f"Vista previa lista ({len(raw_bytes) // 1024} KB)"
                lbl_estado_m.color = MUTED
            try:
                page.update()
            except Exception:
                pass

        dispatch_ui_fn(_aplicar_prev)

    def _programar_preview(inmediato: bool = False) -> None:
        cb_b = estado_m.get("on_sync_b")
        if callable(cb_b):
            cb_b()
        prev_timer = estado_m.get("timer")
        if prev_timer is not None:
            try:
                prev_timer.cancel()
            except Exception:
                pass
        estado_m["seq"] += 1
        seq_actual = estado_m["seq"]
        cfg_actual = _leer_cfg_actual()
        ring_prev.visible = True
        try:
            page.update()
        except Exception:
            pass

        if inmediato:
            threading.Thread(target=_render_preview_async, args=(seq_actual, cfg_actual), daemon=True).start()
        else:
            t = threading.Timer(0.32, _render_preview_async, args=(seq_actual, cfg_actual))
            t.daemon = True
            estado_m["timer"] = t
            t.start()

    def _refrescar_chips_items() -> None:
        row_items_elegidos.controls.clear()
        cat = estado_m["catalogo_items"]
        if not estado_m["item_ids"]:
            row_items_elegidos.controls.append(
                ft.Text("Sin ítems (opcional, hasta 4).", size=11, color=MUTED, italic=True)
            )
            return
        for iid in list(estado_m["item_ids"]):
            nombre_it = cat.get(str(iid), f"#{iid}")

            def _quitar(_e=None, target=str(iid)) -> None:
                estado_m["item_ids"] = [x for x in estado_m["item_ids"] if str(x) != target]
                _refrescar_chips_items()
                _programar_preview()

            row_items_elegidos.controls.append(
                ft.Container(
                    bgcolor=SURFACE,
                    border=ft.Border.all(1, GOLD),
                    border_radius=14,
                    padding=ft.Padding.only(left=8, right=4, top=2, bottom=2),
                    content=ft.Row(
                        [
                            ft.Text(nombre_it, size=11, color=TEXT),
                            ft.IconButton(
                                icon=ft.Icons.CLOSE,
                                icon_size=13,
                                icon_color=MUTED,
                                padding=0,
                                width=20,
                                height=20,
                                tooltip="Quitar ítem",
                                on_click=_quitar,
                            ),
                        ],
                        spacing=2,
                        tight=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                )
            )

    def _filtrar_items(_e=None) -> None:
        row_resultados_items.controls.clear()
        q_raw = str(txt_buscar_item.value or "")
        q = _normalizar_busqueda(q_raw)
        cat = estado_m["catalogo_items"]
        if len(q) < 2 or not cat:
            try:
                page.update()
            except Exception:
                pass
            return

        coincidencias = buscar_items_bilingue(q_raw, cat, estado_m.get("catalogo_items_en") or {}, limite=8)

        if not coincidencias:
            row_resultados_items.controls.append(ft.Text("Sin resultados.", size=11, color=MUTED, italic=True))
        else:
            for iid, nom in coincidencias:
                def _agregar(_e=None, target=iid) -> None:
                    if len(estado_m["item_ids"]) >= 4:
                        mostrar_toast("Máximo 4 ítems por miniatura.", tipo="error", page=page)
                        return
                    if target not in estado_m["item_ids"]:
                        estado_m["item_ids"].append(target)
                        _refrescar_chips_items()
                        _programar_preview()

                row_resultados_items.controls.append(
                    ft.OutlinedButton(
                        content=nom,
                        style=ft.ButtonStyle(
                            padding=ft.Padding.symmetric(horizontal=8, vertical=2),
                            shape=ft.RoundedRectangleBorder(radius=8),
                        ),
                        on_click=_agregar,
                    )
                )
        try:
            page.update()
        except Exception:
            pass

    def _cargar_assets_si_falta() -> None:
        if estado_m["assets_cargados"]:
            return
        estado_m["assets_cargados"] = True

        def _worker() -> None:
            champs = listar_campeones_ddragon(cache_dir) if permitir_elegir_campeon else []
            skins = listar_skins_campeon(estado_m["campeon"], cache_dir)
            cat = cargar_catalogo_items(cache_dir)
            try:
                cat_en = cargar_catalogo_items(cache_dir, "en_US")
            except Exception:
                cat_en = {}

            def _ui() -> None:
                if permitir_elegir_campeon and champs:
                    prev_c = str(estado_m["campeon"] or dd_campeon.value or campeon)
                    estado_m["campeones_map"] = {str(cid): str(cnom) for cid, cnom in champs}
                    por_txt: dict[str, str] = {}
                    for cid, cnom in champs:
                        scid = str(cid)
                        por_txt[scid.lower()] = scid
                        por_txt[str(cnom).strip().lower()] = scid
                    estado_m["campeones_por_texto"] = por_txt
                    dd_campeon.options = [ft.DropdownOption(key=cid, text=cnom) for cid, cnom in champs]
                    claves_c = {str(cid) for cid, _ in champs}
                    elegido = prev_c if prev_c in claves_c else (por_txt.get(prev_c.strip().lower()) or str(champs[0][0]))
                    dd_campeon.value = elegido
                    estado_m["campeon"] = str(elegido)
                prev_val = str(dd_skin.value or "0")
                dd_skin.options = [ft.DropdownOption(key=str(num), text=str(nom)) for num, nom in skins]
                claves = {str(num) for num, _ in skins}
                dd_skin.value = prev_val if prev_val in claves else "0"
                prev_eco_sk = str(dd_eco_skin.value or "auto")
                dd_eco_skin.options = [ft.DropdownOption(key="auto", text="Automática")] + [
                    ft.DropdownOption(key=str(num), text=str(nom)) for num, nom in skins
                ]
                dd_eco_skin.value = prev_eco_sk if prev_eco_sk in (claves | {"auto"}) else "auto"
                estado_m["catalogo_items"] = cat
                estado_m["catalogo_items_en"] = cat_en
                _refrescar_chips_items()
                _programar_preview(inmediato=True)

            dispatch_ui_fn(_ui)

        threading.Thread(target=_worker, daemon=True).start()

    def _resolver_campeon_valido(raw: str) -> str | None:
        texto = str(raw or "").strip()
        if not texto:
            return None
        cmap = estado_m.get("campeones_map") or {}
        if texto in cmap:
            return texto
        por_txt = estado_m.get("campeones_por_texto") or {}
        return por_txt.get(texto.lower())

    def _on_campeon_change(_e=None) -> None:
        raw_val = getattr(_e, "data", None) if _e is not None else None
        if raw_val is None or str(raw_val).strip() == "":
            raw_val = dd_campeon.value
        nuevo_champ = _resolver_campeon_valido(str(raw_val or ""))
        if not nuevo_champ:
            # Ignorar texto parcial mientras el usuario filtra en el buscador
            return
        if nuevo_champ == estado_m["campeon"]:
            return
        estado_m["campeon"] = nuevo_champ
        dd_campeon.value = nuevo_champ
        dd_skin.value = "0"
        _programar_preview(inmediato=True)

        def _recargar_skins() -> None:
            skins = listar_skins_campeon(nuevo_champ, cache_dir)

            def _ui_skins() -> None:
                if estado_m["campeon"] != nuevo_champ:
                    return
                dd_skin.options = [ft.DropdownOption(key=str(num), text=str(nom)) for num, nom in skins]
                dd_skin.value = "0"
                dd_eco_skin.options = [ft.DropdownOption(key="auto", text="Automática")] + [
                    ft.DropdownOption(key=str(num), text=str(nom)) for num, nom in skins
                ]
                dd_eco_skin.value = "auto"
                try:
                    page.update()
                except Exception:
                    pass

            dispatch_ui_fn(_ui_skins)

        threading.Thread(target=_recargar_skins, daemon=True).start()

    def _set_badge_preset(valor: str) -> None:
        txt_badge.value = valor
        _programar_preview(inmediato=True)

    chips_presets_badge = ft.Row(
        [
            ft.Text("Atajos:", size=11, color=MUTED),
            *[
                ft.TextButton(
                    content=etiq,
                    style=ft.ButtonStyle(padding=ft.Padding.symmetric(horizontal=6, vertical=0)),
                    on_click=lambda _e, v=val: _set_badge_preset(v),
                )
                for etiq, val in (
                    (f"KDA ({kda_str})", kda_str),
                    ("FULL BUILD", "FULL BUILD"),
                    ("BUILD", "BUILD"),
                    ("1V9", "1V9"),
                    ("ROTO", "ROTO"),
                    ("Vacío", ""),
                )
            ],
        ],
        spacing=2,
        wrap=True,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
    )

    btn_generar_mini = boton(
        "Generar miniatura",
        icono=ft.Icons.IMAGE,
        primario=True,
    )

    def _generar_final(_e=None) -> None:
        if estado_m["generando"]:
            return
        estado_m["generando"] = True
        btn_generar_mini.disabled = True
        btn_generar_mini.content = "Generando..."
        cfg_actual = _leer_cfg_actual()
        lbl_estado_m.value = f"Exportando {ruta_salida_jpg.name} (1280×720)..."
        lbl_estado_m.color = GOLD
        try:
            page.update()
        except Exception:
            pass

        def _worker_save() -> None:
            err = ""
            try:
                _guardar_cfg(cfg_actual)
                salida_dest = (
                    carpeta_salida_vod / f"{_sanitizar_slug(cfg_actual['campeon'], fallback='Campeon')}_miniatura.jpg"
                    if permitir_elegir_campeon
                    else ruta_salida_jpg
                )
                renderizar_miniatura_yt(
                    salida_dest,
                    campeon=cfg_actual["campeon"],
                    texto=cfg_actual["texto"],
                    skin_id=cfg_actual["skin_id"],
                    badge_texto=cfg_actual["badge_texto"] or None,
                    item_ids=cfg_actual["item_ids"],
                    cache_dir=cache_dir,
                    guardar_preview_feed=True,
                    **_kw_render(cfg_actual),
                )
                log_fn(f"[MINIATURA] Generada {salida_dest}")
                nombre_ok = salida_dest.name
            except Exception as ex:
                err = str(ex)
                nombre_ok = ruta_salida_jpg.name

            def _fin() -> None:
                estado_m["generando"] = False
                btn_generar_mini.disabled = False
                btn_generar_mini.content = "Generar miniatura"
                if err:
                    lbl_estado_m.value = f"Error: {err[:90]}"
                    lbl_estado_m.color = RED
                    mostrar_toast(f"Error generando miniatura: {err[:80]}", tipo="error", page=page)
                else:
                    lbl_estado_m.value = f"✅ Guardada: {nombre_ok} (+ preview 336×189)"
                    lbl_estado_m.color = GREEN
                    mostrar_toast(f"Miniatura lista: {nombre_ok}", page=page)
                try:
                    page.update()
                except Exception:
                    pass

            dispatch_ui_fn(_fin)

        threading.Thread(target=_worker_save, daemon=True).start()

    btn_generar_mini.on_click = _generar_final

    txt_titulo.on_change = lambda _e: _programar_preview()
    txt_badge.on_change = lambda _e: _programar_preview()
    dd_campeon.on_select = _on_campeon_change
    dd_skin.on_select = lambda _e: _programar_preview(inmediato=True)
    def _on_fondo_change(_e=None) -> None:
        val_f = str(dd_fondo.value or "limpio")
        row_ajustes_eco.visible = val_f.startswith("eco")
        dd_eco_skin.visible = val_f == "eco_otra_skin"
        _programar_preview(inmediato=True)

    sw_espejar.on_change = lambda _e: _programar_preview(inmediato=True)
    dd_fondo.on_select = _on_fondo_change
    dd_eco_skin.on_select = lambda _e: _programar_preview(inmediato=True)
    sl_eco_escala.on_change_end = lambda _e: _programar_preview(inmediato=True)
    sl_eco_opacidad.on_change_end = lambda _e: _programar_preview(inmediato=True)
    sl_eco_ox.on_change_end = lambda _e: _programar_preview(inmediato=True)
    sl_eco_oy.on_change_end = lambda _e: _programar_preview(inmediato=True)
    dd_estilo_txt.on_select = lambda _e: _programar_preview(inmediato=True)
    sl_escala.on_change_end = lambda _e: _programar_preview(inmediato=True)
    txt_buscar_item.on_change = _filtrar_items

    _refrescar_chips_items()

    def _on_expand_change(e: Any) -> None:
        if getattr(e, "data", "") in ("true", "True", True):
            _cargar_assets_si_falta()

    if expandido_inicial or (embebido and cargar_al_iniciar):
        _cargar_assets_si_falta()

    lbl_editando_ang = ft.Text("", size=11.5, color=GOLD, weight=ft.FontWeight.W_600)
    btn_guardar_en_ang = boton("Guardar en versión", icono=ft.Icons.SAVE, primario=True)
    btn_cancelar_ed_ang = ft.TextButton(content="Cancelar")
    row_editando_ang = ft.Container(
        bgcolor=SURFACE_ALT,
        border=ft.Border.all(1, GOLD),
        border_radius=8,
        padding=ft.Padding.symmetric(horizontal=10, vertical=6),
        visible=False,
        content=ft.Column(
            [
                ft.Row([ft.Icon(ft.Icons.EDIT, size=14, color=GOLD), ft.Container(content=lbl_editando_ang, expand=True)], spacing=6),
                ft.Row([btn_guardar_en_ang, btn_cancelar_ed_ang], spacing=6, vertical_alignment=ft.CrossAxisAlignment.CENTER),
            ],
            spacing=6,
            tight=True,
        ),
    )

    row_accion_principal = ft.Row(
        [
            btn_generar_mini,
            ft.IconButton(
                icon=ft.Icons.REFRESH,
                icon_size=18,
                icon_color=MUTED,
                tooltip="Refrescar vista previa",
                on_click=lambda _e: _programar_preview(inmediato=True),
            ),
        ],
        spacing=6,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
    )

    # Acordeon colapsable para ajustes avanzados (cerrado por defecto para no abrumar a usuarios nuevos)
    _icono_avanzado = ft.Icon(ft.Icons.EXPAND_MORE, size=18, color=MUTED)
    _cuerpo_avanzado = ft.Container(
        visible=False,
        padding=ft.Padding.only(top=8),
        content=ft.Column(
            [
                ft.Row([dd_fondo, sw_espejar], spacing=12, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                row_ajustes_eco,
                ft.Row(
                    [
                        dd_estilo_txt,
                        ft.Container(
                            expand=True,
                            content=ft.Row([ft.Text("Tamaño", size=11, color=MUTED, width=50), sl_escala], spacing=4),
                        ),
                    ],
                    spacing=10,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                row_color1,
                row_color2,
            ],
            spacing=8,
            tight=True,
        ),
    )

    def _toggle_avanzado(_e=None) -> None:
        _cuerpo_avanzado.visible = not _cuerpo_avanzado.visible
        _icono_avanzado.icon = ft.Icons.EXPAND_LESS if _cuerpo_avanzado.visible else ft.Icons.EXPAND_MORE
        try:
            page.update()
        except Exception:
            pass

    panel_avanzado = ft.Container(
        bgcolor=SURFACE_ALT,
        border=ft.Border.all(1, BORDER),
        border_radius=8,
        padding=ft.Padding.symmetric(horizontal=10, vertical=7),
        content=ft.Column(
            [
                ft.Container(
                    ink=True,
                    on_click=_toggle_avanzado,
                    content=ft.Row(
                        [
                            ft.Icon(ft.Icons.TUNE, size=15, color=GOLD),
                            ft.Text("Personalizar fondo, colores y tamaño", size=12, color=TEXT, weight=ft.FontWeight.W_500, expand=True),
                            _icono_avanzado,
                        ],
                        spacing=6,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                ),
                _cuerpo_avanzado,
            ],
            spacing=0,
            tight=True,
        ),
    )

    cuerpo_miniatura = ft.Row(
        [
            ft.Container(
                width=368,
                content=ft.Column(
                    [
                        preview_host,
                        ft.Row(
                            [ft.Container(content=lbl_hint_arrastre, expand=True), btn_reset_pos_libre],
                            spacing=4,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                        ft.Row(
                            [ring_prev, ft.Container(content=lbl_estado_m, expand=True), sw_vista_feed],
                            spacing=6,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                        row_editando_ang,
                        row_accion_principal,
                    ],
                    spacing=6,
                    tight=True,
                ),
            ),
            ft.Container(
                expand=True,
                padding=ft.Padding.only(top=4),
                content=ft.Column(
                    [
                        ft.Row([txt_titulo, txt_badge], spacing=8),
                        chips_presets_badge,
                        galeria_plantillas,
                        *(
                            [
                                ft.Row([dd_campeon, dd_skin], spacing=8, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                                txt_buscar_item,
                            ]
                            if permitir_elegir_campeon
                            else [
                                ft.Row([dd_skin, ft.Container(content=txt_buscar_item, expand=True)], spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                            ]
                        ),
                        row_resultados_items,
                        row_items_elegidos,
                        panel_avanzado,
                    ],
                    spacing=8,
                    tight=True,
                ),
            ),
        ],
        spacing=16,
        vertical_alignment=ft.CrossAxisAlignment.START,
    )

    # ---------------------------------------------------------- Pack 3 ángulos (Miniaturas dinámicas / A/B)
    prefijo_pack = f"{indice:02d}_{camp_slug}"
    ruta_manifiesto_pack = carpeta_salida_vod / f"{prefijo_pack}_pack_dinamico.json"
    _rival_ini_pack = str(rival_fn() or "").strip() if callable(rival_fn) else ""
    _textos_def_pack = sugerir_textos_pack_dinamico(
        campeon=str(estado_m["campeon"]),
        rival=_rival_ini_pack or None,
        kda_str=kda_str,
        texto_base=str(txt_titulo.value or ""),
        usar_ia=False,
    )
    _vars_pack_prev: dict[str, dict[str, Any]] = {}
    if ruta_manifiesto_pack.is_file():
        try:
            _m_raw = json.loads(ruta_manifiesto_pack.read_text(encoding="utf-8"))
            if isinstance(_m_raw, dict):
                for _v in _m_raw.get("variantes") or []:
                    if isinstance(_v, dict) and _v.get("angulo") in ("A", "B", "C"):
                        _vars_pack_prev[str(_v["angulo"])] = _v
        except Exception:
            pass

    estado_pack: dict[str, Any] = {
        "generando": False,
        "sugiriendo": False,
        "reaccion_png": None,
        "regenerando_ang": set(),
        "editando_ang": None,
        "estilos_por_ang": {
            ak: dict(v["estilo"])
            for ak, v in _vars_pack_prev.items()
            if isinstance(v.get("estilo"), dict)
        },
    }

    def _aplicar_estilo_al_creador(est: dict[str, Any]) -> None:
        estado_m["texto_x"] = est.get("texto_x")
        estado_m["texto_y"] = est.get("texto_y")
        _sync_hint_arrastre()
        if "plantilla_estilo" in est and est["plantilla_estilo"]:
            estado_m["plantilla_estilo"] = str(est["plantilla_estilo"])
            _pintar_galeria_plantillas()
        if "espejar_fondo" in est:
            sw_espejar.value = bool(est["espejar_fondo"])
        if "modo_fondo" in est and est["modo_fondo"]:
            val_mf = str(est["modo_fondo"])
            dd_fondo.value = val_mf
            row_ajustes_eco.visible = val_mf.startswith("eco")
            dd_eco_skin.visible = val_mf == "eco_otra_skin"
        if "estilo_texto" in est and est["estilo_texto"]:
            dd_estilo_txt.value = str(est["estilo_texto"])
        if "color_texto" in est and est["color_texto"]:
            estado_m["color_texto"] = str(est["color_texto"])
            _pintar_swatches("color_texto")
        if "color_texto2" in est and est["color_texto2"]:
            estado_m["color_texto2"] = str(est["color_texto2"])
            _pintar_swatches("color_texto2")
        if "texto_escala" in est and est["texto_escala"] is not None:
            try:
                sl_escala.value = min(max(float(est["texto_escala"]), 0.7), 1.3)
            except (TypeError, ValueError):
                pass
        if "eco_skin_id" in est and est["eco_skin_id"] is not None:
            dd_eco_skin.value = str(est["eco_skin_id"])
        if "eco_escala" in est and est["eco_escala"] is not None:
            try:
                sl_eco_escala.value = min(max(float(est["eco_escala"]), 0.5), 1.4)
            except (TypeError, ValueError):
                pass
        if "eco_opacidad" in est and est["eco_opacidad"] is not None:
            try:
                sl_eco_opacidad.value = min(max(float(est["eco_opacidad"]), 0.15), 0.95)
            except (TypeError, ValueError):
                pass
        if "eco_offset_x" in est and est["eco_offset_x"] is not None:
            try:
                sl_eco_ox.value = min(max(float(est["eco_offset_x"]), -300.0), 300.0)
            except (TypeError, ValueError):
                pass
        if "eco_offset_y" in est and est["eco_offset_y"] is not None:
            try:
                sl_eco_oy.value = min(max(float(est["eco_offset_y"]), -200.0), 200.0)
            except (TypeError, ValueError):
                pass

    def _cargar_variante_en_creador(ang_k: str) -> None:
        estado_pack["editando_ang"] = ang_k
        txt_titulo.value = str(campos_ang_pack[ang_k].value or "").strip()
        est_v = estado_pack["estilos_por_ang"].get(ang_k)
        if isinstance(est_v, dict) and est_v:
            _aplicar_estilo_al_creador(est_v)
        lbl_editando_ang.value = f"Editando versión {ang_k} · ajustá y guardá."
        btn_guardar_en_ang.content = f"Guardar en {ang_k}"
        row_editando_ang.visible = True
        row_accion_principal.visible = False
        _programar_preview(inmediato=True)
        mostrar_toast(f"Versión {ang_k} cargada en el creador", page=page)

    def _cancelar_edicion_ang(_e=None) -> None:
        estado_pack["editando_ang"] = None
        row_editando_ang.visible = False
        row_accion_principal.visible = True
        try:
            page.update()
        except Exception:
            pass

    def _guardar_en_ang_click(_e=None) -> None:
        ang_k = estado_pack.get("editando_ang")
        if ang_k not in ("A", "B", "C"):
            return
        cfg_act = _leer_cfg_actual()
        campos_ang_pack[ang_k].value = str(cfg_act["texto"] or "").strip()
        estado_pack["estilos_por_ang"][ang_k] = _estilo_global(cfg_act)
        if ang_k in dd_plantilla_cards:
            dd_plantilla_cards[ang_k].value = str(cfg_act.get("plantilla_estilo") or "heredar")
        estado_pack["editando_ang"] = None
        row_editando_ang.visible = False
        row_accion_principal.visible = True
        _regenerar_una_variante_click(ang_k)

    btn_guardar_en_ang.on_click = _guardar_en_ang_click
    btn_cancelar_ed_ang.on_click = _cancelar_edicion_ang

    def _crear_campo_angulo(valor: str) -> ft.TextField:
        return ft.TextField(
            label="Texto de la portada",
            value=valor,
            filled=True,
            fill_color=SURFACE_ALT,
            border=ft.OutlineInputBorder(border_radius=8, side=ft.BorderSide(1, BORDER)),
            border_color=BORDER,
            focused_border_color=GOLD,
            border_radius=8,
            text_size=12,
            label_style=ft.TextStyle(size=11, color=MUTED),
            dense=True,
            expand=True,
        )

    txt_ang_a = _crear_campo_angulo(
        str((_vars_pack_prev.get("A") or {}).get("texto") or _textos_def_pack["A"]),
    )
    txt_ang_b = _crear_campo_angulo(
        str((_vars_pack_prev.get("B") or {}).get("texto") or _textos_def_pack["B"]),
    )
    txt_ang_c = _crear_campo_angulo(
        str((_vars_pack_prev.get("C") or {}).get("texto") or _textos_def_pack["C"]),
    )
    campos_ang_pack: dict[str, ft.TextField] = {"A": txt_ang_a, "B": txt_ang_b, "C": txt_ang_c}

    def _abrir_studio_pack(_e=None) -> None:
        url = ""
        if callable(url_studio_fn):
            try:
                url = str(url_studio_fn() or "").strip()
            except Exception:
                url = ""
        webbrowser.open(url or "https://studio.youtube.com")

    lbl_estado_pack = ft.Text("", size=11.5, color=MUTED)
    ring_pack = ft.ProgressRing(width=14, height=14, stroke_width=2, color=GOLD, visible=False)
    btn_abrir_studio_pack = ft.TextButton(
        content="Abrir YouTube Studio",
        icon=ft.Icons.OPEN_IN_NEW,
        visible=False,
        style=ft.ButtonStyle(padding=ft.Padding.symmetric(horizontal=6, vertical=0)),
        on_click=_abrir_studio_pack,
    )
    row_estado_pack = ft.Row(
        [ring_pack, ft.Container(content=lbl_estado_pack, expand=True), btn_abrir_studio_pack],
        spacing=8,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
        visible=False,
    )

    def _set_estado_pack(
        texto: str,
        color: str = MUTED,
        cargando: bool = False,
        mostrar_studio: bool | None = None,
    ) -> None:
        lbl_estado_pack.value = texto
        lbl_estado_pack.color = color
        ring_pack.visible = cargando
        if mostrar_studio is not None:
            btn_abrir_studio_pack.visible = mostrar_studio
        row_estado_pack.visible = bool(texto) or cargando or bool(btn_abrir_studio_pack.visible)

    def _placeholder_preview_pack() -> ft.Control:
        return ft.Column(
            [
                ft.Icon(ft.Icons.IMAGE_OUTLINED, size=24, color=MUTED),
                ft.Text("Aún sin generar", size=11, color=MUTED),
            ],
            spacing=4,
            alignment=ft.MainAxisAlignment.CENTER,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            tight=True,
        )

    preview_boxes_pack: dict[str, ft.Container] = {}
    action_rows_pack: dict[str, ft.Row] = {}
    ring_card_pack: dict[str, ft.ProgressRing] = {}
    btn_regen_card_pack: dict[str, ft.IconButton] = {}
    for _ak in ("A", "B", "C"):
        preview_boxes_pack[_ak] = ft.Container(
            aspect_ratio=16 / 9,
            border_radius=8,
            bgcolor=CONSOLA_BG,
            border=ft.Border.all(1, BORDER),
            clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
            alignment=ft.Alignment.CENTER,
            ink=True,
            content=_placeholder_preview_pack(),
        )
        action_rows_pack[_ak] = ft.Row(
            [],
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
            visible=False,
        )
        ring_card_pack[_ak] = ft.ProgressRing(width=13, height=13, stroke_width=2, color=GOLD, visible=False)
        btn_regen_card_pack[_ak] = ft.IconButton(
            icon=ft.Icons.REFRESH,
            icon_size=16,
            icon_color=MUTED,
            padding=0,
            width=26,
            height=26,
            tooltip="Regenerar solo esta versión",
            on_click=lambda _e, ak=_ak: _regenerar_una_variante_click(ak),
        )

    def _usar_variante_como_principal(origen_jpg: Path, etq: str) -> None:
        try:
            dest_principal = (
                carpeta_salida_vod / f"{_sanitizar_slug(str(estado_m['campeon'] or campeon), fallback='Campeon')}_miniatura.jpg"
                if permitir_elegir_campeon
                else ruta_salida_jpg
            )
            dest_principal.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(origen_jpg, dest_principal)
            prev_src = origen_jpg.with_name(origen_jpg.stem + "_feed336.jpg")
            if prev_src.is_file():
                shutil.copy2(prev_src, dest_principal.with_name(dest_principal.stem + "_feed336.jpg"))
            _pintar_preview_bytes(origen_jpg.read_bytes())
            _set_estado_pack(f"«{etq}» quedó como portada principal ({dest_principal.name}).", GREEN)
            mostrar_toast(f"Principal actualizada: {etq}", page=page)
        except Exception as ex_cp:
            _set_estado_pack(f"Error copiando principal: {ex_cp}", RED)
            mostrar_toast(f"Error: {ex_cp}", tipo="error", page=page)
        try:
            page.update()
        except Exception:
            pass

    def _abrir_zoom_variante(img_path: Path, etiqueta: str, texto_v: str, kb: int) -> None:
        if not img_path.is_file():
            return
        try:
            raw_b = img_path.read_bytes()
        except OSError:
            return
        dlg_ref: dict[str, Any] = {}

        def _usar_y_cerrar(_e=None) -> None:
            _usar_variante_como_principal(img_path, etiqueta)
            cerrar_dialogo(dlg_ref.get("dlg"), page=page)

        dlg = ft.AlertDialog(
            modal=False,
            bgcolor=SURFACE,
            title=ft.Column(
                [
                    ft.Text(etiqueta, size=15, weight=ft.FontWeight.BOLD, color=TEXT),
                    ft.Text(
                        f"1280×720 · {kb} KB · {img_path.name}" + (f" · «{texto_v}»" if texto_v else ""),
                        size=11.5,
                        color=MUTED,
                    ),
                ],
                spacing=2,
                tight=True,
            ),
            content=ft.Container(
                width=820,
                height=462,
                bgcolor=CONSOLA_BG,
                border_radius=10,
                border=ft.Border.all(1, BORDER),
                clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
                alignment=ft.Alignment.CENTER,
                content=ft.Image(src=raw_b, width=820, height=462, fit=ft.BoxFit.CONTAIN),
            ),
            actions=[
                boton("Usar como principal", icono=ft.Icons.STAR_OUTLINE, primario=True, on_click=_usar_y_cerrar),
                ft.TextButton(content="Cerrar", on_click=lambda _e: cerrar_dialogo(dlg, page=page)),
            ],
            actions_alignment=ft.MainAxisAlignment.END,
        )
        dlg_ref["dlg"] = dlg
        abrir_dialogo(dlg, page=page)

    def _renderizar_tarjetas_pack(items: list[dict[str, Any]]) -> None:
        etq_default = {
            "A": "A · Tu cara",
            "B": "B · Build y partida",
            "C": "C · Curiosidad",
        }
        por_angulo: dict[str, dict[str, Any]] = {
            str(it.get("angulo") or ""): it for it in items if it.get("angulo") in ("A", "B", "C")
        }
        for ang_k in ("A", "B", "C"):
            box = preview_boxes_pack[ang_k]
            act_row = action_rows_pack[ang_k]
            it = por_angulo.get(ang_k)
            if not it:
                continue
            p_img = Path(it["path"])
            if not p_img.is_file():
                continue
            try:
                raw_p = p_img.read_bytes()
            except OSError:
                continue
            etq = str(it.get("etiqueta") or etq_default[ang_k])
            txt_it = str(it.get("texto") or "")
            kb = int(it.get("tamano_bytes") or len(raw_p)) // 1024
            box.content = ft.Image(src=raw_p, fit=ft.BoxFit.CONTAIN, expand=True)
            box.tooltip = "Clic para ver en grande (1280×720)"
            box.on_click = (
                lambda _e, img_p=p_img, label=etq, tv=txt_it, tam_kb=kb: _abrir_zoom_variante(img_p, label, tv, tam_kb)
            )
            act_row.controls = [
                ft.TextButton(
                    content="Usar como principal",
                    icon=ft.Icons.STAR_OUTLINE,
                    style=ft.ButtonStyle(padding=ft.Padding.symmetric(horizontal=6, vertical=0)),
                    on_click=lambda _e, orig=p_img, label=etq: _usar_variante_como_principal(orig, label),
                ),
                ft.Text(f"{kb} KB", size=10.5, color=MUTED),
            ]
            act_row.visible = True

    if _vars_pack_prev:
        _items_ini = []
        for _ang_k in ("A", "B", "C"):
            _v = _vars_pack_prev.get(_ang_k)
            if _v and _v.get("archivo"):
                _fp = carpeta_salida_vod / str(_v["archivo"])
                if _fp.is_file():
                    _items_ini.append({**_v, "path": _fp})
        if _items_ini:
            _renderizar_tarjetas_pack(_items_ini)
            _set_estado_pack("Listas · subilas en YouTube Studio → Experimentos", MUTED, mostrar_studio=True)

    lbl_chip_reaccion = ft.Text(
        "",
        size=11,
        color=GREEN,
        max_lines=1,
        overflow=ft.TextOverflow.ELLIPSIS,
    )
    row_favoritas_reaccion = ft.Row(
        spacing=6,
        wrap=True,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
        visible=False,
    )

    def _refrescar_favoritas_reaccion() -> None:
        favs = listar_reacciones_favoritas(cache_dir, limite=5)
        row_favoritas_reaccion.controls.clear()
        if not favs:
            row_favoritas_reaccion.visible = False
            return
        act_res: Path | None = None
        if estado_pack.get("reaccion_png"):
            try:
                act_res = Path(estado_pack["reaccion_png"]).resolve()
            except OSError:
                act_res = None

        for p_fav in favs:
            try:
                raw_f = p_fav.read_bytes()
                p_res = p_fav.resolve()
            except OSError:
                continue
            es_activa = act_res is not None and p_res == act_res

            def _toggle_fav(_e=None, target=p_fav, activa=es_activa) -> None:
                if activa:
                    estado_pack["reaccion_png"] = None
                    btn_foto_reaccion.visible = callable(seleccionar_imagen_fn)
                    chip_reaccion_pack.visible = False
                else:
                    estado_pack["reaccion_png"] = str(target)
                    lbl_chip_reaccion.value = target.name
                    btn_foto_reaccion.visible = False
                    chip_reaccion_pack.visible = True
                _refrescar_favoritas_reaccion()
                try:
                    page.update()
                except Exception:
                    pass

            def _borrar_fav(_e=None, target=p_fav) -> None:
                eliminar_reaccion_favorita(target, cache_dir)
                if estado_pack.get("reaccion_png"):
                    try:
                        if Path(estado_pack["reaccion_png"]).resolve() == target.resolve():
                            estado_pack["reaccion_png"] = None
                            btn_foto_reaccion.visible = callable(seleccionar_imagen_fn)
                            chip_reaccion_pack.visible = False
                    except OSError:
                        pass
                _refrescar_favoritas_reaccion()
                try:
                    page.update()
                except Exception:
                    pass

            row_favoritas_reaccion.controls.append(
                ft.Container(
                    bgcolor=SURFACE_ALT,
                    border=ft.Border.all(2 if es_activa else 1, GREEN if es_activa else BORDER),
                    border_radius=8,
                    padding=ft.Padding.only(left=2, top=2, bottom=2, right=1),
                    tooltip=f"Usar {p_fav.name}" if not es_activa else f"Quitar selección ({p_fav.name})",
                    content=ft.Row(
                        [
                            ft.Container(
                                width=28,
                                height=28,
                                border_radius=6,
                                clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
                                ink=True,
                                on_click=_toggle_fav,
                                content=ft.Image(src=raw_f, width=28, height=28, fit=ft.BoxFit.COVER),
                            ),
                            ft.IconButton(
                                icon=ft.Icons.CLOSE,
                                icon_size=11,
                                icon_color=MUTED,
                                padding=0,
                                width=16,
                                height=16,
                                tooltip="Quitar de favoritas",
                                on_click=_borrar_fav,
                            ),
                        ],
                        spacing=1,
                        tight=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                )
            )
        row_favoritas_reaccion.visible = bool(row_favoritas_reaccion.controls)

    def _limpiar_foto_reaccion(_e=None) -> None:
        estado_pack["reaccion_png"] = None
        btn_foto_reaccion.visible = callable(seleccionar_imagen_fn)
        chip_reaccion_pack.visible = False
        _refrescar_favoritas_reaccion()
        try:
            page.update()
        except Exception:
            pass

    btn_limpiar_reaccion = ft.IconButton(
        icon=ft.Icons.CLOSE,
        icon_size=13,
        icon_color=MUTED,
        padding=0,
        width=20,
        height=20,
        tooltip="Quitar foto",
        on_click=_limpiar_foto_reaccion,
    )

    chip_reaccion_pack = ft.Container(
        bgcolor=SURFACE_ALT,
        border=ft.Border.all(1, ft.Colors.with_opacity(0.45, GREEN)),
        border_radius=12,
        padding=ft.Padding.only(left=8, right=2, top=2, bottom=2),
        visible=False,
        content=ft.Row(
            [
                ft.Icon(ft.Icons.FACE, size=13, color=GREEN),
                ft.Container(content=lbl_chip_reaccion, expand=True),
                btn_limpiar_reaccion,
            ],
            spacing=4,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
    )

    def _elegir_foto_reaccion(_e=None) -> None:
        if not callable(seleccionar_imagen_fn):
            return
        try:
            ruta = seleccionar_imagen_fn()
        except Exception:
            ruta = None
        if not ruta:
            return
        ruta_eff = Path(ruta)
        try:
            ruta_eff = guardar_reaccion_favorita(ruta, cache_dir)
        except Exception:
            pass
        estado_pack["reaccion_png"] = str(ruta_eff)
        lbl_chip_reaccion.value = ruta_eff.name
        btn_foto_reaccion.visible = False
        chip_reaccion_pack.visible = True
        _refrescar_favoritas_reaccion()
        try:
            page.update()
        except Exception:
            pass

    btn_foto_reaccion = ft.TextButton(
        content="+ Tu foto (opcional)",
        icon=ft.Icons.ADD_PHOTO_ALTERNATE_OUTLINED,
        style=ft.ButtonStyle(padding=ft.Padding.symmetric(horizontal=4, vertical=0)),
        visible=callable(seleccionar_imagen_fn),
        on_click=_elegir_foto_reaccion,
    )
    _refrescar_favoritas_reaccion()

    footer_card_a: ft.Control = (
        ft.Container(
            height=30,
            alignment=ft.Alignment.CENTER_LEFT,
            content=ft.Row(
                [btn_foto_reaccion, ft.Container(content=chip_reaccion_pack, expand=True)],
                spacing=4,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )
        if callable(seleccionar_imagen_fn)
        else ft.Container(
            height=30,
            alignment=ft.Alignment.CENTER_LEFT,
            content=ft.Text("Usa encuadre espejado o tu foto", size=11, color=MUTED),
        )
    )
    lbl_footer_b = ft.Text("Usa los ítems y recuadro de arriba", size=11, color=MUTED)

    def _sync_aviso_card_b() -> None:
        vacio = not estado_m["item_ids"] and not str(txt_badge.value or "").strip()
        if vacio:
            lbl_footer_b.value = "B se verá vacía: agregá ítems o recuadro arriba"
            lbl_footer_b.color = AMBER
        else:
            lbl_footer_b.value = "Usa los ítems y recuadro de arriba"
            lbl_footer_b.color = MUTED

    _sync_aviso_card_b()
    _prev_badge_cb = txt_badge.on_change

    def _on_badge_change_con_aviso(e=None) -> None:
        _sync_aviso_card_b()
        if callable(_prev_badge_cb):
            _prev_badge_cb(e)

    txt_badge.on_change = _on_badge_change_con_aviso
    estado_m["on_sync_b"] = _sync_aviso_card_b
    footer_card_b = ft.Container(
        height=30,
        alignment=ft.Alignment.CENTER_LEFT,
        content=lbl_footer_b,
    )
    footer_card_c = ft.Container(
        height=30,
        alignment=ft.Alignment.CENTER_LEFT,
        content=ft.Text("Duelo VS sin tapar caras", size=11, color=MUTED),
    )

    dd_plantilla_cards: dict[str, ft.Dropdown] = {}

    def _overrides_pack_efectivos() -> dict[str, dict[str, Any]]:
        out_ov: dict[str, dict[str, Any]] = {}
        for ak in ("A", "B", "C"):
            est_a = dict(estado_pack["estilos_por_ang"].get(ak) or {})
            dd_c = dd_plantilla_cards.get(ak)
            pl_c = str(dd_c.value or "heredar") if dd_c is not None else "heredar"
            if pl_c != "heredar":
                est_a["plantilla_estilo"] = pl_c
            if est_a:
                out_ov[ak] = est_a
        return out_ov

    def _construir_tarjeta_angulo(
        *,
        ang_k: str,
        badge_texto: str,
        badge_color: str,
        subtitulo_card: str,
        campo_texto: ft.TextField,
        footer_control: ft.Control,
        extra_controls: list[ft.Control] | None = None,
    ) -> ft.Container:
        def _guardar_en_biblioteca(_e=None) -> None:
            val = str(campo_texto.value or "").strip()
            if not val:
                mostrar_toast("Escribí una frase antes de guardarla en Biblioteca.", tipo="error", page=page)
                return
            try:
                import banco_estilo as _be
                _be.agregar_miniatura_usuario(val)
                mostrar_toast("Frase guardada en Biblioteca · Miniaturas", page=page)
            except Exception as ex_be:
                mostrar_toast(f"No se pudo guardar en Biblioteca: {ex_be}", tipo="error", page=page)

        btn_guardar_bib = ft.IconButton(
            icon=ft.Icons.BOOKMARK_ADD_OUTLINED,
            icon_size=17,
            icon_color=MUTED,
            tooltip="Guardar frase en Biblioteca",
            width=32,
            height=32,
            padding=0,
            on_click=_guardar_en_biblioteca,
        )
        _pl_ini_card = str((estado_pack["estilos_por_ang"].get(ang_k) or {}).get("plantilla_estilo") or "heredar")
        if _pl_ini_card not in {k for k, _ in PLANTILLAS_ESTILO}:
            _pl_ini_card = "heredar"

        def _on_pl_card_select(_e=None, ak=ang_k) -> None:
            val_pc = str(dd_plantilla_cards[ak].value or "heredar")
            if val_pc == "heredar":
                if ak in estado_pack["estilos_por_ang"]:
                    estado_pack["estilos_por_ang"][ak].pop("plantilla_estilo", None)
            else:
                estado_pack["estilos_por_ang"].setdefault(ak, {})["plantilla_estilo"] = val_pc

        dd_pl_card = ft.Dropdown(
            label="Estilo",
            value=_pl_ini_card,
            options=[ft.DropdownOption(key="heredar", text="Heredar de arriba")]
            + [ft.DropdownOption(key=k, text=nom) for k, nom in PLANTILLAS_ESTILO],
            on_select=_on_pl_card_select,
            **_estilo_dd,
        )
        dd_plantilla_cards[ang_k] = dd_pl_card
        btn_editar_en_creador = ft.IconButton(
            icon=ft.Icons.EDIT_OUTLINED,
            icon_size=16,
            icon_color=MUTED,
            padding=0,
            width=26,
            height=26,
            tooltip=f"Editar versión {ang_k} en el creador de arriba",
            on_click=lambda _e, ak=ang_k: _cargar_variante_en_creador(ak),
        )
        controles_card: list[ft.Control] = [
            ft.Column(
                [
                    ft.Row(
                        [
                            badge_estado(badge_texto, badge_color),
                            ft.Row(
                                [ring_card_pack[ang_k], btn_editar_en_creador, btn_regen_card_pack[ang_k]],
                                spacing=2,
                                tight=True,
                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            ),
                        ],
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Text(subtitulo_card, size=11, color=MUTED, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                ],
                spacing=4,
                tight=True,
            ),
            preview_boxes_pack[ang_k],
            action_rows_pack[ang_k],
            ft.Row([campo_texto, btn_guardar_bib], spacing=4, vertical_alignment=ft.CrossAxisAlignment.CENTER),
            dd_pl_card,
            footer_control,
        ]
        if extra_controls:
            controles_card.extend(extra_controls)
        return ft.Container(
            bgcolor=SURFACE,
            border=ft.Border.all(1, BORDER),
            border_radius=12,
            padding=12,
            expand=True,
            content=ft.Column(
                controles_card,
                spacing=8,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                tight=True,
            ),
        )

    def _regenerar_una_variante_click(ang_k: str) -> None:
        if estado_pack["generando"] or ang_k in estado_pack["regenerando_ang"]:
            return
        estado_pack["regenerando_ang"].add(ang_k)
        btn_regen_card_pack[ang_k].disabled = True
        ring_card_pack[ang_k].visible = True
        cfg_actual = _leer_cfg_actual()
        ov_k = _overrides_pack_efectivos().get(ang_k)
        estilo_eff = {**_estilo_global(cfg_actual), **(ov_k or {})}
        riv_act = str(rival_fn() or "").strip() if callable(rival_fn) else ""
        texto_in = str(campos_ang_pack[ang_k].value or "").strip()
        reac_arg = estado_pack.get("reaccion_png")
        pref_eff = (
            _sanitizar_slug(cfg_actual["campeon"], fallback="Campeon")
            if permitir_elegir_campeon
            else prefijo_pack
        )
        try:
            page.update()
        except Exception:
            pass

        def _worker_una() -> None:
            err = ""
            res_item: dict[str, Any] | None = None
            try:
                res_item = generar_variante_miniatura_dinamica(
                    carpeta_salida_vod,
                    pref_eff,
                    ang_k,
                    campeon=cfg_actual["campeon"],
                    skin_id=cfg_actual["skin_id"],
                    rival=riv_act or None,
                    badge_texto=cfg_actual["badge_texto"] or None,
                    item_ids=cfg_actual["item_ids"],
                    texto=texto_in or None,
                    reaccion_png=reac_arg,
                    vod_path=vod_path,
                    vod_segundo=vod_segundo,
                    cache_dir=cache_dir,
                    config=config,
                    guardar_preview_feed=True,
                    estilo_global=estilo_eff,
                )
                log_fn(f"[MINIATURA PACK] Regenerada variante {ang_k} en {carpeta_salida_vod}")
            except Exception as ex:
                err = str(ex)

            def _ui_una() -> None:
                estado_pack["regenerando_ang"].discard(ang_k)
                btn_regen_card_pack[ang_k].disabled = False
                ring_card_pack[ang_k].visible = False
                if err:
                    _set_estado_pack(f"Error en versión {ang_k}: {err[:90]}", RED)
                    mostrar_toast(f"Error en {ang_k}: {err[:75]}", tipo="error", page=page)
                elif res_item is not None:
                    _renderizar_tarjetas_pack([res_item])
                    _set_estado_pack(f"Versión {ang_k} actualizada.", GREEN, mostrar_studio=True)
                    mostrar_toast(f"Versión {ang_k} actualizada", page=page)
                try:
                    page.update()
                except Exception:
                    pass

            dispatch_ui_fn(_ui_una)

        threading.Thread(target=_worker_una, daemon=True).start()

    def _sugerir_textos_ia_click(_e=None) -> None:
        if estado_pack["sugiriendo"]:
            return
        estado_pack["sugiriendo"] = True
        btn_sugerir_pack.disabled = True
        _set_estado_pack("Buscando 3 ideas de texto...", GOLD, cargando=True)
        cfg_actual = _leer_cfg_actual()
        riv_act = str(rival_fn() or "").strip() if callable(rival_fn) else ""
        items_nom = [
            str(estado_m["catalogo_items"].get(str(iid), "")).strip()
            for iid in cfg_actual["item_ids"]
        ]
        items_nom = [n for n in items_nom if n]
        ctx_partida = ""
        if callable(contexto_fn):
            try:
                ctx_partida = str(contexto_fn() or "").strip()
            except Exception:
                ctx_partida = ""
        try:
            page.update()
        except Exception:
            pass

        def _worker_sug() -> None:
            res_t = sugerir_textos_pack_dinamico(
                campeon=cfg_actual["campeon"],
                rival=riv_act or None,
                kda_str=kda_str,
                badge_texto=cfg_actual["badge_texto"],
                items_nombres=items_nom,
                texto_base=cfg_actual["texto"],
                contexto=ctx_partida,
                usar_ia=True,
                config=config,
            )

            def _ui_sug() -> None:
                estado_pack["sugiriendo"] = False
                btn_sugerir_pack.disabled = False
                txt_ang_a.value = res_t["A"]
                txt_ang_b.value = res_t["B"]
                txt_ang_c.value = res_t["C"]
                _set_estado_pack("Ideas listas · revisalas y tocá «Generar las 3».", GREEN)
                try:
                    page.update()
                except Exception:
                    pass

            dispatch_ui_fn(_ui_sug)

        threading.Thread(target=_worker_sug, daemon=True).start()

    def _generar_pack_click(_e=None) -> None:
        if estado_pack["generando"]:
            return
        estado_pack["generando"] = True
        btn_generar_pack.disabled = True
        _set_estado_pack("Generando las 3 portadas...", GOLD, cargando=True)
        cfg_actual = _leer_cfg_actual()
        _sync_aviso_card_b()
        overrides_pack = _overrides_pack_efectivos()
        riv_act = str(rival_fn() or "").strip() if callable(rival_fn) else ""
        textos_in = {
            "A": str(txt_ang_a.value or "").strip(),
            "B": str(txt_ang_b.value or "").strip(),
            "C": str(txt_ang_c.value or "").strip(),
        }
        reac_arg = estado_pack.get("reaccion_png")
        pref_eff = (
            _sanitizar_slug(cfg_actual["campeon"], fallback="Campeon")
            if permitir_elegir_campeon
            else prefijo_pack
        )
        try:
            page.update()
        except Exception:
            pass

        def _worker_pack() -> None:
            err = ""
            res_items: list[dict[str, Any]] = []
            try:
                res_items = generar_pack_miniaturas_dinamicas(
                    carpeta_salida_vod,
                    pref_eff,
                    campeon=cfg_actual["campeon"],
                    skin_id=cfg_actual["skin_id"],
                    rival=riv_act or None,
                    badge_texto=cfg_actual["badge_texto"] or None,
                    item_ids=cfg_actual["item_ids"],
                    textos=textos_in,
                    reaccion_png=reac_arg,
                    vod_path=vod_path,
                    vod_segundo=vod_segundo,
                    cache_dir=cache_dir,
                    usar_ia=False,
                    config=config,
                    guardar_preview_feed=True,
                    estilo_global=_estilo_global(cfg_actual),
                    estilos_por_angulo=overrides_pack or None,
                )
                log_fn(f"[MINIATURA PACK] Generadas 3 variantes en {carpeta_salida_vod}")
            except Exception as ex:
                err = str(ex)

            def _ui_pack() -> None:
                estado_pack["generando"] = False
                btn_generar_pack.disabled = False
                if err:
                    _set_estado_pack(f"Error al generar: {err[:100]}", RED)
                    mostrar_toast(f"Error al generar: {err[:80]}", tipo="error", page=page)
                else:
                    _renderizar_tarjetas_pack(res_items)
                    _set_estado_pack(
                        "Listas · subilas en YouTube Studio → Experimentos",
                        GREEN,
                        mostrar_studio=True,
                    )
                    mostrar_toast("Las 3 miniaturas están listas", page=page)
                try:
                    page.update()
                except Exception:
                    pass

            dispatch_ui_fn(_ui_pack)

        threading.Thread(target=_worker_pack, daemon=True).start()

    _COMBOS_3_ESTILOS = (
        ("clasica", "item_heroe", "bicolor_abajo"),
        ("globo_dialogo", "stats_laterales", "placa_dorada"),
        ("momento_clave", "item_heroe", "bicolor_abajo"),
    )
    _idx_combo_pack = {"i": 0}

    def _variar_3_estilos_click(_e=None) -> None:
        combo = _COMBOS_3_ESTILOS[_idx_combo_pack["i"] % len(_COMBOS_3_ESTILOS)]
        _idx_combo_pack["i"] += 1
        for ak, pl_k in zip(("A", "B", "C"), combo):
            estado_pack["estilos_por_ang"].setdefault(ak, {})["plantilla_estilo"] = pl_k
            if ak in dd_plantilla_cards:
                dd_plantilla_cards[ak].value = pl_k
        nombres_pl = dict(PLANTILLAS_ESTILO)
        resumen = " · ".join(f"{ak}: {nombres_pl.get(pk, pk).split('(')[0].strip()}" for ak, pk in zip(("A", "B", "C"), combo))
        _set_estado_pack(f"Estilos asignados ({resumen}) · tocá «Generar las 3».", GOLD)
        mostrar_toast("3 estilos distintos asignados", page=page)
        try:
            page.update()
        except Exception:
            pass

    btn_sugerir_pack = boton(
        "Sugerir textos",
        icono=ft.Icons.AUTO_AWESOME,
        primario=False,
        on_click=_sugerir_textos_ia_click,
    )
    btn_variar_estilos = boton(
        "3 estilos",
        icono=ft.Icons.SHUFFLE,
        primario=False,
        on_click=_variar_3_estilos_click,
    )
    btn_generar_pack = boton(
        "Generar las 3",
        icono=ft.Icons.AUTO_AWESOME_MOTION,
        primario=True,
        on_click=_generar_pack_click,
    )
    btn_abrir_carpeta_pack = ft.IconButton(
        icon=ft.Icons.FOLDER_OPEN,
        icon_size=19,
        icon_color=MUTED,
        tooltip="Abrir carpeta de miniaturas",
        visible=callable(abrir_en_explorador),
        on_click=lambda _e: abrir_en_explorador(carpeta_salida_vod) if callable(abrir_en_explorador) else None,
    )

    row_pack_cards = ft.Row(
        [
            _construir_tarjeta_angulo(
                ang_k="A",
                badge_texto="A · Tu cara",
                badge_color=CYAN,
                subtitulo_card="Para quienes ya te conocen",
                campo_texto=txt_ang_a,
                footer_control=footer_card_a,
                extra_controls=[row_favoritas_reaccion],
            ),
            _construir_tarjeta_angulo(
                ang_k="B",
                badge_texto="B · Build y partida",
                badge_color=GOLD,
                subtitulo_card="Ítems y KDA, sin tu cara",
                campo_texto=txt_ang_b,
                footer_control=footer_card_b,
            ),
            _construir_tarjeta_angulo(
                ang_k="C",
                badge_texto="C · Curiosidad",
                badge_color=AMBER,
                subtitulo_card="Limpia, para público nuevo",
                campo_texto=txt_ang_c,
                footer_control=footer_card_c,
            ),
        ],
        spacing=12,
        vertical_alignment=ft.CrossAxisAlignment.START,
    )

    bloque_pack_dinamico = ft.Column(
        [
            ft.Divider(height=16, color=BORDER),
            ft.Row(
                [
                    ft.Column(
                        [
                            ft.Text(
                                "Miniaturas dinámicas (3 versiones)",
                                size=13.5,
                                weight=ft.FontWeight.BOLD,
                                color=TEXT,
                            ),
                            ft.Text(
                                "Creá 3 portadas distintas para probar en YouTube cuál trae más visitas.",
                                size=11.5,
                                color=MUTED,
                            ),
                        ],
                        spacing=2,
                        tight=True,
                        expand=True,
                    ),
                    ft.Row(
                        [btn_sugerir_pack, btn_variar_estilos, btn_generar_pack, btn_abrir_carpeta_pack],
                        spacing=8,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                ],
                spacing=12,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            row_pack_cards,
            row_estado_pack,
        ],
        spacing=10,
        tight=True,
    )

    if embebido:
        return ft.Container(
            data={"cargar_assets": _cargar_assets_si_falta},
            bgcolor=SURFACE_ALT,
            border=ft.Border.all(1, BORDER),
            border_radius=10,
            padding=14,
            content=ft.Column([cuerpo_miniatura, bloque_pack_dinamico], spacing=10, tight=True),
        )

    return ft.Container(
        data={"cargar_assets": _cargar_assets_si_falta},
        bgcolor=SURFACE_ALT,
        border=ft.Border.all(1, BORDER),
        border_radius=10,
        content=ft.ExpansionTile(
            title=ft.Row(
                [
                    ft.Icon(ft.Icons.AUTO_AWESOME, size=16, color=GOLD),
                    ft.Text(titulo_panel, size=12.5, weight=ft.FontWeight.W_600, color=TEXT),
                ],
                spacing=6,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            subtitle=ft.Text(subtitulo_panel, size=11, color=MUTED),
            expanded=expandido_inicial,
            on_change=_on_expand_change,
            tile_padding=ft.Padding.symmetric(horizontal=12, vertical=2),
            controls_padding=ft.Padding.only(left=12, right=12, bottom=12),
            icon_color=GOLD,
            collapsed_icon_color=MUTED,
            controls=[cuerpo_miniatura, bloque_pack_dinamico],
        ),
    )


def construir_vista_videos_largos(ctx: dict) -> dict:
    """Construye la pestaña 'Videos Largos' y devuelve su vista y función de refresco."""
    page = ctx["page"]
    config = ctx.get("config")
    log_fn = ctx["log_fn"]
    dispatch_ui_fn = ctx["dispatch_ui_fn"]
    base_dir_fn = ctx["base_dir_fn"]
    eventos_dir_fn = ctx["eventos_dir_fn"]
    escanear_vods_fn = ctx.get("escanear_vods")
    abrir_en_explorador = ctx["abrir_en_explorador"]
    ubicar_binario_fn = ctx["ubicar_binario_edicion"]
    obtener_duracion_fn = ctx["obtener_duracion_video_edicion"]
    seleccionar_imagen_fn = ctx.get("seleccionar_imagen_nativa_windows")
    SIN_VENTANA = ctx["SIN_VENTANA"]

    estado_vl: dict[str, Any] = {
        "detectando": False,
        "renderizando": False,
        "vod_path": None,
        "vod_inicio_epoch": 0.0,
        "vod_duracion_s": 0.0,
        "segmentos_srt": [],
    }

    def _vods_dir() -> Path:
        d = Path(base_dir_fn()) / "VODs"
        try:
            d.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        return d

    def _videos_largos_dir() -> Path:
        d = Path(base_dir_fn()) / "Videos_Largos"
        try:
            d.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        return d

    vod_dropdown = ft.Dropdown(
        label="VOD en App/VODs",
        hint_text="Seleccioná una grabación con sesiones de Eventos_LoL...",
        filled=True,
        fill_color=SURFACE_ALT,
        border={
            ft.ControlState.DEFAULT: ft.OutlineInputBorder(border_radius=10, side=ft.BorderSide(1, BORDER)),
            ft.ControlState.FOCUSED: ft.OutlineInputBorder(border_radius=10, side=ft.BorderSide(1.5, GOLD)),
        },
        text_size=13,
        label_style=ft.TextStyle(size=12, color=MUTED),
        options=[],
        expand=True,
        dense=True,
    )

    lbl_resumen_vod = ft.Text(
        "Elegí un VOD y pulsá 'Detectar partidas' para cruzarlo con App/Eventos_LoL.",
        size=12,
        color=MUTED,
    )
    ring_detectar = ft.ProgressRing(width=16, height=16, stroke_width=2, color=GOLD, visible=False)

    btn_detectar = boton(
        "Detectar partidas",
        icono=ft.Icons.SEARCH,
        primario=True,
        on_click=lambda e: detectar_partidas_click(),
    )
    btn_refrescar_vods = ft.IconButton(
        icon=ft.Icons.REFRESH,
        icon_size=19,
        icon_color=MUTED,
        tooltip="Refrescar lista de VODs",
        on_click=lambda e: refrescar_vods_largos(notificar=True),
    )
    btn_abrir_salida_raiz = boton(
        "Abrir Videos_Largos",
        icono=ft.Icons.FOLDER_OPEN,
        on_click=lambda e: abrir_en_explorador(_videos_largos_dir()),
    )

    contenedor_partidas = ft.Column(spacing=12, tight=True)

    def _placeholder_partidas(titulo_txt: str, detalle_txt: str, icono=ft.Icons.MOVIE_FILTER) -> ft.Container:
        return ft.Container(
            bgcolor=SURFACE,
            border=ft.Border.all(1, BORDER),
            border_radius=12,
            padding=ft.Padding.symmetric(horizontal=24, vertical=36),
            alignment=ft.Alignment.CENTER,
            content=ft.Column(
                [
                    ft.Container(
                        width=48,
                        height=48,
                        border_radius=14,
                        bgcolor=ft.Colors.with_opacity(0.12, GOLD),
                        border=ft.Border.all(1, ft.Colors.with_opacity(0.30, GOLD)),
                        alignment=ft.Alignment.CENTER,
                        content=ft.Icon(icono, size=24, color=GOLD),
                    ),
                    ft.Text(titulo_txt, size=14, weight=ft.FontWeight.BOLD, color=TEXT, text_align=ft.TextAlign.CENTER),
                    ft.Text(detalle_txt, size=12, color=MUTED, text_align=ft.TextAlign.CENTER),
                ],
                spacing=8,
                tight=True,
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

    contenedor_partidas.controls.append(
        _placeholder_partidas(
            "Sin partidas cargadas",
            "Seleccioná un VOD arriba y hacé clic en 'Detectar partidas' para armar los recortes largos por partida.",
        )
    )

    def refrescar_vods_largos(notificar: bool = False) -> None:
        items = _listar_vods_completos(_vods_dir(), escanear_vods_fn)
        prev = vod_dropdown.value
        vod_dropdown.options = [ft.DropdownOption(key=str(p), text=etiq) for p, etiq in items]
        claves = {str(p) for p, _ in items}
        if prev in claves:
            vod_dropdown.value = prev
        elif items:
            vod_dropdown.value = str(items[0][0])
        else:
            vod_dropdown.value = None
        if notificar:
            mostrar_toast(f"{len(items)} VOD(s) disponible(s) en App/VODs.", page=page)
        try:
            page.update()
        except Exception:
            pass

    def _construir_tarjeta_partida(
        partida: dict,
        vod_path: Path,
        vod_inicio_epoch: float,
        segmentos_srt: list[dict],
    ) -> ft.Control:
        indice = int(partida["indice"])
        campeon = str(partida.get("campeon") or "").strip() or "Campeon"
        rivales: list[str] = [str(r).strip() for r in (partida.get("rivales") or []) if str(r).strip()]
        resultado = str(partida.get("resultado") or "Desconocido")
        kda = partida.get("kda") or {}
        k_val = int(kda.get("kills", 0))
        d_val = int(kda.get("deaths", 0))
        a_val = int(kda.get("assists", 0))
        ini_vod_s = float(partida["inicio_vod_s"])
        fin_vod_s = float(partida["fin_vod_s"])

        eventos_partida, muertes_partida = _extraer_eventos_y_muertes_partida(
            partida["archivo"],
            vod_inicio_epoch=vod_inicio_epoch,
            inicio_vod_s=ini_vod_s,
            fin_vod_s=fin_vod_s,
        )

        nombre_vod_carpeta = _nombre_vod_salida(vod_path)
        carpeta_salida_vod = _videos_largos_dir() / nombre_vod_carpeta
        camp_slug = _sanitizar_slug(campeon, fallback="Campeon")
        ruta_plan_especifico = carpeta_salida_vod / f"{indice:02d}_{camp_slug}_plan_cortes.json"

        # Estado local de la tarjeta de esta partida
        rival_inicial = rivales[0] if rivales else ""
        plan_cargado_disco = None
        if ruta_plan_especifico.is_file():
            try:
                prev_doc = cargar_plan_cortes(str(ruta_plan_especifico))
                if isinstance(prev_doc.get("plan"), dict) and "tramos_cortar" in prev_doc["plan"]:
                    plan_cargado_disco = prev_doc["plan"]
                    riv_prev = str((prev_doc.get("partida") or {}).get("rival_seleccionado") or "").strip()
                    if riv_prev in rivales or riv_prev == "":
                        rival_inicial = riv_prev
            except Exception:
                plan_cargado_disco = None

        estado_p: dict[str, Any] = {
            "plan_base": None,
            "cortes_checks": [],  # list[tuple[dict, ft.Checkbox]]
            "tab_activa": 0,      # 0=Cortes, 1=Miniatura, 2=Subir
            "segmentos_srt": list(segmentos_srt or []),
        }

        tiene_srt = bool(estado_p["segmentos_srt"])
        dd_preset = ft.Dropdown(
            label="Modo de recorte",
            value="gameplay_yt",
            options=[
                ft.DropdownOption(key="gameplay_yt", text="Gameplay YT (equilibrado)"),
                ft.DropdownOption(key="solo_muertes", text="Solo muertes (conservador)"),
                ft.DropdownOption(key="highlights", text="Highlights / Resumen"),
            ],
            filled=True,
            fill_color=SURFACE_ALT,
            border={
                ft.ControlState.DEFAULT: ft.OutlineInputBorder(border_radius=8, side=ft.BorderSide(1, BORDER)),
                ft.ControlState.FOCUSED: ft.OutlineInputBorder(border_radius=8, side=ft.BorderSide(1.5, GOLD)),
            },
            text_size=12.5,
            label_style=ft.TextStyle(size=11.5, color=MUTED),
            width=260,
            dense=True,
        )

        chk_cortar_muertes = ft.Checkbox(
            label=f"Cortar muertes sin voz ({len(muertes_partida)})",
            value=True,
            active_color=GOLD,
            check_color="#FFFFFF",
        )
        chk_cortar_silencios = ft.Checkbox(
            label=f"Cortar tiempos muertos (>{int(MIN_CORTE_DEFAULT_S)}s)" if tiene_srt else "Cortar tiempos muertos largos (>35s)",
            value=True,
            active_color=GOLD,
            check_color="#FFFFFF",
        )
        chk_ignorar_voz = ft.Checkbox(
            label="Ignorar voz (partida en call)",
            value=False,
            active_color=GOLD,
            check_color="#FFFFFF",
            visible=tiene_srt,
        )
        chk_muertes_completas = ft.Checkbox(
            label="Cortar pantalla gris completa",
            value=False,
            active_color=GOLD,
            check_color="#FFFFFF",
            visible=tiene_srt,
        )

        opciones_rival = [ft.DropdownOption(key="", text="Sin rival (solo campeón)")] + [
            ft.DropdownOption(key=r, text=f"vs. {r}") for r in rivales
        ]
        dd_rival = ft.Dropdown(
            label="Rival en título de archivo (opcional)",
            value=rival_inicial,
            options=opciones_rival,
            filled=True,
            fill_color=SURFACE_ALT,
            border={
                ft.ControlState.DEFAULT: ft.OutlineInputBorder(border_radius=8, side=ft.BorderSide(1, BORDER)),
                ft.ControlState.FOCUSED: ft.OutlineInputBorder(border_radius=8, side=ft.BorderSide(1.5, GOLD)),
            },
            text_size=12.5,
            label_style=ft.TextStyle(size=11.5, color=MUTED),
            width=250,
            dense=True,
        )

        lbl_archivo_destino = ft.Text("", size=11.5, color=MUTED, selectable=True)
        lbl_duraciones = ft.Text("", size=12, weight=ft.FontWeight.W_600, color=CYAN)
        lbl_subtitulo_tile = ft.Text("", size=11.5, color=MUTED)
        lista_cortes_col = ft.Column(spacing=4, scroll=ft.ScrollMode.AUTO)

        barra_progreso_p = ft.ProgressBar(visible=False, color=GOLD, bgcolor=SURFACE_ALT)
        ring_render_p = ft.ProgressRing(width=15, height=15, stroke_width=2, color=GOLD, visible=False)
        lbl_estado_render = ft.Text("", size=12, color=MUTED)

        def _obtener_cortes_activos() -> list[dict]:
            return [c for c, chk in estado_p["cortes_checks"] if bool(chk.value)]

        def _obtener_tramos_conservar_efectivos() -> list[dict]:
            return _complemento_cortes(ini_vod_s, fin_vod_s, _obtener_cortes_activos())

        def _actualizar_resumen_partida() -> None:
            rival_sel = str(dd_rival.value or "").strip()
            nom_mp4 = _nombre_mp4_partida(indice, campeon, rival_sel)
            lbl_archivo_destino.value = f"Salida: Videos_Largos/{nombre_vod_carpeta}/{nom_mp4}"

            tramos_ok = _obtener_tramos_conservar_efectivos()
            cortes_act = _obtener_cortes_activos()
            dur_orig = max(0.0, fin_vod_s - ini_vod_s)
            dur_est = sum(float(t["duracion_s"]) for t in tramos_ok)
            ahorro_pct = int(round((1.0 - (dur_est / dur_orig)) * 100)) if dur_orig > 0 else 0
            total_prop = len(estado_p["cortes_checks"])

            lbl_duraciones.value = (
                f"Original: {_fmt_mmss(dur_orig)} → Estimado: {_fmt_mmss(dur_est)} "
                f"(-{max(0, ahorro_pct)}% · {len(cortes_act)}/{total_prop} cortes activos)"
            )
            lbl_subtitulo_tile.value = (
                f"Tramo en VOD: {_fmt_mmss(ini_vod_s)} a {_fmt_mmss(fin_vod_s)}  ·  {lbl_duraciones.value}"
            )

        def _on_rival_select(e=None) -> None:
            _actualizar_resumen_partida()
            try:
                page.update()
            except Exception:
                pass

        dd_rival.on_select = _on_rival_select

        def _poblar_lista_cortes(plan_dict: dict) -> None:
            estado_p["plan_base"] = plan_dict
            estado_p["cortes_checks"] = []
            estado_p["cortes_gen"] = int(estado_p.get("cortes_gen", 0)) + 1
            gen_actual_cortes = estado_p["cortes_gen"]
            lista_cortes_col.controls.clear()

            cortes = list(plan_dict.get("tramos_cortar") or [])
            if not cortes:
                lista_cortes_col.controls.append(
                    ft.Container(
                        padding=12,
                        content=ft.Text(
                            "No hay cortes propuestos con los filtros actuales: se conservará la partida completa.",
                            size=12,
                            color=MUTED,
                            italic=True,
                        ),
                    )
                )
                _actualizar_resumen_partida()
                return

            for idx_c, corte in enumerate(cortes, start=1):
                c_ini = float(corte["inicio"])
                c_fin = float(corte["fin"])
                c_dur = float(corte.get("duracion_s", c_fin - c_ini))
                motivo = str(corte.get("motivo") or "inactividad")
                rel_ini = max(0.0, c_ini - ini_vod_s)
                rel_fin = max(0.0, c_fin - ini_vod_s)

                chk_c = ft.Checkbox(
                    label=(
                        f"#{idx_c:02d}  {_fmt_mmss(c_ini)} - {_fmt_mmss(c_fin)} "
                        f"(partida {_fmt_mmss(rel_ini)} - {_fmt_mmss(rel_fin)} · {c_dur:.1f}s)"
                    ),
                    value=bool(corte.get("activo", True)),
                    active_color=GOLD,
                    check_color="#FFFFFF",
                )

                def _on_toggle_corte(ev=None) -> None:
                    _actualizar_resumen_partida()
                    try:
                        page.update()
                    except Exception:
                        pass

                chk_c.on_change = _on_toggle_corte
                estado_p["cortes_checks"].append((corte, chk_c))

                color_m = _color_motivo_corte(motivo)
                es_largo = "inactividad" in motivo.lower() and c_dur > 60.0
                badges_fila: list[ft.Control] = [badge_estado(motivo, color_m)]
                if es_largo:
                    badges_fila.append(badge_estado(">60s", AMBER))
                badges_row = ft.Row(badges_fila, spacing=6, tight=True)

                btn_ia_tramo = ft.IconButton(
                    icon=ft.Icons.AUTO_AWESOME,
                    icon_size=16,
                    icon_color=GOLD,
                    tooltip="Consultar a Gemini sobre este corte (1 tira = 1 request)",
                    padding=0,
                    width=26,
                    height=26,
                )

                def _consultar_ia_tramo(
                    _e=None,
                    c_ref=corte,
                    br_ref=badges_row,
                    btn_ref=btn_ia_tramo,
                    idx_num=idx_c,
                    gen_req=gen_actual_cortes,
                ) -> None:
                    if getattr(btn_ref, "disabled", False):
                        return
                    btn_ref.disabled = True
                    lbl_estado_render.value = f"Consultando Gemini sobre corte #{idx_num:02d} (1 tira de 8 miniaturas)..."
                    lbl_estado_render.color = GOLD
                    ring_render_p.visible = True
                    try:
                        page.update()
                    except Exception:
                        pass

                    def _worker_ia() -> None:
                        res_ia = {"veredicto": "revisar", "razon": "Error desconocido"}
                        try:
                            ff_bin = ubicar_binario_fn("ffmpeg")
                            res_ia = evaluar_tramo_dudoso_ia(
                                vod_path,
                                float(c_ref["inicio"]),
                                float(c_ref["fin"]),
                                ffmpeg_bin=ff_bin,
                            )
                        except Exception as ex_ia:
                            res_ia = {"veredicto": "revisar", "razon": str(ex_ia)[:90]}

                        def _ui_ia() -> None:
                            ring_render_p.visible = False
                            try:
                                btn_ref.disabled = False
                            except Exception:
                                pass
                            if int(estado_p.get("cortes_gen", 0)) != gen_req:
                                try:
                                    page.update()
                                except Exception:
                                    pass
                                return
                            ver = res_ia.get("veredicto", "revisar")
                            raz = res_ia.get("razon", "")
                            br_ref.controls = [ctl for ctl in br_ref.controls if getattr(ctl, "data", None) != "ia_badge"]
                            col_ia = RED if ver == "cortar" else (GREEN if ver == "conservar" else AMBER)
                            etq_ia = f"IA: {ver}"
                            b_ia = badge_estado(etq_ia, col_ia)
                            b_ia.data = "ia_badge"
                            br_ref.controls.insert(0, b_ia)
                            lbl_estado_render.value = f"Corte #{idx_num:02d} → IA: {ver.upper()} — {raz}"
                            lbl_estado_render.color = GREEN if ver == "conservar" else (CYAN if ver == "cortar" else AMBER)
                            try:
                                page.update()
                            except Exception:
                                pass

                        dispatch_ui_fn(_ui_ia)

                    threading.Thread(target=_worker_ia, daemon=True).start()

                btn_ia_tramo.on_click = _consultar_ia_tramo
                badges_row.controls.append(btn_ia_tramo)
                fila_corte = ft.Container(
                    bgcolor=SURFACE,
                    border=ft.Border.all(1, AMBER if es_largo else BORDER),
                    border_radius=8,
                    padding=ft.Padding.symmetric(horizontal=10, vertical=3),
                    content=ft.Row(
                        [
                            ft.Container(content=chk_c, expand=True),
                            badges_row,
                        ],
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                )
                lista_cortes_col.controls.append(fila_corte)

            _actualizar_resumen_partida()

        def recalcular_cortes_partida(e=None, usar_disco: bool = False) -> None:
            if usar_disco and plan_cargado_disco is not None:
                _poblar_lista_cortes(plan_cargado_disco)
                lbl_estado_render.value = "Plan previo cargado desde disco."
                lbl_estado_render.color = GOLD
                return

            preset = str(dd_preset.value or "gameplay_yt")
            ignorar_voz = bool(chk_ignorar_voz.value)
            muertes_completas = bool(chk_muertes_completas.value)
            segs_act = [] if ignorar_voz else estado_p["segmentos_srt"]
            con_srt = bool(segs_act)
            cortar_sil = bool(chk_cortar_silencios.value)

            if preset == "solo_muertes":
                cfg_cortes: dict[str, Any] = {
                    "min_corte_s": 1e9,
                    "min_hueco_fusion_s": MIN_HUECO_FUSION_DEFAULT_S,
                    "early_game_protegido_s": 0.0,
                    "voz_sola_mantiene_tramo": False,
                    "ignorar_voz_en_muertes": muertes_completas,
                    "muertes_vod_s": muertes_partida if bool(chk_cortar_muertes.value) else [],
                }
            elif preset == "highlights":
                cfg_cortes = {
                    "pre_evento_s": 6.0,
                    "post_evento_s": 2.5,
                    "min_corte_s": 5.0 if cortar_sil else 1e9,
                    "min_hueco_fusion_s": 2.0,
                    "early_game_protegido_s": 90.0,
                    "voz_sola_mantiene_tramo": False,
                    "ignorar_voz_en_muertes": muertes_completas,
                    "muertes_vod_s": muertes_partida if bool(chk_cortar_muertes.value) else [],
                }
            else:
                # gameplay_yt (default): mas aire sin SRT para no recortar fase de linea
                cfg_cortes = {
                    "pre_evento_s": PRE_EVENTO_DEFAULT_S if con_srt else 14.0,
                    "post_evento_s": POST_EVENTO_DEFAULT_S if con_srt else 6.0,
                    "min_corte_s": (MIN_CORTE_DEFAULT_S if con_srt else 35.0) if cortar_sil else 1e9,
                    "min_hueco_fusion_s": MIN_HUECO_FUSION_DEFAULT_S if con_srt else 4.0,
                    "early_game_protegido_s": EARLY_GAME_PROTEGIDO_DEFAULT_S if con_srt else 180.0,
                    "voz_sola_mantiene_tramo": False,
                    "ignorar_voz_en_muertes": muertes_completas,
                    "muertes_vod_s": muertes_partida if bool(chk_cortar_muertes.value) else [],
                }

            nuevo_plan = generar_plan_cortes(
                inicio_vod_s=ini_vod_s,
                fin_vod_s=fin_vod_s,
                eventos_vod_s=eventos_partida,
                segmentos_srt=segs_act,
                config=cfg_cortes,
            )
            _poblar_lista_cortes(nuevo_plan)
            if e is not None:
                lbl_estado_render.value = f"Cortes recalculados ({preset})."
                lbl_estado_render.color = CYAN
                try:
                    page.update()
                except Exception:
                    pass

        dd_preset.on_select = lambda _e: recalcular_cortes_partida(_e)

        def _marcar_todos_cortes(valor: bool) -> None:
            for _, chk in estado_p["cortes_checks"]:
                chk.value = valor
            _actualizar_resumen_partida()
            try:
                page.update()
            except Exception:
                pass

        btn_recalcular = boton(
            "Recalcular cortes",
            icono=ft.Icons.AUTO_FIX_HIGH,
            on_click=recalcular_cortes_partida,
        )
        estado_act: dict[str, Any] = {"corriendo": False}

        def _analizar_accion_cortes(_e=None) -> None:
            if estado_act["corriendo"]:
                return
            cortes_actuales = [c for c, _chk in estado_p["cortes_checks"]]
            if not cortes_actuales:
                mostrar_toast("No hay cortes propuestos para analizar.", tipo="error", page=page)
                return
            estado_act["corriendo"] = True
            btn_accion_freeze.disabled = True
            btn_accion_freeze.content = "Analizando..."
            ring_render_p.visible = True
            lbl_estado_render.value = "Midiendo movimiento visual en cortes (0 tokens IA)..."
            lbl_estado_render.color = GOLD
            try:
                page.update()
            except Exception:
                pass

            def _worker_act() -> None:
                res_act: dict[int, dict[str, Any]] = {}
                err_a = ""
                try:
                    ffmpeg_bin = ubicar_binario_fn("ffmpeg")
                    res_act = analizar_actividad_tramos(vod_path, cortes_actuales, ffmpeg_bin=ffmpeg_bin)
                except Exception as ex:
                    err_a = str(ex)

                def _ui_act() -> None:
                    estado_act["corriendo"] = False
                    btn_accion_freeze.disabled = False
                    btn_accion_freeze.content = "Detectar acción / freeze"
                    ring_render_p.visible = False
                    if err_a or not res_act:
                        lbl_estado_render.value = f"Sin datos de actividad: {err_a or 'ningún tramo medible'}"
                        lbl_estado_render.color = AMBER
                    else:
                        n_alta = sum(1 for v in res_act.values() if v["nivel"] == "alta")
                        n_baja = sum(1 for v in res_act.values() if v["nivel"] == "baja")
                        for i_c, fila_c in enumerate(lista_cortes_col.controls):
                            info_a = res_act.get(i_c)
                            if not info_a or not isinstance(fila_c, ft.Container):
                                continue
                            row_inner = fila_c.content
                            if not isinstance(row_inner, ft.Row) or len(row_inner.controls) < 2:
                                continue
                            badges_row = row_inner.controls[1]
                            if not isinstance(badges_row, ft.Row):
                                continue
                            # Quitar badge previo de actividad si ya existia
                            badges_row.controls = [
                                ctl for ctl in badges_row.controls
                                if getattr(ctl, "data", None) != "act_badge"
                            ]
                            niv = info_a["nivel"]
                            if niv == "baja":
                                b_act = badge_estado("freeze/baja", CYAN)
                            elif niv == "alta":
                                b_act = badge_estado("acción?", AMBER)
                                fila_c.border = ft.Border.all(1, AMBER)
                            else:
                                b_act = badge_estado("normal", MUTED)
                            b_act.data = "act_badge"
                            badges_row.controls.insert(0, b_act)
                        lbl_estado_render.value = f"Actividad medida: {n_baja} freeze/baja · {n_alta} acción? (revisá los ámbar)"
                        lbl_estado_render.color = GREEN
                    try:
                        page.update()
                    except Exception:
                        pass

                dispatch_ui_fn(_ui_act)

            threading.Thread(target=_worker_act, daemon=True).start()

        btn_accion_freeze = boton(
            "Detectar acción / freeze",
            icono=ft.Icons.SPEED,
            on_click=_analizar_accion_cortes,
        )
        btn_abrir_carpeta_partida = boton(
            "Abrir carpeta de salida",
            icono=ft.Icons.FOLDER_OPEN,
            on_click=lambda e: abrir_en_explorador(
                carpeta_salida_vod if carpeta_salida_vod.is_dir() else _videos_largos_dir()
            ),
        )
        btn_renderizar = boton(
            "Renderizar partida",
            icono=ft.Icons.MOVIE_CREATION,
            primario=True,
        )

        def _lanzar_render_partida(e=None) -> None:
            if estado_vl.get("renderizando"):
                mostrar_toast("Ya hay un render de video largo en curso.", tipo="error", page=page)
                return

            tramos_conservar_eff = _obtener_tramos_conservar_efectivos()
            if not tramos_conservar_eff:
                mostrar_toast("No quedó ningún tramo activo para conservar. Destildá al menos un corte.", tipo="error", page=page)
                return

            cortes_activos_eff = _obtener_cortes_activos()
            rival_sel = str(dd_rival.value or "").strip()
            nom_mp4 = _nombre_mp4_partida(indice, campeon, rival_sel)
            salida_mp4 = carpeta_salida_vod / nom_mp4
            ruta_plan_general = carpeta_salida_vod / "plan_cortes.json"

            dur_orig = round(max(0.0, fin_vod_s - ini_vod_s), 3)
            dur_est = round(sum(float(t["duracion_s"]) for t in tramos_conservar_eff), 3)
            cortes_serializados = [
                {
                    **c,
                    "activo": bool(chk.value),
                }
                for c, chk in estado_p["cortes_checks"]
            ]
            caps_yt_eff, _desc_yt_eff = generar_capitulos_youtube(
                tramos_conservar_eff,
                eventos_partida,
                campeon=campeon,
                rival=rival_sel,
                kda_str=f"{k_val}/{d_val}/{a_val}",
            )
            plan_efectivo = {
                "duracion_original_s": dur_orig,
                "duracion_estimada_s": dur_est,
                "tramos_conservar": tramos_conservar_eff,
                "tramos_cortar": cortes_serializados,
                "capitulos_youtube": caps_yt_eff,
                "cortes_aplicados_count": len(cortes_activos_eff),
            }
            partida_meta = {
                **partida,
                "rival_seleccionado": rival_sel,
                "vod_origen": str(vod_path),
                "salida_mp4": str(salida_mp4),
            }

            # Liberar el preview MP4 si estuviera abierto en la pestaña '3. Subir' para evitar archivo bloqueado en Windows
            lib_fn = estado_p.get("liberar_preview_fn")
            if callable(lib_fn):
                try:
                    lib_fn("Renderizando nueva versión del video...")
                except Exception:
                    pass

            estado_vl["renderizando"] = True
            btn_renderizar.disabled = True
            btn_renderizar.content = "Renderizando..."
            barra_progreso_p.visible = True
            ring_render_p.visible = True
            lbl_estado_render.value = f"Guardando plan_cortes.json y renderizando {nom_mp4} con FFmpeg..."
            lbl_estado_render.color = GOLD
            try:
                page.update()
            except Exception:
                pass

            def _worker_render() -> None:
                ffmpeg_bin = ubicar_binario_fn("ffmpeg")
                err_msg = ""
                try:
                    time.sleep(0.25)
                    gc.collect()
                    guardar_plan_cortes(str(ruta_plan_general), partida_meta, plan_efectivo)
                    guardar_plan_cortes(str(ruta_plan_especifico), partida_meta, plan_efectivo)
                    log_fn(
                        f"[VIDEOS LARGOS] Renderizando Partida {indice} ({campeon}) -> {salida_mp4} "
                        f"({len(tramos_conservar_eff)} tramos, {_fmt_mmss(dur_est)})"
                    )
                    renderizar_partida_larga(
                        vod_path=str(vod_path),
                        tramos_conservar=tramos_conservar_eff,
                        salida_mp4=str(salida_mp4),
                        ffmpeg_bin=ffmpeg_bin,
                    )
                except Exception as ex:
                    err_msg = str(ex)

                def _fin_ui() -> None:
                    estado_vl["renderizando"] = False
                    btn_renderizar.disabled = False
                    btn_renderizar.content = "Renderizar partida"
                    barra_progreso_p.visible = False
                    ring_render_p.visible = False
                    if err_msg:
                        lbl_estado_render.value = f"Error al renderizar: {err_msg}"
                        lbl_estado_render.color = RED
                        log_fn(f"[ERROR] Videos Largos falló en Partida {indice}: {err_msg}")
                        mostrar_toast(f"Error renderizando partida: {err_msg[:90]}", tipo="error", page=page)
                    else:
                        lbl_estado_render.value = f"✅ Video listo: {salida_mp4.name} ({_fmt_mmss(dur_est)})"
                        lbl_estado_render.color = GREEN
                        log_fn(f"[OK] Video largo generado: {salida_mp4}")
                        mostrar_toast(f"Partida renderizada: {salida_mp4.name}", page=page)
                    try:
                        page.update()
                    except Exception:
                        pass

                dispatch_ui_fn(_fin_ui)

            threading.Thread(target=_worker_render, daemon=True).start()

        btn_renderizar.on_click = _lanzar_render_partida

        # Inicializar plan de cortes de la tarjeta
        recalcular_cortes_partida(usar_disco=plan_cargado_disco is not None)

        color_res = GREEN if resultado == "Win" else (RED if resultado == "Lose" else MUTED)
        titulo_header = f"Partida {indice} — {campeon} ({resultado} · {k_val}/{d_val}/{a_val})"
        ultima_subida_init = obtener_ultima_subida(ruta_plan_especifico)
        badge_subido_yt = badge_estado("Subido ✓", GREEN)
        badge_subido_yt.visible = ultima_subida_init is not None

        def _marcar_subido_header(_url: str) -> None:
            badge_subido_yt.visible = True

        lbl_info_srt = ft.Text(
            f"SRT activo ({len(estado_p['segmentos_srt'])} frases)" if tiene_srt else "Sin SRT (solo eventos · se recomienda Generar SRT arriba)",
            size=11.5,
            color=GREEN if tiene_srt else AMBER,
        )

        vista_tab_cortes = ft.Row(
            [
                ft.Container(
                    width=330,
                    bgcolor=SURFACE_ALT,
                    border=ft.Border.all(1, BORDER),
                    border_radius=10,
                    padding=14,
                    content=ft.Column(
                        [
                            dd_rival,
                            dd_preset,
                            lbl_info_srt,
                            ft.Divider(height=1, color=BORDER),
                            chk_cortar_muertes,
                            chk_cortar_silencios,
                            chk_ignorar_voz,
                            chk_muertes_completas,
                            btn_recalcular,
                            btn_accion_freeze,
                            ft.Divider(height=1, color=BORDER),
                            lbl_duraciones,
                            lbl_archivo_destino,
                            barra_progreso_p,
                            ft.Row(
                                [btn_renderizar, btn_abrir_carpeta_partida],
                                spacing=8,
                                wrap=True,
                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            ),
                            ft.Row(
                                [ring_render_p, ft.Container(content=lbl_estado_render, expand=True)],
                                spacing=6,
                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            ),
                        ],
                        spacing=8,
                        tight=True,
                    ),
                ),
                ft.Container(
                    expand=True,
                    bgcolor=CONSOLA_BG,
                    border=ft.Border.all(1, BORDER),
                    border_radius=10,
                    padding=10,
                    content=ft.Column(
                        [
                            ft.Row(
                                [
                                    ft.Text(
                                        "Cortes propuestos (destildá los que quieras conservar):",
                                        size=12,
                                        weight=ft.FontWeight.W_600,
                                        color=TEXT,
                                        expand=True,
                                    ),
                                    ft.TextButton(content="Marcar todos", style=ft.ButtonStyle(color=MUTED), on_click=lambda e: _marcar_todos_cortes(True)),
                                    ft.TextButton(content="Destildar todos", style=ft.ButtonStyle(color=MUTED), on_click=lambda e: _marcar_todos_cortes(False)),
                                ],
                                spacing=4,
                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            ),
                            ft.Container(content=lista_cortes_col, height=480),
                        ],
                        spacing=6,
                        tight=True,
                    ),
                ),
            ],
            spacing=12,
            vertical_alignment=ft.CrossAxisAlignment.START,
        )

        def _url_studio_partida() -> str:
            ult = obtener_ultima_subida(ruta_plan_especifico)
            vid = str((ult or {}).get("video_id") or "").strip()
            return f"https://studio.youtube.com/video/{vid}/edit" if vid else "https://studio.youtube.com"

        def _contexto_partida_ia() -> str:
            partes: list[str] = []
            res_es = "Victoria" if resultado == "Win" else ("Derrota" if resultado == "Lose" else str(resultado or "").strip())
            dur_min = max(1, int(round(max(0.0, fin_vod_s - ini_vod_s) / 60.0)))
            if res_es:
                partes.append(f"{res_es} ({dur_min} min)")
            else:
                partes.append(f"Duración {dur_min} min")

            conteo_ev: dict[str, int] = {}
            for ev_it in eventos_partida:
                nom_ev = str(ev_it.get("EventName") or "").strip()
                if nom_ev:
                    conteo_ev[nom_ev] = conteo_ev.get(nom_ev, 0) + 1
            etiquetas_ev = (
                ("ChampionKill", "kills/participaciones"),
                ("Multikill", "multikills"),
                ("Ace", "aces"),
                ("FirstBlood", "first blood"),
                ("BaronKill", "barones"),
                ("DragonKill", "dragones"),
            )
            det_ev = [f"{conteo_ev[clave]} {etiq}" for clave, etiq in etiquetas_ev if conteo_ev.get(clave, 0) > 0]
            if det_ev:
                partes.append("Eventos: " + ", ".join(det_ev))

            frases_srt: list[str] = []
            for seg in estado_p.get("segmentos_srt") or []:
                try:
                    t_ini_s = float(seg.get("inicio", -1.0))
                except (TypeError, ValueError):
                    continue
                if ini_vod_s <= t_ini_s <= fin_vod_s:
                    txt_s = re.sub(r"\s+", " ", str(seg.get("texto") or "")).strip()
                    if len(txt_s) >= 12:
                        frases_srt.append(txt_s)
            if frases_srt:
                # Priorizar frases con énfasis (!/?) o más informativas
                frases_ord = sorted(
                    frases_srt,
                    key=lambda s: (("!" in s or "?" in s), min(len(s), 90)),
                    reverse=True,
                )
                elegidas = [s[:90] for s in frases_ord[:3]]
                bloque_srt = " / ".join(elegidas)[:220]
                partes.append(f"Frases en partida: {bloque_srt}")

            return " | ".join(partes)[:440]

        vista_tab_miniatura = _construir_panel_miniatura_partida(
            page=page,
            dispatch_ui_fn=dispatch_ui_fn,
            log_fn=log_fn,
            cache_dir=Path(base_dir_fn()) / "cache_riot",
            carpeta_salida_vod=carpeta_salida_vod,
            indice=indice,
            campeon=campeon,
            camp_slug=camp_slug,
            kda_str=f"{k_val}/{d_val}/{a_val}",
            embebido=True,
            cargar_al_iniciar=False,
            rival_fn=lambda: dd_rival.value,
            abrir_en_explorador=abrir_en_explorador,
            seleccionar_imagen_fn=seleccionar_imagen_fn,
            config=config,
            vod_path=vod_path,
            vod_segundo=ini_vod_s + min(180.0, max(30.0, (fin_vod_s - ini_vod_s) * 0.35)),
            url_studio_fn=_url_studio_partida,
            contexto_fn=_contexto_partida_ia,
        )

        def _generar_desc_yt_partida() -> str:
            tramos_act = _obtener_tramos_conservar_efectivos()
            riv_act = str(dd_rival.value or "").strip()
            _caps, desc_txt = generar_capitulos_youtube(
                tramos_act,
                eventos_partida,
                campeon=campeon,
                rival=riv_act,
                kda_str=f"{k_val}/{d_val}/{a_val}",
            )
            return desc_txt

        vista_tab_subida = _construir_panel_subida_yt(
            page=page,
            dispatch_ui_fn=dispatch_ui_fn,
            log_fn=log_fn,
            base_dir=Path(base_dir_fn()),
            carpeta_salida_vod=carpeta_salida_vod,
            ruta_plan_especifico=ruta_plan_especifico,
            indice=indice,
            campeon=campeon,
            camp_slug=camp_slug,
            rival_fn=lambda: dd_rival.value,
            kda_str=f"{k_val}/{d_val}/{a_val}",
            on_subido_ok=_marcar_subido_header,
            descripcion_fn=_generar_desc_yt_partida,
            abrir_en_explorador=abrir_en_explorador,
            embebido=True,
        )
        estado_p["liberar_preview_fn"] = (getattr(vista_tab_subida, "data", None) or {}).get("liberar_preview")
        estado_p["refrescar_caps_fn"] = (getattr(vista_tab_subida, "data", None) or {}).get("refrescar_capitulos")

        panel_tab_activo = ft.Container(content=vista_tab_cortes)
        vistas_tabs = [vista_tab_cortes, vista_tab_miniatura, vista_tab_subida]
        botones_subtab: list[ft.Button] = []

        def _seleccionar_subtab(idx_t: int) -> None:
            estado_p["tab_activa"] = idx_t
            panel_tab_activo.content = vistas_tabs[idx_t]
            if idx_t == 1:
                cargar_mini_fn = (getattr(vista_tab_miniatura, "data", None) or {}).get("cargar_assets")
                if callable(cargar_mini_fn):
                    try:
                        cargar_mini_fn()
                    except Exception:
                        pass
            elif idx_t == 2:
                ref_caps_fn = estado_p.get("refrescar_caps_fn")
                if callable(ref_caps_fn):
                    try:
                        ref_caps_fn(False)
                    except Exception:
                        pass
            for j, bt in enumerate(botones_subtab):
                act = j == idx_t
                bt.bgcolor = GOLD if act else SURFACE_ALT
                bt.color = "#FFFFFF" if act else MUTED
            try:
                page.update()
            except Exception:
                pass

        for idx_t, (etq_t, ico_t) in enumerate(
            (
                ("1. Cortes", ft.Icons.CONTENT_CUT),
                ("2. Miniatura", ft.Icons.AUTO_AWESOME),
                ("3. Subir a YouTube", ft.Icons.CLOUD_UPLOAD),
            )
        ):
            act_ini = idx_t == 0
            botones_subtab.append(
                ft.Button(
                    content=etq_t,
                    icon=ico_t,
                    height=34,
                    bgcolor=GOLD if act_ini else SURFACE_ALT,
                    color="#FFFFFF" if act_ini else MUTED,
                    on_click=lambda _e, j=idx_t: _seleccionar_subtab(j),
                    style=ft.ButtonStyle(
                        shape=ft.RoundedRectangleBorder(radius=9),
                        elevation=0,
                        padding=ft.Padding.symmetric(horizontal=14, vertical=6),
                    ),
                )
            )

        return ft.Container(
            bgcolor=SURFACE,
            border=ft.Border.all(1, BORDER),
            border_radius=12,
            padding=14,
            content=ft.Column(
                [
                    ft.Row(
                        [
                            ft.Row(
                                [
                                    ft.Icon(ft.Icons.SPORTS_ESPORTS, size=18, color=GOLD),
                                    ft.Text(titulo_header, size=14, weight=ft.FontWeight.BOLD, color=TEXT),
                                    badge_estado(resultado, color_res),
                                    badge_estado(f"KDA {k_val}/{d_val}/{a_val}", GOLD),
                                    badge_subido_yt,
                                ],
                                spacing=8,
                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            ),
                            ft.Row(botones_subtab, spacing=6, tight=True),
                        ],
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        wrap=True,
                    ),
                    ft.Divider(height=1, color=BORDER),
                    panel_tab_activo,
                ],
                spacing=10,
                tight=True,
            ),
        )

    def detectar_partidas_click() -> None:
        if estado_vl.get("detectando"):
            return
        sel = str(vod_dropdown.value or "").strip()
        if not sel:
            mostrar_toast("Seleccioná primero un VOD de App/VODs.", tipo="error", page=page)
            return
        vod_path = Path(sel)
        if not vod_path.is_file():
            mostrar_toast(f"No se encontró el archivo VOD: {vod_path.name}", tipo="error", page=page)
            return

        estado_vl["detectando"] = True
        btn_detectar.disabled = True
        btn_detectar.content = "Detectando..."
        ring_detectar.visible = True
        lbl_resumen_vod.value = f"Analizando duración y cruzando {vod_path.name} con Eventos_LoL..."
        lbl_resumen_vod.color = GOLD
        try:
            page.update()
        except Exception:
            pass

        def _worker_detectar() -> None:
            ffprobe_bin = ubicar_binario_fn("ffprobe")
            base_dir = Path(base_dir_fn())
            eventos_dir = Path(eventos_dir_fn())
            err_det = ""
            partidas_det: list[dict] = []
            vod_ini_ep = 0.0
            vod_dur_s = 0.0
            segs_srt: list[dict] = []

            try:
                vod_ini_ep, vod_dur_s = _inferir_inicio_y_duracion_vod(
                    vod_path,
                    obtener_duracion_fn=obtener_duracion_fn,
                    ffprobe_bin=ffprobe_bin,
                    sin_ventana=SIN_VENTANA,
                )
                archivos_jsonl = (
                    [str(p) for p in sorted(eventos_dir.glob("partida_*.jsonl"))]
                    if eventos_dir.is_dir()
                    else []
                )
                partidas_det = detectar_partidas_vod(
                    vod_inicio_epoch=vod_ini_ep,
                    vod_duracion_s=vod_dur_s,
                    archivos_jsonl=archivos_jsonl,
                )
                segs_srt = _cargar_segmentos_srt_vod(vod_path, base_dir)
            except Exception as ex:
                err_det = str(ex)

            def _aplicar_ui() -> None:
                estado_vl["detectando"] = False
                btn_detectar.disabled = False
                btn_detectar.content = "Detectar partidas"
                ring_detectar.visible = False
                contenedor_partidas.controls.clear()

                if err_det:
                    lbl_resumen_vod.value = f"Error analizando VOD: {err_det}"
                    lbl_resumen_vod.color = RED
                    contenedor_partidas.controls.append(
                        _placeholder_partidas("No se pudo analizar el VOD", err_det, icono=ft.Icons.ERROR_OUTLINE)
                    )
                    mostrar_toast(err_det, tipo="error", page=page)
                elif not partidas_det:
                    ini_str = datetime.fromtimestamp(vod_ini_ep).strftime("%d/%m/%Y %H:%M:%S")
                    lbl_resumen_vod.value = (
                        f"No se hallaron partidas en Eventos_LoL dentro de la ventana del VOD "
                        f"({ini_str} · {_fmt_mmss(vod_dur_s)})."
                    )
                    lbl_resumen_vod.color = AMBER
                    contenedor_partidas.controls.append(
                        _placeholder_partidas(
                            "0 partidas detectadas en este VOD",
                            "Verificá que el Logger de LoL haya estado activo durante la grabación en App/Eventos_LoL.",
                            icono=ft.Icons.SEARCH_OFF,
                        )
                    )
                else:
                    estado_vl["vod_path"] = vod_path
                    estado_vl["vod_inicio_epoch"] = vod_ini_ep
                    estado_vl["vod_duracion_s"] = vod_dur_s
                    estado_vl["segmentos_srt"] = segs_srt
                    estado_vl["ventanas_partidas"] = [
                        (float(p["inicio_vod_s"]), float(p["fin_vod_s"]))
                        for p in partidas_det
                        if float(p.get("fin_vod_s", 0.0)) > float(p.get("inicio_vod_s", 0.0))
                    ]
                    champs_det: list[str] = []
                    for p in partidas_det:
                        c_p = str(p.get("campeon") or "").strip()
                        if c_p:
                            champs_det.append(c_p)
                        for r_p in (p.get("rivales") or []):
                            if str(r_p or "").strip():
                                champs_det.append(str(r_p).strip())
                    estado_vl["campeones_partidas"] = champs_det
                    srt_txt = f" · SRT activo ({len(segs_srt)} frases)" if segs_srt else " · Sin SRT previo (solo eventos)"
                    lbl_resumen_vod.value = (
                        f"✅ {len(partidas_det)} partida(s) en {vod_path.name} "
                        f"({_fmt_mmss(vod_dur_s)}{srt_txt})."
                    )
                    lbl_resumen_vod.color = GREEN
                    panel_miniatura_rapida.visible = False
                    btn_generar_srt.visible = not bool(segs_srt)
                    tarjetas_det = [
                        _construir_tarjeta_partida(
                            partida=p_dict,
                            vod_path=vod_path,
                            vod_inicio_epoch=vod_ini_ep,
                            segmentos_srt=segs_srt,
                        )
                        for p_dict in partidas_det
                    ]
                    pills_row = ft.Row(spacing=6, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER)
                    host_partida_activa = ft.Container(content=tarjetas_det[0])
                    botones_partidas: list[ft.Button] = []

                    def _activar_partida(idx_p: int) -> None:
                        host_partida_activa.content = tarjetas_det[idx_p]
                        for k, bp in enumerate(botones_partidas):
                            act = k == idx_p
                            bp.bgcolor = GOLD if act else SURFACE_ALT
                            bp.color = "#FFFFFF" if act else TEXT
                        try:
                            page.update()
                        except Exception:
                            pass

                    for idx_p, p_dict in enumerate(partidas_det):
                        camp_p = str(p_dict.get("campeon") or "Campeon")
                        res_p = str(p_dict.get("resultado") or "")
                        etq_p = f"Partida {p_dict['indice']} · {camp_p}" + (f" ({res_p})" if res_p else "")
                        act_p = idx_p == 0
                        bp = ft.Button(
                            content=etq_p,
                            height=32,
                            bgcolor=GOLD if act_p else SURFACE_ALT,
                            color="#FFFFFF" if act_p else TEXT,
                            on_click=lambda _e, j=idx_p: _activar_partida(j),
                            style=ft.ButtonStyle(
                                shape=ft.RoundedRectangleBorder(radius=9),
                                elevation=0,
                                padding=ft.Padding.symmetric(horizontal=12, vertical=4),
                            ),
                        )
                        botones_partidas.append(bp)
                        pills_row.controls.append(bp)

                    contenedor_partidas.controls.append(pills_row)
                    contenedor_partidas.controls.append(host_partida_activa)
                    log_fn(f"[VIDEOS LARGOS] {len(partidas_det)} partida(s) detectada(s) en {vod_path.name}.")

                try:
                    page.update()
                except Exception:
                    pass

            dispatch_ui_fn(_aplicar_ui)

        threading.Thread(target=_worker_detectar, daemon=True).start()

    def _generar_srt_vod_click(_e=None) -> None:
        if estado_vl.get("detectando") or estado_vl.get("generando_srt"):
            return
        sel = str(vod_dropdown.value or "").strip()
        if not sel or not Path(sel).is_file():
            mostrar_toast("Seleccioná primero un VOD válido.", tipo="error", page=page)
            return
        vod_path = Path(sel)
        ventanas = list(estado_vl.get("ventanas_partidas") or [])
        estado_vl["generando_srt"] = True
        btn_generar_srt.disabled = True
        btn_generar_srt.content = "Transcribiendo..."
        ring_detectar.visible = True
        barra_srt.visible = True
        barra_srt.value = 0.0
        if ventanas:
            lbl_resumen_vod.value = f"Transcribiendo {len(ventanas)} partida(s) (salteando lobby/entrepartidas)..."
        else:
            lbl_resumen_vod.value = f"Generando SRT con Whisper para {vod_path.name}..."
        lbl_resumen_vod.color = GOLD
        try:
            page.update()
        except Exception:
            pass

        def _worker_srt() -> None:
            def _on_progreso_whisper(vi: int, vt: int, pct: int) -> None:
                vt_safe = max(1, int(vt))
                prog_total = min(1.0, max(0.0, ((int(vi) - 1) + int(pct) / 100.0) / vt_safe))

                def _ui_prog(v_i: int = int(vi), v_t: int = vt_safe, p_c: int = int(pct), pt: float = prog_total) -> None:
                    barra_srt.value = pt
                    lbl_resumen_vod.value = f"Transcribiendo Whisper — Parte {v_i}/{v_t} · {p_c}%"
                    lbl_resumen_vod.color = GOLD
                    try:
                        page.update()
                    except Exception:
                        pass

                dispatch_ui_fn(_ui_prog)

            srt_res: Path | None = None
            err_s = ""
            try:
                from transcripcion import generar_srt_nativo, transcribir_ventanas

                champs_p = list(estado_vl.get("campeones_partidas") or [])
                if ventanas:
                    srt_res = transcribir_ventanas(
                        vod_path,
                        ventanas,
                        campeones_prompt=champs_p,
                        progress_callback=_on_progreso_whisper,
                    )
                if srt_res is None:
                    srt_res = generar_srt_nativo(
                        vod_path,
                        campeones_prompt=champs_p,
                        progress_callback=_on_progreso_whisper,
                    )
            except Exception as ex:
                err_s = str(ex)

            def _fin_srt() -> None:
                estado_vl["generando_srt"] = False
                btn_generar_srt.disabled = False
                btn_generar_srt.content = "Generar SRT (Whisper)"
                ring_detectar.visible = False
                barra_srt.visible = False
                if err_s or srt_res is None:
                    msg = err_s or "Whisper no pudo generar el SRT."
                    lbl_resumen_vod.value = f"Error SRT: {msg}"
                    lbl_resumen_vod.color = RED
                    mostrar_toast(msg[:90], tipo="error", page=page)
                else:
                    btn_generar_srt.visible = False
                    lbl_resumen_vod.value = f"✅ SRT generado: {srt_res.name}. Redetectando partidas con voz..."
                    lbl_resumen_vod.color = GREEN
                    log_fn(f"[VIDEOS LARGOS] SRT generado: {srt_res}")
                    mostrar_toast(f"SRT listo: {srt_res.name}", page=page)
                    detectar_partidas_click()
                try:
                    page.update()
                except Exception:
                    pass

            dispatch_ui_fn(_fin_srt)

        threading.Thread(target=_worker_srt, daemon=True).start()

    barra_srt = ft.ProgressBar(value=0.0, visible=False, color=GOLD, bgcolor=SURFACE_ALT)
    btn_generar_srt = boton(
        "Generar SRT (Whisper)",
        icono=ft.Icons.SUBTITLES,
        on_click=_generar_srt_vod_click,
    )
    btn_generar_srt.visible = False

    # Poblar dropdown inicial sin lanzar toast
    refrescar_vods_largos(notificar=False)

    panel_selector_vod = tarjeta(
        ft.Row(
            [
                titulo_seccion("Videos Largos — Gameplay editado por partida", ft.Icons.MOVIE_FILTER),
                ft.Row([btn_generar_srt, btn_abrir_salida_raiz], spacing=8, tight=True),
            ],
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        ft.Row(
            [
                vod_dropdown,
                btn_refrescar_vods,
                btn_detectar,
            ],
            spacing=8,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        ft.Row(
            [
                ring_detectar,
                ft.Container(content=lbl_resumen_vod, expand=True),
            ],
            spacing=8,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        barra_srt,
    )

    panel_miniatura_rapida = _construir_panel_miniatura_partida(
        page=page,
        dispatch_ui_fn=dispatch_ui_fn,
        log_fn=log_fn,
        cache_dir=Path(base_dir_fn()) / "cache_riot",
        carpeta_salida_vod=_videos_largos_dir() / "Miniaturas_Libres",
        indice=0,
        campeon="KSante",
        camp_slug="Libre",
        kda_str="14/2/8",
        permitir_elegir_campeon=True,
        titulo_panel="Creador rápido de miniaturas (sin VOD)",
        subtitulo_panel="Probá y exportá miniaturas 1280×720 de cualquier campeón, skin, ítems o texto sin detectar una partida.",
        expandido_inicial=False,
        abrir_en_explorador=abrir_en_explorador,
        seleccionar_imagen_fn=seleccionar_imagen_fn,
        config=config,
    )

    vista = ft.Column(
        [
            ft.Container(
                padding=ft.Padding.only(right=12, bottom=16),
                content=ft.Column(
                    [
                        panel_selector_vod,
                        panel_miniatura_rapida,
                        contenedor_partidas,
                    ],
                    spacing=12,
                    tight=True,
                ),
            ),
        ],
        scroll=ft.ScrollMode.ALWAYS,
        expand=True,
    )

    return {
        "vista": vista,
        "refrescar_vods": refrescar_vods_largos,
    }


__all__ = ["construir_vista_videos_largos"]
