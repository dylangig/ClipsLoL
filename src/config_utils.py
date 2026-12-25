import io
import os
import re
import shutil
import sys
import json
import subprocess
import time
from datetime import datetime
from pathlib import Path


# Flags para que los subprocesos (ffmpeg, ffprobe, whisper, motor.exe, ...) no abran
# una ventana de consola en Windows. Nunca se debe usar CREATE_NEW_CONSOLE.
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if os.name == "nt" else 0
SUBPROCESS_CREATIONFLAGS = CREATE_NO_WINDOW
SIN_VENTANA = CREATE_NO_WINDOW


class _EscritorSeguro:
    """Writer dummy con la interfaz mínima de un stream de texto.

    Se usa cuando ``sys.stdout`` / ``sys.stderr`` llegan en ``None`` (por ejemplo
    bajo pythonw, al congelar con PyInstaller o cuando la consola se cierra).
    """

    encoding = "utf-8"
    errors = "replace"

    def write(self, datos):
        try:
            return len(datos)
        except Exception:
            return 0

    def flush(self):
        return None

    def isatty(self):
        return False

    def writable(self):
        return True

    def readable(self):
        return False

    def fileno(self):
        raise io.UnsupportedOperation("stream no disponible")

    def reconfigure(self, **kwargs):
        return None

    def close(self):
        return None


def _stream_seguro(stream=None):
    """Devuelve un stream con ``write``/``flush``/``isatty`` utilizable."""
    if stream is not None and callable(getattr(stream, "write", None)):
        return stream
    return _EscritorSeguro()


def _asegurar_streams_estandar():
    """Garantiza que ``sys.stdout`` y ``sys.stderr`` nunca sean ``None``."""
    stdout_ok = False
    stderr_ok = False
    if sys.stdout is None or not callable(getattr(sys.stdout, "write", None)):
        sys.stdout = _stream_seguro(getattr(sys, "__stdout__", None))
    else:
        stdout_ok = True
    if sys.stderr is None or not callable(getattr(sys.stderr, "write", None)):
        sys.stderr = _stream_seguro(getattr(sys, "__stderr__", None))
    else:
        stderr_ok = True
    return stdout_ok, stderr_ok


_asegurar_streams_estandar()


def _resolver_base_dir() -> Path:
    """Resuelve la carpeta base unificada: App/ cuando se ejecuta desde fuente/,
    o App/ cuando el ejecutable corre dentro de .../App/ClipsLoL/."""
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        # ClipsLoL.exe vive en App/ClipsLoL/: la base real es su carpeta padre (App/).
        if exe_dir.name.lower() == "clipslol":
            return exe_dir.parent
        return exe_dir
    script_dir = Path(__file__).resolve().parent
    orden = (script_dir.parent.parent, script_dir.parent) if script_dir.name.lower() == "src" else (script_dir.parent, script_dir.parent.parent)
    for base_cand in orden:
        app_dir = (base_cand / "App").resolve()
        if app_dir.exists():
            return app_dir
    return script_dir


def _resolver_eventos_lol_dir(base_dir: Path) -> Path:
    """Devuelve EVENTOS_DIR del entorno o BASE_DIR/Eventos_LoL (o el de la carpeta padre)."""
    env_dir = os.environ.get("EVENTOS_DIR")
    if env_dir:
        return Path(env_dir)
    base = Path(base_dir)
    candidato = base / "Eventos_LoL"
    if candidato.is_dir():
        return candidato
    alterno = base.parent / "Eventos_LoL"
    if alterno.is_dir():
        return alterno
    return candidato

_ENV_DIR = _resolver_base_dir()
try:
    from dotenv import load_dotenv
    load_dotenv(_ENV_DIR / ".env")
except ImportError:
    _env_path = _ENV_DIR / ".env"
    if _env_path.exists():
        for _line in _env_path.read_text(encoding="utf-8").splitlines():
            _line = _line.strip()
            if _line and not _line.startswith("#") and "=" in _line:
                _k, _, _v = _line.partition("=")
                _k, _v = _k.strip(), _v.strip().strip('"\'')
                if _k and _v and _k not in os.environ:
                    os.environ[_k] = _v

try:
    import cohere
except ImportError:
    cohere = None

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

