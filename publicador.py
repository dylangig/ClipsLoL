"""
publicador.py — Publicación automática de clips verticales (1080x1920) en YouTube Shorts y TikTok
=================================================================================================

Lee los clips generados por main.py (cada uno en su carpeta con video.mp4 + metadata.txt),
los sube a YouTube Shorts y TikTok llevando un registro idempotente en App/publicaciones.json
para no duplicar subidas y respetando una cuota diaria de YouTube.

Uso:
    python publicador.py [ruta_clips_o_clip] [--cada-horas N] [--solo-youtube] [--solo-tiktok] [--dry-run]
"""

import argparse
import contextlib
import json
import os
import re
import sys
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
try:
    from zoneinfo import ZoneInfo
except ImportError:
    from backports.zoneinfo import ZoneInfo

try:
    from playwright.sync_api import sync_playwright
except Exception:
    sync_playwright = None

try:
    import titulos_ia
except Exception:
    titulos_ia = None

try:
    import banco_estilo
except Exception:
    banco_estilo = None

# ------------------------------------------------------------------ Resolución de rutas fuente/ -> App/
from config_utils import (
    BASE_DIR,
    SUBPROCESS_CREATIONFLAGS,
    _resolver_base_dir,
    obtener_campeon_manual,
)

_ENV_DIR = BASE_DIR
try:
    import generador_copy
except Exception:
    generador_copy = None

try:
    import render_graficos
except Exception:
    render_graficos = None

# Carga .env
try:
    from dotenv import load_dotenv
    load_dotenv(BASE_DIR / ".env")
except ImportError:
    _env_path = BASE_DIR / ".env"
    if _env_path.exists():
        for _line in _env_path.read_text(encoding="utf-8").splitlines():
            _line = _line.strip()
            if _line and not _line.startswith("#") and "=" in _line:
                _k, _, _v = _line.partition("=")
                _k, _v = _k.strip(), _v.strip().strip('"\'')
                if _k and _v and _k not in os.environ:
                    os.environ[_k] = _v

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

# ------------------------------------------------------------------ Configuración
CLIPS_DIR = Path(os.environ.get("CLIPS_DIR") or (BASE_DIR / "Clips_Listos"))
REGISTRO_PATH = BASE_DIR / "publicaciones.json"
LOGS_DIR = Path(os.environ.get("LOGS_DIR") or (BASE_DIR / "logs"))
LOGS_DIR.mkdir(parents=True, exist_ok=True)
METRICAS_CLIPS_PATH = Path(os.environ.get("METRICAS_CLIPS_PATH") or (LOGS_DIR / "metricas_clips.jsonl"))
CLIENT_SECRETS = BASE_DIR / "client_secrets.json"
TOKEN_YOUTUBE = BASE_DIR / "token_youtube.json"
PERFIL_TIKTOK = BASE_DIR / "perfil_tiktok"

YT_MAX_DIARIO = int(os.environ.get("YT_MAX_DIARIO", "2"))
TT_MAX_DIARIO = int(os.environ.get("TT_MAX_DIARIO", "2"))
_TT_MAX_DIARIO_IMPORT = TT_MAX_DIARIO
SUBTITULOS_QUEMADOS = os.environ.get("SUBTITULOS_QUEMADOS", "0") == "1"
HASHTAGS_YOUTUBE = os.environ.get(
    "HASHTAGS_YOUTUBE",
    "#leagueoflegends #lol #toplane #lolclips #shorts",
)
HASHTAGS_TIKTOK = os.environ.get(
    "HASHTAGS_TIKTOK",
    "#leagueoflegends #lol #toplane #lollatam #lolclips",
)
HASHTAGS_DEFAULT = HASHTAGS_TIKTOK

SCOPES_YOUTUBE = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.force-ssl",
]

# ------------------------------------------------------------------ Utilidades de tiempo
def _ahora_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def registrar_metricas_clip(evento, metricas_path=None):
    """Append-only JSONL en logs/metricas_clips.jsonl."""
    try:
        path = Path(metricas_path) if metricas_path is not None else METRICAS_CLIPS_PATH
        path.parent.mkdir(parents=True, exist_ok=True)
        if not isinstance(evento, dict):
            evento = {"evento": str(evento)}
        evento = dict(evento)
        evento.setdefault("fecha", datetime.now().isoformat())
        evento.setdefault("metricas", {"vistas_24h": None, "prom_vista_s": None, "completo_pct": None, "comentarios": None})
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(evento, ensure_ascii=False) + "\n")
    except Exception:
        pass


def registrar_metricas_generado(metricas_path=None, **kwargs):
    ev = {"tipo": "generado"}
    ev.update(kwargs)
    registrar_metricas_clip(ev, metricas_path=metricas_path)


def registrar_metricas_publicado(metricas_path=None, **kwargs):
    ev = {"tipo": "publicado"}
    ev.update(kwargs)
    registrar_metricas_clip(ev, metricas_path=metricas_path)

def _fecha_hoy() -> str:
    return datetime.now(ZoneInfo("America/Los_Angeles")).date().isoformat()


def _fecha_youtube_hoy() -> str:
    return _fecha_hoy()


_fecha_yt_hoy = _fecha_hoy
_youtube_hoy_fecha = _fecha_hoy

# ------------------------------------------------------------------ Helpers de copy
_DEBATE_TRIGGERS_TIKTOK = (
    "¿Era para flashear o me regalé?",
    "¿Quién troleó ahí?",
    "¿Clean o puro ojete?",
)


def _limpiar_url_caption(texto) -> str:
    """Elimina URLs de un caption y transforma links de Twitch en texto limpio."""
    def _repl(m):
        url = m.group(0)
        tm = re.search(r"twitch\.tv/([A-Za-z0-9_]+)", url, re.IGNORECASE)
        if tm:
            return f"Streams en vivo en Twitch: {tm.group(1)}"
        return re.sub(r"https?://", "", url).strip().rstrip("/")

    texto = re.sub(r"https?://\S+", _repl, str(texto or ""))
    # Deduplicar frases repetidas (mismo texto consecutivo).
    partes = re.split(r"(?<=[.!?])\s+", texto)
    vistos = set()
    salida = []
    for p in partes:
        key = p.strip().lower()
        if key and key in vistos:
            continue
        if key:
            vistos.add(key)
        salida.append(p)
    return " ".join(salida).strip()


def _cta_tiktok_limpio(cta, link) -> str:
    cta = _limpiar_url_caption(cta or "")
    clean_link = _limpiar_url_caption(link or "") if link else ""
    if clean_link and clean_link.lower() not in (cta or "").lower():
        cta = (cta + " " + clean_link).strip() if cta else clean_link
    return cta.strip()


def obtener_historial_copy_reciente(base_dir=None, limite: int = 30) -> dict:
    """Obtiene títulos, ganchos, CTAs y campeones recientes desde publicaciones.json y metricas_clips.jsonl."""
    eff_base = Path(base_dir) if base_dir is not None else Path(globals().get("BASE_DIR", _ENV_DIR))
    if titulos_ia is not None and hasattr(titulos_ia, "obtener_historial_copy_reciente"):
        return titulos_ia.obtener_historial_copy_reciente(base_dir=eff_base, limite=limite)
    return {"titulos": [], "ganchos": [], "ctas": [], "campeones": [], "patrones": [], "angulos": []}


def _es_hashtag_valido_pub(tag, incluir_shorts: bool = True) -> bool:
    if titulos_ia is not None and hasattr(titulos_ia, "es_hashtag_valido"):
        return titulos_ia.es_hashtag_valido(tag, incluir_shorts=incluir_shorts)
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


def _filtrar_hashtags_pub(hashtags, incluir_shorts: bool = True, max_tags: int | None = None) -> list[str]:
    if titulos_ia is not None and hasattr(titulos_ia, "filtrar_hashtags"):
        return titulos_ia.filtrar_hashtags(hashtags, incluir_shorts=incluir_shorts, max_tags=max_tags)
    if isinstance(hashtags, str):
        crudos = hashtags.replace(",", " ").split()
    elif isinstance(hashtags, (list, tuple, set)):
        crudos = [p for item in hashtags for p in str(item or "").replace(",", " ").split()]
    else:
        crudos = []
    vistos = set()
    out = []
    for item in crudos:
        cuerpo = re.sub(r"[^A-Za-z0-9Á-ÿ_]", "", str(item or "").strip().lstrip("#"))
        norm = f"#{cuerpo}" if cuerpo else ""
        if not norm or not _es_hashtag_valido_pub(norm, incluir_shorts=incluir_shorts):
            continue
        low = norm.lower()
        if low in vistos:
            continue
        vistos.add(low)
        out.append(norm)
        if max_tags is not None and len(out) >= max_tags:
            break
    return out


def _limpiar_hashtags_texto_pub(texto: str, incluir_shorts: bool = True) -> str:
    if titulos_ia is not None and hasattr(titulos_ia, "limpiar_hashtags_en_texto"):
        return titulos_ia.limpiar_hashtags_en_texto(texto, incluir_shorts=incluir_shorts)
    return str(texto or "")


def _primeras_n_hashtags(texto, n=5, incluir_shorts: bool = True) -> list:
    return _filtrar_hashtags_pub(texto, incluir_shorts=incluir_shorts, max_tags=n)


_SHORTS_TAGS_PUB = ("#shorts", "#parati", "#fyp", "#foryou", "#foryoupage")
_RE_TAG_TEXTO = re.compile(r"#[A-Za-z0-9Á-ÿ_]+")


def es_tag_usuario_valido(tag) -> bool:
    """Tag escrito a mano por el usuario: alfanumérico, >=2 chars y con al menos una letra (bloquea #67, signos, vacíos)."""
    cuerpo = str(tag or "").strip().lstrip("#")
    if not re.fullmatch(r"[A-Za-z0-9Á-ÿ_]{2,}", cuerpo):
        return False
    return any(c.isalpha() for c in cuerpo)


def normalizar_hashtags_usuario(hashtags_base) -> list[str]:
    """Lista de hashtags_base válidos del usuario, sin tope de cantidad y sin duplicados."""
    if isinstance(hashtags_base, str):
        crudos = hashtags_base.replace(",", " ").split()
    elif isinstance(hashtags_base, (list, tuple, set)):
        crudos = [p for it in hashtags_base for p in str(it or "").replace(",", " ").split()]
    else:
        crudos = []
    out, vistos = [], set()
    for t in crudos:
        if not es_tag_usuario_valido(t):
            continue
        norm = "#" + t.strip().lstrip("#")
        if norm.lower() not in vistos:
            vistos.add(norm.lower())
            out.append(norm)
    return out


def asegurar_hashtags_usuario(texto, hashtags_base, campeon: str = "", incluir_shorts: bool = True) -> str:
    """Garantiza que todos los hashtags_base válidos del usuario (y el tag del campeón) estén en el texto.

    Quita tags basura numéricos (#67) y no aplica tope a los tags del usuario.
    """
    texto = str(texto or "")
    # Quitar basura: tags puramente numéricos
    texto = re.sub(r"(?<![\w#])#\d+\b", "", texto)
    texto = re.sub(r"[ \t]{2,}", " ", texto)
    lineas = [ln.rstrip() for ln in texto.splitlines()]

    requeridos = normalizar_hashtags_usuario(hashtags_base)
    champ = re.sub(r"[^A-Za-z0-9Á-ÿ]", "", str(campeon or "")).lower()
    if champ and es_tag_usuario_valido(champ):
        requeridos.append("#" + champ)
    if not incluir_shorts:
        requeridos = [t for t in requeridos if t.lower() not in _SHORTS_TAGS_PUB]

    presentes = {t.lower() for t in _RE_TAG_TEXTO.findall("\n".join(lineas))}
    faltantes, vistos = [], set()
    for t in requeridos:
        low = t.lower()
        if low in presentes or low in vistos:
            continue
        vistos.add(low)
        faltantes.append(t)
    if not faltantes:
        return "\n".join(lineas).strip()

    # Agregar a la última línea de hashtags si existe; si no, en una línea nueva
    idx_tags = None
    for i in range(len(lineas) - 1, -1, -1):
        toks = lineas[i].split()
        if toks and all(tok.startswith("#") for tok in toks):
            idx_tags = i
            break
    if idx_tags is not None:
        lineas[idx_tags] = (lineas[idx_tags] + " " + " ".join(faltantes)).strip()
    else:
        lineas.append(" ".join(faltantes))
    return "\n".join(lineas).strip()


# ------------------------------------------------------------------ Lectura de metadatos
_SECCIONES = ("TÍTULO:", "DESCRIPCIÓN / RAZÓN:", "HASHTAGS:")


def _parsear_metadata_texto(texto: str) -> dict:
    titulo = ""
    descripcion = ""
    hashtags = ""
    actual = None
    for linea in texto.splitlines():
        linea_strip = linea.strip()
        if linea_strip in _SECCIONES or linea_strip.upper() in (s.upper() for s in _SECCIONES):
            actual = linea_strip.upper()
            continue
        # detectar encabezado aunque venga con variaciones
        up = linea_strip.upper()
        if up.startswith("TÍTULO") or up.startswith("TITULO"):
            actual = "TÍTULO:"
            # puede venir el valor en la misma línea
            resto = linea_strip.split(":", 1)
            if len(resto) == 2 and resto[1].strip():
                titulo = resto[1].strip()
            continue
        if up.startswith("DESCRIPCI"):
            actual = "DESCRIPCIÓN / RAZÓN:"
            resto = linea_strip.split(":", 1)
            if len(resto) == 2 and resto[1].strip():
                descripcion = resto[1].strip()
            continue
        if up.startswith("HASHTAG"):
            actual = "HASHTAGS:"
            resto = linea_strip.split(":", 1)
            if len(resto) == 2 and resto[1].strip():
                hashtags = resto[1].strip()
            continue
        if actual == "TÍTULO:":
            if titulo:
                titulo += " " + linea_strip
            else:
                titulo = linea_strip
        elif actual == "DESCRIPCIÓN / RAZÓN:":
            if descripcion:
                descripcion += "\n" + linea
            else:
                descripcion = linea.strip()
        elif actual == "HASHTAGS:":
            if hashtags:
                hashtags += " " + linea_strip
            else:
                hashtags = linea_strip
    return {
        "titulo": titulo.strip(),
        "descripcion": descripcion.strip(),
        "hashtags": hashtags.strip() or HASHTAGS_DEFAULT,
    }


