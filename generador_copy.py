"""Generador de copy (títulos, descripciones y captions) para clips.

Módulo independiente que extrae contexto real del clip y arma copy natural
con ganchos variados por estilo. Soporta refinamiento opcional con IA
(Gemini/OpenAI/DeepSeek) con fallback silencioso al motor local.
"""

import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path

try:
    import sys
except Exception:  # pragma: no cover
    sys = None

try:
    import titulos_ia as _titulos_ia
except Exception:
    _titulos_ia = None

try:
    import banco_estilo as _banco_estilo
except Exception:
    _banco_estilo = None


from config_utils import (
    BASE_DIR,
    _resolver_base_dir,
    obtener_campeon_manual,
)

_ENV_DIR = BASE_DIR

_DEFAULTS = {
    "estilo_copy": "mixto",
    "cta_principal": "Seguime para más jugadas y streams en vivo",
    "link_principal": "",
    "hashtags_base": ["#LeagueOfLegends", "#LoL", "#LoLLATAM", "#Gaming", "#Shorts"],
}


def _cta_overlay_para_jugada(jugada):
    j = str(jugada or "").lower()
    if "solo" in j or "1v1" in j:
        return "¿Lo peleabas o te ibas? 1 o 2"
    if "double" in j or "triple" in j or "quadra" in j or "penta" in j or "ace" in j or "multi" in j:
        return "Nota del 1 al 10 abajo"
    if "baron" in j or "drag" in j or "heraldo" in j or "objet" in j or "robo" in j or "steal" in j:
        return "¿Robo limpio o sucio? A o B"
    if "reaccion" in j or "graciosa" in j or "risa" in j:
        return "¿Te reíste? 1 o 2"
    if "fail" in j or "muerte" in j or "muri" in j:
        return "¿Culpa de quién? A, B o C"
    if "team" in j or "pelea" in j or "fight" in j:
        return "¿Flash o te quedabas? 1 o 2"
    return "¿Lo peleabas o te ibas? 1 o 2"

# Lista de campeones conocidos de League of Legends (nombres canónicos).
_CHAMPIONS = [
    "Aatrox", "Ahri", "Akali", "Akshan", "Alistar", "Ambessa", "Amumu", "Anivia", "Annie",
    "Aphelios", "Ashe", "Aurelion Sol", "Aurora", "Azir", "Bard", "Bel'Veth", "Blitzcrank",
    "Brand", "Braum", "Briar", "Caitlyn", "Camille", "Cassiopeia", "Cho'Gath", "Corki",
    "Darius", "Diana", "Dr. Mundo", "Draven", "Ekko", "Elise", "Evelynn", "Ezreal",
    "Fiddlesticks", "Fiora", "Fizz", "Galio", "Gangplank", "Garen", "Gnar", "Gragas",
    "Graves", "Gwen", "Hecarim", "Heimerdinger", "Hwei", "Illaoi", "Irelia", "Ivern",
    "Janna", "Jarvan IV", "Jax", "Jayce", "Jhin", "Jinx", "K'Sante", "Kai'Sa", "Kalista",
    "Karma", "Karthus", "Kassadin", "Katarina", "Kayle", "Kayn", "Kennen", "Kha'Zix",
    "Kindred", "Kled", "Kog'Maw", "LeBlanc", "Lee Sin", "Leona", "Lillia", "Lissandra",
    "Lucian", "Lulu", "Lux", "Malphite", "Malzahar", "Maokai", "Master Yi", "Mel", "Milio",
    "Miss Fortune", "Mordekaiser", "Morgana", "Naafiri", "Nami", "Nasus", "Nautilus",
    "Neeko", "Nidalee", "Nilah", "Nocturne", "Nunu & Willump", "Olaf", "Orianna", "Ornn",
    "Pantheon", "Poppy", "Pyke", "Qiyana", "Quinn", "Rakan", "Rammus", "Rek'Sai", "Rell",
    "Renata Glasc", "Renekton", "Rengar", "Riven", "Rumble", "Ryze", "Samira", "Sejuani",
    "Senna", "Seraphine", "Sett", "Shaco", "Shen", "Shyvana", "Singed", "Sion", "Sivir",
    "Skarner", "Smolder", "Sona", "Soraka", "Swain", "Sylas", "Syndra", "Tahm Kench",
    "Taliyah", "Talon", "Taric", "Teemo", "Thresh", "Tristana", "Trundle", "Tryndamere",
    "Twisted Fate", "Twitch", "Udyr", "Urgot", "Varus", "Vayne", "Veigar", "Vel'Koz",
    "Vex", "Vi", "Viego", "Viktor", "Vladimir", "Volibear", "Warwick", "Wukong", "Xayah",
    "Xerath", "Xin Zhao", "Yasuo", "Yone", "Yorick", "Yuumi", "Zac", "Zed", "Zeri",
    "Ziggs", "Zilean", "Zoe", "Zyra", "Zaahen",
]
_CHAMPIONS_SORTED = sorted(_CHAMPIONS, key=len, reverse=True)

_ENFOQUES = [
    "Curiosidad / Pregunta",
    "Tryhard / Jugada",
    "Humor / Reacción",
]

_PROHIBIDOS = (
    "no vas a creer", "increíble jugada", "increible jugada",
    "en el clip se escucha", "jugada destacada con", "ejecución limpia y sin errores",
    "asi se gana la partida", "así se gana la partida",
)

# Error de IA más reciente (para diagnóstico en la UI)
ultimo_error_ia = ""


def _base_dir() -> Path:
    return Path(globals().get("BASE_DIR", _ENV_DIR))


def config_copy() -> dict:
    """Devuelve la configuración de copy con defaults seguros."""
    base = _base_dir()
    path = base / "config.json"
    data = {}
    if path.exists():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                data = raw
        except (OSError, ValueError, json.JSONDecodeError):
            data = {}
    merged = dict(_DEFAULTS)
    for key in _DEFAULTS:
        if key in data and data.get(key) is not None:
            merged[key] = data.get(key)
    if not isinstance(merged.get("hashtags_base"), list) or not merged["hashtags_base"]:
        merged["hashtags_base"] = list(_DEFAULTS["hashtags_base"])
    estilo = str(merged.get("estilo_copy", "mixto")).lower()
    if estilo not in ("mixto", "tryhard", "humor"):
        estilo = "mixto"
    merged["estilo_copy"] = estilo
    # preservar proveedores si existen
    if isinstance(data.get("proveedores"), dict):
        merged["proveedores"] = data.get("proveedores")
    return merged


def estilo_default() -> str:
    return config_copy().get("estilo_copy", "mixto")


def _limpiar_markdown(texto: str) -> str:
    """Limpia texto: convierte links Markdown a URL plana y quita logs internos."""
    if not texto:
        return ""
    def repl(m):
        url = (m.group(2) or "").strip()
        label = (m.group(1) or "").strip()
        return url if url else label
    texto = re.sub(r"\[([^\]]*)\]\(([^)]+)\)", repl, str(texto))
    texto = re.sub(r"Detectado por[^\n]*", "", texto, flags=re.IGNORECASE)
    # quitar tags de sonido tipo *RISA*, *música*, [risas], etc.
    texto = re.sub(r"\*[^*]*\*", " ", texto)
    texto = re.sub(r"\[[^\]]*\]", " ", texto)
    texto = re.sub(r"\s+", " ", texto).strip()
    return texto


def _limpiar_ass(texto: str) -> str:
    """Quita etiquetas de estilo ASS y normaliza saltos."""
    if not texto:
        return ""
    texto = re.sub(r"\{[^}]*\}", "", str(texto))
    texto = texto.replace("\\N", " ").replace("\\n", " ").replace("\\h", " ")
    texto = re.sub(r"\s+", " ", texto).strip()
    return texto


def _es_basura(texto: str) -> bool:
    t = (texto or "").strip()
    if len(t) < 3:
        return True
    if t.lower() in ("...", "-", "♪", "♪♪"):
        return True
    if re.search(r"\*[^*]+\*|\[[^\]]*\]", t):
        return True
    return False


