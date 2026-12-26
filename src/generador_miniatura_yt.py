"""generador_miniatura_yt.py - Generador de miniaturas 1280x720 para Videos Largos de YouTube.

Compone miniaturas 1280x720 con Pillow usando assets oficiales de Riot (Data Dragon),
eco frio parametrizado o frame del VOD, supersampling 2x en texto, soporte de skins y 0 a 4 items.
"""
from __future__ import annotations

import base64
import colorsys
import functools
import json
import os
import re
import subprocess
import tempfile
import time
import urllib.request
from io import BytesIO
from pathlib import Path
from typing import Any

from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

MINIATURA_W = 1280
MINIATURA_H = 720
DDRAGON_VERSIONS_URL = "https://ddragon.leagueoflegends.com/api/versions.json"
DDRAGON_VERSION_TTL_S = 48 * 3600
YOUTUBE_THUMB_MAX_BYTES = 1_950_000

FACE_Y_OVERRIDES: dict[str, float] = {
    "Kalista": 0.28,
    "Rumble": 0.34,
    "KSante": 0.26,
}

PLANTILLAS_DEFAULT: list[dict[str, Any]] = [
    {
        "nombre": "stat_item",
        "descripcion": "Campeon a la derecha, eco frio en el hueco central, texto 2x arriba izq y badge/items abajo izq.",
        "lado_sujeto": "derecha",
        "posicion_texto": "arriba_izq",
        "color_texto": "#FFD400",
        "color_acento": "#FF3B30",
        "mostrar_badge": True,
        "angulo_texto": -2.5,
    },
    {
        "nombre": "matchup_duelo",
        "descripcion": "Campeon propio a la derecha y rival a la izquierda con texto grande centrado arriba.",
        "lado_sujeto": "ambos",
        "posicion_texto": "arriba_centro",
        "color_texto": "#FFFFFF",
        "color_acento": "#F5B800",
        "mostrar_badge": False,
        "angulo_texto": -1.5,
    },
    {
        "nombre": "reaccion_texto",
        "descripcion": "Texto de impacto a la izquierda y reaccion/campeon a la derecha sobre fondo del VOD.",
        "lado_sujeto": "derecha",
        "posicion_texto": "centro_izq",
        "color_texto": "#FFFFFF",
        "color_acento": "#00E5FF",
        "mostrar_badge": True,
        "angulo_texto": -2.5,
    },
]

_DDRAGON_ALIASES = {
    "wukong": "MonkeyKing",
    "ksante": "KSante",
    "k'sante": "KSante",
    "khazix": "Khazix",
    "kha'zix": "Khazix",
    "chogath": "Chogath",
    "cho'gath": "Chogath",
    "kaisa": "Kaisa",
    "kai'sa": "Kaisa",
    "velkoz": "Velkoz",
    "vel'koz": "Velkoz",
    "kogmaw": "KogMaw",
    "kog'maw": "KogMaw",
    "reksai": "RekSai",
    "rek'sai": "RekSai",
    "belveth": "Belveth",
    "bel'veth": "Belveth",
    "leblanc": "Leblanc",
    "drmundo": "DrMundo",
    "dr.mundo": "DrMundo",
    "masteryi": "MasterYi",
    "missfortune": "MissFortune",
    "twistedfate": "TwistedFate",
    "tahmkench": "TahmKench",
    "aurelionsol": "AurelionSol",
    "jarvaniv": "JarvanIV",
    "leesin": "LeeSin",
    "xinzhao": "XinZhao",
    "renataglasc": "Renata",
    "nunu": "Nunu",
    "nunu&willump": "Nunu",
}


def normalizar_id_campeon(nombre: str) -> str:
    limpio = re.sub(r"[^a-zA-Z0-9]", "", (nombre or "").strip())
    clave = limpio.lower()
    if clave in _DDRAGON_ALIASES:
        return _DDRAGON_ALIASES[clave]
    if not limpio:
        return "Aatrox"
    return limpio[0].upper() + limpio[1:]


def _escribir_atomico_bytes(destino: Path, data: bytes) -> None:
    destino.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=destino.stem + "_", suffix=".tmp", dir=str(destino.parent))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp_name, destino)
    except Exception:
        try:
            Path(tmp_name).unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _http_get_bytes(url: str, timeout: int = 12) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "ClipsLoL/4.2"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def obtener_version_ddragon(cache_dir: Path) -> str:
    cache_dir.mkdir(parents=True, exist_ok=True)
    meta = cache_dir / "version.txt"
    cached_version = ""
    if meta.exists():
        try:
            cached_version = meta.read_text(encoding="utf-8").strip()
            if cached_version and (time.time() - meta.stat().st_mtime) < DDRAGON_VERSION_TTL_S:
                return cached_version
        except OSError:
            pass
    try:
        data = json.loads(_http_get_bytes(DDRAGON_VERSIONS_URL).decode("utf-8"))
        version = str(data[0])
        _escribir_atomico_bytes(meta, version.encode("utf-8"))
        return version
    except Exception:
        return cached_version or "14.24.1"


