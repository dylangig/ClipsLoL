import os
import sys
from pathlib import Path

_ROOT_PATH = Path(__file__).resolve().parent
for _p in (_ROOT_PATH / "src", _ROOT_PATH / "scripts", _ROOT_PATH):
    _s = str(_p)
    if _s not in sys.path:
        sys.path.insert(0, _s)

import pytest

import config_utils
import main
try:
    import publicador
except Exception:
    publicador = None
try:
    import titulos_ia
except Exception:
    titulos_ia = None
try:
    import render_graficos
except Exception:
    render_graficos = None
try:
    import ia_clientes
except Exception:
    ia_clientes = None
try:
    import generador_copy
except Exception:
    generador_copy = None
try:
    import detector_jugadas
except Exception:
    detector_jugadas = None


_AI_ENV_KEYS = (
    "GEMINI_API_KEY",
    "GROQ_API_KEY",
    "MISTRAL_API_KEY",
    "COHERE_API_KEY",
    "COHERE_KEY_1",
    "COHERE_KEY_2",
    "OPENROUTER_API_KEY",
    "CLOUDFLARE_ACCOUNT_ID",
    "CLOUDFLARE_API_TOKEN",
    "SAMBANOVA_API_KEY",
    "NVIDIA_API_KEY",
    "DEEPSEEK_API_KEY",
    "OPENAI_API_KEY",
)

_AI_ATTR_STR = (
    "GEMINI_API_KEY",
    "MISTRAL_API_KEY",
    "COHERE_API_KEY",
    "GROQ_API_KEY",
    "OPENROUTER_API_KEY",
    "SAMBANOVA_API_KEY",
    "NVIDIA_API_KEY",
)

_MODULOS_OPCIONALES = (
    "gui",
    "banco_estilo",
    "analytics_csv",
    "subtitulos_ass",
    "compilador",
    "gameplay_largo",
    "updater",
)


def _real_log_path():
    return Path(__file__).resolve().parent.parent / "App" / "logs" / "metricas_clips.jsonl"


@pytest.fixture(scope="session", autouse=True)
def _guarda_log_real_sesion():
    real = _real_log_path()
    before = real.read_bytes() if real.exists() else b""
    yield
    after = real.read_bytes() if real.exists() else b""
    assert before == after, "Un test escribio en el log real (metricas_clips.jsonl)"


@pytest.fixture(autouse=True)
def _aislar_entorno_tests(tmp_path, monkeypatch):
    app_dir = tmp_path / "_isolated_app"
    app_dir.mkdir(parents=True, exist_ok=True)
    logs = tmp_path / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    metricas = logs / "metricas_clips.jsonl"
    historial = logs / "historial_ganchos.json"
    clips = app_dir / "Clips_Listos"
    vods = app_dir / "VODs"
    cache = app_dir / "cache"
    eventos = app_dir / "Eventos_LoL"
    procesados = app_dir / "Procesados"
    config_path = app_dir / "config.json"

    monkeypatch.setenv("LOGS_DIR", str(logs))
    monkeypatch.setenv("METRICAS_CLIPS_PATH", str(metricas))
    monkeypatch.setenv("HISTORIAL_GANCHOS_PATH", str(historial))
    monkeypatch.setenv("CLIPS_DIR", str(clips))
    monkeypatch.setenv("CACHE_DIR", str(cache))
    monkeypatch.setenv("EVENTOS_DIR", str(eventos))
    monkeypatch.setenv("PROCESADOS_DIR", str(procesados))
    for env_key in _AI_ENV_KEYS:
        monkeypatch.delenv(env_key, raising=False)

    rutas_mod = {
        "BASE_DIR": app_dir,
        "CONFIG_PATH": config_path,
        "LOGS_DIR": logs,
        "METRICAS_CLIPS_PATH": metricas,
        "HISTORIAL_GANCHOS_PATH": historial,
        "CLIPS_DIR": clips,
        "VOD_DIR": vods,
        "VODS_DIR": vods,
        "CACHE_DIR": cache,
        "EVENTOS_LOL_DIR": eventos,
        "EVENTOS_DIR": eventos,
        "PROCESADOS_DIR": procesados,
        "REGISTRO_PATH": app_dir / "publicaciones.json",
    }

    modulos = [
        m for m in (
            config_utils,
            main,
            publicador,
            titulos_ia,
            render_graficos,
            ia_clientes,
            generador_copy,
            detector_jugadas,
        )
        if m is not None
    ]
    vistos = {id(m) for m in modulos}
    for nombre in _MODULOS_OPCIONALES:
        m = sys.modules.get(nombre)
        if m is not None and id(m) not in vistos:
            modulos.append(m)
            vistos.add(id(m))

    for mod in modulos:
        for attr, val in rutas_mod.items():
            if hasattr(mod, attr) or attr in ("LOGS_DIR", "METRICAS_CLIPS_PATH"):
                monkeypatch.setattr(mod, attr, val, raising=False)
        for attr in _AI_ATTR_STR:
            if hasattr(mod, attr):
                monkeypatch.setattr(mod, attr, "", raising=False)
        if hasattr(mod, "COHERE_KEYS"):
            monkeypatch.setattr(mod, "COHERE_KEYS", [], raising=False)
    yield
