"""pub_metadata.py — Helpers de copy, hashtags y lectura de metadatos para ClipsLoL Publicador."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

_DEBATE_TRIGGERS_TIKTOK = (
    "¿Era para flashear o me regalé?",
    "¿Quién troleó ahí?",
    "¿Clean o puro ojete?",
)

_SHORTS_TAGS_PUB = ("#shorts", "#parati", "#fyp", "#foryou", "#foryoupage")
_RE_TAG_TEXTO = re.compile(r"#[A-Za-z0-9Á-ÿ_]+")
_SECCIONES = ("TÍTULO:", "DESCRIPCIÓN / RAZÓN:", "HASHTAGS:")

try:
    import titulos_ia as _titulos_ia_default
except Exception:
    _titulos_ia_default = None  # type: ignore[assignment]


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


def _es_hashtag_valido_pub(tag, incluir_shorts: bool = True, *, titulos_ia_mod: Any = None) -> bool:
    ti = titulos_ia_mod if titulos_ia_mod is not None else _titulos_ia_default
    if ti is not None and hasattr(ti, "es_hashtag_valido"):
        return ti.es_hashtag_valido(tag, incluir_shorts=incluir_shorts)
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


def _filtrar_hashtags_pub(
    hashtags,
    incluir_shorts: bool = True,
    max_tags: int | None = None,
    *,
    titulos_ia_mod: Any = None,
) -> list[str]:
    ti = titulos_ia_mod if titulos_ia_mod is not None else _titulos_ia_default
    if ti is not None and hasattr(ti, "filtrar_hashtags"):
        return ti.filtrar_hashtags(hashtags, incluir_shorts=incluir_shorts, max_tags=max_tags)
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
        if not norm or not _es_hashtag_valido_pub(norm, incluir_shorts=incluir_shorts, titulos_ia_mod=ti):
            continue
        low = norm.lower()
        if low in vistos:
            continue
        vistos.add(low)
        out.append(norm)
        if max_tags is not None and len(out) >= max_tags:
            break
    return out


def _limpiar_hashtags_texto_pub(texto: str, incluir_shorts: bool = True, *, titulos_ia_mod: Any = None) -> str:
    ti = titulos_ia_mod if titulos_ia_mod is not None else _titulos_ia_default
    if ti is not None and hasattr(ti, "limpiar_hashtags_en_texto"):
        return ti.limpiar_hashtags_en_texto(texto, incluir_shorts=incluir_shorts)
    return str(texto or "")


def _primeras_n_hashtags(texto, n=5, incluir_shorts: bool = True, *, titulos_ia_mod: Any = None) -> list:
    return _filtrar_hashtags_pub(texto, incluir_shorts=incluir_shorts, max_tags=n, titulos_ia_mod=titulos_ia_mod)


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


def _parsear_metadata_texto(texto: str, hashtags_default: str = "#leagueoflegends #lol #gaming #parati #fyp #outplay #lolclips") -> dict:
    titulo = ""
    descripcion = ""
    hashtags = ""
    actual = None
    for linea in texto.splitlines():
        linea_strip = linea.strip()
        if linea_strip in _SECCIONES or linea_strip.upper() in (s.upper() for s in _SECCIONES):
            actual = linea_strip.upper()
            continue
        up = linea_strip.upper()
        if up.startswith("TÍTULO") or up.startswith("TITULO"):
            actual = "TÍTULO:"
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
            titulo = (titulo + " " + linea_strip) if titulo else linea_strip
        elif actual == "DESCRIPCIÓN / RAZÓN:":
            descripcion = (descripcion + "\n" + linea) if descripcion else linea.strip()
        elif actual == "HASHTAGS:":
            hashtags = (hashtags + " " + linea_strip) if hashtags else linea_strip
    return {
        "titulo": titulo.strip(),
        "descripcion": descripcion.strip(),
        "hashtags": hashtags.strip() or hashtags_default,
    }


def leer_metadata_impl(
    carpeta_clip,
    *,
    base_dir: Path,
    hashtags_default: str,
    hashtags_youtube: str,
    titulos_ia_mod: Any = None,
    generador_copy_mod: Any = None,
) -> dict:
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
    hashtags = hashtags_default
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
            parsed = _parsear_metadata_texto(meta_path.read_text(encoding="utf-8"), hashtags_default=hashtags_default)
            titulo = parsed["titulo"]
            descripcion = parsed["descripcion"]
            hashtags = parsed["hashtags"] or hashtags_default
        except Exception:
            pass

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
                    hashtags = (data.get("hashtags") or data.get("tiktok_texto") or hashtags or hashtags_default)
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

    if loose and generador_copy_mod is not None and not (copy_titulo_yt and copy_descripcion_yt and copy_caption_tiktok):
        try:
            ctx = generador_copy_mod.extraer_contexto_clip(entrada, {
                "titulo": titulo, "descripcion": descripcion, "base_name": base_name})
            cfg = generador_copy_mod.config_copy()
            estilo = copy_estilo or cfg.get("estilo_copy", "mixto")
            try:
                res = generador_copy_mod.generar_copy_clip(ctx, estilo=estilo, config=cfg, base_dir=base_dir)
            except TypeError:
                res = generador_copy_mod.generar_copy_clip(ctx, estilo=estilo, config=cfg)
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

    cfg_pub = {}
    try:
        if generador_copy_mod is not None:
            cfg_pub = generador_copy_mod.config_copy() or {}
        else:
            _cfg_p = base_dir / "config.json"
            if _cfg_p.exists():
                _cfg_d = json.loads(_cfg_p.read_text(encoding="utf-8"))
                if isinstance(_cfg_d, dict):
                    cfg_pub = _cfg_d
    except Exception:
        cfg_pub = {}
    cta_cfg = str(json_cta or cfg_pub.get("cta_principal") or cfg_pub.get("cta_overlay") or "").strip()
    link_cfg = str(cfg_pub.get("link_principal") or "").strip()

    hashtags_filtrados = _filtrar_hashtags_pub(hashtags, incluir_shorts=True, titulos_ia_mod=titulos_ia_mod)
    if hashtags_filtrados:
        hashtags = " ".join(hashtags_filtrados)
    else:
        hashtags = " ".join(_filtrar_hashtags_pub(hashtags_default, incluir_shorts=True, titulos_ia_mod=titulos_ia_mod)) or hashtags_default

    if copy_descripcion_yt:
        yt_desc = _limpiar_hashtags_texto_pub(copy_descripcion_yt.strip(), incluir_shorts=True, titulos_ia_mod=titulos_ia_mod)
        if titulos_ia_mod is not None:
            yt_desc = titulos_ia_mod.deduplicar_descripcion_youtube(yt_desc)
    elif titulos_ia_mod is not None:
        yt_desc = titulos_ia_mod.construir_descripcion_youtube(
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
        tags_yt = " ".join(_primeras_n_hashtags(hashtags or hashtags_youtube, 5, incluir_shorts=True, titulos_ia_mod=titulos_ia_mod))
        yt_desc = ("\n".join(partes_yt) + "\n\n" + tags_yt).strip()
    if not copy_descripcion_yt:
        yt_desc = asegurar_hashtags_usuario(yt_desc, cfg_pub.get("hashtags_base"), json_campeon, incluir_shorts=True)

    yt_desc = _limpiar_hashtags_texto_pub(yt_desc, incluir_shorts=True, titulos_ia_mod=titulos_ia_mod)
    if titulos_ia_mod is not None and hasattr(titulos_ia_mod, "deduplicar_descripcion_youtube"):
        yt_desc = titulos_ia_mod.deduplicar_descripcion_youtube(yt_desc)
    elif generador_copy_mod is not None and hasattr(generador_copy_mod, "_deduplicar_descripcion_yt_local"):
        yt_desc = generador_copy_mod._deduplicar_descripcion_yt_local(yt_desc)

    if copy_caption_tiktok:
        tiktok_text = _limpiar_url_caption(copy_caption_tiktok.strip())
        tiktok_text = re.sub(r"(?i)#shorts\b", "", tiktok_text).strip()
        tiktok_text = _limpiar_hashtags_texto_pub(tiktok_text, incluir_shorts=False, titulos_ia_mod=titulos_ia_mod)
        tiktok_text = re.sub(r"[ \t]{2,}", " ", tiktok_text)
        if len(tiktok_text) > 2200:
            tiktok_text = tiktok_text[:2197].rstrip() + "..."
    elif titulos_ia_mod is not None:
        tiktok_text = titulos_ia_mod.construir_caption_tiktok(
            gancho_o_titulo=(json_gancho or saved_yt_title or yt_title or titulo or "").strip(),
            descripcion=descripcion,
            cta=cta_cfg,
            link_canal=link_cfg,
            campeon=json_campeon,
            hashtags=hashtags,
            base_dir=base_dir,
        )
    else:
        base_title = (json_gancho or saved_yt_title or yt_title or titulo or "").strip()
        tag_list = _filtrar_hashtags_pub(hashtags or hashtags_default, incluir_shorts=False, max_tags=5, titulos_ia_mod=titulos_ia_mod)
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
        "hashtags": (hashtags or hashtags_default).strip(),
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