def listar_campeones_ddragon(cache_dir: Path) -> list[tuple[str, str]]:
    """Lista (champ_id, nombre_visible) de todos los campeones desde Data Dragon con cache local."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    meta = cache_dir / "campeones_es_AR.json"
    if meta.exists():
        try:
            raw_list = json.loads(meta.read_text(encoding="utf-8"))
            if isinstance(raw_list, list) and raw_list:
                return [(str(x[0]), str(x[1])) for x in raw_list]
        except Exception:
            meta.unlink(missing_ok=True)
    version = obtener_version_ddragon(cache_dir)
    url = f"https://ddragon.leagueoflegends.com/cdn/{version}/data/es_AR/champion.json"
    try:
        data = json.loads(_http_get_bytes(url).decode("utf-8"))
        champs = sorted(
            ((str(k), str(v.get("name", k))) for k, v in data.get("data", {}).items()),
            key=lambda x: x[1].lower(),
        )
        _escribir_atomico_bytes(meta, json.dumps(champs, ensure_ascii=False).encode("utf-8"))
        return champs
    except Exception:
        return [("Kalista", "Kalista"), ("Rumble", "Rumble"), ("KSante", "K'Sante"), ("Aatrox", "Aatrox")]


def listar_skins_campeon(campeon: str, cache_dir: Path) -> list[tuple[int, str]]:
    champ_id = normalizar_id_campeon(campeon)
    cache_dir.mkdir(parents=True, exist_ok=True)
    # Sufijo v2 invalida caches viejos que incluian cromas (parentSkin)
    meta = cache_dir / f"{champ_id}_skins_v2.json"
    if meta.exists():
        try:
            return [(int(x[0]), str(x[1])) for x in json.loads(meta.read_text(encoding="utf-8"))]
        except Exception:
            meta.unlink(missing_ok=True)
    version = obtener_version_ddragon(cache_dir)
    url = f"https://ddragon.leagueoflegends.com/cdn/{version}/data/es_AR/champion/{champ_id}.json"
    try:
        data = json.loads(_http_get_bytes(url).decode("utf-8"))
        skins = [
            (int(sk["num"]), "Base" if sk["num"] == 0 else str(sk["name"]))
            for sk in data["data"][champ_id]["skins"]
            if sk.get("parentSkin") is None
        ]
        _escribir_atomico_bytes(meta, json.dumps(skins, ensure_ascii=False).encode("utf-8"))
        return skins
    except Exception:
        return [(0, "Base")]


def cargar_catalogo_items(cache_dir: Path, idioma: str = "es_AR") -> dict[str, str]:
    cache_dir.mkdir(parents=True, exist_ok=True)
    idioma = idioma if re.fullmatch(r"[a-z]{2}_[A-Z]{2}", str(idioma or "")) else "es_AR"
    meta = cache_dir / f"items_{idioma}.json"
    if meta.exists():
        try:
            return json.loads(meta.read_text(encoding="utf-8"))
        except Exception:
            meta.unlink(missing_ok=True)
    version = obtener_version_ddragon(cache_dir)
    url = f"https://ddragon.leagueoflegends.com/cdn/{version}/data/{idioma}/item.json"
    try:
        raw = json.loads(_http_get_bytes(url).decode("utf-8"))
        catalogo = {
            str(k): str(v.get("name", ""))
            for k, v in raw.get("data", {}).items()
            if (
                v.get("maps", {}).get("11", True)
                and v.get("name")
                and v.get("inStore", True) is not False
                and not v.get("requiredChampion")
            )
        }
        _escribir_atomico_bytes(meta, json.dumps(catalogo, ensure_ascii=False).encode("utf-8"))
        return catalogo
    except Exception:
        return {}


# Apodos comunes de la comunidad -> fragmento del nombre oficial en ingles (en_US)
ITEM_APODOS: dict[str, str] = {
    "bork": "blade of the ruined king",
    "botrk": "blade of the ruined king",
    "dcap": "rabadon",
    "rabadon": "rabadon",
    "ie": "infinity edge",
    "ldr": "lord dominik",
    "zhonya": "zhonya",
    "gb": "youmuu",
    "ga": "guardian angel",
    "bt": "bloodthirster",
    "bc": "black cleaver",
    "tf": "trinity force",
    "triforce": "trinity force",
    "sterak": "sterak",
    "rfc": "rapid firecannon",
    "pd": "phantom dancer",
    "qss": "quicksilver",
    "mejai": "mejai",
    "liandry": "liandry",
    "ludens": "luden",
    "void": "void staff",
    "shojin": "spear of shojin",
    "sunfire": "sunfire",
    "thornmail": "thornmail",
    "randuin": "randuin",
    "titanic": "titanic hydra",
    "hydra": "hydra",
    "eclipse": "eclipse",
    "collector": "the collector",
    "nashor": "nashor",
    "rylai": "rylai",
    "morello": "morellonomicon",
    "shiv": "statikk shiv",
    "kraken": "kraken slayer",
    "botas": "boots",
}


def buscar_items_bilingue(
    consulta: str,
    catalogo_es: dict[str, str],
    catalogo_en: dict[str, str] | None = None,
    limite: int = 8,
) -> list[tuple[str, str]]:
    """Busca items por nombre en espanol, en ingles o por apodo (bork, dcap, ie...). Devuelve (id, nombre_es)."""
    def _norm(t: str) -> str:
        import unicodedata as _ud
        n = _ud.normalize("NFKD", str(t or "").strip().lower())
        return "".join(ch for ch in n if not _ud.combining(ch))

    q = _norm(consulta)
    if len(q) < 2 or not catalogo_es:
        return []
    en = catalogo_en or {}
    apodo = ITEM_APODOS.get(q.replace(" ", ""))
    exactos: list[tuple[str, str]] = []
    parciales: list[tuple[str, str]] = []
    vistos: set[str] = set()
    for iid, nom in catalogo_es.items():
        nom_es = _norm(nom)
        nom_en = _norm(en.get(str(iid), ""))
        if nom_es in vistos:
            continue
        hit_apodo = bool(apodo and apodo in nom_en)
        if hit_apodo or q in nom_es or (nom_en and q in nom_en):
            vistos.add(nom_es)
            (exactos if hit_apodo or nom_es.startswith(q) or nom_en.startswith(q) else parciales).append((str(iid), str(nom)))
    return (exactos + parciales)[: max(1, int(limite))]


def descargar_splash_campeon(campeon: str, cache_dir: Path, centered: bool = True, skin_id: int = 0) -> Image.Image | None:
    champ_id = normalizar_id_campeon(campeon)
    cache_dir.mkdir(parents=True, exist_ok=True)
    sufijo = "centered" if centered else "splash"
    local = cache_dir / f"{champ_id}_{skin_id}_{sufijo}.jpg"
    if local.exists():
        try:
            with Image.open(local) as im:
                return im.convert("RGBA")
        except Exception:
            local.unlink(missing_ok=True)

    candidatos: list[tuple[str, Path]] = []
    if centered:
        candidatos.append((f"https://ddragon.leagueoflegends.com/cdn/img/champion/centered/{champ_id}_{skin_id}.jpg", local))
    candidatos.append((f"https://ddragon.leagueoflegends.com/cdn/img/champion/splash/{champ_id}_{skin_id}.jpg", local if not centered else cache_dir / f"{champ_id}_{skin_id}_splash.jpg"))
    if skin_id != 0:
        # Guardar fallback base bajo skin_id=0 para no envenenar el cache de la skin pedida
        candidatos.append((f"https://ddragon.leagueoflegends.com/cdn/img/champion/splash/{champ_id}_0.jpg", cache_dir / f"{champ_id}_0_splash.jpg"))

    for url, destino in candidatos:
        try:
            raw = _http_get_bytes(url)
            with Image.open(BytesIO(raw)) as im:
                rgba = im.convert("RGBA")
            _escribir_atomico_bytes(destino, raw)
            return rgba
        except Exception:
            continue
    return None


def extraer_frame_vod(vod_path: str | Path, segundo: float = 120.0, ffmpeg_bin: str = "ffmpeg") -> Image.Image | None:
    vp = Path(vod_path)
    if not vp.exists():
        return None
    fd, tmp_name = tempfile.mkstemp(prefix="clipslol_thumb_bg_", suffix=".jpg")
    os.close(fd)
    tmp_jpg = Path(tmp_name)
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if os.name == "nt" else 0
    try:
        cmd = [
            ffmpeg_bin, "-y", "-ss", str(max(0.0, float(segundo))),
            "-i", str(vp), "-frames:v", "1", "-q:v", "2", str(tmp_jpg),
        ]
        subprocess.run(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=20,
            check=False,
            creationflags=creationflags,
        )
        if tmp_jpg.exists() and tmp_jpg.stat().st_size > 0:
            with Image.open(tmp_jpg) as im:
                return im.convert("RGB")
    except Exception:
        pass
    finally:
        tmp_jpg.unlink(missing_ok=True)
    return None


def descargar_icono_item(item_id: int | str, cache_dir: Path) -> Image.Image | None:
    item_str = re.sub(r"[^0-9]", "", str(item_id or ""))
    if not item_str:
        return None
    cache_dir.mkdir(parents=True, exist_ok=True)
    local = cache_dir / f"item_{item_str}.png"
    if local.exists():
        try:
            with Image.open(local) as im:
                return im.convert("RGBA")
        except Exception:
            local.unlink(missing_ok=True)
    version = obtener_version_ddragon(cache_dir)
    url = f"https://ddragon.leagueoflegends.com/cdn/{version}/img/item/{item_str}.png"
    try:
        raw = _http_get_bytes(url)
        with Image.open(BytesIO(raw)) as im:
            rgba = im.convert("RGBA")
        _escribir_atomico_bytes(local, raw)
        return rgba
    except Exception:
        return None


@functools.lru_cache(maxsize=1)
def _resolver_ruta_fuente() -> str | None:
    candidatos = [
        "Anton-Regular.ttf",
        "Montserrat-ExtraBold.ttf",
        "impact.ttf",
        "C:/Windows/Fonts/impact.ttf",
        "C:/Windows/Fonts/arialbd.ttf",
        "arialbd.ttf",
        "arial.ttf",
    ]
    for cand in candidatos:
        try:
            ImageFont.truetype(cand, 32)
            return cand
        except Exception:
            continue
    return None


def _cargar_fuente(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    # Respetar la fuente global configurada en el panel de Estilo de Textos si no es "sistema"
    try:
        import render_graficos as _rg_yt
        est_yt = _rg_yt.obtener_estilo_texto_activo()
        if str(est_yt.get("fuente") or "sistema") != "sistema":
            f_glob = _rg_yt._cargar_fuente_overlay(int(size), estilo_texto=est_yt)
            if f_glob is not None:
                return f_glob
    except Exception:
        pass
    ruta = _resolver_ruta_fuente()
    if ruta:
        try:
            return ImageFont.truetype(ruta, int(size))
        except Exception:
            pass
    return ImageFont.load_default()


def _hex_a_rgba(color: str, alpha: int = 255) -> tuple[int, int, int, int]:
    c = (color or "#FFFFFF").strip().lstrip("#")
    if len(c) == 3:
        c = "".join(ch * 2 for ch in c)
    try:
        return (int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16), alpha)
    except Exception:
        return (255, 255, 255, alpha)


def _cover_resize(
    img: Image.Image,
    target_w: int,
    target_h: int,
    focal_x: float = 0.5,
    focal_y: float = 0.18,
) -> Image.Image:
    w, h = img.size
    escala = max(target_w / max(w, 1), target_h / max(h, 1))
    nw, nh = int(round(w * escala)), int(round(h * escala))
    resized = img.resize((nw, nh), Image.Resampling.LANCZOS)
    fx = min(max(float(focal_x), 0.0), 1.0)
    fy = min(max(float(focal_y), 0.0), 1.0)
    x0 = int(max(0, (nw - target_w) * fx))
    y0 = int(max(0, (nh - target_h) * fy))
    return resized.crop((x0, y0, x0 + target_w, y0 + target_h))


def _color_medio(splash: Image.Image) -> tuple[int, int, int]:
    return splash.convert("RGB").resize((1, 1), Image.Resampling.BOX).getpixel((0, 0))


def _paleta_desde_splash(splash: Image.Image, desplazar_matiz: float = 0.04) -> tuple[tuple[int, int, int], tuple[int, int, int]]:
    """Paleta (oscuro, claro) analoga al color medio del splash. Mantiene la familia cromatica del campeon."""
    r, g, b = (c / 255 for c in _color_medio(splash))
    h, s, _v = colorsys.rgb_to_hsv(r, g, b)
    h = (h + desplazar_matiz) % 1.0          # ~14 grados: separa un poco el eco del sujeto sin chocar
    s = min(max(s, 0.25), 0.55)
    oscuro = colorsys.hsv_to_rgb(h, min(s + 0.10, 0.70), 0.07)
    claro = colorsys.hsv_to_rgb(h, s * 0.80, 0.95)
    return tuple(int(c * 255) for c in oscuro), tuple(int(c * 255) for c in claro)  # type: ignore[return-value]


def _foco_x(splash: Image.Image) -> float:
    """Posicion horizontal (0..1) aproximada del campeon por centroide de bordes. Sesgada al centro
    porque el splash 'centered' ya viene casi centrado; sirve de red de seguridad si cae al splash normal."""
    gris = ImageOps.grayscale(splash.convert("RGB")).resize((64, 36), Image.Resampling.BOX)
    bordes = gris.filter(ImageFilter.FIND_EDGES)
    w, h = bordes.size
    px = bordes.load()
    cols = [sum(px[x, y] for y in range(h)) for x in range(w)]
    total = sum(cols)
    if not total:
        return 0.5
    cx = sum((i + 0.5) * c for i, c in enumerate(cols)) / (total * w)
    return min(max(0.5 + 0.5 * (cx - 0.5), 0.40), 0.60)


def _crear_fondo_eco(
    splash: Image.Image,
    campeon: str,
    face: tuple[int, int] = (460, 370),
    scale: float = 0.90,
    opacidad: float = 0.52,
    offset_x: int = 0,
    offset_y: int = 0,
) -> Image.Image:
    """Eco atmosferico de fondo: mas chico, mas desenfocado y con fundido radial
    para quedar claramente detras del campeon principal sin parecer otro sujeto."""
    fx_c = face[0] + int(offset_x)
    fy_c = face[1] + int(offset_y)
    eh = max(1, int(MINIATURA_H * scale))
    ew = max(1, int(splash.width * eh / max(splash.height, 1)))
    oscuro, claro = _paleta_desde_splash(splash)

    g = ImageOps.grayscale(splash.convert("RGB").resize((ew, eh), Image.Resampling.LANCZOS))
    g = ImageOps.autocontrast(g, cutoff=2)
    g = ImageEnhance.Brightness(g).enhance(0.90)
    g = g.filter(ImageFilter.GaussianBlur(radius=6.0))
    tinted = ImageOps.colorize(g, black=oscuro, white=claro)

    champ_id = normalizar_id_campeon(campeon)
    face_y_pct = FACE_Y_OVERRIDES.get(champ_id, 0.30)
    ox = fx_c - int(ew * _foco_x(splash))
    oy = fy_c - int(eh * face_y_pct)

    base = Image.new("RGB", (MINIATURA_W, MINIATURA_H), (10, 10, 16))
    capa = base.copy()
    # Suavizar los 4 bordes del eco antes de pegar para evitar cortes horizontales/verticales visibles
    borde_x = max(1, int(ew * 0.14))
    borde_y = max(1, int(eh * 0.16))
    mx = Image.new("L", (ew, 1), 255)
    for i in range(borde_x):
        t = i / max(borde_x - 1, 1)
        v = int(255 * t * t * (3 - 2 * t))
        mx.putpixel((i, 0), v)
        mx.putpixel((ew - 1 - i, 0), v)
    my = Image.new("L", (1, eh), 255)
    for i in range(borde_y):
        t = i / max(borde_y - 1, 1)
        v = int(255 * t * t * (3 - 2 * t))
        my.putpixel((0, i), v)
        my.putpixel((0, eh - 1 - i), v)
    mask_rect = ImageChops.multiply(mx.resize((ew, eh), Image.Resampling.NEAREST), my.resize((ew, eh), Image.Resampling.NEAREST))
    capa.paste(tinted, (ox, oy), mask_rect)

    # Fundido radial suave hacia el borde externo para integrar el eco como halo de fondo
    radio_x, radio_y = 480, 400
    grad = Image.radial_gradient("L").resize((radio_x * 2, radio_y * 2), Image.Resampling.BICUBIC)
    mask_rad = ImageOps.invert(grad).point(lambda v: int(max(0, min(255, (v / 255.0) ** 0.85 * 255 * opacidad))))
    mask_full = Image.new("L", (MINIATURA_W, MINIATURA_H), 0)
    mask_full.paste(mask_rad, (fx_c - radio_x, fy_c - radio_y))
    return Image.composite(capa, base, mask_full)


def _resplandor_radial(centro: tuple[int, int], radio: int, color: tuple[int, int, int], alpha_max: int = 90) -> Image.Image:
    """Luz radial suave (RGBA, tamano del lienzo) para unir fondo y sujeto. Solo Pillow."""
    grad = Image.radial_gradient("L").resize((radio * 2, radio * 2), Image.Resampling.BICUBIC)  # 0 centro -> 255 borde
    mask = ImageOps.invert(grad).point(lambda v: int(v * v / 255 * alpha_max / 255))
    capa = Image.new("RGBA", (MINIATURA_W, MINIATURA_H), (0, 0, 0, 0))
    luz = Image.new("RGBA", (radio * 2, radio * 2), color + (255,))
    luz.putalpha(mask)
    capa.paste(luz, (centro[0] - radio, centro[1] - radio))   # reemplaza region (RGBA), recorta fuera de lienzo
    return capa


TEXTO_ANCHO_MIN = 360   # el texto nunca se achica por debajo de esto (si no, deja de ser legible en el feed)
TEXTO_ANCHO_MAX = 560


def analizar_zona_texto(img: Image.Image, lado_forzado: str | None = None) -> tuple[str, int]:
    """Elige lado y ANCHO del texto mirando la imagen limpia (sin vineta, que sesga hacia la izquierda).

    Recorre la franja superior (y 40-340) desde cada borde hacia adentro y detecta donde empieza el
    primer objeto con detalle (cara/cuerpo del campeon). El texto ocupa solo el espacio libre previo.
    Devuelve ("arriba_izq" | "arriba_der", ancho_px)."""
    g = ImageOps.grayscale(img.convert("RGB")).resize((128, 72), Image.Resampling.BOX)   # celdas de 10 px
    e = g.filter(ImageFilter.FIND_EDGES)
    w, _h = e.size
    px = e.load()
    y0, y1 = 4, 34
    col = [sum(px[x, y] for y in range(y0, y1)) / (y1 - y0) for x in range(w)]
    suav = [sum(col[max(0, i - 2): i + 3]) / len(col[max(0, i - 2): i + 3]) for i in range(w)]
    umbral = (sum(suav) / w) * 1.25 + 1.0

    def libre(orden: list[int]) -> int:
        racha = 0
        for n, i in enumerate(orden):
            racha = racha + 1 if suav[i] > umbral else 0
            if racha >= 3:                      # 30 px seguidos con detalle = empieza el sujeto
                return max((n - 2) * 10 - 20, 0)
        return len(orden) * 10

    libre_izq = libre(list(range(5, w)))
    libre_der = libre(list(range(w - 6, -1, -1)))
    energia_izq = sum(suav[4:62]) / 58
    energia_der = sum(suav[66:124]) / 58

    if lado_forzado in ("arriba_izq", "arriba_der"):
        lado = lado_forzado
        libre_lado = libre_izq if lado == "arriba_izq" else libre_der
    elif min(libre_izq, TEXTO_ANCHO_MAX) == min(libre_der, TEXTO_ANCHO_MAX):
        lado = "arriba_izq" if energia_izq <= energia_der else "arriba_der"
        libre_lado = libre_izq if lado == "arriba_izq" else libre_der
    elif libre_izq >= libre_der:
        lado, libre_lado = "arriba_izq", libre_izq
    else:
        lado, libre_lado = "arriba_der", libre_der
    return lado, int(min(max(libre_lado, TEXTO_ANCHO_MIN), TEXTO_ANCHO_MAX))


def _aplicar_vineta_suave(
    img: Image.Image,
    color_glow: tuple[int, int, int] | None = None,
    lado_oscuro: str = "izquierda",
) -> Image.Image:
    base = img.convert("RGBA")
    if color_glow is not None:
        glow = Image.new("RGBA", img.size, (0, 0, 0, 0))
        gd = ImageDraw.Draw(glow)
        cx, cy, rad = 920, 360, 460
        gd.ellipse((cx - rad, cy - rad, cx + rad, cy + rad), fill=(color_glow[0], color_glow[1], color_glow[2], 95))
        glow = glow.filter(ImageFilter.GaussianBlur(radius=110))
        base = Image.alpha_composite(base, glow)

    overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    if lado_oscuro == "derecha":
        for i in range(560):
            t = i / 559.0
            alpha = int(115 * (t * t))
            if alpha > 0:
                x = img.width - 560 + i
                draw.line([(x, 0), (x, img.height)], fill=(6, 8, 16, alpha))
    else:
        for x in range(560):
            t = 1.0 - (x / 560.0)
            alpha = int(110 * (t * t))
            if alpha > 0:
                draw.line([(x, 0), (x, img.height)], fill=(6, 8, 16, alpha))
    h_inf = 220
    for i in range(h_inf):
        t = i / float(h_inf - 1)
        alpha = int(125 * (t * t))
        if alpha > 0:
            y = img.height - h_inf + i
            draw.line([(0, y), (img.width, y)], fill=(6, 8, 16, alpha))
    return Image.alpha_composite(base, overlay)


def _panel_fundido_lateral(
    img: Image.Image,
    ancho: int = 800,
    alto: int = MINIATURA_H,
    lado: str = "derecha",
    focal_x: float = 0.5,
    focal_y: float = 0.18,
    fade_ratio: float = 0.375,
) -> Image.Image:
    recorte = _cover_resize(img.convert("RGBA"), ancho, alto, focal_x=focal_x, focal_y=focal_y)
    # Gradacion y nitidez profesional sobre el sujeto
    rgb = recorte.convert("RGB")
    rgb = ImageEnhance.Color(rgb).enhance(1.15)
    rgb = ImageEnhance.Contrast(rgb).enhance(1.08)
    rgb = rgb.filter(ImageFilter.UnsharpMask(radius=1.5, percent=80, threshold=2))
    recorte = rgb.convert("RGBA")

    mask = Image.new("L", (ancho, alto), 255)
    fade_w = max(1, int(ancho * fade_ratio))   # ~300 px a ancho 800 con 0.375
    fila = Image.new("L", (fade_w, 1))
    fila.putdata([int(255 * (t := i / max(fade_w - 1, 1)) * t * (3 - 2 * t)) for i in range(fade_w)])  # smoothstep
    fade = fila.resize((fade_w, alto), Image.Resampling.NEAREST)
    if lado == "derecha":
        mask.paste(fade, (0, 0))
    else:
        mask.paste(ImageOps.mirror(fade), (ancho - fade_w, 0))
    recorte.putalpha(mask)
    return recorte


def _dibujar_separador_duelo(img: Image.Image) -> None:
    """Separa visualmente dos campeones enfrentados con diagonal luminosa y badge VS."""
    p_top = (668, 0)
    p_bot = (612, MINIATURA_H)

    sombra = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ImageDraw.Draw(sombra).line([p_top, p_bot], fill=(4, 6, 14, 215), width=52)
    sombra = sombra.filter(ImageFilter.GaussianBlur(radius=10))
    img.alpha_composite(sombra)

    brillo = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ImageDraw.Draw(brillo).line([p_top, p_bot], fill=(255, 212, 0, 130), width=11)
    brillo = brillo.filter(ImageFilter.GaussianBlur(radius=4))
    img.alpha_composite(brillo)

    linea = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ImageDraw.Draw(linea).line([p_top, p_bot], fill=(255, 255, 255, 235), width=5)
    img.alpha_composite(linea)

    # Badge circular VS centrado en x=640, y=295 (encima del tercio inferior del texto)
    cx, cy, r = MINIATURA_W // 2, 295, 42
    s_badge = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ImageDraw.Draw(s_badge).ellipse((cx - r + 2, cy - r + 5, cx + r + 2, cy + r + 5), fill=(0, 0, 0, 195))
    s_badge = s_badge.filter(ImageFilter.GaussianBlur(radius=7))
    img.alpha_composite(s_badge)

    bd = ImageDraw.Draw(img, "RGBA")
    bd.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(10, 12, 18, 245), outline=(255, 212, 0, 245), width=4)
    font_vs = _cargar_fuente(42)
    bbox = bd.textbbox((0, 0), "VS", font=font_vs)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    tx = cx - tw // 2 - bbox[0]
    ty = cy - th // 2 - bbox[1]
    bd.text((tx + 2, ty + 2), "VS", font=font_vs, fill=(0, 0, 0, 220))
    bd.text((tx, ty), "VS", font=font_vs, fill=(255, 224, 90, 255))


def _aplicar_borde_png(img_rgba: Image.Image, grosor: int = 8, color=(255, 255, 255, 255)) -> Image.Image:
    pad = grosor + 20
    w, h = img_rgba.size
    lienzo = Image.new("RGBA", (w + pad * 2, h + pad * 2), (0, 0, 0, 0))
    alfa = img_rgba.getchannel("A")
    sombra_alfa = alfa.filter(ImageFilter.GaussianBlur(12))
    lienzo.paste(Image.new("RGBA", (w, h), (0, 0, 0, 185)), (pad + 10, pad + 12), sombra_alfa)
    borde_alfa = alfa.filter(ImageFilter.MaxFilter(grosor * 2 + 1))
    lienzo.paste(Image.new("RGBA", (w, h), color), (pad, pad), borde_alfa)
    lienzo.paste(img_rgba, (pad, pad), img_rgba)
    return lienzo


def _tiene_fondo_transparente(img_rgba: Image.Image) -> bool:
    """Devuelve True si al menos 5% de la imagen tiene transparencia real (recorte PNG sin fondo)."""
    alfa = img_rgba.getchannel("A").resize((64, 64), Image.Resampling.BOX)
    datos = list(alfa.get_flattened_data() if hasattr(alfa, "get_flattened_data") else alfa.getdata())
    if not datos:
        return False
    transparentes = sum(1 for a in datos if a < 220)
    return (transparentes / len(datos)) >= 0.05


def _mejorar_foto_reaccion(img_rgb: Image.Image) -> Image.Image:
    """Levanta suavemente webcams oscuras y mejora contraste/nitidez sin quemar tonos."""
    rgb = img_rgb.convert("RGB")
    gris = rgb.convert("L").resize((64, 36), Image.Resampling.BOX)
    px = list(gris.get_flattened_data() if hasattr(gris, "get_flattened_data") else gris.getdata())
    mean_lum = (sum(px) / len(px)) if px else 128.0
    if mean_lum < 105.0:
        factor = min(1.45, 112.0 / max(mean_lum, 35.0))
        rgb = ImageEnhance.Brightness(rgb).enhance(factor)
    rgb = ImageOps.autocontrast(rgb, cutoff=1)
    rgb = ImageEnhance.Color(rgb).enhance(1.12)
    rgb = ImageEnhance.Contrast(rgb).enhance(1.06)
    return rgb.filter(ImageFilter.UnsharpMask(radius=1.2, percent=70, threshold=2))


def _dibujar_tarjeta_facecam(
    img: Image.Image,
    foto_rgb: Image.Image,
    *,
    x: int = 48,
    y: int = 366,
    ancho: int = 472,
    alto: int = 310,
    color_borde: str = "#00E5FF",
    angulo_deg: float = -1.8,
) -> None:
    """Dibuja una foto rectangular/webcam como tarjeta facecam redondeada con borde luminoso y sombra."""
    foto_limpia = _cover_resize(_mejorar_foto_reaccion(foto_rgb), ancho, alto, focal_x=0.5, focal_y=0.35)

    borde_w = 5
    rad = 24
    pad = 24
    w_box = ancho + borde_w * 2
    h_box = alto + borde_w * 2

    tarjeta = Image.new("RGBA", (w_box + pad * 2, h_box + pad * 2), (0, 0, 0, 0))
    td = ImageDraw.Draw(tarjeta, "RGBA")
    borde_rgba = _hex_a_rgba(color_borde, 245)
    td.rounded_rectangle(
        (pad - 2, pad - 2, pad + w_box + 2, pad + h_box + 2),
        radius=rad + 4,
        fill=(8, 10, 16, 245),
    )
    td.rounded_rectangle(
        (pad, pad, pad + w_box, pad + h_box),
        radius=rad + 2,
        fill=(10, 12, 18, 255),
        outline=borde_rgba,
        width=borde_w,
    )

    mask = Image.new("L", (ancho, alto), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, ancho - 1, alto - 1), radius=max(8, rad - 3), fill=255)
    tarjeta.paste(foto_limpia.convert("RGBA"), (pad + borde_w, pad + borde_w), mask)

    sombra = Image.new("RGBA", tarjeta.size, (0, 0, 0, 0))
    ImageDraw.Draw(sombra).rounded_rectangle(
        (pad + 6, pad + 10, pad + w_box + 6, pad + h_box + 10),
        radius=rad + 2,
        fill=(0, 0, 0, 195),
    )
    sombra = sombra.filter(ImageFilter.GaussianBlur(radius=10))
    combinada = Image.alpha_composite(sombra, tarjeta)

    if angulo_deg:
        combinada = combinada.rotate(angulo_deg, resample=Image.Resampling.BICUBIC, expand=True)

    capa = Image.new("RGBA", img.size, (0, 0, 0, 0))
    px = max(6, min(MINIATURA_W - combinada.width - 6, x - pad))
    py = max(6, min(MINIATURA_H - combinada.height - 6, y - pad))
    capa.paste(combinada, (px, py))
    img.alpha_composite(capa)


def _dibujar_texto_impacto_2x(
    img: Image.Image,
    texto: str,
    x: int = 48,
    y: int = 42,
    max_ancho: int = 560,
    color_hex: str = "#FFD400",
    alinear: str = "left",
    angulo: float = -2.5,
    desde_abajo: bool = False,
    max_size_1x: int | None = None,
    estilo: str | None = None,
    color2_hex: str | None = None,
    escala: float = 1.0,
    centro_vertical: bool = False,
    pos_libre: tuple[int, int] | None = None,
) -> None:
    palabras = (texto or "").upper().split()
    if not palabras:
        return

    if len(palabras) >= 3:
        mitad = (len(palabras) + 1) // 2
        lineas = [" ".join(palabras[:mitad]), " ".join(palabras[mitad:])]
    elif len(palabras) == 2 and len(" ".join(palabras)) > 10:
        lineas = [palabras[0], palabras[1]]
    else:
        lineas = [" ".join(palabras)]

    S = 2
    esc = min(max(float(escala or 1.0), 0.6), 1.5)
    if esc > 1.0:
        max_ancho = int(min(max_ancho * esc, MINIATURA_W - 80))
    max_w_2x = max_ancho * S
    dummy = ImageDraw.Draw(Image.new("RGBA", (10, 10)))

    base_1x = int(max_size_1x) if max_size_1x is not None else (150 if len(lineas) == 1 else 156)
    base_1x = max(40, int(round(base_1x * esc)))
    size_2x = base_1x * S
    min_size_2x = 58 * S
    font = _cargar_fuente(size_2x)
    while size_2x > min_size_2x:
        font = _cargar_fuente(size_2x)
        sw_tmp = max(12, size_2x // 11)
        anchos = [dummy.textbbox((0, 0), ln, font=font, stroke_width=sw_tmp)[2] for ln in lineas]
        if max(anchos) <= max_w_2x:
            break
        size_2x -= 8

    stroke_w = max(14, size_2x // 11)
    color_rgba = _hex_a_rgba(color_hex)

    # Degradado local cuadratico generado a baja resolucion (~100x mas rapido que doble bucle line())
    if pos_libre is not None:
        lx, ly = int(pos_libre[0]), int(pos_libre[1])
        img.alpha_composite(_resplandor_radial((lx, ly), 340, (4, 6, 12), alpha_max=175))
    else:
        gw = (MINIATURA_W if (alinear == "center" and desde_abajo) else (960 if alinear == "center" else 660))
        gh = MINIATURA_H if centro_vertical else (360 if desde_abajo else 440)
        mw, mh = 66, 44
        mask_small = Image.new("L", (mw, mh), 0)
        data_m = []
        for gy in range(mh):
            ty = gy / float(mh - 1)
            if centro_vertical:
                ay = max(0.0, 1.0 - (2.0 * abs(ty - 0.5)) ** 2)
            else:
                ay = (ty * ty) if desde_abajo else max(0.0, 1.0 - ty * ty)
            for gx in range(mw):
                tx = gx / float(mw - 1)
                if alinear == "center":
                    ax = 1.0 if desde_abajo else max(0.0, 1.0 - abs(tx - 0.5) * 2.0)
                elif alinear == "right":
                    ax = tx
                else:
                    ax = 1.0 - tx
                data_m.append(int((205 if desde_abajo else 175) * (ax * ax) * ay))
        mask_small.putdata(data_m)
        mask_grad = mask_small.resize((gw, gh), Image.Resampling.BILINEAR)
        grad = Image.new("RGBA", (MINIATURA_W, MINIATURA_H), (0, 0, 0, 0))
        patch_grad = Image.new("RGBA", (gw, gh), (4, 6, 12, 255))
        patch_grad.putalpha(mask_grad)
        gx_pos = (MINIATURA_W - gw) // 2 if alinear == "center" else (MINIATURA_W - gw if alinear == "right" else 0)
        gy_pos = 0 if centro_vertical else ((MINIATURA_H - gh) if desde_abajo else 0)
        grad.paste(patch_grad, (gx_pos, gy_pos))
        img.alpha_composite(grad)

    capa_w = max_w_2x + 220
    est_line_h = int(size_2x * 1.18)
    capa_h = max(460, est_line_h * len(lineas) + 220)
    glow_layer = Image.new("RGBA", (capa_w, capa_h), (0, 0, 0, 0))
    text_layer = Image.new("RGBA", (capa_w, capa_h), (0, 0, 0, 0))
    g_draw = ImageDraw.Draw(glow_layer, "RGBA")
    t_draw = ImageDraw.Draw(text_layer, "RGBA")

    cursor_y = 56
    for idx, ln in enumerate(lineas):
        bbox = t_draw.textbbox((0, 0), ln, font=font, stroke_width=stroke_w)
        tw = bbox[2] - bbox[0]
        th = bbox[3] - bbox[1]
        if alinear == "center":
            tx = 60 + (max_w_2x - tw) // 2
        elif alinear == "right":
            tx = 60 + (max_w_2x - tw)
        else:
            tx = 60
        es_amarillo = color_hex.upper() in ("#FFD400", "#FFE000", "#FFCC00", "#F5B800")
        modo_est = str(estilo or "bicolor").strip().lower()
        grad_top: tuple[int, int, int] | None = None
        grad_bot: tuple[int, int, int] | None = None
        if modo_est == "solido":
            fill_ln = color_rgba
        elif modo_est == "degradado":
            fill_ln = color_rgba
            c1 = color_rgba[:3]
            grad_top = tuple(int(c + (255 - c) * 0.25) for c in c1)  # type: ignore[assignment]
            grad_bot = _hex_a_rgba(color2_hex)[:3] if color2_hex else tuple(int(c * 0.70) for c in c1)  # type: ignore[assignment]
        else:
            # Bicolor (default retrocompatible): 2a linea blanca o del color secundario elegido
            if idx == 1 and color2_hex:
                fill_ln = _hex_a_rgba(color2_hex)
            else:
                fill_ln = (255, 255, 255, 255) if (idx == 1 and color_hex.upper() != "#FFFFFF") else color_rgba
            if idx == 0 and es_amarillo:
                grad_top, grad_bot = (255, 238, 40), (255, 170, 0)

        if (idx == 0 and color_hex.upper() != "#FFFFFF") or (idx == 1 and fill_ln[:3] != (255, 255, 255)):
            g_draw.text((tx, cursor_y), ln, font=font, fill=(fill_ln[0], fill_ln[1], fill_ln[2], 105))

        # Sombra direccional solida para lectura inmediata en 336x189
        t_draw.text((tx + 12, cursor_y + 18), ln, font=font, fill=(0, 0, 0, 240), stroke_width=stroke_w, stroke_fill=(0, 0, 0, 240))
        if grad_top is not None and grad_bot is not None:
            # Degradado vertical (amarillo -> ambar en bicolor; color -> color oscuro/secundario en degradado)
            t_draw.text((tx, cursor_y), ln, font=font, fill=(0, 0, 0, 255), stroke_width=stroke_w, stroke_fill=(0, 0, 0, 255))
            mask_fill = Image.new("L", (capa_w, capa_h), 0)
            ImageDraw.Draw(mask_fill).text((tx, cursor_y), ln, font=font, fill=255)
            y_top = max(0, cursor_y + bbox[1])
            y_bot = min(capa_h - 1, cursor_y + bbox[3])
            grad_h = max(1, y_bot - y_top)
            grad_col = Image.new("RGBA", (1, grad_h))
            gt, gb = grad_top, grad_bot
            grad_col.putdata([
                (
                    int(gt[0] + (gb[0] - gt[0]) * (t := i / max(grad_h - 1, 1))),
                    int(gt[1] + (gb[1] - gt[1]) * t),
                    int(gt[2] + (gb[2] - gt[2]) * t),
                    255,
                )
                for i in range(grad_h)
            ])
            grad_band = grad_col.resize((capa_w, grad_h), Image.Resampling.NEAREST)
            fill_img = Image.new("RGBA", (capa_w, capa_h), gb + (255,))
            fill_img.paste(grad_band, (0, y_top))
            text_layer.paste(fill_img, (0, 0), mask_fill)
        else:
            t_draw.text((tx, cursor_y), ln, font=font, fill=fill_ln, stroke_width=stroke_w, stroke_fill=(0, 0, 0, 255))
        cursor_y += th + 10

    glow_layer = glow_layer.filter(ImageFilter.GaussianBlur(radius=24))
    combinada = Image.alpha_composite(glow_layer, text_layer)

    if angulo:
        combinada = combinada.rotate(angulo, resample=Image.Resampling.BICUBIC, expand=True)

    final_1x = combinada.resize((combinada.width // S, combinada.height // S), Image.Resampling.LANCZOS)
    capa_txt = Image.new("RGBA", img.size, (0, 0, 0, 0))
    if pos_libre is not None:
        bb_txt = final_1x.getbbox()
        if bb_txt:
            final_1x = final_1x.crop(bb_txt)
        x_paste = max(12, min(MINIATURA_W - final_1x.width - 12, int(pos_libre[0]) - final_1x.width // 2))
        y_paste = max(12, min(MINIATURA_H - final_1x.height - 12, int(pos_libre[1]) - final_1x.height // 2))
        capa_txt.paste(final_1x, (x_paste, y_paste))
    elif desde_abajo or centro_vertical:
        bb_txt = final_1x.getbbox()
        if bb_txt:
            final_1x = final_1x.crop(bb_txt)
        if centro_vertical:
            y_paste = max(16, (MINIATURA_H - final_1x.height) // 2)
        else:
            y_paste = max(16, MINIATURA_H - final_1x.height - y)
        if alinear == "center":
            x_paste = (MINIATURA_W - final_1x.width) // 2
        elif alinear == "right":
            x_paste = max(12, MINIATURA_W - final_1x.width - 36)
        else:
            x_paste = max(12, x - 12)
        capa_txt.paste(final_1x, (x_paste, y_paste))
    else:
        capa_txt.paste(final_1x, (x - 30, y - 30))
    img.alpha_composite(capa_txt)


def _dibujar_icono_item_enmarcado(
    img: Image.Image,
    icono: Image.Image,
    x: int,
    y: int,
    size: int,
    color_borde: tuple[int, int, int, int],
    angulo_deg: float = 0.0,
) -> None:
    """Icono de item limpio estilo YouTube LoL: borde sutil blanco/claro + sombra suave (sin recuadro rojo)."""
    pad = 4
    w_box = size + pad * 2
    margen = 22
    tarjeta = Image.new("RGBA", (w_box + margen * 2, w_box + margen * 2), (0, 0, 0, 0))
    td = ImageDraw.Draw(tarjeta, "RGBA")
    # Marco sutil oscuro exterior + filo blanco limpio (alta legibilidad sobre cualquier splash)
    td.rounded_rectangle(
        (margen, margen, margen + w_box, margen + w_box),
        radius=13,
        fill=(10, 12, 18, 245),
        outline=(255, 255, 255, 215),
        width=3,
    )
    ic = icono.convert("RGBA").resize((size, size), Image.Resampling.LANCZOS)
    mask_ic = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask_ic).rounded_rectangle((0, 0, size - 1, size - 1), radius=9, fill=255)
    tarjeta.paste(ic, (margen + pad, margen + pad), mask_ic)

    # Sombra suave independiente debajo de la tarjeta
    sombra = Image.new("RGBA", tarjeta.size, (0, 0, 0, 0))
    sd = ImageDraw.Draw(sombra, "RGBA")
    sd.rounded_rectangle(
        (margen + 3, margen + 7, margen + w_box + 3, margen + w_box + 7),
        radius=13,
        fill=(0, 0, 0, 175),
    )
    sombra = sombra.filter(ImageFilter.GaussianBlur(radius=6))
    combinada = Image.alpha_composite(sombra, tarjeta)
    if angulo_deg:
        combinada = combinada.rotate(angulo_deg, resample=Image.Resampling.BICUBIC, expand=False)

    capa = Image.new("RGBA", img.size, (0, 0, 0, 0))
    capa.paste(combinada, (x - margen, y - margen))
    img.alpha_composite(capa)


def _dibujar_zona_inferior_izq(
    img: Image.Image,
    badge_texto: str | None,
    iconos_items: list[Image.Image],
    x: int = 48,
    color_acento: str = "#FFD400",
) -> None:
    """Layout limpio en borde inferior izquierdo: items inclinados con filo blanco + pill oscuro sobrio (sin caja roja)."""
    txt = (badge_texto or "").upper().strip()
    items = iconos_items[:4]
    if not txt and not items:
        return

    # Sin KDA pero con items -> etiqueta contextual automatica para que no floten solos
    if not txt and items:
        txt = "FULL BUILD" if len(items) >= 3 else "BUILD"

    draw = ImageDraw.Draw(img, "RGBA")
    # Borde fino dorado/neutro en vez de contorno rojo grueso
    borde_pill = _hex_a_rgba("#FFD400" if color_acento.upper() == "#FF3B30" else color_acento, 210)
    fill_pill = (10, 12, 18, 228)

    # Sombra suave de bloque a 1/4 de escala para despegar el conjunto de fondos calidos en 336x189
    def _sombra_bloque(x0: int, y0: int, x1: int, y1: int, alpha: int = 150) -> None:
        s_pad = 36
        sw = MINIATURA_W // 4
        sh = MINIATURA_H // 4
        capa_s = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
        sd = ImageDraw.Draw(capa_s)
        sd.rounded_rectangle(
            ((x0 - s_pad // 2) // 4, (y0 - s_pad // 2) // 4, (x1 + s_pad // 2) // 4, (y1 + s_pad // 2) // 4),
            radius=10,
            fill=(0, 0, 0, alpha),
        )
        capa_s = capa_s.filter(ImageFilter.GaussianBlur(radius=7)).resize((MINIATURA_W, MINIATURA_H), Image.Resampling.BILINEAR)
        img.alpha_composite(capa_s)

    # 0 o 1 item -> pill moderno limpio con icono ligeramente inclinado
    if len(items) <= 1:
        font = _cargar_fuente(86)
        bbox = draw.textbbox((0, 0), txt, font=font)
        tw, th = bbox[2] - bbox[0], max(bbox[3] - bbox[1], 84)
        icon_sz = 108 if items else 0
        gap = 22 if items else 0
        pad_x, pad_y = 28, 16
        box_w = pad_x * 2 + tw + icon_sz + gap
        box_h = max(th + pad_y * 2, icon_sz + 24)
        y = MINIATURA_H - box_h - 38

        _sombra_bloque(x, y, x + box_w, y + box_h)
        draw = ImageDraw.Draw(img, "RGBA")
        draw.rounded_rectangle((x + 5, y + 7, x + box_w + 5, y + box_h + 7), radius=22, fill=(0, 0, 0, 175))
        draw.rounded_rectangle((x, y, x + box_w, y + box_h), radius=22, fill=fill_pill, outline=borde_pill, width=3)

        cx = x + pad_x
        if items:
            _dibujar_icono_item_enmarcado(img, items[0], cx, y + (box_h - icon_sz - 8) // 2, icon_sz, borde_pill, angulo_deg=-3.5)
            cx += icon_sz + gap

        draw = ImageDraw.Draw(img, "RGBA")
        ty = y + (box_h - (bbox[3] - bbox[1])) // 2 - bbox[1]
        draw.text((cx + 3, ty + 4), txt, font=font, fill=(0, 0, 0, 220))
        draw.text((cx, ty), txt, font=font, fill=(255, 255, 255, 255))
        return

    # 2 a 4 items -> fila de iconos inclinados arriba del pill sobrio
    n = len(items)
    icon_sz = 96 if n <= 3 else 90
    gap = 10
    font_size = 72 if n <= 3 else 60
    font = _cargar_fuente(font_size)
    bbox = draw.textbbox((0, 0), txt, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]

    pad_x, pad_y = 28, 12
    pill_w = max(tw + pad_x * 2, 320)
    pill_h = th + pad_y * 2 + 8
    y_pill = MINIATURA_H - pill_h - 34

    marco = icon_sz + 8
    y_items = y_pill - marco - 14
    ancho_total = max(pill_w, n * marco + (n - 1) * gap)
    _sombra_bloque(x, y_items, x + ancho_total, y_pill + pill_h)
    draw = ImageDraw.Draw(img, "RGBA")

    draw.rounded_rectangle((x + 5, y_pill + 7, x + pill_w + 5, y_pill + pill_h + 7), radius=18, fill=(0, 0, 0, 175))
    draw.rounded_rectangle((x, y_pill, x + pill_w, y_pill + pill_h), radius=18, fill=fill_pill, outline=borde_pill, width=3)
    ty = y_pill + (pill_h - th) // 2 - bbox[1]
    tx = x + (pill_w - tw) // 2 - bbox[0]
    draw.text((tx + 3, ty + 4), txt, font=font, fill=(0, 0, 0, 220))
    draw.text((tx, ty), txt, font=font, fill=(255, 255, 255, 255))

    angulos = (-4.0, 2.5, -3.0, 3.5)
    for idx, ic in enumerate(items):
        ix = x + idx * (marco + gap)
        _dibujar_icono_item_enmarcado(img, ic, ix, y_items, icon_sz, borde_pill, angulo_deg=angulos[idx % len(angulos)])


def _fondo_base_limpio(splash: Image.Image, blur_radio: float = 12.0, brillo: float = 0.38) -> Image.Image:
    """Fondo atmosferico SIN silueta/eco reconocible: blur fuerte a 1/4 de escala + tinte suave."""
    chico = _cover_resize(splash.convert("RGB"), MINIATURA_W // 4, MINIATURA_H // 4, focal_x=0.5, focal_y=0.25)
    chico = chico.filter(ImageFilter.GaussianBlur(radius=blur_radio))
    base = chico.resize((MINIATURA_W, MINIATURA_H), Image.Resampling.BILINEAR)
    base = ImageEnhance.Brightness(base).enhance(brillo)
    base = ImageEnhance.Color(base).enhance(1.18)
    oscuridad = Image.new("RGB", (MINIATURA_W, MINIATURA_H), (10, 12, 18))
    return Image.blend(oscuridad, base, 0.80)


MODOS_FONDO = ("limpio", "eco", "eco_espejado", "zoom_cara", "eco_otra_skin", "eco_rival", "eco_neon", "frame_vod")

PLANTILLAS_ESTILO = (
    ("clasica", "Clásica (panel lateral)"),
    ("bicolor_abajo", "Texto bicolor abajo"),
    ("globo_dialogo", "Globo de diálogo"),
    ("item_heroe", "Ítem héroe + número"),
    ("stats_laterales", "Stats laterales"),
    ("momento_clave", "Momento clave (VOD)"),
    ("placa_dorada", "Placa dorada (FINAL)"),
)
_CLAVES_PLANTILLA_ESTILO = {k for k, _ in PLANTILLAS_ESTILO}


def _crear_fondo_eco_neon(
    splash: Image.Image,
    campeon: str,
    face: tuple[int, int] = (460, 370),
    scale: float = 0.92,
    opacidad: float = 0.72,
    offset_x: int = 0,
    offset_y: int = 0,
    color_acento: str | None = None,
) -> Image.Image:
    """Eco neon (solo contornos luminosos): resalta skins oscuras con lineas brillantes de color acento."""
    fx_c = face[0] + int(offset_x)
    fy_c = face[1] + int(offset_y)
    eh = max(1, int(MINIATURA_H * scale))
    ew = max(1, int(splash.width * eh / max(splash.height, 1)))

    if color_acento and str(color_acento).strip().lower() not in ("", "auto", "#ffffff"):
        neon_rgb = _hex_a_rgba(color_acento)[:3]
    else:
        _osc, neon_rgb = _paleta_desde_splash(splash, desplazar_matiz=0.06)

    gris = ImageOps.grayscale(splash.convert("RGB").resize((ew, eh), Image.Resampling.LANCZOS))
    gris = ImageOps.autocontrast(gris, cutoff=1)
    bordes = gris.filter(ImageFilter.FIND_EDGES).point(lambda v: min(255, int(v * 2.4)))
    glow_m = bordes.filter(ImageFilter.GaussianBlur(radius=6.0)).point(lambda v: min(255, int(v * 1.6)))
    crisp_m = bordes.filter(ImageFilter.GaussianBlur(radius=1.0))

    neon_img = Image.new("RGB", (ew, eh), (8, 10, 18))
    neon_img.paste(Image.new("RGB", (ew, eh), neon_rgb), (0, 0), glow_m)
    brillo_rgb = tuple(min(255, int(c + (255 - c) * 0.55)) for c in neon_rgb)
    neon_img.paste(Image.new("RGB", (ew, eh), brillo_rgb), (0, 0), crisp_m)

    champ_id = normalizar_id_campeon(campeon)
    face_y_pct = FACE_Y_OVERRIDES.get(champ_id, 0.30)
    ox = fx_c - int(ew * _foco_x(splash))
    oy = fy_c - int(eh * face_y_pct)

    base = Image.new("RGB", (MINIATURA_W, MINIATURA_H), (8, 10, 18))
    capa = base.copy()
    borde_x = max(1, int(ew * 0.14))
    borde_y = max(1, int(eh * 0.16))
    mx = Image.new("L", (ew, 1), 255)
    for i in range(borde_x):
        t = i / max(borde_x - 1, 1)
        v = int(255 * t * t * (3 - 2 * t))
        mx.putpixel((i, 0), v)
        mx.putpixel((ew - 1 - i, 0), v)
    my = Image.new("L", (1, eh), 255)
    for i in range(borde_y):
        t = i / max(borde_y - 1, 1)
        v = int(255 * t * t * (3 - 2 * t))
        my.putpixel((0, i), v)
        my.putpixel((0, eh - 1 - i), v)
    mask_rect = ImageChops.multiply(mx.resize((ew, eh), Image.Resampling.NEAREST), my.resize((ew, eh), Image.Resampling.NEAREST))
    capa.paste(neon_img, (ox, oy), mask_rect)

    radio_x, radio_y = 500, 410
    grad = Image.radial_gradient("L").resize((radio_x * 2, radio_y * 2), Image.Resampling.BICUBIC)
    mask_rad = ImageOps.invert(grad).point(lambda v: int(max(0, min(255, (v / 255.0) ** 0.85 * 255 * opacidad))))
    mask_full = Image.new("L", (MINIATURA_W, MINIATURA_H), 0)
    mask_full.paste(mask_rad, (fx_c - radio_x, fy_c - radio_y))
    return Image.composite(capa, base, mask_full)


def _dibujar_placa_dorada(
    img: Image.Image,
    texto: str,
    *,
    cx: int = MINIATURA_W // 2,
    cy: int = 582,
    max_ancho: int = 760,
    angulo_deg: float = 0.0,
    escala: float = 1.0,
) -> None:
    """Placa metalica dorada con laureles estilizados y texto grabado en relieve (estilo portada 'FINAL')."""
    txt = " ".join((texto or "").upper().split())
    if not txt:
        return
    S = 2
    esc = min(max(float(escala or 1.0), 0.65), 1.35)
    max_w_2x = int(min(max_ancho * esc, MINIATURA_W - 120)) * S
    dummy = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
    size_2x = int(round(126 * esc)) * S
    min_sz = 54 * S
    font = _cargar_fuente(size_2x)
    while size_2x > min_sz:
        font = _cargar_fuente(size_2x)
        if dummy.textbbox((0, 0), txt, font=font)[2] <= max_w_2x - 220:
            break
        size_2x -= 8

    bb = dummy.textbbox((0, 0), txt, font=font)
    tw, th = bb[2] - bb[0], max(bb[3] - bb[1], 100)
    pad_x, pad_y = 148, 48
    pw = max(tw + pad_x * 2, 620)
    ph = max(th + pad_y * 2, 220)
    margen = 70
    w_tot, h_tot = pw + margen * 2, ph + margen * 2
    x0, y0, x1, y1 = margen, margen, margen + pw, margen + ph

    # Sombra exterior
    sombra = Image.new("RGBA", (w_tot, h_tot), (0, 0, 0, 0))
    ImageDraw.Draw(sombra, "RGBA").rounded_rectangle((x0 + 8, y0 + 16, x1 + 8, y1 + 16), radius=24, fill=(0, 0, 0, 215))
    sombra = sombra.filter(ImageFilter.GaussianBlur(radius=16))

    # Degradado metalico dorado vertical + ligero brillo diagonal
    grad_col = Image.new("RGBA", (1, ph))
    stops = [
        (0.00, (255, 240, 168)),
        (0.28, (242, 198, 72)),
        (0.55, (214, 152, 24)),
        (0.82, (248, 206, 86)),
        (1.00, (152, 98, 12)),
    ]
    col_data = []
    for i in range(ph):
        t = i / max(ph - 1, 1)
        c_out = stops[-1][1]
        for j in range(len(stops) - 1):
            t0, c0 = stops[j]
            t1, c1 = stops[j + 1]
            if t0 <= t <= t1:
                u = (t - t0) / max(t1 - t0, 1e-6)
                c_out = (
                    int(c0[0] + (c1[0] - c0[0]) * u),
                    int(c0[1] + (c1[1] - c0[1]) * u),
                    int(c0[2] + (c1[2] - c0[2]) * u),
                )
                break
        col_data.append(c_out + (255,))
    grad_col.putdata(col_data)
    gold_fill = grad_col.resize((pw, ph), Image.Resampling.NEAREST)

    mask_pl = Image.new("L", (pw, ph), 0)
    ImageDraw.Draw(mask_pl).rounded_rectangle((0, 0, pw - 1, ph - 1), radius=24, fill=255)
    placa = Image.new("RGBA", (w_tot, h_tot), (0, 0, 0, 0))
    placa.paste(gold_fill, (x0, y0), mask_pl)

    pd = ImageDraw.Draw(placa, "RGBA")
    # Bisel exterior e interior + muescas decorativas laterales
    pd.rounded_rectangle((x0, y0, x1, y1), radius=24, outline=(88, 52, 6, 255), width=10)
    pd.rounded_rectangle((x0 + 16, y0 + 16, x1 - 16, y1 - 16), radius=16, outline=(255, 245, 196, 220), width=4)
    pd.rounded_rectangle((x0 + 22, y0 + 22, x1 - 22, y1 - 22), radius=13, outline=(120, 74, 10, 190), width=3)

    # Hojas de laurel estilizadas a izquierda y derecha
    cy_l = (y0 + y1) // 2
    for lado_s, bx_l in ((-1, x0 + 68), (1, x1 - 68)):
        for k_leaf in (-2, -1, 0, 1, 2):
            ly_l = cy_l + k_leaf * 28
            lx_l = bx_l + lado_s * abs(k_leaf) * 5
            pd.ellipse((lx_l - 14, ly_l - 8, lx_l + 14, ly_l + 8), fill=(116, 72, 10, 210), outline=(255, 236, 150, 180), width=2)

    # Texto grabado oscuro con brillo dorado inferior
    tx = x0 + (pw - tw) // 2 - bb[0]
    ty = y0 + (ph - (bb[3] - bb[1])) // 2 - bb[1]
    pd.text((tx + 2, ty + 6), txt, font=font, fill=(255, 244, 182, 230))
    pd.text((tx, ty), txt, font=font, fill=(26, 18, 6, 255), stroke_width=4, stroke_fill=(68, 42, 6, 220))

    comb = Image.alpha_composite(sombra, placa)
    if angulo_deg:
        comb = comb.rotate(angulo_deg, resample=Image.Resampling.BICUBIC, expand=True)
    final_1x = comb.resize((comb.width // S, comb.height // S), Image.Resampling.LANCZOS)
    bb_f = final_1x.getbbox()
    if bb_f:
        final_1x = final_1x.crop(bb_f)
    px = max(12, min(MINIATURA_W - final_1x.width - 12, int(cx) - final_1x.width // 2))
    py = max(12, min(MINIATURA_H - final_1x.height - 12, int(cy) - final_1x.height // 2))
    capa = Image.new("RGBA", img.size, (0, 0, 0, 0))
    capa.paste(final_1x, (px, py))
    img.alpha_composite(capa)


def _dibujar_globo_dialogo(
    img: Image.Image,
    texto: str,
    *,
    cx: int = 330,
    cy: int = 470,
    max_ancho: int = 520,
    angulo_deg: float = -3.0,
    cola_hacia: str = "derecha",
    escala: float = 1.0,
) -> None:
    """Globo de dialogo estilo comic/meme LoL ('NAM NAM', 'ESTO ES POR PERU'): blanco con borde negro y colita."""
    palabras = (texto or "").upper().split()
    if not palabras:
        return
    if len(palabras) >= 3:
        mitad = (len(palabras) + 1) // 2
        lineas = [" ".join(palabras[:mitad]), " ".join(palabras[mitad:])]
    elif len(palabras) == 2 and len(" ".join(palabras)) > 11:
        lineas = [palabras[0], palabras[1]]
    else:
        lineas = [" ".join(palabras)]

    S = 2
    esc = min(max(float(escala or 1.0), 0.6), 1.4)
    max_w_2x = int(min(max_ancho * esc, MINIATURA_W - 140)) * S
    dummy = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
    size_2x = int(round((118 if len(lineas) == 1 else 96) * esc)) * S
    min_sz = 46 * S
    font = _cargar_fuente(size_2x)
    while size_2x > min_sz:
        font = _cargar_fuente(size_2x)
        if max(dummy.textbbox((0, 0), ln, font=font)[2] for ln in lineas) <= max_w_2x - 110:
            break
        size_2x -= 8

    bboxes = [dummy.textbbox((0, 0), ln, font=font) for ln in lineas]
    anchos = [bb[2] - bb[0] for bb in bboxes]
    altos = [bb[3] - bb[1] for bb in bboxes]
    gap_ln = 16
    pad_x, pad_y = 66, 44
    box_w = max(anchos) + pad_x * 2
    box_h = sum(altos) + gap_ln * (len(lineas) - 1) + pad_y * 2

    margen = 90
    cola_extra = 85
    w_tot = box_w + margen * 2 + cola_extra
    h_tot = box_h + margen * 2 + cola_extra
    bx0 = margen + (cola_extra if cola_hacia == "izquierda" else 0)
    by0 = margen + 20
    bx1, by1 = bx0 + box_w, by0 + box_h
    rad = min(box_h // 2, 74)

    if cola_hacia == "izquierda":
        p_tip = (bx0 - 68, by0 + int(box_h * 0.25))
        p_b1 = (bx0 + 26, by0 + int(box_h * 0.16))
        p_b2 = (bx0 + 18, by0 + int(box_h * 0.50))
    else:
        p_tip = (bx1 + 68, by0 + int(box_h * 0.25))
        p_b1 = (bx1 - 26, by0 + int(box_h * 0.16))
        p_b2 = (bx1 - 18, by0 + int(box_h * 0.50))

    sombra = Image.new("RGBA", (w_tot, h_tot), (0, 0, 0, 0))
    sd = ImageDraw.Draw(sombra, "RGBA")
    sd.rounded_rectangle((bx0 + 14, by0 + 18, bx1 + 14, by1 + 18), radius=rad, fill=(0, 0, 0, 195))
    sd.polygon([(p_tip[0] + 14, p_tip[1] + 18), (p_b1[0] + 14, p_b1[1] + 18), (p_b2[0] + 14, p_b2[1] + 18)], fill=(0, 0, 0, 195))
    sombra = sombra.filter(ImageFilter.GaussianBlur(radius=14))

    globo = Image.new("RGBA", (w_tot, h_tot), (0, 0, 0, 0))
    gd = ImageDraw.Draw(globo, "RGBA")
    borde_w = 14
    # Borde exterior negro (globo + cola)
    gd.rounded_rectangle((bx0 - borde_w, by0 - borde_w, bx1 + borde_w, by1 + borde_w), radius=rad + borde_w, fill=(10, 12, 18, 255))
    gd.polygon([p_tip, p_b1, p_b2], fill=(10, 12, 18, 255), outline=(10, 12, 18, 255))
    # Relleno blanco limpio
    gd.rounded_rectangle((bx0, by0, bx1, by1), radius=rad, fill=(252, 252, 255, 255))
    # Cola blanca interior ligeramente metida para dejar contorno negro visible
    if cola_hacia == "izquierda":
        p_in = (p_tip[0] + 24, p_tip[1] + 4)
        gd.polygon([p_in, (p_b1[0] + 10, p_b1[1] + 12), (p_b2[0] + 10, p_b2[1] - 12)], fill=(252, 252, 255, 255))
    else:
        p_in = (p_tip[0] - 24, p_tip[1] + 4)
        gd.polygon([p_in, (p_b1[0] - 10, p_b1[1] + 12), (p_b2[0] - 10, p_b2[1] - 12)], fill=(252, 252, 255, 255))

    cur_y = by0 + (box_h - (sum(altos) + gap_ln * (len(lineas) - 1))) // 2
    for ln, bb, tw, th in zip(lineas, bboxes, anchos, altos):
        tx = bx0 + (box_w - tw) // 2 - bb[0]
        ty = cur_y - bb[1]
        gd.text((tx, ty), ln, font=font, fill=(12, 14, 20, 255))
        cur_y += th + gap_ln

    comb = Image.alpha_composite(sombra, globo)
    if angulo_deg:
        comb = comb.rotate(angulo_deg, resample=Image.Resampling.BICUBIC, expand=True)
    final_1x = comb.resize((comb.width // S, comb.height // S), Image.Resampling.LANCZOS)
    bb_f = final_1x.getbbox()
    if bb_f:
        final_1x = final_1x.crop(bb_f)
    px = max(14, min(MINIATURA_W - final_1x.width - 14, int(cx) - final_1x.width // 2))
    py = max(14, min(MINIATURA_H - final_1x.height - 14, int(cy) - final_1x.height // 2))
    capa = Image.new("RGBA", img.size, (0, 0, 0, 0))
    capa.paste(final_1x, (px, py))
    img.alpha_composite(capa)


def _dibujar_item_heroe(
    img: Image.Image,
    icono: Image.Image | None,
    numero_txt: str | None,
    color_glow: tuple[int, int, int] = (210, 60, 255),
    cx: int = 360,
    cy: int = 440,
    size: int = 216,
) -> None:
    """Icono gigante de item con halo neon + numero/dato grande superpuesto (estilo Cho'Gath '17')."""
    img.alpha_composite(_resplandor_radial((cx, cy), int(size * 1.15), color_glow, alpha_max=175))
    img.alpha_composite(_resplandor_radial((cx, cy), int(size * 0.72), (255, 255, 255), alpha_max=95))

    pad = 8
    w_box = size + pad * 2
    margen = 42
    tarjeta = Image.new("RGBA", (w_box + margen * 2, w_box + margen * 2), (0, 0, 0, 0))
    td = ImageDraw.Draw(tarjeta, "RGBA")
    td.rounded_rectangle(
        (margen, margen, margen + w_box, margen + w_box),
        radius=28,
        fill=(14, 16, 26, 250),
        outline=(255, 255, 255, 245),
        width=6,
    )
    if icono is not None:
        ic = icono.convert("RGBA").resize((size, size), Image.Resampling.LANCZOS)
        mask_ic = Image.new("L", (size, size), 0)
        ImageDraw.Draw(mask_ic).rounded_rectangle((0, 0, size - 1, size - 1), radius=22, fill=255)
        tarjeta.paste(ic, (margen + pad, margen + pad), mask_ic)
    else:
        # Sin item elegido: insignia interior estilizada
        td.rounded_rectangle(
            (margen + pad, margen + pad, margen + pad + size, margen + pad + size),
            radius=22,
            fill=(color_glow[0] // 3, color_glow[1] // 3, color_glow[2] // 3, 235),
            outline=color_glow + (220,),
            width=4,
        )
        f_q = _cargar_fuente(110)
        bb_q = td.textbbox((0, 0), "OP", font=f_q)
        td.text(
            (margen + pad + (size - (bb_q[2] - bb_q[0])) // 2 - bb_q[0], margen + pad + (size - (bb_q[3] - bb_q[1])) // 2 - bb_q[1]),
            "OP", font=f_q, fill=(255, 255, 255, 240),
        )

    sombra = Image.new("RGBA", tarjeta.size, (0, 0, 0, 0))
    ImageDraw.Draw(sombra, "RGBA").rounded_rectangle(
        (margen + 6, margen + 12, margen + w_box + 6, margen + w_box + 12),
        radius=28,
        fill=(0, 0, 0, 210),
    )
    sombra = sombra.filter(ImageFilter.GaussianBlur(radius=12))
    comb = Image.alpha_composite(sombra, tarjeta).rotate(-4.0, resample=Image.Resampling.BICUBIC, expand=True)

    capa = Image.new("RGBA", img.size, (0, 0, 0, 0))
    px = max(12, min(MINIATURA_W - comb.width - 12, cx - comb.width // 2))
    py = max(12, min(MINIATURA_H - comb.height - 12, cy - comb.height // 2))
    capa.paste(comb, (px, py))
    img.alpha_composite(capa)

    num = (numero_txt or "").upper().strip()
    if num:
        font_sz = 96 if len(num) <= 4 else (74 if len(num) <= 7 else 58)
        f_num = _cargar_fuente(font_sz)
        d = ImageDraw.Draw(img, "RGBA")
        bb = d.textbbox((0, 0), num, font=f_num, stroke_width=8)
        tw, th = bb[2] - bb[0], bb[3] - bb[1]
        nx = min(MINIATURA_W - tw - 24, cx + size // 2 - tw // 2 + 12)
        ny = min(MINIATURA_H - th - 20, cy + size // 2 - th // 2 + 14)
        d.text((nx + 5, ny + 7), num, font=f_num, fill=(0, 0, 0, 235), stroke_width=8, stroke_fill=(0, 0, 0, 235))
        d.text((nx, ny), num, font=f_num, fill=(255, 255, 255, 255), stroke_width=8, stroke_fill=(12, 14, 20, 255))


def _dibujar_stats_laterales(
    img: Image.Image,
    badge_texto: str | None,
    iconos_items: list[Image.Image],
    color_acento: str = "#FFD400",
) -> None:
    """Dos capsulas luminosas a los costados del campeon (estilo '310 LP · 26:00')."""
    raw = str(badge_texto or "").strip()
    if "|" in raw:
        izq_txt, der_txt = [p.strip().upper() for p in raw.split("|", 1)]
    elif "·" in raw:
        izq_txt, der_txt = [p.strip().upper() for p in raw.split("·", 1)]
    elif raw:
        izq_txt = raw.upper()
        der_txt = "FULL BUILD" if len(iconos_items) >= 2 else "1V9"
    else:
        izq_txt = "1V9"
        der_txt = "BUILD"

    borde = _hex_a_rgba(color_acento if color_acento.upper() != "#FF3B30" else "#E6F4FF", 230)

    def _capsula(texto_c: str, icono_c: Image.Image | None, lado_c: str) -> None:
        if not texto_c:
            return
        fs = 74 if len(texto_c) <= 6 else (58 if len(texto_c) <= 9 else 46)
        font = _cargar_fuente(fs)
        d0 = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
        bb = d0.textbbox((0, 0), texto_c, font=font)
        tw, th = bb[2] - bb[0], max(bb[3] - bb[1], 56)
        ic_sz = 72 if icono_c is not None else 0
        gap = 16 if icono_c is not None else 0
        pad_x, pad_y = 26, 20
        bw = max(230, pad_x * 2 + tw + ic_sz + gap)
        bh = max(116, th + pad_y * 2)
        x0 = 42 if lado_c == "izq" else MINIATURA_W - bw - 42
        y0 = 285

        sombra = Image.new("RGBA", img.size, (0, 0, 0, 0))
        ImageDraw.Draw(sombra, "RGBA").rounded_rectangle((x0 + 4, y0 + 10, x0 + bw + 4, y0 + bh + 10), radius=20, fill=(0, 0, 0, 200))
        sombra = sombra.filter(ImageFilter.GaussianBlur(radius=10))
        img.alpha_composite(sombra)

        d = ImageDraw.Draw(img, "RGBA")
        d.rounded_rectangle((x0, y0, x0 + bw, y0 + bh), radius=20, fill=(12, 18, 26, 232), outline=borde, width=4)
        cur_x = x0 + pad_x
        if icono_c is not None:
            ic = icono_c.convert("RGBA").resize((ic_sz, ic_sz), Image.Resampling.LANCZOS)
            mask_ic = Image.new("L", (ic_sz, ic_sz), 0)
            ImageDraw.Draw(mask_ic).rounded_rectangle((0, 0, ic_sz - 1, ic_sz - 1), radius=12, fill=255)
            img.paste(ic, (cur_x, y0 + (bh - ic_sz) // 2), mask_ic)
            cur_x += ic_sz + gap
            d = ImageDraw.Draw(img, "RGBA")
        else:
            cur_x = x0 + (bw - tw) // 2
        ty = y0 + (bh - (bb[3] - bb[1])) // 2 - bb[1]
        d.text((cur_x + 3, ty + 4), texto_c, font=font, fill=(0, 0, 0, 220))
        d.text((cur_x, ty), texto_c, font=font, fill=(255, 255, 255, 255))

    _capsula(izq_txt, iconos_items[0] if len(iconos_items) >= 1 else None, "izq")
    _capsula(der_txt, iconos_items[1] if len(iconos_items) >= 2 else None, "der")


def _fondo_zoom_cara(splash: Image.Image, campeon: str, zoom: float = 2.2) -> Image.Image:
    """Primer plano dramatico: recorte grande alrededor de la cara del campeon, difuminado y oscuro.
    Funciona aunque el campeon este de espaldas o de perfil porque no duplica la pose completa."""
    rgb = splash.convert("RGB")
    w, h = rgb.size
    fy = FACE_Y_OVERRIDES.get(normalizar_id_campeon(campeon), 0.30)
    fx = _foco_x(rgb)
    cw = w / max(zoom, 1.0)
    ch = cw * MINIATURA_H / MINIATURA_W
    if ch > h:
        ch = float(h)
        cw = ch * MINIATURA_W / MINIATURA_H
    x0 = min(max(fx * w - cw / 2, 0.0), max(w - cw, 0.0))
    y0 = min(max(fy * h - ch / 2, 0.0), max(h - ch, 0.0))
    rec = rgb.crop((int(x0), int(y0), int(x0 + cw), int(y0 + ch))).resize((MINIATURA_W, MINIATURA_H), Image.Resampling.LANCZOS)
    rec = rec.filter(ImageFilter.GaussianBlur(radius=5.0))
    rec = ImageEnhance.Brightness(rec).enhance(0.45)
    rec = ImageEnhance.Color(rec).enhance(1.15)
    oscuro, _claro = _paleta_desde_splash(rgb, desplazar_matiz=0.0)
    return Image.blend(Image.new("RGB", (MINIATURA_W, MINIATURA_H), oscuro), rec, 0.78)


def renderizar_miniatura_yt(
    salida_path: str | Path,
    *,
    campeon: str,
    texto: str,
    skin_id: int = 0,
    rival: str | None = None,
    badge_texto: str | None = None,
    item_id: int | str | None = None,
    item_ids: list[int | str] | None = None,
    fondo_frame: Image.Image | str | Path | None = None,
    vod_path: str | Path | None = None,
    vod_segundo: float = 120.0,
    reaccion_png: str | Path | None = None,
    angulo_texto: float | None = None,
    posicion_texto: str | None = None,
    max_ancho_texto: int | None = None,
    plantilla: dict[str, Any] | None = None,
    cache_dir: Path | None = None,
    usar_eco: bool = False,
    espejar_fondo: bool = False,
    guardar_preview_feed: bool = False,
    modo_fondo: str | None = None,
    estilo_texto: str | None = None,
    color_texto: str | None = None,
    color_texto2: str | None = None,
    texto_escala: float = 1.0,
    eco_skin_id: int | None = None,
    eco_escala: float = 0.90,
    eco_offset_x: int = 0,
    eco_offset_y: int = 0,
    eco_opacidad: float = 0.52,
    plantilla_estilo: str | None = None,
    texto_x: int | None = None,
    texto_y: int | None = None,
) -> Path:
    """Genera una miniatura 1280x720 lista para YouTube usando assets reales."""
    if cache_dir is not None:
        cache = Path(cache_dir)
    else:
        try:
            from config_utils import BASE_DIR as _BASE_DIR
            cache = Path(_BASE_DIR) / "cache_riot"
        except Exception:
            cache = Path("cache_riot")
    pl = dict(PLANTILLAS_DEFAULT[0])
    if plantilla:
        pl.update(plantilla)
    est_pl = str(plantilla_estilo or "clasica").strip().lower()
    if est_pl not in _CLAVES_PLANTILLA_ESTILO:
        est_pl = "clasica"
    color_user_explicito = bool(color_texto and str(color_texto).strip().lower() != "auto")
    if color_user_explicito:
        pl["color_texto"] = str(color_texto).strip()
    color2_eff = str(color_texto2).strip() if color_texto2 and str(color_texto2).strip().lower() != "auto" else None
    if est_pl == "bicolor_abajo":
        if not color_user_explicito:
            pl["color_texto"] = "#FFFFFF"
        if color2_eff is None:
            color2_eff = "#00E5FF"
    modo_bg = str(modo_fondo or ("eco" if usar_eco else "limpio")).strip().lower()
    if modo_bg not in MODOS_FONDO:
        modo_bg = "eco" if usar_eco else "limpio"
    usar_eco = modo_bg in ("eco", "eco_espejado", "eco_otra_skin", "eco_rival", "eco_neon")
    kw_txt = {"estilo": estilo_texto, "color2_hex": color2_eff, "escala": texto_escala}
    pos_libre_eff = (int(texto_x), int(texto_y)) if (texto_x is not None and texto_y is not None) else None

    splash_champ = descargar_splash_campeon(campeon, cache, centered=True, skin_id=skin_id)
    splash_rival = descargar_splash_campeon(rival, cache, centered=True) if rival else None

    if espejar_fondo and splash_champ is not None:
        splash_champ = splash_champ.transpose(Image.Transpose.FLIP_LEFT_RIGHT)

    lista_ids: list[int | str] = list(item_ids) if item_ids is not None else ([item_id] if item_id else [])
    iconos_items = [ic for iid in lista_ids[:4] if (ic := descargar_icono_item(iid, cache)) is not None]

    # 1) Fondo: frame del VOD si se pasa; eco solo si usar_eco=True; por defecto base limpia oscura/desenfocada
    fondo: Image.Image | None = None
    usa_fondo_externo = False
    if isinstance(fondo_frame, (str, Path)) and Path(fondo_frame).exists():
        with Image.open(fondo_frame) as im_bg:
            fondo = im_bg.convert("RGB")
        usa_fondo_externo = True
    elif isinstance(fondo_frame, Image.Image):
        fondo = fondo_frame.convert("RGB")
        usa_fondo_externo = True
    elif vod_path:
        fondo = extraer_frame_vod(vod_path, segundo=vod_segundo)
        usa_fondo_externo = fondo is not None

    if usa_fondo_externo and fondo is not None:
        fondo = _cover_resize(fondo, MINIATURA_W, MINIATURA_H, focal_x=0.5, focal_y=0.22)
        if est_pl == "momento_clave" or modo_bg == "frame_vod":
            fondo = fondo.filter(ImageFilter.GaussianBlur(radius=1.6))
            fondo = ImageEnhance.Brightness(fondo).enhance(0.88)
            fondo = ImageEnhance.Contrast(fondo).enhance(1.10)
            fondo = ImageEnhance.Color(fondo).enhance(1.18)
        else:
            fondo = fondo.filter(ImageFilter.GaussianBlur(radius=4.5))
            fondo = ImageEnhance.Brightness(fondo).enhance(0.75)
            fondo = ImageEnhance.Color(fondo).enhance(1.15)
    elif est_pl == "momento_clave" and splash_champ is not None:
        # Sin VOD disponible (ej. creador rapido): fallback dramatico de primer plano
        fondo = _fondo_zoom_cara(splash_champ, campeon=campeon, zoom=1.8)
    elif usar_eco and splash_champ is not None:
        lado_prev = pl.get("lado_sujeto", "derecha")
        face_eco = (820, 370) if lado_prev == "izquierda" else (460, 370)
        eco_champ = campeon
        splash_eco = splash_champ
        if modo_bg == "eco_espejado":
            splash_eco = splash_champ.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        elif modo_bg == "eco_otra_skin":
            try:
                target_sk = (
                    int(eco_skin_id)
                    if eco_skin_id is not None and str(eco_skin_id).strip().lower() not in ("", "auto")
                    else None
                )
            except (TypeError, ValueError):
                target_sk = None
            if target_sk is None or int(target_sk) == int(skin_id):
                try:
                    sks = listar_skins_campeon(campeon, cache)
                    alts = [int(n) for n, _nm in sks if int(n) != int(skin_id)]
                    target_sk = alts[0] if alts else (0 if int(skin_id) != 0 else None)
                except Exception:
                    target_sk = 0 if int(skin_id) != 0 else None
            if target_sk is not None and int(target_sk) != int(skin_id):
                alt_im = descargar_splash_campeon(campeon, cache, centered=True, skin_id=int(target_sk))
                if alt_im is not None:
                    splash_eco = alt_im.transpose(Image.Transpose.FLIP_LEFT_RIGHT) if espejar_fondo else alt_im
        elif modo_bg == "eco_rival":
            if splash_rival is not None and rival:
                splash_eco = splash_rival
                eco_champ = rival
            else:
                splash_eco = splash_champ.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        eco_sc = min(max(float(eco_escala or 0.90), 0.50), 1.40)
        eco_op = min(max(float(eco_opacidad if eco_opacidad is not None else 0.52), 0.15), 0.95)
        eco_ox = int(min(max(int(eco_offset_x or 0), -400), 400))
        eco_oy = int(min(max(int(eco_offset_y or 0), -250), 250))
        if modo_bg == "eco_neon":
            fondo = _crear_fondo_eco_neon(
                splash_eco,
                campeon=eco_champ,
                face=face_eco,
                scale=eco_sc,
                opacidad=max(eco_op, 0.35),
                offset_x=eco_ox,
                offset_y=eco_oy,
                color_acento=color_texto if color_user_explicito else pl.get("color_acento"),
            )
        else:
            fondo = _crear_fondo_eco(
                splash_eco,
                campeon=eco_champ,
                face=face_eco,
                scale=eco_sc,
                opacidad=eco_op,
                offset_x=eco_ox,
                offset_y=eco_oy,
            )
    elif modo_bg == "zoom_cara" and splash_champ is not None:
        fondo = _fondo_zoom_cara(splash_champ, campeon=campeon)
    elif splash_champ is not None:
        fondo = _fondo_base_limpio(splash_champ, blur_radio=12.0, brillo=0.38)
    else:
        fondo = Image.new("RGB", (MINIATURA_W, MINIATURA_H), (10, 14, 24))

    lado = pl.get("lado_sujeto", "derecha")
    sujeto_png: Image.Image | None = None
    if reaccion_png and Path(reaccion_png).exists():
        with Image.open(reaccion_png) as im_s:
            sujeto_png = im_s.convert("RGBA")
    es_recorte = _tiene_fondo_transparente(sujeto_png) if sujeto_png is not None else False
    facecam_opaca = sujeto_png is not None and not es_recorte

    lado_oscuro = "derecha" if (lado == "izquierda" and not facecam_opaca) else "izquierda"
    lienzo = _aplicar_vineta_suave(fondo, lado_oscuro=lado_oscuro)

    # Resplandor radial sutil detras del sujeto: une el fondo oscuro con el panel lateral
    if splash_champ is not None and not usa_fondo_externo and lado in ("derecha", "izquierda"):
        _osc, claro = _paleta_desde_splash(splash_champ, desplazar_matiz=0.0)
        cx_glow = 900 if (lado == "derecha" or facecam_opaca) else 380
        lienzo.alpha_composite(_resplandor_radial((cx_glow, 330), 430, claro, alpha_max=70))

    # 2) Sujeto principal
    if lado == "ambos" and splash_champ is not None and splash_rival is not None:
        p_izq = _panel_fundido_lateral(splash_rival, 670, MINIATURA_H, lado="izquierda", focal_x=0.45, focal_y=0.16)
        p_der = _panel_fundido_lateral(splash_champ, 670, MINIATURA_H, lado="derecha", focal_x=0.55, focal_y=0.16)
        lienzo.paste(p_izq, (0, 0), p_izq)
        lienzo.paste(p_der, (MINIATURA_W - p_der.width, 0), p_der)
        _dibujar_separador_duelo(lienzo)
    elif facecam_opaca and sujeto_png is not None:
        if splash_champ is not None:
            panel_c = _panel_fundido_lateral(splash_champ, ancho=800, alto=MINIATURA_H, lado="derecha")
            lienzo.paste(panel_c, (480, 0), panel_c)
        _dibujar_tarjeta_facecam(
            lienzo,
            sujeto_png.convert("RGB"),
            x=48,
            y=366,
            ancho=472,
            alto=310,
            color_borde=pl.get("color_acento", "#00E5FF"),
            angulo_deg=-1.8,
        )
    elif sujeto_png is not None:
        if splash_champ is not None:
            panel_bg = _panel_fundido_lateral(splash_champ, ancho=760, alto=MINIATURA_H, lado="izquierda")
            arr_a = panel_bg.getchannel("A").point(lambda v: int(v * 0.72))
            panel_bg.putalpha(arr_a)
            lienzo.paste(panel_bg, (0, 0), panel_bg)
        alfa_orig = sujeto_png.getchannel("A")
        rgb_mej = _mejorar_foto_reaccion(sujeto_png.convert("RGB"))
        sujeto_ok = rgb_mej.convert("RGBA")
        sujeto_ok.putalpha(alfa_orig)
        escala = min(540.0 / max(sujeto_ok.width, 1), 660.0 / max(sujeto_ok.height, 1))
        nw = max(1, int(round(sujeto_ok.width * escala)))
        nh = max(1, int(round(sujeto_ok.height * escala)))
        sujeto_ok = sujeto_ok.resize((nw, nh), Image.Resampling.LANCZOS)
        pegado = _aplicar_borde_png(sujeto_ok, grosor=8, color=(255, 255, 255, 255))
        px = MINIATURA_W - pegado.width + 10
        py = MINIATURA_H - pegado.height + 24
        lienzo.paste(pegado, (px, py), pegado)
    elif splash_champ is not None:
        if est_pl in ("bicolor_abajo", "stats_laterales", "placa_dorada"):
            # Campeon centrado a pantalla completa (estilo "ESTA ROTISIMO" / "310 LP · 26:00")
            full_c = _cover_resize(splash_champ.convert("RGB"), MINIATURA_W, MINIATURA_H, focal_x=0.5, focal_y=0.20)
            full_c = ImageEnhance.Color(full_c).enhance(1.16)
            full_c = ImageEnhance.Contrast(full_c).enhance(1.10)
            full_c = full_c.filter(ImageFilter.UnsharpMask(radius=1.5, percent=85, threshold=2))
            lienzo = _aplicar_vineta_suave(full_c, lado_oscuro=lado_oscuro)
        elif est_pl == "momento_clave" and usa_fondo_externo:
            # En momento clave con frame real del VOD, el campeon va mas sutil a un borde sin tapar la jugada
            panel_mc = _panel_fundido_lateral(splash_champ, ancho=540, alto=MINIATURA_H, lado=lado, fade_ratio=0.45)
            arr_mc = panel_mc.getchannel("A").point(lambda v: int(v * 0.86))
            panel_mc.putalpha(arr_mc)
            lienzo.paste(panel_mc, (MINIATURA_W - panel_mc.width if lado == "derecha" else 0, 0), panel_mc)
        elif usar_eco and lado in ("derecha", "izquierda"):
            # Sombra suave de oclusion detras del borde interno del campeon para mandar el eco atras
            sombra_sep = Image.new("RGBA", (MINIATURA_W, MINIATURA_H), (0, 0, 0, 0))
            ds = ImageDraw.Draw(sombra_sep)
            if lado == "derecha":
                ds.rectangle((500, 0, 610, MINIATURA_H), fill=(4, 6, 14, 115))
            else:
                ds.rectangle((670, 0, 780, MINIATURA_H), fill=(4, 6, 14, 115))
            sombra_sep = sombra_sep.filter(ImageFilter.GaussianBlur(radius=26))
            lienzo.alpha_composite(sombra_sep)
            panel = _panel_fundido_lateral(splash_champ, ancho=820, alto=MINIATURA_H, lado=lado, fade_ratio=0.20)
            px = MINIATURA_W - panel.width if lado == "derecha" else 0
            lienzo.paste(panel, (px, 0), panel)
        else:
            panel = _panel_fundido_lateral(splash_champ, ancho=800, alto=MINIATURA_H, lado=lado)
            px = 480 if lado == "derecha" else 0
            lienzo.paste(panel, (px, 0), panel)

    # 3) Texto principal con supersampling 2x (o globo de dialogo)
    pos_txt = posicion_texto or pl.get("posicion_texto", "auto")
    ancho_txt = int(max_ancho_texto) if max_ancho_texto is not None else TEXTO_ANCHO_MAX
    if facecam_opaca and pos_libre_eff is None:
        pos_txt = "arriba_izq"
    elif est_pl in ("bicolor_abajo", "momento_clave") and (not posicion_texto or posicion_texto == "auto") and pos_libre_eff is None:
        pos_txt = "abajo_centro"
    elif est_pl == "stats_laterales" and (not posicion_texto or posicion_texto == "auto") and pos_libre_eff is None:
        pos_txt = "abajo_centro"
    elif pos_txt == "auto":
        pos_txt = "arriba_der" if lado == "izquierda" else "arriba_izq"
        if max_ancho_texto is None and lado in ("derecha", "izquierda") and sujeto_png is None:
            # Auto real: medir el espacio libre antes de chocar con la cara/cuerpo del campeon
            try:
                _lado_a, ancho_txt = analizar_zona_texto(lienzo, lado_forzado=pos_txt)
            except Exception:
                ancho_txt = TEXTO_ANCHO_MAX
    color_txt = pl.get("color_texto", "#FFD400")
    ang = pl.get("angulo_texto", -2.5) if angulo_texto is None else angulo_texto
    if est_pl == "placa_dorada":
        px_d, py_d = pos_libre_eff if pos_libre_eff is not None else (MINIATURA_W // 2, 578)
        _dibujar_placa_dorada(
            lienzo,
            texto,
            cx=px_d,
            cy=py_d,
            max_ancho=780,
            angulo_deg=ang if angulo_texto is not None else 0.0,
            escala=texto_escala,
        )
    elif est_pl == "globo_dialogo":
        gx_def = 330 if lado != "izquierda" else MINIATURA_W - 330
        gy_def = 430 if not facecam_opaca else 180
        gx, gy = pos_libre_eff if pos_libre_eff is not None else (gx_def, gy_def)
        _dibujar_globo_dialogo(
            lienzo,
            texto,
            cx=gx,
            cy=gy,
            max_ancho=540,
            angulo_deg=ang,
            cola_hacia="izquierda" if lado == "izquierda" else "derecha",
            escala=texto_escala,
        )
    elif pos_libre_eff is not None:
        _dibujar_texto_impacto_2x(
            lienzo,
            texto,
            48,
            42,
            min(ancho_txt + 120, MINIATURA_W - 120),
            color_hex=color_txt,
            alinear="center",
            angulo=ang,
            pos_libre=pos_libre_eff,
            **kw_txt,
        )
    elif facecam_opaca:
        _dibujar_texto_impacto_2x(
            lienzo,
            texto,
            48,
            34,
            min(ancho_txt, 540),
            color_hex=color_txt,
            alinear="left",
            angulo=ang,
            max_size_1x=112,
            **kw_txt,
        )
    elif pos_txt in ("abajo_centro", "abajo_izq", "abajo_der"):
        alin_ab = {"abajo_centro": "center", "abajo_izq": "left", "abajo_der": "right"}[pos_txt]
        _dibujar_texto_impacto_2x(
            lienzo,
            texto,
            190 if alin_ab == "center" else 48,
            22,
            MINIATURA_W - 380 if alin_ab == "center" else ancho_txt,
            color_hex=color_txt,
            alinear=alin_ab,
            angulo=ang,
            desde_abajo=True,
            max_size_1x=126 if est_pl == "bicolor_abajo" else 114,
            **kw_txt,
        )
    elif pos_txt == "centro_centro":
        _dibujar_texto_impacto_2x(
            lienzo, texto, 60, 0, MINIATURA_W - 200, color_hex=color_txt, alinear="center", angulo=ang,
            centro_vertical=True, **kw_txt,
        )
    elif pos_txt == "arriba_centro":
        _dibujar_texto_impacto_2x(lienzo, texto, 60, 34, MINIATURA_W - 120, color_hex=color_txt, alinear="center", angulo=ang, **kw_txt)
    elif pos_txt == "arriba_der":
        _dibujar_texto_impacto_2x(lienzo, texto, MINIATURA_W - ancho_txt - 48, 42, ancho_txt, color_hex=color_txt, alinear="right", angulo=-ang, **kw_txt)
    elif pos_txt == "centro_der":
        _dibujar_texto_impacto_2x(lienzo, texto, MINIATURA_W - ancho_txt - 48, 140, ancho_txt, color_hex=color_txt, alinear="right", angulo=-ang, **kw_txt)
    elif pos_txt == "centro_izq":
        _dibujar_texto_impacto_2x(lienzo, texto, 48, 140, ancho_txt, color_hex=color_txt, alinear="left", angulo=ang, **kw_txt)
    else:
        _dibujar_texto_impacto_2x(lienzo, texto, 48, 42, ancho_txt, color_hex=color_txt, alinear="left", angulo=ang, **kw_txt)

    # 4) Zona de items / stats segun plantilla
    if est_pl == "item_heroe":
        glow_ih = _paleta_desde_splash(splash_champ, desplazar_matiz=0.0)[1] if splash_champ is not None else (210, 60, 255)
        cx_ih = 360 if lado != "izquierda" else MINIATURA_W - 360
        _dibujar_item_heroe(
            lienzo,
            iconos_items[0] if iconos_items else None,
            badge_texto or ("1V9" if not iconos_items else None),
            color_glow=glow_ih,
            cx=cx_ih,
            cy=470,
        )
    elif est_pl == "stats_laterales":
        _dibujar_stats_laterales(
            lienzo,
            badge_texto=badge_texto,
            iconos_items=iconos_items,
            color_acento=pl.get("color_acento", "#FFD400"),
        )
    elif pl.get("mostrar_badge", True) and est_pl not in ("bicolor_abajo", "globo_dialogo", "placa_dorada"):
        _dibujar_zona_inferior_izq(
            lienzo,
            badge_texto=badge_texto,
            iconos_items=iconos_items,
            x=48,
            color_acento=pl.get("color_acento", "#FF3B30"),
        )

    out_path = Path(salida_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    final_rgb = lienzo.convert("RGB")
    data_jpeg = b""
    for cal in (95, 90, 82, 74):
        buf = BytesIO()
        final_rgb.save(buf, format="JPEG", quality=cal, subsampling=0 if cal >= 90 else 2, optimize=True)
        data_jpeg = buf.getvalue()
        if len(data_jpeg) <= YOUTUBE_THUMB_MAX_BYTES:
            break
    _escribir_atomico_bytes(out_path, data_jpeg)

    if guardar_preview_feed:
        prev_path = out_path.with_name(out_path.stem + "_feed336.jpg")
        buf_prev = BytesIO()
        final_rgb.resize((336, 189), Image.Resampling.LANCZOS).save(buf_prev, format="JPEG", quality=90)
        _escribir_atomico_bytes(prev_path, buf_prev.getvalue())

    return out_path


ANGULOS_MINIATURA_DINAMICA: tuple[dict[str, Any], ...] = (
    {
        "angulo": "A",
        "clave": "comunidad",
        "etiqueta": "A · Tu cara",
        "descripcion": "Para quienes ya te conocen.",
        "plantilla": {
            "nombre": "reaccion_texto",
            "lado_sujeto": "derecha",
            "posicion_texto": "centro_izq",
            "color_texto": "#FFFFFF",
            "color_acento": "#00E5FF",
            "mostrar_badge": False,
            "angulo_texto": -2.5,
        },
        "usa_reaccion": True,
        "usa_items": False,
        "usa_badge": False,
    },
    {
        "angulo": "B",
        "clave": "tecnica",
        "etiqueta": "B · Build y partida",
        "descripcion": "Ítems y KDA, sin tu cara.",
        "plantilla": {
            "nombre": "stat_item",
            "lado_sujeto": "derecha",
            "posicion_texto": "arriba_izq",
            "color_texto": "#FFD400",
            "color_acento": "#FF3B30",
            "mostrar_badge": True,
            "angulo_texto": -2.5,
        },
        "usa_reaccion": False,
        "usa_items": True,
        "usa_badge": True,
    },
    {
        "angulo": "C",
        "clave": "curiosidad",
        "etiqueta": "C · Curiosidad",
        "descripcion": "Limpia, para atraer público nuevo.",
        "plantilla": {
            "nombre": "matchup_duelo",
            "lado_sujeto": "ambos",
            "posicion_texto": "abajo_centro",
            "color_texto": "#FFFFFF",
            "color_acento": "#F5B800",
            "mostrar_badge": False,
            "angulo_texto": -1.2,
        },
        "usa_reaccion": False,
        "usa_items": False,
        "usa_badge": False,
    },
)


def _limpiar_texto_miniatura(raw: str, fallback: str, max_chars: int = 24) -> str:
    txt = re.sub(r"[\"'`“”‘’]+", "", str(raw or "")).strip()
    txt = re.sub(r"[\U0001F000-\U0001FAFF\U00002600-\U000027BF]", "", txt)
    txt = re.sub(r"\s+", " ", txt).strip().upper()
    if not txt:
        return fallback
    if len(txt) > max_chars:
        cortado = txt[:max_chars].rsplit(" ", 1)[0].strip()
        txt = cortado if len(cortado) >= 4 else txt[:max_chars].strip()
    return txt or fallback


def _tiene_clave_ia_pack(config: dict | None = None) -> bool:
    provs = (config.get("proveedores") or {}) if isinstance(config, dict) else {}
    if any(str(v or "").strip() for v in provs.values()):
        return True
    for k in (
        "GEMINI_API_KEY",
        "GROQ_API_KEY",
        "MISTRAL_API_KEY",
        "COHERE_API_KEY",
        "OPENROUTER_API_KEY",
        "SAMBANOVA_API_KEY",
        "NVIDIA_API_KEY",
        "CLOUDFLARE_API_TOKEN",
    ):
        if (os.environ.get(k) or "").strip():
            return True
    return False


def sugerir_textos_pack_dinamico(
    *,
    campeon: str,
    rival: str | None = None,
    kda_str: str = "",
    badge_texto: str = "",
    items_nombres: list[str] | None = None,
    texto_base: str = "",
    contexto: str = "",
    usar_ia: bool = True,
    config: dict | None = None,
    usar_biblioteca: bool = True,
    banco_estilo_path: Path | None = None,
) -> dict[str, str]:
    """Devuelve 3 textos distintos ({'A', 'B', 'C'}) para Miniaturas dinámicas / Prueba A/B."""
    camp_u = re.sub(r"[^A-Za-zÁÉÍÓÚÑáéíóúñ0-9' ]+", "", str(campeon or "CAMPEON")).strip().upper() or "CAMPEON"
    tb_clean = _limpiar_texto_miniatura(texto_base, "", max_chars=22)

    fb_a = "NO ME LA CREO" if tb_clean != "NO ME LA CREO" else "MIRÁ ESTA PARTIDA"
    if tb_clean:
        fb_b = tb_clean
    elif (kda_str or "").strip():
        fb_b = "FULL BUILD"
    else:
        fb_b = "BUILD ROTA"
    fb_c = "1V1 IMPOSIBLE" if (rival or "").strip() else f"¿{camp_u[:10]} ROTO?"

    textos = {"A": fb_a, "B": fb_b, "C": fb_c}
    if not usar_ia or not _tiene_clave_ia_pack(config):
        return textos

    try:
        import ia_clientes as _ia

        info_rival = f" vs {rival}" if (rival or "").strip() else ""
        info_kda = f" | KDA real: {kda_str}" if (kda_str or "").strip() else ""
        items_clean = [str(x).strip() for x in (items_nombres or []) if str(x).strip()][:4]
        info_items = f"\nÍtems elegidos: {', '.join(items_clean)}." if items_clean else ""
        badge_clean = str(badge_texto or "").strip().upper()
        info_badge = (
            f'\nRecuadro inferior ya visible en B: "{badge_clean}" (NO repitas palabras de este recuadro en el título B; complementalo).'
            if badge_clean and badge_clean != (kda_str or "").strip().upper()
            else ""
        )
        info_ctx = f"\nQué pasó en la partida: {str(contexto).strip()[:450]}" if str(contexto or "").strip() else ""
        info_bib = ""
        if usar_biblioteca:
            try:
                import banco_estilo as _be
                bloque_bib = _be.construir_bloque_estilo_miniaturas(path=banco_estilo_path)
                if bloque_bib:
                    info_bib = f"\nEstilo del canal (Biblioteca, usalo como referencia sin copiar literal):\n{bloque_bib}"
            except Exception:
                info_bib = ""
        prompt = (
            "Sos un estratega experto en CTR y miniaturas dinámicas de YouTube para League of Legends en español rioplatense/gamer natural.\n"
            f"Partida: {campeon}{info_rival}{info_kda}.{info_items}{info_badge}{info_ctx}{info_bib}\n"
            "Generá 3 textos en MAYÚSCULAS, de 2 a 3 palabras (máx 22 caracteres), SIN emojis ni comillas, específicos a lo ocurrido en la partida (evitá clichés genéricos si hay datos concretos).\n"
            "Reglas estrictas:\n"
            "- Prohibido repetir palabras entre A, B y C.\n"
            "- En B está prohibido repetir palabras que ya aparezcan en el recuadro inferior.\n"
            "- A (comunidad/reacción personal): emoción cercana o reacción a lo que se vivió en esta partida.\n"
            "- B (build/daño/matchup): enfoque técnico que complemente el recuadro inferior (build, escalado, daño o dominio de línea).\n"
            "- C (curiosidad/duelo para público nuevo): pregunta o gancho de intriga para quien no conoce el canal.\n"
            "- Evitá frases con doble sentido, vulgares o raras (ej. 'ME LA COMÍ'); usá expresiones limpias de hype gamer.\n"
            'Devolvé ÚNICAMENTE un JSON válido: {"A": "...", "B": "...", "C": "..."}'
        )
        datos = _ia._pedir_json_ia(
            [_ia._parte_texto(prompt)],
            etiqueta="miniaturas_3_angulos",
            vision=False,
            temperature=0.6,
            max_tokens=512,
            timeout=30.0,
            preferir_flash=True,
        )
        if isinstance(datos, list) and datos and isinstance(datos[0], dict):
            obj = datos[0]
            cand_a = _limpiar_texto_miniatura(obj.get("A", ""), fb_a)
            cand_b = _limpiar_texto_miniatura(obj.get("B", ""), fb_b)
            cand_c = _limpiar_texto_miniatura(obj.get("C", ""), fb_c)
            if len({cand_a, cand_b, cand_c}) == 3:
                return {"A": cand_a, "B": cand_b, "C": cand_c}
            textos = {"A": cand_a, "B": cand_b, "C": cand_c}
    except Exception:
        pass
    return textos


_REACCION_EXTS = {".png", ".webp", ".jpg", ".jpeg"}


def carpeta_reacciones_favoritas(cache_dir: str | Path) -> Path:
    """Devuelve la carpeta local donde se guardan las fotos de reacción favoritas."""
    return Path(cache_dir) / "reacciones_favoritas"


def listar_reacciones_favoritas(cache_dir: str | Path, limite: int = 6) -> list[Path]:
    """Lista las fotos de reacción guardadas ordenadas de más reciente a más antigua."""
    carpeta = carpeta_reacciones_favoritas(cache_dir)
    if not carpeta.is_dir():
        return []
    archivos: list[tuple[float, Path]] = []
    for p in carpeta.iterdir():
        if p.is_file() and p.suffix.lower() in _REACCION_EXTS:
            try:
                archivos.append((p.stat().st_mtime, p))
            except OSError:
                continue
    archivos.sort(key=lambda it: it[0], reverse=True)
    return [p for _mt, p in archivos[: max(0, int(limite))]]


def guardar_reaccion_favorita(origen: str | Path, cache_dir: str | Path) -> Path:
    """Copia atómicamente una foto de reacción a la carpeta de favoritas y devuelve su ruta."""
    src = Path(origen)
    if not src.is_file():
        raise FileNotFoundError(f"No existe la foto de reacción: {src}")
    ext = src.suffix.lower()
    if ext not in _REACCION_EXTS:
        ext = ".png"
    stem = re.sub(r"[^A-Za-z0-9_-]+", "_", src.stem).strip("_") or "reaccion"
    carpeta = carpeta_reacciones_favoritas(cache_dir)
    carpeta.mkdir(parents=True, exist_ok=True)
    dest = carpeta / f"{stem}{ext}"
    _escribir_atomico_bytes(dest, src.read_bytes())
    return dest


def eliminar_reaccion_favorita(ruta: str | Path, cache_dir: str | Path) -> bool:
    """Elimina una foto favorita solo si reside estrictamente dentro de reacciones_favoritas/."""
    carpeta = carpeta_reacciones_favoritas(cache_dir).resolve()
    target = Path(ruta).resolve()
    try:
        target.relative_to(carpeta)
    except ValueError:
        return False
    if not target.is_file():
        return False
    target.unlink(missing_ok=True)
    return True


def _renderizar_una_variante_pack(
    out_dir: Path,
    pref: str,
    spec: dict[str, Any],
    *,
    texto_v: str,
    campeon: str,
    skin_id: int = 0,
    rival_limpio: str | None = None,
    badge_texto: str | None = None,
    item_ids: list[int | str] | None = None,
    reaccion_png: str | Path | None = None,
    vod_path: str | Path | None = None,
    vod_segundo: float = 120.0,
    cache_dir: Path | None = None,
    guardar_preview_feed: bool = True,
    estilo_global: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    ang = str(spec["angulo"])
    clave = str(spec["clave"])
    pl = dict(spec["plantilla"])
    usar_eco_v = False
    espejar_v = False
    rival_v = rival_limpio if ang == "C" else None

    if ang == "A" and not reaccion_png:
        # Diferenciar A de B sin foto propia: encuadre espejado a la izquierda + fondo limpio + texto a la derecha
        pl.update({
            "lado_sujeto": "izquierda",
            "posicion_texto": "arriba_der",
            "color_texto": "#FFFFFF",
            "color_acento": "#00E5FF",
            "angulo_texto": -2.0,
        })
        espejar_v = True
        usar_eco_v = False
    elif ang == "C" and not rival_limpio:
        pl.update({
            "lado_sujeto": "izquierda",
            "posicion_texto": "arriba_der",
            "color_acento": "#FF3B30",
            "angulo_texto": -2.0,
        })
        usar_eco_v = True
        espejar_v = True

    # Heredar el estilo del creador de arriba (eco, volteo, posicion, letra) para que el pack sea consistente
    eg = dict(estilo_global or {})
    modo_g = str(eg.get("modo_fondo") or "").strip().lower()
    modo_v = modo_g if modo_g in MODOS_FONDO else ("eco" if usar_eco_v else "limpio")
    if bool(eg.get("espejar_fondo")):
        espejar_v = not espejar_v
    pos_g = str(eg.get("posicion_texto") or "").strip()
    if pos_g and pos_g != "auto":
        pl["posicion_texto"] = pos_g
    ang_g = eg.get("angulo_texto")
    try:
        esc_g = float(eg.get("texto_escala") or 1.0)
    except (TypeError, ValueError):
        esc_g = 1.0
    try:
        eco_sc_g = float(eg.get("eco_escala") if eg.get("eco_escala") is not None else 0.90)
    except (TypeError, ValueError):
        eco_sc_g = 0.90
    try:
        eco_op_g = float(eg.get("eco_opacidad") if eg.get("eco_opacidad") is not None else 0.52)
    except (TypeError, ValueError):
        eco_op_g = 0.52
    try:
        eco_ox_g = int(eg.get("eco_offset_x") or 0)
    except (TypeError, ValueError):
        eco_ox_g = 0
    try:
        eco_oy_g = int(eg.get("eco_offset_y") or 0)
    except (TypeError, ValueError):
        eco_oy_g = 0
    eco_sk_raw = eg.get("eco_skin_id")
    try:
        eco_sk_g = int(eco_sk_raw) if eco_sk_raw is not None and str(eco_sk_raw).strip() not in ("", "auto") else None
    except (TypeError, ValueError):
        eco_sk_g = None
    est_pl_raw = str(eg.get("plantilla_estilo") or "clasica").strip().lower()
    est_pl_g = est_pl_raw if est_pl_raw in _CLAVES_PLANTILLA_ESTILO else "clasica"
    try:
        tx_g = int(eg["texto_x"]) if eg.get("texto_x") is not None else None
        ty_g = int(eg["texto_y"]) if eg.get("texto_y") is not None else None
    except (TypeError, ValueError):
        tx_g, ty_g = None, None
    usa_vod_v = bool(vod_path and (modo_v == "frame_vod" or est_pl_g == "momento_clave"))
    usa_items_v = bool(spec["usa_items"] or est_pl_g in ("item_heroe", "stats_laterales"))
    usa_badge_v = bool(spec["usa_badge"] or est_pl_g in ("item_heroe", "stats_laterales"))

    salida_jpg = out_dir / f"{pref}_{ang}_{clave}.jpg"
    renderizar_miniatura_yt(
        salida_jpg,
        campeon=campeon,
        texto=texto_v,
        skin_id=skin_id,
        rival=rival_v,
        badge_texto=badge_texto if usa_badge_v else None,
        item_ids=list(item_ids or []) if usa_items_v else [],
        vod_path=vod_path if usa_vod_v else None,
        vod_segundo=vod_segundo,
        reaccion_png=reaccion_png if spec["usa_reaccion"] else None,
        plantilla=pl,
        cache_dir=cache_dir,
        usar_eco=usar_eco_v,
        espejar_fondo=espejar_v,
        guardar_preview_feed=guardar_preview_feed,
        modo_fondo=modo_v,
        estilo_texto=eg.get("estilo_texto"),
        color_texto=eg.get("color_texto"),
        color_texto2=eg.get("color_texto2"),
        angulo_texto=float(ang_g) if isinstance(ang_g, (int, float)) else None,
        texto_escala=esc_g,
        eco_skin_id=eco_sk_g,
        eco_escala=eco_sc_g,
        eco_offset_x=eco_ox_g,
        eco_offset_y=eco_oy_g,
        eco_opacidad=eco_op_g,
        plantilla_estilo=est_pl_g,
        texto_x=tx_g,
        texto_y=ty_g,
    )
    tam = salida_jpg.stat().st_size if salida_jpg.is_file() else 0
    if tam > YOUTUBE_THUMB_MAX_BYTES:
        raise ValueError(f"La variante {ang} superó el límite de YouTube ({tam} bytes).")
    prev_jpg = salida_jpg.with_name(salida_jpg.stem + "_feed336.jpg")
    entry = {
        "angulo": ang,
        "clave": clave,
        "etiqueta": spec["etiqueta"],
        "descripcion": spec["descripcion"],
        "texto": texto_v,
        "path": salida_jpg,
        "preview_path": prev_jpg if prev_jpg.is_file() else None,
        "tamano_bytes": int(tam),
    }
    manifiesto_item = {
        "angulo": ang,
        "clave": clave,
        "etiqueta": spec["etiqueta"],
        "descripcion": spec["descripcion"],
        "texto": texto_v,
        "archivo": salida_jpg.name,
        "preview": prev_jpg.name if prev_jpg.is_file() else "",
        "tamano_bytes": int(tam),
    }
    if eg:
        manifiesto_item["estilo"] = dict(eg)
    return entry, manifiesto_item


def generar_variante_miniatura_dinamica(
    carpeta_salida: str | Path,
    prefijo: str,
    angulo: str,
    *,
    campeon: str,
    skin_id: int = 0,
    rival: str | None = None,
    badge_texto: str | None = None,
    item_ids: list[int | str] | None = None,
    texto: str | None = None,
    reaccion_png: str | Path | None = None,
    vod_path: str | Path | None = None,
    vod_segundo: float = 120.0,
    cache_dir: Path | None = None,
    config: dict | None = None,
    guardar_preview_feed: bool = True,
    estilo_global: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Regenera una sola variante (A, B o C) y actualiza atómicamente <prefijo>_pack_dinamico.json."""
    ang_norm = str(angulo or "").strip().upper()
    spec_map = {str(s["angulo"]): s for s in ANGULOS_MINIATURA_DINAMICA}
    if ang_norm not in spec_map:
        raise ValueError(f"Ángulo inválido: {angulo!r}. Se esperaba A, B o C.")

    out_dir = Path(carpeta_salida)
    out_dir.mkdir(parents=True, exist_ok=True)
    pref = re.sub(r"[^A-Za-z0-9_-]+", "_", str(prefijo or "miniatura")).strip("_") or "miniatura"
    rival_limpio = str(rival or "").strip() or None

    sugeridos = sugerir_textos_pack_dinamico(
        campeon=campeon,
        rival=rival_limpio,
        kda_str=str(badge_texto or ""),
        texto_base=str(texto or "") if ang_norm == "B" else "",
        usar_ia=False,
        config=config,
    )
    texto_v = _limpiar_texto_miniatura(texto or sugeridos[ang_norm], sugeridos[ang_norm])

    entry, manifiesto_item = _renderizar_una_variante_pack(
        out_dir,
        pref,
        spec_map[ang_norm],
        texto_v=texto_v,
        campeon=campeon,
        skin_id=skin_id,
        rival_limpio=rival_limpio,
        badge_texto=badge_texto,
        item_ids=item_ids,
        reaccion_png=reaccion_png,
        vod_path=vod_path,
        vod_segundo=vod_segundo,
        cache_dir=cache_dir,
        guardar_preview_feed=guardar_preview_feed,
        estilo_global=estilo_global,
    )

    manifiesto_path = out_dir / f"{pref}_pack_dinamico.json"
    por_ang: dict[str, dict[str, Any]] = {}
    if manifiesto_path.is_file():
        try:
            prev = json.loads(manifiesto_path.read_text(encoding="utf-8"))
            if isinstance(prev, dict):
                for it in prev.get("variantes") or []:
                    if isinstance(it, dict) and it.get("angulo") in ("A", "B", "C"):
                        por_ang[str(it["angulo"])] = it
        except Exception:
            por_ang = {}
    por_ang[ang_norm] = manifiesto_item
    variantes_ordenadas = [por_ang[k] for k in ("A", "B", "C") if k in por_ang]
    _escribir_atomico_bytes(
        manifiesto_path,
        json.dumps(
            {
                "version": 1,
                "campeon": campeon,
                "rival": rival_limpio or "",
                "variantes": variantes_ordenadas,
            },
            indent=2,
            ensure_ascii=False,
        ).encode("utf-8"),
    )
    return entry


def generar_pack_miniaturas_dinamicas(
    carpeta_salida: str | Path,
    prefijo: str,
    *,
    campeon: str,
    skin_id: int = 0,
    rival: str | None = None,
    badge_texto: str | None = None,
    item_ids: list[int | str] | None = None,
    textos: dict[str, str] | None = None,
    reaccion_png: str | Path | None = None,
    vod_path: str | Path | None = None,
    vod_segundo: float = 120.0,
    cache_dir: Path | None = None,
    usar_ia: bool = False,
    config: dict | None = None,
    guardar_preview_feed: bool = True,
    estilo_global: dict[str, Any] | None = None,
    estilos_por_angulo: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Genera un pack de 3 miniaturas (A comunidad, B técnica, C curiosidad) + manifiesto JSON."""
    out_dir = Path(carpeta_salida)
    out_dir.mkdir(parents=True, exist_ok=True)
    pref = re.sub(r"[^A-Za-z0-9_-]+", "_", str(prefijo or "miniatura")).strip("_") or "miniatura"

    sugeridos = sugerir_textos_pack_dinamico(
        campeon=campeon,
        rival=rival,
        kda_str=str(badge_texto or ""),
        texto_base=str((textos or {}).get("B") or ""),
        usar_ia=usar_ia,
        config=config,
    )
    textos_eff = {
        "A": _limpiar_texto_miniatura((textos or {}).get("A") or sugeridos["A"], sugeridos["A"]),
        "B": _limpiar_texto_miniatura((textos or {}).get("B") or sugeridos["B"], sugeridos["B"]),
        "C": _limpiar_texto_miniatura((textos or {}).get("C") or sugeridos["C"], sugeridos["C"]),
    }

    resultados: list[dict[str, Any]] = []
    manifiesto_items: list[dict[str, Any]] = []
    rival_limpio = str(rival or "").strip() or None

    for spec in ANGULOS_MINIATURA_DINAMICA:
        ang = str(spec["angulo"])
        est_card = dict(estilo_global or {})
        ov_ang = (estilos_por_angulo or {}).get(ang)
        if isinstance(ov_ang, dict) and ov_ang:
            est_card.update(ov_ang)
        entry, manifiesto_item = _renderizar_una_variante_pack(
            out_dir,
            pref,
            spec,
            texto_v=textos_eff[ang],
            campeon=campeon,
            skin_id=skin_id,
            rival_limpio=rival_limpio,
            badge_texto=badge_texto,
            item_ids=item_ids,
            reaccion_png=reaccion_png,
            vod_path=vod_path,
            vod_segundo=vod_segundo,
            cache_dir=cache_dir,
            guardar_preview_feed=guardar_preview_feed,
            estilo_global=est_card or None,
        )
        resultados.append(entry)
        manifiesto_items.append(manifiesto_item)

    manifiesto_path = out_dir / f"{pref}_pack_dinamico.json"
    _escribir_atomico_bytes(
        manifiesto_path,
        json.dumps(
            {
                "version": 1,
                "campeon": campeon,
                "rival": rival_limpio or "",
                "variantes": manifiesto_items,
            },
            indent=2,
            ensure_ascii=False,
        ).encode("utf-8"),
    )
    return resultados


