"""Subtítulos virales (.ass) quemados automáticamente.

Funciones chicas y constantes con nombre. Diseñado para el layout de main.py:
bloque superior 1080x640 (cámara/stats) y bloque inferior 1080x1280 (juego).
"""

import json
import logging
import os
import re
import subprocess
import tempfile
import urllib.request
from pathlib import Path
from typing import Any

_log = logging.getLogger(__name__)

# --- Estilo ASS (configurable por constante) ---
COLOR_DORADO_MARCA = "#C8AA6E"
ASS_PLAYRES_X = 1080
ASS_PLAYRES_Y = 1920
ASS_FONTNAME = "Arial Black"
ASS_FONTNAME_ALT = "Impact"
ASS_FONTSIZE = 58
# En karaoke ASS (\k), PrimaryColour es el color iluminado (ya hablado) y SecondaryColour el base (por hablar)
ASS_PRIMARY = "&H006EAAC8"       # Dorado de marca #C8AA6E (BGR)
ASS_SECONDARY = "&H00FFFFFF"     # Blanco puro
ASS_OUTLINE_COLOR = "&H00000000"
ASS_BACK_COLOR = "&H00000000"
ASS_OUTLINE = 5.0
ASS_SHADOW = 2.5
ASS_ALIGNMENT = 2
ASS_MARGIN_L = 70
ASS_MARGIN_R = 120               # Zona segura derecha para botones de TikTok / Shorts
ASS_MARGIN_V = 1220

# Segmentación
MAX_PALABRAS_BLOQUE = 4
MAX_CHARS_BLOQUE = 22

# Glosario base de correcciones foneticas frecuentes de Whisper en LoL (es_AR)
GLOSARIO_LOL_DEFAULT: dict[str, str] = {
    "yaso": "Yasuo",
    "yasu": "Yasuo",
    "yasú": "Yasuo",
    "yone": "Yone",
    "casante": "K'Sante",
    "csante": "K'Sante",
    "ksante": "K'Sante",
    "k'sante": "K'Sante",
    "rumbo": "Rumble",
    "rambel": "Rumble",
    "rambl": "Rumble",
    "sailas": "Sylas",
    "silas": "Sylas",
    "atrox": "Aatrox",
    "atros": "Aatrox",
    "calista": "Kalista",
    "fiora": "Fiora",
    "anivia": "Anivia",
    "darius": "Darius",
    "garen": "Garen",
    "riven": "Riven",
    "irelia": "Irelia",
    "akali": "Akali",
    "zed": "Zed",
    "lee sin": "Lee Sin",
    "lisin": "Lee Sin",
    "bork": "Hoja del Rey",
    "zhonya": "Zhonya",
    "zonyas": "Zhonya",
    "liandry": "Liandry",
    "rabadon": "Rabadon",
    "nachor": "Nashor",
    "nash": "Nashor",
    "baron": "Barón",
    "herald": "Heraldo",
    "drake": "Dragón",
    "inhib": "inhibidor",
    "gank": "gank",
    "gankeo": "gankeo",
    "ultiar": "ultear",
    "ulti": "ulti",
    "vision": "visión",
    "paso": "pasó",
    "esta": "está",
    "estan": "están",
    "como": "cómo",
    "aca": "acá",
    "alla": "allá",
    "asi": "así",
    "mas": "más",
    "tambien": "también",
    "recien": "recién",
    "robo": "robó",
    "robe": "robé",
    "mato": "mató",
    "mate": "maté",
}

_PALABRAS_NO_CORTAR = frozenset({
    "el", "la", "los", "las", "un", "una", "unos", "unas",
    "de", "del", "al", "a", "en", "por", "para", "con", "sin",
    "que", "se", "me", "te", "le", "les", "nos", "y", "o", "ni",
    "mi", "tu", "su",
})

_GLOSARIO_COMPILADO_CACHE: dict[int, list[tuple[re.Pattern[str], str]]] = {}

_PUNTUACION_SUELTA = re.compile(r"^[.,!?;:…\-–—]+$")


_ALUCINACIONES_SUB = (
    "gracias por ver",
    "gracias por mirar",
    "amara.org",
    "subtitulos realizados",
    "subtítulos realizados",
    "subtitulado por",
    "suscribete",
    "suscríbete",
    "suscribite",
    "dale like",
    "no olvides suscribirte",
)
_MULETILLAS_SOLAS = frozenset({"eh", "ehh", "ehhh", "em", "emm", "mmm", "este", "hm", "hmm"})


def _es_basura(texto: str) -> bool:
    t = _limpiar_texto(texto)
    if not t:
        return True
    if _PUNTUACION_SUELTA.match(t):
        return True
    if re.fullmatch(r"[\*\[\]\(\)♪\s]+", str(texto or "").strip()):
        return True
    # alucinaciones residuales típicas y muletillas sueltas
    low = t.lower().strip("[](){}.,!?¿¡… ")
    if low in {"música", "musica", "aplausos", "risas", "[música]", "(música)"}:
        return True
    if low in _MULETILLAS_SOLAS:
        return True
    if any(frag in low for frag in _ALUCINACIONES_SUB):
        return True
    return False


def _limpiar_texto(texto: str) -> str:
    t = str(texto or "")
    t = re.sub(r"\*[^*]*\*", " ", t)
    t = re.sub(r"\[[^\]]*\]", " ", t)
    t = re.sub(r"\([^)]*\)", " ", t)
    t = t.replace("♪", " ")
    return re.sub(r"\s+", " ", t).strip()


def cargar_glosario_lol(ruta_json: str | Path | None = None) -> dict[str, str]:
    """Carga el glosario por defecto mezclado con overrides de un glosario_lol.json opcional."""
    glosario = dict(GLOSARIO_LOL_DEFAULT)
    if ruta_json is None:
        try:
            from config_utils import BASE_DIR
            cand = Path(BASE_DIR) / "glosario_lol.json"
        except Exception:
            cand = Path("glosario_lol.json")
    else:
        cand = Path(ruta_json)

    if cand.is_file():
        try:
            extra = json.loads(cand.read_text(encoding="utf-8"))
            if isinstance(extra, dict):
                for k, v in extra.items():
                    ks = str(k or "").strip().lower()
                    vs = str(v or "").strip()
                    if ks and vs:
                        glosario[ks] = vs
        except Exception:
            pass
    return glosario


def aplicar_glosario_lol(texto: str, glosario: dict[str, str] | None = None) -> str:
    """Corrige errores foneticos de terminos/campeones de LoL sin llamar a IA."""
    t = str(texto or "")
    if not t:
        return t
    mapa = glosario if glosario is not None else GLOSARIO_LOL_DEFAULT
    if not mapa:
        return t
    cache_key = id(mapa)
    reglas = _GLOSARIO_COMPILADO_CACHE.get(cache_key)
    if reglas is None:
        reglas = [
            (re.compile(rf"(?<!\w){re.escape(k)}(?!\w)", flags=re.IGNORECASE), v)
            for k, v in sorted(mapa.items(), key=lambda kv: len(kv[0]), reverse=True)
            if k
        ]
        if len(_GLOSARIO_COMPILADO_CACHE) > 8:
            _GLOSARIO_COMPILADO_CACHE.clear()
        _GLOSARIO_COMPILADO_CACHE[cache_key] = reglas
    for pat, reemplazo in reglas:
        t = pat.sub(reemplazo, t)
    return t