# ------------------------------------------------------------------ Configuración
# Carpeta de trabajo: junto al .exe cuando está empaquetado, o App/ cuando se ejecuta desde fuente/.
SCRIPT_DIR = Path(__file__).resolve().parent
BASE_DIR = _resolver_base_dir()
CONFIG_PATH = BASE_DIR / "config.json"
VOD_DIR = BASE_DIR / "VODs"
VODS_DIR = VOD_DIR
CLIPS_DIR = Path(os.environ.get("CLIPS_DIR") or (BASE_DIR / "Clips_Listos"))
CACHE_DIR = Path(os.environ.get("CACHE_DIR") or (BASE_DIR / "cache"))
ASSETS_DIR = Path(os.environ.get("ASSETS_DIR") or (BASE_DIR / "assets"))
PROCESADOS_DIR = Path(os.environ.get("PROCESADOS_DIR") or (BASE_DIR / "Procesados"))
LOGS_DIR = Path(os.environ.get("LOGS_DIR") or (BASE_DIR / "logs"))
# Carpeta donde lol_logger.py escribe los partida_*.jsonl (App/Eventos_LoL).
EVENTOS_LOL_DIR = _resolver_eventos_lol_dir(BASE_DIR)
EVENTOS_DIR = EVENTOS_LOL_DIR
try:
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
except Exception:
    pass
METRICAS_CLIPS_PATH = Path(os.environ.get("METRICAS_CLIPS_PATH") or (LOGS_DIR / "metricas_clips.jsonl"))


INICIO_PROCESO_TS = time.time()


def ruta_flag_pausa(base_dir: Path | str | None = None) -> Path:
    """Ruta del archivo-flag de pausa del motor (dentro de cache/, nunca en config.json)."""
    base = Path(base_dir) if base_dir is not None else BASE_DIR
    return base / "cache" / ".pausa_motor.flag"


def esperar_si_pausado(
    etiqueta: str = "",
    flag_path: Path | None = None,
    intervalo_s: float = 0.5,
    inicio_proceso_ts: float | None = None,
) -> bool:
    """Si existe el archivo-flag de pausa (y no es más antiguo que el inicio del motor),
    espera hasta que desaparezca. Devuelve True si pausó."""
    fp = Path(flag_path) if flag_path is not None else ruta_flag_pausa()
    if not fp.exists():
        return False
    ref_ts = INICIO_PROCESO_TS if inicio_proceso_ts is None else float(inicio_proceso_ts)
    try:
        if fp.stat().st_mtime < ref_ts:
            return False
    except OSError:
        return False
    ctx = f" ({etiqueta})" if etiqueta else ""
    print(f"⏸️ Proceso pausado{ctx}. Esperando reanudación...", flush=True)
    while fp.exists():
        try:
            if fp.stat().st_mtime < ref_ts:
                break
        except OSError:
            break
        time.sleep(max(0.05, float(intervalo_s)))
    print(f"▶️ Proceso reanudado{ctx}.", flush=True)
    return True


def registrar_metricas_clip(evento, metricas_path=None):
    try:
        if metricas_path is not None:
            path = Path(metricas_path)
        else:
            env = os.environ.get("METRICAS_CLIPS_PATH")
            if env:
                path = Path(env)
            else:
                path = METRICAS_CLIPS_PATH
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


# aliases
registrar_evento_metricas = registrar_metricas_clip
append_metricas_clips = registrar_metricas_clip

def registrar_metricas_generado(metricas_path=None, **kwargs):
    ev = {"tipo": "generado"}
    ev.update(kwargs)
    registrar_metricas_clip(ev, metricas_path=metricas_path)

def registrar_metricas_publicado(metricas_path=None, **kwargs):
    ev = {"tipo": "publicado"}
    ev.update(kwargs)
    registrar_metricas_clip(ev, metricas_path=metricas_path)

def modo_margen_manual_activo(config=None):
    """Devuelve True si el modo margen manual está activo (exporta limpio sin textos)."""
    try:
        if config is None:
            try:
                config = _cargar_config_seguro()
            except Exception:
                config = {}
        if not isinstance(config, dict):
            config = {}
        cfg = merge_config_defaults(config)
        return bool(cfg.get("modo_margen_manual", False))
    except Exception:
        return False


