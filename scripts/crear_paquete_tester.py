"""Genera un paquete limpio para distribuir Kira Clips (kira_clips.zip)."""

from __future__ import annotations

import copy
import json
import os
import sys
import zipfile
from pathlib import Path
from typing import Any

_SRC_DIR = Path(__file__).resolve().parent.parent / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

EXCLUDED_NAMES = {
    "VODs",
    "VODs_Procesados",
    "Clips_Listos",
    "Clips_Publicados",
    "Cola_Publicacion",
    "Clips_Para_Publicar",
    "log.txt",
    "eventos",
    "Eventos_LoL",
    "build",
    "dist",
    "__pycache__",
    "perfil_tiktok",
    "perfil_youtube",
    "debug_tiktok",
    "debug_youtube",
    "token_youtube.json",
    "token_youtube_largos.json",
    "client_secrets.json",
    "config.backup.json",
    "Videos_Largos",
    "publicador.lock",
    "publicaciones.json",
    "publicaciones.json.bak",
    "radar_runs",
    "radar_camara",
    "cookies",
    ".git",
    ".env",
    "uso_ia.json",
    "marca_agua.png",
    ".pausa_motor.flag",
    "banco_estilo.json",
    "presets_edicion.json",
    "glosario_lol.json",
    "cache_riot",
    "analisis_clips",
    "analytics_cache.json",
    "estadisticas_cache.json",
}

EXCLUDED_SUFFIXES = {
    ".mp4",
    ".mkv",
    ".avi",
    ".wav",
    ".mp3",
    ".srt",
    ".bak",
    ".jsonl",
}

EMPTY_FOLDERS = ("VODs", "Clips_Listos", "Clips_Para_Publicar", "Clips_Publicados", "Eventos_LoL")

PROVIDER_KEYS = (
    "gemini",
    "cloudflare_account",
    "cloudflare_token",
    "cohere",
    "groq",
    "sambanova",
    "nvidia",
    "mistral",
    "openrouter",
)

try:
    import main as _main_mod_cp
    _DEFAULT_LAYOUT_PRESETS_CP = getattr(_main_mod_cp, "DEFAULT_LAYOUT_PRESETS", None)
except Exception:
    _DEFAULT_LAYOUT_PRESETS_CP = None

if not isinstance(_DEFAULT_LAYOUT_PRESETS_CP, dict) or not _DEFAULT_LAYOUT_PRESETS_CP:
    _DEFAULT_LAYOUT_PRESETS_CP = {
        "SoloBoom (Cámara + KDA + Gameplay)": {"mostrar_camara": True, "mostrar_kda": True},
        "Stream Estándar (Cámara + Gameplay)": {"mostrar_camara": True, "mostrar_kda": False},
        "Solo Gameplay + KDA (Sin Cámara)": {"mostrar_camara": False, "mostrar_kda": True},
        "Full Gameplay Vertical (Limpio)": {"mostrar_camara": False, "mostrar_kda": False},
    }

# Normalizar: asegurar coords base en cada preset.
_CAM_BASE = {"x": 2, "y": 795, "w": 471, "h": 277, "ancho": 471, "alto": 277, "width": 471, "height": 277}
_KDA_BASE = {"x": 1535, "y": 4, "w": 372, "h": 22, "ancho": 372, "alto": 22, "width": 372, "height": 22}
for _n, _p in list(_DEFAULT_LAYOUT_PRESETS_CP.items()):
    if not isinstance(_p, dict):
        _DEFAULT_LAYOUT_PRESETS_CP[_n] = {}
        _p = _DEFAULT_LAYOUT_PRESETS_CP[_n]
    _p.setdefault("camara", dict(_CAM_BASE))
    _p.setdefault("kda", dict(_KDA_BASE))
    _p.setdefault("gameplay", {"x": 168, "y": 50, "w": 1728, "h": 972, "ancho": 1728, "alto": 972, "width": 1728, "height": 972})

