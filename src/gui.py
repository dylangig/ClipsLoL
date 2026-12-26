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
from ui.tema import (
    AMBER,
    BG,
    BORDER,
    CONSOLA_BG,
    CYAN,
    GOLD,
    GREEN,
    MUTED,
    RED,
    SURFACE,
    SURFACE_ALT,
    TEXT,
    abrir_dialogo,
    badge_estado,
    boton,
    campo,
    cerrar_dialogo,
    mostrar_toast,
    subtitulo,
    tarjeta,
    titulo_seccion,
)
from ui.estadisticas import construir_vista_estadisticas
from ui.biblioteca import construir_vista_biblioteca
from ui.config import construir_vista_config
from ui.procesar import construir_vista_procesar
from ui.galeria import construir_vista_galeria
from ui.publicador import construir_vista_publicador
from ui.videos_largos import construir_vista_videos_largos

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


def _resolver_motor_exe() -> Path | None:
    """Busca motor.exe primero junto a ClipsLoL.exe (compartiendo _internal/) y luego en BASE_DIR."""
    candidatos = (
        Path(sys.executable).resolve().parent / "motor.exe",
        BASE_DIR / "motor.exe",
        BASE_DIR.parent / "motor.exe",
    )
    for candidato in candidatos:
        try:
            if candidato.exists():
                return candidato
        except Exception:
            pass
    return None


def comando_motor(*args: str) -> list[str]:
    """Cómo lanzar main.py (empaquetado usa motor.exe; en desarrollo usa python main.py)."""
    if FROZEN:
        motor_path = _resolver_motor_exe() or (BASE_DIR / "motor.exe")
        return [str(motor_path), *args]
    return [sys.executable, str(SCRIPT_DIR / "main.py"), *args]


def comando_publicador(*args: str) -> list[str]:
    """Cómo lanzar el publicador (empaquetado usa motor.exe --publicar; en desarrollo usa python publicador.py).

    En modo congelado busca motor.exe junto a ClipsLoL.exe, en BASE_DIR y en BASE_DIR.parent.
    Si no lo encuentra, registra el error en el log y muestra un SnackBar rojo.
    """
    if FROZEN:
        motor_path = _resolver_motor_exe()
        if motor_path is None:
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
        if args == ("--login-tiktok",):
            return [str(motor_path), "--login-tiktok"]
        return [str(motor_path), "--publicar", *args]
    return [sys.executable, str(SCRIPT_DIR / "publicador.py"), *args]



def comando_logger() -> list[str]:
    """Cómo lanzar el Logger (empaquetado usa motor.exe --logger; en desarrollo usa python main.py --logger)."""
    if FROZEN:
        motor_exe = _resolver_motor_exe()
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