# --- Topes de duración (Shorts/TikTok vs margen manual / YouTube largo / teamfights) ---
DURACION_TOPE_AUTO = 28.0       # tope estándar para Shorts/TikTok
DURACION_TOPE_SOLOKILL = 35.0   # tope elástico para solo kills aisladas
DURACION_TOPE_MANUAL = 45.0     # margen manual (recorte posterior sin perder desenlace)
DURACION_TOPE_YOUTUBE = 45.0    # exportación larga de YouTube
DURACION_MAX_TEAMFIGHT = float(os.environ.get("DURACION_MAX_TEAMFIGHT", "70.0"))
PRE_ROLL_TEAMFIGHT = float(os.environ.get("PRE_ROLL_TEAMFIGHT", "20.0"))
POST_ROLL_TEAMFIGHT = float(os.environ.get("POST_ROLL_TEAMFIGHT", "10.0"))
DURACION_TOPE = 45
_CLAVES_YOUTUBE_LARGO = (
    "exportacion_larga_youtube",
    "exportacion_youtube_larga",
    "youtube_largo",
    "modo_youtube_largo",
    "exportar_largo_youtube",
)


def exportacion_larga_youtube(config=None):
    """True si la config pide explícitamente una exportación larga de YouTube."""
    if not isinstance(config, dict):
        return False
    for clave in _CLAVES_YOUTUBE_LARGO:
        try:
            if bool(config.get(clave)):
                return True
        except Exception:
            continue
    return False


def duracion_tope_efectivo(config=None, exportacion_larga=None, **kw):
    """Tope de duración efectivo en segundos.

    - Shorts/TikTok estándar: 28.0 s.
    - Margen manual activo: 45.0 s.
    - Exportación larga de YouTube: 45.0 s.
    """
    if exportacion_larga is None:
        exportacion_larga = kw.get("youtube_largo")
    cfg = config if isinstance(config, dict) else {}
    if exportacion_larga is None:
        exportacion_larga = exportacion_larga_youtube(cfg)
    if exportacion_larga:
        return float(kw.get("tope_youtube", DURACION_TOPE_YOUTUBE))
    # Ojo: acá no usamos merge_config_defaults. Si la clave no está en la config,
    # el flujo estándar de Shorts/TikTok aplica el tope automático de 28 s.
    manual = False
    try:
        manual = bool(cfg.get("modo_margen_manual", False))
    except Exception:
        manual = False
    if manual:
        return float(kw.get("tope_manual", DURACION_TOPE_MANUAL))
    return float(kw.get("tope_auto", DURACION_TOPE_AUTO))


# aliases útiles para consumidores/tests
tope_duracion_efectivo = duracion_tope_efectivo
resolver_tope_duracion = duracion_tope_efectivo
obtener_tope_duracion = duracion_tope_efectivo

# Defaults nuevos para merge con config.get (no pisan valores del usuario)
DEFAULTS_CONFIG_NUEVOS = {
    "duracion_min": 20,
    "duracion_max": 38,
    "duracion_tope": 45,
    "duracion_max_teamfight": 70.0,
    "pre_roll": 8.0,
    "post_roll": 5.0,
    "pre_roll_teamfight": 20.0,
    "post_roll_teamfight": 10.0,
    "modo_margen_manual": False,
    "max_clips_por_vod": 0,
    "score_minimo": 6.2,
    "max_publicaciones_dia": 2,
    "quemar_gancho_video": True,
    "quemar_cta_cierre": True,
    "overlay_habilidades": False,
    "ab_layout": "off",
    "perfil_juego": "lol",
}


def config_get(cfg, key, default=None):
    """Merge seguro: devuelve cfg[key] si existe, si no el default (sin pisar)."""
    if isinstance(cfg, dict) and key in cfg and cfg.get(key) is not None:
        return cfg.get(key)
    if default is None:
        default = DEFAULTS_CONFIG_NUEVOS.get(key)
    return default


def merge_config_defaults(cfg):
    """Devuelve copia de cfg con defaults nuevos aplicados solo a claves faltantes."""
    out = dict(cfg) if isinstance(cfg, dict) else {}
    for k, v in DEFAULTS_CONFIG_NUEVOS.items():
        if k not in out or out.get(k) is None:
            out[k] = v
    return out


_AVISO_TOP_N_CLIPS_EMITIDO = False


