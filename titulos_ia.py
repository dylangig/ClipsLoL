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
        _BASE_T = (_Path_t(__file__).resolve().parent.parent / "App")
        if not _BASE_T.exists():
            _BASE_T = _Path_t(__file__).resolve().parent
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
    "solokill": "¿Lo peleabas o te ibas? 1 o 2",
    "multikill": "Nota del 1 al 10 abajo",
    "objetivo": "¿Robo limpio o sucio? A o B",
    "fail": "¿Culpa de quién? A, B o C",
    "teamfight": "¿Flash o te quedabas? 1 o 2",
    "reaccion_graciosa": "¿Te reíste? 1 o 2",
}

BANCO_FALLBACK = {
    "solokill": [
        "Ganó el duelo en segundos.",
        "No lo vio venir.",
        "Lo borró en un segundo.",
        "El 1v1 se definió rápido.",
        "Duelo ganado sin flash.",
    ],
    "multikill": [
        "Arrasó con toda la línea.",
        "Se llevó a todos.",
        "Limpieza total en segundos.",
        "No quedó nadie en pie.",
        "Varios en un segundo.",
    ],
    "outplay": [
        "Lo outplayeó sin flash.",
        "Esquivó todo y ganó.",
        "Le ganó con poca vida.",
        "El outplay que nadie esperaba.",
        "Jugada imposible de creer.",
    ],
    "objetivo": [
        "Robó el dragón al final.",
        "Se llevó el baron.",
        "Robo limpio en el pit.",
        "El objetivo cambió de manos.",
        "Robo decisivo en segundos.",
    ],
    "teamfight": [
        "Ganó la pelea de equipo.",
        "La teamfight se rompió.",
        "Se llevó la pelea final.",
        "El teamfight se definió.",
        "Pelea ganada en segundos.",
    ],
    "escape": [
        "Escapó con un pixel.",
        "Se salvó por milímetros.",
        "Huyó con la vida justa.",
        "El escape fue milagroso.",
        "Se salvó in extremis.",
    ],
    "fail": [
        "Se tiró y se murió.",
        "El error costó la partida.",
        "Falló el flash clave.",
        "El fail que dolió.",
        "Jugada fallida en segundos.",
    ],
    "reaccion_graciosa": [
        "La reacción lo dijo todo.",
        "No pudo parar de reír.",
        "El momento más gracioso.",
        "Se murió de la risa.",
        "La jugada que hizo reír.",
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
        "Nota del 1 al 10 abajo",
        "¿Se regalaron o fue outplay?",
        "¿Cuánto le ponés a esta pelea?",
    ),
    "objetivo": (
        "¿Robo limpio o sucio? A o B",
        "¿Culpa del jungla rival?",
        "¿Lo peleabas o cedías el objetivo?",
    ),
    "teamfight": (
        "¿Flash o te quedabas? 1 o 2",
        "¿Quién definió esa teamfight?",
        "Del 1 al 10 a esa entrada",
    ),
    "fail": (
        "¿Culpa de quién? A, B o C",
        "¿Qué hubieras hecho vos ahí?",
    ),
    "reaccion_graciosa": (
        "¿Te reíste? 1 o 2",
        "¿Te tilteabas si te pasaba?",
    ),
    "solokill": (
        "¿Lo peleabas o te ibas? 1 o 2",
        "¿Se regaló o fue puro spacing?",
        "¿Era para flashear ahí?",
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


def resetear_ganchos_lote() -> set:
    """Limpia el set compartido (sin recrearlo) para mantener referencias."""
    try:
        ganchos_usados_lote.clear()
    except Exception:
        pass
    return ganchos_usados_lote


GANCHO_PALABRAS_PROHIBIDAS = {"carrió", "carrileó", "carrio", "carrileo"}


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
    if any(inv in low for inv in ("opiná", "opina", "contame", "contá", "votá", "vota", "comentá", "comenta", "decime", "decíme", "abajo")):
        return False
    if _gancho_inventa_palabra(t):
        return False
    ultima = t.split()[-1].rstrip("?!.¿¡")
    if len(ultima) < 3:
        return False
    if not t.endswith(("?", "!", ".")):
        return False
    # el gancho genera curiosidad; el CTA es la unica pregunta -> el gancho no termina en '?'
    if t.endswith("?"):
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


def _ultimas_palabras_ganchos(n=3, historial=None):
    hist = list(historial) if historial is not None else _cargar_historial_ganchos()
    out = []
    for g in hist[-n:]:
        w = str(g or "").split()
        if w:
            out.append(w[0].lower().strip("?!.¿¡"))
    return out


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
    recientes = set(str(x).strip() for x in hist[-50:])
    prohibidos = set(str(x).strip() for x in usados_set) | recientes

    # Candidatos: IA (si hay key) + banco de la categoría + todos los bancos.
    candidatos = []
    try:
        if api_key or _resolver_api_key(api_key):
            opts = generar_opciones_titulo(" ".join([str(contexto or ""), str(whisper or ""), str(evento or "")]).strip(),
                                           campeon=campeon, api_key=api_key, cantidad=6)
            for o in (opts or []):
                candidatos.append(" ".join(str(o or "").split()))
    except Exception:
        pass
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
                   and validar_texto_overlay(c, min_len=3, max_len=MAX_TEXTO_PORTADA,
                                            cta=cta, comparar_fallback=False)]
    # selección aleatoria controlada
    try:
        random.Random(42).shuffle(disponibles)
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
                op = " ".join(op.split()).rstrip("?")
                if not op:
                    continue
                palabras = op.split()
                if len(palabras) > 6:
                    op = " ".join(palabras[:6]).rstrip(" ,;:-?")
                    palabras = op.split()
                if len(palabras) < 3 or len(palabras) > 6:
                    continue
                if not op.endswith((".", "!")):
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

    ejemplos_cta_ref = "'¿Adivinás el elo de este top?', '¿Por qué no flasheó ahí?', 'Decime que esto está balanceado', 'Y encima me pingueaban'"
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
        "- Cada opción debe usar un disparador distinto entre: debate de elo/ego, señalar un error puntual del rival, "
        "polémica de balance del campeón, o remate seco/irónico (sin pregunta forzada).\n"
        f"- Referencia de estilo real del canal (NO copiar literal): {ejemplos_cta_ref}.\n"
        + (f"Biblioteca de estilo del canal:\n{bloque_estilo_cta}\n" if bloque_estilo_cta else "")
        + "- Máximo 34 caracteres cada una.\n"
        "- SIN emojis, SIN hashtags, SIN comillas, SIN numeración.\n"
        "- PROHIBIDO formato encuesta ('¿1 o 2?', '¿A o B?', 'Nota del 1 al 10', '¿Lo peleabas o te ibas?').\n"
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
            if "lo peleabas o te ibas" in low:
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
        if not op or any(bad in op.lower() for bad in ("lo peleabas o te ibas", "1 o 2", "a o b")):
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
        "Esto se descontroló en segundos.",
        "Nadie esperaba que terminara así.",
        "Un solo error y se cae todo.",
        "Este duelo se definió en un segundo",
        "Parecía imposible, pero mirá el final.",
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


# ------------------------------------------------------------------ Helpers limpios de Copy (TikTok / YouTube)
_HASHTAGS_RELLENO_TIKTOK = {"#parati", "#fyp", "#foryou", "#foryoupage", "#viral", "#trending", "#shorts"}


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
    """Arma hashtags relevantes del juego y campeón, evitando tags de relleno como #parati."""
    tags: list[str] = []
    seen: set[str] = set()

    def _add(tag: str) -> None:
        t = str(tag or "").strip()
        if not t:
            return
        if not t.startswith("#"):
            t = "#" + re.sub(r"[^A-Za-z0-9Á-ÿ_]", "", t)
        if len(t) <= 1:
            return
        low = t.lower()
        if not incluir_shorts and low == "#shorts":
            return
        if not incluir_shorts and low in _HASHTAGS_RELLENO_TIKTOK:
            return
        if low in seen:
            return
        seen.add(low)
        tags.append(t)

    # 1) Campeón del clip primero (si existe)
    champ_clean = re.sub(r"[^A-Za-z0-9Á-ÿ]", "", str(campeon or "").strip()).lower()
    if champ_clean:
        _add(f"#{champ_clean}")

    # 2) Hashtags configurados por el usuario (config.json -> hashtags_base)
    if isinstance(hashtags_extra, str):
        extras = hashtags_extra.replace(",", " ").split()
    elif isinstance(hashtags_extra, (list, tuple, set)):
        extras = [str(x) for x in hashtags_extra]
    else:
        extras = []
    for ex in extras:
        _add(ex)

    # 3) Respaldo mínimo solo si no vinieron hashtags de config
    if not extras:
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
) -> str:
    """Arma Caption TikTok ágil (2-3 líneas limpias), sin muro de texto, CTAs duplicados ni #parati."""
    bloques: list[str] = []

    linea1 = _limpiar_emojis_overlay(re.sub(r"_+", " ", str(gancho_o_titulo or ""))).strip()
    # Quitar sufijo típico de YouTube ("| LoL") si vino desde un título YT
    linea1 = re.sub(r"\s*\|\s*LoL\s*$", "", linea1, flags=re.IGNORECASE).strip()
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
    cuerpo = "\n".join(lineas).strip()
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

    # Base genérica si faltan (siempre <= 34 chars y válidas para overlay)
    plantillas.extend([
        "Nadie se esperaba ese final.",
        "1vs3 sin despeinarse.",
        "Lo borró en un segundo.",
        "Esperá el final, tremendo.",
        "Puro timing al límite.",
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


PROMPT_FEW_SHOT = """Sos un editor de clips de League of Legends que escribe ganchos cortos con la voz real del creador (español rioplatense/LATAM natural, sin sonar robótico ni genérico).

INSTRUCCIÓN PRINCIPAL (OBLIGATORIA):
Interpretá y priorizá SOLO el contexto real del clip: "{contexto}".
Si el contexto menciona una situación específica (ej. "me gankearon", "Jax 1v2", "fail de flash"), el gancho DEBE basarse en eso.
PROHIBIDO inventar jugadas, campeones o hechos que no estén en el contexto/transcripción.
PROHIBIDO devolver frases genéricas si hay un contexto claro.

Referencia de ESTILO (imitar ritmo, NO copiar literalmente):
- "Esto se descontroló en segundos."
- "Nadie esperaba que terminara así."
- "Un solo error y se cae todo."
- "Este duelo se definió en un segundo."
- "Parecía imposible, pero mirá el final."

Reglas:
- Generá ganchos de máximo 34 caracteres terminados en punto o exclamación (sin signos de pregunta) en español LATAM.
- Si existe Biblioteca de estilo del canal abajo, adoptá de forma natural su tono y muletillas sin copiar frases palabra por palabra.
- No uses invitaciones a responder (Opiná, Contame, Votá, Comentá, Decime, abajo) dentro del gancho.
- Sin hashtags, sin comillas y sin emojis Unicode (el texto se quema sobre el video).
- Devolvé exactamente {cantidad} opciones nuevas y distintas entre sí, una por línea, sin numeración.
"""


def generar_opciones_titulo(contexto_usuario, titulo_actual="", campeon="", api_key="", cantidad=3):
    import random
    cantidad = max(1, int(cantidad or 1))
    contexto = normalizar_transcripcion_lol(contexto_usuario or "")
    titulo_actual = (titulo_actual or "").strip()
    campeon = (campeon or "").strip()
    key_explicita = (api_key or "").strip()

    user_text = f"Contexto/notas: {contexto}\n"
    if titulo_actual:
        user_text += f"Título actual (NO repetir ni parafrasear igual): {titulo_actual}\n"
    if campeon:
        user_text += f"Campeón: {campeon}\n"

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
                opciones = _parsear_opciones(texto_directo, cantidad)
        except Exception:
            opciones = []

    if not opciones and ia_clientes is not None and not key_explicita:
        try:
            # max_tokens >= 2048 + thinking_budget=0 + prioridad gemini-2.5-flash para respuesta en ~1-3s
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
                opciones = _parsear_opciones(texto, cantidad)
        except Exception as e:
            print(f"Error en titulos_ia llamando a ia_clientes: {e}")

    # Completar con fallback si faltan opciones para garantizar siempre las N completas
    salida: list[str] = []
    vistos: set[str] = set()
    for op in opciones:
        limpio = _limpiar_texto_opcion(op)
        if limpio and limpio.lower() not in vistos:
            vistos.add(limpio.lower())
            salida.append(limpio)
            if len(salida) >= cantidad:
                return salida[:cantidad]

    for fb in _fallback_opciones(contexto, campeon, cantidad + 3):
        limpio = _limpiar_texto_opcion(fb)
        if limpio and limpio.lower() not in vistos:
            vistos.add(limpio.lower())
            salida.append(limpio)
            if len(salida) >= cantidad:
                break

    return salida[:cantidad]


# Aliases de compatibilidad
validar_gancho = validar_texto_overlay
validar_gancho_overlay = validar_texto_overlay
jugada_palabras = jugada_en_palabras
jugada_palabras_por_categoria = jugada_en_palabras
palabras_jugada = jugada_en_palabras