PLANTILLA_CONFIG: dict[str, Any] = {
    "proveedores": {key: "" for key in PROVIDER_KEYS},
    "score_minimo": 6.5,
    "separacion_minima": 25.0,
    "modo_analisis": "candidatos",
    "vision": True,
    "max_clips_por_vod": 20,
    "carpeta_cola": "Clips_Para_Publicar",
    "intervalo_horas": 4,
    "mover_al_publicar": True,
    "auto_rellenar_cola": True,
    "puntaje_minimo_auto": 0,
    "estilo_copy": "mixto",
    "cta_principal": "",
    "link_principal": "",
    "hashtags_base": ["#LeagueOfLegends", "#LoL", "#LoLLATAM", "#Gaming", "#Shorts"],
    "layout_presets": copy.deepcopy(_DEFAULT_LAYOUT_PRESETS_CP),
    "layout_preset": "Clásico LoL v2 (Gameplay 69%)",
    "preset_encuadre": "Clásico LoL v2 (Gameplay 69%)",
    "preset_pantalla": "Clásico LoL v2 (Gameplay 69%)",
    "mostrar_camara": True,
    "mostrar_kda": False,
    "mostrar_watermark": True,
    "plataforma_watermark": "Twitch",
    "nombre_watermark": "",
    "camara": {"x": 2, "y": 795, "w": 471, "h": 277, "ancho": 471, "alto": 277, "width": 471, "height": 277},
    "kda": {"x": 1535, "y": 4, "w": 372, "h": 22, "ancho": 372, "alto": 22, "width": 372, "height": 22},
    "duracion_min": 15,
    "duracion_max": 27,
    "duracion_tope": 30,
    "pre_roll": 1.5,
    "post_roll": 1.0,
    "max_publicaciones_dia": 2,
    "quemar_gancho_video": True,
    "quemar_cta_cierre": True,
    "modo_margen_manual": False,
    "ab_layout": "off",
}

LEEME_TXT = (
    "Kira Clips — Guía rápida\n"
    "\n"
    "1) Abrí ClipsLoL\\ClipsLoL.exe e ingresá a Configuración → Proveedores de IA.\n"
    "2) Obtené gratis tu clave de Google Gemini (https://aistudio.google.com/apikey) — con una sola alcanza.\n"
    "   Opcionalmente podés sumar Groq gratis (https://console.groq.com/keys) o Cohere (https://dashboard.cohere.com/api-keys).\n"
    "3) Si jugás LoL, activá \"Iniciar Logger\" dentro de la app antes de empezar tu partida.\n"
    "4) Elegí tu VOD o pegá un link de Twitch y tocá \"Recortar clips\".\n"
)


def _es_nombre_excluido(nombre: str) -> bool:
    return nombre in EXCLUDED_NAMES


def _es_suffix_excluido(path: Path) -> bool:
    return path.suffix.lower() in EXCLUDED_SUFFIXES


def _ruta_excluida(rel: Path) -> bool:
    # Manejo especial para la carpeta logs/: solo se permite historial_ganchos.json.
    if rel.parts and rel.parts[0].lower() == "logs":
        return rel.as_posix().lower() != "logs/historial_ganchos.json"
    for part in rel.parts:
        if part in EXCLUDED_NAMES:
            return True
    if _es_suffix_excluido(rel):
        return True
    return False


def _clave_sensible(clave: Any) -> bool:
    k = str(clave).lower()
    if k in {"link_principal", "cta_principal"}:
        return True
    tokens = (
        "api",
        "key",
        "token",
        "secret",
        "password",
        "passwd",
        "credential",
        "openai",
        "gemini",
        "cohere",
        "groq",
        "sambanova",
        "nvidia",
        "mistral",
        "openrouter",
        "cloudflare",
        "email",
        "correo",
        "twitch",
        "canal",
        "youtube",
    )
    return any(token in k for token in tokens)


def _valor_privado(valor: str) -> bool:
    s = valor.strip()
    if not s:
        return False
    # Correo electronico.
    if "@" in s and "." in s.split("@")[-1]:
        return True
    # Ruta local de Windows/Unix.
    if "\\" in s:
        return True
    if s.startswith("/"):
        return True
    if len(s) >= 2 and s[1] == ":" and s[0].isalpha():
        return True
    # URLs personales conocidas o cualquier URL si la clave ya es sensible.
    low = s.lower()
    if "twitch.tv" in low or "youtube.com" in low or "youtu.be" in low:
        return True
    return False