def limite_clips_efectivo(cfg: dict | None) -> int:
    """Devuelve el tope efectivo de clips por VOD desde ``max_clips_por_vod`` (0 = sin límite).

    ``top_n_clips`` queda deprecada y se ignora. Si ``cfg`` trae ``top_n_clips`` con un valor
    distinto del límite efectivo, emite un aviso una sola vez por proceso.
    """
    global _AVISO_TOP_N_CLIPS_EMITIDO
    if not isinstance(cfg, dict):
        return 0
    raw = cfg.get("max_clips_por_vod", 0)
    if isinstance(raw, bool) or raw is None:
        limite = 0
    else:
        try:
            val = int(raw)
            limite = val if val > 0 else 0
        except (TypeError, ValueError):
            limite = 0

    if "top_n_clips" in cfg and cfg.get("top_n_clips") is not None:
        raw_top = cfg.get("top_n_clips")
        try:
            top_val = None if isinstance(raw_top, bool) else int(raw_top)
        except (TypeError, ValueError):
            top_val = raw_top
        if top_val != limite and not _AVISO_TOP_N_CLIPS_EMITIDO:
            _AVISO_TOP_N_CLIPS_EMITIDO = True
            print("[Aviso] top_n_clips está obsoleto y se ignora")
    return limite


def imprimir_config_efectiva(cfg=None, preset=None):
    """Imprime [Config efectiva] ... y avisos de config riesgosa."""
    if not isinstance(cfg, dict):
        try:
            import json
            p = BASE_DIR / "config.json"
            if p.exists():
                cfg = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            cfg = {}
    cfg = cfg if isinstance(cfg, dict) else {}
    cfg = merge_config_defaults(cfg)
    dur_min = cfg.get("duracion_min", 15)
    dur_max = cfg.get("duracion_max", 27)
    pre = cfg.get("pre_roll", 1.5)
    post = cfg.get("post_roll", 1.0)
    max_clips = limite_clips_efectivo(cfg)
    piso = cfg.get("score_minimo", 6.5)
    max_pub = cfg.get("max_publicaciones_dia", 2)
    preset = preset or cfg.get("layout_preset") or cfg.get("preset") or "Clásico LoL v2 (Gameplay 69%)"
    ab = cfg.get("ab_layout", "off")
    gancho = cfg.get("quemar_gancho_video", True)
    cta = cfg.get("quemar_cta_cierre", True)
    print(f"[Config efectiva] duracion={dur_min}-{dur_max}s | pre_roll={pre}s | post_roll={post}s | max_clips={max_clips} (piso {piso}) | max_pub_dia={max_pub} | preset={preset} | ab_layout={ab} | gancho_video={gancho} | cta_cierre={cta}")
    # avisos
    avisos = []
    if float(piso) > 7.5:
        avisos.append("score_minimo alto (>7.5) puede dejar pocos clips")
    if float(pre) == 0:
        avisos.append("pre_roll=0 puede cortar el contexto inicial")
    if float(dur_max) > 30:
        avisos.append("duracion_max>30 excede el tope recomendado")
    for a in avisos:
        print(f"[Aviso] {a}")
CORTE_VISION_MAX_S = float(os.environ.get("CORTE_VISION_MAX_S", "38"))     # tope de seguridad
# Previo mínimo antes del primer evento: si la visión elige un arranque más pegado a la acción, se
# retrocede (de ser posible al comienzo de una frase del streamer) para que se vea cómo se arma la jugada.
CORTE_VISION_SETUP_S = float(os.environ.get("CORTE_VISION_SETUP_S", "14"))

# --- Zoom de impacto en cada kill (se aplica SOLO al bloque de juego, no a HUD/cámara) ---
# ZOOM_FACTOR 1.0 = sin zoom; 1.22 = 22 % de acercamiento. Calibrá a ojo con un clip de prueba.
ZOOM_ACTIVADO = True
ZOOM_FACTOR = 1.50
ZOOM_ANTES_S = 0.70      # segundos antes de la kill en que arranca el acercamiento (para atrapar el cast de la ulti)
ZOOM_ENTRADA_S = 0.32    # duración de la subida hasta el máximo
ZOOM_MANTENER_S = 1.40   # tiempo que se queda a máximo
ZOOM_SALIDA_S = 0.60     # duración de la vuelta a 1.0

