import os
import sys
import re
import json
import time
import base64
import threading
import subprocess
import urllib.request
import urllib.error
from collections import deque
from datetime import datetime
from pathlib import Path

from config_utils import *
try:
    import banco_estilo
except Exception:
    banco_estilo = None
from config_utils import (
    BASE_DIR,
    CACHE_DIR,
    FFMPEG_PATH,
    SUBPROCESS_CREATIONFLAGS,
    _LLM_BLOQUEOS,
    _cargar_config_seguro,
    _leer_clave_proveedor,
)

_USO_PATH = BASE_DIR / "uso_ia.json"
_USO: dict | None = None
_VENTANAS: dict[str, deque] = {}
_AVISOS: set[str] = set()
_IMGS_APRENDIDO: dict[tuple, int] = {}
IMG_TOKENS_EST = int(os.environ.get("IMG_TOKENS_EST", "1600"))


def _lista_env(nombre: str, defecto: str) -> list[str]:
    return [m.strip() for m in os.environ.get(nombre, defecto).split(",") if m.strip()]


def _construir_catalogo_ia() -> dict:
    """Catálogo de proveedores. Los límites son ORIENTATIVOS (planes gratuitos): verificalos en cada consola.
    rpm/tpm = por minuto | rpd/tpd = por día | max_out = tope de tokens de salida por llamada |
    max_imgs = imágenes por llamada | compartida = el cupo vale para todos los modelos del proveedor.
    0 = sin límite. Se pueden pisar con variables de entorno: LIMITE_<PROVEEDOR>_<CAMPO> (ej. LIMITE_GROQ_TPD=100000)."""
    cf_account = _leer_clave_proveedor("cloudflare_account", "CLOUDFLARE_ACCOUNT_ID")
    cf_token = _leer_clave_proveedor("cloudflare_token", "CLOUDFLARE_API_TOKEN")
    gemini_key = _leer_clave_proveedor("gemini", "GEMINI_API_KEY") or GEMINI_API_KEY
    cohere_key = _leer_clave_proveedor("cohere", "COHERE_KEY_1", "COHERE_API_KEY") or (COHERE_KEYS[0] if COHERE_KEYS else "")
    return {
        "mistral": {
            "name": "mistral",
            "base_url": "https://api.mistral.ai/v1",
            "key": os.environ.get("MISTRAL_API_KEY", ""),
            "models": _lista_env("MISTRAL_MODELS", "mistral-small-latest"),
            "vision_models": _lista_env("MISTRAL_VISION_MODELS", "mistral-small-latest,pixtral-12b-latest"),
            "limits": {"rpm": 50, "tpm": 300000, "max_out": 4000, "max_imgs": 8},
        },
        "groq": {
            "name": "groq",
            "base_url": "https://api.groq.com/openai/v1",
            "key": os.environ.get("GROQ_API_KEY", ""),
            "models": _lista_env("GROQ_MODELS", "openai/gpt-oss-120b,qwen/qwen3.8-27b,openai/gpt-oss-20b"),
            "vision_models": _lista_env("GROQ_VISION_MODELS", "meta-llama/llama-4-scout-17b-16e-instruct"),
            # El plan gratis de Groq cuenta tokens por minuto y por día (≈8K TPM / 200K TPD en gpt-oss).
            "limits": {"rpm": 28, "tpm": 7000, "tpd": 190000, "rpd": 950, "max_out": 2500, "max_imgs": 4},
            "limits_modelo": {
                "meta-llama/llama-4-scout-17b-16e-instruct": {"tpm": 25000, "tpd": 0, "max_out": 3000},
            },
        },
        "nvidia": {
            "name": "nvidia",
            "base_url": "https://integrate.api.nvidia.com/v1",
            "key": os.environ.get("NVIDIA_API_KEY", ""),
            "models": _lista_env("NVIDIA_MODELS", "meta/llama-3.3-70b-instruct,openai/gpt-oss-120b"),
            "vision_models": _lista_env("NVIDIA_VISION_MODELS",
                                        "meta/llama-3.2-90b-vision-instruct,nvidia/nemotron-nano-12b-v2-vl"),
            "limits": {"rpm": 36, "max_out": 4000, "max_imgs": 1},
        },
        "openrouter": {
            "name": "openrouter",
            "base_url": "https://openrouter.ai/api/v1",
            "key": os.environ.get("OPENROUTER_API_KEY", ""),
            # Los modelos ":free" se retiraron de OpenRouter. Queda desactivado salvo que cargues saldo y definas
            # los modelos en el .env (ej. OPENROUTER_MODELS=openai/gpt-oss-120b).
            "models": _lista_env("OPENROUTER_MODELS", ""),
            "vision_models": _lista_env("OPENROUTER_VISION_MODELS", ""),
            "headers": {"HTTP-Referer": "http://localhost", "X-Title": "LoL Clip Automator"},
            # ~50 pedidos/día en modelos :free (1000/día con una recarga única de $10). Cupo compartido.
            "limits": {"rpm": 18, "rpd": 45, "compartida": 1, "max_out": 4000, "max_imgs": 4},
        },
        "cloudflare": {
            "name": "cloudflare",
            "base_url": f"https://api.cloudflare.com/client/v4/accounts/{cf_account}/ai/v1",
            # Hace falta el Account ID y un API Token con permiso de Workers AI.
            "key": (cf_token if cf_account else ""),
            "models": _lista_env("CLOUDFLARE_MODELS",
                                 "@cf/meta/llama-4-scout-17b-16e-instruct,@cf/openai/gpt-oss-120b,"
                                 "@cf/meta/llama-3.3-70b-instruct-fp8-fast"),
            # Llama 3.2 11B Vision también sirve, pero exige aceptar su licencia una vez (ver .env.example).
            "vision_models": _lista_env("CLOUDFLARE_VISION_MODELS", "@cf/meta/llama-4-scout-17b-16e-instruct"),
            # El plan gratis da 10.000 "neuronas" por día (compartidas entre todos los modelos; se reinician 00:00 UTC).
            # El script no mide neuronas sino tokens: el tope de abajo es una aproximación conservadora.
            "limits": {"rpm": 40, "tpd": 180000, "compartida": 1, "max_out": 3000, "max_imgs": 4},
        },
        "sambanova": {
            "name": "sambanova",
            "base_url": "https://api.sambanova.ai/v1",
            "key": os.environ.get("SAMBANOVA_API_KEY", ""),
            "models": _lista_env("SAMBANOVA_MODELS", "gpt-oss-120b"),
            "vision_models": _lista_env("SAMBANOVA_VISION_MODELS", "gemma-4-31B-it"),
            # Plan gratis: ~20 pedidos/min, 20/día y 200K tokens/día por modelo.
            "limits": {"rpm": 18, "rpd": 18, "tpd": 190000, "max_out": 3000, "max_imgs": 1},
        },
        "local": {
            "name": "local",
            # Cualquier servidor local compatible con OpenAI (Ollama, llama.cpp server, LM Studio). Sin cupos ni keys.
            "base_url": os.environ.get("LOCAL_BASE_URL", "http://127.0.0.1:11434/v1"),
            "key": "local" if (os.environ.get("LOCAL_MODEL") or os.environ.get("LOCAL_VISION_MODEL")) else "",
            "models": _lista_env("LOCAL_MODEL", ""),
            "vision_models": _lista_env("LOCAL_VISION_MODEL", ""),
            "limits": {"max_out": 3000, "max_imgs": 1},
        },
        "gemini": {
            "name": "gemini",
            "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
            "key": gemini_key,
            "models": GEMINI_MODELS,
            "vision_models": GEMINI_MODELS,
            # El plan gratis de Gemini permite pocos pedidos por día en modelos pro; Flash soporta cupo mayor.
            "limits": {"rpm": 10, "rpd": 18, "tpm": 200000, "max_out": max(LLM_MAX_TOKENS, 2048), "max_imgs": 16},
            "limits_modelo": {
                "gemini-3.8-flash": {"rpm": 15, "rpd": 250, "max_out": max(LLM_MAX_TOKENS, 8192)},
                "gemini-3.6-flash": {"rpm": 15, "rpd": 250, "max_out": max(LLM_MAX_TOKENS, 8192)},
                "gemini-3.5-flash-lite": {"rpm": 15, "rpd": 500, "max_out": max(LLM_MAX_TOKENS, 8192)},
                "gemini-flash-latest": {"rpm": 15, "rpd": 250, "max_out": max(LLM_MAX_TOKENS, 8192)},
            },
        },
        "cohere": {
            "name": "cohere",
            "base_url": None,
            "key": cohere_key,
            "models": [COHERE_MODEL],
            "vision_models": [],
            "limits": {},
        },
    }


def _construir_proveedores_llm() -> tuple[list[dict], list[dict]]:
    catalogo = _construir_catalogo_ia()

    def armar(orden: str, campo: str, incluir_cohere: bool) -> list[dict]:
        resultado = []
        for n in [x.strip().lower() for x in orden.split(",") if x.strip()]:
            p = catalogo.get(n)
            if not p or not p.get(campo):
                continue
            key_actual = p["key"]
            if not key_actual and n not in ("local", "cloudflare"):
                key_actual = _leer_clave_proveedor(n, f"{n.upper()}_API_KEY")
            if not key_actual:
                continue
            if n == "cohere" and not incluir_cohere:
                continue
            q = dict(p)
            q["key"] = key_actual
            q["models"] = list(p[campo])
            resultado.append(q)
        return resultado

    return armar(LLM_ORDEN, "models", True), armar(VISION_ORDEN, "vision_models", False)


LLM_PROVIDERS, VISION_PROVIDERS = _construir_proveedores_llm()


# ------------------------------------------------------------------ cupos, pacing y bloqueos
_CUOTA_DIARIA_MARCADORES = (
    "perday",
    "per_day",
    "requestsperday",
    "tokensperday",
    "daily limit",
    "daily quota",
    "quota exceeded for metric",
)