def _leer_archivo(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        try:
            return path.read_text(encoding="latin-1")
        except OSError:
            return ""


def _limpiar_texto_para_campeon(texto) -> str:
    """Quita URLs, hashtags, CTA de stream y texto generado por el script
    antes de buscar nombres de campeón (evita falsos positivos como 'Twitch')."""
    t = str(texto or "")
    # URLs
    t = re.sub(r"https?://\S+", " ", t, flags=re.IGNORECASE)
    # hashtags
    t = re.sub(r"#\w+", " ", t)
    # CTA de stream
    t = re.sub(r"streams?\s+en\s+vivo.*", " ", t, flags=re.IGNORECASE)
    t = re.sub(r"seguime\s+para.*", " ", t, flags=re.IGNORECASE)
    t = re.sub(r"streams?\s+en\s+twitch.*", " ", t, flags=re.IGNORECASE)
    # texto generado por el script (copy previo)
    for bad in ("titulo_yt", "descripcion_yt", "caption_tiktok", "gancho_overlay", "cta_overlay"):
        t = re.sub(re.escape(bad), " ", t, flags=re.IGNORECASE)
    return t


def _detectar_campeon_en_texto(texto) -> str:
    t = _limpiar_texto_para_campeon(texto)
    for champ in _CHAMPIONS_SORTED:
        pattern = r"(?<![A-Za-zÁ-ÿ0-9])" + re.escape(champ) + r"(?![A-Za-zÁ-ÿ0-9])"
        if re.search(pattern, t, re.IGNORECASE):
            return champ
    return ""


def _frases_desde_ass(carpeta: Path):
    """Devuelve (frases, fuente) extrayendo texto de subtitulos.ass/.srt."""
    for nombre in ("subtitulos.ass", "subtitulos.srt", "subtitles.ass", "subtitles.srt"):
        path = carpeta / nombre
        if not path.exists():
            continue
        texto = _leer_archivo(path)
        frases = []
        if path.suffix.lower() == ".ass":
            for line in texto.splitlines():
                if not line.startswith("Dialogue:"):
                    continue
                partes = line.split(",", 9)
                if len(partes) < 10:
                    continue
                limpio = _limpiar_ass(partes[9])
                limpio = _limpiar_markdown(limpio)
                if not _es_basura(limpio):
                    frases.append(limpio)
        else:
            for bloque in re.split(r"\n\s*\n", texto):
                lineas = [ln.strip() for ln in bloque.splitlines() if ln.strip()]
                if len(lineas) >= 2 and ("-->" in lineas[1] if len(lineas) > 1 else False):
                    texto_bloque = " ".join(lineas[2:])
                else:
                    texto_bloque = " ".join(lineas)
                texto_bloque = _limpiar_markdown(texto_bloque)
                if not _es_basura(texto_bloque):
                    if not frases or frases[-1] != texto_bloque:
                        frases.append(texto_bloque)
        vistos = set()
        unicas = []
        for f in frases:
            key = f.lower()
            if key in vistos:
                continue
            vistos.add(key)
            unicas.append(f)
        fuente = "ass" if path.suffix.lower() == ".ass" else "srt"
        return unicas[:10], fuente
    return [], None


def _extraer_campeon(metadata, carpeta: Path, base_name: str, leer_archivos: bool = True) -> str:
    """Extrae el campeón desde metadata, archivos o nombre."""
    # claves explícitas
    if isinstance(metadata, dict):
        for key in ("campeon", "campeón", "champion", "championName", "rawChampionName", "contexto_manual"):
            val = metadata.get(key)
            if isinstance(val, str) and val.strip():
                # si es un campeón conocido o texto corto, devolver
                det = _detectar_campeon_en_texto(val)
                if det:
                    return det
        # No escanear títulos/descripciones/copy generado (evita falsos positivos).
    if isinstance(metadata, str):
        m = re.search(r"jugando\s+([A-Za-zÁ-ÿ0-9]+)", metadata, re.IGNORECASE)
        if m:
            cand = m.group(1).strip()
            det = _detectar_campeon_en_texto(cand)
            if det:
                return det
        m = re.search(r"\bcon\s+([A-Za-zÁ-ÿ0-9]+)\b", metadata, re.IGNORECASE)
        if m:
            cand = m.group(1).strip()
            if cand.lower() not in ("un", "una", "el", "la", "intercambio"):
                det = _detectar_campeon_en_texto(cand)
                if det:
                    return det

    if not leer_archivos:
        return ""
    # Recopilar texto para detección automática
    textos = []
    # No usar valores de metadata (pueden ser copy generado) como fuente.
    meta_txt = carpeta / "metadata.txt"
    if meta_txt.exists():
        texto = _limpiar_markdown(_leer_archivo(meta_txt))
        textos.append(texto)
    # subtítulos
    for nombre in ("subtitulos.ass", "subtitulos.srt", "subtitles.ass", "subtitles.srt"):
        p = carpeta / nombre
        if p.exists():
            textos.append(_leer_archivo(p))
    textos.append(base_name.replace("_", " ").replace("-", " "))
    for _anc in (carpeta, carpeta.parent, carpeta.parent.parent):
        try:
            textos.append(_anc.name.replace("_", " ").replace("-", " "))
        except Exception:
            pass
    combinado = " ".join(textos)
    det = _detectar_campeon_en_texto(combinado)
    if det:
        return det

    # metadata.txt regex (fallback)
    if meta_txt.exists():
        texto = _limpiar_markdown(_leer_archivo(meta_txt))
        m = re.search(r"jugando\s+([A-Za-zÁ-ÿ0-9]+)", texto, re.IGNORECASE)
        if m:
            cand = m.group(1).strip()
            det = _detectar_campeon_en_texto(cand)
            if det:
                return det
        m = re.search(r"\bcon\s+([A-Za-zÁ-ÿ0-9]+)\b", texto, re.IGNORECASE)
        if m:
            cand = m.group(1).strip()
            if cand.lower() not in ("un", "una", "el", "la", "intercambio"):
                det = _detectar_campeon_en_texto(cand)
                if det:
                    return det

    # NUNCA leer metadata.json / copy generado como fuente de campeón.
    return ""


def _extraer_racha_kda(texto: str) -> str:
    if not texto:
        return ""
    m = re.search(r"(\d+)\s*/\s*(\d+)\s*/\s*(\d+)", texto)
    if m:
        return f"{m.group(1)}/{m.group(2)}/{m.group(3)}"
    m = re.search(r"racha\s*(?:de)?\s*(\d+)", texto, re.IGNORECASE)
    if m:
        return f"racha {m.group(1)}"
    m = re.search(r"(\d+)\s*kills?\b", texto, re.IGNORECASE)
    if m:
        return f"{m.group(1)} kills"
    return ""


def _detectar_jugada(texto: str) -> str:
    t = (texto or "").lower().replace("_", " ").replace("-", " ")
    if "double kill" in t or "doble kill" in t:
        return "Double Kill"
    if "triple kill" in t:
        return "Triple Kill"
    if "quadra kill" in t or "cuadra kill" in t or "quadra" in t:
        return "Quadra Kill"
    if "penta" in t:
        return "Pentakill"
    if "1v3" in t or "1 vs 3" in t or "1vs3" in t:
        return "Outplay 1v3"
    if "1v2" in t or "1 vs 2" in t or "1vs2" in t:
        return "Outplay 1v2"
    if "outplay" in t:
        return "Outplay"
    if any(k in t for k in ("robo", "steal", "baron", "dragon", "dragón", "grabo")):
        return "Robo de objetivo"
    if any(k in t for k in ("teamfight", "pelea", "peleas", "fight")):
        return "Teamfight"
    if "solo kill" in t or "solokill" in t:
        return "Solo Kill"
    if "kill" in t:
        return "Solo Kill"
    return "Jugada destacada"


def extraer_dialogo_srt(path_o_carpeta) -> str:
    """Extrae el texto hablado limpio de un archivo .srt o de una carpeta que lo contenga."""
    p = Path(path_o_carpeta)
    if p.is_dir():
        candidato = None
        for nombre in ("subtitulos.srt", "subtitles.srt", "subtitulos.ass", "subtitles.ass"):
            cand = p / nombre
            if cand.exists():
                candidato = cand
                break
        if candidato is None:
            return ""
        p = candidato
    if not p.exists():
        return ""
    texto = _leer_archivo(p)
    if p.suffix.lower() in (".ass",):
        # reutilizar parser ASS
        frases, _ = _frases_desde_ass(p.parent)
        return " ".join(frases)
    dialogos = []
    for bloque in re.split(r"\n\s*\n", texto):
        lineas = [ln.strip() for ln in bloque.splitlines() if ln.strip()]
        if not lineas:
            continue
        if len(lineas) >= 3 and "-->" in lineas[1]:
            payload = " ".join(lineas[2:])
        elif len(lineas) >= 2 and "-->" in lineas[0]:
            payload = " ".join(lineas[1:])
        else:
            payload = " ".join(ln for ln in lineas if not ln.isdigit() and "-->" not in ln)
        payload = re.sub(r"<[^>]+>", "", payload)
        payload = _limpiar_ass(payload)
        payload = _limpiar_markdown(payload)
        if not _es_basura(payload):
            if not dialogos or dialogos[-1] != payload:
                dialogos.append(payload)
    return " ".join(dialogos)


# Aliases del helper de diálogo SRT.
extraer_texto_srt = extraer_dialogo_srt
limpiar_srt = extraer_dialogo_srt
extraer_dialogo_desde_srt = extraer_dialogo_srt



# obtener_campeon_manual se importa desde config_utils.py

def extraer_contexto_clip(carpeta_o_mp4, metadata=None) -> dict:
    """Recopila contexto real del clip: campeón, jugada, racha/KDA y frases."""
    entrada = Path(carpeta_o_mp4)
    if entrada.is_file():
        carpeta = entrada.parent
        base_name = entrada.stem
        loose = True
    else:
        carpeta = entrada
        base_name = entrada.name
        loose = False

    meta_dict = None
    if isinstance(metadata, dict):
        meta_dict = metadata
    elif isinstance(metadata, str):
        meta_dict = {"razon": metadata}

    _meta_from_disk = False
    if meta_dict is None:
        json_path = carpeta / "metadata.json"
        if not json_path.exists():
            json_path = carpeta / f"{base_name}.json"
        if json_path.exists():
            try:
                data = json.loads(_leer_archivo(json_path))
                if isinstance(data, dict):
                    meta_dict = data
                    _meta_from_disk = True
            except (OSError, ValueError, json.JSONDecodeError):
                meta_dict = None
        if meta_dict is None:
            meta_txt = carpeta / "metadata.txt"
            if meta_txt.exists():
                try:
                    from publicador import _parsear_metadata_texto  # type: ignore
                    parsed = _parsear_metadata_texto(_leer_archivo(meta_txt))
                    meta_dict = {
                        "titulo": parsed.get("titulo", ""),
                        "descripcion": parsed.get("descripcion", ""),
                        "hashtags": parsed.get("hashtags", ""),
                    }
                except Exception:
                    meta_dict = {"descripcion": _leer_archivo(meta_txt)}

    titulo = ""
    descripcion = ""
    if isinstance(meta_dict, dict):
        titulo = _limpiar_markdown(str(meta_dict.get("titulo") or meta_dict.get("title") or ""))
        descripcion = _limpiar_markdown(str(meta_dict.get("descripcion") or meta_dict.get("description") or meta_dict.get("razon") or ""))

    campeon = _extraer_campeon(None if _meta_from_disk else meta_dict, carpeta, base_name)
    _manual = obtener_campeon_manual(metadata=meta_dict)
    if _manual:
        campeon = _manual
        if isinstance(meta_dict, dict):
            meta_dict["campeon"] = _manual
            meta_dict["campeon_fuente"] = "manual"
    frases, fuente_frases = _frases_desde_ass(carpeta)

    if not frases:
        nombre_limpio = _limpiar_markdown(base_name.replace("_", " ").replace("-", " "))
        # Evitar que el nombre de la carpeta ("Clip 01 ...") se use como frase/gancho.
        nombre_limpio = re.sub(r"(?i)\bclip\s*\d+\b", "", nombre_limpio).strip()
        nombre_limpio = re.sub(r"\s+", " ", nombre_limpio).strip()
        if nombre_limpio:
            frases = [nombre_limpio]
            fuente_frases = "nombre"

    texto_total = " ".join([titulo, descripcion, campeon, base_name,
                            carpeta.name, carpeta.parent.name, carpeta.parent.parent.name,
                            " ".join(frases)])
    jugada = _detectar_jugada(texto_total)
    if isinstance(meta_dict, dict):
        for key in ("jugada", "play_type", "tipo_jugada", "momento"):
            val = meta_dict.get(key)
            if isinstance(val, str) and val.strip():
                jugada = val.strip()
                break

    racha_kda = ""
    if isinstance(meta_dict, dict):
        for key in ("racha", "kda", "racha_kda", "racha_kda_texto"):
            val = meta_dict.get(key)
            if isinstance(val, str) and val.strip():
                racha_kda = val.strip()
                break
            if isinstance(val, (int, float)):
                racha_kda = str(val)
                break
    if not racha_kda:
        racha_kda = _extraer_racha_kda(texto_total)

    frases_limpias = []
    for f in frases:
        f2 = _limpiar_markdown(f)
        if not _es_basura(f2):
            frases_limpias.append(f2)

    contexto_manual = ""
    if isinstance(meta_dict, dict):
        contexto_manual = str(meta_dict.get("contexto_manual") or meta_dict.get("campeon") or "").strip()
    if not contexto_manual and campeon:
        contexto_manual = campeon

    return {
        "carpeta": str(carpeta),
        "base_name": base_name,
        "loose": loose,
        "campeon": campeon or "",
        "jugada": jugada,
        "racha_kda": racha_kda,
        "frases": frases_limpias,
        "dialogo": " ".join(frases_limpias),
        "dialogo_limpio": " ".join(frases_limpias),
        "fuente_frases": fuente_frases,
        "titulo_original": titulo,
        "descripcion_original": descripcion,
        "contexto_manual": contexto_manual,
    }


def _frase_fuerte(frases) -> str:
    for f in (frases or []):
        f = str(f).strip()
        if not f or "*" in f or "[" in f or "]" in f:
            continue
        if 3 <= len(f) <= 70 and "detectado" not in f.lower():
            return f
    return ""


_DEBATE_TRIGGERS_TIKTOK = (
    "¿Era para flashear o me regalé?",
    "¿Quién troleó ahí?",
    "¿Clean o puro ojete?",
)


def _limpiar_link_caption_gc(url) -> str:
    m = re.search(r"twitch\.tv/([A-Za-z0-9_]+)", str(url or ""), re.IGNORECASE)
    if m:
        return f"Streams en vivo en Twitch: {m.group(1)}"
    return re.sub(r"https?://", "", str(url or "")).strip().rstrip("/")


def _cta_tiktok_gc(cta, link) -> str:
    cta = re.sub(r"https?://\S+", lambda mm: _limpiar_link_caption_gc(mm.group(0)), str(cta or ""))
    clean = _limpiar_link_caption_gc(link) if link else ""
    if clean and clean.lower() not in (cta or "").lower():
        cta = (cta + " " + clean).strip() if cta else clean
    return cta.strip()


_JUGADA_PALABRAS_GC = {
    "teamfight": ("pelea de equipo", "teamfight"),
    "solokill": ("solo kill", "duelo ganado"),
    "multikill": ("multikill", "varias bajas"),
    "objetivo": ("robo de objetivo", "objetivo clave"),
    "fail": ("fail", "jugada fallida"),
    "reaccion_graciosa": ("reacción graciosa", "momento gracioso"),
}


def _normalizar_categoria_evento(val, texto=""):
    cat = str(val or "").strip().lower()
    if cat in _JUGADA_PALABRAS_GC:
        return cat
    if _titulos_ia is not None:
        try:
            c = _titulos_ia.categoria_evento(texto or val or "")
            if c in _JUGADA_PALABRAS_GC:
                return c
        except Exception:
            pass
    t = str(texto or val or "").lower()
    if "team" in t or "pelea" in t or "fight" in t:
        return "teamfight"
    if "solo" in t or "1v1" in t or "kill" in t:
        return "solokill"
    if "double" in t or "triple" in t or "penta" in t or "ace" in t or "multi" in t:
        return "multikill"
    if "baron" in t or "drag" in t or "objet" in t or "robo" in t or "steal" in t:
        return "objetivo"
    if "reaccion" in t or "graciosa" in t or "risa" in t:
        return "reaccion_graciosa"
    if "fail" in t or "muerte" in t or "muri" in t or "error" in t:
        return "fail"
    return cat if cat else "solokill"


def jugada_en_palabras(categoria, gancho="", campeon=None):
    cat = _normalizar_categoria_evento(categoria, "")
    if cat not in _JUGADA_PALABRAS_GC:
        cat = "solokill"
    variantes = _JUGADA_PALABRAS_GC[cat]
    hook_words = set(str(gancho or "").lower().split())
    elegida = None
    for v in variantes:
        vwords = set(str(v).lower().split())
        if not (vwords & hook_words):
            elegida = v
            break
    if elegida is None:
        if campeon:
            elegida = str(campeon).strip()
        else:
            elegida = "LoL"
    return elegida


def obtener_historial_copy_reciente(base_dir=None, limite: int = 30) -> dict:
    """Lee historial reciente de copy desde publicaciones.json y metricas_clips.jsonl."""
    eff_base = Path(base_dir) if base_dir is not None else _base_dir()
    if _titulos_ia is not None and hasattr(_titulos_ia, "obtener_historial_copy_reciente"):
        return _titulos_ia.obtener_historial_copy_reciente(base_dir=eff_base, limite=limite)
    return {"titulos": [], "ganchos": [], "ctas": [], "campeones": [], "patrones": [], "angulos": []}


def seleccionar_gancho(
    candidatos=None,
    historial=None,
    base_dir=None,
    categoria: str = "solokill",
    campeon: str = "",
    contexto: str = "",
    usados=None,
) -> str:
    eff_base = Path(base_dir) if base_dir is not None else _base_dir()
    if _titulos_ia is not None and hasattr(_titulos_ia, "seleccionar_gancho"):
        return _titulos_ia.seleccionar_gancho(
            candidatos=candidatos,
            historial=historial,
            base_dir=eff_base,
            categoria=categoria,
            campeon=campeon,
            contexto=contexto,
            usados=usados,
        )
    if candidatos:
        for c in candidatos:
            if str(c or "").strip():
                return str(c).strip()
    return "Esto se descontroló en segundos."


def construir_titulo_youtube(
    campeon: str = "",
    jugada: str = "",
    gancho: str = "",
    max_len: int = 70,
    historial=None,
    base_dir=None,
    alternativas=None,
) -> str:
    eff_base = Path(base_dir) if base_dir is not None else _base_dir()
    if _titulos_ia is not None and hasattr(_titulos_ia, "construir_titulo_youtube"):
        return _titulos_ia.construir_titulo_youtube(
            campeon=campeon,
            jugada=jugada,
            gancho=gancho,
            max_len=max_len,
            historial=historial,
            base_dir=eff_base,
            alternativas=alternativas,
        )
    return generar_titulo_yt_unificado(campeon, jugada, gancho, max_len=max_len)


def _es_hashtag_valido_gc(tag, incluir_shorts: bool = True) -> bool:
    if _titulos_ia is not None and hasattr(_titulos_ia, "es_hashtag_valido"):
        return _titulos_ia.es_hashtag_valido(tag, incluir_shorts=incluir_shorts)
    raw = str(tag or "").strip().lstrip("#")
    cuerpo = re.sub(r"[^A-Za-z0-9Á-ÿ_]", "", raw)
    if len(cuerpo) < 2 or re.fullmatch(r"[\d_]+", cuerpo):
        return False
    if sum(1 for c in cuerpo if c.isalpha()) < 2 and not re.fullmatch(r"[1-5]v[1-5]", cuerpo.lower()):
        return False
    low = f"#{cuerpo.lower()}"
    if low in ("#bengaming", "#null", "#none", "#undefined", "#nan"):
        return False
    if not incluir_shorts and low in ("#shorts", "#parati", "#fyp", "#foryou", "#foryoupage", "#viral", "#trending"):
        return False
    return True


def _normalizar_hashtag_gc(tag) -> str:
    if _titulos_ia is not None and hasattr(_titulos_ia, "normalizar_hashtag"):
        return _titulos_ia.normalizar_hashtag(tag)
    raw = str(tag or "").strip().lstrip("#")
    cuerpo = re.sub(r"[^A-Za-z0-9Á-ÿ_]", "", raw)
    return f"#{cuerpo}" if cuerpo else ""


def generar_titulo_yt_unificado(campeon, jugada, gancho="", max_len=70):
    if _titulos_ia is not None:
        try:
            return _titulos_ia.generar_titulo_yt(campeon, jugada, gancho, max_len=max_len)
        except Exception:
            pass
    champ = (campeon or "").strip()
    jug = (jugada or "").strip()
    g = (gancho or "").strip()
    if champ:
        base = f"{champ} {jug}: {g} | LoL" if g else f"{champ} {jug} | LoL"
    else:
        base = f"{jug} en LoL: {g}" if g else f"{jug} en LoL"
    if len(base) > max_len and " | LoL" in base:
        base = base.replace(" | LoL", "")
    if len(base) > max_len and g:
        base = f"{champ} {jug} | LoL" if champ else f"{jug} en LoL"
    return base


def generar_caption_tiktok_unificado(gancho, campeon, categoria, cta_overlay, jugada_palabras_override=None, hashtags=None):
    jp = jugada_palabras_override or jugada_en_palabras(categoria, gancho, campeon)
    if campeon:
        line2 = f"{campeon} · {jp}"
    else:
        line2 = jp
    words = line2.split()
    dedup = []
    for w in words:
        if dedup and w.lower() == dedup[-1].lower():
            continue
        dedup.append(w)
    line2 = " ".join(dedup)
    if hashtags is None:
        try:
            cfg_h = config_copy()
            hashtags = cfg_h.get("hashtags_base") or []
        except Exception:
            hashtags = []
    tags = []
    if campeon:
        tags.append("#" + re.sub(r"[^A-Za-z0-9Á-ÿ]", "", campeon).lower())
    if isinstance(hashtags, str):
        extras_h = hashtags.replace(",", " ").split()
    elif isinstance(hashtags, (list, tuple, set)):
        extras_h = [str(x).strip() for x in hashtags if str(x).strip()]
    else:
        extras_h = []
    extras_limpios = [
        _normalizar_hashtag_gc(x)
        for x in extras_h
        if _es_hashtag_valido_gc(x, incluir_shorts=False)
    ]
    if extras_limpios:
        tags.extend(extras_limpios)
    else:
        tags.extend(["#leagueoflegends", "#lol", "#lollatam"])
    seen = set(); out = []
    for t in tags:
        t_str = _normalizar_hashtag_gc(t)
        if not t_str or not _es_hashtag_valido_gc(t_str, incluir_shorts=False):
            continue
        low = t_str.lower()
        if low in seen:
            continue
        seen.add(low); out.append(t_str)
    tags = out[:5]
    linea3 = f"{cta_overlay} " + " ".join(tags)
    return f"{gancho}\n{line2}\n{linea3}"


def _deduplicar_descripcion_yt_local(texto: str) -> str:
    if _titulos_ia is not None and hasattr(_titulos_ia, "deduplicar_descripcion_youtube"):
        return _titulos_ia.deduplicar_descripcion_youtube(texto)
    vistos: set[str] = set()
    idx_seg: int | None = None
    idx_str: int | None = None
    out: list[str] = []
    for ln in str(texto or "").splitlines():
        s = ln.strip()
        if not s:
            if out and out[-1] != "":
                out.append("")
            continue
        k = (
            s.lower()
            .replace("á", "a").replace("é", "e").replace("í", "i").replace("ó", "o").replace("ú", "u")
        )
        k = re.sub(r"\s+", " ", k).strip(" .!?,;:-")
        if not k or k in vistos:
            continue
        if k.startswith("seguime para") or k.startswith("sigueme para") or "seguime para mas" in k:
            if idx_seg is not None:
                if len(s) > len(out[idx_seg]):
                    out[idx_seg] = s
                    vistos.add(k)
                continue
            idx_seg = len(out)
        elif k.startswith("streams en vivo") or k.startswith("stream en vivo"):
            if idx_str is not None:
                if ("http" in s.lower() and "http" not in out[idx_str].lower()) or len(s) > len(out[idx_str]):
                    out[idx_str] = s
                    vistos.add(k)
                continue
            idx_str = len(out)
        out.append(s)
        vistos.add(k)
    while out and out[-1] == "":
        out.pop()
    return "\n".join(out).strip()


def generar_descripcion_yt_unificada(cta_overlay, campeon, jugada, link, campeon_fuente=None, hashtags=None):
    lines = [str(cta_overlay or "").strip()]
    if campeon:
        lines.append(f"{campeon} · {jugada}")
    else:
        lines.append(str(jugada or "").strip())
    if link:
        lines.append(f"Streams en vivo: {link}")
    if hashtags is None:
        hashtags = _armar_hashtags({}, campeon, jugada, incluir_shorts=False, campeon_fuente=campeon_fuente)
    limpios_yt = []
    vistos_yt = set()
    for h in (hashtags or []):
        nh = _normalizar_hashtag_gc(h)
        if not nh or not _es_hashtag_valido_gc(nh, incluir_shorts=True):
            continue
        low = nh.lower()
        if low in ("#gaming", "#shorts") or low in vistos_yt:
            continue
        if low == "#twitch" and (str(campeon).lower() != "twitch" or campeon_fuente not in ("riot", "hud", "logger", "vision")):
            continue
        vistos_yt.add(low)
        limpios_yt.append(nh)
    if not limpios_yt:
        limpios_yt = ["#leagueoflegends"]
    hashtags = limpios_yt[:5]
    lines.append(" ".join(hashtags))
    return _deduplicar_descripcion_yt_local("\n".join(x for x in lines if x))


_PROVIDER_INFO = {
    "groq": {"base": "https://api.groq.com/openai/v1", "model": "llama-3.3-70b-versatile", "nombre": "Groq"},
    "cohere": {"base": "https://api.cohere.com/v2", "model": "command-a-03-2025", "nombre": "Cohere"},
    "mistral": {"base": "https://api.mistral.ai/v1", "model": "mistral-small-latest", "nombre": "Mistral"},
    "openrouter": {"base": "https://openrouter.ai/api/v1", "model": "openai/gpt-4o-mini", "nombre": "OpenRouter"},
    "sambanova": {"base": "https://api.sambanova.ai/v1", "model": "Meta-Llama-3.3-70B-Instruct", "nombre": "SambaNova"},
    "nvidia": {"base": "https://integrate.api.nvidia.com/v1", "model": "meta/llama-3.3-70b-instruct", "nombre": "NVIDIA"},
}


def _display_name(prov: str) -> str:
    if prov == "gemini":
        return "Gemini"
    info = _PROVIDER_INFO.get(prov)
    return info["nombre"] if info else prov.capitalize()


def _http_json(url, headers, payload, timeout=12):
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
        return json.loads(raw), ""
    except urllib.error.HTTPError as e:
        try:
            body = e.read().decode("utf-8", errors="replace")
        except Exception:
            body = ""
        raise RuntimeError(f"{e.code} {e.reason}: {body[:300]}")
    except Exception as e:
        raise RuntimeError(str(e))


def _extraer_texto_gemini(data) -> str | None:
    if not isinstance(data, dict):
        return None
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
    return None


def _gemini_call(api_key, prompt, user_text, timeout=20) -> str:
    """Llama a Gemini. Devuelve el texto generado. Lanza RuntimeError si falla."""
    global ultimo_error_ia
    gen_cfg = {
        "maxOutputTokens": 2048,
        "temperature": 0.7,
        "thinking_config": {"thinking_budget": 0},
    }
    headers = {"Content-Type": "application/json", "x-goog-api-key": api_key}
    urls = [
        "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.6-flash:generateContent",
        "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent",
        "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.8-flash:generateContent",
        "https://generativelanguage.googleapis.com/v1beta/models/gemini-flash-latest:generateContent",
    ]
    vertex_url = "https://aiplatform.googleapis.com/v1/publishers/google/models/gemini-3.6-flash:generateContent"
    last_err = ""
    tried_vertex = False
    for url in urls:
        for usar_thinking in (True, False):
            cfg_act = dict(gen_cfg) if usar_thinking else {k: v for k, v in gen_cfg.items() if k != "thinking_config"}
            body = {
                "contents": [
                    {"parts": [{"text": prompt + "\n\n" + user_text}]}
                ],
                "generationConfig": cfg_act,
            }
            try:
                data, _ = _http_json(url, headers, body, timeout=timeout)
                txt = _extraer_texto_gemini(data)
                if txt:
                    return txt
                raise RuntimeError("Respuesta sin texto")
            except RuntimeError as e:
                last_err = str(e)
                if usar_thinking and ("400" in last_err or "thinking" in last_err.lower()):
                    continue
                # si 401/403, probar Vertex Express una vez
                if ("401" in last_err or "403" in last_err) and not tried_vertex:
                    tried_vertex = True
                    try:
                        data, _ = _http_json(vertex_url, headers, body, timeout=timeout)
                        txt = _extraer_texto_gemini(data)
                        if txt:
                            return txt
                        raise RuntimeError("Respuesta sin texto")
                    except RuntimeError as e2:
                        last_err = str(e2)
                break
    raise RuntimeError(last_err or "Gemini sin respuesta")


def _openai_call(base, model, api_key, prompt, user_text, timeout=12) -> str:
    url = base.rstrip("/") + "/chat/completions"
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": prompt},
            {"role": "user", "content": user_text},
        ],
        "temperature": 0.7,
        "max_tokens": 1024,
    }
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    data, _ = _http_json(url, headers, payload, timeout=timeout)
    content = data["choices"][0]["message"]["content"]
    return str(content)


