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

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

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


def cargar_catalogo_items(cache_dir: Path) -> dict[str, str]:
    cache_dir.mkdir(parents=True, exist_ok=True)
    meta = cache_dir / "items_es_AR.json"
    if meta.exists():
        try:
            return json.loads(meta.read_text(encoding="utf-8"))
        except Exception:
            meta.unlink(missing_ok=True)
    version = obtener_version_ddragon(cache_dir)
    url = f"https://ddragon.leagueoflegends.com/cdn/{version}/data/es_AR/item.json"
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
    face: tuple[int, int] = (400, 400),
    scale: float = 1.3,
    opacidad: float = 0.55,
) -> Image.Image:
    """Eco como LUZ: gris con contraste expandido, colorizado con paleta analoga al propio splash
    (no un teal fijo) y mezclado a baja opacidad sobre un fondo oscuro."""
    eh = int(MINIATURA_H * scale)
    ew = int(splash.width * eh / max(splash.height, 1))
    oscuro, claro = _paleta_desde_splash(splash)

    g = ImageOps.grayscale(splash.convert("RGB").resize((ew, eh), Image.Resampling.LANCZOS))
    g = ImageOps.autocontrast(g, cutoff=2)
    g = ImageEnhance.Brightness(g).enhance(0.85)
    g = g.filter(ImageFilter.GaussianBlur(radius=4.0))
    tinted = ImageOps.colorize(g, black=oscuro, white=claro)

    champ_id = normalizar_id_campeon(campeon)
    face_y_pct = FACE_Y_OVERRIDES.get(champ_id, 0.30)
    ox = face[0] - int(ew * _foco_x(splash))
    oy = face[1] - int(eh * face_y_pct)

    base = Image.new("RGB", (MINIATURA_W, MINIATURA_H), (10, 10, 16))
    capa = base.copy()
    capa.paste(tinted, (ox, oy))
    return Image.blend(base, capa, opacidad)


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
) -> Image.Image:
    recorte = _cover_resize(img.convert("RGBA"), ancho, alto, focal_x=focal_x, focal_y=focal_y)
    # Gradacion y nitidez profesional sobre el sujeto
    rgb = recorte.convert("RGB")
    rgb = ImageEnhance.Color(rgb).enhance(1.15)
    rgb = ImageEnhance.Contrast(rgb).enhance(1.08)
    rgb = rgb.filter(ImageFilter.UnsharpMask(radius=1.5, percent=80, threshold=2))
    recorte = rgb.convert("RGBA")

    mask = Image.new("L", (ancho, alto), 255)
    fade_w = int(ancho * 0.375)   # ~300 px a ancho 800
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
    max_w_2x = max_ancho * S
    dummy = ImageDraw.Draw(Image.new("RGBA", (10, 10)))

    base_1x = int(max_size_1x) if max_size_1x is not None else (150 if len(lineas) == 1 else 156)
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
    gw = (MINIATURA_W if (alinear == "center" and desde_abajo) else (960 if alinear == "center" else 660))
    gh = 360 if desde_abajo else 440
    mw, mh = 66, 44
    mask_small = Image.new("L", (mw, mh), 0)
    data_m = []
    for gy in range(mh):
        ty = gy / float(mh - 1)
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
    gy_pos = (MINIATURA_H - gh) if desde_abajo else 0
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
        fill_ln = (255, 255, 255, 255) if (idx == 1 and color_hex.upper() != "#FFFFFF") else color_rgba

        if idx == 0 and color_hex.upper() != "#FFFFFF":
            g_draw.text((tx, cursor_y), ln, font=font, fill=(color_rgba[0], color_rgba[1], color_rgba[2], 95))

        # Sombra direccional solida para lectura inmediata en 336x189
        t_draw.text((tx + 12, cursor_y + 18), ln, font=font, fill=(0, 0, 0, 240), stroke_width=stroke_w, stroke_fill=(0, 0, 0, 240))
        if idx == 0 and es_amarillo:
            # Degradado vertical sutil amarillo -> ambar (estilo Top Lane Tricks / YouTube LoL)
            t_draw.text((tx, cursor_y), ln, font=font, fill=(0, 0, 0, 255), stroke_width=stroke_w, stroke_fill=(0, 0, 0, 255))
            mask_fill = Image.new("L", (capa_w, capa_h), 0)
            ImageDraw.Draw(mask_fill).text((tx, cursor_y), ln, font=font, fill=255)
            y_top = max(0, cursor_y + bbox[1])
            y_bot = min(capa_h - 1, cursor_y + bbox[3])
            grad_h = max(1, y_bot - y_top)
            grad_col = Image.new("RGBA", (1, grad_h))
            grad_col.putdata([
                (255, int(238 - 68 * (t := i / max(grad_h - 1, 1))), int(40 * (1.0 - t)), 255)
                for i in range(grad_h)
            ])
            grad_band = grad_col.resize((capa_w, grad_h), Image.Resampling.NEAREST)
            fill_img = Image.new("RGBA", (capa_w, capa_h), (255, 224, 20, 255))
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
    if desde_abajo:
        bb_txt = final_1x.getbbox()
        if bb_txt:
            final_1x = final_1x.crop(bb_txt)
        y_paste = max(16, MINIATURA_H - final_1x.height - y)
        x_paste = (MINIATURA_W - final_1x.width) // 2 if alinear == "center" else max(12, x - 12)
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
        fondo = fondo.filter(ImageFilter.GaussianBlur(radius=4.5))
        fondo = ImageEnhance.Brightness(fondo).enhance(0.75)
        fondo = ImageEnhance.Color(fondo).enhance(1.15)
    elif usar_eco and splash_champ is not None:
        fondo = _crear_fondo_eco(splash_champ, campeon=campeon, face=(400, 400), scale=1.3)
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
        panel = _panel_fundido_lateral(splash_champ, ancho=800, alto=MINIATURA_H, lado=lado)
        px = 480 if lado == "derecha" else 0
        lienzo.paste(panel, (px, 0), panel)

    # 3) Texto principal con supersampling 2x
    pos_txt = posicion_texto or pl.get("posicion_texto", "auto")
    ancho_txt = int(max_ancho_texto) if max_ancho_texto is not None else TEXTO_ANCHO_MAX
    if facecam_opaca:
        pos_txt = "arriba_izq"
    elif pos_txt == "auto":
        pos_txt = "arriba_der" if lado == "izquierda" else "arriba_izq"
    color_txt = pl.get("color_texto", "#FFD400")
    ang = pl.get("angulo_texto", -2.5) if angulo_texto is None else angulo_texto
    if facecam_opaca:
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
        )
    elif pos_txt == "abajo_centro":
        _dibujar_texto_impacto_2x(
            lienzo,
            texto,
            190,
            22,
            MINIATURA_W - 380,
            color_hex=color_txt,
            alinear="center",
            angulo=ang,
            desde_abajo=True,
            max_size_1x=114,
        )
    elif pos_txt == "arriba_centro":
        _dibujar_texto_impacto_2x(lienzo, texto, 60, 34, MINIATURA_W - 120, color_hex=color_txt, alinear="center", angulo=ang)
    elif pos_txt == "arriba_der":
        _dibujar_texto_impacto_2x(lienzo, texto, MINIATURA_W - ancho_txt - 48, 42, ancho_txt, color_hex=color_txt, alinear="right", angulo=-ang)
    elif pos_txt == "centro_izq":
        _dibujar_texto_impacto_2x(lienzo, texto, 48, 140, ancho_txt, color_hex=color_txt, alinear="left", angulo=ang)
    else:
        _dibujar_texto_impacto_2x(lienzo, texto, 48, 42, ancho_txt, color_hex=color_txt, alinear="left", angulo=ang)

    # 4) Zona inferior izquierda (0 a 4 items + KDA/stat)
    if pl.get("mostrar_badge", True):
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

    salida_jpg = out_dir / f"{pref}_{ang}_{clave}.jpg"
    renderizar_miniatura_yt(
        salida_jpg,
        campeon=campeon,
        texto=texto_v,
        skin_id=skin_id,
        rival=rival_v,
        badge_texto=badge_texto if spec["usa_badge"] else None,
        item_ids=list(item_ids or []) if spec["usa_items"] else [],
        vod_path=None,
        vod_segundo=vod_segundo,
        reaccion_png=reaccion_png if spec["usa_reaccion"] else None,
        plantilla=pl,
        cache_dir=cache_dir,
        usar_eco=usar_eco_v,
        espejar_fondo=espejar_v,
        guardar_preview_feed=guardar_preview_feed,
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


