"""Caché liviano y hermético en disco para análisis pesados por clip.

Guarda resultados JSON en ``<CACHE_DIR>/analisis_clips/<clave>.json`` usando
escritura atómica. Resuelve ``CACHE_DIR`` dinámicamente en cada llamada para
respetar el aislamiento de tests en ``conftest.py``.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any


def _cache_desactivada() -> bool:
    return os.environ.get("CLIPSLOL_SIN_CACHE_ANALISIS", "") == "1"


def directorio_cache_analisis() -> Path:
    """Devuelve ``<CACHE_DIR>/analisis_clips`` leyendo ``CACHE_DIR`` dinámicamente."""
    try:
        import config_utils
        base = getattr(config_utils, "CACHE_DIR", None)
        if base is not None:
            return Path(base) / "analisis_clips"
    except Exception:
        pass
    env_cache = os.environ.get("CACHE_DIR")
    if env_cache:
        return Path(env_cache) / "analisis_clips"
    return Path.cwd() / "cache" / "analisis_clips"


def clave_analisis(
    categoria: str,
    video_path: Path | str,
    inicio: float,
    fin: float,
    *,
    extra: dict[str, Any] | None = None,
    version: int = 1,
) -> str:
    """Genera una clave determinística ``<categoria>_<sha256[:20]>``."""
    p = Path(video_path)
    try:
        if p.is_file():
            st = p.stat()
            fuente_id: dict[str, Any] = {
                "nombre": p.name,
                "size": int(st.st_size),
                "mtime": int(st.st_mtime),
            }
        else:
            fuente_id = {"ruta": str(p)}
    except OSError:
        fuente_id = {"ruta": str(p)}

    cat = str(categoria or "analisis").strip().lower()
    payload = {
        "categoria": cat,
        "version": int(version),
        "fuente": fuente_id,
        "inicio": round(float(inicio), 2),
        "fin": round(float(fin), 2),
        "extra": extra if isinstance(extra, dict) else {},
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]
    return f"{cat}_{digest}"


def ruta_entrada_cache(clave: str) -> Path:
    return directorio_cache_analisis() / f"{clave}.json"


def cargar_cache_analisis(clave: str) -> Any:
    """Lee una entrada JSON del caché, o ``None`` si no existe, falla o está desactivado."""
    if _cache_desactivada():
        return None
    ruta = ruta_entrada_cache(clave)
    if not ruta.is_file():
        return None
    try:
        return json.loads(ruta.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, ValueError):
        return None


def guardar_cache_analisis(clave: str, datos: Any) -> Path | None:
    """Persiste una entrada JSON de forma atómica. Tolera errores de E/S sin abortar."""
    if _cache_desactivada():
        return None
    dest = ruta_entrada_cache(clave)
    tmp = dest.with_name(f"{dest.name}.{os.getpid()}.tmp")
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(datos, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, dest)
        return dest
    except (OSError, TypeError, ValueError):
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        return None