def _fmt_srt_time(seg: float) -> str:
    s = max(0.0, float(seg))
    hh = int(s // 3600)
    mm = int((s % 3600) // 60)
    ss = int(s % 60)
    ms = int(round((s - int(s)) * 1000))
    if ms >= 1000:
        ms = 999
    return f"{hh:02d}:{mm:02d}:{ss:02d},{ms:03d}"


def guardar_bloques_srt(bloques: list[dict[str, Any]], ruta_srt: str | Path) -> Path:
    """Guarda bloques editados ({inicio, fin, texto}) de vuelta a formato .srt de forma atomica."""
    destino = Path(ruta_srt)
    destino.parent.mkdir(parents=True, exist_ok=True)
    partes: list[str] = []
    idx = 1
    for b in bloques or []:
        txt = str(b.get("texto") or "").strip()
        ini = float(b.get("inicio", 0.0))
        fin = max(ini, float(b.get("fin", ini)))
        if not txt or fin <= ini:
            continue
        partes.append(f"{idx}\n{_fmt_srt_time(ini)} --> {_fmt_srt_time(fin)}\n{txt}\n")
        idx += 1
    raw = "\n".join(partes).encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(prefix=destino.stem + "_", suffix=".tmp", dir=str(destino.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw)
        os.replace(tmp_name, destino)
    except Exception:
        try:
            Path(tmp_name).unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return destino


def _cache_iconos_default() -> Path:
    try:
        from config_utils import BASE_DIR
        return Path(BASE_DIR) / "cache_riot" / "champ_icons"
    except Exception:
        return Path("cache_riot") / "champ_icons"


def obtener_icono_campeon_png(
    campeon: str,
    cache_dir: str | Path | None = None,
    permitir_descarga: bool = True,
) -> Path | None:
    """Obtiene y cachea el icono cuadrado PNG oficial de un campeon desde Data Dragon."""
    if not str(campeon or "").strip():
        return None
    try:
        from generador_miniatura_yt import normalizar_id_campeon, obtener_version_ddragon
        champ_id = normalizar_id_campeon(campeon)
    except Exception:
        champ_id = re.sub(r"[^a-zA-Z0-9]", "", str(campeon))
        if not champ_id:
            return None
        champ_id = champ_id[0].upper() + champ_id[1:]
        obtener_version_ddragon = None  # type: ignore[assignment]

    carpeta = Path(cache_dir) if cache_dir else _cache_iconos_default()
    carpeta.mkdir(parents=True, exist_ok=True)
    local = carpeta / f"{champ_id}.png"
    if local.is_file() and local.stat().st_size > 0:
        return local
    if not permitir_descarga:
        return None

    version = obtener_version_ddragon(carpeta.parent) if obtener_version_ddragon else "14.24.1"
    url = f"https://ddragon.leagueoflegends.com/cdn/{version}/img/champion/{champ_id}.png"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "ClipsLoL/4.2"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read()
        if not raw or not raw.startswith(b"\x89PNG"):
            return None
        fd, tmp_name = tempfile.mkstemp(prefix=champ_id + "_", suffix=".tmp", dir=str(carpeta))
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(raw)
            os.replace(tmp_name, local)
        except Exception:
            Path(tmp_name).unlink(missing_ok=True)
            raise
        return local
    except Exception:
        return None


_AGENTES_VALORANT_UUID_FALLBACK: dict[str, str] = {
    "jett": "add6443a-41bd-e414-f6ad-e58d267f4e95",
    "reyna": "a3bfb853-43b2-7238-a4f1-ad90e9e46bcc",
    "omen": "8e253930-4c05-31dd-1b6c-968525494517",
    "sova": "320b2a48-4d9b-a075-30f1-1f93a9b638fa",
    "sage": "569fdd95-4d10-43ab-ca70-79becc718b46",
    "raze": "f94c3b30-42be-e959-889c-5aa313dba261",
    "clove": "1dbf2edd-4729-0984-3115-daa5eed44993",
    "iso": "0e38b510-41a8-5780-5e8f-568b2a4f2d6c",
    "cypher": "117ed9e3-49f3-6512-3ccf-0cada7e3823b",
    "killjoy": "1e58de9c-4950-5125-93e9-a0aee9f98746",
    "chamber": "22697a3d-45bf-8dd7-4fec-84a9e28c69d7",
    "neon": "bb2a4828-46eb-8cd1-e765-15848195d751",
    "viper": "707eab51-4836-f488-046a-cda6bf494859",
    "phoenix": "eb93336a-449b-9c1b-0a54-a891f7921d69",
    "brimstone": "9f0d8ba9-4140-b941-57d3-a7ad57c6b417",
    "breach": "5f8d3a7f-467b-97f3-062c-13acf203c006",
    "skye": "6f2a04ca-43e0-be17-7f36-b3908627744d",
    "fade": "dade69b4-4f5a-8528-247b-219e5a1facd6",
    "gekko": "e370fa57-4757-3604-3648-499e1f642d3f",
    "deadlock": "cc8b64c8-4b25-4ff9-6e7f-37b4da43d235",
    "vyse": "efba5359-4016-a1e5-7626-b1ae76895940",
    "yoru": "7f94d92c-4234-0a36-9646-3a87eb8b5c89",
    "astra": "41fb69c1-4189-7b37-f117-bcaf1e96f1bf",
    "harbor": "95b78ed7-4637-86d9-7e41-71ba8c293152",
    "kayo": "601dbbe7-43ce-be57-2a40-4abd24953621",
}


def _normalizar_clave_agente_valorant(agente: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(agente or "").strip().lower())


def _cargar_mapa_agentes_valorant(carpeta: Path, permitir_descarga: bool = True) -> dict[str, str]:
    """Devuelve {clave_normalizada: url_icono_png} usando caché JSON + valorant-api.com + fallback."""
    cache_json = carpeta / "_valorant_agents.json"
    mapa: dict[str, str] = {}
    if cache_json.is_file():
        try:
            data = json.loads(cache_json.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data:
                mapa.update({str(k): str(v) for k, v in data.items() if v})
        except Exception:
            pass
    if not mapa and permitir_descarga:
        try:
            req = urllib.request.Request(
                "https://valorant-api.com/v1/agents?isPlayableCharacter=true",
                headers={"User-Agent": "ClipsLoL/4.4"},
            )
            with urllib.request.urlopen(req, timeout=8) as resp:
                payload = json.loads(resp.read().decode("utf-8", errors="replace"))
            for item in (payload.get("data") or []):
                nom = _normalizar_clave_agente_valorant(item.get("displayName", ""))
                ico = str(item.get("displayIcon") or "").strip()
                if nom and ico:
                    mapa[nom] = ico
            if mapa:
                try:
                    cache_json.write_text(json.dumps(mapa, ensure_ascii=False, indent=2), encoding="utf-8")
                except Exception:
                    pass
        except Exception:
            pass
    for k, uid in _AGENTES_VALORANT_UUID_FALLBACK.items():
        mapa.setdefault(k, f"https://media.valorant-api.com/agents/{uid}/displayicon.png")
    return mapa


def obtener_icono_agente_valorant_png(
    agente: str,
    cache_dir: str | Path | None = None,
    permitir_descarga: bool = True,
) -> Path | None:
    """Obtiene y cachea el icono cuadrado PNG de un agente de Valorant (valorant-api.com, sin API key)."""
    clave = _normalizar_clave_agente_valorant(agente)
    if not clave:
        return None
    carpeta = Path(cache_dir) if cache_dir else _cache_iconos_default()
    carpeta.mkdir(parents=True, exist_ok=True)
    local = carpeta / f"val_{clave}.png"
    if local.is_file() and local.stat().st_size > 0:
        return local
    if not permitir_descarga:
        return None
    mapa = _cargar_mapa_agentes_valorant(carpeta, permitir_descarga=True)
    url = mapa.get(clave)
    if not url:
        return None
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "ClipsLoL/4.4"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read()
        if not raw or not raw.startswith(b"\x89PNG"):
            return None
        fd, tmp_name = tempfile.mkstemp(prefix=f"val_{clave}_", suffix=".tmp", dir=str(carpeta))
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(raw)
            os.replace(tmp_name, local)
        except Exception:
            Path(tmp_name).unlink(missing_ok=True)
            raise
        return local
    except Exception:
        return None


def obtener_icono_entidad_png(
    nombre: str,
    perfil_juego: str = "lol",
    cache_dir: str | Path | None = None,
    permitir_descarga: bool = True,
) -> Path | None:
    """Resuelve el icono cuadrado PNG según el perfil activo (Campeón en LoL/TFT, Agente en Valorant)."""
    pid = str(perfil_juego or "lol").strip().lower()
    if pid in ("valorant", "val"):
        return obtener_icono_agente_valorant_png(nombre, cache_dir=cache_dir, permitir_descarga=permitir_descarga)
    if pid in ("lol", "tft"):
        return obtener_icono_campeon_png(nombre, cache_dir=cache_dir, permitir_descarga=permitir_descarga)
    return None


def detectar_campeon_en_texto(texto: str, nombres_campeones: list[str] | None = None) -> str | None:
    """Detecta la primera mencion a un campeon en un bloque de subtitulo."""
    t = str(texto or "")
    if not t:
        return None
    candidatos = nombres_campeones or [
        "K'Sante", "Yasuo", "Yone", "Rumble", "Sylas", "Fiora", "Anivia",
        "Kalista", "Aatrox", "Darius", "Garen", "Riven", "Irelia", "Akali", "Zed", "Lee Sin",
    ]
    for nombre in candidatos:
        if re.search(rf"(?<!\w){re.escape(nombre)}(?!\w)", t, flags=re.IGNORECASE):
            return nombre
    return None


def extraer_eventos_iconos_campeon(
    bloques: list[dict[str, Any]],
    cache_dir: str | Path | None = None,
    campeon_default: str | None = None,
    nombres_campeones: list[str] | None = None,
    permitir_descarga: bool = False,
) -> list[dict[str, Any]]:
    """Prepara eventos [{inicio, fin, campeon, icono_path}] para componer iconos PNG al lado del subtitulo."""
    eventos: list[dict[str, Any]] = []
    iconos_cache: dict[str, Path | None] = {}
    for b in bloques or []:
        txt = _limpiar_texto(b.get("texto", ""))
        if not txt or _es_basura(txt):
            continue
        camp = detectar_campeon_en_texto(txt, nombres_campeones=nombres_campeones) or campeon_default
        if not camp:
            continue
        if camp not in iconos_cache:
            iconos_cache[camp] = obtener_icono_campeon_png(camp, cache_dir=cache_dir, permitir_descarga=permitir_descarga)
        icono_p = iconos_cache[camp]
        if icono_p is None:
            continue
        ini = float(b.get("inicio", 0.0))
        fin = float(b.get("fin", ini))
        if fin > ini:
            eventos.append({"inicio": ini, "fin": fin, "campeon": camp, "icono_path": str(icono_p)})
    return eventos


def corregir_srt_con_ia(bloques, champion, pedir_json_ia):
    """Corrige fonética con IA; fallback seguro a los bloques originales."""
    originales = [dict(b) for b in (bloques or [])]
    items = []
    for idx, b in enumerate(originales):
        txt = _limpiar_texto(b.get("texto", ""))
        if txt:
            items.append({"i": idx, "texto": txt})
    if not items:
        return originales
    contenido = (
        "Sos corrector de transcripciones de League of Legends en español rioplatense. "
        "Corregí ÚNICAMENTE errores fonéticos de nombres de campeones, habilidades, términos de LoL "
        "y español rioplatense. Campeón principal: " + str(champion or "") + ". "
        "No cambies el sentido, no agregues ni inventes frases, mantené exactamente los mismos índices. "
        "Devolvé SOLO JSON: lista de objetos {\"i\": <índice>, \"texto\": \"<texto corregido>\"}.\n"
        + json.dumps(items, ensure_ascii=False)
    )
    datos = None
    try:
        datos = pedir_json_ia(contenido)
    except Exception:
        datos = None
    if not isinstance(datos, list):
        return originales
    correcciones = {}
    for d in datos:
        if isinstance(d, dict) and "i" in d and "texto" in d:
            try:
                correcciones[int(d["i"])] = _limpiar_texto(str(d["texto"]))
            except (ValueError, TypeError):
                continue
    resultado = []
    for idx, b in enumerate(originales):
        nb = dict(b)
        if idx in correcciones and _limpiar_texto(nb.get("texto", "")):
            nb["texto"] = correcciones[idx]
        resultado.append(nb)
    return resultado


def segmentar_en_bloques(
    bloques,
    max_palabras=MAX_PALABRAS_BLOQUE,
    max_chars=MAX_CHARS_BLOQUE,
    aplicar_glosario: bool = False,
    glosario: dict[str, str] | None = None,
):
    """Divide bloques largos en sub-bloques cortos, repartiendo el tiempo proporcionalmente."""
    mp = max_palabras
    mc = max_chars

    def _agrupar_local(palabras):
        chunks = []
        actual = []
        chars_actual = 0
        for w in palabras:
            w = w.strip()
            if not w or _es_basura(w):
                continue
            nuevo_chars = chars_actual + (1 if actual else 0) + len(w)
            if actual and (len(actual) >= mp or nuevo_chars > mc):
                chunks.append(actual)
                actual = [w]
                chars_actual = len(w)
            else:
                actual.append(w)
                chars_actual = nuevo_chars
        if actual:
            chunks.append(actual)
        out = []
        for c in chunks:
            txt = " ".join(c).strip()
            if _es_basura(txt):
                continue
            out.append(c)
        return out

    resultado = []
    for b in (bloques or []):
        inicio = float(b.get("inicio", 0.0))
        fin = float(b.get("fin", inicio))
        if fin < inicio:
            fin = inicio
        texto = _limpiar_texto(b.get("texto", ""))
        if aplicar_glosario and texto:
            texto = aplicar_glosario_lol(texto, glosario=glosario)
        if not texto or _es_basura(texto):
            continue
        palabras = texto.split()
        chunks = _agrupar_local(palabras)
        if not chunks:
            continue
        # tiempo proporcional por cantidad de caracteres de cada palabra
        total_chars = sum(len(w) for w in palabras) or 1
        # asignar a cada chunk su peso por chars
        pesos = []
        for c in chunks:
            pesos.append(sum(len(w) for w in c) or 1)
        peso_total = sum(pesos) or 1
        t = inicio
        for c, peso in zip(chunks, pesos):
            dur = (fin - inicio) * (peso / peso_total)
            sub_inicio = t
            sub_fin = min(fin, t + dur)
            if sub_fin <= sub_inicio:
                sub_fin = min(fin, sub_inicio + 0.05)
            resultado.append({"inicio": sub_inicio, "fin": sub_fin, "texto": " ".join(c)})
            t = sub_fin
        # asegurar último llega a fin
        if resultado and abs(resultado[-1]["fin"] - fin) > 1e-9:
            resultado[-1]["fin"] = fin
    return resultado


def _fmt_ass_time(seg: float) -> str:
    if seg < 0:
        seg = 0.0
    h = int(seg // 3600)
    m = int((seg % 3600) // 60)
    s = int(seg % 60)
    cs = int(round((seg - int(seg)) * 100))
    if cs >= 100:
        cs = 99
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _escape_ass(texto: str) -> str:
    t = texto.replace("\\", "\\\\")
    t = t.replace("{", "\\{").replace("}", "\\}")
    t = t.replace("\n", "\\N")
    return t


def generar_ass(
    bloques,
    ruta_salida,
    champion=None,
    aplicar_glosario: bool = True,
    glosario: dict[str, str] | None = None,
):
    """Genera un archivo .ass con karaoke palabra por palabra y glosario LoL opcional."""
    ruta = Path(ruta_salida)
    ruta.parent.mkdir(parents=True, exist_ok=True)
    mapa_glosario = (glosario if glosario is not None else cargar_glosario_lol()) if aplicar_glosario else None
    lineas = []
    lineas.append("[Script Info]")
    lineas.append("Title: Subtitulos virales")
    lineas.append("ScriptType: v4.00+")
    lineas.append(f"PlayResX: {ASS_PLAYRES_X}")
    lineas.append(f"PlayResY: {ASS_PLAYRES_Y}")
    lineas.append("WrapStyle: 0")
    lineas.append("ScaledBorderAndShadow: yes")
    lineas.append("")
    lineas.append("[V4+ Styles]")
    lineas.append("Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding")
    lineas.append(
        f"Style: Default,{ASS_FONTNAME},{ASS_FONTSIZE},{ASS_PRIMARY},{ASS_SECONDARY},"
        f"{ASS_OUTLINE_COLOR},{ASS_BACK_COLOR},-1,0,0,0,100,100,0,0,1,{ASS_OUTLINE},{ASS_SHADOW},"
        f"{ASS_ALIGNMENT},{ASS_MARGIN_L},{ASS_MARGIN_R},{ASS_MARGIN_V},1"
    )
    lineas.append("")
    lineas.append("[Events]")
    lineas.append("Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text")
    for b in (bloques or []):
        inicio = float(b.get("inicio", 0.0))
        fin = float(b.get("fin", inicio))
        if fin <= inicio:
            continue
        texto = _limpiar_texto(b.get("texto", ""))
        if mapa_glosario is not None and texto:
            texto = aplicar_glosario_lol(texto, glosario=mapa_glosario)
        if not texto or _es_basura(texto):
            continue
        words_reales = [
            w for w in (b.get("words") or [])
            if isinstance(w, dict) and "inicio" in w and "fin" in w and str(w.get("palabra") or "").strip()
        ]
        partes = []
        if words_reales:
            for wd in words_reales:
                w_txt = str(wd["palabra"]).strip()
                dur_w = max(0.01, float(wd["fin"]) - float(wd["inicio"]))
                dur_cs = max(1, int(round(dur_w * 100)))
                partes.append(f"{{\\k{dur_cs}}}{_escape_ass(w_txt.upper())}")
        else:
            palabras = texto.split()
            # distribuir duración por caracteres (fallback cuando no hay timestamps por palabra)
            total = sum(len(w) for w in palabras) or 1
            for w in palabras:
                dur_cs = max(1, int(round((fin - inicio) * (len(w) / total) * 100)))
                partes.append(f"{{\\k{dur_cs}}}{_escape_ass(w.upper())}")
        texto_ass = " ".join(partes)
        # asegurar mayúsculas (las palabras ya se convierten arriba)
        lineas.append(
            f"Dialogue: 0,{_fmt_ass_time(inicio)},{_fmt_ass_time(fin)},Default,,0,0,0,,{texto_ass}"
        )
    ruta.write_text("\n".join(lineas) + "\n", encoding="utf-8")
    return ruta


def _cargar_fuente_burbuja(size: int, estilo_texto: dict | None = None):
    from PIL import ImageFont

    try:
        import render_graficos as _rg
        f_ov = _rg._cargar_fuente_overlay(int(size), estilo_texto=estilo_texto)
        if f_ov is not None:
            return f_ov
    except Exception:
        pass

    candidatos: list[str] = []
    try:
        from config_utils import BASE_DIR
        fonts_dir = Path(BASE_DIR) / "assets" / "fonts"
        for nom in ("Montserrat-ExtraBold.ttf", "Poppins-ExtraBold.ttf", "Anton-Regular.ttf"):
            fp = fonts_dir / nom
            if fp.is_file():
                candidatos.append(str(fp))
    except Exception:
        pass

    candidatos.extend([
        "Montserrat-ExtraBold.ttf",
        "Poppins-ExtraBold.ttf",
        "C:/Windows/Fonts/segoeuib.ttf",
        "C:/Windows/Fonts/arialbd.ttf",
        "arialbd.ttf",
        "arial.ttf",
    ])
    for cand in candidatos:
        try:
            return ImageFont.truetype(cand, int(size))
        except Exception:
            continue
    return ImageFont.load_default()


def ajustar_ritmo_bloques(
    bloques: list[dict[str, Any]],
    *,
    adelanto_s: float = 0.08,
    cola_s: float = 0.18,
    dur_min_s: float = 0.7,
    evitar_gancho_hasta_s: float = 0.0,
    comparten_zona_vertical: bool = False,
    duracion_clip_s: float | None = None,
) -> list[dict[str, Any]]:
    """Ajusta timing perceptivo de subtitulos: adelanto unico, cola, duracion minima y recorte al clip.

    La exclusion por gancho (`evitar_gancho_hasta_s`) solo aplica si `comparten_zona_vertical=True`.
    """
    salida: list[dict[str, Any]] = []
    for b in sorted(bloques or [], key=lambda x: float(x.get("inicio", 0.0))):
        txt = _limpiar_texto(b.get("texto", ""))
        if not txt or _es_basura(txt):
            continue
        ini_raw = float(b.get("inicio", 0.0))
        if duracion_clip_s is not None and ini_raw >= float(duracion_clip_s):
            continue
        ini = max(0.0, ini_raw - float(adelanto_s))
        fin = max(ini, float(b.get("fin", ini_raw)) + float(cola_s))
        if duracion_clip_s is not None:
            fin = min(fin, float(duracion_clip_s))
        if evitar_gancho_hasta_s > 0.0 and comparten_zona_vertical:
            if fin <= evitar_gancho_hasta_s:
                continue
            if ini < evitar_gancho_hasta_s:
                ini = float(evitar_gancho_hasta_s)
        if fin <= ini:
            continue
        if fin - ini < dur_min_s:
            fin = ini + float(dur_min_s)
            if duracion_clip_s is not None:
                fin = min(fin, float(duracion_clip_s))
        nb = dict(b)
        nb["inicio"] = round(ini, 3)
        nb["fin"] = round(fin, 3)
        salida.append(nb)

    # Evitar solape entre burbujas consecutivas (respetando el inicio de la siguiente aunque quede < dur_min_s)
    for i in range(len(salida) - 1):
        limite = salida[i + 1]["inicio"] - 0.02
        if salida[i]["fin"] > limite:
            if limite > salida[i]["inicio"] + 0.05:
                salida[i]["fin"] = round(limite, 3)
    return salida


def detectar_tramos_voz(
    samples: Any,
    sample_rate: int = 16000,
    *,
    frame_ms: float = 25.0,
    min_voz_ms: float = 120.0,
    max_pausa_ms: float = 250.0,
    ratio_banda_min: float = 0.60,
    rms_mult_mediana: float = 2.5,
) -> list[tuple[float, float]]:
    """Detecta tramos con voz (puro numpy) en audio mono 16 kHz.

    Criterio por marco de 20-30 ms: energia 300-3400 Hz >= 60% del total Y RMS >= 2.5x mediana.
    Aplica histeresis: une pausas <= 250 ms y descarta rafagas < 120 ms.
    """
    import numpy as np

    arr = np.asarray(samples, dtype=np.float32).reshape(-1)
    if arr.size == 0 or sample_rate <= 0:
        return []

    frame_len = max(1, int(round(sample_rate * (float(frame_ms) / 1000.0))))
    n_frames = arr.size // frame_len
    if n_frames <= 0:
        return []

    frames = arr[: n_frames * frame_len].reshape(n_frames, frame_len)
    rms = np.sqrt(np.mean(frames * frames, axis=1) + 1e-12)
    mediana_rms = float(np.median(rms))
    umbral_rms = max(mediana_rms * float(rms_mult_mediana), 1e-4)

    # Energia espectral en la banda vocal 300-3400 Hz
    ventana = np.hanning(frame_len).astype(np.float32)
    spec = np.fft.rfft(frames * ventana, axis=1)
    power = (spec.real * spec.real) + (spec.imag * spec.imag)
    freqs = np.fft.rfftfreq(frame_len, d=1.0 / float(sample_rate))
    mask_banda = (freqs >= 300.0) & (freqs <= 3400.0)
    energia_total = np.sum(power, axis=1)
    energia_banda = np.sum(power[:, mask_banda], axis=1)
    ratio_banda = energia_banda / np.maximum(energia_total, 1e-12)

    es_voz = (ratio_banda >= float(ratio_banda_min)) & (rms >= umbral_rms)

    # Convertir marcos activos a tramos continuos [inicio_s, fin_s]
    frame_s = frame_len / float(sample_rate)
    crudos: list[tuple[float, float]] = []
    en_voz = False
    ini_idx = 0
    for i, flag in enumerate(es_voz):
        if flag and not en_voz:
            en_voz = True
            ini_idx = i
        elif not flag and en_voz:
            en_voz = False
            crudos.append((ini_idx * frame_s, i * frame_s))
    if en_voz:
        crudos.append((ini_idx * frame_s, n_frames * frame_s))

    if not crudos:
        return []

    # Histeresis 1: unir pausas <= max_pausa_ms
    max_pausa_s = float(max_pausa_ms) / 1000.0
    unidos: list[list[float]] = [[crudos[0][0], crudos[0][1]]]
    for a, b in crudos[1:]:
        if a - unidos[-1][1] <= max_pausa_s:
            unidos[-1][1] = b
        else:
            unidos.append([a, b])

    # Histeresis 2: descartar rafagas < min_voz_ms
    min_voz_s = float(min_voz_ms) / 1000.0
    return [(round(a, 4), round(b, 4)) for a, b in unidos if (b - a) >= min_voz_s]


def extraer_audio_clip_16k_mono(
    video_path: str | Path,
    ffmpeg_bin: str = "ffmpeg",
    ffprobe_bin: str = "ffprobe",
    logger: logging.Logger | None = None,
) -> tuple[Any, int, str]:
    """Extrae audio 16 kHz mono del clip usando ffmpeg (CREATE_NO_WINDOW).

    Si existen multiples pistas de audio, prioriza una etiquetada como microfono/mic/voz.
    Devuelve (samples_float32, 16000, descripcion_pista).
    """
    import numpy as np

    log = logger or _log
    vp = Path(video_path)
    if not vp.is_file():
        raise FileNotFoundError(f"Video no encontrado para analisis de voz: {vp}")

    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if os.name == "nt" else 0
    idx_pista = 0
    desc_pista = "pista 0:a:0 (default)"
    try:
        pr = subprocess.run(
            [
                str(ffprobe_bin),
                "-v",
                "error",
                "-select_streams",
                "a",
                "-show_entries",
                "stream=index:stream_tags=title,handler_name",
                "-of",
                "json",
                str(vp),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            creationflags=flags,
        )
        if pr.returncode == 0 and pr.stdout.strip():
            streams = json.loads(pr.stdout).get("streams") or []
            if len(streams) > 1:
                for pos, st in enumerate(streams):
                    tags = st.get("tags") or {}
                    etiq = f"{tags.get('title', '')} {tags.get('handler_name', '')}".lower()
                    if any(k in etiq for k in ("mic", "micro", "voz", "voice")):
                        idx_pista = pos
                        desc_pista = f"pista 0:a:{pos} ({etiq.strip() or 'microfono'})"
                        break
    except Exception:
        pass

    log.info("[SUBTITULOS] Analizando audio con %s en %s", desc_pista, vp.name)
    cmd = [
        str(ffmpeg_bin),
        "-v",
        "error",
        "-i",
        str(vp),
        "-map",
        f"0:a:{idx_pista}",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-f",
        "s16le",
        "pipe:1",
    ]
    r = subprocess.run(cmd, capture_output=True, timeout=60, creationflags=flags)
    if r.returncode != 0:
        raise RuntimeError(f"FFmpeg no pudo extraer audio de {vp.name}: {r.stderr.decode('utf-8', 'replace')[:240]}")
    pcm = np.frombuffer(r.stdout, dtype=np.int16).astype(np.float32) / 32768.0
    return pcm, 16000, desc_pista


def detectar_gritos_audio(
    samples: Any,
    sample_rate: int = 16000,
    *,
    umbral_pico_db: float = -1.5,
    umbral_rms_db: float = -9.0,
    frame_ms: float = 100.0,
) -> dict[str, Any]:
    """Detecta gritos/saturacion (puro numpy) en audio mono 16 kHz.

    Devuelve {'tiene_grito': bool, 'pico_db': float, 'primer_pico_s': float|None, 'pct_clip': float}.
    """
    import numpy as np

    arr = np.asarray(samples, dtype=np.float32).reshape(-1)
    if arr.size == 0 or sample_rate <= 0:
        return {"tiene_grito": False, "pico_db": -96.0, "primer_pico_s": None, "pct_clip": 0.0}

    pico = float(np.max(np.abs(arr)))
    pico_db = float(20.0 * np.log10(max(pico, 1e-6)))
    pct_clip = float(np.mean(np.abs(arr) >= 0.98) * 100.0)

    frame_len = max(1, int(round(sample_rate * (float(frame_ms) / 1000.0))))
    n_frames = arr.size // frame_len
    primer_pico_s: float | None = None
    if n_frames > 0:
        frames = arr[: n_frames * frame_len].reshape(n_frames, frame_len)
        rms = np.sqrt(np.mean(frames * frames, axis=1) + 1e-12)
        rms_db = 20.0 * np.log10(np.maximum(rms, 1e-6))
        peak_f = np.max(np.abs(frames), axis=1)
        peak_f_db = 20.0 * np.log10(np.maximum(peak_f, 1e-6))
        altos = np.where((rms_db >= float(umbral_rms_db)) | (peak_f_db >= float(umbral_pico_db)))[0]
        if altos.size > 0:
            primer_pico_s = round(float(altos[0]) * (frame_len / float(sample_rate)), 2)

    tiene_grito = bool(pico_db >= float(umbral_pico_db) and primer_pico_s is not None)
    return {
        "tiene_grito": tiene_grito,
        "pico_db": round(pico_db, 1),
        "primer_pico_s": primer_pico_s,
        "pct_clip": round(pct_clip, 2),
    }


def ajustar_cues_a_voz_real(
    bloques: list[dict[str, Any]],
    samples: Any,
    sample_rate: int = 16000,
    *,
    duracion_clip_s: float | None = None,
    ventana_antes_s: float = 2.5,
    ventana_despues_s: float = 1.0,
    onset_adelanto_s: float = 0.08,
    offset_cola_s: float = 0.15,
    cola_max_s: float = 0.18,
    descartar_cues_sin_voz: bool = False,
    tramos_voz: list[tuple[float, float]] | None = None,
    logger: logging.Logger | None = None,
) -> list[dict[str, Any]]:
    """Ajusta cada cue al primer/ultimo tramo con voz real en [inicio-2.5s, fin+1.0s].

    - Recorta siempre a [0, duracion_clip_s] y descarta cues que empiecen >= duracion_clip_s.
    - Si no hay voz en la ventana: marca `sin_voz=True`, loguea 'cue sin voz detectada' y
      solo lo descarta cuando `descartar_cues_sin_voz=True`.
    """
    import numpy as np

    log = logger or _log
    arr = np.asarray(samples, dtype=np.float32).reshape(-1) if samples is not None else np.zeros(0, dtype=np.float32)
    dur_audio = (arr.size / float(sample_rate)) if sample_rate > 0 and arr.size > 0 else 0.0
    dur_clip = float(duracion_clip_s) if duracion_clip_s is not None else dur_audio
    if dur_clip <= 0.0:
        return []

    voces = (
        list(tramos_voz)
        if tramos_voz is not None
        else detectar_tramos_voz(arr, sample_rate=sample_rate)
    )

    salida: list[dict[str, Any]] = []
    for b in sorted(bloques or [], key=lambda x: float(x.get("inicio", 0.0))):
        txt = _limpiar_texto(b.get("texto", ""))
        if not txt or _es_basura(txt):
            continue
        ini_orig = float(b.get("inicio", 0.0))
        fin_orig = max(ini_orig, float(b.get("fin", ini_orig)))

        if ini_orig >= dur_clip:
            log.info("[SUBTITULOS] Cue descartado por iniciar fuera del clip (%.2fs >= %.2fs): %s", ini_orig, dur_clip, txt)
            continue

        # Primero buscar voz dentro del propio cue [ini_orig, fin_orig]; solo si no hay,
        # abrir la ventana [ini_orig - ventana_antes_s, fin_orig + ventana_despues_s]
        # (evita que un cue en silencio posterior robe la voz del cue anterior).
        solapados = [
            (max(v_i, 0.0), min(v_f, dur_clip))
            for v_i, v_f in voces
            if v_f > ini_orig and v_i < min(fin_orig, dur_clip)
        ]
        if not solapados:
            # Respetar fin del cue previo cuando ya encontro voz para no robarla
            piso_busqueda = max(0.0, ini_orig - float(ventana_antes_s))
            if salida and not salida[-1].get("sin_voz", False):
                piso_busqueda = max(piso_busqueda, float(salida[-1]["fin"]))
            win_ini = piso_busqueda
            win_fin = min(dur_clip, fin_orig + float(ventana_despues_s))
            solapados = [
                (max(v_i, 0.0), min(v_f, dur_clip))
                for v_i, v_f in voces
                if v_f > win_ini and v_i < win_fin
            ]

        nb = dict(b)
        if not solapados:
            log.info("[SUBTITULOS] cue sin voz detectada (%.2f-%.2fs): %s", ini_orig, fin_orig, txt)
            nb["sin_voz"] = True
            if descartar_cues_sin_voz:
                continue
            nb["inicio"] = round(max(0.0, min(ini_orig, dur_clip)), 3)
            nb["fin"] = round(max(nb["inicio"], min(fin_orig, dur_clip)), 3)
            salida.append(nb)
            continue

        onset = solapados[0][0]
        offset = solapados[-1][1]
        nuevo_ini = max(0.0, onset - float(onset_adelanto_s))
        # Limitar duracion al tramo de voz + cola_max_s
        cola_eff = min(float(offset_cola_s), float(cola_max_s))
        nuevo_fin = min(dur_clip, offset + cola_eff)
        if nuevo_fin <= nuevo_ini:
            nuevo_fin = min(dur_clip, nuevo_ini + 0.1)

        nb["inicio"] = round(nuevo_ini, 3)
        nb["fin"] = round(nuevo_fin, 3)
        nb["sin_voz"] = False
        salida.append(nb)

    return salida


def normalizar_texto_burbuja(texto: str, glosario: dict[str, str] | None = None) -> str:
    """Normalizador unico para burbujas: glosario, sin punto final suelto, ¿/¡ y mayuscula inicial."""
    t = _limpiar_texto(texto)
    if not t:
        return ""
    if glosario is not None:
        t = aplicar_glosario_lol(t, glosario=glosario)
    # Quitar punto final suelto (no '...', ni '?', ni '!')
    if t.endswith(".") and not t.endswith("..."):
        t = t.rstrip(".").strip()
    if not t:
        return ""
    # Restituir apertura ¿ / ¡ cuando termina en ? o !
    if t.endswith("?") and "¿" not in t:
        t = "¿" + t
    elif t.endswith("!") and "¡" not in t:
        t = "¡" + t
    # Mayuscula en la primera letra alfabetica (respetando ¿ / ¡)
    for i, ch in enumerate(t):
        if ch.isalpha():
            t = t[:i] + ch.upper() + t[i + 1 :]
            break
    return t


def partir_bloques_para_burbujas(
    bloques: list[dict[str, Any]],
    *,
    max_palabras: int = 6,
    max_chars: int = 38,
    max_dur_s: float = 3.2,
) -> list[dict[str, Any]]:
    """Divide frases largas en tarjetas cortas (3-6 palabras, <=3.2s) conservando el campeon de cada linea."""
    out: list[dict[str, Any]] = []
    for b in bloques or []:
        ini = float(b.get("inicio", 0.0))
        fin = max(ini, float(b.get("fin", ini)))
        txt = _limpiar_texto(b.get("texto", ""))
        if not txt or _es_basura(txt):
            continue
        palabras = txt.split()
        dur = fin - ini
        if len(palabras) <= max_palabras and len(txt) <= max_chars and dur <= max_dur_s:
            out.append(dict(b, texto=txt))
            continue

        # Agrupar respetando max_palabras / max_chars
        words_reales = [
            w for w in (b.get("words") or [])
            if isinstance(w, dict) and "inicio" in w and "fin" in w and str(w.get("palabra") or "").strip()
        ]
        if words_reales:
            chunks_w: list[list[dict[str, Any]]] = []
            act_w: list[dict[str, Any]] = []
            for wd in words_reales:
                pal = str(wd["palabra"]).strip()
                cand = " ".join(str(x["palabra"]).strip() for x in act_w + [wd])
                if act_w and (len(act_w) >= max_palabras or len(cand) > max_chars):
                    chunks_w.append(act_w)
                    act_w = [wd]
                else:
                    act_w.append(wd)
            if act_w:
                chunks_w.append(act_w)
            for cw in chunks_w:
                c_ini = max(ini, float(cw[0]["inicio"]))
                c_fin = min(fin, float(cw[-1]["fin"]))
                if c_fin <= c_ini:
                    c_fin = min(fin, c_ini + 0.15)
                nb = dict(b)
                nb["inicio"] = round(c_ini, 3)
                nb["fin"] = round(c_fin, 3)
                nb["texto"] = " ".join(str(x["palabra"]).strip() for x in cw)
                nb["words"] = cw
                out.append(nb)
            continue

        chunks: list[list[str]] = []
        actual: list[str] = []
        for w in palabras:
            cand = " ".join(actual + [w])
            if actual and (len(actual) >= max_palabras or len(cand) > max_chars):
                chunks.append(actual)
                actual = [w]
            else:
                actual.append(w)
        if actual:
            chunks.append(actual)

        # Repartir duracion proporcionalmente por caracteres y acotar dur_max si sobra mucho silencio
        pesos = [max(1, sum(len(w) for w in c)) for c in chunks]
        total_peso = sum(pesos)
        t_cur = ini
        for idx_c, (c, peso) in enumerate(zip(chunks, pesos)):
            seg_dur = dur * (peso / total_peso)
            if seg_dur > max_dur_s and len(chunks) == 1:
                seg_dur = max_dur_s
            c_fin = fin if idx_c == len(chunks) - 1 and seg_dur <= max_dur_s else min(fin, t_cur + min(seg_dur, max_dur_s + 0.6))
            if c_fin <= t_cur:
                c_fin = min(fin, t_cur + 0.4)
            nb = dict(b)
            nb["inicio"] = round(t_cur, 3)
            nb["fin"] = round(c_fin, 3)
            nb["texto"] = " ".join(c)
            out.append(nb)
            t_cur = c_fin
    return out


def _partir_dos_lineas_sintagma(palabras: list[str], dummy, font, max_ancho: int) -> list[str]:
    """Busca el mejor corte en 2 lineas evitando cortar despues de articulos/preposiciones/pronombres."""
    mejor_score = 10**9
    mejor_par: list[str] | None = None
    for k in range(1, len(palabras)):
        a = " ".join(palabras[:k])
        b = " ".join(palabras[k:])
        wa = dummy.textbbox((0, 0), a, font=font)[2]
        wb = dummy.textbbox((0, 0), b, font=font)[2]
        if wa > max_ancho or wb > max_ancho:
            continue
        penalidad = abs(wa - wb)
        ult_a = palabras[k - 1].lower().strip(".,!?¿¡…")
        if ult_a in _PALABRAS_NO_CORTAR:
            penalidad += 260
        if len(palabras[k:]) == 1:
            penalidad += 200
        if penalidad < mejor_score:
            mejor_score = penalidad
            mejor_par = [a, b]
    return mejor_par if mejor_par is not None else [" ".join(palabras)]


KEYWORDS_HYPE_SUBTITULOS: set[str] = {
    "ace", "clutch", "1v2", "1v3", "1v4", "1v5", "2v1", "3v1", "2k", "3k", "4k", "5k",
    "one", "tap", "onetap", "headshot", "flick", "vandal", "operator", "spike", "defuse",
    "solokill", "pentakill", "penta", "quadra", "cuadra", "triple", "double", "doble",
    "baron", "nashor", "dragon", "dragón", "ulti", "flash", "outplay", "dive", "gank",
    "rolldown", "estrellas", "top1", "top", "emblema", "augment", "espatula", "espátula",
    "vamos", "nooo", "imposible", "locura", "increible", "increíble", "insano", "god", "diff", "gap", "gg",
}


def _es_keyword_hype(palabra: str) -> bool:
    limpia = re.sub(r"[^a-zA-Z0-9áéíóúñÁÉÍÓÚÑ]", "", str(palabra or "")).lower()
    return limpia in KEYWORDS_HYPE_SUBTITULOS


def renderizar_burbuja_subtitulo_png(
    texto: str,
    ruta_png: str | Path,
    *,
    icono_path: str | Path | None = None,
    tamano_icono: int = 84,
    font_size: int = 44,
    max_ancho_texto: int = 740,
    color_texto: str = "#FFFFFF",
    color_acento: str = COLOR_DORADO_MARCA,
    estilo_texto: dict | None = None,
) -> Path:
    """Genera un PNG RGBA de subtítulo (burbuja o sin fondo transparente) con avatar circular opcional."""
    from PIL import Image, ImageDraw, ImageFilter

    est_txt = None
    try:
        import render_graficos as _rg
        est_txt = _rg.normalizar_estilo_texto(estilo_texto) if isinstance(estilo_texto, dict) else _rg.obtener_estilo_texto_activo()
    except Exception:
        est_txt = {"fuente": "sistema", "escala": 1.0, "estilo_tarjeta": "clasico", "color_acento": color_acento}

    modo_tarjeta = str(est_txt.get("estilo_tarjeta") or "clasico")
    escala = float(est_txt.get("escala", 1.0))
    if estilo_texto is not None and est_txt.get("color_acento"):
        color_acento = str(est_txt["color_acento"])
    elif color_acento == COLOR_DORADO_MARCA and est_txt.get("color_acento"):
        color_acento = str(est_txt["color_acento"])

    limpio = normalizar_texto_burbuja(texto)
    if not limpio:
        limpio = "..."
    if modo_tarjeta == "shooter_impacto":
        limpio = limpio.upper()

    font_size_eff = max(24, min(78, int(round(font_size * escala))))
    font = _cargar_fuente_burbuja(font_size_eff, estilo_texto=est_txt)
    dummy = ImageDraw.Draw(Image.new("RGBA", (10, 10)))

    palabras = limpio.split()
    ancho_una = dummy.textbbox((0, 0), limpio, font=font)[2]
    if ancho_una <= max_ancho_texto:
        lineas = [limpio]
    else:
        par = _partir_dos_lineas_sintagma(palabras, dummy, font, max_ancho_texto)
        if len(par) == 2:
            lineas = par
        else:
            lineas = []
            actual: list[str] = []
            for w in palabras:
                cand = " ".join(actual + [w])
                if actual and dummy.textbbox((0, 0), cand, font=font)[2] > max_ancho_texto:
                    lineas.append(" ".join(actual))
                    actual = [w]
                else:
                    actual.append(w)
            if actual:
                lineas.append(" ".join(actual))
            if len(lineas) > 3:
                lineas = lineas[:3]

    bboxes = [dummy.textbbox((0, 0), ln, font=font) for ln in lineas]
    line_hs = [max(font_size_eff, bb[3] - bb[1]) for bb in bboxes]
    line_ws = [bb[2] - bb[0] for bb in bboxes]
    txt_w = max(line_ws, default=80)
    line_gap = max(6, int(round(6 * escala)))
    txt_h = sum(line_hs) + line_gap * max(0, len(lineas) - 1)

    tiene_icono = bool(icono_path and Path(icono_path).is_file())
    ic_sz = int(round(tamano_icono * min(1.2, max(0.85, escala)))) if tiene_icono else 0
    gap_ic = 20 if tiene_icono else 0
    pad_x = 24 if not tiene_icono else 18
    pad_y = 14
    margen_sombra = 18

    pill_w = pad_x * 2 + ic_sz + gap_ic + txt_w + (8 if tiene_icono else 0)
    pill_h = max(txt_h + pad_y * 2, (ic_sz + 18) if tiene_icono else 0)
    lienzo_w = pill_w + margen_sombra * 2
    lienzo_h = pill_h + margen_sombra * 2

    def _hex_rgb(hx: str, fallback=(200, 170, 110)) -> tuple[int, int, int]:
        c = str(hx or "").strip().lstrip("#")
        if len(c) == 6:
            try:
                return (int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16))
            except ValueError:
                pass
        return fallback

    ac_rgb = _hex_rgb(color_acento, (200, 170, 110))
    tx_rgb = _hex_rgb(color_texto, (255, 255, 255))
    sin_caja = modo_tarjeta in ("sin_fondo", "shooter_impacto")

    sombra = Image.new("RGBA", (lienzo_w, lienzo_h), (0, 0, 0, 0))
    pill = Image.new("RGBA", (lienzo_w, lienzo_h), (0, 0, 0, 0))
    pd = ImageDraw.Draw(pill, "RGBA")

    if not sin_caja:
        sd = ImageDraw.Draw(sombra, "RGBA")
        sd.rounded_rectangle(
            (margen_sombra, margen_sombra + 5, margen_sombra + pill_w, margen_sombra + pill_h + 5),
            radius=pill_h // 2 if len(lineas) == 1 else 30,
            fill=(0, 0, 0, 155),
        )
        sombra = sombra.filter(ImageFilter.GaussianBlur(radius=7))
        rad = min(pill_h // 2, 32) if len(lineas) > 1 else pill_h // 2
        if modo_tarjeta == "blanco_clean":
            bg_fill = (255, 255, 255, 242)
            out_col = ac_rgb + (235,)
            out_w = 3
        elif modo_tarjeta == "oscuro_neon":
            bg_fill = (10, 14, 24, 232)
            out_col = ac_rgb + (245,)
            out_w = 4
        else:
            bg_fill = (12, 14, 22, 218)
            out_col = ac_rgb + (215,)
            out_w = 3
        pd.rounded_rectangle(
            (margen_sombra, margen_sombra, margen_sombra + pill_w, margen_sombra + pill_h),
            radius=rad,
            fill=bg_fill,
            outline=out_col,
            width=out_w,
        )

    cx = margen_sombra + pad_x
    if tiene_icono:
        with Image.open(Path(icono_path)) as im_raw:
            av = im_raw.convert("RGBA").resize((ic_sz, ic_sz), Image.Resampling.LANCZOS)
        # Recorte circular con aro de color acento (y sombra suave si va sin caja)
        mask_c = Image.new("L", (ic_sz, ic_sz), 0)
        ImageDraw.Draw(mask_c).ellipse((0, 0, ic_sz - 1, ic_sz - 1), fill=255)
        iy = margen_sombra + (pill_h - ic_sz) // 2
        if sin_caja:
            sd_av = ImageDraw.Draw(sombra, "RGBA")
            sd_av.ellipse((cx - 4, iy - 1, cx + ic_sz + 4, iy + ic_sz + 7), fill=(0, 0, 0, 180))
            sombra = sombra.filter(ImageFilter.GaussianBlur(radius=5))
        pd.ellipse((cx - 3, iy - 3, cx + ic_sz + 3, iy + ic_sz + 3), fill=ac_rgb + (255,))
        pill.paste(av, (cx, iy), mask_c)
        cx += ic_sz + gap_ic

    # Texto nitido centrado verticalmente
    cy = margen_sombra + (pill_h - txt_h) // 2
    if modo_tarjeta == "blanco_clean":
        fill_txt = (16, 18, 26, 255)
        stroke_w = 0
        stroke_col = (0, 0, 0, 0)
    elif modo_tarjeta == "shooter_impacto":
        fill_txt = ac_rgb + (255,)
        stroke_w = max(4, font_size_eff // 9)
        stroke_col = (0, 0, 0, 245)
    elif modo_tarjeta == "sin_fondo":
        fill_txt = tx_rgb + (255,)
        stroke_w = max(4, font_size_eff // 10)
        stroke_col = (0, 0, 0, 240)
    else:
        fill_txt = tx_rgb + (255,)
        stroke_w = 0
        stroke_col = (0, 0, 0, 0)

    resaltar_kw = bool(est_txt.get("resaltar_keywords", True))
    if modo_tarjeta == "blanco_clean":
        fill_kw = (210, 45, 55, 255) if sum(ac_rgb) > 650 else (ac_rgb + (255,))
    elif modo_tarjeta == "shooter_impacto":
        fill_kw = (255, 255, 255, 255)
    else:
        fill_kw = ac_rgb + (255,)

    def _dibujar_linea_palabras(x_ini: int, y_pos: int, linea_txt: str) -> None:
        if not resaltar_kw:
            if sin_caja:
                pd.text((x_ini + 3, y_pos + 4), linea_txt, font=font, fill=(0, 0, 0, 200), stroke_width=stroke_w, stroke_fill=(0, 0, 0, 200))
                pd.text((x_ini, y_pos), linea_txt, font=font, fill=fill_txt, stroke_width=stroke_w, stroke_fill=stroke_col)
            elif modo_tarjeta == "blanco_clean":
                pd.text((x_ini, y_pos), linea_txt, font=font, fill=fill_txt)
            else:
                pd.text((x_ini + 2, y_pos + 3), linea_txt, font=font, fill=(0, 0, 0, 210))
                pd.text((x_ini, y_pos), linea_txt, font=font, fill=fill_txt)
            return

        tokens = linea_txt.split(" ")
        sp_w = max(4, int(dummy.textlength(" ", font=font)))
        cur_x = float(x_ini)
        for t_i, tok in enumerate(tokens):
            col_tok = fill_kw if _es_keyword_hype(tok) else fill_txt
            if sin_caja:
                pd.text((cur_x + 3, y_pos + 4), tok, font=font, fill=(0, 0, 0, 200), stroke_width=stroke_w, stroke_fill=(0, 0, 0, 200))
                pd.text((cur_x, y_pos), tok, font=font, fill=col_tok, stroke_width=stroke_w, stroke_fill=stroke_col)
            elif modo_tarjeta == "blanco_clean":
                pd.text((cur_x, y_pos), tok, font=font, fill=col_tok)
            else:
                pd.text((cur_x + 2, y_pos + 3), tok, font=font, fill=(0, 0, 0, 210))
                pd.text((cur_x, y_pos), tok, font=font, fill=col_tok)
            cur_x += float(dummy.textlength(tok, font=font)) + (sp_w if t_i < len(tokens) - 1 else 0)

    for ln, bb, lh in zip(lineas, bboxes, line_hs):
        ty = cy - bb[1]
        _dibujar_linea_palabras(cx, ty, ln)
        cy += lh + line_gap

    out = Image.alpha_composite(sombra, pill)
    dest = Path(ruta_png)
    dest.parent.mkdir(parents=True, exist_ok=True)
    out.save(dest, format="PNG")
    return dest


# Alias para compatibilidad de nombres
segmentar_viral = segmentar_en_bloques
generar_archivo_ass = generar_ass
segmentar_bloques = segmentar_en_bloques
generar_subtitulos_ass = generar_ass