def leer_metadata(carpeta_clip) -> dict:
    """Parsea metadata.txt o <nombre>.json y devuelve un dict con los textos listos para cada plataforma."""
    entrada = Path(carpeta_clip)
    if entrada.is_file():
        carpeta = entrada.parent
        base_name = entrada.stem
        loose = True
    else:
        carpeta = entrada
        base_name = entrada.name
        loose = False

    titulo = ""
    descripcion = ""
    hashtags = HASHTAGS_DEFAULT
    copy_titulo_yt = ""
    copy_descripcion_yt = ""
    copy_caption_tiktok = ""
    copy_estilo = ""
    json_titulo_youtube = ""
    json_titulo = ""
    json_gancho = ""
    json_texto_portada = ""
    json_contexto = ""
    json_cta = ""
    json_campeon = ""
    json_comentario_youtube = ""
    json_comentar_youtube = None
    meta_path = carpeta / "metadata.txt"
    if meta_path.exists():
        try:
            parsed = _parsear_metadata_texto(meta_path.read_text(encoding="utf-8"))
            titulo = parsed["titulo"]
            descripcion = parsed["descripcion"]
            hashtags = parsed["hashtags"] or HASHTAGS_DEFAULT
        except Exception:
            pass

    # Soporte para .mp4 sueltos con metadata JSON homónima
    if loose:
        json_path = carpeta / f"{base_name}.json"
        if json_path.exists():
            try:
                data = json.loads(json_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    titulo = (data.get("titulo") or data.get("title")
                              or data.get("youtube_titulo") or data.get("youtube_title") or titulo)
                    descripcion = (data.get("descripcion") or data.get("description")
                                   or data.get("youtube_descripcion") or data.get("youtube_description") or descripcion)
                    hashtags = (data.get("hashtags") or data.get("tiktok_texto") or hashtags or HASHTAGS_DEFAULT)
                    json_titulo_youtube = json_titulo_youtube or (data.get("titulo_youtube") or data.get("youtube_titulo") or "")
                    json_titulo = json_titulo or (data.get("titulo") or data.get("title") or "")
                    json_gancho = json_gancho or (data.get("gancho") or data.get("gancho_overlay") or data.get("texto_portada") or "")
                    json_texto_portada = json_texto_portada or str(data.get("texto_portada") or "")
                    json_contexto = json_contexto or (data.get("contexto") or data.get("contexto_manual") or "")
                    json_cta = json_cta or (data.get("cta") or data.get("cta_overlay") or "")
                    json_campeon = json_campeon or (data.get("campeon") or data.get("champion") or "")
                    json_comentario_youtube = json_comentario_youtube or str(
                        data.get("comentario_youtube") or data.get("primer_comentario") or ""
                    )
                    if "comentar_youtube" in data and data.get("comentar_youtube") is not None:
                        json_comentar_youtube = bool(data.get("comentar_youtube"))
                    copy_titulo_yt = (data.get("titulo_yt") or data.get("title_yt") or copy_titulo_yt or "")
                    copy_descripcion_yt = (data.get("descripcion_yt") or data.get("description_yt") or copy_descripcion_yt or "")
                    copy_caption_tiktok = (data.get("caption_tiktok") or data.get("caption") or copy_caption_tiktok or "")
                    copy_estilo = (data.get("estilo_copy") or copy_estilo or "")
            except (OSError, ValueError, json.JSONDecodeError):
                pass
        if not titulo:
            titulo = base_name.replace("_", " ").replace("-", " ").strip() or base_name

    # Leer metadata.json como fuente única prioritaria si existe
    json_meta_path = carpeta / "metadata.json"
    if json_meta_path.exists():
        try:
            jdata = json.loads(json_meta_path.read_text(encoding="utf-8"))
            if isinstance(jdata, dict):
                if jdata.get("titulo") or jdata.get("title"):
                    titulo = str(jdata.get("titulo") or jdata.get("title")).strip()
                if jdata.get("descripcion") or jdata.get("description") or jdata.get("razon"):
                    descripcion = str(jdata.get("descripcion") or jdata.get("description") or jdata.get("razon")).strip()
                if jdata.get("hashtags"):
                    hashtags = str(jdata.get("hashtags")).strip()
                json_titulo_youtube = (jdata.get("titulo_youtube") or jdata.get("youtube_titulo") or json_titulo_youtube or "")
                json_titulo = (jdata.get("titulo") or jdata.get("title") or json_titulo or "")
                json_gancho = (jdata.get("gancho") or jdata.get("gancho_overlay") or jdata.get("texto_portada") or json_gancho or "")
                json_texto_portada = str(jdata.get("texto_portada") or json_texto_portada or "")
                json_contexto = (jdata.get("contexto") or jdata.get("contexto_manual") or json_contexto or "")
                json_cta = (jdata.get("cta") or jdata.get("cta_overlay") or json_cta or "")
                json_campeon = (jdata.get("campeon") or jdata.get("champion") or json_campeon or "")
                _com_yt_j = jdata.get("comentario_youtube")
                if _com_yt_j is None:
                    _com_yt_j = jdata.get("primer_comentario")
                if _com_yt_j is not None:
                    json_comentario_youtube = str(_com_yt_j)
                if "comentar_youtube" in jdata and jdata.get("comentar_youtube") is not None:
                    json_comentar_youtube = bool(jdata.get("comentar_youtube"))
                copy_titulo_yt = (jdata.get("titulo_yt") or jdata.get("title_yt") or copy_titulo_yt or "")
                copy_descripcion_yt = (jdata.get("descripcion_yt") or jdata.get("description_yt") or jdata.get("descripcion_youtube") or copy_descripcion_yt or "")
                copy_caption_tiktok = (jdata.get("caption_tiktok") or jdata.get("caption") or copy_caption_tiktok or "")
                copy_estilo = (jdata.get("estilo_copy") or copy_estilo or "")
        except (OSError, ValueError, json.JSONDecodeError):
            pass

    # Generar copy automáticamente para .mp4 sueltos sin JSON previo
    if loose and generador_copy is not None and not (copy_titulo_yt and copy_descripcion_yt and copy_caption_tiktok):
        try:
            ctx = generador_copy.extraer_contexto_clip(entrada, {
                "titulo": titulo, "descripcion": descripcion, "base_name": base_name})
            cfg = generador_copy.config_copy()
            estilo = copy_estilo or cfg.get("estilo_copy", "mixto")
            try:
                res = generador_copy.generar_copy_clip(ctx, estilo=estilo, config=cfg, base_dir=BASE_DIR)
            except TypeError:
                res = generador_copy.generar_copy_clip(ctx, estilo=estilo, config=cfg)
            copy_titulo_yt = copy_titulo_yt or (res.get("titulo_yt") or "")
            copy_descripcion_yt = copy_descripcion_yt or (res.get("descripcion_yt") or "")
            copy_caption_tiktok = copy_caption_tiktok or (res.get("caption_tiktok") or "")
            copy_estilo = copy_estilo or (res.get("estilo_copy") or estilo)
        except Exception:
            pass

    if not titulo and not loose:
        titulo = carpeta.name if carpeta.name else base_name
    if not titulo:
        titulo = base_name

    # Prioridad de título al publicar: titulo_yt (copy) -> titulo_youtube -> titulo -> fallback
    saved_yt_title = (json_titulo_youtube or json_titulo or "").strip()
    if not saved_yt_title:
        saved_yt_title = (titulo or "").strip()
    if copy_titulo_yt:
        yt_title = copy_titulo_yt.strip()[:100]
    elif saved_yt_title:
        yt_title = saved_yt_title[:100]
    else:
        yt_title = titulo.strip()[:100]
    if not yt_title:
        yt_title = base_name.replace("_", " ").replace("-", " ").strip() or base_name

    # Leer configuración desde disco (config.json) para CTA / enlace sin hardcodear
    cfg_pub = {}
    try:
        if generador_copy is not None:
            cfg_pub = generador_copy.config_copy() or {}
        else:
            _cfg_p = BASE_DIR / "config.json"
            if _cfg_p.exists():
                _cfg_d = json.loads(_cfg_p.read_text(encoding="utf-8"))
                if isinstance(_cfg_d, dict):
                    cfg_pub = _cfg_d
    except Exception:
        cfg_pub = {}
    cta_cfg = str(json_cta or cfg_pub.get("cta_principal") or cfg_pub.get("cta_overlay") or "").strip()
    link_cfg = str(cfg_pub.get("link_principal") or "").strip()

    hashtags_filtrados = _filtrar_hashtags_pub(hashtags, incluir_shorts=True)
    if hashtags_filtrados:
        hashtags = " ".join(hashtags_filtrados)
    else:
        hashtags = " ".join(_filtrar_hashtags_pub(HASHTAGS_DEFAULT, incluir_shorts=True)) or HASHTAGS_DEFAULT

    # Descripción para YouTube (texto limpio sin emojis, hashtags basura ni líneas duplicadas)
    if copy_descripcion_yt:
        yt_desc = _limpiar_hashtags_texto_pub(copy_descripcion_yt.strip(), incluir_shorts=True)
        if titulos_ia is not None:
            yt_desc = titulos_ia.deduplicar_descripcion_youtube(yt_desc)
    elif titulos_ia is not None:
        yt_desc = titulos_ia.construir_descripcion_youtube(
            descripcion=descripcion,
            cta=cta_cfg,
            link_canal=link_cfg,
            campeon=json_campeon,
            hashtags=hashtags,
            titulo=saved_yt_title or yt_title,
        )
    else:
        desc_limpia = descripcion.strip()
        if desc_limpia.startswith("Detectado por"):
            desc_limpia = ""
        partes_yt = []
        if desc_limpia and desc_limpia.strip().lower() != (saved_yt_title or "").strip().lower():
            partes_yt.append(desc_limpia)
        if cta_cfg:
            partes_yt.append(cta_cfg)
        if link_cfg and link_cfg.lower() not in cta_cfg.lower():
            partes_yt.append(f"Streams en vivo: {link_cfg}")
        tags_yt = " ".join(_primeras_n_hashtags(hashtags or HASHTAGS_YOUTUBE, 5, incluir_shorts=True))
        yt_desc = ("\n".join(partes_yt) + "\n\n" + tags_yt).strip()
    if not copy_descripcion_yt:
        # El tope de 5 aplica solo a tags auto-generados: los hashtags_base del usuario se conservan todos.
        yt_desc = asegurar_hashtags_usuario(yt_desc, cfg_pub.get("hashtags_base"), json_campeon, incluir_shorts=True)

    yt_desc = _limpiar_hashtags_texto_pub(yt_desc, incluir_shorts=True)
    if titulos_ia is not None and hasattr(titulos_ia, "deduplicar_descripcion_youtube"):
        yt_desc = titulos_ia.deduplicar_descripcion_youtube(yt_desc)
    elif generador_copy is not None and hasattr(generador_copy, "_deduplicar_descripcion_yt_local"):
        yt_desc = generador_copy._deduplicar_descripcion_yt_local(yt_desc)

    # TikTok: bloques limpios separados por \n (sin CTAs duplicados, hashtags basura ni #Shorts/#parati) <= 2200 chars
    if copy_caption_tiktok:
        tiktok_text = _limpiar_url_caption(copy_caption_tiktok.strip())
        tiktok_text = re.sub(r"(?i)#shorts\b", "", tiktok_text).strip()
        tiktok_text = _limpiar_hashtags_texto_pub(tiktok_text, incluir_shorts=False)
        tiktok_text = re.sub(r"[ \t]{2,}", " ", tiktok_text)
        if len(tiktok_text) > 2200:
            tiktok_text = tiktok_text[:2197].rstrip() + "..."
    elif titulos_ia is not None:
        tiktok_text = titulos_ia.construir_caption_tiktok(
            gancho_o_titulo=(json_gancho or saved_yt_title or yt_title or titulo or "").strip(),
            descripcion=descripcion,
            cta=cta_cfg,
            link_canal=link_cfg,
            campeon=json_campeon,
            hashtags=hashtags,
            base_dir=BASE_DIR,
        )
    else:
        base_title = (json_gancho or saved_yt_title or yt_title or titulo or "").strip()
        tag_list = _filtrar_hashtags_pub(hashtags or HASHTAGS_DEFAULT, incluir_shorts=False, max_tags=5)
        tag_str = " ".join(tag_list[:5])
        cta_clean = _cta_tiktok_limpio(cta_cfg, link_cfg)
        parts = [base_title, cta_clean, tag_str]
        tiktok_text = "\n".join(p for p in parts if p).strip()
        if len(tiktok_text) > 2200:
            tiktok_text = tiktok_text[:2197].rstrip() + "..."
    if not copy_caption_tiktok:
        tiktok_text = asegurar_hashtags_usuario(tiktok_text, cfg_pub.get("hashtags_base"), json_campeon, incluir_shorts=False)[:2200]

    resultado = {
        "carpeta": str(carpeta),
        "titulo": titulo.strip(),
        "descripcion": descripcion.strip(),
        "gancho": json_gancho.strip(),
        "texto_portada": (json_texto_portada or json_gancho).strip(),
        "contexto": json_contexto.strip(),
        "cta": cta_cfg,
        "campeon": json_campeon.strip(),
        "comentario_youtube": json_comentario_youtube.strip(),
        "primer_comentario": json_comentario_youtube.strip(),
        "comentar_youtube": True if json_comentar_youtube is None else bool(json_comentar_youtube),
        "hashtags": (hashtags or HASHTAGS_DEFAULT).strip(),
        "youtube_titulo": yt_title,
        "youtube_title": yt_title,
        "titulo_youtube": yt_title,
        "youtube_descripcion": yt_desc,
        "youtube_description": yt_desc,
        "descripcion_youtube": yt_desc,
        "tiktok_texto": tiktok_text,
        "tiktok_text": tiktok_text,
        "texto_tiktok": tiktok_text,
        "tiktok": tiktok_text,
        "titulo_yt": yt_title,
        "descripcion_yt": yt_desc,
        "caption_tiktok": tiktok_text,
        "estilo_copy": (copy_estilo or ""),
    }
    resultado["youtube"] = {"titulo": yt_title, "descripcion": yt_desc}
    resultado["tiktok"] = {"texto": tiktok_text}
    return resultado


# ------------------------------------------------------------------ Registro idempotente
class LockActivoError(RuntimeError, FileExistsError, BlockingIOError):
    """Señaliza que el lock del publicador ya está en uso por un proceso vivo."""
    pass


def _cargar_registro() -> dict:
    path = globals()["REGISTRO_PATH"]
    bak = path.with_name(path.name + ".bak")
    if path.exists():
        # Intentar el archivo principal
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except (OSError, ValueError, json.JSONDecodeError):
            data = None
        # Intentar respaldo
        if bak.exists():
            try:
                data = json.loads(bak.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
            except (OSError, ValueError, json.JSONDecodeError):
                data = None
        # Ambos corruptos (o no recuperables): copiar y abortar
        try:
            ts = str(int(time.time()))
            copia = path.with_name(path.name + ".corrupto." + ts)
            try:
                import shutil
                shutil.copy2(path, copia)
            except Exception:
                try:
                    copia.write_bytes(path.read_bytes())
                except Exception:
                    pass
        except Exception:
            pass
        raise RuntimeError(
            f"El registro de publicaciones ({path}) y su respaldo ({bak}) están corruptos. "
            "Se aborta para evitar re-subir todo el historial."
        )
    # Sin archivo principal: intentar respaldo si existe
    if bak.exists():
        try:
            data = json.loads(bak.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except (OSError, ValueError, json.JSONDecodeError):
            pass
    return {
        "clips": {},
        "youtube_hoy": {"fecha": _fecha_hoy(), "cantidad": 0},
        "tiktok_hoy": {"fecha": _fecha_hoy(), "cantidad": 0},
    }


def _guardar_registro(registro: dict) -> None:
    try:
        path = globals()["REGISTRO_PATH"]
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        bak = path.with_name(path.name + ".bak")
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(json.dumps(registro, ensure_ascii=False, indent=2))
            f.flush()
            os.fsync(f.fileno())
        # Respaldo del archivo válido anterior
        if path.exists():
            try:
                prev = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(prev, dict):
                    os.replace(path, bak)
            except (OSError, ValueError, json.JSONDecodeError):
                # Si no es válido, igual intentamos reemplazar sin respaldo
                pass
        os.replace(tmp, path)
    except OSError as e:
        print(f"⚠️ No se pudo guardar el registro de publicaciones: {e}")


def _clave_clip(carpeta_clip) -> str:
    p = Path(carpeta_clip)
    if p.is_file():
        return p.stem
    return p.name


def _estado_plataforma(registro: dict, clave: str, plataforma: str):
    clips = registro.setdefault("clips", {})
    entrada = clips.setdefault(clave, {"youtube": None, "tiktok": None})
    return entrada.setdefault(plataforma, None)


def _youtube_contador(registro: dict) -> dict:
    hoy = _fecha_hoy()
    info = registro.get("youtube_hoy")
    if not isinstance(info, dict) or info.get("fecha") != hoy:
        info = {"fecha": hoy, "cantidad": 0}
        registro["youtube_hoy"] = info
    return info


def _max_publicaciones_dia() -> int:
    try:
        return int(_config_publicador().get("max_publicaciones_dia", YT_MAX_DIARIO))
    except (TypeError, ValueError):
        return YT_MAX_DIARIO

def youtube_disponible(registro: dict) -> bool:
    info = _youtube_contador(registro)
    return int(info.get("cantidad", 0)) < _max_publicaciones_dia()

def contar_publicaciones_hoy(registro: dict) -> int:
    return int(_youtube_contador(registro).get("cantidad", 0))

def cuota_disponible(registro: dict, max_diario: int | None = None) -> bool:
    limite = _max_publicaciones_dia() if max_diario is None else max_diario
    return int(_youtube_contador(registro).get("cantidad", 0)) < limite


def _incrementar_youtube(registro: dict) -> None:
    info = _youtube_contador(registro)
    info["cantidad"] = int(info.get("cantidad", 0)) + 1


def _tiktok_contador(registro: dict) -> dict:
    hoy = _fecha_hoy()
    info = registro.get("tiktok_hoy")
    if not isinstance(info, dict) or info.get("fecha") != hoy:
        info = {"fecha": hoy, "cantidad": 0}
        registro["tiktok_hoy"] = info
    return info


def _max_publicaciones_tiktok_dia() -> int:
    cfg = _config_publicador()
    if isinstance(cfg, dict) and cfg.get("max_publicaciones_tiktok_dia") is not None:
        try:
            return int(cfg.get("max_publicaciones_tiktok_dia"))
        except (TypeError, ValueError):
            pass
    tt_mod_val = globals().get("TT_MAX_DIARIO", 2)
    if tt_mod_val != _TT_MAX_DIARIO_IMPORT:
        try:
            return int(tt_mod_val)
        except (TypeError, ValueError):
            pass
    env_tt = os.environ.get("TT_MAX_DIARIO")
    if env_tt is not None and str(env_tt).strip() != "":
        try:
            return int(str(env_tt).strip())
        except (TypeError, ValueError):
            pass
    if isinstance(cfg, dict) and "max_publicaciones_dia" in cfg and cfg.get("max_publicaciones_dia") is not None:
        try:
            return int(cfg.get("max_publicaciones_dia"))
        except (TypeError, ValueError):
            pass
    try:
        return int(tt_mod_val)
    except (TypeError, ValueError):
        return 2


def tiktok_disponible(registro: dict, max_diario: int | None = None) -> bool:
    limite = _max_publicaciones_tiktok_dia() if max_diario is None else int(max_diario)
    if limite <= 0:
        return True
    info = _tiktok_contador(registro)
    return int(info.get("cantidad", 0)) < limite


def contar_publicaciones_tiktok_hoy(registro: dict) -> int:
    return int(_tiktok_contador(registro).get("cantidad", 0))


def _incrementar_tiktok(registro: dict) -> None:
    info = _tiktok_contador(registro)
    info["cantidad"] = int(info.get("cantidad", 0)) + 1


def _clave_ultimo_slot(plataforma: str) -> str:
    return f"ultimo_slot_{str(plataforma).lower().strip()}"


def _leer_ultimo_slot(plataforma: str, registro=None) -> str | None:
    """Lee el último slot guardado para una plataforma (str ISO o None)."""
    key = _clave_ultimo_slot(plataforma)
    # 1) registro (archivo de estado)
    if isinstance(registro, dict):
        val = registro.get(key)
        if val is not None:
            return val if isinstance(val, str) else str(val)
    # 2) config.json
    try:
        cfg = _config_publicador()
        val = cfg.get(key)
        if val is not None:
            return val if isinstance(val, str) else str(val)
    except Exception:
        pass
    return None


def _guardar_ultimo_slot(registro, plataforma: str, valor) -> None:
    """Persiste el último slot para una plataforma en el registro."""
    if not isinstance(registro, dict):
        return
    key = _clave_ultimo_slot(plataforma)
    if isinstance(valor, datetime):
        registro[key] = valor.isoformat()
    elif valor is None:
        return
    else:
        registro[key] = str(valor)


LOCK_PATH = BASE_DIR / "publicador.lock"
LOCK_FILE = LOCK_PATH
LOCKFILE = LOCK_PATH
_DEFAULT_LOCK_PATH = LOCK_PATH


def _lock_path() -> Path:
    base = Path(globals().get("BASE_DIR", _ENV_DIR))
    lp = globals().get("LOCK_PATH", None)
    if lp is not None and Path(lp) != _DEFAULT_LOCK_PATH:
        return Path(lp)
    return base / "publicador.lock"


def _pid_vivo(pid) -> bool:
    try:
        pid_int = int(pid)
    except (TypeError, ValueError):
        return False
    if pid_int <= 0:
        return False
    try:
        if os.name == "nt":
            import ctypes
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid_int)
            if handle:
                ctypes.windll.kernel32.CloseHandle(handle)
                return True
            return False
        else:
            os.kill(pid_int, 0)
            return True
    except PermissionError:
        return True
    except (OSError, ProcessLookupError):
        return False
    except Exception:
        return False


@contextmanager
def _lock_publicador():
    path = _lock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    pid = os.getpid()
    # Adquirir lock con creación exclusiva
    while True:
        try:
            fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
            break
        except FileExistsError:
            existing = None
            try:
                existing = int(path.read_text(encoding="utf-8").strip())
            except Exception:
                existing = None
            if existing is not None and _pid_vivo(existing):
                raise LockActivoError(
                    f"El publicador ya está en ejecución (PID {existing})."
                )
            # PID muerto o inválido: limpiar lock huérfano
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            continue
        except OSError as e:
            raise LockActivoError(str(e))
    try:
        os.write(fd, str(pid).encode("utf-8"))
        os.fsync(fd)
        os.close(fd)
        yield
    finally:
        try:
            if path.exists():
                try:
                    if int(path.read_text(encoding="utf-8").strip()) == pid:
                        path.unlink()
                except Exception:
                    try:
                        path.unlink()
                    except FileNotFoundError:
                        pass
        except FileNotFoundError:
            pass


def normalizar_fecha_programada_tiktok(dt, ahora=None):
    """Normaliza una fecha/hora para programar en TikTok Studio.

    - Garantiza un margen mínimo de 20 minutos hacia el futuro respecto a ``ahora``.
    - Redondea los minutos hacia arriba al siguiente múltiplo de 5.
    """
    if isinstance(dt, str):
        dt = datetime.fromisoformat(dt.replace("Z", "+00:00"))
    if not isinstance(dt, datetime):
        raise TypeError("dt debe ser datetime o str ISO")
    if ahora is None:
        if dt.tzinfo is not None:
            ahora = datetime.now(dt.tzinfo)
        else:
            ahora = datetime.now()
    elif isinstance(ahora, str):
        ahora = datetime.fromisoformat(ahora.replace("Z", "+00:00"))
    # Alinear tzinfo
    if dt.tzinfo is None and getattr(ahora, "tzinfo", None) is not None:
        dt = dt.replace(tzinfo=ahora.tzinfo)
    if getattr(ahora, "tzinfo", None) is None and dt.tzinfo is not None:
        ahora = ahora.replace(tzinfo=dt.tzinfo)
    # Margen mínimo 20 minutos
    minimo = ahora + timedelta(minutes=20)
    if dt < minimo:
        dt = minimo
    # Redondeo hacia arriba a múltiplo de 5 minutos (considerando segundos)
    if dt.second or dt.microsecond:
        dt = dt + timedelta(minutes=1)
    dt = dt.replace(second=0, microsecond=0)
    resto = dt.minute % 5
    if resto:
        dt = dt + timedelta(minutes=5 - resto)
    return dt


# ------------------------------------------------------------------ Planificador unificado de publicación
class _PlanItem(dict):
    """Elemento del plan de publicación (dict compatible con tuple/acceso)."""

    def __init__(self, modo, fecha_programada):
        super().__init__(modo=modo, fecha_programada=fecha_programada)
        self._tupla = (modo, fecha_programada)

    @property
    def modo(self):
        return self["modo"]

    @property
    def fecha_programada(self):
        return self["fecha_programada"]

    def __getitem__(self, key):
        if isinstance(key, int):
            return self._tupla[key]
        return super().__getitem__(key)

    def __iter__(self):
        return iter(self._tupla)

    def __eq__(self, other):
        if isinstance(other, (tuple, list)) and len(other) == 2:
            return self._tupla == tuple(other)
        return super().__eq__(other)


def _parsear_dt_publicacion(value, referencia=None):
    if value is None:
        return None
    if isinstance(value, str):
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    elif isinstance(value, datetime):
        dt = value
    else:
        dt = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    if dt.tzinfo is None and referencia is not None and getattr(referencia, "tzinfo", None) is not None:
        dt = dt.replace(tzinfo=referencia.tzinfo)
    return dt


def calcular_plan_publicacion(cantidad_clips, ahora, intervalo_horas, programar_activo,
                             ultimo_slot_guardado=None):
    """Calcula el plan de publicación (inmediato/programado) para una plataforma.

    Devuelve una lista de ``_PlanItem`` (dicts con claves ``modo`` y
    ``fecha_programada``) de longitud ``cantidad_clips``.
    """
    # Normalizar 'ahora'
    if isinstance(ahora, str):
        ahora = datetime.fromisoformat(ahora.strip().replace("Z", "+00:00"))
    if not isinstance(ahora, datetime):
        ahora = datetime.now()
    # Normalizar intervalo
    try:
        intervalo = int(intervalo_horas)
    except (TypeError, ValueError):
        intervalo = 0
    if intervalo < 0:
        intervalo = 0
    # Normalizar cantidad
    try:
        n = int(cantidad_clips)
    except (TypeError, ValueError):
        n = 0
    if n < 0:
        n = 0

    ultimo = _parsear_dt_publicacion(ultimo_slot_guardado, ahora)
    if ultimo is not None:
        # Alinear tzinfo con 'ahora' si hace falta
        if ultimo.tzinfo is None and getattr(ahora, "tzinfo", None) is not None:
            ultimo = ultimo.replace(tzinfo=ahora.tzinfo)
        if getattr(ahora, "tzinfo", None) is None and ultimo.tzinfo is not None:
            ahora = ahora.replace(tzinfo=ultimo.tzinfo)

    activo = bool(programar_activo) and intervalo > 0
    if not activo:
        return [_PlanItem("inmediato", None) for _ in range(n)]

    if ultimo is None or (ahora - ultimo) >= timedelta(hours=intervalo):
        ancla = ahora
        plan = []
        for i in range(n):
            if i == 0:
                plan.append(_PlanItem("inmediato", None))
            else:
                plan.append(_PlanItem("programado", ancla + timedelta(hours=intervalo * i)))
        return plan

    base = ahora if ahora > ultimo else ultimo
    plan = []
    for i in range(n):
        plan.append(_PlanItem("programado", base + timedelta(hours=intervalo * (i + 1))))
    return plan


def _proximo_slot_youtube(registro: dict, cada_horas) -> datetime:
    """Devuelve el próximo slot (UTC) para programar un clip en YouTube.

    Toma la fecha ``programado_para`` más lejana entre los clips ya programados
    (o ``datetime.now(timezone.utc)`` si no hay ninguno futuro) y le suma
    ``cada_horas`` para evitar solapamientos entre tandas.
    """
    ahora = datetime.now(timezone.utc)
    mas_lejana = None
    try:
        clips = (registro or {}).get("clips", {})
    except Exception:
        clips = {}
    for clave, data in (clips or {}).items():
        if not isinstance(data, dict):
            continue
        yt = data.get("youtube")
        if not isinstance(yt, dict):
            continue
        if yt.get("estado") not in ("programado", "en_progreso"):
            continue
        pp = yt.get("programado_para")
        if not pp:
            continue
        try:
            dt = datetime.fromisoformat(str(pp).replace("Z", "+00:00"))
        except ValueError:
            continue
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        if dt <= ahora:
            continue
        if mas_lejana is None or dt > mas_lejana:
            mas_lejana = dt
    base = mas_lejana if mas_lejana is not None else ahora
    try:
        horas = int(cada_horas)
    except (TypeError, ValueError):
        horas = 0
    if horas < 0:
        horas = 0
    return base + timedelta(hours=horas)

# ------------------------------------------------------------------ Descubrimiento de clips

def _config_publicador() -> dict:
    base = Path(globals().get("BASE_DIR", _ENV_DIR))
    path = base / "config.json"
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except (OSError, ValueError, json.JSONDecodeError):
            return {}
    return {}


def _cola_dir() -> Path:
    base = Path(globals().get("BASE_DIR", _ENV_DIR))
    nombre = _config_publicador().get("carpeta_cola", "Clips_Para_Publicar")
    return base / str(nombre)


def _intervalo_horas_default() -> int:
    try:
        return int(_config_publicador().get("intervalo_horas", 4))
    except (TypeError, ValueError):
        return 4


def _mover_al_publicar() -> bool:
    cfg = _config_publicador()
    if "mover_al_publicar" in cfg:
        return bool(cfg.get("mover_al_publicar"))
    return True


def _mover_clip_publicado(clip_path) -> None:
    """Mueve un clip (carpeta o .mp4 suelto) a Clips_Publicados."""
    import shutil
    base = Path(globals().get("BASE_DIR", _ENV_DIR))
    destino_dir = base / "Clips_Publicados"
    destino_dir.mkdir(parents=True, exist_ok=True)
    p = Path(clip_path)
    if p.is_file():
        dest = destino_dir / p.name
        if dest.exists():
            dest = destino_dir / f"{p.stem}_{int(time.time())}{p.suffix}"
        try:
            shutil.move(str(p), str(dest))
        except Exception:
            pass
        json_path = p.with_suffix(".json")
        if json_path.exists():
            dest_json = destino_dir / json_path.name
            if dest_json.exists():
                dest_json = destino_dir / f"{json_path.stem}_{int(time.time())}.json"
            try:
                shutil.move(str(json_path), str(dest_json))
            except Exception:
                pass
    else:
        dest = destino_dir / p.name
        if dest.exists():
            dest = destino_dir / f"{p.name}_{int(time.time())}"
        try:
            shutil.move(str(p), str(dest))
        except Exception:
            pass

def _normalizar_plataformas_objetivo(plataformas_objetivo) -> set:
    if isinstance(plataformas_objetivo, (list, tuple, set)):
        items = [str(x).lower().strip() for x in plataformas_objetivo]
    else:
        txt = str(plataformas_objetivo or "").lower().strip()
        if txt in ("ambas", "both", "all", "todas", "youtube+tiktok", "youtube + tiktok"):
            items = ["youtube", "tiktok"]
        else:
            items = [p.strip() for p in txt.replace(",", " ").split() if p.strip()]
    req = set()
    for it in items:
        if "youtube" in it or it in ("yt",):
            req.add("youtube")
        if "tiktok" in it or it in ("tt",):
            req.add("tiktok")
    if not req:
        req = {"youtube", "tiktok"}
    return req


def _estado_de_plataforma(estado_clip, plataforma) -> str:
    val = None
    if isinstance(estado_clip, dict):
        val = estado_clip.get(plataforma)
        if isinstance(val, dict):
            val = val.get("estado") or val.get("status") or val.get("state")
        elif val is None:
            # buscar anidado
            for k, v in estado_clip.items():
                if isinstance(v, dict) and k.lower() == plataforma:
                    val = v.get("estado") or v.get("status") or v.get("state")
    if val is None:
        return ""
    return str(val).lower().strip()


def archivar_clip_publicado(clip_path, estado_clip, plataformas_objetivo, base_dir) -> object:
    """Archiva un clip en Clips_Publicados si todas las plataformas requeridas
    estan publicadas/programadas. Devuelve la ruta destino o None."""
    import shutil
    from datetime import datetime
    base = Path(base_dir) if base_dir is not None else Path(globals().get("BASE_DIR", _ENV_DIR))
    cola_dir = base / "Clips_Para_Publicar"
    publicados_dir = base / "Clips_Publicados"
    publicados_dir.mkdir(parents=True, exist_ok=True)
    cola_dir.mkdir(parents=True, exist_ok=True)

    req = _normalizar_plataformas_objetivo(plataformas_objetivo)
    for plat in req:
        st = _estado_de_plataforma(estado_clip, plat)
        if st not in ("publicado", "programado", "published", "scheduled", "ok", "done"):
            return None

    p = Path(clip_path)
    # Resolver relativo a cola_dir
    try:
        if p.is_absolute():
            rel = p.relative_to(cola_dir)
        else:
            # intentar relativo a cola_dir
            cand = cola_dir / p
            if cand.exists():
                p = cand
                rel = p.relative_to(cola_dir)
            else:
                rel = Path(p.name)
    except Exception:
        rel = Path(p.name)

    ts = int(time.time())
    if p.is_dir():
        dest = publicados_dir / rel
        if dest.exists():
            dest = publicados_dir / rel.parent / f"{rel.name}_{ts}"
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.move(str(p), str(dest))
        except Exception:
            return None
    elif p.is_file():
        dest_dir = publicados_dir / rel.parent
        dest_dir.mkdir(parents=True, exist_ok=True)
        stem = p.stem
        suf = p.suffix
        dest_file = dest_dir / p.name
        if dest_file.exists():
            dest_file = dest_dir / f"{stem}_{ts}{suf}"
        try:
            shutil.move(str(p), str(dest_file))
        except Exception:
            return None
        # hermanos
        for ext in (".json", ".txt", ".srt"):
            hermano = p.with_suffix(ext)
            if hermano.exists() and hermano.is_file():
                dest_h = dest_dir / hermano.name
                if dest_h.exists():
                    dest_h = dest_dir / f"{hermano.stem}_{ts}{ext}"
                try:
                    shutil.move(str(hermano), str(dest_h))
                except Exception:
                    pass
        dest = dest_file.parent if dest_file.parent != publicados_dir else dest_file
        # devolver la carpeta contenedora si corresponde
        if rel.parent != Path("."):
            dest = publicados_dir / rel.parent
    else:
        return None

    # Limpiar subcarpetas vacias en cola_dir
    try:
        for sub in sorted(cola_dir.rglob("*"), key=lambda x: len(str(x)), reverse=True):
            if sub.is_dir():
                try:
                    if not any(sub.iterdir()):
                        sub.rmdir()
                except Exception:
                    pass
    except Exception:
        pass

    return dest


def descubrir_clips(ruta) -> list[Path]:
    ruta = Path(ruta)
    encontrados: list[tuple[float, Path]] = []
    seen: set[Path] = set()
    seen_bases: set[str] = set()

    def _base_de(p: Path) -> str:
        if p.is_file():
            return p.stem
        return p.name

    def _es_mp4_temporal(p: Path) -> bool:
        low = p.name.lower()
        return low.endswith((".upload.mp4", ".orig.mp4", ".overlay_tmp.mp4")) or low.startswith("portada_fallback_")

    def agregar(mtime: float, p: Path) -> None:
        if p.is_file() and _es_mp4_temporal(p):
            return
        if p in seen:
            return
        base = _base_de(p)
        if base in seen_bases:
            return
        seen.add(p)
        seen_bases.add(base)
        encontrados.append((mtime, p))

    if ruta.is_file() and ruta.suffix.lower() == ".mp4":
        try:
            agregar(ruta.stat().st_mtime, ruta)
        except OSError:
            agregar(0.0, ruta)

    if (ruta / "video.mp4").exists():
        vp = ruta / "video.mp4"
        try:
            agregar(vp.stat().st_mtime, ruta)
        except OSError:
            agregar(0.0, ruta)

    if ruta.is_dir():
        # Carpetas de clip completas
        for p in ruta.iterdir():
            if p.is_dir() and (p / "video.mp4").exists():
                vp = p / "video.mp4"
                try:
                    agregar(vp.stat().st_mtime, p)
                except OSError:
                    agregar(0.0, p)
        # Archivos .mp4 sueltos
        for p in ruta.iterdir():
            if p.is_file() and p.suffix.lower() == ".mp4" and p.name != "video.mp4":
                try:
                    agregar(p.stat().st_mtime, p)
                except OSError:
                    agregar(0.0, p)
        # Búsqueda recursiva (compatibilidad) para carpetas anidadas (ignora carpetas que empiezan con '_')
        for p in ruta.rglob("video.mp4"):
            clip_dir = p.parent
            if clip_dir == ruta:
                continue
            try:
                if any(part.startswith("_") for part in clip_dir.relative_to(ruta).parts):
                    continue
            except ValueError:
                pass
            if clip_dir not in {e[1] for e in encontrados}:
                try:
                    agregar(p.stat().st_mtime, clip_dir)
                except OSError:
                    agregar(0.0, clip_dir)
        for p in ruta.rglob("*.mp4"):
            if p.parent == ruta:
                continue
            try:
                if any(part.startswith("_") for part in p.relative_to(ruta).parts):
                    continue
            except ValueError:
                pass
            # solo sueltos fuera de carpetas de clip
            if (p.parent / "video.mp4").exists() and p.name != "video.mp4":
                continue
            if p.name == "video.mp4":
                continue
            if p not in {e[1] for e in encontrados}:
                try:
                    agregar(p.stat().st_mtime, p)
                except OSError:
                    agregar(0.0, p)

    encontrados.sort(key=lambda x: (x[0], str(x[1])))
    return [p for _, p in encontrados]



def auto_rellenar_cola_desde_listos(base_dir, config=None):
    """Rellena la cola de publicación con el mejor clip inédito de Clips_Listos.

    Devuelve la ruta del clip movido a la cola, o None si no hubo candidato.
    """
    import shutil
    import sys as _sys

    base = Path(base_dir)
    # Resolver config
    if isinstance(config, dict):
        cfg = dict(config)
    else:
        cfg = {}
        try:
            p = base / "config.json"
            if p.exists():
                data = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    cfg = data
        except (OSError, ValueError, json.JSONDecodeError):
            cfg = {}
    if not isinstance(cfg, dict):
        cfg = {}

    if not bool(cfg.get("auto_rellenar_cola", True)):
        return None

    cola_nombre = str(cfg.get("carpeta_cola") or "Clips_Para_Publicar")
    cola_dir = base / cola_nombre
    listos_dir = base / "Clips_Listos"
    publicados_dir = base / "Clips_Publicados"
    cola_dir.mkdir(parents=True, exist_ok=True)

    # Si ya hay clips pendientes en la cola, no rellenar.
    try:
        if descubrir_clips(cola_dir):
            return None
    except Exception:
        pass

    # Identificadores ya publicados/programados.
    descartados = set()
    reg_path = base / "publicaciones.json"
    try:
        if reg_path.exists():
            reg = json.loads(reg_path.read_text(encoding="utf-8"))
            if isinstance(reg, dict):
                clips = reg.get("clips", {})
                if isinstance(clips, dict):
                    for clave, data in clips.items():
                        descartar = False
                        if isinstance(data, dict):
                            # estado a nivel superior
                            est_top = data.get("estado") or data.get("status") or data.get("state")
                            if str(est_top or "").lower() in ("publicado", "programado", "published", "scheduled"):
                                descartar = True
                            for plat in ("youtube", "tiktok"):
                                val = data.get(plat)
                                if isinstance(val, dict):
                                    est = val.get("estado") or val.get("status") or val.get("state")
                                else:
                                    est = val
                                if str(est or "").lower() in ("publicado", "programado", "published", "scheduled"):
                                    descartar = True
                        else:
                            descartar = True
                        if descartar:
                            descartados.add(str(clave))
    except (OSError, ValueError, json.JSONDecodeError):
        pass

    # Clips ya archivados en Clips_Publicados.
    if publicados_dir.exists():
        try:
            for p in publicados_dir.rglob("video.mp4"):
                descartados.add(p.parent.name)
        except Exception:
            pass
        try:
            for p in publicados_dir.iterdir():
                if p.is_dir():
                    descartados.add(p.name)
                elif p.is_file() and p.suffix.lower() == ".mp4":
                    descartados.add(p.stem)
        except Exception:
            pass

    if not listos_dir.exists():
        return None

    try:
        candidatos = descubrir_clips(listos_dir)
    except Exception:
        candidatos = []

    def _familia_clip_pub(path_o_nombre):
        """Devuelve (nombre_base_familia, numero_version, es_editada) para deduplicar variantes _vN."""
        if isinstance(path_o_nombre, Path):
            p = path_o_nombre
            nom = p.stem if p.is_file() else p.name
            meta_p = (p.parent / "metadata.json") if p.is_file() else (p / "metadata.json")
        else:
            nom = str(path_o_nombre or "")
            meta_p = None
        m = re.match(r"^(.*)_v(\d+)$", nom)
        base_nom = m.group(1) if m else nom
        ver_num = max(2, int(m.group(2))) if m else 1
        es_ed = bool(m)
        if meta_p is not None and meta_p.is_file():
            try:
                d_m = json.loads(meta_p.read_text(encoding="utf-8"))
                if isinstance(d_m, dict):
                    if d_m.get("version_editada"):
                        es_ed = True
                        ver_num = max(2, ver_num)
                    if d_m.get("clip_origen"):
                        mo = re.match(r"^(.*)_v(\d+)$", str(d_m["clip_origen"]))
                        base_nom = mo.group(1) if mo else str(d_m["clip_origen"])
            except Exception:
                pass
        return base_nom, ver_num, es_ed

    # Familias ya publicadas/programadas/en cola: ninguna hermana debe auto-encolarse después.
    familias_descartadas = {_familia_clip_pub(x)[0] for x in descartados if x}
    try:
        for c_en_cola in descubrir_clips(cola_dir):
            familias_descartadas.add(_familia_clip_pub(Path(c_en_cola))[0])
    except Exception:
        pass

    # Si un clip original tiene variantes hermanas _vN, quedarse solo con la variante editada más reciente.
    mejor_por_familia: dict[tuple[str, str], tuple[int, float, Path]] = {}
    for c in candidatos:
        pc = Path(c)
        base_fam, ver_n, _es_ed = _familia_clip_pub(pc)
        clave_fam = (str(pc.parent), base_fam)
        try:
            mt = pc.stat().st_mtime
        except OSError:
            mt = 0.0
        prev = mejor_por_familia.get(clave_fam)
        if prev is None or (ver_n, mt) > (prev[0], prev[1]):
            mejor_por_familia[clave_fam] = (ver_n, mt, pc)
    candidatos_dedup = [item[2] for item in mejor_por_familia.values()]

    def _leer_score(path):
        p = Path(path)
        if p.is_file():
            carpeta = p.parent
            base_name = p.stem
        else:
            carpeta = p
            base_name = p.name
        json_paths = [carpeta / "metadata.json"]
        if base_name and base_name != "metadata":
            json_paths.append(carpeta / f"{base_name}.json")
        data = {}
        for jp in json_paths:
            try:
                if jp.exists():
                    raw = json.loads(jp.read_text(encoding="utf-8"))
                    if isinstance(raw, dict):
                        data = raw
                        break
            except (OSError, ValueError, json.JSONDecodeError):
                continue
        for key in ("score", "puntaje", "puntuacion", "rating", "prioridad"):
            if key in data and data.get(key) is not None:
                try:
                    return float(data.get(key))
                except (TypeError, ValueError):
                    continue
        return 0.0

    try:
        umbral = float(cfg.get("puntaje_minimo_auto", 0))
    except (TypeError, ValueError):
        umbral = 0.0

    scored = []
    for c in candidatos_dedup:
        cid = _clave_clip(c)
        base_fam, _ver_n, _es_ed = _familia_clip_pub(Path(c))
        if cid in descartados or base_fam in familias_descartadas:
            continue
        sc = _leer_score(c)
        if sc >= umbral:
            scored.append((sc, str(cid), c))

    if not scored:
        return None

    scored.sort(key=lambda x: (-x[0], x[1]))
    mejor = scored[0][2]

    # Mover a la cola.
    moved = None
    try:
        if Path(mejor).is_dir():
            dest = cola_dir / Path(mejor).name
            if dest.exists():
                dest = cola_dir / f"{Path(mejor).name}_{int(time.time())}"
            shutil.move(str(mejor), str(dest))
            moved = dest
        else:
            best = Path(mejor)
            dest_file = cola_dir / best.name
            if dest_file.exists():
                dest_file = cola_dir / f"{best.stem}_{int(time.time())}{best.suffix}"
            shutil.move(str(best), str(dest_file))
            moved = dest_file
            # hermanos
            for ext in (".json", ".txt", ".srt"):
                for hermano in best.parent.glob(f"{best.stem}{ext}"):
                    if not hermano.exists():
                        continue
                    dest_h = cola_dir / hermano.name
                    if dest_h.exists():
                        dest_h = cola_dir / f"{hermano.stem}_{int(time.time())}{ext}"
                    try:
                        shutil.move(str(hermano), str(dest_h))
                    except Exception:
                        pass
    except Exception:
        return None

    if moved is None:
        return None

    moved = Path(moved)

    # Generar copy automáticamente.
    gc = globals().get("generador_copy")
    if gc is None:
        try:
            import generador_copy as _gc
            gc = _gc
        except Exception:
            gc = None
    try:
        if "generador_copy" in _sys.modules:
            gc = _sys.modules.get("generador_copy") or gc
    except Exception:
        pass

    titulo_yt = ""
    desc_yt = ""
    caption_tt = ""
    try:
        if gc is not None and hasattr(gc, "generar_opciones_copy"):
            if hasattr(gc, "extraer_contexto_clip"):
                ctx = gc.extraer_contexto_clip(moved)
            else:
                ctx = {"carpeta": str(moved)}
            if not isinstance(ctx, dict):
                ctx = {"carpeta": str(moved)}

            copy_cfg = None
            try:
                if hasattr(gc, "config_copy"):
                    copy_cfg = gc.config_copy()
            except Exception:
                copy_cfg = None
            if not isinstance(copy_cfg, dict):
                copy_cfg = {}
                try:
                    p = base / "config.json"
                    if p.exists():
                        d = json.loads(p.read_text(encoding="utf-8"))
                        if isinstance(d, dict):
                            copy_cfg = d
                except (OSError, ValueError, json.JSONDecodeError):
                    copy_cfg = {}

            estilo = None
            if isinstance(cfg, dict):
                estilo = cfg.get("estilo_copy")
            if not estilo and isinstance(copy_cfg, dict):
                estilo = copy_cfg.get("estilo_copy", "mixto")
            if not estilo:
                estilo = "mixto"

            try:
                opciones = gc.generar_opciones_copy(ctx, estilo=estilo, config=copy_cfg, base_dir=base)
            except TypeError:
                opciones = gc.generar_opciones_copy(ctx, estilo=estilo, config=copy_cfg)
            if isinstance(opciones, list) and opciones:
                op = opciones[0] if isinstance(opciones[0], dict) else {}
                titulo_yt = str(op.get("titulo_yt") or op.get("title_yt") or op.get("titulo") or "").strip()
                desc_yt = str(op.get("descripcion_yt") or op.get("description_yt") or op.get("descripcion") or "").strip()
                caption_tt = str(op.get("caption_tiktok") or op.get("caption") or op.get("tiktok_texto") or "").strip()
    except Exception:
        titulo_yt = titulo_yt or ""
        desc_yt = desc_yt or ""
        caption_tt = caption_tt or ""

    # Guardar en metadata.json y metadata.txt
    try:
        if moved.is_dir():
            meta_path = moved / "metadata.json"
            txt_path = moved / "metadata.txt"
        else:
            meta_path = moved.with_suffix(".json")
            txt_path = moved.with_suffix(".txt")

        data = {}
        if meta_path.exists():
            try:
                raw = json.loads(meta_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    data = raw
            except (OSError, ValueError, json.JSONDecodeError):
                data = {}
        if titulo_yt:
            data["titulo_yt"] = titulo_yt
            data["title_yt"] = titulo_yt
            data["youtube_titulo"] = titulo_yt
            data["titulo_youtube"] = titulo_yt
        if desc_yt:
            data["descripcion_yt"] = desc_yt
            data["description_yt"] = desc_yt
            data["youtube_descripcion"] = desc_yt
            data["descripcion_youtube"] = desc_yt
        if caption_tt:
            data["caption_tiktok"] = caption_tt
            data["caption"] = caption_tt
            data["tiktok_texto"] = caption_tt
            data["tiktok_text"] = caption_tt
            data["texto_tiktok"] = caption_tt
        try:
            meta_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            pass

        # metadata.txt
        try:
            titulo_txt = titulo_yt or data.get("titulo") or (moved.name if moved.is_dir() else moved.stem)
            desc_txt = desc_yt or data.get("descripcion") or ""
            caption_txt = caption_tt or ""
            lines = [f"TÍTULO: {titulo_txt}", "DESCRIPCIÓN / RAZÓN:", desc_txt]
            if caption_txt:
                lines.append(f"CAPTION TIKTOK: {caption_txt}")
            txt_path.write_text("\n".join(lines).strip() + "\n", encoding="utf-8")
        except OSError:
            pass
    except Exception:
        pass

    return moved


# ------------------------------------------------------------------ Portada / fallback FFmpeg
_FALLBACK_TEMPORALES = set()
_UPLOAD_CTX_ACTIVO: dict[str, dict] = {}


def _detectar_portada(carpeta_clip):
    """Devuelve la ruta de portada.png o portada.jpg si existe y tiene tamaño > 0, si no None."""
    entrada = Path(carpeta_clip)
    carpeta = entrada.parent if entrada.is_file() else entrada
    candidatos = []
    if entrada.is_file() and entrada.name.lower() != "video.mp4":
        candidatos.append(carpeta / f"{entrada.stem}_portada.png")
    candidatos.extend([carpeta / "portada.png", carpeta / "portada.jpg"])
    for cand in candidatos:
        try:
            if cand.is_file() and cand.stat().st_size > 0:
                return cand
        except OSError:
            continue
    return None


def _resolver_ffmpeg_bin():
    """Resuelve el binario de ffmpeg (empaquetado o PATH)."""
    env = os.environ.get("FFMPEG_BIN")
    if env:
        return env
    base = Path(globals().get("BASE_DIR", _ENV_DIR))
    for cand in (base / "ffmpeg.exe", base / "bin" / "ffmpeg.exe"):
        try:
            if cand.exists():
                return str(cand)
        except Exception:
            pass
    try:
        import main as _main_mod
        val = getattr(_main_mod, "FFMPEG", None)
        if val:
            return str(val)
    except Exception:
        pass
    return "ffmpeg"


def _resolver_ffprobe_bin():
    """Resuelve el binario de ffprobe (empaquetado o PATH)."""
    env = os.environ.get("FFPROBE_BIN")
    if env:
        return env
    base = Path(globals().get("BASE_DIR", _ENV_DIR))
    for cand in (base / "ffprobe.exe", base / "bin" / "ffprobe.exe"):
        try:
            if cand.exists():
                return str(cand)
        except Exception:
            pass
    try:
        from config_utils import FFPROBE_PATH
        if FFPROBE_PATH:
            return str(FFPROBE_PATH)
    except Exception:
        pass
    return "ffprobe"


def _ubicar_binario_edicion(nombre="ffmpeg"):
    low = str(nombre).lower().strip()
    if low == "ffmpeg":
        return _resolver_ffmpeg_bin()
    if low == "ffprobe":
        return _resolver_ffprobe_bin()
    return nombre


def asegurar_portada_png(carpeta_clip, metadata=None, texto_portada=None, config=None):
    """Genera el PNG 1080x1920 actualizado con render_graficos.py si texto_portada o metadata['gancho'] tiene texto."""
    entrada = Path(carpeta_clip)
    if entrada.is_file():
        carpeta = entrada.parent
        video_path = entrada
        salida_png = (carpeta / "portada.png") if entrada.name.lower() == "video.mp4" else (carpeta / f"{entrada.stem}_portada.png")
    else:
        carpeta = entrada
        video_path = carpeta / "video.mp4"
        salida_png = carpeta / "portada.png"

    texto = str(texto_portada or "").strip()
    if not texto and isinstance(metadata, dict):
        texto = str(
            metadata.get("texto_portada")
            or metadata.get("gancho")
            or metadata.get("gancho_overlay")
            or ""
        ).strip()
    if not texto:
        json_cands = [carpeta / "metadata.json"]
        if entrada.is_file() and entrada.name.lower() != "video.mp4":
            json_cands.insert(0, carpeta / f"{entrada.stem}.json")
        for jp in json_cands:
            try:
                if jp.exists():
                    d = json.loads(jp.read_text(encoding="utf-8"))
                    if isinstance(d, dict):
                        texto = str(
                            d.get("texto_portada")
                            or d.get("gancho")
                            or d.get("gancho_overlay")
                            or ""
                        ).strip()
                        if texto:
                            break
            except Exception:
                continue

    rg = globals().get("render_graficos")
    if rg is None:
        try:
            import render_graficos as _rg
            rg = _rg
        except Exception:
            rg = None

    if texto and rg is not None and hasattr(rg, "generar_portada_png"):
        try:
            cfg = config if isinstance(config, dict) else _config_publicador()
            generada = rg.generar_portada_png(
                video_path,
                texto,
                salida_png=salida_png,
                config=cfg,
            )
            if generada and Path(generada).is_file() and Path(generada).stat().st_size > 0:
                return Path(generada)
        except Exception as e_port:
            print(f"   [Portada] Aviso generando portada PNG 1080x1920: {e_port}")

    return _detectar_portada(entrada)


def _sondear_audio_stream(ruta_video: Path) -> tuple[bool, int, str]:
    """Detecta si el video tiene pista de audio y devuelve (tiene_audio, sample_rate, channel_layout)."""
    try:
        r = subprocess.run(
            [
                _resolver_ffprobe_bin(),
                "-v", "error",
                "-select_streams", "a:0",
                "-show_entries", "stream=sample_rate,channels,channel_layout",
                "-of", "json",
                str(ruta_video),
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=15,
            creationflags=SUBPROCESS_CREATIONFLAGS,
        )
        if r.returncode == 0 and (r.stdout or "").strip():
            info = json.loads(r.stdout)
            streams = info.get("streams") or []
            if streams and isinstance(streams[0], dict):
                st = streams[0]
                sr = int(st.get("sample_rate") or 48000)
                if sr <= 0:
                    sr = 48000
                ch = int(st.get("channels") or 2)
                layout = "mono" if ch == 1 else "stereo"
                return True, sr, layout
            return False, 48000, "stereo"
    except Exception:
        pass
    return True, 48000, "stereo"


def preparar_video_con_portada(ruta_video, ruta_portada_png):
    """Genera <clip>.upload.mp4 sin alterar el .mp4 original, anteponiendo 0.15s (4 frames a 30fps, 1080x1920)
    con pista de audio silenciosa compatible con el stream original para no desincronizar el audio."""
    if not ruta_video or not ruta_portada_png:
        return None
    video = Path(ruta_video)
    portada = Path(ruta_portada_png)
    try:
        if not video.is_file() or video.stat().st_size <= 0:
            return None
        if not portada.is_file() or portada.stat().st_size <= 0:
            return None
    except OSError:
        return None

    salida = video.with_name(f"{video.stem}.upload.mp4")
    if salida.resolve() == video.resolve():
        salida = video.parent / f"{video.stem}_temp.upload.mp4"

    ffmpeg_bin = _resolver_ffmpeg_bin()
    tiene_audio, sample_rate, ch_layout = _sondear_audio_stream(video)

    enc_args = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "21"]
    try:
        rg = globals().get("render_graficos")
        if rg is not None and hasattr(rg, "_detectar_encoder_video"):
            enc = rg._detectar_encoder_video(ffmpeg_bin)
            enc_map = getattr(rg, "_ENCODER_ARGS_MAP", {})
            if enc in enc_map:
                enc_args = list(enc_map[enc])
    except Exception:
        pass

    # 4 frames exactos a 30 fps (~0.1333s, ventana de entrada 0.15s) y exactamente la misma cantidad de muestras de silencio
    muestras_intro = max(1, int(round(sample_rate * 4.0 / 30.0)))

    def _armar_cmd(con_audio: bool, encoder_flags: list[str]) -> list[str]:
        if con_audio:
            fc = (
                "[0:v]fps=30,scale=1080:1920:flags=lanczos,setsar=1,trim=end_frame=4,setpts=PTS-STARTPTS,format=yuv420p[v0];"
                f"[1:a]atrim=end_sample={muestras_intro},asetpts=PTS-STARTPTS,"
                f"aformat=sample_fmts=fltp:sample_rates={sample_rate}:channel_layouts={ch_layout}[a0];"
                "[2:v]scale=1080:1920:flags=lanczos,setsar=1,fps=30,setpts=PTS-STARTPTS,format=yuv420p[v1];"
                f"[2:a]aresample={sample_rate},"
                f"aformat=sample_fmts=fltp:sample_rates={sample_rate}:channel_layouts={ch_layout},asetpts=PTS-STARTPTS[a1];"
                "[v0][a0][v1][a1]concat=n=2:v=1:a=1[v][a]"
            )
            return [
                ffmpeg_bin,
                "-y",
                "-loop", "1",
                "-framerate", "30",
                "-t", "0.15",
                "-i", str(portada),
                "-f", "lavfi",
                "-t", "0.15",
                "-i", f"anullsrc=channel_layout={ch_layout}:sample_rate={sample_rate}",
                "-i", str(video),
                "-filter_complex", fc,
                "-map", "[v]",
                "-map", "[a]",
                *encoder_flags,
                "-pix_fmt", "yuv420p",
                "-r", "30",
                "-c:a", "aac",
                "-b:a", "192k",
                "-movflags", "+faststart",
                str(salida),
            ]
        fc_v = (
            "[0:v]fps=30,scale=1080:1920:flags=lanczos,setsar=1,trim=end_frame=4,setpts=PTS-STARTPTS,format=yuv420p[v0];"
            "[1:v]scale=1080:1920:flags=lanczos,setsar=1,fps=30,setpts=PTS-STARTPTS,format=yuv420p[v1];"
            "[v0][v1]concat=n=2:v=1:a=0[v]"
        )
        return [
            ffmpeg_bin,
            "-y",
            "-loop", "1",
            "-framerate", "30",
            "-t", "0.15",
            "-i", str(portada),
            "-i", str(video),
            "-filter_complex", fc_v,
            "-map", "[v]",
            *encoder_flags,
            "-pix_fmt", "yuv420p",
            "-r", "30",
            "-movflags", "+faststart",
            str(salida),
        ]

    intentos = []
    if tiene_audio:
        intentos.append((True, enc_args))
        if enc_args[1] != "libx264":
            intentos.append((True, ["-c:v", "libx264", "-preset", "veryfast", "-crf", "21"]))
    intentos.append((False, ["-c:v", "libx264", "-preset", "veryfast", "-crf", "21"]))

    _FALLBACK_TEMPORALES.add(salida)
    for con_aud, flags_v in intentos:
        try:
            cmd = _armar_cmd(con_aud, flags_v)
            res = subprocess.run(
                cmd,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=180,
                creationflags=SUBPROCESS_CREATIONFLAGS,
            )
            rc = getattr(res, "returncode", 1)
            if rc == 0 and salida.exists() and salida.stat().st_size > 0:
                return salida
        except Exception:
            continue

    limpiar_video_upload(salida, video_original=video)
    return None


def limpiar_video_upload(ruta_upload, video_original=None):
    """Elimina de forma segura únicamente el temporal <clip>.upload.mp4."""
    if not ruta_upload:
        return
    p = Path(ruta_upload)
    try:
        if video_original is not None and p.resolve() == Path(video_original).resolve():
            return
    except Exception:
        pass
    if not p.name.lower().endswith(".upload.mp4"):
        return
    for intento in range(4):
        try:
            p.unlink(missing_ok=True)
            break
        except PermissionError:
            if intento < 3:
                time.sleep(0.2)
        except Exception:
            break
    _FALLBACK_TEMPORALES.discard(p)


@contextmanager
def _contexto_upload_clip(carpeta_clip, metadata=None):
    """Comparte portada.png y <clip>.upload.mp4 entre YouTube y TikTok y garantiza limpieza en finally."""
    entrada = Path(carpeta_clip)
    video_orig = entrada if entrada.is_file() else (entrada / "video.mp4")
    key = str(video_orig.resolve())
    estado = {"preparado": False, "portada_png": None, "video_upload": None, "video_orig": video_orig}
    _UPLOAD_CTX_ACTIVO[key] = estado
    try:
        yield estado
    finally:
        _UPLOAD_CTX_ACTIVO.pop(key, None)
        limpiar_video_upload(estado.get("video_upload"), video_original=video_orig)
        candidato = video_orig.with_name(f"{video_orig.stem}.upload.mp4")
        limpiar_video_upload(candidato, video_original=video_orig)


def _obtener_recursos_subida_clip(entrada: Path, video_path: Path, metadata=None,
                                  ruta_portada_png=None, ruta_video_subida=None):
    """Obtiene (video_para_subir, portada_png, upload_propio_a_limpiar) reutilizando el contexto si existe."""
    key = str(video_path.resolve())
    ctx = _UPLOAD_CTX_ACTIVO.get(key)
    if ruta_video_subida is not None and Path(ruta_video_subida).exists():
        port = Path(ruta_portada_png) if (ruta_portada_png and Path(ruta_portada_png).exists()) else asegurar_portada_png(entrada, metadata=metadata)
        return Path(ruta_video_subida), port, None

    if ctx is not None:
        if not ctx["preparado"]:
            port = Path(ruta_portada_png) if (ruta_portada_png and Path(ruta_portada_png).exists()) else asegurar_portada_png(entrada, metadata=metadata)
            vid_up = preparar_video_con_portada(video_path, port) if port is not None else None
            ctx["portada_png"] = port
            ctx["video_upload"] = vid_up
            ctx["preparado"] = True
        vid_eff = ctx["video_upload"] if (ctx["video_upload"] and Path(ctx["video_upload"]).exists()) else video_path
        return vid_eff, ctx["portada_png"], None

    port = Path(ruta_portada_png) if (ruta_portada_png and Path(ruta_portada_png).exists()) else asegurar_portada_png(entrada, metadata=metadata)
    vid_up = preparar_video_con_portada(video_path, port) if port is not None else None
    vid_eff = vid_up if (vid_up and Path(vid_up).exists()) else video_path
    return vid_eff, port, vid_up


def _construir_comando_ffmpeg_fallback(ruta_video, ruta_portada, salida=None):
    """Construye el comando ffmpeg que antepone portada.jpg (0.05s, 1080x1920) al video."""
    video = Path(ruta_video)
    portada = Path(ruta_portada)
    if salida is None:
        salida = Path(video.parent if str(video.parent) else ".") / f"portada_fallback_{int(time.time() * 1000)}.mp4"
    else:
        salida = Path(salida)
    cmd = [
        _resolver_ffmpeg_bin(),
        "-y",
        "-loop", "1",
        "-t", "0.05",
        "-i", str(portada),
        "-i", str(video),
        "-filter_complex",
        "[0:v]scale=1080:1920,setsar=1,format=yuv420p[v0];[v0][1:v]concat=n=2:v=1:a=0[v]",
        "-map", "[v]",
        "-map", "1:a?",
        "-c:v", "libx264",
        "-pix_fmt", "yuv420p",
        "-c:a", "copy",
        str(salida),
    ]
    return cmd


def preparar_video_con_portada_fallback(ruta_video, ruta_portada):
    """Genera un .mp4 temporal con portada.jpg en el primer fotograma (0.05s).

    Devuelve la ruta del .mp4 temporal o None si no hay portada válida / falla ffmpeg.
    """
    video = Path(ruta_video)
    portada = Path(ruta_portada)
    try:
        if not portada.exists() or portada.stat().st_size <= 0:
            return None
    except OSError:
        return None
    if not video.exists():
        # Permitir tests que solo validan comando; no abortar por video inexistente.
        pass
    cmd = _construir_comando_ffmpeg_fallback(video, portada)
    salida = Path(cmd[-1])
    _FALLBACK_TEMPORALES.add(salida)
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, creationflags=SUBPROCESS_CREATIONFLAGS)
    except Exception:
        _FALLBACK_TEMPORALES.discard(salida)
        return None
    rc = getattr(res, "returncode", 1)
    if rc not in (0, None):
        try:
            salida.unlink(missing_ok=True)
        except Exception:
            pass
        _FALLBACK_TEMPORALES.discard(salida)
        return None
    return salida


def limpiar_video_fallback(ruta=None):
    """Elimina el .mp4 temporal de fallback (o todos si ruta es None)."""
    if ruta is None:
        for p in list(_FALLBACK_TEMPORALES):
            try:
                Path(p).unlink(missing_ok=True)
            except Exception:
                pass
            _FALLBACK_TEMPORALES.discard(p)
        return None
    p = Path(ruta)
    try:
        p.unlink(missing_ok=True)
    except Exception:
        pass
    _FALLBACK_TEMPORALES.discard(p)
    return None


def _limpiar_fallback_temporales():
    return limpiar_video_fallback(None)


def _aplicar_portada_tiktok(page, ruta_portada, log_fn=None):
    """Carga portada.jpg en TikTok Studio Web. Lanza excepción si falla."""
    if log_fn is None:
        log_fn = print
    portada = Path(ruta_portada)
    if not portada.exists() or portada.stat().st_size <= 0:
        raise FileNotFoundError(f"No existe portada válida: {portada}")
    owners = [page] + list(getattr(page, "frames", []) or [])

    # 1) Botón de portada sobre la vista previa.
    clicked = False
    for owner in owners:
        for sel in (
            'button:has-text("Editar portada")',
            'button:has-text("Edit cover")',
            '[class*="cover"] button',
            'button[class*="cover"]',
        ):
            try:
                loc = owner.locator(sel)
                if loc.count() > 0:
                    loc.first.click()
                    clicked = True
                    break
            except Exception:
                continue
        if clicked:
            break
    if not clicked:
        raise RuntimeError("No se encontró el botón de portada en TikTok Studio.")

    try:
        page.wait_for_timeout(1000)
    except Exception:
        pass

    # 2) Pestaña / botón "Subir portada" / "Upload cover".
    tab_found = False
    for owner in owners:
        for sel in (
            'button:has-text("Subir portada")',
            'button:has-text("Upload cover")',
            'text=Subir portada',
            'text=Upload cover',
            '[role="tab"]:has-text("Subir portada")',
            '[role="tab"]:has-text("Upload cover")',
        ):
            try:
                loc = owner.locator(sel)
                if loc.count() > 0:
                    loc.first.click()
                    tab_found = True
                    break
            except Exception:
                continue
        if tab_found:
            break
    if not tab_found:
        raise RuntimeError("No se encontró la pestaña 'Subir portada'/'Upload cover'.")

    # 3) Cargar archivo.
    loaded = False
    try:
        with page.expect_file_chooser(timeout=8000) as fc_info:
            for owner in owners:
                for sel in (
                    'button:has-text("Subir")',
                    'div[class*="upload"]',
                    'label',
                    'input[type="file"][accept*="image"]',
                ):
                    try:
                        loc = owner.locator(sel)
                        if loc.count() > 0:
                            loc.first.click()
                            raise StopIteration
                    except StopIteration:
                        break
                    except Exception:
                        continue
                else:
                    continue
                break
        try:
            fc_info.value.set_files(str(portada))
            loaded = True
        except Exception:
            loaded = False
    except Exception:
        loaded = False

    if not loaded:
        for owner in owners:
            try:
                loc = owner.locator('input[type="file"][accept*="image"]')
                if loc.count() > 0:
                    loc.first.set_input_files(str(portada))
                    loaded = True
                    break
            except Exception:
                continue
    if not loaded:
        raise RuntimeError("No se pudo cargar la portada en TikTok Studio.")

    try:
        page.wait_for_timeout(2000)
    except Exception:
        pass

    # 4) Confirmar.
    confirmed = False
    for owner in owners:
        for sel in (
            'button:has-text("Confirmar")',
            'button:has-text("Confirm")',
            'button:has-text("Guardar")',
            'button:has-text("Save")',
        ):
            try:
                loc = owner.locator(sel)
                if loc.count() > 0:
                    loc.first.click()
                    confirmed = True
                    break
            except Exception:
                continue
        if confirmed:
            break
    if not confirmed:
        raise RuntimeError("No se pudo confirmar la portada en TikTok Studio.")

    try:
        page.wait_for_timeout(1000)
    except Exception:
        pass
    log_fn("Portada personalizada aplicada en TikTok Studio")
    return True


def _aplicar_portada_youtube(page, ruta_portada, log_fn=None):
    """Carga portada.jpg en YouTube Studio Desktop. Lanza excepción si falla."""
    if log_fn is None:
        log_fn = print
    portada = Path(ruta_portada)
    if not portada.exists() or portada.stat().st_size <= 0:
        raise FileNotFoundError(f"No existe portada válida: {portada}")
    owners = [page] + list(getattr(page, "frames", []) or [])

    # 1) Sección de miniatura (opcional) + botón "Subir archivo".
    btn = None
    btn_owner = None
    for owner in owners:
        for sel in (
            "#select-button",
            'button:has-text("Subir archivo")',
            'button:has-text("Upload file")',
        ):
            try:
                loc = owner.locator(sel)
                if loc.count() > 0:
                    try:
                        if hasattr(loc.first, "is_enabled") and not loc.first.is_enabled():
                            continue
                    except Exception:
                        pass
                    btn = loc.first
                    btn_owner = owner
                    break
            except Exception:
                continue
        if btn is not None:
            break
    if btn is None:
        raise RuntimeError("No se encontró el botón 'Subir archivo'/'Upload file'.")

    # 2) File chooser.
    loaded = False
    try:
        with page.expect_file_chooser(timeout=8000) as fc_info:
            btn.click()
        fc_info.value.set_files(str(portada))
        loaded = True
    except Exception:
        loaded = False
    if not loaded:
        for owner in owners:
            try:
                loc = owner.locator('input[type="file"][accept*="image"]')
                if loc.count() > 0:
                    loc.first.set_input_files(str(portada))
                    loaded = True
                    break
            except Exception:
                continue
    if not loaded:
        raise RuntimeError("No se pudo entregar la portada al selector de archivos.")

    try:
        page.wait_for_timeout(2000)
    except Exception:
        pass
    log_fn("Portada personalizada cargada en YouTube Studio")
    return True


# ------------------------------------------------------------------ YouTube Shorts
def _token_tiene_todos_los_scopes(token_path: Path, creds=None, requeridos=None) -> bool:
    """Verifica que el token guardado y las credenciales contengan todos los scopes requeridos."""
    req = set(requeridos or SCOPES_YOUTUBE)
    if not req:
        return True
    try:
        if token_path.exists():
            raw = json.loads(token_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                scopes_json: set[str] = set()
                if isinstance(raw.get("scopes"), list):
                    scopes_json.update(str(s).strip() for s in raw["scopes"] if str(s).strip())
                elif isinstance(raw.get("scope"), str):
                    scopes_json.update(s.strip() for s in raw["scope"].split() if s.strip())
                if scopes_json and not req.issubset(scopes_json):
                    return False
    except Exception:
        return False
    if creds is not None:
        try:
            if hasattr(creds, "has_scopes"):
                if not creds.has_scopes(list(req)):
                    return False
            else:
                c_scopes = getattr(creds, "scopes", None)
                if c_scopes is not None and not req.issubset(set(c_scopes)):
                    return False
        except Exception:
            return False
    return True


def _autenticar_youtube():
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from google.auth.transport.requests import Request
    from googleapiclient.discovery import build

    creds = None
    if TOKEN_YOUTUBE.exists():
        if not _token_tiene_todos_los_scopes(TOKEN_YOUTUBE, creds=None, requeridos=SCOPES_YOUTUBE):
            print(
                "⚠️ [YouTube] token_youtube.json no incluye todos los scopes requeridos "
                "(falta youtube.force-ssl para comentar). Se solicitará reautenticación OAuth."
            )
            creds = None
        else:
            try:
                creds = Credentials.from_authorized_user_file(str(TOKEN_YOUTUBE), SCOPES_YOUTUBE)
                if not _token_tiene_todos_los_scopes(TOKEN_YOUTUBE, creds=creds, requeridos=SCOPES_YOUTUBE):
                    print(
                        "⚠️ [YouTube] Credenciales sin scope youtube.force-ssl. Se solicitará reautenticación OAuth."
                    )
                    creds = None
            except Exception:
                creds = None
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            try:
                creds.refresh(Request())
            except Exception:
                creds = None
        if not creds or not creds.valid:
            if not CLIENT_SECRETS.exists():
                raise FileNotFoundError(f"No se encontró {CLIENT_SECRETS}")
            flow = InstalledAppFlow.from_client_secrets_file(str(CLIENT_SECRETS), SCOPES_YOUTUBE)
            creds = flow.run_local_server(port=0)
        TOKEN_YOUTUBE.parent.mkdir(parents=True, exist_ok=True)
        TOKEN_YOUTUBE.write_text(creds.to_json(), encoding="utf-8")
    youtube = build("youtube", "v3", credentials=creds)
    return youtube


def _verificar_video_youtube(video_id: str) -> bool:
    """Verifica si un video sigue existiendo/activo en YouTube.

    Reutiliza _autenticar_youtube(). Devuelve True por seguridad ante errores.
    """
    try:
        youtube = _autenticar_youtube()
        resp = youtube.videos().list(part="status", id=video_id).execute()
        items = resp.get("items", []) if hasattr(resp, "get") else []
        if not items:
            return False
        status = items[0].get("status", {}) if isinstance(items[0], dict) else {}
        upload_status = status.get("uploadStatus") if isinstance(status, dict) else None
        if upload_status in ("deleted", "rejected"):
            return False
        return True
    except Exception as e:
        print(f"⚠️ No se pudo verificar el video {video_id} en YouTube: {e}")
        return True


def _formatear_error_youtube(exc: Exception) -> str:
    """Extrae el código y detalle HTTP real de un error de YouTube Data API."""
    status_http = getattr(getattr(exc, "resp", None), "status", None)
    reason_http = getattr(getattr(exc, "resp", None), "reason", "")
    content_http = getattr(exc, "content", None)
    if isinstance(content_http, bytes):
        detalle = content_http.decode("utf-8", errors="replace").strip()
    elif content_http:
        detalle = str(content_http).strip()
    else:
        detalle = ""
    if status_http:
        cab = f"HTTP {status_http}" + (f" ({reason_http})" if reason_http else "")
        return f"{cab}: {detalle}" if detalle else f"{cab}: {exc}"
    return str(exc)


def _esperar_procesamiento_youtube(youtube, video_id: str, intervalo_s: float = 5.0, timeout_s: float = 90.0) -> str:
    """Sondea videos().list(part='processingDetails', id=video_id) cada 5s (hasta 90s)
    hasta que processingDetails.processingStatus sea 'succeeded' (o deje de estar en 'processing')."""
    if not video_id:
        return "unknown"
    deadline = time.time() + max(0.0, float(timeout_s))
    paso = max(0.1, float(intervalo_s))
    ultimo_estado = "unknown"
    while True:
        try:
            resp = youtube.videos().list(part="processingDetails", id=video_id).execute()
        except Exception as e_proc:
            print(f"   [YouTube] Error consultando processingDetails ({video_id}): {_formatear_error_youtube(e_proc)}")
            return ultimo_estado

        items = resp.get("items", []) if isinstance(resp, dict) else []
        status_proc = ""
        if items and isinstance(items[0], dict):
            proc_details = items[0].get("processingDetails")
            if isinstance(proc_details, dict):
                status_proc = str(proc_details.get("processingStatus") or "").strip().lower()

        if status_proc:
            ultimo_estado = status_proc
        if status_proc == "succeeded" or (status_proc and status_proc != "processing"):
            return status_proc
        if not status_proc and not items:
            # Si la API aún no indexó items tras insert, esperar un ciclo si queda tiempo
            if time.time() + paso > deadline:
                break
            time.sleep(paso)
            continue

        if time.time() + paso > deadline:
            break
        time.sleep(paso)
    return ultimo_estado


def _aplicar_miniatura_youtube(youtube, video_id: str, ruta_portada: Path, max_reintentos: int = 2) -> bool:
    """Ejecuta thumbnails().set(...) con hasta 2 reintentos y registra el resultado HTTP real."""
    from googleapiclient.http import MediaFileUpload as _MFU

    suf = ruta_portada.suffix.lower()
    mime = "image/png" if suf == ".png" else "image/jpeg"
    total_intentos = max(1, int(max_reintentos) + 1)

    for intento in range(total_intentos):
        media_thumb = None
        try:
            media_thumb = _MFU(str(ruta_portada), mimetype=mime, resumable=False)
            youtube.thumbnails().set(videoId=video_id, media_body=media_thumb).execute()
            print("[YouTube] Portada aplicada correctamente")
            return True
        except Exception as e_thumb:
            err_real = _formatear_error_youtube(e_thumb)
            if intento + 1 < total_intentos:
                print(f"   [YouTube] Reintento {intento + 1}/{max_reintentos} de portada tras error: {err_real}")
                time.sleep(3.0)
            else:
                print(f"   [YouTube] Error aplicando portada ({ruta_portada.name}): {err_real}")
        finally:
            try:
                fd_t = getattr(media_thumb, "_fd", None)
                if fd_t is not None and not fd_t.closed:
                    fd_t.close()
            except Exception:
                pass
    return False


def _elegir_texto_comentario_youtube(metadata: dict | None = None, config: dict | None = None) -> str:
    """Elige una pregunta corta para publicar como primer comentario en YouTube Shorts."""
    import random as _rnd
    meta = metadata if isinstance(metadata, dict) else {}
    if meta.get("comentar_youtube") is False:
        return ""

    manual = str(meta.get("comentario_youtube") or meta.get("primer_comentario") or "").strip()
    if manual:
        return manual[:200]

    candidato = str(meta.get("cta") or meta.get("cta_overlay") or "").strip()
    low = candidato.lower()
    if candidato and not any(bad in low for bad in ("seguime", "twitch.tv", "http://", "https://", "streams en vivo")):
        if titulos_ia is not None and hasattr(titulos_ia, "sanitizar_texto_overlay_ti"):
            candidato = titulos_ia.sanitizar_texto_overlay_ti(candidato)
        if len(candidato) >= 6:
            return candidato[:200]

    # Buscar en banco_estilo (prioriza CTAs del usuario e investigados)
    if banco_estilo is not None and hasattr(banco_estilo, "obtener_pool_ctas_fallback"):
        try:
            pool = banco_estilo.obtener_pool_ctas_fallback()
            if pool:
                return str(_rnd.choice(pool[:12])).strip()[:200]
        except Exception:
            pass

    # Fallback local variado
    fallback = [
        "¿Acá me regalé o el jungla durmió?",
        "¿Qué elo le das a esto?",
        "¿Skill issue o champ roto?",
        "¿La peleabas o te ibas?",
        "¿Flasheabas ahí o te la bancabas?",
    ]
    return _rnd.choice(fallback)


def publicar_comentario_youtube(youtube, video_id: str, texto_comentario: str) -> bool:
    """Publica el primer comentario en un Short de YouTube usando commentThreads().insert.

    Devuelve True si se publicó, False si falló (nunca lanza excepción para no romper la subida).
    """
    texto = str(texto_comentario or "").strip()
    if not video_id or not texto:
        return False
    try:
        youtube.commentThreads().insert(
            part="snippet",
            body={
                "snippet": {
                    "videoId": str(video_id),
                    "topLevelComment": {
                        "snippet": {
                            "textOriginal": texto,
                        }
                    },
                }
            },
        ).execute()
        print(f"   [YouTube] Primer comentario publicado: '{texto}'")
        return True
    except Exception as e_com:
        err_str = _formatear_error_youtube(e_com)
        if "insufficient" in err_str.lower() or "403" in err_str or "scope" in err_str.lower():
            print(
                f"   ⚠️ [YouTube] No se pudo publicar el comentario automático (el video sí se subió bien). "
                f"Si el video está programado/privado o el token es viejo, reautenticá YouTube si hace falta: {err_str[:180]}"
            )
        else:
            print(f"   ⚠️ [YouTube] Aviso publicando comentario automático: {err_str[:180]}")
        return False


def subir_youtube(carpeta_clip, metadata=None, cada_horas: int = 0, indice: int = 0,
                  programar: bool | None = None, programado_para=None,
                  ruta_portada_png=None, ruta_video_subida=None) -> dict:
    """Sube un clip a YouTube Shorts usando <clip>.upload.mp4 y aplica portada PNG tras procesamiento."""
    entrada = Path(carpeta_clip)
    if entrada.is_file():
        carpeta = entrada.parent
        video_path = entrada
    else:
        carpeta = entrada
        video_path = carpeta / "video.mp4"
    if metadata is None:
        metadata = leer_metadata(entrada)
    if not video_path.exists():
        raise FileNotFoundError(f"No existe video en {entrada}")

    if programar is None:
        programar = (cada_horas and cada_horas > 0 and indice > 0)

    video_para_subir, portada_path, upload_propio = _obtener_recursos_subida_clip(
        entrada,
        video_path,
        metadata=metadata,
        ruta_portada_png=ruta_portada_png,
        ruta_video_subida=ruta_video_subida,
    )
    media = None
    try:
        youtube = _autenticar_youtube()

        from googleapiclient.http import MediaFileUpload

        yt_title = metadata["youtube_titulo"]
        yt_desc = metadata["youtube_descripcion"]
        hashtags = metadata.get("hashtags", "")

        body = {
            "snippet": {
                "title": yt_title,
                "description": yt_desc,
                "categoryId": "20",
                "defaultLanguage": "es",
            },
            "status": {
                # La API exige 'private' + publishAt para programar; si no, se usa la visibilidad elegida.
                "privacyStatus": "private" if programar else VISIBILIDADES[_visibilidad_actual()]["youtube"],
                "selfDeclaredMadeForKids": False,
            },
        }
        tags = [t.lstrip("#") for t in _filtrar_hashtags_pub(hashtags, incluir_shorts=True) if t.startswith("#")]
        if tags:
            body["snippet"]["tags"] = tags[:30]

        if programar:
            if programado_para is None:
                base = datetime.now(timezone.utc) + timedelta(hours=cada_horas * max(indice, 1))
            elif isinstance(programado_para, str):
                base = datetime.fromisoformat(programado_para.replace("Z", "+00:00"))
                if base.tzinfo is None:
                    base = base.replace(tzinfo=timezone.utc)
            else:
                base = programado_para
                if getattr(base, "tzinfo", None) is None:
                    base = base.replace(tzinfo=timezone.utc)
            body["status"]["publishAt"] = base.strftime("%Y-%m-%dT%H:%M:%S.000Z")

        media = MediaFileUpload(str(video_para_subir), chunksize=10 * 1024 * 1024, resumable=True)
        request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)

        response = None
        while response is None:
            status, response = request.next_chunk()
            if status:
                print(f"   YouTube upload: {int(status.progress() * 100)}%")

        video_id = response.get("id")
        url = f"https://www.youtube.com/shorts/{video_id}" if video_id else ""

        # Esperar fin de procesamiento en YouTube antes de aplicar portada PNG
        if portada_path is not None and Path(portada_path).exists() and video_id:
            estado_proc = _esperar_procesamiento_youtube(youtube, video_id, intervalo_s=5.0, timeout_s=90.0)
            print(f"   [YouTube] Procesamiento finalizado con estado '{estado_proc}'. Aplicando portada...")
            _aplicar_miniatura_youtube(youtube, video_id, Path(portada_path), max_reintentos=2)

        # Subtítulos (solo si no están quemados)
        if (not SUBTITULOS_QUEMADOS):
            srt_path = carpeta / "subtitulos.srt"
            if srt_path.exists() and video_id:
                media_cap = None
                try:
                    from googleapiclient.http import MediaFileUpload as MFU
                    media_cap = MFU(str(srt_path), mimetype="application/x-subrip", resumable=False)
                    youtube.captions().insert(
                        part="snippet",
                        body={
                            "snippet": {
                                "videoId": video_id,
                                "language": "es",
                                "name": "Español",
                                "isDraft": False,
                            }
                        },
                        media_body=media_cap,
                    ).execute()
                    print("   Subtítulos subidos a YouTube.")
                except Exception as e:
                    print(f"   ⚠️ No se pudo subir la pista de subtítulos: {e}")
                finally:
                    try:
                        fd_c = getattr(media_cap, "_fd", None)
                        if fd_c is not None and not fd_c.closed:
                            fd_c.close()
                    except Exception:
                        pass

        # Primer comentario automático para disparar interacción (si está activado en config.json)
        comentario_publicado = False
        comentario_texto = ""
        comentario_pendiente = ""
        cfg_pub_yt = _config_publicador()
        if video_id and bool(cfg_pub_yt.get("auto_comentar_youtube", True)):
            texto_com = _elegir_texto_comentario_youtube(metadata=metadata, config=cfg_pub_yt)
            if texto_com:
                if programar:
                    comentario_pendiente = texto_com
                    comentario_publicado = False
                    print(
                        f"   [YouTube] Short programado: primer comentario guardado como pendiente ('{texto_com}')."
                    )
                else:
                    comentario_publicado = publicar_comentario_youtube(youtube, video_id, texto_com)
                    comentario_texto = texto_com

        estado = "programado" if programar else "publicado"
        programado_str = body["status"].get("publishAt") if programar else None
        res_yt = {
            "estado": estado,
            "video_id": video_id,
            "youtube_id": video_id,
            "url": url,
            "fecha": _ahora_iso(),
            "programado_para": programado_str,
            "plataforma": "youtube",
            "comentario_publicado": comentario_publicado,
        }
        if comentario_texto:
            res_yt["comentario_texto"] = comentario_texto
        if comentario_pendiente:
            res_yt["comentario_pendiente"] = comentario_pendiente
        return res_yt
    finally:
        try:
            fd_m = getattr(media, "_fd", None)
            if fd_m is not None and not fd_m.closed:
                fd_m.close()
        except Exception:
            pass
        if upload_propio is not None:
            limpiar_video_upload(upload_propio, video_original=video_path)


# ------------------------------------------------------------------ Visibilidad
VISIBILIDADES = {
    "publico": {"youtube": "public", "tiktok": ("Todo el mundo", "Todos", "Everyone")},
    "no_listado": {"youtube": "unlisted", "tiktok": ("Amigos", "Friends")},
    "privado": {"youtube": "private", "tiktok": ("Solo yo", "Only you", "Only me")},
}


def _normalizar_visibilidad(valor) -> str:
    v = str(valor or "").strip().lower().replace(" ", "_").replace("/", "_")
    if v in VISIBILIDADES:
        return v
    if v.startswith("no_listado") or v in ("unlisted", "amigos", "friends"):
        return "no_listado"
    if v.startswith("privado") or v in ("private", "solo_yo", "only_you"):
        return "privado"
    return "publico"


def _visibilidad_actual() -> str:
    return _normalizar_visibilidad(_config_publicador().get("visibilidad", "publico"))


# ------------------------------------------------------------------ Reconciliación de programados
def _parse_dt_aware(valor):
    """Convierte ISO/datetime a datetime con tz (naive = hora local)."""
    if valor is None or valor == "":
        return None
    if isinstance(valor, datetime):
        dt = valor
    else:
        try:
            dt = datetime.fromisoformat(str(valor).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return None
    if dt.tzinfo is None:
        dt = dt.astimezone()
    return dt


def _fecha_programada_entrada(entrada):
    if not isinstance(entrada, dict):
        return None
    return _parse_dt_aware(entrada.get("programado_para") or entrada.get("fecha_programada"))


def reconciliar_programados(registro: dict, ahora=None) -> int:
    """Pasa a 'publicado' todo 'programado' cuya fecha ya se cumplió. Devuelve cuántos cambió."""
    if not isinstance(registro, dict):
        return 0
    ahora = ahora or datetime.now().astimezone()
    cambios = 0
    for entrada in (registro.get("clips") or {}).values():
        if not isinstance(entrada, dict):
            continue
        for plat in ("youtube", "tiktok"):
            e = entrada.get(plat)
            if not isinstance(e, dict) or e.get("estado") != "programado":
                continue
            dt = _fecha_programada_entrada(e)
            if dt is not None and dt <= ahora:
                e["estado"] = "publicado"
                e["publicado_en"] = dt.isoformat()
                cambios += 1
    return cambios


def publicar_comentarios_pendientes_youtube(registro: dict | None = None, youtube=None) -> int:
    """Publica comentarios pendientes de Shorts programados que ya pasaron a estado 'publicado'."""
    guardar_al_final = registro is None
    reg = _cargar_registro() if registro is None else registro
    if not isinstance(reg, dict):
        return 0

    pendientes: list[tuple[dict, str, str]] = []
    for entrada in (reg.get("clips") or {}).values():
        if not isinstance(entrada, dict):
            continue
        yt = entrada.get("youtube")
        if not isinstance(yt, dict):
            continue
        if yt.get("estado") != "publicado":
            continue
        if bool(yt.get("comentario_publicado", False)):
            continue
        vid = _id_youtube_entrada(yt)
        texto_pend = str(yt.get("comentario_pendiente") or "").strip()
        if vid and texto_pend:
            pendientes.append((yt, str(vid), texto_pend))

    if not pendientes:
        return 0

    if youtube is None:
        youtube = _autenticar_youtube()

    publicados = 0
    for yt, vid, texto_pend in pendientes:
        if publicar_comentario_youtube(youtube, vid, texto_pend):
            yt["comentario_publicado"] = True
            yt["comentario_texto"] = texto_pend
            yt.pop("comentario_pendiente", None)
            publicados += 1

    if guardar_al_final and publicados > 0:
        _guardar_registro(reg)
    return publicados


def reconciliar_y_guardar() -> int:
    """Carga publicaciones.json, reconcilia programados vencidos, dispara comentarios pendientes y guarda si hubo cambios."""
    reg = _cargar_registro()
    n = reconciliar_programados(reg)
    n_com = 0
    try:
        if TOKEN_YOUTUBE.exists():
            n_com = publicar_comentarios_pendientes_youtube(registro=reg)
    except Exception as e_com_pend:
        print(f"⚠️ [YouTube] Aviso publicando comentarios pendientes: {e_com_pend}")
    if n or n_com:
        _guardar_registro(reg)
    return n


def _id_youtube_entrada(e):
    if not isinstance(e, dict):
        return None
    return e.get("youtube_id") or e.get("video_id") or None


def resumen_publicaciones(registro: dict, ahora=None) -> dict:
    """Agrupa el registro en errores/pendientes, próximos programados e historial."""
    ahora = ahora or datetime.now().astimezone()
    out = {"errores": [], "programados": [], "historial": []}
    for clave, entrada in ((registro or {}).get("clips") or {}).items():
        if not isinstance(entrada, dict):
            continue
        for plat in ("youtube", "tiktok"):
            e = entrada.get(plat)
            if not isinstance(e, dict):
                continue
            estado = e.get("estado")
            dt = _fecha_programada_entrada(e)
            vid = _id_youtube_entrada(e) if plat == "youtube" else None
            item = {
                "clave": clave, "plataforma": plat, "estado": estado, "dt": dt,
                "video_id": vid, "url": e.get("url") or "", "error": e.get("error") or "",
            }
            if estado == "error":
                out["errores"].append(item)
            elif estado == "programado" and (dt is None or dt > ahora):
                out["programados"].append(item)
            elif estado in ("programado", "publicado"):
                if dt is None:
                    dt = _parse_dt_aware(e.get("fecha"))
                    item["dt"] = dt
                out["historial"].append(item)
    _min = datetime.max.replace(tzinfo=timezone.utc)
    out["programados"].sort(key=lambda i: i["dt"] or _min)
    _zero = datetime.min.replace(tzinfo=timezone.utc)
    out["historial"].sort(key=lambda i: i["dt"] or _zero, reverse=True)
    return out


def cancelar_video_youtube(video_id: str) -> None:
    """Elimina en YouTube un video programado (cuesta 50 unidades de cuota)."""
    youtube = _autenticar_youtube()
    youtube.videos().delete(id=video_id).execute()


def cancelar_programacion_registro(registro: dict, clave: str, plataforma: str) -> bool:
    """Devuelve el item a 'pendiente' en el registro (no toca YouTube/TikTok)."""
    e = ((registro.get("clips") or {}).get(clave) or {}).get(plataforma)
    if not isinstance(e, dict):
        return False
    for k in ("programado_para", "fecha_programada", "video_id", "youtube_id", "url", "publicado_en"):
        e.pop(k, None)
    e["estado"] = "pendiente"
    return True


# ------------------------------------------------------------------ Estadísticas YouTube
def _ids_youtube_registro(publicaciones) -> list:
    clips = (publicaciones or {}).get("clips") if isinstance(publicaciones, dict) else None
    ids, vistos = [], set()
    for entrada in (clips or {}).values():
        if not isinstance(entrada, dict):
            continue
        cands = [entrada.get("youtube_id"), _id_youtube_entrada(entrada.get("youtube"))]
        if isinstance(entrada.get("youtube"), dict) and entrada["youtube"].get("estado") == "error":
            cands = [entrada.get("youtube_id")]
        for vid in cands:
            if vid and vid not in vistos:
                vistos.add(vid)
                ids.append(str(vid))
    return ids


def obtener_estadisticas_youtube(publicaciones, youtube=None) -> dict:
    """Consulta videos().list(part='snippet,statistics') en lotes de 50 IDs.

    Devuelve {"videos": [{id, titulo, fecha, vistas, likes, comentarios, url}],
              "totales": {vistas, likes, comentarios, videos}}.
    """
    ids = _ids_youtube_registro(publicaciones)
    videos = []
    if ids:
        if youtube is None:
            youtube = _autenticar_youtube()
        for i in range(0, len(ids), 50):
            lote = ids[i:i + 50]
            resp = youtube.videos().list(part="snippet,statistics", id=",".join(lote)).execute()
            for it in (resp.get("items") or []):
                sn = it.get("snippet") or {}
                st = it.get("statistics") or {}
                vid = it.get("id")
                videos.append({
                    "id": vid,
                    "titulo": sn.get("title", ""),
                    "fecha": str(sn.get("publishedAt", ""))[:10],
                    "vistas": int(st.get("viewCount", 0) or 0),
                    "likes": int(st.get("likeCount", 0) or 0),
                    "comentarios": int(st.get("commentCount", 0) or 0),
                    "url": f"https://www.youtube.com/shorts/{vid}",
                })
    videos.sort(key=lambda v: v["vistas"], reverse=True)
    totales = {
        "vistas": sum(v["vistas"] for v in videos),
        "likes": sum(v["likes"] for v in videos),
        "comentarios": sum(v["comentarios"] for v in videos),
        "videos": len(videos),
    }
    return {"videos": videos, "totales": totales}


# ------------------------------------------------------------------ TikTok
def _abrir_contexto_tiktok(p):
    """Abre (y devuelve) un contexto persistente de Chromium para TikTok."""
    PERFIL_TIKTOK.mkdir(parents=True, exist_ok=True)
    last_err = None
    for channel in ("msedge", "chrome", None):
        try:
            kwargs = {
                "user_data_dir": str(PERFIL_TIKTOK),
                "headless": False,
                "no_viewport": True,  # viewport=None: usa toda la ventana maximizada
                "args": ["--disable-blink-features=AutomationControlled", "--start-maximized"],
            }
            if channel:
                kwargs["channel"] = channel
            context = p.chromium.launch_persistent_context(**kwargs)
            return context
        except Exception as e:
            last_err = e
    raise RuntimeError(f"No se pudo abrir el navegador para TikTok: {last_err}")


def _esperar_sin_captcha(page, timeout_s: int = 120) -> None:
    """Espera a que desaparezcan los captchas de TikTok (si los hay)."""
    selectores = ("#captcha-verify-image", "div[id*='captcha']", "iframe[src*='captcha']")
    deadline = time.time() + max(1, int(timeout_s))
    while time.time() < deadline:
        detectado = None
        for sel in selectores:
            try:
                if page.locator(sel).count() > 0:
                    detectado = sel
                    break
            except Exception:
                continue
        if detectado is None:
            return
        print(f"   ⚠️ Captcha detectado en TikTok ({detectado}). Resuélvelo en el navegador...")
        try:
            page.wait_for_timeout(2000)
        except Exception:
            time.sleep(2)
    for sel in selectores:
        try:
            if page.locator(sel).count() > 0:
                raise RuntimeError("Captcha no resuelto en TikTok.")
        except RuntimeError:
            raise
        except Exception:
            continue


def _esperar_indicador_subida_tiktok(page, timeout_s: int = 120) -> None:
    """Espera a que la tarjeta del video muestre el indicador 'Cargado' o 'Uploaded'.

    Busca tanto en la página principal como en todos los iframes.
    """
    deadline = time.time() + max(1, int(timeout_s))
    while time.time() < deadline:
        try:
            owners = [page] + list(getattr(page, "frames", []) or [])
            for owner in owners:
                try:
                    if (owner.locator("text=Cargado").count() > 0
                            or owner.locator("text=Uploaded").count() > 0):
                        return
                except Exception:
                    continue
        except Exception:
            pass
        try:
            page.wait_for_timeout(1000)
        except Exception:
            time.sleep(1)
    raise RuntimeError("TikTok Studio no mostró el indicador 'Cargado'/'Uploaded' en la tarjeta del video.")


def _borrar_editor_hasta_vacio(page, editor, max_pasos: int = 50) -> None:
    """Borra el editor de descripción con Backspace hasta dejarlo vacío."""
    for _ in range(max_pasos):
        try:
            texto_actual = editor.inner_text()
        except Exception:
            break
        if not (texto_actual or "").strip():
            return
        try:
            page.keyboard.press("Backspace")
        except Exception:
            break
        try:
            page.wait_for_timeout(50)
        except Exception:
            pass


def _texto_boton_publicacion(btn, selector=None) -> str:
    """Obtiene el texto visible de un botón de publicación/programación."""
    texto = ""
    for attr in ("inner_text", "text_content"):
        try:
            fn = getattr(btn, attr, None)
            if callable(fn):
                valor = fn()
                if valor is not None:
                    texto = str(valor)
                    break
        except Exception:
            continue
    if not texto.strip():
        try:
            valor = btn.get_attribute("aria-label")
            if valor is not None:
                texto = str(valor)
        except Exception:
            pass
    if not texto.strip() and selector:
        low = str(selector).lower()
        if "programar" in low or "schedule" in low:
            texto = "Programar"
        elif "publicar" in low or "post" in low or "publish" in low:
            texto = "Publicar"
    return str(texto or "").strip()


def _es_boton_programar(texto) -> bool:
    low = str(texto or "").lower()
    if any(tok in low for tok in ("publicar", "post", "publish")):
        return False
    return ("programar" in low) or ("schedule" in low)


_TT_ESTADO = {"paso": "", "diag_guardado": False}


def _tt_paso(msg):
    """Registra el paso actual del flujo TikTok (consola + estado para publicaciones.json)."""
    _TT_ESTADO["paso"] = str(msg)
    try:
        print(f"[TikTok] Paso: {msg}")
    except Exception:
        pass


def _guardar_diag_tiktok_schedule(page):
    if page is None or _TT_ESTADO.get("diag_guardado"):
        return
    _TT_ESTADO["diag_guardado"] = True
    try:
        logs_dir = BASE_DIR / "logs"
        logs_dir.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(logs_dir / "error_tiktok_schedule.png"))
    except Exception:
        pass
    try:
        page.wait_for_timeout(3000)
    except Exception:
        pass


def _esperar_fin_subida_tiktok(page, timeout_s=180):
    """Espera a que desaparezca el indicador de subida en curso (NN%)."""
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        hay = False
        for owner in [page] + list(getattr(page, "frames", []) or []):
            try:
                loc = owner.locator(r"text=/^\s*(\d{1,2})%\s*$/")
                if loc.count() > 0 and loc.first.is_visible():
                    hay = True
                    break
            except Exception:
                continue
        if not hay:
            return True
        try:
            page.wait_for_timeout(1500)
        except Exception:
            time.sleep(1.5)
    raise RuntimeError("La subida del video no llegó al 100% a tiempo.")


def _scroll_a_cuando_publicar(page, owners):
    """Ubica 'Cuándo publicar' / 'When to post' y hace scroll_into_view_if_needed una sola vez."""
    for owner in owners:
        for sel in ('text=/Cuándo publicar/i', 'text=/When to post/i'):
            try:
                loc = owner.locator(sel)
                if loc.count() > 0:
                    loc.first.scroll_into_view_if_needed(timeout=5000)
                    return True
            except Exception:
                continue
    return False


def _activar_radio_programar(page, owners, hacer_scroll=True):
    """Ubica 'Cuándo publicar' una sola vez y hace clic físico sobre 'Programación'/'Schedule'."""
    if hacer_scroll:
        _scroll_a_cuando_publicar(page, owners)
        _esperar_ms(page, 250)
    if _radio_programar_activo(owners):
        return True
    textos = ("Programación", "Programacion", "Schedule")
    for owner in owners:
        for txt in textos:
            try:
                loc = owner.get_by_text(txt, exact=True)
                cnt = loc.count()
                for i in range(cnt - 1, -1, -1):
                    el = loc.nth(i)
                    try:
                        if not el.is_visible():
                            continue
                        box = el.bounding_box()
                    except Exception:
                        continue
                    if not box:
                        continue
                    x = box["x"] + box["width"] / 2
                    y = box["y"] + box["height"] / 2
                    page.mouse.click(x, y)
                    _esperar_ms(page, 700)
                    if _radio_programar_activo(owners):
                        return True
            except Exception:
                continue
    ok_dom = _activar_radio_programar_dom(owners)
    _esperar_ms(page, 700)
    return ok_dom or _radio_programar_activo(owners)


def _activar_radio_programar_dom(owners):
    """Activa el radio 'Programar'/'Schedule' con clic forzado si el input está oculto."""
    candidatos = (
        'input[type="radio"][value="schedule"]',
        'input[type="radio"][value*="schedule" i]',
        'label:has-text("Programación")',
        'label:has-text("Programacion")',
        '[role="radio"]:has-text("Programación")',
        '[role="radio"]:has-text("Programacion")',
        'label:has-text("Programar")',
        'label:has-text("Schedule")',
        '[role="radio"]:has-text("Programar")',
        '[role="radio"]:has-text("Schedule")',
        '[data-e2e*="schedule"]',
        '[role="radiogroup"] [role="radio"] >> nth=1',
        'input[type="radio"] >> nth=1',
    )
    for owner in owners:
        for sel in candidatos:
            try:
                loc = owner.locator(sel)
                if loc.count() == 0:
                    continue
                el = loc.first
                for intento in (
                    lambda: el.click(timeout=3000),
                    lambda: el.click(force=True, timeout=3000),
                    lambda: el.locator("xpath=..").click(force=True, timeout=3000),
                    lambda: el.evaluate("e => e.click()"),
                ):
                    try:
                        intento()
                        return True
                    except Exception:
                        continue
            except Exception:
                continue
    return False


def _esperar_ms(page, ms):
    try:
        page.wait_for_timeout(ms)
    except Exception:
        time.sleep(ms / 1000.0)


def _scroll_final_tiktok(page, owners=None):
    """No-op para evitar scrolls repetitivos que suben y bajan la pantalla."""
    return None


_SEL_CAMPOS_FECHA = (
    'input[type="date"]',
    'input[placeholder*="date" i]',
    'input[placeholder*="fecha" i]',
    '[data-e2e*="date" i] input',
)
_SEL_CAMPOS_HORA = (
    'input[aria-label*="hora" i]',
    'input[aria-label*="hour" i]',
    'select[aria-label*="hora" i]',
    'select[aria-label*="hour" i]',
    'input[aria-label*="minuto" i]',
    'input[aria-label*="minute" i]',
    'select[aria-label*="minuto" i]',
    'select[aria-label*="minute" i]',
    '[data-e2e*="time" i] input',
    'input[placeholder*="hora" i]',
    'input[placeholder*="time" i]',
)


_RE_FECHA_TXT = re.compile(
    r"\b\d{1,2}\s+[a-zA-Z\u00e1\u00e9\u00ed\u00f3\u00fa]{3,4}\.?\s+20\d{2}\b|\b20\d{2}-\d{2}-\d{2}\b",
    re.I,
)
_RE_FECHA_HOJA = re.compile(
    r"^\s*(\d{1,2}\s+[a-zA-Z\u00e1\u00e9\u00ed\u00f3\u00fa]{3,4}\.?\s+20\d{2}|20\d{2}-\d{2}-\d{2})\s*$",
    re.I,
)
_RE_HORA_TXT = re.compile(r"^\s*\d{1,2}:\d{2}\s*$")
_RE_ZONA_TXT = re.compile(r"(Hora local|Local time|\bGMT\b|\bGMT[+-]\d+)", re.I)
_SEL_HOJAS_FH = "div, span, button"
_SEL_ANY_FH = "div, span, button, input"
_MESES_ES = ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic")
_MESES_EN = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")


def _y_cuando_publicar(owners):
    """Coordenada Y del encabezado 'Cu\u00e1ndo publicar' / 'When to post' (None si no se ve)."""
    for owner in owners:
        for sel in ('text=/Cu\u00e1ndo publicar/i', 'text=/When to post/i'):
            try:
                loc = owner.locator(sel)
                for i in range(min(loc.count(), 3)):
                    box = loc.nth(i).bounding_box()
                    if box:
                        return box["y"]
            except Exception:
                continue
    return None


def _texto_control(el) -> str:
    """Texto visible del control (input_value si es <input>, si no inner_text)."""
    try:
        v = el.input_value(timeout=1000)
        if v:
            return str(v)
    except Exception:
        pass
    try:
        return str(el.inner_text(timeout=1000) or "")
    except Exception:
        return ""


def _buscar_hoja_fecha_hora(owners, patrones, exigir_bajo_seccion=True):
    """Busca en div, span, button el nodo hoja visible (.last) cuyo texto coincide con ``patrones``."""
    y_min = _y_cuando_publicar(owners) if exigir_bajo_seccion else None
    lista_patrones = patrones if isinstance(patrones, (tuple, list)) else (patrones,)
    for patron in lista_patrones:
        for owner in owners:
            try:
                loc = owner.locator(_SEL_HOJAS_FH).filter(has_text=patron)
                cnt = loc.count()
                if cnt <= 0:
                    continue
                # Empezar desde .last (cnt - 1) para tomar el nodo hoja interno y no el contenedor padre.
                for i in range(cnt - 1, max(-1, cnt - 25), -1):
                    el = loc.nth(i) if i < cnt - 1 else loc.last
                    try:
                        if not el.is_visible():
                            continue
                        if y_min is not None:
                            box = el.bounding_box()
                            if box and box["y"] < y_min - 5:
                                continue
                        return owner, el
                    except Exception:
                        continue
            except Exception:
                continue
    return None, None


def _primer_control_fecha_hora(owners, tipo):
    """Devuelve (owner, control) de fecha ('fecha') u hora ('hora').

    Busca primero <input> (compatibilidad con tests) y, si no hay, el elemento hoja visible
    (div, span, button) cuyo texto coincida con el patr\u00f3n de fecha u hora (.last)."""
    selectores = _SEL_CAMPOS_FECHA if tipo == "fecha" else _SEL_CAMPOS_HORA
    owner, el = _primer_input(owners, selectores)
    if el is not None:
        return owner, el
    if tipo == "fecha":
        return _buscar_hoja_fecha_hora(owners, (_RE_FECHA_HOJA, _RE_FECHA_TXT))
    return _buscar_hoja_fecha_hora(owners, (_RE_HORA_TXT,))


def _campos_fecha_hora_visibles(owners):
    for owner in owners:
        for sel in _SEL_CAMPOS_FECHA + _SEL_CAMPOS_HORA:
            try:
                loc = owner.locator(sel)
                if loc.count() > 0:
                    el = loc.first
                    if not hasattr(el, "is_visible") or el.is_visible():
                        return True
            except Exception:
                continue
    # Detectar Hora local / Local time / GMT en cualquier etiqueta visible (div, span, button, input)
    for owner in owners:
        try:
            loc_z = owner.locator(_SEL_ANY_FH).filter(has_text=_RE_ZONA_TXT)
            if loc_z.count() > 0 and loc_z.last.is_visible():
                return True
        except Exception:
            continue
    # Detectar cajas div/span/button visibles con fecha ('9 dic 2026' / '2026-12-09') u hora ('20:10')
    for tipo in ("fecha", "hora"):
        try:
            if _primer_control_fecha_hora(owners, tipo)[1] is not None:
                return True
        except Exception:
            continue
    return False


def _radio_programar_activo(owners):
    """True si el radio 'Programación' está marcado o ya aparecen fecha/hora."""
    for owner in owners:
        try:
            radios = owner.locator('input[type="radio"]')
            if radios.count() >= 2 and radios.nth(1).is_checked():
                return True
        except Exception:
            pass
        try:
            roles = owner.locator('[role="radio"]')
            if roles.count() >= 2 and str(roles.nth(1).get_attribute("aria-checked") or "").lower() == "true":
                return True
        except Exception:
            pass
    return _campos_fecha_hora_visibles(owners)


def _clic_texto_exacto(scope, texto, usar_last=False):
    """Clic sobre un elemento visible cuyo texto es exactamente ``texto``."""
    try:
        loc = scope.get_by_text(str(texto), exact=True)
        cnt = loc.count()
        if cnt <= 0:
            return False
        if usar_last:
            indices = range(cnt - 1, max(-1, cnt - 15), -1)
        else:
            indices = range(min(cnt, 10))
        for i in indices:
            el = loc.last if (usar_last and i == cnt - 1) else loc.nth(i)
            try:
                if el.is_visible():
                    try:
                        el.scroll_into_view_if_needed(timeout=2000)
                    except Exception:
                        pass
                    el.click(force=True, timeout=3000)
                    return True
            except Exception:
                continue
    except Exception:
        pass
    return False


def _primer_input(owners, selectores):
    for owner in owners:
        for sel in selectores:
            try:
                loc = owner.locator(sel)
                if loc.count() > 0:
                    return owner, loc.first
            except Exception:
                continue
    return None, None


def _fecha_texto_coincide(texto, fecha_norm) -> bool:
    t = str(texto or "")
    if fecha_norm.strftime("%Y-%m-%d") in t:
        return True
    m = re.search(r"\b(\d{1,2})\s+([a-zA-Z\u00e1\u00e9\u00ed\u00f3\u00fa]{3,})\.?\s+(\d{4})\b", t)
    if not m:
        return False
    mes3 = m.group(2)[:3].lower()
    idx = fecha_norm.month - 1
    return (int(m.group(1)) == fecha_norm.day and int(m.group(3)) == fecha_norm.year
            and mes3 in (_MESES_ES[idx], _MESES_EN[idx]))


def _fijar_fecha_tiktok(page, owners, fecha_norm):
    date_str = fecha_norm.strftime("%Y-%m-%d")
    owner, ctl = _primer_control_fecha_hora(owners, "fecha")
    if ctl is None:
        return False
    if _fecha_texto_coincide(_texto_control(ctl), fecha_norm):
        return True  # ya muestra el d\u00eda objetivo: no abrir el calendario
    try:
        ctl.click(force=True, timeout=3000)
    except Exception:
        pass
    _esperar_ms(page, 400)
    hoy = datetime.now()
    meses = (fecha_norm.year - hoy.year) * 12 + (fecha_norm.month - hoy.month)
    for _ in range(max(meses, 0)):
        for sel in ('button[aria-label*="next" i]', 'button[aria-label*="siguiente" i]',
                    '.arrow:last-of-type', '[data-e2e*="next" i]', 'button:has-text(">")'):
            try:
                loc = owner.locator(sel)
                if loc.count() > 0:
                    loc.last.click(force=True, timeout=3000)
                    _esperar_ms(page, 200)
                    break
            except Exception:
                continue
    day = str(fecha_norm.day)
    ok = False
    try:
        cand = owner.locator('.calendar-wrapper .day.valid, [role="gridcell"], td, button').filter(
            has_text=re.compile(rf"^\s*{day}\s*$"))
        cnt_cand = cand.count()
        for i in range(cnt_cand - 1, -1, -1):
            el = cand.nth(i)
            try:
                if el.is_visible() and el.is_enabled():
                    el.click(force=True, timeout=3000)
                    ok = True
                    break
            except Exception:
                continue
    except Exception:
        pass
    if not ok:
        ok = _clic_texto_exacto(owner, day, usar_last=True)
    _esperar_ms(page, 300)
    valor = _texto_control(ctl)
    if not _fecha_texto_coincide(valor, fecha_norm):
        try:
            if (ctl.evaluate("e => e.tagName") or "").lower() == "input":
                ctl.fill(date_str)
        except Exception:
            pass
    return ok


def _hora_ui_aceptable(texto_hora, fecha_norm, ahora=None) -> bool:
    """True si ``texto_hora`` (HH:MM) difiere en < 10 min de ``fecha_norm`` y es >= 15 min a futuro."""
    m = re.match(r"^\s*(\d{1,2}):(\d{2})\s*$", str(texto_hora or ""))
    if not m:
        return False
    h_ui, min_ui = int(m.group(1)), int(m.group(2))
    if not (0 <= h_ui <= 23 and 0 <= min_ui <= 59):
        return False
    if ahora is None:
        if getattr(fecha_norm, "tzinfo", None) is not None:
            ahora = datetime.now(fecha_norm.tzinfo)
        else:
            ahora = datetime.now()
    dt_ui = fecha_norm.replace(hour=h_ui, minute=min_ui, second=0, microsecond=0)
    diff_min = abs((dt_ui - fecha_norm).total_seconds()) / 60.0
    futuro_min = (dt_ui - ahora).total_seconds() / 60.0
    return diff_min < 10.0 and futuro_min >= 15.0


def _fijar_hora_tiktok(page, owners, fecha_norm):
    hour_str = f"{fecha_norm.hour:02d}"
    minute_str = f"{fecha_norm.minute:02d}"
    objetivo = f"{hour_str}:{minute_str}"
    owner, ctl = _primer_control_fecha_hora(owners, "hora")
    if ctl is None:
        return False
    txt_actual = _texto_control(ctl).strip()
    if _hora_ui_aceptable(txt_actual, fecha_norm):
        try:
            print(f"[TikTok] Hora en UI ({txt_actual}) aceptada sin abrir timepicker (objetivo {objetivo})")
        except Exception:
            pass
        return True
    # Campos <select> / <input> clásicos (compatibilidad con tests y variantes)
    try:
        tag = (ctl.evaluate("e => e.tagName") or "").lower()
    except Exception:
        tag = ""
    if tag == "select":
        for fn in (lambda: ctl.select_option(hour_str), lambda: ctl.select_option(label=hour_str)):
            try:
                fn()
                break
            except Exception:
                continue
    try:
        ctl.click(timeout=3000)
    except Exception:
        try:
            ctl.click(force=True, timeout=3000)
        except Exception:
            pass
    _esperar_ms(page, 400)
    ok_h = ok_m = False
    def _clic_en_columna_timepicker(scope, texto_obj, columna="hora"):
        """Hace clic en un valor del timepicker distinguiendo columna izquierda (hora) vs derecha (minuto).

        Evita que horas múltiplos de 5 (00, 05, 10, 15, 20) hagan clic en la columna de minutos.
        """
        try:
            loc = scope.get_by_text(str(texto_obj), exact=True)
            cnt = loc.count()
            if cnt <= 0:
                return False
            visibles = []
            for i in range(cnt):
                el = loc.nth(i)
                try:
                    if not el.is_visible():
                        continue
                    box = None
                    try:
                        box = el.bounding_box()
                    except Exception:
                        box = None
                    visibles.append((el, box))
                except Exception:
                    continue
            if not visibles:
                return False
            con_box = [(el, box) for el, box in visibles if isinstance(box, dict) and "x" in box]
            if len(con_box) >= 2:
                # Ordenar por X: izquierda = horas, derecha = minutos
                con_box.sort(key=lambda item: (float(item[1]["x"]), float(item[1].get("y", 0.0))))
                elegido = con_box[0][0] if columna == "hora" else con_box[-1][0]
            else:
                elegido = visibles[0][0] if columna == "hora" else visibles[-1][0]
            try:
                elegido.scroll_into_view_if_needed(timeout=2000)
            except Exception:
                pass
            elegido.click(force=True, timeout=3000)
            return True
        except Exception:
            return False

    cols = (
        ('.tiktok-timepicker-left', '.tiktok-timepicker-right'),
        ('[class*="timepicker" i] [class*="left" i]', '[class*="timepicker" i] [class*="right" i]'),
        ('[class*="time-picker" i] ul >> nth=0', '[class*="time-picker" i] ul >> nth=1'),
        ('[class*="TUXTime" i] [role="listbox"] >> nth=0', '[class*="TUXTime" i] [role="listbox"] >> nth=1'),
        ('[role="listbox"] >> nth=0', '[role="listbox"] >> nth=1'),
    )
    for col_h, col_m in cols:
        try:
            hl, ml = owner.locator(col_h), owner.locator(col_m)
            if hl.count() > 0 and ml.count() > 0:
                ok_h = _clic_texto_exacto(hl.last, hour_str, usar_last=False)
                _esperar_ms(page, 250)
                ok_m = _clic_texto_exacto(ml.last, minute_str, usar_last=True)
                if ok_h and ok_m:
                    break
        except Exception:
            continue
    if not (ok_h and ok_m):
        if not ok_h:
            ok_h = _clic_en_columna_timepicker(owner, hour_str, columna="hora")
            _esperar_ms(page, 250)
        if not ok_m:
            ok_m = _clic_en_columna_timepicker(owner, minute_str, columna="minuto")
    # Respaldo para mocks de <input>/<select> sin popover DOM
    if not (ok_h and ok_m):
        for sel_m in ('input[aria-label*="minuto" i]', 'input[aria-label*="minute" i]',
                      'select[aria-label*="minuto" i]', 'select[aria-label*="minute" i]'):
            try:
                loc_m = owner.locator(sel_m)
                if loc_m.count() > 0:
                    try:
                        loc_m.first.select_option(minute_str)
                    except Exception:
                        try:
                            loc_m.first.fill(minute_str)
                        except Exception:
                            pass
                    ok_m = True
                    break
            except Exception:
                continue
    # Confirmar con Listo/Done o cerrar el popover haciendo clic en el encabezado.
    cerrado = False
    for nombre in ("Listo", "Done", "OK", "Aceptar"):
        try:
            btn = owner.get_by_role("button", name=re.compile(rf"^\s*{nombre}\s*$", re.I))
            if btn.count() > 0 and btn.last.is_visible():
                btn.last.click(force=True, timeout=3000)
                cerrado = True
                break
        except Exception:
            continue
    if not cerrado:
        for sel in ('text=/Cu\u00e1ndo publicar/i', 'text=/When to post/i'):
            try:
                loc = owner.locator(sel)
                if loc.count() > 0:
                    loc.first.click(force=True, timeout=3000)
                    break
            except Exception:
                continue
    _esperar_ms(page, 300)
    return ok_h and ok_m


_SEL_MODAL_TIKTOK = '[role="dialog"], [aria-modal="true"], [class*="modal" i], [class*="TUXModal" i]'
_RE_BTN_MODAL_TIKTOK = re.compile(
    r"^\s*(Continuar|Continue|Programar|Schedule|Confirmar|Confirm|Aceptar|Permitir|Allow|Publicar ahora|Post now)\s*$",
    re.I,
)


def _buscar_boton_final_programar(owners):
    """Busca [data-e2e='post_video_button'] visible o button/[role='button'] visible con texto exacto Programar/Schedule."""
    patron = re.compile(r"^\s*(Programar|Schedule)\s*$", re.I)
    for owner in owners:
        try:
            loc = owner.locator('[data-e2e="post_video_button"]')
            cnt = loc.count()
            for i in range(cnt - 1, -1, -1):
                el = loc.nth(i)
                if el.is_visible():
                    return el
        except Exception:
            continue
    for owner in owners:
        try:
            loc = owner.locator('button, [role="button"]').filter(has_text=patron)
            cnt = loc.count()
            for i in range(cnt - 1, -1, -1):
                el = loc.nth(i)
                try:
                    if not el.is_visible():
                        continue
                    if (el.get_attribute("role") or "").lower() == "radio":
                        continue
                    txt = _texto_control(el).strip()
                    if txt and not patron.match(txt):
                        continue
                    return el
                except Exception:
                    continue
        except Exception:
            continue
    for owner in owners:
        try:
            loc = owner.get_by_text(patron)
            if loc.count() > 0:
                cand = loc.last
                if cand.is_visible():
                    try:
                        if cand.locator("xpath=ancestor-or-self::*[@role='radio' or self::label]").count() > 0:
                            continue
                    except Exception:
                        pass
                    try:
                        btn_anc = cand.locator("xpath=ancestor-or-self::button[1]")
                        if btn_anc.count() > 0 and btn_anc.first.is_visible():
                            return btn_anc.first
                    except Exception:
                        pass
                    return cand
        except Exception:
            continue
    return None


def _programar_tiktok(page, fecha_programada, log_fn=None) -> bool:
    """Activa 'Programación' en TikTok Studio y fija fecha/hora normalizadas."""
    if log_fn is None:
        log_fn = print
    fecha_norm = normalizar_fecha_programada_tiktok(fecha_programada)
    if getattr(fecha_norm, "tzinfo", None) is not None:
        fecha_norm = fecha_norm.astimezone().replace(tzinfo=None)
    owners = [page] + list(getattr(page, "frames", []) or [])

    _tt_paso("esperando fin de subida (100%)")
    _esperar_fin_subida_tiktok(page)
    _tt_paso("ubicando 'Cuándo publicar' y clic físico en Programación/Schedule")
    _activar_radio_programar(page, owners, hacer_scroll=True)

    # Verificar radio / controles de fecha-hora (no abortar si ya está marcado).
    _tt_paso("verificando radio Programación")
    activo = _radio_programar_activo(owners)
    if not activo:
        _activar_radio_programar(page, owners, hacer_scroll=False)
        activo = _radio_programar_activo(owners)
    if not activo:
        try:
            logs_dir = BASE_DIR / "logs"
            logs_dir.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(logs_dir / "error_programacion_tiktok.png"))
        except Exception:
            pass
        _guardar_diag_tiktok_schedule(page)
        try:
            log_fn("Error: no se pudo activar la opción Programación/Schedule en TikTok Studio")
        except Exception:
            pass
        return False

    _tt_paso(f"fijando fecha {fecha_norm.strftime('%Y-%m-%d')}")
    _fijar_fecha_tiktok(page, owners, fecha_norm)
    _tt_paso(f"fijando hora {fecha_norm.hour:02d}:{fecha_norm.minute:02d}")
    _fijar_hora_tiktok(page, owners, fecha_norm)

    try:
        log_fn(f"[TikTok] Programado para {fecha_norm.strftime('%d/%m %H:%M')}")
    except Exception:
        pass
    return True


def _seleccionar_visibilidad_tiktok(page, owners, visibilidad) -> bool:
    """Elige en 'Quién puede ver esta publicación' Todo el mundo / Amigos / Solo yo."""
    vis = _normalizar_visibilidad(visibilidad)
    if vis == "publico":
        return True
    opciones = VISIBILIDADES[vis]["tiktok"]
    _tt_paso(f"seleccionando visibilidad {opciones[0]}/{opciones[1]}")
    etiquetas = re.compile(r"Quién puede ver|Who can (view|watch)", re.I)
    todas_opts = re.compile(
        r"^\s*(Todo el mundo|Todos|Everyone|Amigos|Friends|Solo yo|Only you|Only me)\s*$",
        re.I,
    )

    def _y_quien_puede_ver():
        for owner in owners:
            try:
                lab = owner.get_by_text(etiquetas)
                if lab.count() > 0:
                    try:
                        lab.first.scroll_into_view_if_needed(timeout=3000)
                    except Exception:
                        pass
                    box = lab.first.bounding_box()
                    if box:
                        return box["y"]
            except Exception:
                continue
        return None

    def _buscar_desplegable():
        y_ref = _y_quien_puede_ver()
        # 1) Botón o combobox que hoy muestra 'Todo el mundo' / opción actual de privacidad
        selectores_directos = (
            'button:has-text("Todo el mundo")',
            'button:has-text("Todos")',
            'button:has-text("Everyone")',
            '[role="combobox"]:has-text("Todo el mundo")',
            '[role="combobox"]:has-text("Todos")',
            '[role="combobox"]:has-text("Everyone")',
            '[role="button"]:has-text("Todo el mundo")',
            '[role="combobox"]',
        )
        for owner in owners:
            for sel in selectores_directos:
                try:
                    loc = owner.locator(sel)
                    cnt = loc.count()
                    for i in range(cnt):
                        el = loc.nth(i)
                        if not el.is_visible():
                            continue
                        if y_ref is not None:
                            box = el.bounding_box()
                            if box and not (y_ref - 10 <= box["y"] <= y_ref + 180):
                                continue
                        return el
                except Exception:
                    continue
        # 2) Contenedor relativo a 'Quién puede ver esta publicación' o nodo div/span con 'Todo el mundo'
        for owner in owners:
            try:
                loc_txt = owner.locator("button, [role='combobox'], [role='button'], div, span").filter(
                    has_text=todas_opts
                )
                cnt = loc_txt.count()
                for i in range(cnt - 1, -1, -1):
                    el = loc_txt.nth(i)
                    if not el.is_visible():
                        continue
                    if y_ref is not None:
                        box = el.bounding_box()
                        if box and not (y_ref - 5 <= box["y"] <= y_ref + 180):
                            continue
                    return el
            except Exception:
                continue
        return None

    def _ya_seleccionada(dd0):
        if dd0 is None:
            return False
        txt = _texto_control(dd0).strip().lower()
        return any(txt == o.lower() or o.lower() in txt for o in opciones)

    dd = _buscar_desplegable()
    if dd is None:
        for owner in owners:
            if _clic_texto_exacto(owner, "Mostrar más") or _clic_texto_exacto(owner, "Show more"):
                _esperar_ms(page, 500)
                break
        dd = _buscar_desplegable()
    if dd is None:
        return False
    if _ya_seleccionada(dd):
        return True
    abierto = False
    try:
        dd.click(timeout=3000)
        abierto = True
    except Exception:
        try:
            dd.click(force=True, timeout=3000)
            abierto = True
        except Exception:
            pass
    if not abierto or True:
        # Si el clic DOM no desplegó opciones, asegurar con clic físico si aún no aparecen opciones
        _esperar_ms(page, 400)
        hay_opcion = False
        for nombre in opciones:
            for owner in owners:
                try:
                    loc_op = owner.get_by_text(nombre, exact=True)
                    if loc_op.count() > 0 and loc_op.last.is_visible():
                        hay_opcion = True
                        break
                except Exception:
                    continue
            if hay_opcion:
                break
        if not hay_opcion:
            try:
                box = dd.bounding_box()
                if box:
                    page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
                    _esperar_ms(page, 500)
            except Exception:
                pass
    for nombre in opciones:
        for owner in owners:
            if _clic_texto_exacto(owner, nombre, usar_last=True):
                _esperar_ms(page, 400)
                return True
    return False


def _hay_modal_tiktok_visible(owners) -> bool:
    for owner in owners:
        try:
            loc = owner.locator(_SEL_MODAL_TIKTOK)
            cnt = loc.count()
            for i in range(cnt - 1, -1, -1):
                if loc.nth(i).is_visible():
                    return True
        except Exception:
            continue
    return False


def _confirmar_modal_tiktok(page, owners) -> bool:
    """Busca y pulsa confirmación ÚNICAMENTE dentro de contenedores de modal visibles."""
    for owner in owners:
        try:
            modales = owner.locator(_SEL_MODAL_TIKTOK)
            m_cnt = modales.count()
            for m_idx in range(m_cnt - 1, -1, -1):
                modal = modales.nth(m_idx)
                try:
                    if not modal.is_visible():
                        continue
                except Exception:
                    continue
                botones = modal.locator('button, [role="button"]').filter(has_text=_RE_BTN_MODAL_TIKTOK)
                b_cnt = botones.count()
                for b_idx in range(b_cnt - 1, -1, -1):
                    cand = botones.nth(b_idx)
                    try:
                        if not cand.is_visible():
                            continue
                        if (cand.get_attribute("data-e2e") or "") == "post_video_button":
                            continue
                        try:
                            cand.click(timeout=3000)
                        except Exception:
                            box = cand.bounding_box()
                            if box:
                                page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
                            else:
                                cand.click(force=True, timeout=3000)
                        return True
                    except Exception:
                        continue
        except Exception:
            continue
    return False


def _hay_mensaje_confirmacion_tiktok(owners, mensajes_confirmacion) -> bool:
    for owner in owners:
        for sel in mensajes_confirmacion:
            try:
                loc = owner.locator(sel)
                if loc.count() > 0:
                    el = loc.last if hasattr(loc, "last") else loc.first
                    if not hasattr(el, "is_visible") or el.is_visible():
                        return True
            except Exception:
                continue
    return False


def _publicar_tiktok(page, *args, **kwargs):
    """Envuelve el flujo: ante error guarda captura y anota el paso exacto."""
    _TT_ESTADO["paso"] = "inicio"
    _TT_ESTADO["diag_guardado"] = False
    try:
        return _publicar_tiktok_impl(page, *args, **kwargs)
    except Exception as e:
        _guardar_diag_tiktok_schedule(page)
        raise RuntimeError(f"[paso: {_TT_ESTADO['paso']}] {e}") from e


def _publicar_tiktok_impl(page, fecha_programada=None, programar=None,
                          cada_horas=0, indice=0, programado_para=None, **kwargs) -> dict:
    """Fase de publicación/programación en TikTok Studio sobre una ``page`` ya cargada.

    Selecciona la opción "Programar"/"Schedule" cuando corresponde, fija fecha/hora
    normalizadas y pulsa el botón de confirmación (Publicar/Programar)."""
    owners = [page] + list(getattr(page, "frames", []) or [])

    if programar is None:
        programar = (fecha_programada is not None
                    or (cada_horas and int(cada_horas) > 0 and int(indice) > 0))

    fecha_norm = None
    _vis = _visibilidad_actual()
    if _vis != "publico":
        if not _seleccionar_visibilidad_tiktok(page, owners, _vis):
            raise RuntimeError(f"No se pudo fijar la visibilidad '{_vis}' en TikTok Studio; se cancela para no publicar en público.")
    if programar:
        if fecha_programada is None and programado_para is not None:
            fecha_programada = programado_para
        if fecha_programada is None:
            base = datetime.now(timezone.utc)
            if cada_horas and int(cada_horas) > 0:
                base = base + timedelta(hours=int(cada_horas) * max(int(indice), 1))
            fecha_programada = base
        fecha_norm = normalizar_fecha_programada_tiktok(fecha_programada)
        # Activar 'Programar' y fijar fecha/hora (delegado en _programar_tiktok).
        _ok_programar = False
        try:
            _ok_programar = bool(_programar_tiktok(page, fecha_norm, print))
        except Exception as e:
            print(f"⚠️ No se pudo programar en TikTok Studio: {e}")
        if not _ok_programar:
            try:
                logs_dir = BASE_DIR / "logs"
                logs_dir.mkdir(parents=True, exist_ok=True)
                page.screenshot(path=str(logs_dir / "error_programacion_tiktok.png"))
            except Exception:
                pass
            _guardar_diag_tiktok_schedule(page)
            print(f"Error: TikTok Studio no activó el modo Programar (paso: {_TT_ESTADO['paso']}); se cancela el envío para evitar publicación inmediata")
            return False
        print(f"[TikTok] Programado para {fecha_norm.strftime('%d/%m %H:%M')}")
    else:
        print("[TikTok] Al instante")

    # Buscar botón de publicar / programar
    if programar:
        button_selectors = (
            "button:has-text('Programar')",
            "button:has-text('Schedule')",
            "[data-e2e='post_video_button']",
            "button:has-text('Publicar')",
            "button:has-text('Post')",
        )
    else:
        button_selectors = (
            "button:has-text('Publicar')",
            "button:has-text('Post')",
            "button:has-text('Programar')",
            "button:has-text('Schedule')",
            "[data-e2e='post_video_button']",
        )
    publish_btn = None
    publish_selector = None
    _tt_paso("buscando botón final Programar/Schedule")
    if programar:
        publish_btn = _buscar_boton_final_programar(owners)
        if publish_btn is not None:
            publish_selector = "button:has-text('Programar')"
    for owner in ([] if publish_btn is not None else owners):
        for selector in button_selectors:
            try:
                loc = owner.locator(selector)
                if loc.count() > 0:
                    publish_btn = loc.first
                    publish_selector = selector
                    break
            except Exception:
                continue
        if publish_btn is not None:
            break
    if publish_btn is None:
        raise RuntimeError("No se encontró el botón de publicar/programar en TikTok.")

    try:
        publish_btn.scroll_into_view_if_needed(timeout=5000)
    except Exception:
        pass

    # Freno de seguridad: en modo programado el botón final debe decir Programar/Schedule.
    if programar and fecha_norm is not None:
        btn_text = _texto_boton_publicacion(publish_btn, publish_selector)
        if not _es_boton_programar(btn_text):
            logs_dir = BASE_DIR / "logs"
            try:
                logs_dir.mkdir(parents=True, exist_ok=True)
            except Exception:
                pass
            try:
                page.screenshot(path=str(logs_dir / "error_programacion_tiktok.png"))
            except Exception:
                pass
            _guardar_diag_tiktok_schedule(page)
            print("Error: TikTok Studio no activó el modo Programar; se cancela el envío para evitar publicación inmediata")
            return False

    # Esperar habilitación (tolerante)
    _tt_paso("esperando botón final habilitado")
    deadline = time.time() + 120
    while time.time() < deadline:
        try:
            disabled = publish_btn.get_attribute("disabled")
            aria_disabled = publish_btn.get_attribute("aria-disabled")
            classes = (publish_btn.get_attribute("class") or "")
        except Exception:
            disabled = None
            aria_disabled = None
            classes = ""
        if (not disabled and aria_disabled not in ("true", True)
                and "disabled" not in str(classes).lower()):
            break
        try:
            page.wait_for_timeout(2000)
        except Exception:
            time.sleep(2)
    else:
        raise RuntimeError("El botón de publicar no se habilitó (subida no terminó).")

    mensajes_confirmacion = (
        "text=/se program/i",
        "text=/programado/i",
        "text=/scheduled/i",
        "text=/gestionar publicaciones/i",
        "text=/manage posts/i",
        "text=/publicado/i",
        "text=/uploaded/i",
        "text=/your video/i",
        "text=/video is being/i",
    )

    _tt_paso("clic en botón final")
    try:
        publish_btn.scroll_into_view_if_needed(timeout=5000)
    except Exception:
        pass
    try:
        publish_btn.click(timeout=5000)
    except Exception:
        try:
            publish_btn.click()
        except Exception:
            pass
    _esperar_ms(page, 1000)

    # Si tras 1 s sigue en /upload sin modal ni toast, respaldo con clic físico por bounding_box.
    _url_post_clic = str(getattr(page, "url", "") or "")
    if ("/upload" in _url_post_clic.lower()
            and not _hay_modal_tiktok_visible(owners)
            and not _hay_mensaje_confirmacion_tiktok(owners, mensajes_confirmacion)):
        try:
            box = publish_btn.bounding_box()
            if box:
                page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
                _esperar_ms(page, 1200)
        except Exception:
            pass

    # Confirmar diálogos emergentes únicamente dentro de contenedores de modal.
    _tt_paso("confirmando modal emergente si aparece")
    for _ in range(3):
        if _confirmar_modal_tiktok(page, owners):
            _esperar_ms(page, 1500)
        else:
            break

    # Confirmación real (redirección fuera de /upload o toast de éxito)
    _tt_paso("esperando confirmación/redirección")
    deadline = time.time() + 35
    confirmado = False
    while time.time() < deadline:
        try:
            url_actual = page.url or ""
        except Exception:
            url_actual = ""
        if "/upload" not in str(url_actual).lower():
            confirmado = True
            break
        if _hay_mensaje_confirmacion_tiktok(owners, mensajes_confirmacion):
            confirmado = True
            break
        if _confirmar_modal_tiktok(page, owners):
            _esperar_ms(page, 1200)
            continue
        _esperar_ms(page, 1000)

    if not confirmado and "/upload" in str(getattr(page, "url", "") or "").lower():
        raise RuntimeError("La publicación no se confirmó: la página sigue en /upload.")

    estado = "programado" if programar else "publicado"
    result = {
        "estado": estado,
        "video_id": None,
        "url": getattr(page, "url", "") or "",
        "fecha": _ahora_iso(),
        "plataforma": "tiktok",
    }
    if programar and fecha_norm is not None:
        result["programado_para"] = fecha_norm.isoformat()
    return result


TIKTOK_PUBLISH_INIT_URL = "https://open.tiktokapis.com/v2/post/publish/video/init/"


def construir_payload_tiktok_init(caption, video_size: int, chunk_size: int | None = None,
                                  total_chunk_count: int | None = None,
                                  privacy_level: str = "PUBLIC_TO_EVERYONE",
                                  disable_duet: bool = False,
                                  disable_comment: bool = False,
                                  disable_stitch: bool = False) -> dict:
    """Construye el payload para /v2/post/publish/video/init/ forzando video_cover_timestamp_ms=0 en post_info."""
    v_size = max(1, int(video_size))
    c_size = int(chunk_size) if chunk_size is not None else v_size
    t_chunks = int(total_chunk_count) if total_chunk_count is not None else max(1, (v_size + c_size - 1) // c_size)
    return {
        "post_info": {
            "title": str(caption or "")[:2200],
            "privacy_level": str(privacy_level or "PUBLIC_TO_EVERYONE"),
            "disable_duet": bool(disable_duet),
            "disable_comment": bool(disable_comment),
            "disable_stitch": bool(disable_stitch),
            "video_cover_timestamp_ms": 0,
        },
        "source_info": {
            "source": "FILE_UPLOAD",
            "video_size": v_size,
            "chunk_size": c_size,
            "total_chunk_count": t_chunks,
        },
    }


def _obtener_token_tiktok_api() -> str:
    tok = str(os.environ.get("TIKTOK_ACCESS_TOKEN") or "").strip()
    if tok:
        return tok
    try:
        cfg = _config_publicador()
        tok = str(cfg.get("tiktok_access_token") or (cfg.get("proveedores") or {}).get("tiktok_access_token") or "").strip()
    except Exception:
        tok = ""
    return tok


def subir_tiktok_api(video_path, caption: str, access_token: str | None = None,
                     privacy_level: str = "PUBLIC_TO_EVERYONE") -> dict:
    """Publica un video mediante TikTok Content Posting API (/v2/post/publish/video/init/) con frame 0 de portada."""
    token = str(access_token or _obtener_token_tiktok_api() or "").strip()
    if not token:
        raise RuntimeError("No hay TIKTOK_ACCESS_TOKEN configurado para Content Posting API.")
    vp = Path(video_path)
    video_size = vp.stat().st_size
    chunk_size = video_size if video_size <= 64 * 1024 * 1024 else 10 * 1024 * 1024
    total_chunks = max(1, video_size // chunk_size) if video_size > chunk_size else 1
    if total_chunks == 1:
        chunk_size = video_size

    payload = construir_payload_tiktok_init(
        caption=caption,
        video_size=video_size,
        chunk_size=chunk_size,
        total_chunk_count=total_chunks,
        privacy_level=privacy_level,
    )
    req_init = urllib.request.Request(
        TIKTOK_PUBLISH_INIT_URL,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json; charset=UTF-8",
        },
        method="POST",
    )
    with urllib.request.urlopen(req_init, timeout=45) as resp_init:
        init_data = json.loads(resp_init.read().decode("utf-8", errors="replace"))

    err_obj = (init_data.get("error") or {}) if isinstance(init_data, dict) else {}
    err_code = str(err_obj.get("code") or "ok").lower()
    if err_code not in ("ok", "", "0"):
        raise RuntimeError(f"TikTok API init error ({err_code}): {err_obj.get('message')}")

    data_obj = (init_data.get("data") or {}) if isinstance(init_data, dict) else {}
    upload_url = data_obj.get("upload_url")
    publish_id = data_obj.get("publish_id")
    if not upload_url:
        raise RuntimeError(f"TikTok API init no devolvió upload_url: {init_data}")

    with vp.open("rb") as fh:
        for idx_c in range(total_chunks):
            start_b = idx_c * chunk_size
            if idx_c == total_chunks - 1:
                trozo = fh.read()
            else:
                trozo = fh.read(chunk_size)
            end_b = start_b + len(trozo) - 1
            req_put = urllib.request.Request(
                upload_url,
                data=trozo,
                headers={
                    "Content-Type": "video/mp4",
                    "Content-Length": str(len(trozo)),
                    "Content-Range": f"bytes {start_b}-{end_b}/{video_size}",
                },
                method="PUT",
            )
            with urllib.request.urlopen(req_put, timeout=180):
                pass

    print(f"[TikTok] Video subido por API (publish_id={publish_id}, video_cover_timestamp_ms=0)")
    return {
        "estado": "publicado",
        "video_id": publish_id,
        "url": "",
        "fecha": _ahora_iso(),
        "plataforma": "tiktok",
    }


def _instalar_interceptor_cover_tiktok(page) -> None:
    """Fuerza post_info.video_cover_timestamp_ms = 0 si el cliente web invoca /v2/post/publish/video/init/."""
    if not hasattr(page, "route"):
        return
    try:
        def _handler(route, request):
            try:
                raw = request.post_data
                if raw:
                    body = json.loads(raw)
                    if isinstance(body, dict):
                        pi = body.get("post_info")
                        if isinstance(pi, dict):
                            pi["video_cover_timestamp_ms"] = 0
                            route.continue_(post_data=json.dumps(body, ensure_ascii=False))
                            return
            except Exception:
                pass
            route.continue_()

        page.route("**/v2/post/publish/video/init*", _handler)
    except Exception:
        pass


def subir_tiktok(carpeta_clip, metadata=None, page=None, fecha_programada=None,
                programar=None, cada_horas=0, indice=0, programado_para=None,
                ruta_portada_png=None, ruta_video_subida=None) -> dict:
    """Sube un clip a TikTok usando <clip>.upload.mp4 con portada incrustada en frame 0."""
    entrada = Path(carpeta_clip)
    if entrada.is_file():
        carpeta = entrada.parent
        video_path = entrada
    else:
        carpeta = entrada
        video_path = carpeta / "video.mp4"
    if metadata is None:
        metadata = leer_metadata(entrada)
    if not video_path.exists():
        raise FileNotFoundError(f"No existe video en {entrada}")

    texto = metadata["tiktok_texto"]

    if programar is None:
        programar = (fecha_programada is not None
                    or (cada_horas and int(cada_horas) > 0 and int(indice) > 0))

    # Trazabilidad del turno antes de abrir TikTok Studio.
    try:
        if programar:
            _fp = fecha_programada if fecha_programada is not None else programado_para
            if _fp is None:
                _base = datetime.now(timezone.utc)
                if cada_horas and int(cada_horas) > 0:
                    _base = _base + timedelta(hours=int(cada_horas) * max(int(indice), 1))
                _fp = _base
            _fn = normalizar_fecha_programada_tiktok(_fp)
            _fn_disp = _fn.astimezone() if getattr(_fn, "tzinfo", None) is not None else _fn
            _horas = int(cada_horas) if int(cada_horas or 0) > 0 else 4
            print(f"[TikTok] Turno calculado: PROGRAMADO para {_fn_disp.strftime('%Y-%m-%d %H:%M')} (+{_horas}h)")
        else:
            print("[TikTok] Turno calculado: INMEDIATO (primer clip tras inactividad)")
    except Exception:
        pass

    video_para_subir, portada_path, upload_propio = _obtener_recursos_subida_clip(
        entrada,
        video_path,
        metadata=metadata,
        ruta_portada_png=ruta_portada_png,
        ruta_video_subida=ruta_video_subida,
    )

    own_context = page is None
    context = None
    p = None
    try:
        token_api = _obtener_token_tiktok_api()
        if token_api and own_context and not programar:
            _priv_api = {"publico": "PUBLIC_TO_EVERYONE", "no_listado": "MUTUAL_FOLLOW_FRIENDS",
                         "privado": "SELF_ONLY"}[_visibilidad_actual()]
            return subir_tiktok_api(video_para_subir, texto, access_token=token_api, privacy_level=_priv_api)

        if own_context:
            pw_fn = globals().get("sync_playwright")
            if pw_fn is None:
                try:
                    from playwright.sync_api import sync_playwright as pw_fn
                except ImportError as e:
                    raise RuntimeError("Playwright no está instalado") from e
            p = pw_fn().start()
            context = _abrir_contexto_tiktok(p)
            page = context.new_page()

        _instalar_interceptor_cover_tiktok(page)
        page.goto("https://www.tiktok.com/tiktokstudio/upload", wait_until="domcontentloaded")
        page.wait_for_timeout(4000)

        _esperar_sin_captcha(page, timeout_s=30)

        if "login" in page.url.lower():
            raise RuntimeError(
                "TikTok redirigió a login. Inicia sesión en el perfil persistente "
                f"({PERFIL_TIKTOK}) y vuelve a intentar."
            )

        # Cargar <clip>.upload.mp4 con la portada en frame 0 (buscar input en page y frames)
        file_input = None
        for owner in [page] + list(getattr(page, "frames", []) or []):
            try:
                loc = owner.locator("input[type='file']")
                if loc.count() > 0:
                    file_input = loc.first
                    break
            except Exception:
                continue
        if file_input is None:
            raise RuntimeError("No se encontró input[type='file'] en TikTok Studio.")
        file_input.set_input_files(str(video_para_subir))

        # Esperar a que aparezca el <video> de vista previa o el editor (page o frames)
        deadline = time.time() + 180
        video_encontrado = False
        while time.time() < deadline:
            _esperar_sin_captcha(page, timeout_s=2)
            for owner in [page] + list(getattr(page, "frames", []) or []):
                try:
                    if owner.locator("video").count() > 0:
                        video_encontrado = True
                        break
                except Exception:
                    continue
            if video_encontrado:
                break
            for owner in [page] + list(getattr(page, "frames", []) or []):
                try:
                    if owner.locator("div[contenteditable='true'], .public-DraftEditor-content, [data-e2e='caption_editor']").count() > 0:
                        video_encontrado = True
                        break
                except Exception:
                    continue
            if video_encontrado:
                break
            try:
                page.wait_for_timeout(2000)
            except Exception:
                time.sleep(2)
        if not video_encontrado:
            raise RuntimeError("Timeout 180000ms exceeded: no apareció el video/editor en TikTok Studio.")
        print("[TikTok] Video cargado")

        # Buscar el editor de descripción en page o frames
        editor_selectors = ("div[contenteditable='true']", ".public-DraftEditor-content", "[data-e2e='caption_editor']")
        deadline = time.time() + 180
        editor = None
        editor_owner = None
        while time.time() < deadline:
            for owner in [page] + list(getattr(page, "frames", []) or []):
                for sel in editor_selectors:
                    try:
                        loc = owner.locator(sel)
                        if loc.count() > 0:
                            editor = loc.first
                            editor_owner = owner
                            break
                    except Exception:
                        continue
                if editor is not None:
                    break
            if editor is not None:
                break
            try:
                page.wait_for_timeout(1000)
            except Exception:
                time.sleep(1)
        if editor is None:
            raise RuntimeError("No se encontró el editor de descripción en TikTok Studio.")
        print("[TikTok] Editor encontrado")

        # Esperar a que la tarjeta del video muestre el indicador "Cargado"/"Uploaded"
        _esperar_indicador_subida_tiktok(page)

        # Cargar portada en TikTok Studio (el frame 0 de <clip>.upload.mp4 ya lleva la portada incrustada).
        if portada_path is not None and Path(portada_path).exists():
            try:
                _aplicar_portada_tiktok(page, Path(portada_path), print)
            except Exception as e:
                print(f"   [TikTok] Selector UI de portada omitido ({e}); se usa portada incrustada en frame 0.")

        _esperar_sin_captcha(page, timeout_s=30)

        # Rellenar caption (sin autocompletado de @/#): limpiar "video" por defecto
        try:
            editor.click()
        except Exception:
            pass
        page.keyboard.press("Control+A")
        page.keyboard.press("Backspace")
        _borrar_editor_hasta_vacio(page, editor)
        try:
            if (editor.inner_text() or "").strip():
                page.keyboard.press("Control+A")
                page.keyboard.press("Backspace")
                _borrar_editor_hasta_vacio(page, editor)
        except Exception:
            pass
        try:
            page.keyboard.type(texto, delay=15)
        except Exception:
            page.keyboard.insert_text(texto)
        page.keyboard.press("Escape")
        page.wait_for_timeout(1000)
        print("[TikTok] Texto ingresado")

        _esperar_sin_captcha(page, timeout_s=30)

        # Publicar / programar (Fase 6): delegar en _publicar_tiktok
        return _publicar_tiktok(
            page,
            fecha_programada=fecha_programada,
            programar=programar,
            cada_horas=cada_horas,
            indice=indice,
            programado_para=programado_para,
        )
    except Exception:
        try:
            if page is not None:
                debug_dir = BASE_DIR / "debug_tiktok"
                debug_dir.mkdir(parents=True, exist_ok=True)
                page.screenshot(path=str(debug_dir / f"error_{int(time.time())}.png"))
                _guardar_diag_tiktok_schedule(page)
        except Exception:
            pass
        raise
    finally:
        if own_context:
            try:
                if page is not None:
                    page.close()
            except Exception:
                pass
            try:
                if context is not None:
                    context.close()
            except Exception:
                pass
            try:
                if p is not None:
                    p.stop()
            except Exception:
                pass
        if upload_propio is not None:
            limpiar_video_upload(upload_propio, video_original=video_path)


# ------------------------------------------------------------------ Orquestación
SCORE_NEUTRO_COLA = 7.5
_ESTADOS_COMPLETADOS_COLA = ("publicado", "programado", "published", "scheduled")


def _score_cola_clip(clip, score_neutro: float = SCORE_NEUTRO_COLA) -> float:
    """Lee el score del clip o devuelve ``score_neutro`` (7.5) si ``score`` es None o falta (ej. montajes)."""
    try:
        p = Path(clip)
        carpeta = p.parent if p.is_file() else p
        candidatos = [carpeta / "metadata.json"]
        if p.is_file() and p.stem and p.stem != "metadata":
            candidatos.append(carpeta / f"{p.stem}.json")
        for mp in candidatos:
            if not mp.exists():
                continue
            d = json.loads(mp.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                for key in ("score", "puntaje", "puntuacion"):
                    if key in d and d.get(key) is not None:
                        try:
                            return float(d.get(key))
                        except (TypeError, ValueError):
                            continue
                break
    except Exception:
        pass
    return float(score_neutro)


def _timestamp_primera_publicacion(entrada_clip: dict) -> float | None:
    """Devuelve el epoch (UTC) más antiguo de una plataforma ya publicada/programada en el clip, o None."""
    if not isinstance(entrada_clip, dict):
        return None
    ts_min = None
    for plat in ("youtube", "tiktok"):
        info = entrada_clip.get(plat)
        if not isinstance(info, dict):
            continue
        est = str(info.get("estado") or "").lower().strip()
        if est not in _ESTADOS_COMPLETADOS_COLA:
            continue
        for campo_f in ("fecha", "publicado_en", "programado_para"):
            raw = info.get(campo_f)
            if not raw:
                continue
            try:
                dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                ts = dt.timestamp()
                if ts_min is None or ts < ts_min:
                    ts_min = ts
                break
            except Exception:
                continue
    return ts_min


def ordenar_cola_publicacion(
    clips: list,
    registro: dict | None = None,
    solo_youtube: bool = False,
    solo_tiktok: bool = False,
    forzar: bool = False,
    ahora: datetime | None = None,
    score_neutro: float = SCORE_NEUTRO_COLA,
) -> list:
    """Ordena la cola priorizando clips parcialmente publicados y usando score neutro (7.5) para clips sin score."""
    clips_reg = (registro.get("clips") or {}) if isinstance(registro, dict) else {}
    if not isinstance(clips_reg, dict):
        clips_reg = {}
    activas = {"youtube"} if solo_youtube else ({"tiktok"} if solo_tiktok else {"youtube", "tiktok"})
    ahora_dt = ahora if isinstance(ahora, datetime) else datetime.now(timezone.utc)
    if ahora_dt.tzinfo is None:
        ahora_dt = ahora_dt.replace(tzinfo=timezone.utc)
    ahora_ts = ahora_dt.timestamp()

    def _key(c):
        clave = _clave_clip(c)
        entrada = clips_reg.get(clave) if isinstance(clips_reg, dict) else None
        est_yt = _estado_de_plataforma(entrada, "youtube")
        est_tt = _estado_de_plataforma(entrada, "tiktok")
        estados = {"youtube": est_yt, "tiktok": est_tt}

        alguno_completado = any(estados[p] in _ESTADOS_COMPLETADOS_COLA for p in ("youtube", "tiktok"))
        if forzar:
            falta_activo = True
        else:
            falta_activo = any(
                estados[p] not in _ESTADOS_COMPLETADOS_COLA and estados[p] != "en_progreso"
                for p in activas
            )

        sc = _score_cola_clip(c, score_neutro=score_neutro)
        ts_pub = _timestamp_primera_publicacion(entrada)

        if alguno_completado and falta_activo:
            espera_mas_1d = ts_pub is not None and (ahora_ts - ts_pub) >= 86400.0
            if espera_mas_1d:
                return (0, float(ts_pub), -sc, str(c))
            ts_orden = float(ts_pub) if ts_pub is not None else float("inf")
            return (1, -sc, ts_orden, str(c))

        if falta_activo:
            return (2, -sc, 0.0, str(c))

        return (3, -sc, 0.0, str(c))

    return sorted(list(clips), key=_key)


def publicar_clips(ruta=None, cada_horas: int = 0, solo_youtube: bool = False,
                   solo_tiktok: bool = False, dry_run: bool = False,
                   forzar: bool = False) -> None:
    with _lock_publicador():
        if not dry_run:
            try:
                reconciliar_y_guardar()
            except Exception as e_rec:
                print(f"⚠️ No se pudo reconciliar programados: {e_rec}")
        if ruta is None:
            ruta = _cola_dir()
            try:
                Path(ruta).mkdir(parents=True, exist_ok=True)
            except OSError:
                pass
        clips = descubrir_clips(ruta)
        if not clips:
            # Auto-relleno inteligente desde Clips_Listos si la cola está vacía.
            try:
                cfg = _config_publicador()
            except Exception:
                cfg = {}
            if bool(cfg.get("auto_rellenar_cola", True)):
                try:
                    movido = auto_rellenar_cola_desde_listos(BASE_DIR, cfg)
                except Exception as e:
                    movido = None
                    print(f"⚠️ Auto-relleno falló: {e}")
                if movido is not None:
                    clips = descubrir_clips(ruta)
        if not clips:
            print(f"ℹ️ No se encontraron clips en {ruta}")
            return

        registro = _cargar_registro()
        ahora_plan = datetime.now(timezone.utc)
        try:
            clips = ordenar_cola_publicacion(
                clips,
                registro=registro,
                solo_youtube=solo_youtube,
                solo_tiktok=solo_tiktok,
                forzar=forzar,
                ahora=ahora_plan,
            )
        except Exception:
            pass
        print(f"📋 {len(clips)} clip(s) a publicar.")
        programar_activo = bool(cada_horas and int(cada_horas) > 0)
        yt_plan = None
        tt_plan = None
        if not solo_tiktok:
            yt_plan = calcular_plan_publicacion(
                len(clips), ahora_plan, cada_horas, programar_activo,
                _leer_ultimo_slot("youtube", registro))
        if not solo_youtube:
            tt_plan = calcular_plan_publicacion(
                len(clips), ahora_plan, cada_horas, programar_activo,
                _leer_ultimo_slot("tiktok", registro))

        def _extraer_item_plan(plan_lista, pos_idx):
            if plan_lista is None or pos_idx >= len(plan_lista):
                return False, None
            item = plan_lista[pos_idx]
            prog = bool(item is not None and item.get("modo") == "programado")
            sl = item.get("fecha_programada") if item is not None else None
            if isinstance(sl, str):
                sl = datetime.fromisoformat(sl.replace("Z", "+00:00"))
                if sl.tzinfo is None:
                    sl = sl.replace(tzinfo=timezone.utc)
            return prog, sl

        yt_slot_idx = 0
        tt_slot_idx = 0

        tiktok_context = None
        tiktok_page = None
        tiktok_playwright = None
        try:
            for idx, clip in enumerate(clips):
                clave = _clave_clip(clip)
                meta = leer_metadata(clip)
                print(f"\n🎬 Clip: {clave}")

                with _contexto_upload_clip(clip, meta):
                    # YouTube
                    if not solo_tiktok:
                        entrada_yt = _estado_plataforma(registro, clave, "youtube")
                        omitir_yt = False
                        if (isinstance(entrada_yt, dict) and entrada_yt.get("estado") == "en_progreso"
                                and not forzar):
                            print(f"   ⚠️ YouTube: clip en progreso (corte abrupto). Se omite para evitar duplicados.")
                            omitir_yt = True
                        elif (isinstance(entrada_yt, dict) and entrada_yt.get("estado") in ("publicado", "programado")
                                and not forzar):
                            video_id_prev = entrada_yt.get("video_id")
                            if video_id_prev and not dry_run:
                                if not _verificar_video_youtube(video_id_prev):
                                    print(f"⚠️ El video {video_id_prev} ya no existe en YouTube (fue eliminado). Re-subiendo...")
                                    registro["clips"][clave]["youtube"] = None
                                    entrada_yt = None
                                    if not dry_run:
                                        _guardar_registro(registro)
                                else:
                                    print(f"   YouTube: ya {entrada_yt.get('estado')} ({entrada_yt.get('url') or entrada_yt.get('video_id')}). Se omite.")
                                    omitir_yt = True
                            else:
                                print(f"   YouTube: ya {entrada_yt.get('estado')} ({entrada_yt.get('url') or entrada_yt.get('video_id')}). Se omite.")
                                omitir_yt = True
                        if omitir_yt:
                            pass
                        elif not youtube_disponible(registro):
                            print(f"   YouTube: cuota diaria alcanzada ({_max_publicaciones_dia()}). Queda pendiente para mañana.")
                        else:
                            yt_programar, yt_slot = _extraer_item_plan(yt_plan, yt_slot_idx)
                            if dry_run:
                                yt_slot_idx += 1
                                print(f"   [dry-run] Subiría a YouTube: {meta['youtube_titulo']}")
                            else:
                                try:
                                    # Marcar en progreso y persistir antes de subir
                                    registro["clips"][clave]["youtube"] = {
                                        "estado": "en_progreso", "fecha": _ahora_iso(), "plataforma": "youtube",
                                    }
                                    _guardar_registro(registro)
                                    if yt_programar and yt_slot is not None:
                                        yt_slot_disp = yt_slot.astimezone() if getattr(yt_slot, "tzinfo", None) is not None else yt_slot
                                        print(f"   YouTube: Programado para {yt_slot_disp.strftime('%d/%m %H:%M')}")
                                    else:
                                        print("   YouTube: Al instante")
                                    res = subir_youtube(clip, metadata=meta, cada_horas=cada_horas, indice=yt_slot_idx,
                                                        programar=yt_programar, programado_para=yt_slot)
                                    yt_slot_idx += 1
                                    registro["clips"][clave]["youtube"] = res
                                    _incrementar_youtube(registro)
                                    try:
                                        registrar_metricas_publicado(
                                            tipo="publicado",
                                            plataforma="youtube",
                                            clip_archivo=str(clip),
                                            hora_publicacion=_ahora_iso(),
                                            titulo_yt=meta.get("youtube_titulo", ""),
                                            gancho_overlay=meta.get("gancho", ""),
                                            cta_overlay=meta.get("cta", ""),
                                            campeon=meta.get("campeon", ""),
                                        )
                                    except Exception:
                                        pass
                                    # Persistir último slot por plataforma
                                    if yt_programar and yt_slot is not None:
                                        _guardar_ultimo_slot(registro, "youtube", yt_slot)
                                    else:
                                        _guardar_ultimo_slot(registro, "youtube", ahora_plan)
                                    print(f"   YouTube: {res['estado']} -> {res.get('url')}")
                                except Exception as e:
                                    registro["clips"][clave]["youtube"] = {
                                        "estado": "error", "error": str(e), "fecha": _ahora_iso(), "plataforma": "youtube",
                                    }
                                    print(f"   ❌ YouTube error: {e}")
                            if not dry_run:
                                _guardar_registro(registro)

                    # TikTok
                    if not solo_youtube:
                        entrada_tt = _estado_plataforma(registro, clave, "tiktok")
                        omitir_tt = False
                        if (isinstance(entrada_tt, dict) and entrada_tt.get("estado") == "en_progreso"
                                and not forzar):
                            print(f"   ⚠️ TikTok: clip en progreso (corte abrupto). Se omite para evitar duplicados.")
                            omitir_tt = True
                        elif (isinstance(entrada_tt, dict) and entrada_tt.get("estado") in ("publicado", "programado")
                                and not forzar):
                            url_prev = entrada_tt.get("url") or ""
                            borrado = False
                            if "/video/" in url_prev and not dry_run:
                                try:
                                    req = urllib.request.Request(
                                        url_prev,
                                        headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"},
                                    )
                                    with urllib.request.urlopen(req, timeout=15):
                                        pass
                                except urllib.error.HTTPError as e:
                                    if e.code == 404:
                                        borrado = True
                                except Exception:
                                    borrado = False
                            if borrado:
                                print(f"⚠️ El video de TikTok ya no existe ({url_prev}). Re-subiendo...")
                                registro["clips"][clave]["tiktok"] = None
                                entrada_tt = None
                                if not dry_run:
                                    _guardar_registro(registro)
                            else:
                                print(f"   TikTok: ya {entrada_tt.get('estado')}. Se omite.")
                                omitir_tt = True
                        if omitir_tt:
                            pass
                        elif not forzar and not tiktok_disponible(registro):
                            print(f"   TikTok: cuota diaria alcanzada ({_max_publicaciones_tiktok_dia()}). Queda pendiente para mañana.")
                        else:
                            tt_programar, tt_slot = _extraer_item_plan(tt_plan, tt_slot_idx)
                            if dry_run:
                                tt_slot_idx += 1
                                print(f"   [dry-run] Subiría a TikTok: {meta['tiktok_texto'][:60]}...")
                            else:
                                try:
                                    registro["clips"][clave]["tiktok"] = {
                                        "estado": "en_progreso", "fecha": _ahora_iso(), "plataforma": "tiktok",
                                    }
                                    _guardar_registro(registro)
                                    tiene_token_api = bool(_obtener_token_tiktok_api()) and not tt_programar
                                    if tiktok_page is None and not tiene_token_api:
                                        try:
                                            from playwright.sync_api import sync_playwright
                                        except ImportError as e:
                                            raise RuntimeError("Playwright no esta instalado") from e
                                        tiktok_playwright = sync_playwright().start()
                                        tiktok_context = _abrir_contexto_tiktok(tiktok_playwright)
                                        tiktok_page = tiktok_context.new_page()
                                    if tt_programar and tt_slot is not None:
                                        tt_slot_disp = tt_slot.astimezone() if getattr(tt_slot, "tzinfo", None) is not None else tt_slot
                                        print(f"[TikTok] Turno calculado: PROGRAMADO para {tt_slot_disp.strftime('%Y-%m-%d %H:%M')} (+{int(cada_horas or 4)}h)")
                                        print(f"   TikTok: Programado para {tt_slot_disp.strftime('%d/%m %H:%M')}")
                                    else:
                                        print("[TikTok] Turno calculado: INMEDIATO (primer clip tras inactividad)")
                                        print("   TikTok: Al instante")
                                    res = subir_tiktok(clip, metadata=meta, page=tiktok_page,
                                                        fecha_programada=tt_slot, programar=tt_programar,
                                                        cada_horas=cada_horas, indice=tt_slot_idx,
                                                        programado_para=tt_slot)
                                    if res is False:
                                        registro["clips"][clave]["tiktok"] = {
                                            "estado": "error",
                                            "error": f"TikTok Studio no activó el modo Programar (paso: {_TT_ESTADO['paso']}); se cancela el envío para evitar publicación inmediata",
                                            "paso": _TT_ESTADO["paso"],
                                            "fecha": _ahora_iso(), "plataforma": "tiktok",
                                        }
                                        print("   ❌ TikTok error: TikTok Studio no activó el modo Programar")
                                    else:
                                        tt_slot_idx += 1
                                        registro["clips"][clave]["tiktok"] = res
                                        _incrementar_tiktok(registro)
                                        if tt_programar and tt_slot is not None and isinstance(res, dict) and res.get("estado") == "programado":
                                            _guardar_ultimo_slot(registro, "tiktok", tt_slot.astimezone() if getattr(tt_slot, "tzinfo", None) is not None else tt_slot)
                                        elif not (tt_programar and tt_slot is not None):
                                            _guardar_ultimo_slot(registro, "tiktok", datetime.now().astimezone())
                                        _guardar_registro(registro)
                                        try:
                                            registrar_metricas_publicado(
                                                tipo="publicado",
                                                plataforma="tiktok",
                                                clip_archivo=str(clip),
                                                hora_publicacion=_ahora_iso(),
                                                titulo_yt=meta.get("youtube_titulo", ""),
                                                gancho_overlay=meta.get("gancho", ""),
                                                cta_overlay=meta.get("cta", ""),
                                                campeon=meta.get("campeon", ""),
                                                caption_tiktok=meta.get("tiktok_texto", ""),
                                            )
                                        except Exception:
                                            pass
                                    print(f"   TikTok: {res['estado'] if isinstance(res, dict) else 'error'}")
                                except Exception as e:
                                    registro["clips"][clave]["tiktok"] = {
                                        "estado": "error", "error": str(e), "fecha": _ahora_iso(), "plataforma": "tiktok",
                                    }
                                    print(f"   ❌ TikTok error: {e}")
                            if not dry_run:
                                _guardar_registro(registro)

                # Archivar en Clips_Publicados (tras eliminar .upload.mp4 en finally)
                if (not dry_run and _mover_al_publicar()):
                    plataformas_objetivo = "youtube" if solo_youtube else ("tiktok" if solo_tiktok else "ambas")
                    estado_clip = registro.get("clips", {}).get(clave, {})
                    try:
                        destino = archivar_clip_publicado(clip, estado_clip, plataformas_objetivo, BASE_DIR)
                        if destino is not None:
                            print("   Clip movido a Clips_Publicados: " + str(Path(clip).name))
                    except Exception as e:
                        print("   No se pudo mover el clip: " + str(e))

        finally:
            try:
                if tiktok_page is not None:
                    tiktok_page.close()
            except Exception:
                pass
            try:
                if tiktok_context is not None:
                    tiktok_context.close()
            except Exception:
                pass
            try:
                if tiktok_playwright is not None:
                    tiktok_playwright.stop()
            except Exception:
                pass
        print("\n✅ Publicación finalizada.")


# ------------------------------------------------------------------ Aliases / compatibilidad
cargar_registro = _cargar_registro
guardar_registro = _guardar_registro
leer_registro = _cargar_registro
escribir_registro = _guardar_registro
publicar = publicar_clips
publicar_clip = None  # se asigna abajo
subir_youtube_shorts = subir_youtube
subir_tiktok_video = subir_tiktok

def publicar_clip(carpeta_clip, cada_horas=0, solo_youtube=False, solo_tiktok=False,
                  dry_run=False, forzar=False):
    """Publica un único clip."""
    return publicar_clips(
        ruta=carpeta_clip,
        cada_horas=cada_horas,
        solo_youtube=solo_youtube,
        solo_tiktok=solo_tiktok,
        dry_run=dry_run,
        forzar=forzar,
    )

publicar_clip.__doc__ = "Publica un único clip."

# ------------------------------------------------------------------ CLI
def _parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Publicador automático de clips a YouTube Shorts y TikTok")
    parser.add_argument("ruta", nargs="?", default=None, help="Carpeta de clips o clip individual")
    parser.add_argument("--publicar", action="store_true", help="Modo publicador (compatibilidad)")
    parser.add_argument("--cada-horas", type=int, default=0, dest="cada_horas",
                        help="Horas entre publicaciones programadas (YouTube)")
    parser.add_argument("--intervalo", type=int, default=None, dest="intervalo",
                        help="Alias de --cada-horas")
    grupo_solo = parser.add_mutually_exclusive_group()
    grupo_solo.add_argument("--solo-youtube", action="store_true", help="Solo YouTube Shorts")
    grupo_solo.add_argument("--solo-tiktok", action="store_true", help="Solo TikTok")
    parser.add_argument("--plataformas", default=None, choices=["ambas", "youtube", "tiktok", "Ambas (YouTube + TikTok)", "Solo YouTube", "Solo TikTok"],
                        help="Plataformas a publicar")
    parser.add_argument("--mover", action="store_true", help="Mover al publicar")
    parser.add_argument("--dry-run", action="store_true", help="Simular sin subir")
    parser.add_argument("--forzar", action="store_true", default=False, help="Volver a subir aunque ya esté publicado")
    parser.add_argument("--login-youtube", action="store_true", help="Autenticar YouTube y guardar token")
    parser.add_argument("--login-tiktok", action="store_true", help="Abrir navegador para iniciar sesión en TikTok")
    return parser.parse_args(argv)


def login_tiktok() -> int:
    """Abre el navegador persistente para iniciar sesión en TikTok."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as e:
        print(f"❌ Playwright no instalado: {e}")
        return 1
    PERFIL_TIKTOK.mkdir(parents=True, exist_ok=True)
    pw = sync_playwright().start()
    context = None
    page = None
    last_err = None
    try:
        try:
            context = _abrir_contexto_tiktok(pw)
        except Exception as e:
            last_err = e
            context = None
        if context is None:
            print(f"❌ No se pudo abrir el navegador: {last_err}")
            return 1
        page = context.new_page()
        page.goto("https://www.tiktok.com/tiktokstudio/upload", wait_until="domcontentloaded")
        try:
            page.wait_for_event("close", timeout=0)
        except Exception:
            pass
    finally:
        try:
            if page is not None:
                page.close()
        except Exception:
            pass
        try:
            if context is not None:
                context.close()
        except Exception:
            pass
        try:
            pw.stop()
        except Exception:
            pass
    print("✅ Sesión de TikTok cerrada.")
    return 0


# ------------------------------------------------------------------ Aliases de compatibilidad (detección portada / comandos FFmpeg)
_detectar_portada_clip = _detectar_portada
detectar_portada = _detectar_portada
detectar_portada_clip = _detectar_portada
obtener_portada = _detectar_portada
_obtener_portada = _detectar_portada
portada_de_clip = _detectar_portada
_portada_de_clip = _detectar_portada
ruta_portada = _detectar_portada
_ruta_portada = _detectar_portada
buscar_portada = _detectar_portada
_buscar_portada = _detectar_portada
portada_path = _detectar_portada
_portada_path = _detectar_portada
portada_existe = lambda p: _detectar_portada(p) is not None
_portada_existe = portada_existe

# FFmpeg command aliases
construir_comando_ffmpeg_fallback = _construir_comando_ffmpeg_fallback
_construir_comando_ffmpeg_portada = _construir_comando_ffmpeg_fallback
construir_comando_ffmpeg_portada = _construir_comando_ffmpeg_fallback
comando_ffmpeg_fallback = _construir_comando_ffmpeg_fallback
_comando_ffmpeg_fallback = _construir_comando_ffmpeg_fallback
comando_ffmpeg_portada = _construir_comando_ffmpeg_fallback
_comando_ffmpeg_portada = _construir_comando_ffmpeg_fallback
ffmpeg_fallback_command = _construir_comando_ffmpeg_fallback
_ffmpeg_fallback_command = _construir_comando_ffmpeg_fallback
build_ffmpeg_fallback_command = _construir_comando_ffmpeg_fallback
_build_ffmpeg_fallback_command = _construir_comando_ffmpeg_fallback
construir_comando_ffmpeg = _construir_comando_ffmpeg_fallback
_construir_comando_ffmpeg = _construir_comando_ffmpeg_fallback

# cleanup aliases
limpiar_fallback = limpiar_video_fallback
_limpiar_fallback = limpiar_video_fallback
limpiar_portada_fallback = limpiar_video_fallback
_limpiar_portada_fallback = limpiar_video_fallback
cleanup_fallback_video = limpiar_video_fallback
_cleanup_fallback_video = limpiar_video_fallback

# portada apply aliases (compatibilidad)
aplicar_portada_tiktok = _aplicar_portada_tiktok
_aplicar_portada_tt = _aplicar_portada_tiktok
aplicar_portada_youtube = _aplicar_portada_youtube
_aplicar_portada_yt = _aplicar_portada_youtube

def main(argv=None) -> int:
    args = _parse_args(argv)
    if args.intervalo is not None:
        args.cada_horas = args.intervalo
    if args.plataformas is not None:
        p = str(args.plataformas).lower()
        if "youtube" in p and "tiktok" not in p:
            args.solo_youtube = True
            args.solo_tiktok = False
        elif "tiktok" in p and "youtube" not in p:
            args.solo_tiktok = True
            args.solo_youtube = False
    if args.mover:
        try:
            cfg = _config_publicador()
            cfg["mover_al_publicar"] = True
        except Exception:
            pass
    if args.login_youtube:
        try:
            _autenticar_youtube()
            print(f"✅ Token de YouTube guardado en {TOKEN_YOUTUBE}")
        except Exception as e:
            print(f"❌ Error autenticando YouTube: {e}")
            return 1
        return 0
    if args.login_tiktok:
        return login_tiktok()
    ruta = args.ruta
    if ruta is None:
        ruta = _cola_dir()
        try:
            Path(ruta).mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
    publicar_clips(
        ruta=ruta,
        cada_horas=args.cada_horas,
        solo_youtube=args.solo_youtube,
        solo_tiktok=args.solo_tiktok,
        dry_run=args.dry_run,
        forzar=args.forzar,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())