def _cohere_call(api_key, prompt, user_text, timeout=20) -> str:
    """Llama a Cohere API v2 (/v2/chat). Prueba command-a-03-2025 y cae a command-r-plus-08-2024."""
    global ultimo_error_ia
    url = "https://api.cohere.com/v2/chat"
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    modelos = ["command-a-03-2025", "command-r-plus-08-2024"]
    last_err = ""
    for model in modelos:
        body = {
            "model": model,
            "messages": [
                {"role": "system", "content": prompt},
                {"role": "user", "content": user_text},
            ],
            "temperature": 0.7,
        }
        try:
            data, _ = _http_json(url, headers, body, timeout=timeout)
            text = None
            if isinstance(data, dict):
                msg = data.get("message")
                if isinstance(msg, dict):
                    content = msg.get("content")
                    if isinstance(content, list):
                        for c in content:
                            if isinstance(c, dict) and c.get("type") == "text" and c.get("text"):
                                text = c.get("text")
                                break
                    if text is None and isinstance(content, str):
                        text = content
                if text is None:
                    text = data.get("text") or data.get("response")
            if isinstance(text, str) and text.strip():
                return text.strip()
            raise RuntimeError("Respuesta sin texto")
        except Exception as e:
            last_err = str(e)
            continue
    raise RuntimeError(last_err or "Cohere sin respuesta")