# Zoom guiado por visión: la IA mira una tira de capturas seguidas alrededor de la kill exacta del logger
# y decide si el zoom aporta, con qué intensidad y en qué captura está el impacto (así no se acerca una kill
# aburrida ni se adelanta/atrasa el pico). Se cachea por jugada: re-renderizar un clip no gasta tokens.
# Con 9 capturas cada 0.4 s el timing del pico queda con error de ~0.2 s (la entrada del zoom ya dura 0.28 s).
# Interruptor general del zoom. En "0" no se aplica ningún acercamiento al bloque de juego (ni visión ni
# pulso mecánico) y tampoco se gasta IA decidiendo: el clip sale con el encuadre fijo de siempre.
# Todo el código de zoom y zonas sigue vivo; para volver a probarlo, poné ZOOM_ACTIVO=1.
ZOOM_ACTIVO = os.environ.get("ZOOM_ACTIVO", "0") == "1"
# Cámara dirigida (radar): encuadre móvil 820x972 siguiendo la acción. Se apaga con CAMARA_DIRIGIDA=0.
CAMARA_DIRIGIDA = os.environ.get("CAMARA_DIRIGIDA", "1") == "1"
# Subtítulos .ass quemados estilo Shorts/TikTok.
RADAR_SEGUIR_DANO = os.environ.get("RADAR_SEGUIR_DANO", "1") == "1"
SUBTITULOS_QUEMADOS = os.environ.get("SUBTITULOS_QUEMADOS", "0") == "1"
SUBTITULOS_CORREGIR_IA = os.environ.get("SUBTITULOS_CORREGIR_IA", "1") == "1"
ZOOM_VISION = os.environ.get("ZOOM_VISION", "1") == "1"
ZOOM_VISION_CUADROS = int(os.environ.get("ZOOM_VISION_CUADROS", "9"))     # capturas de la tira
ZOOM_VISION_ANTES_S = float(os.environ.get("ZOOM_VISION_ANTES_S", "1.8"))
ZOOM_VISION_DESPUES_S = float(os.environ.get("ZOOM_VISION_DESPUES_S", "1.8"))
ZOOM_VISION_ANCHO = int(os.environ.get("ZOOM_VISION_ANCHO", "640"))       # ancho de cada captura de la tira
ZOOM_VISION_MAX_PUNTOS = int(os.environ.get("ZOOM_VISION_MAX_PUNTOS", "2"))  # peleas a analizar por clip
# Niveles que devuelve la visión -> (factor de zoom, segundos a máximo). Calibrá acá a ojo.
ZOOM_NIVELES = {
    "suave": (1.20, 0.90),
    "medio": (1.40, 1.20),
    "fuerte": (1.65, 1.70),
}
# Zona del cuadro donde está la acción -> fracción (x, y) del recorte: 0.5 = centrado.
# Así una kill al borde no se veta: el zoom se corre hacia donde pasó la jugada.
# 0.05 / 0.95 llevan el encuadre hasta el borde del margen que habilita el factor de zoom,
# así una kill en una esquina no se veta ni se queda centrada.
ZOOM_ZONAS = {
    "centro": (0.50, 0.50),
    "izquierda": (0.05, 0.50),
    "derecha": (0.95, 0.50),
    "arriba": (0.50, 0.05),
    "abajo": (0.50, 0.95),
    "arriba-izquierda": (0.05, 0.05),
    "arriba-derecha": (0.95, 0.05),
    "abajo-izquierda": (0.05, 0.95),
    "abajo-derecha": (0.95, 0.95),
}
ZOOM_ZONAS_ALIAS = {
    "centro": "centro", "center": "centro", "medio": "centro", "middle": "centro",
    "izq": "izquierda", "izquierda": "izquierda", "left": "izquierda",
    "der": "derecha", "derecha": "derecha", "right": "derecha",
    "arriba": "arriba", "superior": "arriba", "top": "arriba",
    "abajo": "abajo", "inferior": "abajo", "bottom": "abajo",
    "arriba-izquierda": "arriba-izquierda", "arriba-izq": "arriba-izquierda", "sup-izq": "arriba-izquierda",
    "top-left": "arriba-izquierda",
    "arriba-derecha": "arriba-derecha", "arriba-der": "arriba-derecha", "sup-der": "arriba-derecha",
    "top-right": "arriba-derecha",
    "abajo-izquierda": "abajo-izquierda", "abajo-izq": "abajo-izquierda", "inf-izq": "abajo-izquierda",
    "bottom-left": "abajo-izquierda",
    "abajo-derecha": "abajo-derecha", "abajo-der": "abajo-derecha", "inf-der": "abajo-derecha",
    "bottom-right": "abajo-derecha",
}

