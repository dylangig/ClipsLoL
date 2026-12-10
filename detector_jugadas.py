import os
import sys
import re
import json
import time
import unicodedata
from collections import deque
from datetime import datetime
from pathlib import Path

from config_utils import *
from config_utils import (
    EVENTOS_LOL_DIR as _EVENTOS_LOL_DIR_DEFAULT,
    _cargar_config_seguro,
    _leer_clave_proveedor,
    _resolver_eventos_lol_dir as _resolver_eventos_lol_dir_cfg,
)
from ia_clientes import (
    IMG_TOKENS_EST,
    _IMGS_APRENDIDO,
    _USO_PATH,
    _VENTANAS,
    _construir_proveedores_llm,
    _llm_chat,
    analizar_jugada_vision_unificada,
    extraer_json,
    refinar_ventana_teamfight_gemini,
)
from transcripcion import (
    _ajustar_inicio_a_frase as _ajustar_inicio_a_frase_transcripcion,
    _parsear_srt,
    transcribir_ventanas,
)

# Si BASE_DIR/Eventos_LoL no existe pero sí BASE_DIR.parent/Eventos_LoL (por ejemplo
# al correr desde App/ClipsLoL/), se usa automáticamente esa carpeta.
try:
    EVENTOS_LOL_DIR = _resolver_eventos_lol_dir_cfg(BASE_DIR)
except Exception:
    EVENTOS_LOL_DIR = _EVENTOS_LOL_DIR_DEFAULT


def _helper_modular(nombre: str):
    """Resuelve funciones que, tras la modularización, viven en main/transcripcion.

    Permite que obtener_cortes_cliente siga funcionando aunque se lo invoque desde
    este módulo sin depender del orden de importación."""
    fn = globals().get(nombre)
    if fn is not None:
        return fn
    for _mod in ("main", "transcripcion"):
        mod = sys.modules.get(_mod)
        if mod is None:
            try:
                mod = __import__(_mod)
            except Exception:
                continue
        fn = getattr(mod, nombre, None)
        if fn is not None:
            return fn
    return None


# Ventana de transcripción usada al cortar con registros del cliente (misma que render_graficos.py).
CORTE_VISION_ANTES_S = float(os.environ.get("CORTE_VISION_ANTES_S", "20"))
CORTE_VISION_DESPUES_S = float(os.environ.get("CORTE_VISION_DESPUES_S", "20"))


def _ajustar_inicio_a_frase(inicio: float, bloques: list[dict] | None, max_extra: float = 4.0) -> float:
    """Compatibilidad: delega a transcripcion._ajustar_inicio_a_frase."""
    mod = sys.modules.get("transcripcion")
    fn = getattr(mod, "_ajustar_inicio_a_frase", None) if mod is not None else None
    if fn is None:
        fn = _ajustar_inicio_a_frase_transcripcion
    return fn(inicio, bloques, max_extra)


def _extraer_datetime_obs(video_path: Path) -> tuple[datetime | None, str]:
    """Busca un patrón YYYY-MM-DD HH-MM-SS (o con '_' / ':') en el nombre del archivo VOD o carpeta padre."""
    candidatos = [video_path.stem, video_path.name]
    if video_path.parent and video_path.parent.name:
        candidatos.append(video_path.parent.name)
    for texto in candidatos:
        m = re.search(r"(\d{4}-\d{2}-\d{2})[ _T\-](\d{2})[-_:](\d{2})[-_:](\d{2})", str(texto))
        if m:
            fecha_str = f"{m.group(1)} {m.group(2)}:{m.group(3)}:{m.group(4)}"
            try:
                dt = datetime.strptime(fecha_str, "%Y-%m-%d %H:%M:%S")
                return dt, fecha_str
            except ValueError:
                continue
    return None, ""


def _obtener_inicio_vod_epoch(video_path: Path, duracion_total: float) -> tuple[float, str]:
    """Determina el timestamp Unix (segundos) en que arrancó la grabación/stream.

    Prioriza la fecha/hora en el nombre del archivo OBS (YYYY-MM-DD HH-MM-SS) antes de st_mtime
    para evitar desfasajes si el archivo fue copiado o movido."""
    video_path = Path(video_path)
    dt_obs, fecha_str = _extraer_datetime_obs(video_path)
    if dt_obs is not None:
        return dt_obs.timestamp(), f"nombre OBS ({fecha_str})"

    info_json = video_path.with_suffix(".info.json")
    if info_json.exists():
        try:
            meta = json.loads(info_json.read_text(encoding="utf-8"))
            ts = meta.get("timestamp") or meta.get("release_timestamp")
            if ts:
                return float(ts), "metadata de Twitch (.info.json)"
        except Exception:
            pass

    mtime = video_path.stat().st_mtime
    return max(0.0, mtime - float(duracion_total or 0.0)), "fecha de archivo (mtime - duración)"


PRE_ROLL_INICIO_PELEA = 14.0
POST_ROLL_SOLOKILL = 8.0


def _es_grupo_teamfight(grupo: list[dict]) -> bool:
    """True si el cluster corresponde a una teamfight, multikill, objetivo disputado o pelea extendida."""
    if not grupo:
        return False
    if len(grupo) >= 2:
        return True
    ev = grupo[0]
    etiq = str(ev.get("etiqueta") or "").lower()
    if any(k in etiq for k in ("double", "triple", "quadra", "penta", "ace", "exterminio", "baron", "drag", "heraldo", "robo")):
        return True
    if int(ev.get("asistentes") or 0) >= 1 or int(ev.get("enemigos") or 0) >= 2:
        return True
    return False