def _proveedores_con_clave(cfg) -> list:
    prov = cfg.get("proveedores") if isinstance(cfg, dict) else None
    if not isinstance(prov, dict):
        prov = {}
    lista = []
    # gemini: config o entorno
    key = (prov.get("gemini") or "").strip()
    if not key:
        key = (os.environ.get("GEMINI_API_KEY") or "").strip()
    if key:
        lista.append(("gemini", key))
    for name in ("groq", "cohere", "mistral", "openrouter", "sambanova", "nvidia"):
        key = (prov.get(name) or "").strip()
        if not key:
            env_map = {
                "groq": "GROQ_API_KEY", "cohere": "COHERE_API_KEY", "mistral": "MISTRAL_API_KEY",
                "openrouter": "OPENROUTER_API_KEY", "sambanova": "SAMBANOVA_API_KEY", "nvidia": "NVIDIA_API_KEY",
            }
            key = (os.environ.get(env_map.get(name, "")) or "").strip()
        if key:
            lista.append((name, key))
    return lista


def _cta_desde_banco_o_jugada(jugada: str, idx: int = 0, historial: dict | None = None) -> str:
    """Elige un CTA natural desde banco_estilo.json evitando CTAs recientes o cae al CTA por jugada."""
    ctas_recientes = {str(x).strip().lower() for x in ((historial or {}).get("ctas") or [])[-8:] if str(x).strip()}
    if _banco_estilo is not None and hasattr(_banco_estilo, "obtener_pool_ctas_fallback"):
        try:
            pool = [str(x).strip() for x in (_banco_estilo.obtener_pool_ctas_fallback() or []) if str(x).strip()]
            frescos = [c for c in pool if c.lower() not in ctas_recientes]
            elegibles = frescos if frescos else pool
            if elegibles:
                return elegibles[idx % len(elegibles)]
        except Exception:
            pass
    if _titulos_ia is not None and hasattr(_titulos_ia, "cta_por_evento"):
        try:
            for _ in range(4):
                cand = _titulos_ia.cta_por_evento(jugada, rotar=True)
                if cand.lower() not in ctas_recientes:
                    return cand
            return _titulos_ia.cta_por_evento(jugada, rotar=True)
        except Exception:
            pass
    return _cta_overlay_para_jugada(jugada)