WIDTH_V = 1080
HEIGHT_V = 1920


def formato_tiempo(segundos) -> str:
    seg = int(round(float(segundos)))
    horas = seg // 3600
    minutos = (seg % 3600) // 60
    secs = seg % 60
    return f"{horas:02d}:{minutos:02d}:{secs:02d}"


def _fmt_dur(segundos: float) -> str:
    """Formatea una duración en segundos de forma compacta (ej. '2m 05s')."""
    s = int(round(max(0.0, float(segundos or 0.0))))
    if s >= 3600:
        return f"{s // 3600}h {(s % 3600) // 60:02d}m"
    if s >= 60:
        return f"{s // 60}m {s % 60:02d}s"
    return f"{s}s"


def formato_tiempo_srt(segundos) -> str:
    """Convierte segundos a marca de tiempo SRT: HH:MM:SS,mmm"""
    total_ms = int(round(float(segundos) * 1000))
    horas = total_ms // 3_600_000
    minutos = (total_ms % 3_600_000) // 60_000
    segs = (total_ms % 60_000) // 1000
    ms = total_ms % 1000
    return f"{horas:02d}:{minutos:02d}:{segs:02d},{ms:03d}"


def a_segundos(valor) -> float | None:
    if valor is None:
        return None
    if isinstance(valor, (int, float)):
        return float(valor)
    texto = str(valor).strip()
    if not texto:
        return None
    if re.fullmatch(r"\d+(\.\d+)?", texto):
        return float(texto)
    partes = texto.split(":")
    if len(partes) < 2 or len(partes) > 3:
        return None
    try:
        nums = [float(p) for p in partes]
        while len(nums) < 3:
            nums.insert(0, 0)
        return nums[0] * 3600 + nums[1] * 60 + nums[2]
    except (ValueError, TypeError):
        return None


def _cargar_config_seguro():
    try:
        return json.loads(Path(CONFIG_PATH).read_text(encoding="utf-8"))
    except Exception:
        return {}


def _leer_clave_proveedor(nombre_config: str, *env_vars: str) -> str:
    """Lee una credencial desde variables de entorno o App/config.json['proveedores']."""
    for var in env_vars:
        val = (os.getenv(var) or "").strip()
        if val:
            return val
    try:
        cfg = _cargar_config_seguro()
        if isinstance(cfg, dict):
            provs = cfg.get("proveedores")
            if isinstance(provs, dict):
                val = str(provs.get(nombre_config) or "").strip()
                if val:
                    return val
    except Exception:
        pass
    return ""


def obtener_campeon_manual(config=None, metadata=None) -> str | None:
    """Devuelve el campeón manual desde entorno, config o metadata (o None)."""
    val = None
    try:
        val = os.environ.get("CLIPSLOL_CAMPEON_MANUAL") or os.environ.get("CAMPEON_MANUAL")
    except Exception:
        val = None
    if not val and isinstance(config, dict):
        val = config.get("campeon_manual") or config.get("campeonManual")
    if not val and isinstance(metadata, dict):
        val = metadata.get("campeon_manual") or metadata.get("campeonManual") or metadata.get("campeon")
    if not val:
        try:
            cfg = _cargar_config_seguro()
            if isinstance(cfg, dict):
                val = cfg.get("campeon_manual") or cfg.get("campeonManual")
        except Exception:
            pass
    val = str(val or "").strip()
    return val or None


resolver_campeon_manual = obtener_campeon_manual


def campeon_manual_activo(config=None) -> bool:
    return obtener_campeon_manual(config) is not None


AUDIO_PISTA = 0
BASE_LAYOUT_H = 1080
BASE_LAYOUT_W = 1920
CAM_OVERLAY_Y = 24
CANDIDATOS_MAX = 150
CANDIDATOS_MIN = 15
CANDIDATOS_POR_HORA = 15.0
CANDIDATO_AGRUPAR_S = 15.0
CLIPS_MIN_POR_HORA = 2.0


