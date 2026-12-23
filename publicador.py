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
sys.modules.setdefault("publicador", sys.modules[__name__])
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


_fecha_yt_hoy = _fecha_hoy
_youtube_hoy_fecha = _fecha_hoy

# ------------------------------------------------------------------ Helpers de copy y metadatos (delegados a pub_metadata.py)
from pub_metadata import (
    _DEBATE_TRIGGERS_TIKTOK,
    _RE_TAG_TEXTO,
    _SECCIONES,
    _SHORTS_TAGS_PUB,
    _cta_tiktok_limpio,
    _es_hashtag_valido_pub,
    _filtrar_hashtags_pub,
    _limpiar_hashtags_texto_pub,
    _limpiar_url_caption,
    _parsear_metadata_texto,
    _primeras_n_hashtags,
    asegurar_hashtags_usuario,
    es_tag_usuario_valido,
    leer_metadata_impl as _leer_metadata_impl,
    normalizar_hashtags_usuario,
)


def obtener_historial_copy_reciente(base_dir=None, limite: int = 30) -> dict:
    """Obtiene títulos, ganchos, CTAs y campeones recientes desde publicaciones.json y metricas_clips.jsonl."""
    eff_base = Path(base_dir) if base_dir is not None else Path(globals().get("BASE_DIR", _ENV_DIR))
    if titulos_ia is not None and hasattr(titulos_ia, "obtener_historial_copy_reciente"):
        return titulos_ia.obtener_historial_copy_reciente(base_dir=eff_base, limite=limite)
    return {"titulos": [], "ganchos": [], "ctas": [], "campeones": [], "patrones": [], "angulos": []}


def leer_metadata(carpeta_clip) -> dict:
    """Parsea metadata.txt o <nombre>.json y devuelve un dict con los textos listos para cada plataforma."""
    return _leer_metadata_impl(
        carpeta_clip,
        base_dir=Path(BASE_DIR),
        hashtags_default=HASHTAGS_DEFAULT,
        hashtags_youtube=HASHTAGS_YOUTUBE,
        titulos_ia_mod=titulos_ia,
        generador_copy_mod=generador_copy,
    )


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
    tmp_path: Path | None = None
    try:
        path = globals()["REGISTRO_PATH"]
        path.parent.mkdir(parents=True, exist_ok=True)
        bak = path.with_name(path.name + ".bak")
        fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
        tmp_path = Path(tmp_name)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(registro, ensure_ascii=False, indent=2))
            f.flush()
            os.fsync(f.fileno())
        # Respaldo del archivo válido anterior (copia/reemplazo tolerante a locks transitorios en Windows)
        if path.exists():
            try:
                prev = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(prev, dict):
                    os.replace(path, bak)
            except (OSError, ValueError, json.JSONDecodeError):
                # Si no es válido o está en lectura transitoria, continuamos con el reemplazo atómico
                pass
        ultimo_err: OSError | None = None
        for intento in range(5):
            try:
                os.replace(tmp_path, path)
                tmp_path = None
                ultimo_err = None
                break
            except OSError as e_rep:
                ultimo_err = e_rep
                if intento < 4:
                    time.sleep(0.08 * (intento + 1))
        if ultimo_err is not None:
            raise ultimo_err
    except OSError as e:
        print(f"⚠️ No se pudo guardar el registro de publicaciones: {e}")
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass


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


def _lock_activo() -> bool:
    """Devuelve True si existe un lock de publicador activo perteneciente a un PID vivo."""
    path = _lock_path()
    if not path.exists():
        return False
    try:
        pid = int(path.read_text(encoding="utf-8").strip())
        return _pid_vivo(pid)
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


def _mover_al_publicar() -> bool:
    cfg = _config_publicador()
    if "mover_al_publicar" in cfg:
        return bool(cfg.get("mover_al_publicar"))
    return True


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


# ------------------------------------------------------------------ Portada / fallback FFmpeg (delegado a pub_portada.py)
from pub_portada import (
    _FALLBACK_TEMPORALES,
    _detectar_portada,
    _resolver_ffmpeg_bin,
    _resolver_ffprobe_bin,
    _ubicar_binario_edicion,
    asegurar_portada_png,
    _sondear_audio_stream,
    preparar_video_con_portada,
    limpiar_video_upload,
    _contexto_upload_clip,
    _obtener_recursos_subida_clip,
    _construir_comando_ffmpeg_fallback,
    preparar_video_con_portada_fallback,
    limpiar_video_fallback,
    _aplicar_portada_tiktok,
    _aplicar_portada_youtube,
)


# ------------------------------------------------------------------ YouTube Shorts (delegado a pub_youtube.py)
from pub_youtube import (
    _token_tiene_todos_los_scopes,
    _autenticar_youtube,
    _verificar_video_youtube,
    _formatear_error_youtube,
    _esperar_procesamiento_youtube,
    _aplicar_miniatura_youtube,
    _elegir_texto_comentario_youtube,
    publicar_comentario_youtube,
    subir_youtube,
)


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


# ------------------------------------------------------------------ TikTok (delegado a pub_tiktok.py)
from pub_tiktok import (
    _abrir_contexto_tiktok,
    _esperar_sin_captcha,
    _esperar_indicador_subida_tiktok,
    _borrar_editor_hasta_vacio,
    _texto_boton_publicacion,
    _es_boton_programar,
    _TT_ESTADO,
    _tt_paso,
    _guardar_diag_tiktok_schedule,
    _esperar_fin_subida_tiktok,
    _scroll_a_cuando_publicar,
    _activar_radio_programar,
    _activar_radio_programar_dom,
    _esperar_ms,
    _SEL_CAMPOS_FECHA,
    _SEL_CAMPOS_HORA,
    _RE_FECHA_TXT,
    _RE_FECHA_HOJA,
    _RE_HORA_TXT,
    _RE_ZONA_TXT,
    _SEL_HOJAS_FH,
    _SEL_ANY_FH,
    _MESES_ES,
    _MESES_EN,
    _y_cuando_publicar,
    _texto_control,
    _buscar_hoja_fecha_hora,
    _primer_control_fecha_hora,
    _campos_fecha_hora_visibles,
    _radio_programar_activo,
    _clic_texto_exacto,
    _primer_input,
    _fecha_texto_coincide,
    _fijar_fecha_tiktok,
    _hora_ui_aceptable,
    _fijar_hora_tiktok,
    _SEL_MODAL_TIKTOK,
    _RE_BTN_MODAL_TIKTOK,
    _buscar_boton_final_programar,
    _programar_tiktok,
    _seleccionar_visibilidad_tiktok,
    _hay_modal_tiktok_visible,
    _confirmar_modal_tiktok,
    _hay_mensaje_confirmacion_tiktok,
    _publicar_tiktok,
    _publicar_tiktok_impl,
    TIKTOK_PUBLISH_INIT_URL,
    construir_payload_tiktok_init,
    _obtener_token_tiktok_api,
    subir_tiktok_api,
    _instalar_interceptor_cover_tiktok,
    subir_tiktok,
)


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