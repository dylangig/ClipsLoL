"""Módulo de verificación, descarga e instalación de actualizaciones vía GitHub Releases."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path
from typing import Callable

APP_VERSION = "4.6.3"
GITHUB_REPO = "dylangig/kira-clips"

# Notas breves y sin tecnicismos que se muestran 1 vez al usuario luego de actualizar.
NOVEDADES_VERSION: dict[str, tuple[str, list[str]]] = {
    "4.6.3": (
        "Cambio de fuentes y estilos directo en Galería > Subtítulos",
        [
            "Ahora podés cambiar la fuente, el estilo visual y el color de acento directamente en Galería > Subtítulos para probar cómo queda sobre tu clip real.",
            "Al volver a aplicar subtítulos con otra fuente, la app usa el respaldo limpio (.orig.mp4) para no encimar subtítulos anteriores.",
            "Botón 'Usar como default' para guardar tu combinación favorita para futuros clips y ganchos en un clic.",
        ],
    ),
    "4.6.2": (
        "Mejor primer uso, chequeo previo y novedades renovadas",
        [
            "Chequeo previo en Procesar: avisa con botón directo si falta API key o modelo de voz, y deshabilita Recortar clips sin VOD.",
            "Guía clara de API keys en Configuración (Gemini recomendada + links gratis) y defaults calibrados (score 6.5 y margen manual apagado).",
            "Galería pulida: 5 pestañas en 1 fila, subtítulos automáticos al elegir clip, Zoom y Montaje abiertos de una y cero botones cortados.",
            "Nuevo panel de Novedades en español al tocar la versión y paquete oficial renombrado a kira_clips.zip.",
        ],
    ),
    "4.6.1": (
        "Configuración más limpia, miniaturas reales y mejor soporte para pantallas chicas",
        [
            "Configuración renovada con 5 pestañas arriba (chau doble barra lateral): mucho más espacio y sección propia para Textos y fuentes.",
            "Miniaturas reales automáticas en la lista de Galería para todos tus clips.",
            "Arreglados botones y textos que se cortaban en ventanas medianas o pantallas chicas (Galería, Procesar, Publicador y Encuadre).",
            "Interfaz más prolija y consistente en Biblioteca, Videos Largos y Estadísticas.",
        ],
    ),
    "4.6.0": (
        "Bienvenida a Kira Clips — Rediseño completo y mejoras visuales",
        [
            "Nueva identidad Kira Clips con diseño Deep Indigo, barra lateral izquierda más cómoda y logo propio en Windows.",
            "Miniaturas reales en la lista de Galería y entrada/salida suave en los ganchos y carteles finales.",
            "5 fuentes nuevas + carga de fuentes propias, modo sin fondo sobre el juego con halo legible y vista previa en vivo.",
            "Palabras clave resaltadas en subtítulos, ritmo rápido (2–3 palabras), barra de progreso opcional y micro-zoom 1.15x.",
            "Soporte para League of Legends, Valorant (con Agentes y Killfeed) y TFT, más asistente inicial de 3 pasos para empezar fácil.",
        ],
    ),
}


# Notas estructuradas estilo patch notes (se muestran en el modal "Novedades" en español).
NOTAS_VERSION: dict[str, dict] = {
    "4.6.3": {
        "fecha": "25 de diciembre de 2026",
        "nuevas": [
            (
                "Cambiar fuentes desde Galería > Subtítulos.",
                "Elegí la fuente (incluidas o tu .ttf/.otf), el estilo visual y el color de acento directo junto al reproductor para ver cómo queda en tu clip real.",
            ),
            (
                "Guardar como predeterminado en un clic.",
                "Usá el botón 'Usar como default' para conservar la fuente y estilo que te gustaron en futuros clips y ganchos.",
            ),
        ],
        "corregido": [
            (
                "Probar varias fuentes sin encimar subtítulos.",
                "Al volver a aplicar subtítulos sobre un clip, Kira Clips parte siempre del respaldo limpio (.orig.mp4) para que nunca se superpongan textos viejos.",
            ),
        ],
    },
    "4.6.2": {
        "fecha": "25 de diciembre de 2026",
        "nuevas": [
            (
                "Chequeo antes de recortar.",
                "Si falta tu API key o el modelo de voz, la app te avisa con un botón directo para resolverlo y deshabilita Recortar clips sin VOD.",
            ),
            (
                "Guía simple de API keys.",
                "Con una sola key gratis de Gemini alcanza; sumamos links directos para obtener Gemini y Groq en Configuración > Proveedores de IA.",
            ),
            (
                "Subtítulos automáticos en Galería.",
                "Al elegir un clip se cargan solos sus subtítulos sin tener que buscar el archivo .srt a mano.",
            ),
            (
                "Zoom y Montaje abiertos de una.",
                "Las pestañas de edición muestran sus controles directamente y las 5 pestañas entran en una sola fila.",
            ),
            (
                "Nuevo panel de Novedades.",
                "Tocá el número de versión en la barra lateral cuando quieras revisar qué cambió en cada actualización.",
            ),
        ],
        "corregido": [
            (
                "Valores por defecto calibrados.",
                "La exigencia inicial ahora arranca en 6.5/10 (en vez de 8.0) y Modo margen manual viene apagado por defecto, atenuando gancho y CTA si se prende.",
            ),
            (
                "Textos y botones sin cortes.",
                "Se arreglaron el botón cortado en Gancho, el panel de Zoom, los rótulos en Miniaturas y Parámetros, los selectores angostos y la barra de progreso.",
            ),
            (
                "Indicador del logger en gris.",
                "Cuando está detenido ya no aparece en rojo para no confundirse con un error.",
            ),
        ],
    },
    "4.6.1": {
        "fecha": "25 de diciembre de 2026",
        "nuevas": [
            (
                "Chequeo antes de recortar.",
                "Si falta tu API key o el modelo de Whisper, la app te avisa con un botón directo para resolverlo.",
            ),
            (
                "Guía simple de API keys.",
                "Con una sola key gratis de Gemini alcanza; sumamos links directos para obtener Gemini y Groq en Configuración > Proveedores de IA.",
            ),
            (
                "Subtítulos automáticos en Galería.",
                "Al elegir un clip se cargan solos sus subtítulos sin tener que buscar el archivo .srt a mano.",
            ),
            (
                "Zoom y Montaje abiertos de una.",
                "Las pestañas de edición muestran sus controles directamente y las 5 pestañas entran en una sola fila.",
            ),
        ],
        "corregido": [
            (
                "Sin opciones contradictorias.",
                "Modo margen manual ahora viene apagado por defecto y desactiva gancho y CTA automáticamente si lo prendés.",
            ),
            (
                "Textos y botones sin cortes.",
                "Se arreglaron el botón cortado en Gancho, los rótulos en Miniaturas y Parámetros, los selectores angostos y la barra de progreso.",
            ),
            (
                "Indicador del logger en gris.",
                "Cuando está detenido ya no aparece en rojo para no confundirse con un error.",
            ),
        ],
    },
    "4.6.0": {
        "fecha": "23 de diciembre de 2026",
        "nuevas": [
            (
                "Nueva identidad Kira Clips.",
                "Diseño Deep Indigo con barra lateral más cómoda y logo propio en Windows.",
            ),
            (
                "Textos y fuentes personalizables.",
                "5 fuentes nuevas, carga de fuentes propias, modo sin fondo sobre el juego y vista previa en vivo.",
            ),
            (
                "Soporte multi-juego.",
                "League of Legends, Valorant (con Agentes y Killfeed), TFT y perfil genérico desde el selector superior.",
            ),
        ],
        "corregido": [
            (
                "Miniaturas reales en Galería.",
                "Cada clip muestra su vista previa automática y transiciones suaves en ganchos y cierres.",
            ),
        ],
    },
}


def obtener_novedades_version(version: str | None = None) -> tuple[str, list[str]]:
    """Devuelve (subtitulo, lista_de_bullets) en lenguaje claro para la versión indicada."""
    v = str(version or APP_VERSION).strip().lstrip("vV")
    if v in NOVEDADES_VERSION:
        return NOVEDADES_VERSION[v]
    if NOVEDADES_VERSION:
        ultimo_k = list(NOVEDADES_VERSION.keys())[-1]
        return NOVEDADES_VERSION[ultimo_k]
    return ("Mejoras generales y correcciones", ["Mejoras de estabilidad y rendimiento en toda la app."])


def obtener_notas_patch(version: str | None = None) -> dict:
    """Devuelve notas estructuradas (fecha, nuevas, corregido) para el modal Novedades."""
    v = str(version or APP_VERSION).strip().lstrip("vV")
    if v in NOTAS_VERSION:
        datos = NOTAS_VERSION[v]
        return {
            "version": v,
            "fecha": str(datos.get("fecha") or ""),
            "nuevas": list(datos.get("nuevas") or []),
            "corregido": list(datos.get("corregido") or []),
            "url_releases": f"https://github.com/{GITHUB_REPO}/releases",
        }
    sub, bullets = obtener_novedades_version(v)
    return {
        "version": v or APP_VERSION,
        "fecha": sub,
        "nuevas": [("", str(b)) for b in bullets],
        "corregido": [],
        "url_releases": f"https://github.com/{GITHUB_REPO}/releases",
    }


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
    """Fallback sin API: sigue la redirecciÃ³n de /releases/latest en github.com."""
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

    tag = urllib.parse.unquote(m.group(1)).strip()
    version_nueva = tag.lstrip("vV") or APP_VERSION
    url_zip = f"https://github.com/{repo_final}/releases/download/{tag}/kira_clips.zip"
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
    """Consulta GitHub Releases y compara la Ãºltima versiÃ³n con APP_VERSION."""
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
                if "kiraclips" in nombre or "kira-clips" in nombre or "clipslol" in nombre:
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
    """Busca dinÃ¡micamente la carpeta que contiene motor.exe y la subcarpeta ClipsLoL/."""
    cola: list[Path] = [carpeta_extraida]
    visitados: list[Path] = []
    while cola:
        actual = cola.pop(0)
        visitados.append(actual)
        if (actual / "ClipsLoL").is_dir() and (
            (actual / "motor.exe").is_file()
            or ((actual / "ClipsLoL" / "ClipsLoL.exe").is_file() and (actual / "ClipsLoL" / "motor.exe").is_file())
        ):
            return actual
        try:
            subdirs = sorted(
                (p for p in actual.iterdir() if p.is_dir() and p.name != "__MACOSX"),
                key=lambda p: p.name.lower(),
            )
            cola.extend(subdirs)
        except OSError:
            pass

    for actual in visitados:
        if (actual / "ClipsLoL" / "ClipsLoL.exe").is_file() or (actual / "motor.exe").is_file():
            return actual
    for actual in visitados:
        if (actual / "ClipsLoL").is_dir():
            return actual
    return carpeta_extraida


def descargar_e_instalar_actualizacion(
    url_zip: str,
    ruta_base_app: str | Path,
    callback_progreso: Callable[[int], None] | None = None,
) -> bool:
    """Descarga el .zip en %TEMP%\\ClipsLoL_Update\\, lo descomprime y lanza actualizar_clipslol.bat."""
    if not url_zip:
        raise ValueError("URL del paquete .zip vacÃ­a.")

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
    tiene_motor_raiz = (origen / "motor.exe").is_file()
    tiene_motor_interno = (origen / "ClipsLoL" / "motor.exe").is_file()
    if not ((origen / "ClipsLoL").is_dir() and (tiene_motor_raiz or tiene_motor_interno)):
        raise FileNotFoundError(
            f"El paquete de actualizaciÃ³n no contiene 'ClipsLoL/' y 'motor.exe' (origen: {origen})."
        )

    origen_str = str(origen.resolve()).rstrip("\\/")
    destino_str = str(base_app).rstrip("\\/")
    update_dir_str = str(update_dir.resolve()).rstrip("\\/")
    bat_path = temp_dir / "actualizar_clipslol.bat"

    bat_contenido = (
        "@echo off\r\n"
        "chcp 65001 >nul\r\n"
        f'set "ORIGEN={origen_str}"\r\n'
        f'set "DESTINO={destino_str}"\r\n'
        'cd /d "%TEMP%" >nul 2>&1\r\n'
        "echo ============================================================\r\n"
        "echo   Actualizando ClipsLoL - NO cierres esta ventana...\r\n"
        "echo   Esto puede tardar entre 20 y 60 segundos.\r\n"
        "echo ============================================================\r\n"
        "echo [1/3] Cerrando ClipsLoL en segundo plano...\r\n"
        "taskkill /F /IM ClipsLoL.exe /T >nul 2>&1\r\n"
        "taskkill /F /IM motor.exe /T >nul 2>&1\r\n"
        "taskkill /F /IM flet.exe /T >nul 2>&1\r\n"
        "taskkill /F /IM logger.exe /T >nul 2>&1\r\n"
        "timeout /t 3 /nobreak >nul\r\n"
        "echo [2/3] Reemplazando archivos de ClipsLoL (espera a que termine)...\r\n"
        'robocopy "%ORIGEN%\\ClipsLoL" "%DESTINO%\\ClipsLoL" /MIR /R:5 /W:1 /LOG:"%TEMP%\\clipslol_update.log"\r\n'
        "if errorlevel 8 goto :error\r\n"
        "echo [3/3] Actualizando motor.exe e iniciando ClipsLoL...\r\n"
        + (
            'copy /Y "%ORIGEN%\\motor.exe" "%DESTINO%\\motor.exe" >>"%TEMP%\\clipslol_update.log" 2>&1\r\n'
            "if errorlevel 1 goto :error\r\n"
            if tiene_motor_raiz
            else ""
        )
        + 'if exist "%DESTINO%\\ClipsLoL\\ClipsLoL.exe" (\r\n'
        '    cd /d "%DESTINO%" >nul 2>&1\r\n'
        '    start "" "%DESTINO%\\ClipsLoL\\ClipsLoL.exe"\r\n'
        ")\r\n"
        f'rmdir /S /Q "{update_dir_str}" >nul 2>&1\r\n'
        'del "%~f0" >nul 2>&1\r\n'
        "exit /b 0\r\n"
        "\r\n"
        ":error\r\n"
        "echo.\r\n"
        "echo [ERROR] Fallo el reemplazo de archivos durante la actualizacion de ClipsLoL.\r\n"
        'echo Revisa el registro de errores en "%TEMP%\\clipslol_update.log"\r\n'
        "pause\r\n"
        "exit /b 1\r\n"
    )
    bat_path.write_text(bat_contenido, encoding="utf-8", newline="")

    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if os.name == "nt" else 0
    subprocess.Popen(
        ["cmd.exe", "/c", "start", "Actualizando ClipsLoL", "cmd.exe", "/c", str(bat_path)],
        cwd=str(temp_dir),
        creationflags=creationflags,
        close_fds=True,
    )
    return True