def _sanitizar_valor(clave: Any, valor: Any) -> Any:
    if isinstance(valor, dict):
        k = str(clave).lower() if clave is not None else ""
        if k == "proveedores":
            return {str(kk): "" for kk in valor.keys()}
        return {kk: _sanitizar_valor(kk, vv) for kk, vv in valor.items()}
    if isinstance(valor, list):
        return [_sanitizar_valor(None, item) for item in valor]
    if isinstance(valor, str):
        if _clave_sensible(clave) or _valor_privado(valor):
            return ""
        return valor
    return valor


def _sanitizar_config(app_dir: Path) -> dict[str, Any]:
    src = app_dir / "config.json"
    data: Any = None
    if src.exists():
        try:
            data = json.loads(src.read_text(encoding="utf-8"))
        except (OSError, ValueError, json.JSONDecodeError):
            data = None
    if not isinstance(data, dict):
        data = {k: (v if not isinstance(v, dict) else dict(v)) for k, v in PLANTILLA_CONFIG.items()}

    sanitized = _sanitizar_valor(None, data)
    if not isinstance(sanitized, dict):
        sanitized = dict(PLANTILLA_CONFIG)

    # Asegurar estructura minima de proveedores.
    if not isinstance(sanitized.get("proveedores"), dict):
        sanitized["proveedores"] = {key: "" for key in PROVIDER_KEYS}
    else:
        sanitized["proveedores"] = {str(k): "" for k in sanitized["proveedores"].keys()}

    # Valores neutros obligatorios.
    sanitized["intervalo_horas"] = 4
    sanitized["mover_al_publicar"] = True
    sanitized["auto_rellenar_cola"] = True
    sanitized["puntaje_minimo_auto"] = 0
    sanitized["cta_principal"] = ""
    sanitized["link_principal"] = ""
    # Marca de agua: valores neutros del tester.
    sanitized["mostrar_watermark"] = True
    sanitized["plataforma_watermark"] = "Twitch"
    sanitized["nombre_watermark"] = ""
    # Credenciales e identificadores personales explicitos siempre vacios.
    for _cred_key in ("gemini_api_key", "openai_api_key",
                      "twitch_url", "canal_twitch", "canal_youtube"):
        sanitized[_cred_key] = ""

    # Parametros validados de rendimiento y retencion.
    sanitized["duracion_min"] = 15
    sanitized["duracion_max"] = 27
    sanitized["duracion_tope"] = 30
    sanitized["pre_roll"] = 1.5
    sanitized["post_roll"] = 1.0
    sanitized.pop("top_n_clips", None)
    sanitized["score_minimo"] = 6.5
    sanitized["max_publicaciones_dia"] = 2
    sanitized["quemar_gancho_video"] = True
    sanitized["quemar_cta_cierre"] = True
    sanitized["modo_margen_manual"] = False
    sanitized["ab_layout"] = "off"
    # Preset por defecto para testers.
    sanitized["layout_preset"] = "Clásico LoL v2 (Gameplay 69%)"
    sanitized["preset_encuadre"] = "Clásico LoL v2 (Gameplay 69%)"
    sanitized["preset_pantalla"] = "Clásico LoL v2 (Gameplay 69%)"

    # Si faltan claves habituales, completar desde plantilla sin sobrescribir.
    for key, default_value in PLANTILLA_CONFIG.items():
        if key not in sanitized:
            sanitized[key] = default_value if not isinstance(default_value, dict) else dict(default_value)

    return sanitized


def _agregar_directorio_zip(zf: zipfile.ZipFile, arcname: str) -> None:
    name = arcname if arcname.endswith("/") else arcname + "/"
    if name not in zf.namelist():
        zf.writestr(name, "")