def _plantillas_fallback_jugada(corte: dict, idx: int = 0) -> dict:
    """Genera titulo_corto, descripcion y 3 ganchos locales variados cuando no hay API key o falla la red."""
    champ = str(corte.get("champion") or corte.get("campeon") or "Campeón").strip()
    evento = corte.get("evento") or {}
    etiqueta = str(evento.get("etiqueta") or corte.get("tipo_evento") or "Jugada").strip()
    etiq_l = etiqueta.lower()
    minuto = formato_tiempo(evento.get("game_sec") or 0)
    victimas = [v for v in (corte.get("victimas") or []) if v]
    asistentes = int(corte.get("asistencias_count") or 0)
    rival = victimas[0] if victimas else ""
    es_tf = bool(corte.get("es_teamfight"))

    if "penta" in etiq_l:
        variantes_titulo = [
            f"Pentakill bestial con {champ}",
            f"1v5 historico con {champ}",
            f"Barrida completa con {champ}",
        ]
        desc = (
            f"Pentakill completa con {champ} al minuto {minuto}"
            + (f" empezando sobre {rival}." if rival else " barriendo toda la pelea.")
        )
        ganchos = [
            f"Pentakill limpia con {champ}",
            f"No quedó nadie en pie ({champ})",
            f"¿Cuánto le ponés a esta Penta?",
        ]
    elif any(k in etiq_l for k in ("quadra", "triple", "double")):
        tag_mk = "Quadra" if "quadra" in etiq_l else ("Triple" if "triple" in etiq_l else "Doble")
        cant_v = max(2, len(victimas))
        variantes_titulo = [
            f"1v{cant_v} imposible con {champ}" if asistentes == 0 else f"{tag_mk} clave con {champ}",
            f"{tag_mk} al limite con {champ}" + (f" vs {rival}" if rival else ""),
            f"Dando vuelta la pelea con {champ}",
            f"Outplay multiple con {champ}",
        ]
        rivales_txt = f" contra {', '.join(victimas[:3])}" if victimas else ""
        desc = f"{etiqueta} con {champ}{rivales_txt} al minuto {minuto}, definiendo el cruce sin regalar nada."
        ganchos = [
            f"{etiqueta} al límite con {champ}",
            f"1v{cant_v} con {champ} sin titubear" if asistentes == 0 else f"Pelea rota con {champ}",
            f"Mirá cómo cierra esta pelea {champ}",
        ]
    elif "robo" in etiq_l or any(k in etiq_l for k in ("baron", "drag", "heraldo")):
        variantes_titulo = [
            f"{etiqueta} epico con {champ}",
            f"Pelea en el pit con {champ}",
            f"Objetivo clave asegurado con {champ}",
        ]
        desc = f"{etiqueta} disputado con {champ} al minuto {minuto} en pleno choque por el objetivo."
        ganchos = [
            f"{etiqueta} en el momento justo",
            f"Caos total en el pit con {champ}",
            f"Ese objetivo cambió la partida",
        ]
    elif es_tf:
        variantes_titulo = [
            f"Teamfight caotica con {champ}" + (f" vs {rival}" if rival else ""),
            f"Cruce extendido con {champ}",
            f"Pelea de equipo ganada con {champ}",
            f"Entrando justo a tiempo con {champ}",
        ]
        rivales_txt = f" bajando a {', '.join(victimas[:2])}" if victimas else ""
        desc = f"Pelea extendida con {champ}{rivales_txt} al minuto {minuto}, aguantando el foco hasta limpiar el cruce."
        ganchos = [
            f"Teamfight al límite con {champ}",
            f"Posicionamiento clave con {champ}",
            f"Así se pelea un cruce con {champ}",
        ]
    else:
        variantes_titulo = [
            f"Solokill limpia con {champ}" + (f" vs {rival}" if rival else ""),
            f"Outplay en linea con {champ}" + (f" contra {rival}" if rival else ""),
            f"Duelo 1v1 ganado con {champ}",
            f"Castigando el error con {champ}" + (f" vs {rival}" if rival else ""),
            f"Mano a mano letal con {champ}",
        ]
        contra_txt = f" contra {rival}" if rival else " en el mano a mano"
        desc = f"Duelo directo con {champ}{contra_txt} al minuto {minuto}, aprovechando la ventana exacta para llevárselo."
        ganchos = [
            f"1v1 quirúrgico con {champ}" + (f" vs {rival}" if rival else ""),
            f"No respetó el daño de {champ}",
            f"Solokill al límite en línea",
        ]

    elegido = variantes_titulo[idx % len(variantes_titulo)]
    return {
        "titulo_corto": elegido[:55].strip(),
        "descripcion": desc.strip(),
        "ganchos": [g[:48].strip() for g in ganchos[:3]],
    }