def extraer_quota_ids_error(cuerpo: str) -> list[str]:
    """Extrae los quotaId (o quotaMetric) desde las violaciones JSON de un error 429 (ej. Gemini)."""
    if not cuerpo or not isinstance(cuerpo, str):
        return []
    try:
        datos = json.loads(cuerpo)
    except (ValueError, TypeError):
        return []

    encontrados: list[str] = []

    def _recorrer(obj):
        if isinstance(obj, dict):
            viols = obj.get("violations")
            if isinstance(viols, list):
                for v in viols:
                    if isinstance(v, dict):
                        qid = str(v.get("quotaId") or v.get("quotaMetric") or "").strip()
                        if qid and qid not in encontrados:
                            encontrados.append(qid)
            for v in obj.values():
                if isinstance(v, (dict, list)):
                    _recorrer(v)
        elif isinstance(obj, list):
            for it in obj:
                if isinstance(it, (dict, list)):
                    _recorrer(it)

    _recorrer(datos)
    return encontrados


def analizar_cuota_429(cuerpo: str) -> tuple[bool, str]:
    """Determina si un 429 corresponde a cuota diaria y devuelve (es_diario, quota_id).

    Si el cuerpo JSON trae ``violations`` con ``quotaId``, decide EXCLUSIVAMENTE por esos
    ``quotaId`` violados (evitando falsos positivos cuando texto secundario menciona 'PerDay').
    """
    quota_ids = extraer_quota_ids_error(cuerpo)
    if quota_ids:
        for qid in quota_ids:
            ql = qid.lower()
            if "perday" in ql or "per_day" in ql or "daily" in ql:
                return True, qid
        return False, quota_ids[0]

    low = (cuerpo or "").lower()
    if not low:
        return False, ""
    if "perday" in low or "per_day" in low or "requestsperday" in low or "tokensperday" in low:
        return True, ""
    if "daily limit" in low or "daily quota" in low:
        return True, ""
    if "quota" in low and ("day" in low or "diari" in low):
        return True, ""
    return False, ""


def es_cuota_diaria(cuerpo: str) -> bool:
    """True si la violación activa del error indica agotamiento de cuota diaria."""
    diario, _ = analizar_cuota_429(cuerpo)
    return diario


def es_error_429_o_cuota(code: int, cuerpo: str = "") -> bool:
    """True si el HTTP error corresponde a 429 o cuota agotada."""
    if code == 429:
        return True
    low = (cuerpo or "").lower()
    return any(k in low for k in ("resource_exhausted", "quota exceeded", "too many requests"))


class EnfriamientoModelos429:
    """Gestor thread-safe de enfriamiento para modelos que devuelven HTTP 429 o cuota agotada.

    - Respeta Retry-After cuando viene en el error (y no es cuota diaria).
    - Sin Retry-After: backoff exponencial 120s -> 240s -> 480s -> 600s (tope 10 min).
    - Si el cuerpo indica cuota diaria (ej. 'PerDay'): pausa larga (>= 1 hora).
    - Loguea una sola vez al entrar en pausa y una al recuperarse.
    """

    def __init__(
        self,
        clock=None,
        base_s: float = 120.0,
        max_s: float = 600.0,
        diario_s: float = 3600.0,
    ) -> None:
        self._clock = clock or time.monotonic
        self.base_s = float(base_s)
        self.max_s = float(max_s)
        self.diario_s = float(diario_s)
        self._lock = threading.Lock()
        self._pausas: dict[tuple, dict] = {}
        self._fallos: dict[tuple, int] = {}

    @staticmethod
    def _etiqueta(clave: tuple, nombre_log: str | None = None) -> str:
        if nombre_log:
            return nombre_log
        return "/".join(str(x) for x in clave)

    def registrar_429(
        self,
        clave: tuple,
        cuerpo: str = "",
        retry_after: float | None = None,
        nombre_log: str | None = None,
    ) -> float:
        etiqueta = self._etiqueta(clave, nombre_log)
        diario, quota_id = analizar_cuota_429(cuerpo)
        msg_log = None
        with self._lock:
            ahora = float(self._clock())
            prev = self._pausas.get(clave)
            fallos = self._fallos.get(clave, 0) + 1
            self._fallos[clave] = fallos

            if diario:
                espera = max(self.diario_s, float(retry_after or 0.0))
                motivo = f"cuota diaria (429, quotaId={quota_id})" if quota_id else "cuota diaria (429)"
            elif retry_after is not None and float(retry_after) > 0:
                espera = float(retry_after)
                motivo = f"429 (Retry-After, quotaId={quota_id})" if quota_id else "429 (Retry-After)"
            else:
                espera = min(self.max_s, self.base_s * (2 ** (fallos - 1)))
                motivo = f"429 (quotaId={quota_id})" if quota_id else "429"

            ya_en_pausa = prev is not None and ahora < float(prev["hasta"])
            cambio_a_diario = bool(diario and prev is not None and not prev.get("diario"))
            self._pausas[clave] = {
                "hasta": ahora + espera,
                "diario": diario,
                "quota_id": quota_id,
                "etiqueta": etiqueta,
            }
            if not ya_en_pausa or cambio_a_diario:
                msg_log = f"⏳ modelo {etiqueta} en pausa {int(round(espera))} s por {motivo}"
        if msg_log:
            print(msg_log)
        return espera

    def en_enfriamiento(self, clave: tuple, nombre_log: str | None = None) -> bool:
        msg_recup = None
        with self._lock:
            info = self._pausas.get(clave)
            if info is None:
                return False
            ahora = float(self._clock())
            if ahora >= float(info["hasta"]):
                etiqueta = info.get("etiqueta") or self._etiqueta(clave, nombre_log)
                self._pausas.pop(clave, None)
                msg_recup = f"✅ modelo {etiqueta} recuperado tras enfriamiento por 429"
            else:
                return True
        if msg_recup:
            print(msg_recup)
        return False

    def tiempo_restante(self, clave: tuple) -> float:
        with self._lock:
            info = self._pausas.get(clave)
            if info is None:
                return 0.0
            return max(0.0, float(info["hasta"]) - float(self._clock()))

    def proximo_a_liberarse(self, claves: list[tuple]) -> tuple[tuple | None, float, bool]:
        """Devuelve (clave_mas_pronta, segundos_restantes, es_diario) entre las claves en pausa."""
        mejor_clave = None
        mejor_rest = float("inf")
        mejor_diario = False
        with self._lock:
            ahora = float(self._clock())
            for cl in claves:
                info = self._pausas.get(cl)
                if info is None:
                    continue
                rest = max(0.0, float(info["hasta"]) - ahora)
                if rest > 0.0 and rest < mejor_rest:
                    mejor_rest = rest
                    mejor_clave = cl
                    mejor_diario = bool(info.get("diario"))
        if mejor_clave is None:
            return None, 0.0, False
        return mejor_clave, mejor_rest, mejor_diario

    def registrar_exito(self, clave: tuple) -> None:
        with self._lock:
            self._fallos.pop(clave, None)
            self._pausas.pop(clave, None)

    def reset(self) -> None:
        with self._lock:
            self._pausas.clear()
            self._fallos.clear()


_ENFRIAMIENTO_429 = EnfriamientoModelos429()


def _llm_bloqueado(clave: tuple) -> bool:
    if _ENFRIAMIENTO_429.en_enfriamiento(clave):
        return True
    hasta = _LLM_BLOQUEOS.get(clave)
    if hasta is None:
        return False
    if time.time() >= hasta:
        _LLM_BLOQUEOS.pop(clave, None)
        return False
    return True


def _llm_bloquear(clave: tuple, segundos: float = float("inf")) -> None:
    _LLM_BLOQUEOS[clave] = time.time() + segundos


def _limites(prov: dict, modelo: str) -> dict:
    lim = dict(prov.get("limits") or {})
    lim.update((prov.get("limits_modelo") or {}).get(modelo, {}))
    for campo in ("rpm", "tpm", "rpd", "tpd", "max_in", "max_out", "max_imgs"):
        v = os.environ.get(f"LIMITE_{prov['name'].upper()}_{campo.upper()}")
        if v:
            try:
                lim[campo] = int(v)
            except ValueError:
                pass
    aprendido = _IMGS_APRENDIDO.get((prov["name"], modelo))
    if aprendido:
        lim["max_imgs"] = aprendido
    return lim


def _clave_uso(prov: dict, modelo: str) -> str:
    if (prov.get("limits") or {}).get("compartida"):
        return prov["name"]
    return f"{prov['name']}/{modelo}"


def _uso_estado() -> dict:
    """Contadores del día (se guardan en uso_ia.json y se reinician cada día)."""
    global _USO
    hoy = datetime.now().strftime("%Y-%m-%d")
    if _USO is None:
        try:
            cargado = json.loads(_USO_PATH.read_text(encoding="utf-8"))
            _USO = cargado if isinstance(cargado, dict) else {}
        except (OSError, ValueError):
            _USO = {}
    if _USO.get("fecha") != hoy or not isinstance(_USO.get("uso"), dict):
        _USO = {"fecha": hoy, "uso": {}}
    return _USO