def construir_paquete_tester(app_dir, salida_zip) -> Path:
    """Construye ``kira_clips.zip`` limpio a partir de ``app_dir``."""
    app_dir = Path(app_dir)
    salida_zip = Path(salida_zip)
    salida_zip.parent.mkdir(parents=True, exist_ok=True)

    # Evitar incluir un zip previo si estuviera dentro de app_dir.
    if salida_zip.exists():
        try:
            salida_zip.unlink()
        except OSError:
            pass

    with zipfile.ZipFile(salida_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=1) as zf:
        # (a) Carpeta completa ClipsLoL/.
        clipslol_dir = app_dir / "ClipsLoL"
        if clipslol_dir.is_dir():
            _agregar_directorio_zip(zf, "ClipsLoL")
            for root, dirs, files in os.walk(clipslol_dir):
                dirs[:] = sorted(d for d in dirs if d not in EXCLUDED_NAMES)
                rel_root = Path(root).relative_to(clipslol_dir)
                arc_root = "ClipsLoL" if str(rel_root) == "." else "ClipsLoL/" + rel_root.as_posix()
                for directory in dirs:
                    _agregar_directorio_zip(zf, f"{arc_root}/{directory}")
                for filename in sorted(files):
                    src = Path(root) / filename
                    rel = src.relative_to(app_dir)
                    if _ruta_excluida(rel):
                        continue
                    arcname = "ClipsLoL/" + (Path(filename).as_posix() if str(rel_root) == "." else (rel_root / filename).as_posix())
                    zf.write(src, arcname)

        # (b) Ejecutables y recursos en la raiz del zip.
        # Si ClipsLoL/motor.exe ya existe (build unificado compartiendo _internal/) y App/motor.exe es un
        # onefile legado (>20 MB) o falta, copiar el ejecutable liviano ClipsLoL/motor.exe como motor.exe
        # en raíz para mantener 100% compatibilidad con updaters v4.3.x ahorrando ~225 MB en el ZIP.
        motor_interno = clipslol_dir / "motor.exe"
        motor_raiz = app_dir / "motor.exe"
        usar_motor_liviano_raiz = (
            motor_interno.is_file()
            and (not motor_raiz.is_file() or motor_raiz.stat().st_size > 20 * 1024 * 1024)
        )
        if usar_motor_liviano_raiz:
            zf.write(motor_interno, "motor.exe")
        nombres_raiz = ("logger.exe", "ffmpeg.exe", "ffprobe.exe", "icono.ico",
                        "wm_render_Kick.png", "wm_render_Twitch.png", "wm_render_YouTube.png")
        if not usar_motor_liviano_raiz:
            nombres_raiz = ("motor.exe",) + nombres_raiz
        for nombre in nombres_raiz:
            src = app_dir / nombre
            if src.is_file() and not _ruta_excluida(Path(nombre)):
                zf.write(src, nombre)

        # (c) Carpetas vacias.
        for carpeta in EMPTY_FOLDERS:
            _agregar_directorio_zip(zf, carpeta)

        # (d) logs/ con unicamente historial_ganchos.json = [].
        _agregar_directorio_zip(zf, "logs")
        zf.writestr("logs/historial_ganchos.json", "[]")

        # (e) config.json sanitizado (raiz y dentro de ClipsLoL/).
        config_sanitizado = _sanitizar_config(app_dir)
        config_json = json.dumps(config_sanitizado, ensure_ascii=False, indent=2) + "\n"
        zf.writestr("config.json", config_json)
        zf.writestr("ClipsLoL/config.json", config_json)

        # (f) LEEME.txt.
        zf.writestr("LEEME.txt", LEEME_TXT)

    return salida_zip


def main() -> None:
    proyecto = Path(__file__).resolve().parent.parent.parent
    app_dir = proyecto / "App"
    salida = proyecto / "kira_clips.zip"
    resultado = construir_paquete_tester(app_dir, salida)
    vad_asset = "ClipsLoL/_internal/faster_whisper/assets/silero_vad_v6.onnx"
    with zipfile.ZipFile(resultado, "r") as zf:
        nombres = zf.namelist()
        if vad_asset not in nombres:
            raise RuntimeError(f"Falta el asset requerido en el paquete tester: {vad_asset}")
        if not any(n.startswith("ClipsLoL/_internal/psutil/") for n in nombres):
            print("⚠️ Aviso: psutil no se encontró en ClipsLoL/_internal/psutil/ (recompilá ClipsLoL.spec con psutil instalado).")
    print(f"Paquete creado: {resultado}")


if __name__ == "__main__":
    main()