def resolver_ffmpeg(nombre='ffmpeg'):
    """Busca ffmpeg/ffprobe en BASE_DIR, BASE_DIR.parent, SCRIPT_DIR y el PATH del sistema."""
    sufijo = '.exe' if os.name == 'nt' else ''
    for base in (BASE_DIR, BASE_DIR / "bin", BASE_DIR.parent, SCRIPT_DIR):
        try:
            cand = Path(base) / (nombre + sufijo)
            if cand.exists():
                return cand
        except Exception:
            pass
    try:
        encontrado = shutil.which(nombre) or shutil.which(nombre + sufijo)
        if encontrado:
            return Path(encontrado)
    except Exception:
        pass
    return None


FFMPEG_PATH = resolver_ffmpeg('ffmpeg')
FFPROBE_PATH = resolver_ffmpeg('ffprobe')
FFMPEG = str(FFMPEG_PATH) if FFMPEG_PATH is not None else 'ffmpeg'


def _resolver_marca_agua() -> Path:
    """Resuelve marca_agua.png dinámicamente relativo a BASE_DIR / SCRIPT_DIR."""
    for base in (BASE_DIR, BASE_DIR.parent, SCRIPT_DIR):
        try:
            cand = Path(base) / "marca_agua.png"
            if cand.exists():
                return cand
        except Exception:
            pass
    return BASE_DIR / "marca_agua.png"
# Dejar los binarios resueltos disponibles en PATH para los subprocess que usan 'ffmpeg'/'ffprobe'.
for _bin in (FFMPEG_PATH, FFPROBE_PATH):
    if _bin is not None:
        try:
            _dir = str(_bin.parent)
            if _dir not in os.environ.get('PATH', ''):
                os.environ['PATH'] = _dir + os.pathsep + os.environ.get('PATH', '')
        except Exception:
            pass

def verificar_ffmpeg() -> bool:
    """Devuelve True si ambos binarios existen; si no, imprime un error claro."""
    if FFMPEG_PATH is None or FFPROBE_PATH is None:
        print('❌ No se encontró ffmpeg.exe / ffprobe.exe')
        return False
    return True


def obtener_duracion_video(video_path: Path) -> float:
    proc = subprocess.run(
        [
            str(FFPROBE_PATH or "ffprobe"),
            "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            str(video_path),
        ],
        capture_output=True,
        text=True,
        check=True,
        creationflags=SUBPROCESS_CREATIONFLAGS,
    )
    return float(proc.stdout.strip())
