"""
gameplay_largo.py — Fases 1 y 2 de Videos Largos (detección, plan de cortes y render FFmpeg).

Detecta las partidas registradas por lol_logger.py dentro de un VOD, calcula y
persiste el plan de cortes conservando acción (eventos clave) y voz (SRT), y
renderiza la partida recortada mediante FFmpeg con -filter_complex_script.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any

PRE_EVENTO_DEFAULT_S = 7.0
POST_EVENTO_DEFAULT_S = 3.0
MARGEN_VOZ_DEFAULT_S = 0.5
MIN_CORTE_DEFAULT_S = 6.0
MIN_HUECO_FUSION_DEFAULT_S = 2.5
EARLY_GAME_PROTEGIDO_DEFAULT_S = 120.0
VOZ_CERCA_EVENTO_MAX_S = 15.0

_EVENTOS_SISTEMA_IGNORADOS = frozenset({"minionsspawning"})
_EPS = 1e-6


def _nombre_base(nombre: Any) -> str:
    """Normaliza 'Nombre#TAG' -> 'nombre' en minúsculas."""
    return str(nombre or "").split("#")[0].strip().lower()


def _limpiar_nombre_campeon(raw: Any) -> str:
    txt = str(raw or "").strip()
    prefijo = "game_character_displayname_"
    if txt.lower().startswith(prefijo):
        txt = txt[len(prefijo):]
    return txt


def _normalizar_resultado(valor: Any) -> str:
    low = str(valor or "").strip().lower()
    if low in ("win", "victory", "victoria"):
        return "Win"
    if low in ("lose", "loss", "defeat", "derrota"):
        return "Lose"
    return "Desconocido"


def _fusionar_intervalos(intervalos: list[tuple[float, float]], brecha_max_s: float = 0.0) -> list[tuple[float, float]]:
    """Ordena y fusiona intervalos que se solapan o cuya separación es menor estricta a brecha_max_s (o <= 0 si se tocan)."""
    limpios = [(float(a), float(b)) for a, b in intervalos if float(b) - float(a) > _EPS]
    if not limpios:
        return []
    limpios.sort(key=lambda x: (x[0], x[1]))
    salida: list[tuple[float, float]] = [limpios[0]]
    for ini, fin in limpios[1:]:
        prev_ini, prev_fin = salida[-1]
        gap = ini - prev_fin
        if gap <= _EPS or (brecha_max_s > 0.0 and gap < brecha_max_s - _EPS):
            salida[-1] = (prev_ini, max(prev_fin, fin))
        else:
            salida.append((ini, fin))
    return salida


def _restar_intervalos(
    base: list[tuple[float, float]],
    sustraer: list[tuple[float, float]],
) -> list[tuple[float, float]]:
    """Calcula base \\ sustraer sobre intervalos cerrados."""
    if not base:
        return []
    protegidos = _fusionar_intervalos(sustraer, brecha_max_s=0.0)
    if not protegidos:
        return _fusionar_intervalos(base, brecha_max_s=0.0)

    resultado: list[tuple[float, float]] = []
    for b_ini, b_fin in _fusionar_intervalos(base, brecha_max_s=0.0):
        cursor = b_ini
        for p_ini, p_fin in protegidos:
            if p_fin <= cursor + _EPS:
                continue
            if p_ini >= b_fin - _EPS:
                break
            if p_ini > cursor + _EPS:
                resultado.append((cursor, min(b_fin, p_ini)))
            cursor = max(cursor, p_fin)
            if cursor >= b_fin - _EPS:
                break
        if b_fin - cursor > _EPS:
            resultado.append((cursor, b_fin))
    return resultado


def _parsear_partida_jsonl(ruta_archivo: str) -> dict[str, Any] | None:
    """Lee un archivo partida_*.jsonl tolerando líneas vacías o truncadas."""
    p = Path(ruta_archivo)
    if not p.is_file():
        return None
    try:
        contenido = p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None

    tiene_meta = False
    inicio_epoch: float | None = None
    fin_epoch_explicito: float | None = None
    jugador_raw = ""
    jugadores: list[dict[str, Any]] = []
    eventos: list[dict[str, Any]] = []
    vistos_ids: set[Any] = set()
    resultado_raw = ""

    for linea in contenido.splitlines():
        ls = linea.strip()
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
            tiene_meta = True
            if obj.get("inicio_epoch") is not None:
                try:
                    inicio_epoch = float(obj["inicio_epoch"])
                except (TypeError, ValueError):
                    pass
            if obj.get("jugador"):
                jugador_raw = str(obj["jugador"]).strip()
            if isinstance(obj.get("jugadores"), list) and obj["jugadores"]:
                jugadores = obj["jugadores"]
        elif tipo == "evento":
            ev = obj.get("ev")
            if not isinstance(ev, dict):
                continue
            eid = ev.get("EventID")
            if eid is not None:
                if eid in vistos_ids:
                    continue
                vistos_ids.add(eid)
            eventos.append(obj)
            if ev.get("EventName") == "GameEnd" and ev.get("Result") and not resultado_raw:
                resultado_raw = str(ev["Result"])
        elif tipo == "fin":
            if obj.get("resultado"):
                resultado_raw = str(obj["resultado"])
            for k_fin in ("fin_epoch", "epoch"):
                if obj.get(k_fin) is not None:
                    try:
                        fin_epoch_explicito = float(obj[k_fin])
                        break
                    except (TypeError, ValueError):
                        pass

    if not tiene_meta and not eventos:
        return None

    # Inferir inicio_epoch si faltaba en meta
    if inicio_epoch is None:
        for item in eventos:
            try:
                ep = float(item["epoch"])
                gt = float(item.get("game_time") if item.get("game_time") is not None else item["ev"].get("EventTime", 0.0))
                inicio_epoch = ep - max(0.0, gt)
                break
            except (KeyError, TypeError, ValueError):
                continue
    if inicio_epoch is None:
        return None

    # Calcular fin_epoch a partir de eventos o cierre explícito
    max_epoch = inicio_epoch
    for item in eventos:
        ep_val: float | None = None
        if item.get("epoch") is not None:
            try:
                ep_val = float(item["epoch"])
            except (TypeError, ValueError):
                ep_val = None
        if ep_val is None:
            gt_raw = item.get("game_time")
            if gt_raw is None and isinstance(item.get("ev"), dict):
                gt_raw = item["ev"].get("EventTime")
            if gt_raw is not None:
                try:
                    ep_val = inicio_epoch + max(0.0, float(gt_raw))
                except (TypeError, ValueError):
                    ep_val = None
        if ep_val is not None and ep_val > max_epoch:
            max_epoch = ep_val

    if fin_epoch_explicito is not None and fin_epoch_explicito > max_epoch:
        max_epoch = fin_epoch_explicito

    # Resolver campeón propio, equipo y rivales
    yo_base = _nombre_base(jugador_raw)
    yo_aliases: set[str] = {yo_base} if yo_base else set()
    campeon_yo = ""
    equipo_yo = ""

    for j in jugadores:
        if not isinstance(j, dict):
            continue
        nombres_j = {_nombre_base(n) for n in (j.get("nombres") or [])}
        for extra_k in ("riotId", "riotIdGameName", "summonerName"):
            if j.get(extra_k):
                nombres_j.add(_nombre_base(j.get(extra_k)))
        nombres_j.discard("")
        if yo_base and yo_base in nombres_j:
            campeon_yo = _limpiar_nombre_campeon(j.get("campeon") or j.get("championName") or j.get("rawChampionName"))
            equipo_yo = str(j.get("equipo") or j.get("team") or "").strip()
            yo_aliases |= nombres_j
            break

    rivales: list[str] = []
    if equipo_yo:
        for j in jugadores:
            if not isinstance(j, dict):
                continue
            eq = str(j.get("equipo") or j.get("team") or "").strip()
            if eq and eq != equipo_yo:
                champ_r = _limpiar_nombre_campeon(j.get("campeon") or j.get("championName") or j.get("rawChampionName"))
                if champ_r:
                    rivales.append(champ_r)

    # Reconstruir KDA desde eventos ChampionKill
    kills = 0
    deaths = 0
    assists = 0
    if yo_aliases:
        for item in eventos:
            ev = item.get("ev")
            if not isinstance(ev, dict) or ev.get("EventName") != "ChampionKill":
                continue
            killer = _nombre_base(ev.get("KillerName"))
            victim = _nombre_base(ev.get("VictimName"))
            assisters = {_nombre_base(a) for a in (ev.get("Assisters") or [])} - {""}
            if killer in yo_aliases:
                kills += 1
            if victim in yo_aliases:
                deaths += 1
            elif assisters & yo_aliases and killer not in yo_aliases:
                assists += 1

    return {
        "archivo": str(ruta_archivo),
        "inicio_epoch": inicio_epoch,
        "fin_epoch": max_epoch,
        "campeon": campeon_yo,
        "rivales": rivales,
        "resultado": _normalizar_resultado(resultado_raw),
        "kda": {"kills": kills, "deaths": deaths, "assists": assists},
    }


def detectar_partidas_vod(
    vod_inicio_epoch: float,
    vod_duracion_s: float,
    archivos_jsonl: list[str],
) -> list[dict]:
    """Detecta y ordena cronológicamente las partidas de ``archivos_jsonl`` que caen dentro del VOD."""
    dur = float(vod_duracion_s)
    if dur <= 0.0 or not archivos_jsonl:
        return []
    vod_ini = float(vod_inicio_epoch)
    vod_fin = vod_ini + dur

    candidatas: list[dict[str, Any]] = []
    for ruta in archivos_jsonl:
        parsed = _parsear_partida_jsonl(ruta)
        if parsed is None:
            continue
        p_ini = parsed["inicio_epoch"]
        p_fin = parsed["fin_epoch"]
        if p_fin > p_ini:
            solapa = p_fin > vod_ini and p_ini < vod_fin
        else:
            solapa = vod_ini <= p_ini <= vod_fin
        if not solapa:
            continue

        ini_vod_s = max(0.0, min(dur, p_ini - vod_ini))
        fin_vod_s = max(ini_vod_s, min(dur, p_fin - vod_ini))
        candidatas.append(
            {
                "_orden_epoch": p_ini,
                "archivo": parsed["archivo"],
                "campeon": parsed["campeon"],
                "rivales": parsed["rivales"],
                "resultado": parsed["resultado"],
                "kda": parsed["kda"],
                "inicio_vod_s": round(ini_vod_s, 3),
                "fin_vod_s": round(fin_vod_s, 3),
            }
        )

    candidatas.sort(key=lambda d: (d["_orden_epoch"], d["archivo"]))
    salida: list[dict] = []
    for idx, item in enumerate(candidatas, start=1):
        item.pop("_orden_epoch", None)
        salida.append({"indice": idx, **item})
    return salida


def _extraer_rango_evento_vod(ev: dict, pre_s: float, post_s: float) -> tuple[float, float] | None:
    """Convierte un evento en su ventana [t - pre_s, t + post_s]."""
    if not isinstance(ev, dict):
        return None
    nombre_ev = str(
        ev.get("EventName")
        or (ev.get("ev", {}).get("EventName") if isinstance(ev.get("ev"), dict) else "")
        or ev.get("tipo")
        or ev.get("evento")
        or ""
    ).strip()
    if nombre_ev.lower() in _EVENTOS_SISTEMA_IGNORADOS:
        return None

    for k_t in ("vod_s", "vod_sec", "t_vod", "tiempo_vod_s", "segundo", "t", "timestamp"):
        if ev.get(k_t) is not None:
            try:
                t = float(ev[k_t])
                return (t - pre_s, t + post_s)
            except (TypeError, ValueError):
                return None

    if ev.get("inicio") is not None or ev.get("inicio_s") is not None:
        raw_ini = ev.get("inicio") if ev.get("inicio") is not None else ev.get("inicio_s")
        raw_fin = ev.get("fin") if ev.get("fin") is not None else ev.get("fin_s", raw_ini)
        try:
            t_ini = float(raw_ini)
            t_fin = float(raw_fin)
            return (t_ini - pre_s, max(t_ini, t_fin) + post_s)
        except (TypeError, ValueError):
            return None
    return None


def _extraer_rango_voz_srt(seg: dict, margen_s: float) -> tuple[float, float] | None:
    """Convierte un segmento SRT con voz en su ventana [ini - margen_s, fin + margen_s]."""
    if not isinstance(seg, dict):
        return None
    if "texto" in seg or "text" in seg:
        texto = str(seg.get("texto") if "texto" in seg else seg.get("text") or "").strip()
        if not texto:
            return None

    raw_ini = None
    for k in ("inicio", "inicio_s", "start", "start_s", "desde"):
        if seg.get(k) is not None:
            raw_ini = seg[k]
            break
    raw_fin = None
    for k in ("fin", "fin_s", "end", "end_s", "hasta"):
        if seg.get(k) is not None:
            raw_fin = seg[k]
            break
    if raw_ini is None or raw_fin is None:
        return None
    try:
        ini = float(raw_ini)
        fin = float(raw_fin)
    except (TypeError, ValueError):
        return None
    if fin < ini:
        ini, fin = fin, ini
    return (ini - margen_s, fin + margen_s)


def _acotar_intervalos(
    intervalos: list[tuple[float, float]],
    lim_ini: float,
    lim_fin: float,
) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for a, b in intervalos:
        ca = max(lim_ini, min(lim_fin, float(a)))
        cb = max(lim_ini, min(lim_fin, float(b)))
        if cb - ca > _EPS:
            out.append((ca, cb))
    return out


def generar_plan_cortes(
    inicio_vod_s: float,
    fin_vod_s: float,
    eventos_vod_s: list[dict],
    segmentos_srt: list[dict] | None = None,
    config: dict | None = None,
    muertes_vod_s: list[tuple[float, float]] | None = None,
) -> dict:
    """Calcula tramos a conservar y tramos a cortar dentro de ``[inicio_vod_s, fin_vod_s]``."""
    ini_base = float(inicio_vod_s)
    fin_base = float(fin_vod_s)
    if fin_base <= ini_base + _EPS:
        return {
            "duracion_original_s": 0.0,
            "duracion_estimada_s": 0.0,
            "tramos_conservar": [],
            "tramos_cortar": [],
        }

    cfg = config if isinstance(config, dict) else {}
    pre_evento_s = float(cfg.get("pre_evento_s", PRE_EVENTO_DEFAULT_S))
    post_evento_s = float(cfg.get("post_evento_s", POST_EVENTO_DEFAULT_S))
    margen_voz_s = float(cfg.get("margen_voz_s", MARGEN_VOZ_DEFAULT_S))
    min_corte_s = float(cfg.get("min_corte_s", MIN_CORTE_DEFAULT_S))
    min_hueco_fusion_s = float(cfg.get("min_hueco_fusion_s", MIN_HUECO_FUSION_DEFAULT_S))
    early_game_protegido_s = max(0.0, float(cfg.get("early_game_protegido_s", EARLY_GAME_PROTEGIDO_DEFAULT_S)))
    voz_sola_mantiene_tramo = bool(cfg.get("voz_sola_mantiene_tramo", False))
    voz_cerca_evento_max_s = max(0.0, float(cfg.get("voz_cerca_evento_max_s", VOZ_CERCA_EVENTO_MAX_S)))
    ignorar_voz_en_muertes = bool(cfg.get("ignorar_voz_en_muertes", False))

    muertes_raw = muertes_vod_s if muertes_vod_s is not None else cfg.get("muertes_vod_s")
    tramos_muerte_in: list[tuple[float, float]] = []
    if isinstance(muertes_raw, (list, tuple)):
        for item in muertes_raw:
            if isinstance(item, (list, tuple)) and len(item) >= 2:
                try:
                    tramos_muerte_in.append((float(item[0]), float(item[1])))
                except (TypeError, ValueError):
                    continue
            elif isinstance(item, dict):
                r_i = item.get("inicio") if item.get("inicio") is not None else item.get("inicio_s")
                r_f = item.get("fin") if item.get("fin") is not None else item.get("fin_s")
                if r_i is not None and r_f is not None:
                    try:
                        tramos_muerte_in.append((float(r_i), float(r_f)))
                    except (TypeError, ValueError):
                        continue

    # 1) Construir ventanas protegidas de eventos (-6s a +4s) y de voz (±0.5s)
    ventanas_eventos_raw: list[tuple[float, float]] = []
    for ev in eventos_vod_s or []:
        rng = _extraer_rango_evento_vod(ev, pre_evento_s, post_evento_s)
        if rng is not None:
            ventanas_eventos_raw.append(rng)
    ventanas_eventos = _fusionar_intervalos(_acotar_intervalos(ventanas_eventos_raw, ini_base, fin_base))

    ventanas_voz_raw: list[tuple[float, float]] = []
    for seg in segmentos_srt or []:
        rng_v = _extraer_rango_voz_srt(seg, margen_voz_s)
        if rng_v is not None:
            ventanas_voz_raw.append(rng_v)
    ventanas_voz = _fusionar_intervalos(_acotar_intervalos(ventanas_voz_raw, ini_base, fin_base))

    # Voz que protege tramos: si voz_sola_mantiene_tramo=False, solo cerca de eventos (<= voz_cerca_evento_max_s)
    if voz_sola_mantiene_tramo:
        ventanas_voz_activas = ventanas_voz
    else:
        ventanas_voz_activas = [
            (v_ini, v_fin)
            for v_ini, v_fin in ventanas_voz
            if any(
                v_ini <= (e_fin + voz_cerca_evento_max_s) and v_fin >= (e_ini - voz_cerca_evento_max_s)
                for e_ini, e_fin in ventanas_eventos
            )
        ]

    # Proteger inicio / fase de linea (early game)
    ventanas_early: list[tuple[float, float]] = []
    if early_game_protegido_s > _EPS:
        ventanas_early.append((ini_base, min(fin_base, ini_base + early_game_protegido_s)))

    # Fusionar micro-huecos (< min_hueco_fusion_s) entre ventanas activas
    ventanas_activas = _fusionar_intervalos(
        ventanas_early + ventanas_eventos + ventanas_voz_activas,
        brecha_max_s=min_hueco_fusion_s,
    )

    # 2) Huecos sin eventos ni voz mayores a min_corte_s -> candidatos a cortar por inactividad
    huecos_sin_actividad = _restar_intervalos([(ini_base, fin_base)], ventanas_activas)
    cortes_inactividad = [
        (h_ini, h_fin)
        for h_ini, h_fin in huecos_sin_actividad
        if (h_fin - h_ini) > min_corte_s + _EPS
    ]

    # 3) Tramos de muerte -> cortar salvo donde haya voz (o completo si ignorar_voz_en_muertes=True)
    muertes_acotadas = _fusionar_intervalos(_acotar_intervalos(tramos_muerte_in, ini_base, fin_base))
    cortes_muerte = muertes_acotadas if ignorar_voz_en_muertes else _restar_intervalos(muertes_acotadas, ventanas_voz)

    # 4) Unificar cortes etiquetando motivo y descartar micro-cortes (< min_hueco_fusion_s)
    todos_cortes_union = _fusionar_intervalos(cortes_inactividad + cortes_muerte, brecha_max_s=0.0)
    cortes_finales: list[tuple[float, float, str]] = []
    for c_ini, c_fin in todos_cortes_union:
        if (c_fin - c_ini) < min_hueco_fusion_s - _EPS:
            continue
        toca_muerte = any(min(c_fin, m_fin) - max(c_ini, m_ini) > _EPS for m_ini, m_fin in cortes_muerte)
        fuera_de_muerte = bool(_restar_intervalos([(c_ini, c_fin)], cortes_muerte))
        if toca_muerte and fuera_de_muerte:
            motivo = "muerte+inactividad"
        elif toca_muerte:
            motivo = "muerte"
        else:
            motivo = "inactividad"
        cortes_finales.append((c_ini, c_fin, motivo))

    # 5) Complemento exacto -> tramos_conservar
    intervalos_cortar = [(c_ini, c_fin) for c_ini, c_fin, _ in cortes_finales]
    intervalos_conservar = _restar_intervalos([(ini_base, fin_base)], intervalos_cortar)

    tramos_conservar = [
        {
            "inicio": round(t_ini, 3),
            "fin": round(t_fin, 3),
            "duracion_s": round(t_fin - t_ini, 3),
        }
        for t_ini, t_fin in intervalos_conservar
        if (t_fin - t_ini) > _EPS
    ]
    tramos_cortar = [
        {
            "inicio": round(c_ini, 3),
            "fin": round(c_fin, 3),
            "duracion_s": round(c_fin - c_ini, 3),
            "motivo": motivo,
        }
        for c_ini, c_fin, motivo in cortes_finales
        if (c_fin - c_ini) > _EPS
    ]

    dur_original = round(fin_base - ini_base, 3)
    dur_estimada = round(sum(t["duracion_s"] for t in tramos_conservar), 3)

    return {
        "duracion_original_s": dur_original,
        "duracion_estimada_s": dur_estimada,
        "tramos_conservar": tramos_conservar,
        "tramos_cortar": tramos_cortar,
    }


def guardar_plan_cortes(ruta_json: str, partida: dict, plan: dict) -> str:
    """Guarda en JSON UTF-8 los metadatos de la partida y su plan de cortes."""
    destino = Path(ruta_json)
    destino.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": 1,
        "partida": dict(partida) if isinstance(partida, dict) else {},
        "plan": dict(plan) if isinstance(plan, dict) else {},
    }
    destino.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return str(destino)


def cargar_plan_cortes(ruta_json: str) -> dict:
    """Lee desde disco un plan de cortes en JSON UTF-8."""
    origen = Path(ruta_json)
    datos = json.loads(origen.read_text(encoding="utf-8"))
    if not isinstance(datos, dict):
        raise ValueError(f"El plan de cortes en '{ruta_json}' no es un objeto JSON válido.")
    return datos


def _fmt_seg_ffmpeg(valor: float) -> str:
    txt = f"{float(valor):.3f}".rstrip("0").rstrip(".")
    return "0" if txt in ("", "-0") else txt


def _extraer_tramos_activos(tramos_conservar: list[dict | tuple]) -> list[tuple[float, float]]:
    if not tramos_conservar:
        return []
    activos: list[tuple[float, float]] = []
    for item in tramos_conservar:
        if isinstance(item, dict):
            if not item.get("activo", True):
                continue
            raw_ini = None
            for k in ("inicio", "inicio_s", "start", "start_s"):
                if item.get(k) is not None:
                    raw_ini = item[k]
                    break
            raw_fin = None
            for k in ("fin", "fin_s", "end", "end_s"):
                if item.get(k) is not None:
                    raw_fin = item[k]
                    break
            if raw_ini is None or raw_fin is None:
                raise ValueError(f"Tramo sin inicio/fin válido: {item!r}")
            ini, fin = float(raw_ini), float(raw_fin)
        elif isinstance(item, (tuple, list)) and len(item) >= 2:
            ini, fin = float(item[0]), float(item[1])
        else:
            raise ValueError(f"Formato de tramo no soportado: {item!r}")

        if fin - ini > _EPS:
            activos.append((ini, fin))
    return activos


def generar_filter_complex_cortes(tramos_conservar: list[dict | tuple], incluir_audio: bool = True) -> str:
    """Construye el grafo filter_complex (trim/atrim + concat) para los tramos activos."""
    activos = _extraer_tramos_activos(tramos_conservar)
    if not activos:
        raise ValueError("Se requiere al menos 1 tramo activo con duración > 0 para generar filter_complex.")

    lineas: list[str] = []
    entradas_concat: list[str] = []
    for idx, (ini, fin) in enumerate(activos):
        s_ini = _fmt_seg_ffmpeg(ini)
        s_fin = _fmt_seg_ffmpeg(fin)
        lineas.append(f"[0:v]trim=start={s_ini}:end={s_fin},setpts=PTS-STARTPTS[v{idx}];")
        if incluir_audio:
            lineas.append(f"[0:a]atrim=start={s_ini}:end={s_fin},asetpts=PTS-STARTPTS[a{idx}];")
            entradas_concat.append(f"[v{idx}][a{idx}]")
        else:
            entradas_concat.append(f"[v{idx}]")

    n = len(activos)
    if incluir_audio:
        lineas.append(f"{''.join(entradas_concat)}concat=n={n}:v=1:a=1[outv][outa]")
    else:
        lineas.append(f"{''.join(entradas_concat)}concat=n={n}:v=1:a=0[outv]")
    return "\n".join(lineas)


def _vod_tiene_audio(vod_path: str, ffmpeg_bin: str, creationflags: int) -> bool:
    """Verifica con ffprobe si el VOD contiene al menos una pista de audio. Ante duda/mock devuelve True."""
    try:
        ff_p = Path(str(ffmpeg_bin))
        if ff_p.name.lower().startswith("ffmpeg"):
            cand = ff_p.with_name(ff_p.name.lower().replace("ffmpeg", "ffprobe", 1))
            ffprobe_bin = str(cand) if cand.is_file() else "ffprobe"
        else:
            ffprobe_bin = "ffprobe"
        r = subprocess.run(
            [
                ffprobe_bin,
                "-v",
                "error",
                "-select_streams",
                "a:0",
                "-show_entries",
                "stream=codec_type",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(vod_path),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=8,
            creationflags=creationflags,
        )
        if r.returncode != 0:
            return True
        return bool((r.stdout or "").strip())
    except Exception:
        return True


_ENCODER_CACHE: dict[str, str] = {}


def _args_encoder(nombre_enc: str, preset: str, crf: int) -> list[str]:
    q = str(int(crf))
    if nombre_enc == "h264_nvenc":
        return ["-c:v", "h264_nvenc", "-preset", "p4", "-rc", "vbr", "-cq", q]
    if nombre_enc == "h264_amf":
        return ["-c:v", "h264_amf", "-quality", "balanced", "-rc", "cqp", "-qp_i", q, "-qp_p", q]
    if nombre_enc == "h264_qsv":
        return ["-c:v", "h264_qsv", "-preset", "veryfast", "-global_quality", q]
    return ["-c:v", "libx264", "-preset", str(preset), "-crf", q]


def detectar_encoder_video_largo(ffmpeg_bin: str = "ffmpeg") -> str:
    """Detecta el mejor encoder H.264 disponible (nvenc -> amf -> qsv -> libx264)."""
    clave = str(ffmpeg_bin or "ffmpeg")
    if clave in _ENCODER_CACHE:
        return _ENCODER_CACHE[clave]

    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if os.name == "nt" else 0
    for cand in ("h264_nvenc", "h264_amf", "h264_qsv"):
        try:
            r = subprocess.run(
                [
                    clave,
                    "-v",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "color=black:s=256x256:d=0.1",
                    "-frames:v",
                    "1",
                    *_args_encoder(cand, "veryfast", 21),
                    "-f",
                    "null",
                    "-",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=6,
                check=False,
                creationflags=creationflags,
            )
            if r.returncode == 0:
                _ENCODER_CACHE[clave] = cand
                return cand
        except Exception:
            continue

    _ENCODER_CACHE[clave] = "libx264"
    return "libx264"


def _ejecutar_ffmpeg_cortes(
    ffmpeg_bin: str,
    vod_path: str,
    script_path: str,
    grafo: str,
    salida_mp4: str,
    preset: str,
    crf: int,
    creationflags: int,
    modo_filtro: str = "script",
    encoder_nombre: str = "libx264",
    incluir_audio: bool = True,
) -> subprocess.CompletedProcess:
    if modo_filtro == "script":
        filtro_args = ["-filter_complex_script", script_path]
    elif modo_filtro == "slash_file":
        filtro_args = ["-/filter_complex", script_path]
    else:
        filtro_args = ["-filter_complex", grafo]

    cmd = [
        str(ffmpeg_bin),
        "-y",
        "-i",
        str(vod_path),
        *filtro_args,
        "-map",
        "[outv]",
    ]
    if incluir_audio:
        cmd.extend(["-map", "[outa]"])
    cmd.extend(_args_encoder(encoder_nombre, preset, crf))
    if incluir_audio:
        cmd.extend(["-c:a", "aac"])
    else:
        cmd.append("-an")
    cmd.extend([
        "-movflags",
        "+faststart",
        str(salida_mp4),
    ])
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=creationflags,
    )


def _renderizar_reencode_por_tramos(
    ffmpeg_bin: str,
    vod_path: str,
    tramos_conservar: list,
    salida_mp4: str,
    preset: str,
    crf: int,
    encoders_intento: list[str],
    incluir_audio: bool,
    creationflags: int,
) -> bool:
    """Re-codifica cada tramo con seek rapido (-ss antes de -i) y une con concat -c copy.

    Evita decodificar horas previas del VOD y mantiene consumo de RAM constante en PCs humildes.
    """
    import shutil

    activos = _extraer_tramos_activos(tramos_conservar)
    if not activos:
        return False

    salida_p = Path(salida_mp4)
    tmp_dir = Path(tempfile.mkdtemp(prefix="clipslol_seg_", dir=str(salida_p.parent)))
    try:
        segs: list[Path] = []
        enc_activo_idx = 0
        for idx, (ini, fin) in enumerate(activos):
            dur = max(0.05, float(fin) - float(ini))
            seg_path = tmp_dir / f"seg_{idx:04d}.mp4"
            ok_seg = False
            while enc_activo_idx < len(encoders_intento):
                enc_actual = encoders_intento[enc_activo_idx]
                cmd_seg = [
                    str(ffmpeg_bin),
                    "-y",
                    "-v",
                    "error",
                    "-ss",
                    _fmt_seg_ffmpeg(ini),
                    "-i",
                    str(vod_path),
                    "-t",
                    _fmt_seg_ffmpeg(dur),
                    "-map",
                    "0:v:0",
                ]
                if incluir_audio:
                    cmd_seg.extend(["-map", "0:a:0?"])
                cmd_seg.extend(_args_encoder(enc_actual, preset, crf))
                cmd_seg.extend(["-pix_fmt", "yuv420p"])
                if incluir_audio:
                    cmd_seg.extend(["-c:a", "aac", "-ar", "48000", "-ac", "2"])
                else:
                    cmd_seg.append("-an")
                cmd_seg.extend(["-avoid_negative_ts", "make_zero", "-movflags", "+faststart", str(seg_path)])
                r = subprocess.run(
                    cmd_seg,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    creationflags=creationflags,
                )
                if r.returncode == 0 and seg_path.is_file() and seg_path.stat().st_size > 0:
                    ok_seg = True
                    break
                # Si fallo el encoder GPU y queda fallback (libx264), reintentar desde este tramo
                if enc_activo_idx + 1 < len(encoders_intento):
                    enc_activo_idx += 1
                    continue
                return False
            if not ok_seg:
                return False
            segs.append(seg_path)

        if len(segs) == 1:
            try:
                os.replace(str(segs[0]), str(salida_p))
            except OSError:
                shutil.move(str(segs[0]), str(salida_p))
            return salida_p.is_file() and salida_p.stat().st_size > 0

        lista_txt = tmp_dir / "lista.txt"
        lineas = [f"file '{sp.resolve().as_posix().replace(chr(39), chr(39) + chr(92) + chr(39) + chr(39))}'" for sp in segs]
        lista_txt.write_text("\n".join(lineas) + "\n", encoding="utf-8")
        cmd_concat = [
            str(ffmpeg_bin),
            "-y",
            "-v",
            "error",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(lista_txt),
            "-c",
            "copy",
            "-movflags",
            "+faststart",
            str(salida_p),
        ]
        rc = subprocess.run(
            cmd_concat,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=creationflags,
        )
        return rc.returncode == 0 and salida_p.is_file() and salida_p.stat().st_size > 0
    except Exception:
        return False
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _renderizar_stream_copy(
    ffmpeg_bin: str,
    vod_path: str,
    tramos_conservar: list,
    salida_mp4: str,
    creationflags: int,
) -> bool:
    """Corte ultrarrapido por keyframe (-c copy + concat demuxer), ~5% CPU y sin perdida."""
    import shutil

    activos = _extraer_tramos_activos(tramos_conservar)
    if not activos:
        return False

    salida_p = Path(salida_mp4)
    tmp_dir = Path(tempfile.mkdtemp(prefix="clipslol_copy_", dir=str(salida_p.parent)))
    try:
        segs: list[Path] = []
        for idx, (ini, fin) in enumerate(activos):
            dur = max(0.05, float(fin) - float(ini))
            seg_path = tmp_dir / f"seg_{idx:04d}.mp4"
            cmd_seg = [
                str(ffmpeg_bin),
                "-y",
                "-v",
                "error",
                "-ss",
                _fmt_seg_ffmpeg(ini),
                "-i",
                str(vod_path),
                "-t",
                _fmt_seg_ffmpeg(dur),
                "-map",
                "0:v:0",
                "-map",
                "0:a:0?",
                "-c",
                "copy",
                "-reset_timestamps",
                "1",
                "-avoid_negative_ts",
                "make_zero",
                str(seg_path),
            ]
            r = subprocess.run(
                cmd_seg,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=creationflags,
            )
            if r.returncode != 0 or not seg_path.is_file() or seg_path.stat().st_size == 0:
                return False
            segs.append(seg_path)

        if len(segs) == 1:
            try:
                os.replace(str(segs[0]), str(salida_p))
            except OSError:
                shutil.move(str(segs[0]), str(salida_p))
            return salida_p.is_file() and salida_p.stat().st_size > 0

        lista_txt = tmp_dir / "lista.txt"
        lineas = []
        for sp in segs:
            ruta_esc = sp.resolve().as_posix().replace("'", "'\\''")
            lineas.append(f"file '{ruta_esc}'")
        lista_txt.write_text("\n".join(lineas) + "\n", encoding="utf-8")

        cmd_concat = [
            str(ffmpeg_bin),
            "-y",
            "-v",
            "error",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(lista_txt),
            "-c",
            "copy",
            "-movflags",
            "+faststart",
            str(salida_mp4),
        ]
        rc = subprocess.run(
            cmd_concat,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=creationflags,
        )
        return rc.returncode == 0 and Path(salida_mp4).is_file() and Path(salida_mp4).stat().st_size > 0
    except Exception:
        return False
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def renderizar_partida_larga(
    vod_path: str,
    tramos_conservar: list,
    salida_mp4: str,
    ffmpeg_bin: str = "ffmpeg",
    preset: str = "veryfast",
    crf: int = 21,
    encoder: str = "auto",
) -> str:
    """Renderiza una partida recortada: corte rapido -c copy con fallback a GPU (-hwaccel auto) / libx264."""
    salida_p = Path(salida_mp4)
    salida_p.parent.mkdir(parents=True, exist_ok=True)
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if os.name == "nt" else 0

    if encoder == "auto" and _renderizar_stream_copy(
        ffmpeg_bin=str(ffmpeg_bin),
        vod_path=str(vod_path),
        tramos_conservar=tramos_conservar,
        salida_mp4=str(salida_p),
        creationflags=creationflags,
    ):
        return str(salida_p)

    activos = _extraer_tramos_activos(tramos_conservar)
    if not activos:
        raise ValueError("Se requiere al menos 1 tramo activo con duración > 0 para renderizar.")

    tiene_audio = _vod_tiene_audio(str(vod_path), str(ffmpeg_bin), creationflags)
    enc_sel = detectar_encoder_video_largo(str(ffmpeg_bin)) if encoder == "auto" else str(encoder)
    encoders_intento = [enc_sel] if enc_sel == "libx264" else [enc_sel, "libx264"]

    # En VODs largos o con muchos tramos, re-codificar tramo a tramo evita decodificar horas previas y OOM.
    primer_ini = activos[0][0]
    dur_total_act = sum(max(0.0, f - i) for i, f in activos)
    if (len(activos) >= 4 or primer_ini >= 300.0 or dur_total_act >= 600.0) and _renderizar_reencode_por_tramos(
        ffmpeg_bin=str(ffmpeg_bin),
        vod_path=str(vod_path),
        tramos_conservar=activos,
        salida_mp4=str(salida_p),
        preset=str(preset),
        crf=int(crf),
        encoders_intento=encoders_intento,
        incluir_audio=tiene_audio,
        creationflags=creationflags,
    ):
        return str(salida_p)

    grafo = generar_filter_complex_cortes(activos, incluir_audio=tiene_audio)

    fd, tmp_script = tempfile.mkstemp(prefix="clipslol_fc_", suffix=".txt")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(grafo)

        proc = None
        for enc_actual in encoders_intento:
            proc = _ejecutar_ffmpeg_cortes(
                ffmpeg_bin=str(ffmpeg_bin),
                vod_path=str(vod_path),
                script_path=tmp_script,
                grafo=grafo,
                salida_mp4=str(salida_p),
                preset=str(preset),
                crf=int(crf),
                creationflags=creationflags,
                modo_filtro="script",
                encoder_nombre=enc_actual,
                incluir_audio=tiene_audio,
            )
            for modo_fb in ("slash_file", "inline"):
                if proc.returncode == 0:
                    break
                err_low = (proc.stderr or proc.stdout or "").strip().lower()
                if "filter_complex" in err_low or "option not found" in err_low or "unrecognized option" in err_low:
                    proc = _ejecutar_ffmpeg_cortes(
                        ffmpeg_bin=str(ffmpeg_bin),
                        vod_path=str(vod_path),
                        script_path=tmp_script,
                        grafo=grafo,
                        salida_mp4=str(salida_p),
                        preset=str(preset),
                        crf=int(crf),
                        creationflags=creationflags,
                        modo_filtro=modo_fb,
                        encoder_nombre=enc_actual,
                        incluir_audio=tiene_audio,
                    )
                else:
                    break
            if proc.returncode == 0:
                break

        if proc is None or proc.returncode != 0:
            detalle = ((proc.stderr or proc.stdout) if proc else "").strip()
            if len(detalle) > 600:
                detalle = detalle[-600:]
            raise RuntimeError(
                f"FFmpeg falló al renderizar partida larga (código {proc.returncode if proc else -1})"
                + (f": {detalle}" if detalle else ".")
            )
        return str(salida_p)
    finally:
        try:
            Path(tmp_script).unlink(missing_ok=True)
        except OSError:
            pass


def analizar_actividad_tramos(
    vod_path: str | Path,
    tramos: list[dict],
    ffmpeg_bin: str = "ffmpeg",
    max_tramos: int = 35,
    ancho: int = 96,
    alto: int = 54,
    fps: float = 1.0,
) -> dict[int, dict[str, Any]]:
    """Mide movimiento visual local (0 tokens IA) en cada tramo propuesto de corte.

    Extrae frames en escala de grises a baja resolucion (96x54, ~1 fps) y clasifica
    cada tramo relativo a la mediana del propio conjunto: 'baja' (freeze/recall),
    'normal' o 'alta' (posible trade/gank).
    """
    import numpy as np

    vp = Path(vod_path)
    if not vp.is_file() or not tramos:
        return {}

    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if os.name == "nt" else 0
    frame_bytes = int(ancho) * int(alto)
    scores: dict[int, float] = {}

    for idx, tramo in enumerate(tramos[:max_tramos]):
        try:
            ini = max(0.0, float(tramo["inicio"]))
            fin = max(ini, float(tramo["fin"]))
            dur = fin - ini
            if dur < 1.5:
                continue
            # Tope de 45 frames por tramo para que sea instantaneo incluso en cortes de 4 min
            fps_eff = min(float(fps), 45.0 / max(dur, 1.0))
            fps_eff = max(0.25, fps_eff)
            cmd = [
                str(ffmpeg_bin),
                "-v",
                "error",
                "-ss",
                _fmt_seg_ffmpeg(ini),
                "-i",
                str(vp),
                "-t",
                _fmt_seg_ffmpeg(dur),
                "-vf",
                f"fps={fps_eff:.3f},scale={int(ancho)}:{int(alto)},format=gray",
                "-f",
                "rawvideo",
                "pipe:1",
            ]
            r = subprocess.run(cmd, capture_output=True, timeout=15, creationflags=flags)
            if r.returncode != 0 or len(r.stdout) < frame_bytes * 2:
                continue
            n_frames = len(r.stdout) // frame_bytes
            arr = np.frombuffer(r.stdout[: n_frames * frame_bytes], dtype=np.uint8).reshape(n_frames, int(alto), int(ancho)).astype(np.float32)
            diffs = np.abs(np.diff(arr, axis=0))
            scores[idx] = float(np.mean(diffs))
        except Exception:
            continue

    if not scores:
        return {}

    med = float(np.median(list(scores.values())))
    base = max(med, 1e-3)
    resultado: dict[int, dict[str, Any]] = {}
    for idx, sc in scores.items():
        ratio = sc / base
        if ratio < 0.78:
            nivel = "baja"
        elif ratio > 1.25:
            nivel = "alta"
        else:
            nivel = "normal"
        resultado[idx] = {"score": round(sc, 2), "ratio": round(ratio, 2), "nivel": nivel}
    return resultado


def evaluar_tramo_dudoso_ia(
    vod_path: str | Path,
    inicio_s: float,
    fin_s: float,
    *,
    ffmpeg_bin: str = "ffmpeg",
    api_key: str | None = None,
    n_frames: int = 8,
    ancho: int = 320,
) -> dict[str, str]:
    """Evalua UN tramo dudoso enviando una sola tira de miniaturas a Gemini (1 request).

    Nunca envia el video completo. Devuelve {'veredicto': 'cortar'|'conservar'|'revisar', 'razon': '...'}.
    """
    import base64
    import urllib.request
    from io import BytesIO
    from PIL import Image

    vp = Path(vod_path)
    if not vp.is_file():
        return {"veredicto": "revisar", "razon": f"No se encontró el VOD: {vp.name}"}

    key = (api_key or os.environ.get("GEMINI_API_KEY") or "").strip()
    if not key:
        try:
            from config_utils import _leer_clave_proveedor
            key = (_leer_clave_proveedor("gemini", "GEMINI_API_KEY") or "").strip()
        except Exception:
            key = ""
    if not key:
        return {"veredicto": "revisar", "razon": "Falta GEMINI_API_KEY para consultar este tramo."}

    ini = max(0.0, float(inicio_s))
    fin = max(ini + 1.0, float(fin_s))
    dur = fin - ini
    n = max(4, min(12, int(n_frames)))
    alto = max(90, int(round(int(ancho) * 9 / 16)))
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if os.name == "nt" else 0

    frames: list[Image.Image] = []
    for i in range(n):
        t = ini + dur * (i / max(n - 1, 1))
        cmd = [
            str(ffmpeg_bin),
            "-v",
            "error",
            "-ss",
            _fmt_seg_ffmpeg(t),
            "-i",
            str(vp),
            "-frames:v",
            "1",
            "-vf",
            f"scale={int(ancho)}:{alto}",
            "-f",
            "image2pipe",
            "-vcodec",
            "mjpeg",
            "pipe:1",
        ]
        try:
            r = subprocess.run(cmd, capture_output=True, timeout=12, creationflags=flags)
            if r.returncode == 0 and r.stdout:
                with Image.open(BytesIO(r.stdout)) as im:
                    frames.append(im.convert("RGB"))
        except Exception:
            continue

    if len(frames) < 2:
        return {"veredicto": "revisar", "razon": "No se pudieron extraer frames del tramo."}

    # Armar 1 sola tira en grilla (2 filas x ceil(n/2) columnas) para ahorrar tokens y mantener legibilidad
    cols = (len(frames) + 1) // 2
    rows = 2
    tira = Image.new("RGB", (cols * int(ancho), rows * alto), (10, 12, 18))
    for idx, fr in enumerate(frames):
        cx = (idx % cols) * int(ancho)
        cy = (idx // cols) * alto
        tira.paste(fr, (cx, cy))

    buf = BytesIO()
    tira.save(buf, format="JPEG", quality=78)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")

    prompt = (
        f"Esta tira muestra {len(frames)} capturas ordenadas de un tramo de {dur:.0f}s "
        "de una partida de League of Legends que fue propuesto para CORTAR en un video largo de YouTube. "
        "Decime si es un tramo aburrido (freeze de oleada, recall, caminar sin accion, esperar respawn) "
        "o si hay accion relevante (trade, pelea, gank, objetivo, poke importante). "
        'Responde SOLO JSON valido: {"veredicto": "cortar" | "conservar", "razon": "maximo 12 palabras en español"}.'
    )
    payload = json.dumps(
        {
            "contents": [
                {
                    "parts": [
                        {"text": prompt},
                        {"inline_data": {"mime_type": "image/jpeg", "data": b64}},
                    ]
                }
            ],
            "generationConfig": {
                "temperature": 0.1,
                "maxOutputTokens": 1024,
                "responseMimeType": "application/json",
            },
        }
    ).encode("utf-8")
    import urllib.error
    try:
        from config_utils import GEMINI_MODELS as _GEMINI_MODELS
        modelos = list(dict.fromkeys([m.strip() for m in _GEMINI_MODELS if str(m).strip()]))
    except Exception:
        modelos = []
    if not modelos:
        modelos = ["gemini-3.6-flash", "gemini-3.5-flash-lite", "gemini-3.8-flash", "gemini-flash-latest"]

    ultimo_err = ""
    for modelo in modelos:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent?key={key}"
        req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=45) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            cands = data.get("candidates") if isinstance(data, dict) else None
            partes = (
                ((cands[0].get("content") or {}).get("parts") or [])
                if isinstance(cands, list) and cands and isinstance(cands[0], dict)
                else []
            )
            txt_partes = [
                str(p.get("text") or "").strip()
                for p in partes
                if isinstance(p, dict) and not p.get("thought") and str(p.get("text") or "").strip()
            ]
            txt = "\n".join(txt_partes).strip()
            if not txt:
                ultimo_err = f"Respuesta vacía/bloqueada ({modelo})"
                continue
            m = re.search(r"\{.*\}", txt, flags=re.S)
            if m:
                obj = json.loads(m.group(0))
                ver = str(obj.get("veredicto") or "revisar").strip().lower()
                if ver not in ("cortar", "conservar"):
                    ver = "revisar"
                return {"veredicto": ver, "razon": str(obj.get("razon") or "").strip()[:120]}
            return {"veredicto": "revisar", "razon": txt[:100] or "Respuesta IA no parseable."}
        except urllib.error.HTTPError as ex:
            ultimo_err = f"HTTP {ex.code} ({modelo})"
            if ex.code in (404, 429, 500, 503):
                continue
            return {"veredicto": "revisar", "razon": f"Error Gemini: {ultimo_err}"}
        except (TimeoutError, OSError) as ex:
            ultimo_err = f"Timeout ({modelo})"
            if "timed out" in str(ex).lower() or isinstance(ex, TimeoutError):
                continue
            return {"veredicto": "revisar", "razon": f"Error Gemini: {str(ex)[:90]}"}
        except Exception as ex:
            ultimo_err = f"{type(ex).__name__} ({modelo}): {str(ex)[:70]}"
            continue
    return {"veredicto": "revisar", "razon": f"Error Gemini: {ultimo_err or 'sin modelo disponible'}"}


def _fmt_capitulo_yt(segundos: float, usar_horas: bool = False) -> str:
    total = max(0, int(round(float(segundos))))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if usar_horas or h > 0:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def _etiqueta_y_prioridad_evento_yt(ev: dict) -> tuple[str, int] | None:
    """Traduce un evento de LoL a (etiqueta_capitulo, prioridad) o None si no aporta capítulo."""
    if not isinstance(ev, dict):
        return None
    nombre = str(ev.get("EventName") or ev.get("tipo") or "").strip()
    if not nombre:
        return None
    if nombre == "FirstBlood":
        return ("First Blood", 10)
    if nombre == "Ace":
        return ("ACE / Exterminio", 9)
    if nombre == "Multikill":
        ks = int(ev.get("KillStreak") or 2)
        mapa = {2: "Double Kill", 3: "Triple Kill", 4: "Quadra Kill"}
        return (mapa.get(ks, "Pentakill" if ks >= 5 else "Multikill"), 10 if ks >= 3 else 9)
    if nombre == "BaronKill":
        return ("Barón Nashor", 9)
    if nombre == "DragonKill":
        return ("Dragón", 8)
    if nombre == "HeraldKill":
        return ("Heraldo de la Grieta", 7)
    if nombre == "HordeKill":
        return ("Larvas del Vacío", 6)
    if nombre == "InhibKilled":
        return ("Inhibidor", 7)
    if nombre == "TurretKilled":
        return ("Torre destruida", 5)
    if nombre == "ChampionKill":
        return ("Pelea / Kill", 4)
    if nombre == "GameEnd":
        return ("Final de partida", 8)
    return None


def generar_capitulos_youtube(
    tramos_conservar: list[dict | tuple],
    eventos_vod_s: list[dict],
    *,
    campeon: str = "",
    rival: str = "",
    kda_str: str = "",
    min_separacion_s: float = 35.0,
    max_capitulos: int = 14,
) -> tuple[list[dict[str, Any]], str]:
    """Genera capítulos de YouTube mapeados al timeline final tras los cortes.

    Cumple las reglas oficiales de YouTube:
      - Primer capítulo siempre en 00:00.
      - Separación mínima >= 10s entre capítulos consecutivos.
      - Bloque 'Capítulos:' en la descripción cuando hay al menos 3 capítulos.
    """
    activos = _extraer_tramos_activos(tramos_conservar)
    if not activos:
        return [], ""

    dur_final = sum(fin - ini for ini, fin in activos)
    usar_horas = dur_final >= 3600.0
    sep_min = max(10.0, float(min_separacion_s))

    def _mapear_a_timeline_final(t_vod: float) -> float | None:
        acum = 0.0
        for ini, fin in activos:
            if ini - 1.5 <= t_vod <= fin + 1.5:
                offset = min(max(0.0, t_vod - ini), fin - ini)
                return acum + offset
            acum += (fin - ini)
        return None

    candidatos: list[tuple[float, int, str]] = []
    for ev in (eventos_vod_s or []):
        if not isinstance(ev, dict):
            continue
        t_raw = ev.get("vod_s")
        if t_raw is None:
            continue
        try:
            t_vod = float(t_raw)
        except (TypeError, ValueError):
            continue
        etq_prio = _etiqueta_y_prioridad_evento_yt(ev)
        if etq_prio is None:
            continue
        t_out = _mapear_a_timeline_final(t_vod)
        if t_out is None:
            continue
        # Evitar chocar con el capítulo obligatorio 00:00 (mínimo 10s después)
        if t_out < 12.0:
            continue
        etq, prio = etq_prio
        candidatos.append((t_out, prio, etq))

    candidatos.sort(key=lambda x: x[0])

    # Agrupar eventos cercanos quedando con el de mayor prioridad del cluster
    clusters: list[tuple[float, int, str]] = []
    for t_out, prio, etq in candidatos:
        if not clusters or (t_out - clusters[-1][0]) >= sep_min:
            clusters.append((t_out, prio, etq))
        else:
            prev_t, prev_p, prev_e = clusters[-1]
            if prio > prev_p:
                clusters[-1] = (max(prev_t, t_out - 4.0), prio, etq)

    # Si excede max_capitulos, priorizar los eventos más importantes preservando orden temporal
    limite_extra = max(2, int(max_capitulos) - 1)
    if len(clusters) > limite_extra:
        top_idx = set(
            idx
            for idx, _ in sorted(
                enumerate(clusters),
                key=lambda pair: (-pair[1][1], pair[1][0]),
            )[:limite_extra]
        )
        clusters = [c for i, c in enumerate(clusters) if i in top_idx]

    capitulos: list[dict[str, Any]] = [
        {"tiempo_s": 0.0, "marca": _fmt_capitulo_yt(0.0, usar_horas), "titulo": "Inicio / Fase de líneas"}
    ]
    ultimo_t = 0.0
    for t_out, _prio, etq in clusters:
        t_cap = max(ultimo_t + 10.0, max(0.0, t_out - 3.0))
        if t_cap >= dur_final - 5.0 and etq != "Final de partida":
            continue
        if t_cap - ultimo_t < 10.0:
            continue
        capitulos.append({
            "tiempo_s": round(t_cap, 1),
            "marca": _fmt_capitulo_yt(t_cap, usar_horas),
            "titulo": etq,
        })
        ultimo_t = t_cap

    # Construir descripción lista para YouTube
    partes_cab: list[str] = []
    camp_s = str(campeon or "").strip()
    riv_s = str(rival or "").strip()
    kda_s = str(kda_str or "").strip()
    if camp_s and riv_s:
        partes_cab.append(f"Gameplay completo de {camp_s} vs {riv_s}" + (f" ({kda_s})" if kda_s else "") + " en League of Legends.")
    elif camp_s:
        partes_cab.append(f"Gameplay completo de {camp_s}" + (f" ({kda_s})" if kda_s else "") + " en League of Legends.")
    else:
        partes_cab.append("Gameplay completo de League of Legends.")

    lineas_desc = ["\n".join(partes_cab)]
    if len(capitulos) >= 3:
        bloque_caps = "\n".join(f"{c['marca']} {c['titulo']}" for c in capitulos)
        lineas_desc.append(f"Capítulos:\n{bloque_caps}")

    tags_base = ["#LeagueOfLegends", "#LoL", "#Gameplay"]
    if camp_s:
        slug_c = re.sub(r"[^A-Za-z0-9]", "", camp_s)
        if slug_c:
            tags_base.insert(0, f"#{slug_c}")
    lineas_desc.append(" ".join(tags_base))
    return capitulos, "\n\n".join(lineas_desc).strip()


__all__ = [
    "analizar_actividad_tramos",
    "detectar_encoder_video_largo",
    "evaluar_tramo_dudoso_ia",
    "detectar_partidas_vod",
    "generar_capitulos_youtube",
    "generar_plan_cortes",
    "guardar_plan_cortes",
    "cargar_plan_cortes",
    "generar_filter_complex_cortes",
    "renderizar_partida_larga",
]