def _combinar_cta_config(cta_debate: str, cta_config: str) -> str:
    """Combina el CTA de debate del clip con cta_principal de config sin duplicados."""
    a = str(cta_debate or "").strip()
    b = str(cta_config or "").strip()
    if a and b:
        return _deduplicar_descripcion_yt_local(f"{a}\n{b}")
    return _deduplicar_descripcion_yt_local(a or b)


def _limpiar_titulo_ia_yt(titulo_raw: str, campeon: str, jugada: str, max_len: int = 70) -> str:
    """Limpia un título generado por IA sin volver a envolverlo si ya es sólido."""
    t = str(titulo_raw or "").strip().strip("\"'«»“”‘’")
    t = re.sub(r"#\S+", "", t)
    t = re.sub(r"\s+", " ", t).strip()
    if _titulos_ia is not None and hasattr(_titulos_ia, "sanitizar_texto_overlay_ti"):
        t = _titulos_ia.sanitizar_texto_overlay_ti(t)
    if not t:
        return generar_titulo_yt_unificado(campeon, jugada, "", max_len=max_len)
    if len(t) > max_len:
        corte = t[:max_len]
        idx = corte.rfind(" ")
        t = (corte[:idx] if idx >= 18 else corte).rstrip(" ,;:-:")
    return t


def _intentar_ia(cfg, estilo, campeon, manual, jugada, racha, frases, historial=None) -> tuple:
    """Intenta IA en cascada. Devuelve (lista_parseada, nombre_proveedor) o (None, None)."""
    global ultimo_error_ia
    ultimo_error_ia = ""
    prompt = (
        "Sos un streamer de League of Legends de LAS subiendo TUS PROPIOS clips a YouTube Shorts y TikTok. "
        "Escribí en PRIMERA PERSONA natural (ej. 'me entra a base y lo borro', 'me quisieron divear', 'le meto la R'), "
        "como hablarías en tu stream con tus viewers.\n"
        "Devolvé SOLO un JSON válido: un array de exactamente 3 objetos con claves: "
        "enfoque, titulo_yt, gancho_tiktok, descripcion_corta, cta_debate.\n"
        "- Los 3 enfoques exactos: \"Curiosidad / Pregunta\", \"Tryhard / Jugada\", \"Humor / Reacción\".\n"
        "- Variá los ángulos reales entre: desventaja (1v2/gank/1 de vida), apuesta (¿la peleabas o te ibas?), "
        "error/polémica (¿skill issue o champ roto? / regalo), y reacción (se descontroló en segundos).\n"
        "- titulo_yt: título corto y picante para YouTube Shorts (máx 58 chars, sin hashtags ni emojis). "
        "Si mencionás tu campeón, solo una vez.\n"
        "- gancho_tiktok: 1 línea ultra corta y directa para TikTok DISTINTA a titulo_yt (máx 45 chars, sin '| LoL', sin hashtags).\n"
        "- descripcion_corta: OPCIONAL, 1 frase muy corta en primera persona (máx 60 chars) o cadena vacía \"\" si el título ya dice todo. "
        "PROHIBIDO relatar la jugada como periodista o narrador en tercera persona (ej. 'el simio lo borró en plena pelea', 'entró confiado a la base enemiga').\n"
        "- cta_debate: 1 pregunta o remate seco y natural (máx 38 chars, prohibido formato encuesta '1 o 2' / 'A o B').\n"
        "- Basate EXCLUSIVAMENTE en el campeón, la jugada, la racha y la transcripción/contexto real del clip. "
        "PROHIBIDO inventar jugadas, campeones o hechos que no estén en el contexto.\n"
        "- Usá de forma natural el perfil de voz y estilo del canal (si aparece abajo) sin sonar robótico ni copiar frases literales.\n"
        "- Prohibido clichés: \"No vas a creer\", \"Increíble jugada\", \"En el clip se escucha\", "
        "\"Jugada destacada con\", \"ejecución limpia y sin errores\", \"así se gana la partida\".\n"
        "- No incluyas hashtags ni URLs en ningún campo."
    )
    if isinstance(historial, dict):
        evitar_rec = (list(historial.get("titulos") or [])[-6:] + list(historial.get("ganchos") or [])[-6:])
        if evitar_rec:
            prompt += (
                "\n- PROHIBIDO repetir o usar la misma plantilla gramatical que estos últimos clips publicados: "
                + " | ".join(dict.fromkeys(evitar_rec))
            )
            if _titulos_ia is not None and hasattr(_titulos_ia, "elegir_siguiente_angulo"):
                prompt += f"\n- Ángulo prioritario para rotar ahora: {_titulos_ia.elegir_siguiente_angulo(historial)}."
    perfil_voz = {}
    if _banco_estilo is not None:
        try:
            if hasattr(_banco_estilo, "cargar_banco_estilo"):
                _be_data = _banco_estilo.cargar_banco_estilo() or {}
                perfil_voz = _be_data.get("perfil_voz") or {}
            if hasattr(_banco_estilo, "construir_bloque_estilo_prompt"):
                _blq = _banco_estilo.construir_bloque_estilo_prompt(n_ganchos=5, n_ctas=4, n_refs=4)
                if _blq:
                    prompt += "\n\nBiblioteca de estilo personalizada del canal (adoptar tono y ritmo, NO copiar literal):\n" + _blq
        except Exception:
            pass
    user = json.dumps({
        "estilo": estilo,
        "perfil_voz": {
            "tono": perfil_voz.get("tono") or estilo,
            "muletillas": perfil_voz.get("muletillas") or "",
            "campeones_main": perfil_voz.get("campeones_main") or [],
        },
        "campeon": campeon,
        "contexto_manual": manual,
        "jugada": jugada,
        "racha": racha,
        "frases": frases[:5],
    }, ensure_ascii=False)

    providers = _proveedores_con_clave(cfg)
    if not providers:
        ultimo_error_ia = "Sin claves de IA configuradas"
        return None, None

    errores = []
    for name, key in providers:
        try:
            if name == "gemini":
                content = _gemini_call(key, prompt, user)
            elif name == "cohere":
                content = _cohere_call(key, prompt, user)
            else:
                info = _PROVIDER_INFO[name]
                content = _openai_call(info["base"], info["model"], key, prompt, user)
            m = re.search(r"\[.*\]", content, re.DOTALL)
            if m:
                content = m.group(0)
            parsed = json.loads(content)
            if not isinstance(parsed, list) or len(parsed) < 3:
                raise RuntimeError("JSON inválido o incompleto")
            ultimo_error_ia = ""
            return parsed, _display_name(name)
        except Exception as e:
            err = f"{name}: {str(e)[:200]}"
            errores.append(err)
            ultimo_error_ia = str(e)[:300]
            continue
    ultimo_error_ia = " | ".join(errores)[:500]
    return None, None


