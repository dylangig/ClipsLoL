"""Módulo de verificación, descarga e instalación de actualizaciones vía GitHub Releases."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Callable

APP_VERSION = "1.0.1"
GITHUB_REPO = "dylangig/ClipsLoL"


def _normalizar_repo(repo: str | None) -> str:
    if repo and str(repo).strip():
        return str(repo).strip().strip("/")
    return GITHUB_REPO.strip("/")


def _leer_repo_desde_config() -> str | None:
    try:
        from config_utils import CONFIG_PATH

        p = Path(CONFIG_PATH)
        if p.exists():
            data = json.loads(p.read_text(encoding="utf-8"))
            val = data.get("github_repo")
            if isinstance(val, str) and val.strip():
                return val.strip()
    except Exception:
        pass
    return None


def parsear_version(version_str: str) -> tuple[int, ...]:
    """Convierte 'v1.2.3' o '1.2.3' en tupla comparable (1, 2, 3)."""
    limpia = str(version_str or "").strip().lstrip("vV")
    partes = re.findall(r"\d+", limpia)
    if not partes:
        return (0,)
    return tuple(int(p) for p in partes)


def _verificar_via_web_redirect(repo_final: str, timeout: int, resultado: dict) -> dict:
    """Fallback sin API: sigue la redirección de /releases/latest en github.com."""
    web_url = f"https://github.com/{repo_final}/releases/latest"
    req = urllib.request.Request(
        web_url,
        headers={"User-Agent": "ClipsLoL-Updater"},
        method="HEAD",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            final_url = str(resp.geturl() or "")
    except urllib.error.HTTPError as exc:
        if exc.code == 405:
            req_get = urllib.request.Request(
                web_url,
                headers={"User-Agent": "ClipsLoL-Updater"},
            )
            with urllib.request.urlopen(req_get, timeout=timeout) as resp:
                final_url = str(resp.geturl() or "")
        elif exc.code == 404:
            return resultado
        else:
            raise

    m = re.search(r"/releases/tag/([^/?#]+)", final_url)
    if not m:
        return resultado

    tag = urllib.request.unquote(m.group(1)).strip()
    version_nueva = tag.lstrip("vV") or APP_VERSION
    url_zip = f"https://github.com/{repo_final}/releases/download/{tag}/ClipsLoL_Tester.zip"
    disponible = parsear_version(version_nueva) > parsear_version(APP_VERSION)
    resultado.update(
        {
            "disponible": disponible,
            "version_nueva": version_nueva,
            "url_zip": url_zip,
        }
    )
    return resultado


def verificar_actualizacion(repo: str | None = None, timeout: int = 8) -> dict:
    """Consulta GitHub Releases y compara la última versión con APP_VERSION."""
    repo_final = _normalizar_repo(repo or _leer_repo_desde_config())
    url = f"https://api.github.com/repos/{repo_final}/releases/latest"
    resultado = {
        "disponible": False,
        "version_actual": APP_VERSION,
        "version_nueva": APP_VERSION,
        "url_zip": "",
        "notas": "",
    }
    try:
        req = urllib.request.Request(
            url,
            headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": "ClipsLoL-Updater",
            },
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))

        tag = str(data.get("tag_name") or "").strip()
        version_nueva = tag.lstrip("vV") or APP_VERSION
        notas = str(data.get("body") or "").strip()

        url_zip = ""
        for asset in data.get("assets") or []:
            nombre = str(asset.get("name") or "").lower()
            if nombre.endswith(".zip"):
                url_zip = str(asset.get("browser_download_url") or "")
                if "clipslol" in nombre:
                    break

        disponible = parsear_version(version_nueva) > parsear_version(APP_VERSION)
        resultado.update(
            {
                "disponible": disponible,
                "version_nueva": version_nueva,
                "url_zip": url_zip,
                "notas": notas,
            }
        )
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError) as exc:
        if isinstance(exc, urllib.error.HTTPError) and exc.code == 404:
            return resultado
        try:
            return _verificar_via_web_redirect(repo_final, timeout, resultado)
        except Exception as fallback_exc:
            resultado["error"] = str(fallback_exc)
    except Exception as exc:
        resultado["error"] = str(exc)
    return resultado


def _encontrar_origen_actualizacion(carpeta_extraida: Path) -> Path:
    """Detecta si ClipsLoL/ y motor.exe están en la raíz o dentro de una subcarpeta."""
    if (carpeta_extraida / "ClipsLoL").is_dir() or (carpeta_extraida / "motor.exe").is_file():
        return carpeta_extraida
    for sub in carpeta_extraida.iterdir():
        if sub.is_dir() and ((sub / "ClipsLoL").is_dir() or (sub / "motor.exe").is_file()):
            return sub
    return carpeta_extraida


def descargar_e_instalar_actualizacion(
    url_zip: str,
    ruta_base_app: str | Path,
    callback_progreso: Callable[[int], None] | None = None,
) -> bool:
    """Descarga el .zip en %TEMP%\\ClipsLoL_Update\\, lo descomprime y lanza actualizar_clipslol.bat."""
    if not url_zip:
        raise ValueError("URL del paquete .zip vacía.")

    base_app = Path(ruta_base_app).resolve()
    temp_dir = Path(tempfile.gettempdir())
    update_dir = temp_dir / "ClipsLoL_Update"
    if update_dir.exists():
        shutil.rmtree(update_dir, ignore_errors=True)
    update_dir.mkdir(parents=True, exist_ok=True)

    zip_path = update_dir / "update.zip"
    extraido_dir = update_dir / "extraido"
    extraido_dir.mkdir(parents=True, exist_ok=True)

    req = urllib.request.Request(
        url_zip,
        headers={"User-Agent": f"ClipsLoL-Updater/{APP_VERSION}"},
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        total = int(resp.headers.get("Content-Length") or 0)
        descargado = 0
        bloque = 65536
        with open(zip_path, "wb") as f:
            while True:
                chunk = resp.read(bloque)
                if not chunk:
                    break
                f.write(chunk)
                descargado += len(chunk)
                if callback_progreso and total > 0:
                    pct = min(100, int(descargado * 100 / total))
                    callback_progreso(pct)

    if callback_progreso:
        callback_progreso(100)

    with zipfile.ZipFile(zip_path, "r") as zf:
        zf.extractall(extraido_dir)

    origen = _encontrar_origen_actualizacion(extraido_dir)
    bat_path = temp_dir / "actualizar_clipslol.bat"

    # Script auxiliar: espera 2s, copia SOLO ClipsLoL\ y motor.exe, relanza y limpia %TEMP%\ClipsLoL_Update\
    bat_contenido = (
        "@echo off\r\n"
        "timeout /t 2 /nobreak >nul\r\n"
        f'if exist "{origen}\\ClipsLoL" (\r\n'
        f'    xcopy "{origen}\\ClipsLoL" "{base_app}\\ClipsLoL\\" /E /I /Y >nul\r\n'
        ")\r\n"
        f'if exist "{origen}\\motor.exe" (\r\n'
        f'    copy /Y "{origen}\\motor.exe" "{base_app}\\motor.exe" >nul\r\n'
        ")\r\n"
        f'if exist "{base_app}\\ClipsLoL\\ClipsLoL.exe" (\r\n'
        f'    start "" "{base_app}\\ClipsLoL\\ClipsLoL.exe"\r\n'
        ")\r\n"
        f'rmdir /S /Q "{update_dir}" >nul 2>&1\r\n'
        'del "%~f0" >nul 2>&1\r\n'
    )
    bat_path.write_text(bat_contenido, encoding="utf-8")

    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if os.name == "nt" else 0
    subprocess.Popen(
        ["cmd.exe", "/c", str(bat_path)],
        creationflags=creationflags,
        close_fds=True,
    )
    return True