def _uso_guardar() -> None:
    try:
        _USO_PATH.write_text(json.dumps(_USO, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass


def _registrar_uso(prov: dict, modelo: str, tokens: int) -> None:
    estado = _uso_estado()
    u = estado["uso"].setdefault(_clave_uso(prov, modelo), {"req": 0, "tok": 0})
    u["req"] += 1
    u["tok"] += int(tokens or 0)
    _uso_guardar()


def _avisar_una_vez(clave: str, mensaje: str) -> None:
    if clave not in _AVISOS:
        _AVISOS.add(clave)
        print(mensaje)


def _reservar_cupo(prov: dict, modelo: str, tok_est: int) -> bool:
    """Respeta los límites del plan gratuito: cupo diario (se salta el modelo) y por minuto (espera lo necesario)."""
    lim = _limites(prov, modelo)
    clave = _clave_uso(prov, modelo)
    uso = _uso_estado()["uso"].get(clave, {"req": 0, "tok": 0})

    if lim.get("rpd") and uso["req"] >= lim["rpd"]:
        _avisar_una_vez(f"rpd:{clave}", f"⛔ {clave}: cupo diario de pedidos agotado ({uso['req']}/{lim['rpd']}). Se salta hoy.")
        return False
    if lim.get("tpd") and uso["tok"] + tok_est > lim["tpd"]:
        _avisar_una_vez(f"tpd:{clave}", f"⛔ {clave}: cupo diario de tokens agotado ({uso['tok']}/{lim['tpd']}). Se salta hoy.")
        return False

    tpm, rpm = lim.get("tpm"), lim.get("rpm")
    if tpm and tok_est > tpm:
        _avisar_una_vez(f"grande:{clave}", f"⚠️ {clave}: el pedido (~{tok_est} tokens) supera el límite por minuto ({tpm}). Se salta.")
        return False

    ventana = _VENTANAS.setdefault(clave, deque())
    while True:
        ahora = time.time()
        while ventana and ahora - ventana[0][0] >= 60:
            ventana.popleft()
        usados = sum(t for _, t in ventana)
        if (not tpm or usados + tok_est <= tpm) and (not rpm or len(ventana) < rpm):
            break
        if not ventana:
            break
        espera = 60 - (ahora - ventana[0][0]) + 0.5
        print(f"⏳ {clave}: esperando {espera:.0f}s para no pasar el límite por minuto...", end="\r")
        time.sleep(max(espera, 0.5))
    ventana.append((time.time(), tok_est))
    return True


# ------------------------------------------------------------------ llamadas HTTP
def _parte_texto(texto: str) -> dict:
    return {"type": "text", "text": texto}


def _parte_imagen(ruta: Path) -> dict:
    b64 = base64.b64encode(Path(ruta).read_bytes()).decode("ascii")
    return {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}}


def _contar_contenido(contenido) -> tuple[int, int]:
    """(caracteres de texto, cantidad de imágenes) de un pedido."""
    if isinstance(contenido, str):
        return len(contenido), 0
    largo = imgs = 0
    for p in contenido:
        if p.get("type") == "text":
            largo += len(p.get("text", ""))
        elif p.get("type") == "image_url":
            imgs += 1
    return largo, imgs


def _modelo_gemini_soporta_thinking_budget(modelo: str, budget: int) -> bool:
    """Devuelve True si el modelo Gemini acepta thinking_config con el thinking_budget indicado."""
    m = (modelo or "").strip().lower()
    if not m:
        return False
    # Solo la serie 2.5-flash acepta thinking_budget=0; Gemini 3.x usa thinking_level (o default).
    if "1.5" in m or "2.0" in m or "3." in m or "4-" in m:
        return False
    if int(budget) == 0 and "pro" in m:
        return False
    return "2.5-flash" in m


def _llm_gemini_nativo(prov: dict, modelo: str, contenido, temperature: float,
                       max_tokens: int, timeout: float,
                       thinking_budget: int | None = None) -> tuple[str, str, int]:
    """Llamada directa a Gemini :generateContent con soporte de thinking_config y maxOutputTokens >= 2048."""
    parts = []
    if isinstance(contenido, str):
        parts.append({"text": contenido})
    elif isinstance(contenido, list):
        for p in contenido:
            if not isinstance(p, dict):
                continue
            if p.get("type") == "text":
                parts.append({"text": p.get("text", "")})
            elif p.get("type") == "image_url":
                url_data = ((p.get("image_url") or {}).get("url") or "")
                if url_data.startswith("data:") and ";base64," in url_data:
                    cab, b64 = url_data.split(";base64,", 1)
                    mime = cab[5:] or "image/jpeg"
                    parts.append({"inline_data": {"mime_type": mime, "data": b64}})
    if not parts:
        parts = [{"text": str(contenido or "")}]

    usar_thinking = (
        thinking_budget is not None
        and _modelo_gemini_soporta_thinking_budget(modelo, int(thinking_budget))
    )
    # En Gemini 3.x el pensamiento interno consume parte de maxOutputTokens: dar margen amplio (8192)
    # para que nunca corte el JSON a mitad de camino.
    piso_tokens = 2048 if usar_thinking else 8192
    mt = max(piso_tokens, int(max_tokens or piso_tokens))
    gen_cfg: dict = {
        "temperature": temperature,
        "maxOutputTokens": mt,
    }
    if usar_thinking:
        gen_cfg["thinking_config"] = {"thinking_budget": int(thinking_budget)}

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent"
    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": prov["key"],
        "User-Agent": "LoL-Clip-Automator/1.0",
    }
    headers.update(prov.get("headers") or {})

    def _enviar(cfg_actual: dict) -> dict:
        cuerpo = {"contents": [{"parts": parts}], "generationConfig": cfg_actual}
        req = urllib.request.Request(
            url,
            data=json.dumps(cuerpo).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            crudo = resp.read().decode("utf-8", errors="replace")
        try:
            return json.loads(crudo)
        except ValueError:
            vista = " ".join(crudo.split())[:120] or "(vacía)"
            raise ValueError(f"el servidor no devolvió JSON; respuesta: {vista!r}")

    try:
        datos = _enviar(gen_cfg)
    except urllib.error.HTTPError as e:
        if usar_thinking and e.code in (400, 422):
            try:
                det = e.read().decode("utf-8", errors="replace")
            except Exception:
                det = ""
            if "thinking" in det.lower() or "generationconfig" in det.lower():
                cfg_sin = {k: v for k, v in gen_cfg.items() if k != "thinking_config"}
                datos = _enviar(cfg_sin)
            else:
                raise urllib.error.HTTPError(e.url, e.code, f"{e.msg} {det[:200]}", e.headers, None)
        else:
            raise

    # Soportar respuesta nativa generateContent y mocks con formato OpenAI choices
    if isinstance(datos.get("candidates"), list) and datos["candidates"]:
        cand = datos["candidates"][0] or {}
        c_parts = ((cand.get("content") or {}).get("parts") or [])
        trozos = []
        for cp in c_parts:
            if isinstance(cp, dict) and not cp.get("thought"):
                if isinstance(cp.get("text"), str):
                    trozos.append(cp["text"])
        texto = "".join(trozos)
        raw_reason = str(cand.get("finishReason") or "")
        motivo = "length" if raw_reason.upper() == "MAX_TOKENS" else raw_reason.lower()
        tokens = int((datos.get("usageMetadata") or {}).get("totalTokenCount") or 0)
        return texto, motivo, tokens

    eleccion = (datos.get("choices") or [{}])[0]
    texto = (eleccion.get("message") or {}).get("content")
    if isinstance(texto, list):
        texto = "".join(p.get("text", "") for p in texto if isinstance(p, dict))
    tokens = int((datos.get("usage") or {}).get("total_tokens") or 0)
    return (texto or ""), str(eleccion.get("finish_reason") or ""), tokens


def _llm_http_chat(prov: dict, modelo: str, contenido, temperature: float,
                   max_tokens: int, timeout: float,
                   thinking_budget: int | None = None) -> tuple[str, str, int]:
    """Una llamada /chat/completions (formato OpenAI), o :generateContent nativo en Gemini si se configura
    thinking_budget. Devuelve (texto, finish_reason, tokens_usados)."""
    if prov["name"] == "gemini" and thinking_budget is not None:
        return _llm_gemini_nativo(
            prov, modelo, contenido, temperature, max_tokens, timeout, thinking_budget=thinking_budget
        )
    cuerpo = {
        "model": modelo,
        "messages": [{"role": "user", "content": contenido}],
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    headers = {
        "Authorization": f"Bearer {prov['key']}",
        "Content-Type": "application/json",
        "User-Agent": "LoL-Clip-Automator/1.0",
    }
    headers.update(prov.get("headers") or {})
    if prov["name"] == "gemini":
        headers["x-goog-api-key"] = prov["key"]
    req = urllib.request.Request(
        prov["base_url"].rstrip("/") + "/chat/completions",
        data=json.dumps(cuerpo).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        crudo = resp.read().decode("utf-8", errors="replace")
    try:
        datos = json.loads(crudo)
    except ValueError:
        vista = " ".join(crudo.split())[:120] or "(vacía)"
        raise ValueError(f"el servidor no devolvió JSON; respuesta: {vista!r}")
    eleccion = (datos.get("choices") or [{}])[0]
    texto = (eleccion.get("message") or {}).get("content")
    if isinstance(texto, list):
        texto = "".join(p.get("text", "") for p in texto if isinstance(p, dict))
    tokens = int((datos.get("usage") or {}).get("total_tokens") or 0)
    return (texto or ""), str(eleccion.get("finish_reason") or ""), tokens


def _llm_espera_429(e: urllib.error.HTTPError, cuerpo: str) -> float | None:
    """Segundos a esperar tras un 429 (header Retry-After o 'retryDelay' del cuerpo de Gemini)."""
    ra = e.headers.get("Retry-After") if e.headers else None
    if ra:
        try:
            return float(ra)
        except ValueError:
            pass
    m = re.search(r'retryDelay"\s*:\s*"(\d+(?:\.\d+)?)s', cuerpo)
    return float(m.group(1)) if m else None


def _llm_cohere(prompt: str, temperature: float, timeout: float, api_key: str = "") -> str | None:
    if cohere is None:
        return None
    claves = list(dict.fromkeys(k for k in ([api_key, _leer_clave_proveedor("cohere", "COHERE_KEY_1", "COHERE_API_KEY")] + list(COHERE_KEYS)) if k))
    for key in claves:
        if not key:
            continue
        try:
            co = cohere.Client(key, timeout=timeout)
            try:
                r = co.chat(model=COHERE_MODEL, message=prompt, temperature=temperature,
                            max_tokens=COHERE_MAX_TOKENS)
            except TypeError:
                r = co.chat(model=COHERE_MODEL, message=prompt, temperature=temperature)
            return r.text or None
        except Exception as e:
            print(f"⚠️ cohere: {e}")
    return None


def _llm_chat(contenido, temperature: float = 0.2, max_tokens: int | None = None,
              timeout: float = 120.0, etiqueta: str = "", excluir: set | None = None,
              vision: bool = False, thinking_budget: int | None = None,
              preferir_flash: bool = False) -> tuple[str | None, str]:
    """Prueba proveedores y modelos en orden hasta obtener texto. `contenido` es un str o una lista de partes
    (texto + imágenes, formato OpenAI). Respeta los cupos del plan gratuito de cada proveedor.
    Devuelve (texto, 'proveedor/modelo')."""
    modo_rapido = bool(preferir_flash or thinking_budget == 0)
    if modo_rapido:
        max_tokens = max(int(max_tokens or 0), 2048)
    else:
        max_tokens = max_tokens or LLM_MAX_TOKENS
    excluir = excluir or set()
    etiqueta = etiqueta or "IA"
    largo, n_imgs = _contar_contenido(contenido)
    llm_dyn, vis_dyn = _construir_proveedores_llm()
    if vision:
        proveedores = vis_dyn or VISION_PROVIDERS
    else:
        proveedores = llm_dyn or LLM_PROVIDERS

    for ronda in (1, 2):
        claves_enfriadas: list[tuple] = []
        hubo_intento_no_429 = False
        for prov in proveedores:
            nombre = prov["name"]
            if _llm_bloqueado((nombre,)):
                continue

            if nombre == "cohere":
                fuente = f"cohere/{COHERE_MODEL}"
                if n_imgs or not isinstance(contenido, str) or fuente in excluir:
                    continue
                t0 = time.time()
                texto = _llm_cohere(contenido, temperature, timeout, api_key=prov.get("key", ""))
                if texto:
                    print(f"🤖 {etiqueta} → {fuente} ({time.time() - t0:.1f}s)")
                    return texto, fuente
                _llm_bloquear((nombre,), 900)
                hubo_intento_no_429 = True
                continue

            modelos_prov = list(prov["models"])
            if nombre == "gemini" and modo_rapido and not n_imgs:
                preferidos = ["gemini-3.6-flash", "gemini-3.5-flash-lite", "gemini-3.8-flash", "gemini-flash-latest"]
                modelos_prov = preferidos + [m for m in modelos_prov if m not in preferidos]

            for modelo in modelos_prov:
                if _llm_bloqueado((nombre,)):
                    break
                fuente = f"{nombre}/{modelo}"
                if fuente in excluir:
                    continue
                if _ENFRIAMIENTO_429.en_enfriamiento((nombre, modelo), nombre_log=fuente):
                    claves_enfriadas.append((nombre, modelo))
                    continue
                if _llm_bloqueado((nombre, modelo)):
                    continue
                lim = _limites(prov, modelo)
                if n_imgs and lim.get("max_imgs") and n_imgs > lim["max_imgs"]:
                    continue
                mt = min(max_tokens, lim["max_out"]) if lim.get("max_out") else max_tokens
                if modo_rapido:
                    mt = max(mt, 2048)
                entrada_est = int(largo / 3.0) + n_imgs * IMG_TOKENS_EST
                if lim.get("max_in") and entrada_est > lim["max_in"]:
                    continue  # el pedido no entra en el tope de entrada de este plan
                tok_est = entrada_est + min(mt, 1500)
                if not _reservar_cupo(prov, modelo, tok_est):
                    continue

                for intento in (1, 2):
                    t0 = time.time()
                    try:
                        texto, motivo, tokens = _llm_http_chat(
                            prov, modelo, contenido, temperature, mt, timeout,
                            thinking_budget=thinking_budget,
                        )
                    except urllib.error.HTTPError as e:
                        try:
                            detalle = e.read().decode("utf-8", errors="replace")
                        except Exception:
                            detalle = ""
                        resumen = " ".join(detalle.split())[:200]
                        if e.code == 403 and any(w in detalle.lower() for w in ("agreement", "agree", "license", "licencia")):
                            print(f"⚠️ {fuente}: requiere aceptar su licencia una vez en tu cuenta; se omite este modelo. {resumen}")
                            _llm_bloquear((nombre, modelo))
                            hubo_intento_no_429 = True
                            break
                        if e.code in (401, 402, 403):
                            motivo_err = "sin plan o saldo activo" if e.code == 402 else "key inválida o sin permiso"
                            print(f"⚠️ {nombre}: {motivo_err} (HTTP {e.code}). Se desactiva en esta ejecución. {resumen}")
                            _llm_bloquear((nombre,))
                            hubo_intento_no_429 = True
                            break
                        if e.code == 413:
                            print(f"⚠️ {fuente}: pedido demasiado grande (HTTP 413). Probando el siguiente.")
                            _llm_bloquear((nombre, modelo), 60)
                            hubo_intento_no_429 = True
                            break
                        if e.code == 404 or (e.code in (400, 422) and "model" in detalle.lower() and not n_imgs):
                            print(f"⚠️ {fuente}: modelo no disponible (HTTP {e.code}). Probando el siguiente. {resumen}")
                            _llm_bloquear((nombre, modelo))
                            hubo_intento_no_429 = True
                            break
                        if (e.code in (400, 422) and n_imgs
                                and any(w in detalle.lower() for w in ("image", "vision", "multimodal", "modal", "model"))):
                            if n_imgs > 1:
                                print(f"⚠️ {fuente}: rechazó {n_imgs} imágenes por pedido; se usará de a una. {resumen}")
                                _IMGS_APRENDIDO[(nombre, modelo)] = 1
                            else:
                                print(f"⚠️ {fuente}: no acepta imágenes o ese formato (HTTP {e.code}). {resumen}")
                                _llm_bloquear((nombre, modelo))
                            hubo_intento_no_429 = True
                            break
                        if es_error_429_o_cuota(e.code, detalle):
                            espera_ra = _llm_espera_429(e, detalle)
                            _ENFRIAMIENTO_429.registrar_429(
                                (nombre, modelo),
                                cuerpo=detalle,
                                retry_after=espera_ra,
                                nombre_log=fuente,
                            )
                            claves_enfriadas.append((nombre, modelo))
                            break
                        if e.code == 503 or "unavailable" in detalle.lower() or "high demand" in detalle.lower():
                            if not modo_rapido and intento == 1:
                                print(f"⚠️ {fuente}: HTTP 503 (servicio saturado). Reintento en 2s...")
                                time.sleep(2)
                                continue
                            # Cambio inmediato al siguiente respaldo disponible.
                            fallback = ""
                            _encontrado = False
                            for _p in proveedores:
                                _modelos = _p["models"] if _p["name"] != "cohere" else [COHERE_MODEL]
                                for _m in _modelos:
                                    _f = f"{_p['name']}/{_m}" if _p["name"] != "cohere" else f"cohere/{COHERE_MODEL}"
                                    if _encontrado:
                                        if _f not in excluir:
                                            fallback = _f
                                            break
                                    elif _f == fuente:
                                        _encontrado = True
                                if fallback:
                                    break
                            if not fallback:
                                fallback = "siguiente proveedor disponible"
                            if "gemini-3.5-flash" in fuente:
                                print(f"⚠️ gemini-3.5-flash saturado (503) -> usando respaldo {fallback}")
                            else:
                                print(f"⚠️ {fuente} saturado (503) -> usando respaldo {fallback}")
                            _llm_bloquear((nombre, modelo), 120)
                            hubo_intento_no_429 = True
                            break
                        print(f"⚠️ {fuente}: HTTP {e.code} {resumen}")
                        if intento == 1 and e.code >= 500:
                            time.sleep(3)
                            continue
                        _llm_bloquear((nombre, modelo), 120)
                        hubo_intento_no_429 = True
                        break
                    except OSError as e:  # timeouts y errores de red
                        print(f"⚠️ {fuente}: {type(e).__name__}: {e}")
                        _llm_bloquear((nombre, modelo), 120)
                        hubo_intento_no_429 = True
                        break
                    except (ValueError, KeyError) as e:  # respuesta que no es JSON válido
                        print(f"⚠️ {fuente}: respuesta ilegible ({e}).")
                        hubo_intento_no_429 = True
                        break

                    if texto.strip():
                        _ENFRIAMIENTO_429.registrar_exito((nombre, modelo))
                        _registrar_uso(prov, modelo, tokens or tok_est)
                        if motivo == "length":
                            print(f"⚠️ {fuente}: respuesta cortada por límite de tokens; se intentará rescatar lo completo.")
                        print(f"🤖 {etiqueta} → {fuente} ({time.time() - t0:.1f}s)")
                        return texto, fuente
                    print(f"⚠️ {fuente}: respuesta vacía (motivo: {motivo or 'desconocido'}).")
                    hubo_intento_no_429 = True
                    break

        if ronda == 1 and claves_enfriadas and not hubo_intento_no_429:
            cl_prox, rest_s, es_diario = _ENFRIAMIENTO_429.proximo_a_liberarse(claves_enfriadas)
            if cl_prox is not None and rest_s > 0:
                nombre_prox = "/".join(str(x) for x in cl_prox)
                if es_diario and rest_s > _ENFRIAMIENTO_429.max_s:
                    print(
                        f"⚠️ Todos los modelos de la cadena agotaron su cuota diaria (próximo: "
                        f"{nombre_prox} en {int(round(rest_s / 60.0))} min); no se espera para no trabar el VOD."
                    )
                    break
                print(
                    f"⏳ Todos los modelos de la cadena están en enfriamiento por 429; "
                    f"esperando {int(round(rest_s))} s a que se libere {nombre_prox}..."
                )
                time.sleep(rest_s)
                continue
        break

    print(f"❌ Ningún proveedor de IA respondió ({etiqueta}).")
    return None, ""


def _pedir_json_ia(contenido, etiqueta: str, vision: bool = False, temperature: float = 0.2,
                   timeout: float = 120.0, max_tokens: int | None = None,
                   thinking_budget: int | None = None,
                   preferir_flash: bool = False) -> list | None:
    """Pide JSON a la cadena de IA; si un modelo responde algo ilegible, reintenta con otro."""
    mt_efectivo = max(int(max_tokens), 2048) if max_tokens is not None else max(int(LLM_MAX_TOKENS or 2048), 2048)
    tb_efectivo = (0 if not vision else None) if thinking_budget is None and preferir_flash else thinking_budget
    excluir: set[str] = set()
    for intento in (1, 2):
        texto, fuente = _llm_chat(
            contenido, temperature=temperature, max_tokens=mt_efectivo, timeout=timeout,
            etiqueta=etiqueta, excluir=excluir, vision=vision,
            thinking_budget=tb_efectivo, preferir_flash=preferir_flash,
        )
        if texto is None:
            return None
        if os.environ.get("LLM_DEBUG"):
            print(f"--- RAW IA [{etiqueta}] {fuente} ({len(texto)} chars) ---\n{texto}\n--- FIN RAW ---")
        datos = extraer_json(texto)
        if isinstance(datos, list):
            return datos
        print(f"⚠️ {fuente} ({etiqueta}) no devolvió un JSON válido."
              + (" Probando con otro modelo..." if intento == 1 else ""))
        excluir.add(fuente)
    return None


# ------------------------------------------------------------------ diagnóstico
def _crear_imagen_prueba() -> Path | None:
    ruta = BASE_DIR / "_prueba_vision.jpg"
    r = subprocess.run(
        [str(FFMPEG_PATH or "ffmpeg"), "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=640x360:rate=1",
         "-frames:v", "1", "-q:v", "5", str(ruta)],
        capture_output=True,
        creationflags=SUBPROCESS_CREATIONFLAGS,
    )
    return ruta if r.returncode == 0 and ruta.exists() else None


def probar_proveedores_ia(vision: bool = False) -> int:
    """python main.py --probar-ia  /  python main.py --probar-vision -> una llamada mínima por modelo."""
    llm_dyn, vis_dyn = _construir_proveedores_llm()
    proveedores = (vis_dyn or VISION_PROVIDERS) if vision else (llm_dyn or LLM_PROVIDERS)
    print(f"🧪 Probando proveedores de IA ({'visión' if vision else 'texto'}): una llamada mínima por modelo...\n")
    if not proveedores:
        print("❌ No hay ninguna key configurada para este modo. Revisá tu archivo .env.")
        return 1

    img_tmp = None
    if vision:
        img_tmp = _crear_imagen_prueba()
        if img_tmp is None:
            print("❌ No se pudo crear la imagen de prueba (¿está ffmpeg instalado?).")
            return 1
        contenido = [
            _parte_texto('Mirá la imagen y respondé únicamente este JSON: {"ve_imagen": true, "descripcion": "<máximo 6 palabras>"}'),
            _parte_imagen(img_tmp),
        ]
    else:
        contenido = 'Respondé únicamente con este JSON, sin texto extra: [{"ok": true}]'

    funcionan = 0
    try:
        for prov in proveedores:
            if prov["name"] == "cohere":
                t0 = time.time()
                texto = _llm_cohere(contenido, 0.0, 30.0, api_key=prov.get("key", ""))
                if texto:
                    print(f"✅ cohere/{COHERE_MODEL} ({time.time() - t0:.1f}s): {texto.strip()[:60]!r}")
                    funcionan += 1
                else:
                    print(f"❌ cohere/{COHERE_MODEL}: sin respuesta")
                continue
            for modelo in prov["models"]:
                fuente = f"{prov['name']}/{modelo}"
                lim = _limites(prov, modelo)
                t0 = time.time()
                try:
                    texto, motivo, _ = _llm_http_chat(prov, modelo, contenido, 0.0,
                                                      min(1000, lim.get("max_out") or 1000), 60.0)
                    if texto.strip():
                        print(f"✅ {fuente} ({time.time() - t0:.1f}s): {texto.strip()[:70]!r}")
                        funcionan += 1
                    else:
                        print(f"⚠️ {fuente}: respuesta vacía (motivo: {motivo or 'desconocido'})")
                except urllib.error.HTTPError as e:
                    try:
                        detalle = " ".join(e.read().decode("utf-8", errors="replace").split())[:200]
                    except Exception:
                        detalle = ""
                    print(f"❌ {fuente}: HTTP {e.code} {detalle}")
                except OSError as e:
                    print(f"❌ {fuente}: {type(e).__name__}: {e}")
                except (ValueError, KeyError) as e:
                    print(f"❌ {fuente}: respuesta ilegible ({e})")
    finally:
        if img_tmp is not None:
            try:
                img_tmp.unlink()
            except OSError:
                pass
    print(f"\n{funcionan} modelo(s) funcionando.")
    return 0 if funcionan else 1


def resumen_uso_ia() -> None:
    """Muestra cuánto se usó hoy de cada cupo gratuito."""
    uso = _uso_estado().get("uso") or {}
    if not uso:
        return
    print("\n📊 Uso de IA hoy (cupos gratuitos):")
    catalogo = {p["name"]: p for p in _construir_catalogo_ia().values()}
    for clave, u in sorted(uso.items()):
        nombre = clave.split("/", 1)[0]
        prov = catalogo.get(nombre)
        lim = {}
        if prov:
            modelo = clave.split("/", 1)[1] if "/" in clave else (prov["models"][0] if prov["models"] else "")
            lim = _limites(prov, modelo)
        topes = []
        if lim.get("rpd"):
            topes.append(f"{u['req']}/{lim['rpd']} pedidos")
        else:
            topes.append(f"{u['req']} pedidos")
        if lim.get("tpd"):
            topes.append(f"{u['tok']}/{lim['tpd']} tokens")
        else:
            topes.append(f"{u['tok']} tokens")
        print(f"   • {clave}: " + ", ".join(topes))


def extraer_json(texto: str):
    """Extrae y limpia JSON de forma robusta, ignorando texto extra de la IA."""
    if not texto:
        return None

    inicio_lista = texto.find("[")
    fin_lista = texto.rfind("]")
    inicio_obj = texto.find("{")
    fin_obj = texto.rfind("}")

    # Si el JSON raíz es un objeto `{...}` que contiene arrays internos (ej. {"ganchos": [...], "ctas": [...]}),
    # NO recortar desde el primer `[` interno porque rompe la estructura con "Extra data".
    obj_primero = (inicio_obj != -1) and (inicio_lista == -1 or inicio_obj < inicio_lista)

    if obj_primero and fin_obj > inicio_obj:
        fragmento = texto[inicio_obj:fin_obj + 1]
        es_lista = False
    elif obj_primero:
        fragmento = texto[inicio_obj:]
        es_lista = False
        print("⚠️ Respuesta truncada detectada; intentando rescatar los cortes completos...")
    elif inicio_lista != -1 and fin_lista > inicio_lista:
        fragmento = texto[inicio_lista:fin_lista + 1]
        es_lista = True
    elif inicio_lista != -1 and fin_obj > inicio_lista:
        fragmento = texto[inicio_lista:]
        es_lista = True
        print("⚠️ Respuesta truncada detectada; intentando rescatar los cortes completos...")
    elif inicio_obj != -1 and fin_obj > inicio_obj:
        fragmento = texto[inicio_obj:fin_obj + 1]
        es_lista = False
    elif inicio_obj != -1:
        fragmento = texto[inicio_obj:]
        es_lista = False
    else:
        return None

    fragmento = re.sub(r',\s*}', '}', fragmento)
    fragmento = re.sub(r',\s*\]', ']', fragmento)

    try:
        datos = json.loads(fragmento)
        return datos if es_lista else [datos]
    except json.JSONDecodeError as e:
        salvado = _salvar_json_truncado(fragmento, es_lista)
        if salvado is not None:
            return salvado
        print(f"⚠️ Error de formato JSON no recuperable: {e}")
        return None


def _salvar_json_truncado(fragmento: str, es_lista: bool):
    """Reintenta parsear una respuesta truncada: cierra la lista y/o el último objeto incompleto."""
    s = fragmento.rstrip()
    intentos: list[str] = []

    if es_lista:
        if s.endswith("]"):
            s = re.sub(r"\]\s*$", "", s)
        s_sin_coma = re.sub(r",\s*$", "", s)
        intentos = [s_sin_coma + "}]", s_sin_coma + "]", s + "}]", s + "]"]
        ultimo = s.rfind("}")
        if ultimo != -1:
            intentos.append(s[:ultimo + 1] + "]")
    else:
        s_sin_coma = re.sub(r",\s*$", "", s)
        intentos = [s_sin_coma + "}", s + "}", s]

    for candidato in intentos:
        try:
            datos = json.loads(candidato)
        except json.JSONDecodeError:
            continue
        resultado = datos if isinstance(datos, list) else [datos]
        resultado = [d for d in resultado if isinstance(d, dict)]
        if resultado:
            print(f"♻️ Se rescataron {len(resultado)} corte(s) de la respuesta truncada.")
            return resultado
    return None


def extraer_grilla_vision_pelea(video_path: Path, inicio_ventana: float, fin_ventana: float,
                                salida_jpg: Path, paso_s: float = 2.0, ancho_celda: int = 360) -> tuple[Path | None, list[float]]:
    """Extrae 1 frame cada `paso_s` segundos y arma una grilla JPEG compacta con etiquetas de tiempo."""
    try:
        from PIL import Image, ImageDraw
    except Exception:
        return None, []
    video_path = Path(video_path)
    if not video_path.exists():
        return None, []
    dur_ventana = max(float(fin_ventana) - float(inicio_ventana), 2.0)
    paso_s = max(1.0, float(paso_s))
    n_frames = max(2, min(40, int(dur_ventana // paso_s) + 1))
    tiempos = [round(float(inicio_ventana) + i * paso_s, 2) for i in range(n_frames)]
    tiempos = [t for t in tiempos if t <= float(fin_ventana) + 0.5]
    if len(tiempos) < 2:
        tiempos = [round(float(inicio_ventana), 2), round(float(fin_ventana), 2)]

    salida_jpg = Path(salida_jpg)
    salida_jpg.parent.mkdir(parents=True, exist_ok=True)
    tmp_pattern = salida_jpg.parent / f"_vf_{salida_jpg.stem}_%03d.jpg"
    for viejo in salida_jpg.parent.glob(f"_vf_{salida_jpg.stem}_*.jpg"):
        try:
            viejo.unlink()
        except OSError:
            pass

    ffmpeg_bin = str(FFMPEG_PATH or "ffmpeg")
    cmd = [
        ffmpeg_bin, "-y", "-loglevel", "error",
        "-ss", f"{float(inicio_ventana):.3f}",
        "-t", f"{dur_ventana:.3f}",
        "-i", str(video_path),
        "-vf", f"fps=1/{paso_s:.3f},scale={int(ancho_celda)}:-2",
        "-frames:v", str(len(tiempos)),
        "-q:v", "6",
        str(tmp_pattern),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, creationflags=SUBPROCESS_CREATIONFLAGS, timeout=60)
        if proc.returncode != 0:
            return None, []
    except Exception:
        return None, []

    archivos = sorted(salida_jpg.parent.glob(f"_vf_{salida_jpg.stem}_*.jpg"))
    if not archivos:
        return None, []
    tiempos_reales = tiempos[:len(archivos)]
    imagenes = []
    try:
        for f in archivos:
            with Image.open(f) as im:
                imagenes.append(im.convert("RGB").copy())
    except Exception:
        imagenes = []
    finally:
        for f in archivos:
            try:
                f.unlink()
            except OSError:
                pass
    if len(imagenes) < 2:
        return None, []

    w, h = imagenes[0].size
    cols = min(4, len(imagenes))
    rows = (len(imagenes) + cols - 1) // cols
    canvas = Image.new("RGB", (cols * w, rows * h), (10, 14, 20))
    draw = ImageDraw.Draw(canvas)
    for idx, (im, ts) in enumerate(zip(imagenes, tiempos_reales)):
        cx = (idx % cols) * w
        cy = (idx // cols) * h
        canvas.paste(im, (cx, cy))
        etiqueta = f"#{idx} ({ts - float(inicio_ventana):+.0f}s)"
        draw.rectangle([cx + 4, cy + 4, cx + 112, cy + 24], fill=(0, 0, 0))
        draw.text((cx + 8, cy + 7), etiqueta, fill=(255, 230, 120))
    try:
        canvas.save(salida_jpg, format="JPEG", quality=78)
    except Exception:
        return None, []
    return (salida_jpg if salida_jpg.exists() else None), tiempos_reales


def refinar_ventana_teamfight_gemini(video_path: Path, corte: dict, duracion_total: float,
                                     config: dict | None = None, margen_seguro_s: float = 3.0) -> dict:
    """Si hay API key de Gemini y la jugada candidata supera los 35 s, extrae 1 frame cada 2 s en una grilla
    compacta y consulta a Gemini Vision para ajustar `inicio` y `fin` donde arranca el engage y termina la pelea,
    conservando margen seguro para edición manual y respetando DURACION_MAX_TEAMFIGHT."""
    if not isinstance(corte, dict):
        return corte
    ini = float(corte.get("inicio", 0.0))
    fin = float(corte.get("fin", ini))
    dur_cand = fin - ini
    if dur_cand <= 35.0:
        return corte

    gemini_key = ""
    if isinstance(config, dict):
        gemini_key = str((config.get("proveedores") or {}).get("gemini") or "").strip()
    if not gemini_key:
        gemini_key = _leer_clave_proveedor("gemini", "GEMINI_API_KEY")
    if not gemini_key:
        return corte

    tope_tf = float((config or {}).get("duracion_max_teamfight") or DURACION_MAX_TEAMFIGHT)
    tmp_dir = CACHE_DIR / "vision_teamfights"
    grilla_path = tmp_dir / f"tf_{Path(video_path).stem}_{int(round(ini))}_{int(round(fin))}.jpg"
    grilla, tiempos = extraer_grilla_vision_pelea(video_path, ini, fin, grilla_path, paso_s=2.0)
    if grilla is None or len(tiempos) < 2:
        return corte

    momentos = corte.get("momentos") or []
    primer_ev = min((float(m) for m in momentos), default=ini + 10.0)
    ultimo_ev = max((float(m) for m in momentos), default=fin - 5.0)
    rel_ini_ev = round(primer_ev - ini, 1)
    rel_fin_ev = round(ultimo_ev - ini, 1)

    prompt = (
        "Sos un editor experto de highlights de League of Legends.\n"
        f"La grilla muestra {len(tiempos)} cuadros numerados #0..#{len(tiempos) - 1} tomados cada 2 segundos "
        f"(desde +0s hasta +{round(tiempos[-1] - ini, 0):.0f}s).\n"
        f"Los eventos de kill/objetivo ocurren entre +{rel_ini_ev}s y +{rel_fin_ev}s.\n"
        "Identificá:\n"
        "1. `frame_inicio`: el número de cuadro donde empieza el engage/posicionamiento previo (barras de vida visibles, "
        "acercamiento o inicio del tradeo).\n"
        "2. `frame_fin`: el número de cuadro donde termina la pelea, el escape o el festejo inmediato (evitando tiempos muertos "
        "de backeo/tienda o caminata desde base).\n"
        'Respondé ÚNICAMENTE este JSON: {"frame_inicio": 0, "frame_fin": ' + str(len(tiempos) - 1) + ', "motivo": "breve"}'
    )

    catalogo = _construir_catalogo_ia()
    prov = dict(catalogo["gemini"])
    prov["key"] = gemini_key
    contenido = [_parte_texto(prompt), _parte_imagen(grilla)]

    respuesta = None
    modelos_vis = list(dict.fromkeys(["gemini-3.6-flash", "gemini-3.5-flash-lite"] + list(prov.get("vision_models") or GEMINI_MODELS)))
    for modelo in modelos_vis:
        if _llm_bloqueado(("gemini",)) or _llm_bloqueado(("gemini", modelo)):
            continue
        try:
            texto, _motivo, tok = _llm_http_chat(prov, modelo, contenido, 0.1, 2048, 45.0, thinking_budget=0)
            if texto and texto.strip():
                _registrar_uso(prov, modelo, tok or 1800)
                datos = extraer_json(texto)
                if isinstance(datos, list) and datos and isinstance(datos[0], dict):
                    respuesta = datos[0]
                    print(f"👁️ Gemini Vision ({modelo}) refinó ventana de teamfight.")
                    break
        except Exception as e:
            print(f"⚠️ Gemini Vision ({modelo}) no pudo refinar teamfight: {e}")
            continue

    try:
        grilla.unlink(missing_ok=True)
    except OSError:
        pass

    if not respuesta:
        return corte

    try:
        idx_ini = max(0, min(len(tiempos) - 1, int(respuesta.get("frame_inicio", 0))))
        idx_fin = max(idx_ini + 1, min(len(tiempos) - 1, int(respuesta.get("frame_fin", len(tiempos) - 1))))
    except (TypeError, ValueError):
        return corte

    nuevo_ini = max(ini, tiempos[idx_ini] - float(margen_seguro_s))
    nuevo_fin = min(fin, tiempos[idx_fin] + float(margen_seguro_s))

    # Nunca cortar los eventos reales registrados por el logger.
    nuevo_ini = min(nuevo_ini, max(0.0, primer_ev - 6.0))
    nuevo_fin = max(nuevo_fin, min(float(duracion_total), ultimo_ev + 4.0))
    nuevo_ini = max(0.0, nuevo_ini)
    nuevo_fin = min(float(duracion_total), max(nuevo_ini + 12.0, nuevo_fin))

    if nuevo_fin - nuevo_ini > tope_tf:
        nuevo_ini = max(0.0, nuevo_fin - tope_tf)

    corte["inicio"] = round(nuevo_ini, 3)
    corte["fin"] = round(nuevo_fin, 3)
    corte["t_start"] = corte["inicio"]
    corte["t_end"] = corte["fin"]
    corte["refinado_vision"] = True
    return corte




def analizar_jugada_vision_unificada(
    video_path: Path,
    corte: dict,
    duracion_total: float,
    config: dict | None = None,
    dialogo: str = "",
    margen_inicio_s: float = 3.0,
    margen_fin_s: float = 3.5,
    usar_cache: bool = True,
) -> dict:
    """Motor unificado V3 (Vision-First): 1 sola llamada de Visión por jugada candidata.

    Prioriza Gemini (`gemini-3.6-flash` -> `gemini-3.5-flash-lite`) y cae automáticamente
    a Cloudflare Workers AI (`@cf/meta/llama-4-scout-17b-16e-instruct`) como respaldo.

    Devuelve en un único JSON:
      1. `frame_inicio` y `frame_fin`: dónde arranca realmente el engage/setup y dónde termina la pelea.
      2. `score_visual` (1.0-10.0): puntaje real basado en lo que pasa en pantalla (sin inflar por Dragón gratis).
      3. `gancho_real`: frase corta y literal con acción concreta (<=34 chars, sin apodos poéticos ni humo de IA).
      4. `cta_cierre`: pregunta corta de debate contextual sobre la jugada (<=34 chars, sin emojis).
      5. `titulo_corto` y `descripcion`: copy natural basado en lo que realmente se ve.
    """
    if not isinstance(corte, dict):
        return corte

    dur_total = max(1.0, float(duracion_total or 0.0))
    ini_actual = max(0.0, float(corte.get("inicio", 0.0)))
    fin_actual = min(dur_total, max(ini_actual + 4.0, float(corte.get("fin", ini_actual + 10.0))))

    momentos = [float(m) for m in (corte.get("momentos") or []) if m is not None]
    primer_ev = min(momentos) if momentos else (ini_actual + max(2.0, (fin_actual - ini_actual) * 0.45))
    ultimo_ev = max(momentos) if momentos else (fin_actual - max(2.0, (fin_actual - ini_actual) * 0.25))

    # Ventana amplia de inspección: hasta 25 s antes del primer evento y 15 s después del último (máx 72 s).
    win_ini = max(0.0, min(ini_actual, primer_ev - 25.0))
    win_fin = min(dur_total, max(fin_actual, ultimo_ev + 15.0))
    if win_fin - win_ini > 72.0:
        centro = (primer_ev + ultimo_ev) / 2.0
        win_ini = max(0.0, centro - 36.0)
        win_fin = min(dur_total, win_ini + 72.0)
    if win_fin - win_ini < 6.0:
        return corte

    champ = str(corte.get("champion") or corte.get("campeon") or "Campeón").strip()
    ev_obj = corte.get("evento") if isinstance(corte.get("evento"), dict) else {}
    tipo_ev = str(corte.get("tipo_evento") or ev_obj.get("resumen") or ev_obj.get("etiqueta") or "Jugada").strip()
    victimas = [str(v).strip() for v in (corte.get("victimas") or ev_obj.get("victimas") or []) if str(v).strip()]
    rel_ini_ev = round(max(0.0, primer_ev - win_ini), 1)
    rel_fin_ev = round(max(rel_ini_ev, ultimo_ev - win_ini), 1)
    dialogo_txt = re.sub(r"\s+", " ", str(dialogo or "")).strip()[:240]

    try:
        import cache_analisis as _cache_analisis
    except Exception:
        _cache_analisis = None

    clave_v3 = None
    respuesta = None
    tiempos = None
    grilla = None
    if usar_cache and _cache_analisis is not None:
        clave_v3 = _cache_analisis.clave_analisis(
            "vision_v3",
            video_path,
            win_ini,
            win_fin,
            extra={"champ": champ, "tipo": tipo_ev, "dialogo": dialogo_txt[:120]},
            version=1,
        )
        hit = _cache_analisis.cargar_cache_analisis(clave_v3)
        if (
            isinstance(hit, dict)
            and isinstance(hit.get("respuesta"), dict)
            and hit["respuesta"]
            and isinstance(hit.get("tiempos"), list)
            and len(hit["tiempos"]) >= 2
        ):
            respuesta = hit["respuesta"]
            tiempos = [float(t) for t in hit["tiempos"]]
            print(f"⚡ Vision V3 (caché) para '{champ} - {tipo_ev}'.")

    if respuesta is None:
        provs_cfg = (config.get("proveedores") or {}) if isinstance(config, dict) else {}
        gemini_key = str(provs_cfg.get("gemini") or "").strip() or _leer_clave_proveedor("gemini", "GEMINI_API_KEY")
        cf_account = str(provs_cfg.get("cloudflare_account") or "").strip() or _leer_clave_proveedor("cloudflare_account", "CLOUDFLARE_ACCOUNT_ID")
        cf_token = str(provs_cfg.get("cloudflare_token") or "").strip() or _leer_clave_proveedor("cloudflare_token", "CLOUDFLARE_API_TOKEN")
        if not gemini_key and not (cf_account and cf_token):
            return corte

        tmp_dir = CACHE_DIR / "vision_v3"
        grilla_path = tmp_dir / f"v3_{Path(video_path).stem}_{int(round(win_ini))}_{int(round(win_fin))}.jpg"
        grilla, tiempos = extraer_grilla_vision_pelea(video_path, win_ini, win_fin, grilla_path, paso_s=2.0, ancho_celda=360)
        if grilla is None or len(tiempos) < 2:
            return corte

    if respuesta is None:
        ejemplos_g_txt = "'ulteo con wukong a 4 personas', 'zaahen vs malphite', 'tiro tp para flanquear y pasa esto'"
        ejemplos_c_txt = "'¿Adivinás el elo de este top?', '¿Por qué no flasheó ahí?', 'Decime que esto está balanceado', 'Y encima me pingueaban'"
        if banco_estilo is not None:
            try:
                _ej = banco_estilo.obtener_ejemplos_estilo(n_ganchos=5, n_ctas=6)
                if _ej.get("ganchos"):
                    ejemplos_g_txt = ", ".join(repr(x) for x in _ej["ganchos"])
                if _ej.get("ctas"):
                    ejemplos_c_txt = ", ".join(repr(x) for x in _ej["ctas"])
            except Exception:
                pass

        prompt = (
            "Sos un editor experto de TikTok/Shorts de League of Legends (elo Master/Challenger LAS, español rioplatense natural).\n"
            f"La grilla muestra {len(tiempos)} cuadros numerados #0..#{len(tiempos) - 1} tomados cada 2 segundos "
            f"(de +0s a +{round(tiempos[-1] - win_ini, 0):.0f}s).\n"
            f"Datos de contexto: Campeón={champ} | Evento={tipo_ev}"
            + (f" | Rivales={', '.join(victimas[:3])}" if victimas else "")
            + f" | Kills/eventos entre +{rel_ini_ev}s y +{rel_fin_ev}s."
            + (f"\nVoz del streamer: {dialogo_txt}" if dialogo_txt else "")
            + "\n\nAnalizá VISUALMENTE los cuadros y devolvé ÚNICAMENTE un JSON válido con estas claves:\n"
            "1. `frame_inicio` (int): cuadro donde arranca realmente el engage, el setup, el TP o el tradeo previo "
            "(retrocedé los frames necesarios para que se entienda la jugada completa, sin dejar caminata vacía de base).\n"
            "2. `frame_fin` (int): cuadro donde termina la pelea, el escape o la reacción final (sin cortar el desenlace, "
            "evitando backeo largo o tienda).\n"
            "3. `score_visual` (float 1.0 a 10.0): puntuá SOLO por lo que ves en pantalla:\n"
            "   - 8.5-10.0: outplay mecánico 1v1/1v2, sobrevivir con poca vida, ulti a 3-4 personas, dive limpio o robo real peleado.\n"
            "   - 6.5-8.4: buena kill, tradeo claro o teamfight entretenida.\n"
            "   - 1.0-6.0: kill rutinaria 3v1 sin gracia, o un Dragón/Barón hecho gratis sin outplay real (NO infles el puntaje por haber un Dragón).\n"
            "4. `gancho_real` (str, máx 34 chars, SIN emojis): frase corta, directa y literal con ACCIÓN concreta que viste. "
            f"Ejemplos reales de estilo del canal (NO copiar literal, imitar el tono): {ejemplos_g_txt}. "
            "PROHIBIDO apodos poéticos o literarios (ej. 'K'Sante, el solitario', 'El rey de top') y clichés de IA ('épico', 'bestial', 'increíble', 'esto se descontroló').\n"
            "5. `cta_cierre` (str, máx 34 chars, SIN emojis): cierre corto ESPECÍFICO sobre esta jugada usando uno de estos "
            "4 disparadores (rotá entre ellos): debate de elo/ego, señalar un error puntual del rival, polémica de balance del campeón, "
            "o remate seco/irónico sin pregunta forzada. "
            f"Ejemplos reales de estilo (NO copiar literal): {ejemplos_c_txt}. "
            "PROHIBIDO formato encuesta ('¿1 o 2?', '¿A o B?', 'Nota del 1 al 10', '¿Lo peleabas o te ibas?').\n"
            "6. `titulo_corto` (str, máx 50 chars): título natural para YouTube/archivo.\n"
            "7. `descripcion` (str, 1 oración corta): qué pasa visualmente en la jugada.\n\n"
            'Formato JSON exacto: {"frame_inicio": 0, "frame_fin": '
            + str(len(tiempos) - 1)
            + ', "score_visual": 7.5, "gancho_real": "...", "cta_cierre": "...", "titulo_corto": "...", "descripcion": "..."}'
        )

        catalogo = _construir_catalogo_ia()
        contenido = [_parte_texto(prompt), _parte_imagen(grilla)]

        for ronda_v3 in (1, 2):
            claves_v3_429: list[tuple] = []
            # 1) Principal: Gemini (gemini-3.6-flash primero, luego gemini-3.5-flash-lite)
            if gemini_key and not _llm_bloqueado(("gemini",)):
                prov_gem = dict(catalogo["gemini"])
                prov_gem["key"] = gemini_key
                modelos_gem = list(dict.fromkeys(
                    ["gemini-3.6-flash", "gemini-3.5-flash-lite"]
                    + list(prov_gem.get("vision_models") or GEMINI_MODELS)
                ))
                for modelo in modelos_gem:
                    if _llm_bloqueado(("gemini",)):
                        break
                    if _ENFRIAMIENTO_429.en_enfriamiento(("gemini", modelo), nombre_log=f"gemini/{modelo}"):
                        claves_v3_429.append(("gemini", modelo))
                        continue
                    if _llm_bloqueado(("gemini", modelo)):
                        continue
                    for intento_red in (1, 2):
                        try:
                            texto, _motivo, tok = _llm_http_chat(prov_gem, modelo, contenido, 0.25, 2048, 35.0, thinking_budget=0)
                            if texto and texto.strip():
                                _ENFRIAMIENTO_429.registrar_exito(("gemini", modelo))
                                _registrar_uso(prov_gem, modelo, tok or 2000)
                                datos = extraer_json(texto)
                                if isinstance(datos, list) and datos and isinstance(datos[0], dict):
                                    respuesta = datos[0]
                                    print(f"👁️ Vision V3 (gemini/{modelo}) analizó '{champ} - {tipo_ev}'.")
                                    break
                            break
                        except urllib.error.HTTPError as e:
                            try:
                                det_v3 = e.read().decode("utf-8", errors="replace")
                            except Exception:
                                det_v3 = ""
                            if es_error_429_o_cuota(e.code, det_v3):
                                _ENFRIAMIENTO_429.registrar_429(
                                    ("gemini", modelo),
                                    cuerpo=det_v3,
                                    retry_after=_llm_espera_429(e, det_v3),
                                    nombre_log=f"gemini/{modelo}",
                                )
                                claves_v3_429.append(("gemini", modelo))
                            else:
                                print(f"⚠️ Vision V3 (gemini/{modelo}) falló: HTTP {e.code}")
                                if e.code == 404:
                                    _llm_bloquear(("gemini", modelo))
                                elif e.code in (401, 403):
                                    _llm_bloquear(("gemini",))
                            break
                        except (OSError, TimeoutError) as e:
                            if intento_red == 1:
                                print(f"⚠️ Vision V3 (gemini/{modelo}) timeout/red ({e}); reintentando una vez...")
                                continue
                            print(f"⚠️ Vision V3 (gemini/{modelo}) falló por red/timeout: {e}")
                            break
                        except Exception as e:
                            print(f"⚠️ Vision V3 (gemini/{modelo}) falló: {e}")
                            break
                    if respuesta or _llm_bloqueado(("gemini",)):
                        break

            # 2) Respaldo automático: Cloudflare Workers AI (@cf/meta/llama-4-scout-17b-16e-instruct)
            if not respuesta and cf_account and cf_token and not _llm_bloqueado(("cloudflare",)):
                prov_cf = dict(catalogo["cloudflare"])
                prov_cf["base_url"] = f"https://api.cloudflare.com/client/v4/accounts/{cf_account}/ai/v1"
                prov_cf["key"] = cf_token
                modelos_cf = list(prov_cf.get("vision_models") or ["@cf/meta/llama-4-scout-17b-16e-instruct"])
                for modelo in modelos_cf:
                    if _llm_bloqueado(("cloudflare",)):
                        break
                    if _ENFRIAMIENTO_429.en_enfriamiento(("cloudflare", modelo), nombre_log=f"cloudflare/{modelo}"):
                        claves_v3_429.append(("cloudflare", modelo))
                        continue
                    if _llm_bloqueado(("cloudflare", modelo)):
                        continue
                    for intento_red in (1, 2):
                        try:
                            texto, _motivo, tok = _llm_http_chat(prov_cf, modelo, contenido, 0.25, 1500, 35.0)
                            if texto and texto.strip():
                                _ENFRIAMIENTO_429.registrar_exito(("cloudflare", modelo))
                                _registrar_uso(prov_cf, modelo, tok or 2000)
                                datos = extraer_json(texto)
                                if isinstance(datos, list) and datos and isinstance(datos[0], dict):
                                    respuesta = datos[0]
                                    print(f"👁️ Vision V3 respaldo (cloudflare/{modelo}) analizó '{champ} - {tipo_ev}'.")
                                    break
                            break
                        except urllib.error.HTTPError as e:
                            try:
                                det_cf = e.read().decode("utf-8", errors="replace")
                            except Exception:
                                det_cf = ""
                            if es_error_429_o_cuota(e.code, det_cf):
                                _ENFRIAMIENTO_429.registrar_429(
                                    ("cloudflare", modelo),
                                    cuerpo=det_cf,
                                    retry_after=_llm_espera_429(e, det_cf),
                                    nombre_log=f"cloudflare/{modelo}",
                                )
                                claves_v3_429.append(("cloudflare", modelo))
                            else:
                                print(f"⚠️ Vision V3 respaldo (cloudflare/{modelo}) falló: HTTP {e.code}")
                                if e.code in (401, 403):
                                    _llm_bloquear(("cloudflare",))
                            break
                        except (OSError, TimeoutError) as e:
                            if intento_red == 1:
                                print(f"⚠️ Vision V3 respaldo (cloudflare/{modelo}) timeout/red ({e}); reintentando una vez...")
                                continue
                            print(f"⚠️ Vision V3 respaldo (cloudflare/{modelo}) falló por red/timeout: {e}")
                            break
                        except Exception as e:
                            print(f"⚠️ Vision V3 respaldo (cloudflare/{modelo}) falló: {e}")
                            break
                    if respuesta or _llm_bloqueado(("cloudflare",)):
                        break

            if respuesta:
                break
            if ronda_v3 == 1 and claves_v3_429:
                cl_prox, rest_s, es_diario = _ENFRIAMIENTO_429.proximo_a_liberarse(claves_v3_429)
                if cl_prox is not None and rest_s > 0:
                    nombre_prox = "/".join(str(x) for x in cl_prox)
                    if es_diario and rest_s > _ENFRIAMIENTO_429.max_s:
                        print(
                            f"⚠️ Vision V3: todos los modelos agotaron su cuota diaria (próximo: "
                            f"{nombre_prox} en {int(round(rest_s / 60.0))} min)."
                        )
                        break
                    print(
                        f"⏳ Vision V3: todos los modelos en enfriamiento por 429; "
                        f"esperando {int(round(rest_s))} s a que se libere {nombre_prox}..."
                    )
                    time.sleep(rest_s)
                    continue
            break

        if grilla is not None:
            try:
                grilla.unlink(missing_ok=True)
            except OSError:
                pass

        if not respuesta:
            return corte

        if usar_cache and _cache_analisis is not None and clave_v3 is not None:
            _cache_analisis.guardar_cache_analisis(
                clave_v3,
                {"respuesta": respuesta, "tiempos": [float(t) for t in tiempos]},
            )

    # 1) Ajuste de tiempos con márgenes seguros sin cortar eventos reales del logger
    try:
        idx_ini = max(0, min(len(tiempos) - 1, int(respuesta.get("frame_inicio", 0))))
        idx_fin = max(idx_ini + 1, min(len(tiempos) - 1, int(respuesta.get("frame_fin", len(tiempos) - 1))))
        nuevo_ini = max(0.0, tiempos[idx_ini] - float(margen_inicio_s))
        nuevo_fin = min(dur_total, tiempos[idx_fin] + float(margen_fin_s))
        # Nunca perder el evento real registrado por el logger
        nuevo_ini = min(nuevo_ini, max(0.0, primer_ev - 5.0))
        nuevo_fin = max(nuevo_fin, min(dur_total, ultimo_ev + 3.5))
        nuevo_ini = max(0.0, nuevo_ini)
        nuevo_fin = min(dur_total, max(nuevo_ini + 10.0, nuevo_fin))

        es_tf = bool(corte.get("es_teamfight"))
        tope_tf = float((config or {}).get("duracion_max_teamfight") or DURACION_MAX_TEAMFIGHT)
        tope_base = float(duracion_tope_efectivo(config or {}))
        tope_clip = max(tope_base, tope_tf) if es_tf else max(tope_base, float(corte.get("tope_duracion") or tope_base))
        if nuevo_fin - nuevo_ini > tope_clip:
            nuevo_ini = max(0.0, nuevo_fin - tope_clip)

        corte["inicio"] = round(nuevo_ini, 3)
        corte["fin"] = round(nuevo_fin, 3)
        corte["t_start"] = corte["inicio"]
        corte["t_end"] = corte["fin"]
        corte["ya_tiene_margen"] = True
        corte["margen_aplicado"] = True
    except (TypeError, ValueError):
        pass

    # 2) Puntaje visual real
    sc_vis = _parsear_score(respuesta.get("score_visual"))
    if sc_vis is not None:
        sc_vis = round(max(1.0, min(10.0, float(sc_vis))), 1)
        corte["score_vision"] = sc_vis
        corte["score"] = sc_vis

    # 3) Gancho natural, CTA contextual, título y descripción desde lo que vio Vision
    def _limpiar_txt_v3(s: str, max_len: int) -> str:
        t = re.sub(r"#\S+", "", str(s or "")).strip().strip('"\'')
        t = re.sub(r"\s+", " ", t).strip()
        if len(t) > max_len:
            corte_s = t[:max_len]
            sp = corte_s.rfind(" ")
            t = corte_s[:sp].rstrip(" ,;:-") if sp >= 10 else corte_s.rstrip(" ,;:-")
        return t

    gancho_v3 = _limpiar_txt_v3(respuesta.get("gancho_real") or "", 34)
    cta_v3 = _limpiar_txt_v3(respuesta.get("cta_cierre") or "", 36)
    titulo_v3 = _limpiar_txt_v3(respuesta.get("titulo_corto") or "", 52)
    desc_v3 = _limpiar_txt_v3(respuesta.get("descripcion") or "", 220)

    if gancho_v3:
        corte["gancho_overlay"] = gancho_v3
        corte["texto_portada"] = gancho_v3
        ganchos_exist = [g for g in (corte.get("ganchos") or []) if str(g).strip() and str(g).strip().lower() != gancho_v3.lower()]
        corte["ganchos"] = [gancho_v3] + ganchos_exist[:2]
    if cta_v3:
        corte["cta_overlay"] = cta_v3
        corte["cta"] = cta_v3
    if titulo_v3:
        corte["titulo_corto"] = titulo_v3
        corte["titulo"] = titulo_v3
    elif gancho_v3:
        corte["titulo_corto"] = gancho_v3
        corte["titulo"] = gancho_v3
    if desc_v3:
        corte["descripcion"] = desc_v3
        corte["razon"] = desc_v3

    corte["refinado_vision"] = True
    return corte


def _parsear_score(valor) -> float | None:
    """Interpreta el campo 'score' de la IA (número, texto tipo '8/10', etc.)."""
    if valor is None:
        return None
    if isinstance(valor, bool):
        return None
    if isinstance(valor, (int, float)):
        return float(valor)
    m = re.search(r"\d+(?:[.,]\d+)?", str(valor))
    if not m:
        return None
    try:
        return float(m.group().replace(",", "."))
    except ValueError:
        return None