def _armar_hashtags(cfg, campeon, jugada="", incluir_shorts=True, campeon_fuente=None) -> list:
    if campeon and campeon.lower() not in ("mi campeón", "mi campeon"):
        if not _detectar_campeon_en_texto(campeon):
            campeon = ""
    hashtags_base = cfg.get("hashtags_base") if isinstance(cfg, dict) else None
    if not isinstance(hashtags_base, list) or not hashtags_base:
        hashtags_base = list(_DEFAULTS["hashtags_base"])
    _fuente_ok = campeon_fuente in ("riot", "logger", "vision", "hud")
    # Campeón primero (sin #Twitch salvo fuente Riot/HUD/logger/vision).
    tags = []
    seen_lower = set()
    if campeon and campeon.lower() not in ("", "mi campeón"):
        if campeon.lower() == "twitch" and not _fuente_ok:
            campeon = ""
        else:
            champ_tag = _normalizar_hashtag_gc(re.sub(r"[^A-Za-z0-9Á-ÿ]", "", campeon))
            if champ_tag and _es_hashtag_valido_gc(champ_tag, incluir_shorts=incluir_shorts) and champ_tag.lower() not in seen_lower:
                tags.append(champ_tag)
                seen_lower.add(champ_tag.lower())
    # hashtags_base después, sin duplicados, sin basura (#67, 1 char); sin #Gaming, #Shorts, #Twitch (salvo fuente).
    for h_raw in hashtags_base:
        for h_part in str(h_raw or "").replace(",", " ").split():
            h = _normalizar_hashtag_gc(h_part)
            if not h or not _es_hashtag_valido_gc(h, incluir_shorts=incluir_shorts):
                continue
            hl = h.lower()
            if hl in ("#gaming", "#shorts"):
                continue
            if hl == "#twitch" and not (_fuente_ok and str(campeon).lower() == "twitch"):
                continue
            if hl in seen_lower:
                continue
            seen_lower.add(hl)
            tags.append(h)
    # hashtag del evento si aplica
    jl = (jugada or "").lower()
    event_tag = None
    if "penta" in jl:
        event_tag = "#Pentakill"
    elif "outplay" in jl:
        event_tag = "#Outplay"
    elif "ace" in jl or "exterminio" in jl:
        event_tag = "#Ace"
    if event_tag and event_tag.lower() not in seen_lower:
        tags.append(event_tag)
        seen_lower.add(event_tag.lower())
    if not tags:
        for fb_t in ("#LeagueOfLegends", "#LoL", "#LoLLATAM"):
            if fb_t.lower() not in seen_lower:
                tags.append(fb_t)
                seen_lower.add(fb_t.lower())
    return tags[:5]


_VARIANTES_TITULO_POR_ANGULO = {
    "apuesta": (
        "¿La peleabas ahí o te ibas con {base}?",
        "¿Flasheabas o te la bancabas en ese {jugada}?",
        "Todo o nada en ese {jugada} con {base}",
    ),
    "desventaja": (
        "Al límite en {jugada} con {base} y se da vuelta",
        "1 de vida en ese {jugada} con {base}",
        "Me caen con todo y {base} lo da vuelta",
    ),
    "error_polemica": (
        "¿Skill issue o {base} está roto en ese {jugada}?",
        "¿Acá me regalé o salió redondo con {base}?",
        "¿Qué elo le das a este {jugada} con {base}?",
    ),
    "reaccion": (
        "Esto se descontroló en segundos con {base}",
        "Ni yo entendí cómo salió ese {jugada} con {base}",
        "Lo borré en medio segundo: {jugada} con {base}",
    ),
}

_VARIANTES_HOOK_POR_ANGULO = {
    "apuesta": (
        "¿La peleabas ahí o te ibas?",
        "¿Flasheabas o te la bancabas con {base}?",
    ),
    "desventaja": (
        "Al límite de vida y {base} lo da vuelta.",
        "Contra todos y {base} no cae.",
    ),
    "error_polemica": (
        "¿Skill issue o {base} está roto?",
        "¿Me regalé o salió perfecto?",
    ),
    "reaccion": (
        "Esto se descontroló en segundos con {base}.",
        "Ni yo entendí cómo zafé con {base}.",
    ),
}


def _elegir_variante_no_repetida(plantillas: tuple[str, ...], base: str, jugada: str, historial: dict | None, usados: set[str]) -> str:
    j_limpia = re.sub(r"_+", " ", (jugada or "").strip()) or "duelo"
    for tpl in plantillas:
        cand = tpl.format(base=base, jugada=j_limpia).strip()
        cand = re.sub(r"\s+", " ", cand)
        if cand.lower() in usados:
            continue
        if _titulos_ia is not None and hasattr(_titulos_ia, "es_copy_repetido_o_similar"):
            if (historial or {}).get("titulos") or (historial or {}).get("ganchos"):
                if _titulos_ia.es_copy_repetido_o_similar(cand, historial):
                    continue
        return cand
    cand_fb = plantillas[0].format(base=base, jugada=j_limpia).strip()
    return re.sub(r"\s+", " ", cand_fb)


def _titulo_local(enfoque, campeon, manual, jugada, angulo: str = "", historial: dict | None = None, usados: set[str] | None = None) -> str:
    base = campeon if campeon else (manual if manual else "mi campeón")
    j = re.sub(r"_+", " ", (jugada or "").strip())
    usados_eff = usados if usados is not None else set()
    if not angulo:
        if enfoque.startswith("Curiosidad"):
            angulo = "apuesta"
        elif enfoque.startswith("Tryhard"):
            angulo = "desventaja"
        else:
            angulo = "reaccion"
    variantes = _VARIANTES_TITULO_POR_ANGULO.get(angulo, _VARIANTES_TITULO_POR_ANGULO["reaccion"])
    t = _elegir_variante_no_repetida(variantes, base, j or "jugada", historial, usados_eff)
    if len(t) > 65:
        t = t[:65].rstrip()
    low = t.lower()
    for bad in _PROHIBIDOS:
        if bad in low:
            t = t.replace(bad, "").strip() or t
    return t


def _hook_local(enfoque, campeon, manual, jugada, angulo: str = "", historial: dict | None = None, usados: set[str] | None = None) -> str:
    base = campeon if campeon else (manual if manual else "mi campeón")
    j = re.sub(r"_+", " ", (jugada or "").strip())
    usados_eff = usados if usados is not None else set()
    if not angulo:
        if enfoque.startswith("Curiosidad"):
            angulo = "apuesta"
        elif enfoque.startswith("Tryhard"):
            angulo = "desventaja"
        else:
            angulo = "reaccion"
    variantes = _VARIANTES_HOOK_POR_ANGULO.get(angulo, _VARIANTES_HOOK_POR_ANGULO["reaccion"])
    return _elegir_variante_no_repetida(variantes, base, j or "outplay", historial, usados_eff)


def _angulos_rotados_para_opciones(historial: dict | None) -> list[str]:
    orden_base = ["desventaja", "apuesta", "error_polemica", "reaccion"]
    primero = "apuesta"
    if _titulos_ia is not None and hasattr(_titulos_ia, "elegir_siguiente_angulo"):
        primero = _titulos_ia.elegir_siguiente_angulo(historial)
    idx0 = orden_base.index(primero) if primero in orden_base else 0
    return [orden_base[(idx0 + k) % len(orden_base)] for k in range(3)]


def _generar_opciones_locales(contexto, estilo, cfg, campeon, manual, jugada, racha, frases, historial=None) -> list:
    tags_cfg = cfg.get("hashtags_base") if isinstance(cfg, dict) else None
    tags_yt = _armar_hashtags(cfg, campeon, jugada, incluir_shorts=True)
    cta_cfg = str(cfg.get("cta_principal") or _DEFAULTS["cta_principal"]).strip()
    link = str(cfg.get("link_principal") or _DEFAULTS["link_principal"]).strip()
    frase = _frase_fuerte(frases)
    categoria = _normalizar_categoria_evento(None, " ".join([jugada, manual, " ".join(frases)]))
    angulos_op = _angulos_rotados_para_opciones(historial)
    usados_tit: set[str] = set()
    usados_hook: set[str] = set()

    opciones = []
    for idx, enfoque in enumerate(_ENFOQUES):
        ang = angulos_op[idx % len(angulos_op)]
        titulo_base = _titulo_local(enfoque, campeon, manual, jugada, angulo=ang, historial=historial, usados=usados_tit)
        usados_tit.add(titulo_base.lower())
        titulo = _limpiar_titulo_ia_yt(
            generar_titulo_yt_unificado(campeon, jugada, titulo_base),
            campeon,
            jugada,
        )
        usados_tit.add(titulo.lower())
        gancho_tk = _hook_local(enfoque, campeon, manual, jugada, angulo=ang, historial=historial, usados=usados_hook)
        usados_hook.add(gancho_tk.lower())
        cta_debate = _cta_desde_banco_o_jugada(jugada, idx=idx, historial=historial)
        cta_yt = _combinar_cta_config(cta_debate, cta_cfg)
        desc_corta = frase if (frase and frase.lower() not in titulo.lower()) else ""

        if _titulos_ia is not None and hasattr(_titulos_ia, "construir_descripcion_youtube"):
            desc = _titulos_ia.construir_descripcion_youtube(
                descripcion=desc_corta,
                cta=cta_yt,
                link_canal=link,
                campeon=campeon,
                hashtags=tags_cfg or tags_yt,
                titulo=titulo,
            )
            caption = _titulos_ia.construir_caption_tiktok(
                gancho_o_titulo=gancho_tk,
                descripcion="",
                cta=cta_debate or cta_cfg,
                link_canal=link,
                campeon=campeon,
                hashtags=tags_cfg or tags_yt,
                historial=historial,
            )
        else:
            desc = generar_descripcion_yt_unificada(cta_yt, campeon, jugada, link, campeon_fuente=None, hashtags=tags_yt)
            caption = generar_caption_tiktok_unificado(gancho_tk, campeon, categoria, cta_debate, hashtags=tags_cfg or tags_yt)

        if len(caption) > 2200:
            caption = caption[:2197].rstrip() + "..."

        opciones.append({
            "enfoque": enfoque,
            "angulo": ang,
            "titulo_yt": titulo,
            "descripcion_yt": desc,
            "caption_tiktok": caption,
            "gancho_tiktok": gancho_tk,
            "descripcion_corta": desc_corta,
            "cta_sugerido": cta_debate,
        })
    return opciones


