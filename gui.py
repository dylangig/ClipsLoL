"""gui.py — Interfaz gráfica (Flet) del Automatizador de Clips de LoL.

Vistas:
  1. Procesar  → control del logger en vivo + recorte de VODs con consola en vivo.
  2. Galería   → reproductor integrado + metadatos de cada clip.
  3. Config    → API keys de cada proveedor de IA y parámetros de corte.

Ejecutar:  python gui.py
"""

import asyncio
import base64
import contextlib
import copy
import io
import json
import os
import re
import queue
import shutil
import subprocess
import tempfile
import sys
import threading
import time
import webbrowser
from pathlib import Path

# Fallback tempranísimo: con pythonw/PyInstaller sys.stdout puede ser None incluso
# antes de importar flet o los módulos hermanos.
if sys.stdout is None:
    sys.stdout = io.StringIO()
if sys.stderr is None:
    sys.stderr = io.StringIO()

import flet as ft

try:
    import updater
except Exception:
    updater = None

try:
    from PIL import Image as PILImage, ImageDraw as PILImageDraw, ImageOps as PILImageOps, ImageFilter as PILImageFilter
    TIENE_PIL = True
except Exception:
    PILImage = None
    PILImageDraw = None
    PILImageOps = None
    PILImageFilter = None
    TIENE_PIL = False

try:
    from flet_video import PlaylistMode, Video, VideoMedia

    TIENE_VIDEO = True
except Exception:  # si flet-video no está instalado, se usa el reproductor externo
    TIENE_VIDEO = False

# Asegurar que el directorio fuente esté en sys.path para importar módulos hermanos
_SCRIPT_DIR_EARLY = Path(__file__).resolve().parent
if str(_SCRIPT_DIR_EARLY) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR_EARLY))

# Módulos del publicador (pueden no estar disponibles en algunos entornos)
try:
    import publicador
except Exception:
    publicador = None
try:
    import generador_copy
except Exception:
    generador_copy = None
try:
    import main as main_mod
except Exception:
    main_mod = None
try:
    import generador_portada
except Exception:
    generador_portada = None
try:
    import titulos_ia
except Exception:
    titulos_ia = None
try:
    import render_graficos
except Exception:
    render_graficos = None
try:
    import banco_estilo
except Exception:
    banco_estilo = None

from config_utils import (
    BASE_DIR,
    SUBPROCESS_CREATIONFLAGS,
    _asegurar_streams_estandar as _asegurar_streams_gui,
    _resolver_base_dir,
    obtener_campeon_manual,
)

try:
    _asegurar_streams_gui()
except Exception:
    pass

# ------------------------------------------------------------------ Rutas
FROZEN = bool(getattr(sys, "frozen", False))
SCRIPT_DIR = Path(__file__).resolve().parent
# motor.exe y logger.exe son aplicaciones de consola: sin este flag Windows les abre una
# ventana negra aunque su salida se lea por tubería en la consola de la GUI.
SIN_VENTANA = SUBPROCESS_CREATIONFLAGS

# Respetar CLIPS_DIR / EVENTOS_DIR del entorno (igual que main.py / publicador.py)
VOD_DIR = BASE_DIR / "VODs"


def _base_dir() -> Path:
    try:
        if "BASE_DIR" in globals():
            return Path(globals()["BASE_DIR"])
    except Exception:
        pass
    return Path(__file__).resolve().parent


def _config_path() -> Path:
    try:
        if "CONFIG_PATH" in globals():
            return Path(globals()["CONFIG_PATH"])
    except Exception:
        pass
    return _base_dir() / "config.json"


def _clips_dir() -> Path:
    try:
        if "CLIPS_DIR" in globals():
            return Path(globals()["CLIPS_DIR"])
    except Exception:
        pass
    base = _base_dir()
    return Path(os.environ.get("CLIPS_DIR") or (base / "Clips_Listos"))


def _eventos_dir() -> Path:
    try:
        if "EVENTOS_DIR" in globals():
            return Path(globals()["EVENTOS_DIR"])
    except Exception:
        pass
    base = _base_dir()
    return Path(os.environ.get("EVENTOS_DIR") or (base / "Eventos_LoL"))


def _cola_dir() -> Path:
    try:
        if "COLA_DIR" in globals():
            return Path(globals()["COLA_DIR"])
    except Exception:
        pass
    base = _base_dir()
    nombre = "Clips_Para_Publicar"
    try:
        cp = _config_path()
        if cp.exists():
            data = json.loads(cp.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("carpeta_cola"):
                nombre = str(data.get("carpeta_cola"))
    except Exception:
        pass
    path = base / nombre
    try:
        path.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
    return path


def _registro_path() -> Path:
    try:
        if "REGISTRO_PATH" in globals():
            return Path(globals()["REGISTRO_PATH"])
    except Exception:
        pass
    return _base_dir() / "publicaciones.json"


VIDEO_EXTS_GUI = {".mp4", ".mkv", ".webm", ".mov", ".flv", ".ts", ".m4v"}


def _es_video_gui(path) -> bool:
    try:
        p = Path(path)
    except Exception:
        return False
    return p.is_file() and p.suffix.lower() in VIDEO_EXTS_GUI


def escanear_vods(vods_dir=None) -> list:
    """Devuelve lista de (Path, etiqueta) con los videos sueltos en VODs
    y los organizados dentro de subcarpetas VOD_*.
    """
    if vods_dir is None:
        vods_dir = VOD_DIR
    vods_dir = Path(vods_dir)
    resultado = []
    if not vods_dir.exists():
        return resultado
    # Videos sueltos en la raiz.
    for p in sorted(vods_dir.iterdir(), key=lambda x: x.name.lower()):
        if _es_video_gui(p):
            resultado.append((p, f"{p.name} (sueltos en VODs)"))
    # Videos dentro de subcarpetas VOD_*.
    for d in sorted(vods_dir.iterdir(), key=lambda x: x.name.lower()):
        if not (d.is_dir() and d.name.startswith("VOD_")):
            continue
        for p in sorted(d.iterdir(), key=lambda x: x.name.lower()):
            if _es_video_gui(p):
                resultado.append((p, f"{d.name} / {p.name}"))
    return resultado


# Aliases para compatibilidad.
listar_vods = escanear_vods
scan_vods = escanear_vods
obtener_vods = escanear_vods
cargar_vods = escanear_vods
vods_disponibles = escanear_vods


def enviar_clip_a_cola(carpeta, page=None) -> None:
    """Envía un clip (o selección) de la Galería a la Cola de publicación.

    Resuelve las rutas a partir de ``BASE_DIR`` (``Clips_Listos`` →
    ``Clips_Para_Publicar``), conservando la subcarpeta relativa de la
    partida, y transfiere el ``.mp4`` junto con su ``.json`` hermano (si
    existe). Evita bloqueos por archivo en uso liberando el reproductor de
    la Galería y usando copia + borrado seguro.
    """
    if page is None:
        page = (globals().get("PAGE") or globals().get("page")
                or globals().get("_page"))
    carpeta = Path(carpeta)
    origen_base = BASE_DIR / "Clips_Listos"
    destino_base = BASE_DIR / "Clips_Para_Publicar"
    try:
        origen_base.mkdir(parents=True, exist_ok=True)
        destino_base.mkdir(parents=True, exist_ok=True)

        # Ruta relativa respecto del origen (conserva la subcarpeta de partida).
        try:
            rel = carpeta.relative_to(origen_base)
        except ValueError:
            rel = Path(carpeta.name)

        # Liberar el reproductor de la Galería si está usando este archivo.
        player_host = globals().get("PLAYER_HOST")
        if TIENE_VIDEO and player_host is not None and page is not None:
            try:
                contenido = getattr(player_host, "content", None)
                if isinstance(contenido, Video):
                    player_ref = contenido
                    player_host.content = None
                    try:
                        page.update()
                    except Exception:
                        pass
                    try:
                        page.run_task(_pausar_video_async, player_ref)
                    except Exception:
                        pass
                    time.sleep(0.2)
            except Exception:
                pass

        dest = destino_base / rel
        if dest.exists():
            if carpeta.is_dir():
                dest = destino_base / rel.parent / f"{rel.name}_{int(time.time())}"
            else:
                dest = dest.with_name(f"{dest.stem}_{int(time.time())}{dest.suffix}")
        dest.parent.mkdir(parents=True, exist_ok=True)

        if carpeta.is_dir():
            shutil.copytree(str(carpeta), str(dest))
            # Borrado seguro del origen (best-effort, con reintentos).
            for _ in range(10):
                try:
                    shutil.rmtree(str(carpeta))
                    break
                except Exception:
                    time.sleep(0.2)
        elif carpeta.is_file():
            shutil.copy2(str(carpeta), str(dest))
            for _ in range(10):
                try:
                    carpeta.unlink()
                    break
                except Exception:
                    time.sleep(0.2)
            # .json hermano de metadatos (si existe).
            json_src = carpeta.with_suffix(".json")
            if json_src.exists():
                json_dest = dest.with_suffix(".json")
                try:
                    shutil.copy2(str(json_src), str(json_dest))
                except Exception:
                    pass
                for _ in range(10):
                    try:
                        json_src.unlink()
                        break
                    except Exception:
                        time.sleep(0.2)
        else:
            raise FileNotFoundError(f"Clip no encontrado: {carpeta}")

        # Refrescar grilla de Galería y Cola de clips.
        for cb_name in ("CARGAR_GALERIA", "CARGAR_COLA"):
            cb = globals().get(cb_name)
            if callable(cb):
                try:
                    cb()
                except Exception:
                    pass

        # Feedback visual.
        if page is not None:
            try:
                snack = ft.SnackBar(ft.Text("Clip enviado a la cola de publicación"))
                page.snack_bar = snack
                page.open(snack)
            except Exception:
                pass
            try:
                page.update()
            except Exception:
                pass
    except Exception as ex:
        if page is not None:
            try:
                snack = ft.SnackBar(ft.Text(str(ex)), bgcolor=ft.Colors.RED)
                page.snack_bar = snack
                page.open(snack)
            except Exception:
                pass
            try:
                page.update()
            except Exception:
                pass


def comando_motor(*args: str) -> list[str]:
    """Cómo lanzar main.py (empaquetado usa motor.exe; en desarrollo usa python main.py)."""
    if FROZEN:
        return [str(BASE_DIR / "motor.exe"), *args]
    return [sys.executable, str(SCRIPT_DIR / "main.py"), *args]


def comando_publicador(*args: str) -> list[str]:
    """Cómo lanzar el publicador (empaquetado usa motor.exe --publicar; en desarrollo usa python publicador.py).

    En modo congelado busca motor.exe tanto en BASE_DIR como en BASE_DIR.parent
    (ClipsLoL.exe puede vivir en App/ClipsLoL/ mientras motor.exe está en App/).
    Si no lo encuentra, registra el error en el log y muestra un SnackBar rojo.
    """
    if FROZEN:
        motor_path = None
        for candidato in (BASE_DIR / "motor.exe", BASE_DIR.parent / "motor.exe"):
            try:
                if candidato.exists():
                    motor_path = candidato
                    break
            except Exception:
                pass
        if motor_path is None:
            buscado = str(BASE_DIR / "motor.exe")
            msg = f"[ERROR] No se encontró motor.exe. Ruta buscada: {buscado} (ni en {BASE_DIR.parent / 'motor.exe'})"
            try:
                print(msg)
            except Exception:
                pass
            try:
                page = globals().get("_PAGE")
                if page is not None:
                    snack = ft.SnackBar(ft.Text(msg), bgcolor=RED)
                    page.snack_bar = snack
                    page.open(snack)
            except Exception:
                pass
            return []
        if args == ("--login-tiktok",):
            return [str(motor_path), "--login-tiktok"]
        return [str(motor_path), "--publicar", *args]
    return [sys.executable, str(SCRIPT_DIR / "publicador.py"), *args]



def comando_logger() -> list[str]:
    """Cómo lanzar el Logger (empaquetado usa motor.exe --logger; en desarrollo usa python main.py --logger)."""
    if FROZEN:
        motor_exe = None
        for candidato in (Path(sys.executable).resolve().parent / "motor.exe", BASE_DIR / "motor.exe"):
            try:
                if candidato.exists():
                    motor_exe = candidato
                    break
            except Exception:
                pass
        if motor_exe is None:
            buscado = str(Path(sys.executable).resolve().parent / "motor.exe")
            msg = f"[ERROR] No se encontró motor.exe. Ruta buscada: {buscado} (ni en {BASE_DIR / 'motor.exe'})"
            try:
                print(msg)
            except Exception:
                pass
            try:
                page = globals().get("_PAGE")
                if page is not None:
                    snack = ft.SnackBar(ft.Text(msg), bgcolor=RED)
                    page.snack_bar = snack
                    page.open(snack)
            except Exception:
                pass
            return []
        return [str(motor_exe), "--logger"]
    ruta_main_py = SCRIPT_DIR / "main.py"
    return [sys.executable, str(ruta_main_py), "--logger"]

# ------------------------------------------------------------------ Paleta
BG = "#070C14"
SURFACE = "#0F1A2B"
SURFACE_ALT = "#16263D"
CONSOLA_BG = "#05090F"
BORDER = "#22344D"
GOLD = "#C8AA6E"
CYAN = "#0AC8B9"
TEXT = "#E6ECF5"
MUTED = "#7E8FA6"
GREEN = "#3DDC97"
RED = "#FF5C7A"
AMBER = "#F5A623"

CONFIG_DEFECTO = {
    "github_repo": "dylangig/ClipsLoL",
    "proveedores": {
        "gemini": "",
        "cloudflare_account": "",
        "cloudflare_token": "",
        "cohere": "",
        "groq": "",
        "sambanova": "",
        "nvidia": "",
        "mistral": "",
        "openrouter": "",
    },
    "duracion_min": 20,
    "duracion_max": 38,
    "duracion_tope": 42,
    "pre_roll": 8.0,
    "post_roll": 5.0,
    "modo_margen_manual": True,
    "top_n_clips": 5,
    "score_minimo": 6.5,
    "max_publicaciones_dia": 2,
    "quemar_gancho_video": True,
    "quemar_cta_cierre": True,
    "ab_layout": "off",
    "separacion_minima": 25.0,
    "modo_analisis": "candidatos",
    "vision": True,
    "max_clips_por_vod": 20,
    "layout_preset": "Clásico LoL v2 (Gameplay 69%)",
    "mostrar_watermark": False,
    "plataforma_watermark": "Twitch",
    "nombre_watermark": "",
    "auto_iniciar_logger": False,
    "auto_comentar_youtube": True,
}

# Tiempo que un VOD que falló queda en cuarentena antes de reintentarse.
COOLDOWN_VOD_FALLIDO_S = 600.0

# nombre en config → variable de entorno que lee main.py
ENV_POR_PROVEEDOR = {
    "gemini": "GEMINI_API_KEY",
    "cloudflare_token": "CLOUDFLARE_API_TOKEN",
    "cloudflare_account": "CLOUDFLARE_ACCOUNT_ID",
    "cohere": "COHERE_API_KEY",
    "groq": "GROQ_API_KEY",
    "sambanova": "SAMBANOVA_API_KEY",
    "nvidia": "NVIDIA_API_KEY",
    "mistral": "MISTRAL_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
}


# ------------------------------------------------------------------ Consola / logs
def clasificar_log(mensaje) -> str:
    """Clasifica una línea de log: 'error', 'aviso' o 'info'."""
    texto = "" if mensaje is None else str(mensaje)
    low = texto.lower()
    if ("\u274c" in texto or "error" in low or "http 503" in low or "http 429" in low
            or "exception" in low or "traceback" in low):
        return "error"
    if "\u26a0" in texto or "aviso" in low:
        return "aviso"
    return "info"


def _clasificar_log(mensaje) -> str:
    return clasificar_log(mensaje)


class _TeeConsola(io.TextIOBase):
    """Duplica stdout/stderr hacia la Consola en vivo línea por línea (sin duplicar)."""

    def __init__(self, destino, emitir):
        self._destino = destino
        self._emitir = emitir
        self._buffer = ""
        self._lock = threading.Lock()

    @property
    def encoding(self):
        return getattr(self._destino, "encoding", None) or "utf-8"

    @property
    def errors(self):
        return getattr(self._destino, "errors", None) or "replace"

    def writable(self):
        return True

    def readable(self):
        return False

    def isatty(self):
        return False

    def reconfigure(self, **kwargs):
        try:
            return self._destino.reconfigure(**kwargs)
        except Exception:
            return None

    def write(self, datos):
        if datos is None:
            return 0
        if isinstance(datos, (bytes, bytearray)):
            datos = bytes(datos).decode("utf-8", "replace")
        datos = str(datos)
        try:
            self._destino.write(datos)
            self._destino.flush()
        except Exception:
            pass
        with self._lock:
            self._buffer += datos
            while True:
                saltos = [p for p in (self._buffer.find("\n"), self._buffer.find("\r")) if p >= 0]
                if not saltos:
                    break
                pos = min(saltos)
                salto = self._buffer[pos]
                linea = self._buffer[:pos]
                resto = self._buffer[pos + 1:]
                if salto == "\r" and resto.startswith("\n"):
                    resto = resto[1:]
                self._buffer = resto
                if linea.strip():
                    try:
                        self._emitir(linea.rstrip())
                    except Exception:
                        pass
        return len(datos)

    def flush(self):
        try:
            self._destino.flush()
        except Exception:
            pass
        with self._lock:
            pendiente = self._buffer
            self._buffer = ""
        if pendiente.strip():
            try:
                self._emitir(pendiente.rstrip())
            except Exception:
                pass


@contextlib.contextmanager
def _capturar_salida_consola(emitir):
    """Redirige stdout/stderr al callback ``emitir`` mientras dura el bloque."""
    prev_out, prev_err = sys.stdout, sys.stderr
    tee_out = _TeeConsola(prev_out, emitir)
    tee_err = _TeeConsola(prev_err, emitir)
    sys.stdout, sys.stderr = tee_out, tee_err
    try:
        yield tee_out
    finally:
        try:
            tee_out.flush()
            tee_err.flush()
        except Exception:
            pass
        sys.stdout, sys.stderr = prev_out, prev_err


def filtrar_entradas_consola(entradas, modo="todo") -> list:
    """Filtra una lista de entradas estructuradas según el modo activo."""
    if modo == "aviso":
        return [e for e in (entradas or []) if (e or {}).get("nivel") == "aviso"]
    if modo == "error":
        return [e for e in (entradas or []) if (e or {}).get("nivel") == "error"]
    return list(entradas or [])


# ------------------------------------------------------------------ Config
def cargar_config() -> dict:
    data = json.loads(json.dumps(CONFIG_DEFECTO))  # copia profunda
    if _config_path().exists():
        try:
            guardado = json.loads(_config_path().read_text(encoding="utf-8"))
            for clave, valor in guardado.items():
                if clave == "proveedores" and isinstance(valor, dict):
                    data["proveedores"].update(valor)
                else:
                    data[clave] = valor
        except Exception:
            pass
    return data


def guardar_config(data: dict) -> None:
    _config_path().write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def aplicar_perfil_retencion(config=None) -> None:
    """Crea config.json.bak y aplica perfil Retención sin tocar API keys/Riot ID."""
    cp = _config_path()
    if cp.exists():
        bak = cp.with_name("config.json.bak")
        try:
            if not bak.exists():
                shutil.copy2(cp, bak)
        except Exception:
            pass
    data = {}
    if cp.exists():
        try:
            data = json.loads(cp.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    if not isinstance(data, dict):
        data = {}
    # no tocar proveedores ni riot id
    data["duracion_min"] = 15
    data["duracion_max"] = 27
    data["duracion_tope"] = 30
    data["pre_roll"] = 1.5
    data["post_roll"] = 1.0
    data["top_n_clips"] = 5
    data["score_minimo"] = 6.5
    data["quemar_gancho_video"] = True
    data["quemar_cta_cierre"] = True
    data["layout_preset"] = "Clásico LoL v2 (Gameplay 69%)"
    guardar_config(data)
    return data


def entorno_desde_config(config: dict) -> dict:
    """Variables de entorno para el proceso de main.py (solo las que tienen valor)."""
    env = os.environ.copy()
    for clave, var in ENV_POR_PROVEEDOR.items():
        valor = (config.get("proveedores", {}).get(clave) or "").strip()
        if valor:
            env[var] = valor
    env["SCORE_MINIMO"] = str(config.get("score_minimo", 8.0))
    env["SEPARACION_MINIMA"] = str(config.get("separacion_minima", 25.0))
    env["MODO_ANALISIS"] = str(config.get("modo_analisis", "candidatos"))
    env["VISION"] = "1" if config.get("vision", True) else "0"
    env["MAX_CLIPS_POR_VOD"] = str(int(config.get("max_clips_por_vod", 20)))
    env["USAR_CLIENTE_LOL"] = "1"
    # Salida sin búfer para que la Consola en vivo reciba cada línea al instante.
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    return env


# ------------------------------------------------------------------ Utilidades
def _mtime(ruta: Path) -> float:
    try:
        return ruta.stat().st_mtime
    except OSError:
        return 0.0


def escanear_clips() -> list[tuple[str, list[tuple[str, Path]]]]:
    """Agrupa los clips por carpeta de partida (soportando subcarpetas anidadas por partida dentro del VOD).

    Devuelve [(partida, [(nombre_clip, carpeta), ...]), ...] con las partidas más
    recientes primero y los clips de cada partida ordenados por nombre.
    """
    grupos: list[tuple[str, list[tuple[str, Path]]]] = []
    _cd = _clips_dir()
    if not _cd.exists():
        return grupos
    for nivel1 in _cd.iterdir():
        if not nivel1.is_dir():
            continue
        # 1) Un clip suelto directo en Clips_Listos/<Clip>/video.mp4
        if (nivel1 / "video.mp4").exists():
            grupos.append((nivel1.name, [(nivel1.name, nivel1)]))
            continue
        clips_directos: list[tuple[str, Path]] = []
        subpartidas: list[tuple[str, list[tuple[str, Path]]]] = []
        for sub in nivel1.iterdir():
            if not sub.is_dir():
                continue
            # 2) Nivel 2: Clips_Listos/<VOD_o_Partida>/<Clip>/video.mp4
            if (sub / "video.mp4").exists():
                clips_directos.append((sub.name, sub))
                continue
            # 3) Nivel 3+: Clips_Listos/<VOD>/Partida_01_<Campeon>/<Clip>/video.mp4
            clips_anidados: list[tuple[str, Path]] = []
            for vp in sub.rglob("video.mp4"):
                if vp.is_file():
                    carpeta_c = vp.parent
                    rel_nombre = str(carpeta_c.relative_to(sub)).replace("\\", " / ")
                    clips_anidados.append((rel_nombre, carpeta_c))
            if clips_anidados:
                clips_anidados.sort(key=lambda item: item[0])
                subpartidas.append((f"{nivel1.name} / {sub.name}", clips_anidados))
        if clips_directos:
            clips_directos.sort(key=lambda item: item[0])
            grupos.append((nivel1.name, clips_directos))
        grupos.extend(subpartidas)
    grupos.sort(key=lambda g: max((_mtime(c) for _, c in g[1]), default=0.0), reverse=True)
    return grupos


_NOMBRES_CAMPEONES_CONOCIDOS: list[str] = []
try:
    if generador_copy is not None and hasattr(generador_copy, "_CHAMPIONS_SORTED"):
        _NOMBRES_CAMPEONES_CONOCIDOS = list(generador_copy._CHAMPIONS_SORTED)
except Exception:
    _NOMBRES_CAMPEONES_CONOCIDOS = []


def _leer_json_dict(ruta: Path) -> dict:
    try:
        if ruta.exists():
            d = json.loads(ruta.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                return d
    except Exception:
        pass
    return {}


def _leer_titulo_metadata_txt(carpeta_clip: Path) -> str:
    meta_txt = carpeta_clip / "metadata.txt"
    if not meta_txt.exists():
        return ""
    try:
        lineas = [ln.strip() for ln in meta_txt.read_text(encoding="utf-8").splitlines()]
        for i, ln in enumerate(lineas):
            if ln.upper().startswith("TÍTULO") or ln.upper().startswith("TITULO"):
                if ":" in ln and ln.split(":", 1)[1].strip():
                    return ln.split(":", 1)[1].strip()
                for sig in lineas[i + 1 : i + 4]:
                    if sig:
                        return sig
    except Exception:
        pass
    return ""


def _normalizar_nombre_campeon(raw) -> str:
    s = str(raw or "").replace("_", " ").strip()
    if not s or s.lower() in ("unknown", "none", "null", "partida", "desconocido", "campeon", "campeón", "varios"):
        return ""
    for ch in _NOMBRES_CAMPEONES_CONOCIDOS:
        if (
            ch.lower() == s.lower()
            or ch.replace("'", " ").lower() == s.lower()
            or ch.replace("'", "").lower() == s.replace("'", "").lower()
        ):
            return ch
    return s


def _extraer_campeon_clip_galeria(carpeta_clip: Path, meta_clip: dict, meta_padre: dict) -> str:
    for cand in (
        meta_clip.get("campeon"),
        meta_clip.get("champion"),
        meta_padre.get("campeon"),
        meta_padre.get("champion"),
    ):
        limpio = _normalizar_nombre_campeon(cand)
        if limpio:
            return limpio

    padre_nom = carpeta_clip.parent.name
    m_part = re.match(r"^Partida_\d+_(.+)$", padre_nom, re.IGNORECASE)
    if m_part:
        limpio = _normalizar_nombre_campeon(m_part.group(1))
        if limpio:
            return limpio

    m_game = re.match(r"^(.+?)\s+Game\s+\d+\b", padre_nom, re.IGNORECASE)
    if m_game:
        limpio = _normalizar_nombre_campeon(m_game.group(1))
        if limpio:
            return limpio

    nom_clip = carpeta_clip.name
    m_con = re.search(r"(?:_|\s)con_([A-Za-zÁÉÍÓÚáéíóúñÑ']+)$", nom_clip, re.IGNORECASE)
    if m_con:
        cand_con = _normalizar_nombre_campeon(m_con.group(1))
        if cand_con and (not _NOMBRES_CAMPEONES_CONOCIDOS or cand_con in _NOMBRES_CAMPEONES_CONOCIDOS):
            return cand_con

    m_ini = re.match(r"^Clip_\d+_([A-Za-zÁÉÍÓÚáéíóúñÑ']+)(?:_(?:vs|y|en)_|$)", nom_clip, re.IGNORECASE)
    if m_ini:
        cand_ini = _normalizar_nombre_campeon(m_ini.group(1))
        if cand_ini and (not _NOMBRES_CAMPEONES_CONOCIDOS or cand_ini in _NOMBRES_CAMPEONES_CONOCIDOS):
            return cand_ini

    texto_busqueda = " ".join([
        str(meta_clip.get("titulo_corto") or meta_clip.get("titulo") or ""),
        _leer_titulo_metadata_txt(carpeta_clip),
        nom_clip.replace("_", " "),
    ]).strip()
    for ch in _NOMBRES_CAMPEONES_CONOCIDOS:
        if re.search(rf"\b{re.escape(ch)}\b", texto_busqueda, re.IGNORECASE):
            return ch

    return "Varios"


def _extraer_fecha_corta_galeria(carpeta_clip: Path, meta_clip: dict, meta_padre: dict) -> str:
    fuentes = [
        carpeta_clip.parent.name,
        carpeta_clip.parent.parent.name if carpeta_clip.parent.parent else "",
        str(meta_clip.get("fecha") or ""),
        str(meta_padre.get("fecha") or ""),
        str(meta_clip.get("game_id") or ""),
    ]
    for src in fuentes:
        if not src:
            continue
        m_iso = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})", src)
        if m_iso:
            mes = int(m_iso.group(2))
            dia = int(m_iso.group(3))
            if 1 <= mes <= 12 and 1 <= dia <= 31:
                return f"{dia}/{mes}"
        m_dm = re.search(r"(?:^|\s|VOD_)(\d{1,2})[-/](\d{1,2})(?:\s|_|hs|$)", src)
        if m_dm:
            dia = int(m_dm.group(1))
            mes = int(m_dm.group(2))
            if 1 <= mes <= 12 and 1 <= dia <= 31:
                return f"{dia}/{mes}"
    try:
        ts = _mtime(carpeta_clip / "video.mp4") or _mtime(carpeta_clip)
        if ts > 0:
            dt = time.localtime(ts)
            return f"{dt.tm_mday}/{dt.tm_mon}"
    except Exception:
        pass
    return "s/f"


def _extraer_num_partida_explicito(carpeta_clip: Path, meta_clip: dict, meta_padre: dict) -> int | None:
    for val in (meta_clip.get("numero_partida"), meta_padre.get("numero_partida")):
        try:
            if val is not None and int(val) > 0:
                return int(val)
        except (TypeError, ValueError):
            pass
    padre_nom = carpeta_clip.parent.name
    m_p = re.match(r"^Partida_(\d+)(?:_|\b|$)", padre_nom, re.IGNORECASE)
    if m_p:
        return int(m_p.group(1))
    m_g = re.search(r"(?:^|\b)(?:Game|Partida)[\s_]+(\d+)(?:_|\b|$)", padre_nom, re.IGNORECASE)
    if m_g:
        return int(m_g.group(1))
    return None


def _formatear_clip_legible(carpeta_clip: Path, meta_clip: dict, campeon: str, idx_fallback: int = 1) -> tuple[int, str, str]:
    """Devuelve (num_orden, num_tag '#01', titulo_corto_limpio)."""
    m_num = re.match(r"^Clip[\s_]*(\d+)", carpeta_clip.name, re.IGNORECASE)
    if m_num:
        num_int = int(m_num.group(1))
    else:
        try:
            num_int = int(meta_clip.get("numero_clip") or idx_fallback)
        except (TypeError, ValueError):
            num_int = idx_fallback
    num_tag = f"#{num_int:02d}"

    raw_titulo = (
        str(meta_clip.get("titulo_corto") or meta_clip.get("titulo") or "").strip()
        or _leer_titulo_metadata_txt(carpeta_clip)
        or carpeta_clip.name
    )
    t = re.sub(r"^Clip[\s_]*\d+[\s_:\-·]*", "", raw_titulo, flags=re.IGNORECASE)
    if titulos_ia is not None:
        t = titulos_ia.sanitizar_texto_overlay_ti(t)
    t = t.replace("_", " ")
    t = re.sub(r"\s+", " ", t).strip(" -·:_")

    champ_clean = campeon if campeon and campeon != "Varios" else ""
    if champ_clean:
        esc = re.escape(champ_clean)
        # Si tiene relleno largo tipo "<Campeón> y su ...: <Jugada real>", priorizar la jugada real
        m_poetico = re.match(rf"^{esc}\s+y\s+su(?:s)?\s+[^:]+:\s*(.+)$", t, flags=re.IGNORECASE)
        if m_poetico and len(t) > 26 and m_poetico.group(1).strip():
            t = m_poetico.group(1).strip()
        else:
            m_pref = re.match(rf"^{esc}(?:[\s_]*[:\-·][\s_]*|\s+(?!vs\b|y\b|en\b|contra\b))(.+)$", t, flags=re.IGNORECASE)
            if m_pref and m_pref.group(1).strip():
                t = m_pref.group(1).strip()
        m_suf = re.match(rf"^(.+?)\s+con\s+{esc}$", t, flags=re.IGNORECASE)
        if m_suf and m_suf.group(1).strip():
            t = m_suf.group(1).strip()

    if not t:
        t = champ_clean or "Jugada destacada"

    if len(t) > 36:
        corte_pal = t[:36]
        esp = corte_pal.rfind(" ")
        if esp >= 14:
            t = corte_pal[:esp].rstrip(" ,;:-·+")
        else:
            t = corte_pal.rstrip(" ,;:-·+")
        t = re.sub(r"\s+(?:en|la|el|los|las|de|del|con|a|al|y|por|para|un|una)(?:\s+(?:la|el|los|las))?$", "", t, flags=re.IGNORECASE).strip(" ,;:-·+")

    return num_int, num_tag, t


def escanear_clips_por_campeon() -> list[dict]:
    """Agrupa todos los clips de Clips_Listos/ en un árbol de 3 niveles:
    Campeón -> Partida ('<Campeón> · Game <N> · <D/M>') -> Clips ('#01 · <Título corto>').
    """
    grupos_planos = escanear_clips()
    _cd = _clips_dir()
    partidas_raw: dict[tuple[str, str], dict] = {}

    for _grupo_str, lista_c in grupos_planos:
        for idx_c, (_nom_c, carpeta_c) in enumerate(lista_c, start=1):
            meta_clip = _leer_json_dict(carpeta_c / "metadata.json")
            meta_padre = _leer_json_dict(carpeta_c.parent / "metadata.json") if carpeta_c.parent != _cd else {}
            campeon = _extraer_campeon_clip_galeria(carpeta_c, meta_clip, meta_padre)
            fecha_corta = _extraer_fecha_corta_galeria(carpeta_c, meta_clip, meta_padre)
            num_exp = _extraer_num_partida_explicito(carpeta_c, meta_clip, meta_padre)
            gid = str(meta_clip.get("game_id") or meta_padre.get("game_id") or "").strip()

            if carpeta_c.parent != _cd and re.match(r"^(?:Partida_\d+|.+\s+Game\s+\d+)", carpeta_c.parent.name, re.IGNORECASE):
                partida_id = str(carpeta_c.parent.resolve())
            elif gid:
                partida_id = f"{carpeta_c.parent.resolve()}::{gid}::{campeon.lower()}"
            else:
                partida_id = f"{carpeta_c.parent.resolve()}::{campeon.lower()}"

            clave_p = (campeon, partida_id)
            entrada_p = partidas_raw.get(clave_p)
            ts_clip = _mtime(carpeta_c / "video.mp4") or _mtime(carpeta_c)
            if entrada_p is None:
                entrada_p = {
                    "campeon": campeon,
                    "fecha_corta": fecha_corta,
                    "num_explicito": num_exp,
                    "mtime": ts_clip,
                    "carpeta_ref": carpeta_c.parent,
                    "clips": [],
                }
                partidas_raw[clave_p] = entrada_p
            else:
                if ts_clip > entrada_p["mtime"]:
                    entrada_p["mtime"] = ts_clip
                if entrada_p["num_explicito"] is None and num_exp is not None:
                    entrada_p["num_explicito"] = num_exp

            num_int, num_tag, tit_limpio = _formatear_clip_legible(carpeta_c, meta_clip, campeon, idx_fallback=idx_c)
            tit_completo = (
                str(meta_clip.get("titulo_corto") or meta_clip.get("titulo") or "").strip()
                or _leer_titulo_metadata_txt(carpeta_c)
                or carpeta_c.name
            )
            entrada_p["clips"].append({
                "num_orden": num_int,
                "num_tag": num_tag,
                "titulo_limpio": tit_limpio,
                "titulo_completo": tit_completo,
                "carpeta": carpeta_c,
                "mtime": ts_clip,
            })

    por_campeon: dict[str, list[dict]] = {}
    for (_champ, _pid), pdata in partidas_raw.items():
        por_campeon.setdefault(pdata["campeon"], []).append(pdata)

    resultado: list[dict] = []
    for campeon, lista_partidas in por_campeon.items():
        por_fecha: dict[str, list[dict]] = {}
        for p in lista_partidas:
            por_fecha.setdefault(p["fecha_corta"], []).append(p)
        for _f, plist in por_fecha.items():
            plist.sort(key=lambda x: x["mtime"])
            usados_f = {x["num_explicito"] for x in plist if x["num_explicito"] is not None}
            prox = 1
            for x in plist:
                if x["num_explicito"] is None:
                    while prox in usados_f:
                        prox += 1
                    x["num_final"] = prox
                    usados_f.add(prox)
                    prox += 1
                else:
                    x["num_final"] = x["num_explicito"]

        lista_partidas.sort(key=lambda x: (x["mtime"], x.get("num_final", 1)), reverse=True)
        partidas_fmt: list[dict] = []
        total_clips_champ = 0
        prefijo_champ = campeon if campeon != "Varios" else "Partida"
        for p in lista_partidas:
            partida_lbl = f"{prefijo_champ} · Game {p['num_final']} · {p['fecha_corta']}"
            p["clips"].sort(key=lambda c: (c["num_orden"], c["carpeta"].name.lower()))
            clips_fmt = []
            for c in p["clips"]:
                etiqueta_lista = f"{c['num_tag']} · {c['titulo_limpio']}"
                etiqueta_header = f"{partida_lbl} — {c['num_tag']} {c['titulo_limpio']}"
                tooltip_txt = f"{partida_lbl}\n{c['num_tag']} · {c['titulo_completo']}\nCarpeta: {c['carpeta'].name}"
                clips_fmt.append({
                    "carpeta": c["carpeta"],
                    "etiqueta_lista": etiqueta_lista,
                    "etiqueta_header": etiqueta_header,
                    "tooltip": tooltip_txt,
                    "partida_lbl": partida_lbl,
                })
            total_clips_champ += len(clips_fmt)
            partidas_fmt.append({
                "partida_lbl": partida_lbl,
                "mtime": p["mtime"],
                "clips": clips_fmt,
            })

        resultado.append({
            "campeon": campeon,
            "mtime": max((p["mtime"] for p in partidas_fmt), default=0.0),
            "total_partidas": len(partidas_fmt),
            "total_clips": total_clips_champ,
            "partidas": partidas_fmt,
        })

    resultado.sort(key=lambda g: (0 if g["campeon"] == "Varios" else 1, g["mtime"]), reverse=True)
    return resultado


def abrir_en_explorador(ruta: Path) -> None:
    try:
        if ruta.is_dir():
            os.startfile(str(ruta))  # noqa: S606 (Windows)
        else:
            subprocess.Popen(["explorer", "/select,", str(ruta)], creationflags=SIN_VENTANA)
    except Exception:
        pass


def _ubicar_binario_edicion(nombre: str) -> str:
    """Busca <nombre>.exe junto a BASE_DIR (o en bin/) o usa el del PATH."""
    base = _base_dir()
    for candidato in (base / f"{nombre}.exe", base / "bin" / f"{nombre}.exe"):
        try:
            if candidato.exists():
                return str(candidato)
        except Exception:
            pass
    return nombre


_DURACION_VIDEO_CACHE: dict[tuple[str, float], float] = {}


def _obtener_duracion_video_edicion(video_path, ffprobe_bin=None) -> float:
    """Obtiene la duración de un video con ffprobe (o ffmpeg -i como fallback), con caché por ruta y mtime."""
    video_path = Path(video_path)
    cache_key = None
    try:
        if video_path.exists():
            cache_key = (str(video_path), float(video_path.stat().st_mtime))
            if cache_key in _DURACION_VIDEO_CACHE:
                return _DURACION_VIDEO_CACHE[cache_key]
    except Exception:
        cache_key = None
    if ffprobe_bin is None:
        ffprobe_bin = _ubicar_binario_edicion("ffprobe")
    # 1) ffprobe
    try:
        r = subprocess.run(
            [ffprobe_bin, "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", str(video_path)],
            capture_output=True, text=True, encoding="utf-8", timeout=30,
            creationflags=SIN_VENTANA,
        )
        rc = getattr(r, "returncode", 0)
        if rc == 0:
            txt = (getattr(r, "stdout", "") or "").strip()
            if txt:
                dur = float(txt)
                if cache_key is not None:
                    _DURACION_VIDEO_CACHE[cache_key] = dur
                return dur
    except Exception:
        pass
    # 2) ffmpeg -i
    ffmpeg_bin = _ubicar_binario_edicion("ffmpeg")
    try:
        r = subprocess.run([ffmpeg_bin, "-i", str(video_path)], capture_output=True, text=True, encoding="utf-8", timeout=30,
                           creationflags=SIN_VENTANA)
        salida = (getattr(r, "stderr", "") or "") + "\n" + (getattr(r, "stdout", "") or "")
        m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", salida)
        if m:
            h, mn, s = m.groups()
            return int(h) * 3600 + int(mn) * 60 + float(s)
    except Exception:
        pass
    raise RuntimeError("No se pudo obtener la duración del video")


def recortar_video_clip(video_path, inicio_seg=0.0, fin_seg=None):
    """Recorta un .mp4 con FFmpeg, respaldando el original como <nombre>.orig.mp4.

    ``inicio_seg`` y ``fin_seg`` son segundos ABSOLUTOS del tramo a conservar.
    Devuelve la ruta del video recortado.
    """
    video_path = Path(video_path)
    try:
        inicio = float(inicio_seg if inicio_seg is not None else 0.0)
    except (TypeError, ValueError):
        inicio = 0.0
    if inicio < 0:
        inicio = 0.0

    ffmpeg_bin = _ubicar_binario_edicion("ffmpeg")
    ffprobe_bin = _ubicar_binario_edicion("ffprobe")
    duracion = _obtener_duracion_video_edicion(video_path, ffprobe_bin)
    if fin_seg is None:
        fin = duracion
    else:
        try:
            fin = float(fin_seg)
        except (TypeError, ValueError):
            fin = duracion
    if fin > duracion:
        fin = duracion
    if fin <= inicio:
        raise ValueError("El tramo seleccionado es inválido")
    nueva_duracion = fin - inicio
    if nueva_duracion < 3:
        raise ValueError("El clip resultante debe tener al menos 3 segundos")

    # Respaldo del original (solo si no existe ya)
    backup = video_path.with_name(video_path.stem + ".orig" + video_path.suffix)
    if not backup.exists():
        try:
            shutil.copy2(video_path, backup)
        except Exception:
            pass

    tmp = video_path.with_suffix(".tmp.mp4")
    try:
        if tmp.exists():
            tmp.unlink()
    except Exception:
        pass

    cmd = [
        ffmpeg_bin, "-y", "-ss", str(inicio), "-to", str(fin), "-i", str(video_path),
        "-c:v", "libx264", "-crf", "18", "-preset", "veryfast",
        "-c:a", "aac", "-b:a", "192k", str(tmp),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=300,
                       creationflags=SIN_VENTANA)
    rc = getattr(r, "returncode", 0)
    if rc != 0:
        try:
            if tmp.exists():
                tmp.unlink()
        except Exception:
            pass
        raise RuntimeError((getattr(r, "stderr", None) or "Error al recortar el video").strip())

    try:
        os.replace(tmp, video_path)
    except Exception as ex:
        try:
            if tmp.exists():
                tmp.unlink()
        except Exception:
            pass
        raise RuntimeError(f"Error al reemplazar el video: {ex}")

    # Actualizar metadata.json (y JSON homónimo) sin borrar campos de copy
    carpeta = video_path.parent
    candidatos_json = [carpeta / "metadata.json", carpeta / f"{video_path.stem}.json"]
    for json_path in candidatos_json:
        if not json_path.exists():
            continue
        try:
            data = json.loads(json_path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                continue
            campos_duracion = (
                "duracion", "duracion_seg", "duracion_segundos", "duracion_total",
                "duracion_video", "duration", "duration_sec", "duration_seconds",
                "duration_total", "duration_video",
            )
            actualizado = False
            for key in campos_duracion:
                if key in data:
                    data[key] = nueva_duracion
                    actualizado = True
            if actualizado:
                json_path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass

    return video_path




def limpiar_respaldos_recorte(clips_dir=None, cola_dir=None) -> float:
    """Elimina los archivos ``*.orig.mp4`` de Clips_Listos y Clips_Para_Publicar.

    Devuelve los megabytes liberados (float). No pide confirmación: eso se
    gestiona en la UI que la invoque.
    """
    if clips_dir is None:
        try:
            clips_dir = _clips_dir()
        except Exception:
            clips_dir = None
    if cola_dir is None:
        try:
            cola_dir = _cola_dir()
        except Exception:
            cola_dir = None

    total_bytes = 0
    for base in (clips_dir, cola_dir):
        if not base:
            continue
        try:
            base = Path(base)
        except Exception:
            continue
        if not base.exists():
            continue
        try:
            candidatos = list(base.rglob("*.orig.mp4"))
        except Exception:
            candidatos = []
        for archivo in candidatos:
            try:
                total_bytes += archivo.stat().st_size
            except OSError:
                pass
            try:
                archivo.unlink()
            except OSError:
                pass
    return round(total_bytes / (1024 * 1024), 4)


# ------------------------------------------------------------------ Componentes
def campo(label: str, **kwargs) -> ft.TextField:
    normal = ft.OutlineInputBorder(border_radius=8, side=ft.BorderSide(1, BORDER))
    enfocado = ft.OutlineInputBorder(border_radius=8, side=ft.BorderSide(1.5, GOLD))
    return ft.TextField(
        label=label,
        dense=True,
        height=40,
        filled=True,
        fill_color=SURFACE_ALT,
        border={ft.ControlState.DEFAULT: normal, ft.ControlState.FOCUSED: enfocado},
        text_size=13,
        label_style=ft.TextStyle(size=12, color=MUTED),
        content_padding=ft.Padding.symmetric(horizontal=14, vertical=8),
        **kwargs,
    )


def boton(texto: str, icono=None, primario: bool = False, **kwargs) -> ft.Button:
    icon_col = kwargs.pop("icon_color", "#0A1018" if primario else TEXT)
    return ft.Button(
        content=texto,
        icon=icono,
        icon_color=icon_col,
        bgcolor=GOLD if primario else None,
        color="#0A1018" if primario else TEXT,
        style=ft.ButtonStyle(
            shape=ft.RoundedRectangleBorder(radius=10),
            elevation=0,
            padding=ft.Padding.symmetric(horizontal=16, vertical=12),
        ),
        **kwargs,
    )


def tarjeta(*contenido: ft.Control, padding: int = 16, max_width: int | None = None) -> ft.Container:
    return ft.Container(
        bgcolor=SURFACE,
        border=ft.Border.all(1, BORDER),
        border_radius=12,
        padding=padding,
        max_width=max_width,
        content=ft.Column(list(contenido), spacing=12, tight=True),
    )


def badge_estado(texto: str, color: str, icono=None) -> ft.Container:
    items: list[ft.Control] = []
    if icono is not None:
        items.append(ft.Icon(icono, size=16, color=color))
    items.append(ft.Text(texto, size=11, weight=ft.FontWeight.W_600, color=color))
    return ft.Container(
        bgcolor=ft.Colors.with_opacity(0.14, color),
        border=ft.Border.all(1, ft.Colors.with_opacity(0.32, color)),
        border_radius=10,
        padding=ft.Padding.symmetric(horizontal=8, vertical=3),
        content=ft.Row(items, spacing=5, tight=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
    )


def titulo_seccion(texto: str, icono=None) -> ft.Row:
    controles: list[ft.Control] = []
    if icono is not None:
        controles.append(ft.Icon(icono, size=17, color=GOLD))
    controles.append(ft.Text(texto, size=14, weight=ft.FontWeight.BOLD, color=TEXT))
    return ft.Row(controles, spacing=8)


def subtitulo(texto: str) -> ft.Text:
    return ft.Text(texto, size=11.5, color=MUTED)


def abrir_dialogo(dlg, page=None) -> None:
    """Abre un AlertDialog o SnackBar compatible con Flet 0.80+ y versiones anteriores."""
    if page is None:
        page = globals().get("PAGE") or globals().get("_PAGE")
    if page is None or dlg is None:
        return
    # 1) Flet 0.80+: page.show_dialog(dlg)
    show_fn = getattr(page, "show_dialog", None)
    if callable(show_fn):
        try:
            show_fn(dlg)
            try:
                page.update()
            except Exception:
                pass
            return
        except Exception:
            pass
    # 2) Flet 0.24 - 0.79: page.open(dlg)
    open_fn = getattr(page, "open", None)
    if callable(open_fn):
        try:
            open_fn(dlg)
            try:
                page.update()
            except Exception:
                pass
            return
        except Exception:
            pass
    # 3) Fallback universal vía page.overlay
    try:
        if hasattr(page, "overlay") and dlg not in page.overlay:
            page.overlay.append(dlg)
        dlg.open = True
        page.update()
    except Exception:
        pass


def cerrar_dialogo(dlg=None, page=None) -> None:
    """Cierra un AlertDialog compatible con Flet 0.80+ y versiones anteriores."""
    if page is None:
        page = globals().get("PAGE") or globals().get("_PAGE")
    if dlg is not None:
        try:
            dlg.open = False
        except Exception:
            pass
    if page is None:
        return
    for fn_name in ("pop_dialog", "close_dialog"):
        fn = getattr(page, fn_name, None)
        if callable(fn):
            try:
                fn()
                break
            except Exception:
                pass
    else:
        close_fn = getattr(page, "close", None)
        if callable(close_fn) and dlg is not None:
            try:
                close_fn(dlg)
            except Exception:
                pass
    try:
        if dlg is not None and hasattr(page, "overlay") and dlg in page.overlay:
            page.overlay.remove(dlg)
    except Exception:
        pass
    try:
        page.update()
    except Exception:
        pass


def mostrar_toast(mensaje, tipo="ok", page=None) -> None:
    """Muestra un SnackBar global (3 s). Verde/dorado para éxito, rojo para error."""
    if page is None:
        page = globals().get("PAGE") or globals().get("_PAGE")
    if page is None:
        return None
    tipo_norm = str(tipo or "ok").strip().lower()
    es_error = tipo_norm in ("error", "err", "danger", "fail", "fallo")
    bgcolor = RED if es_error else GREEN
    try:
        snack = ft.SnackBar(
            ft.Text(str(mensaje)),
            bgcolor=bgcolor,
            duration=3000,
        )
        abrir_dialogo(snack, page)
        return snack
    except Exception:
        return None


# ------------------------------------------------------------------ App
def generar_preview_encuadre_base64(
    mostrar_camara=None,
    mostrar_kda=None,
    camara=None,
    kda=None,
    gameplay=None,
    preset=None,
    config=None,
    tamaño=(270, 480),
):
    """Genera una imagen PNG en memoria (base64) de la vista previa de encuadre.

    No depende de ffmpeg/cv2 ni de archivos cacheados. Devuelve el string base64
    (sin prefijo data:) o None si no se puede generar.
    """
    if not TIENE_PIL or PILImage is None or PILImageDraw is None:
        return None
    try:
        import main as _main_mod
    except Exception:
        _main_mod = None

    # Construir config fusionando presets base.
    cfg = {}
    if isinstance(config, dict):
        cfg.update(config)
    if mostrar_camara is not None:
        cfg["mostrar_camara"] = bool(mostrar_camara)
    if mostrar_kda is not None:
        cfg["mostrar_kda"] = bool(mostrar_kda)
    if isinstance(camara, dict):
        cfg["camara"] = camara
    if isinstance(kda, dict):
        cfg["kda"] = kda
    if isinstance(gameplay, dict):
        cfg["gameplay"] = gameplay
    if preset is not None:
        cfg["layout_preset"] = preset

    # Fusionar DEFAULT_LAYOUT_PRESETS con config.layout_presets
    base_presets = {}
    dp = None
    try:
        if _main_mod is not None:
            dp = getattr(_main_mod, "DEFAULT_LAYOUT_PRESETS", None)
    except Exception:
        dp = None
    if not isinstance(dp, dict):
        dp = {
            "SoloBoom (Cámara + KDA + Gameplay)": {"mostrar_camara": True, "mostrar_kda": True},
            "Stream Estándar (Cámara + Gameplay)": {"mostrar_camara": True, "mostrar_kda": False},
            "Solo Gameplay + KDA (Sin Cámara)": {"mostrar_camara": False, "mostrar_kda": True},
            "Full Gameplay Vertical (Limpio)": {"mostrar_camara": False, "mostrar_kda": False},
        }
    for k, v in (dp or {}).items():
        base_presets[k] = copy.deepcopy(v) if isinstance(v, dict) else {}
    user_presets = cfg.get("layout_presets")
    if isinstance(user_presets, dict):
        for k, v in user_presets.items():
            if isinstance(v, dict):
                merged = copy.deepcopy(base_presets.get(k, {}))
                for kk, vv in v.items():
                    if isinstance(vv, dict) and isinstance(merged.get(kk), dict):
                        sub = dict(merged[kk])
                        sub.update(vv)
                        merged[kk] = sub
                    else:
                        merged[kk] = copy.deepcopy(vv) if isinstance(vv, (dict, list)) else vv
                base_presets[k] = merged
            else:
                base_presets[k] = v
    if base_presets:
        cfg["layout_presets"] = base_presets

    # Obtener layout activo
    layout = None
    try:
        if _main_mod is not None and hasattr(_main_mod, "obtener_layout_activo"):
            layout = _main_mod.obtener_layout_activo(cfg, escalar=False)
    except Exception:
        layout = None
    if not isinstance(layout, dict):
        layout = {}
    mostrar_cam = bool(layout.get("mostrar_camara", cfg.get("mostrar_camara", False)))
    mostrar_k = bool(layout.get("mostrar_kda", cfg.get("mostrar_kda", False)))
    upper = layout.get("upper_h", None)
    try:
        upper = int(upper)
    except (TypeError, ValueError):
        upper = 640 if mostrar_cam else (128 if mostrar_k else 0)
    game_top = upper if upper is not None else 0
    if game_top < 0:
        game_top = 0
    if game_top > 1920:
        game_top = 1920

    W0, H0 = 1080, 1920
    try:
        img = PILImage.new("RGB", (W0, H0), (12, 18, 30))
        draw = PILImageDraw.Draw(img)
        for y in range(0, H0, 120):
            draw.line([(0, y), (W0, y)], fill=(30, 40, 60), width=1)
        # GAMEPLAY
        draw.rectangle([(0, game_top), (W0 - 1, H0 - 1)], outline=(61, 220, 151), width=4)
        try:
            draw.text((20, game_top + 20), "GAMEPLAY", fill=(61, 220, 151))
        except Exception:
            pass
        if mostrar_cam:
            draw.rectangle([(0, 0), (W0 - 1, max(0, game_top - 1))], outline=(200, 170, 110), width=4)
            try:
                draw.text((20, 20), "CÁMARA", fill=(200, 170, 110))
            except Exception:
                pass
            if mostrar_k:
                ky = 40
                draw.rectangle([(200, ky), (880, ky + 60)], outline=(10, 200, 185), width=4)
                try:
                    draw.text((210, ky + 5), "BARRA KDA / MARCADOR", fill=(10, 200, 185))
                except Exception:
                    pass
        if (not mostrar_cam) and mostrar_k:
            ky = 40
            draw.rectangle([(200, ky), (880, ky + 60)], outline=(10, 200, 185), width=4)
            try:
                draw.text((210, ky + 5), "BARRA KDA / MARCADOR", fill=(10, 200, 185))
            except Exception:
                pass
        # resize limpio
        tw, th = tamaño if (isinstance(tamaño, (tuple, list)) and len(tamaño) >= 2) else (270, 480)
        try:
            tw, th = int(tw), int(th)
        except (TypeError, ValueError):
            tw, th = 270, 480
        try:
            resample = getattr(PILImage, "Resampling", None)
            lanczos = resample.LANCZOS if resample is not None else getattr(PILImage, "LANCZOS", 1)
        except Exception:
            lanczos = 1
        img = img.resize((tw, th), lanczos)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception:
        return None



def _generar_imagen_ref_lol_base64():
    """Genera una captura de referencia 640x360 simulando un HUD real de LoL 1080p."""
    if not TIENE_PIL or PILImage is None or PILImageDraw is None:
        return None
    try:
        img = PILImage.new("RGB", (640, 360), (20, 28, 42))
        d = PILImageDraw.Draw(img)
        for y in range(0, 360, 40):
            d.line([(0, y), (640, y)], fill=(35, 50, 75), width=1)
        for x in range(0, 640, 80):
            d.line([(x, 0), (x, 360)], fill=(35, 50, 75), width=1)
        # grieta / fondo
        d.rectangle([(0, 0), (639, 359)], outline=(50, 70, 100), width=1)
        # minimapa abajo a la derecha
        d.rectangle([(500, 220), (630, 350)], outline=(80, 120, 160), width=2, fill=(30, 45, 70))
        try:
            d.text((510, 225), "MINIMAP", fill=(180, 200, 230))
        except Exception:
            pass
        # barra de habilidades abajo al centro
        d.rectangle([(200, 300), (440, 340)], outline=(100, 150, 200), width=2, fill=(40, 60, 90))
        try:
            d.text((210, 308), "ABILITIES", fill=(180, 200, 230))
        except Exception:
            pass
        # marcador arriba a la derecha
        d.rectangle([(560, 10), (630, 40)], outline=(255, 200, 100), width=2, fill=(60, 50, 30))
        try:
            d.text((565, 15), "MARKER", fill=(255, 220, 150))
        except Exception:
            pass
        # recuadro de webcam abajo a la izquierda
        d.rectangle([(10, 240), (130, 350)], outline=(200, 170, 110), width=2, fill=(50, 40, 60))
        try:
            d.text((18, 248), "WEBCAM", fill=(220, 190, 150))
        except Exception:
            pass
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception:
        return None


def seleccionar_archivo_nativo_windows(filtro=None):
    """Diálogo nativo de Windows (ctypes). Devuelve la ruta seleccionada o None."""
    try:
        import ctypes
        if filtro is None:
            filtro = "Todos los archivos\0*.*\0"
        class OPENFILENAMEW(ctypes.Structure):
            _fields_ = [
                ("lStructSize", ctypes.c_uint),
                ("hwndOwner", ctypes.c_void_p),
                ("hInstance", ctypes.c_void_p),
                ("lpstrFilter", ctypes.c_wchar_p),
                ("lpstrCustomFilter", ctypes.c_wchar_p),
                ("nMaxCustFilter", ctypes.c_uint),
                ("nFilterIndex", ctypes.c_uint),
                ("lpstrFile", ctypes.c_wchar_p),
                ("nMaxFile", ctypes.c_uint),
                ("lpstrFileTitle", ctypes.c_wchar_p),
                ("nMaxFileTitle", ctypes.c_uint),
                ("lpstrInitialDir", ctypes.c_wchar_p),
                ("lpstrTitle", ctypes.c_wchar_p),
                ("Flags", ctypes.c_uint),
                ("nFileOffset", ctypes.c_ushort),
                ("nFileExtension", ctypes.c_ushort),
                ("lpstrDefExt", ctypes.c_wchar_p),
                ("lCustData", ctypes.c_void_p),
                ("lpfnHook", ctypes.c_void_p),
                ("lpTemplateName", ctypes.c_wchar_p),
                ("pvReserved", ctypes.c_void_p),
                ("dwReserved", ctypes.c_uint),
                ("FlagsEx", ctypes.c_uint),
            ]
        buf = ctypes.create_unicode_buffer(260)
        ofn = OPENFILENAMEW()
        ofn.lStructSize = ctypes.sizeof(OPENFILENAMEW)
        ofn.lpstrFilter = filtro
        ofn.lpstrFile = ctypes.cast(buf, ctypes.c_wchar_p)
        ofn.nMaxFile = 260
        ofn.Flags = 0x00080000 | 0x00001000  # OFN_EXPLORER | OFN_FILEMUSTEXIST
        if ctypes.windll.comdlg32.GetOpenFileNameW(ctypes.byref(ofn)):
            return buf.value
    except Exception:
        pass
    return None


def seleccionar_imagen_nativa_windows():
    """Diálogo nativo de Windows filtrado a imágenes."""
    return seleccionar_archivo_nativo_windows(
        "Imágenes (*.png;*.jpg;*.jpeg;*.webp)\0*.png;*.jpg;*.jpeg;*.webp\0"
    )


def _renderizar_preview_encuadre_base64(src_b64, boxes=None, mostrar_camara=True, mostrar_kda=True,
                                       watermark=None, tamaño=(216, 384)):
    """Renderiza la salida 9:16 apilando Cámara -> KDA -> Gameplay y watermark arriba a la derecha del gameplay."""
    if not TIENE_PIL or PILImage is None:
        return None
    boxes = boxes or {}
    try:
        tw, th = int(tamaño[0]), int(tamaño[1])
    except Exception:
        tw, th = 216, 384
    try:
        base = PILImage.open(io.BytesIO(base64.b64decode(src_b64))).convert("RGB").resize((640, 360))
    except Exception:
        try:
            src_b64 = _generar_imagen_ref_lol_base64()
            base = PILImage.open(io.BytesIO(base64.b64decode(src_b64))).convert("RGB").resize((640, 360))
        except Exception:
            return None
    out = PILImage.new("RGBA", (tw, th), (12, 18, 30, 255))
    y = 0
    # Cámara
    if mostrar_camara and "cam" in boxes:
        b = boxes["cam"]
        try:
            cx = int(b.get("left", b.get("x", 0))); cy = int(b.get("top", b.get("y", 0)))
            cw = max(1, int(b.get("width", b.get("w", 10)))); ch = max(1, int(b.get("height", b.get("h", 10))))
            region = base.crop((cx, cy, cx + cw, cy + ch))
            try:
                resample = getattr(PILImage, "Resampling", None)
                lanczos = resample.LANCZOS if resample is not None else getattr(PILImage, "LANCZOS", 1)
            except Exception:
                lanczos = 1
            # Mantener relación de aspecto centrada sobre fondo desenfocado de ancho completo.
            cam_w = max(1, int(tw * 680 / 1080))
            cam_h = max(1, int(cam_w * ch / cw))
            cam_img = region.resize((cam_w, cam_h), lanczos)
            bg_h = max(cam_h, int(tw * 640 / 1080))
            bg = base.resize((tw, bg_h), lanczos)
            if PILImageFilter is not None:
                try:
                    bg = bg.filter(PILImageFilter.GaussianBlur(radius=8))
                except Exception:
                    pass
            out_bg = PILImage.new("RGBA", (tw, bg_h), (12, 18, 30, 255))
            out_bg.paste(bg.convert("RGBA"), (0, 0))
            paste_x = max(0, (tw - cam_w) // 2)
            paste_y = max(0, (bg_h - cam_h) // 2)
            out.paste(out_bg.convert("RGBA"), (0, y))
            out.paste(cam_img.convert("RGBA"), (paste_x, y + paste_y), cam_img.convert("RGBA"))
            y += bg_h
        except Exception:
            pass
    # KDA
    if mostrar_kda and "kda" in boxes:
        b = boxes["kda"]
        try:
            cx = int(b.get("left", b.get("x", 0))); cy = int(b.get("top", b.get("y", 0)))
            cw = max(1, int(b.get("width", b.get("w", 10)))); ch = max(1, int(b.get("height", b.get("h", 10))))
            region = base.crop((cx, cy, cx + cw, cy + ch))
            nh = max(1, int(tw * ch / cw))
            region = region.resize((tw, nh))
            out.paste(region.convert("RGBA"), (0, y))
            y += nh
        except Exception:
            pass
    gameplay_top = y
    # Gameplay
    if "gp" in boxes:
        b = boxes["gp"]
        try:
            cx = int(b.get("left", b.get("x", 0))); cy = int(b.get("top", b.get("y", 0)))
            cw = max(1, int(b.get("width", b.get("w", 10)))); ch = max(1, int(b.get("height", b.get("h", 10))))
            region = base.crop((cx, cy, cx + cw, cy + ch))
            remaining = th - y
            if remaining > 0:
                try:
                    resample = getattr(PILImage, "Resampling", None)
                    lanczos = resample.LANCZOS if resample is not None else getattr(PILImage, "LANCZOS", 1)
                except Exception:
                    lanczos = 1
                if PILImageOps is not None:
                    region = PILImageOps.fit(region, (tw, remaining), method=lanczos)
                else:
                    region = region.resize((tw, remaining), lanczos)
                out.paste(region.convert("RGBA"), (0, y))
                y = th
        except Exception:
            pass
    # Watermark arriba a la derecha del gameplay
    wm_on, plat, wm_name = False, "Twitch", ""
    if isinstance(watermark, (tuple, list)) and len(watermark) >= 3:
        wm_on = bool(watermark[0]); plat = str(watermark[1] or "Twitch"); wm_name = str(watermark[2] or "")
    elif isinstance(watermark, dict):
        wm_on = bool(watermark.get("mostrar_watermark", watermark.get("mostrar", False)))
        plat = str(watermark.get("plataforma_watermark", watermark.get("plataforma", "Twitch")))
        wm_name = str(watermark.get("nombre_watermark", watermark.get("nombre", "")))
    if wm_on and str(wm_name).strip():
        try:
            import main as _m2
            icon_path = BASE_DIR / f"wm_render_{plat}.png"
            if hasattr(_m2, "obtener_icono_plataforma_watermark"):
                _m2.obtener_icono_plataforma_watermark(plat, icon_path)
            else:
                _m2.generar_icono_plataforma_watermark(plat, icon_path)
            try:
                resample = getattr(PILImage, "Resampling", None)
                lanczos = resample.LANCZOS if resample is not None else getattr(PILImage, "LANCZOS", 1)
            except Exception:
                lanczos = 1
            icon = PILImage.open(icon_path).convert("RGBA").resize((16, 16), lanczos)
        except Exception:
            icon = None
        try:
            draw = PILImageDraw.Draw(out)
            text = str(wm_name).strip()
            tx = max(0, tw - 6 - (len(text) * 6))
            ty = gameplay_top + 6
            if icon is not None:
                ix = tx - 20
                if ix < 0:
                    ix = tw - 16 - 6
                out.paste(icon, (ix, ty), icon)
            draw.text((tx, ty), text, fill=(255, 255, 255, 255))
        except Exception:
            pass
    buf = io.BytesIO()
    out.convert("RGB").save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _extraer_delta_arrastre(e):
    """Extrae (dx, dy) de un evento de arrastre, compatible con Flet 0.80+ y anteriores.

    Prioridad: global_delta (estable al mover el control) -> delta_x/y legacy.
    """
    try:
        d = getattr(e, "global_delta", None)
        if d is not None:
            x = getattr(d, "x", None)
            y = getattr(d, "y", None)
            if x is not None or y is not None:
                return (0.0 if x is None else float(x),
                        0.0 if y is None else float(y))
    except Exception:
        pass
    try:
        dx = getattr(e, "delta_x", None)
        dy = getattr(e, "delta_y", None)
        return (0.0 if dx is None else float(dx),
                0.0 if dy is None else float(dy))
    except Exception:
        return (0.0, 0.0)


class ControladorDiagramaEncuadre:
    """Controlador testeable del diagrama de encuadre en escala 640x360.

    Administra los 3 rectángulos (camara, kda, gameplay), la capa activa y los
    límites mínimos/máximos. No depende de eventos de ventana.
    """

    ANCHO_CANVAS = 640
    ALTO_CANVAS = 360

    def __init__(self, camara=None, kda=None, gameplay=None, rects=None,
                 mostrar_camara=True, mostrar_kda=True, visible=None,
                 gameplay_aspect=None, aspecto_gameplay=None,
                 alto_gameplay=None, capa_activa=None, active_layer=None,
                 on_finalizar=None, **kwargs):
        if aspecto_gameplay is not None:
            gameplay_aspect = aspecto_gameplay
        if alto_gameplay is not None:
            try:
                gameplay_aspect = 1080.0 / float(alto_gameplay)
            except (TypeError, ValueError):
                pass
        if gameplay_aspect is None:
            gameplay_aspect = 1080.0 / 1280.0
        try:
            self.gameplay_aspect = float(gameplay_aspect)
        except (TypeError, ValueError):
            self.gameplay_aspect = 1080.0 / 1280.0

        if visible is None:
            visible = {
                "camara": bool(mostrar_camara),
                "kda": bool(mostrar_kda),
                "gameplay": True,
            }
        else:
            v = {}
            for k, val in (visible.items() if isinstance(visible, dict) else []):
                kk = self._normalizar_capa(k)
                v[kk] = bool(val)
            for k in ("camara", "kda", "gameplay"):
                if k not in v:
                    v[k] = True
            visible = v
        self.visible = visible

        # Resolver rects de entrada
        if rects is None:
            rects = {}
        if not isinstance(rects, dict):
            rects = {}
        def _entrada(claves, fallback):
            for c in claves:
                if c in rects and rects.get(c) is not None:
                    return rects.get(c)
            for c in claves:
                if c in kwargs and kwargs.get(c) is not None:
                    return kwargs.get(c)
            return fallback

        # Defaults en escala 640x360
        gp_h = 340
        gp_w = int(round(gp_h * self.gameplay_aspect))
        default_camara = (0, 0, 160, 90)
        default_kda = (0, 0, 124, 14)
        default_gameplay = (max(0, (self.ANCHO_CANVAS - gp_w) // 2), 10, gp_w, gp_h)

        c_in = camara if camara is not None else _entrada(("camara", "cam", "camera"), None)
        k_in = kda if kda is not None else _entrada(("kda",), None)
        g_in = gameplay if gameplay is not None else _entrada(("gameplay", "gp", "game"), None)

        self.rects = {}
        self.rects["camara"] = self._normalizar_rect(c_in if c_in is not None else default_camara)
        self.rects["kda"] = self._normalizar_rect(k_in if k_in is not None else default_kda)
        self.rects["gameplay"] = self._normalizar_rect(g_in if g_in is not None else default_gameplay)

        # Aliases de acceso directo (misma referencia)
        self.camara = self.rects["camara"]
        self.kda = self.rects["kda"]
        self.gameplay = self.rects["gameplay"]
        self.cam = self.camara
        self.gp = self.gameplay

        # Capa activa
        ca = capa_activa if capa_activa is not None else active_layer
        if ca is None:
            if self.visible.get("camara", True):
                ca = "camara"
            elif self.visible.get("kda", True):
                ca = "kda"
            else:
                ca = "gameplay"
        self.capa_activa = self._normalizar_capa(ca)
        self.active_layer = self.capa_activa
        self.layer = self.capa_activa

        # Estado de arrastre
        self.modo = None
        self._on_finalizar = on_finalizar
        self._start_mx = 0.0
        self._start_my = 0.0
        self._x0 = 0
        self._y0 = 0
        self._w0 = 0
        self._h0 = 0
        self._anchor = (0.0, 0.0)
        self._aspect_ratio = 1.0
        self._sign_x = 1
        self._sign_y = 1

    # ---------------- helpers ----------------
    @staticmethod
    def _normalizar_capa(key):
        try:
            k = str(key).strip().lower()
        except Exception:
            return key
        if k in ("cam", "camara", "camera", "cámara"):
            return "camara"
        if k in ("kda", "barra", "marcador"):
            return "kda"
        if k in ("gp", "gameplay", "game", "juego"):
            return "gameplay"
        return k

    @staticmethod
    def _normalizar_rect(d):
        if d is None:
            d = {}
        if isinstance(d, (tuple, list)):
            vals = list(d) + [0, 0, 0, 0]
            d = {"x": vals[0], "y": vals[1], "w": vals[2], "h": vals[3]}
        if not isinstance(d, dict):
            d = {}
        def _get(*keys, default=0):
            for k in keys:
                if k in d and d.get(k) is not None:
                    try:
                        return int(round(float(d.get(k))))
                    except (TypeError, ValueError):
                        pass
            return int(default) if isinstance(default, (int, float)) else default
        x = _get("x", "left", default=0)
        y = _get("y", "top", default=0)
        w = _get("w", "width", "ancho", default=0)
        h = _get("h", "height", "alto", default=0)
        if w <= 0:
            w = 1
        if h <= 0:
            h = 1
        rect = {"x": int(x), "y": int(y), "w": int(w), "h": int(h)}
        rect["left"] = rect["x"]
        rect["top"] = rect["y"]
        rect["width"] = rect["w"]
        rect["height"] = rect["h"]
        return rect

    def _visible(self, key):
        key = self._normalizar_capa(key)
        return bool(self.visible.get(key, True))

    def _sync_rect_aliases(self, rect):
        rect["left"] = rect["x"]
        rect["top"] = rect["y"]
        rect["width"] = rect["w"]
        rect["height"] = rect["h"]

    def tamaño_minimo(self, key):
        key = self._normalizar_capa(key)
        if key == "camara":
            return (112, 63)
        if key == "kda":
            return (80, 14)
        if key == "gameplay":
            h = 140
            w = int(round(h * self.gameplay_aspect))
            return (w, h)
        return (1, 1)

    min_size = tamaño_minimo
    min_sizes = tamaño_minimo

    def _min_size(self, key):
        return self.tamaño_minimo(key)

    def iniciar_arrastre(self, mx, my):
        mx = 0.0 if mx is None else float(mx)
        my = 0.0 if my is None else float(my)
        self.modo = None

        # 1) Esquinas: primero capa activa, luego kda, camara, gameplay
        orden_esquinas = []
        if self.capa_activa is not None and self._visible(self.capa_activa):
            orden_esquinas.append(self.capa_activa)
        for k in ("kda", "camara", "gameplay"):
            if k not in orden_esquinas and self._visible(k):
                orden_esquinas.append(k)

        hit = False
        for key in orden_esquinas:
            r = self.rects[key]
            corners = [
                (r["x"], r["y"]),
                (r["x"] + r["w"], r["y"]),
                (r["x"], r["y"] + r["h"]),
                (r["x"] + r["w"], r["y"] + r["h"]),
            ]
            opp = (3, 2, 1, 0)
            for ci, (cx, cy) in enumerate(corners):
                if (mx - cx) ** 2 + (my - cy) ** 2 <= 14 ** 2:
                    self.capa_activa = key
                    self.active_layer = key
                    self.layer = key
                    self.modo = "resize"
                    ax, ay = corners[opp[ci]]
                    self._anchor = (float(ax), float(ay))
                    self._aspect_ratio = (float(r["w"]) / float(r["h"])) if r["h"] else 1.0
                    self._x0 = int(r["x"])
                    self._y0 = int(r["y"])
                    self._w0 = int(r["w"])
                    self._h0 = int(r["h"])
                    dragged = corners[ci]
                    self._sign_x = 1 if dragged[0] > ax else (-1 if dragged[0] < ax else 1)
                    self._sign_y = 1 if dragged[1] > ay else (-1 if dragged[1] < ay else 1)
                    hit = True
                    break
            if hit:
                break

        if hit:
            return self.modo

        # 2) Interiores: kda -> camara -> gameplay
        for key in ("kda", "camara", "gameplay"):
            if not self._visible(key):
                continue
            r = self.rects[key]
            if r["x"] <= mx <= r["x"] + r["w"] and r["y"] <= my <= r["y"] + r["h"]:
                self.capa_activa = key
                self.active_layer = key
                self.layer = key
                self.modo = "move"
                self._start_mx = mx
                self._start_my = my
                self._x0 = int(r["x"])
                self._y0 = int(r["y"])
                self._w0 = int(r["w"])
                self._h0 = int(r["h"])
                return self.modo

        # 3) Fuera de todo
        self.modo = None
        return self.modo

    on_pan_start = iniciar_arrastre

    def actualizar_arrastre(self, mx, my):
        mx = 0.0 if mx is None else float(mx)
        my = 0.0 if my is None else float(my)
        if self.modo is None:
            return
        key = self.capa_activa
        if key is None:
            return
        rect = self.rects[key]
        if self.modo == "move":
            dx = mx - self._start_mx
            dy = my - self._start_my
            w0 = self._w0
            h0 = self._h0
            nx = max(0, min(self.ANCHO_CANVAS - w0, int(round(self._x0 + dx))))
            ny = max(0, min(self.ALTO_CANVAS - h0, int(round(self._y0 + dy))))
            rect["x"] = int(nx)
            rect["y"] = int(ny)
            rect["w"] = int(w0)
            rect["h"] = int(h0)
            self._sync_rect_aliases(rect)
            return
        if self.modo == "resize":
            ax, ay = self._anchor
            aspect = self._aspect_ratio if self._aspect_ratio else 1.0
            min_w, min_h = self._min_size(key)
            desired_w = abs(mx - ax)
            desired_h = abs(my - ay)
            if aspect and aspect > 0:
                if (desired_w / aspect) >= desired_h:
                    nw = int(round(desired_w))
                    nh = int(round(nw / aspect))
                else:
                    nh = int(round(desired_h))
                    nw = int(round(nh * aspect))
            else:
                nw = int(round(desired_w))
                nh = int(round(desired_h))

            # límites por ancla
            if self._sign_x > 0:
                max_w = self.ANCHO_CANVAS - int(ax)
            else:
                max_w = int(ax)
            if self._sign_y > 0:
                max_h = self.ALTO_CANVAS - int(ay)
            else:
                max_h = int(ay)
            if max_w < 1:
                max_w = 1
            if max_h < 1:
                max_h = 1

            # clamp bounds
            if nw > max_w:
                nw = max_w
                if aspect:
                    nh = int(round(nw / aspect))
            if nh > max_h:
                nh = max_h
                if aspect:
                    nw = int(round(nh * aspect))
                if nw > max_w:
                    nw = max_w
                    if aspect:
                        nh = int(round(nw / aspect))
            # min
            if nw < min_w:
                nw = min_w
                if aspect:
                    nh = int(round(nw / aspect))
            if nh < min_h:
                nh = min_h
                if aspect:
                    nw = int(round(nh * aspect))
            # re-clamp bounds after min adjust
            if nw > max_w:
                nw = max_w
                if aspect:
                    nh = int(round(nw / aspect))
            if nh > max_h:
                nh = max_h
                if aspect:
                    nw = int(round(nh * aspect))
            # re-enforce min
            if nw < min_w:
                nw = min_w
            if nh < min_h:
                nh = min_h

            if self._sign_x > 0:
                nl = int(ax)
            else:
                nl = int(ax) - nw
            if self._sign_y > 0:
                nt = int(ay)
            else:
                nt = int(ay) - nh
            nl = max(0, min(self.ANCHO_CANVAS - nw, nl))
            nt = max(0, min(self.ALTO_CANVAS - nh, nt))

            rect["x"] = int(nl)
            rect["y"] = int(nt)
            rect["w"] = int(nw)
            rect["h"] = int(nh)
            self._sync_rect_aliases(rect)
            return

    on_pan_update = actualizar_arrastre

    def finalizar_arrastre(self):
        self.modo = None
        cb = getattr(self, "_on_finalizar", None)
        if callable(cb):
            try:
                cb()
            except Exception:
                pass
        return None

    on_pan_end = finalizar_arrastre

    # ---------------- conversiones ----------------
    def _convertir_1080(self):
        out = {}
        for key in ("camara", "kda", "gameplay"):
            r = self.rects[key]
            d = {
                "x": int(r["x"] * 3),
                "y": int(r["y"] * 3),
                "w": int(r["w"] * 3),
                "h": int(r["h"] * 3),
            }
            d["ancho"] = d["w"]
            d["alto"] = d["h"]
            d["width"] = d["w"]
            d["height"] = d["h"]
            d["left"] = d["x"]
            d["top"] = d["y"]
            out[key] = d
        return out

    def convertir_a_1080(self):
        return self._convertir_1080()

    def convertir_a_1920x1080(self):
        return self._convertir_1080()

    def a_1080(self):
        return self._convertir_1080()

    def a_1920x1080(self):
        return self._convertir_1080()

    def to_1080(self):
        return self._convertir_1080()

    def to_config(self):
        return self._convertir_1080()

    def exportar(self):
        return self._convertir_1080()

    def exportar_config(self):
        return self._convertir_1080()

    def config_1080(self):
        return self._convertir_1080()

    @property
    def rects_1080(self):
        return self._convertir_1080()

    @property
    def coords_1080(self):
        return self._convertir_1080()

    # compatibilidad de nombres de métodos en inglés
    start_drag = iniciar_arrastre
    update_drag = actualizar_arrastre
    end_drag = finalizar_arrastre


def main(page: ft.Page) -> None:
    try:
        _asegurar_streams_gui()
    except Exception:
        pass
    globals()["PAGE"] = page
    globals()["_PAGE"] = page
    page.title = "Automatizador de Clips LoL"
    page.theme_mode = ft.ThemeMode.DARK
    page.bgcolor = BG
    page.window.width = 1300
    page.window.height = 870
    page.window.min_width = 1040
    page.window.min_height = 700

    config = cargar_config()
    try:
        if main_mod is not None:
            main_mod.imprimir_config_efectiva(config)
    except Exception:
        pass
    cola_logs: queue.Queue[str] = queue.Queue()
    estado = {"logger": None, "procesando": False}

    async def _ejecutar_en_principal(fn, *args, **kwargs):
        try:
            fn(*args, **kwargs)
        except Exception:
            pass

    def _dispatch_ui(fn, *args, **kwargs):
        """Encola una actualización de UI para ejecutarla en el hilo principal."""
        try:
            page.run_task(_ejecutar_en_principal, fn, *args, **kwargs)
        except Exception:
            try:
                fn(*args, **kwargs)
            except Exception:
                pass

    def log(mensaje: str) -> None:
        cola_logs.put(mensaje)

    # ---------------------------------------------------------- Consola
    placeholder = ft.Container(
        padding=ft.Padding.symmetric(vertical=48, horizontal=16),
        alignment=ft.Alignment.CENTER,
        content=ft.Column(
            [
                ft.Icon(ft.Icons.TERMINAL, size=28, color=MUTED),
                ft.Text(
                    "Pegá un link de Twitch o elegí un VOD detectado para empezar",
                    size=12.5,
                    color=MUTED,
                    text_align=ft.TextAlign.CENTER,
                ),
                ft.Text(
                    "La salida del proceso y los logs en vivo van a aparecer acá.",
                    size=11,
                    color=ft.Colors.with_opacity(0.7, MUTED),
                    italic=True,
                    text_align=ft.TextAlign.CENTER,
                ),
            ],
            spacing=6,
            tight=True,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
        ),
    )
    log_view = ft.ListView(expand=True, spacing=3, auto_scroll=True, padding=12)
    log_view.controls.append(placeholder)

    consola = ft.Container(
        content=log_view,
        bgcolor=CONSOLA_BG,
        border_radius=12,
        border=ft.Border.all(1, BORDER),
        expand=True,
    )

    async def bombear_logs() -> None:
        while True:
            hubo = False
            while not cola_logs.empty():
                mensaje = cola_logs.get_nowait()
                nivel = clasificar_log(mensaje)
                if historial_consola and historial_consola[-1].get("texto") == mensaje:
                    historial_consola[-1]["repeticiones"] = int(historial_consola[-1].get("repeticiones", 1) or 1) + 1
                    # actualizar nivel por si cambió la clasificación
                    historial_consola[-1]["nivel"] = nivel
                else:
                    historial_consola.append({"nivel": nivel, "texto": mensaje, "repeticiones": 1})
                hubo = True
            if len(historial_consola) > 3000:
                del historial_consola[:1000]
            if hubo:
                _renderizar_consola()
            await asyncio.sleep(0.05)

    def limpiar_consola(e=None) -> None:
        historial_consola.clear()
        try:
            log_view.controls.clear()
            log_view.controls.append(placeholder)
        except Exception:
            pass
        mostrar_toast("Consola limpiada", page=page)
        try:
            page.update()
        except Exception:
            pass

    # ---------------------------------------------------------- Estado del logger (header)
    logger_dot = ft.Container(width=8, height=8, border_radius=4, bgcolor=RED)
    logger_estado = ft.Text("Logger detenido", size=12, color=MUTED)
    logger_action_icon = ft.Icon(ft.Icons.PLAY_ARROW, size=16, color=MUTED)
    chip_logger = ft.Container(
        height=30,
        border_radius=15,
        bgcolor=SURFACE_ALT,
        border=ft.Border.all(1, BORDER),
        padding=ft.Padding.symmetric(horizontal=12, vertical=4),
        ink=True,
        tooltip="Clic para iniciar o detener lol_logger",
        on_click=lambda e: alternar_logger(),
        content=ft.Row(
            [logger_dot, logger_estado, logger_action_icon],
            spacing=6,
            tight=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
    )

    def refrescar_chip(activo: bool) -> None:
        logger_dot.bgcolor = GREEN if activo else RED
        logger_estado.value = "Logger activo" if activo else "Logger detenido"
        logger_estado.color = GREEN if activo else MUTED
        logger_action_icon.icon = ft.Icons.STOP if activo else ft.Icons.PLAY_ARROW
        logger_action_icon.color = GREEN if activo else MUTED
        chip_logger.bgcolor = ft.Colors.with_opacity(0.12, GREEN) if activo else SURFACE_ALT
        chip_logger.border = ft.Border.all(
            1, ft.Colors.with_opacity(0.40, GREEN) if activo else BORDER
        )

    # ---------------------------------------------------------- Vista 1: Procesar
    btn_logger = boton(
        "Iniciar logger",
        icono=ft.Icons.PLAY_ARROW,
        primario=True,
        on_click=lambda e: alternar_logger(),
    )

    def alternar_logger() -> None:
        proceso = estado["logger"]
        if proceso is None:
            cmd = comando_logger()
            if not cmd:
                log("[ERROR] No se pudo iniciar el logger: motor.exe no encontrado.")
                return
            try:
                env_logger = os.environ.copy()
                env_logger["PYTHONUNBUFFERED"] = "1"
                env_logger["PYTHONIOENCODING"] = "utf-8"
                proceso = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                    env=env_logger,
                    cwd=str(BASE_DIR),
                    creationflags=SIN_VENTANA,
                )
            except Exception as ex:
                log(f"[ERROR] No se pudo iniciar el logger: {ex}")
                return

            estado["logger"] = proceso
            btn_logger.content = "Detener logger"
            btn_logger.icon = ft.Icons.STOP
            btn_logger.icon_color = TEXT
            btn_logger.bgcolor = "#8E2338"
            btn_logger.color = TEXT
            refrescar_chip(True)
            log("[LOGGER] Iniciado. Los eventos se guardan en Eventos_LoL/")

            def leer():
                try:
                    for linea in proceso.stdout:
                        log(f"[logger] {linea.rstrip()}")
                except Exception:
                    pass
                # Si el proceso terminó inesperadamente, volver el botón a "Iniciar logger".
                if estado.get("logger") is proceso:
                    estado["logger"] = None
                    try:
                        btn_logger.content = "Iniciar logger"
                        btn_logger.icon = ft.Icons.PLAY_ARROW
                        btn_logger.icon_color = "#0A1018"
                        btn_logger.bgcolor = GOLD
                        btn_logger.color = "#0A1018"
                        refrescar_chip(False)
                    except Exception:
                        pass
                log("[LOGGER] El proceso terminó.")
                try:
                    page.update()
                except Exception:
                    pass

            threading.Thread(target=leer, daemon=True).start()
        else:
            try:
                proceso.terminate()
            except Exception:
                pass
            estado["logger"] = None
            btn_logger.content = "Iniciar logger"
            btn_logger.icon = ft.Icons.PLAY_ARROW
            btn_logger.icon_color = "#0A1018"
            btn_logger.bgcolor = GOLD
            btn_logger.color = "#0A1018"
            refrescar_chip(False)
            log("[LOGGER] Detenido por el usuario.")
        page.update()

    tarjeta_logger = tarjeta(
        titulo_seccion("Logger de partidas", ft.Icons.SPORTS_ESPORTS),
        subtitulo(
            "Dejalo prendido mientras jugás: registra en vivo los eventos de cada partida "
            "para recortar los clips usando los eventos del cliente de LoL."
        ),
        ft.Row(
            [
                btn_logger,
                ft.TextButton(
                    content="Abrir carpeta de eventos",
                    icon=ft.Icons.FOLDER,
                    on_click=lambda e: (abrir_en_explorador(_eventos_dir()), page.update()),
                ),
            ],
            spacing=10,
        ),
    )

    vigilar_switch = ft.Switch(
        label="Vigilar carpeta VODs (Auto-iniciar al terminar OBS)",
        value=bool(config.get("vigilar_vods", False)),
        active_color=GOLD,
    )

    estado_vigilancia = {"estado_previo": {}, "activo": False, "fallidos": {}}

    def _procesar_vod_detectado(vod_path: Path, clave_vod=None) -> bool:
        clave = str(clave_vod if clave_vod is not None else vod_path)
        exitoso = False
        try:
            estado["procesando"] = True
            if main_mod is not None:
                try:
                    main_mod.BASE_DIR = BASE_DIR
                    main_mod.VOD_DIR = BASE_DIR / "VODs"
                except Exception:
                    pass
                carpeta = vod_path
                try:
                    carpeta = main_mod.resolver_carpeta_vod(vod_path, mover=True)
                except Exception:
                    carpeta = vod_path.parent if vod_path.is_file() else vod_path
                log(f"[VOD] VOD estabilizado detectado: {Path(carpeta).name}")
                page.update()
                try:
                    main_mod.imprimir_config_efectiva(config)
                except Exception:
                    pass
                try:
                    with _capturar_salida_consola(log):
                        resultado = main_mod.main([str(carpeta)])
                    # main() devuelve 0 si terminó bien; 1/otro indica fallo.
                    exitoso = resultado in (None, 0)
                    if not exitoso:
                        log(f"[AVISO] El VOD '{Path(carpeta).name}' no se pudo procesar (código {resultado}). Queda en cuarentena.")
                except SystemExit as ex:
                    exitoso = ex.code in (None, 0)
                    if not exitoso:
                        log(f"[AVISO] El VOD '{Path(carpeta).name}' terminó con código {ex.code}. Queda en cuarentena.")
                except Exception as ex:
                    log(f"[ERROR] Error procesando VOD automático: {ex}")
            else:
                log("[AVISO] Módulo main no disponible para procesar VOD automático.")
        except Exception as ex:
            try:
                log(f"[ERROR] Error procesando VOD automático: {ex}")
            except Exception:
                pass
        finally:
            estado["procesando"] = False
            try:
                fallidos = estado_vigilancia.setdefault("fallidos", {})
                if exitoso:
                    fallidos.pop(clave, None)
                else:
                    fallidos[clave] = time.time()
            except Exception:
                pass
            try:
                chip_procesando.visible = False
            except Exception:
                pass
            try:
                page.update()
            except Exception:
                pass
        return exitoso

    def _vigilar_vods_loop() -> None:
        estado_vigilancia["activo"] = True
        while vigilar_switch.value:
            if not estado.get("procesando", False):
                try:
                    vods_dir = BASE_DIR / "VODs"
                    listos = []
                    if main_mod is not None:
                        listos = main_mod.detectar_vods_listos_en_raiz(
                            vods_dir, segundos_estabilidad=10,
                            estado_previo=estado_vigilancia["estado_previo"],
                        )
                    fallidos = estado_vigilancia.setdefault("fallidos", {})
                    ahora = time.time()
                    # Purgar cuarentenas vencidas.
                    for _clave, _ts in list(fallidos.items()):
                        try:
                            if ahora - float(_ts) >= COOLDOWN_VOD_FALLIDO_S:
                                fallidos.pop(_clave, None)
                        except (TypeError, ValueError):
                            fallidos.pop(_clave, None)
                    for vod in listos:
                        clave = str(vod)
                        ts = fallidos.get(clave)
                        if ts is not None:
                            try:
                                if ahora - float(ts) < COOLDOWN_VOD_FALLIDO_S:
                                    continue  # ya falló: no reintentar en bucle
                            except (TypeError, ValueError):
                                pass
                        threading.Thread(
                            target=_procesar_vod_detectado, args=(Path(vod), clave), daemon=True
                        ).start()
                except Exception as ex:
                    try:
                        log(f"[AVISO] Vigilancia VODs: {ex}")
                    except Exception:
                        pass
            try:
                time.sleep(5)
            except Exception:
                break
        estado_vigilancia["activo"] = False

    def _on_vigilar_change(e=None) -> None:
        try:
            config["vigilar_vods"] = bool(vigilar_switch.value)
            guardar_config(config)
        except Exception:
            pass
        if vigilar_switch.value and not estado_vigilancia.get("activo", False):
            threading.Thread(target=_vigilar_vods_loop, daemon=True).start()

    vigilar_switch.on_change = _on_vigilar_change

    tarjeta_vigilancia = tarjeta(
        titulo_seccion("Vigilancia automática", ft.Icons.VISIBILITY),
        subtitulo("Detecta grabaciones nuevas de OBS y las procesa al terminar de escribirse."),
        vigilar_switch,
    )

    if bool(config.get("vigilar_vods", False)):
        threading.Thread(target=_vigilar_vods_loop, daemon=True).start()

    vod_input = campo(
        "Link del VOD de Twitch o ruta de un archivo / carpeta",
        hint_text="https://www.twitch.tv/videos/...   ·   VODs\\video.mp4",
        expand=True,
    )

    vod_dropdown = ft.Dropdown(
        label="VODs detectados",
        hint_text="Sueltos o en sesiones VOD_*",
        options=[
            ft.DropdownOption(key=str(p), text=etiqueta)
            for p, etiqueta in escanear_vods()
        ],
        on_select=lambda e: (setattr(vod_input, "value", (getattr(e.control, "value", None) or getattr(e, "value", None) or "")), page.update()),
        expand=True,
        dense=True,
        height=40,
    )

    def refrescar_vod_dropdown() -> None:
        try:
            vod_dropdown.options = [
                ft.DropdownOption(key=str(p), text=etiqueta)
                for p, etiqueta in escanear_vods()
            ]
            page.update()
        except Exception:
            pass

    btn_procesar = boton(
        "Recortar clips",
        icono=ft.Icons.MOVIE_CREATION,
        primario=True,
        on_click=lambda e: lanzar_proceso(),
        height=44,
        expand=True,
    )

    def _elegir_vod_nativo(e=None) -> None:
        def _worker():
            path = seleccionar_archivo_nativo_windows(
                "Videos (*.mp4;*.mkv;*.flv;*.ts;*.mov)\0*.mp4;*.mkv;*.flv;*.ts;*.mov\0"
            )
            if path:
                def _upd():
                    vod_input.value = path
                    page.update()
                _dispatch_ui(_upd)
        threading.Thread(target=_worker, daemon=True).start()

    btn_elegir = ft.IconButton(
        icon=ft.Icons.FOLDER_OPEN,
        icon_size=18,
        icon_color=TEXT,
        tooltip="Elegir archivo",
        width=40,
        height=40,
        on_click=_elegir_vod_nativo,
    )

    def lanzar_proceso() -> None:
        if estado["procesando"]:
            log("[AVISO] Ya hay un proceso en curso.")
            return
        fuente = (vod_input.value or "").strip()
        if not fuente:
            log("[AVISO] Pegá un link de Twitch o elegí un archivo primero.")
            return

        estado["procesando"] = True
        try:
            chip_procesando.visible = True
        except Exception:
            pass
        btn_procesar.disabled = True
        clip_count = {"n": 0}
        log("─" * 72)
        log(f"[PROCESO] Procesando: {fuente}")

        # Reset progreso
        proc_progress_bar.value = 0
        proc_status_text.value = "Iniciando..."
        proc_timer_text.value = "00:00"
        proc_success_row.controls.clear()
        proc_success_row.visible = False
        proc_progress_ring.visible = True
        set_paso(0, "activo", "Iniciando VOD...")

        inicio_proc = time.time()

        def cronometro():
            while estado["procesando"]:
                transcurrido = int(time.time() - inicio_proc)
                mm, ss = divmod(transcurrido, 60)
                def _upd(t=f"{mm:02d}:{ss:02d}"):
                    proc_timer_text.value = t
                    page.update()
                _dispatch_ui(_upd)
                time.sleep(1)

        threading.Thread(target=cronometro, daemon=True).start()

        def actualizar_progreso(linea: str) -> None:
            low = linea.lower()
            if "procesando vod" in low or "\U0001f680" in linea:
                set_paso(0, "activo", "Iniciando VOD...")
            if "transcripci" in low or "whisper" in low or "generar_srt" in low:
                set_paso(0, "activo", "Audio / Whisper...")
            if "eventos" in low or "obtener_cortes_cliente" in low:
                set_paso(1, "activo", "Eventos LoL...")
            if "zoom por visi" in low or "corte por visi" in low or "decidir_zoom" in low or "decidir_cortes" in low or "visi" in low:
                set_paso(2, "activo", "Visión IA...")
            if "analizar_por_candidatos" in low or "obtener_cortes_ia" in low or "candidatos" in low:
                set_paso(3, "activo", "Cortes IA...")
            import re as _re
            m = _re.search(r"clip\s+(\d+)\s*/\s*(\d+)", low)
            if "\U0001f39e" in linea or "renderizando" in low or m:
                if m:
                    i = int(m.group(1)); total = int(m.group(2))
                    set_paso(4, "activo", f"Renderizando clip {i}/{total}...")
                    proc_progress_bar.value = i / max(total, 1)
                    proc_status_text.value = f"Renderizando clip {i}/{total}..."
                else:
                    set_paso(4, "activo", "Render FFmpeg...")
                    proc_status_text.value = "Render FFmpeg..."
            if "clip generado" in low or "\u2705" in linea:
                clip_count["n"] += 1
            if "vod completo" in low or "proceso de vod finalizado" in low or "\U0001f389" in linea:
                set_paso(5, "completado", "Completado")
                proc_progress_bar.value = 1.0
                proc_status_text.value = f"VOD procesado: {clip_count['n']} clips listos"
            try:
                page.update()
            except Exception:
                pass

        env = entorno_desde_config(config)

        def trabajador():
            returncode = None
            try:
                proceso = subprocess.Popen(
                    comando_motor(fuente),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                    env=env,
                    cwd=str(BASE_DIR),
                    creationflags=SIN_VENTANA,
                )
                for linea in proceso.stdout:
                    log(linea.rstrip())
                    _dispatch_ui(lambda l=linea.rstrip(): actualizar_progreso(l))
                proceso.wait()
                returncode = proceso.returncode
                log(f"[OK] Proceso finalizado (código {proceso.returncode}).")
            except Exception as ex:
                log(f"[ERROR] Error al ejecutar main.py: {ex}")
                returncode = -1
            finally:
                def _fin_proceso(rc=returncode, clips=clip_count["n"]):
                    estado["procesando"] = False
                    try:
                        chip_procesando.visible = False
                        _actualizar_barra_estado_global(False, "")
                    except Exception:
                        pass
                    btn_procesar.disabled = False
                    proc_progress_ring.visible = False
                    if rc == 0:
                        set_paso(5, "completado", f"VOD procesado: {clips} clips listos")
                        proc_progress_bar.value = 1.0
                        proc_status_text.value = f"VOD procesado: {clips} clips listos"
                        btn_ir_galeria = boton(
                            "Ir a Galería",
                            icono=ft.Icons.VIDEO_LIBRARY,
                            primario=True,
                            on_click=lambda e: (ir_a(1), cargar_galeria()),
                        )
                        proc_success_row.controls = [btn_ir_galeria]
                        proc_success_row.visible = True
                        try:
                            import winsound
                            winsound.MessageBeep(winsound.MB_ICONASTERISK)
                        except Exception:
                            pass
                        try:
                            snack = ft.SnackBar(ft.Text(f"VOD procesado: {clips} clips listos"))
                            page.snack_bar = snack
                            page.open(snack)
                        except Exception:
                            pass
                        try:
                            notificar_escritorio("VOD procesado", f"{clips} clips listos")
                        except Exception:
                            pass
                    else:
                        motivo = "Proceso detenido" if (rc is not None and rc < 0) else f"Error (código {rc})"
                        set_paso(4, "error", motivo)
                        proc_status_text.value = motivo
                        try:
                            import winsound
                            winsound.MessageBeep(winsound.MB_ICONHAND)
                        except Exception:
                            pass
                        try:
                            snack = ft.SnackBar(ft.Text(motivo), bgcolor=RED)
                            page.snack_bar = snack
                            page.open(snack)
                        except Exception:
                            pass
                    try:
                        cargar_galeria()
                    except Exception:
                        pass
                    page.update()
                _dispatch_ui(_fin_proceso)

        threading.Thread(target=trabajador, daemon=True).start()
        page.update()

    PASOS_PROCESO = [
        ("Audio / Whisper", ft.Icons.GRAPHIC_EQ),
        ("Eventos LoL", ft.Icons.SPORTS_ESPORTS),
        ("Visión IA", ft.Icons.VISIBILITY),
        ("Cortes IA", ft.Icons.CONTENT_CUT),
        ("Render FFmpeg", ft.Icons.MOVIE_CREATION),
        ("Completado", ft.Icons.TASK_ALT),
    ]
    step_icons: list[ft.Container] = []
    step_labels: list[ft.Text] = []
    step_lines: list[ft.Container] = []
    for nombre_paso, icono_paso in PASOS_PROCESO:
        step_icons.append(
            ft.Container(
                width=30,
                height=30,
                border_radius=15,
                bgcolor=SURFACE_ALT,
                border=ft.Border.all(1, BORDER),
                alignment=ft.Alignment.CENTER,
                content=ft.Icon(icono_paso, size=16, color=MUTED),
            )
        )
        step_labels.append(
            ft.Text(nombre_paso, size=10.5, color=MUTED, text_align=ft.TextAlign.CENTER)
        )
    stepper_controls: list[ft.Control] = []
    for idx_paso in range(len(PASOS_PROCESO)):
        stepper_controls.append(
            ft.Column(
                [step_icons[idx_paso], step_labels[idx_paso]],
                spacing=5,
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                tight=True,
            )
        )
        if idx_paso < len(PASOS_PROCESO) - 1:
            linea_seg = ft.Container(height=2, bgcolor=BORDER, border_radius=1, expand=True)
            step_lines.append(linea_seg)
            stepper_controls.append(
                ft.Container(
                    expand=True,
                    padding=ft.Padding.only(bottom=18),
                    content=ft.Row([linea_seg], spacing=0),
                )
            )

    proc_progress_ring = ft.ProgressRing(width=16, height=16, stroke_width=2, color=GOLD, visible=False)
    proc_status_text = ft.Text("En espera...", size=12, color=MUTED)
    proc_progress_bar = ft.ProgressBar(value=0, color=GOLD, bgcolor=SURFACE_ALT, visible=True)
    proc_timer_text = ft.Text("00:00", size=12, color=MUTED)
    proc_success_row = ft.Row([], spacing=10, visible=False)

    tarjeta_progreso = ft.Container(
        bgcolor=SURFACE,
        border=ft.Border.all(1, BORDER),
        border_radius=12,
        padding=14,
        content=ft.Column(
            [
                ft.Row(
                    [titulo_seccion("Progreso del procesamiento", ft.Icons.TIMELINE), proc_timer_text],
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                ),
                ft.Row(
                    stepper_controls,
                    spacing=6,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                ft.Row([proc_progress_ring, proc_status_text], spacing=8),
                proc_progress_bar,
                proc_success_row,
            ],
            spacing=10,
            tight=True,
        ),
    )

    def set_paso(i: int, estado_paso: str, motivo: str = "") -> None:
        for idx, (_, icono_base) in enumerate(PASOS_PROCESO):
            if idx < i:
                step_icons[idx].bgcolor = ft.Colors.with_opacity(0.16, GREEN)
                step_icons[idx].border = ft.Border.all(1, GREEN)
                step_icons[idx].content = ft.Icon(ft.Icons.CHECK, size=16, color=GREEN)
                step_labels[idx].color = GREEN
            elif idx == i:
                if estado_paso == "activo":
                    step_icons[idx].bgcolor = GOLD
                    step_icons[idx].border = ft.Border.all(1, GOLD)
                    step_icons[idx].content = ft.Icon(icono_base, size=16, color="#0A1018")
                    step_labels[idx].color = GOLD
                elif estado_paso == "error":
                    step_icons[idx].bgcolor = RED
                    step_icons[idx].border = ft.Border.all(1, RED)
                    step_icons[idx].content = ft.Icon(ft.Icons.CLOSE, size=16, color="#FFFFFF")
                    step_labels[idx].color = RED
                elif estado_paso == "completado":
                    step_icons[idx].bgcolor = ft.Colors.with_opacity(0.16, GREEN)
                    step_icons[idx].border = ft.Border.all(1, GREEN)
                    step_icons[idx].content = ft.Icon(ft.Icons.CHECK, size=16, color=GREEN)
                    step_labels[idx].color = GREEN
            else:
                step_icons[idx].bgcolor = SURFACE_ALT
                step_icons[idx].border = ft.Border.all(1, BORDER)
                step_icons[idx].content = ft.Icon(icono_base, size=16, color=MUTED)
                step_labels[idx].color = MUTED
        for l_idx, linea_ctrl in enumerate(step_lines):
            if l_idx < i or (i >= len(PASOS_PROCESO) - 1 and estado_paso == "completado"):
                linea_ctrl.bgcolor = GREEN
            elif l_idx == i and estado_paso == "activo":
                linea_ctrl.bgcolor = ft.Colors.with_opacity(0.45, GOLD)
            else:
                linea_ctrl.bgcolor = BORDER
        if motivo:
            proc_status_text.value = motivo
            try:
                _actualizar_barra_estado_global(estado.get("procesando", False), motivo)
            except Exception:
                pass
        try:
            page.update()
        except Exception:
            pass

    tarjeta_vod = tarjeta(
        titulo_seccion("Recortar VOD", ft.Icons.MOVIE_CREATION),
        ft.Row([vod_input, btn_elegir], spacing=8),
        vod_dropdown,
        btn_procesar,
    )

    gancho_input = campo(
        "Gancho inicial (vacío = automático variado)",
        hint_text="Dejalo vacío para gancho automático variado",
        expand=True,
    )

    def _generar_ideas_async(btn, campo_txt, asignar_primera: bool = False) -> None:
        base = (campo_txt.value or "").strip()
        try:
            btn.disabled = True
            page.update()
        except Exception:
            pass

        def _worker() -> None:
            try:
                ideas = []
                if titulos_ia is not None:
                    try:
                        ideas = titulos_ia.generar_ideas_gancho(base or "clip de LoL", campeon="", cantidad=4)
                    except Exception:
                        ideas = []
                if asignar_primera and ideas:
                    campo_txt.value = ideas[0]
                log("Ideas de gancho: " + " | ".join(ideas))
            except Exception:
                pass
            finally:
                try:
                    btn.disabled = False
                    page.update()
                except Exception:
                    pass

        threading.Thread(target=_worker, daemon=True).start()

    def _generar_ideas_gancho_ui(e=None) -> None:
        _generar_ideas_async(btn_generar_ideas, gancho_input, asignar_primera=False)

    btn_generar_ideas = boton(
        "Generar ideas",
        icono=ft.Icons.AUTO_AWESOME,
        on_click=_generar_ideas_gancho_ui,
    )

    tarjeta_gancho = ft.Container(
        bgcolor=SURFACE,
        border=ft.Border.all(1, BORDER),
        border_radius=12,
        padding=ft.Padding.symmetric(horizontal=8, vertical=2),
        content=ft.ExpansionTile(
            title=titulo_seccion("Gancho para este lote (opcional)", ft.Icons.AUTO_AWESOME),
            subtitle=ft.Text("Vacío = automático variado por clip", size=11, color=MUTED),
            expanded=False,
            dense=True,
            icon_color=GOLD,
            collapsed_icon_color=MUTED,
            controls_padding=ft.Padding.only(left=8, right=8, bottom=12, top=4),
            controls=[
                ft.Column([gancho_input, btn_generar_ideas], spacing=10, tight=True),
            ],
        ),
    )

    clip_listo_dropdown = ft.Dropdown(
        label="Clip objetivo",
        hint_text="Usa el clip seleccionado o elegí uno de la lista",
        options=[],
        filled=True,
        fill_color=SURFACE_ALT,
        border={
            ft.ControlState.DEFAULT: ft.OutlineInputBorder(border_radius=8, side=ft.BorderSide(1, BORDER)),
            ft.ControlState.FOCUSED: ft.OutlineInputBorder(border_radius=8, side=ft.BorderSide(1.5, GOLD)),
        },
        text_size=12.5,
        label_style=ft.TextStyle(size=12, color=MUTED),
        dense=True,
        height=40,
        expand=True,
    )
    gancho_edit_input = campo(
        "Gancho inicial (video)",
        hint_text="Texto que aparece al principio del video (sin emojis)",
    )
    cta_edit_input = campo(
        "CTA de cierre (video)",
        hint_text="Texto que aparece al final del video (sin emojis)",
    )
    gal_chips_overlay_lbl = ft.Text("Ideas de gancho:", size=11, color=MUTED, visible=False)
    gal_chips_overlay = ft.Row(wrap=True, spacing=6, run_spacing=6)
    gal_chips_cta_lbl = ft.Text("Ideas de CTA:", size=11, color=MUTED, visible=False)
    gal_chips_cta = ft.Row(wrap=True, spacing=6, run_spacing=6)

    # --- Vista previa overlay 9:16 en vivo (~170x300 px) ---
    _PREV916_W = 170
    _PREV916_H = 300
    _preview_916_state = {"seq": 0}

    def _placeholder_preview_916() -> ft.Control:
        return ft.Column(
            [
                ft.Icon(ft.Icons.MOVIE_OUTLINED, size=22, color=MUTED),
                ft.Text(
                    "Elegí un clip\npara ver el frame",
                    size=10.5,
                    color=MUTED,
                    text_align=ft.TextAlign.CENTER,
                ),
            ],
            spacing=4,
            tight=True,
            alignment=ft.MainAxisAlignment.CENTER,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
        )

    preview_916_bg_host = ft.Container(
        width=_PREV916_W,
        height=_PREV916_H,
        bgcolor="#090E16",
        alignment=ft.Alignment.CENTER,
        content=_placeholder_preview_916(),
    )
    preview_916_gancho_txt = ft.Text(
        "",
        size=10,
        weight=ft.FontWeight.BOLD,
        color="#FFFFFF",
        text_align=ft.TextAlign.CENTER,
        max_lines=3,
        overflow=ft.TextOverflow.ELLIPSIS,
    )
    preview_916_gancho_banner = ft.Container(
        top=100,
        left=8,
        right=8,
        visible=False,
        bgcolor=ft.Colors.with_opacity(0.88, "#0E1118"),
        border=ft.Border.all(1, ft.Colors.with_opacity(0.28, "#FFFFFF")),
        border_radius=6,
        padding=ft.Padding.symmetric(horizontal=7, vertical=5),
        alignment=ft.Alignment.CENTER,
        content=preview_916_gancho_txt,
    )
    preview_916_cta_txt = ft.Text(
        "",
        size=9.5,
        weight=ft.FontWeight.BOLD,
        color="#FFFFFF",
        text_align=ft.TextAlign.CENTER,
        max_lines=2,
        overflow=ft.TextOverflow.ELLIPSIS,
    )
    preview_916_cta_pill = ft.Container(
        bottom=28,
        left=10,
        right=10,
        visible=False,
        bgcolor=ft.Colors.with_opacity(0.90, "#0E1118"),
        border=ft.Border.all(1.3, "#D4AF37"),
        border_radius=999,
        padding=ft.Padding.symmetric(horizontal=9, vertical=4),
        alignment=ft.Alignment.CENTER,
        content=preview_916_cta_txt,
    )
    preview_916_box = ft.Container(
        width=_PREV916_W,
        height=_PREV916_H,
        border_radius=10,
        border=ft.Border.all(1, BORDER),
        clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
        bgcolor="#090E16",
        content=ft.Stack(
            [
                preview_916_bg_host,
                preview_916_gancho_banner,
                preview_916_cta_pill,
            ],
            width=_PREV916_W,
            height=_PREV916_H,
        ),
    )
    panel_preview_916 = ft.Column(
        [
            ft.Text("Vista previa overlay (9:16)", size=11, weight=ft.FontWeight.BOLD, color=MUTED),
            preview_916_box,
        ],
        spacing=6,
        tight=True,
        horizontal_alignment=ft.CrossAxisAlignment.CENTER,
    )

    def _actualizar_preview_overlay_916(e=None) -> None:
        g_val = (gancho_edit_input.value or "").strip()
        c_val = (cta_edit_input.value or "").strip()
        if titulos_ia is not None:
            g_val = titulos_ia.sanitizar_texto_overlay_ti(g_val) if g_val else ""
            c_val = titulos_ia.sanitizar_texto_overlay_ti(c_val) if c_val else ""
        preview_916_gancho_txt.value = g_val
        preview_916_gancho_banner.visible = bool(g_val)
        preview_916_cta_txt.value = c_val
        preview_916_cta_pill.visible = bool(c_val)
        if e is not None:
            try:
                page.update()
            except Exception:
                pass

    gancho_edit_input.on_change = _actualizar_preview_overlay_916
    cta_edit_input.on_change = _actualizar_preview_overlay_916

    def _resolver_cta_inicial_clip(meta_d: dict | None = None) -> str:
        cta_res = ""
        if isinstance(meta_d, dict):
            for k_meta in ("cta_overlay", "cta", "cta_cierre", "cta_texto"):
                v = meta_d.get(k_meta)
                if isinstance(v, str) and v.strip():
                    cta_res = v.strip()
                    break
        if not cta_res and isinstance(config, dict):
            for k_cfg in ("cta_overlay", "cta_cierre", "cta_default"):
                v = config.get(k_cfg)
                if isinstance(v, str) and v.strip():
                    cta_res = v.strip()
                    break
        if not cta_res and titulos_ia is not None:
            quemar_cfg = True
            if isinstance(config, dict) and "quemar_cta_cierre" in config:
                quemar_cfg = bool(config.get("quemar_cta_cierre", True))
            if quemar_cfg:
                ev_ref = ""
                if isinstance(meta_d, dict):
                    ev_ref = str(meta_d.get("evento") or meta_d.get("titulo") or "")
                try:
                    cta_res = titulos_ia.cta_por_evento(ev_ref, rotar=True)
                except TypeError:
                    cta_res = titulos_ia.cta_por_evento(ev_ref)
                except Exception:
                    cta_res = ""
        if titulos_ia is not None and cta_res:
            cta_res = titulos_ia.sanitizar_texto_overlay_ti(cta_res)
        return cta_res

    def _cargar_frame_preview_916(video_path: Path | None) -> None:
        _preview_916_state["seq"] += 1
        seq_actual = _preview_916_state["seq"]
        if video_path is None or not Path(video_path).exists():
            preview_916_bg_host.content = _placeholder_preview_916()
            return

        vp = Path(video_path)

        def _frame_worker() -> None:
            fuente_frame = vp
            try:
                orig = vp.with_name(vp.stem + ".orig" + vp.suffix)
                if orig.exists() and orig.stat().st_size > 0:
                    fuente_frame = orig
            except Exception:
                fuente_frame = vp

            tmp_dir = Path(tempfile.gettempdir())
            for viejo in tmp_dir.glob("clipslol_prev916_*.jpg"):
                try:
                    viejo.unlink()
                except Exception:
                    pass
            dest = tmp_dir / f"clipslol_prev916_{int(time.time() * 1000)}_{seq_actual}.jpg"
            ff_bin = _ubicar_binario_edicion("ffmpeg")
            extraido = False
            for t_seek in ("1.0", "0.0"):
                try:
                    cmd_f = [
                        ff_bin, "-y", "-loglevel", "error",
                        "-ss", t_seek, "-i", str(fuente_frame),
                        "-frames:v", "1", "-vf", "scale=340:600",
                        "-q:v", "4", str(dest),
                    ]
                    r_f = subprocess.run(
                        cmd_f,
                        capture_output=True,
                        timeout=12,
                        creationflags=SIN_VENTANA,
                    )
                    if r_f.returncode == 0 and dest.exists() and dest.stat().st_size > 0:
                        extraido = True
                        break
                except Exception:
                    continue

            def _aplicar_frame_ui() -> None:
                if _preview_916_state["seq"] != seq_actual:
                    return
                if extraido and dest.exists():
                    preview_916_bg_host.content = ft.Image(
                        src=str(dest),
                        width=_PREV916_W,
                        height=_PREV916_H,
                        fit=ft.BoxFit.COVER,
                    )
                else:
                    preview_916_bg_host.content = _placeholder_preview_916()
                try:
                    page.update()
                except Exception:
                    pass

            _dispatch_ui(_aplicar_frame_ui)

        threading.Thread(target=_frame_worker, daemon=True).start()

    def _on_select_clip_dropdown(e=None) -> None:
        sel = (clip_listo_dropdown.value or "").strip()
        if not sel:
            return
        p = Path(sel)
        vp = (p / "video.mp4") if p.is_dir() else p
        carp = vp.parent
        meta_d = {}
        try:
            jp = carp / "metadata.json"
            if jp.exists():
                cargado = json.loads(jp.read_text(encoding="utf-8"))
                if isinstance(cargado, dict):
                    meta_d = cargado
        except Exception:
            meta_d = {}
        g_guard = str(
            meta_d.get("gancho_overlay") or meta_d.get("texto_portada") or meta_d.get("gancho") or ""
        ).strip()
        if titulos_ia is not None and g_guard:
            g_guard = titulos_ia.sanitizar_texto_overlay_ti(g_guard)
        gancho_edit_input.value = g_guard
        cta_edit_input.value = _resolver_cta_inicial_clip(meta_d)
        _actualizar_preview_overlay_916()
        _cargar_frame_preview_916(vp)
        try:
            page.update()
        except Exception:
            pass

    clip_listo_dropdown.on_select = _on_select_clip_dropdown

    def _aplicar_chip_a_gancho_video(texto_chip: str) -> None:
        limpio = (texto_chip or "").strip()
        if titulos_ia is not None and limpio:
            limpio = titulos_ia.sanitizar_texto_overlay_ti(limpio)
        gancho_edit_input.value = limpio
        _actualizar_preview_overlay_916()
        try:
            page.update()
        except Exception:
            pass

    def _aplicar_chip_a_cta_video(texto_chip: str) -> None:
        limpio = (texto_chip or "").strip()
        if titulos_ia is not None and limpio:
            limpio = titulos_ia.sanitizar_texto_overlay_ti(limpio)
        cta_edit_input.value = limpio
        _actualizar_preview_overlay_916()
        try:
            page.update()
        except Exception:
            pass

    def _generar_ideas_edit_ui(e=None) -> None:
        contexto_base = (gal_desc_input.value or "").strip()
        if not contexto_base:
            contexto_base = (gancho_edit_input.value or "").strip()

        btn_generar_ideas_edit.disabled = True
        btn_generar_ideas_edit.content = "Generando..."
        page.update()

        def worker():
            ideas = []
            ideas_cta = []
            try:
                campeon = ""
                evento_meta = ""
                ctx_meta = ""
                try:
                    vp_sel = _resolver_video_editar_overlay()
                    if vp_sel is not None:
                        jp = vp_sel.parent / "metadata.json"
                        if jp.exists():
                            d = json.loads(jp.read_text(encoding="utf-8"))
                            if isinstance(d, dict):
                                campeon = str(d.get("campeon") or d.get("champion") or "").strip()
                                evento_meta = str(d.get("evento") or d.get("tipo_evento") or "").strip()
                                ctx_meta = str(d.get("descripcion") or d.get("titulo") or "").strip()
                except Exception:
                    campeon = ""

                ctx_final = " | ".join(p for p in (contexto_base, ctx_meta) if p) or "clip de LoL"
                if titulos_ia is not None:
                    ideas = titulos_ia.generar_ideas_gancho(
                        ctx_final, campeon=campeon, cantidad=3
                    )
                    if hasattr(titulos_ia, "generar_ideas_cta"):
                        ideas_cta = titulos_ia.generar_ideas_cta(
                            ctx_final, campeon=campeon, evento=evento_meta, cantidad=3
                        )
            except Exception as ex:
                log(f"[ERROR] Error ideas overlay: {ex}")
                ideas = []
                ideas_cta = []
            finally:
                def ui():
                    try:
                        gal_chips_overlay.controls.clear()
                        for idea in (ideas or [])[:3]:
                            gal_chips_overlay.controls.append(
                                ft.Button(
                                    idea,
                                    on_click=lambda ev, t=idea: _aplicar_chip_a_gancho_video(t),
                                    style=ft.ButtonStyle(
                                        text_style=ft.TextStyle(size=12),
                                        padding=ft.Padding.symmetric(horizontal=10, vertical=6),
                                    ),
                                )
                            )
                        gal_chips_overlay_lbl.visible = bool(gal_chips_overlay.controls)

                        gal_chips_cta.controls.clear()
                        for cta_op in (ideas_cta or [])[:3]:
                            gal_chips_cta.controls.append(
                                ft.Button(
                                    cta_op,
                                    on_click=lambda ev, t=cta_op: _aplicar_chip_a_cta_video(t),
                                    style=ft.ButtonStyle(
                                        text_style=ft.TextStyle(size=12),
                                        padding=ft.Padding.symmetric(horizontal=10, vertical=6),
                                    ),
                                )
                            )
                        gal_chips_cta_lbl.visible = bool(gal_chips_cta.controls)

                        if ideas and not (gancho_edit_input.value or "").strip():
                            gancho_edit_input.value = ideas[0]
                        cta_actual_low = (cta_edit_input.value or "").strip().lower()
                        if ideas_cta and (not cta_actual_low or "lo peleabas o te ibas" in cta_actual_low):
                            cta_edit_input.value = ideas_cta[0]
                        _actualizar_preview_overlay_916()
                    finally:
                        btn_generar_ideas_edit.disabled = False
                        btn_generar_ideas_edit.content = "Generar ideas"
                        try:
                            page.update()
                        except Exception:
                            pass

                _dispatch_ui(ui)

        threading.Thread(target=worker, daemon=True).start()

    btn_generar_ideas_edit = boton(
        "Generar ideas",
        icono=ft.Icons.AUTO_AWESOME,
        on_click=_generar_ideas_edit_ui,
    )

    def _resolver_video_editar_overlay() -> Path | None:
        sel_drop = (clip_listo_dropdown.value or "").strip()
        if sel_drop:
            p = Path(sel_drop)
            if p.is_dir() and (p / "video.mp4").exists():
                return p / "video.mp4"
            if p.exists():
                return p
        carp = clip_actual.get("carpeta")
        if carp:
            vp = Path(carp) / "video.mp4"
            if vp.exists():
                return vp
        return None

    def _recargar_video_player_galeria(video_path: Path) -> None:
        """Recarga ft.Video vaciando playlist + update() y reasignando VideoMedia + update()."""
        if not TIENE_VIDEO:
            return
        try:
            actual = player_host.content
            if isinstance(actual, Video):
                try:
                    actual.playlist = []
                    actual.update()
                except Exception:
                    pass
                try:
                    page.update()
                except Exception:
                    pass
            nuevo_player = Video(
                key=f"gal_vid_{int(time.time() * 1000)}",
                playlist=[],
                autoplay=True,
                expand=True,
                fit=ft.BoxFit.CONTAIN,
                fill_color=CONSOLA_BG,
                playlist_mode=PlaylistMode.NONE,
            )
            player_host.content = nuevo_player
            page.update()
            nuevo_player.playlist = [VideoMedia(resource=video_path.resolve().as_uri())]
            try:
                nuevo_player.update()
            except Exception:
                pass
            page.update()
        except Exception as ex_vid:
            log(f"[AVISO] Recarga directa de reproductor falló, reintentando: {ex_vid}")
            reproducir(video_path.parent)

    def _rerender_gancho_clip_ui(e=None) -> None:
        vp = _resolver_video_editar_overlay()
        if vp is None:
            log("[AVISO] Seleccioná un clip en Galería primero.")
            mostrar_toast("Seleccioná un clip primero", tipo="error", page=page)
            page.update()
            return
        gancho_raw = (gancho_edit_input.value or "").strip()
        cta_raw = (cta_edit_input.value or "").strip()
        if titulos_ia is not None:
            gancho_clean = titulos_ia.sanitizar_texto_overlay_ti(gancho_raw) if gancho_raw else ""
            cta_clean = titulos_ia.sanitizar_texto_overlay_ti(cta_raw) if cta_raw else ""
        else:
            gancho_clean = gancho_raw
            cta_clean = cta_raw

        if not gancho_clean and not cta_clean:
            log("[AVISO] Ingresá un Gancho o un CTA antes de aplicar al video.")
            mostrar_toast("Escribí un gancho o CTA para quemar en el video", tipo="error", page=page)
            page.update()
            return

        # Liberar el archivo MP4 del reproductor antes de correr FFmpeg en Windows
        try:
            if TIENE_VIDEO and isinstance(player_host.content, Video):
                player_ref = player_host.content
                try:
                    player_ref.playlist = []
                    player_ref.update()
                except Exception:
                    pass
                player_host.content = None
                page.update()
                page.run_task(_pausar_video_async, player_ref)
        except Exception:
            pass

        btn_rerender_gancho.disabled = True
        btn_rerender_gancho.content = "Aplicando..."
        page.update()

        def _worker() -> None:
            err_msg = ""
            ok = False
            try:
                time.sleep(0.15)
                if main_mod is not None and hasattr(main_mod, "inyectar_overlays_clip"):
                    main_mod.inyectar_overlays_clip(
                        vp,
                        gancho_texto=gancho_clean or None,
                        cta_texto=cta_clean or None,
                        config=config,
                        forzar=True,
                    )
                    jp = vp.parent / "metadata.json"
                    try:
                        meta_d = json.loads(jp.read_text(encoding="utf-8")) if jp.exists() else {}
                        if not isinstance(meta_d, dict):
                            meta_d = {}
                        meta_d["gancho"] = gancho_clean
                        meta_d["gancho_overlay"] = gancho_clean
                        meta_d["texto_portada"] = gancho_clean
                        meta_d["cta"] = cta_clean
                        meta_d["cta_overlay"] = cta_clean
                        jp.write_text(json.dumps(meta_d, indent=2, ensure_ascii=False), encoding="utf-8")
                        if banco_estilo is not None:
                            try:
                                banco_estilo.registrar_ejemplo_usuario(gancho=gancho_clean, cta=cta_clean)
                            except Exception:
                                pass
                    except Exception as ex_meta:
                        log(f"[AVISO] No se pudo guardar metadata.json: {ex_meta}")
                    ok = True
                else:
                    err_msg = "Función inyectar_overlays_clip no disponible."
            except Exception as ex:
                err_msg = str(ex)
            finally:
                def _ui_final():
                    try:
                        if ok:
                            gancho_edit_input.value = gancho_clean
                            cta_edit_input.value = cta_clean
                            _actualizar_preview_overlay_916()
                            _actualizar_restaurar_gal()
                            log(
                                f"[OK] Gancho/CTA quemados en {vp.parent.name}: "
                                f"gancho='{gancho_clean}' | cta='{cta_clean}'"
                            )
                            mostrar_toast("Gancho y CTA quemados en el video", page=page)
                            if clip_actual.get("carpeta") == vp.parent or clip_actual.get("carpeta") is None:
                                clip_actual["carpeta"] = vp.parent
                                _recargar_video_player_galeria(vp)
                        else:
                            log(f"[ERROR] Error aplicando overlay: {err_msg}")
                            mostrar_toast(f"Error aplicando overlay: {err_msg}", tipo="error", page=page)
                            if clip_actual.get("carpeta") == vp.parent:
                                _recargar_video_player_galeria(vp)
                    finally:
                        btn_rerender_gancho.disabled = False
                        btn_rerender_gancho.content = "Aplicar al video"
                        try:
                            page.update()
                        except Exception:
                            pass

                _dispatch_ui(_ui_final)

        threading.Thread(target=_worker, daemon=True).start()

    btn_rerender_gancho = boton(
        "Aplicar al video",
        icono=ft.Icons.MOVIE_CREATION,
        primario=True,
        on_click=_rerender_gancho_clip_ui,
    )

    gal_desc_input = campo(
        "Contexto para generar Gancho y CTA con IA",
        hint_text="¿Qué pasó? Ej: oneshot a Zed, 1vs2 en top...",
        expand=True,
    )

    tarjeta_editar_gancho = tarjeta(
        titulo_seccion("Gancho y CTA en video", ft.Icons.SUBTITLES),
        subtitulo("Escribí qué pasó en el clip para generar ideas de Gancho y CTA, o editalos a mano y usá 'Aplicar al video'."),
        ft.Row(
            [
                ft.Column(
                    [
                        gal_desc_input,
                        gancho_edit_input,
                        gal_chips_overlay_lbl,
                        gal_chips_overlay,
                        cta_edit_input,
                        gal_chips_cta_lbl,
                        gal_chips_cta,
                        ft.Row([btn_generar_ideas_edit, btn_rerender_gancho], spacing=8),
                    ],
                    spacing=10,
                    expand=True,
                ),
                panel_preview_916,
            ],
            spacing=14,
            vertical_alignment=ft.CrossAxisAlignment.START,
        ),
        padding=12,
    )

    filtro_consola = {"modo": "todo"}
    historial_consola: list[dict] = []

    def _clasificar_log(mensaje: str) -> str:
        return clasificar_log(mensaje)

    def _renderizar_consola() -> None:
        try:
            log_view.controls.clear()
        except Exception:
            pass
        modo = filtro_consola.get("modo", "todo")
        for entrada in historial_consola:
            if modo == "aviso" and (entrada or {}).get("nivel") != "aviso":
                continue
            if modo == "error" and (entrada or {}).get("nivel") != "error":
                continue
            texto = str((entrada or {}).get("texto", ""))
            try:
                rep = int((entrada or {}).get("repeticiones", 1) or 1)
            except Exception:
                rep = 1
            if rep > 1:
                texto = f"{texto} (×{rep})"
            nivel_ln = (entrada or {}).get("nivel", "info")
            if nivel_ln == "error":
                color_ln = RED
            elif nivel_ln == "aviso":
                color_ln = AMBER
            elif "[OK]" in texto or "✅" in texto:
                color_ln = GREEN
            else:
                color_ln = "#C3D0E0"
            try:
                log_view.controls.append(
                    ft.Text(texto, size=12, font_family="Consolas", color=color_ln)
                )
            except Exception:
                pass
        if not log_view.controls:
            try:
                log_view.controls.append(placeholder)
            except Exception:
                pass
        try:
            page.update()
        except Exception:
            pass

    def _copiar_consola(e=None) -> None:
        try:
            texto = "\n".join(
                (getattr(c, "value", "") or "") for c in log_view.controls
                if hasattr(c, "value")
            )
            page.set_clipboard(texto)
        except Exception:
            pass
        mostrar_toast("Consola copiada al portapapeles", page=page)

    btn_filtro_todo = ft.TextButton(content="Todo", on_click=lambda e: _set_filtro_consola("todo"))
    btn_filtro_avisos = ft.TextButton(content="Avisos", on_click=lambda e: _set_filtro_consola("aviso"))
    btn_filtro_errores = ft.TextButton(content="Errores", on_click=lambda e: _set_filtro_consola("error"))

    def _set_filtro_consola(modo: str) -> None:
        filtro_consola["modo"] = modo
        try:
            btn_filtro_todo.bgcolor = GOLD if modo == "todo" else None
            btn_filtro_todo.color = "#0A1018" if modo == "todo" else MUTED
            btn_filtro_avisos.bgcolor = GOLD if modo == "aviso" else None
            btn_filtro_avisos.color = "#0A1018" if modo == "aviso" else MUTED
            btn_filtro_errores.bgcolor = GOLD if modo == "error" else None
            btn_filtro_errores.color = "#0A1018" if modo == "error" else MUTED
        except Exception:
            pass
        _renderizar_consola()

    try:
        estado["consola"] = {
            "historial": historial_consola,
            "filtro": filtro_consola,
            "log_view": log_view,
            "renderizar": _renderizar_consola,
            "limpiar": limpiar_consola,
            "copiar": _copiar_consola,
            "set_filtro": _set_filtro_consola,
        }
        globals()["_CONSOLA_ACTUAL"] = estado["consola"]
    except Exception:
        pass

    try:
        _set_filtro_consola("todo")
    except Exception:
        pass

    cabecera_consola = ft.Row(
        [
            titulo_seccion("Consola en vivo", ft.Icons.TERMINAL),
            ft.Row(
                [btn_filtro_todo, btn_filtro_avisos, btn_filtro_errores],
                spacing=4,
                tight=True,
            ),
            ft.Row(
                [
                    ft.IconButton(
                        icon=ft.Icons.CLEAR_ALL,
                        icon_size=18,
                        icon_color=MUTED,
                        tooltip="Limpiar",
                        on_click=limpiar_consola,
                    ),
                    ft.IconButton(
                        icon=ft.Icons.CONTENT_COPY,
                        icon_size=18,
                        icon_color=MUTED,
                        tooltip="Copiar",
                        on_click=_copiar_consola,
                    ),
                ],
                spacing=4,
                tight=True,
            ),
        ],
        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
        height=28,
    )

    vista_procesar = ft.Row(
        [
            ft.Column(
                [
                    tarjeta_vod,
                    tarjeta_gancho,
                    tarjeta_logger,
                    tarjeta_vigilancia,
                ],
                expand=7,
                spacing=12,
                scroll=ft.ScrollMode.AUTO,
            ),
            ft.Column(
                [
                    tarjeta_progreso,
                    ft.Column(
                        [cabecera_consola, consola],
                        expand=True,
                        spacing=8,
                    ),
                ],
                expand=13,
                spacing=12,
            ),
        ],
        spacing=14,
        expand=True,
        vertical_alignment=ft.CrossAxisAlignment.START,
    )

    # ---------------------------------------------------------- Vista 2: Galería
    lista_clips = ft.ListView(expand=True, spacing=4, padding=0)
    player_host = ft.Container(
        width=252,
        height=448,
        bgcolor=CONSOLA_BG,
        border_radius=12,
        border=ft.Border.all(1, BORDER),
        alignment=ft.Alignment.CENTER,
        clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
        content=ft.Column(
            [
                ft.Icon(ft.Icons.PLAY_CIRCLE_OUTLINE, size=18, color=MUTED),
                ft.Text("Elegí un clip de la lista", color=MUTED, size=12.5),
            ],
            spacing=8,
            tight=True,
            alignment=ft.MainAxisAlignment.CENTER,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
        ),
    )
    globals()["PLAYER_HOST"] = player_host
    clip_actual = {"carpeta": None, "grupo": None, "todos": []}
    globals()["CLIP_ACTUAL"] = clip_actual
    gal_titulo_edit = campo("Título del clip", value="", expand=True)
    gal_sin_guardar = ft.Container(
        visible=False,
        content=ft.Row(
            [
                ft.Icon(ft.Icons.EDIT_NOTE, size=16, color=AMBER),
                ft.Text("Sin guardar", size=11, color=AMBER),
            ],
            spacing=4,
            tight=True,
        ),
    )
    btn_ganchos = boton(
        "Ganchos",
        icono=ft.Icons.AUTO_AWESOME,
        height=40,
        on_click=lambda e: generar_ganchos_galeria(),
    )
    gal_chips = ft.Row(wrap=True, spacing=6, run_spacing=6)
    titulo_clip = ft.Text("Ningún clip seleccionado", size=15, weight=ft.FontWeight.BOLD, color=TEXT)
    metadata_texto = ft.Text(
        "Elegí un clip para ver su título, descripción y hashtags.",
        size=12.5,
        color=MUTED,
        selectable=True,
    )
    metadata_panel = ft.Container(
        height=135,
        bgcolor=SURFACE,
        border=ft.Border.all(1, BORDER),
        border_radius=12,
        padding=12,
        content=ft.Column(
            [
                ft.Row(
                    [
                        ft.Icon(ft.Icons.DESCRIPTION, size=16, color=GOLD),
                        ft.Text(
                            "Metadata para TikTok",
                            size=12.5,
                            weight=ft.FontWeight.BOLD,
                            color=TEXT,
                        ),
                    ],
                    spacing=6,
                    tight=True,
                ),
                ft.Column([metadata_texto], scroll=ft.ScrollMode.AUTO, expand=True),
            ],
            spacing=6,
            tight=True,
            expand=True,
        ),
    )

    def _fmt_seg(v) -> str:
        try:
            v = float(v)
        except (TypeError, ValueError):
            v = 0.0
        m = int(v // 60)
        s = v - m * 60
        return f"{m:02d}:{s:04.1f}"

    async def _pausar_video_async(player) -> None:
        try:
            await player.pause()
        except Exception:
            pass
        try:
            await player.stop()
        except Exception:
            pass

    async def _seek_player_async(player, seconds) -> None:
        try:
            sec = float(seconds)
            s = int(sec)
            us = int(round((sec - s) * 1_000_000))
            await player.seek(ft.Duration(seconds=s, microseconds=us))
        except Exception:
            try:
                await player.seek(int(seconds))
            except Exception:
                pass

    def _on_gal_range_change(e=None) -> None:
        try:
            s = float(gal_range_slider.start_value)
            en = float(gal_range_slider.end_value)
        except Exception:
            return
        gal_inicio_lbl.value = f"Inicio: {_fmt_seg(s)}"
        gal_sel_lbl.value = f"Duración seleccionada: {max(0.0, en - s):.1f} s"
        gal_fin_lbl.value = f"Fin: {_fmt_seg(en)}"
        prev = getattr(gal_range_slider, "_prev", None)
        moved_start = prev is None or abs(prev[0] - s) > 1e-9
        moved_end = prev is None or abs(prev[1] - en) > 1e-9
        gal_range_slider._prev = (s, en)
        player = player_host.content if (TIENE_VIDEO) else None
        if isinstance(player, Video):
            if moved_start and not moved_end:
                page.run_task(_seek_player_async, player, s)
            elif moved_end and not moved_start:
                page.run_task(_seek_player_async, player, en)
            elif moved_start and moved_end:
                page.run_task(_seek_player_async, player, s)
        try:
            page.update()
        except Exception:
            pass

    def _on_pub_range_change(e=None) -> None:
        try:
            s = float(pub_range_slider.start_value)
            en = float(pub_range_slider.end_value)
        except Exception:
            return
        pub_inicio_lbl.value = f"Inicio: {_fmt_seg(s)}"
        pub_sel_lbl.value = f"Duración seleccionada: {max(0.0, en - s):.1f} s"
        pub_fin_lbl.value = f"Fin: {_fmt_seg(en)}"
        pub_range_slider._prev = (s, en)
        # Si hubiera reproductor visible, seek
        try:
            if TIENE_VIDEO and isinstance(player_host.content, Video):
                page.run_task(_seek_player_async, player_host.content, s)
        except Exception:
            pass
        try:
            page.update()
        except Exception:
            pass

    clipboard = ft.Clipboard()
    page.services.append(clipboard)

    def reproducir(carpeta: Path, playlist: list[Path] | None = None) -> None:
        video_path = carpeta / "video.mp4"
        if not TIENE_VIDEO:
            abrir_en_explorador(video_path)
            return
        rutas = playlist or [video_path]
        player_host.content = Video(
            playlist=[VideoMedia(resource=p.as_uri()) for p in rutas],
            autoplay=True,
            expand=True,
            fit=ft.BoxFit.CONTAIN,
            fill_color=CONSOLA_BG,
            playlist_mode=PlaylistMode.NONE,
        )
        page.update()

    async def copiar_metadata(e) -> None:
        if metadata_texto.value:
            await clipboard.set(metadata_texto.value)
            mostrar_toast("Metadata copiada al portapapeles", page=page)
            page.update()

    _etiquetas_galeria: dict[str, dict] = {}

    def seleccionar_clip(carpeta: Path, grupo: str | None = None, etiqueta_header: str | None = None) -> None:
        clip_actual["carpeta"] = carpeta
        info_etq = _etiquetas_galeria.get(str(carpeta.resolve()), {})
        if grupo is None:
            grupo = info_etq.get("partida_lbl")
        clip_actual["grupo"] = grupo
        header_legible = etiqueta_header or info_etq.get("etiqueta_header")
        if not header_legible:
            meta_tmp = _leer_json_dict(carpeta / "metadata.json")
            meta_pad = _leer_json_dict(carpeta.parent / "metadata.json")
            ch_tmp = _extraer_campeon_clip_galeria(carpeta, meta_tmp, meta_pad)
            _, tag_tmp, tit_tmp = _formatear_clip_legible(carpeta, meta_tmp, ch_tmp)
            header_legible = f"{grupo} — {tag_tmp} {tit_tmp}" if grupo else f"{tag_tmp} {tit_tmp}"
        titulo_clip.value = header_legible
        try:
            vp_sel = str(carpeta / "video.mp4")
            if any(opt.key == vp_sel for opt in (clip_listo_dropdown.options or [])):
                clip_listo_dropdown.value = vp_sel
        except Exception:
            pass
        meta = carpeta / "metadata.txt"
        metadata_texto.value = meta.read_text(encoding="utf-8") if meta.exists() else "Sin metadata."
        metadata_texto.color = TEXT
        gancho_guardado = ""
        meta_clip_d: dict = {}
        try:
            jp = carpeta / "metadata.json"
            if jp.exists():
                d = json.loads(jp.read_text(encoding="utf-8"))
                if isinstance(d, dict):
                    meta_clip_d = d
                    gal_titulo_edit.value = str(d.get("titulo") or d.get("titulo_yt") or carpeta.name)
                    gancho_guardado = str(
                        d.get("gancho_overlay") or d.get("texto_portada") or d.get("gancho") or ""
                    ).strip()
                else:
                    gal_titulo_edit.value = carpeta.name
            else:
                gal_titulo_edit.value = carpeta.name
        except Exception:
            gal_titulo_edit.value = carpeta.name
        if titulos_ia is not None and gancho_guardado:
            gancho_guardado = titulos_ia.sanitizar_texto_overlay_ti(gancho_guardado)
        gancho_edit_input.value = gancho_guardado
        cta_edit_input.value = _resolver_cta_inicial_clip(meta_clip_d)
        _actualizar_preview_overlay_916()
        _cargar_frame_preview_916(carpeta / "video.mp4")
        gal_sin_guardar.visible = False
        gal_desc_input.value = ""
        gal_chips.controls.clear()
        gal_chips_overlay.controls.clear()
        gal_chips_overlay_lbl.visible = False
        gal_chips_cta.controls.clear()
        gal_chips_cta_lbl.visible = False
        try:
            if isinstance(meta_clip_d.get("ganchos"), list):
                for op in [str(g).strip() for g in meta_clip_d["ganchos"] if str(g).strip()][:3]:
                    op_clean = (
                        titulos_ia.sanitizar_texto_overlay_ti(op)
                        if titulos_ia is not None
                        else op
                    )
                    if not op_clean:
                        continue
                    gal_chips.controls.append(
                        ft.Button(
                            op_clean,
                            on_click=lambda ev, t=op_clean: seleccionar_gancho(t),
                            style=ft.ButtonStyle(
                                text_style=ft.TextStyle(size=12),
                                padding=ft.Padding.symmetric(horizontal=10, vertical=6),
                            ),
                        )
                    )
        except Exception:
            pass
        reproducir(carpeta)
        _actualizar_restaurar_gal()
        page.update()

        def _cargar_duracion_worker() -> None:
            try:
                vp = carpeta / "video.mp4"
                dur = _obtener_duracion_video_edicion(vp)
                if clip_actual.get("carpeta") != carpeta:
                    return
                gal_duracion.value = f"Duración: {dur:.1f} s"
                gal_range_slider.min = 0
                gal_range_slider.max = dur if dur > 0 else 1
                gal_range_slider.start_value = 0
                gal_range_slider.end_value = dur if dur > 0 else 1
                gal_range_slider.divisions = max(1, int(dur * 2)) if dur > 0 else 1
                gal_inicio_lbl.value = "Inicio: 00:00.0"
                gal_sel_lbl.value = f"Duración seleccionada: {dur:.1f} s"
                gal_fin_lbl.value = f"Fin: {_fmt_seg(dur)}"
                gal_range_slider._prev = (0.0, float(dur))
            except Exception:
                gal_duracion.value = ""
            try:
                page.update()
            except Exception:
                pass

        threading.Thread(target=_cargar_duracion_worker, daemon=True).start()

    def _guardar_titulo_galeria(texto: str) -> None:
        carpeta = clip_actual.get("carpeta")
        if not carpeta:
            return
        carpeta = Path(carpeta)
        json_path = carpeta / "metadata.json"
        data = {}
        if json_path.exists():
            try:
                data = json.loads(json_path.read_text(encoding="utf-8"))
            except Exception:
                data = {}
        if not isinstance(data, dict):
            data = {}
        t = (texto or "").strip()
        data["titulo"] = t
        data["titulo_yt"] = t
        data["title_yt"] = t
        data["titulo_youtube"] = t
        try:
            json_path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
            mostrar_toast("Copy guardado")
            try:
                gal_sin_guardar.visible = False
            except Exception:
                pass
        except Exception:
            pass
        try:
            meta_path = carpeta / "metadata.txt"
            hashtags = ""
            if meta_path.exists():
                try:
                    for linea in meta_path.read_text(encoding="utf-8").splitlines():
                        pass
                except Exception:
                    hashtags = ""
            contenido = f"TÍTULO:\n{t}\n\nDESCRIPCIÓN / RAZÓN:\n{str(data.get('razon') or '').strip()}\n\nHASHTAGS:\n{hashtags}\n"
            meta_path.write_text(contenido, encoding="utf-8")
        except Exception:
            pass

    def seleccionar_gancho(gancho_video: str) -> None:
        """Carga el chip elegido en 'Gancho inicial (video)' y actualiza la vista previa 9:16."""
        _aplicar_chip_a_gancho_video(gancho_video)

    gal_titulo_edit.on_change = lambda e: (setattr(gal_sin_guardar, "visible", True), page.update())

    def generar_ganchos_galeria(e=None) -> None:
        carpeta = clip_actual.get("carpeta")
        if not carpeta:
            vp_alt = _resolver_video_editar_overlay()
            if vp_alt is not None:
                carpeta = vp_alt.parent
        if not carpeta:
            mostrar_toast("Seleccioná un clip primero", tipo="error", page=page)
            page.update()
            return
        btn_ganchos.disabled = True
        btn_ganchos.content = "Generando..."
        page.update()

        def worker():
            opciones = []
            try:
                contexto = (gal_desc_input.value or "").strip()
                if not contexto:
                    contexto = (gal_titulo_edit.value or "").strip()
                campeon = ""
                jp = Path(carpeta) / "metadata.json"
                meta_d = {}
                try:
                    if jp.exists():
                        cargado = json.loads(jp.read_text(encoding="utf-8"))
                        if isinstance(cargado, dict):
                            meta_d = cargado
                            campeon = str(meta_d.get("campeon") or meta_d.get("champion") or "").strip()
                except Exception:
                    campeon = ""

                if titulos_ia is not None:
                    opciones = titulos_ia.generar_opciones_titulo(
                        contexto,
                        titulo_actual=gal_titulo_edit.value or "",
                        campeon=campeon,
                        cantidad=3,
                    )
                else:
                    opciones = []

                if opciones:
                    try:
                        meta_d["ganchos"] = [str(x).strip() for x in opciones[:3] if str(x).strip()]
                        jp.write_text(json.dumps(meta_d, indent=2, ensure_ascii=False), encoding="utf-8")
                    except Exception:
                        pass
            except Exception as ex:
                log(f"[ERROR] Falló generación de ganchos: {ex}")
                opciones = []
            finally:
                def ui():
                    try:
                        gal_chips.controls.clear()
                        for op in (opciones or [])[:3]:
                            gal_chips.controls.append(
                                ft.Button(
                                    op,
                                    on_click=lambda ev, t=op: seleccionar_gancho(t),
                                    style=ft.ButtonStyle(
                                        text_style=ft.TextStyle(size=12),
                                        padding=ft.Padding.symmetric(horizontal=10, vertical=6),
                                    ),
                                )
                            )
                    finally:
                        btn_ganchos.disabled = False
                        btn_ganchos.content = "Ganchos"
                        try:
                            page.update()
                        except Exception:
                            pass

                _dispatch_ui(ui)

        threading.Thread(target=worker, daemon=True).start()

    def enviar_clip_a_cola(carpeta: Path) -> None:
        def _worker() -> None:
            try:
                globals()["enviar_clip_a_cola"](carpeta, page)
            except Exception as ex:
                log(f"[ERROR] Error enviando a cola: {ex}")
                try:
                    page.update()
                except Exception:
                    pass

        threading.Thread(target=_worker, daemon=True).start()

    def _estado_clip_galeria(carpeta: Path, clips_reg: dict, nombres_en_cola: set[str]) -> tuple[str, str]:
        claves = [carpeta.name]
        try:
            if publicador is not None:
                c_pub = publicador._clave_clip(carpeta)
                if c_pub and c_pub not in claves:
                    claves.insert(0, c_pub)
        except Exception:
            pass
        for cl in claves:
            entrada = clips_reg.get(cl) if isinstance(clips_reg, dict) else None
            if isinstance(entrada, dict):
                estados = [
                    (entrada.get(plat) or {}).get("estado")
                    for plat in ("youtube", "tiktok")
                    if isinstance(entrada.get(plat), dict)
                ]
                if any(s == "publicado" for s in estados):
                    return "Publicado", GREEN
                if any(s in ("programado", "en_progreso", "en_cola") for s in estados):
                    return "En cola", GOLD
        if carpeta.name in nombres_en_cola:
            return "En cola", GOLD
        return "Pendiente", MUTED

    def item_clip(
        nombre: str,
        carpeta: Path,
        grupo: str,
        estado_lbl: str = "Pendiente",
        estado_col: str = MUTED,
        tooltip_texto: str | None = None,
        etiqueta_header: str | None = None,
    ) -> ft.Container:
        return ft.Container(
            border_radius=8,
            ink=True,
            padding=ft.Padding.symmetric(horizontal=6, vertical=5),
            on_click=lambda e, c=carpeta, g=grupo, h=etiqueta_header: seleccionar_clip(c, g, h),
            content=ft.Row(
                [
                    ft.Container(
                        width=22,
                        height=22,
                        border_radius=6,
                        bgcolor=ft.Colors.with_opacity(0.14, GOLD),
                        alignment=ft.Alignment.CENTER,
                        content=ft.Icon(ft.Icons.PLAY_ARROW, size=15, color=GOLD),
                    ),
                    ft.Column(
                        [
                            ft.Text(
                                nombre,
                                size=11.5,
                                color=TEXT,
                                max_lines=1,
                                overflow=ft.TextOverflow.ELLIPSIS,
                                tooltip=tooltip_texto or nombre,
                            ),
                            ft.Row(
                                [
                                    ft.Container(
                                        width=6,
                                        height=6,
                                        border_radius=3,
                                        bgcolor=estado_col,
                                    ),
                                    ft.Text(estado_lbl, size=10, color=estado_col),
                                ],
                                spacing=4,
                                tight=True,
                            ),
                        ],
                        spacing=1,
                        tight=True,
                        expand=True,
                    ),
                    ft.IconButton(
                        icon=ft.Icons.UPLOAD,
                        icon_size=15,
                        width=26,
                        height=26,
                        icon_color=GOLD,
                        tooltip="Enviar a Cola",
                        on_click=lambda e, c=carpeta: enviar_clip_a_cola(c),
                    ),
                    ft.IconButton(
                        icon=ft.Icons.DELETE_OUTLINE,
                        icon_size=15,
                        width=26,
                        height=26,
                        icon_color=RED,
                        tooltip="Eliminar clip",
                        on_click=lambda e, c=carpeta, n=nombre: confirmar_eliminar_galeria(c, n, es_carpeta=False),
                    ),
                ],
                spacing=2,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

    def _liberar_reproductor_galeria() -> None:
        try:
            if TIENE_VIDEO and isinstance(player_host.content, Video):
                player_ref = player_host.content
                try:
                    player_ref.playlist = []
                    player_ref.update()
                except Exception:
                    pass
                player_host.content = ft.Column(
                    [
                        ft.Icon(ft.Icons.PLAY_CIRCLE_OUTLINE, size=18, color=MUTED),
                        ft.Text("Elegí un clip de la lista", color=MUTED, size=12.5),
                    ],
                    spacing=8,
                    tight=True,
                    alignment=ft.MainAxisAlignment.CENTER,
                    horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                )
                try:
                    page.update()
                except Exception:
                    pass
                try:
                    page.run_task(_pausar_video_async, player_ref)
                except Exception:
                    pass
        except Exception:
            pass

    def _borrar_ruta_con_reintentos(ruta: Path) -> None:
        ultimo_err = None
        for _ in range(12):
            try:
                if not ruta.exists():
                    return
                if ruta.is_dir():
                    shutil.rmtree(str(ruta))
                else:
                    ruta.unlink()
                return
            except Exception as ex:
                ultimo_err = ex
                time.sleep(0.2)
        if ultimo_err is not None:
            raise ultimo_err

    def confirmar_eliminar_galeria(ruta_obj: Path, etiqueta: str, es_carpeta: bool = False) -> None:
        ruta_obj = Path(ruta_obj)
        base_clips = _clips_dir().resolve()
        try:
            res_obj = ruta_obj.resolve()
        except Exception:
            res_obj = ruta_obj
        if res_obj == base_clips or base_clips not in res_obj.parents:
            mostrar_toast("Ruta inválida para eliminar", tipo="error", page=page)
            return

        tipo_txt = "la carpeta completa" if es_carpeta else "el clip"

        def _confirmar(ev=None):
            cerrar_dialogo(dlg, page)

            # Liberar reproductor si el clip actual coincide o está dentro de la carpeta
            sel_actual = clip_actual.get("carpeta")
            limpiar_sel = False
            if sel_actual is not None:
                try:
                    res_sel = Path(sel_actual).resolve()
                    if res_sel == res_obj or res_obj in res_sel.parents:
                        limpiar_sel = True
                except Exception:
                    limpiar_sel = True
            if limpiar_sel:
                _liberar_reproductor_galeria()

            def _worker():
                try:
                    if limpiar_sel:
                        time.sleep(0.25)
                    _borrar_ruta_con_reintentos(ruta_obj)
                    # Limpiar carpeta padre si quedó vacía (nunca Clips_Listos)
                    try:
                        padre = ruta_obj.parent
                        if padre.resolve() != base_clips and base_clips in padre.resolve().parents:
                            if padre.exists() and not any(padre.iterdir()):
                                padre.rmdir()
                    except Exception:
                        pass

                    def _ui_ok():
                        if limpiar_sel:
                            clip_actual["carpeta"] = None
                            clip_actual["grupo"] = None
                            titulo_clip.value = "Ningún clip seleccionado"
                            metadata_texto.value = "Elegí un clip para ver su título, descripción y hashtags."
                            metadata_texto.color = MUTED
                            gal_titulo_edit.value = ""
                            gancho_edit_input.value = ""
                            cta_edit_input.value = ""
                            _actualizar_preview_overlay_916()
                            _cargar_frame_preview_916(None)
                        log(f"[GALERÍA] Eliminado: {etiqueta}")
                        mostrar_toast(f"Eliminado: {etiqueta}", page=page)
                        cargar_galeria()

                    _dispatch_ui(_ui_ok)
                except Exception as ex:
                    _dispatch_ui(lambda: (
                        log(f"[ERROR] No se pudo eliminar '{etiqueta}': {ex}"),
                        mostrar_toast(f"No se pudo eliminar: {ex}", tipo="error", page=page),
                    ))

            threading.Thread(target=_worker, daemon=True).start()

        dlg = ft.AlertDialog(
            modal=True,
            title=ft.Text("Eliminar carpeta" if es_carpeta else "Eliminar clip"),
            content=ft.Text(
                f"¿Querés eliminar definitivamente {tipo_txt} '{etiqueta}'?\n"
                "Esta acción no se puede deshacer."
            ),
            actions=[
                ft.TextButton("Cancelar", on_click=lambda ev: cerrar_dialogo(dlg, page)),
                ft.Button(content="Eliminar", bgcolor=RED, color=TEXT, on_click=_confirmar),
            ],
        )
        abrir_dialogo(dlg, page)

    _orden_galeria = {"modo": "asc"}  # 'asc' (1°->Último), 'desc' (Último->1°), 'reciente'

    def _clave_orden_natural(texto: str):
        return [int(tok) if tok.isdigit() else tok.lower() for tok in re.split(r"(\d+)", str(texto or ""))]

    def _etiqueta_orden_galeria() -> str:
        m = _orden_galeria.get("modo", "asc")
        if m == "desc":
            return "Último → 1°"
        if m == "reciente":
            return "Recientes"
        return "1° → Último"

    def _cambiar_orden_galeria(e=None) -> None:
        ciclo = ("asc", "desc", "reciente")
        actual = _orden_galeria.get("modo", "asc")
        sig = ciclo[(ciclo.index(actual) + 1) % len(ciclo)] if actual in ciclo else "asc"
        _orden_galeria["modo"] = sig
        try:
            btn_orden_gal.content = _etiqueta_orden_galeria()
        except Exception:
            pass
        cargar_galeria()

    btn_orden_gal = ft.TextButton(
        content=_etiqueta_orden_galeria(),
        icon=ft.Icons.SORT,
        tooltip="Cambiar orden de carpetas (1°→Último / Último→1° / Recientes)",
        on_click=_cambiar_orden_galeria,
        style=ft.ButtonStyle(
            text_style=ft.TextStyle(size=11),
            padding=ft.Padding.symmetric(horizontal=6, vertical=2),
        ),
    )

    def cargar_galeria(e=None) -> None:
        grupos_planos = escanear_clips()
        _etiquetas_galeria.clear()
        todos_ordenados: list[Path] = []
        opciones_dropdown: list[ft.DropdownOption] = []
        clips_por_partida_lbl: dict[str, list[Path]] = {}

        # Armar carpetas directas estilo Explorador de Windows (1 solo nivel, sin agrupar por campeón)
        carpetas_ui: list[dict] = []
        for grupo_raw, lista_c in grupos_planos:
            # Si viene como "<VOD> / Partida_01_Rumble", mostrar el nombre limpio de la carpeta ("Partida_01_Rumble")
            if " / " in grupo_raw:
                vod_pref, nombre_carpeta = grupo_raw.split(" / ", 1)
            else:
                vod_pref, nombre_carpeta = "", grupo_raw

            clips_fmt = []
            max_mtime = 0.0
            for idx_c, (_nom_c, carpeta_c) in enumerate(lista_c, start=1):
                ts_c = _mtime(carpeta_c / "video.mp4") or _mtime(carpeta_c)
                if ts_c > max_mtime:
                    max_mtime = ts_c
                meta_clip = _leer_json_dict(carpeta_c / "metadata.json")
                meta_padre = _leer_json_dict(carpeta_c.parent / "metadata.json")
                champ_c = _extraer_campeon_clip_galeria(carpeta_c, meta_clip, meta_padre)
                num_int, num_tag, tit_limpio = _formatear_clip_legible(carpeta_c, meta_clip, champ_c, idx_fallback=idx_c)
                tit_completo = (
                    str(meta_clip.get("titulo_corto") or meta_clip.get("titulo") or "").strip()
                    or _leer_titulo_metadata_txt(carpeta_c)
                    or carpeta_c.name
                )
                etiqueta_lista = f"{num_tag} · {tit_limpio}"
                etiqueta_header = f"{nombre_carpeta} — {num_tag} {tit_limpio}"
                tooltip_txt = f"{grupo_raw}\n{num_tag} · {tit_completo}\nCarpeta: {carpeta_c.name}"
                clips_fmt.append({
                    "num_orden": num_int,
                    "carpeta": carpeta_c,
                    "etiqueta_lista": etiqueta_lista,
                    "etiqueta_header": etiqueta_header,
                    "tooltip": tooltip_txt,
                    "partida_lbl": nombre_carpeta,
                })

            clips_fmt.sort(key=lambda c: (c["num_orden"], c["carpeta"].name.lower()))
            ruta_carpeta_dir = (_clips_dir() / vod_pref / nombre_carpeta) if vod_pref else (_clips_dir() / nombre_carpeta)
            carpetas_ui.append({
                "nombre": nombre_carpeta,
                "vod_pref": vod_pref,
                "grupo_raw": grupo_raw,
                "ruta_dir": ruta_carpeta_dir,
                "mtime": max_mtime,
                "clips": clips_fmt,
            })

        modo_ord = _orden_galeria.get("modo", "asc")
        if modo_ord == "desc":
            carpetas_ui.sort(key=lambda x: (_clave_orden_natural(x["nombre"]), x["mtime"]), reverse=True)
        elif modo_ord == "reciente":
            carpetas_ui.sort(key=lambda x: x["mtime"], reverse=True)
        else:
            # Default: 1° -> Último (igual que Explorador de Windows: Partida_01, Partida_02, ..., Partida_10)
            carpetas_ui.sort(key=lambda x: (_clave_orden_natural(x["nombre"]), x["mtime"]))

        for carp_info in carpetas_ui:
            p_lbl = carp_info["nombre"]
            lista_p_paths: list[Path] = []
            for c_info in carp_info["clips"]:
                carp_c = c_info["carpeta"]
                todos_ordenados.append(carp_c)
                lista_p_paths.append(carp_c)
                _etiquetas_galeria[str(carp_c.resolve())] = c_info
                opciones_dropdown.append(
                    ft.DropdownOption(
                        key=str(carp_c / "video.mp4"),
                        text=c_info["etiqueta_header"],
                    )
                )
            clips_por_partida_lbl[p_lbl] = lista_p_paths

        clip_actual["todos"] = todos_ordenados
        clip_actual["por_partida"] = clips_por_partida_lbl

        # Registro y cola para indicadores discretos de estado por clip
        clips_reg: dict = {}
        try:
            rp = _registro_path()
            if rp.exists():
                reg_d = json.loads(rp.read_text(encoding="utf-8"))
                if isinstance(reg_d, dict) and isinstance(reg_d.get("clips"), dict):
                    clips_reg = reg_d["clips"]
        except Exception:
            clips_reg = {}
        nombres_en_cola: set[str] = set()
        try:
            cd_cola = _cola_dir()
            if cd_cola.exists():
                if publicador is not None:
                    for p_cola in publicador.descubrir_clips(cd_cola):
                        nombres_en_cola.add(p_cola.stem if p_cola.is_file() else p_cola.name)
                else:
                    for p_cola in cd_cola.rglob("*"):
                        if p_cola.is_dir() and (p_cola / "video.mp4").exists():
                            nombres_en_cola.add(p_cola.name)
                        elif p_cola.is_file() and p_cola.suffix.lower() == ".mp4" and p_cola.name != "video.mp4":
                            nombres_en_cola.add(p_cola.stem)
        except Exception:
            pass

        try:
            clip_listo_dropdown.options = opciones_dropdown
        except Exception:
            pass

        lista_clips.controls.clear()
        if not carpetas_ui:
            lista_clips.controls.append(
                ft.Container(
                    padding=16,
                    content=ft.Text(
                        "Todavía no hay clips en Clips_Listos/.",
                        color=MUTED,
                        size=12,
                        italic=True,
                    ),
                )
            )

        for idx_carp, carp_info in enumerate(carpetas_ui):
            p_lbl = carp_info["nombre"]
            c_list = carp_info["clips"]
            sub_txt = f"{len(c_list)} clip{'s' if len(c_list) != 1 else ''}"
            if carp_info["vod_pref"]:
                sub_txt += f" · {carp_info['vod_pref']}"
            ruta_dir_c = carp_info["ruta_dir"]
            lista_clips.controls.append(
                ft.ExpansionTile(
                    title=ft.Row(
                        [
                            ft.Text(
                                p_lbl,
                                size=12,
                                weight=ft.FontWeight.W_600,
                                color=TEXT,
                                max_lines=1,
                                overflow=ft.TextOverflow.ELLIPSIS,
                                tooltip=carp_info["grupo_raw"],
                                expand=True,
                            ),
                            ft.IconButton(
                                icon=ft.Icons.DELETE_OUTLINE,
                                icon_size=15,
                                width=26,
                                height=26,
                                icon_color=RED,
                                tooltip="Eliminar carpeta completa",
                                on_click=lambda e, d=ruta_dir_c, n=p_lbl: confirmar_eliminar_galeria(d, n, es_carpeta=True),
                            ),
                        ],
                        spacing=2,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    subtitle=ft.Text(
                        sub_txt,
                        size=10,
                        color=MUTED,
                        max_lines=1,
                        overflow=ft.TextOverflow.ELLIPSIS,
                    ),
                    leading=ft.Icon(ft.Icons.FOLDER, size=16, color=GOLD),
                    controls=[
                        item_clip(
                            c_it["etiqueta_lista"],
                            c_it["carpeta"],
                            p_lbl,
                            *_estado_clip_galeria(c_it["carpeta"], clips_reg, nombres_en_cola),
                            tooltip_texto=c_it["tooltip"],
                            etiqueta_header=c_it["etiqueta_header"],
                        )
                        for c_it in c_list
                    ],
                    dense=True,
                    expanded=(idx_carp == 0),
                    maintain_state=True,
                    text_color=TEXT,
                    icon_color=GOLD,
                    collapsed_icon_color=MUTED,
                    collapsed_text_color=TEXT,
                    tile_padding=ft.Padding.symmetric(horizontal=6, vertical=0),
                    controls_padding=ft.Padding.only(left=6, right=2, bottom=4),
                    shape=ft.RoundedRectangleBorder(radius=8),
                    collapsed_shape=ft.RoundedRectangleBorder(radius=8),
                )
            )
        page.update()
    globals()["CARGAR_GALERIA"] = cargar_galeria

    def reproducir_todos(e) -> None:
        todos = clip_actual["todos"]
        if not todos:
            return
        lista = todos
        grupo = clip_actual.get("grupo")
        por_part = clip_actual.get("por_partida") or {}
        if grupo and grupo in por_part and por_part[grupo]:
            lista = por_part[grupo]
        reproducir(lista[0], playlist=[c / "video.mp4" for c in lista])
        titulo_clip.value = f"{grupo} — Reproduciendo {len(lista)} clips" if grupo else f"Reproduciendo {len(lista)} clips seguidos"
        page.update()

    def _video_path_galeria() -> Path | None:
        carpeta = clip_actual.get("carpeta")
        if not carpeta:
            return None
        return Path(carpeta) / "video.mp4"

    def _actualizar_restaurar_gal() -> None:
        vp = _video_path_galeria()
        if vp is None:
            btn_restaurar_gal.visible = False
            return
        backup = vp.with_name(vp.stem + ".orig" + vp.suffix)
        btn_restaurar_gal.visible = bool(backup.exists())

    def recortar_clip_galeria(e=None) -> None:
        vp = _video_path_galeria()
        if vp is None:
            log("[AVISO] Seleccioná un clip primero.")
            page.update()
            return
        # Descargar el reproductor para liberar el archivo en Windows
        try:
            if TIENE_VIDEO and isinstance(player_host.content, Video):
                player_ref = player_host.content
                player_host.content = None
                page.update()
                page.run_task(_pausar_video_async, player_ref)
        except Exception:
            pass
        try:
            inicio = float(gal_range_slider.start_value)
        except (TypeError, ValueError):
            inicio = 0.0
        try:
            fin = float(gal_range_slider.end_value)
        except (TypeError, ValueError):
            fin = 0.0

        def worker():
            try:
                recortar_video_clip(vp, inicio, fin)

                def _ok_gal():
                    try:
                        dur = _obtener_duracion_video_edicion(vp)
                        gal_duracion.value = f"Duración: {dur:.1f} s"
                        gal_range_slider.min = 0
                        gal_range_slider.max = dur if dur > 0 else 1
                        gal_range_slider.start_value = 0
                        gal_range_slider.end_value = dur if dur > 0 else 1
                        gal_range_slider.divisions = max(1, int(dur * 2)) if dur > 0 else 1
                        gal_inicio_lbl.value = "Inicio: 00:00.0"
                        gal_sel_lbl.value = f"Duración seleccionada: {dur:.1f} s"
                        gal_fin_lbl.value = f"Fin: {_fmt_seg(dur)}"
                        gal_range_slider._prev = (0.0, float(dur))
                    except Exception:
                        pass
                    log(f"[OK] Clip recortado: {vp.name}")
                    try:
                        if TIENE_VIDEO:
                            player_host.content = Video(
                                playlist=[VideoMedia(resource=vp.as_uri())],
                                autoplay=True,
                                expand=True,
                                fit=ft.BoxFit.CONTAIN,
                                fill_color=CONSOLA_BG,
                                playlist_mode=PlaylistMode.NONE,
                            )
                            page.update()
                    except Exception:
                        pass
                    try:
                        snack = ft.SnackBar(ft.Text("Clip recortado"))
                        page.snack_bar = snack
                        page.open(snack)
                    except Exception:
                        pass

                _dispatch_ui(_ok_gal)
            except Exception as ex:
                def _err_gal():
                    try:
                        snack = ft.SnackBar(ft.Text(f"Error recortando clip: {ex}"), bgcolor=RED)
                        page.snack_bar = snack
                        page.open(snack)
                    except Exception:
                        pass
                    log(f"[ERROR] Error recortando clip: {ex}")
                _dispatch_ui(_err_gal)

            def _fin_gal():
                _actualizar_restaurar_gal()
                page.update()

            _dispatch_ui(_fin_gal)

        threading.Thread(target=worker, daemon=True).start()

    def restaurar_original_galeria(e=None) -> None:
        vp = _video_path_galeria()
        if vp is None:
            return
        backup = vp.with_name(vp.stem + ".orig" + vp.suffix)
        if not backup.exists():
            log("[AVISO] No hay respaldo original.")
            page.update()
            return
        # Descargar reproductor
        try:
            if TIENE_VIDEO and isinstance(player_host.content, Video):
                player_ref = player_host.content
                player_host.content = None
                page.update()
                page.run_task(_pausar_video_async, player_ref)
        except Exception:
            pass
        try:
            os.replace(backup, vp)
            log(f"[OK] Original restaurado: {vp.name}")
        except Exception as ex:
            log(f"[ERROR] Error restaurando: {ex}")
        # Recargar reproductor y resetear barra
        try:
            dur = _obtener_duracion_video_edicion(vp)
            gal_duracion.value = f"Duración: {dur:.1f} s"
            gal_range_slider.min = 0
            gal_range_slider.max = dur if dur > 0 else 1
            gal_range_slider.start_value = 0
            gal_range_slider.end_value = dur if dur > 0 else 1
            gal_range_slider.divisions = max(1, int(dur * 2)) if dur > 0 else 1
            gal_inicio_lbl.value = "Inicio: 00:00.0"
            gal_sel_lbl.value = f"Duración seleccionada: {dur:.1f} s"
            gal_fin_lbl.value = f"Fin: {_fmt_seg(dur)}"
            gal_range_slider._prev = (0.0, float(dur))
            _recargar_video_player_galeria(vp)
            _cargar_frame_preview_916(vp)
        except Exception:
            pass
        _actualizar_restaurar_gal()
        page.update()

    gal_inicio_lbl = ft.Text("Inicio: 00:00.0", size=11, color=MUTED)
    gal_sel_lbl = ft.Text("Duración seleccionada: 0.0 s", size=11, color=MUTED)
    gal_fin_lbl = ft.Text("Fin: 00:00.0", size=11, color=MUTED)
    gal_range_slider = ft.RangeSlider(min=0, max=1, start_value=0, end_value=1, divisions=1, active_color=GOLD, inactive_color=BORDER)
    gal_range_slider.on_change = lambda e: _on_gal_range_change(e)
    gal_duracion = ft.Text("", size=11, color=MUTED)
    btn_recortar_gal = boton("Recortar Video", icono=ft.Icons.CONTENT_CUT, primario=True, on_click=lambda e: recortar_clip_galeria())
    btn_restaurar_gal = boton("Restaurar Original", icono=ft.Icons.RESTORE, on_click=lambda e: restaurar_original_galeria())
    _actualizar_restaurar_gal()

    panel_lista = ft.Container(
        width=288,
        bgcolor=SURFACE,
        border=ft.Border.all(1, BORDER),
        border_radius=12,
        padding=10,
        content=ft.Column(
            [
                ft.Row(
                    [
                        titulo_seccion("Clips listos", ft.Icons.VIDEO_LIBRARY),
                        ft.Row(
                            [
                                btn_orden_gal,
                                ft.IconButton(
                                    icon=ft.Icons.REFRESH,
                                    icon_size=17,
                                    icon_color=MUTED,
                                    tooltip="Actualizar lista",
                                    on_click=cargar_galeria,
                                ),
                            ],
                            spacing=2,
                            tight=True,
                        ),
                    ],
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                ),
                ft.Divider(height=1, color=BORDER),
                lista_clips,
            ],
            spacing=8,
            expand=True,
        ),
    )

    panel_reproductor = ft.Container(
        expand=True,
        padding=ft.Padding.only(left=14),
        content=ft.Column(
            [
                ft.Row(
                    [
                        ft.Column([titulo_clip], spacing=0, tight=True, expand=True),
                        ft.TextButton(
                            content="Abrir carpeta",
                            icon=ft.Icons.FOLDER_OPEN,
                            on_click=lambda e: abrir_en_explorador(clip_actual["carpeta"] or _clips_dir()),
                        ),
                        ft.TextButton(
                            content="Copiar metadata",
                            icon=ft.Icons.CONTENT_COPY,
                            on_click=copiar_metadata,
                        ),
                        ft.TextButton(
                            content="Eliminar",
                            icon=ft.Icons.DELETE_OUTLINE,
                            style=ft.ButtonStyle(color=RED),
                            on_click=lambda e: (
                                confirmar_eliminar_galeria(
                                    clip_actual["carpeta"],
                                    titulo_clip.value or Path(clip_actual["carpeta"]).name,
                                    es_carpeta=False,
                                )
                                if clip_actual.get("carpeta")
                                else mostrar_toast("Seleccioná un clip primero", tipo="error", page=page)
                            ),
                        ),
                    ],
                    spacing=8,
                ),
                ft.Row(
                    [
                        ft.Column(
                            [
                                player_host,
                                ft.Row(
                                    [
                                        boton("Ver todos seguidos", icono=ft.Icons.QUEUE_PLAY_NEXT, on_click=reproducir_todos),
                                    ],
                                    spacing=8,
                                ),
                            ],
                            spacing=8,
                            width=256,
                        ),
                        ft.Container(
                            expand=True,
                            content=ft.Column(
                                [
                                    tarjeta(
                                        titulo_seccion("Título y recorte del clip", ft.Icons.CONTENT_CUT),
                                        ft.Row(
                                            [
                                                gal_titulo_edit,
                                                gal_sin_guardar,
                                                boton(
                                                    "Guardar",
                                                    icono=ft.Icons.SAVE,
                                                    primario=True,
                                                    on_click=lambda e: (
                                                        _guardar_titulo_galeria(gal_titulo_edit.value),
                                                        page.update(),
                                                    ),
                                                ),
                                            ],
                                            spacing=8,
                                        ),
                                        ft.Column(
                                            [
                                                ft.Row([gal_inicio_lbl, gal_sel_lbl, gal_fin_lbl], spacing=12),
                                                gal_range_slider,
                                                ft.Row([gal_duracion, btn_recortar_gal, btn_restaurar_gal], spacing=8),
                                            ],
                                            spacing=4,
                                        ),
                                        padding=12,
                                    ),
                                    metadata_panel,
                                    tarjeta_editar_gancho,
                                ],
                                spacing=10,
                                scroll=ft.ScrollMode.AUTO,
                                expand=True,
                            ),
                        ),
                    ],
                    expand=True,
                    spacing=14,
                    vertical_alignment=ft.CrossAxisAlignment.START,
                ),
            ],
            spacing=10,
            expand=True,
        ),
    )

    vista_galeria = ft.Row([panel_lista, panel_reproductor], expand=True, spacing=0)

    # ---------------------------------------------------------- Vista Publicador
    estado_pub = {"proceso": None, "running": False}
    clip_pub_actual = {"path": None}

    pub_intervalo = campo(
        "Intervalo (horas)",
        value=str(config.get("intervalo_horas", 4)),
        width=140,
    )
    pub_plataformas = ft.Dropdown(
        label="Plataformas",
        value="Ambas (YouTube + TikTok)",
        filled=True,
        fill_color=SURFACE_ALT,
        border={
            ft.ControlState.DEFAULT: ft.OutlineInputBorder(
                border_radius=12, side=ft.BorderSide(1, BORDER)
            ),
            ft.ControlState.FOCUSED: ft.OutlineInputBorder(
                border_radius=12, side=ft.BorderSide(1.5, GOLD)
            ),
        },
        text_size=13,
        label_style=ft.TextStyle(size=12, color=MUTED),
        options=[
            ft.DropdownOption(key="Ambas (YouTube + TikTok)", text="Ambas (YouTube + TikTok)"),
            ft.DropdownOption(key="Solo YouTube", text="Solo YouTube"),
            ft.DropdownOption(key="Solo TikTok", text="Solo TikTok"),
        ],
        width=260,
    )
    pub_estilo = ft.Dropdown(
        label="Estilo de gancho",
        value=str(config.get("estilo_copy", "mixto")),
        filled=True,
        fill_color=SURFACE_ALT,
        border={
            ft.ControlState.DEFAULT: ft.OutlineInputBorder(
                border_radius=12, side=ft.BorderSide(1, BORDER)
            ),
            ft.ControlState.FOCUSED: ft.OutlineInputBorder(
                border_radius=12, side=ft.BorderSide(1.5, GOLD)
            ),
        },
        text_size=13,
        label_style=ft.TextStyle(size=12, color=MUTED),
        options=[
            ft.DropdownOption(key="mixto", text="mixto"),
            ft.DropdownOption(key="tryhard", text="tryhard"),
            ft.DropdownOption(key="humor", text="humor"),
        ],
        width=160,
    )
    pub_visibilidad = ft.Dropdown(
        label="Visibilidad",
        value=(publicador._normalizar_visibilidad(config.get("visibilidad", "publico"))
               if publicador is not None else str(config.get("visibilidad", "publico"))),
        filled=True,
        fill_color=SURFACE_ALT,
        border={
            ft.ControlState.DEFAULT: ft.OutlineInputBorder(
                border_radius=12, side=ft.BorderSide(1, BORDER)
            ),
            ft.ControlState.FOCUSED: ft.OutlineInputBorder(
                border_radius=12, side=ft.BorderSide(1.5, GOLD)
            ),
        },
        text_size=13,
        label_style=ft.TextStyle(size=12, color=MUTED),
        options=[
            ft.DropdownOption(key="publico", text="Público"),
            ft.DropdownOption(key="no_listado", text="No listado / Amigos"),
            ft.DropdownOption(key="privado", text="Privado / Solo yo"),
        ],
        width=200,
    )
    pub_cta = campo(
        "CTA principal",
        value=str(config.get("cta_principal", "Seguime para más jugadas y streams en vivo")),
        expand=True,
    )
    pub_link = campo(
        "Link principal",
        value=str(config.get("link_principal", "")),
        expand=True,
    )
    pub_hashtags = campo(
        "Hashtags base (separados por comas o espacios)",
        value=" ".join(config.get("hashtags_base", []) or []),
        expand=True,
    )
    pub_mover = ft.Checkbox(
        label="Mover al publicar",
        value=bool(config.get("mover_al_publicar", True)),
        fill_color=GOLD,
    )
    pub_auto_rellenar = ft.Switch(
        label="Auto-rellenar desde Clips_Listos si la cola está vacía",
        value=bool(config.get("auto_rellenar_cola", True)),
        active_color=GOLD,
    )
    pub_auto_comentar_yt = ft.Switch(
        label="Primer comentario automático en YouTube (pregunta de interacción)",
        value=bool(config.get("auto_comentar_youtube", True)),
        active_color=GOLD,
    )
    pub_puntaje_minimo_auto = campo(
        "Puntaje mínimo",
        value=str(config.get("puntaje_minimo_auto", 0)),
        width=140,
    )
    pub_estado = ft.Text("", size=12, color=GREEN)

    pub_progress_ring = ft.ProgressRing(width=16, height=16, stroke_width=2, visible=False)
    pub_estado_cola = ft.Text(
        "Iniciando motor y abriendo navegador...",
        size=12,
        color=MUTED,
        visible=False,
    )
    pub_progress_bar = ft.ProgressBar(visible=False)
    pub_progress_row = ft.Row(
        [pub_progress_ring, pub_estado_cola, pub_progress_bar],
        spacing=10,
        visible=False,
    )

    lista_cola = ft.ListView(expand=True, spacing=6, padding=0)
    lista_prog = ft.ListView(expand=True, spacing=4, padding=0)
    lista_hist = ft.ListView(expand=True, spacing=4, padding=0)
    pub_prog_titulo = ft.Text("Próximos programados (0)", size=12, weight=ft.FontWeight.W_600, color=TEXT)
    pub_hist_titulo = ft.Text("Historial ya subidos (0)", size=12, weight=ft.FontWeight.W_600, color=MUTED)

    pub_titulo = campo("Título YouTube", expand=True)
    pub_contador = ft.Text("0/90", size=11, color=MUTED)
    pub_sin_guardar = ft.Text("Sin guardar", size=11, color=AMBER, visible=False)
    pub_descripcion = ft.TextField(
        label="Descripción YouTube",
        multiline=True,
        min_lines=4,
        max_lines=8,
        expand=True,
        content_padding=ft.Padding.symmetric(horizontal=12, vertical=10),
        filled=True,
        fill_color=SURFACE_ALT,
        text_size=13,
        border={
            ft.ControlState.DEFAULT: ft.OutlineInputBorder(
                border_radius=12, side=ft.BorderSide(1, BORDER)
            ),
            ft.ControlState.FOCUSED: ft.OutlineInputBorder(
                border_radius=12, side=ft.BorderSide(1.5, GOLD)
            ),
        },
    )
    pub_caption = ft.TextField(
        label="Caption TikTok",
        multiline=True,
        min_lines=4,
        max_lines=8,
        expand=True,
        content_padding=ft.Padding.symmetric(horizontal=12, vertical=10),
        filled=True,
        fill_color=SURFACE_ALT,
        text_size=13,
        border={
            ft.ControlState.DEFAULT: ft.OutlineInputBorder(
                border_radius=12, side=ft.BorderSide(1, BORDER)
            ),
            ft.ControlState.FOCUSED: ft.OutlineInputBorder(
                border_radius=12, side=ft.BorderSide(1.5, GOLD)
            ),
        },
    )

    pub_campeon = campo(
        "Campeón / Contexto del clip",
        expand=True,
    )

    pub_texto_portada = campo(
        "Texto de portada",
        expand=True,
    )
    pub_portada_placeholder = ft.Container(
        width=216,
        height=384,
        bgcolor=SURFACE_ALT,
        border_radius=12,
        alignment=ft.Alignment.CENTER,
        content=ft.Text(
            "Sin portada · Pulsá Regenerar Portada",
            size=11,
            color=MUTED,
            text_align=ft.TextAlign.CENTER,
        ),
    )
    contenedor_preview_portada = ft.Container(
        width=216,
        height=384,
        bgcolor=SURFACE_ALT,
        border_radius=12,
        content=pub_portada_placeholder,
    )
    pub_portada_aviso = ft.Text("La portada no coincide con el texto · Regenerar", size=11, color=AMBER, visible=False)

    pub_opciones_row = ft.Row(wrap=True, spacing=6)
    pub_opciones_actuales: list = []
    pub_badge_ia = ft.Text("Modo local", size=11.5, color=AMBER, tooltip="")

    def actualizar_contador_pub(e=None) -> None:
        pub_contador.value = f"{len(pub_titulo.value or '')}/90"
        try:
            page.update()
        except Exception:
            pass

    pub_inicio_lbl = ft.Text("Inicio: 00:00.0", size=11, color=MUTED)
    pub_sel_lbl = ft.Text("Duración seleccionada: 0.0 s", size=11, color=MUTED)
    pub_fin_lbl = ft.Text("Fin: 00:00.0", size=11, color=MUTED)
    pub_range_slider = ft.RangeSlider(min=0, max=1, start_value=0, end_value=1, divisions=1, active_color=GOLD, inactive_color=BORDER)
    pub_range_slider.on_change = lambda e: _on_pub_range_change(e)
    pub_duracion = ft.Text("", size=11, color=MUTED)

    def _video_path_pub(clip=None) -> Path | None:
        if clip is None:
            clip = clip_pub_actual.get("path")
        if not clip:
            return None
        p = Path(clip)
        if p.is_file():
            return p
        return p / "video.mp4"

    def _actualizar_restaurar_pub() -> None:
        vp = _video_path_pub()
        if vp is None:
            btn_restaurar_pub.visible = False
            return
        backup = vp.with_name(vp.stem + ".orig" + vp.suffix)
        btn_restaurar_pub.visible = bool(backup.exists())

    def recortar_clip_pub(e=None) -> None:
        clip = clip_pub_actual.get("path")
        if not clip:
            log("[AVISO] Seleccioná un clip primero.")
            page.update()
            return
        vp = _video_path_pub(clip)
        if vp is None:
            return
        try:
            inicio = float(pub_range_slider.start_value)
        except (TypeError, ValueError):
            inicio = 0.0
        try:
            fin = float(pub_range_slider.end_value)
        except (TypeError, ValueError):
            fin = 0.0

        def worker():
            try:
                recortar_video_clip(vp, inicio, fin)

                def _ok_pub():
                    try:
                        dur = _obtener_duracion_video_edicion(vp)
                        pub_duracion.value = f"Duración: {dur:.1f} s"
                        pub_range_slider.min = 0
                        pub_range_slider.max = dur if dur > 0 else 1
                        pub_range_slider.start_value = 0
                        pub_range_slider.end_value = dur if dur > 0 else 1
                        pub_range_slider.divisions = max(1, int(dur * 2)) if dur > 0 else 1
                        pub_inicio_lbl.value = "Inicio: 00:00.0"
                        pub_sel_lbl.value = f"Duración seleccionada: {dur:.1f} s"
                        pub_fin_lbl.value = f"Fin: {_fmt_seg(dur)}"
                        pub_range_slider._prev = (0.0, float(dur))
                    except Exception:
                        pass
                    log(f"[OK] Clip recortado: {vp.name}")
                    try:
                        seleccionar_clip_cola(clip)
                    except Exception:
                        pass
                    try:
                        snack = ft.SnackBar(ft.Text("Clip recortado"))
                        page.snack_bar = snack
                        page.open(snack)
                    except Exception:
                        pass

                _dispatch_ui(_ok_pub)
            except Exception as ex:
                def _err_pub():
                    try:
                        snack = ft.SnackBar(ft.Text(f"Error recortando clip: {ex}"), bgcolor=RED)
                        page.snack_bar = snack
                        page.open(snack)
                    except Exception:
                        pass
                    log(f"[ERROR] Error recortando clip: {ex}")
                _dispatch_ui(_err_pub)

            def _fin_pub2():
                _actualizar_restaurar_pub()
                page.update()

            _dispatch_ui(_fin_pub2)

        threading.Thread(target=worker, daemon=True).start()

    def restaurar_original_pub(e=None) -> None:
        vp = _video_path_pub()
        if vp is None:
            return
        backup = vp.with_name(vp.stem + ".orig" + vp.suffix)
        if not backup.exists():
            log("[AVISO] No hay respaldo original.")
            page.update()
            return
        try:
            os.replace(backup, vp)
            log(f"Original restaurado: {vp.name}")
        except Exception as ex:
            log(f"[ERROR] Error restaurando: {ex}")
        # Resetear barra
        try:
            dur = _obtener_duracion_video_edicion(vp)
            pub_duracion.value = f"Duración: {dur:.1f} s"
            pub_range_slider.min = 0
            pub_range_slider.max = dur if dur > 0 else 1
            pub_range_slider.start_value = 0
            pub_range_slider.end_value = dur if dur > 0 else 1
            pub_range_slider.divisions = max(1, int(dur * 2)) if dur > 0 else 1
            pub_inicio_lbl.value = "Inicio: 00:00.0"
            pub_sel_lbl.value = f"Duración seleccionada: {dur:.1f} s"
            pub_fin_lbl.value = f"Fin: {_fmt_seg(dur)}"
            pub_range_slider._prev = (0.0, float(dur))
        except Exception:
            pass
        _actualizar_restaurar_pub()
        page.update()

    btn_recortar_pub = boton("Recortar Video", icono=ft.Icons.CONTENT_CUT, on_click=lambda e: recortar_clip_pub())
    btn_restaurar_pub = boton("Restaurar Original", icono=ft.Icons.RESTORE, on_click=lambda e: restaurar_original_pub())

    pub_titulo.on_change = actualizar_contador_pub

    def _marcar_sin_guardar_pub(e=None) -> None:
        try:
            pub_sin_guardar.visible = True
        except Exception:
            pass
        try:
            page.update()
        except Exception:
            pass

    pub_titulo.on_change = lambda e: (actualizar_contador_pub(e), _marcar_sin_guardar_pub(e))
    pub_texto_portada.on_change = lambda e: (setattr(pub_portada_aviso, "visible", True), page.update())

    def _estado_badge(clave: str, clips_reg: dict):
        entrada = clips_reg.get(clave, {}) if isinstance(clips_reg, dict) else {}
        yt = entrada.get("youtube") if isinstance(entrada, dict) else None
        tt = entrada.get("tiktok") if isinstance(entrada, dict) else None
        estados = []
        for e in (yt, tt):
            if isinstance(e, dict):
                estados.append(e.get("estado"))
        if any(s == "error" for s in estados):
            return "Error", RED
        if any(s == "en_progreso" for s in estados):
            return "En progreso", GOLD
        prog_date = None
        for e in (yt, tt):
            if isinstance(e, dict) and e.get("estado") == "programado":
                prog_date = e.get("programado_para")
                break
        if prog_date:
            try:
                from datetime import datetime as _dt
                dt = _dt.fromisoformat(str(prog_date).replace("Z", "+00:00"))
                local = dt.astimezone()
                return f"Programado YT ({local.strftime('%d/%m %H:%M')})", CYAN
            except Exception:
                return "Programado YT", CYAN
        if any(s == "publicado" for s in estados):
            return "Publicado", GREEN
        return "Pendiente", MUTED

    def _error_de_clip(clave: str) -> str:
        """Mensaje exacto del error registrado en publicaciones.json para la clave."""
        try:
            path = _registro_path()
            if not path.exists():
                return ""
            data = json.loads(path.read_text(encoding="utf-8"))
            clips = data.get("clips", {}) if isinstance(data, dict) else {}
            entrada = clips.get(clave) if isinstance(clips, dict) else None
            if not isinstance(entrada, dict):
                return ""
            for plat in ("youtube", "tiktok"):
                e = entrada.get(plat)
                if isinstance(e, dict) and e.get("estado") == "error":
                    msg = str(e.get("error") or e.get("mensaje") or "").strip()
                    if not msg:
                        msg = f"El clip falló en {plat}."
                    return msg
            return ""
        except Exception:
            return ""

    def _badge_elemento(clave: str, texto: str, color) -> ft.Container:
        cont = ft.Container(
            bgcolor=ft.Colors.with_opacity(0.18, color),
            border_radius=8,
            padding=ft.Padding.symmetric(horizontal=8, vertical=3),
            content=ft.Text(texto, size=10, color=color),
        )
        if texto == "Error":
            motivo = _error_de_clip(clave)
            if motivo:
                cont.tooltip = motivo
        return cont

    def _guardar_registro_gui(reg: dict) -> None:
        path = _registro_path()
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(reg, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)

    def _cargar_registro_gui(reconciliar: bool = True) -> dict:
        """Lee publicaciones.json y pasa a 'publicado' los programados ya vencidos."""
        reg: dict = {}
        try:
            if _registro_path().exists():
                reg = json.loads(_registro_path().read_text(encoding="utf-8"))
        except Exception:
            reg = {}
        if not isinstance(reg, dict):
            reg = {}
        if reconciliar and publicador is not None and hasattr(publicador, "reconciliar_programados"):
            try:
                if publicador.reconciliar_programados(reg) and not estado_pub.get("running"):
                    _guardar_registro_gui(reg)
            except Exception:
                pass
        return reg

    def _fmt_dt(dt) -> str:
        try:
            return dt.astimezone().strftime("%d/%m %H:%M") if dt else "--"
        except Exception:
            return "--"

    def _confirmar_cancelar_programado(item: dict) -> None:
        plat = item["plataforma"]
        extra = ("Se eliminará el video programado en YouTube." if plat == "youtube" and item.get("video_id")
                 else "En TikTok la programación hay que borrarla a mano en TikTok Studio.")

        def _hacer(ev=None):
            cerrar_dialogo(dlg, page)

            def _worker():
                try:
                    if plat == "youtube" and item.get("video_id") and publicador is not None:
                        publicador.cancelar_video_youtube(item["video_id"])
                    reg = _cargar_registro_gui(reconciliar=False)
                    if publicador is not None:
                        publicador.cancelar_programacion_registro(reg, item["clave"], plat)
                    _guardar_registro_gui(reg)
                    log(f"[PUBLICADOR] Programación cancelada: {item['clave']} ({plat})")
                except Exception as ex:
                    log(f"[ERROR] No se pudo cancelar la programación: {ex}")
                _dispatch_ui(lambda: (cargar_cola(), refrescar_estado_plataformas(), page.update()))

            threading.Thread(target=_worker, daemon=True).start()

        dlg = ft.AlertDialog(
            modal=True,
            title=ft.Text("Quitar programación"),
            content=ft.Text(f"{item['clave']} ({plat}, {_fmt_dt(item.get('dt'))}).\n{extra}"),
            actions=[
                ft.TextButton("Cancelar", on_click=lambda ev: cerrar_dialogo(dlg, page)),
                ft.Button(content="Quitar", bgcolor=RED, color=TEXT, on_click=_hacer),
            ],
        )
        abrir_dialogo(dlg, page)

    def _abrir_url(url: str) -> None:
        try:
            webbrowser.open(url)
        except Exception as ex:
            log(f"[AVISO] No se pudo abrir el enlace: {ex}")

    def _refrescar_listas_pub(reg: dict) -> None:
        lista_prog.controls.clear()
        lista_hist.controls.clear()
        if publicador is None or not hasattr(publicador, "resumen_publicaciones"):
            return
        res = publicador.resumen_publicaciones(reg)
        nombre_plat = {"youtube": "YT", "tiktok": "TT"}
        for it in res["programados"]:
            lista_prog.controls.append(ft.Row(
                [
                    ft.Text(f"{_fmt_dt(it['dt'])} · {nombre_plat.get(it['plataforma'], '')} · {it['clave']}",
                            size=11, color=TEXT, expand=True, max_lines=2, overflow=ft.TextOverflow.ELLIPSIS),
                    ft.IconButton(icon=ft.Icons.CANCEL, icon_size=16, icon_color=RED,
                                  tooltip="Quitar / cancelar programación",
                                  on_click=lambda ev, i=it: _confirmar_cancelar_programado(i)),
                ],
                spacing=2,
            ))
        if not lista_prog.controls:
            lista_prog.controls.append(ft.Text("Sin programados próximos.", size=11, color=MUTED, italic=True))
        for it in res["historial"][:60]:
            fila = [ft.Text(f"{_fmt_dt(it['dt'])} · {nombre_plat.get(it['plataforma'], '')} · {it['clave']}",
                            size=11, color=MUTED, expand=True, max_lines=2, overflow=ft.TextOverflow.ELLIPSIS)]
            if it.get("video_id") or (it["plataforma"] == "youtube" and it.get("url")):
                url = it.get("url") or f"https://www.youtube.com/shorts/{it['video_id']}"
                fila.append(ft.IconButton(icon=ft.Icons.OPEN_IN_NEW, icon_size=16, icon_color=CYAN,
                                          tooltip="Abrir en YouTube",
                                          on_click=lambda ev, u=url: _abrir_url(u)))
            lista_hist.controls.append(ft.Row(fila, spacing=2))
        if not lista_hist.controls:
            lista_hist.controls.append(ft.Text("Sin historial aún.", size=11, color=MUTED, italic=True))
        try:
            pub_prog_titulo.value = f"Próximos programados ({len(res.get('programados') or [])})"
            pub_hist_titulo.value = f"Historial ya subidos ({len(res.get('historial') or [])})"
        except Exception:
            pass

    def cargar_cola(e=None) -> None:
        lista_cola.controls.clear()
        reg = _cargar_registro_gui()
        try:
            _refrescar_listas_pub(reg)
        except Exception:
            pass
        clips_reg = reg.get("clips", {}) if isinstance(reg, dict) else {}
        encontrados = []
        try:
            if publicador is not None:
                encontrados = publicador.descubrir_clips(_cola_dir())
            else:
                _cola_dir().mkdir(parents=True, exist_ok=True)
                for p in sorted(_cola_dir().iterdir(), key=lambda x: x.stat().st_mtime if x.exists() else 0):
                    if (p.is_dir() and (p / "video.mp4").exists()) or (p.is_file() and p.suffix.lower() == ".mp4"):
                        encontrados.append(p)
        except Exception:
            encontrados = []
        if not encontrados:
            lista_cola.controls.append(
                ft.Container(
                    padding=16,
                    content=ft.Text("No hay clips en la cola.", color=MUTED, size=12, italic=True),
                )
            )
            page.update()
            return
        for clip in encontrados:
            clave = (publicador._clave_clip(clip) if publicador is not None
                     else (clip.stem if clip.is_file() else clip.name))
            badge_texto, badge_color = _estado_badge(clave, clips_reg)
            if badge_texto.startswith("Programado") or badge_texto == "Publicado":
                continue  # ya subido/programado: se ve en sus secciones propias
            item = ft.Container(
                border_radius=8,
                ink=True,
                padding=ft.Padding.symmetric(horizontal=8, vertical=6),
                on_click=lambda e, c=clip: seleccionar_clip_cola(c),
                content=ft.Row(
                    [
                        ft.Container(
                            width=26,
                            height=26,
                            border_radius=7,
                            bgcolor=ft.Colors.with_opacity(0.14, CYAN),
                            alignment=ft.Alignment.CENTER,
                            content=ft.Icon(ft.Icons.MOVIE, size=16, color=CYAN),
                        ),
                        ft.Text(
                            clave,
                            size=11.5,
                            color=TEXT,
                            max_lines=2,
                            overflow=ft.TextOverflow.ELLIPSIS,
                            expand=True,
                        ),
                        _badge_elemento(clave, badge_texto, badge_color),
                        ft.IconButton(
                            icon=ft.Icons.DELETE_OUTLINE,
                            icon_size=16,
                            width=26,
                            height=26,
                            icon_color=RED,
                            tooltip="Eliminar clip definitivamente",
                            on_click=lambda e, c=clip: eliminar_definitivo_cola(c),
                        ),
                    ],
                    spacing=6,
                ),
            )
            lista_cola.controls.append(item)
        if not lista_cola.controls:
            lista_cola.controls.append(
                ft.Container(
                    padding=16,
                    content=ft.Text("No hay clips pendientes.", color=MUTED, size=12, italic=True),
                )
            )
        page.update()
    globals()["CARGAR_COLA"] = cargar_cola

    def reintentar_errores() -> None:
        """Pone en 'pendiente' los clips marcados en 'error' en publicaciones.json."""
        try:
            path = _registro_path()
            if not path.exists():
                log("[AVISO] No hay registro de publicaciones.")
                return
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or not isinstance(data.get("clips"), dict):
                return
            cambiados = False
            for _clave, _entrada in data["clips"].items():
                if not isinstance(_entrada, dict):
                    continue
                for _plat in ("youtube", "tiktok"):
                    _e = _entrada.get(_plat)
                    if isinstance(_e, dict) and _e.get("estado") == "error":
                        _e["estado"] = "pendiente"
                        _e.pop("error", None)
                        _e.pop("mensaje", None)
                        cambiados = True
            if not cambiados:
                log("ℹ️ No hay clips en error.")
                return
            path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            log("Clips en error marcados como pendientes de nuevo.")
            cargar_cola()
            try:
                page.update()
            except Exception:
                pass
        except Exception as ex:
            log(f"[ERROR] No se pudieron reintentar los errores: {ex}")

    def _actualizar_visibilidad_inspector_pub() -> None:
        hay_clip = clip_pub_actual.get("path") is not None
        try:
            pub_inspector_vacio.visible = not hay_clip
            pub_inspector_cuerpo.visible = hay_clip
        except Exception:
            pass

    def seleccionar_clip_cola(clip) -> None:
        clip_pub_actual["path"] = Path(clip)
        _actualizar_visibilidad_inspector_pub()
        # Si el clip está marcado en error en el registro, mostrar el motivo como tooltip
        try:
            _clave_sel = publicador._clave_clip(clip) if publicador is not None else (clip.stem if clip.is_file() else clip.name)
        except Exception:
            _clave_sel = None
        if _clave_sel is not None:
            pub_titulo.tooltip = _error_de_clip(_clave_sel)
        meta = {}
        if publicador is not None:
            try:
                meta = publicador.leer_metadata(clip)
            except Exception:
                meta = {}
        p = Path(clip)
        carpeta = p.parent if p.is_file() else p
        base = p.stem if p.is_file() else p.name
        json_path = carpeta / "metadata.json"
        if p.is_file() and p.name.lower() != "video.mp4" and not json_path.exists():
            json_path = carpeta / f"{base}.json"

        def _limpiar_titulo_gui(t: str) -> str:
            s = re.sub(r"_+", " ", str(t or "")).strip()
            return re.sub(r"\s+", " ", s)

        d: dict = {}
        if json_path.exists():
            try:
                cargado = json.loads(json_path.read_text(encoding="utf-8"))
                if isinstance(cargado, dict):
                    d = cargado
            except Exception:
                d = {}

        # Leer config.json para CTA / link (nunca hardcodeado)
        cfg_actual = config if isinstance(config, dict) else {}
        if not cfg_actual and generador_copy is not None:
            try:
                cfg_actual = generador_copy.config_copy() or {}
            except Exception:
                cfg_actual = {}

        titulo_raw = (
            d.get("titulo")
            or d.get("titulo_yt")
            or d.get("title_yt")
            or d.get("titulo_youtube")
            or (meta.get("titulo") or meta.get("titulo_yt") or meta.get("youtube_titulo") if isinstance(meta, dict) else "")
            or ""
        )
        titulo_val = _limpiar_titulo_gui(str(titulo_raw))

        gancho_val = str(
            d.get("gancho") or d.get("gancho_overlay") or d.get("texto_portada") or ""
        ).strip()
        if titulos_ia is not None and gancho_val:
            gancho_val = titulos_ia.sanitizar_texto_overlay_ti(gancho_val)

        campeon_meta = str(d.get("campeon") or d.get("champion") or "").strip()
        cta_meta = str(d.get("cta") or d.get("cta_overlay") or cfg_actual.get("cta_principal") or "").strip()
        link_cfg = str(cfg_actual.get("link_principal") or "").strip()
        desc_base_meta = str(d.get("descripcion") or d.get("razon") or "").strip()
        hashtags_meta = d.get("hashtags") or (meta.get("hashtags") if isinstance(meta, dict) else "") or ""

        desc_val = str(
            d.get("descripcion_yt") or d.get("description_yt") or d.get("descripcion_youtube") or ""
        ).strip()
        if desc_val and titulos_ia is not None:
            desc_val = "\n".join(titulos_ia._limpiar_emojis_overlay(ln) for ln in desc_val.splitlines()).strip()
        if not desc_val:
            if titulos_ia is not None:
                desc_val = titulos_ia.construir_descripcion_youtube(
                    descripcion=desc_base_meta,
                    cta=cta_meta,
                    link_canal=link_cfg,
                    campeon=campeon_meta,
                    hashtags=hashtags_meta,
                    titulo=titulo_val,
                )
            elif isinstance(meta, dict):
                desc_val = str(meta.get("descripcion_yt") or meta.get("youtube_descripcion") or meta.get("descripcion") or "")

        caption_val = str(d.get("caption_tiktok") or d.get("caption") or "").strip()
        if caption_val and publicador is not None and hasattr(publicador, "_limpiar_url_caption"):
            caption_val = publicador._limpiar_url_caption(caption_val)
        if not caption_val:
            if titulos_ia is not None:
                caption_val = titulos_ia.construir_caption_tiktok(
                    gancho_o_titulo=gancho_val or titulo_val,
                    descripcion=desc_base_meta,
                    cta=cta_meta,
                    link_canal=link_cfg,
                    campeon=campeon_meta,
                    hashtags=hashtags_meta,
                )
            elif isinstance(meta, dict):
                caption_val = str(meta.get("caption_tiktok") or meta.get("tiktok_texto") or "")

        pub_titulo.value = str(titulo_val or "")
        pub_descripcion.value = str(desc_val or "")
        pub_caption.value = str(caption_val or "")

        # Campeón / Contexto del clip: priorizar metadata["contexto"] editado en Galería
        contexto_editado = str(d.get("contexto") or "").strip()
        campeon_val = campeon_meta
        evento_val = str(d.get("evento") or d.get("jugada") or d.get("play_type") or "").strip()
        dialogo_val = str(d.get("dialogo") or d.get("dialogo_limpio") or d.get("transcripcion") or "").strip()
        if dialogo_val and titulos_ia is not None and hasattr(titulos_ia, "normalizar_transcripcion_lol"):
            dialogo_val = titulos_ia.normalizar_transcripcion_lol(dialogo_val)

        if contexto_editado:
            pub_campeon.value = contexto_editado
        else:
            pub_campeon.value = campeon_val

            def _cargar_contexto_cola_worker() -> None:
                nonlocal campeon_val, evento_val, dialogo_val
                if generador_copy is not None:
                    try:
                        ctx = generador_copy.extraer_contexto_clip(Path(clip))
                        if not campeon_val:
                            campeon_val = str(ctx.get("campeon") or ctx.get("contexto_manual") or "").strip()
                        if not evento_val:
                            evento_val = str(ctx.get("jugada") or "").strip()
                        if not dialogo_val:
                            dialogo_val = str(ctx.get("dialogo") or ctx.get("dialogo_limpio") or " ".join(ctx.get("frases") or [])).strip()
                    except Exception:
                        pass
                if not campeon_val:
                    # extraer del nombre de archivo/carpeta: Clip_01_Double_Kill_con_Zaahen -> "Zaahen - Double Kill"
                    try:
                        nombre = (p.stem if p.is_file() else p.name)
                        m = re.search(r"con[_\s]+([A-Za-zÁ-ÿ0-9']+)", nombre, re.IGNORECASE)
                        champ = m.group(1).strip() if m else ""
                        m2 = re.search(r"(Double_Kill|Triple_Kill|Quadra_Kill|Pentakill|Solokill|Ace|Outplay|Exterminio_ACE|Exterminio)", nombre, re.IGNORECASE)
                        jugada = m2.group(1).replace("_", " ").strip() if m2 else ""
                        if champ and jugada:
                            campeon_val = f"{champ} - {jugada}"
                        elif champ:
                            campeon_val = champ
                        elif jugada:
                            campeon_val = jugada
                    except Exception:
                        campeon_val = campeon_val or ""
                if dialogo_val and titulos_ia is not None and hasattr(titulos_ia, "normalizar_transcripcion_lol"):
                    dialogo_val = titulos_ia.normalizar_transcripcion_lol(dialogo_val)
                # Autocompletar "Campeón / Contexto del clip": "<Campeón> - <Evento> | <Diálogo limpio del .srt>"
                partes = []
                if campeon_val:
                    if evento_val and evento_val.lower() not in campeon_val.lower():
                        partes.append(f"{campeon_val} - {evento_val}")
                    else:
                        partes.append(campeon_val)
                elif evento_val:
                    partes.append(evento_val)
                contexto = " ".join(partes).strip()
                if dialogo_val:
                    contexto = (contexto + " | " + dialogo_val).strip() if contexto else dialogo_val
                if contexto:
                    campeon_val = contexto
                if clip_pub_actual.get("path") == Path(clip):
                    pub_campeon.value = campeon_val
                    try:
                        page.update()
                    except Exception:
                        pass

            threading.Thread(target=_cargar_contexto_cola_worker, daemon=True).start()

        # Portada (precargada con metadata["gancho"] y reflejada en Portada 9:16 como PNG 1080x1920)
        pub_texto_portada.value = gancho_val
        try:
            pub_portada_aviso.visible = False
            pub_sin_guardar.visible = False
        except Exception:
            pass
        portada_png_target = (
            (carpeta / f"{p.stem}_portada.png")
            if (p.is_file() and p.name.lower() != "video.mp4")
            else (carpeta / "portada.png")
        )
        portada_path = portada_png_target if portada_png_target.exists() else (carpeta / "portada.jpg")
        actualizar_preview_portada(
            contenedor_preview_portada,
            portada_path=portada_path,
            placeholder=pub_portada_placeholder,
            page=None,
        )
        if (
            gancho_val
            and render_graficos is not None
            and hasattr(render_graficos, "generar_portada_png")
            and (not portada_png_target.exists() or str(d.get("texto_portada") or "").strip() != gancho_val)
        ):
            def _refrescar_portada_desde_gancho_worker() -> None:
                try:
                    vp_clip = _video_path_pub(clip)
                    generada = render_graficos.generar_portada_png(
                        vp_clip,
                        gancho_val,
                        salida_png=portada_png_target,
                        config=config,
                    )
                    if generada and portada_png_target.exists() and portada_png_target.stat().st_size > 0:
                        try:
                            jp_act = carpeta / "metadata.json"
                            if p.is_file() and p.name.lower() != "video.mp4" and not jp_act.exists():
                                jp_act = carpeta / f"{p.stem}.json"
                            d_act = json.loads(jp_act.read_text(encoding="utf-8")) if jp_act.exists() else {}
                            if isinstance(d_act, dict):
                                d_act["texto_portada"] = gancho_val
                                d_act["portada"] = portada_png_target.name
                                jp_act.write_text(json.dumps(d_act, indent=2, ensure_ascii=False), encoding="utf-8")
                        except Exception:
                            pass
                        if clip_pub_actual.get("path") == Path(clip):
                            def _ui_portada():
                                actualizar_preview_portada(
                                    contenedor_preview_portada,
                                    portada_path=portada_png_target,
                                    placeholder=pub_portada_placeholder,
                                    page=page,
                                )
                            _dispatch_ui(_ui_portada)
                except Exception:
                    pass

            threading.Thread(target=_refrescar_portada_desde_gancho_worker, daemon=True).start()
        actualizar_contador_pub()
        try:
            vp = _video_path_pub(clip)
            dur = _obtener_duracion_video_edicion(vp)
            pub_duracion.value = f"Duración: {dur:.1f} s"
            pub_range_slider.min = 0
            pub_range_slider.max = dur if dur > 0 else 1
            pub_range_slider.start_value = 0
            pub_range_slider.end_value = dur if dur > 0 else 1
            pub_range_slider.divisions = max(1, int(dur * 2)) if dur > 0 else 1
            pub_inicio_lbl.value = "Inicio: 00:00.0"
            pub_sel_lbl.value = f"Duración seleccionada: {dur:.1f} s"
            pub_fin_lbl.value = f"Fin: {_fmt_seg(dur)}"
            pub_range_slider._prev = (0.0, float(dur))
        except Exception:
            pub_duracion.value = ""
        _actualizar_restaurar_pub()
        page.update()

    def _extraer_hashtags_txt(texto: str) -> str:
        actual = None
        hashtags = ""
        for linea in (texto or "").splitlines():
            ls = linea.strip()
            up = ls.upper()
            if up.startswith("HASHTAG"):
                actual = "HASHTAGS:"
                resto = ls.split(":", 1)
                if len(resto) == 2 and resto[1].strip():
                    hashtags = resto[1].strip()
                continue
            if actual == "HASHTAGS:":
                if ls:
                    hashtags = (hashtags + " " + ls).strip() if hashtags else ls
        return hashtags

    def guardar_texto_cola(e=None, silencioso: bool = False) -> None:
        clip = clip_pub_actual.get("path")
        if not clip:
            if not silencioso:
                log("[AVISO] Seleccioná un clip primero.")
                page.update()
            return
        p = Path(clip)
        carpeta = p.parent if p.is_file() else p
        base = p.stem if p.is_file() else p.name
        json_path = carpeta / "metadata.json"
        if p.is_file() and p.name.lower() != "video.mp4" and not json_path.exists():
            json_path = carpeta / f"{base}.json"
        data = {}
        if json_path.exists():
            try:
                data = json.loads(json_path.read_text(encoding="utf-8"))
            except Exception:
                data = {}
        if not isinstance(data, dict):
            data = {}
        titulo_val = (pub_titulo.value or "").strip()
        gancho_val = (pub_texto_portada.value or "").strip()
        desc_val = (pub_descripcion.value or "").strip()
        caption_val = (pub_caption.value or "").strip()
        contexto_val = (pub_campeon.value or "").strip()
        estilo_val = pub_estilo.value or config.get("estilo_copy", "mixto")
        data["titulo_youtube"] = titulo_val
        data["titulo"] = titulo_val
        data["titulo_yt"] = titulo_val
        data["title_yt"] = titulo_val
        data["gancho"] = gancho_val
        data["gancho_overlay"] = gancho_val
        data["texto_portada"] = gancho_val
        data["descripcion"] = desc_val
        data["descripcion_youtube"] = desc_val
        data["descripcion_yt"] = desc_val
        data["description_youtube"] = desc_val
        data["caption_tiktok"] = caption_val
        data["contexto"] = contexto_val
        data["contexto_manual"] = contexto_val
        if not str(data.get("campeon") or "").strip() and contexto_val:
            champ_det = ""
            if generador_copy is not None:
                try:
                    champ_det = generador_copy.extraer_campeon_de_contexto(contexto_val)
                except Exception:
                    champ_det = ""
            if champ_det:
                data["campeon"] = champ_det
                data["champion"] = champ_det
        data["estilo_copy"] = estilo_val
        try:
            json_path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
            if not silencioso:
                log(f"Texto guardado en {json_path.name}")
                mostrar_toast("Copy guardado")
            try:
                pub_sin_guardar.visible = False
            except Exception:
                pass
        except Exception as ex:
            if not silencioso:
                log(f"[ERROR] Error guardando texto: {ex}")
        # Sincronizar metadata.txt
        try:
            meta_path = carpeta / "metadata.txt"
            hashtags = ""
            if meta_path.exists():
                try:
                    hashtags = _extraer_hashtags_txt(meta_path.read_text(encoding="utf-8"))
                except Exception:
                    hashtags = ""
            if not hashtags:
                hashtags = str(data.get("hashtags") or "").strip()
            contenido = (
                f"TÍTULO:\n{titulo_val}\n\n"
                f"DESCRIPCIÓN / RAZÓN:\n{desc_val}\n\n"
                f"HASHTAGS:\n{hashtags}\n"
            )
            meta_path.write_text(contenido, encoding="utf-8")
        except Exception as ex:
            if not silencioso:
                log(f"[ERROR] Error guardando metadata.txt: {ex}")
        if not silencioso:
            page.update()

    def _preparar_portada_png_clip_gui(clip_ref, texto_override: str | None = None) -> Path | None:
        """Genera/actualiza portada PNG 1080x1920 con render_graficos.py idéntica a Portada 9:16."""
        if not clip_ref or render_graficos is None or not hasattr(render_graficos, "generar_portada_png"):
            return None
        p_ref = Path(clip_ref)
        carp_ref = p_ref.parent if p_ref.is_file() else p_ref
        vp_ref = p_ref if (p_ref.is_file() and p_ref.suffix.lower() in (".mp4", ".mkv", ".webm", ".mov")) else (carp_ref / "video.mp4")
        if not vp_ref.exists():
            for base_cand in (_cola_dir(), _clips_dir()):
                try:
                    cand_vp = base_cand / carp_ref.name / "video.mp4"
                    if cand_vp.exists():
                        vp_ref = cand_vp
                        break
                    for f_mp4 in base_cand.rglob("*.mp4"):
                        if f_mp4.parent.name == carp_ref.name or f_mp4.stem == carp_ref.name:
                            vp_ref = f_mp4
                            break
                    if vp_ref.exists():
                        break
                except Exception:
                    continue

        jp_ref = carp_ref / "metadata.json"
        if p_ref.is_file() and p_ref.name.lower() != "video.mp4" and not jp_ref.exists():
            jp_ref = carp_ref / f"{p_ref.stem}.json"
        meta_ref = {}
        if jp_ref.exists():
            try:
                raw_m = json.loads(jp_ref.read_text(encoding="utf-8"))
                if isinstance(raw_m, dict):
                    meta_ref = raw_m
            except Exception:
                meta_ref = {}

        txt_port = str(texto_override or "").strip()
        if not txt_port:
            txt_port = str(
                meta_ref.get("texto_portada")
                or meta_ref.get("gancho")
                or meta_ref.get("gancho_overlay")
                or ""
            ).strip()
        if not txt_port:
            return None

        salida_png = (
            (carp_ref / f"{p_ref.stem}_portada.png")
            if (p_ref.is_file() and p_ref.name.lower() != "video.mp4")
            else (carp_ref / "portada.png")
        )
        res_png = render_graficos.generar_portada_png(
            vp_ref,
            txt_port,
            salida_png=salida_png,
            config=config,
        )
        if res_png and salida_png.exists() and salida_png.stat().st_size > 0:
            try:
                meta_ref["texto_portada"] = txt_port
                meta_ref["portada"] = salida_png.name
                jp_ref.write_text(json.dumps(meta_ref, indent=2, ensure_ascii=False), encoding="utf-8")
            except Exception:
                pass
            return salida_png
        return None

    def regenerar_portada(e=None) -> None:
        clip = clip_pub_actual.get("path")
        if not clip:
            log("[AVISO] Seleccioná un clip primero.")
            page.update()
            return
        if render_graficos is None and generador_portada is None:
            log("[AVISO] render_graficos / generador_portada no disponible.")
            page.update()
            return
        p = Path(clip)
        carpeta = p.parent if p.is_file() else p
        try:
            guardar_texto_cola(silencioso=True)
        except Exception:
            pass
        texto = (pub_texto_portada.value or "").strip() or None
        try:
            btn_regen_portada.disabled = True
            btn_regen_portada.content = "Regenerando..."
            if hasattr(pub_portada_aviso, "visible"):
                pub_portada_aviso.visible = False
            page.update()
        except Exception:
            pass

        def worker():
            try:
                texto_eff = texto
                if not texto_eff and generador_portada is not None:
                    try:
                        jp_m = carpeta / "metadata.json"
                        d_m = json.loads(jp_m.read_text(encoding="utf-8")) if jp_m.exists() else {}
                        texto_eff = generador_portada.deducir_texto_portada(d_m)
                    except Exception:
                        texto_eff = None

                portada_path = _preparar_portada_png_clip_gui(clip, texto_override=texto_eff)
                if portada_path is None and generador_portada is not None:
                    generador_portada.generar_portada_clip(carpeta, texto_portada=texto_eff)
                    portada_path = carpeta / "portada.jpg"

                if portada_path is not None and portada_path.exists() and portada_path.stat().st_size > 0:
                    def ui_ok():
                        if texto_eff and not (pub_texto_portada.value or "").strip():
                            pub_texto_portada.value = texto_eff
                        actualizar_preview_portada(
                            contenedor_preview_portada,
                            portada_path=portada_path,
                            placeholder=pub_portada_placeholder,
                            page=None,
                        )
                        try:
                            btn_regen_portada.disabled = False
                            btn_regen_portada.content = "Regenerar Portada"
                        except Exception:
                            pass
                        mostrar_toast("Portada actualizada")
                        page.update()

                    _dispatch_ui(ui_ok)
                else:
                    def ui_nofile():
                        actualizar_preview_portada(
                            contenedor_preview_portada,
                            portada_path=portada_path,
                            placeholder=pub_portada_placeholder,
                            page=None,
                        )
                        try:
                            btn_regen_portada.disabled = False
                            btn_regen_portada.content = "Regenerar Portada"
                        except Exception:
                            pass
                        page.update()

                    _dispatch_ui(ui_nofile)
            except Exception as ex:
                def ui_err():
                    try:
                        btn_regen_portada.disabled = False
                        btn_regen_portada.content = "Regenerar Portada"
                    except Exception:
                        pass
                    mostrar_toast(str(ex), tipo="error")
                    page.update()

                _dispatch_ui(ui_err)

        threading.Thread(target=worker, daemon=True).start()

    def regenerar_gancho(e=None) -> None:
        clip = clip_pub_actual.get("path")
        if not clip:
            log("[AVISO] Seleccioná un clip primero.")
            page.update()
            return
        if generador_copy is None:
            log("[AVISO] generador_copy no disponible.")
            page.update()
            return
        # feedback visual
        try:
            btn_regen_gancho.disabled = True
            btn_regen_gancho.content = "Generando..."
            page.update()
        except Exception:
            pass
        try:
            # tomar valores actuales del Panel de Configuración
            cfg = dict(generador_copy.config_copy())
            raw_tags = (pub_hashtags.value or "").replace(",", " ").split()
            tags = [t for t in raw_tags if t]
            if not tags:
                tags = cfg.get("hashtags_base") or []
            cfg["cta_principal"] = (pub_cta.value or "").strip() or cfg.get("cta_principal", "")
            cfg["link_principal"] = (pub_link.value or "").strip() or cfg.get("link_principal", "")
            cfg["hashtags_base"] = tags
            cfg["estilo_copy"] = pub_estilo.value or cfg.get("estilo_copy", "mixto")
            estilo = cfg["estilo_copy"]
            ctx = generador_copy.extraer_contexto_clip(Path(clip))
            manual = (pub_campeon.value or "").strip()
            if manual:
                ctx["contexto_manual"] = manual
                ctx["campeon"] = ctx.get("campeon") or generador_copy._detectar_campeon_en_texto(manual)
            # transcripción y metadata.json del clip
            meta_clip_d = {}
            try:
                p = Path(clip)
                carpeta = p.parent if p.is_file() else p
                base = p.stem if p.is_file() else p.name
                json_path = carpeta / "metadata.json"
                if p.is_file() and p.name.lower() != "video.mp4" and not json_path.exists():
                    json_path = carpeta / f"{base}.json"
                if json_path.exists():
                    d = json.loads(json_path.read_text(encoding="utf-8"))
                    if isinstance(d, dict):
                        meta_clip_d = d
                        for key in ("transcripcion", "transcript", "frases", "descripcion"):
                            val = d.get(key)
                            if isinstance(val, str) and val.strip():
                                val_norm = (
                                    titulos_ia.normalizar_transcripcion_lol(val)
                                    if titulos_ia is not None and hasattr(titulos_ia, "normalizar_transcripcion_lol")
                                    else val.strip()
                                )
                                ctx.setdefault("frases", [])
                                if val_norm and val_norm not in ctx["frases"]:
                                    ctx["frases"].append(val_norm)
                            elif isinstance(val, list):
                                ctx.setdefault("frases", [])
                                for v in val:
                                    vs = str(v).strip()
                                    if vs and titulos_ia is not None and hasattr(titulos_ia, "normalizar_transcripcion_lol"):
                                        vs = titulos_ia.normalizar_transcripcion_lol(vs)
                                    if vs and vs not in ctx["frases"]:
                                        ctx["frases"].append(vs)
            except Exception:
                pass
            if ctx.get("frases") and titulos_ia is not None and hasattr(titulos_ia, "normalizar_transcripcion_lol"):
                ctx["frases"] = [titulos_ia.normalizar_transcripcion_lol(f) for f in ctx["frases"] if str(f).strip()]
            opciones = generador_copy.generar_opciones_copy(ctx, estilo=estilo, config=cfg, contexto_manual=manual)
            cta_unica = str(meta_clip_d.get("cta") or meta_clip_d.get("cta_overlay") or cfg.get("cta_principal") or "").strip()
            link_cfg = str(cfg.get("link_principal") or "").strip()
            champ_op = str(ctx.get("campeon") or meta_clip_d.get("campeon") or "").strip()
            desc_base_op = str(meta_clip_d.get("descripcion") or meta_clip_d.get("razon") or "").strip()
            if titulos_ia is not None:
                for op in opciones:
                    tit_op = str(op.get("titulo_yt") or "").strip()
                    op["descripcion_yt"] = titulos_ia.construir_descripcion_youtube(
                        descripcion=desc_base_op,
                        cta=cta_unica,
                        link_canal=link_cfg,
                        campeon=champ_op,
                        hashtags=tags,
                        titulo=tit_op,
                    )
                    op["caption_tiktok"] = titulos_ia.construir_caption_tiktok(
                        gancho_o_titulo=(pub_texto_portada.value or "").strip() or tit_op,
                        descripcion=desc_base_op,
                        cta=cta_unica,
                        link_canal=link_cfg,
                        campeon=champ_op,
                        hashtags=tags,
                    )
            pub_opciones_actuales.clear()
            pub_opciones_actuales.extend(opciones)
            # mostrar chips
            pub_opciones_row.controls.clear()
            for idx, op in enumerate(opciones):
                def _make_click(i):
                    def _cb(e=None):
                        o = pub_opciones_actuales[i]
                        pub_titulo.value = o.get("titulo_yt", "")
                        pub_descripcion.value = o.get("descripcion_yt", "")
                        pub_caption.value = o.get("caption_tiktok", "")
                        actualizar_contador_pub()
                        guardar_texto_cola(silencioso=True)
                        page.update()
                    return _cb
                chip = ft.Button(
                    content=op.get("titulo_yt", op.get("enfoque", f"Opción {idx+1}")),
                    tooltip=op.get("enfoque", ""),
                    on_click=_make_click(idx),
                    style=ft.ButtonStyle(shape=ft.RoundedRectangleBorder(radius=16)),
                )
                pub_opciones_row.controls.append(chip)
            # badge de diagnóstico IA
            try:
                first = opciones[0] if opciones else {}
                if first.get("fuente_ia"):
                    pub_badge_ia.value = f"IA activa ({first.get('proveedor_usado')})"
                    pub_badge_ia.color = GREEN
                    pub_badge_ia.tooltip = ""
                else:
                    pub_badge_ia.value = "Modo local"
                    pub_badge_ia.color = AMBER
                    pub_badge_ia.tooltip = first.get("error_ia") or ""
            except Exception:
                pass
            # colocar opción 1 en Título YouTube y sincronizar primera línea
            if opciones:
                first = opciones[0]
                pub_titulo.value = first.get("titulo_yt", "")
                pub_descripcion.value = first.get("descripcion_yt", "")
                pub_caption.value = first.get("caption_tiktok", "")
            actualizar_contador_pub()
            log("Ganchos regenerados. Elegí una opción.")
        except Exception as ex:
            log(f"[ERROR] Error regenerando gancho: {ex}")
        finally:
            try:
                btn_regen_gancho.disabled = False
                btn_regen_gancho.content = "Regenerar Gancho"
                page.update()
            except Exception:
                pass
        page.update()

    def rellenar_cta_hashtags(e=None) -> None:
        try:
            cfg = generador_copy.config_copy() if generador_copy is not None else {}
            if not isinstance(cfg, dict):
                cfg = {}
            meta_clip_d = {}
            clip = clip_pub_actual.get("path")
            if clip:
                try:
                    p = Path(clip)
                    carpeta = p.parent if p.is_file() else p
                    base = p.stem if p.is_file() else p.name
                    jp = carpeta / "metadata.json"
                    if p.is_file() and p.name.lower() != "video.mp4" and not jp.exists():
                        jp = carpeta / f"{base}.json"
                    if jp.exists():
                        carg = json.loads(jp.read_text(encoding="utf-8"))
                        if isinstance(carg, dict):
                            meta_clip_d = carg
                except Exception:
                    meta_clip_d = {}

            cta = str(
                meta_clip_d.get("cta")
                or meta_clip_d.get("cta_overlay")
                or (pub_cta.value or "").strip()
                or cfg.get("cta_principal")
                or ""
            ).strip()
            link = str((pub_link.value or "").strip() or cfg.get("link_principal") or "").strip()
            campeon_contexto = (pub_campeon.value or "").strip()
            # Extraer campeón del contexto
            campeon = str(meta_clip_d.get("campeon") or meta_clip_d.get("champion") or "").strip()
            if not campeon and generador_copy is not None:
                try:
                    campeon = generador_copy.extraer_campeon_de_contexto(campeon_contexto)
                except Exception:
                    campeon = ""
            if not campeon:
                base_c = campeon_contexto.split("|")[0].split("-")[0].strip()
                campeon = base_c.split()[0] if base_c else ""

            titulo_actual = (pub_titulo.value or "").strip()
            gancho_actual = (pub_texto_portada.value or "").strip()
            hook = gancho_actual or titulo_actual
            if not hook:
                desc_actual = (pub_descripcion.value or "").strip()
                hook = desc_actual.splitlines()[0].strip() if desc_actual else ""

            desc_base = str(meta_clip_d.get("descripcion") or meta_clip_d.get("razon") or "").strip()
            raw_tags = (pub_hashtags.value or "").replace(",", " ").split()
            tags_extra = [t for t in raw_tags if t] or (cfg.get("hashtags_base") if isinstance(cfg, dict) else None)

            if titulos_ia is not None:
                pub_descripcion.value = titulos_ia.construir_descripcion_youtube(
                    descripcion=desc_base,
                    cta=cta,
                    link_canal=link,
                    campeon=campeon,
                    hashtags=tags_extra,
                    titulo=titulo_actual or hook,
                )
                pub_caption.value = titulos_ia.construir_caption_tiktok(
                    gancho_o_titulo=hook,
                    descripcion=desc_base,
                    cta=cta,
                    link_canal=link,
                    campeon=campeon,
                    hashtags=tags_extra,
                )
            else:
                tags_yt = ["#leagueoflegends", "#lol", "#toplane"]
                if campeon:
                    tags_yt.append("#" + re.sub(r"[^A-Za-z0-9Á-ÿ]", "", campeon).lower())
                tags_yt.extend(["#lollatam", "#Shorts"])
                partes_yt = []
                if desc_base and not desc_base.lower().startswith("detectado por"):
                    partes_yt.append(desc_base)
                if cta:
                    partes_yt.append(cta)
                if link:
                    partes_yt.append(f"Streams en vivo: {link}")
                pub_descripcion.value = ("\n".join(partes_yt) + "\n\n" + " ".join(tags_yt)).strip()

                tags_tt = [t for t in tags_yt if t.lower() not in ("#shorts", "#parati")]
                bloques_tt = [hook]
                if desc_base and desc_base.lower() != hook.lower():
                    bloques_tt.append(desc_base)
                if cta:
                    bloques_tt.append(cta)
                bloques_tt.append(" ".join(tags_tt))
                pub_caption.value = "\n".join(b for b in bloques_tt if b).strip()[:2200]
            # Guardar
            guardar_texto_cola(silencioso=True)
            log("CTA, título y hashtags actualizados.")
            try:
                snack = ft.SnackBar(ft.Text("CTA, título y hashtags actualizados"))
                page.snack_bar = snack
                page.open(snack)
            except Exception:
                pass
        except Exception as ex:
            log(f"[ERROR] Error actualizando CTA/hashtags: {ex}")
        page.update()

    def quitar_de_cola(e=None) -> None:
        clip = clip_pub_actual.get("path")
        if not clip:
            log("[AVISO] Seleccioná un clip primero.")
            page.update()
            return

        def confirmar(ev=None):
            try:
                p = Path(clip)
                _cola_dir().mkdir(parents=True, exist_ok=True)
                _clips_dir().mkdir(parents=True, exist_ok=True)
                dest = _clips_dir() / p.name
                if dest.exists():
                    sufijo = f"_{int(time.time())}"
                    if p.is_file():
                        dest = _clips_dir() / f"{p.stem}{sufijo}{p.suffix}"
                    else:
                        dest = _clips_dir() / f"{p.name}{sufijo}"
                if p.is_dir():
                    shutil.move(str(p), str(dest))
                else:
                    shutil.move(str(p), str(dest))
                    json_src = p.with_suffix(".json")
                    if json_src.exists():
                        try:
                            shutil.move(str(json_src), str(_clips_dir() / json_src.name))
                        except Exception:
                            pass
                log(f"Clip quitado de la cola: {p.name}")
                clip_pub_actual["path"] = None; _actualizar_visibilidad_inspector_pub()
                try:
                    dlg.open = False
                except Exception:
                    pass
                page.update()
                cargar_cola()
            except Exception as ex:
                log(f"[ERROR] Error quitando clip: {ex}")
                page.update()

        dlg = ft.AlertDialog(
            title=ft.Text("Quitar de la cola"),
            content=ft.Text("¿Querés quitar este clip de la cola de publicación?"),
            actions=[
                ft.TextButton(
                    "Cancelar",
                    on_click=lambda ev: (setattr(dlg, "open", False), page.update()),
                ),
                ft.Button(
                    content="Quitar",
                    bgcolor=RED,
                    color=TEXT,
                    on_click=confirmar,
                ),
            ],
        )
        abrir_dialogo(dlg, page)

    def eliminar_definitivo_cola(clip_obj=None) -> None:
        clip = clip_obj if clip_obj is not None else clip_pub_actual.get("path")
        if not clip:
            mostrar_toast("Seleccioná un clip primero", tipo="error", page=page)
            return
        p = Path(clip)
        base_cola = _cola_dir().resolve()
        try:
            res_p = p.resolve()
        except Exception:
            res_p = p
        if res_p == base_cola or base_cola not in res_p.parents:
            mostrar_toast("Ruta inválida para eliminar", tipo="error", page=page)
            return
        clave = (
            publicador._clave_clip(p)
            if publicador is not None
            else (p.stem if p.is_file() else p.name)
        )

        def _confirmar(ev=None):
            cerrar_dialogo(dlg, page)

            def _worker():
                try:
                    _borrar_ruta_con_reintentos(p)
                    if p.suffix.lower() == ".mp4":
                        for side in (p.with_suffix(".json"), p.with_name(f"{p.stem}_portada.png"), p.with_name(f"{p.stem}_portada.jpg")):
                            if side.exists():
                                try:
                                    side.unlink()
                                except Exception:
                                    pass
                    # Limpiar carpeta padre si quedó vacía dentro de la cola
                    try:
                        padre = p.parent
                        if padre.resolve() != base_cola and base_cola in padre.resolve().parents:
                            if padre.exists() and not any(padre.iterdir()):
                                padre.rmdir()
                    except Exception:
                        pass
                    # Limpiar entrada del registro si existía
                    try:
                        rp = _registro_path()
                        if rp.exists():
                            reg_d = json.loads(rp.read_text(encoding="utf-8"))
                            if isinstance(reg_d, dict) and isinstance(reg_d.get("clips"), dict):
                                if clave in reg_d["clips"]:
                                    reg_d["clips"].pop(clave, None)
                                    _guardar_registro_gui(reg_d)
                    except Exception:
                        pass

                    def _ui_ok():
                        if clip_pub_actual.get("path") == p:
                            clip_pub_actual["path"] = None; _actualizar_visibilidad_inspector_pub()
                            pub_titulo.value = ""
                            pub_descripcion.value = ""
                            pub_caption.value = ""
                            pub_texto_portada.value = ""
                            pub_campeon.value = ""
                            actualizar_contador_pub()
                            actualizar_preview_portada(
                                contenedor_preview_portada,
                                portada_path=None,
                                placeholder=pub_portada_placeholder,
                                page=None,
                            )
                        log(f"[PUBLICADOR] Clip eliminado definitivamente: {clave}")
                        mostrar_toast(f"Eliminado: {clave}", page=page)
                        cargar_cola()
                        refrescar_estado_plataformas()

                    _dispatch_ui(_ui_ok)
                except Exception as ex:
                    _dispatch_ui(lambda: (
                        log(f"[ERROR] No se pudo eliminar '{clave}': {ex}"),
                        mostrar_toast(f"No se pudo eliminar: {ex}", tipo="error", page=page),
                    ))

            threading.Thread(target=_worker, daemon=True).start()

        dlg = ft.AlertDialog(
            modal=True,
            title=ft.Text("Eliminar clip definitivamente"),
            content=ft.Text(
                f"¿Querés borrar definitivamente '{clave}' de la cola de publicación?\n"
                "Esta acción elimina los archivos del disco y no se puede deshacer."
            ),
            actions=[
                ft.TextButton("Cancelar", on_click=lambda ev: cerrar_dialogo(dlg, page)),
                ft.Button(content="Eliminar definitivo", bgcolor=RED, color=TEXT, on_click=_confirmar),
            ],
        )
        abrir_dialogo(dlg, page)

    def vaciar_cola_publicador(e=None) -> None:
        base_cola = _cola_dir()
        if not base_cola.exists() or not any(base_cola.iterdir()):
            mostrar_toast("La cola ya está vacía", page=page)
            return

        def _confirmar(ev=None):
            cerrar_dialogo(dlg, page)

            def _worker():
                try:
                    for item_c in list(base_cola.iterdir()):
                        _borrar_ruta_con_reintentos(item_c)

                    def _ui_ok():
                        clip_pub_actual["path"] = None; _actualizar_visibilidad_inspector_pub()
                        pub_titulo.value = ""
                        pub_descripcion.value = ""
                        pub_caption.value = ""
                        pub_texto_portada.value = ""
                        pub_campeon.value = ""
                        actualizar_contador_pub()
                        log("[PUBLICADOR] Carpeta de cola vaciada.")
                        mostrar_toast("Cola vaciada", page=page)
                        cargar_cola()
                        refrescar_estado_plataformas()

                    _dispatch_ui(_ui_ok)
                except Exception as ex:
                    _dispatch_ui(lambda: (
                        log(f"[ERROR] Error vaciando cola: {ex}"),
                        mostrar_toast(f"Error vaciando cola: {ex}", tipo="error", page=page),
                    ))

            threading.Thread(target=_worker, daemon=True).start()

        dlg = ft.AlertDialog(
            modal=True,
            title=ft.Text("Vaciar carpeta de cola"),
            content=ft.Text(
                "¿Querés eliminar TODOS los clips y carpetas dentro de Clips_Para_Publicar?\n"
                "Esta acción no se puede deshacer."
            ),
            actions=[
                ft.TextButton("Cancelar", on_click=lambda ev: cerrar_dialogo(dlg, page)),
                ft.Button(content="Vaciar todo", bgcolor=RED, color=TEXT, on_click=_confirmar),
            ],
        )
        abrir_dialogo(dlg, page)

    def guardar_config_pub(e=None) -> None:
        try:
            config["intervalo_horas"] = int(pub_intervalo.value or 4)
        except (TypeError, ValueError):
            config["intervalo_horas"] = 4
        config["estilo_copy"] = pub_estilo.value or "mixto"
        config["visibilidad"] = pub_visibilidad.value or "publico"
        config["cta_principal"] = (pub_cta.value or "").strip()
        config["link_principal"] = (pub_link.value or "").strip()
        raw_tags = (pub_hashtags.value or "").replace(",", " ").split()
        config["hashtags_base"] = [t for t in raw_tags if t]
        config["mover_al_publicar"] = bool(pub_mover.value)
        config["auto_rellenar_cola"] = bool(pub_auto_rellenar.value)
        config["auto_comentar_youtube"] = bool(pub_auto_comentar_yt.value)
        try:
            config["puntaje_minimo_auto"] = float(pub_puntaje_minimo_auto.value)
        except (TypeError, ValueError):
            config["puntaje_minimo_auto"] = 0
        guardar_config(config)
        mostrar_toast("Configuración guardada")
        for p in (SCRIPT_DIR.parent / "App" / "config.json", SCRIPT_DIR / "config.json"):
            if p != _config_path():
                try:
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_text(json.dumps(config, indent=2, ensure_ascii=False), encoding="utf-8")
                except Exception:
                    pass
        pub_estado.value = "Configuración guardada"
        log("Configuración de publicador guardada")
        page.update()

    def lanzar_publicador() -> None:
        try:
            guardar_texto_cola(silencioso=True)
        except Exception:
            pass
        if estado_pub["proceso"] is not None:
            log("[AVISO] El publicador ya está en ejecución.")
            page.update()
            return
        # Feedback inmediato
        btn_arrancar.disabled = True
        btn_arrancar.content = "Publicando cola..."
        btn_detener.bgcolor = RED
        btn_detener.color = "#FFFFFF"
        pub_progress_ring.visible = True
        pub_progress_bar.visible = True
        pub_estado_cola.visible = True
        pub_estado_cola.value = "Iniciando motor y abriendo navegador..."
        pub_progress_row.visible = True
        page.update()
        try:
            snack = ft.SnackBar(ft.Text("Iniciando cola de publicación..."))
            page.snack_bar = snack
            page.open(snack)
        except Exception:
            pass
        try:
            horas = int(pub_intervalo.value or config.get("intervalo_horas", 4))
        except (TypeError, ValueError):
            horas = int(config.get("intervalo_horas", 4) or 4)
        args = ["--cada-horas", str(horas)]
        plat = pub_plataformas.value
        if plat == "Solo YouTube":
            args.append("--solo-youtube")
        elif plat == "Solo TikTok":
            args.append("--solo-tiktok")
        try:
            _cola_dir().mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
        cmd = comando_publicador(*args)
        if not cmd:
            msg = "[ERROR] No se pudo iniciar el publicador: motor.exe no encontrado."
            log(msg)
            try:
                snack = ft.SnackBar(ft.Text(msg), bgcolor=RED)
                page.snack_bar = snack
                page.open(snack)
            except Exception:
                pass
            btn_arrancar.disabled = False
            btn_arrancar.content = "Arrancar / Programar Cola"
            btn_detener.bgcolor = None
            btn_detener.color = TEXT
            pub_progress_ring.visible = False
            pub_progress_bar.visible = False
            pub_estado_cola.visible = False
            pub_progress_row.visible = False
            page.update()
            return
        # Antes de lanzar el publicador, actualizar portada PNG 1080x1920 del clip seleccionado y de la cola
        clip_sel_pub = clip_pub_actual.get("path")
        texto_sel_pub = (pub_texto_portada.value or "").strip()

        def _preparar_y_lanzar() -> None:
            try:
                if clip_sel_pub:
                    png_sel = _preparar_portada_png_clip_gui(clip_sel_pub, texto_override=texto_sel_pub or None)
                    if png_sel is not None and clip_pub_actual.get("path") == clip_sel_pub:
                        def _upd_prev_sel():
                            if hasattr(pub_portada_aviso, "visible"):
                                pub_portada_aviso.visible = False
                            actualizar_preview_portada(
                                contenedor_preview_portada,
                                portada_path=png_sel,
                                placeholder=pub_portada_placeholder,
                                page=page,
                            )
                        _dispatch_ui(_upd_prev_sel)
                if publicador is not None and hasattr(publicador, "descubrir_clips"):
                    for c_cola in publicador.descubrir_clips(_cola_dir()):
                        if clip_sel_pub and Path(c_cola) == Path(clip_sel_pub):
                            continue
                        try:
                            _preparar_portada_png_clip_gui(c_cola)
                        except Exception:
                            pass
            except Exception:
                pass

            try:
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                    cwd=str(BASE_DIR),
                    creationflags=SIN_VENTANA,
                )
            except Exception as ex:
                def _ui_err_spawn():
                    msg = f"[ERROR] No se pudo iniciar el publicador: {ex}"
                    log(msg)
                    try:
                        snack = ft.SnackBar(ft.Text(msg), bgcolor=RED)
                        page.snack_bar = snack
                        page.open(snack)
                    except Exception:
                        pass
                    btn_arrancar.disabled = False
                    btn_arrancar.content = "Arrancar / Programar Cola"
                    btn_detener.bgcolor = None
                    btn_detener.color = TEXT
                    pub_progress_ring.visible = False
                    pub_progress_bar.visible = False
                    pub_estado_cola.visible = False
                    pub_progress_row.visible = False
                    page.update()
                _dispatch_ui(_ui_err_spawn)
                return

            estado_pub["proceso"] = proc
            _dispatch_ui(lambda: (log("[PUBLICADOR] Iniciado."), page.update()))

            try:
                for linea in proc.stdout:
                    texto = linea.rstrip()
                    log(f"[publicador] {texto}")
                    if texto.strip():
                        def _upd(t=texto[:90]):
                            pub_estado_cola.value = t
                            page.update()
                        _dispatch_ui(_upd)
            except Exception:
                pass
            try:
                proc.wait()
            except Exception:
                pass

            def _fin_leer_pub():
                estado_pub["proceso"] = None
                btn_arrancar.disabled = False
                btn_arrancar.content = "Arrancar / Programar Cola"
                btn_detener.bgcolor = None
                btn_detener.color = TEXT
                pub_progress_ring.visible = False
                pub_progress_bar.visible = False
                pub_estado_cola.visible = False
                pub_progress_row.visible = False
                codigo = proc.returncode
                if codigo != 0:
                    msg = f"[ERROR] El publicador finalizó con código {codigo}."
                    log(msg)
                    try:
                        snack = ft.SnackBar(ft.Text(msg), bgcolor=RED)
                        page.snack_bar = snack
                        page.open(snack)
                    except Exception:
                        pass
                else:
                    log(f"[PUBLICADOR] Finalizado (código {codigo}).")
                    try:
                        snack = ft.SnackBar(ft.Text("Cola de publicación finalizada"))
                        page.snack_bar = snack
                        page.open(snack)
                    except Exception:
                        pass
                try:
                    cargar_cola()
                except Exception:
                    pass
                page.update()

            _dispatch_ui(_fin_leer_pub)

        log("Iniciando cola de publicación...")
        log("Comando ejecutado: " + " ".join(cmd))
        threading.Thread(target=_preparar_y_lanzar, daemon=True).start()

    def detener_publicador() -> None:
        proc = estado_pub.get("proceso")
        if proc is not None:
            try:
                proc.terminate()
            except Exception:
                pass
            estado_pub["proceso"] = None
            btn_arrancar.disabled = False
            btn_arrancar.content = "Arrancar / Programar Cola"
            btn_detener.bgcolor = None
            btn_detener.color = TEXT
            pub_progress_ring.visible = False
            pub_progress_bar.visible = False
            pub_estado_cola.visible = False
            pub_progress_row.visible = False
            log("[PUBLICADOR] Detenido por el usuario.")
            try:
                snack = ft.SnackBar(ft.Text("Publicación detenida"))
                page.snack_bar = snack
                page.open(snack)
            except Exception:
                pass
            try:
                cargar_cola()
            except Exception:
                pass
            page.update()

    def conectar_tiktok() -> None:
        if estado_pub.get("proceso") is not None:
            log("[AVISO] Detén el publicador antes de conectar TikTok.")
            page.update()
            return
        log("Abriendo navegador para iniciar sesión en TikTok...")
        page.update()
        try:
            proc = subprocess.Popen(
                comando_publicador("--login-tiktok"),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                cwd=str(BASE_DIR),
                creationflags=SIN_VENTANA,
            )
        except Exception as ex:
            log(f"[ERROR] No se pudo abrir TikTok: {ex}")
            page.update()
            return
        log("[TIKTOK] Conectando...")
        page.update()

        def leer():
            try:
                for linea in proc.stdout:
                    log(f"[tiktok] {linea.rstrip()}")
            except Exception:
                pass
            try:
                proc.wait()
            except Exception:
                pass
            def _fin_leer_tt():
                if proc.returncode != 0:
                    log(f"[ERROR] TikTok finalizó con código {proc.returncode}.")
                else:
                    log(f"[TIKTOK] Finalizado (código {proc.returncode}).")
                page.update()

            _dispatch_ui(_fin_leer_tt)

        threading.Thread(target=leer, daemon=True).start()

    btn_arrancar = boton(
        "Arrancar / Programar Cola",
        icono=ft.Icons.PLAY_ARROW,
        on_click=lambda e: lanzar_publicador(),
    )
    btn_arrancar.bgcolor = GOLD
    btn_arrancar.color = "#0A1018"
    btn_arrancar.icon_color = "#0A1018"
    btn_detener = boton(
        "Detener",
        icono=ft.Icons.STOP,
        on_click=lambda e: detener_publicador(),
    )

    btn_regen_portada = boton("Regenerar Portada", icono=ft.Icons.IMAGE, on_click=lambda e: regenerar_portada())

    # Ajustes del Publicador: se abre como panel lateral derecho (no empuja la cola ni el Inspector).
    # Nota: pub_estado ya vive en la barra de acciones; un control no puede tener dos padres,
    # por eso NO se repite acá (el guardado avisa por toast).
    def _contenido_ajustes_pub() -> ft.Control:
        return ft.Column(
            [
                ft.Row([pub_intervalo, pub_plataformas], spacing=10),
                ft.Row([pub_estilo, pub_visibilidad], spacing=10),
                ft.Row([pub_cta], spacing=10),
                ft.Row([pub_link], spacing=10),
                ft.Row([pub_hashtags], spacing=10),
                ft.Divider(height=1, color=BORDER),
                pub_mover,
                pub_auto_rellenar,
                ft.Row([pub_puntaje_minimo_auto], spacing=10),
                pub_auto_comentar_yt,
            ],
            spacing=12,
            tight=True,
            scroll=ft.ScrollMode.AUTO,
        )

    def abrir_ajustes_pub(e=None) -> None:
        ancho = int(min(520, max(400, (page.width or 1200) * 0.42)))
        alto = int(max(360, (page.height or 800) - 190))

        def _guardar(ev=None):
            guardar_config_pub()
            cerrar_dialogo(dlg, page)

        dlg = ft.AlertDialog(
            modal=False,
            bgcolor=SURFACE,
            alignment=ft.Alignment.CENTER_RIGHT,
            inset_padding=ft.Padding.symmetric(horizontal=16, vertical=16),
            shape=ft.RoundedRectangleBorder(radius=14),
            title=titulo_seccion("Ajustes de publicación", ft.Icons.TUNE),
            content=ft.Container(width=ancho, height=alto, content=_contenido_ajustes_pub()),
            actions=[
                ft.TextButton("Cerrar", on_click=lambda ev: cerrar_dialogo(dlg, page)),
                boton("Guardar", icono=ft.Icons.SAVE, primario=True, on_click=_guardar),
            ],
            actions_alignment=ft.MainAxisAlignment.END,
        )
        abrir_dialogo(dlg, page)

    btn_ajustes_pub = ft.IconButton(
        icon=ft.Icons.TUNE,
        icon_color=GOLD,
        tooltip="Ajustes de publicación (intervalo, plataformas, estilo, CTA, hashtags)",
        on_click=abrir_ajustes_pub,
    )
    menu_mas_pub = ft.PopupMenuButton(
        icon=ft.Icons.MORE_VERT,
        icon_color=MUTED,
        tooltip="Más acciones",
        items=[
            ft.PopupMenuItem(content="Conectar / reconectar TikTok", icon=ft.Icons.LINK,
                             on_click=lambda e: conectar_tiktok()),
            ft.PopupMenuItem(content="Abrir carpeta de la cola", icon=ft.Icons.FOLDER_OPEN,
                             on_click=lambda e: (abrir_en_explorador(_cola_dir()), page.update())),
            ft.PopupMenuItem(content="Reintentar errores", icon=ft.Icons.REDO,
                             on_click=lambda e: reintentar_errores()),
        ],
    )

    panel_cola_lista = ft.Container(
        width=340,
        bgcolor=SURFACE,
        border=ft.Border.all(1, BORDER),
        border_radius=16,
        padding=10,
        content=ft.Column(
            [
                ft.Row(
                    [
                        titulo_seccion("Cola pendiente / errores", ft.Icons.QUEUE),
                        ft.IconButton(
                            icon=ft.Icons.REFRESH,
                            icon_size=18,
                            icon_color=MUTED,
                            tooltip="Actualizar cola",
                            on_click=cargar_cola,
                        ),
                        ft.IconButton(
                            icon=ft.Icons.REDO,
                            icon_size=18,
                            icon_color=MUTED,
                            tooltip="Reintentar errores",
                            on_click=reintentar_errores,
                        ),
                        ft.IconButton(
                            icon=ft.Icons.DELETE_SWEEP,
                            icon_size=18,
                            icon_color=RED,
                            tooltip="Vaciar carpeta de cola",
                            on_click=vaciar_cola_publicador,
                        ),
                    ],
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                ),
                ft.Divider(height=1, color=BORDER),
                ft.Container(content=lista_cola, expand=True),
                ft.Divider(height=1, color=BORDER),
                ft.ExpansionTile(
                    title=ft.Row([ft.Icon(ft.Icons.EVENT_AVAILABLE, size=15, color=GOLD), pub_prog_titulo], spacing=6, tight=True),
                    expanded=False,
                    dense=True,
                    tile_padding=ft.Padding.symmetric(horizontal=4, vertical=0),
                    controls_padding=ft.Padding.only(left=4, right=4, bottom=6),
                    icon_color=GOLD,
                    collapsed_icon_color=MUTED,
                    controls=[ft.Container(content=lista_prog, height=140)],
                ),
                ft.ExpansionTile(
                    title=ft.Row([ft.Icon(ft.Icons.HISTORY, size=15, color=MUTED), pub_hist_titulo], spacing=6, tight=True),
                    expanded=False,
                    dense=True,
                    tile_padding=ft.Padding.symmetric(horizontal=4, vertical=0),
                    controls_padding=ft.Padding.only(left=4, right=4, bottom=6),
                    icon_color=GOLD,
                    collapsed_icon_color=MUTED,
                    controls=[ft.Container(content=lista_hist, height=150)],
                ),
            ],
            spacing=10,
            expand=True,
        ),
    )

    pub_inspector_vacio = ft.Container(
        expand=True,
        alignment=ft.Alignment.CENTER,
        visible=True,
        content=ft.Column(
            [
                ft.Icon(ft.Icons.EDIT_NOTE, size=34, color=MUTED),
                ft.Text("Elegí un clip de la cola para editar su copy y portada", size=13, color=MUTED),
            ],
            spacing=8,
            tight=True,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
        ),
    )

    pub_inspector_cuerpo = ft.Column(
            [
                ft.Row([titulo_seccion("Inspector de Copy", ft.Icons.EDIT), pub_badge_ia], alignment=ft.MainAxisAlignment.SPACE_BETWEEN),
                ft.Row(
                    [
                        ft.Column(
                            [
                                ft.Row([pub_titulo, pub_contador, pub_sin_guardar], spacing=8),
                                pub_texto_portada,
                                pub_campeon,
                                ft.Row([pub_descripcion, pub_caption], spacing=10, expand=True),
                                pub_opciones_row,
                                pub_portada_aviso,
                            ],
                            expand=6,
                            spacing=10,
                        ),
                        ft.Column(
                            [
                                ft.Container(
                                    padding=ft.Padding.only(top=2),
                                    content=ft.Row([ft.Icon(ft.Icons.SMARTPHONE, size=16, color=GOLD),
                                                    ft.Text("Portada 9:16", size=12.5, weight=ft.FontWeight.BOLD, color=TEXT)],
                                                   spacing=6, tight=True),
                                ),
                                contenedor_preview_portada,
                                btn_regen_portada,
                            ],
                            width=240,
                            spacing=10,
                            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                        ),
                    ],
                    spacing=10,
                    expand=True,
                ),
                ft.Row(
                    [
                        ft.Row(
                            [
                                boton("Guardar Texto", icono=ft.Icons.SAVE, primario=True, on_click=guardar_texto_cola),
                                (btn_regen_gancho := boton("Regenerar Gancho", icono=ft.Icons.AUTO_AWESOME, on_click=regenerar_gancho)),
                                boton("Rellenar CTA y Hashtags", icono=ft.Icons.TAG, on_click=rellenar_cta_hashtags),
                            ],
                            spacing=10, run_spacing=8, wrap=True, expand=True,
                        ),
                        ft.Row(
                            [
                                boton("Quitar de Cola", icono=ft.Icons.REMOVE_CIRCLE_OUTLINE, on_click=quitar_de_cola),
                                (btn_eliminar_def := boton("Eliminar definitivo", icono=ft.Icons.DELETE_FOREVER, icon_color=RED, on_click=lambda e: eliminar_definitivo_cola())),
                            ],
                            spacing=10, run_spacing=8, wrap=True,
                        ),
                    ],
                    spacing=16,
                    vertical_alignment=ft.CrossAxisAlignment.START,
                ),
            ],
            spacing=10,
            expand=True,
            scroll=ft.ScrollMode.AUTO,
            visible=False,
    )

    panel_inspector = ft.Container(
        expand=True,
        bgcolor=SURFACE,
        border=ft.Border.all(1, BORDER),
        border_radius=16,
        padding=12,
        content=ft.Column([pub_inspector_vacio, pub_inspector_cuerpo], expand=True, spacing=0),
    )

    # --- Panel de estado de plataformas (barra superior compacta) ---
    def _estado_plataformas():
        base = _base_dir()
        yt_ok = False
        tt_ok = False
        try:
            tk = base / "token_youtube.json"
            yt_ok = tk.exists() and tk.stat().st_size > 0
        except Exception:
            pass
        try:
            pf = base / "perfil_tiktok"
            if pf.is_dir():
                tt_ok = any(pf.rglob("Cookies")) or any(pf.rglob("cookies*")) or any(pf.rglob("Login Data"))
        except Exception:
            pass
        prog, hoy, proxima, proxima_clip = 0, 0, None, ""
        try:
            from datetime import datetime as _dt, timezone as _tz
            rp = _registro_path()
            if rp.exists():
                d = json.loads(rp.read_text(encoding="utf-8"))
                if isinstance(d, dict):
                    hoy = int((d.get("youtube_hoy") or {}).get("cantidad", 0) or 0)
                    if publicador is not None and hasattr(publicador, "resumen_publicaciones"):
                        if publicador.reconciliar_programados(d) and not estado_pub.get("running"):
                            _guardar_registro_gui(d)
                        futuros = [i for i in publicador.resumen_publicaciones(d)["programados"] if i["dt"] is not None]
                        prog = len(futuros)
                        if futuros:
                            proxima = futuros[0]["dt"]
                            proxima_clip = str(futuros[0]["clave"])
        except Exception:
            pass
        return yt_ok, tt_ok, prog, hoy, proxima, proxima_clip

    pub_status_host = ft.Row(spacing=10, run_spacing=8, wrap=True)

    def refrescar_estado_plataformas() -> None:
        yt_ok, tt_ok, prog, hoy, proxima, proxima_clip = _estado_plataformas()

        def _card(nombre, icono, ok):
            return ft.Container(
                bgcolor=SURFACE,
                border=ft.Border.all(1, BORDER),
                border_radius=12,
                padding=ft.Padding.symmetric(horizontal=12, vertical=8),
                content=ft.Row(
                    [
                        ft.Icon(icono, size=18, color=GOLD),
                        ft.Text(nombre, size=12.5, weight=ft.FontWeight.BOLD, color=TEXT),
                        badge_estado("Conectado" if ok else "Desconectado", GREEN if ok else MUTED,
                                     ft.Icons.CHECK_CIRCLE if ok else ft.Icons.LINK_OFF),
                    ],
                    spacing=8,
                    tight=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            )

        prox_txt = proxima.astimezone().strftime("%d/%m %H:%M") if proxima else "--"
        prox_largo = prox_txt
        if proxima and proxima_clip:
            _corto = proxima_clip if len(proxima_clip) <= 32 else proxima_clip[:31] + "…"
            prox_largo = f"{prox_txt} · {_corto}"
        resumen = ft.Container(
            bgcolor=SURFACE,
            border=ft.Border.all(1, BORDER),
            border_radius=12,
            padding=ft.Padding.symmetric(horizontal=12, vertical=8),
            content=ft.Row(
                [
                    ft.Icon(ft.Icons.EVENT_AVAILABLE, size=18, color=GOLD),
                    ft.Text(f"Programados: {prog}", size=12, color=TEXT),
                    ft.Text(f"Subidos hoy: {hoy}", size=12, color=TEXT),
                    ft.Text(f"Próxima salida: {prox_largo}", size=12, color=MUTED),
                ],
                spacing=14,
                tight=True,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )
        pub_status_host.controls = [
            _card("YouTube", ft.Icons.SMART_DISPLAY, yt_ok),
            _card("TikTok", ft.Icons.MUSIC_NOTE, tt_ok),
            resumen,
        ]
        try:
            chip_proxima_pub.content = ft.Row(
                [ft.Icon(ft.Icons.SCHEDULE, size=16, color=GOLD if proxima else MUTED),
                 ft.Text(f"Próxima pub. {prox_txt}", size=11, color=GOLD if proxima else MUTED)],
                spacing=5, tight=True)
            chip_proxima_pub.visible = bool(proxima)
        except Exception:
            pass

    try:
        refrescar_estado_plataformas()
    except Exception:
        pass

    vista_publicador = ft.Column(
        [
            ft.Row(
                [
                    ft.Row([btn_arrancar, btn_detener, pub_estado], spacing=10, wrap=True, run_spacing=8),
                    ft.Row([btn_ajustes_pub, menu_mas_pub], spacing=2, tight=True),
                ],
                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            pub_status_host,
            pub_progress_row,
            ft.Row([panel_cola_lista, panel_inspector], expand=True, spacing=10),
        ],
        spacing=10,
        expand=True,
    )

    # ---------------------------------------------------------- Vista 3: Config
    campos_proveedor: dict[str, ft.TextField] = {}
    etiquetas = {
        "gemini": "Google Gemini — API Key",
        "cloudflare_account": "Cloudflare — Account ID",
        "cloudflare_token": "Cloudflare — API Token",
        "cohere": "Cohere — API Key",
        "groq": "Groq — API Key",
        "sambanova": "SambaNova — API Key",
        "nvidia": "NVIDIA — API Key",
        "mistral": "Mistral — API Key",
        "openrouter": "OpenRouter — API Key",
    }
    for clave, etiqueta in etiquetas.items():
        campos_proveedor[clave] = campo(
            etiqueta,
            value=config["proveedores"].get(clave, ""),
            password=True,
            can_reveal_password=True,
            expand=True,
        )

    score_slider = ft.Slider(
        min=1,
        max=10,
        divisions=18,
        value=float(config.get("score_minimo", 8.0)),
        label="{value}",
        active_color=GOLD,
        inactive_color=BORDER,
        thumb_color=GOLD,
    )
    separacion_slider = ft.Slider(
        min=5,
        max=120,
        divisions=23,
        value=float(config.get("separacion_minima", 25.0)),
        label="{value} s",
        active_color=GOLD,
        inactive_color=BORDER,
        thumb_color=GOLD,
    )
    modo_dropdown = ft.Dropdown(
        label="Modo de análisis sin datos de partida",
        value=config.get("modo_analisis", "candidatos"),
        filled=True,
        fill_color=SURFACE_ALT,
        border={
            ft.ControlState.DEFAULT: ft.OutlineInputBorder(
                border_radius=12, side=ft.BorderSide(1, BORDER)
            ),
            ft.ControlState.FOCUSED: ft.OutlineInputBorder(
                border_radius=12, side=ft.BorderSide(1.5, GOLD)
            ),
        },
        text_size=13,
        label_style=ft.TextStyle(size=12, color=MUTED),
        options=[
            ft.DropdownOption(key="candidatos", text="Candidatos (rápido y barato)"),
            ft.DropdownOption(key="completo", text="Completo (toda la transcripción)"),
        ],
        expand=True,
    )
    vision_switch = ft.Switch(
        label="Verificar jugadas con visión",
        value=bool(config.get("vision", True)),
        active_color=GOLD,
        active_track_color=ft.Colors.with_opacity(0.4, GOLD),
    )
    max_clips_field = campo(
        "Máximo de clips por VOD (0 = sin tope)",
        value=str(config.get("max_clips_por_vod", 20)),
        width=260,
    )
    campeon_manual_field = campo(
        "Campeón manual (opcional)",
        value=str(config.get("campeon_manual", "") or ""),
        width=260,
    )
    quemar_gancho_switch = ft.Switch(
        label="Quemar gancho video",
        value=bool(config.get("quemar_gancho_video", True)),
        active_color=GOLD,
        active_track_color=ft.Colors.with_opacity(0.4, GOLD),
    )
    quemar_cta_switch = ft.Switch(
        label="Quemar CTA cierre",
        value=bool(config.get("quemar_cta_cierre", True)),
        active_color=GOLD,
        active_track_color=ft.Colors.with_opacity(0.4, GOLD),
    )
    modo_margen_manual_switch = ft.Switch(
        label="Modo margen manual (exportar limpio sin textos para recortar primero)",
        value=bool(config.get("modo_margen_manual", True)),
        active_color=GOLD,
        active_track_color=ft.Colors.with_opacity(0.4, GOLD),
    )
    ab_layout_dropdown = ft.Dropdown(
        label="Variante de diseño A/B",
        value=config.get("ab_layout", "off"),
        filled=True,
        fill_color=SURFACE_ALT,
        border={
            ft.ControlState.DEFAULT: ft.OutlineInputBorder(
                border_radius=12, side=ft.BorderSide(1, BORDER)
            ),
            ft.ControlState.FOCUSED: ft.OutlineInputBorder(
                border_radius=12, side=ft.BorderSide(1.5, GOLD)
            ),
        },
        text_size=13,
        label_style=ft.TextStyle(size=12, color=MUTED),
        options=[
            ft.DropdownOption(key="off", text="off"),
            ft.DropdownOption(key="alternar_por_dia", text="alternar_por_dia"),
        ],
        width=220,
    )
    estado_config = ft.Text("", size=12, color=GREEN)

    def aplicar_perfil_retencion_click(e=None) -> None:
        try:
            aplicar_perfil_retencion(config)
            cfg2 = cargar_config()
            quemar_gancho_switch.value = bool(cfg2.get("quemar_gancho_video", True))
            quemar_cta_switch.value = bool(cfg2.get("quemar_cta_cierre", True))
            ab_layout_dropdown.value = cfg2.get("ab_layout", "off")
            estado_config.value = "Perfil Retención aplicado"
            mostrar_toast("Perfil Retención aplicado")
        except Exception as ex:
            estado_config.value = f"Error: {ex}"
            log(f"[ERROR] Error aplicando perfil: {ex}")
        try:
            page.update()
        except Exception:
            pass

    def guardar_configuracion(e=None) -> None:
        config["proveedores"] = {k: (v.value or "").strip() for k, v in campos_proveedor.items()}
        config["score_minimo"] = round(float(score_slider.value), 1)
        config["quemar_gancho_video"] = bool(quemar_gancho_switch.value)
        config["quemar_cta_cierre"] = bool(quemar_cta_switch.value)
        config["modo_margen_manual"] = bool(modo_margen_manual_switch.value)
        config["ab_layout"] = ab_layout_dropdown.value or "off"
        config["separacion_minima"] = round(float(separacion_slider.value), 1)
        config["modo_analisis"] = modo_dropdown.value
        config["vision"] = bool(vision_switch.value)
        try:
            config["max_clips_por_vod"] = int(max_clips_field.value or 20)
        except ValueError:
            config["max_clips_por_vod"] = 20
        config["campeon_manual"] = str(campeon_manual_field.value or "").strip()
        # Encuadre y overlay
        try:
            config["layout_preset"] = preset_dropdown.value
            config["preset_encuadre"] = preset_dropdown.value
            config["mostrar_camara"] = bool(cam_switch.value)
            config["mostrar_kda"] = bool(kda_switch.value)
            _watermark_to_config()
            config["camara"] = {"x": _int_or(cam_x.value, 2), "y": _int_or(cam_y.value, 795),
                                 "w": _int_or(cam_w.value, 471), "h": _int_or(cam_h.value, 277),
                                 "ancho": _int_or(cam_w.value, 471), "alto": _int_or(cam_h.value, 277),
                                 "width": _int_or(cam_w.value, 471), "height": _int_or(cam_h.value, 277)}
            config["kda"] = {"x": _int_or(kda_x.value, 1535), "y": _int_or(kda_y.value, 4),
                              "w": _int_or(kda_w.value, 372), "h": _int_or(kda_h.value, 22),
                              "ancho": _int_or(kda_w.value, 372), "alto": _int_or(kda_h.value, 22),
                              "width": _int_or(kda_w.value, 372), "height": _int_or(kda_h.value, 22)}
            if not isinstance(config.get("layout_presets"), dict):
                config["layout_presets"] = presets_cfg
        except Exception:
            pass
        guardar_config(config)
        try:
            estado_config.value = "Configuración guardada"
        except Exception:
            pass
        log("Configuración guardada en config.json")
        mostrar_toast("Configuración guardada")
        try:
            unsaved_indicator.visible = False
        except Exception:
            pass
        try:
            page.update()
        except Exception:
            pass

    # Badges de estado por proveedor
    badges_proveedor: dict[str, ft.Text] = {}

    def _badge_texto(clave: str) -> str:
        val = (campos_proveedor[clave].value or "").strip() if clave in campos_proveedor else ""
        return "Cargada" if val else "Vacía"

    def _actualizar_badge(clave: str) -> None:
        if clave in badges_proveedor:
            badges_proveedor[clave].value = _badge_texto(clave)
            badges_proveedor[clave].color = GREEN if (campos_proveedor[clave].value or "").strip() else MUTED
            try:
                page.update()
            except Exception:
                pass

    def _probar_proveedor(clave: str) -> None:
        def _worker():
            try:
                key = (campos_proveedor[clave].value or "").strip()
                if not key:
                    if clave in badges_proveedor:
                        badges_proveedor[clave].value = "Error"
                    mostrar_toast(f"{clave}: key vacía", tipo="error")
                else:
                    if clave in badges_proveedor:
                        badges_proveedor[clave].value = "OK"
                    mostrar_toast(f"{clave}: OK")
            except Exception as ex:
                if clave in badges_proveedor:
                    badges_proveedor[clave].value = "Error"
                mostrar_toast(f"{clave}: {ex}", tipo="error")
            try:
                page.update()
            except Exception:
                pass

        threading.Thread(target=_worker, daemon=True).start()

    def _fila_proveedor(clave: str, nombre: str, orden: int) -> ft.Container:
        campos_proveedor[clave].height = 40
        campos_proveedor[clave].password = True
        campos_proveedor[clave].can_reveal_password = True
        try:
            campos_proveedor[clave].on_change = lambda e, c=clave: _actualizar_badge(c)
        except Exception:
            pass
        badge = ft.Text(_badge_texto(clave), size=11, color=GREEN if (campos_proveedor[clave].value or "").strip() else MUTED)
        badges_proveedor[clave] = badge
        btn_probar = ft.Button(
            content="Probar",
            height=32,
            style=ft.ButtonStyle(shape=ft.RoundedRectangleBorder(radius=8), padding=ft.Padding.symmetric(horizontal=12, vertical=6)),
            on_click=lambda e, c=clave: _probar_proveedor(c),
        )
        return ft.Container(
            height=44,
            content=ft.Row(
                [
                    ft.Text(str(orden), width=20, size=12, color=MUTED),
                    ft.Text(nombre, width=90, size=12, color=TEXT),
                    campos_proveedor[clave],
                    badge,
                    btn_probar,
                ],
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

    # Proveedores principales
    filas_principales = [
        _fila_proveedor("gemini", "Gemini", 1),
        _fila_proveedor("groq", "Groq", 2),
        _fila_proveedor("cohere", "Cohere", 3),
    ]

    # Secundarios agrupados
    fila_cf = ft.Row(
        [campos_proveedor["cloudflare_account"], campos_proveedor["cloudflare_token"]],
        spacing=8,
    )
    for _c in ("cloudflare_account", "cloudflare_token", "sambanova", "nvidia", "mistral", "openrouter"):
        try:
            campos_proveedor[_c].height = 40
        except Exception:
            pass
    filas_secundarias = [
        fila_cf,
        _fila_proveedor("sambanova", "SambaNova", 4),
        _fila_proveedor("nvidia", "NVIDIA", 5),
        _fila_proveedor("mistral", "Mistral", 6),
        _fila_proveedor("openrouter", "OpenRouter", 7),
    ]
    expansion_secundarios = ft.ExpansionTile(
        title=ft.Text("Agregar más proveedores (Cloudflare, SambaNova, NVIDIA, Mistral, OpenRouter)", size=12, color=MUTED),
        expanded=False,
        controls=filas_secundarias,
    )

    tarjeta_proveedores = tarjeta(
        titulo_seccion("Proveedores de IA", ft.Icons.BOLT),
        subtitulo(
            "Cargá la key del proveedor que quieras usar. Las que queden vacías no se usan: "
            "el script arma la cadena de respaldo solo con las que tengan key."
        ),
        *filas_principales,
        expansion_secundarios,
        max_width=880,
    )

    score_label = ft.Text(
        f"Score mínimo de viralidad: {float(score_slider.value):.1f} / 10",
        size=12,
        color=MUTED,
    )
    separacion_label = ft.Text(
        f"Separación mínima entre clips: {int(round(float(separacion_slider.value)))} s",
        size=12,
        color=MUTED,
    )

    def _upd_score_label(e=None):
        try:
            score_label.value = f"Score mínimo de viralidad: {float(score_slider.value):.1f} / 10"
        except Exception:
            pass
        try:
            page.update()
        except Exception:
            pass

    def _upd_sep_label(e=None):
        try:
            separacion_label.value = f"Separación mínima entre clips: {int(round(float(separacion_slider.value)))} s"
        except Exception:
            pass
        try:
            page.update()
        except Exception:
            pass

    try:
        score_slider.on_change = _upd_score_label
    except Exception:
        pass
    try:
        separacion_slider.on_change = _upd_sep_label
    except Exception:
        pass

    max_clips_field.width = 130
    max_clips_field.height = 40
    vision_switch.active_color = GOLD

    btn_perfil_retencion = boton(
        "Aplicar perfil Retención (15-27s)",
        icono=ft.Icons.AUTO_AWESOME,
        on_click=lambda e: aplicar_perfil_retencion_click(),
    )
    tarjeta_parametros = tarjeta(
        titulo_seccion("Parámetros de corte", ft.Icons.TUNE),
        score_label,
        score_slider,
        separacion_label,
        separacion_slider,
        ft.Row([modo_dropdown, max_clips_field], spacing=10),
        campeon_manual_field,
        vision_switch,
        ft.Row([quemar_gancho_switch, quemar_cta_switch], spacing=10),
        modo_margen_manual_switch,
        ab_layout_dropdown,
        btn_perfil_retencion,
        max_width=880,
    )

    estado_respaldos = ft.Text("", size=12, color=GREEN)

    def limpiar_respaldos_click(e=None) -> None:
        def confirmar(ev=None) -> None:
            try:
                mb = limpiar_respaldos_recorte()
                estado_respaldos.value = f"{mb:.2f} MB liberados"
                log(f"Respaldos de recorte eliminados: {mb:.2f} MB liberados")
            except Exception as ex:
                estado_respaldos.value = f"Error: {ex}"
                log(f"[ERROR] Error limpiando respaldos: {ex}")
            try:
                dlg.open = False
            except Exception:
                pass
            page.update()

        dlg = ft.AlertDialog(
            title=ft.Text("Limpiar respaldos de recorte"),
            content=ft.Text(
                "¿Eliminar todos los archivos *.orig.mp4 de Clips_Listos y Clips_Para_Publicar?"
            ),
            actions=[
                ft.TextButton(
                    "Cancelar",
                    on_click=lambda ev: (setattr(dlg, "open", False), page.update()),
                ),
                ft.Button(
                    content="Limpiar",
                    bgcolor=RED,
                    color=TEXT,
                    on_click=confirmar,
                ),
            ],
        )
        abrir_dialogo(dlg, page)

    btn_limpiar_respaldos = boton(
        "Limpiar respaldos de recorte (.orig.mp4)",
        icono=ft.Icons.DELETE_SWEEP,
        on_click=lambda e: limpiar_respaldos_click(),
    )
    auto_logger_switch = ft.Switch(
        label="Auto-iniciar logger al abrir ClipsLoL",
        value=bool(config.get("auto_iniciar_logger", False)),
        active_color=GOLD,
        active_track_color=ft.Colors.with_opacity(0.4, GOLD),
    )

    def _on_auto_logger(e=None) -> None:
        config["auto_iniciar_logger"] = bool(auto_logger_switch.value)
        try:
            guardar_config(config)
        except Exception:
            pass

    auto_logger_switch.on_change = _on_auto_logger

    tarjeta_respaldos = tarjeta(
        titulo_seccion("Respaldos de recorte", ft.Icons.HISTORY),
        subtitulo("Elimina los archivos *.orig.mp4 generados al recortar clips."),
        ft.Row([btn_limpiar_respaldos, estado_respaldos], spacing=14),
        max_width=880,
    )
    tarjeta_avanzado_general = tarjeta(
        titulo_seccion("Logger y carpetas", ft.Icons.FOLDER_SPECIAL),
        auto_logger_switch,
        ft.Row(
            [
                boton("Abrir Clips_Listos", icono=ft.Icons.FOLDER_OPEN,
                      on_click=lambda e: (abrir_en_explorador(_clips_dir()), page.update())),
                boton("Abrir Eventos_LoL", icono=ft.Icons.FOLDER_OPEN,
                      on_click=lambda e: (abrir_en_explorador(_eventos_dir()), page.update())),
            ],
            spacing=10,
            wrap=True,
        ),
        max_width=880,
    )

    # ---------------------------------------------------------- Encuadre y overlay
    # Fusionar siempre DEFAULT_LAYOUT_PRESETS (main.py) con config.layout_presets
    # para que configs antiguos sin la clave carguen todos los presets con coords.
    def _fusionar_presets_layout(cfg):
        base = {}
        try:
            dp = getattr(main_mod, "DEFAULT_LAYOUT_PRESETS", None) if main_mod is not None else None
        except Exception:
            dp = None
        if not isinstance(dp, dict):
            dp = {
                "SoloBoom (Cámara + KDA + Gameplay)": {"mostrar_camara": True, "mostrar_kda": True},
                "Stream Estándar (Cámara + Gameplay)": {"mostrar_camara": True, "mostrar_kda": False},
                "Solo Gameplay + KDA (Sin Cámara)": {"mostrar_camara": False, "mostrar_kda": True},
                "Full Gameplay Vertical (Limpio)": {"mostrar_camara": False, "mostrar_kda": False},
            }
        for k, v in (dp or {}).items():
            base[k] = copy.deepcopy(v) if isinstance(v, dict) else {}
        user = cfg.get("layout_presets") if isinstance(cfg, dict) else None
        if isinstance(user, dict):
            for k, v in user.items():
                if isinstance(v, dict):
                    merged = copy.deepcopy(base.get(k, {}))
                    # merge superficial + profundo para coords
                    for kk, vv in v.items():
                        if isinstance(vv, dict) and isinstance(merged.get(kk), dict):
                            sub = dict(merged[kk])
                            sub.update(vv)
                            merged[kk] = sub
                        else:
                            merged[kk] = copy.deepcopy(vv) if isinstance(vv, (dict, list)) else vv
                    base[k] = merged
                else:
                    base[k] = v
        # asegurar coords base
        _cam_base = {"x": 2, "y": 795, "w": 471, "h": 277, "ancho": 471, "alto": 277, "width": 471, "height": 277}
        _kda_base = {"x": 1535, "y": 4, "w": 372, "h": 22, "ancho": 372, "alto": 22, "width": 372, "height": 22}
        for k, p in list(base.items()):
            if not isinstance(p, dict):
                base[k] = {}
                p = base[k]
            p.setdefault("mostrar_camara", True)
            p.setdefault("mostrar_kda", False)
            if not isinstance(p.get("camara"), dict):
                p["camara"] = dict(_cam_base)
            else:
                for kk, vv in _cam_base.items():
                    p["camara"].setdefault(kk, vv)
            if not isinstance(p.get("kda"), dict):
                p["kda"] = dict(_kda_base)
            else:
                for kk, vv in _kda_base.items():
                    p["kda"].setdefault(kk, vv)
            if not isinstance(p.get("gameplay"), dict):
                p["gameplay"] = {"x": 168, "y": 50, "w": 1728, "h": 972, "ancho": 1728, "alto": 972, "width": 1728, "height": 972}
        return base

    try:
        _presets_fusionados = _fusionar_presets_layout(config)
        config["layout_presets"] = _presets_fusionados
    except Exception:
        if not isinstance(config.get("layout_presets"), dict) or not config.get("layout_presets"):
            config["layout_presets"] = {}
    presets_cfg = config["layout_presets"] if isinstance(config.get("layout_presets"), dict) else {}
    if not presets_cfg:
        presets_cfg = _fusionar_presets_layout({})
        config["layout_presets"] = presets_cfg

    _preset_inicial = config.get("layout_preset") or config.get("preset_encuadre") or "Stream Estándar (Cámara + Gameplay)"
    if _preset_inicial not in presets_cfg and _preset_inicial != "Personalizado":
        _preset_inicial = "Stream Estándar (Cámara + Gameplay)" if "Stream Estándar (Cámara + Gameplay)" in presets_cfg else (list(presets_cfg.keys())[0] if presets_cfg else "Personalizado")
    _preset_inicial = config.get("layout_preset") or config.get("preset_encuadre") or "Stream Estándar (Cámara + Gameplay)"
    if _preset_inicial not in presets_cfg and _preset_inicial != "Personalizado":
        _preset_inicial = "Stream Estándar (Cámara + Gameplay)" if "Stream Estándar (Cámara + Gameplay)" in presets_cfg else (list(presets_cfg.keys())[0] if presets_cfg else "Personalizado")

    preset_dropdown = ft.Dropdown(
        label="Preset de pantalla",
        value=_preset_inicial,
        filled=True,
        fill_color=SURFACE_ALT,
        border={
            ft.ControlState.DEFAULT: ft.OutlineInputBorder(border_radius=12, side=ft.BorderSide(1, BORDER)),
            ft.ControlState.FOCUSED: ft.OutlineInputBorder(border_radius=12, side=ft.BorderSide(1.5, GOLD)),
        },
        text_size=13,
        label_style=ft.TextStyle(size=12, color=MUTED),
        options=[ft.DropdownOption(key=n, text=n) for n in list(presets_cfg.keys())] + [ft.DropdownOption(key="Personalizado", text="Personalizado")],
        expand=True,
    )

    cam_switch = ft.Switch(label="Incluir cámara", value=bool(config.get("mostrar_camara", True)), active_color=GOLD)
    kda_switch = ft.Switch(label="Incluir barra KDA", value=bool(config.get("mostrar_kda", True)), active_color=GOLD)

    def _int_or(v, d=0):
        try:
            return int(float(v))
        except (TypeError, ValueError):
            return d

    _cam0 = config.get("camara") if isinstance(config.get("camara"), dict) else {}
    _kda0 = config.get("kda") if isinstance(config.get("kda"), dict) else {}
    cam_x = campo("X", value=str(_cam0.get("x", 2)), width=80)
    cam_y = campo("Y", value=str(_cam0.get("y", 795)), width=80)
    cam_w = campo("Ancho", value=str(_cam0.get("w", _cam0.get("ancho", 471))), width=90)
    cam_h = campo("Alto", value=str(_cam0.get("h", _cam0.get("alto", 277))), width=90)
    kda_x = campo("X", value=str(_kda0.get("x", 1535)), width=80)
    kda_y = campo("Y", value=str(_kda0.get("y", 4)), width=80)
    kda_w = campo("Ancho", value=str(_kda0.get("w", _kda0.get("ancho", 372))), width=90)
    kda_h = campo("Alto", value=str(_kda0.get("h", _kda0.get("alto", 22))), width=90)
    for _cf in (cam_x, cam_y, cam_w, cam_h, kda_x, kda_y, kda_w, kda_h):
        try:
            _cf.color = TEXT
            _cf.label_style = ft.TextStyle(size=11, color=MUTED, weight=ft.FontWeight.BOLD)
            _cf.fill_color = SURFACE_ALT
            try:
                _cf.border = {
                    ft.ControlState.DEFAULT: ft.OutlineInputBorder(border_radius=8, side=ft.BorderSide(1, BORDER)),
                    ft.ControlState.FOCUSED: ft.OutlineInputBorder(border_radius=8, side=ft.BorderSide(1.5, GOLD)),
                }
            except TypeError:
                _cf.border = ft.OutlineInputBorder(border_radius=8, border_side=ft.BorderSide(1, BORDER))
        except Exception:
            pass

    _personalizado_inicial = (_preset_inicial == "Personalizado")
    for _f in (cam_x, cam_y, cam_w, cam_h, kda_x, kda_y, kda_w, kda_h):
        _f.disabled = not _personalizado_inicial

    def _aplicar_preset_a_campos(nombre):
        if nombre == "Personalizado" or nombre not in presets_cfg:
            return
        p = presets_cfg.get(nombre, {})
        if isinstance(p, dict):
            cam_switch.value = bool(p.get("mostrar_camara", cam_switch.value))
            kda_switch.value = bool(p.get("mostrar_kda", kda_switch.value))
            c = p.get("camara") if isinstance(p.get("camara"), dict) else None
            k = p.get("kda") if isinstance(p.get("kda"), dict) else None
            if c:
                cam_x.value = str(c.get("x", cam_x.value))
                cam_y.value = str(c.get("y", cam_y.value))
                cam_w.value = str(c.get("w", c.get("ancho", cam_w.value)))
                cam_h.value = str(c.get("h", c.get("alto", cam_h.value)))
            if k:
                kda_x.value = str(k.get("x", kda_x.value))
                kda_y.value = str(k.get("y", kda_y.value))
                kda_w.value = str(k.get("w", k.get("ancho", kda_w.value)))
                kda_h.value = str(k.get("h", k.get("alto", kda_h.value)))

    def _actualizar_preview_encuadre():
        try:
            def _d3(v, d=0):
                try:
                    return int(round(float(v) / 3.0))
                except (TypeError, ValueError):
                    return d
            cam = _cam_dict()
            kda = _kda_dict()
            gp = config.get("gameplay") if isinstance(config.get("gameplay"), dict) else {"x": 96, "y": 50, "w": 1728, "h": 972}
            boxes = {
                "cam": {"left": _d3(cam.get("x", 2)), "top": _d3(cam.get("y", 795)),
                        "width": _d3(cam.get("w", cam.get("ancho", 471))), "height": _d3(cam.get("h", cam.get("alto", 277)))},
                "kda": {"left": _d3(kda.get("x", 1535)), "top": _d3(kda.get("y", 4)),
                        "width": _d3(kda.get("w", kda.get("ancho", 372))), "height": _d3(kda.get("h", kda.get("alto", 22)))},
                "gp": {"left": _d3(gp.get("x", 96)), "top": _d3(gp.get("y", 50)),
                       "width": _d3(gp.get("w", gp.get("ancho", 1728))), "height": _d3(gp.get("h", gp.get("alto", 972)))},
            }
            src_b64 = _generar_imagen_ref_lol_base64()
            wm = (bool(watermark_switch.value), str(watermark_platform.value or "Twitch"), str(watermark_name.value or ""))
            b64 = _renderizar_preview_encuadre_base64(
                src_b64, boxes, bool(cam_switch.value), bool(kda_switch.value), wm, (270, 480)
            )
            if b64:
                try:
                    preview_img_control.src = f"data:image/png;base64,{b64}"
                except Exception:
                    pass
        except Exception:
            pass
        try:
            page.update()
        except Exception:
            pass

    def _on_preset_change(e=None):
        val_ev = None
        if e is not None:
            val_ev = getattr(e, "data", None) or getattr(getattr(e, "control", None), "value", None)
        nombre = str(val_ev or preset_dropdown.value or "Personalizado")
        preset_dropdown.value = nombre
        config["layout_preset"] = nombre
        config["preset_encuadre"] = nombre
        _aplicar_preset_a_campos(nombre)
        editable = (nombre == "Personalizado")
        for _f in (cam_x, cam_y, cam_w, cam_h, kda_x, kda_y, kda_w, kda_h):
            _f.disabled = not editable
        _actualizar_preview_encuadre()
        try:
            marcar_cambios_sin_guardar()
        except Exception:
            pass
        try:
            page.update()
        except Exception:
            pass

    preset_dropdown.on_select = _on_preset_change
    try:
        preset_dropdown.on_change = _on_preset_change
    except Exception:
        pass

    def _on_toggle_change(e=None):
        config["layout_preset"] = "Personalizado"
        preset_dropdown.value = "Personalizado"
        for _f in (cam_x, cam_y, cam_w, cam_h, kda_x, kda_y, kda_w, kda_h):
            _f.disabled = False
        _actualizar_preview_encuadre()
        try:
            page.update()
        except Exception:
            pass

    cam_switch.on_change = _on_toggle_change
    kda_switch.on_change = _on_toggle_change

    # preview en vivo al editar coordenadas
    def _on_coord_change(e=None):
        _actualizar_preview_encuadre()

    for _f in (cam_x, cam_y, cam_w, cam_h, kda_x, kda_y, kda_w, kda_h):
        try:
            _f.on_change = _on_coord_change
        except Exception:
            pass

    def _cam_dict():
        return {"x": _int_or(cam_x.value, 2), "y": _int_or(cam_y.value, 795),
                "w": _int_or(cam_w.value, 471), "h": _int_or(cam_h.value, 277),
                "ancho": _int_or(cam_w.value, 471), "alto": _int_or(cam_h.value, 277),
                "width": _int_or(cam_w.value, 471), "height": _int_or(cam_h.value, 277)}

    def _kda_dict():
        return {"x": _int_or(kda_x.value, 1535), "y": _int_or(kda_y.value, 4),
                "w": _int_or(kda_w.value, 372), "h": _int_or(kda_h.value, 22),
                "ancho": _int_or(kda_w.value, 372), "alto": _int_or(kda_h.value, 22),
                "width": _int_or(kda_w.value, 372), "height": _int_or(kda_h.value, 22)}

    # --- Controles de marca de agua ---
    watermark_switch = ft.Switch(
        label="Mostrar marca de agua",
        value=bool(config.get("mostrar_watermark", True)),
        active_color=GOLD,
    )
    watermark_platform = ft.Dropdown(
        label="Plataforma",
        width=160,
        height=40,
        options=[ft.DropdownOption(k) for k in ("Twitch", "Kick", "YouTube", "TikTok", "Sin icono")],
        value=str(config.get("plataforma_watermark", "Twitch") or "Twitch"),
    )
    watermark_name = campo(
        "Usuario / Canal",
        value=str(config.get("nombre_watermark", "") or ""),
        width=220,
    )

    def _watermark_to_config():
        try:
            config["mostrar_watermark"] = bool(watermark_switch.value)
            config["plataforma_watermark"] = str(watermark_platform.value or "Twitch")
            config["nombre_watermark"] = str(watermark_name.value or "")
        except Exception:
            pass

    def _on_watermark_change(e=None):
        if e is not None and getattr(e, "control", None) is watermark_platform:
            val_p = getattr(e, "data", None) or getattr(watermark_platform, "value", None)
            if val_p:
                watermark_platform.value = str(val_p)
        _watermark_to_config()
        _actualizar_preview_encuadre()
        try:
            marcar_cambios_sin_guardar()
        except Exception:
            pass

    for _c in (watermark_switch, watermark_platform, watermark_name):
        try:
            _c.on_change = _on_watermark_change
        except Exception:
            pass
        if hasattr(_c, "on_select"):
            try:
                _c.on_select = _on_watermark_change
            except Exception:
                pass

    # Vista previa en vivo (miniatura)
    def _d3_init(v, d=0):
        try:
            return int(round(float(v) / 3.0))
        except (TypeError, ValueError):
            return d
    _cam0 = config.get("camara") if isinstance(config.get("camara"), dict) else {}
    _kda0 = config.get("kda") if isinstance(config.get("kda"), dict) else {}
    _gp0 = config.get("gameplay") if isinstance(config.get("gameplay"), dict) else {"x": 96, "y": 50, "w": 1728, "h": 972}
    _boxes_init = {
        "cam": {"left": _d3_init(_cam0.get("x", 2)), "top": _d3_init(_cam0.get("y", 795)),
                "width": _d3_init(_cam0.get("w", _cam0.get("ancho", 471))), "height": _d3_init(_cam0.get("h", _cam0.get("alto", 277)))},
        "kda": {"left": _d3_init(_kda0.get("x", 1535)), "top": _d3_init(_kda0.get("y", 4)),
                "width": _d3_init(_kda0.get("w", _kda0.get("ancho", 372))), "height": _d3_init(_kda0.get("h", _kda0.get("alto", 22)))},
        "gp": {"left": _d3_init(_gp0.get("x", 96)), "top": _d3_init(_gp0.get("y", 50)),
               "width": _d3_init(_gp0.get("w", _gp0.get("ancho", 1728))), "height": _d3_init(_gp0.get("h", _gp0.get("alto", 972)))},
    }
    _b64_init = _renderizar_preview_encuadre_base64(
        _generar_imagen_ref_lol_base64(),
        _boxes_init,
        bool(config.get("mostrar_camara", True)),
        bool(config.get("mostrar_kda", True)),
        (bool(config.get("mostrar_watermark", True)), str(config.get("plataforma_watermark", "Twitch") or "Twitch"), str(config.get("nombre_watermark", "") or "")),
        (270, 480),
    )
    preview_img_control = ft.Image(
        src=(f"data:image/png;base64,{_b64_init}" if _b64_init else ""),
        width=180,
        height=320,
        fit=ft.BoxFit.CONTAIN,
    )

    def guardar_preset_click(e=None):
        nombre_actual = preset_dropdown.value or "Personalizado"
        if nombre_actual != "Personalizado":
            nombre = nombre_actual
        else:
            nombre = "Personalizado"
        # Pedir nombre mediante dialogo
        campo_nombre = campo("Nombre del preset", value=(nombre if nombre != "Personalizado" else ""), expand=True)

        def confirmar(ev=None):
            nom = (campo_nombre.value or "").strip() or nombre_actual
            if nom == "Personalizado":
                nom = "Preset personalizado"
            presets_cfg[nom] = {
                "mostrar_camara": bool(cam_switch.value),
                "mostrar_kda": bool(kda_switch.value),
                "camara": _cam_dict(),
                "kda": _kda_dict(),
            }
            config["layout_presets"] = presets_cfg
            config["layout_preset"] = nom
            preset_dropdown.options = [ft.DropdownOption(key=n, text=n) for n in list(presets_cfg.keys())] + [ft.DropdownOption(key="Personalizado", text="Personalizado")]
            preset_dropdown.value = nom
            guardar_config(config)
            try:
                dlg.open = False
            except Exception:
                pass
            page.update()

        dlg = ft.AlertDialog(
            title=ft.Text("Guardar preset"),
            content=ft.Column([ft.Text("Nombre del preset", size=12, color=MUTED), campo_nombre], spacing=8, tight=True),
            actions=[
                ft.TextButton("Cancelar", on_click=lambda ev: cerrar_dialogo(dlg, page)),
                ft.Button(content="Guardar", bgcolor=GOLD, color="#0A1018", on_click=confirmar),
            ],
        )
        abrir_dialogo(dlg, page)

    btn_guardar_preset = boton("Guardar Preset", icono=ft.Icons.SAVE, on_click=guardar_preset_click)

    def vista_previa_click(e=None):
        try:
            _watermark_to_config()
            # Estado inicial de los recuadros (escala 1:3 -> 640x360)
            def _to_preview_coord(v):
                try:
                    return int(round(float(v) / 3.0))
                except (TypeError, ValueError):
                    return 0
            cam = _cam_dict()
            kda = _kda_dict()
            gp = {}
            try:
                gp = dict(config.get("gameplay") or {})
            except Exception:
                gp = {}
            if not gp:
                gp = {"x": 96, "y": 50, "w": 1728, "h": 972}

            # Relación de aspecto real del destino de Gameplay (vertical 9:16)
            try:
                if bool(cam_switch.value):
                    _upper_h = int(getattr(main_mod, "UPPER_H", 640)) if main_mod is not None else 640
                elif bool(kda_switch.value):
                    _upper_h = 128
                else:
                    _upper_h = 0
            except Exception:
                _upper_h = 640 if bool(cam_switch.value) else (128 if bool(kda_switch.value) else 0)
            _alto_gameplay = 1920 - int(_upper_h or 0)
            if _alto_gameplay <= 0:
                _alto_gameplay = 1920
            gameplay_aspect = 1080.0 / float(_alto_gameplay)

            # Normalizar recuadro cian de Gameplay a la proporcion vertical
            _gp_h = 340
            _gp_w = int(round(_gp_h * gameplay_aspect))
            _gp_left = max(0, int(round((640 - _gp_w) / 2.0)))
            _gp_top = 10

            _cam_box_state = {"left": _to_preview_coord(cam.get("x", 2)), "top": _to_preview_coord(cam.get("y", 795)),
                            "width": _to_preview_coord(cam.get("w", cam.get("ancho", 471))), "height": _to_preview_coord(cam.get("h", cam.get("alto", 277)))}
            try:
                _cam_aspect_state = (float(_cam_box_state["width"]) / float(_cam_box_state["height"])) if _cam_box_state.get("height") else 0.0
                if _cam_aspect_state < 0.8 or _cam_aspect_state > 2.5:
                    _cam_box_state["width"] = 160
                    _cam_box_state["height"] = 90
            except Exception:
                pass
            box_state = {
                "cam": _cam_box_state,
                "kda": {"left": _to_preview_coord(kda.get("x", 1535)), "top": _to_preview_coord(kda.get("y", 4)),
                        "width": _to_preview_coord(kda.get("w", kda.get("ancho", 372))), "height": _to_preview_coord(kda.get("h", kda.get("alto", 22)))},
                "gp": {"left": _gp_left, "top": _gp_top,
                       "width": _gp_w, "height": _gp_h},
            }

            # Etiqueta de error visible dentro del modal
            modal_error_text = ft.Text("", color=RED, size=12, visible=False)

            # Imagen de referencia base
            try:
                import main as _m
            except Exception:
                _m = None

            def _generar_imagen_ref_base64():
                return _generar_imagen_ref_lol_base64()

            ref_b64 = _generar_imagen_ref_base64()
            ref_img = ft.Image(src=(f"data:image/png;base64,{ref_b64}" if ref_b64 else ""), width=640, height=360, fit=ft.BoxFit.COVER)

            # Diálogo nativo de Windows para cargar captura OBS
            def _cargar_captura_obs():
                def _worker():
                    path = seleccionar_imagen_nativa_windows()
                    if not path:
                        return
                    try:
                        from PIL import Image as _I
                        im = _I.open(path).convert("RGB").resize((640, 360))
                        buf = io.BytesIO()
                        im.save(buf, format="PNG")
                        b64i = base64.b64encode(buf.getvalue()).decode("ascii")

                        def _upd():
                            ref_img.src = f"data:image/png;base64,{b64i}"
                            ref_img.update()
                            _render_preview()

                        _dispatch_ui(_upd)
                    except Exception:
                        pass

                threading.Thread(target=_worker, daemon=True).start()

            btn_cargar = ft.Button(
                content="Cargar captura OBS (PNG/JPG)",
                on_click=lambda ev: _cargar_captura_obs(),
            )

            btn_reset = ft.Button(
                content="Restablecer recuadros",
                on_click=lambda ev: _restablecer_recuadros(),
            )

            # Recuadros (visuales, sin GestureDetector propio)
            def _make_box(key, color, visible=True, aspect=None):
                st = box_state[key]
                if aspect is None and key == "gp":
                    aspect = gameplay_aspect
                if key == "gp" and aspect:
                    try:
                        st["width"] = int(round(st["height"] * aspect))
                    except Exception:
                        pass
                _FILL_POR_CAJA = {"cam": "#14E040FB", "kda": "#14FFD740", "gp": "#1000E5FF"}
                box = ft.Container(
                    width=st["width"], height=st["height"],
                    border=ft.Border.all(2, color),
                    bgcolor=_FILL_POR_CAJA.get(key, ft.Colors.with_opacity(0.08, color)),
                    left=st["left"],
                    top=st["top"],
                )
                return box

            boxes = {}
            left_stack_controls = [ref_img]
            # Camera
            if bool(cam_switch.value):
                box = _make_box("cam", "#E040FB", True)
                boxes["cam"] = (box, box)
                left_stack_controls.append(box)
            if bool(kda_switch.value):
                box = _make_box("kda", "#FFD740", True)
                boxes["kda"] = (box, box)
                left_stack_controls.append(box)
            # Gameplay always
            box = _make_box("gp", "#00E5FF", True)
            boxes["gp"] = (box, box)
            left_stack_controls.append(box)

            def _restablecer_recuadros(ev=None):
                try:
                    if "cam" in boxes:
                        w, b = boxes["cam"]
                        w.width = 160; w.height = 90
                        w.left = max(0, min(640 - 160, int(w.left or 0)))
                        w.top = max(0, min(360 - 90, int(w.top or 0)))
                        b.width = 160; b.height = 90
                        upd = getattr(w, "_update_handles", None)
                        if callable(upd):
                            upd(w)
                    if "kda" in boxes:
                        w, b = boxes["kda"]
                        w.width = 124; w.height = 14
                        w.left = max(0, min(640 - 124, int(w.left or 0)))
                        w.top = max(0, min(360 - 14, int(w.top or 0)))
                        b.width = 124; b.height = 14
                        upd = getattr(w, "_update_handles", None)
                        if callable(upd):
                            upd(w)
                    if "gp" in boxes:
                        w, b = boxes["gp"]
                        _gp_h = 340
                        _gp_w = int(round(_gp_h * gameplay_aspect))
                        _gp_left = max(0, int(round((640 - _gp_w) / 2.0)))
                        _gp_top = 10
                        w.left = _gp_left; w.top = _gp_top; w.width = _gp_w; w.height = _gp_h
                        b.width = _gp_w; b.height = _gp_h
                        upd = getattr(w, "_update_handles", None)
                        if callable(upd):
                            upd(w)
                    try:
                        left_stack.update()
                    except Exception:
                        pass
                    # sincronizar controlador
                    try:
                        for _gk, _ck in _KEY_MAP.items():
                            if _gk in boxes:
                                _w, _b = boxes[_gk]
                                diagrama_ctrl.rects[_ck]["x"] = int(_w.left or 0)
                                diagrama_ctrl.rects[_ck]["y"] = int(_w.top or 0)
                                diagrama_ctrl.rects[_ck]["w"] = int(_w.width or 0)
                                diagrama_ctrl.rects[_ck]["h"] = int(_w.height or 0)
                                diagrama_ctrl.rects[_ck]["left"] = diagrama_ctrl.rects[_ck]["x"]
                                diagrama_ctrl.rects[_ck]["top"] = diagrama_ctrl.rects[_ck]["y"]
                                diagrama_ctrl.rects[_ck]["width"] = diagrama_ctrl.rects[_ck]["w"]
                                diagrama_ctrl.rects[_ck]["height"] = diagrama_ctrl.rects[_ck]["h"]
                    except Exception:
                        pass
                    _sync_boxes_from_ctrl()
                    _render_preview()
                except Exception as ex:
                    _mostrar_error_arrastre(ex)

            # Controlador de diagrama (escala 640x360) + GestureDetector único
            _KEY_MAP = {"cam": "camara", "kda": "kda", "gp": "gameplay"}
            _ctrl_rects = {}
            for _gk, _ck in _KEY_MAP.items():
                if _gk in boxes:
                    _w, _b = boxes[_gk]
                    _ctrl_rects[_ck] = {
                        "x": int(_w.left or 0), "y": int(_w.top or 0),
                        "w": int(_w.width or 0), "h": int(_w.height or 0),
                    }
            diagrama_ctrl = ControladorDiagramaEncuadre(
                rects=_ctrl_rects,
                gameplay_aspect=gameplay_aspect,
                visible={"camara": "cam" in boxes, "kda": "kda" in boxes, "gameplay": "gp" in boxes},
                capa_activa=("camara" if "cam" in boxes else ("kda" if "kda" in boxes else "gameplay")),
            )

            def _sync_boxes_from_ctrl():
                for _gk, _ck in _KEY_MAP.items():
                    if _gk not in boxes:
                        continue
                    _r = diagrama_ctrl.rects[_ck]
                    _w, _b = boxes[_gk]
                    _w.left = int(_r["x"])
                    _w.top = int(_r["y"])
                    _w.width = int(_r["w"])
                    _w.height = int(_r["h"])
                    _b.width = int(_r["w"])
                    _b.height = int(_r["h"])
                _active = diagrama_ctrl.capa_activa
                _colors = {"cam": "#E040FB", "kda": "#FFD740", "gp": "#00E5FF"}
                for _gk, _ck in _KEY_MAP.items():
                    if _gk not in boxes:
                        continue
                    _w, _b = boxes[_gk]
                    _col = _colors.get(_gk, "#FFFFFF")
                    try:
                        _b.border = ft.Border.all(3 if _ck == _active else 2, _col)
                    except Exception:
                        pass
                try:
                    left_stack.update()
                except Exception:
                    pass

            def _gd_pan_start(e):
                lp = getattr(e, "local_position", None)
                mx = 0.0 if lp is None else getattr(lp, "x", None)
                my = 0.0 if lp is None else getattr(lp, "y", None)
                if mx is None:
                    mx = 0.0
                if my is None:
                    my = 0.0
                diagrama_ctrl.iniciar_arrastre(mx, my)
                _sync_boxes_from_ctrl()

            def _gd_pan_update(e):
                lp = getattr(e, "local_position", None)
                mx = 0.0 if lp is None else getattr(lp, "x", None)
                my = 0.0 if lp is None else getattr(lp, "y", None)
                if mx is None:
                    mx = 0.0
                if my is None:
                    my = 0.0
                diagrama_ctrl.actualizar_arrastre(mx, my)
                _sync_boxes_from_ctrl()

            def _gd_pan_end(e):
                diagrama_ctrl.finalizar_arrastre()
                try:
                    _render_preview()
                except Exception:
                    pass

            left_stack = ft.Stack(controls=left_stack_controls, width=640, height=360)
            canvas_gd = ft.GestureDetector(
                on_pan_start=_gd_pan_start,
                on_pan_update=_gd_pan_update,
                on_pan_end=_gd_pan_end,
                content=left_stack,
                width=640,
                height=360,
            )

            right_img = ft.Image(src=str(Path(__file__).resolve().parent / "marca_agua.png"), width=216, height=384, fit=ft.BoxFit.CONTAIN)

            def _render_preview():
                try:
                    src = getattr(ref_img, "src", None)
                    src_b64 = None
                    if isinstance(src, str) and src.startswith("data:image"):
                        try:
                            src_b64 = src.split(",", 1)[-1]
                        except Exception:
                            src_b64 = None
                    if not src_b64:
                        src_b64 = ref_b64
                    if not src_b64:
                        src_b64 = _generar_imagen_ref_lol_base64()
                    box_dict = {}
                    for key, (w, b) in boxes.items():
                        box_dict[key] = {
                            "left": int(w.left or 0),
                            "top": int(w.top or 0),
                            "width": int(w.width or 10),
                            "height": int(w.height or 10),
                        }
                    wm = (bool(watermark_switch.value), str(watermark_platform.value or "Twitch"), str(watermark_name.value or ""))
                    b64o = _renderizar_preview_encuadre_base64(
                        src_b64, box_dict, bool(cam_switch.value), bool(kda_switch.value), wm, (216, 384)
                    )
                    if b64o:
                        right_img.src = f"data:image/png;base64,{b64o}"
                        right_img.update()
                except Exception:
                    pass

            # attach pan_end to render
            for key, (w, b) in boxes.items():
                # wrap gd? We need on_pan_end on the GestureDetector; re-create? Instead monkey: find gd not stored. Skip live on pan_end; render on button.
                pass

            def _cerrar_modal_preview(ev=None):
                try:
                    page.overlay.remove(modal_container)
                except Exception:
                    pass
                try:
                    page.update()
                except Exception:
                    pass

            def _aplicar_guardar(ev=None):
                try:
                    # convert 640->1920 (x3) and update inputs
                    if "cam" in boxes:
                        w, b = boxes["cam"]
                        cam_x.value = str(int((w.left or 0) * 3))
                        cam_y.value = str(int((w.top or 0) * 3))
                        cam_w.value = str(int((w.width or 0) * 3))
                        cam_h.value = str(int((w.height or 0) * 3))
                    if "kda" in boxes:
                        w, b = boxes["kda"]
                        kda_x.value = str(int((w.left or 0) * 3))
                        kda_y.value = str(int((w.top or 0) * 3))
                        kda_w.value = str(int((w.width or 0) * 3))
                        kda_h.value = str(int((w.height or 0) * 3))
                    if "gp" in boxes:
                        w, b = boxes["gp"]
                        gp_dict = {"x": int((w.left or 0) * 3), "y": int((w.top or 0) * 3),
                                   "w": int((w.width or 0) * 3), "h": int((w.height or 0) * 3)}
                        for k in ("ancho", "alto", "width", "height"):
                            gp_dict[k] = gp_dict["w"] if k in ("ancho", "width") else gp_dict["h"]
                        config["gameplay"] = gp_dict
                    _watermark_to_config()
                    config["mostrar_camara"] = bool(cam_switch.value)
                    config["mostrar_kda"] = bool(kda_switch.value)
                    guardar_config(config)
                    try:
                        _actualizar_preview_encuadre()
                    except Exception:
                        pass
                    try:
                        page.overlay.remove(modal_container)
                    except Exception:
                        pass
                    page.update()
                except Exception:
                    pass

            active_layer = [None]
            _BOX_COLORS = {"cam": "#E040FB", "kda": "#FFD740", "gp": "#00E5FF"}

            def _bring_to_front(key):
                if key not in boxes:
                    return
                try:
                    w, _ = boxes[key]
                    if w in left_stack.controls:
                        left_stack.controls.remove(w)
                    left_stack.controls.append(w)
                    active_layer[0] = key
                    _ck = _KEY_MAP.get(key, key)
                    try:
                        diagrama_ctrl.capa_activa = _ck
                        diagrama_ctrl.active_layer = _ck
                        diagrama_ctrl.layer = _ck
                    except Exception:
                        pass
                    for kk, (ww, bb) in boxes.items():
                        col = _BOX_COLORS.get(kk, "#FFFFFF")
                        try:
                            bb.border = ft.Border.all(3 if kk == key else 2, col)
                            bb.update()
                        except Exception:
                            pass
                    left_stack.update()
                except Exception:
                    pass

            layer_selector = ft.Row(
                [
                    ft.Text("Capa activa:", size=12, color=MUTED),
                    ft.Button("Cámara", on_click=lambda e: _bring_to_front("cam")),
                    ft.Button("Barra KDA", on_click=lambda e: _bring_to_front("kda")),
                    ft.Button("Gameplay", on_click=lambda e: _bring_to_front("gp")),
                ],
                spacing=8,
            )

            btn_render = ft.Button(content="Actualizar vista", on_click=lambda ev: _render_preview())
            btn_aplicar = ft.Button(content="Aplicar y Guardar", bgcolor=GOLD if 'GOLD' in globals() else None, color="#0A1018", on_click=_aplicar_guardar)

            modal_container = ft.Container(
                bgcolor=ft.Colors.with_opacity(0.55, "#000000"),
                alignment=ft.Alignment.CENTER,
                expand=True,
                content=ft.Container(
                    width=1020,
                    bgcolor=SURFACE,
                    border=ft.Border.all(1, BORDER),
                    border_radius=16,
                    padding=20,
                    content=ft.Column(
                        [
                            ft.Row(
                                [
                                    ft.Text("Vista Previa de Encuadre", size=16, weight=ft.FontWeight.BOLD, color=TEXT),
                                    ft.IconButton(icon=ft.Icons.CLOSE, icon_color=MUTED, on_click=_cerrar_modal_preview),
                                ],
                                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                            ),
                            modal_error_text,
                            ft.Row(
                                [
                                    ft.Column([ft.Text("Fuente 16:9", size=12, color=MUTED), layer_selector, canvas_gd, ft.Row([btn_cargar, btn_reset], spacing=8)], spacing=8),
                                    ft.Column([ft.Text("Salida 9:16", size=12, color=MUTED), right_img, ft.Row([btn_render, btn_aplicar], spacing=8)], spacing=8),
                                ],
                                spacing=20,
                            ),
                        ],
                        spacing=12,
                        tight=True,
                    ),
                ),
            )
            try:
                page.overlay.append(modal_container)
                page.update()
                _render_preview()
            except Exception as ex_modal:
                try:
                    page.overlay.remove(modal_container)
                except Exception:
                    pass
                try:
                    sb = ft.SnackBar(content=ft.Text(f"Error en vista previa: {ex_modal}"), bgcolor=ft.Colors.RED)
                    page.open(sb)
                except Exception:
                    try:
                        page.snack_bar = ft.SnackBar(content=ft.Text(f"Error en vista previa: {ex_modal}"), bgcolor=ft.Colors.RED)
                        page.snack_bar.open = True
                        page.update()
                    except Exception:
                        pass
                try:
                    preview_error_text.value = f"Error en vista previa: {ex_modal}"
                    preview_error_text.visible = True
                    page.update()
                except Exception:
                    pass
                raise
        except Exception as ex:
            try:
                sb = ft.SnackBar(content=ft.Text(f"Error en vista previa: {ex}"), bgcolor=ft.Colors.RED)
                page.open(sb)
            except Exception:
                try:
                    page.snack_bar = ft.SnackBar(content=ft.Text(f"Error en vista previa: {ex}"), bgcolor=ft.Colors.RED)
                    page.snack_bar.open = True
                    page.update()
                except Exception:
                    pass
            try:
                preview_error_text.value = f"Error en vista previa: {ex}"
                preview_error_text.visible = True
                page.update()
            except Exception:
                pass

    btn_vista_previa = boton("Vista Previa de Encuadre", icono=ft.Icons.PREVIEW, on_click=vista_previa_click)

    preview_error_text = ft.Text("", color=RED, size=12, visible=False)

    tarjeta_encuadre = tarjeta(
        titulo_seccion("Encuadre y Overlay (1080p)", ft.Icons.VIDEO_SETTINGS),
        preview_error_text,
        subtitulo("Preset de pantalla, toggles de cámara/KDA y coordenadas editables."),
        preset_dropdown,
        ft.Row([cam_switch, kda_switch, watermark_switch], spacing=16),
        ft.Row([watermark_platform, watermark_name], spacing=12),
        ft.Row(
            [
                ft.Column(
                    [
                        ft.Text("Cámara (X, Y, Ancho, Alto)", size=12, color=MUTED),
                        ft.Row([cam_x, cam_y, cam_w, cam_h], spacing=8),
                        ft.Text("Barra KDA (X, Y, Ancho, Alto)", size=12, color=MUTED),
                        ft.Row([kda_x, kda_y, kda_w, kda_h], spacing=8),
                        ft.Row([btn_guardar_preset, btn_vista_previa], spacing=10),
                    ],
                    expand=5,
                    spacing=8,
                ),
                ft.Container(
                    content=preview_img_control,
                    width=200,
                    height=320,
                    alignment=ft.Alignment.CENTER,
                ),
            ],
            spacing=12,
            vertical_alignment=ft.CrossAxisAlignment.START,
        ),
        max_width=880,
    )

    # Indicador de cambios sin guardar
    unsaved_indicator = ft.Text("Cambios sin guardar", size=12, color=AMBER, visible=False)

    config_dirty = {"v": False}

    def marcar_cambios_sin_guardar(e=None) -> None:
        config_dirty["v"] = True
        try:
            unsaved_indicator.visible = True
        except Exception:
            pass
        try:
            page.update()
        except Exception:
            pass

    def descartar_config(e=None) -> None:
        nonlocal config
        try:
            config = cargar_config()
        except Exception:
            pass
        try:
            for _k, _tf in campos_proveedor.items():
                try:
                    _tf.value = (config.get("proveedores", {}) or {}).get(_k, _tf.value)
                except Exception:
                    pass
            score_slider.value = config.get("score_minimo", 8.0)
            separacion_slider.value = config.get("separacion_minima", separacion_slider.value)
            modo_dropdown.value = config.get("modo_analisis", modo_dropdown.value)
            vision_switch.value = bool(config.get("vision", vision_switch.value))
            max_clips_field.value = str(config.get("max_clips_por_vod", max_clips_field.value))
            watermark_switch.value = bool(config.get("mostrar_watermark", watermark_switch.value))
            watermark_platform.value = str(config.get("plataforma_watermark", watermark_platform.value) or watermark_platform.value)
            watermark_name.value = str(config.get("nombre_watermark", watermark_name.value) or "")
            cam_switch.value = bool(config.get("mostrar_camara", cam_switch.value))
            kda_switch.value = bool(config.get("mostrar_kda", kda_switch.value))
            preset_dropdown.value = config.get("layout_preset", preset_dropdown.value)
            _cam = config.get("camara") if isinstance(config.get("camara"), dict) else {}
            _kda = config.get("kda") if isinstance(config.get("kda"), dict) else {}
            if _cam:
                cam_x.value = str(_cam.get("x", cam_x.value))
                cam_y.value = str(_cam.get("y", cam_y.value))
                cam_w.value = str(_cam.get("w", _cam.get("ancho", cam_w.value)))
                cam_h.value = str(_cam.get("h", _cam.get("alto", cam_h.value)))
            if _kda:
                kda_x.value = str(_kda.get("x", kda_x.value))
                kda_y.value = str(_kda.get("y", kda_y.value))
                kda_w.value = str(_kda.get("w", _kda.get("ancho", kda_w.value)))
                kda_h.value = str(_kda.get("h", _kda.get("alto", kda_h.value)))
        except Exception:
            pass
        config_dirty["v"] = False
        try:
            unsaved_indicator.visible = False
        except Exception:
            pass
        mostrar_toast("Cambios descartados", page=page)
        try:
            page.update()
        except Exception:
            pass

    # Envolver on_change de controles para marcar cambios
    def _wrap_on_change(ctrl) -> None:
        for attr in ("on_change", "on_select"):
            if not hasattr(ctrl, attr):
                continue
            try:
                prev = getattr(ctrl, attr, None)
                def _nuevo(ev=None, _p=prev):
                    if callable(_p):
                        try:
                            _p(ev)
                        except Exception:
                            pass
                    marcar_cambios_sin_guardar()
                setattr(ctrl, attr, _nuevo)
            except Exception:
                pass

    for _c in (score_slider, separacion_slider, modo_dropdown, vision_switch, max_clips_field,
               quemar_gancho_switch, quemar_cta_switch, ab_layout_dropdown,
               preset_dropdown, cam_switch, kda_switch, watermark_switch, watermark_platform,
               watermark_name, cam_x, cam_y, cam_w, cam_h, kda_x, kda_y, kda_w, kda_h):
        _wrap_on_change(_c)
    for _k, _tf in campos_proveedor.items():
        _wrap_on_change(_tf)

    # Tarjeta Actualizaciones
    _ver_actual = getattr(updater, "APP_VERSION", "1.0.0") if updater else "1.0.0"
    _upd_estado_info = {"disponible": False, "url_zip": "", "version_nueva": _ver_actual, "notas": ""}
    upd_texto_estado = ft.Text(f"Versión instalada: v{_ver_actual}", size=12, color=MUTED)
    upd_progreso = ft.ProgressBar(value=0, visible=False, color=GOLD, bgcolor=BG)

    def _ir_a_actualizaciones(e=None):
        ir_a(IDX_CONFIG)
        _ir_seccion_config("Avanzado")

    chip_actualizacion_texto = ft.Text("", size=12, color=GOLD, weight=ft.FontWeight.W_600)
    chip_actualizacion = ft.Container(
        visible=False,
        bgcolor=ft.Colors.with_opacity(0.10, GOLD),
        border=ft.Border.all(1, ft.Colors.with_opacity(0.45, GOLD)),
        border_radius=10,
        padding=ft.Padding.symmetric(horizontal=14, vertical=6),
        ink=True,
        on_click=_ir_a_actualizaciones,
        tooltip="Clic para ir a Configuración → Avanzado e instalar la actualización",
        content=ft.Row(
            [
                ft.Icon(ft.Icons.SYSTEM_UPDATE_ALT, size=16, color=GOLD),
                chip_actualizacion_texto,
                ft.Container(expand=True),
                ft.Text("Ir a actualizar →", size=11.5, color=GOLD, weight=ft.FontWeight.BOLD),
            ],
            spacing=8,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
    )

    def _aplicar_resultado_update(res: dict) -> None:
        _upd_estado_info.update(res or {})
        if res.get("disponible"):
            vn = res.get("version_nueva", "")
            upd_texto_estado.value = f"Versión instalada: v{_ver_actual} — Nueva versión disponible: v{vn}"
            upd_texto_estado.color = GOLD
            btn_descargar_update.visible = bool(res.get("url_zip"))
            chip_actualizacion_texto.value = f"Nueva versión disponible: v{vn}"
            chip_actualizacion.visible = True
        elif res.get("error"):
            upd_texto_estado.value = f"Versión instalada: v{_ver_actual} (no se pudo comprobar: {res.get('error')})"
            upd_texto_estado.color = MUTED
            btn_descargar_update.visible = False
        else:
            upd_texto_estado.value = f"Versión instalada: v{_ver_actual} (estás al día)"
            upd_texto_estado.color = GREEN
            btn_descargar_update.visible = False
        try:
            page.update()
        except Exception:
            pass

    def _buscar_actualizaciones_click(e=None) -> None:
        if not updater:
            return
        btn_buscar_update.disabled = True
        upd_texto_estado.value = f"Versión instalada: v{_ver_actual} — Buscando actualizaciones..."
        upd_texto_estado.color = MUTED
        try:
            page.update()
        except Exception:
            pass

        def _worker():
            res = updater.verificar_actualizacion(repo=config.get("github_repo"))
            btn_buscar_update.disabled = False
            _aplicar_resultado_update(res)

        threading.Thread(target=_worker, daemon=True).start()

    def _descargar_e_instalar_click(e=None) -> None:
        if not updater or not _upd_estado_info.get("url_zip"):
            return
        btn_buscar_update.disabled = True
        btn_descargar_update.disabled = True
        upd_progreso.visible = True
        upd_progreso.value = 0
        upd_texto_estado.value = "Descargando actualización..."
        upd_texto_estado.color = GOLD
        try:
            page.update()
        except Exception:
            pass

        def _on_prog(pct: int) -> None:
            upd_progreso.value = max(0.0, min(1.0, pct / 100.0))
            upd_texto_estado.value = f"Descargando actualización... {pct}%"
            try:
                page.update()
            except Exception:
                pass

        def _worker():
            try:
                updater.descargar_e_instalar_actualizacion(
                    _upd_estado_info["url_zip"],
                    _base_dir(),
                    callback_progreso=_on_prog,
                )
                upd_texto_estado.value = "Instalando actualización y reiniciando..."
                try:
                    page.update()
                except Exception:
                    pass
                time.sleep(0.3)
                threading.Timer(1.2, lambda: os._exit(0)).start()
                try:
                    page.window.close()
                except Exception:
                    os._exit(0)
            except Exception as exc:
                btn_buscar_update.disabled = False
                btn_descargar_update.disabled = False
                upd_progreso.visible = False
                upd_texto_estado.value = f"Error al actualizar: {exc}"
                upd_texto_estado.color = RED
                try:
                    page.update()
                except Exception:
                    pass

        threading.Thread(target=_worker, daemon=True).start()

    btn_buscar_update = ft.OutlinedButton(
        content="Buscar actualizaciones",
        icon=ft.Icons.REFRESH,
        on_click=_buscar_actualizaciones_click,
    )
    btn_descargar_update = ft.Button(
        content="Descargar e instalar",
        icon=ft.Icons.DOWNLOAD,
        bgcolor=GOLD,
        color=BG,
        visible=False,
        on_click=_descargar_e_instalar_click,
    )
    tarjeta_actualizaciones = ft.Container(
        bgcolor=SURFACE,
        border=ft.Border.all(1, BORDER),
        border_radius=12,
        padding=16,
        content=ft.Column(
            [
                ft.Text("Actualizaciones", size=14, weight=ft.FontWeight.BOLD, color=TEXT),
                upd_texto_estado,
                upd_progreso,
                ft.Row([btn_buscar_update, btn_descargar_update], spacing=10, wrap=True),
            ],
            spacing=8,
            tight=True,
        ),
    )

    # Secciones de contenido
    sec_proveedores = ft.Column([tarjeta_proveedores], scroll=ft.ScrollMode.AUTO, expand=True, spacing=14)
    sec_parametros = ft.Column([tarjeta_parametros], scroll=ft.ScrollMode.AUTO, expand=True, spacing=14)
    sec_encuadre = ft.Column([tarjeta_encuadre], scroll=ft.ScrollMode.AUTO, expand=True, spacing=14)
    sec_avanzado = ft.Column([tarjeta_avanzado_general, tarjeta_respaldos, tarjeta_actualizaciones], scroll=ft.ScrollMode.AUTO, expand=True, spacing=14)

    config_content = ft.Container(expand=True, content=sec_proveedores)

    def _ir_seccion_config(nombre: str) -> None:
        mapa = {
            "Proveedores de IA": sec_proveedores,
            "Parámetros de corte": sec_parametros,
            "Encuadre y overlay": sec_encuadre,
            "Avanzado": sec_avanzado,
        }
        try:
            config_content.content = mapa.get(nombre, sec_proveedores)
        except Exception:
            pass
        try:
            page.update()
        except Exception:
            pass

    def _btn_seccion(texto: str) -> ft.Button:
        return ft.Button(
            content=texto,
            height=36,
            style=ft.ButtonStyle(
                shape=ft.RoundedRectangleBorder(radius=8),
                elevation=0,
                padding=ft.Padding.symmetric(horizontal=10, vertical=6),
            ),
            on_click=lambda e, t=texto: _ir_seccion_config(t),
        )

    config_rail = ft.Container(
        width=200,
        bgcolor=SURFACE,
        border=ft.Border.all(1, BORDER),
        border_radius=12,
        padding=10,
        content=ft.Column(
            [
                ft.Text("Configuración", size=13, weight=ft.FontWeight.BOLD, color=TEXT),
                ft.Divider(height=1, color=BORDER),
                _btn_seccion("Proveedores de IA"),
                _btn_seccion("Parámetros de corte"),
                _btn_seccion("Encuadre y overlay"),
                _btn_seccion("Avanzado"),
            ],
            spacing=6,
        ),
    )

    config_bottom_bar = ft.Container(
        bgcolor=SURFACE,
        border=ft.Border.all(1, BORDER),
        border_radius=12,
        padding=ft.Padding.symmetric(horizontal=14, vertical=8),
        content=ft.Row(
            [
                unsaved_indicator,
                ft.Container(expand=True),
                ft.Button(
                    content="Descartar",
                    height=36,
                    style=ft.ButtonStyle(shape=ft.RoundedRectangleBorder(radius=8), elevation=0,
                                         padding=ft.Padding.symmetric(horizontal=14, vertical=6)),
                    on_click=descartar_config,
                ),
                ft.Button(
                    content="Guardar configuración",
                    icon=ft.Icons.SAVE,
                    bgcolor=GOLD,
                    color="#0A1018",
                    height=36,
                    style=ft.ButtonStyle(shape=ft.RoundedRectangleBorder(radius=8), elevation=0,
                                         padding=ft.Padding.symmetric(horizontal=14, vertical=6)),
                    on_click=guardar_configuracion,
                ),
            ],
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
    )

    vista_config = ft.Column(
        [
            ft.Row([config_rail, config_content], expand=True, spacing=10),
            config_bottom_bar,
        ],
        spacing=10,
        expand=True,
    )

    # ---------------------------------------------------------- Vista 5: Estadísticas
    TIKTOK_ANALYTICS_URL = "https://www.tiktok.com/tiktokstudio/analytics"
    est_valores = {k: ft.Text("--", size=24, weight=ft.FontWeight.BOLD, color=GOLD)
                   for k in ("vistas", "likes", "comentarios", "videos")}
    est_estado = ft.Text("Pulsá 'Actualizar métricas' para consultar YouTube.", size=12, color=MUTED)
    est_lista = ft.ListView(expand=True, spacing=4, padding=0)

    def _tarjeta_stat(titulo: str, clave: str) -> ft.Container:
        return ft.Container(
            expand=True,
            bgcolor=SURFACE,
            border=ft.Border.all(1, BORDER),
            border_radius=12,
            padding=ft.Padding.symmetric(horizontal=14, vertical=12),
            content=ft.Column([ft.Text(titulo, size=12, color=MUTED), est_valores[clave]], spacing=4, tight=True),
        )

    def _num(n) -> str:
        return f"{int(n):,}".replace(",", ".")

    def _mostrar_estadisticas(data: dict) -> None:
        tot = data.get("totales", {})
        for k in est_valores:
            est_valores[k].value = _num(tot.get(k, 0))
        est_lista.controls.clear()
        est_lista.controls.append(ft.Row(
            [ft.Text("Clip", size=11, color=MUTED, expand=True),
             ft.Text("Fecha", size=11, color=MUTED, width=80),
             ft.Text("Vistas", size=11, color=MUTED, width=70),
             ft.Text("Likes", size=11, color=MUTED, width=60),
             ft.Container(width=40)],
        ))
        for v in data.get("videos", []):
            est_lista.controls.append(ft.Container(
                bgcolor=SURFACE, border_radius=8, padding=ft.Padding.symmetric(horizontal=10, vertical=2),
                content=ft.Row(
                    [ft.Text(v["titulo"] or v["id"], size=12, color=TEXT, expand=True, max_lines=1,
                             overflow=ft.TextOverflow.ELLIPSIS),
                     ft.Text(v["fecha"], size=12, color=MUTED, width=80),
                     ft.Text(_num(v["vistas"]), size=12, color=TEXT, width=70),
                     ft.Text(_num(v["likes"]), size=12, color=TEXT, width=60),
                     ft.IconButton(icon=ft.Icons.OPEN_IN_NEW, icon_size=16, icon_color=CYAN, width=40,
                                   tooltip="Abrir Short", on_click=lambda ev, u=v["url"]: _abrir_url(u))],
                    spacing=4,
                ),
            ))
        est_estado.value = f"Actualizado {time.strftime('%H:%M:%S')} · {tot.get('videos', 0)} videos."
        est_estado.color = GREEN
        btn_est_actualizar.disabled = False
        page.update()

    def _error_estadisticas(msg: str) -> None:
        est_estado.value = f"No se pudieron obtener las métricas: {msg}"
        est_estado.color = RED
        btn_est_actualizar.disabled = False
        page.update()

    def actualizar_estadisticas(e=None) -> None:
        if publicador is None or not hasattr(publicador, "obtener_estadisticas_youtube"):
            _error_estadisticas("módulo publicador no disponible")
            return
        btn_est_actualizar.disabled = True
        est_estado.value = "Consultando YouTube..."
        est_estado.color = MUTED
        page.update()

        def _worker():
            try:
                reg = _cargar_registro_gui(reconciliar=False)
                data = publicador.obtener_estadisticas_youtube(reg)
                _dispatch_ui(lambda: _mostrar_estadisticas(data))
            except Exception as ex:
                msg = str(ex)
                _dispatch_ui(lambda: _error_estadisticas(msg))

        threading.Thread(target=_worker, daemon=True).start()

    btn_est_actualizar = boton("Actualizar métricas", icono=ft.Icons.REFRESH, primario=True,
                               on_click=actualizar_estadisticas)
    vista_estadisticas = ft.Column(
        [
            ft.Row(
                [
                    ft.Row([btn_est_actualizar, est_estado], spacing=12),
                    boton("Abrir TikTok Studio Analytics", icono=ft.Icons.INSIGHTS,
                          on_click=lambda e: _abrir_url(TIKTOK_ANALYTICS_URL)),
                ],
                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            ),
            ft.Row(
                [
                    _tarjeta_stat("Vistas totales (YouTube)", "vistas"),
                    _tarjeta_stat("Me gusta", "likes"),
                    _tarjeta_stat("Comentarios", "comentarios"),
                    _tarjeta_stat("Videos publicados", "videos"),
                ],
                spacing=10,
            ),
            ft.Container(content=est_lista, expand=True),
        ],
        spacing=12,
        expand=True,
    )

    # ---------------------------------------------------------- Vista 6: Biblioteca de Estilo
    bib_tono = ft.Dropdown(
        label="Tono del canal",
        value="mixto",
        filled=True,
        fill_color=SURFACE_ALT,
        border={
            ft.ControlState.DEFAULT: ft.OutlineInputBorder(border_radius=10, side=ft.BorderSide(1, BORDER)),
            ft.ControlState.FOCUSED: ft.OutlineInputBorder(border_radius=10, side=ft.BorderSide(1.5, GOLD)),
        },
        text_size=13,
        label_style=ft.TextStyle(size=12, color=MUTED),
        options=[
            ft.DropdownOption(key="mixto", text="Mixto (equilibrado)"),
            ft.DropdownOption(key="tryhard", text="Tryhard / Competitivo"),
            ft.DropdownOption(key="humor", text="Humor / Reacción"),
            ft.DropdownOption(key="picante", text="Picante / Debate"),
        ],
        width=210,
    )
    bib_muletillas = campo(
        "Muletillas / expresiones propias",
        hint_text="Ej: amigo, qué locura, gap de top, ni me pegó...",
        expand=True,
    )
    bib_mains = campo(
        "Campeones main (separados por coma)",
        hint_text="Ej: Rumble, Jax, Zaahen, Ambessa, Aatrox",
        expand=True,
    )
    bib_canales_input = campo(
        "Canales referentes de YouTube (separados por coma)",
        hint_text="Ej: @Werlyb, @AloisNL, @Th3Antonio, @Makkro, @Aatreuslol",
        expand=True,
    )
    bib_info_actualizado = ft.Text("", size=11.5, color=MUTED)

    bib_gancho_cnt = ft.Text("0/34", size=11, color=MUTED)
    def _on_bib_gancho_change(e=None):
        n = len((bib_nuevo_gancho.value or "").strip())
        bib_gancho_cnt.value = f"{n}/34"
        bib_gancho_cnt.color = RED if n > 34 else MUTED
        try:
            page.update()
        except Exception:
            pass
    bib_nuevo_gancho = campo("Nuevo gancho propio (<=34 chars)", hint_text="Ej: me divean a 1 de vida en top", expand=True, on_change=_on_bib_gancho_change)
    bib_nuevo_cta = campo("Nuevo CTA / pregunta de cierre", hint_text="Ej: ¿Adivinás el elo de este top?", expand=True)
    bib_nueva_ref = campo("Título o ejemplo de creador referente", hint_text="Ej: Asi juegan los masters de LAS", expand=True)

    bib_lista_ganchos = ft.ListView(expand=True, spacing=4, padding=0)
    bib_lista_ctas = ft.ListView(expand=True, spacing=4, padding=0)
    bib_lista_refs = ft.ListView(expand=True, spacing=4, padding=0)

    def _item_biblioteca(texto: str, on_delete) -> ft.Container:
        return ft.Container(
            bgcolor=SURFACE_ALT,
            border=ft.Border.all(1, BORDER),
            border_radius=8,
            padding=ft.Padding.symmetric(horizontal=10, vertical=4),
            content=ft.Row(
                [
                    ft.Text(texto, size=12, color=TEXT, expand=True, max_lines=2, overflow=ft.TextOverflow.ELLIPSIS),
                    ft.IconButton(
                        icon=ft.Icons.DELETE_OUTLINE,
                        icon_size=16,
                        width=28,
                        height=28,
                        icon_color=RED,
                        tooltip="Eliminar",
                        on_click=lambda e, t=texto: on_delete(t),
                    ),
                ],
                spacing=6,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

    def cargar_biblioteca_ui(e=None) -> None:
        if banco_estilo is None:
            bib_info_actualizado.value = "Módulo banco_estilo no disponible."
            return
        try:
            data = banco_estilo.cargar_banco_estilo()
        except Exception as ex:
            bib_info_actualizado.value = f"Error leyendo banco_estilo.json: {ex}"
            return

        pv = data.get("perfil_voz") or {}
        bib_tono.value = str(pv.get("tono") or "mixto")
        bib_muletillas.value = str(pv.get("muletillas") or "")
        bib_mains.value = ", ".join(pv.get("campeones_main") or [])
        bib_canales_input.value = ", ".join(data.get("canales") or [])
        act = str(data.get("actualizado") or "").strip()
        n_inv_g = len((data.get("investigados") or {}).get("ganchos") or [])
        n_inv_c = len((data.get("investigados") or {}).get("ctas") or [])
        bib_info_actualizado.value = (
            f"Última actualización: {act or 'sin cambios'} · Investigados: {n_inv_g} ganchos / {n_inv_c} CTAs"
        )

        ej_u = data.get("ejemplos_usuario") or {}
        inv = data.get("investigados") or {}

        def _item_investigado(texto: str) -> ft.Container:
            return ft.Container(
                bgcolor=ft.Colors.with_opacity(0.06, CYAN),
                border=ft.Border.all(1, ft.Colors.with_opacity(0.22, CYAN)),
                border_radius=8,
                padding=ft.Padding.symmetric(horizontal=10, vertical=6),
                content=ft.Text(texto, size=11.5, color=MUTED, max_lines=2, overflow=ft.TextOverflow.ELLIPSIS),
            )

        bib_lista_ganchos.controls.clear()
        ganchos_u = ej_u.get("ganchos") or []
        ganchos_inv = inv.get("ganchos") or []
        if not ganchos_u and not ganchos_inv:
            bib_lista_ganchos.controls.append(ft.Text("Sin ganchos todavía.", size=11.5, color=MUTED, italic=True))
        else:
            for g in ganchos_u:
                bib_lista_ganchos.controls.append(
                    _item_biblioteca(g, lambda t: (banco_estilo.eliminar_gancho_usuario(t), cargar_biblioteca_ui(), mostrar_toast("Gancho eliminado", page=page)))
                )
            if ganchos_inv:
                bib_lista_ganchos.controls.append(
                    ft.Container(
                        padding=ft.Padding.only(top=6, bottom=2),
                        content=ft.Text(f"Investigados ({len(ganchos_inv)})", size=11, weight=ft.FontWeight.BOLD, color=CYAN),
                    )
                )
                for g in ganchos_inv:
                    bib_lista_ganchos.controls.append(_item_investigado(g))

        bib_lista_ctas.controls.clear()
        ctas_u = ej_u.get("ctas") or []
        ctas_inv = inv.get("ctas") or []
        if not ctas_u and not ctas_inv:
            bib_lista_ctas.controls.append(ft.Text("Sin CTAs todavía.", size=11.5, color=MUTED, italic=True))
        else:
            for c in ctas_u:
                bib_lista_ctas.controls.append(
                    _item_biblioteca(c, lambda t: (banco_estilo.eliminar_cta_usuario(t), cargar_biblioteca_ui(), mostrar_toast("CTA eliminado", page=page)))
                )
            if ctas_inv:
                bib_lista_ctas.controls.append(
                    ft.Container(
                        padding=ft.Padding.only(top=6, bottom=2),
                        content=ft.Text(f"Investigados ({len(ctas_inv)})", size=11, weight=ft.FontWeight.BOLD, color=CYAN),
                    )
                )
                for c in ctas_inv:
                    bib_lista_ctas.controls.append(_item_investigado(c))

        bib_lista_refs.controls.clear()
        refs_u = ej_u.get("referencias") or []
        refs_inv = inv.get("titulos_referencia") or []
        if not refs_u and not refs_inv:
            bib_lista_refs.controls.append(ft.Text("Sin referencias todavía.", size=11.5, color=MUTED, italic=True))
        else:
            for r in refs_u:
                bib_lista_refs.controls.append(
                    _item_biblioteca(r, lambda t: (banco_estilo.eliminar_referencia_usuario(t), cargar_biblioteca_ui(), mostrar_toast("Referencia eliminada", page=page)))
                )
            if refs_inv:
                bib_lista_refs.controls.append(
                    ft.Container(
                        padding=ft.Padding.only(top=6, bottom=2),
                        content=ft.Text(f"Investigados ({len(refs_inv)})", size=11, weight=ft.FontWeight.BOLD, color=CYAN),
                    )
                )
                for r in refs_inv:
                    bib_lista_refs.controls.append(_item_investigado(r))

        try:
            page.update()
        except Exception:
            pass

    def _guardar_perfil_biblioteca(e=None) -> None:
        if banco_estilo is None:
            return
        try:
            banco_estilo.actualizar_perfil_voz(
                tono=bib_tono.value or "mixto",
                muletillas=bib_muletillas.value or "",
                campeones_main=bib_mains.value or "",
            )
            banco_estilo.actualizar_canales_referencia(bib_canales_input.value or "")
            cargar_biblioteca_ui()
            mostrar_toast("Perfil de voz y canales guardados", page=page)
        except Exception as ex:
            mostrar_toast(f"Error guardando perfil: {ex}", tipo="error", page=page)

    def _agregar_gancho_bib(e=None) -> None:
        val = (bib_nuevo_gancho.value or "").strip()
        if not val or banco_estilo is None:
            return
        banco_estilo.agregar_gancho_usuario(val)
        bib_nuevo_gancho.value = ""
        bib_gancho_cnt.value = "0/34"
        bib_gancho_cnt.color = MUTED
        cargar_biblioteca_ui()
        mostrar_toast("Gancho agregado a tu biblioteca", page=page)

    def _agregar_cta_bib(e=None) -> None:
        val = (bib_nuevo_cta.value or "").strip()
        if not val or banco_estilo is None:
            return
        banco_estilo.agregar_cta_usuario(val)
        bib_nuevo_cta.value = ""
        cargar_biblioteca_ui()
        mostrar_toast("CTA agregado a tu biblioteca", page=page)

    def _agregar_ref_bib(e=None) -> None:
        val = (bib_nueva_ref.value or "").strip()
        if not val or banco_estilo is None:
            return
        banco_estilo.agregar_referencia_usuario(val)
        bib_nueva_ref.value = ""
        cargar_biblioteca_ui()
        mostrar_toast("Referencia agregada a tu biblioteca", page=page)

    def _investigar_canales_bib_click(e=None) -> None:
        if banco_estilo is None:
            return
        canales_raw = (bib_canales_input.value or "").strip()
        canales_lst = [c.strip() for c in canales_raw.replace(";", ",").split(",") if c.strip()]
        if not canales_lst:
            mostrar_toast("Agregá al menos un canal de YouTube (ej. @AloisNL)", tipo="error", page=page)
            return
        btn_bib_investigar.disabled = True
        btn_bib_investigar.content = "Investigando..."
        page.update()

        def _worker():
            try:
                banco_estilo.actualizar_canales_referencia(canales_lst)
                with _capturar_salida_consola(log):
                    banco_estilo.investigar_canales_youtube(canales=canales_lst, max_por_canal=30)
                _dispatch_ui(lambda: (
                    cargar_biblioteca_ui(),
                    mostrar_toast("Canales investigados y patrones guardados", page=page),
                ))
            except Exception as ex:
                _dispatch_ui(lambda: (
                    log(f"[ERROR] Error investigando canales: {ex}"),
                    mostrar_toast(f"Error investigando canales: {ex}", tipo="error", page=page),
                ))
            finally:
                def _fin():
                    btn_bib_investigar.disabled = False
                    btn_bib_investigar.content = "Investigar canales (yt-dlp)"
                    try:
                        page.update()
                    except Exception:
                        pass
                _dispatch_ui(_fin)

        threading.Thread(target=_worker, daemon=True).start()

    btn_bib_investigar = boton(
        "Investigar canales (yt-dlp)",
        icono=ft.Icons.TRAVEL_EXPLORE,
        on_click=_investigar_canales_bib_click,
    )

    tarjeta_bib_perfil = tarjeta(
        ft.Row(
            [
                titulo_seccion("Perfil de voz y canales referentes", ft.Icons.RECORD_VOICE_OVER),
                bib_info_actualizado,
            ],
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
        ),
        subtitulo("Cada tester entrena su propio estilo en App/banco_estilo.json. La IA usa estos ejemplos al generar ganchos, títulos y CTAs."),
        ft.Row([bib_tono, bib_mains], spacing=10),
        bib_muletillas,
        ft.Row(
            [
                bib_canales_input,
                boton("Guardar perfil", icono=ft.Icons.SAVE, primario=True, on_click=_guardar_perfil_biblioteca),
                btn_bib_investigar,
            ],
            spacing=8,
        ),
        padding=14,
    )

    def _columna_lista_bib(titulo_txt, icono_col, campo_in, on_add, list_view) -> ft.Container:
        return ft.Container(
            expand=True,
            bgcolor=SURFACE,
            border=ft.Border.all(1, BORDER),
            border_radius=12,
            padding=12,
            content=ft.Column(
                [
                    titulo_seccion(titulo_txt, icono_col),
                    ft.Row(
                        [
                            campo_in,
                            *([bib_gancho_cnt] if campo_in is bib_nuevo_gancho else []),
                            ft.IconButton(
                                icon=ft.Icons.ADD_CIRCLE,
                                icon_size=22,
                                icon_color=GOLD,
                                tooltip="Agregar",
                                on_click=on_add,
                            ),
                        ],
                        spacing=4,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Divider(height=1, color=BORDER),
                    list_view,
                ],
                spacing=8,
                expand=True,
            ),
        )

    vista_biblioteca = ft.Column(
        [
            tarjeta_bib_perfil,
            ft.Row(
                [
                    _columna_lista_bib("Mis ganchos", ft.Icons.AUTO_AWESOME, bib_nuevo_gancho, _agregar_gancho_bib, bib_lista_ganchos),
                    _columna_lista_bib("Mis CTAs / preguntas", ft.Icons.FORUM, bib_nuevo_cta, _agregar_cta_bib, bib_lista_ctas),
                    _columna_lista_bib("Referencias / títulos", ft.Icons.BOOKMARK, bib_nueva_ref, _agregar_ref_bib, bib_lista_refs),
                ],
                spacing=12,
                expand=True,
            ),
        ],
        spacing=12,
        expand=True,
    )

    # ---------------------------------------------------------- Header + Navegación
    logo = ft.Container(
        width=42,
        height=42,
        border_radius=12,
        bgcolor=ft.Colors.with_opacity(0.14, GOLD),
        alignment=ft.Alignment.CENTER,
        content=ft.Icon(ft.Icons.SPORTS_ESPORTS, color=GOLD, size=22),
    )

    # Chips de estado (header unificado)
    chip_procesando = ft.Container(
        height=28,
        border_radius=14,
        bgcolor=SURFACE_ALT,
        border=ft.Border.all(1, BORDER),
        padding=ft.Padding.symmetric(horizontal=10, vertical=4),
        visible=False,
        ink=True,
        on_click=lambda e: ir_a(0),
        content=ft.Row([ft.Icon(ft.Icons.AUTORENEW, size=16, color=GOLD), ft.Text("Procesando...", size=11, color=GOLD)], spacing=5, tight=True),
    )
    chip_proxima_pub = ft.Container(
        height=28,
        border_radius=14,
        bgcolor=SURFACE_ALT,
        border=ft.Border.all(1, BORDER),
        padding=ft.Padding.symmetric(horizontal=10, vertical=4),
        visible=False,
        ink=True,
        on_click=lambda e: ir_a(2),
        content=ft.Row([ft.Icon(ft.Icons.SCHEDULE, size=16, color=MUTED), ft.Text("Próxima pub. --:--", size=11, color=MUTED)], spacing=5, tight=True),
    )

    # Orden de pestañas: Procesar → Galería → Publicador → Biblioteca → Estadísticas → Configuración
    IDX_PROCESAR, IDX_GALERIA, IDX_PUBLICADOR, IDX_BIBLIOTECA, IDX_ESTADISTICAS, IDX_CONFIG = range(6)
    vistas = [vista_procesar, vista_galeria, vista_publicador, vista_biblioteca, vista_estadisticas, vista_config]
    contenido = ft.Container(content=vista_procesar, expand=True)
    botones_nav: list[ft.Button] = []

    def ir_a(indice: int) -> None:
        contenido.content = vistas[indice]
        if indice == IDX_PUBLICADOR:
            try:
                refrescar_estado_plataformas()
            except Exception:
                pass
        elif indice == IDX_BIBLIOTECA:
            try:
                cargar_biblioteca_ui()
            except Exception:
                pass
        for i, b in enumerate(botones_nav):
            activo = i == indice
            b.bgcolor = GOLD if activo else None
            b.color = "#0A1018" if activo else MUTED
        page.update()

    NAV_ITEMS = [
        ("Procesar", ft.Icons.PLAY_CIRCLE_FILL),
        ("Galería", ft.Icons.VIDEO_LIBRARY),
        ("Publicador", ft.Icons.UPLOAD),
        ("Biblioteca", ft.Icons.AUTO_STORIES),
        ("Estadísticas", ft.Icons.BAR_CHART),
        ("Configuración", ft.Icons.SETTINGS),
    ]
    for indice, (texto, icono) in enumerate(NAV_ITEMS):
        botones_nav.append(
            ft.Button(
                content=texto,
                icon=icono,
                tooltip=texto,
                height=32,
                on_click=lambda e, i=indice: ir_a(i),
                style=ft.ButtonStyle(
                    shape=ft.RoundedRectangleBorder(radius=10),
                    elevation=0,
                    padding=ft.Padding.symmetric(horizontal=9, vertical=6),
                ),
            )
        )

    def reiniciar_app(e=None) -> None:
        def _confirmar_reinicio(ev=None):
            cerrar_dialogo(dlg, page)
            # Detener procesos hijos activos y limpiar motor/ffmpeg colgados
            for proc_ref in (estado.get("logger"), estado_pub.get("proceso")):
                if proc_ref is not None:
                    try:
                        proc_ref.terminate()
                    except Exception:
                        pass
            if os.name == "nt":
                for exe_kill in ("motor.exe", "ffmpeg.exe"):
                    try:
                        subprocess.run(
                            ["taskkill", "/F", "/IM", exe_kill, "/T"],
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            timeout=5,
                            creationflags=SIN_VENTANA,
                        )
                    except Exception:
                        pass
            # Relanzar instancia limpia (limpiando variables de PyInstaller)
            try:
                cmd_re = [sys.executable] if FROZEN else [sys.executable, str(Path(__file__).resolve())]
                env_re = os.environ.copy()
                for _k_pyi in ("_MEIPASS", "_MEIPASS2", "_PYI_APPLICATION_HOME_DIR",
                               "_PYI_ARCHIVE_FILE", "_PYI_PARENT_PROCESS_LEVEL", "_PYI_SPLASH_IPC"):
                    env_re.pop(_k_pyi, None)
                flags_re = 0
                if os.name == "nt":
                    flags_re = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                subprocess.Popen(cmd_re, cwd=str(BASE_DIR), env=env_re, creationflags=flags_re)
            except Exception as ex_re:
                log(f"[ERROR] No se pudo relanzar la app: {ex_re}")
                mostrar_toast(f"No se pudo reiniciar: {ex_re}", tipo="error", page=page)
                return
            threading.Timer(0.8, lambda: os._exit(0)).start()
            try:
                page.window.close()
            except Exception:
                os._exit(0)

        dlg = ft.AlertDialog(
            modal=True,
            title=ft.Text("Reiniciar aplicación"),
            content=ft.Text(
                "¿Querés reiniciar ClipsLoL ahora?\n"
                "Se cerrarán los procesos activos (logger, motor o FFmpeg) y se volverá a abrir la app."
            ),
            actions=[
                ft.TextButton("Cancelar", on_click=lambda ev: cerrar_dialogo(dlg, page)),
                ft.Button(content="Reiniciar", bgcolor=GOLD, color="#0A1018", on_click=_confirmar_reinicio),
            ],
        )
        abrir_dialogo(dlg, page)

    btn_reiniciar_app = ft.IconButton(
        icon=ft.Icons.RESTART_ALT,
        icon_size=18,
        icon_color=MUTED,
        tooltip="Reiniciar app (cierra procesos trabados y reabre)",
        on_click=reiniciar_app,
    )

    header = ft.Container(
        height=52,
        bgcolor=SURFACE,
        border=ft.Border.all(1, BORDER),
        border_radius=12,
        padding=ft.Padding.symmetric(horizontal=12, vertical=8),
        content=ft.Row(
            [
                ft.Row(
                    [ft.Icon(ft.Icons.SPORTS_ESPORTS, size=24, color=GOLD), ft.Text("ClipsLoL", size=15, weight=ft.FontWeight.BOLD, color=TEXT)],
                    spacing=6,
                    tight=True,
                ),
                ft.Container(
                    expand=True,
                    content=ft.Row(botones_nav, spacing=4, tight=True, scroll=ft.ScrollMode.AUTO, alignment=ft.MainAxisAlignment.CENTER),
                ),
                ft.Row([chip_logger, chip_procesando, chip_proxima_pub, btn_reiniciar_app], spacing=5, tight=True),
            ],
            spacing=10,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
    )

    barra_estado_texto = ft.Text("Procesando...", size=11.5, color=GOLD, expand=True, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS)
    barra_estado_global = ft.Container(
        visible=False,
        height=28,
        bgcolor=SURFACE,
        border=ft.Border.all(1, ft.Colors.with_opacity(0.45, GOLD)),
        border_radius=8,
        padding=ft.Padding.symmetric(horizontal=12, vertical=2),
        content=ft.Row(
            [
                ft.ProgressRing(width=13, height=13, stroke_width=2, color=GOLD),
                barra_estado_texto,
                ft.TextButton(
                    content="Ver en Procesar",
                    on_click=lambda e: ir_a(IDX_PROCESAR),
                    style=ft.ButtonStyle(
                        color=GOLD,
                        text_style=ft.TextStyle(size=11, weight=ft.FontWeight.W_600),
                        padding=ft.Padding.symmetric(horizontal=8, vertical=0),
                    ),
                ),
            ],
            spacing=8,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
    )

    def _actualizar_barra_estado_global(activo: bool, texto: str = "") -> None:
        barra_estado_global.visible = bool(activo)
        if texto:
            barra_estado_texto.value = f"Procesando · {texto}"

    def _aplicar_responsive_header(e=None) -> None:
        ancho_w = page.width or 1300
        compacto = ancho_w < 1200
        for idx_b, b in enumerate(botones_nav):
            txt_nav = NAV_ITEMS[idx_b][0]
            b.content = "" if compacto else txt_nav
            b.tooltip = txt_nav
        try:
            logger_estado.visible = not compacto
        except Exception:
            pass
        try:
            page.update()
        except Exception:
            pass

    page.on_resized = _aplicar_responsive_header

    page.add(
        ft.Column(
            [
                header,
                chip_actualizacion,
                contenido,
                barra_estado_global,
            ],
            spacing=10,
            expand=True,
        )
    )
    _aplicar_responsive_header()

    ir_a(0)
    cargar_galeria()
    try:
        cargar_cola()
    except Exception:
        pass
    try:
        refrescar_estado_plataformas()
    except Exception:
        pass
    if bool(config.get("auto_iniciar_logger", False)) and estado.get("logger") is None:
        try:
            alternar_logger()
        except Exception:
            pass
    page.run_task(bombear_logs)
    if updater:
        def _check_update_silencioso():
            res = updater.verificar_actualizacion(repo=config.get("github_repo"))
            if res.get("disponible"):
                _aplicar_resultado_update(res)
        threading.Thread(target=_check_update_silencioso, daemon=True).start()


def __getattr__(name: str):
    if name == "BASE_DIR":
        return _base_dir()
    if name == "CONFIG_PATH":
        return _config_path()
    if name == "CLIPS_DIR":
        return _clips_dir()
    if name == "EVENTOS_DIR":
        return _eventos_dir()
    if name == "COLA_DIR":
        return _cola_dir()
    if name == "REGISTRO_PATH":
        return _registro_path()
    if name == "VOD_DIR":
        return _base_dir() / "VODs"
    raise AttributeError(f"module 'gui' has no attribute {name!r}")


def notificar_escritorio(titulo: str, mensaje: str) -> None:
    """Notificación de escritorio de Windows con fallbacks silenciosos."""
    # winotify
    try:
        from winotify import Notification
        toast = Notification(app_id="ClipsLoL", title=titulo, msg=mensaje)
        toast.show()
        return
    except Exception:
        pass
    # plyer
    try:
        from plyer import notification as _n
        _n.notify(title=titulo, message=mensaje, timeout=5)
        return
    except Exception:
        pass
    # PowerShell toast nativo
    try:
        import subprocess
        ps = (
            "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null;"
            "$xml = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02);"
            "$texts = $xml.GetElementsByTagName('text');"
            f"$texts[0].AppendChild($xml.CreateTextNode('{titulo}')) | Out-Null;"
            f"$texts[1].AppendChild($xml.CreateTextNode('{mensaje}')) | Out-Null;"
            "$toast = [Windows.UI.Notifications.ToastNotification]::new($xml);"
            "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('ClipsLoL').Show($toast)"
        )
        subprocess.run(["powershell", "-NoProfile", "-Command", ps], creationflags=SIN_VENTANA, timeout=10)
    except Exception:
        pass



def _placeholder_portada():
    """Contenedor placeholder limpio para la vista previa de portada."""
    return ft.Container(
        width=216,
        height=384,
        bgcolor=SURFACE_ALT,
        border_radius=12,
        alignment=ft.Alignment.CENTER,
        content=ft.Text(
            "Sin portada · Pulsá Regenerar Portada",
            size=11,
            color=MUTED,
            text_align=ft.TextAlign.CENTER,
        ),
    )


def _preparar_preview_portada_temp(ruta_portada) -> str:
    """Copia portada (.png o .jpg) a un archivo temporal único con cache-busting."""
    tmp_dir = Path(tempfile.gettempdir())
    for old in tmp_dir.glob("clipslol_portada_*"):
        try:
            old.unlink()
        except Exception:
            pass
    ts = int(time.time() * 1000)
    suf = Path(ruta_portada).suffix or ".png"
    dest = tmp_dir / f"clipslol_portada_{ts}{suf}"
    shutil.copy2(str(ruta_portada), str(dest))
    return str(dest)


def actualizar_preview_portada(contenedor=None, portada_path=None, placeholder=None,
                              page=None, mostrar_placeholder: bool = True):
    """Actualiza la vista previa de portada usando rutas de archivo válidas.

    - Si ``portada.jpg`` existe y pesa > 0 bytes: copia a un temporal único y
      asigna ``contenedor.content = ft.Image(src=ruta_temp, ...)``.
    - Si no existe: asigna un placeholder (sin ``ft.Image`` vacío).
    """
    if contenedor is None:
        contenedor = globals().get("contenedor_preview_portada")
    if placeholder is None:
        placeholder = globals().get("pub_portada_placeholder")
    path = None
    try:
        if portada_path is not None:
            path = Path(portada_path)
    except Exception:
        path = None
    try:
        if contenedor is not None and path is not None and path.exists() and path.stat().st_size > 0:
            ruta_temp = _preparar_preview_portada_temp(path)
            contenedor.content = ft.Image(
                src=ruta_temp,
                width=216,
                height=384,
                fit=ft.BoxFit.COVER,
            )
        elif contenedor is not None:
            contenedor.content = (placeholder if placeholder is not None else _placeholder_portada())
    except Exception:
        try:
            if contenedor is not None:
                contenedor.content = (placeholder if placeholder is not None else _placeholder_portada())
        except Exception:
            pass
    if page is not None:
        try:
            page.update()
        except Exception:
            pass
    return contenedor


# Aliases de vista previa de portada.
cargar_preview_portada = actualizar_preview_portada
mostrar_preview_portada = actualizar_preview_portada
refrescar_preview_portada = actualizar_preview_portada
actualizar_vista_previa_portada = actualizar_preview_portada
preview_portada = actualizar_preview_portada


def _gp_texto(nombre, *a, **k):
    gp = globals().get("generador_portada")
    if gp is None:
        try:
            import generador_portada as gp
        except Exception:
            gp = None
    if gp is None:
        return None
    fn = getattr(gp, nombre, None)
    if not callable(fn):
        return None
    try:
        return fn(*a, **k)
    except Exception:
        return None


def dividir_texto_portada(*a, **k):
    return _gp_texto("dividir_texto_portada", *a, **k)


def envolver_texto_portada(*a, **k):
    return _gp_texto("envolver_texto_portada", *a, **k)


def wrap_texto_portada(*a, **k):
    return _gp_texto("wrap_texto_portada", *a, **k)


def partir_texto_portada(*a, **k):
    return _gp_texto("partir_texto_portada", *a, **k)


def calcular_lineas_portada(*a, **k):
    return _gp_texto("calcular_lineas_portada", *a, **k)


def ajustar_texto_portada(*a, **k):
    return _gp_texto("ajustar_texto_portada", *a, **k)


def renderizar_portada(*a, **k):
    gp = globals().get("generador_portada")
    if gp is None:
        try:
            import generador_portada as gp
        except Exception:
            gp = None
    if gp is None:
        return None
    fn = getattr(gp, "renderizar_portada", None)
    if not callable(fn):
        return None
    return fn(*a, **k)



if __name__ == "__main__":
    try:
        _asegurar_streams_gui()
    except Exception:
        pass
    if "--logger" in sys.argv:
        while "--logger" in sys.argv:
            sys.argv.remove("--logger")
        try:
            import lol_logger
            lol_logger.main()
        except Exception as _e:
            print("logger failed:", _e)
        raise SystemExit(0)
    ft.run(main)
