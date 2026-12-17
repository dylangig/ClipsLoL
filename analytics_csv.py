"""Bloque 2: importador de CSV de analytics (TikTok Studio / YouTube Studio) + motor de insights.

Flujo:
  1. ``importar_csv(ruta)`` lee ``Content.csv`` / ``Overview.csv`` (TikTok) o ``Datos de la tabla.csv`` /
     ``Totales.csv`` / ``Datos del gráfico.csv`` (YouTube), sueltos, en carpeta o dentro de ``.zip``.
  2. Normaliza cada fila a un esquema común y la vincula con ``publicaciones.json`` y
     ``metricas_clips.jsonl`` (video_id, URL, título, fecha aproximada).
  3. Persiste de forma idempotente en ``logs/analytics_importado.jsonl`` (upsert por ``clave``).
  4. ``generar_insights_analytics()`` calcula cruces (duración, campeón, gancho, ritmo diario) y
     recomendaciones; ``obtener_pesos_analytics()`` expone pesos suaves para ``banco_estilo`` /
     ``titulos_ia`` (neutros si no hay datos).

No toca ``config.json`` ni ``.env`` y no lanza subprocesos.
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
import unicodedata
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Iterable

ARCHIVO_IMPORTADO = "analytics_importado.jsonl"
TIPO_CLIP = "analytics_import"
TIPO_DIARIO = "analytics_diario"
MIN_MUESTRA = 2
UMBRAL_MEJOR = 1.15
UMBRAL_PEOR = 0.87
ANGULOS = ("desventaja", "apuesta", "error_polemica", "reaccion")
TIPOS_GANCHO = ("pregunta", "desventaja", "descriptivo")
RANGOS_DURACION = ("<=20s", "21-29s", "30-36s", "37s+")
_TOTALES = {"total", "totales", "totalgeneral", "overall", "all", "todos", "todo"}


# --------------------------------------------------------------------------- Rutas
def _rutas(
    base_dir: Path | str | None = None,
    destino: Path | str | None = None,
    publicaciones_path: Path | str | None = None,
    metricas_path: Path | str | None = None,
) -> dict[str, Path]:
    if base_dir is not None:
        base = Path(base_dir)
        logs = base / "logs"
        pub = base / "publicaciones.json"
        met = logs / "metricas_clips.jsonl"
    else:
        try:
            import config_utils as _cu

            base = Path(_cu.BASE_DIR)
            logs = Path(_cu.LOGS_DIR)
            met = Path(os.environ.get("METRICAS_CLIPS_PATH") or _cu.METRICAS_CLIPS_PATH)
        except Exception:
            base = Path.cwd()
            logs = base / "logs"
            met = logs / "metricas_clips.jsonl"
        pub = base / "publicaciones.json"
    return {
        "destino": Path(destino) if destino is not None else logs / ARCHIVO_IMPORTADO,
        "publicaciones": Path(publicaciones_path) if publicaciones_path is not None else pub,
        "metricas": Path(metricas_path) if metricas_path is not None else met,
    }


# --------------------------------------------------------------------------- Parseo de valores
def _sin_tildes(texto: Any) -> str:
    s = unicodedata.normalize("NFKD", str(texto or ""))
    return "".join(c for c in s if not unicodedata.combining(c))


def normalizar_encabezado(texto: Any) -> str:
    """'Título del video' -> 'titulodelvideo'."""
    return re.sub(r"[^a-z0-9]+", "", _sin_tildes(texto).lower())


def normalizar_titulo(texto: Any) -> str:
    s = re.sub(r"#\w+", " ", _sin_tildes(texto).lower())
    return " ".join(re.sub(r"[^a-z0-9]+", " ", s).split())


_VACIOS = {"", "-", "--", "—", "–", "n/a", "na", "null", "none", "nan"}


def parse_numero(valor: Any, solo_decimal: bool = False) -> float | None:
    """Convierte '1.6K', '4,4 K', '1.234', '1,234.5', '2M', '12 345' a float. None si no es número."""
    if valor is None:
        return None
    if isinstance(valor, (int, float)):
        return float(valor)
    s = str(valor).strip().lower().replace("\u00a0", " ")
    if s in _VACIOS:
        return None
    s = s.replace("%", "").strip()
    mult = 1.0
    m = re.match(r"^([-+]?[\d.,\s]+?)\s*(k|mil|m|mill|millones|mm)?$", s)
    if not m:
        return None
    num, suf = m.group(1).strip().replace(" ", ""), m.group(2)
    if suf in ("k", "mil"):
        mult = 1e3
    elif suf in ("m", "mill", "millones", "mm"):
        mult = 1e6
    if not num or not re.search(r"\d", num):
        return None
    signo = -1.0 if num.startswith("-") else 1.0
    num = num.lstrip("+-")
    if "," in num and "." in num:
        dec = "," if num.rfind(",") > num.rfind(".") else "."
        mil = "." if dec == "," else ","
        num = num.replace(mil, "").replace(dec, ".")
    elif "," in num or "." in num:
        sep = "," if "," in num else "."
        partes = num.split(sep)
        miles = (
            not solo_decimal
            and not suf
            and len(partes) >= 2
            and all(len(p) == 3 for p in partes[1:])
            and 1 <= len(partes[0]) <= 3
            and partes[0] != "0"
        )
        if miles:
            num = "".join(partes)
        elif len(partes) == 2:
            num = partes[0] + "." + partes[1]
        else:
            num = "".join(partes)
    try:
        return signo * float(num) * mult
    except ValueError:
        return None


def parse_entero(valor: Any) -> int | None:
    n = parse_numero(valor)
    return None if n is None else int(round(n))


def parse_porcentaje(valor: Any) -> float | None:
    """'12,5%' / '12.5' -> 12.5 (siempre decimal; no interpreta separadores de miles)."""
    return parse_numero(valor, solo_decimal=True)


def parse_duracion(valor: Any) -> float | None:
    """'0:00:20', '1:05', '20', '20s', '1m 5s', '00:00:20.5' -> segundos."""
    if valor is None:
        return None
    if isinstance(valor, (int, float)):
        return float(valor)
    s = str(valor).strip().lower()
    if s in _VACIOS:
        return None
    if ":" in s:
        try:
            partes = [float(p.replace(",", ".")) for p in s.split(":")]
        except ValueError:
            return None
        total = 0.0
        for p in partes:
            total = total * 60 + p
        return total
    m = re.match(r"^(?:(\d+)\s*h)?\s*(?:(\d+)\s*m(?:in)?)?\s*(?:(\d+(?:[.,]\d+)?)\s*s(?:eg)?)?$", s)
    if m and any(m.groups()):
        h, mi, se = m.groups()
        return int(h or 0) * 3600 + int(mi or 0) * 60 + float((se or "0").replace(",", "."))
    n = parse_numero(s, solo_decimal=True)
    return n


_MESES = {
    "ene": 1, "jan": 1, "feb": 2, "mar": 3, "abr": 4, "apr": 4, "may": 5, "jun": 6, "jul": 7,
    "ago": 8, "aug": 8, "sep": 9, "set": 9, "oct": 10, "nov": 11, "dic": 12, "dec": 12,
}


def _armar_fecha(y: int | None, m: int, d: int, ref: date) -> date | None:
    try:
        if y is None:
            f = date(ref.year, m, d)
            if f > ref + timedelta(days=1):
                f = date(ref.year - 1, m, d)
            return f
        return date(y, m, d)
    except ValueError:
        return None


def parse_fecha(valor: Any, ahora: date | datetime | None = None) -> str | None:
    """Devuelve 'YYYY-MM-DD' desde ISO, dd/mm/yyyy, 'Dec 4, 2026', '4 dic 2026', '12-04', etc."""
    if valor is None:
        return None
    if isinstance(valor, datetime):
        return valor.date().isoformat()
    if isinstance(valor, date):
        return valor.isoformat()
    s = _sin_tildes(valor).strip().lower()
    if s in _VACIOS:
        return None
    ref = ahora.date() if isinstance(ahora, datetime) else (ahora or date.today())
    m = re.match(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", s)
    if m:
        f = _armar_fecha(int(m.group(1)), int(m.group(2)), int(m.group(3)), ref)
        return f.isoformat() if f else None
    m = re.match(r"^(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})", s)
    if m:
        a, b, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        d_, mes = (b, a) if (b > 12 and a <= 12) else (a, b)
        f = _armar_fecha(y, mes, d_, ref)
        return f.isoformat() if f else None
    m = re.match(r"^(\d{1,2})[-/.](\d{1,2})(?![\d:])", s)
    if m:
        a, b = int(m.group(1)), int(m.group(2))
        d_, mes = (b, a) if (a > 12 and b <= 12) else (a, b)
        f = _armar_fecha(None, mes, d_, ref)
        return f.isoformat() if f else None
    m = re.match(r"^(\d{1,2})\s+(?:de\s+)?([a-z]{3,})\.?(?:\s+de)?(?:,?\s+(\d{4}))?", s)
    if m and m.group(2)[:3] in _MESES:
        f = _armar_fecha(int(m.group(3)) if m.group(3) else None, _MESES[m.group(2)[:3]], int(m.group(1)), ref)
        return f.isoformat() if f else None
    m = re.match(r"^([a-z]{3,})\.?\s+(\d{1,2})(?:,?\s+(\d{4}))?(?![\d:])", s)
    if m and m.group(1)[:3] in _MESES:
        f = _armar_fecha(int(m.group(3)) if m.group(3) else None, _MESES[m.group(1)[:3]], int(m.group(2)), ref)
        return f.isoformat() if f else None
    return None


# --------------------------------------------------------------------------- Encabezados
_ALIASES: dict[str, tuple[str, ...]] = {
    "vistas": ("totalviews", "videoviews", "views", "vistas", "visualizaciones", "reproducciones", "totalplays", "plays"),
    "vistas_interesadas": ("vistasinteresadas", "visualizacionesinteresadas", "engagedviews", "vistascomprometidas"),
    "likes": ("totallikes", "likes", "megusta", "likesnumber"),
    "comentarios": ("totalcomments", "comments", "comentarios"),
    "compartidos": ("totalshares", "shares", "compartidos", "vecescompartido", "vecesquesecompartio", "vecesquesecomparti"),
    "guardados": ("totalsaves", "saves", "favorites", "totalfavorites", "guardados"),
    "follows": ("newfollowers", "followersgained", "nuevosseguidores", "seguidoresnuevos", "seguidoresganados", "totalnewfollowers"),
    "suscriptores": ("suscriptores", "subscribers", "suscriptoresganados", "subscribersgained", "suscriptoresnetos", "netsubscribers"),
    "impresiones": ("impresiones", "impressions"),
    "retencion_pct": ("promediodeporcentajevisto", "averagepercentageviewed", "viewedpercentage", "porcentajevistopromedio"),
    "completo_pct": ("watchedfullvideo", "completionrate", "finishrate", "videovistocompleto"),
    "prom_vista_s": ("averagewatchtime", "avgviewduration", "averageviewduration", "duracionpromediodelasvistas", "duracionmediadelasvistas", "tiempodevisualizacionpromedio"),
    "horas_vistas": ("tiempodevisualizacionhoras", "watchtimehours"),
    "titulo": ("videotitle", "titulodelvideo", "titulo", "title", "caption", "videoname", "tituloovideo"),
    "url": ("videolink", "link", "url", "videourl", "enlace"),
    "fecha": (
        "posttime", "publishtime", "createtime", "videopublishtime", "horadepublicaciondelvideo",
        "fechadepublicacion", "fechadepublicaciondelvideo", "publicadoel", "horadepublicacion",
        "fechadelvideo", "date", "fecha", "day", "dia",
    ),
    "duracion": ("duracion", "duration", "videoduration", "length", "duraciondelvideo"),
    "video_id": ("videoid", "idvideo", "contenido", "content", "idcontenido"),
}
_CAMPOS_ENTERO = {"vistas", "vistas_interesadas", "likes", "comentarios", "compartidos", "guardados", "follows", "suscriptores", "impresiones"}
_CAMPOS_PCT = {"retencion_pct", "completo_pct"}
_MARCAS_TIKTOK = {"totalviews", "totallikes", "totalcomments", "totalshares", "videolink", "profileviews", "videoviews", "posttime"}
_MARCAS_YT = {
    "contenido", "titulodelvideo", "impresiones", "suscriptores", "horadepublicaciondelvideo",
    "videopublishtime", "impressions", "subscribers", "averagepercentageviewed", "vistasinteresadas", "engagedviews",
}
_RE_YT_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")


def _mapear_encabezados(headers: list[str]) -> dict[str, int]:
    norm = [normalizar_encabezado(h) for h in headers]
    mapa: dict[str, int] = {}
    for campo, aliases in _ALIASES.items():
        for al in aliases:
            if al in norm:
                mapa[campo] = norm.index(al)
                break
    if "ctr_pct" not in mapa:
        for i, h in enumerate(norm):
            if "clics" in h or "clickthrough" in h or h in ("ctr", "impressionsctr"):
                mapa["ctr_pct"] = i
                break
    if "fecha" not in mapa:
        for i, h in enumerate(norm):
            if "publish" in h or "publicacion" in h:
                mapa["fecha"] = i
                break
    return mapa


def _decodificar(datos: bytes) -> str:
    if datos.startswith((b"\xff\xfe", b"\xfe\xff")):
        return datos.decode("utf-16", errors="replace")
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return datos.decode(enc)
        except UnicodeDecodeError:
            continue
    return datos.decode("utf-8", errors="replace")


def _leer_filas(texto: str) -> list[list[str]]:
    lineas = texto.splitlines()
    primera = next((ln for ln in lineas if ln.strip()), "")
    delim = max((",", ";", "\t"), key=lambda d: primera.count(d))
    if primera.count(delim) == 0:
        delim = ","
    return [fila for fila in csv.reader(io.StringIO(texto), delimiter=delim) if any(c.strip() for c in fila)]


def _detectar_fuente(headers_norm: set[str], nombre: str, forzada: str | None, pista: str = "") -> str:
    if forzada:
        f = _sin_tildes(forzada).lower()
        if f in ("tiktok", "youtube"):
            return f
        if f in ("yt", "youtube studio"):
            return "youtube"
    if headers_norm & _MARCAS_TIKTOK and not (headers_norm & _MARCAS_YT - {"contenido"}):
        return "tiktok"
    if headers_norm & _MARCAS_YT:
        return "youtube"
    txt = _sin_tildes(f"{pista} {nombre}").lower()
    if "tiktok" in txt or nombre.lower() in ("content.csv", "overview.csv"):
        return "tiktok"
    if any(k in txt for k in ("youtube", "datos de la tabla", "totales", "datos del grafico", "yt")):
        return "youtube"
    return "desconocido"


# --------------------------------------------------------------------------- Normalización de filas
def _url_normalizada(url: Any) -> str:
    s = str(url or "").strip().lower()
    s = re.sub(r"^https?://(www\.|m\.)?", "", s)
    return s.split("?")[0].rstrip("/")


def _id_tiktok(url: Any) -> str:
    m = re.search(r"/video/(\d{6,})", str(url or ""))
    return m.group(1) if m else ""


def _id_youtube(valor: Any) -> str:
    s = str(valor or "").strip()
    m = re.search(r"(?:shorts/|watch\?v=|youtu\.be/)([A-Za-z0-9_-]{11})", s)
    if m:
        return m.group(1)
    return s if _RE_YT_ID.match(s) and not s.isdigit() else ""


def _clave(reg: dict) -> str:
    f = reg["fuente"]
    if reg.get("video_id"):
        return f"{f}:{reg['video_id']}"
    tid = _id_tiktok(reg.get("url"))
    if tid:
        return f"{f}:{tid}"
    if reg.get("url"):
        return f"{f}:{_url_normalizada(reg['url'])}"
    return f"{f}:{normalizar_titulo(reg.get('titulo'))}|{reg.get('fecha_publicacion') or ''}"


def parsear_csv_texto(
    texto: str,
    nombre: str = "",
    fuente: str | None = None,
    pista: str = "",
    ahora: date | datetime | None = None,
) -> dict[str, Any]:
    """Parsea un CSV ya decodificado. Devuelve {'fuente','clips':[...],'diario':[...]}."""
    filas = _leer_filas(texto)
    vacio = {"fuente": "desconocido", "clips": [], "diario": [], "archivo": nombre}
    if len(filas) < 1:
        return vacio
    headers = filas[0]
    mapa = _mapear_encabezados(headers)
    norm = {normalizar_encabezado(h) for h in headers}
    src = _detectar_fuente(norm, Path(nombre).name, fuente, pista)
    if src == "desconocido" or not mapa:
        return vacio
    nivel_clip = any(k in mapa for k in ("titulo", "url")) or (
        "video_id" in mapa and "fecha" not in mapa
    )
    es_diario_nombre = any(k in _sin_tildes(nombre).lower() for k in ("overview", "totales", "grafico"))
    if es_diario_nombre and "titulo" not in mapa and "url" not in mapa:
        nivel_clip = False
    clips: list[dict] = []
    diario: list[dict] = []

    def val(fila: list[str], campo: str) -> str:
        i = mapa.get(campo)
        return fila[i].strip() if i is not None and i < len(fila) else ""

    for fila in filas[1:]:
        if not fila or not any(c.strip() for c in fila):
            continue
        if normalizar_encabezado(fila[0]) in _TOTALES or any(
            normalizar_encabezado(val(fila, c)) in _TOTALES for c in ("titulo", "video_id", "fecha")
        ):
            continue
        reg: dict[str, Any] = {"fuente": src, "archivo": Path(nombre).name}
        for campo in _CAMPOS_ENTERO:
            reg[campo] = parse_entero(val(fila, campo)) if campo in mapa else None
        for campo in _CAMPOS_PCT | {"ctr_pct"}:
            reg[campo] = parse_porcentaje(val(fila, campo)) if campo in mapa else None
        reg["horas_vistas"] = parse_numero(val(fila, "horas_vistas"), solo_decimal=True) if "horas_vistas" in mapa else None
        reg["prom_vista_s"] = parse_duracion(val(fila, "prom_vista_s")) if "prom_vista_s" in mapa else None
        fecha = parse_fecha(val(fila, "fecha"), ahora) if "fecha" in mapa else None
        if nivel_clip:
            titulo = val(fila, "titulo")
            url = val(fila, "url")
            vid = _id_youtube(val(fila, "video_id")) or _id_youtube(url) if src == "youtube" else ""
            if not (titulo or url or vid):
                continue
            reg.update(
                {
                    "tipo": TIPO_CLIP,
                    "titulo": titulo,
                    "url": url,
                    "video_id": vid,
                    "fecha_publicacion": fecha,
                    "duracion_s": parse_duracion(val(fila, "duracion")) if "duracion" in mapa else None,
                }
            )
            reg["clave"] = _clave(reg)
            clips.append(reg)
        else:
            if not fecha:
                continue
            reg.update({"tipo": TIPO_DIARIO, "fecha_dia": fecha, "clave": f"{src}:dia:{fecha}"})
            diario.append(reg)
    return {"fuente": src, "clips": clips, "diario": diario, "archivo": nombre}


def _iterar_csvs(ruta: Path) -> Iterable[tuple[str, bytes, str]]:
    """Itera (nombre, bytes, pista) de un .csv, un .zip o una carpeta."""
    if ruta.is_dir():
        for p in sorted(ruta.rglob("*")):
            if p.suffix.lower() == ".csv":
                yield p.name, p.read_bytes(), str(p.parent)
            elif p.suffix.lower() == ".zip":
                yield from _iterar_csvs(p)
        return
    if ruta.suffix.lower() == ".zip":
        with zipfile.ZipFile(ruta) as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                if info.filename.lower().endswith(".csv"):
                    yield Path(info.filename).name, zf.read(info), f"{ruta.name}/{info.filename}"
        return
    yield ruta.name, ruta.read_bytes(), ruta.name


# --------------------------------------------------------------------------- Índice de vinculación
def _leer_json(path: Path) -> Any:
    for cand in (path, path.with_name(path.name + ".bak")):
        try:
            if cand.exists():
                return json.loads(cand.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            continue
    return None


def _leer_jsonl(path: Path) -> list[dict]:
    out: list[dict] = []
    try:
        if not path.exists():
            return out
        for ln in path.read_text(encoding="utf-8", errors="replace").splitlines():
            ln = ln.strip()
            if not ln:
                continue
            try:
                d = json.loads(ln)
            except Exception:
                continue
            if isinstance(d, dict):
                out.append(d)
    except Exception:
        pass
    return out


def _clave_clip_desde_archivo(clip_archivo: Any) -> str:
    partes = [p for p in re.split(r"[\\/]+", str(clip_archivo or "")) if p]
    if partes and re.search(r"\.\w{2,4}$", partes[-1]):
        partes = partes[:-1]
    return "/".join(partes[-2:])


def _campeon_desde_clave(clave: str) -> str:
    carpeta = clave.split("/")[0] if "/" in clave else ""
    if not carpeta or carpeta.lower().startswith("partida"):
        return ""
    return re.sub(r"\s*(?:game\s*\d+)?\s*\d{1,2}-\d{1,2}\s*$", "", carpeta, flags=re.I).strip()


def _titulo_desde_clave(clave: str) -> str:
    nombre = clave.split("/")[-1]
    return re.sub(r"^Clip_\d+_", "", nombre).replace("_", " ").strip()


class _Entrada:
    def __init__(self, clave: str) -> None:
        self.clave = clave
        self.video_ids: set[str] = set()
        self.urls: set[str] = set()
        self.tiktok_ids: set[str] = set()
        self.titulos: set[str] = set()
        self.fechas: dict[str, set[str]] = {}
        self.meta: dict[str, Any] = {}

    def meta_publica(self) -> dict[str, Any]:
        return {k: self.meta.get(k) for k in ("campeon", "duracion_s", "gancho_overlay", "cta_overlay", "angulo", "plantilla") if self.meta.get(k) not in (None, "")}


def construir_indice(publicaciones: Path, metricas: Path) -> list[_Entrada]:
    entradas: dict[str, _Entrada] = {}

    def get(clave: str) -> _Entrada:
        if clave not in entradas:
            entradas[clave] = _Entrada(clave)
        return entradas[clave]

    def registrar_url(e: _Entrada, url: Any) -> None:
        if not url:
            return
        e.urls.add(_url_normalizada(url))
        tid = _id_tiktok(url)
        if tid:
            e.tiktok_ids.add(tid)
        yid = _id_youtube(url)
        if yid:
            e.video_ids.add(yid)

    for ev in _leer_jsonl(metricas):
        if ev.get("tipo") in (TIPO_CLIP, TIPO_DIARIO):
            continue
        clave = _clave_clip_desde_archivo(ev.get("clip_archivo"))
        if not clave:
            continue
        e = get(clave)
        for k in ("campeon", "duracion_s", "gancho_overlay", "cta_overlay", "angulo", "plantilla"):
            if ev.get(k) not in (None, ""):
                e.meta[k] = ev[k]
        for k in ("titulo_yt", "titulo", "caption", "evento_texto"):
            if ev.get(k):
                e.titulos.add(normalizar_titulo(ev[k]))
        if ev.get("gancho_overlay"):
            e.titulos.add(normalizar_titulo(ev["gancho_overlay"]))
        if ev.get("video_id"):
            e.video_ids.add(str(ev["video_id"]))
        registrar_url(e, ev.get("url"))

    data = _leer_json(publicaciones)
    clips = data.get("clips") if isinstance(data, dict) else None
    for clave, plats in (clips or {}).items():
        if not isinstance(plats, dict):
            continue
        e = get(str(clave))
        e.meta.setdefault("campeon", _campeon_desde_clave(str(clave)))
        e.titulos.add(normalizar_titulo(_titulo_desde_clave(str(clave))))
        for plat, info in plats.items():
            if not isinstance(info, dict):
                continue
            if info.get("video_id"):
                e.video_ids.add(str(info["video_id"]))
            registrar_url(e, info.get("url"))
            for k in ("titulo", "caption"):
                if info.get(k):
                    e.titulos.add(normalizar_titulo(info[k]))
            if info.get("estado") == "publicado" or info.get("programado_para"):
                f = parse_fecha(info.get("programado_para") or info.get("fecha"))
                if f:
                    e.fechas.setdefault(str(plat).lower(), set()).add(f)
    for e in entradas.values():
        e.titulos.discard("")
    return list(entradas.values())


def vincular_registro(reg: dict, indice: list[_Entrada]) -> tuple[_Entrada | None, str]:
    """Busca la entrada de publicaciones/métricas que corresponde al registro importado."""
    vid = reg.get("video_id")
    if vid:
        for e in indice:
            if vid in e.video_ids:
                return e, "video_id"
    url = reg.get("url")
    if url:
        tid, nu = _id_tiktok(url), _url_normalizada(url)
        for e in indice:
            if (tid and tid in e.tiktok_ids) or (nu and nu in e.urls and "/tiktokstudio/" not in nu):
                return e, "url"
    tit = normalizar_titulo(reg.get("titulo"))
    fecha = reg.get("fecha_publicacion")
    plat = reg.get("fuente")
    if tit:
        exactos = [e for e in indice if tit in e.titulos]
        if not exactos:
            exactos = [
                e for e in indice
                if any(len(t) >= 12 and (t in tit or (len(tit) >= 12 and tit in t)) for t in e.titulos)
            ]
        if len(exactos) > 1 and fecha:
            exactos = [e for e in exactos if fecha in e.fechas.get(plat, set())] or exactos
        if len(exactos) == 1:
            return exactos[0], "titulo"
    if fecha:
        cand = [e for e in indice if fecha in e.fechas.get(plat, set())]
        if len(cand) == 1:
            return cand[0], "fecha"
    return None, ""


def _clasificar_angulo(texto: str) -> str:
    try:
        import titulos_ia as _ti

        return str(_ti.clasificar_angulo_copy(texto))
    except Exception:
        return ""


def _detectar_plantilla(texto: str) -> str:
    try:
        import titulos_ia as _ti

        return str(_ti.detectar_patron_plantilla(texto) or "")
    except Exception:
        return ""


def enriquecer_registro(reg: dict, indice: list[_Entrada]) -> dict:
    e, metodo = vincular_registro(reg, indice)
    reg["vinculo"] = metodo or None
    reg["clip_clave"] = e.clave if e else None
    if e is not None:
        for k, v in e.meta_publica().items():
            if reg.get(k) in (None, ""):
                reg[k] = v
    texto = reg.get("gancho_overlay") or reg.get("titulo") or ""
    if texto:
        reg.setdefault("angulo", None)
        if not reg.get("angulo"):
            reg["angulo"] = _clasificar_angulo(texto) or None
        if not reg.get("plantilla"):
            reg["plantilla"] = _detectar_plantilla(texto) or None
    return reg


# --------------------------------------------------------------------------- Persistencia idempotente
def _sin_volatiles(reg: dict) -> dict:
    return {k: v for k, v in reg.items() if k != "importado_en"}


def guardar_registros(registros: list[dict], destino: Path) -> dict[str, int]:
    """Upsert por 'clave' en un JSONL. Reimportar el mismo CSV no duplica ni reescribe de más."""
    existentes = _leer_jsonl(destino)
    orden: list[str] = []
    por_clave: dict[str, dict] = {}
    for r in existentes:
        c = r.get("clave")
        if not c:
            continue
        if c not in por_clave:
            orden.append(c)
        por_clave[c] = r
    nuevos = actualizados = sin_cambios = 0
    ahora = datetime.now().isoformat(timespec="seconds")
    for r in registros:
        c = r["clave"]
        previo = por_clave.get(c)
        if previo is None:
            nuevos += 1
            orden.append(c)
            por_clave[c] = {**r, "importado_en": ahora}
        elif _sin_volatiles(previo) == _sin_volatiles(r):
            sin_cambios += 1
        else:
            actualizados += 1
            por_clave[c] = {**r, "importado_en": ahora}
    if nuevos or actualizados:
        destino.parent.mkdir(parents=True, exist_ok=True)
        tmp = destino.with_name(destino.name + ".tmp")
        tmp.write_text(
            "".join(json.dumps(por_clave[c], ensure_ascii=False) + "\n" for c in orden), encoding="utf-8"
        )
        os.replace(tmp, destino)
    return {"nuevos": nuevos, "actualizados": actualizados, "sin_cambios": sin_cambios}


def importar_csv(
    ruta: Path | str,
    fuente: str | None = None,
    base_dir: Path | str | None = None,
    destino: Path | str | None = None,
    publicaciones_path: Path | str | None = None,
    metricas_path: Path | str | None = None,
    persistir: bool = True,
    ahora: date | datetime | None = None,
) -> dict[str, Any]:
    """Importa un CSV/ZIP/carpeta de TikTok Studio o YouTube Studio. Devuelve un resumen."""
    rutas = _rutas(base_dir, destino, publicaciones_path, metricas_path)
    resumen: dict[str, Any] = {
        "ok": False, "archivos": [], "registros": 0, "diarios": 0, "vinculados": 0,
        "nuevos": 0, "actualizados": 0, "sin_cambios": 0, "omitidos": [], "errores": [],
        "destino": str(rutas["destino"]), "detalle": [],
    }
    p = Path(str(ruta).strip().strip('"'))
    if not p.exists():
        resumen["errores"].append(f"No existe la ruta: {p}")
        return resumen
    clips: list[dict] = []
    diarios: list[dict] = []
    try:
        for nombre, datos, pista in _iterar_csvs(p):
            try:
                r = parsear_csv_texto(_decodificar(datos), nombre, fuente, pista, ahora)
            except Exception as ex:
                resumen["errores"].append(f"{nombre}: {ex}")
                continue
            if r["fuente"] == "desconocido" or not (r["clips"] or r["diario"]):
                resumen["omitidos"].append(nombre)
                continue
            resumen["archivos"].append({"archivo": nombre, "fuente": r["fuente"], "clips": len(r["clips"]), "diario": len(r["diario"])})
            clips.extend(r["clips"])
            diarios.extend(r["diario"])
    except (zipfile.BadZipFile, OSError) as ex:
        resumen["errores"].append(f"No se pudo leer {p.name}: {ex}")
        return resumen
    indice = construir_indice(rutas["publicaciones"], rutas["metricas"]) if clips else []
    # Deduplicar dentro del mismo import (última aparición gana).
    unicos: dict[str, dict] = {}
    for reg in clips:
        unicos[reg["clave"]] = enriquecer_registro(reg, indice)
    for reg in diarios:
        unicos[reg["clave"]] = reg
    registros = list(unicos.values())
    resumen["registros"] = sum(1 for r in registros if r["tipo"] == TIPO_CLIP)
    resumen["diarios"] = sum(1 for r in registros if r["tipo"] == TIPO_DIARIO)
    resumen["vinculados"] = sum(1 for r in registros if r.get("clip_clave"))
    resumen["detalle"] = registros
    if persistir and registros:
        resumen.update(guardar_registros(registros, rutas["destino"]))
    resumen["ok"] = bool(registros)
    if not registros and not resumen["errores"]:
        resumen["errores"].append("No se encontraron filas de clips válidas (revisá que sea un CSV de TikTok/YouTube Studio).")
    return resumen


# --------------------------------------------------------------------------- Insights
def cargar_registros_analytics(
    base_dir: Path | str | None = None,
    destino: Path | str | None = None,
    metricas_path: Path | str | None = None,
    incluir_metricas: bool = True,
) -> list[dict]:
    """Registros importados + eventos de metricas_clips.jsonl con vistas_24h (sin duplicar clips)."""
    rutas = _rutas(base_dir, destino, None, metricas_path)
    regs = [r for r in _leer_jsonl(rutas["destino"]) if r.get("tipo") in (TIPO_CLIP, TIPO_DIARIO)]
    if incluir_metricas:
        vistos = {r.get("clip_clave") for r in regs if r.get("tipo") == TIPO_CLIP and r.get("clip_clave")}
        for ev in _leer_jsonl(rutas["metricas"]):
            m = ev.get("metricas") if isinstance(ev.get("metricas"), dict) else {}
            vistas = parse_entero(m.get("vistas_24h"))
            clave = _clave_clip_desde_archivo(ev.get("clip_archivo"))
            if vistas is None or not clave or clave in vistos:
                continue
            vistos.add(clave)
            regs.append(
                {
                    "tipo": TIPO_CLIP, "fuente": ev.get("plataforma") or "metricas", "clave": f"metricas:{clave}",
                    "clip_clave": clave, "titulo": ev.get("titulo_yt") or "", "vistas": vistas,
                    "comentarios": parse_entero(m.get("comentarios")), "likes": parse_entero(m.get("likes")),
                    "compartidos": parse_entero(m.get("compartidos")),
                    "fecha_publicacion": parse_fecha(ev.get("fecha")),
                    "duracion_s": ev.get("duracion_s"), "campeon": ev.get("campeon"),
                    "gancho_overlay": ev.get("gancho_overlay"), "cta_overlay": ev.get("cta_overlay"),
                    "angulo": ev.get("angulo"),
                }
            )
    return regs


def clasificar_tipo_gancho(texto: Any, angulo: str | None = None) -> str:
    """'pregunta' si tiene signo de pregunta, 'desventaja' si el ángulo lo es, si no 'descriptivo'."""
    s = str(texto or "")
    if "?" in s or "¿" in s:
        return "pregunta"
    ang = angulo or _clasificar_angulo(s)
    if ang == "desventaja" or re.search(r"\b[1-5]\s?v\s?[1-5]\b", s.lower()):
        return "desventaja"
    return "descriptivo"


def rango_duracion(d: Any) -> str | None:
    n = parse_numero(d, solo_decimal=True)
    if n is None or n <= 0:
        return None
    r = round(n)
    if r <= 20:
        return "<=20s"
    if r <= 29:
        return "21-29s"
    if r <= 36:
        return "30-36s"
    return "37s+"


def _suma(vals: Iterable[Any]) -> int:
    return int(sum(v for v in vals if isinstance(v, (int, float))))


def _engagement(regs: list[dict]) -> float:
    base = [r for r in regs if (r.get("vistas") or 0) > 0]
    vistas = _suma(r.get("vistas") for r in base)
    inter = _suma((r.get("likes") or 0) + (r.get("comentarios") or 0) + (r.get("compartidos") or 0) for r in base)
    return round(inter / vistas * 100.0, 2) if vistas else 0.0


def _grupo(nombre: str, regs: list[dict]) -> dict[str, Any]:
    con_v = [r for r in regs if isinstance(r.get("vistas"), (int, float))]
    prom = round(_suma(r["vistas"] for r in con_v) / len(con_v), 1) if con_v else 0.0
    g: dict[str, Any] = {"grupo": nombre, "n": len(regs), "prom_vistas": prom, "engagement_pct": _engagement(regs)}
    vi = [r["vistas_interesadas"] for r in regs if isinstance(r.get("vistas_interesadas"), (int, float))]
    if vi:
        g["prom_vistas_interesadas"] = round(sum(vi) / len(vi), 1)
    return g


def _agrupar(regs: list[dict], clave_fn, orden: tuple[str, ...] | None = None) -> list[dict]:
    grupos: dict[str, list[dict]] = {}
    for r in regs:
        k = clave_fn(r)
        if k:
            grupos.setdefault(str(k), []).append(r)
    items = [_grupo(k, v) for k, v in grupos.items()]
    if orden:
        items.sort(key=lambda g: orden.index(g["grupo"]) if g["grupo"] in orden else 99)
    else:
        items.sort(key=lambda g: -g["prom_vistas"])
    return items


def _prom_vistas(regs: list[dict]) -> float:
    return _grupo("", regs)["prom_vistas"]


def _pct(a: float, b: float) -> int:
    return int(round((a / b - 1.0) * 100)) if b else 0


def _ritmo_diario(regs: list[dict]) -> list[dict]:
    por_dia: dict[tuple[str, str], int] = {}
    for r in regs:
        if r.get("fecha_publicacion"):
            k = (str(r.get("fuente")), r["fecha_publicacion"])
            por_dia[k] = por_dia.get(k, 0) + 1

    def etiqueta(r: dict) -> str | None:
        if not r.get("fecha_publicacion"):
            return None
        return "1-2/día" if por_dia[(str(r.get("fuente")), r["fecha_publicacion"])] <= 2 else "3+/día"

    return _agrupar(regs, etiqueta, ("1-2/día", "3+/día"))


def generar_insights_analytics(
    registros: list[dict] | None = None,
    base_dir: Path | str | None = None,
    destino: Path | str | None = None,
    metricas_path: Path | str | None = None,
    min_muestra: int = MIN_MUESTRA,
) -> dict[str, Any]:
    """Calcula resumen, cruces y recomendaciones. Sin datos devuelve un resultado neutro."""
    if registros is None:
        registros = cargar_registros_analytics(base_dir, destino, metricas_path)
    clips = [r for r in registros if r.get("tipo", TIPO_CLIP) == TIPO_CLIP and isinstance(r.get("vistas"), (int, float))]
    diarios = [r for r in registros if r.get("tipo") == TIPO_DIARIO]
    vacio: dict[str, Any] = {
        "hay_datos": False, "n_clips": 0, "resumen": {}, "por_plataforma": [], "por_duracion": [],
        "por_campeon": [], "por_gancho": [], "por_angulo": [], "por_frecuencia": [],
        "recomendaciones": ["Todavía no hay datos: importá un CSV de TikTok Studio o YouTube Studio para ver insights."],
    }
    if not clips:
        vacio["texto"] = formatear_insights_texto(vacio)
        return vacio

    for r in clips:
        r.setdefault("_gancho_tipo", clasificar_tipo_gancho(r.get("gancho_overlay") or r.get("titulo"), r.get("angulo")))
    vistas = _suma(r["vistas"] for r in clips)
    prom = _prom_vistas(clips)
    follows = _suma(r.get("follows") for r in clips) or _suma(r.get("follows") for r in diarios)
    subs = _suma(r.get("suscriptores") for r in clips) or _suma(r.get("suscriptores") for r in diarios)
    resumen = {
        "vistas_total": vistas,
        "vistas_interesadas_total": _suma(r.get("vistas_interesadas") for r in clips) or None,
        "prom_vistas": prom,
        "likes": _suma(r.get("likes") for r in clips),
        "comentarios": _suma(r.get("comentarios") for r in clips),
        "compartidos": _suma(r.get("compartidos") for r in clips),
        "engagement_pct": _engagement(clips),
        "follows": follows or None,
        "suscriptores": subs or None,
    }
    por_dur = _agrupar(clips, lambda r: rango_duracion(r.get("duracion_s")), RANGOS_DURACION)
    por_gancho = _agrupar(clips, lambda r: r["_gancho_tipo"], TIPOS_GANCHO)
    por_frec = _ritmo_diario(clips)

    recs: list[str] = []

    def comparar(titulo_si: str, titulo_no: str, sub: list[dict], resto: list[dict], mejor_msg: str, peor_msg: str) -> None:
        if len(sub) < min_muestra or len(resto) < min_muestra:
            return
        a, b = _prom_vistas(sub), _prom_vistas(resto)
        if b <= 0:
            return
        delta = _pct(a, b)
        datos = f"{titulo_si}: {a:,.0f} vistas prom. (n={len(sub)}) vs {titulo_no}: {b:,.0f} (n={len(resto)})".replace(",", ".")
        if a / b >= UMBRAL_MEJOR:
            recs.append(f"{mejor_msg} (+{delta}%). {datos}.")
        elif a / b <= UMBRAL_PEOR:
            recs.append(f"{peor_msg} ({delta}%). {datos}.")

    con_dur = [r for r in clips if parse_numero(r.get("duracion_s"), solo_decimal=True)]
    cortos = [r for r in con_dur if round(float(parse_numero(r["duracion_s"], solo_decimal=True))) <= 22]
    largos = [r for r in con_dur if r not in cortos]
    comparar("≤22 s", ">22 s", cortos, largos,
             "Los clips de 22 s o menos rinden más: priorizá cortes cortos (menos pre/post-roll)",
             "Los clips de 22 s o menos rinden menos: no recortes de más, dejá que la jugada respire")
    mejores = [g for g in por_dur if g["n"] >= min_muestra and prom and g["prom_vistas"] / prom >= UMBRAL_MEJOR]
    if mejores:
        m = max(mejores, key=lambda g: g["prom_vistas"])
        recs.append(f"El rango de duración {m['grupo']} es el mejor ({m['prom_vistas']:,.0f} vistas prom., n={m['n']}).".replace(",", "."))
    pregunta = [r for r in clips if r["_gancho_tipo"] == "pregunta"]
    comparar("gancho con pregunta", "resto", pregunta, [r for r in clips if r not in pregunta],
             "Los ganchos con pregunta superan al resto: usá más preguntas en el overlay",
             "Los ganchos con pregunta rinden menos que los descriptivos: probá ganchos afirmativos")
    desv = [r for r in clips if r["_gancho_tipo"] == "desventaja"]
    comparar("gancho de desventaja (1v2, 1 de vida…)", "resto", desv, [r for r in clips if r not in desv],
             "Los ganchos de desventaja funcionan mejor: destacá el 1vX o la vida mínima desde el segundo 0",
             "Los ganchos de desventaja no están rindiendo mejor: no los fuerces si la jugada no lo justifica")
    tres = [r for r in clips if _ritmo_etiqueta(r, clips) == "3+/día"]
    uno_dos = [r for r in clips if _ritmo_etiqueta(r, clips) == "1-2/día"]
    if len(tres) >= min_muestra and len(uno_dos) >= min_muestra:
        a, b = _prom_vistas(tres), _prom_vistas(uno_dos)
        if b > 0 and a / b <= UMBRAL_PEOR:
            recs.append(
                f"Subir 3+ clips el mismo día baja el promedio ({_pct(a, b)}%: {a:,.0f} vs {b:,.0f} vistas). Limitá a 1-2 por día.".replace(",", ".")
            )
        elif b > 0 and a / b >= UMBRAL_MEJOR:
            recs.append(f"Los días con 3+ clips rinden más (+{_pct(a, b)}%): mantené ese ritmo.")
    por_camp = _agrupar([r for r in clips if r.get("campeon")], lambda r: r.get("campeon"))
    aptos = [g for g in por_camp if g["n"] >= min_muestra]
    if aptos and prom:
        top = aptos[0]
        if top["prom_vistas"] / prom >= UMBRAL_MEJOR:
            recs.append(f"{top['grupo']} es tu campeón más fuerte ({top['prom_vistas']:,.0f} vistas prom., n={top['n']}): grabá más partidas con él.".replace(",", "."))
        if len(aptos) > 1 and aptos[-1]["prom_vistas"] / prom <= UMBRAL_PEOR:
            recs.append(f"{aptos[-1]['grupo']} rinde por debajo del promedio ({aptos[-1]['prom_vistas']:,.0f} vistas, n={aptos[-1]['n']}): elegí mejor sus jugadas.".replace(",", "."))
    if not recs:
        recs.append("Aún no hay diferencias claras entre grupos; seguí importando CSV para tener más muestra.")

    res = {
        "hay_datos": True, "n_clips": len(clips), "resumen": resumen,
        "por_plataforma": _agrupar(clips, lambda r: r.get("fuente")),
        "por_duracion": por_dur, "por_campeon": por_camp, "por_gancho": por_gancho,
        "por_angulo": _agrupar(clips, lambda r: r.get("angulo")), "por_frecuencia": por_frec,
        "recomendaciones": recs,
    }
    for r in clips:
        r.pop("_gancho_tipo", None)
    res["texto"] = formatear_insights_texto(res)
    return res


def _ritmo_etiqueta(reg: dict, regs: list[dict]) -> str | None:
    if not reg.get("fecha_publicacion"):
        return None
    n = sum(1 for r in regs if r.get("fecha_publicacion") == reg["fecha_publicacion"] and r.get("fuente") == reg.get("fuente"))
    return "1-2/día" if n <= 2 else "3+/día"


def formatear_insights_texto(ins: dict) -> str:
    """Texto plano en español para consola/UI."""
    lineas: list[str] = []
    r = ins.get("resumen") or {}
    if r:
        lineas.append(
            f"{ins.get('n_clips', 0)} clips · {r['vistas_total']:,} vistas · prom. {r['prom_vistas']:,.0f} · "
            f"engagement {r['engagement_pct']}%".replace(",", ".")
        )
        if r.get("vistas_interesadas_total"):
            lineas.append(f"Vistas interesadas: {r['vistas_interesadas_total']:,}".replace(",", "."))
        if r.get("follows") or r.get("suscriptores"):
            lineas.append(f"Seguidores nuevos: {r.get('follows') or 0} · Suscriptores: {r.get('suscriptores') or 0}")
    for titulo, clave in (("Duración", "por_duracion"), ("Gancho", "por_gancho"), ("Ritmo diario", "por_frecuencia"), ("Campeón", "por_campeon")):
        grupos = ins.get(clave) or []
        if grupos:
            lineas.append(f"{titulo}: " + " | ".join(f"{g['grupo']} {g['prom_vistas']:,.0f} (n={g['n']})".replace(",", ".") for g in grupos[:6]))
    lineas.append("Recomendaciones:")
    lineas.extend(f"• {x}" for x in ins.get("recomendaciones") or [])
    return "\n".join(lineas)


# --------------------------------------------------------------------------- Pesos para estilo/títulos
def pesos_neutros() -> dict[str, Any]:
    return {
        "hay_datos": False, "n": 0,
        "pesos_angulo": {a: 1.0 for a in ANGULOS},
        "pesos_gancho": {t: 1.0 for t in TIPOS_GANCHO},
        "pesos_campeon": {}, "duracion_ideal_max_s": None,
    }


def obtener_pesos_analytics(
    base_dir: Path | str | None = None,
    registros: list[dict] | None = None,
    destino: Path | str | None = None,
    min_muestra: int = MIN_MUESTRA,
) -> dict[str, Any]:
    """Pesos suaves (0.7–1.4) por ángulo/gancho/campeón. Neutros (1.0) si no hay CSV importados."""
    pesos = pesos_neutros()
    try:
        regs = registros if registros is not None else cargar_registros_analytics(base_dir, destino, incluir_metricas=False)
        clips = [r for r in regs if r.get("tipo", TIPO_CLIP) == TIPO_CLIP and isinstance(r.get("vistas"), (int, float))]
        if len(clips) < min_muestra:
            return pesos
        prom = _prom_vistas(clips)
        if prom <= 0:
            return pesos

        def peso(g: dict) -> float:
            return round(min(1.4, max(0.7, g["prom_vistas"] / prom)), 3) if g["n"] >= min_muestra else 1.0

        for g in _agrupar(clips, lambda r: r.get("angulo")):
            if g["grupo"] in pesos["pesos_angulo"]:
                pesos["pesos_angulo"][g["grupo"]] = peso(g)
        for g in _agrupar(clips, lambda r: clasificar_tipo_gancho(r.get("gancho_overlay") or r.get("titulo"), r.get("angulo"))):
            if g["grupo"] in pesos["pesos_gancho"]:
                pesos["pesos_gancho"][g["grupo"]] = peso(g)
        pesos["pesos_campeon"] = {g["grupo"]: peso(g) for g in _agrupar([r for r in clips if r.get("campeon")], lambda r: r.get("campeon"))}
        durs = [g for g in _agrupar(clips, lambda r: rango_duracion(r.get("duracion_s"))) if g["n"] >= min_muestra]
        if durs:
            top = max(durs, key=lambda g: g["prom_vistas"])["grupo"]
            pesos["duracion_ideal_max_s"] = {"<=20s": 20.0, "21-29s": 29.0, "30-36s": 36.0, "37s+": None}[top]
        pesos["hay_datos"] = True
        pesos["n"] = len(clips)
    except Exception:
        return pesos_neutros()
    return pesos


__all__ = [
    "importar_csv", "parsear_csv_texto", "generar_insights_analytics", "obtener_pesos_analytics",
    "cargar_registros_analytics", "formatear_insights_texto", "clasificar_tipo_gancho", "rango_duracion",
    "parse_numero", "parse_entero", "parse_porcentaje", "parse_duracion", "parse_fecha",
]