def _construir_opciones_desde_ia(parsed, campeon, manual, cfg, jugada="", historial=None) -> list:
    tags_cfg = cfg.get("hashtags_base") if isinstance(cfg, dict) else None
    tags_yt = _armar_hashtags(cfg, campeon, jugada, incluir_shorts=True)
    cta_cfg = str(cfg.get("cta_principal") or _DEFAULTS["cta_principal"]).strip()
    link = str(cfg.get("link_principal") or _DEFAULTS["link_principal"]).strip()
    categoria = _normalizar_categoria_evento(None, " ".join([jugada, manual]))
    angulos_op = _angulos_rotados_para_opciones(historial)
    usados_tit: set[str] = set()
    usados_hook: set[str] = set()
    hay_hist = bool(isinstance(historial, dict) and (historial.get("titulos") or historial.get("ganchos")))

    opciones = []
    for i, enfoque in enumerate(_ENFOQUES):
        ang_fallback = angulos_op[i % len(angulos_op)]
        item = parsed[i] if (isinstance(parsed, list) and i < len(parsed) and isinstance(parsed[i], dict)) else {}
        if isinstance(parsed, list):
            for it in parsed:
                if isinstance(it, dict) and str(it.get("enfoque", "")).strip() == enfoque:
                    item = it
                    break

        titulo_raw = str(item.get("titulo_yt") or "").strip()
        es_rep_tit = bool(
            hay_hist
            and titulo_raw
            and _titulos_ia is not None
            and hasattr(_titulos_ia, "es_copy_repetido_o_similar")
            and _titulos_ia.es_copy_repetido_o_similar(titulo_raw, historial)
        )
        if not titulo_raw or any(b in titulo_raw.lower() for b in _PROHIBIDOS) or es_rep_tit or titulo_raw.lower() in usados_tit:
            tb = _titulo_local(enfoque, campeon, manual, jugada, angulo=ang_fallback, historial=historial, usados=usados_tit)
            titulo = _limpiar_titulo_ia_yt(
                generar_titulo_yt_unificado(campeon, jugada, tb),
                campeon,
                jugada,
            )
        else:
            titulo = _limpiar_titulo_ia_yt(titulo_raw, campeon, jugada)
        usados_tit.add(titulo.lower())

        gancho_tk = str(item.get("gancho_tiktok") or "").strip()
        es_rep_hook = bool(
            hay_hist
            and gancho_tk
            and _titulos_ia is not None
            and hasattr(_titulos_ia, "es_copy_repetido_o_similar")
            and _titulos_ia.es_copy_repetido_o_similar(gancho_tk, historial)
        )
        if not gancho_tk or any(b in gancho_tk.lower() for b in _PROHIBIDOS) or es_rep_hook or gancho_tk.lower() in usados_hook:
            gancho_tk = _hook_local(enfoque, campeon, manual, jugada, angulo=ang_fallback, historial=historial, usados=usados_hook)
        else:
            gancho_tk = _limpiar_titulo_ia_yt(gancho_tk, campeon, jugada, max_len=60)
        usados_hook.add(gancho_tk.lower())

        desc_corta = str(item.get("descripcion_corta") or "").strip()
        if any(b in desc_corta.lower() for b in _PROHIBIDOS):
            desc_corta = ""

        cta_debate = str(item.get("cta_debate") or "").strip()
        if not cta_debate or any(b in cta_debate.lower() for b in ("1 o 2", "a o b", "lo peleabas o te ibas")):
            cta_debate = _cta_desde_banco_o_jugada(jugada, idx=i, historial=historial)
        cta_yt = _combinar_cta_config(cta_debate, cta_cfg)

        if _titulos_ia is not None and hasattr(_titulos_ia, "construir_descripcion_youtube"):
            desc = _titulos_ia.construir_descripcion_youtube(
                descripcion=desc_corta,
                cta=cta_yt,
                link_canal=link,
                campeon=campeon,
                hashtags=tags_cfg or tags_yt,
                titulo=titulo,
            )
            caption = _titulos_ia.construir_caption_tiktok(
                gancho_o_titulo=gancho_tk,
                descripcion="",
                cta=cta_debate or cta_cfg,
                link_canal=link,
                campeon=campeon,
                hashtags=tags_cfg or tags_yt,
                historial=historial,
            )
        else:
            desc = generar_descripcion_yt_unificada(cta_yt, campeon, jugada, link, campeon_fuente=None, hashtags=tags_yt)
            caption = generar_caption_tiktok_unificado(gancho_tk, campeon, categoria, cta_debate, hashtags=tags_cfg or tags_yt)

        if len(caption) > 2200:
            caption = caption[:2197].rstrip() + "..."

        ang_detectado = (
            _titulos_ia.clasificar_angulo_copy(titulo)
            if (_titulos_ia is not None and hasattr(_titulos_ia, "clasificar_angulo_copy"))
            else ang_fallback
        )
        opciones.append({
            "enfoque": enfoque,
            "angulo": ang_detectado,
            "titulo_yt": titulo,
            "descripcion_yt": desc,
            "caption_tiktok": caption,
            "gancho_tiktok": gancho_tk,
            "descripcion_corta": desc_corta,
            "cta_sugerido": cta_debate,
        })
    if hay_hist and _titulos_ia is not None and hasattr(_titulos_ia, "puntuar_candidato_copy"):
        ang_obj = _titulos_ia.elegir_siguiente_angulo(historial)
        opciones.sort(
            key=lambda o: -_titulos_ia.puntuar_candidato_copy(o.get("titulo_yt", ""), historial, angulo_objetivo=ang_obj)
        )
    return opciones


def generar_opciones_copy(contexto, estilo="mixto", config=None, contexto_manual="", base_dir=None, historial=None) -> list:
    # Releer config desde disco cada invocación (sin caché en memoria)
    _cfg_disco = config_copy()
    if isinstance(config, dict):
        cfg = dict(_cfg_disco)
        cfg.update(config)
        if isinstance(_cfg_disco.get("proveedores"), dict):
            prov = dict(_cfg_disco.get("proveedores") or {})
            if isinstance(config.get("proveedores"), dict):
                prov.update(config.get("proveedores") or {})
            cfg["proveedores"] = prov
    else:
        cfg = _cfg_disco
    estilo = str(estilo or cfg.get("estilo_copy", "mixto")).lower()
    if estilo not in ("mixto", "tryhard", "humor"):
        estilo = "mixto"

    if isinstance(contexto, str):
        if not contexto_manual:
            contexto_manual = contexto
        contexto = {}
    ctx = contexto if isinstance(contexto, dict) else {}
    campeon = str(ctx.get("campeon") or ctx.get("champion") or "").strip()
    if campeon and not _detectar_campeon_en_texto(campeon):
        campeon = ""
    manual = str(contexto_manual or ctx.get("contexto_manual") or "").strip()
    # detectar campeón en manual si no hay
    if not campeon:
        campeon = _detectar_campeon_en_texto(manual) or ""
    if not campeon and manual:
        # intentar usar manual como campeón si es corto
        if len(manual) <= 30:
            det = _detectar_campeon_en_texto(manual)
            campeon = det or ""

    jugada = str(ctx.get("jugada") or ctx.get("play_type") or "Jugada destacada").strip()
    racha = str(ctx.get("racha_kda") or ctx.get("racha") or "").strip()
    frases = ctx.get("frases") or ctx.get("phrases") or []
    frases = [str(f).strip() for f in frases if str(f).strip()]

    # si manual contiene info de jugada, enriquecer
    if manual and jugada == "Jugada destacada":
        j = _detectar_jugada(manual)
        if j != "Jugada destacada":
            jugada = j

    hist_copy = historial if isinstance(historial, dict) else obtener_historial_copy_reciente(base_dir=base_dir)

    # IA en cascada
    parsed, proveedor = _intentar_ia(cfg, estilo, campeon, manual, jugada, racha, frases, historial=hist_copy)
    if isinstance(parsed, list) and len(parsed) >= 3:
        opciones = _construir_opciones_desde_ia(parsed, campeon, manual, cfg, jugada, historial=hist_copy)
        fuente_ia = True
        proveedor_usado = proveedor or "Gemini"
        error_ia = ""
    else:
        opciones = _generar_opciones_locales(ctx, estilo, cfg, campeon, manual, jugada, racha, frases, historial=hist_copy)
        fuente_ia = False
        proveedor_usado = "Local"
        error_ia = ultimo_error_ia or ""

    if not isinstance(opciones, list) or len(opciones) != 3:
        opciones = _generar_opciones_locales(ctx, estilo, cfg, campeon, manual, jugada, racha, frases, historial=hist_copy)
        fuente_ia = False
        proveedor_usado = "Local"
        error_ia = ultimo_error_ia or ""

    for o in opciones:
        o["fuente_ia"] = fuente_ia
        o["proveedor_usado"] = proveedor_usado
        o["error_ia"] = error_ia
    return opciones


