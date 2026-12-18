"""ui/videos_largos.py — Pestaña 'Videos Largos' (detección de partidas por VOD, edición de cortes y render MP4)."""

from __future__ import annotations

import json
import os
import re
import subprocess
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import flet as ft

from gameplay_largo import (
    cargar_plan_cortes,
    detectar_partidas_vod,
    generar_plan_cortes,
    guardar_plan_cortes,
    renderizar_partida_larga,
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
    badge_estado,
    boton,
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
        if texto and fin > ini:
            segmentos.append({"inicio": round(ini, 3), "fin": round(fin, 3), "texto": texto})
    return segmentos


def _cargar_segmentos_srt_vod(vod_path: Path, base_dir: Path) -> list[dict]:
    candidatos = [
        vod_path.with_suffix(".srt"),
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


def _color_motivo_corte(motivo: str) -> str:
    low = str(motivo or "").lower()
    if "muerte" in low and "inactividad" in low:
        return AMBER
    if "muerte" in low:
        return RED
    return CYAN


def construir_vista_videos_largos(ctx: dict) -> dict:
    """Construye la pestaña 'Videos Largos' y devuelve su vista y función de refresco."""
    page = ctx["page"]
    log_fn = ctx["log_fn"]
    dispatch_ui_fn = ctx["dispatch_ui_fn"]
    base_dir_fn = ctx["base_dir_fn"]
    eventos_dir_fn = ctx["eventos_dir_fn"]
    escanear_vods_fn = ctx.get("escanear_vods")
    abrir_en_explorador = ctx["abrir_en_explorador"]
    ubicar_binario_fn = ctx["ubicar_binario_edicion"]
    obtener_duracion_fn = ctx["obtener_duracion_video_edicion"]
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

    contenedor_partidas = ft.Column(spacing=12, scroll=ft.ScrollMode.AUTO, expand=True)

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
        }

        chk_cortar_muertes = ft.Checkbox(
            label=f"Cortar muertes sin voz ({len(muertes_partida)})",
            value=True,
            active_color=GOLD,
            check_color="#0A1018",
        )
        chk_cortar_silencios = ft.Checkbox(
            label="Cortar silencios largos (>10s)",
            value=True,
            active_color=GOLD,
            check_color="#0A1018",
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
                    check_color="#0A1018",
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
                fila_corte = ft.Container(
                    bgcolor=SURFACE,
                    border=ft.Border.all(1, BORDER),
                    border_radius=8,
                    padding=ft.Padding.symmetric(horizontal=10, vertical=4),
                    content=ft.Row(
                        [
                            ft.Container(content=chk_c, expand=True),
                            badge_estado(motivo, color_m),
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

            cfg_cortes: dict[str, Any] = {
                "min_corte_s": 10.0 if bool(chk_cortar_silencios.value) else 1e9,
                "min_hueco_fusion_s": 4.0,
                "muertes_vod_s": muertes_partida if bool(chk_cortar_muertes.value) else [],
            }
            nuevo_plan = generar_plan_cortes(
                inicio_vod_s=ini_vod_s,
                fin_vod_s=fin_vod_s,
                eventos_vod_s=eventos_partida,
                segmentos_srt=segmentos_srt,
                config=cfg_cortes,
            )
            _poblar_lista_cortes(nuevo_plan)
            if e is not None:
                lbl_estado_render.value = "Cortes recalculados."
                lbl_estado_render.color = CYAN
                try:
                    page.update()
                except Exception:
                    pass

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
            plan_efectivo = {
                "duracion_original_s": dur_orig,
                "duracion_estimada_s": dur_est,
                "tramos_conservar": tramos_conservar_eff,
                "tramos_cortar": cortes_serializados,
                "cortes_aplicados_count": len(cortes_activos_eff),
            }
            partida_meta = {
                **partida,
                "rival_seleccionado": rival_sel,
                "vod_origen": str(vod_path),
                "salida_mp4": str(salida_mp4),
            }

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

        tile = ft.ExpansionTile(
            title=ft.Row(
                [
                    ft.Icon(ft.Icons.SPORTS_ESPORTS, size=18, color=GOLD),
                    ft.Text(titulo_header, size=13.5, weight=ft.FontWeight.BOLD, color=TEXT),
                    badge_estado(resultado, color_res),
                    badge_estado(f"KDA {k_val}/{d_val}/{a_val}", GOLD),
                ],
                spacing=8,
                wrap=True,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            subtitle=lbl_subtitulo_tile,
            expanded=(indice == 1),
            tile_padding=ft.Padding.symmetric(horizontal=14, vertical=6),
            controls_padding=ft.Padding.only(left=14, right=14, bottom=14),
            icon_color=GOLD,
            collapsed_icon_color=MUTED,
            controls=[
                ft.Column(
                    [
                        ft.Divider(height=1, color=BORDER),
                        ft.Row(
                            [
                                dd_rival,
                                ft.Column(
                                    [
                                        lbl_duraciones,
                                        lbl_archivo_destino,
                                    ],
                                    spacing=3,
                                    tight=True,
                                    expand=True,
                                ),
                            ],
                            spacing=14,
                            wrap=True,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                        ft.Row(
                            [
                                chk_cortar_muertes,
                                chk_cortar_silencios,
                                btn_recalcular,
                            ],
                            spacing=12,
                            wrap=True,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                        ft.Row(
                            [
                                ft.Text(
                                    "Cortes propuestos (destildá cualquiera que quieras conservar):",
                                    size=12,
                                    weight=ft.FontWeight.W_600,
                                    color=TEXT,
                                    expand=True,
                                ),
                                ft.TextButton(
                                    content="Marcar todos",
                                    on_click=lambda e: _marcar_todos_cortes(True),
                                ),
                                ft.TextButton(
                                    content="Destildar todos",
                                    on_click=lambda e: _marcar_todos_cortes(False),
                                ),
                            ],
                            spacing=4,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                        ft.Container(
                            height=210,
                            bgcolor=CONSOLA_BG,
                            border=ft.Border.all(1, BORDER),
                            border_radius=10,
                            padding=8,
                            content=lista_cortes_col,
                        ),
                        barra_progreso_p,
                        ft.Row(
                            [
                                btn_renderizar,
                                btn_abrir_carpeta_partida,
                                ring_render_p,
                                ft.Container(content=lbl_estado_render, expand=True),
                            ],
                            spacing=10,
                            wrap=True,
                            vertical_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                    ],
                    spacing=10,
                    tight=True,
                )
            ],
        )

        return ft.Container(
            bgcolor=SURFACE,
            border=ft.Border.all(1, BORDER),
            border_radius=12,
            content=tile,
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
                    srt_txt = f" · SRT de voz activo ({len(segs_srt)} frases)" if segs_srt else " · Sin SRT previo (solo eventos)"
                    lbl_resumen_vod.value = (
                        f"✅ {len(partidas_det)} partida(s) detectada(s) en {vod_path.name} "
                        f"(duración VOD: {_fmt_mmss(vod_dur_s)}{srt_txt})."
                    )
                    lbl_resumen_vod.color = GREEN
                    for p_dict in partidas_det:
                        contenedor_partidas.controls.append(
                            _construir_tarjeta_partida(
                                partida=p_dict,
                                vod_path=vod_path,
                                vod_inicio_epoch=vod_ini_ep,
                                segmentos_srt=segs_srt,
                            )
                        )
                    log_fn(f"[VIDEOS LARGOS] {len(partidas_det)} partida(s) detectada(s) en {vod_path.name}.")

                try:
                    page.update()
                except Exception:
                    pass

            dispatch_ui_fn(_aplicar_ui)

        threading.Thread(target=_worker_detectar, daemon=True).start()

    # Poblar dropdown inicial sin lanzar toast
    refrescar_vods_largos(notificar=False)

    panel_selector_vod = tarjeta(
        ft.Row(
            [
                titulo_seccion("Videos Largos — Gameplay editado por partida", ft.Icons.MOVIE_FILTER),
                btn_abrir_salida_raiz,
            ],
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        subtitulo(
            "Detectá cada partida de un VOD usando los registros locales de Eventos_LoL, "
            "revisá o destildá cortes de silencios/muertes y exportá el gameplay limpio en 16:9."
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
    )

    vista = ft.Column(
        [
            panel_selector_vod,
            ft.Container(content=contenedor_partidas, expand=True),
        ],
        spacing=12,
        expand=True,
    )

    return {
        "vista": vista,
        "refrescar_vods": refrescar_vods_largos,
    }


__all__ = ["construir_vista_videos_largos"]
