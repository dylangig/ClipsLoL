import os
import sys
from pathlib import Path

_ROOT_PATH = Path(__file__).resolve().parent
for _p in (_ROOT_PATH / "src", _ROOT_PATH / "scripts", _ROOT_PATH):
    _s = str(_p)
    if _s not in sys.path:
        sys.path.insert(0, _s)

import pytest

import main
try:
    import publicador
except Exception:
    publicador = None
try:
    import titulos_ia
except Exception:
    titulos_ia = None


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
def _aislar_logs(tmp_path, monkeypatch):
    logs = tmp_path / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    metricas = logs / "metricas_clips.jsonl"
    monkeypatch.setenv("LOGS_DIR", str(logs))
    monkeypatch.setenv("METRICAS_CLIPS_PATH", str(metricas))
    monkeypatch.setenv("HISTORIAL_GANCHOS_PATH", str(logs / "historial_ganchos.json"))
    for mod in (main, publicador, titulos_ia):
        if mod is None:
            continue
        monkeypatch.setattr(mod, "LOGS_DIR", logs, raising=False)
        monkeypatch.setattr(mod, "METRICAS_CLIPS_PATH", metricas, raising=False)
        if hasattr(mod, "HISTORIAL_GANCHOS_PATH"):
            monkeypatch.setattr(mod, "HISTORIAL_GANCHOS_PATH", logs / "historial_ganchos.json", raising=False)
    yield
