"""titulos_ia.py — Generador de títulos con gancho viral basado en ejemplos (few-shot).

Compartido por main.py (render automático) y gui.py (Galería).
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

try:
    from config_utils import CONFIG_PATH, obtener_campeon_manual
except Exception:
    CONFIG_PATH = Path(__file__).resolve().parent / "config.json"

    def obtener_campeon_manual(config=None, metadata=None):
        return None

try:
    import ia_clientes
except Exception:
    ia_clientes = None
try:
    import banco_estilo
except Exception:
    banco_estilo = None

MAX_TITULO = 34
MAX_TEXTO_PORTADA = 34
MAX_TITULO_YT = 70

# Carpeta logs junto a config.json en raíz de App/
try:
    import sys as _sys_t
    from pathlib import Path as _Path_t
    if getattr(_sys_t, "frozen", False):
        _BASE_T = _Path_t(_sys_t.executable).resolve().parent
        if _BASE_T.name.lower() == "clipslol":
            _BASE_T = _BASE_T.parent
    else:
        _src_t = _Path_t(__file__).resolve().parent
        _BASE_T = _src_t
        _orden_t = (_src_t.parent.parent / "App", _src_t.parent / "App") if _src_t.name.lower() == "src" else (_src_t.parent / "App", _src_t.parent.parent / "App")
        for _cand_base in _orden_t:
            if _cand_base.exists():
                _BASE_T = _cand_base
                break
    LOGS_DIR = _Path_t(os.environ.get("LOGS_DIR") or (_BASE_T / "logs"))
except Exception:
    LOGS_DIR = Path("logs")
LOGS_DIR.mkdir(parents=True, exist_ok=True)
HISTORIAL_GANCHOS_PATH = Path(os.environ.get("HISTORIAL_GANCHOS_PATH") or (LOGS_DIR / "historial_ganchos.json"))
METRICAS_CLIPS_PATH = Path(os.environ.get("METRICAS_CLIPS_PATH") or (LOGS_DIR / "metricas_clips.jsonl"))

JUGADA_PALABRAS_POR_CATEGORIA = {
    "teamfight": ("pelea de equipo", "teamfight"),
    "solokill": ("solo kill", "duelo ganado"),
    "multikill": ("multikill", "varias bajas"),
    "objetivo": ("robo de objetivo", "objetivo clave"),
    "fail": ("fail", "jugada fallida"),
    "reaccion_graciosa": ("reacción graciosa", "momento gracioso"),
}

# Alias
JUGADA_PALABRAS = JUGADA_PALABRAS_POR_CATEGORIA
PALABRAS_JUGADA = JUGADA_PALABRAS_POR_CATEGORIA

CTA_POR_EVENTO = {
    "solokill": "¿La peleabas o te ibas?",
    "multikill": "¿Skill issue o champ roto?",
    "objetivo": "¿Acá me regalé o el jungla durmió?",
    "fail": "¿Flasheabas ahí o te la bancabas?",
    "teamfight": "¿Qué elo le das a esto?",
    "reaccion_graciosa": "¿Te tilteabas si te pasaba?",
}

BANCO_FALLBACK = {
    "solokill": [
        "¿La peleabas o te ibas?",
        "¿Skill issue o champ roto?",
        "¿Flasheabas ahí o te la bancabas?",
        "¿Qué elo le das a esto?",
        "¿Se regaló o fue puro spacing?",
    ],
    "multikill": [
        "¿Skill issue o champ roto?",
        "¿Qué elo le das a esto?",
        "¿Se regalaron o fue outplay?",
        "¿Acá me regalé o salió bien?",
        "¿Para cuándo el nerf a esto?",
    ],
    "outplay": [
        "¿Skill issue o champ roto?",
        "¿Flasheabas ahí o te la bancabas?",
        "¿La peleabas o te ibas?",
        "¿Puro spacing o pura suerte?",
        "¿Qué elo le das a esto?",
    ],
    "objetivo": [
        "¿Acá me regalé o el jungla durmió?",
        "¿Robo limpio o regalo del jungla?",
        "¿La peleabas o cedías el objetivo?",
        "¿Qué estaba haciendo el jungla?",
        "¿Culpa del jungla o del team?",
    ],
    "teamfight": [
        "¿Flasheabas ahí o te la bancabas?",
        "¿La peleabas o te ibas?",
        "¿Qué elo le das a esto?",
        "¿Skill issue o champ roto?",
        "¿Quién definió esa teamfight?",
    ],
    "escape": [
        "¿Flasheabas ahí o te la bancabas?",
        "¿Pura suerte o cálculo frío?",
        "¿La peleabas o te ibas?",
        "¿Qué elo es ese chase?",
        "¿Cómo zafó con un pixel?",
    ],
    "fail": [
        "¿Acá me regalé o el jungla durmió?",
        "¿Flasheabas ahí o te la bancabas?",
        "¿Culpa mía o del jungla?",
        "¿Qué elo le das a esto?",
        "¿Por qué no flasheó ahí?",
    ],
    "reaccion_graciosa": [
        "¿Te tilteabas si te pasaba?",
        "¿Qué elo le das a esto?",
        "¿Skill issue o pura suerte?",
        "¿La peleabas o te ibas?",
        "¿A quién le echás la culpa?",
    ],
}



_EMOJI_OVERLAY_RE = re.compile(
    "["
    "\U0001F000-\U0001FAFF"
    "\U00002300-\U000023FF"
    "\U000025A0-\U000027BF"
    "\U00002B00-\U00002BFF"
    "\U0000FE00-\U0000FE0F"
    "\U000E0020-\U000E007F"
    "\u200d\u20e3"
    "]+",
    flags=re.UNICODE,
)


def _es_char_emoji_overlay(ch: str) -> bool:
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


def _tiene_emoji_overlay(texto: Any) -> bool:
    s = str(texto or "")
    if not s:
        return False
    if _EMOJI_OVERLAY_RE.search(s):
        return True
    return any(_es_char_emoji_overlay(ch) for ch in s)


def _limpiar_emojis_overlay(texto: Any) -> str:
    s = _EMOJI_OVERLAY_RE.sub("", str(texto or ""))
    s = "".join(ch for ch in s if not _es_char_emoji_overlay(ch))
    return re.sub(r"\s+", " ", s).strip()


def _limpiar_emojis_multilinea(texto: Any) -> str:
    """Limpia emojis preservando los saltos de línea reales (sin aplastar párrafos)."""
    lineas_limpias: list[str] = []
    for ln in str(texto or "").splitlines():
        limpia = _limpiar_emojis_overlay(ln)
        if limpia:
            lineas_limpias.append(limpia)
    return "\n".join(lineas_limpias).strip()


def _limpiar_desc_base(texto: Any) -> str:
    """Quita líneas de CTA, links de stream o bloques de hashtags arrastrados de metadata vieja."""
    lineas_ok: list[str] = []
    for ln in str(texto or "").splitlines():
        limpia = _limpiar_emojis_overlay(ln)
        if not limpia:
            continue
        low = limpia.lower()
        if low.startswith("detectado por"):
            continue
        if low.startswith("streams en vivo") or low.startswith("twitch:") or "https://" in low or "http://" in low:
            continue
        if low.startswith("seguime para") or low.startswith("suscribite"):
            continue
        # Descartar líneas compuestas mayormente por hashtags
        palabras = limpia.split()
        if palabras and sum(1 for w in palabras if w.startswith("#")) >= max(1, len(palabras) // 2):
            continue
        # Quitar hashtags sueltos al final de la línea
        limpia = re.sub(r"(?:\s+#\S+)+$", "", limpia).strip()
        if limpia:
            lineas_ok.append(limpia)
    return " ".join(lineas_ok).strip()


# obtener_campeon_manual se importa desde config_utils.py

_BANCO_CTA_POR_EVENTO = {
    "multikill": (
        "¿Skill issue o champ roto?",
        "¿Qué elo le das a esto?",
        "¿Se regalaron o fue outplay?",
    ),
    "objetivo": (
        "¿Acá me regalé o el jungla durmió?",
        "¿Robo limpio o regalo del jungla?",
        "¿La peleabas o cedías el objetivo?",
    ),
    "teamfight": (
        "¿Flasheabas ahí o te la bancabas?",
        "¿La peleabas o te ibas?",
        "¿Qué elo le das a esto?",
    ),
    "fail": (
        "¿Acá me regalé o el jungla durmió?",
        "¿Flasheabas ahí o te la bancabas?",
        "¿Culpa mía o del jungla?",
    ),
    "reaccion_graciosa": (
        "¿Te tilteabas si te pasaba?",
        "¿Qué elo le das a esto?",
        "¿Skill issue o pura suerte?",
    ),
    "solokill": (
        "¿La peleabas o te ibas?",
        "¿Skill issue o champ roto?",
        "¿Flasheabas ahí o te la bancabas?",
        "¿Qué elo le das a esto?",
    ),
}
_CTA_IDX_ROTACION: dict[str, int] = {}


def cta_por_evento(tipo_evento, rotar: bool = False):
    t = str(tipo_evento or "").lower()
    # Orden de prioridad: primero eventos específicos antes de caer en 'kill' genérico.
    if any(k in t for k in ("double", "triple", "quadra", "penta", "ace", "multi", "exterminio")):
        cat = "multikill"
    elif any(k in t for k in ("baron", "drag", "heraldo", "horda", "objet", "robo", "steal")):
        cat = "objetivo"
    elif any(k in t for k in ("team", "pelea", "fight")):
        cat = "teamfight"
    elif any(k in t for k in ("reaccion", "graciosa", "risa")):
        cat = "reaccion_graciosa"
    elif any(k in t for k in ("fail", "muerte", "muri")):
        cat = "fail"
    else:
        cat = "solokill"

    if rotar:
        opciones = _BANCO_CTA_POR_EVENTO.get(cat) or (CTA_POR_EVENTO["solokill"],)
        idx = _CTA_IDX_ROTACION.get(cat, 0)
        _CTA_IDX_ROTACION[cat] = idx + 1
        return _limpiar_emojis_overlay(opciones[idx % len(opciones)])
    return _limpiar_emojis_overlay(CTA_POR_EVENTO.get(cat, CTA_POR_EVENTO["solokill"]))


def _cargar_historial_ganchos():
    try:
        if HISTORIAL_GANCHOS_PATH.exists():
            data = json.loads(HISTORIAL_GANCHOS_PATH.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return [str(x) for x in data]
    except Exception:
        pass
    return []


def _guardar_historial_ganchos(hist):
    try:
        HISTORIAL_GANCHOS_PATH.parent.mkdir(parents=True, exist_ok=True)
        HISTORIAL_GANCHOS_PATH.write_text(json.dumps(hist, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def registrar_gancho(gancho, historial=None):
    hist = list(historial) if historial is not None else _cargar_historial_ganchos()
    g = str(gancho or "").strip()
    if not g or not validar_texto_overlay(g, comparar_fallback=False):
        return hist
    if g in hist:
        hist.remove(g)
    hist.append(g)
    hist = hist[-50:]
    _guardar_historial_ganchos(hist)
    return hist


# Set compartido para evitar repetición de ganchos dentro de un lote/VOD.
ganchos_usados_lote = set()


GANCHO_PALABRAS_PROHIBIDAS = {"carrió", "carrileó", "carrio", "carrileo"}

GANCHO_CLICHES_GENERICOS = (
    "mira esta jugada",
    "mirá esta jugada",
    "ronda épica",
    "ronda epica",
    "no vas a creer",
    "increíble jugada",
    "increible jugada",
    "la mejor jugada",
    "jugada de valorant",
    "partida de valorant",
    "ronda normal en valorant",
)


def _gancho_es_cliche_generico(t):
    low = str(t or "").strip().lower()
    return any(cl in low for cl in GANCHO_CLICHES_GENERICOS)


def _gancho_inventa_palabra(t):
    low = str(t or "").lower()
    for w in GANCHO_PALABRAS_PROHIBIDAS:
        if w in low:
            return True
    # detectar verbos inventados obvios: palabras con conjugaciones inexistentes comunes
    for w in ("carrió", "carrileó", "trolearon",):
        if w in low:
            return True
    return False


def validar_texto_overlay(texto, min_len=12, max_len=MAX_TEXTO_PORTADA, cta=None, referencias=None, comparar_fallback=True, historial=None):
    raw = str(texto or "")
    if _tiene_emoji_overlay(raw):
        return False
    t = " ".join(raw.split())
    if len(t) < min_len or len(t) > max_len:
        return False
    low = t.lower()
    if any(inv in low for inv in ("opiná", "opina", "contame", "contá", "votá", "vota", "comentá", "comenta", "decime", "decíme", "abajo", "seguime para", "suscribite")):
        return False
    if _gancho_es_cliche_generico(t):
        return False
    if re.fullmatch(r"[a-záéíóúñ'\s]{2,20}\s+vs\.?\s+[a-záéíóúñ'\s]{2,24}(?:\s+en\s+\w+)?\.?", low):
        return False
    if _gancho_inventa_palabra(t):
        return False
    ultima = t.split()[-1].rstrip("?!.¿¡")
    if len(ultima) < 3:
        return False
    if not t.endswith(("?", "!", ".")):
        return False
    # no repetir estructura inicial "¿Quién…" mas de 2 veces en ultimos 5
    hist = historial if historial is not None else _cargar_historial_ganchos()
    recientes = hist[-5:]
    primera = t.split()[0].lower().strip("?!.¿¡") if t.split() else ""
    if primera in ("¿quién", "quién", "quien"):
        cuenta = sum(1 for g in recientes if str(g).split() and str(g).split()[0].lower().strip("?!.¿¡") in ("¿quién", "quién", "quien"))
        if cuenta >= 2:
            return False
    # no ser otra pregunta sobre lo mismo que el CTA
    if cta is not None:
        cta_t = " ".join(str(cta or "").split())
        if cta_t and t.lower() == cta_t.lower():
            return False
    # rechazar idénticos o similares a ejemplos del prompt, banco fallback o historial
    if comparar_fallback:
        refs = list(referencias or [])
        refs.extend(ejemplos_prompt_ganchos())
        for v in BANCO_FALLBACK.values():
            refs.extend(v)
        refs.extend(hist)
        if gancho_identico_o_similar(t, refs):
            return False
    return True


def generar_texto_portada(contexto="", campeon="", evento="", categoria="solokill", api_key="", cta=None,
                          usados=None, whisper="", usados_lote=None):
    """Genera gancho overlay (<=34 chars) con validación, anti-repetición y fallback.

    Descarta cualquier gancho ya usado en el lote (``usados``/``usados_lote``) o en
    el historial reciente (últimos 50), rotando con selección aleatoria controlada.
    """
    import random
    global ganchos_usados_lote
    _manual = obtener_campeon_manual()
    if _manual:
        campeon = _manual
    if usados_lote is not None:
        ganchos_usados_lote = usados_lote
    usados_set = usados if usados is not None else ganchos_usados_lote
    if usados_set is None:
        usados_set = set()
    try:
        ganchos_usados_lote = usados_set
    except Exception:
        pass

    cat = str(categoria or "").lower().strip()
    if cat not in BANCO_FALLBACK:
        if "outplay" in cat or "1v" in cat:
            cat = "outplay"
        elif "escape" in cat or "huida" in cat:
            cat = "escape"
        elif "team" in cat or "pelea" in cat or "fight" in cat:
            cat = "teamfight"
        elif "multi" in cat or "double" in cat or "triple" in cat or "penta" in cat or "ace" in cat:
            cat = "multikill"
        elif "obj" in cat or "robo" in cat or "baron" in cat or "drag" in cat:
            cat = "objetivo"
        elif "reaccion" in cat or "graciosa" in cat or "risa" in cat:
            cat = "reaccion_graciosa"
        elif "fail" in cat or "muerte" in cat or "error" in cat:
            cat = "fail"
        else:
            cat = "solokill"
    if cta is None:
        try:
            cta = cta_por_evento(cat)
        except Exception:
            cta = None

    hist = _cargar_historial_ganchos()
    hist_copy = obtener_historial_copy_reciente()
    recientes = (
        set(str(x).strip() for x in hist[-50:])
        | set(str(x).strip() for x in hist_copy.get("ganchos", []))
        | set(str(x).strip() for x in hist_copy.get("titulos", []))
    )
    prohibidos = set(str(x).strip() for x in usados_set) | recientes

    # Candidatos: IA (si hay key) + banco por ángulos rotados + banco de la categoría + todos los bancos.
    candidatos = []
    try:
        if api_key or _resolver_api_key(api_key):
            opts = generar_opciones_titulo(" ".join([str(contexto or ""), str(whisper or ""), str(evento or "")]).strip(),
                                           campeon=campeon, api_key=api_key, cantidad=6)
            for o in (opts or []):
                candidatos.append(" ".join(str(o or "").split()))
    except Exception:
        pass
    ang_obj = elegir_siguiente_angulo(hist_copy)
    candidatos.extend(BANCO_GANCHOS_POR_ANGULO.get(ang_obj, []))
    for ang_k, vals_ang in BANCO_GANCHOS_POR_ANGULO.items():
        if ang_k != ang_obj:
            candidatos.extend(vals_ang)
    banco = BANCO_FALLBACK.get(cat, BANCO_FALLBACK["solokill"])
    candidatos.extend(banco)
    for v in BANCO_FALLBACK.values():
        candidatos.extend(v)
    # dedup case-insensitive
    vistos = set(); uniq = []
    for c in candidatos:
        c2 = " ".join(str(c or "").split())
        if not c2 or c2.lower() in vistos:
            continue
        vistos.add(c2.lower()); uniq.append(c2)

    disponibles = [c for c in uniq
                   if c not in prohibidos
                   and not es_copy_repetido_o_similar(c, hist_copy)
                   and validar_texto_overlay(c, min_len=3, max_len=MAX_TEXTO_PORTADA,
                                            cta=cta, comparar_fallback=False)]
    if not disponibles:
        disponibles = [c for c in uniq
                       if c not in prohibidos
                       and validar_texto_overlay(c, min_len=3, max_len=MAX_TEXTO_PORTADA,
                                                cta=cta, comparar_fallback=False)]
    # ordenar priorizando rotación de ángulos sobre barajado determinista
    try:
        random.Random(42).shuffle(disponibles)
        disponibles.sort(
            key=lambda c: -puntuar_candidato_copy(c, hist_copy, angulo_objetivo=ang_obj, usados=prohibidos)
        )
    except Exception:
        pass

    candidato = ""
    if disponibles:
        candidato = disponibles[0]
    else:
        # intentar cualquier banco no usado (relajar validación)
        for c in uniq:
            if c not in prohibidos:
                candidato = c
                break
        if not candidato and uniq:
            candidato = uniq[0]

    if not candidato:
        candidato = banco[0] if banco else "¿Skill o suerte? Votá abajo"
    # sanitizar emojis
    candidato = _limpiar_emojis_overlay(candidato)
    if len(candidato) > MAX_TEXTO_PORTADA:
        corte = candidato[:MAX_TEXTO_PORTADA]
        idx = corte.rfind(" ")
        if idx >= 8:
            candidato = corte[:idx].rstrip(" ,;:-")
    if not candidato:
        candidato = _limpiar_emojis_overlay(banco[0] if banco else "Ganó el duelo en segundos.")

    # registrar en lote + historial al instante
    try:
        usados_set.add(candidato)
    except Exception:
        pass
    try:
        registrar_gancho(candidato)
    except Exception:
        pass
    return candidato


def _sin_emojis(texto):
    return _limpiar_emojis_overlay(texto)


def generar_ideas_gancho(contexto_usuario="", campeon="", cantidad=4, api_key=""):
    """Genera `cantidad` ideas de gancho corto (3-6 palabras, <=34 chars, sin emojis)."""
    import random
    cantidad = max(1, int(cantidad or 4))
    ideas = []
    vistos = set()
    # IA (multi-proveedor vía ia_clientes o api_key explícita)
    api = _resolver_api_key(api_key)
    if api or ia_clientes is not None:
        try:
            opts = generar_opciones_titulo(
                contexto_usuario, campeon=campeon, api_key=api_key, cantidad=cantidad + 3
            )
            for o in (opts or []):
                op = _limpiar_texto_opcion(o)
                op = _sin_emojis(op)
                op = " ".join(op.split())
                if not op:
                    continue
                palabras = op.split()
                if len(palabras) > 6:
                    op = " ".join(palabras[:6]).rstrip(" ,;:-")
                    palabras = op.split()
                if len(palabras) < 3 or len(palabras) > 6:
                    continue
                if not op.endswith((".", "!", "?")):
                    if len(op) + 1 <= MAX_TEXTO_PORTADA:
                        op = op + "."
                    else:
                        continue
                if len(op) > MAX_TEXTO_PORTADA or op.lower() in vistos:
                    continue
                if not validar_texto_overlay(op, min_len=3, max_len=MAX_TEXTO_PORTADA, comparar_fallback=False):
                    continue
                vistos.add(op.lower())
                ideas.append(op)
                if len(ideas) >= cantidad:
                    break
        except Exception:
            pass
    # fallback: todos los ganchos del banco
    if len(ideas) < cantidad:
        pool = []
        for v in BANCO_FALLBACK.values():
            pool.extend(v)
        try:
            random.Random(7).shuffle(pool)
        except Exception:
            pass
        for b in pool:
            op = _sin_emojis(" ".join(str(b or "").split()))
            if not op or op.lower() in vistos:
                continue
            if len(op.split()) < 3 or len(op.split()) > 6:
                continue
            if len(op) > MAX_TEXTO_PORTADA:
                continue
            vistos.add(op.lower()); ideas.append(op)
            if len(ideas) >= cantidad:
                break
    # completar si faltan (ciclar)
    i = 0
    pool2 = [" ".join(str(b or "").split()) for v in BANCO_FALLBACK.values() for b in v]
    while len(ideas) < cantidad and pool2:
        op = _sin_emojis(pool2[i % len(pool2)])
        if op and op.lower() not in vistos:
            vistos.add(op.lower()); ideas.append(op)
        i += 1
        if i > 100:
            break
    return ideas[:cantidad]




def generar_ideas_cta(contexto_usuario="", campeon="", evento="", cantidad=3, api_key=""):
    """Genera `cantidad` ideas cortas de CTA de cierre (debate específico sobre la jugada, <=36 chars, sin emojis)."""
    import random

    cantidad = max(1, int(cantidad or 3))
    contexto = normalizar_transcripcion_lol(contexto_usuario or "")
    champ = str(campeon or "").strip()
    ev = str(evento or "").strip()
    ideas: list[str] = []
    vistos: set[str] = set()

    def _limpiar_cta_op(raw) -> str:
        s = _limpiar_emojis_overlay(raw)
        s = s.replace("\r", " ").replace("\n", " ").strip().strip("\"'«»“”‘’")
        s = re.sub(r"#\S+", "", s)
        s = re.sub(r"^\s*(?:\d+[\.\)\-:]?|[-*•])\s*", "", s)
        s = re.sub(r"\s+", " ", s).strip()
        if len(s) > 36:
            corte = s[:36]
            idx = corte.rfind(" ")
            s = corte[:idx].rstrip(",;:-") if idx >= 12 else corte.rstrip(",;:-")
        return s

    ejemplos_cta_ref = "'¿Acá me regalé o el jungla durmió?', '¿Qué elo le das a esto?', '¿Skill issue o champ roto?', '¿La peleabas o te ibas?', '¿Flasheabas ahí o te la bancabas?'"
    bloque_estilo_cta = ""
    if banco_estilo is not None:
        try:
            _ej_b = banco_estilo.obtener_ejemplos_estilo(n_ganchos=0, n_ctas=6)
            if _ej_b.get("ctas"):
                ejemplos_cta_ref = ", ".join(repr(x) for x in _ej_b["ctas"])
            if hasattr(banco_estilo, "construir_bloque_estilo_prompt"):
                bloque_estilo_cta = banco_estilo.construir_bloque_estilo_prompt(n_ganchos=2, n_ctas=6, n_refs=3)
        except Exception:
            pass

    prompt_cta = (
        "Sos editor de clips de League of Legends (streamer elo Master/Challenger LAS, español rioplatense natural).\n"
        f"Generá exactamente {cantidad} opciones DISTINTAS de CTA de cierre para quemar al final del video.\n"
        f"Contexto de la jugada: {contexto or 'jugada de LoL'}\n"
        + (f"Campeón: {champ}\n" if champ else "")
        + (f"Evento: {ev}\n" if ev else "")
        + "Reglas:\n"
        "- Priorizá preguntas cortas de debate o bando A vs. B que generen comentarios reales "
        "(ej: '¿Acá me regalé o el jungla durmió?', '¿Qué elo le das a esto?', '¿Skill issue o champ roto?', "
        "'¿La peleabas o te ibas?', '¿Flasheabas ahí o te la bancabas?').\n"
        "- Variá los ángulos entre: debate bando A vs. B, elo/ego, culpa/error puntual y polémica de balance.\n"
        f"- Referencia de estilo real del canal (NO copiar literal): {ejemplos_cta_ref}.\n"
        + (f"Biblioteca de estilo del canal:\n{bloque_estilo_cta}\n" if bloque_estilo_cta else "")
        + "- Máximo 34 caracteres cada una.\n"
        "- Ortografía correcta en español: SIEMPRE con tildes y signos de apertura '¿' y '¡' en preguntas y exclamaciones.\n"
        "- SIN emojis, SIN hashtags, SIN comillas, SIN numeración.\n"
        "- PROHIBIDO frases pasivas genéricas ('Seguime para más contenido', 'Suscribite'), descripciones planas ('Campeón vs Campeón') "
        "y encuestas robóticas ('1 o 2', 'A o B', 'Nota del 1 al 10', 'Votá abajo').\n"
        "- Devolvé una opción por línea.\n"
        f"Semilla: {random.randint(1, 9999)}\nOpciones:"
    )

    key_explicita = (api_key or "").strip()
    texto_ia = ""
    if key_explicita:
        try:
            texto_ia = _llamar_gemini(key_explicita, prompt_cta, timeout=12.0) or ""
        except Exception:
            texto_ia = ""
    elif ia_clientes is not None:
        try:
            t_res, _fuente = ia_clientes._llm_chat(
                prompt_cta,
                temperature=0.85,
                max_tokens=2048,
                timeout=15.0,
                etiqueta="Ideas CTA",
                thinking_budget=0,
                preferir_flash=True,
            )
            texto_ia = t_res or ""
        except Exception:
            texto_ia = ""

    if texto_ia:
        for linea in texto_ia.splitlines():
            op = _limpiar_cta_op(linea)
            if not op or len(op) < 8:
                continue
            low = op.lower()
            if any(bad in low for bad in ("seguime para", "suscribite", "1 o 2", "a o b", "nota del 1 al 10", "votá abajo", "vota abajo")):
                continue
            if low not in vistos:
                vistos.add(low)
                ideas.append(op)
                if len(ideas) >= cantidad:
                    return ideas[:cantidad]

    # Respaldo local variado según categoría del evento (sin repetir el genérico)
    cat = categoria_evento(" ".join([ev, contexto]))
    cat_map = {
        "multikill": "multikill",
        "objetivo": "objetivo",
        "teamfight": "teamfight",
        "fail": "fail",
        "reaccion_graciosa": "reaccion_graciosa",
    }
    cat_cta = cat_map.get(cat, "solokill")
    pool_cta = []
    if banco_estilo is not None:
        try:
            pool_cta.extend(banco_estilo.obtener_pool_ctas_fallback())
        except Exception:
            pass
    if not pool_cta:
        pool_cta = list(_BANCO_CTA_POR_EVENTO.get(cat_cta) or ())
        for k_b, vals_b in _BANCO_CTA_POR_EVENTO.items():
            if k_b != cat_cta:
                pool_cta.extend(vals_b)
    random.shuffle(pool_cta)
    for cand in pool_cta:
        op = _limpiar_cta_op(cand)
        if not op or any(bad in op.lower() for bad in ("seguime para", "suscribite", "1 o 2", "a o b", "nota del 1 al 10")):
            continue
        if op.lower() not in vistos:
            vistos.add(op.lower())
            ideas.append(op)
            if len(ideas) >= cantidad:
                break

    return ideas[:cantidad]


def categoria_evento(texto):
    t = str(texto or "").lower()
    if any(k in t for k in ("outplay", "1v2", "1v3", "1vs2", "1vs3", "1 vs 2", "1 vs 3")):
        return "outplay"
    if any(k in t for k in ("escape", "huida", "salv", "pixel")):
        return "escape"
    if any(k in t for k in ("double", "triple", "quadra", "penta", "ace", "multi")):
        return "multikill"
    if any(k in t for k in ("baron", "drag", "heraldo", "objet", "robo", "torre", "inhib")):
        return "objetivo"
    if any(k in t for k in ("reaccion", "graciosa", "risa")):
        return "reaccion_graciosa"
    if any(k in t for k in ("fail", "muerte", "muri", "error")):
        return "fail"
    if any(k in t for k in ("team", "pelea", "fight", "teamfight")):
        return "teamfight"
    if any(k in t for k in ("solo", "1v1", "1vs1", "kill", "solokill")):
        return "solokill"
    return "solokill"


def _normalizar_palabras(texto):
    return [w.lower().strip("?!.¿¡,;:") for w in str(texto or "").split() if w.strip()]


def _normalizar_gancho_clave(texto):
    return re.sub(r"[^a-záéíóúñ0-9 ]", "", str(texto or "").lower()).strip()


def similitud_ganchos(a, b):
    import difflib
    a = _normalizar_gancho_clave(a)
    b = _normalizar_gancho_clave(b)
    if not a or not b:
        return 0.0
    return difflib.SequenceMatcher(None, a, b).ratio()


def gancho_identico_o_similar(gancho, referencias, umbral=0.85):
    g = _normalizar_gancho_clave(gancho)
    if not g:
        return False
    for ref in (referencias or []):
        r = _normalizar_gancho_clave(ref)
        if not r:
            continue
        if g == r:
            return True
        if similitud_ganchos(g, r) > umbral:
            return True
    return False


def ejemplos_prompt_ganchos():
    return [
        "¿Acá me regalé o el jungla durmió?",
        "¿Qué elo le das a esto?",
        "¿Skill issue o champ roto?",
        "¿La peleabas o te ibas?",
        "¿Flasheabas ahí o te la bancabas?",
    ]


def jugada_en_palabras(categoria, gancho="", campeon=None):
    cat = str(categoria or "").lower().strip()
    # normalizar categorias
    if cat not in JUGADA_PALABRAS_POR_CATEGORIA:
        # intentar mapear
        if "team" in cat or "pelea" in cat or "fight" in cat:
            cat = "teamfight"
        elif "solo" in cat or "kill" in cat or "duelo" in cat:
            cat = "solokill"
        elif "multi" in cat or "double" in cat or "triple" in cat or "penta" in cat or "ace" in cat:
            cat = "multikill"
        elif "obj" in cat or "robo" in cat or "baron" in cat or "drag" in cat:
            cat = "objetivo"
        elif "reaccion" in cat or "graciosa" in cat or "risa" in cat:
            cat = "reaccion_graciosa"
        elif "fail" in cat or "muerte" in cat or "error" in cat:
            cat = "fail"
        else:
            cat = "solokill"
    variantes = JUGADA_PALABRAS_POR_CATEGORIA.get(cat, ("jugada", "jugada destacada"))
    hook_words = set(_normalizar_palabras(gancho))
    elegida = None
    for v in variantes:
        vwords = set(_normalizar_palabras(v))
        if not (vwords & hook_words):
            elegida = v
            break
    if elegida is None:
        # ambas chocan
        if campeon:
            elegida = str(campeon).strip()
        else:
            elegida = "LoL"
    return elegida


def generar_titulo_yt(campeon, jugada, gancho="", max_len=MAX_TITULO_YT):
    champ = (campeon or "").strip()
    # limpiar "Clip NN" y nombres de carpeta del jugada
    jug = re.sub(r"(?i)\bclip\s*\d+\b", "", str(jugada or "")).strip()
    jug = re.sub(r"\s+", " ", jug).strip()
    g = _limpiar_emojis_overlay(gancho or "").strip()
    g_sin_punto = g.rstrip(".")

    jug_generica = jug.lower() in ("", "jugada destacada", "jugada")
    champ_en_gancho = bool(
        champ and g and re.search(rf"(?<![A-Za-zÁ-ÿ0-9]){re.escape(champ)}(?![A-Za-zÁ-ÿ0-9])", g, re.IGNORECASE)
    )
    jug_en_gancho = bool(
        jug and not jug_generica and jug.lower() in g.lower()
    )

    if g:
        if champ and not champ_en_gancho:
            if jug and not jug_generica and not jug_en_gancho:
                base = f"{champ} {jug}: {g_sin_punto} | LoL"
            else:
                base = f"{champ}: {g_sin_punto} | LoL"
        else:
            if jug and not jug_generica and not jug_en_gancho and not champ_en_gancho:
                base = f"{jug} en LoL: {g_sin_punto}"
            else:
                base = f"{g_sin_punto} | LoL"
    else:
        if champ:
            base = f"{champ} {jug} | LoL" if jug and not jug_generica else f"{champ} en LoL"
        else:
            base = f"{jug} en LoL" if jug else "Jugada en LoL"

    if len(base) > max_len and " | LoL" in base:
        base = base.replace(" | LoL", "").strip()
    if len(base) > max_len and g:
        if champ and not champ_en_gancho:
            base = f"{champ}: {g_sin_punto}"
        else:
            base = g_sin_punto
    if len(base) > max_len:
        corte = base[:max_len]
        idx = corte.rfind(" ")
        base = (corte[:idx] if idx >= 12 else corte).rstrip(" ,;:-:")
    return base


def sanitizar_texto_overlay_ti(texto):
    return _limpiar_emojis_overlay(texto)


# ------------------------------------------------------------------ Normalización fonética LoL (Whisper ES)
_CORRECCIONES_FONETICAS_LOL: list[tuple[re.Pattern[str], str]] = [
    # Campeones frecuentes con errores fonéticos en Whisper español
    (re.compile(r"\b(?:taliza|taliya|talisha|talia|talía|taliá)\b", re.IGNORECASE), "Taliyah"),
    (re.compile(r"\b(?:sahen|sajen|sajén|zahen|zajen|saen|zaen)\b", re.IGNORECASE), "Zaahen"),
    (re.compile(r"\b(?:yone|llone|yoni|lloni|ione)\b", re.IGNORECASE), "Yone"),
    (re.compile(r"\b(?:yasuo|yasúo|llasuo)\b", re.IGNORECASE), "Yasuo"),
    (re.compile(r"\b(?:atrox|atróx|aatrox)\b", re.IGNORECASE), "Aatrox"),
    (re.compile(r"\b(?:irelia|irelía)\b", re.IGNORECASE), "Irelia"),
    (re.compile(r"\b(?:mordecaiser|mordekaiser)\b", re.IGNORECASE), "Mordekaiser"),
    (re.compile(r"\b(?:kaisa|kai'sa|caísa)\b", re.IGNORECASE), "Kai'Sa"),
    (re.compile(r"\b(?:ksante|k'sante|casante)\b", re.IGNORECASE), "K'Sante"),
    (re.compile(r"\b(?:khazix|kha'zix|casix|jazix)\b", re.IGNORECASE), "Kha'Zix"),
    (re.compile(r"\b(?:li\s+sin|lisin|lee\s+sin)\b", re.IGNORECASE), "Lee Sin"),
    (re.compile(r"\b(?:biego|viego)\b", re.IGNORECASE), "Viego"),
    (re.compile(r"\b(?:silas|sylas)\b", re.IGNORECASE), "Sylas"),
    (re.compile(r"\b(?:ambesa|ambessa)\b", re.IGNORECASE), "Ambessa"),
    (re.compile(r"\b(?:huei|hwei)\b", re.IGNORECASE), "Hwei"),
    (re.compile(r"\b(?:darius)\b", re.IGNORECASE), "Darius"),
    # Términos de juego mal transcritos
    (re.compile(r"\b(?:ganquear|ganquiar|gankiar|gankear)\b", re.IGNORECASE), "gankear"),
    (re.compile(r"\b(?:ganqueo|gankeo)\b", re.IGNORECASE), "gankeo"),
    (re.compile(r"\b(?:ganqueado|gankeado)\b", re.IGNORECASE), "gankeado"),
    (re.compile(r"\b(?:ganck|gank)\b", re.IGNORECASE), "gank"),
    (re.compile(r"\b(?:flachear|flashear)\b", re.IGNORECASE), "flashear"),
    (re.compile(r"\b(?:flacheo|flasheo)\b", re.IGNORECASE), "flasheo"),
    (re.compile(r"\b(?:ultiar|ultear)\b", re.IGNORECASE), "ultear"),
    (re.compile(r"\b(?:farmiar|farmear)\b", re.IGNORECASE), "farmear"),
    (re.compile(r"\b(?:pushiar|pushear)\b", re.IGNORECASE), "pushear"),
    (re.compile(r"\b(?:fidear|feedear)\b", re.IGNORECASE), "feedear"),
    (re.compile(r"\b(?:quitear|quitiar|kitiar|kitear)\b", re.IGNORECASE), "kitear"),
    (re.compile(r"\b(?:veitear|baitear)\b", re.IGNORECASE), "baitear"),
    (re.compile(r"\b(?:guardear|wardear)\b", re.IGNORECASE), "wardear"),
    (re.compile(r"\b(?:esmait|smait|smite)\b", re.IGNORECASE), "smite"),
    (re.compile(r"\b(?:nashor|nayor)\b", re.IGNORECASE), "Nashor"),
    (re.compile(r"\b(?:penta\s+kill|pentakill)\b", re.IGNORECASE), "pentakill"),
    (re.compile(r"\b(?:solo\s+kill|solokill)\b", re.IGNORECASE), "solokill"),
]


def normalizar_transcripcion_lol(texto: Any) -> str:
    """Corrige errores fonéticos comunes de Whisper en español para términos/campeones de LoL."""
    s = re.sub(r"\s+", " ", str(texto or "")).strip()
    if not s:
        return ""
    for patron, reemplazo in _CORRECCIONES_FONETICAS_LOL:
        s = patron.sub(reemplazo, s)
    return re.sub(r"\s+", " ", s).strip()


# ------------------------------------------------------------------ Helpers limpios de Copy (TikTok / YouTube) y Anti-repetición
_HASHTAGS_RELLENO_TIKTOK = {"#parati", "#fyp", "#foryou", "#foryoupage", "#viral", "#trending", "#shorts"}
_HASHTAGS_BASURA = {"#bengaming", "#null", "#none", "#undefined", "#nan"}

ANGULOS_COPY = ("desventaja", "apuesta", "error_polemica", "reaccion")

BANCO_GANCHOS_POR_ANGULO: dict[str, list[str]] = {
    "desventaja": [
        "1v2 a 1 de vida y lo doy vuelta.",
        "Me caen de a dos y no alcanza.",
        "5 contra mí y no me bajan.",
        "Divearon con todo y salió mal.",
        "Con un pixel de vida en top.",
    ],
    "apuesta": [
        "¿La peleabas o te ibas?",
        "¿Flasheabas ahí o te la bancabas?",
        "¿Divear a 1 de vida o baitear?",
        "¿Entrabas ahí o cedías todo?",
        "Todo o nada en ese intercambio.",
    ],
    "error_polemica": [
        "¿Skill issue o champ roto?",
        "¿Acá me regalé o el jungla durmió?",
        "¿Qué elo le das a esto?",
        "¿Para cuándo el nerf a esto?",
        "¿Culpa mía o del jungla?",
    ],
    "reaccion": [
        "Esto se descontroló en segundos.",
        "Ni yo entendí cómo zafé ahí.",
        "Y encima después me pingueaban.",
        "Lo borré en medio segundo.",
        "¿Te tilteabas si te pasaba?",
    ],
}

_SUJETOS_LOL_RE = re.compile(
    r"\b(?:aatrox|ahri|akali|akshan|alistar|ambessa|amumu|anivia|annie|aphelios|ashe|aurora|azir|bard|"
    r"blitzcrank|brand|braum|briar|caitlyn|camille|cassiopeia|corki|darius|diana|draven|ekko|elise|"
    r"evelynn|ezreal|fiddlesticks|fiora|fizz|galio|gangplank|garen|gnar|gragas|graves|gwen|hecarim|"
    r"heimerdinger|hwei|illaoi|irelia|ivern|janna|jax|jayce|jhin|jinx|kalista|karma|karthus|kassadin|"
    r"katarina|kayle|kayn|kennen|kindred|kled|leblanc|leona|lillia|lissandra|lucian|lulu|lux|malphite|"
    r"malzahar|maokai|mel|milio|mordekaiser|morgana|naafiri|nami|nasus|nautilus|neeko|nidalee|nilah|"
    r"nocturne|olaf|orianna|ornn|pantheon|poppy|pyke|qiyana|quinn|rakan|rammus|rell|renekton|rengar|"
    r"riven|rumble|ryze|samira|sejuani|senna|seraphine|sett|shaco|shen|shyvana|singed|sion|sivir|"
    r"skarner|smolder|sona|soraka|swain|sylas|syndra|taliyah|talon|taric|teemo|thresh|tristana|trundle|"
    r"tryndamere|twitch|udyr|urgot|varus|vayne|veigar|vex|vi|viego|viktor|vladimir|volibear|warwick|"
    r"wukong|xayah|xerath|yasuo|yone|yorick|yuumi|zac|zed|zeri|ziggs|zilean|zoe|zyra|zaahen|"
    r"k'sante|ksante|kai'sa|kaisa|kha'zix|khazix|lee\s+sin|master\s+yi|miss\s+fortune|rek'sai|reksai|"
    r"vel'koz|velkoz|cho'gath|chogath|kog'maw|kogmaw|bel'veth|belveth|xin\s+zhao|jarvan\s+iv|jarvan|"
    r"dr\.?\s*mundo|tahm\s+kench|twisted\s+fate|aurelion\s+sol|renata\s+glasc|"
    r"adc|jungla|jg|top|toplaner|mid|supp|support|bot|rival|enemigo)\b",
    flags=re.IGNORECASE,
)


def normalizar_hashtag(tag: Any) -> str:
    """Normaliza un token de hashtag conservando letras, números, tildes y guion bajo."""
    raw = str(tag or "").strip()
    if not raw:
        return ""
    raw = raw.lstrip("#").strip(".,;:!?()[]{}\"'«»“”‘’")
    cuerpo = re.sub(r"[^A-Za-z0-9Á-ÿ_]", "", raw)
    return f"#{cuerpo}" if cuerpo else ""


def es_hashtag_valido(
    tag: Any,
    incluir_shorts: bool = True,
    permitir_relleno_tiktok: bool = False,
) -> bool:
    """Valida que un hashtag no sea ruido numérico (#67), de 1 carácter ni basura."""
    norm = normalizar_hashtag(tag)
    if not norm or len(norm) <= 2:
        return False
    cuerpo = norm[1:]
    # Rechazar tags compuestos únicamente por dígitos o guiones bajos (ej. #67, #2026, #1_2)
    if re.fullmatch(r"[\d_]+", cuerpo):
        return False
    low = norm.lower()
    if low in _HASHTAGS_BASURA:
        return False
    letras = sum(1 for ch in cuerpo if ch.isalpha())
    # Exigir al menos 2 letras reales (excepto duelos clásicos tipo #1v2..#1v5)
    if letras < 2 and not re.fullmatch(r"[1-5]v[1-5]", cuerpo.lower()):
        return False
    if not incluir_shorts and low == "#shorts":
        return False
    if not incluir_shorts and not permitir_relleno_tiktok and low in _HASHTAGS_RELLENO_TIKTOK:
        return False
    return True


def filtrar_hashtags(
    hashtags: Any,
    incluir_shorts: bool = True,
    max_tags: int | None = None,
    permitir_relleno_tiktok: bool = False,
) -> list[str]:
    """Filtra hashtags inválidos/basura y deduplica case-insensitive manteniendo el orden."""
    if isinstance(hashtags, str):
        crudos = hashtags.replace(",", " ").split()
    elif isinstance(hashtags, (list, tuple, set)):
        crudos = []
        for item in hashtags:
            crudos.extend(str(item or "").replace(",", " ").split())
    else:
        crudos = []

    salida: list[str] = []
    vistos: set[str] = set()
    for item in crudos:
        norm = normalizar_hashtag(item)
        if not norm or not es_hashtag_valido(
            norm,
            incluir_shorts=incluir_shorts,
            permitir_relleno_tiktok=permitir_relleno_tiktok,
        ):
            continue
        low = norm.lower()
        if low in vistos:
            continue
        vistos.add(low)
        salida.append(norm)
        if max_tags is not None and len(salida) >= max_tags:
            break
    return salida


def limpiar_hashtags_en_texto(
    texto: Any,
    incluir_shorts: bool = True,
    permitir_relleno_tiktok: bool = False,
) -> str:
    """Limpia hashtags basura (#67, 1 char) y duplicados case-insensitive dentro de descripciones/captions."""
    raw = str(texto or "")
    if "#" not in raw:
        return raw
    vistos: set[str] = set()
    lineas_out: list[str] = []
    patron_tag = re.compile(r"(^|(?<=\s))#([^\s#]+)")

    for ln in raw.splitlines():
        tenia_tag = bool(patron_tag.search(ln))

        def _reemplazar(m: re.Match[str]) -> str:
            token = "#" + m.group(2)
            # Conservar puntuación final pegada si no forma parte del tag
            cola = ""
            while token and len(token) > 1 and token[-1] in ".,;:!?)":
                cola = token[-1] + cola
                token = token[:-1]
            norm = normalizar_hashtag(token)
            if not norm or not es_hashtag_valido(
                norm,
                incluir_shorts=incluir_shorts,
                permitir_relleno_tiktok=permitir_relleno_tiktok,
            ):
                return ""
            low = norm.lower()
            if low in vistos:
                return ""
            vistos.add(low)
            return norm + cola

        nueva = patron_tag.sub(_reemplazar, ln)
        nueva = re.sub(r"[ \t]{2,}", " ", nueva).strip() if tenia_tag else nueva
        if tenia_tag and not nueva:
            continue
        lineas_out.append(nueva)
    return "\n".join(lineas_out).strip()


def _sin_tildes_basico(texto: str) -> str:
    return (
        str(texto or "")
        .replace("á", "a")
        .replace("é", "e")
        .replace("í", "i")
        .replace("ó", "o")
        .replace("ú", "u")
        .replace("ü", "u")
    )


def _extraer_nucleo_copy(texto: Any) -> str:
    """Extrae la frase nuclear de un título/gancho sin envoltorios '<Campeón> <Jugada>:' ni '| LoL'."""
    s = _limpiar_emojis_overlay(str(texto or ""))
    s = re.sub(r"#\S+", "", s)
    s = re.sub(r"\s*\|\s*LoL\s*$", "", s, flags=re.IGNORECASE).strip()
    # Quitar prefijo "<Campeón> [Jugada]: " si la parte derecha tiene contenido propio
    if ":" in s:
        izq, der = s.split(":", 1)
        if len(izq.split()) <= 4 and len(der.strip()) >= 8:
            s = der.strip()
    return re.sub(r"\s+", " ", s).strip()


def normalizar_angulo_copy(angulo: Any) -> str:
    a = _sin_tildes_basico(str(angulo or "").strip().lower())
    if a in ("desventaja",):
        return "desventaja"
    if a in ("apuesta",):
        return "apuesta"
    if a in ("error_polemica", "error/polemica", "error", "polemica"):
        return "error_polemica"
    if a in ("reaccion", "humor"):
        return "reaccion"
    return "reaccion"


def clasificar_angulo_copy(texto: Any) -> str:
    """Clasifica un título/gancho/CTA en uno de los 4 ángulos: desventaja, apuesta, error_polemica, reaccion."""
    nucleo = _sin_tildes_basico(_extraer_nucleo_copy(texto).lower())
    if not nucleo:
        return "reaccion"
    if any(
        k in nucleo
        for k in (
            "1v2",
            "1v3",
            "1v4",
            "1v5",
            "2v1",
            "3v1",
            "1vs2",
            "1vs3",
            "1 vs 2",
            "1 vs 3",
            "5 contra",
            "contra todos",
            "gank",
            "dive",
            "1 de vida",
            "un pixel",
            "pixel de vida",
            "sin vida",
            "sin flash",
            "sin mana",
            "desventaja",
            "rodeado",
            "emboscada",
            "caen de a",
            "imposible zafar",
        )
    ):
        return "desventaja"
    if any(
        k in nucleo
        for k in (
            "la peleabas o",
            "lo peleabas o",
            "flasheabas ahi o",
            "te la bancabas",
            "o baitear",
            "cedias",
            "te quedabas",
            "entrabas ahi o",
            "todo o nada",
            "me la jugue",
            "apuesta",
            "riesgo",
            "que hacias",
        )
    ):
        return "apuesta"
    if any(
        k in nucleo
        for k in (
            "en que pensaba",
            "que pensaba",
            "que quiso hacer",
            "que queria hacer",
            "que intento hacer",
            "que estaba haciendo",
            "por que no flasheo",
            "me regale",
            "se regalo",
            "se regalaron",
            "durmio",
            "culpa",
            "troleo",
            "broken",
            "champ roto",
            "esta roto",
            "nerf",
            "balanceado",
            "skill issue",
            "que elo",
            "adivinas el elo",
            "asi juegan",
            "fail",
            "un error y",
        )
    ):
        return "error_polemica"
    return "reaccion"


def detectar_patron_plantilla(texto: Any) -> str:
    """Detecta la familia estructural/plantilla para frenar preguntas o frases calcadas seguidas."""
    nucleo_raw = _extraer_nucleo_copy(texto)
    nucleo = _sin_tildes_basico(nucleo_raw.lower()).strip()
    if not nucleo:
        return ""
    es_pregunta = "?" in nucleo_raw or nucleo_raw.strip().startswith("¿")
    limpio = re.sub(r"[¿?¡!.,;:\"'()\[\]]", " ", nucleo)
    limpio = re.sub(r"\s+", " ", limpio).strip()

    if re.search(
        r"\b(?:en que pensaba|que pensaba|que quiso hacer|que queria hacer|que intento hacer|"
        r"que estaba haciendo|que hacia|adonde iba|a donde iba|por que hizo eso|por que entro|"
        r"como fallo eso|que fue ese)\b",
        limpio,
    ):
        return "plantilla_pregunta_error_rival"
    if re.search(r"\b(?:broken\s+champ|champ\s+roto|esta\s+roto|rotisimo|para\s+cuando\s+el\s+nerf)\b", limpio):
        return "plantilla_champ_roto"
    if es_pregunta and re.search(
        r"\b(?:peleabas|flasheabas|bancabas|baitear|cedias|quedabas|entrabas)\b.*\bo\b",
        limpio,
    ):
        return "plantilla_dilema_apuesta"
    if es_pregunta and re.search(r"\b(?:me regale|se regalo|se regalaron|culpa|durmio)\b", limpio):
        return "plantilla_culpa_regalo"
    if es_pregunta and re.search(r"\b(?:que elo|adivinas el elo|asi juegan los)\b", limpio):
        return "plantilla_pregunta_elo"
    if es_pregunta and re.search(r"\b(?:skill issue)\b", limpio):
        return "plantilla_skill_issue"
    if re.search(r"^viste este\b", limpio):
        return "plantilla_viste_jugada"
    if re.search(r"\bno (?:lo|se) (?:vio venir|esperaba)\b", limpio):
        return "plantilla_no_vio_venir"

    # Esqueleto normalizado reemplazando campeones, roles, jugadas y números
    esq = _SUJETOS_LOL_RE.sub("<sujeto>", limpio)
    esq = re.sub(
        r"\b(?:solo\s*kill|double\s*kill|triple\s*kill|quadra\s*kill|pentakill|outplay|teamfight|"
        r"robo\s+de\s+objetivo|jugada\s+destacada|jugada\s+clave|jugada)\b",
        "<jugada>",
        esq,
    )
    esq = re.sub(r"\b(?:ese|esa|este|esta|el|la|mi|tu|un|una)\s+<sujeto>", "<sujeto>", esq)
    esq = re.sub(r"\b\d+\b", "<n>", esq)
    esq = re.sub(r"\s+", " ", esq).strip()
    return f"q:{esq}" if es_pregunta else f"s:{esq}"


def _resolver_base_dir_historial(base_dir: Any = None) -> Path:
    if base_dir is not None:
        return Path(base_dir)
    import sys as _sys_h

    for mod_name in ("publicador", "generador_copy", "config_utils"):
        mod = _sys_h.modules.get(mod_name)
        if mod is not None and getattr(mod, "BASE_DIR", None) is not None:
            try:
                return Path(getattr(mod, "BASE_DIR"))
            except Exception:
                pass
    try:
        return Path(CONFIG_PATH).resolve().parent
    except Exception:
        return LOGS_DIR.parent


def obtener_historial_copy_reciente(base_dir: Any = None, limite: int = 30) -> dict[str, list[str]]:
    """Lee títulos, ganchos, CTAs y campeones recientes desde publicaciones.json y metricas_clips.jsonl.

    Tolera archivos inexistentes, vacíos o líneas/JSON corruptos sin lanzar excepciones.
    """
    max_n = max(1, int(limite or 30))
    base = _resolver_base_dir_historial(base_dir)

    eventos: list[dict[str, str]] = []

    def _agregar_registro(d: Any, clave_hint: str = "") -> None:
        if not isinstance(d, dict):
            return
        titulo = ""
        for k in ("titulo_yt", "youtube_titulo", "titulo_youtube", "titulo", "title"):
            val = d.get(k)
            if isinstance(val, str) and val.strip():
                titulo = val.strip()
                break
        gancho = ""
        for k in ("gancho_overlay", "gancho", "gancho_tiktok", "gancho_video", "texto_portada", "hook_texto", "titulo_tiktok"):
            val = d.get(k)
            if isinstance(val, str) and val.strip():
                gancho = val.strip()
                break
        if not gancho:
            for k in ("caption_tiktok", "tiktok_texto", "caption"):
                val = d.get(k)
                if isinstance(val, str) and val.strip():
                    primera_ln = val.strip().splitlines()[0].strip()
                    if primera_ln and not primera_ln.startswith("#"):
                        gancho = primera_ln
                        break
        cta = ""
        for k in ("cta_overlay", "cta", "cta_debate", "cta_sugerido", "comentario_youtube"):
            val = d.get(k)
            if isinstance(val, str) and val.strip():
                cta = val.strip()
                break
        campeon = ""
        for k in ("campeon", "champion"):
            val = d.get(k)
            if isinstance(val, str) and val.strip():
                campeon = val.strip()
                break
        if not campeon:
            texto_busq = " ".join(x for x in (clave_hint, str(d.get("clip_archivo") or ""), titulo) if x)
            m_ch = _SUJETOS_LOL_RE.search(texto_busq)
            if m_ch and m_ch.group(0).lower() not in ("adc", "jungla", "jg", "top", "toplaner", "mid", "supp", "support", "bot", "rival", "enemigo"):
                campeon = m_ch.group(0).strip()

        if any((titulo, gancho, cta, campeon)):
            eventos.append(
                {
                    "titulo": titulo,
                    "gancho": gancho,
                    "cta": cta,
                    "campeon": campeon,
                }
            )

    # 1) publicaciones.json (y respaldo .bak si el principal falla)
    rutas_pub: list[Path] = []
    if base_dir is None:
        import sys as _sys_p
        _pub_mod = _sys_p.modules.get("publicador")
        if _pub_mod is not None and getattr(_pub_mod, "REGISTRO_PATH", None) is not None:
            try:
                rp = Path(getattr(_pub_mod, "REGISTRO_PATH"))
                if rp not in rutas_pub:
                    rutas_pub.append(rp)
            except Exception:
                pass
    cand_pub = base / "publicaciones.json"
    if cand_pub not in rutas_pub:
        rutas_pub.append(cand_pub)

    for rp in rutas_pub:
        data_pub = None
        for intento_p in (rp, rp.with_name(rp.name + ".bak")):
            if not intento_p.exists():
                continue
            try:
                data_pub = json.loads(intento_p.read_text(encoding="utf-8", errors="replace"))
                break
            except Exception:
                data_pub = None
        if isinstance(data_pub, dict):
            clips_obj = data_pub.get("clips")
            if isinstance(clips_obj, dict):
                for clave, info in clips_obj.items():
                    if not isinstance(info, dict):
                        continue
                    combinado: dict[str, Any] = dict(info)
                    for plat in ("youtube", "tiktok"):
                        sub = info.get(plat)
                        if isinstance(sub, dict):
                            for sk, sv in sub.items():
                                if sv and sk not in combinado:
                                    combinado[sk] = sv
                    # Intentar enriquecer desde metadata.json si el clip archivado/en cola está en disco
                    if not (combinado.get("titulo") or combinado.get("titulo_yt") or combinado.get("gancho")):
                        for subdir in ("Clips_Publicados", "Clips_Para_Publicar"):
                            meta_cand = base / subdir / str(clave) / "metadata.json"
                            if meta_cand.is_file():
                                try:
                                    md = json.loads(meta_cand.read_text(encoding="utf-8", errors="replace"))
                                    if isinstance(md, dict):
                                        for mk, mv in md.items():
                                            if mv and mk not in combinado:
                                                combinado[mk] = mv
                                        break
                                except Exception:
                                    pass
                    _agregar_registro(combinado, clave_hint=str(clave))
            elif isinstance(clips_obj, list):
                for item in clips_obj:
                    _agregar_registro(item)
        elif isinstance(data_pub, list):
            for item in data_pub:
                _agregar_registro(item)

    # 2) metricas_clips.jsonl (tolera líneas corruptas)
    rutas_metricas: list[Path] = []
    for cand_m in (base / "logs" / "metricas_clips.jsonl", base / "metricas_clips.jsonl"):
        if cand_m not in rutas_metricas:
            rutas_metricas.append(cand_m)
    if base_dir is None and METRICAS_CLIPS_PATH not in rutas_metricas:
        rutas_metricas.append(METRICAS_CLIPS_PATH)

    for mp in rutas_metricas:
        if not mp.is_file():
            continue
        try:
            contenido = mp.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        for linea in contenido.splitlines():
            ls = linea.strip()
            if not ls:
                continue
            try:
                obj = json.loads(ls)
            except Exception:
                continue
            if isinstance(obj, dict):
                _agregar_registro(obj)

    recientes_ev = eventos[-max_n:]

    def _lista_reciente_unica(campo_ev: str) -> list[str]:
        out: list[str] = []
        for ev in eventos:
            val = str(ev.get(campo_ev) or "").strip()
            if not val:
                continue
            low = val.lower()
            out = [x for x in out if x.lower() != low]
            out.append(val)
        return out[-max_n:]

    patrones: list[str] = []
    angulos: list[str] = []
    campeones_seq: list[str] = []
    for ev in recientes_ev:
        ref_txt = ev.get("gancho") or ev.get("titulo") or ev.get("cta") or ""
        if ref_txt:
            pat = detectar_patron_plantilla(ref_txt)
            if pat:
                patrones.append(pat)
            angulos.append(clasificar_angulo_copy(ref_txt))
        ch = str(ev.get("campeon") or "").strip()
        if ch:
            campeones_seq.append(ch)

    return {
        "titulos": _lista_reciente_unica("titulo"),
        "ganchos": _lista_reciente_unica("gancho"),
        "ctas": _lista_reciente_unica("cta"),
        "campeones": campeones_seq[-max_n:],
        "patrones": patrones[-max_n:],
        "angulos": angulos[-max_n:],
    }


def es_copy_repetido_o_similar(
    texto: Any,
    historial: dict | list | set | None,
    umbral: float = 0.78,
    chequear_plantilla: bool = True,
) -> bool:
    """True si `texto` repite literal/alta similitud o calca la plantilla de los clips recientes."""
    cand_raw = str(texto or "").strip()
    if not cand_raw:
        return False
    cand_nucleo = _extraer_nucleo_copy(cand_raw)
    if not cand_nucleo:
        return False

    if isinstance(historial, dict):
        refs = list(historial.get("titulos") or []) + list(historial.get("ganchos") or [])
        patrones_hist = list(historial.get("patrones") or [])
    elif isinstance(historial, (list, tuple, set)):
        refs = [str(x) for x in historial if str(x or "").strip()]
        patrones_hist = [detectar_patron_plantilla(x) for x in refs if detectar_patron_plantilla(x)]
    else:
        return False

    for ref in refs:
        ref_str = str(ref or "").strip()
        if not ref_str:
            continue
        if gancho_identico_o_similar(cand_raw, [ref_str], umbral=umbral):
            return True
        ref_nucleo = _extraer_nucleo_copy(ref_str)
        if ref_nucleo and gancho_identico_o_similar(cand_nucleo, [ref_nucleo], umbral=umbral):
            return True

    if chequear_plantilla and patrones_hist:
        pat_cand = detectar_patron_plantilla(cand_nucleo)
        if pat_cand:
            # Si calca exactamente la última plantilla o ya salió >=2 veces en las últimas 6
            ultimos = patrones_hist[-6:]
            if patrones_hist[-1] == pat_cand:
                return True
            if sum(1 for p in ultimos if p == pat_cand) >= 2:
                return True
    return False


def elegir_siguiente_angulo(historial: dict | None = None, preferido: str = "") -> str:
    """Determina el próximo ángulo óptimo forzando rotación entre desventaja, apuesta, error_polemica, reaccion."""
    angulos_recientes = list((historial or {}).get("angulos") or [])
    pref = normalizar_angulo_copy(preferido) if preferido else ""
    if not angulos_recientes:
        return pref if pref in ANGULOS_COPY else ANGULOS_COPY[0]

    ultimo = angulos_recientes[-1]
    ventana = angulos_recientes[-4:]
    if pref in ANGULOS_COPY and pref != ultimo and ventana.count(pref) == 0:
        return pref

    # Elegir el ángulo menos usado en la ventana reciente que sea distinto al último
    candidatos = [a for a in ANGULOS_COPY if a != ultimo]
    idx_ultimo = ANGULOS_COPY.index(ultimo) if ultimo in ANGULOS_COPY else -1
    orden_ciclico = [
        ANGULOS_COPY[(idx_ultimo + paso) % len(ANGULOS_COPY)]
        for paso in range(1, len(ANGULOS_COPY) + 1)
        if ANGULOS_COPY[(idx_ultimo + paso) % len(ANGULOS_COPY)] != ultimo
    ]
    candidatos_ord = orden_ciclico or candidatos
    candidatos_ord.sort(key=lambda a: (ventana.count(a), orden_ciclico.index(a) if a in orden_ciclico else 0))
    return candidatos_ord[0]


def _bonus_analytics(texto: str, angulo: str, pesos: dict | None) -> float:
    """Ajuste suave (máx. ±12 pts) según rendimiento real importado de CSV. Neutro sin datos."""
    if not isinstance(pesos, dict) or not pesos.get("hay_datos"):
        return 0.0
    try:
        import analytics_csv as _ac
        w_ang = float((pesos.get("pesos_angulo") or {}).get(angulo, 1.0))
        w_gan = float((pesos.get("pesos_gancho") or {}).get(_ac.clasificar_tipo_gancho(texto, angulo), 1.0))
        return max(-12.0, min(12.0, (w_ang - 1.0) * 20.0 + (w_gan - 1.0) * 20.0))
    except Exception:
        return 0.0


def puntuar_candidato_copy(
    texto: Any,
    historial: dict | None = None,
    angulo_objetivo: str = "",
    usados: set | list | None = None,
    pesos_analytics: dict | None = None,
) -> float:
    """Puntúa un candidato penalizando repetición literal, plantilla calcada y ángulo estancado."""
    s = str(texto or "").strip()
    if not s:
        return -999.0
    hist = historial if isinstance(historial, dict) else {}
    score = 0.0
    if usados:
        usados_low = {str(u or "").strip().lower() for u in usados}
        if s.lower() in usados_low or _extraer_nucleo_copy(s).lower() in usados_low:
            score -= 120.0

    if es_copy_repetido_o_similar(s, hist, umbral=0.78, chequear_plantilla=False):
        score -= 100.0

    pat = detectar_patron_plantilla(s)
    patrones_hist = list(hist.get("patrones") or [])
    if pat and patrones_hist:
        if patrones_hist[-1] == pat:
            score -= 55.0
        cuenta_pat = sum(1 for p in patrones_hist[-6:] if p == pat)
        if cuenta_pat >= 2:
            score -= 35.0 * cuenta_pat

    ang = clasificar_angulo_copy(s)
    angulos_hist = list(hist.get("angulos") or [])
    if angulos_hist:
        if angulos_hist[-1] == ang:
            score -= 25.0
        if len(angulos_hist) >= 2 and angulos_hist[-1] == ang and angulos_hist[-2] == ang:
            score -= 25.0

    objetivo = angulo_objetivo or elegir_siguiente_angulo(hist)
    if ang == objetivo:
        score += 22.0
    elif ang not in angulos_hist[-2:]:
        score += 10.0
    score += _bonus_analytics(s, ang, pesos_analytics)
    return score


def seleccionar_gancho(
    candidatos: list[str] | tuple[str, ...] | None = None,
    historial: dict | None = None,
    base_dir: Any = None,
    categoria: str = "solokill",
    campeon: str = "",
    contexto: str = "",
    usados: set | list | None = None,
    angulo_preferido: str = "",
    pesos_analytics: dict | None = None,
) -> str:
    """Selecciona el mejor gancho descartando repeticiones/plantillas calcadas y rotando ángulos."""
    hist = historial if isinstance(historial, dict) else obtener_historial_copy_reciente(base_dir=base_dir)
    objetivo = elegir_siguiente_angulo(hist, preferido=angulo_preferido)
    if pesos_analytics is None and base_dir is not None:
        try:
            import analytics_csv as _ac
            pesos_analytics = _ac.obtener_pesos_analytics(base_dir=base_dir)
        except Exception:
            pesos_analytics = None

    limpios_cand: list[str] = []
    vistos: set[str] = set()
    for c in (candidatos or []):
        s = _limpiar_emojis_overlay(" ".join(str(c or "").split())).strip()
        if not s or s.lower() in vistos:
            continue
        vistos.add(s.lower())
        limpios_cand.append(s)

    if limpios_cand:
        evaluados = [
            (puntuar_candidato_copy(c, hist, angulo_objetivo=objetivo, usados=usados, pesos_analytics=pesos_analytics), idx, c)
            for idx, c in enumerate(limpios_cand)
        ]
        evaluados.sort(key=lambda item: (-item[0], item[1]))
        # Si hay al menos una alternativa limpia (sin repetición literal ni plantilla calcada), elegirla
        if evaluados[0][0] > -40.0:
            return evaluados[0][2]

    # Construir pool de respaldo con rotación de ángulos
    pool: list[str] = []
    idx_ang = ANGULOS_COPY.index(objetivo) if objetivo in ANGULOS_COPY else 0
    for paso in range(len(ANGULOS_COPY)):
        ang_act = ANGULOS_COPY[(idx_ang + paso) % len(ANGULOS_COPY)]
        pool.extend(BANCO_GANCHOS_POR_ANGULO.get(ang_act, []))

    if banco_estilo is not None and hasattr(banco_estilo, "obtener_pool_ganchos_fallback"):
        try:
            pool.extend(banco_estilo.obtener_pool_ganchos_fallback() or [])
        except Exception:
            pass

    cat = str(categoria or "solokill").lower().strip()
    if cat not in BANCO_FALLBACK:
        cat = categoria_evento(" ".join([cat, str(contexto or "")]))
    pool.extend(BANCO_FALLBACK.get(cat, BANCO_FALLBACK["solokill"]))
    if campeon:
        ch = str(campeon).strip()
        pool.extend(
            [
                f"1v2 con {ch} al límite.",
                f"¿La peleabas así con {ch}?",
                f"Ni con {ch} se zafa así.",
            ]
        )

    dedup_pool: list[str] = []
    vistos_p: set[str] = set()
    for p in pool:
        s = _limpiar_emojis_overlay(" ".join(str(p or "").split())).strip()
        if not s or len(s) > MAX_TEXTO_PORTADA or s.lower() in vistos_p:
            continue
        vistos_p.add(s.lower())
        dedup_pool.append(s)

    evaluados_p = [
        (puntuar_candidato_copy(c, hist, angulo_objetivo=objetivo, usados=usados, pesos_analytics=pesos_analytics), idx, c)
        for idx, c in enumerate(dedup_pool)
    ]
    evaluados_p.sort(key=lambda item: (-item[0], item[1]))
    if evaluados_p:
        return evaluados_p[0][2]
    return limpios_cand[0] if limpios_cand else "Esto se descontroló en segundos."


def construir_titulo_youtube(
    campeon: str = "",
    jugada: str = "",
    gancho: str = "",
    max_len: int = MAX_TITULO_YT,
    historial: dict | None = None,
    base_dir: Any = None,
    alternativas: list[str] | None = None,
) -> str:
    """Construye el título de YouTube evitando repeticiones literales o plantillas calcadas recientes."""
    hist = historial if isinstance(historial, dict) else obtener_historial_copy_reciente(base_dir=base_dir)
    gancho_limpio = _limpiar_emojis_overlay(str(gancho or "")).strip()
    titulo_cand = generar_titulo_yt(campeon, jugada, gancho_limpio, max_len=max_len)

    hay_hist = bool(hist.get("titulos") or hist.get("ganchos"))
    if hay_hist and (
        (gancho_limpio and es_copy_repetido_o_similar(gancho_limpio, hist))
        or es_copy_repetido_o_similar(titulo_cand, hist)
    ):
        cands_alt = [str(a).strip() for a in (alternativas or []) if str(a).strip()]
        nuevo_gancho = seleccionar_gancho(
            candidatos=cands_alt or None,
            historial=hist,
            base_dir=base_dir,
            categoria=categoria_evento(jugada),
            campeon=campeon,
            contexto=jugada,
        )
        titulo_cand = generar_titulo_yt(campeon, jugada, nuevo_gancho, max_len=max_len)

    return titulo_cand


def _extraer_mencion_canal(link: str, cta_actual: str = "") -> str:
    """Convierte un link de canal (desde config.json) en una mención limpia sin URLs ni duplicados."""
    url = str(link or "").strip()
    if not url:
        return ""
    m = re.search(r"twitch\.tv/([A-Za-z0-9_]+)", url, re.IGNORECASE)
    if m:
        canal = m.group(1)
        if canal.lower() in str(cta_actual or "").lower():
            return ""
        if "streams en vivo" in str(cta_actual or "").lower():
            return f"Twitch: {canal}"
        return f"Streams en vivo en Twitch: {canal}"
    limpio = re.sub(r"https?://", "", url).strip().rstrip("/")
    if not limpio or limpio.lower() in str(cta_actual or "").lower():
        return ""
    return limpio


def _limpiar_cta_unico(cta: str) -> str:
    """Limpia un CTA único eliminando emojis, URLs crudas y frases consecutivas repetidas."""
    s = _limpiar_emojis_overlay(cta or "")
    s = re.sub(
        r"https?://\S+",
        lambda m: _extraer_mencion_canal(m.group(0)) or re.sub(r"https?://", "", m.group(0)).strip("/"),
        s,
    )
    partes = re.split(r"(?<=[.!?])\s+", s)
    vistos: set[str] = set()
    salida: list[str] = []
    for p in partes:
        k = p.strip().lower()
        if not k or k in vistos:
            continue
        vistos.add(k)
        salida.append(p.strip())
    return " ".join(salida).strip()


def _construir_hashtags_relevantes(campeon: str = "", hashtags_extra: Any = None, incluir_shorts: bool = False, max_tags: int = 5) -> list[str]:
    """Arma hashtags relevantes del juego y campeón, filtrando ruido (#67, 1 char) y relleno (#parati)."""
    tags: list[str] = []
    seen: set[str] = set()

    def _add(tag: str) -> None:
        norm = normalizar_hashtag(tag)
        if not norm or not es_hashtag_valido(norm, incluir_shorts=incluir_shorts):
            return
        low = norm.lower()
        if low in seen:
            return
        seen.add(low)
        tags.append(norm)

    # 1) Campeón del clip primero (si existe y es válido)
    champ_clean = re.sub(r"[^A-Za-z0-9Á-ÿ]", "", str(campeon or "").strip()).lower()
    if champ_clean:
        _add(f"#{champ_clean}")

    # 2) Hashtags configurados por el usuario (config.json -> hashtags_base)
    extras_validos = filtrar_hashtags(hashtags_extra, incluir_shorts=incluir_shorts)
    for ex in extras_validos:
        _add(ex)

    # 3) Respaldo mínimo si no vinieron hashtags válidos de config
    if not extras_validos:
        for fallback_tag in ("#leagueoflegends", "#lol", "#toplane", "#lollatam"):
            _add(fallback_tag)

    # 4) En YouTube Shorts asegurar #Shorts dentro del tope
    if incluir_shorts:
        if "#shorts" not in seen:
            if len(tags) >= max_tags:
                tags = tags[: max(0, max_tags - 1)]
            tags.append("#Shorts")
    return tags[:max_tags]


def construir_caption_tiktok(
    gancho_o_titulo: str,
    descripcion: str = "",
    cta: str = "",
    link_canal: str = "",
    campeon: str = "",
    hashtags: Any = None,
    historial: dict | None = None,
    base_dir: Any = None,
) -> str:
    """Arma Caption TikTok ágil (2-3 líneas limpias), sin muro de texto, repeticiones ni hashtags basura."""
    bloques: list[str] = []

    linea1 = _limpiar_emojis_overlay(re.sub(r"_+", " ", str(gancho_o_titulo or ""))).strip()
    linea1 = re.sub(r"#\S+", "", linea1).strip()
    # Quitar sufijo típico de YouTube ("| LoL") si vino desde un título YT
    linea1 = re.sub(r"\s*\|\s*LoL\s*$", "", linea1, flags=re.IGNORECASE).strip()

    hist = historial if isinstance(historial, dict) else obtener_historial_copy_reciente(base_dir=base_dir)
    if linea1 and (hist.get("titulos") or hist.get("ganchos")) and es_copy_repetido_o_similar(linea1, hist):
        linea1 = seleccionar_gancho(
            candidatos=None,
            historial=hist,
            base_dir=base_dir,
            categoria=categoria_evento(descripcion or linea1),
            campeon=campeon,
            contexto=descripcion,
        )

    if linea1:
        bloques.append(linea1)

    desc_limpia = _limpiar_desc_base(descripcion)
    es_duplicada = (
        not desc_limpia
        or (
            bool(linea1)
            and (
                desc_limpia.lower() == linea1.lower()
                or desc_limpia.lower() in linea1.lower()
                or linea1.lower() in desc_limpia.lower()
                or similitud_ganchos(desc_limpia, linea1) > 0.80
            )
        )
    )
    # En TikTok solo sumar descripción si es breve (<=90 chars) y aporta algo distinto
    if not es_duplicada and len(desc_limpia) <= 90:
        bloques.append(desc_limpia)

    cta_limpio = _limpiar_cta_unico(cta)
    mencion = _extraer_mencion_canal(link_canal, cta_actual=cta_limpio)
    if mencion and mencion.lower().startswith("streams en vivo en twitch:"):
        mencion_corta = mencion.replace("Streams en vivo en ", "", 1)
    else:
        mencion_corta = mencion

    if cta_limpio and mencion_corta and len(cta_limpio) + len(mencion_corta) + 3 <= 78:
        bloque_cta = f"{cta_limpio} · {mencion_corta}"
    else:
        bloque_cta = "\n".join(x for x in (cta_limpio, mencion_corta) if x).strip()

    if bloque_cta and (not linea1 or bloque_cta.lower() != linea1.lower()):
        bloques.append(bloque_cta)

    tags = _construir_hashtags_relevantes(campeon=campeon, hashtags_extra=hashtags, incluir_shorts=False, max_tags=5)
    if tags:
        bloques.append(" ".join(tags))

    caption = "\n".join(bloques).strip()
    if len(caption) > 2200:
        caption = caption[:2197].rstrip() + "..."
    return caption


def _norm_clave_dedup_yt(linea: str) -> str:
    """Normaliza una línea para detectar duplicados equivalentes (sin tildes, minúsculas, espacios colapsados)."""
    s = str(linea or "").strip().lower()
    s = (
        s.replace("á", "a")
        .replace("é", "e")
        .replace("í", "i")
        .replace("ó", "o")
        .replace("ú", "u")
        .replace("ü", "u")
    )
    return re.sub(r"\s+", " ", s).strip(" .!?,;:-")


def deduplicar_descripcion_youtube(texto: Any) -> str:
    """Elimina líneas repetidas o equivalentes de 'Seguime para más...' y 'Streams en vivo' en descripciones YT."""
    raw = str(texto or "")
    if not raw.strip():
        return ""

    resultado: list[str] = []
    claves_vistas: set[str] = set()
    idx_seguime: int | None = None
    idx_streams: int | None = None

    for ln in raw.splitlines():
        limpia = _limpiar_emojis_overlay(ln).strip()
        if not limpia:
            # Preservar a lo sumo una línea en blanco separadora (ej. antes de hashtags)
            if resultado and resultado[-1] != "":
                resultado.append("")
            continue

        clave = _norm_clave_dedup_yt(limpia)
        if not clave or clave in claves_vistas:
            continue

        es_seguime = (
            clave.startswith("seguime para")
            or clave.startswith("sigueme para")
            or "seguime para mas" in clave
            or "sigueme para mas" in clave
        )
        es_streams = clave.startswith("streams en vivo") or clave.startswith("stream en vivo")

        if es_seguime:
            if idx_seguime is not None:
                prev = resultado[idx_seguime]
                # Conservar la versión más completa (ej. con link o más larga)
                prev_tiene_url = "http://" in prev.lower() or "https://" in prev.lower()
                curr_tiene_url = "http://" in limpia.lower() or "https://" in limpia.lower()
                if (curr_tiene_url and not prev_tiene_url) or (
                    curr_tiene_url == prev_tiene_url and len(limpia) > len(prev)
                ):
                    resultado[idx_seguime] = limpia
                    claves_vistas.add(clave)
                continue
            idx_seguime = len(resultado)
            resultado.append(limpia)
            claves_vistas.add(clave)
            continue

        if es_streams:
            if idx_streams is not None:
                prev = resultado[idx_streams]
                prev_tiene_url = "http://" in prev.lower() or "https://" in prev.lower()
                curr_tiene_url = "http://" in limpia.lower() or "https://" in limpia.lower()
                if (curr_tiene_url and not prev_tiene_url) or (
                    curr_tiene_url == prev_tiene_url and len(limpia) > len(prev)
                ):
                    resultado[idx_streams] = limpia
                    claves_vistas.add(clave)
                continue
            idx_streams = len(resultado)
            resultado.append(limpia)
            claves_vistas.add(clave)
            continue

        resultado.append(limpia)
        claves_vistas.add(clave)

    while resultado and resultado[-1] == "":
        resultado.pop()
    return "\n".join(resultado).strip()


def construir_descripcion_youtube(
    descripcion: str = "",
    cta: str = "",
    link_canal: str = "",
    campeon: str = "",
    hashtags: Any = None,
    titulo: str = "",
) -> str:
    """Arma Descripción YouTube limpia, preservando saltos de línea y sin duplicar título/CTAs."""
    lineas: list[str] = []
    desc_limpia = _limpiar_desc_base(descripcion)
    tit_limpio = _limpiar_emojis_overlay(str(titulo or "")).strip()
    tit_base = re.sub(r"\s*\|\s*LoL\s*$", "", tit_limpio, flags=re.IGNORECASE).strip()

    es_duplicada = (
        not desc_limpia
        or (
            bool(tit_base)
            and (
                desc_limpia.lower() == tit_limpio.lower()
                or desc_limpia.lower() == tit_base.lower()
                or desc_limpia.lower() in tit_base.lower()
                or tit_base.lower() in desc_limpia.lower()
                or similitud_ganchos(desc_limpia, tit_base) > 0.80
            )
        )
    )
    if not es_duplicada:
        lineas.append(desc_limpia)

    cta_limpio = _limpiar_emojis_multilinea(cta)
    if cta_limpio:
        for ln_cta in cta_limpio.splitlines():
            if ln_cta and (not desc_limpia or ln_cta.lower() != desc_limpia.lower()):
                if ln_cta.lower() not in {x.lower() for x in lineas}:
                    lineas.append(ln_cta)

    link_limpio = str(link_canal or "").strip()
    if link_limpio:
        link_sin_proto = re.sub(r"^https?://", "", link_limpio, flags=re.IGNORECASE).rstrip("/").lower()
        texto_acum = "\n".join(lineas).lower()
        ya_en_cuerpo = link_limpio.lower() in texto_acum or (link_sin_proto and link_sin_proto in texto_acum)
        if not ya_en_cuerpo:
            lineas.append(f"Streams en vivo: {link_limpio}")

    tags = _construir_hashtags_relevantes(campeon=campeon, hashtags_extra=hashtags, incluir_shorts=True, max_tags=6)
    tag_str = " ".join(tags)
    cuerpo = deduplicar_descripcion_youtube("\n".join(lineas))
    if cuerpo and tag_str:
        return f"{cuerpo}\n\n{tag_str}"
    return cuerpo or tag_str



def _resolver_api_key(api_key: str = "") -> str:
    k = (api_key or "").strip()
    if k:
        return k
    k = (os.environ.get("GEMINI_API_KEY") or "").strip()
    if k:
        return k
    for cfg in (Path(CONFIG_PATH), Path.cwd() / "config.json", Path(__file__).resolve().parent / "config.json"):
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


def _http_json(url, headers, payload, timeout=20):
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
        return json.loads(raw)
    except urllib.error.HTTPError as e:
        try:
            body = e.read().decode("utf-8", errors="replace")
        except Exception:
            body = ""
        raise RuntimeError(f"{e.code} {e.reason}: {body[:300]}")
    except Exception as e:
        raise RuntimeError(str(e))


def _llamar_gemini(api_key: str, prompt: str, timeout: float = 12.0) -> str:
    gen_cfg = {
        "maxOutputTokens": 2048,
        "temperature": 0.85,
        "thinking_config": {"thinking_budget": 0},
    }
    headers = {"Content-Type": "application/json", "x-goog-api-key": api_key}
    urls = [
        "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.6-flash:generateContent",
        "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent",
        "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.8-flash:generateContent",
        "https://generativelanguage.googleapis.com/v1beta/models/gemini-flash-latest:generateContent",
    ]
    last_err = ""
    for url in urls:
        for usar_thinking in (True, False):
            cfg_actual = dict(gen_cfg) if usar_thinking else {k: v for k, v in gen_cfg.items() if k != "thinking_config"}
            body = {"contents": [{"parts": [{"text": prompt}]}], "generationConfig": cfg_actual}
            try:
                data = _http_json(url, headers, body, timeout=timeout)
                cands = data.get("candidates") or []
                if cands:
                    parts = (cands[0].get("content") or {}).get("parts") or []
                    trozos = [
                        str(p.get("text"))
                        for p in parts
                        if isinstance(p, dict) and not p.get("thought") and p.get("text")
                    ]
                    if trozos:
                        return "".join(trozos)
                if isinstance(data.get("text"), str) and data["text"]:
                    return data["text"]
                raise RuntimeError("Respuesta sin texto")
            except RuntimeError as e:
                last_err = str(e)
                if usar_thinking and ("400" in last_err or "thinking" in last_err.lower()):
                    continue
                break
    raise RuntimeError(last_err or "Gemini sin respuesta")


def _limpiar_texto_opcion(texto: Any) -> str:
    s = _limpiar_emojis_overlay(texto)
    s = s.replace("\r", " ").replace("\n", " ")
    # quitar comillas (manteniendo apóstrofes internos como en Kai'Sa)
    s = s.strip().strip("\"'«»“”‘’")
    s = s.replace("\"", "").replace("«", "").replace("»", "").replace("“", "").replace("”", "")
    # quitar tags de sonido tipo *RISA*
    s = re.sub(r"\*[^*]*\*", " ", s)
    s = re.sub(r"\[[^\]]*\]", " ", s)
    # quitar hashtags
    s = re.sub(r"#\S+", "", s)
    # quitar numeración inicial
    s = re.sub(r"^\s*(?:\d+[\.\)\-:]?|[-*•])\s*", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    # recorte inteligente a MAX_TITULO
    if len(s) > MAX_TITULO:
        corte = s[:MAX_TITULO]
        idx = corte.rfind(" ")
        if idx >= 12:
            corte = corte[:idx]
        s = corte.strip().rstrip(",;:-")
    return s


def _fallback_opciones(contexto_usuario: str, campeon: str, cantidad: int) -> list[str]:
    import random
    ctx = str(contexto_usuario or "").lower()
    champ = str(campeon or "").strip()
    if not champ:
        # intentar extraer un campeón del contexto (palabra capitalizada)
        m = re.search(r"\b([A-ZÁÉÍÓÚ][a-záéíóú]+(?:['’][A-Za-z]+)?)\b", contexto_usuario or "")
        champ = m.group(1) if m else ""

    # Plantillas dinámicas (priorizando banco_estilo si existe y encaja con el campeón)
    plantillas = []
    if banco_estilo is not None and hasattr(banco_estilo, "obtener_pool_ganchos_fallback"):
        try:
            pool_be = banco_estilo.obtener_pool_ganchos_fallback() or []
            for g_be in pool_be:
                g_str = str(g_be or "").strip()
                if not g_str:
                    continue
                if not g_str.endswith((".", "!")):
                    if len(g_str) + 1 <= MAX_TITULO:
                        g_str = g_str + "."
                plantillas.append(g_str)
        except Exception:
            pass
    if champ:
        plantillas.extend([
            f"Ese {champ} está en otro nivel.",
            f"Imposible zafar así con {champ}.",
            f"El {champ} que todos queremos.",
            f"No respetaron al {champ}.",
        ])

    if "gank" in ctx or "2v1" in ctx or "1v2" in ctx:
        plantillas.extend([
            "Le quisieron hacer el gank.",
            "1vs2 y no se inmutó.",
            "Pensaron que lo tenían.",
            "El gank que salió mal.",
        ])
    elif "fail" in ctx or "malo" in ctx or "horrible" in ctx:
        plantillas.extend([
            "El fail que dolió ver.",
            "No salió como esperaba.",
            "Un error y a la base.",
            "Nadie entendió ese flash.",
        ])
    elif "outplay" in ctx or "skill" in ctx:
        plantillas.extend([
            "Pura mecánica en segundos.",
            "Lo mandó a dormir.",
            "El outplay que nadie vio.",
            "Le rompió la cintura.",
        ])

    # Base genérica de debate si faltan (siempre <= 34 chars y válidas para overlay)
    plantillas.extend([
        "¿Acá me regalé o el jungla durmió?",
        "¿Qué elo le das a esto?",
        "¿Skill issue o champ roto?",
        "¿La peleabas o te ibas?",
        "¿Flasheabas ahí o te la bancabas?",
    ])

    random.shuffle(plantillas)
    salida: list[str] = []
    vistos = set()
    for t in plantillas:
        op = _limpiar_texto_opcion(t)
        if not op:
            continue
        key = op.lower()
        if key in vistos:
            continue
        vistos.add(key)
        salida.append(op)
        if len(salida) >= cantidad:
            break
    
    # Si aún faltan, usar banco de ganchos general
    if len(salida) < cantidad:
        pool = [g for v in BANCO_FALLBACK.values() for g in v]
        random.shuffle(pool)
        for p in pool:
            op = _limpiar_texto_opcion(p)
            if op and op.lower() not in vistos:
                vistos.add(op.lower())
                salida.append(op)
                if len(salida) >= cantidad:
                    break
                    
    return salida[:cantidad]


# Aliases de compatibilidad
validar_gancho = validar_texto_overlay
validar_gancho_overlay = validar_texto_overlay
jugada_palabras = jugada_en_palabras
jugada_palabras_por_categoria = jugada_en_palabras
palabras_jugada = jugada_en_palabras


def _parsear_opciones(texto: str, cantidad: int) -> list[str]:
    opciones: list[str] = []
    vistos = set()
    # intentar JSON
    try:
        import json as _json
        # buscar array
        m = re.search(r"\[[\s\S]*\]", texto or "")
        cand = m.group(0) if m else (texto or "")
        data = _json.loads(cand)
        if isinstance(data, list):
            for item in data:
                if isinstance(item, dict):
                    val = item.get("titulo") or item.get("title") or item.get("opcion")
                else:
                    val = item
                op = _limpiar_texto_opcion(val)
                if op and op.lower() not in vistos:
                    vistos.add(op.lower())
                    opciones.append(op)
    except Exception:
        pass
    if len(opciones) < cantidad:
        for linea in (texto or "").splitlines():
            op = _limpiar_texto_opcion(linea)
            if op and op.lower() not in vistos:
                vistos.add(op.lower())
                opciones.append(op)
            if len(opciones) >= cantidad:
                break
    return opciones


PROMPT_FEW_SHOT = """Sos un editor de clips de League of Legends que escribe ganchos cortos de debate con la voz real del creador (español rioplatense/LATAM natural, sin sonar robótico ni genérico).

INSTRUCCIÓN PRINCIPAL (OBLIGATORIA):
Interpretá y priorizá SOLO el contexto real del clip: "{contexto}".
Si el contexto menciona una situación específica (ej. "me gankearon", "Jax 1v2", "fail de flash"), el gancho DEBE basarse en eso.
PROHIBIDO inventar jugadas, campeones o hechos que no estén en el contexto/transcripción.
PROHIBIDO devolver frases pasivas genéricas ("Seguime para más contenido") o descripciones planas ("Campeón vs Campeón").

Referencia de ESTILO (priorizar preguntas cortas de debate o bando A vs. B que generen comentarios; imitar ritmo, NO copiar literalmente):
- "¿Acá me regalé o el jungla durmió?"
- "¿Qué elo le das a esto?"
- "¿Skill issue o champ roto?"
- "¿La peleabas o te ibas?"
- "¿Flasheabas ahí o te la bancabas?"

Reglas:
- Generá ganchos de máximo 34 caracteres en español LATAM (priorizando preguntas cortas de debate o bando A vs. B).
- Si existe Biblioteca de estilo del canal abajo, adoptá de forma natural su tono y muletillas sin copiar frases palabra por palabra.
- No uses llamadas pasivas ("Seguime para más", "Suscribite", "Votá abajo", "Comentá abajo") ni encuestas robóticas ("1 o 2", "A o B").
- Ortografía correcta en español: SIEMPRE con tildes y signos de apertura '¿' y '¡' en preguntas y exclamaciones.
- Sin hashtags, sin comillas y sin emojis Unicode (el texto se quema sobre el video).
- Devolvé exactamente {cantidad} opciones nuevas y distintas entre sí, una por línea, sin numeración.
"""


_INTERROGATIVOS_INICIO = {
    "que": "qué",
    "como": "cómo",
    "cuando": "cuándo",
    "donde": "dónde",
    "quien": "quién",
    "quienes": "quiénes",
    "cual": "cuál",
    "cuales": "cuáles",
    "cuanto": "cuánto",
    "cuanta": "cuánta",
    "cuantos": "cuántos",
    "cuantas": "cuántas",
}


def normalizar_ortografia_overlay(texto: str, log: bool = True) -> str:
    """Normalizacion limitada para gancho y CTA (NO adivina tildes de verbos).

    - Quita punto final suelto (conserva '?', '!', '...').
    - Restituye '¿'/'¡' si termina en '?' o '!' y loguea aviso si faltaba '¿'.
    - Pone tilde solo en interrogativos al inicio de una pregunta.
    - Mayuscula en la primera letra alfabetica.
    """
    t = re.sub(r"\s+", " ", str(texto or "")).strip()
    if not t:
        return t
    if t.endswith(".") and not t.endswith("..."):
        t = t.rstrip(".").strip()
    if not t:
        return t

    if t.endswith("?"):
        if "¿" not in t:
            if log:
                print(f"[AVISO][ORT] Pregunta sin '¿' de apertura: {t}")
            t = "¿" + t
        # Tilde solo en el interrogativo inicial de la pregunta
        m_int = re.match(r"^(¿\s*)([A-Za-zÁÉÍÓÚáéíóúÑñ]+)\b(.*)$", t)
        if m_int:
            pref, pal, resto = m_int.groups()
            reempl = _INTERROGATIVOS_INICIO.get(pal.lower())
            if reempl:
                t = f"{pref}{reempl}{resto}"
    elif t.endswith("!") and "¡" not in t:
        t = "¡" + t

    for i, ch in enumerate(t):
        if ch.isalpha():
            t = t[:i] + ch.upper() + t[i + 1 :]
            break
    return t


def generar_opciones_titulo(contexto_usuario, titulo_actual="", campeon="", api_key="", cantidad=3, base_dir=None, historial=None):
    import random
    cantidad = max(1, int(cantidad or 1))
    contexto = normalizar_transcripcion_lol(contexto_usuario or "")
    titulo_actual = (titulo_actual or "").strip()
    campeon = (campeon or "").strip()
    key_explicita = (api_key or "").strip()
    hist_copy = historial if isinstance(historial, dict) else obtener_historial_copy_reciente(base_dir=base_dir)
    ang_obj = elegir_siguiente_angulo(hist_copy)

    user_text = f"Contexto/notas: {contexto}\n"
    if titulo_actual:
        user_text += f"Título actual (NO repetir ni parafrasear igual): {titulo_actual}\n"
    if campeon:
        user_text += f"Campeón: {campeon}\n"
    recientes_prompt = (list(hist_copy.get("ganchos") or []) + list(hist_copy.get("titulos") or []))[-8:]
    if recientes_prompt:
        user_text += "Usados recientemente (PROHIBIDO repetir o calcar plantilla): " + " | ".join(recientes_prompt) + "\n"
    user_text += f"Ángulo prioritario sugerido para rotar variedad: {ang_obj} (alternar también entre desventaja, apuesta, error/polémica, reacción).\n"

    bloque_estilo_tit = ""
    if banco_estilo is not None and hasattr(banco_estilo, "construir_bloque_estilo_prompt"):
        try:
            bloque_estilo_tit = banco_estilo.construir_bloque_estilo_prompt(n_ganchos=6, n_ctas=2, n_refs=4)
        except Exception:
            bloque_estilo_tit = ""

    semilla = random.randint(1, 9999)
    prompt = (
        PROMPT_FEW_SHOT.format(contexto=contexto or "jugada de LoL", cantidad=cantidad)
        + (f"\nBiblioteca de estilo personalizada del canal:\n{bloque_estilo_tit}\n" if bloque_estilo_tit else "")
        + f"\nSemilla: {semilla}\n"
        + user_text
        + "\nOpciones:"
    )

    opciones: list[str] = []

    if key_explicita:
        try:
            texto_directo = _llamar_gemini(key_explicita, prompt, timeout=12.0)
            if texto_directo:
                opciones = _parsear_opciones(texto_directo, cantidad + 3)
        except Exception:
            opciones = []

    if not opciones and ia_clientes is not None and not key_explicita:
        try:
            texto, _fuente = ia_clientes._llm_chat(
                prompt,
                temperature=0.85,
                max_tokens=2048,
                timeout=15.0,
                etiqueta="Ganchos",
                thinking_budget=0,
                preferir_flash=True,
            )
            if texto:
                opciones = _parsear_opciones(texto, cantidad + 3)
        except Exception as e:
            print(f"Error en titulos_ia llamando a ia_clientes: {e}")

    # Completar con fallback rotado por ángulos y penalizando repeticiones recientes
    pool_cands: list[str] = []
    for op in opciones:
        limpio = _limpiar_texto_opcion(op)
        if limpio:
            pool_cands.append(limpio)
    for ang_k in (ang_obj, *[a for a in ANGULOS_COPY if a != ang_obj]):
        for g_ang in BANCO_GANCHOS_POR_ANGULO.get(ang_k, []):
            limpio = _limpiar_texto_opcion(g_ang)
            if limpio:
                pool_cands.append(limpio)
    for fb in _fallback_opciones(contexto, campeon, cantidad + 6):
        limpio = _limpiar_texto_opcion(fb)
        if limpio:
            pool_cands.append(limpio)

    dedup: list[str] = []
    vistos: set[str] = set()
    for c in pool_cands:
        low = c.lower()
        if low in vistos:
            continue
        if titulo_actual and gancho_identico_o_similar(c, [titulo_actual], umbral=0.82):
            continue
        vistos.add(low)
        dedup.append(c)

    # Priorizar opciones de IA válidas no repetidas; luego rotación de ángulos distintos entre sí
    es_de_ia = { _limpiar_texto_opcion(o).lower() for o in opciones if _limpiar_texto_opcion(o) }
    puntuados = []
    for idx_c, c in enumerate(dedup):
        sc = puntuar_candidato_copy(c, hist_copy, angulo_objetivo=ang_obj)
        if c.lower() in es_de_ia and sc > -40.0:
            sc += 30.0
        puntuados.append((sc, idx_c, c))
    puntuados.sort(key=lambda it: (-it[0], it[1]))

    salida: list[str] = []
    angulos_elegidos: set[str] = set()
    # Primera pasada: intentar cubrir ángulos distintos no repetidos
    for sc, _idx_c, c in puntuados:
        if sc <= -40.0:
            continue
        ang_c = clasificar_angulo_copy(c)
        if ang_c not in angulos_elegidos or len(puntuados) <= cantidad:
            salida.append(c)
            angulos_elegidos.add(ang_c)
            if len(salida) >= cantidad:
                return salida[:cantidad]
    # Segunda pasada: completar hasta cantidad con los mejores restantes
    for _sc, _idx_c, c in puntuados:
        if c not in salida:
            salida.append(c)
            if len(salida) >= cantidad:
                break

    return salida[:cantidad]


# Aliases de compatibilidad
validar_gancho = validar_texto_overlay
validar_gancho_overlay = validar_texto_overlay
jugada_palabras = jugada_en_palabras
jugada_palabras_por_categoria = jugada_en_palabras
palabras_jugada = jugada_en_palabras