CONFIG_DEFECTO = {
    "github_repo": "dylangig/kira-clips",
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
    "modo_margen_manual": False,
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
                if clave == "top_n_clips":
                    continue
                if clave == "proveedores" and isinstance(valor, dict):
                    data["proveedores"].update(valor)
                else:
                    data[clave] = valor
        except Exception:
            pass
    data.pop("top_n_clips", None)
    return data


def guardar_config(data: dict) -> None:
    limpio = {k: v for k, v in data.items() if k != "top_n_clips"} if isinstance(data, dict) else data
    _config_path().write_text(json.dumps(limpio, indent=2, ensure_ascii=False), encoding="utf-8")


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
    # no tocar proveedores ni riot id ni tope de clips
    data.pop("top_n_clips", None)
    data["duracion_min"] = 14
    data["duracion_max"] = 22
    data["duracion_tope"] = 26
    data["pre_roll"] = 1.5
    data["post_roll"] = 1.0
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
    env["SCORE_MINIMO"] = str(config.get("score_minimo", 6.5))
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
        if not nivel1.is_dir() or nivel1.name.startswith("_"):
            continue
        # 1) Un clip suelto directo en Clips_Listos/<Clip>/video.mp4
        if (nivel1 / "video.mp4").exists():
            grupos.append((nivel1.name, [(nivel1.name, nivel1)]))
            continue
        clips_directos: list[tuple[str, Path]] = []
        subpartidas: list[tuple[str, list[tuple[str, Path]]]] = []
        for sub in nivel1.iterdir():
            if not sub.is_dir() or sub.name.startswith("_"):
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
                    rel_parts = carpeta_c.relative_to(sub).parts
                    if any(part.startswith("_") for part in rel_parts):
                        continue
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
    """Recorta un .mp4 con FFmpeg manteniendo sincronizada su base limpia ``video.orig.mp4``.

    - Guarda el respaldo completo pre-recorte en ``<nombre>.full.orig.mp4`` (solo si aún no existe)
      para que "Restaurar Original" vuelva a la duración original.
    - Si ``<nombre>.orig.mp4`` ya existía (base limpia sin gancho/CTA), también lo recorta al mismo
      tramo ``[inicio_seg, fin_seg]`` para que aplicar Ganchos/CTA o generar ``_vN`` respete el recorte.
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

    orig_path = video_path.with_name(video_path.stem + ".orig" + video_path.suffix)
    full_backup = video_path.with_name(video_path.stem + ".full.orig" + video_path.suffix)
    tenia_orig = orig_path.is_file() and orig_path.stat().st_size > 0
    dur_orig = None
    if tenia_orig:
        try:
            dur_orig = _obtener_duracion_video_edicion(orig_path, ffprobe_bin)
        except Exception:
            dur_orig = None

    # Respaldo del clip completo original (una sola vez antes del primer recorte)
    if not full_backup.exists():
        fuente_respaldo = orig_path if tenia_orig else video_path
        try:
            shutil.copy2(fuente_respaldo, full_backup)
        except Exception:
            pass

    def _recortar_archivo(src: Path, dst_tmp: Path) -> None:
        try:
            if dst_tmp.exists():
                dst_tmp.unlink()
        except Exception:
            pass
        cmd = [
            ffmpeg_bin, "-y", "-ss", str(inicio), "-to", str(fin), "-i", str(src),
            "-c:v", "libx264", "-crf", "18", "-preset", "veryfast",
            "-c:a", "aac", "-b:a", "192k", str(dst_tmp),
        ]
        r = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", timeout=300,
            creationflags=SIN_VENTANA,
        )
        rc = getattr(r, "returncode", 0)
        if rc != 0:
            try:
                if dst_tmp.exists():
                    dst_tmp.unlink()
            except Exception:
                pass
            raise RuntimeError((getattr(r, "stderr", None) or "Error al recortar el video").strip())

    tmp = video_path.with_suffix(".tmp.mp4")
    _recortar_archivo(video_path, tmp)

    def _replace_con_reintento(src_tmp: Path, dst: Path) -> None:
        import gc
        ultimo_err: Exception | None = None
        for _ in range(10):
            try:
                os.replace(src_tmp, dst)
                return
            except PermissionError as ex_p:
                ultimo_err = ex_p
                gc.collect()
                time.sleep(0.25)
        if ultimo_err is not None:
            raise ultimo_err

    try:
        _replace_con_reintento(tmp, video_path)
    except Exception as ex:
        try:
            if tmp.exists():
                tmp.unlink()
        except Exception:
            pass
        raise RuntimeError(f"Error al reemplazar el video: {ex}")

    # Mantener video.orig.mp4 sincronizado con el mismo tramo recortado
    if tenia_orig:
        sincronizado = (dur_orig is None) or (abs(float(dur_orig) - float(duracion)) <= 1.5)
        if sincronizado:
            tmp_orig = orig_path.with_name(orig_path.stem + ".tmp" + orig_path.suffix)
            try:
                _recortar_archivo(orig_path, tmp_orig)
                _replace_con_reintento(tmp_orig, orig_path)
            except Exception:
                try:
                    tmp_orig.unlink(missing_ok=True)
                except Exception:
                    pass
                # Nunca dejar un video.orig.mp4 viejo con la duración completa sin recortar
                try:
                    orig_path.unlink(missing_ok=True)
                except Exception:
                    pass
        else:
            # video.orig.mp4 ya estaba desfasado de un recorte anterior: limpiarlo (respaldo queda en .full.orig.mp4)
            try:
                orig_path.unlink(missing_ok=True)
            except Exception:
                pass

    # Invalidar caché de duración para las rutas modificadas
    for ruta_mod in (str(video_path), str(orig_path)):
        for k_cache in [k for k in list(_DURACION_VIDEO_CACHE.keys()) if k[0] == ruta_mod]:
            _DURACION_VIDEO_CACHE.pop(k_cache, None)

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
            if isinstance(data.get("momentos_rel"), list):
                nuevos_moms = []
                for t_m in data["momentos_rel"]:
                    try:
                        rel_m = round(float(t_m) - inicio, 2)
                    except (TypeError, ValueError):
                        continue
                    if 0.0 <= rel_m <= nueva_duracion:
                        nuevos_moms.append(rel_m)
                data["momentos_rel"] = nuevos_moms
                actualizado = True
            if actualizado:
                json_path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass

    return video_path


def sugerir_recorte_clip(video_path, config=None) -> dict:
    """Bloque 3: calcula (sin tocar archivos) el tramo sugerido ``[inicio_s, fin_s]`` de un clip ya generado.

    Usa ``momentos_rel`` de metadata.json, ``subtitulos.srt`` de la carpeta y la duración real del video
    (segundos relativos al ``video.mp4`` actual). Devuelve ``hay_sugerencia=False`` si no hay nada que recortar.
    """
    import detector_ritmo

    video_path = Path(video_path)
    vacio = {"hay_sugerencia": False, "ajustar_inicio": False, "ajustar_fin": False,
             "inicio_s": 0.0, "fin_s": 0.0, "motivo_inicio": "", "motivo_fin": ""}
    try:
        dur = float(_obtener_duracion_video_edicion(video_path))
    except Exception:
        return vacio
    if dur <= 0:
        return vacio
    vacio["fin_s"] = dur
    carpeta = video_path.parent
    meta = _leer_json_dict(carpeta / "metadata.json") or {}
    momentos = meta.get("momentos_rel") if isinstance(meta.get("momentos_rel"), list) else []
    segmentos = detector_ritmo.leer_srt_segmentos(carpeta / "subtitulos.srt")
    cfg = config if isinstance(config, dict) else {}
    try:
        from config_utils import duracion_tope_efectivo
        tope = max(26.0, float(duracion_tope_efectivo(cfg))) if cfg.get("modo_margen_manual") else 26.0
    except Exception:
        tope = 26.0
    sug = detector_ritmo.evaluar_ritmo_clip(
        dur, momentos_rel=momentos, segmentos_srt=segmentos, duracion_tope_s=tope,
    )
    ini = float(sug["inicio_sugerido_s"]) if sug["ajustar_inicio"] else 0.0
    fin = float(sug["fin_sugerido_s"]) if sug["ajustar_fin"] else dur
    return {
        "hay_sugerencia": bool(sug["ajustar_inicio"] or sug["ajustar_fin"]) and (fin - ini) >= 3.0,
        "ajustar_inicio": bool(sug["ajustar_inicio"]),
        "ajustar_fin": bool(sug["ajustar_fin"]),
        "inicio_s": round(ini, 2),
        "fin_s": round(fin, 2),
        "motivo_inicio": sug["motivo_inicio"],
        "motivo_fin": sug["motivo_fin"],
    }


def resincronizar_overlays_clip(video_path, config=None) -> bool:
    """Tras recortar: si existe ``video.orig.mp4`` sincronizado (base limpia) y el clip tiene Gancho/CTA,
    reaplica los overlays UNA sola vez desde esa base (``inyectar_overlays_clip`` restaura la base limpia antes
    de quemar, así no se duplican). Si ``recortar_video_clip`` descartó un orig desfasado, no hace nada."""
    video_path = Path(video_path)
    orig = video_path.with_name(video_path.stem + ".orig" + video_path.suffix)
    if main_mod is None or not (orig.is_file() and orig.stat().st_size > 0):
        return False
    meta = _leer_json_dict(video_path.parent / "metadata.json") or {}
    gancho = str(meta.get("gancho_overlay") or meta.get("texto_portada") or "").strip()
    cta = str(meta.get("cta_overlay") or meta.get("cta") or "").strip()
    if not (gancho or cta):
        return False
    main_mod.inyectar_overlays_clip(
        video_path, gancho_texto=gancho or None, cta_texto=cta or None,
        config=config if isinstance(config, dict) else None, forzar=True,
    )
    return True


def aplicar_sugerencia_recorte_clip(video_path, sugerencia=None, config=None) -> dict:
    """Aplica la sugerencia de Bloque 3 con ``recortar_video_clip`` (mantiene video.orig.mp4 / full.orig
    sincronizados) y re-sincroniza overlays sin duplicarlos. Devuelve la sugerencia aplicada (o ``hay_sugerencia=False``)."""
    video_path = Path(video_path)
    sug = sugerencia if isinstance(sugerencia, dict) else sugerir_recorte_clip(video_path, config=config)
    if not sug.get("hay_sugerencia"):
        return {**sug, "aplicado": False}
    recortar_video_clip(video_path, sug["inicio_s"], sug["fin_s"])
    try:
        resincronizar_overlays_clip(video_path, config=config)
    except Exception as ex:
        print(f"[AVISO] No se pudieron re-sincronizar los overlays: {ex}")
    json_path = video_path.parent / "metadata.json"
    try:
        data = _leer_json_dict(json_path)
        if isinstance(data, dict) and isinstance(data.get("sugerencia_ritmo"), dict):
            data["sugerencia_ritmo"].update({"aplicado": True, "ajustar_inicio": False, "ajustar_fin": False})
            json_path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass
    return {**sug, "aplicado": True}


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
    """Genera una guía 640x360 estilizada simulando un HUD moderno de LoL 1080p."""
    if not TIENE_PIL or PILImage is None or PILImageDraw is None:
        return None
    try:
        img = PILImage.new("RGB", (640, 360), (14, 18, 28))
        d = PILImageDraw.Draw(img)

        # Degradado vertical suave estilo Grieta oscura
        for y in range(360):
            t = y / 359.0
            r = int(14 + 10 * t)
            g = int(20 + 18 * (1.0 - abs(t - 0.5) * 1.6))
            b = int(34 + 16 * (1.0 - t))
            d.line([(0, y), (639, y)], fill=(r, g, b))

        # Líneas sutiles de carriles y río diagonal
        d.line([(60, 310), (580, 50)], fill=(28, 48, 72), width=18)
        d.line([(60, 50), (580, 310)], fill=(26, 40, 58), width=10)
        d.line([(60, 300), (60, 50), (580, 50)], fill=(28, 42, 60), width=6)
        d.line([(60, 300), (580, 300), (580, 50)], fill=(28, 42, 60), width=6)

        # Torres decorativas tenues
        for tx, ty, tc in (
            (175, 225, (62, 128, 210)), (275, 175, (62, 128, 210)),
            (460, 120, (205, 72, 82)), (375, 165, (205, 72, 82)),
        ):
            d.ellipse((tx - 5, ty - 5, tx + 5, ty + 5), fill=tc, outline=(18, 24, 38))

        # Aviso sutil arriba izquierda
        d.rounded_rectangle((10, 10, 268, 34), radius=7, fill=(10, 12, 20), outline=(55, 65, 92), width=1)
        try:
            d.text((19, 16), "Guia 16:9  -  Carga tu captura OBS abajo", fill=(175, 185, 210))
        except Exception:
            pass

        # Marcador KDA estilizado arriba a la derecha
        d.rounded_rectangle((512, 4, 634, 24), radius=5, fill=(10, 12, 20), outline=(232, 163, 61), width=1)
        try:
            d.text((521, 9), "12/1/4  184  21:30", fill=(245, 210, 125))
        except Exception:
            pass

        # HUD inferior central (retrato, QWER, vida/mana e ítems)
        d.rounded_rectangle((196, 294, 444, 354), radius=8, fill=(12, 16, 26), outline=(58, 74, 104), width=1)
        d.ellipse((204, 304, 244, 344), fill=(36, 52, 84), outline=(200, 170, 110), width=2)
        for idx_q, let_q in enumerate(("Q", "W", "E", "R")):
            qx = 252 + idx_q * 28
            d.rounded_rectangle((qx, 303, qx + 23, 326), radius=4, fill=(28, 42, 68), outline=(92, 124, 175), width=1)
            try:
                d.text((qx + 8, 309), let_q, fill=(220, 232, 250))
            except Exception:
                pass
        # Barras HP / MP
        d.rounded_rectangle((252, 331, 360, 338), radius=3, fill=(40, 185, 110))
        d.rounded_rectangle((252, 341, 360, 347), radius=3, fill=(58, 130, 225))
        # 6 slots de ítems
        for si in range(6):
            sx = 368 + (si % 3) * 23
            sy = 304 + (si // 3) * 23
            d.rounded_rectangle((sx, sy, sx + 19, sy + 19), radius=3, fill=(24, 30, 44), outline=(88, 96, 122), width=1)

        # Minimapa abajo a la derecha
        d.rounded_rectangle((520, 240, 632, 352), radius=6, fill=(14, 24, 38), outline=(72, 108, 148), width=2)
        d.line([(526, 246), (626, 346)], fill=(26, 62, 92), width=8)
        d.line([(526, 346), (626, 246)], fill=(28, 44, 66), width=4)
        for mx, my, mc in (
            (542, 328, (70, 155, 245)), (565, 308, (70, 155, 245)), (555, 290, (70, 155, 245)),
            (610, 260, (235, 82, 86)), (590, 276, (235, 82, 86)),
        ):
            d.ellipse((mx - 4, my - 4, mx + 4, my + 4), fill=mc)

        # Marco webcam estilizado abajo a la izquierda
        d.rounded_rectangle((8, 260, 166, 352), radius=8, fill=(20, 22, 36), outline=(145, 135, 255), width=2)
        # Silueta simple de streamer
        d.ellipse((72, 276, 102, 306), fill=(68, 76, 108))
        d.pieslice((50, 306, 124, 364), 180, 360, fill=(68, 76, 108))
        try:
            d.text((42, 336), "Tu camara OBS", fill=(195, 198, 225))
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
                                       watermark=None, tamaño=(216, 384), cam_layout=None):
    """Renderiza la salida 9:16 apilando Cámara -> KDA -> Gameplay y watermark arriba a la derecha del gameplay."""
    if not TIENE_PIL or PILImage is None:
        return None
    boxes = boxes or {}
    try:
        tw, th = int(tamaño[0]), int(tamaño[1])
    except Exception:
        tw, th = 216, 384
    try:
        base = PILImage.open(io.BytesIO(base64.b64decode(src_b64))).convert("RGB")
    except Exception:
        try:
            src_b64 = _generar_imagen_ref_lol_base64()
            base = PILImage.open(io.BytesIO(base64.b64decode(src_b64))).convert("RGB")
        except Exception:
            return None
    bw, bh = base.size
    sx = bw / 640.0
    sy = bh / 360.0

    def _crop_hd(box_d):
        cx = int(box_d.get("left", box_d.get("x", 0)))
        cy = int(box_d.get("top", box_d.get("y", 0)))
        cw = max(1, int(box_d.get("width", box_d.get("w", 10))))
        ch = max(1, int(box_d.get("height", box_d.get("h", 10))))
        x0 = max(0, min(bw - 1, int(round(cx * sx))))
        y0 = max(0, min(bh - 1, int(round(cy * sy))))
        x1 = max(x0 + 1, min(bw, int(round((cx + cw) * sx))))
        y1 = max(y0 + 1, min(bh, int(round((cy + ch) * sy))))
        return base.crop((x0, y0, x1, y1)), cw, ch

    try:
        resample = getattr(PILImage, "Resampling", None)
        lanczos = resample.LANCZOS if resample is not None else getattr(PILImage, "LANCZOS", 1)
    except Exception:
        lanczos = 1

    out = PILImage.new("RGBA", (tw, th), (12, 18, 30, 255))
    y = 0
    kda_en_bloque_cam = False
    cl_global = cam_layout if isinstance(cam_layout, dict) else {}
    _kda_pos_raw = str(cl_global.get("kda_posicion") or "debajo_camara").strip().lower()
    kda_pos = _kda_pos_raw if _kda_pos_raw in ("debajo_camara", "en_corte", "abajo_corte") else "debajo_camara"
    # Cámara
    if mostrar_camara and "cam" in boxes:
        b = boxes["cam"]
        try:
            region, cw, ch = _crop_hd(b)
            cl = cl_global
            try:
                out_w_cfg = max(540, min(1080, int(round(float(cl.get("camara_ancho_salida") or 680)))))
            except (TypeError, ValueError):
                out_w_cfg = 680
            try:
                upper_h_cfg = max(420, min(860, int(round(float(cl.get("camara_alto_bloque") or 640)))))
            except (TypeError, ValueError):
                upper_h_cfg = 640
            try:
                blur_raw = cl.get("camara_blur_fondo")
                blur_cfg = 8 if blur_raw is None else max(0, min(12, int(round(float(blur_raw)))))
            except (TypeError, ValueError):
                blur_cfg = 8

            bg_h = max(24, int(round(th * upper_h_cfg / 1920.0)))
            kda_pad = 0
            if mostrar_kda and "kda" in boxes:
                kda_en_bloque_cam = True
                if kda_pos == "debajo_camara" and out_w_cfg < 1060:
                    kda_pad = max(12, int(round(bg_h * 0.14)))

            if out_w_cfg >= 1060 and PILImageOps is not None:
                cam_full = PILImageOps.fit(region, (tw, bg_h), method=lanczos)
                out.paste(cam_full.convert("RGBA"), (0, y))
            else:
                bg = base.resize((tw, bg_h), lanczos)
                if blur_cfg > 0 and PILImageFilter is not None:
                    try:
                        bg = bg.filter(PILImageFilter.GaussianBlur(radius=blur_cfg))
                    except Exception:
                        pass
                elif blur_cfg == 0:
                    try:
                        from PIL import ImageEnhance as _IE
                        bg = _IE.Brightness(bg).enhance(0.35)
                    except Exception:
                        pass
                out_bg = PILImage.new("RGBA", (tw, bg_h), (12, 18, 30, 255))
                out_bg.paste(bg.convert("RGBA"), (0, 0))
                max_cam_w = max(1, int(round(tw * out_w_cfg / 1080.0)))
                area_cam_h = max(1, bg_h - kda_pad - 6)
                esc = min(max_cam_w / float(cw), area_cam_h / float(ch))
                cam_w = max(1, int(round(cw * esc)))
                cam_h = max(1, int(round(ch * esc)))
                cam_img = region.resize((cam_w, cam_h), lanczos)
                paste_x = max(0, (tw - cam_w) // 2)
                paste_y = max(2, (bg_h - kda_pad - cam_h) // 2)
                out.paste(out_bg.convert("RGBA"), (0, y))
                out.paste(cam_img.convert("RGBA"), (paste_x, y + paste_y), cam_img.convert("RGBA"))
            y += bg_h
        except Exception:
            pass
    # KDA sin Cámara (franja superior dedicada)
    if mostrar_kda and not kda_en_bloque_cam and "kda" in boxes:
        b = boxes["kda"]
        try:
            region, cw, ch = _crop_hd(b)
            nh = max(8, int(round(tw * ch / max(cw, 1))))
            region = region.resize((tw, nh), lanczos)
            out.paste(region.convert("RGBA"), (0, y))
            y += nh
        except Exception:
            pass
    gameplay_top = y
    # Gameplay
    if "gp" in boxes:
        b = boxes["gp"]
        try:
            region, _cw, _ch = _crop_hd(b)
            remaining = th - y
            if remaining > 0:
                if PILImageOps is not None:
                    region = PILImageOps.fit(region, (tw, remaining), method=lanczos)
                else:
                    region = region.resize((tw, remaining), lanczos)
                out.paste(region.convert("RGBA"), (0, y))
                y = th
        except Exception:
            pass
    # Barra KDA limpia (sin caja ni borde) sobre la composición final según selector kda_posicion
    if mostrar_camara and mostrar_kda and kda_en_bloque_cam and "kda" in boxes:
        try:
            reg_k, kw_b, kh_b = _crop_hd(boxes["kda"])
            kda_w_1080 = 520 if kda_pos == "abajo_corte" else 620
            kda_w = max(1, min(tw - 10, int(round(tw * kda_w_1080 / 1080.0))))
            kda_h = max(6, int(round(kda_w * kh_b / float(max(kw_b, 1)))))
            max_kh = max(14, int(th * 0.045))
            if kda_h > max_kh:
                kda_h = max_kh
                kda_w = max(1, min(tw - 10, int(round(kda_h * kw_b / float(max(kh_b, 1))))))
            reg_k_rs = reg_k.resize((kda_w, kda_h), lanczos)
            kx = max(0, (tw - kda_w) // 2)
            if kda_pos == "en_corte":
                ky = max(0, gameplay_top - (kda_h // 2))
            elif kda_pos == "abajo_corte":
                ky = min(th - kda_h, gameplay_top)
            else:
                ky = max(2, gameplay_top - kda_h - max(4, int(round(th * 14 / 1920.0))))
            out.paste(reg_k_rs.convert("RGBA"), (kx, ky))
        except Exception:
            pass
    # Watermark arriba a la derecha del gameplay (fiel al estilo configurado)
    wm_on, plat, wm_name, wm_estilo, wm_acento = False, "Twitch", "", "original", ""
    if isinstance(watermark, (tuple, list)) and len(watermark) >= 3:
        wm_on = bool(watermark[0])
        plat = str(watermark[1] or "Twitch")
        wm_name = str(watermark[2] or "")
        if len(watermark) >= 4 and watermark[3]:
            wm_estilo = str(watermark[3])
        if len(watermark) >= 5 and watermark[4]:
            wm_acento = str(watermark[4])
    elif isinstance(watermark, dict):
        wm_on = bool(watermark.get("mostrar_watermark", watermark.get("mostrar", False)))
        plat = str(watermark.get("plataforma_watermark", watermark.get("plataforma", "Twitch")))
        wm_name = str(watermark.get("nombre_watermark", watermark.get("nombre", "")))
        wm_estilo = str(watermark.get("estilo_watermark", watermark.get("estilo", "original")) or "original")
        wm_acento = str(watermark.get("color_acento") or "")
    if wm_on and str(wm_name).strip():
        render_ok = False
        try:
            import tempfile as _tf_wm
            import render_graficos as _rg_wm

            resample = getattr(PILImage, "Resampling", None)
            lanczos = resample.LANCZOS if resample is not None else getattr(PILImage, "LANCZOS", 1)
            gameplay_y_1080 = int(round(gameplay_top * 1920.0 / max(th, 1)))
            with _tf_wm.TemporaryDirectory(prefix="clipslol_wm_prev_") as _td_wm:
                _tmp_wm = Path(_td_wm) / "wm.png"
                _res_wm = _rg_wm.generar_watermark_overlay_png(
                    plat,
                    str(wm_name).strip(),
                    _tmp_wm,
                    gameplay_y=gameplay_y_1080,
                    log=False,
                    estilo_watermark=wm_estilo,
                    color_acento=(wm_acento or None),
                )
                if _res_wm and _tmp_wm.is_file():
                    with PILImage.open(_tmp_wm) as _im_wm:
                        _wm_scaled = _im_wm.convert("RGBA").resize((tw, th), lanczos)
                    out.alpha_composite(_wm_scaled)
                    render_ok = True
        except Exception:
            render_ok = False
        if not render_ok:
            try:
                draw = PILImageDraw.Draw(out)
                text = str(wm_name).strip()
                tx = max(0, tw - 6 - (len(text) * 6))
                ty = gameplay_top + 6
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
                 on_finalizar=None, corner_radius=14.0,
                 bloquear_resize_kda=False, umbral_movimiento=0.0, **kwargs):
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
        self.corner_radius = float(corner_radius)
        self.bloquear_resize_kda = bool(bloquear_resize_kda)
        self.umbral_movimiento = max(0.0, float(umbral_movimiento))
        self._arrastre_confirmado = True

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
            if self.bloquear_resize_kda and key == "kda":
                continue
            r = self.rects[key]
            r_eff = (
                self.corner_radius
                if self.corner_radius <= 14.0
                else min(self.corner_radius, max(12.0, min(r["w"], r["h"]) * 0.35))
            )
            corners = [
                (r["x"], r["y"]),
                (r["x"] + r["w"], r["y"]),
                (r["x"], r["y"] + r["h"]),
                (r["x"] + r["w"], r["y"] + r["h"]),
            ]
            opp = (3, 2, 1, 0)
            for ci, (cx, cy) in enumerate(corners):
                if (mx - cx) ** 2 + (my - cy) ** 2 <= r_eff ** 2:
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
            pad_y = 6 if (key == "kda" and self.bloquear_resize_kda) else 0
            if r["x"] <= mx <= r["x"] + r["w"] and (r["y"] - pad_y) <= my <= (r["y"] + r["h"] + pad_y):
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
                self._arrastre_confirmado = (self.umbral_movimiento <= 0.0)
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
            if not getattr(self, "_arrastre_confirmado", True):
                if (dx * dx + dy * dy) < (self.umbral_movimiento ** 2):
                    return
                self._arrastre_confirmado = True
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

    def actualizar_aspecto_gameplay(self, nuevo_aspecto: float) -> None:
        """Actualiza el aspecto de Gameplay y reajusta su ancho manteniendo el centro dentro del canvas."""
        try:
            asp = max(0.35, min(2.0, float(nuevo_aspecto)))
        except (TypeError, ValueError):
            return
        self.gameplay_aspect = asp
        rect = self.rects.get("gameplay")
        if not rect:
            return
        cx = rect["x"] + rect["w"] / 2.0
        nh = int(rect["h"])
        nw = int(round(nh * asp))
        if nw > self.ANCHO_CANVAS:
            nw = self.ANCHO_CANVAS
            nh = max(140, int(round(nw / asp)))
        nx = max(0, min(self.ANCHO_CANVAS - nw, int(round(cx - nw / 2.0))))
        ny = max(0, min(self.ALTO_CANVAS - nh, int(rect["y"])))
        rect["x"], rect["y"], rect["w"], rect["h"] = nx, ny, nw, nh
        self._sync_rect_aliases(rect)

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
    page.title = "Kira Clips"
    try:
        if os.name == "nt":
            import ctypes as _ctypes
            _ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("dylangig.KiraClips.App")
        for _cand_ico in (
            Path(__file__).resolve().parent.parent / "assets" / "icono.ico",
            Path(__file__).resolve().parent / "assets" / "icono.ico",
            Path(getattr(sys, "_MEIPASS", "")) / "assets" / "icono.ico",
        ):
            if _cand_ico.is_file():
                page.window.icon = str(_cand_ico)
                break
    except Exception:
        pass
    page.theme_mode = ft.ThemeMode.DARK
    page.bgcolor = BG
    page.window.width = 1300
    page.window.height = 870
    page.window.min_width = 1040
    page.window.min_height = 700

    config = cargar_config()
    try:
        (BASE_DIR / "cache" / ".pausa_motor.flag").unlink(missing_ok=True)
    except OSError:
        pass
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

    # ---------------------------------------------------------- Estado del logger (header)
    logger_dot = ft.Container(width=8, height=8, border_radius=4, bgcolor=MUTED)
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
        logger_dot.bgcolor = GREEN if activo else MUTED
        logger_estado.value = "Logger activo" if activo else "Logger detenido"
        logger_estado.color = GREEN if activo else MUTED
        logger_action_icon.icon = ft.Icons.STOP if activo else ft.Icons.PLAY_ARROW
        logger_action_icon.color = GREEN if activo else MUTED
        chip_logger.bgcolor = ft.Colors.with_opacity(0.12, GREEN) if activo else SURFACE_ALT
        chip_logger.border = ft.Border.all(
            1, ft.Colors.with_opacity(0.40, GREEN) if activo else BORDER
        )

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

    # ---------------------------------------------------------- Vista 1: Procesar
    _proc_ui = construir_vista_procesar(
        {
            "page": page,
            "config": config,
            "estado": estado,
            "cola_logs": cola_logs,
            "log_fn": log,
            "dispatch_ui_fn": _dispatch_ui,
            "main_mod": main_mod,
            "titulos_ia": titulos_ia,
            "BASE_DIR": BASE_DIR,
            "SIN_VENTANA": SIN_VENTANA,
            "COOLDOWN_VOD_FALLIDO_S": COOLDOWN_VOD_FALLIDO_S,
            "comando_logger": comando_logger,
            "comando_motor": comando_motor,
            "entorno_desde_config": entorno_desde_config,
            "escanear_vods": escanear_vods,
            "guardar_config": guardar_config,
            "abrir_en_explorador": abrir_en_explorador,
            "eventos_dir_fn": _eventos_dir,
            "seleccionar_archivo_nativo_windows": seleccionar_archivo_nativo_windows,
            "notificar_escritorio": notificar_escritorio,
            "clasificar_log": clasificar_log,
            "capturar_salida_fn": _capturar_salida_consola,
            "refrescar_chip_fn": refrescar_chip,
            "chip_procesando": chip_procesando,
            "actualizar_barra_estado_fn": lambda activo, texto="": _actualizar_barra_estado_global(activo, texto),
            "ir_a_fn": lambda idx: ir_a(idx),
            "ir_a_config_fn": lambda sec="Proveedores de IA": (ir_a(IDX_CONFIG), _ir_seccion_config(sec)),
            "idx_galeria": 1,
            "cargar_galeria_fn": lambda: cargar_galeria(),
        }
    )
    vista_procesar = _proc_ui["vista"]
    alternar_logger = _proc_ui["alternar_logger"]
    bombear_logs = _proc_ui["bombear_logs"]
    refrescar_vod_dropdown = _proc_ui["refrescar_vod_dropdown"]
    refrescar_requisitos_procesar = _proc_ui["refrescar_requisitos"]
    globals()["_CONSOLA_ACTUAL"] = estado.get("consola")

    # ---------------------------------------------------------- Vista 2: Galería
    _vista_activa_idx = {"idx": 0}
    _gal_ui = construir_vista_galeria(
        {
            "page": page,
            "config": config,
            "log_fn": log,
            "dispatch_ui_fn": _dispatch_ui,
            "main_mod": main_mod,
            "publicador": publicador,
            "titulos_ia": titulos_ia,
            "banco_estilo": banco_estilo,
            "TIENE_VIDEO": TIENE_VIDEO,
            "Video": globals().get("Video"),
            "VideoMedia": globals().get("VideoMedia"),
            "PlaylistMode": globals().get("PlaylistMode"),
            "SIN_VENTANA": SIN_VENTANA,
            "escanear_clips": escanear_clips,
            "clips_dir_fn": _clips_dir,
            "cola_dir_fn": _cola_dir,
            "registro_path_fn": _registro_path,
            "abrir_en_explorador": abrir_en_explorador,
            "ubicar_binario_edicion": _ubicar_binario_edicion,
            "obtener_duracion_video_edicion": _obtener_duracion_video_edicion,
            "recortar_video_clip": recortar_video_clip,
            "sugerir_recorte_clip": sugerir_recorte_clip,
            "aplicar_sugerencia_recorte_clip": aplicar_sugerencia_recorte_clip,
            "enviar_clip_a_cola_fn": enviar_clip_a_cola,
            "mtime_fn": _mtime,
            "leer_json_dict": _leer_json_dict,
            "leer_titulo_metadata_txt": _leer_titulo_metadata_txt,
            "extraer_campeon_clip_galeria": _extraer_campeon_clip_galeria,
            "formatear_clip_legible": _formatear_clip_legible,
            "es_vista_activa_fn": lambda: _vista_activa_idx["idx"] == 1,
            "guardar_config": guardar_config,
            "seleccionar_archivo_nativo_windows": seleccionar_archivo_nativo_windows,
        }
    )
    vista_galeria = _gal_ui["vista"]
    cargar_galeria = _gal_ui["cargar_galeria"]
    player_host = _gal_ui["player_host"]
    clip_actual = _gal_ui["clip_actual"]
    _pausar_video_async = _gal_ui["pausar_video_async"]
    _seek_player_async = _gal_ui["seek_player_async"]
    _borrar_ruta_con_reintentos = _gal_ui["borrar_ruta_con_reintentos"]
    _fmt_seg = _gal_ui["fmt_seg"]
    globals()["PLAYER_HOST"] = player_host
    globals()["CLIP_ACTUAL"] = clip_actual
    globals()["CARGAR_GALERIA"] = cargar_galeria
    globals()["_pausar_video_async"] = _pausar_video_async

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

    # ---------------------------------------------------------- Vista Publicador
    _pub_ui = construir_vista_publicador(
        {
            "page": page,
            "config": config,
            "log_fn": log,
            "dispatch_ui_fn": _dispatch_ui,
            "publicador": publicador,
            "generador_copy": generador_copy,
            "generador_portada": generador_portada,
            "titulos_ia": titulos_ia,
            "render_graficos": render_graficos,
            "BASE_DIR": BASE_DIR,
            "SCRIPT_DIR": SCRIPT_DIR,
            "SIN_VENTANA": SIN_VENTANA,
            "TIENE_VIDEO": TIENE_VIDEO,
            "Video": globals().get("Video"),
            "player_host": player_host,
            "seek_player_async": _seek_player_async,
            "borrar_ruta_con_reintentos": _borrar_ruta_con_reintentos,
            "fmt_seg": _fmt_seg,
            "comando_publicador": comando_publicador,
            "guardar_config": guardar_config,
            "abrir_en_explorador": abrir_en_explorador,
            "obtener_duracion_video_edicion": _obtener_duracion_video_edicion,
            "recortar_video_clip": recortar_video_clip,
            "actualizar_preview_portada": actualizar_preview_portada,
            "base_dir_fn": _base_dir,
            "config_path_fn": _config_path,
            "clips_dir_fn": _clips_dir,
            "cola_dir_fn": _cola_dir,
            "registro_path_fn": _registro_path,
            "chip_proxima_pub": chip_proxima_pub,
        }
    )
    vista_publicador = _pub_ui["vista"]
    cargar_cola = _pub_ui["cargar_cola"]
    refrescar_estado_plataformas = _pub_ui["refrescar_estado_plataformas"]
    _cargar_registro_gui = _pub_ui["cargar_registro_gui"]
    _abrir_url = _pub_ui["abrir_url"]
    estado_pub = _pub_ui["estado_pub"]
    globals()["CARGAR_COLA"] = cargar_cola

    # ---------------------------------------------------------- Vista 3: Config
    _cfg_ui = construir_vista_config(
        {
            "page": page,
            "config": config,
            "main_mod": main_mod,
            "updater": updater,
            "cargar_config": cargar_config,
            "guardar_config": guardar_config,
            "aplicar_perfil_retencion": aplicar_perfil_retencion,
            "limpiar_respaldos_recorte": limpiar_respaldos_recorte,
            "abrir_en_explorador": abrir_en_explorador,
            "base_dir_fn": _base_dir,
            "clips_dir_fn": _clips_dir,
            "eventos_dir_fn": _eventos_dir,
            "log_fn": log,
            "dispatch_ui_fn": _dispatch_ui,
            "ir_a_fn": lambda idx: ir_a(idx),
            "idx_config": 6,
            "ControladorDiagramaEncuadre": ControladorDiagramaEncuadre,
            "generar_imagen_ref_lol_base64": _generar_imagen_ref_lol_base64,
            "renderizar_preview_encuadre_base64": _renderizar_preview_encuadre_base64,
            "seleccionar_imagen_nativa_windows": seleccionar_imagen_nativa_windows,
            "seleccionar_archivo_nativo_windows": seleccionar_archivo_nativo_windows,
            "notificar_escritorio": notificar_escritorio,
        }
    )
    vista_config = _cfg_ui["vista"]
    chip_actualizacion = _cfg_ui["chip_actualizacion"]
    _aplicar_resultado_update = _cfg_ui["aplicar_resultado_update"]
    _ir_seccion_config = _cfg_ui["ir_seccion"]

    # ---------------------------------------------------------- Vista 5: Estadísticas
    vista_estadisticas = construir_vista_estadisticas(
        page,
        publicador,
        _cargar_registro_gui,
        _dispatch_ui,
        _abrir_url,
    )

    # ---------------------------------------------------------- Vista 6: Biblioteca de Estilo
    vista_biblioteca, cargar_biblioteca_ui = construir_vista_biblioteca(
        page,
        banco_estilo,
        log,
        _capturar_salida_consola,
        _dispatch_ui,
    )

    # ---------------------------------------------------------- Vista: Videos Largos
    _vl_ui = construir_vista_videos_largos(
        {
            "page": page,
            "config": config,
            "log_fn": log,
            "dispatch_ui_fn": _dispatch_ui,
            "base_dir_fn": _base_dir,
            "eventos_dir_fn": _eventos_dir,
            "escanear_vods": escanear_vods,
            "abrir_en_explorador": abrir_en_explorador,
            "ubicar_binario_edicion": _ubicar_binario_edicion,
            "obtener_duracion_video_edicion": _obtener_duracion_video_edicion,
            "seleccionar_imagen_nativa_windows": seleccionar_imagen_nativa_windows,
            "SIN_VENTANA": SIN_VENTANA,
        }
    )
    vista_videos_largos = _vl_ui["vista"]
    refrescar_vods_largos = _vl_ui["refrescar_vods"]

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

    # Orden de pestañas: Procesar → Galería → Publicador → Videos Largos → Biblioteca → Estadísticas → Configuración
    (
        IDX_PROCESAR,
        IDX_GALERIA,
        IDX_PUBLICADOR,
        IDX_VIDEOS_LARGOS,
        IDX_BIBLIOTECA,
        IDX_ESTADISTICAS,
        IDX_CONFIG,
    ) = range(7)
    vistas = [
        vista_procesar,
        vista_galeria,
        vista_publicador,
        vista_videos_largos,
        vista_biblioteca,
        vista_estadisticas,
        vista_config,
    ]
    contenido = ft.Container(content=vista_procesar, expand=True)
    botones_nav: list[ft.Button] = []

    lbl_titulo_vista = ft.Text("Procesar", size=15, weight=ft.FontWeight.W_600, color=TEXT)

    def ir_a(indice: int) -> None:
        _vista_activa_idx["idx"] = indice
        contenido.content = vistas[indice]
        try:
            lbl_titulo_vista.value = NAV_ITEMS[indice][0]
        except Exception:
            pass
        if indice == IDX_PROCESAR:
            try:
                refrescar_requisitos_procesar(False)
            except Exception:
                pass
        elif indice == IDX_PUBLICADOR:
            try:
                refrescar_estado_plataformas()
            except Exception:
                pass
        elif indice == IDX_VIDEOS_LARGOS:
            try:
                refrescar_vods_largos()
            except Exception:
                pass
        elif indice == IDX_BIBLIOTECA:
            try:
                cargar_biblioteca_ui()
            except Exception:
                pass
        for i, b in enumerate(botones_nav):
            activo = i == indice
            b.bgcolor = ft.Colors.with_opacity(0.16, GOLD) if activo else ft.Colors.TRANSPARENT
            b.color = TEXT if activo else MUTED
            b.icon_color = "#B1A9FF" if activo else MUTED
        page.update()

    NAV_ITEMS = [
        ("Procesar", ft.Icons.PLAY_CIRCLE_OUTLINE),
        ("Galería", ft.Icons.VIDEO_LIBRARY_OUTLINED),
        ("Publicador", ft.Icons.UPLOAD_ROUNDED),
        ("Videos Largos", ft.Icons.MOVIE_FILTER_OUTLINED),
        ("Biblioteca", ft.Icons.AUTO_STORIES_OUTLINED),
        ("Estadísticas", ft.Icons.BAR_CHART_ROUNDED),
        ("Configuración", ft.Icons.SETTINGS_OUTLINED),
    ]
    for indice, (texto, icono) in enumerate(NAV_ITEMS):
        botones_nav.append(
            ft.TextButton(
                content=texto,
                icon=icono,
                icon_color=MUTED,
                tooltip=texto,
                height=38,
                width=184,
                on_click=lambda e, i=indice: ir_a(i),
                style=ft.ButtonStyle(
                    shape=ft.RoundedRectangleBorder(radius=9),
                    elevation=0,
                    bgcolor=ft.Colors.TRANSPARENT,
                    overlay_color=ft.Colors.with_opacity(0.08, "#FFFFFF"),
                    alignment=ft.Alignment.CENTER_LEFT,
                    padding=ft.Padding.symmetric(horizontal=12, vertical=8),
                    text_style=ft.TextStyle(size=13, weight=ft.FontWeight.W_500),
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
                env_re = os.environ.copy()
                for _k_pyi in ("_MEIPASS", "_MEIPASS2", "_PYI_APPLICATION_HOME_DIR",
                               "_PYI_ARCHIVE_FILE", "_PYI_PARENT_PROCESS_LEVEL", "_PYI_SPLASH_IPC"):
                    env_re.pop(_k_pyi, None)

                if os.name == "nt":
                    pid_actual = os.getpid()
                    if FROZEN:
                        exe_actual = str(Path(sys.executable).resolve())
                        linea_start = f'start "" /D "{BASE_DIR}" "{exe_actual}"\r\n'
                    else:
                        script_actual = str(Path(__file__).resolve())
                        linea_start = f'start "" /D "{BASE_DIR}" "{sys.executable}" "{script_actual}"\r\n'
                    bat_path = Path(tempfile.gettempdir()) / f"clipslol_restart_{pid_actual}.bat"
                    bat_contenido = (
                        "@echo off\r\n"
                        "timeout /t 1 /nobreak >nul\r\n"
                        f"taskkill /F /PID {pid_actual} /T >nul 2>&1\r\n"
                        "taskkill /F /IM flet.exe /T >nul 2>&1\r\n"
                        + linea_start
                        + 'del "%~f0" >nul 2>&1\r\n'
                    )
                    bat_path.write_text(bat_contenido, encoding="mbcs", errors="replace")
                    flags_re = SIN_VENTANA | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                    subprocess.Popen(
                        ["cmd.exe", "/c", str(bat_path)],
                        cwd=str(BASE_DIR),
                        env=env_re,
                        creationflags=flags_re,
                        close_fds=True,
                    )
                else:
                    cmd_re = [sys.executable] if FROZEN else [sys.executable, str(Path(__file__).resolve())]
                    subprocess.Popen(cmd_re, cwd=str(BASE_DIR), env=env_re)
            except Exception as ex_re:
                log(f"[ERROR] No se pudo relanzar la app: {ex_re}")
                mostrar_toast(f"No se pudo reiniciar: {ex_re}", tipo="error", page=page)
                return
            try:
                page.window.destroy()
            except Exception:
                try:
                    page.window.close()
                except Exception:
                    pass
            threading.Timer(0.2, lambda: os._exit(0)).start()

        dlg = ft.AlertDialog(
            modal=True,
            title=ft.Text("Reiniciar aplicación"),
            content=ft.Text(
                "¿Querés reiniciar Kira Clips ahora?\n"
                "Se cerrarán los procesos activos (logger, motor o FFmpeg) y se volverá a abrir la app."
            ),
            actions=[
                ft.TextButton("Cancelar", on_click=lambda ev: cerrar_dialogo(dlg, page)),
                ft.Button(content="Reiniciar", bgcolor=GOLD, color="#FFFFFF", on_click=_confirmar_reinicio),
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

    _PERFILES_HEADER = [
        ("lol", "LoL", "League of Legends", ft.Icons.SPORTS_ESPORTS, GOLD),
        ("valorant", "Valorant", "Valorant", ft.Icons.GPS_FIXED, CYAN),
        ("tft", "TFT", "Teamfight Tactics (TFT)", ft.Icons.GRID_VIEW, "#A855F7"),
        ("generico", "Otro", "Otro juego (genérico)", ft.Icons.VIDEOGAME_ASSET, MUTED),
    ]
    _perfiles_map = {k: (corto, largo, ico, col) for k, corto, largo, ico, col in _PERFILES_HEADER}
    _perfil_ini_key = str(config.get("perfil_juego", "lol") or "lol").strip().lower()
    if _perfil_ini_key not in _perfiles_map:
        _perfil_ini_key = "lol"

    _perfil_chip_ico = ft.Icon(_perfiles_map[_perfil_ini_key][2], size=14, color=_perfiles_map[_perfil_ini_key][3])
    _perfil_chip_txt = ft.Text(_perfiles_map[_perfil_ini_key][0], size=11, weight=ft.FontWeight.W_600, color=TEXT)
    chip_perfil_juego_box = ft.Container(
        height=28,
        border_radius=14,
        bgcolor=SURFACE_ALT,
        border=ft.Border.all(1, BORDER),
        padding=ft.Padding.symmetric(horizontal=9, vertical=3),
        content=ft.Row(
            [_perfil_chip_ico, _perfil_chip_txt, ft.Icon(ft.Icons.ARROW_DROP_DOWN, size=14, color=MUTED)],
            spacing=3,
            tight=True,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
    )

    def _aplicar_perfil_header(pid: str, persistir: bool = True) -> None:
        if pid not in _perfiles_map:
            pid = "lol"
        corto, largo, ico, col = _perfiles_map[pid]
        _perfil_chip_ico.name = ico
        _perfil_chip_ico.color = col
        _perfil_chip_txt.value = corto
        chip_logger.visible = (pid == "lol")
        if persistir:
            _restauro_layout = False
            try:
                from perfiles_juego import cambiar_perfil_con_layout
                _restauro_layout = bool(cambiar_perfil_con_layout(config, pid))
            except Exception:
                config["perfil_juego"] = pid
            try:
                guardar_config(config)
            except Exception:
                pass
            if _restauro_layout:
                try:
                    _sync_lay = _cfg_ui.get("sincronizar_layout_desde_config")
                    if callable(_sync_lay):
                        _sync_lay()
                except Exception:
                    pass
            try:
                _msg_lay = " (encuadre restaurado)" if _restauro_layout else ""
                log(f"[PERFIL] Juego activo cambiado a: {largo}{_msg_lay}")
            except Exception:
                pass
            try:
                mostrar_toast(f"Perfil activo: {largo}" + (" · encuadre restaurado" if _restauro_layout else ""), page=page)
            except Exception:
                pass
        try:
            dd_cfg_pj = _cfg_ui.get("perfil_juego_dropdown")
            if dd_cfg_pj is not None:
                dd_cfg_pj.value = pid
        except Exception:
            pass
        try:
            page.update()
        except Exception:
            pass

    chip_perfil_juego = ft.PopupMenuButton(
        tooltip="Cambiar perfil de juego activo",
        content=chip_perfil_juego_box,
        items=[
            ft.PopupMenuItem(
                content=ft.Row([ft.Icon(ico, size=16, color=col), ft.Text(largo, size=12.5)], spacing=8, tight=True),
                on_click=lambda _e, p_id=pid: _aplicar_perfil_header(p_id, persistir=True),
            )
            for pid, _corto, largo, ico, col in _PERFILES_HEADER
        ],
    )
    chip_logger.visible = (_perfil_ini_key == "lol")

    _logo_klyp_ctrl: ft.Control = ft.Icon(ft.Icons.BOLT_ROUNDED, size=22, color=GOLD)
    try:
        for _cand_logo in (
            Path(__file__).resolve().parent.parent / "assets" / "kira_logo.png",
            Path(__file__).resolve().parent / "assets" / "kira_logo.png",
            Path(getattr(sys, "_MEIPASS", "")) / "assets" / "kira_logo.png",
        ):
            if _cand_logo.is_file():
                _logo_klyp_ctrl = ft.Image(src=str(_cand_logo), width=28, height=28, border_radius=7)
                break
    except Exception:
        pass

    _app_ver_lbl = str(getattr(updater, "APP_VERSION", "4.5.0") if updater is not None else "4.5.0")

    def _abrir_novedades_sidebar(_e=None) -> None:
        try:
            from ui.onboarding import abrir_dialogo_novedades
            abrir_dialogo_novedades(page, config, _app_ver_lbl, guardar_config)
        except Exception:
            pass

    sidebar_brand_txt = ft.Row(
        [
            ft.Text("Kira Clips", size=15.5, weight=ft.FontWeight.BOLD, color=TEXT),
            ft.Container(
                bgcolor=ft.Colors.with_opacity(0.14, GOLD),
                border_radius=6,
                padding=ft.Padding.symmetric(horizontal=6, vertical=1),
                ink=True,
                tooltip="Ver novedades de esta versión",
                on_click=_abrir_novedades_sidebar,
                content=ft.Text(f"v{_app_ver_lbl}", size=10, color="#B1A9FF", weight=ft.FontWeight.W_600),
            ),
        ],
        spacing=6,
        tight=True,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
    )
    header_brand = ft.Row(
        [_logo_klyp_ctrl, sidebar_brand_txt],
        spacing=9,
        tight=True,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
    )
    sidebar_nav_col = ft.Column(
        botones_nav,
        spacing=4,
        tight=True,
    )
    sidebar = ft.Container(
        width=206,
        bgcolor="#0D0D13",
        border=ft.Border.all(1, BORDER),
        border_radius=14,
        padding=ft.Padding.symmetric(horizontal=10, vertical=14),
        content=ft.Column(
            [
                ft.Container(content=header_brand, padding=ft.Padding.only(left=6, bottom=10)),
                ft.Divider(height=1, color=BORDER),
                ft.Container(height=6),
                sidebar_nav_col,
                ft.Container(expand=True),
                ft.Text("Kira Clips · Local", size=10.5, color=MUTED),
            ],
            spacing=4,
            expand=True,
        ),
    )

    header_chips = ft.Row(
        [chip_perfil_juego, chip_logger, chip_procesando, chip_proxima_pub, btn_reiniciar_app],
        spacing=6,
        tight=True,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
    )

    header = ft.Container(
        height=50,
        bgcolor=SURFACE,
        border=ft.Border.all(1, BORDER),
        border_radius=14,
        padding=ft.Padding.symmetric(horizontal=14, vertical=6),
        content=ft.Row(
            [lbl_titulo_vista, header_chips],
            spacing=8,
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
    )

    def _ajustar_header_responsive(_e=None) -> None:
        try:
            w = float(getattr(page, "width", None) or getattr(getattr(page, "window", None), "width", None) or 1400)
        except Exception:
            w = 1400.0
        compacto = w < 1040
        sidebar.width = 66 if compacto else 206
        sidebar_brand_txt.visible = not compacto
        for idx_b, b in enumerate(botones_nav):
            txt_nav = NAV_ITEMS[idx_b][0]
            b.content = "" if compacto else txt_nav
            b.width = 44 if compacto else 184
            b.tooltip = txt_nav
            b.style = ft.ButtonStyle(
                shape=ft.RoundedRectangleBorder(radius=9),
                elevation=0,
                overlay_color=ft.Colors.with_opacity(0.08, "#FFFFFF"),
                alignment=ft.Alignment.CENTER if compacto else ft.Alignment.CENTER_LEFT,
                padding=ft.Padding.symmetric(horizontal=6 if compacto else 12, vertical=8),
                text_style=ft.TextStyle(size=13, weight=ft.FontWeight.W_500),
            )
        try:
            sidebar.update()
            header.update()
        except Exception:
            try:
                page.update()
            except Exception:
                pass

    prev_on_resize = getattr(page, "on_resize", None)

    def _on_page_resize(e=None) -> None:
        if callable(prev_on_resize):
            try:
                prev_on_resize(e)
            except Exception:
                pass
        _ajustar_header_responsive(e)

    page.on_resize = _on_page_resize
    _ajustar_header_responsive()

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
        _ajustar_header_responsive(e)

    page.on_resized = _aplicar_responsive_header

    page.add(
        ft.Row(
            [
                sidebar,
                ft.Column(
                    [
                        header,
                        chip_actualizacion,
                        contenido,
                        barra_estado_global,
                    ],
                    spacing=10,
                    expand=True,
                ),
            ],
            spacing=12,
            expand=True,
            vertical_alignment=ft.CrossAxisAlignment.STRETCH,
        )
    )
    _aplicar_responsive_header()

    ir_a(0)
    cargar_galeria()
    try:
        from ui.onboarding import (
            abrir_asistente_bienvenida,
            abrir_dialogo_novedades,
            debe_mostrar_novedades,
            debe_mostrar_onboarding,
        )
        if debe_mostrar_onboarding(config):
            abrir_asistente_bienvenida(
                page,
                config,
                guardar_config,
                aplicar_perfil_fn=_aplicar_perfil_header,
                log_fn=log,
            )
        elif debe_mostrar_novedades(config, _app_ver_lbl):
            abrir_dialogo_novedades(page, config, _app_ver_lbl, guardar_config)
    except Exception:
        pass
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
        _intervalo_upd = float(
            os.environ.get("UPDATER_POLL_S")
            or config.get("intervalo_check_update_s")
            or getattr(updater, "INTERVALO_MONITOR_DEFECTO_S", 90.0)
        )
        _monitor_updates = updater.MonitorActualizaciones(
            on_nueva_version=lambda res: _dispatch_ui(
                lambda r=res: _aplicar_resultado_update(r, desde_monitor=True)
            ),
            repo_fn=lambda: config.get("github_repo"),
            intervalo_s=_intervalo_upd,
        )
        _monitor_updates.iniciar()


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
        toast = Notification(app_id="Kira Clips", title=titulo, msg=mensaje)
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
            "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('Kira Clips').Show($toast)"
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