HASHTAGS_TIKTOK = '#leagueoflegends #lol #lolclips #gaming #parati #fyp'
HASHTAGS_YOUTUBE = '#leagueoflegends #lol #lolclips #gaming #shorts'
KDA_H = 22
KDA_OVERLAY_Y = 575
KDA_SCALE = '620:-1'
KDA_W = 372
KDA_X = 1535
KDA_Y = 4
LOTE_CANDIDATOS = 10
MARCA_AGUA = _resolver_marca_agua()
MARCA_MARGEN_X = 24
MARCA_MARGEN_Y = 20
MARCA_SCALE = '270:-1'
MAX_CLIPS_POR_VOD = 0
MODO_ANALISIS = 'candidatos'
OUTPUT_H = 1920
OUTPUT_W = 1080
PISO_AUDIO_DB = -40.0
ENRIQUECER_CON_IA = True
SCORE_PISO = 5.0
SCORE_PRE_VISION = 6.0
STAT_H = 76
STAT_OVERLAY_Y = 448
STAT_SCALE = '620:-1'
STAT_W = 390
STAT_X = 1530
STAT_Y = 691
TRANSCRIBIR_VENTANAS = True
UMBRAL_AUDIO_DB = 7.0
USAR_CLIENTE_LOL = True
VIDEO_EXTS = {'.mp4', '.mov', '.mkv', '.m4v', '.flv', '.webm', '.ts', '.avi'}
VISION_ACTIVADA = True
VISION_ANCHO_FRAME = 480
VISION_ANTES_S = 10.0
VISION_DESPUES_S = 6.0
VISION_EVENTOS = True
VISION_FRAMES = 6
VISION_LOTE = 4
VISION_MAX_POR_VOD = 80
VISION_ORDEN = 'gemini,cloudflare,local,sambanova,groq,nvidia,mistral,openrouter'
VISION_PESO = 0.4
VISION_PROVIDERS: list[dict] = []
WHISPER_INITIAL_PROMPT = 'Partida de League of Legends en español: ulti, flash, ignite, teleport, smite, gank, gankeo, dive, diveo, Baron, Nashor, dragón, heraldo, inhibidor, nexo, teamfight, pentakill, cuadrakill, triple, doble, one shot, baiteo, Zaahen, Rumble, Aatrox, Yasuo.'
WHISPER_PARTE_S = 1800
WHISPER_PROMPT = 'League of Legends, LoL, top, toplane, jungla, mid, bot, ulti, flash, ignite, teleport, TP, gank, dive, minion, torre, Baron, Dragón, Heraldo, solokill, double kill, triple kill, quadra, pentakill, outplay, farmeo, wave, cooldown, boludo, dale, vamos, mirá.'
_FPS_CACHE = {}
_RES_CACHE = {}
_RE_PTS = re.compile('pts_time:([\\d.]+)')
_RE_RMS = re.compile('Overall\\.RMS_level=(-?inf|-?[\\d.]+)')
_VERSION_PIPELINE = '3'
ganchos_usados_lote = set()
AGRUPAR_VENTANA = float(os.environ.get('AGRUPAR_VENTANA', '22'))
GEMINI_API_KEY = _leer_clave_proveedor('gemini', 'GEMINI_API_KEY')
MISTRAL_API_KEY = _leer_clave_proveedor('mistral', 'MISTRAL_API_KEY')
GEMINI_MODELS = [m.strip() for m in os.environ.get('GEMINI_MODELS', 'gemini-3.6-flash,gemini-3.5-flash-lite,gemini-3.8-flash,gemini-flash-latest').split(',') if m.strip()]
LLM_ORDEN = os.environ.get('LLM_ORDEN', 'gemini,cloudflare,mistral,cohere')
LLM_MAX_TOKENS = int(os.environ.get('LLM_MAX_TOKENS', '8000'))
COHERE_API_KEY = _leer_clave_proveedor('cohere', 'COHERE_API_KEY')
COHERE_MODEL = os.environ.get('COHERE_MODEL', 'command-r-08-2024')
COHERE_KEYS: list[str] = list(dict.fromkeys((k for k in [os.getenv('COHERE_KEY_1') or COHERE_API_KEY, os.getenv('COHERE_KEY_2')] if k)))
COHERE_MAX_TOKENS = int(os.environ.get('COHERE_MAX_TOKENS', '4000'))
COHERE_CHUNK_CHARS = int(os.environ.get('LLM_CHUNK_CHARS') or os.environ.get('COHERE_CHUNK_CHARS') or '16000')
TRANSCRIBE_BACKEND = os.environ.get('TRANSCRIBE_BACKEND', 'auto').lower()
WHISPER_CPP_DIR = BASE_DIR / 'whisper.cpp'
WHISPER_CPP_CLI = WHISPER_CPP_DIR / 'whisper-cli.exe'
WHISPER_CPP_MODEL = WHISPER_CPP_DIR / os.environ.get('WHISPER_CPP_MODEL', 'ggml-large-v3-turbo.bin')
WHISPER_CPP_MODEL_FALLBACK = WHISPER_CPP_DIR / os.environ.get('WHISPER_CPP_MODEL_FALLBACK', 'ggml-medium.bin')
WHISPER_MODEL_SIZE = os.environ.get('WHISPER_MODEL_SIZE', 'small')
WHISPER_LANGUAGE = os.environ.get('WHISPER_LANGUAGE', 'es')
SCORE_MINIMO = float(os.environ.get('SCORE_MINIMO', '6.2'))
SEPARACION_MINIMA = float(os.environ.get('SEPARACION_MINIMA', '25'))
HASHTAGS = '#leagueoflegends #lol #gaming #parati #fyp #outplay #lolclips'
CAM_X = 2
CAM_Y = 795
CAM_W = 471
CAM_H = 277
CAM_CROP = f'{CAM_W}:{CAM_H}:{CAM_X}:{CAM_Y}'
CAM_SCALE = '760:-1'
GAME_W = 1728
GAME_H = 972
GAME_X = (1920 - GAME_W) // 2
GAME_Y = 50
GAME_CROP = f'{GAME_W}:{GAME_H}:{GAME_X}:{GAME_Y}'
UPPER_H = 640
GAME_OVERLAY_Y = UPPER_H
_LLM_BLOQUEOS: dict[tuple, float] = {}