def generar_copy_clip(contexto, estilo="mixto", config=None, base_dir=None, historial=None) -> dict:
    """Genera copy natural para un clip según el estilo con anti-repetición y rotación de ángulos."""
    cfg = config if isinstance(config, dict) else config_copy()
    estilo = str(estilo or cfg.get("estilo_copy", "mixto")).lower()
    if estilo not in ("mixto", "tryhard", "humor"):
        estilo = "mixto"

    ctx = contexto if isinstance(contexto, dict) else {}
    campeon_raw = str(ctx.get("campeon") or ctx.get("champion") or "").strip()
    campeon = campeon_raw if campeon_raw else ""
    if campeon and campeon.lower() not in ("mi campeón", "mi campeon") and not _detectar_campeon_en_texto(campeon):
        campeon = _detectar_campeon_en_texto(ctx) or ""
    if not campeon:
        campeon = _detectar_campeon_en_texto(ctx) or ""
    # no usar placeholder "mi campeón" en el copy; si no hay campeón, omitirlo
    if campeon == "mi campeón":
        campeon = ""
    _manual = obtener_campeon_manual(config=cfg, metadata=ctx)
    if _manual:
        campeon = _manual
        ctx["campeon"] = _manual
        ctx["campeon_fuente"] = "manual"
    manual = str(ctx.get("contexto_manual") or "").strip()
    jugada = str(ctx.get("jugada") or ctx.get("play_type") or "Jugada destacada").strip()
    racha = str(ctx.get("racha_kda") or ctx.get("racha") or "").strip()
    frases = ctx.get("frases") or ctx.get("phrases") or []
    frases = [str(f).strip() for f in frases if str(f).strip()]
    frase = _frase_fuerte(frases)

    cta = str(cfg.get("cta_principal") or _DEFAULTS["cta_principal"]).strip()
    link = str(cfg.get("link_principal") or _DEFAULTS["link_principal"]).strip()
    tags = _armar_hashtags(cfg, campeon if campeon != "mi campeón" else "", jugada, incluir_shorts=True, campeon_fuente=ctx.get("campeon_fuente"))
    hashtag_str = " ".join(tags)

    categoria = _normalizar_categoria_evento(ctx.get("categoria_evento") or ctx.get("categoria") or ctx.get("categoria_evento"), " ".join([jugada, manual, " ".join(frases)]))
    ctx["categoria_evento"] = categoria

    hist_copy = historial if isinstance(historial, dict) else obtener_historial_copy_reciente(base_dir=base_dir)
    hay_hist = bool(hist_copy.get("titulos") or hist_copy.get("ganchos"))

    # gancho (descartar si repite literal o plantilla reciente, salvo que no haya colisión)
    gancho = str(ctx.get("gancho_overlay") or ctx.get("hook_texto") or ctx.get("gancho") or "").strip()
    gancho_repetido = bool(
        hay_hist
        and gancho
        and _titulos_ia is not None
        and hasattr(_titulos_ia, "es_copy_repetido_o_similar")
        and _titulos_ia.es_copy_repetido_o_similar(gancho, hist_copy)
    )
    if not gancho or gancho_repetido:
        gancho = seleccionar_gancho(
            candidatos=None,
            historial=hist_copy,
            base_dir=base_dir,
            categoria=categoria,
            campeon=campeon,
            contexto=" ".join([jugada, manual, frase]).strip(),
        )
    # validar hook minimal
    try:
        if _titulos_ia is not None and not _titulos_ia.validar_texto_overlay(gancho, comparar_fallback=False):
            gancho = seleccionar_gancho(
                candidatos=list(_titulos_ia.BANCO_FALLBACK.get(categoria, _titulos_ia.BANCO_FALLBACK["solokill"])),
                historial=hist_copy,
                base_dir=base_dir,
                categoria=categoria,
                campeon=campeon,
            )
    except Exception:
        pass

    cta_overlay = str(ctx.get("cta_overlay") or ctx.get("cta_texto") or "").strip()
    if not cta_overlay:
        cta_overlay = _cta_desde_banco_o_jugada(categoria or jugada, idx=len(hist_copy.get("ctas") or []), historial=hist_copy)

    # jugada en palabras
    jp = jugada_en_palabras(categoria, gancho, campeon)

    titulo_yt = construir_titulo_youtube(
        campeon=campeon,
        jugada=jugada,
        gancho=gancho,
        historial=hist_copy,
        base_dir=base_dir,
    )

    descripcion_yt = generar_descripcion_yt_unificada(
        cta_overlay, campeon, jugada, link,
        campeon_fuente=ctx.get("campeon_fuente"),
        hashtags=tags,
    )

    caption_tiktok = generar_caption_tiktok_unificado(
        gancho,
        campeon,
        categoria,
        cta_overlay,
        jp,
        hashtags=cfg.get("hashtags_base") if isinstance(cfg, dict) else None,
    )
    angulo_elegido = (
        _titulos_ia.clasificar_angulo_copy(gancho)
        if (_titulos_ia is not None and hasattr(_titulos_ia, "clasificar_angulo_copy"))
        else "reaccion"
    )

    # legacy
    titulo = titulo_yt
    descripcion = descripcion_yt
    razon = descripcion_yt

    return {
        "titulo_yt": titulo_yt,
        "descripcion_yt": descripcion_yt,
        "caption_tiktok": caption_tiktok,
        "estilo_copy": estilo,
        "angulo": angulo_elegido,
        "titulo": titulo,
        "descripcion": descripcion,
        "razon": razon,
        "hashtags": hashtag_str,
        "categoria_evento": categoria,
        "gancho_overlay": gancho,

        "gancho_video": gancho,

        "titulo_youtube": titulo_yt,

        "titulo_tiktok": (caption_tiktok.splitlines()[0] if caption_tiktok else gancho),

        "descripcion_tiktok": caption_tiktok,

        "cta_overlay": cta_overlay,

        "jugada_palabras": jp,

    }


# alias antiguo
def _refinar_con_ia(titulo, descripcion, caption, contexto, estilo, cfg):
    return None


def extraer_campeon_de_contexto(texto) -> str:
    """Extrae un campeón de un texto de contexto (ej. 'Zaahen - Double Kill | dialogo')."""
    det = _detectar_campeon_en_texto(texto)
    if det:
        return det
    base = str(texto or "").split("|")[0].split("-")[0].strip()
    if base:
        return base.split()[0]
    return ""


def reconstruir_cta_hashtags(titulo, campeon_contexto, config=None, incluir_shorts=True):
    """Reconstruye Descripción YouTube / Caption TikTok con CTA/link de config y
    hashtags con prioridad #Campeón + hashtags_base (sin duplicar el título ni hardcodear)."""
    cfg = config if isinstance(config, dict) else config_copy()
    cta_cfg = str(cfg.get("cta_principal") or _DEFAULTS["cta_principal"]).strip()
    link = str(cfg.get("link_principal") or _DEFAULTS["link_principal"]).strip()
    campeon = extraer_campeon_de_contexto(campeon_contexto)
    tags_base = cfg.get("hashtags_base") if isinstance(cfg, dict) else None
    tags = _armar_hashtags(cfg, campeon, "", incluir_shorts=incluir_shorts)
    hashtag_str = " ".join(tags)
    hook = (titulo or "").strip()
    cta_debate = _cta_desde_banco_o_jugada(campeon_contexto)
    cta_yt = _combinar_cta_config(cta_debate, cta_cfg)

    if _titulos_ia is not None and hasattr(_titulos_ia, "construir_descripcion_youtube"):
        desc = _titulos_ia.construir_descripcion_youtube(
            descripcion="",
            cta=cta_yt,
            link_canal=link,
            campeon=campeon,
            hashtags=tags_base or tags,
            titulo=hook,
        )
        caption = _titulos_ia.construir_caption_tiktok(
            gancho_o_titulo=hook,
            descripcion="",
            cta=cta_debate or cta_cfg,
            link_canal=link,
            campeon=campeon,
            hashtags=tags_base or tags,
        )
    else:
        partes_yt = [x for x in (cta_yt, f"Streams en vivo: {link}" if link else "") if x]
        cuerpo_yt = _deduplicar_descripcion_yt_local("\n".join(partes_yt))
        desc = (cuerpo_yt + (f"\n\n{hashtag_str}" if hashtag_str else "")).strip()
        tags_tk = _armar_hashtags(cfg, campeon, "", incluir_shorts=False)
        cta_tk = _cta_tiktok_gc(cta_debate or cta_cfg, link)
        partes_tk = [x for x in (hook, cta_tk, " ".join(tags_tk)) if x]
        caption = "\n".join(partes_tk).strip()

    if len(caption) > 2200:
        caption = caption[:2197].rstrip() + "..."
    return {
        "descripcion_youtube": desc,
        "caption_tiktok": caption,
        "hashtags": hashtag_str,
    }


# aliases
reconstruir_copy_cta = reconstruir_cta_hashtags
rebuild_cta_hashtags = reconstruir_cta_hashtags