def _agrupar_eventos_riot(eventos: list[dict], fuente: str = "Eventos_LoL", bloques: list[dict] | None = None, srt_path=None) -> list[dict]:
    """Agrupa eventos cercanos de una misma pelea (ej. 3 kills en 18s -> 1 solo clip)."""
    if srt_path is not None and bloques is None:
        try:
            p = Path(srt_path)
            if p.exists():
                bloques = _parsear_srt(p.read_text(encoding="utf-8-sig"))
        except Exception:
            bloques = None
    if not eventos:
        return []
    ordenados = sorted(eventos, key=lambda e: e["vod_sec"])
    grupos: list[list[dict]] = [[ordenados[0]]]

    for ev in ordenados[1:]:
        ultimo_ev = grupos[-1][-1]
        if ev["vod_sec"] - ultimo_ev["vod_sec"] <= AGRUPAR_VENTANA:
            grupos[-1].append(ev)
        else:
            grupos.append([ev])

    try:
        cfg = _cargar_config_seguro()
    except Exception:
        cfg = {}
    pre_tf = float((cfg or {}).get("pre_roll_teamfight") or PRE_ROLL_TEAMFIGHT)
    post_tf = float((cfg or {}).get("post_roll_teamfight") or POST_ROLL_TEAMFIGHT)
    tope_tf = float((cfg or {}).get("duracion_max_teamfight") or DURACION_MAX_TEAMFIGHT)

    cortes: list[dict] = []
    for idx, grupo in enumerate(grupos):
        primer_evento = min(float(e["vod_sec"]) for e in grupo)
        ultimo_evento = max(float(e["vod_sec"]) for e in grupo)
        es_tf = _es_grupo_teamfight(grupo)
        if es_tf:
            # Ventana elástica para teamfights / multikills / peleas extendidas: 20 s pre, 10 s post, hasta 70 s.
            inicio = max(0.0, primer_evento - pre_tf)
            inicio = _ajustar_inicio_a_frase(inicio, bloques, 4.0)
            fin = max(ultimo_evento + post_tf, primer_evento + 8.0)
            if fin - inicio > tope_tf:
                inicio = max(0.0, fin - tope_tf)
            tope_clip = tope_tf
        else:
            # Solokill aislada: ventana contenida (28-35 s).
            inicio = max(0.0, primer_evento - PRE_ROLL_INICIO_PELEA)
            inicio = _ajustar_inicio_a_frase(inicio, bloques, 4.0)
            fin = max(ultimo_evento + POST_ROLL_SOLOKILL, primer_evento + 6.0)
            tope_clip = DURACION_TOPE_SOLOKILL
            if fin - inicio > tope_clip:
                inicio = max(0.0, fin - tope_clip)

        mejor = max(grupo, key=lambda e: (e["prioridad"], e["score"]))
        champion = mejor["champion"]
        minuto_partida = formato_tiempo(mejor["game_sec"])
        resumen_eventos = " + ".join(dict.fromkeys(e["etiqueta"] for e in grupo))
        victimas = list(dict.fromkeys(
            str(e.get("victima_campeon") or e.get("victima") or "").strip()
            for e in grupo
            if str(e.get("victima_campeon") or e.get("victima") or "").strip()
        ))
        asistentes_nombres = list(dict.fromkeys(
            a for e in grupo for a in (e.get("asistentes_lista") or []) if a
        ))
        asistencias_count = max([int(e.get("asistentes") or 0) for e in grupo] + [len(asistentes_nombres)])

        # Bono por desventaja numérica (1vX) en multikills sin asistencia aliada.
        for e in grupo:
            etiq_l = str(e.get("etiqueta") or "").lower()
            if "kill" in etiq_l and any(k in etiq_l for k in ("double", "triple", "quadra", "penta")):
                aliados = int(e.get("aliados") or e.get("asistentes") or 0)
                enemigos = int(e.get("enemigos") or 0)
                if aliados == 0 and enemigos >= 2:
                    bonus = 1.2 if enemigos == 2 else (2.0 if enemigos == 3 else 2.5)
                    cap = 9.5 if "double" in etiq_l else 10.0
                    e["score"] = min(cap, float(e.get("score") or 0.0) + bonus)
        score_max = max(e["score"] for e in grupo)
        # Objetivo épico en teamfight: no inflar artificialmente a 9.0 (Vision V3 evalúa la jugada real).
        objetivos = [e for e in grupo if any(x in str(e.get("etiqueta") or "").lower()
                                            for x in ("baron", "dragón", "dragon", "heraldo", "horda"))]
        kills_grupo = [e for e in grupo if "kill" in str(e.get("etiqueta") or "").lower()]
        if objetivos and len(kills_grupo) >= 2:
            score_max = max(score_max, 7.5)

        corte_item = {
            "inicio": round(inicio, 3),
            "fin": round(fin, 3),
            "t_start": round(inicio, 3),
            "margen_aplicado": True,
            "ya_tiene_margen": True,
            "es_teamfight": es_tf,
            "tope_duracion": tope_clip,
            "ultimo_evento_clave": round(ultimo_evento, 3),
            "score": score_max,
            "champion": champion,
            "campeon": champion,
            "tipo_evento": resumen_eventos or mejor["etiqueta"],
            "victimas": victimas,
            "asistentes_lista": asistentes_nombres,
            "asistencias_count": asistencias_count,
            "minuto_partida": minuto_partida,
            "game_id": str(mejor.get("game_id") or mejor.get("match_id") or "").strip(),
            "match_id": str(mejor.get("match_id") or mejor.get("game_id") or "").strip(),
            "momentos": sorted(set(round(float(e["vod_sec"]), 2) for e in grupo)),
            "evento": {
                "etiqueta": mejor["etiqueta"],
                "resumen": resumen_eventos,
                "game_sec": round(float(mejor["game_sec"]), 3),
                "vod_sec": round(float(mejor["vod_sec"]), 3),
                "victimas": victimas,
                "asistencias": asistencias_count,
            },
        }
        fb = _plantillas_fallback_jugada(corte_item, idx)
        corte_item["titulo_corto"] = fb["titulo_corto"]
        corte_item["titulo"] = fb["titulo_corto"]
        corte_item["descripcion"] = fb["descripcion"]
        corte_item["razon"] = fb["descripcion"]
        corte_item["ganchos"] = fb["ganchos"]
        cortes.append(corte_item)
    return cortes


# Palabras que debe contener el título para que "nombre" la jugada real (sin acentos, en minúsculas).
_PALABRAS_JUGADA = {
    "Solokill": ("solo", "kill", "mata", "mato", "elimin", "baja", "1v1", "mate", "maté", "no respeto", "no respetó", "outplay"),
    "Kill": ("kill", "mata", "mato", "elimin", "baja"),
    "Double Kill": ("doble", "double", "2 kills", "dos ", "dos", "2v1"),
    "Triple Kill": ("triple", "3 kills", "tres ", "tres", "1v3"),
    "Quadra Kill": ("quadra", "cuadruple", "4 kills", "cuatro"),
    "PENTAKILL": ("penta", "5 kills", "cinco"),
    "Exterminio (ACE)": ("ace", "exterminio"),
    "Baron Nashor": ("baron", "nashor"),
    "Dragon": ("dragon",),
    "Heraldo": ("heraldo",),
}


