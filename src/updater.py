"""Módulo de verificación, descarga e instalación de actualizaciones vía GitHub Releases."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path
from typing import Callable

APP_VERSION = "4.6.8"
GITHUB_REPO = "dylangig/kira-clips"

# Notas breves y sin tecnicismos que se muestran 1 vez al usuario luego de actualizar.
NOVEDADES_VERSION: dict[str, tuple[str, list[str]]] = {
    "4.6.8": (
        "Creador de miniaturas renovado: 7 plantillas, texto arrastrable y búsqueda bilingüe",
        [
            "7 estilos de portada en 1 clic (Clásica, Bicolor abajo, Globo de diálogo, Ítem héroe, Stats laterales, Momento clave del VOD y Placa dorada FINAL).",
            "Mové el texto arrastrando directo sobre la vista previa, probá la Vista feed de YouTube y abrí Personalizar para elegir colores, modos de eco (espejado, zoom cara, otra skin, rival, neón) y tamaño.",
            "Las 3 versiones dinámicas (A/B/C) ahora heredan tu estilo de arriba, se editan directo en el creador, tienen botón '3 estilos' y buscador de ítems en español, inglés y apodos (bork, dcap, ie...).",
        ],
    ),
    "4.6.7": (
        "yt-dlp integrado en la app (chau error de PATH en Biblioteca y VODs)",
        [
            "Analizar canales en Biblioteca ahora funciona en cualquier PC con Windows sin tener que instalar yt-dlp aparte ni tocar el PATH.",
            "Pegar links de YouTube o Twitch para descargar VODs también usa el módulo yt-dlp integrado dentro de Kira Clips.",
        ],
    ),
    "4.6.6": (
        "Editor de Encuadre renovado, miniaturas dinámicas y nueva Biblioteca",
        [
            "Editor de Encuadre mejorado: arrastre directo sin selector obligatorio, controles en vivo de cámara 9:16, captura OBS guardada y selector de posición para la barra KDA (debajo de cámara, en el corte o pegada abajo del corte).",
            "Miniaturas dinámicas (3 versiones A/B/C) rediseñadas en Videos Largos: vistas 16:9 completas con zoom, regeneración individual, banco de fotos favoritas y sugerencias de IA con el contexto real de la partida.",
            "Biblioteca renovada con 4 pestañas claras (Ganchos, Preguntas de cierre, Miniaturas y Canales de inspiración), vista de portadas referentes y estilo de marca de agua sincronizado en preview y render final.",
        ],
    ),
    "4.6.5": (
        "Habilidades Q/W/E/R en cola sin huecos y timing preciso",
        [
            "Detección mejorada leyendo el interior de cada ícono del HUD (sin desfase en habilidades con duración activa ni falsos positivos por bordes vecinos).",
            "Íconos siempre limpios sin números de cooldown, con aparición inmediata al castear y mayor duración legible en pantalla.",
            "Los badges se muestran en cola compacta pegados en el orden real del combo (sin huecos vacíos entre teclas).",
        ],
    ),
    "4.6.4": (
        "Aviso de actualizaciones en vivo, habilidades por clip y caché más rápido",
        [
            "Aviso de nuevas versiones en tiempo real estilo Discord con botón Actualizar ahora y progreso en vivo desde cualquier pestaña.",
            "Habilidades del HUD (Q/W/E/R) por clip directamente en Galería > Corte (con botón Aplicar / Quitar y soporte en ediciones _vN).",
            "Caché de análisis por clip (Visión, radar de cámara y habilidades) para re-renderizar más rápido y ahorrar cuota de IA.",
        ],
    ),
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
    "4.6.8": {
        "fecha": "26 de diciembre de 2026",
        "nuevas": [
            (
                "7 estilos de miniatura y selector limpio en 1 fila.",
                "Elegí entre Clásica, Bicolor, Globo de diálogo, Ítem héroe, Stats laterales, Momento clave (con frame real del VOD) y Placa dorada FINAL, más botón '3 estilos' para variar A/B/C en un clic.",
            ),
            (
                "Texto arrastrable en la vista previa y Vista feed de YouTube.",
                "Arrastrá el texto donde quieras sobre la preview 16:9, activá Vista feed para comprobar legibilidad real y usá el acordeón Personalizar para colores, tamaño y modos de eco (espejado, zoom cara, otra skin, rival y neón).",
            ),
            (
                "Buscador de ítems bilingüe (español, inglés y apodos).",
                "Encontrá cualquier ítem escribiendo su nombre en español, en inglés o por apodo gamer (bork, dcap, ie, ldr, zhonya, gb...).",
            ),
        ],
        "corregido": [
            (
                "Herencia de estilo y edición por tarjeta en Miniaturas dinámicas (A/B/C).",
                "Las 3 versiones ahora respetan el fondo/eco, volteo, letra y plantilla elegidos arriba, y cada tarjeta se puede editar y guardar de vuelta en el creador.",
            ),
        ],
    },
    "4.6.7": {
        "fecha": "26 de diciembre de 2026",
        "nuevas": [
            (
                "Módulo yt-dlp integrado en Kira Clips.",
                "La app ahora incluye yt-dlp empaquetado internamente para analizar canales en Biblioteca y descargar VODs desde links sin instalaciones externas.",
            ),
        ],
        "corregido": [
            (
                "Corregido el error \"No se encontró 'yt-dlp' en el PATH\" en Biblioteca.",
                "Tanto la extracción de títulos y portadas de canales referentes como la lectura/descarga de URLs usan la librería Python yt_dlp integrada con respaldo CLI.",
            ),
        ],
    },
    "4.6.6": {
        "fecha": "26 de diciembre de 2026",
        "nuevas": [
            (
                "Editor de Encuadre con controles 9:16 y selector de barra KDA.",
                "Ajustá el ancho, alto y difuminado de la cámara en vivo, arrastrá la línea divisoria, guardá tu captura de OBS como referencia y elegí si la barra KDA va debajo de la cámara, en el corte o pegada justo abajo del corte.",
            ),
            (
                "Miniaturas dinámicas A/B/C mejoradas en Videos Largos.",
                "Vistas previas 16:9 sin recortes con zoom en modal, regeneración por tarjeta, banco de reacciones favoritas, duelo VS mejorado y textos sugeridos por IA con KDA e ítems reales.",
            ),
            (
                "Biblioteca rediseñada con pestaña de Miniaturas y portadas referentes.",
                "4 pestañas limpias (Ganchos, Preguntas de cierre, Miniaturas y Canales de inspiración), filtros en vivo y curación en 1 clic.",
            ),
        ],
        "corregido": [
            (
                "Estilo de marca de agua fiel y barra KDA sin caja ni bordes.",
                "El selector de estilo del logo/marca ahora se refleja tanto en la vista previa como en el render final, y la barra KDA se muestra limpia tal como en el juego.",
            ),
            (
                "Scroll completo en Videos Largos y corrección de pantalla gris en Biblioteca.",
                "Todas las tarjetas y controles son accesibles en modo ventana sin cortes ni errores de layout.",
            ),
        ],
    },
    "4.6.5": {
        "fecha": "25 de diciembre de 2026",
        "nuevas": [
            (
                "Habilidades Q/W/E/R en cola compacta sin huecos.",
                "Los badges ahora aparecen pegados uno al lado del otro en el orden real en que casteás el combo (ej. [Q][R][E][W]), centrados y sin solaparse entre combos.",
            ),
            (
                "Timing inmediato y mayor duración legible.",
                "Cada ícono aparece apenas empieza el cast (0.08 s de anticipación) y se mantiene al menos 1.85 s (hasta 2.85 s en combo) con fade suave.",
            ),
        ],
        "corregido": [
            (
                "Sin desfase en habilidades activas ni números de cooldown.",
                "El detector ahora analiza el interior de cada ícono (evitando sangrado de bordes vecinos), detecta al instante habilidades atenuadas como la W de Akali y captura siempre el ícono limpio antes del cooldown.",
            ),
        ],
    },
    "4.6.4": {
        "fecha": "25 de diciembre de 2026",
        "nuevas": [
            (
                "Aviso de actualizaciones en vivo (estilo Discord).",
                "La app detecta nuevas releases mientras está abierta sin reiniciar ni agotar la cuota de GitHub, muestra un banner verde con botón 'Actualizar ahora' y progreso en vivo desde cualquier pestaña.",
            ),
            (
                "Habilidades del HUD (Q/W/E/R) por clip en Galería > Corte.",
                "Ahora podés aplicar o quitar los badges de habilidades sobre un clip puntual directo desde Corte (reemplazando la tarjeta de metadata). También se remapean automáticamente en ediciones _vN.",
            ),
            (
                "Caché de análisis por clip.",
                "Visión IA, radar de cámara y detección de habilidades ahora se cachean en disco para re-renderizar más rápido y ahorrar tokens.",
            ),
        ],
        "corregido": [
            (
                "Suite de tests hermética y textos UTF-8 limpios.",
                "Los tests ya no leen tu config.json ni consumen APIs reales, corren en segundos con -m \"not slow\" y se limpió el encoding en updater.py.",
            ),
        ],
    },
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


def verificar_actualizacion(repo: str | None = None, timeout: int = 8, etag: str | None = None) -> dict:
    """Consulta GitHub Releases y compara la última versión con APP_VERSION.

    Si se pasa ``etag``, envía ``If-None-Match`` y ante HTTP 304 devuelve
    ``{"disponible": False, "sin_cambios": True, ...}`` sin consumir cuota.
    """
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
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "ClipsLoL-Updater",
        }
        if etag:
            headers["If-None-Match"] = str(etag)
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            resp_headers = getattr(resp, "headers", None)
            if resp_headers is not None:
                try:
                    etag_resp = resp_headers.get("ETag") or resp_headers.get("etag")
                except Exception:
                    etag_resp = None
                if etag_resp:
                    resultado["etag"] = str(etag_resp)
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
        if isinstance(exc, urllib.error.HTTPError):
            if exc.code == 304:
                return {
                    "disponible": False,
                    "sin_cambios": True,
                    "version_actual": APP_VERSION,
                    "version_nueva": APP_VERSION,
                    "url_zip": "",
                    "notas": "",
                    "etag": str(etag or ""),
                }
            if exc.code == 404:
                return resultado
        try:
            return _verificar_via_web_redirect(repo_final, timeout, resultado)
        except Exception as fallback_exc:
            resultado["error"] = str(fallback_exc)
    except Exception as exc:
        resultado["error"] = str(exc)
    return resultado


INTERVALO_MONITOR_DEFECTO_S = 90.0


class MonitorActualizaciones:
    """Sondea GitHub Releases en segundo plano usando ETag (304) y avisa al instante."""

    def __init__(
        self,
        on_nueva_version: Callable[[dict], None],
        *,
        repo: str | None = None,
        repo_fn: Callable[[], str | None] | None = None,
        intervalo_s: float = INTERVALO_MONITOR_DEFECTO_S,
        timeout: int = 8,
        verificar_fn: Callable | None = None,
        min_intervalo_s: float = 15.0,
    ):
        self._on_nueva_version = on_nueva_version
        self._repo = repo
        self._repo_fn = repo_fn
        self._intervalo_s = max(float(min_intervalo_s), float(intervalo_s))
        self._timeout = int(timeout)
        self._verificar_fn = verificar_fn or verificar_actualizacion
        self._etag: str = ""
        self._ultima_version_notificada: str = ""
        self._detener_ev = threading.Event()
        self._hilo: threading.Thread | None = None

    def verificar_una_vez(self) -> dict:
        repo_actual = self._repo_fn() if callable(self._repo_fn) else self._repo
        try:
            res = self._verificar_fn(
                repo=repo_actual,
                timeout=self._timeout,
                etag=self._etag or None,
            )
        except TypeError:
            res = self._verificar_fn(repo=repo_actual, timeout=self._timeout)
        if not isinstance(res, dict):
            return {}
        if res.get("etag"):
            self._etag = str(res["etag"])
        if res.get("sin_cambios"):
            return res
        if res.get("disponible"):
            vn = str(res.get("version_nueva") or "").strip()
            if vn and vn != self._ultima_version_notificada:
                self._ultima_version_notificada = vn
                try:
                    self._on_nueva_version(dict(res))
                except Exception:
                    pass
        return res

    def _bucle(self) -> None:
        while not self._detener_ev.is_set():
            try:
                self.verificar_una_vez()
            except Exception:
                pass
            if self._detener_ev.wait(self._intervalo_s):
                break

    def iniciar(self) -> "MonitorActualizaciones":
        if self._hilo is not None and self._hilo.is_alive():
            return self
        self._detener_ev.clear()
        self._hilo = threading.Thread(target=self._bucle, daemon=True, name="MonitorActualizaciones")
        self._hilo.start()
        return self

    def detener(self) -> None:
        self._detener_ev.set()


def _encontrar_origen_actualizacion(carpeta_extraida: Path) -> Path:
    """Busca dinámicamente la carpeta que contiene motor.exe y la subcarpeta ClipsLoL/."""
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
    tiene_motor_raiz = (origen / "motor.exe").is_file()
    tiene_motor_interno = (origen / "ClipsLoL" / "motor.exe").is_file()
    if not ((origen / "ClipsLoL").is_dir() and (tiene_motor_raiz or tiene_motor_interno)):
        raise FileNotFoundError(
            f"El paquete de actualización no contiene 'ClipsLoL/' y 'motor.exe' (origen: {origen})."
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