def _sin_acentos(texto: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFD", texto) if unicodedata.category(ch) != "Mn")


def _titulo_nombra_la_jugada(titulo: str, etiqueta: str) -> bool:
    """True si el título menciona la jugada real (Pentakill, Barón, Dragón, Robo...). Etiquetas desconocidas pasan."""
    t = _sin_acentos(titulo.lower())
    if etiqueta.startswith("Robo de "):
        objeto = _sin_acentos(etiqueta[len("Robo de "):])
        palabras = _PALABRAS_JUGADA.get(etiqueta[len("Robo de "):]) or _PALABRAS_JUGADA.get(objeto.title()) or (objeto.lower(),)
        return "rob" in t and any(_sin_acentos(p.lower()) in t for p in palabras)
    clave = next((k for k in _PALABRAS_JUGADA if _sin_acentos(k.lower()) == _sin_acentos(etiqueta.lower())), None)
    return True if clave is None else any(_sin_acentos(p.lower()) in t for p in _PALABRAS_JUGADA[clave])


def _hay_api_key_ia_configurada() -> bool:
    """True si existe al menos un proveedor LLM configurado en App/config.json o .env."""
    try:
        provs, _ = _construir_proveedores_llm()
        if provs:
            return True
    except Exception:
        pass
    try:
        cfg = _cargar_config_seguro()
        if isinstance(cfg, dict) and isinstance(cfg.get("proveedores"), dict):
            for k, v in cfg["proveedores"].items():
                if k != "cloudflare_account" and str(v or "").strip():
                    return True
    except Exception:
        pass
    return False


def enriquecer_jugadas_con_ia(cortes: list[dict], srt_path: Path | None = None,
                              bloques: list[dict] | None = None) -> list[dict]:
    """Enriquece en lote las jugadas detectadas desde Eventos_LoL con el LLM activo.

    Envía campeón, tipo de evento, víctimas/asistencias, minuto de partida y fragmento de voz (.srt si existe),
    y obtiene para cada clip:
      - `titulo_corto`: título atractivo y distinto en español rioplatense.
      - `descripcion`: 1 o 2 oraciones naturales describiendo la jugada concreta (sin 'Detectado por...').
      - `ganchos`: 3 opciones cortas específicas para los botones de Galería.
    Si no hay API key o falla la red, aplica plantillas locales variadas."""
    if not cortes:
        return cortes

    # Asegurar siempre el fallback variado de base (sin texto fijo "Detectado por el cliente de LoL...").
    for idx, c in enumerate(cortes):
        fb = _plantillas_fallback_jugada(c, idx)
        if not c.get("titulo_corto") or "Detectado por" in str(c.get("razon") or ""):
            c["titulo_corto"] = c.get("titulo_corto") or fb["titulo_corto"]
            c["titulo"] = c["titulo_corto"]
        if not c.get("descripcion") or str(c.get("descripcion") or "").startswith("Detectado por"):
            c["descripcion"] = fb["descripcion"]
        if not c.get("razon") or str(c.get("razon") or "").startswith("Detectado por"):
            c["razon"] = c["descripcion"]
        if not isinstance(c.get("ganchos"), list) or len(c.get("ganchos") or []) < 3:
            c["ganchos"] = fb["ganchos"]

    if not ENRIQUECER_CON_IA or not _hay_api_key_ia_configurada():
        return cortes

    if bloques is None and srt_path is not None:
        try:
            p_srt = Path(srt_path)
            if p_srt.exists():
                bloques = _parsear_srt(p_srt.read_text(encoding="utf-8-sig"))
        except Exception:
            bloques = None

    resumen_jugadas = []
    for idx, c in enumerate(cortes):
        momentos_ev = c.get("momentos") or [c.get("inicio", 0.0), c.get("fin", 0.0)]
        v_ini = max(0.0, float(c.get("inicio", min(momentos_ev))))
        v_fin = float(c.get("fin", max(momentos_ev)))
        dialogo = ""
        if bloques:
            dialogo = " ".join(
                b["texto"].replace("\n", " ")
                for b in bloques
                if b["inicio"] < v_fin and b["fin"] > v_ini
            ).strip()
        evento = c.get("evento") or {}
        minuto_ev = evento.get("game_sec")
        resumen_jugadas.append({
            "id": idx,
            "campeon": c.get("champion") or c.get("campeon") or "",
            "tipo_evento": evento.get("resumen") or evento.get("etiqueta") or c.get("tipo_evento") or "",
            "victimas": c.get("victimas") or evento.get("victimas") or [],
            "asistencias": int(c.get("asistencias_count") or evento.get("asistencias") or 0),
            "es_teamfight": bool(c.get("es_teamfight")),
            "minuto_partida": formato_tiempo(minuto_ev) if minuto_ev is not None else (c.get("minuto_partida") or "?"),
            "voz_transcripcion": dialogo[:380] if dialogo else "(sin diálogo)",
        })

    prompt = (
        "Sos un editor de TikTok/Shorts de League of Legends (streamer elo Master/Challenger LAS, español rioplatense natural).\n"
        "Recibís una lista de jugadas reales detectadas por el cliente de LoL. Para CADA jugada devolvé:\n"
        "- `titulo_corto`: título corto, literal y directo (máx 50 chars), sin clichés de IA "
        "(ej. 'zaahen vs malphite', 'ulteo con wukong a 4 personas', '1v2 en top contra jax'). "
        "PROHIBIDO repetir estructura ni usar palabras vacías como 'épico', 'bestial', 'increíble', 'esto se descontroló'.\n"
        "- `descripcion`: 1 oración natural contando la jugada concreta (campeón, rivales si figuran, momento). "
        "NUNCA uses 'Detectado por el cliente de LoL'.\n"
        "- `ganchos`: lista de exactamente 3 opciones cortas (máx 34 chars c/u, sin emojis, sin hashtags) en tono natural.\n\n"
        "Reglas:\n"
        "- No inventes campeones rivales ni pentakills que no estén en los datos.\n"
        "- Usá la transcripción de voz solo como contexto si suma.\n"
        "- Devolvé ÚNICAMENTE un array JSON válido con todos los `id`:\n"
        '[{"id": 0, "titulo_corto": "...", "descripcion": "...", "ganchos": ["...", "...", "..."]}]\n\n'
        f"Jugadas:\n{json.dumps(resumen_jugadas, ensure_ascii=False)}"
    )

    try:
        texto, fuente = _llm_chat(prompt, temperature=0.45, timeout=75.0, etiqueta="metadata IA")
    except Exception as e:
        print(f"⚠️ Falló llamada IA de metadata ({e}); usando plantillas locales variadas.")
        return cortes

    datos = extraer_json(texto or "")
    if not isinstance(datos, list):
        return cortes

    por_id = {
        int(d["id"]): d
        for d in datos
        if isinstance(d, dict) and "id" in d and str(d["id"]).lstrip("-").isdigit()
    }
    aplicados = 0
    titulos_vistos: set[str] = set()
    for idx, c in enumerate(cortes):
        item = por_id.get(idx)
        if not isinstance(item, dict):
            continue
        t_corto = str(item.get("titulo_corto") or item.get("titulo") or "").strip().strip('"\'')
        t_corto = re.sub(r"#\S+", "", t_corto).strip()
        desc = str(item.get("descripcion") or "").strip()
        ganchos_raw = item.get("ganchos")
        if t_corto and t_corto.lower() not in titulos_vistos:
            titulos_vistos.add(t_corto.lower())
            c["titulo_corto"] = t_corto[:55].strip()
            c["titulo"] = c["titulo_corto"]
        if desc and not desc.lower().startswith("detectado por"):
            c["descripcion"] = desc[:280].strip()
            c["razon"] = c["descripcion"]
        if isinstance(ganchos_raw, list):
            limpios = []
            for g in ganchos_raw:
                gs = re.sub(r"#\S+", "", str(g or "")).strip().strip('"\'')
                if gs and gs not in limpios:
                    limpios.append(gs[:50].strip())
            if limpios:
                while len(limpios) < 3:
                    for fb_g in _plantillas_fallback_jugada(c, idx)["ganchos"]:
                        if fb_g not in limpios:
                            limpios.append(fb_g)
                            if len(limpios) >= 3:
                                break
                    break
                c["ganchos"] = limpios[:3]
        aplicados += 1

    if aplicados:
        print(f"✨ Metadata enriquecida con IA ({fuente}) para {aplicados}/{len(cortes)} clip(s).")
    return cortes


def _enriquecer_titulos_riot_con_ia(cortes: list[dict], srt_path: Path | None = None) -> list[dict]:
    """Compatibilidad: redirige al enriquecedor completo de títulos, descripción y ganchos."""
    return enriquecer_jugadas_con_ia(cortes, srt_path=srt_path)


# ==================================================================
# REGISTROS DEL CLIENTE DE LOL (lol_logger.py): jugadas exactas SIN API key de Riot
# ==================================================================

def _nombre_base(nombre) -> str:
    """'Nombre#TAG' -> 'nombre' (el cliente a veces devuelve el Riot ID completo y a veces solo el nombre)."""
    return str(nombre or "").split("#")[0].strip().lower()


def _cargar_partidas_cliente(inicio_epoch: float, fin_epoch: float) -> list[dict]:
    """Lee los registros de Eventos_LoL cuyas partidas se superponen con la ventana de tiempo del VOD."""
    partidas: list[dict] = []
    carpeta_eventos = Path(EVENTOS_LOL_DIR)
    if not carpeta_eventos.exists():
        return partidas
    for ruta in sorted(carpeta_eventos.glob("partida_*.jsonl")):
        meta, eventos = None, []
        try:
            for linea in ruta.read_text(encoding="utf-8").splitlines():
                linea = linea.strip()
                if not linea:
                    continue
                try:
                    d = json.loads(linea)
                except (ValueError, json.JSONDecodeError):
                    continue
                if not isinstance(d, dict):
                    continue
                if d.get("tipo") == "meta":
                    if meta is None:
                        meta = dict(d)
                    else:
                        # Fusionar meta posterior (ej. reintento tras pantalla de carga) sin perder inicio_epoch ni jugadores.
                        merged = dict(meta)
                        for k, v in d.items():
                            if k == "inicio_epoch" and merged.get("inicio_epoch"):
                                continue
                            if v:
                                merged[k] = v
                        meta = merged
                elif d.get("tipo") == "evento" and isinstance(d.get("ev"), dict):
                    eventos.append(d)
        except (OSError, UnicodeError, ValueError):
            continue
        if not meta:
            continue
        ini_p = float(meta.get("inicio_epoch") or 0)
        ultimo = max((float(e.get("epoch") or 0) for e in eventos), default=ini_p)
        if ultimo < inicio_epoch - 60 or ini_p > fin_epoch + 60:
            continue
        # Cada archivo .jsonl es una partida: su nombre identifica el game_id.
        partidas.append({"ruta": ruta, "game_id": ruta.stem, "meta": meta, "eventos": eventos})
    return partidas


def hay_partidas_eventos_lol_para_vod(video_path: Path, duracion_total: float) -> bool:
    """True si lol_logger.py registró partidas de Eventos_LoL dentro de la ventana del VOD."""
    try:
        carpeta_eventos = Path(EVENTOS_LOL_DIR)
        if not carpeta_eventos.is_dir():
            return False
        vod_start, _fuente = _obtener_inicio_vod_epoch(Path(video_path), float(duracion_total))
        partidas = _cargar_partidas_cliente(vod_start, vod_start + float(duracion_total))
        return bool(partidas)
    except Exception:
        return False


def _rms_zscore_at(rms, t: float):
    if not rms:
        return None
    try:
        idx = int(round(float(t)))
        if idx < 0 or idx >= len(rms):
            return None
        vals = [float(x) for x in rms]
        media = sum(vals) / len(vals)
        var = sum((x - media) ** 2 for x in vals) / max(1, len(vals))
        std = var ** 0.5
        if std <= 1e-9:
            return 0.0
        return (vals[idx] - media) / std
    except Exception:
        return None


def _resolver_aliases_jugador(meta: dict, cfg: dict | None = None) -> set[str]:
    """Devuelve todos los alias normalizados del jugador (Riot ID, summonerName y respaldo desde config.json).

    Evita que `Eventos tuyos detectados: 0` ocurra cuando:
    - `activeplayername` falló en pantalla de carga y `meta['jugador']` quedó vacío, o
    - `activeplayername` devolvió `RiotID#TAG` pero `KillerName` en los eventos usa `summonerName` (o viceversa).
    """
    aliases: set[str] = set()
    yo_meta = _nombre_base((meta or {}).get("jugador"))
    if yo_meta:
        aliases.add(yo_meta)

    # Respaldo con el Riot ID / nombre configurado en App/config.json si falta en meta (o para ampliar alias).
    if cfg is None:
        try:
            cfg = _cargar_config_seguro()
        except Exception:
            cfg = {}
    if isinstance(cfg, dict):
        for clave in ("riot_id", "riotId", "nombre_invocador", "summoner_name", "jugador", "lol_riot_id"):
            val = _nombre_base(cfg.get(clave))
            if val and not aliases:
                aliases.add(val)

    # Expandir con todos los nombres del mismo jugador registrados en playerlist (riotId, riotIdGameName, summonerName).
    for j in (meta or {}).get("jugadores") or []:
        nombres_j = {_nombre_base(n) for n in (j.get("nombres") or []) if _nombre_base(n)}
        if aliases and (aliases & nombres_j):
            aliases |= nombres_j
            break
    return aliases


def _extraer_eventos_cliente(partida: dict, vod_start: float, duracion_total: float, rms=None) -> list[dict]:
    """Convierte los eventos del cliente (solo los TUYOS) al mismo formato que usa la ruta de la API de Riot."""
    meta = partida["meta"]
    aliases_yo = _resolver_aliases_jugador(meta)
    _ruta_partida = partida.get("ruta")
    # game_id = nombre del archivo partida_*.jsonl (una partida por archivo).
    game_id = str(partida.get("game_id") or "").strip()
    if not game_id and _ruta_partida is not None:
        try:
            game_id = Path(_ruta_partida).stem
        except Exception:
            game_id = str(_ruta_partida)
    if not game_id:
        game_id = str(meta.get("inicio_epoch") or "").strip()
    campeon = str(meta.get("campeon") or "").strip()
    if not campeon and aliases_yo:
        for j in meta.get("jugadores") or []:
            nombres_j = {_nombre_base(n) for n in (j.get("nombres") or [])}
            if (aliases_yo & nombres_j) and j.get("campeon"):
                campeon = j["campeon"]
                break
    if not campeon:
        campeon = "Campeón"

    # Mapa de nombre_base -> campeón para identificar qué campeón rival fue eliminado.
    campeon_por_jugador: dict[str, str] = {}
    for j in meta.get("jugadores") or []:
        c_j = str(j.get("campeon") or "").strip()
        if not c_j:
            continue
        for nb in (j.get("nombres") or []):
            nb_clean = _nombre_base(nb)
            if nb_clean:
                campeon_por_jugador[nb_clean] = c_j

    mapa_multi = {2: ("Double Kill", 8.0, 3), 3: ("Triple Kill", 9.0, 4),
                  4: ("Quadra Kill", 10.0, 5), 5: ("PENTAKILL", 10.0, 6)}
    nombres_obj = {"BaronKill": ("Baron Nashor", 5.0), "DragonKill": ("Dragón", 5.0),
                   "HeraldKill": ("Heraldo", 5.0), "HordeKill": ("Horda", 5.0)}

    # Tiempos de TODAS las kills (propias/aliadas/enemigas) para filtrar objetivos hechos solos.
    todos_kills_times = []
    for _it in (partida.get("eventos") or []):
        _ev = _it.get("ev") if isinstance(_it, dict) else None
        if not isinstance(_ev, dict):
            continue
        if _ev.get("EventName") in ("ChampionKill", "Multikill"):
            try:
                todos_kills_times.append(float(_it.get("epoch") or 0) - vod_start)
            except (TypeError, ValueError):
                pass

    resultado: list[dict] = []
    for item in partida["eventos"]:
        ev = item["ev"]
        tipo = ev.get("EventName")
        vod_sec = float(item.get("epoch") or 0) - vod_start
        if vod_sec < 0 or vod_sec > duracion_total:
            continue
        tiempo_partida = ev.get("EventTime") if ev.get("EventTime") is not None else item.get("game_time")
        base = {"vod_sec": vod_sec, "game_sec": float(tiempo_partida or 0), "champion": campeon,
                "campeon": campeon, "campeon_fuente": "logger",
                "game_id": game_id, "match_id": game_id}
        asesino = _nombre_base(ev.get("KillerName"))

        if tipo == "ChampionKill" and aliases_yo and asesino in aliases_yo:
            assisters_raw = ev.get("Assisters") or []
            es_solo = not assisters_raw
            victima_raw = str(ev.get("VictimName") or "").strip()
            victima_nb = _nombre_base(victima_raw)
            victima_champ = campeon_por_jugador.get(victima_nb) or victima_raw
            asistentes_champs = [
                campeon_por_jugador.get(_nombre_base(a)) or str(a)
                for a in assisters_raw if str(a or "").strip()
            ]
            resultado.append({
                **base,
                "etiqueta": "Solokill" if es_solo else "Kill",
                "prioridad": 2 if es_solo else 1,
                "score": 7.8 if es_solo else 7.0,
                "victima": victima_raw,
                "victima_campeon": victima_champ,
                "asistentes": len(assisters_raw),
                "asistentes_lista": asistentes_champs,
            })
        elif tipo == "Multikill" and aliases_yo and asesino in aliases_yo:
            try:
                racha = int(ev.get("KillStreak") or 0)
            except (TypeError, ValueError):
                racha = 0
            if racha in mapa_multi:
                etiqueta, score, prio = mapa_multi[racha]
                resultado.append({**base, "etiqueta": etiqueta, "prioridad": prio, "score": score,
                                  "aliados": 0, "enemigos": racha, "asistentes": 0})
        elif tipo == "Ace" and aliases_yo and _nombre_base(ev.get("Acer")) in aliases_yo:
            resultado.append({**base, "etiqueta": "Exterminio (ACE)", "prioridad": 3, "score": 8.5})
        elif tipo in nombres_obj and aliases_yo and asesino in aliases_yo:
            nombre, score = nombres_obj[tipo]
            stolen = str(ev.get("Stolen")).strip().lower() == "true"
            # Descarte estricto de objetivos hechos solos sin pelea.
            if not stolen:
                tiene_pelea = any(abs(kt - vod_sec) <= 18.0 for kt in todos_kills_times if kt != vod_sec)
                z = _rms_zscore_at(rms, vod_sec)
                if not tiene_pelea and not (z is not None and z >= 2.0):
                    continue
            if stolen:
                resultado.append({**base, "etiqueta": f"Robo de {nombre}", "prioridad": 4,
                                  "score": 9.0, "stolen": True,
                                  "asistentes": len(ev.get("Assisters") or [])})
            else:
                resultado.append({**base, "etiqueta": nombre, "prioridad": 2, "score": score,
                                  "stolen": False,
                                  "asistentes": len(ev.get("Assisters") or [])})
    return resultado


_CAMPOS_METADATOS_LOGGER = (
    "game_id", "match_id", "champion", "campeon",
    "es_teamfight", "tope_duracion", "ya_tiene_margen", "margen_aplicado",
    "ultimo_evento_clave", "momentos", "evento", "tipo_evento",
    "victimas", "asistentes_lista", "asistencias_count", "minuto_partida",
    "titulo_corto", "descripcion", "ganchos", "gancho_overlay", "texto_portada",
    "cta_overlay", "cta", "score_vision", "refinado_vision",
)


def _fijar_metadatos_logger(cortes: list[dict], origen: list[dict]) -> list[dict]:
    """Reinyecta game_id/champion/campeon_fuente que normalizar o la visión puedan descartar.

    Cada corte queda etiquetado con la partida (.jsonl) de la que salió, así el exportador
    arma '<Campeón> Game 1 <DD-MM>', '<Campeón> Game 2 <DD-MM>', etc."""
    if not cortes:
        return cortes
    origen = [c for c in (origen or []) if isinstance(c, dict)]
    por_tiempos: dict = {}
    for c in origen:
        try:
            clave = (round(float(c.get("inicio") or 0), 2), round(float(c.get("fin") or 0), 2))
        except (TypeError, ValueError):
            continue
        por_tiempos.setdefault(clave, c)
    gids = {str(c.get("game_id") or "") for c in origen if c.get("game_id")}
    for c in cortes:
        if not isinstance(c, dict):
            continue
        src = None
        try:
            clave = (round(float(c.get("inicio") or 0), 2), round(float(c.get("fin") or 0), 2))
            src = por_tiempos.get(clave)
        except (TypeError, ValueError):
            src = None
        if src is None and len(gids) == 1 and origen:
            src = origen[0]
        if src is None and origen:
            try:
                ini = float(c.get("inicio") or 0)
            except (TypeError, ValueError):
                ini = 0.0
            cerca = min(origen, key=lambda o: abs(float(o.get("inicio") or 0) - ini))
            if abs(float(cerca.get("inicio") or 0) - ini) <= 5.0:
                src = cerca
        if src is not None:
            for _k in _CAMPOS_METADATOS_LOGGER:
                if src.get(_k):
                    c[_k] = src[_k]
        c["game_id"] = str(c.get("game_id") or "")
        c["match_id"] = str(c.get("match_id") or c.get("game_id") or "")
        c["champion"] = c.get("champion") or c.get("campeon") or "Campeón"
        c["campeon"] = c.get("campeon") or c["champion"]
        c["campeon_fuente"] = "logger"
    return cortes


def obtener_cortes_cliente(video_path: Path, duracion_total: float,
                           srt_path: Path | None = None) -> tuple[list | None, Path | None]:
    """Jugadas exactas a partir de los registros de lol_logger.py (sin API key). Devuelve (cortes, srt).
    cortes=None -> no hay registros para este VOD (se usan los otros métodos)."""
    carpeta_eventos = Path(EVENTOS_LOL_DIR)
    if not USAR_CLIENTE_LOL or not carpeta_eventos.exists():
        return None, srt_path

    vod_start, fuente_hora = _obtener_inicio_vod_epoch(video_path, duracion_total)
    partidas = _cargar_partidas_cliente(vod_start, vod_start + duracion_total)
    if not partidas:
        print("ℹ️ No hay registros del cliente de LoL (lol_logger.py) para este VOD.")
        return None, srt_path
    inicio_fmt = datetime.fromtimestamp(vod_start).strftime("%Y-%m-%d %H:%M:%S")
    print(f"🎮 Registros del cliente de LoL: {len(partidas)} partida(s) dentro del VOD "
          f"[inicio del VOD {inicio_fmt}, según {fuente_hora}].")
    if "mtime" in fuente_hora:
        print("⚠️ La hora de inicio del VOD es aproximada (fecha del archivo): los cortes pueden desfasarse. "
              "Usá grabaciones de OBS con la fecha en el nombre o VODs bajados con su .info.json.")

    eventos: list[dict] = []
    for p in partidas:
        eventos += _extraer_eventos_cliente(p, vod_start, duracion_total)
    unicos: dict = {}
    for e in eventos:
        # El game_id entra en la clave: no se mezclan eventos de partidas distintas.
        clave = (str(e.get("game_id") or ""), e["etiqueta"], round(e["vod_sec"] / 2.0))
        unicos.setdefault(clave, e)
    eventos = list(unicos.values())
    print(f"⚔️ Eventos tuyos detectados (kills, multikills, objetivos): {len(eventos)}")
    if not eventos:
        # Diagnóstico útil para detectar rápido por qué dio 0 (nombre vacío, alias distinto o desfasaje de reloj).
        total_kills_archivo = 0
        kills_en_ventana = 0
        asesinos_muestra: list[str] = []
        aliases_buscados: set[str] = set()
        for p in partidas:
            aliases_buscados |= _resolver_aliases_jugador(p.get("meta") or {})
            for item in p.get("eventos") or []:
                ev = item.get("ev") if isinstance(item, dict) else None
                if not isinstance(ev, dict) or ev.get("EventName") != "ChampionKill":
                    continue
                total_kills_archivo += 1
                v_sec = float(item.get("epoch") or 0) - vod_start
                if 0 <= v_sec <= duracion_total:
                    kills_en_ventana += 1
                    kn = str(ev.get("KillerName") or "").strip()
                    if kn and kn not in asesinos_muestra and len(asesinos_muestra) < 5:
                        asesinos_muestra.append(kn)
        if not aliases_buscados:
            print("⚠️ Diagnóstico: el registro .jsonl no tiene identificado tu Riot ID y tampoco está configurado en config.json.")
        elif total_kills_archivo > 0 and kills_en_ventana == 0:
            print(f"⚠️ Diagnóstico: hay {total_kills_archivo} kill(s) en el .jsonl, pero todas quedaron fuera de la ventana del VOD (desfasaje de hora/nombre de archivo OBS).")
        elif kills_en_ventana > 0:
            print(f"⚠️ Diagnóstico: hubo {kills_en_ventana} kill(s) dentro del VOD (asesinos: {', '.join(asesinos_muestra)}), pero ninguna coincidió con tu usuario ({', '.join(sorted(aliases_buscados))}).")
        return [], srt_path

    # Se agrupa por archivo .jsonl (= una partida) para que cada corte conserve su game_id.
    eventos_por_partida: dict[str, list[dict]] = {}
    for e in eventos:
        eventos_por_partida.setdefault(str(e.get("game_id") or ""), []).append(e)

    crudos: list[dict] = []
    for gid, evs in eventos_por_partida.items():
        campeon = next((e.get("champion") for e in evs
                        if e.get("champion") and e.get("champion") != "Campeón"), "")
        if not campeon:
            campeon = next((e.get("champion") for e in evs if e.get("champion")), "Campeón")
        for c in (_agrupar_eventos_riot(evs, fuente="el cliente de LoL") or []):
            c["game_id"] = gid
            c["match_id"] = gid
            c["champion"] = campeon or c.get("champion") or "Campeón"
            c["campeon"] = c["champion"]
            c["campeon_fuente"] = "logger"
            crudos.append(c)

    _normalizar = _helper_modular("normalizar_cortes")
    cortes = _normalizar(crudos) if _normalizar is not None else [dict(c) for c in crudos]
    cortes = _fijar_metadatos_logger(cortes, crudos)
    if not cortes:
        return [], srt_path
    print(f"✂️ {len(cortes)} jugada(s) agrupada(s) (una pelea = un clip).")
    notas_eventos = [c["titulo"] for c in cortes]   # descripción factual (antes de que la IA ponga títulos virales)

    # Subtítulos y diálogo: solo de las ventanas de los clips (si no hay una transcripción completa).
    _transcribir = _helper_modular("transcribir_ventanas")
    if srt_path is None and TRANSCRIBIR_VENTANAS and _transcribir is not None:
        # La transcripción cubre la misma ventana que ve la visión: así el corte puede usar el diálogo
        # completo (qué dijo el streamer mientras se armaba la jugada) y no solo la reacción.
        ventanas = [(max(0.0, c["inicio"] - CORTE_VISION_ANTES_S),
                     min(duracion_total, c["fin"] + CORTE_VISION_DESPUES_S)) for c in cortes]
        srt_path = _transcribir(video_path, ventanas)

    _parsear = _helper_modular("_parsear_srt")
    bloques = None
    if srt_path is not None and srt_path.exists() and _parsear is not None:
        try:
            bloques = _parsear(srt_path.read_text(encoding="utf-8-sig"))
        except OSError:
            bloques = None

    # Motor unificado V3 (Vision-First): 1 llamada por jugada candidata (recorte inicio/fin + score real + gancho natural).
    try:
        cfg_actual = _cargar_config_seguro()
    except Exception:
        cfg_actual = {}
    if VISION_ACTIVADA:
        limite_vis = int(globals().get("VISION_MAX_POR_VOD", 45) or 45)
        for idx_c, c in enumerate(cortes[:limite_vis]):
            dialogo_c = ""
            if bloques:
                v_i = max(0.0, float(c.get("inicio", 0.0)) - 6.0)
                v_f = min(duracion_total, float(c.get("fin", v_i)) + 6.0)
                dialogo_c = " ".join(
                    b["texto"].replace("\n", " ")
                    for b in bloques
                    if b["inicio"] < v_f and b["fin"] > v_i
                ).strip()
            try:
                cortes[idx_c] = analizar_jugada_vision_unificada(
                    video_path, c, duracion_total, config=cfg_actual, dialogo=dialogo_c
                )
            except Exception as e:
                print(f"⚠️ Vision V3 no pudo analizar jugada #{idx_c + 1}: {e}")

    # Enriquecer con IA de texto solo las jugadas que Vision no pudo procesar (ej. sin key Gemini).
    pendientes_ia = [c for c in cortes if not c.get("refinado_vision")]
    if pendientes_ia:
        enriquecer_jugadas_con_ia(pendientes_ia, srt_path=srt_path, bloques=bloques)

    _vision = _helper_modular("puntuar_eventos_con_vision")
    if _vision is not None:
        cortes = _vision(video_path, cortes, duracion_total, bloques, notas_eventos)
        cortes = _fijar_metadatos_logger(cortes, cortes)

    if MAX_CLIPS_POR_VOD > 0 and len(cortes) > MAX_CLIPS_POR_VOD:
        mejores = sorted(cortes, key=lambda c: (-c["score"], c["inicio"]))[:MAX_CLIPS_POR_VOD]
        cortes = sorted(mejores, key=lambda c: c["inicio"])
        print(f"✂️ Limitado a los {MAX_CLIPS_POR_VOD} mejores clips del VOD (MAX_CLIPS_POR_VOD).")
    scores = ", ".join(f"{c['score']:.1f}" for c in cortes)
    print(f"✂️ Cliente de LoL → {len(cortes)} clip(s) final(es) [scores: {scores or 'ninguno'}]")
    return cortes, srt_path


def perfil_audio(vod_path: Path) -> list[float]:
    return []


def _picos_audio(rms: list[float]) -> list[dict]:
    return []


def _detectar_reacciones_graciosas(vod_path, segmentos_whisper, ventanas_existentes):
    """Detecta picos sostenidos de energía vocal (risas/gritos) o palabras de reacción en Whisper
    fuera de las ventanas de kills del Logger (>=25s), creando candidatos 'reaccion_graciosa'."""
    candidatos = []
    ventanas = ventanas_existentes or []
    def _en_ventana(t):
        for v in ventanas:
            try:
                if isinstance(v, dict):
                    ini = float(v.get("inicio", v.get("start", 0)))
                    fin = float(v.get("fin", v.get("end", ini)))
                elif isinstance(v, (tuple, list)) and len(v) >= 2:
                    ini, fin = float(v[0]), float(v[1])
                else:
                    continue
            except (TypeError, ValueError):
                continue
            if ini - 25.0 <= t <= fin + 25.0:
                return True
        return False

    # Palabras/expresiones de reacción.
    palabras_reaccion = ("jaja", "jajaja", "lol", "omg", "nooo", "noooo", "que", "dios", "madre",
                         "increible", "increíble", "brutal", "gg", "xd", "lmao", "risa", "grito")

    # 1) Picos de Whisper por texto.
    segs = segmentos_whisper or []
    for seg in segs:
        try:
            if isinstance(seg, dict):
                ini = float(seg.get("inicio", seg.get("start", seg.get("t", 0))))
                fin = float(seg.get("fin", seg.get("end", ini)))
                texto = str(seg.get("texto", seg.get("text", "")))
            elif isinstance(seg, (tuple, list)):
                if len(seg) >= 3:
                    ini, fin, texto = float(seg[0]), float(seg[1]), str(seg[2])
                elif len(seg) == 2:
                    ini, fin, texto = float(seg[0]), float(seg[1]), ""
                else:
                    continue
            else:
                continue
        except (TypeError, ValueError):
            continue
        medio = (ini + fin) / 2.0
        if _en_ventana(medio):
            continue
        tlow = texto.lower()
        es_reaccion = any(p in tlow for p in palabras_reaccion) or texto.count("!") >= 2 or texto.count("¡") >= 1
        if not es_reaccion:
            continue
        cand_ini = max(0.0, medio - 12.0)
        cand_fin = medio + 8.0
        candidatos.append({
            "inicio": cand_ini,
            "fin": cand_fin,
            "t_start": cand_ini,
            "titulo": "Momento gracioso",
            "razon": "Reacción detectada por audio/Whisper.",
            "score": 7.0,
            "categoria": "reaccion_graciosa",
            "categoria_evento": "reaccion_graciosa",
            "tipo": "reaccion_graciosa",
            "momentos": [medio],
        })

    # 2) Picos de energía vocal (audio) sostenidos.
    try:
        rms = perfil_audio(Path(vod_path)) if vod_path is not None else []
    except Exception:
        rms = []
    try:
        picos = _picos_audio(rms) if rms else []
    except Exception:
        picos = []
    for pk in (picos or []):
        t = float(pk.get("t", 0))
        if _en_ventana(t):
            continue
        # pico sostenido: dur >= 2s (risa/grito)
        if float(pk.get("dur", 1)) < 2:
            continue
        cand_ini = max(0.0, t - 12.0)
        cand_fin = t + 8.0
        candidatos.append({
            "inicio": cand_ini,
            "fin": cand_fin,
            "t_start": cand_ini,
            "titulo": "Momento gracioso",
            "razon": "Pico de energía vocal (risa/grito).",
            "score": 7.0,
            "categoria": "reaccion_graciosa",
            "categoria_evento": "reaccion_graciosa",
            "tipo": "reaccion_graciosa",
            "momentos": [t],
        })

    # Dedup por cercanía.
    unicos = []
    for c in candidatos:
        if any(abs(c["inicio"] - u["inicio"]) < 10.0 for u in unicos):
            continue
        unicos.append(c)
    return unicos



# Aliases de compatibilidad (API de Riot eliminada: solo agrupación/enriquecimiento de títulos)
_agrupar_eventos = _agrupar_eventos_riot
_enriquecer_titulos_con_ia = _enriquecer_titulos_riot_con_ia
