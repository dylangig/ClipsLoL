"""banco_estilo.py — Banco local de ganchos y CTAs reales para ClipsLoL (V3).

Combina 3 fuentes en App/banco_estilo.json:
  1. `ejemplos_usuario`: ganchos y CTAs que vos mismo editás/aplicás en Galería (máxima prioridad).
  2. `investigados`: patrones reales destilados con `yt-dlp` + IA desde canales referentes de Toplane
     (@Werlyb, @AloisNL, @Th3Antonio, @Makkro, @Aatreuslol).
  3. `base`: base inicial curada en español rioplatense (cero formato encuesta 1/2 o A/B).

Uso CLI para investigar y actualizar el banco:
    python banco_estilo.py --investigar
    python banco_estilo.py --investigar --canales @Werlyb,@AloisNL,@Th3Antonio,@Makkro,@Aatreuslol --max 40
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from datetime import datetime
from pathlib import Path

from config_utils import BASE_DIR, SUBPROCESS_CREATIONFLAGS, _cargar_config_seguro

BANCO_ESTILO_PATH = Path(os.environ.get("BANCO_ESTILO_PATH") or (BASE_DIR / "banco_estilo.json"))

CANALES_DEFECTO = [
    "@Werlyb",
    "@AloisNL",
    "@Th3Antonio",
    "@Makkro",
    "@Aatreuslol",
]

BASE_GANCHOS_CURADOS = [
    "¿Acá me regalé o el jungla durmió?",
    "¿Qué elo le das a esto?",
    "¿Skill issue o champ roto?",
    "¿La peleabas o te ibas?",
    "¿Flasheabas ahí o te la bancabas?",
    "¿Así juegan los masters de LAS?",
    "¿Divear a 1 de vida o baitear?",
    "¿Me regalé o fue puro spacing?",
    "¿Culpa mía o del jungla?",
    "5 contra mí y no me matan.",
]

BASE_CTAS_CURADOS = [
    # Debate bando A vs. B
    "¿Acá me regalé o el jungla durmió?",
    "¿Skill issue o champ roto?",
    "¿La peleabas o te ibas?",
    "¿Flasheabas ahí o te la bancabas?",
    "¿Gap de top o pura suerte?",
    "¿Está roto o fue puro spacing?",
    # Elo / ego
    "¿Qué elo le das a esto?",
    "¿Adivinás el elo de este top?",
    "¿Qué elo es este jungla?",
    # Error puntual del rival / culpas
    "¿Qué estaba haciendo el jungla?",
    "¿Por qué no flasheó ahí?",
    "¿En qué pensaba al divear?",
    "¿A quién le echás la culpa acá?",
    # Polémica de balance
    "¿Para cuándo el nerf a esto?",
    "Decime que esto está balanceado",
    # Remate seco / irónico
    "Y encima me pingueaban",
]

BASE_MINIATURAS_CURADOS = [
    "BUILD ROTA",
    "DAÑO ABSURDO",
    "1V9 PURO",
    "¿ESTÁ ROTO?",
    "NO ME TOCAN",
    "FULL AP",
    "SOLOKILL LVL 3",
    "¿COUNTER REAL?",
    "EL GAP FINAL",
    "INMATABLE",
]


def _limpiar_frase(texto: str, max_len: int = 36) -> str:
    s = re.sub(r"#\S+", "", str(texto or "")).strip().strip("\"'«»“”‘’")
    s = re.sub(r"^\s*(?:\d+[\.\)\-:]\s+|[-*•]\s+)", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    # Quitar emojis Unicode básicos
    s = "".join(ch for ch in s if ord(ch) < 0x1F000)
    s = re.sub(r"\s+", " ", s).strip()
    if len(s) > max_len:
        corte = s[:max_len]
        idx = corte.rfind(" ")
        s = corte[:idx].rstrip(",;:-") if idx >= 10 else corte.rstrip(",;:-")
    return s


def _es_cta_encuesta_generica(texto: str) -> bool:
    low = str(texto or "").lower()
    prohibidos = (
        "1 o 2",
        "a o b",
        "a, b o c",
        "nota del 1 al 10 abajo",
        "votá abajo",
        "vota abajo",
        "comentá abajo",
        "comenta abajo",
        "seguime para más",
        "seguime para mas",
        "suscribite para más",
        "suscribite para mas",
    )
    return any(p in low for p in prohibidos)


def _es_gancho_plano_o_pasivo(texto: str) -> bool:
    low = str(texto or "").strip().lower()
    if not low:
        return True
    if any(p in low for p in ("seguime para más", "seguime para mas", "suscribite para", "streams en vivo")):
        return True
    # Rechazar descripciones planas tipo "Campeón vs Campeón" (sin tensión ni pregunta)
    if re.fullmatch(r"[a-záéíóúñ'\s]{2,20}\s+vs\.?\s+[a-záéíóúñ'\s]{2,24}(?:\s+en\s+\w+)?\.?", low):
        return True
    return False


def _estructura_vacia() -> dict:
    return {
        "actualizado": "",
        "canales": list(CANALES_DEFECTO),
        "perfil_voz": {
            "tono": "mixto",
            "muletillas": "",
            "campeones_main": [],
        },
        "ejemplos_usuario": {
            "ganchos": [],
            "ctas": [],
            "miniaturas": [],
            "referencias": [],
        },
        "investigados": {
            "ganchos": [],
            "ctas": [],
            "miniaturas": [],
            "titulos_referencia": [],
            "portadas_referencia": [],
            "insights_portadas": "",
        },
        "rendimiento_propio": {
            "actualizado": "",
            "top_titulos": [],
        },
        "base": {
            "ganchos": list(BASE_GANCHOS_CURADOS),
            "ctas": list(BASE_CTAS_CURADOS),
            "miniaturas": list(BASE_MINIATURAS_CURADOS),
        },
    }


def cargar_banco_estilo(path: Path | None = None) -> dict:
    ruta = Path(path) if path is not None else BANCO_ESTILO_PATH
    data = _estructura_vacia()
    if ruta.exists():
        try:
            raw = json.loads(ruta.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                data["actualizado"] = str(raw.get("actualizado") or "")
                if isinstance(raw.get("canales"), list) and raw["canales"]:
                    data["canales"] = [str(c).strip() for c in raw["canales"] if str(c).strip()]
                if isinstance(raw.get("perfil_voz"), dict):
                    pv = raw["perfil_voz"]
                    tono_val = str(pv.get("tono") or "mixto").strip().lower()
                    if tono_val not in ("mixto", "tryhard", "humor", "picante"):
                        tono_val = "mixto"
                    data["perfil_voz"]["tono"] = tono_val
                    data["perfil_voz"]["muletillas"] = str(pv.get("muletillas") or "").strip()
                    cm = pv.get("campeones_main")
                    if isinstance(cm, list):
                        data["perfil_voz"]["campeones_main"] = [str(x).strip() for x in cm if str(x).strip()]
                    elif isinstance(cm, str) and cm.strip():
                        data["perfil_voz"]["campeones_main"] = [x.strip() for x in cm.split(",") if x.strip()]
                for sec in ("ejemplos_usuario", "investigados", "base"):
                    if isinstance(raw.get(sec), dict):
                        for k in data[sec]:
                            if k == "portadas_referencia":
                                if isinstance(raw[sec].get(k), list):
                                    limpias_p: list[dict] = []
                                    for item in raw[sec][k]:
                                        if not isinstance(item, dict):
                                            continue
                                        vid = str(item.get("video_id") or "").strip()
                                        turl = str(item.get("thumbnail_url") or "").strip()
                                        tit = str(item.get("titulo") or "").strip()
                                        if not (tit or vid or turl):
                                            continue
                                        try:
                                            vistas_i = int(item.get("vistas") or 0)
                                        except (TypeError, ValueError):
                                            vistas_i = 0
                                        limpias_p.append({
                                            "canal": str(item.get("canal") or "").strip(),
                                            "titulo": tit,
                                            "vistas": max(0, vistas_i),
                                            "video_id": vid,
                                            "thumbnail_url": turl,
                                            "archivo_local": str(item.get("archivo_local") or "").strip(),
                                        })
                                    data[sec][k] = limpias_p[:18]
                            elif k == "insights_portadas":
                                data[sec][k] = str(raw[sec].get(k) or "").strip()
                            elif isinstance(raw[sec].get(k), list):
                                data[sec][k] = [str(x).strip() for x in raw[sec][k] if str(x).strip()]
                if isinstance(raw.get("rendimiento_propio"), dict):
                    rp = raw["rendimiento_propio"]
                    data["rendimiento_propio"]["actualizado"] = str(rp.get("actualizado") or "")
                    if isinstance(rp.get("top_titulos"), list):
                        limpios_rp = []
                        for item in rp["top_titulos"]:
                            if isinstance(item, dict) and str(item.get("titulo") or "").strip():
                                limpios_rp.append({
                                    "titulo": str(item["titulo"]).strip(),
                                    "vistas": int(item.get("vistas") or 0),
                                    "likes": int(item.get("likes") or 0),
                                })
                        data["rendimiento_propio"]["top_titulos"] = limpios_rp[:20]
        except Exception:
            pass
    if not data["base"]["ganchos"]:
        data["base"]["ganchos"] = list(BASE_GANCHOS_CURADOS)
    if not data["base"]["ctas"]:
        data["base"]["ctas"] = list(BASE_CTAS_CURADOS)
    if not data["base"]["miniaturas"]:
        data["base"]["miniaturas"] = list(BASE_MINIATURAS_CURADOS)
    return data


def guardar_banco_estilo(data: dict, path: Path | None = None) -> Path:
    ruta = Path(path) if path is not None else BANCO_ESTILO_PATH
    ruta.parent.mkdir(parents=True, exist_ok=True)
    tmp = ruta.with_name(ruta.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, ruta)
    return ruta


def registrar_ejemplo_usuario(gancho: str = "", cta: str = "", path: Path | None = None) -> dict:
    """Guarda ganchos/CTAs editados manualmente por el usuario (máx. 60 c/u, prioridad máxima)."""
    data = cargar_banco_estilo(path)
    cambio = False

    g = _limpiar_frase(gancho, max_len=34)
    if g and len(g) >= 6:
        lst = data["ejemplos_usuario"]["ganchos"]
        lst = [x for x in lst if x.lower() != g.lower()]
        lst.insert(0, g)
        data["ejemplos_usuario"]["ganchos"] = lst[:60]
        cambio = True

    c = _limpiar_frase(cta, max_len=36)
    if c and len(c) >= 6 and not _es_cta_encuesta_generica(c):
        lst_c = data["ejemplos_usuario"]["ctas"]
        lst_c = [x for x in lst_c if x.lower() != c.lower()]
        lst_c.insert(0, c)
        data["ejemplos_usuario"]["ctas"] = lst_c[:60]
        cambio = True

    if cambio:
        data["actualizado"] = datetime.now().isoformat(timespec="seconds")
        try:
            guardar_banco_estilo(data, path)
        except Exception:
            pass
    return data


def _mezclar_prioridad(usuario: list[str], investigados: list[str], base: list[str], n: int) -> list[str]:
    """Combina ejemplos dando prioridad a los del usuario, luego investigados y luego base."""
    out: list[str] = []
    vistos: set[str] = set()

    def _tomar(pool: list[str], limite: int, barajar: bool) -> None:
        copia = [str(x).strip() for x in (pool or []) if str(x).strip()]
        if barajar and len(copia) > 1:
            random.shuffle(copia)
        agregados = 0
        for item in copia:
            low = item.lower()
            if low in vistos:
                continue
            vistos.add(low)
            out.append(item)
            agregados += 1
            if agregados >= limite or len(out) >= n:
                break

    # Hasta 3 del usuario (siempre los más recientes/preferidos), luego investigados, luego base
    _tomar(usuario, min(3, n), barajar=False)
    if len(out) < n:
        _tomar(investigados, n - len(out), barajar=True)
    if len(out) < n:
        _tomar(base, n - len(out), barajar=True)
    return out[:n]


def obtener_historial_copy_reciente(base_dir: Path | str | None = None, limite: int = 30) -> dict:
    """Wrapper reutilizable hacia titulos_ia.obtener_historial_copy_reciente."""
    try:
        import titulos_ia as _ti
        return _ti.obtener_historial_copy_reciente(
            base_dir=base_dir if base_dir is not None else BASE_DIR,
            limite=limite,
        )
    except Exception:
        return {"titulos": [], "ganchos": [], "ctas": [], "campeones": [], "patrones": [], "angulos": []}


def obtener_pesos_analytics(base_dir: Path | str | None = None) -> dict:
    """Pesos suaves derivados de los CSV de analytics importados (neutros si no hay datos)."""
    try:
        import analytics_csv as _ac
        return _ac.obtener_pesos_analytics(base_dir=base_dir)
    except Exception:
        return {
            "hay_datos": False, "n": 0, "pesos_angulo": {}, "pesos_gancho": {},
            "pesos_campeon": {}, "duracion_ideal_max_s": None,
        }


def seleccionar_gancho(
    candidatos: list[str] | None = None,
    historial: dict | None = None,
    base_dir: Path | str | None = None,
    categoria: str = "solokill",
    campeon: str = "",
    contexto: str = "",
    path: Path | None = None,
    usados: set | list | None = None,
) -> str:
    """Selecciona un gancho del banco o de `candidatos` evitando repeticiones y rotando ángulos."""
    pool_cands = list(candidatos) if candidatos else obtener_pool_ganchos_fallback(path=path)
    try:
        import titulos_ia as _ti
        return _ti.seleccionar_gancho(
            candidatos=pool_cands,
            historial=historial,
            base_dir=base_dir if base_dir is not None else BASE_DIR,
            categoria=categoria,
            campeon=campeon,
            contexto=contexto,
            usados=usados,
            pesos_analytics=obtener_pesos_analytics(base_dir),
        )
    except Exception:
        return pool_cands[0] if pool_cands else "Esto se descontroló en segundos."


def obtener_ejemplos_estilo(
    n_ganchos: int = 6,
    n_ctas: int = 8,
    path: Path | None = None,
    base_dir: Path | str | None = None,
    evitar_recientes: bool = True,
) -> dict:
    """Devuelve {'ganchos': [...], 'ctas': [...]} seleccionados dinámicamente para inyectar en prompts."""
    data = cargar_banco_estilo(path)
    recientes_low: set[str] = set()
    if evitar_recientes:
        try:
            hist = obtener_historial_copy_reciente(base_dir=base_dir, limite=15)
            recientes_low = {
                str(x).strip().lower()
                for x in (list(hist.get("ganchos") or []) + list(hist.get("titulos") or []) + list(hist.get("ctas") or []))
                if str(x).strip()
            }
        except Exception:
            recientes_low = set()

    def _filtrar_pool(lista: list[str]) -> list[str]:
        if not recientes_low:
            return lista
        filtrada = [x for x in (lista or []) if str(x).strip().lower() not in recientes_low]
        return filtrada if filtrada else list(lista or [])

    ganchos = _mezclar_prioridad(
        _filtrar_pool(data["ejemplos_usuario"]["ganchos"]),
        _filtrar_pool(data["investigados"]["ganchos"]),
        _filtrar_pool(data["base"]["ganchos"]),
        n_ganchos,
    )
    ctas = _mezclar_prioridad(
        _filtrar_pool(data["ejemplos_usuario"]["ctas"]),
        _filtrar_pool(data["investigados"]["ctas"]),
        _filtrar_pool(data["base"]["ctas"]),
        n_ctas,
    )
    return {"ganchos": ganchos, "ctas": ctas}


def obtener_pool_ganchos_fallback(path: Path | None = None) -> list[str]:
    """Pool de ganchos de debate/tensión para fallback local (sin frases pasivas ni 'Campeón vs Campeón')."""
    data = cargar_banco_estilo(path)
    pool = (
        list(data["ejemplos_usuario"]["ganchos"])
        + list(data["investigados"]["ganchos"])
        + list(data["base"]["ganchos"])
    )
    out: list[str] = []
    vistos: set[str] = set()
    for g in pool:
        g2 = _limpiar_frase(g, max_len=34)
        if not g2 or _es_gancho_plano_o_pasivo(g2):
            continue
        if g2.lower() not in vistos:
            vistos.add(g2.lower())
            out.append(g2)
    return out


def obtener_pool_ctas_fallback(path: Path | None = None) -> list[str]:
    """Pool completo de CTAs naturales (sin encuestas genéricas) para fallback local."""
    data = cargar_banco_estilo(path)
    pool = (
        list(data["ejemplos_usuario"]["ctas"])
        + list(data["investigados"]["ctas"])
        + list(data["base"]["ctas"])
    )
    out: list[str] = []
    vistos: set[str] = set()
    for c in pool:
        c2 = _limpiar_frase(c, max_len=36)
        if not c2 or _es_cta_encuesta_generica(c2):
            continue
        if c2.lower() not in vistos:
            vistos.add(c2.lower())
            out.append(c2)
    return out


def actualizar_perfil_voz(
    tono: str = "mixto",
    muletillas: str = "",
    campeones_main: list[str] | str | None = None,
    path: Path | None = None,
) -> dict:
    """Actualiza el perfil de voz del creador/tester en banco_estilo.json."""
    data = cargar_banco_estilo(path)
    t = str(tono or "mixto").strip().lower()
    if t not in ("mixto", "tryhard", "humor", "picante"):
        t = "mixto"
    if isinstance(campeones_main, str):
        champs = [x.strip() for x in campeones_main.replace(";", ",").split(",") if x.strip()]
    elif isinstance(campeones_main, (list, tuple)):
        champs = [str(x).strip() for x in campeones_main if str(x).strip()]
    else:
        champs = list(data["perfil_voz"].get("campeones_main") or [])
    data["perfil_voz"] = {
        "tono": t,
        "muletillas": str(muletillas or "").strip(),
        "campeones_main": champs[:30],
    }
    data["actualizado"] = datetime.now().isoformat(timespec="seconds")
    guardar_banco_estilo(data, path)
    return data


def agregar_gancho_usuario(gancho: str, path: Path | None = None) -> dict:
    """Agrega un gancho personalizado del usuario al principio de la lista."""
    g = _limpiar_frase(gancho, max_len=34)
    data = cargar_banco_estilo(path)
    if not g:
        return data
    lst = [x for x in data["ejemplos_usuario"]["ganchos"] if x.lower() != g.lower()]
    lst.insert(0, g)
    data["ejemplos_usuario"]["ganchos"] = lst[:60]
    data["actualizado"] = datetime.now().isoformat(timespec="seconds")
    guardar_banco_estilo(data, path)
    return data


def eliminar_gancho_usuario(gancho: str, path: Path | None = None) -> dict:
    """Elimina un gancho de ejemplos_usuario."""
    target = str(gancho or "").strip().lower()
    data = cargar_banco_estilo(path)
    data["ejemplos_usuario"]["ganchos"] = [
        x for x in data["ejemplos_usuario"]["ganchos"] if x.strip().lower() != target
    ]
    data["actualizado"] = datetime.now().isoformat(timespec="seconds")
    guardar_banco_estilo(data, path)
    return data


def agregar_cta_usuario(cta: str, path: Path | None = None) -> dict:
    """Agrega un CTA / pregunta de cierre personalizada del usuario."""
    c = _limpiar_frase(cta, max_len=40)
    data = cargar_banco_estilo(path)
    if not c:
        return data
    lst = [x for x in data["ejemplos_usuario"]["ctas"] if x.lower() != c.lower()]
    lst.insert(0, c)
    data["ejemplos_usuario"]["ctas"] = lst[:60]
    data["actualizado"] = datetime.now().isoformat(timespec="seconds")
    guardar_banco_estilo(data, path)
    return data


def eliminar_cta_usuario(cta: str, path: Path | None = None) -> dict:
    """Elimina un CTA de ejemplos_usuario."""
    target = str(cta or "").strip().lower()
    data = cargar_banco_estilo(path)
    data["ejemplos_usuario"]["ctas"] = [
        x for x in data["ejemplos_usuario"]["ctas"] if x.strip().lower() != target
    ]
    data["actualizado"] = datetime.now().isoformat(timespec="seconds")
    guardar_banco_estilo(data, path)
    return data


def agregar_referencia_usuario(referencia: str, path: Path | None = None) -> dict:
    """Agrega un título o ejemplo de creador referente para que la IA imite el estilo."""
    r = _limpiar_frase(referencia, max_len=90)
    data = cargar_banco_estilo(path)
    if not r:
        return data
    lst = [x for x in data["ejemplos_usuario"]["referencias"] if x.lower() != r.lower()]
    lst.insert(0, r)
    data["ejemplos_usuario"]["referencias"] = lst[:60]
    data["actualizado"] = datetime.now().isoformat(timespec="seconds")
    guardar_banco_estilo(data, path)
    return data


def eliminar_referencia_usuario(referencia: str, path: Path | None = None) -> dict:
    """Elimina una referencia de ejemplos_usuario."""
    target = str(referencia or "").strip().lower()
    data = cargar_banco_estilo(path)
    data["ejemplos_usuario"]["referencias"] = [
        x for x in data["ejemplos_usuario"]["referencias"] if x.strip().lower() != target
    ]
    data["actualizado"] = datetime.now().isoformat(timespec="seconds")
    guardar_banco_estilo(data, path)
    return data


def agregar_miniatura_usuario(texto: str, path: Path | None = None) -> dict:
    """Agrega una frase corta de miniatura (MAYÚSCULAS, <=24 chars) a ejemplos_usuario."""
    m = _limpiar_frase(texto, max_len=24).upper()
    data = cargar_banco_estilo(path)
    if not m:
        return data
    lst = [x for x in data["ejemplos_usuario"]["miniaturas"] if x.lower() != m.lower()]
    lst.insert(0, m)
    data["ejemplos_usuario"]["miniaturas"] = lst[:60]
    data["actualizado"] = datetime.now().isoformat(timespec="seconds")
    guardar_banco_estilo(data, path)
    return data


def eliminar_miniatura_usuario(texto: str, path: Path | None = None) -> dict:
    """Elimina una frase de miniatura de ejemplos_usuario."""
    target = str(texto or "").strip().lower()
    data = cargar_banco_estilo(path)
    data["ejemplos_usuario"]["miniaturas"] = [
        x for x in data["ejemplos_usuario"]["miniaturas"] if x.strip().lower() != target
    ]
    data["actualizado"] = datetime.now().isoformat(timespec="seconds")
    guardar_banco_estilo(data, path)
    return data


_MAPA_CAT_INVESTIGADOS = {
    "ganchos": "ganchos",
    "ctas": "ctas",
    "miniaturas": "miniaturas",
    "referencias": "titulos_referencia",
}


def eliminar_investigado(categoria: str, texto: str, path: Path | None = None) -> dict:
    """Oculta/elimina un patrón investigado de la categoría indicada."""
    clave = _MAPA_CAT_INVESTIGADOS.get(str(categoria or "").strip().lower())
    if not clave:
        raise ValueError(f"Categoría inválida: {categoria!r}")
    target = str(texto or "").strip().lower()
    data = cargar_banco_estilo(path)
    data["investigados"][clave] = [
        x for x in (data["investigados"].get(clave) or []) if str(x).strip().lower() != target
    ]
    data["actualizado"] = datetime.now().isoformat(timespec="seconds")
    guardar_banco_estilo(data, path)
    return data


def promover_investigado_a_usuario(categoria: str, texto: str, path: Path | None = None) -> dict:
    """Promueve un ítem de investigados a ejemplos_usuario y lo quita de investigados."""
    cat = str(categoria or "").strip().lower()
    if cat == "ganchos":
        agregar_gancho_usuario(texto, path=path)
    elif cat == "ctas":
        agregar_cta_usuario(texto, path=path)
    elif cat == "miniaturas":
        agregar_miniatura_usuario(texto, path=path)
    elif cat == "referencias":
        agregar_referencia_usuario(texto, path=path)
    else:
        raise ValueError(f"Categoría inválida: {categoria!r}")
    return eliminar_investigado(cat, texto, path=path)


def actualizar_canales_referencia(canales: list[str] | str, path: Path | None = None) -> dict:
    """Guarda la lista personalizada de canales de YouTube para investigar con yt-dlp."""
    data = cargar_banco_estilo(path)
    if isinstance(canales, str):
        lista = [c.strip() for c in canales.replace(";", ",").replace("\n", ",").split(",") if c.strip()]
    else:
        lista = [str(c).strip() for c in (canales or []) if str(c).strip()]
    if lista:
        data["canales"] = lista[:25]
        data["actualizado"] = datetime.now().isoformat(timespec="seconds")
        guardar_banco_estilo(data, path)
    return data


def _fmt_vistas_corto(n: int) -> str:
    v = max(0, int(n or 0))
    if v >= 1_000_000:
        return f"{v / 1_000_000:.1f}M"
    if v >= 1_000:
        return f"{v / 1_000:.1f}k"
    return str(v)


def sincronizar_top_shorts_propios(
    videos: list[dict],
    top_n: int = 8,
    min_vistas: int = 100,
    path: Path | None = None,
) -> list[dict]:
    """Cruza las métricas reales de YouTube con banco_estilo.json guardando los top títulos propios.

    No pisa ``ejemplos_usuario['referencias']``: guarda en ``rendimiento_propio['top_titulos']``
    para que los prompts de IA prioricen automáticamente el estilo que más vistas rindió.
    """
    candidatos: list[dict] = []
    vistos: set[str] = set()
    for v in (videos or []):
        if not isinstance(v, dict):
            continue
        tit_raw = str(v.get("titulo") or "").strip()
        tit_raw = re.sub(r"\s*\|\s*LoL\s*$", "", tit_raw, flags=re.IGNORECASE).strip()
        tit = _limpiar_frase(tit_raw, max_len=90)
        if not tit or len(tit) < 6:
            continue
        try:
            vistas = int(v.get("vistas") or 0)
        except (TypeError, ValueError):
            vistas = 0
        try:
            likes = int(v.get("likes") or 0)
        except (TypeError, ValueError):
            likes = 0
        key = tit.lower()
        if key in vistos:
            continue
        vistos.add(key)
        candidatos.append({"titulo": tit, "vistas": vistas, "likes": likes})

    if not candidatos:
        return []

    filtrados = [c for c in candidatos if c["vistas"] >= int(min_vistas)]
    if not filtrados:
        filtrados = [c for c in candidatos if c["vistas"] > 0]
    if not filtrados:
        return []

    filtrados.sort(key=lambda c: (c["vistas"], c["likes"]), reverse=True)
    top = filtrados[: max(1, int(top_n))]

    data = cargar_banco_estilo(path)
    ahora = datetime.now().isoformat(timespec="seconds")
    data["rendimiento_propio"] = {
        "actualizado": ahora,
        "top_titulos": top,
    }
    data["actualizado"] = ahora
    guardar_banco_estilo(data, path)
    return top


def aprender_de_mejores_clips(
    videos: list[dict],
    registro_pub: dict | None = None,
    base_dir: Path | str | None = None,
    top_n: int = 10,
    path: Path | None = None,
) -> dict:
    """Cruza los mejores Shorts de YouTube con publicaciones.json y metadata.json locales.

    Promueve ganchos y CTAs de los clips con mejor rendimiento (vistas + likes*8 + comentarios*25)
    a ``ejemplos_usuario`` en ``banco_estilo.json`` y guarda insights de campeón y duración ganadora.
    """
    raiz = Path(base_dir) if base_dir is not None else BASE_DIR
    top_tit = sincronizar_top_shorts_propios(videos, top_n=top_n, min_vistas=1, path=path)

    ordenados = [v for v in (videos or []) if isinstance(v, dict)]
    ordenados.sort(
        key=lambda v: (
            int(v.get("vistas") or 0)
            + int(v.get("likes") or 0) * 8
            + int(v.get("comentarios") or 0) * 25
        ),
        reverse=True,
    )
    mejores = ordenados[: max(1, int(top_n))]

    # Mapear video_id -> clave_clip desde publicaciones.json
    vid_a_clave: dict[str, str] = {}
    clips_reg = (registro_pub or {}).get("clips") if isinstance(registro_pub, dict) else None
    if isinstance(clips_reg, dict):
        for clave, ent in clips_reg.items():
            if not isinstance(ent, dict):
                continue
            yt = ent.get("youtube") if isinstance(ent.get("youtube"), dict) else {}
            vid = str(yt.get("youtube_id") or yt.get("video_id") or ent.get("youtube_id") or "").strip()
            if vid:
                vid_a_clave[vid] = str(clave)

    # Índice rápido clave -> metadata.json en carpetas locales de clips
    meta_por_clave: dict[str, Path] = {}
    for sub_nom in ("Clips_Publicados", "Clips_Para_Publicar", "Clips_Listos"):
        sub_dir = raiz / sub_nom
        if not sub_dir.is_dir():
            continue
        try:
            for mp in sub_dir.rglob("metadata.json"):
                meta_por_clave.setdefault(mp.parent.name, mp)
        except OSError:
            continue

    data = cargar_banco_estilo(path)
    ganchos_exist = {x.lower() for x in data["ejemplos_usuario"]["ganchos"]}
    ctas_exist = {x.lower() for x in data["ejemplos_usuario"]["ctas"]}
    ganchos_nuevos = 0
    ctas_nuevos = 0
    campeones_count: dict[str, int] = {}
    duraciones: list[float] = []

    for v in mejores:
        vid = str(v.get("id") or "").strip()
        clave = vid_a_clave.get(vid, "")
        meta_p = meta_por_clave.get(clave) if clave else None
        meta_d: dict = {}
        if meta_p is not None and meta_p.is_file():
            try:
                raw = json.loads(meta_p.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    meta_d = raw
            except Exception:
                meta_d = {}

        g_raw = str(
            meta_d.get("gancho_overlay")
            or meta_d.get("gancho")
            or meta_d.get("texto_portada")
            or v.get("titulo")
            or ""
        ).strip()
        g_raw = re.sub(r"\s*\|\s*LoL\s*$", "", g_raw, flags=re.IGNORECASE).strip()
        g = _limpiar_frase(g_raw, max_len=34)
        if g and len(g) >= 6 and not _es_gancho_plano_o_pasivo(g) and g.lower() not in ganchos_exist:
            data["ejemplos_usuario"]["ganchos"].insert(0, g)
            ganchos_exist.add(g.lower())
            ganchos_nuevos += 1

        c_raw = str(
            meta_d.get("cta_overlay")
            or meta_d.get("cta")
            or meta_d.get("comentario_youtube")
            or ""
        ).strip()
        c = _limpiar_frase(c_raw, max_len=40)
        if c and len(c) >= 6 and not _es_cta_encuesta_generica(c) and c.lower() not in ctas_exist:
            data["ejemplos_usuario"]["ctas"].insert(0, c)
            ctas_exist.add(c.lower())
            ctas_nuevos += 1

        camp = str(meta_d.get("campeon") or meta_d.get("champion") or "").strip()
        if camp:
            campeones_count[camp] = campeones_count.get(camp, 0) + 1
        try:
            dur = float(meta_d.get("duracion") or 0.0)
            if 5.0 <= dur <= 120.0:
                duraciones.append(dur)
        except (TypeError, ValueError):
            pass

    data["ejemplos_usuario"]["ganchos"] = data["ejemplos_usuario"]["ganchos"][:60]
    data["ejemplos_usuario"]["ctas"] = data["ejemplos_usuario"]["ctas"][:60]
    campeon_top = max(campeones_count.items(), key=lambda kv: kv[1])[0] if campeones_count else ""
    dur_prom = round(sum(duraciones) / len(duraciones), 1) if duraciones else None

    rp = data.setdefault("rendimiento_propio", {"actualizado": "", "top_titulos": []})
    rp["insights"] = {
        "campeon_top": campeon_top,
        "duracion_prom_s": dur_prom,
        "muestra": len(mejores),
    }
    data["actualizado"] = datetime.now().isoformat(timespec="seconds")
    guardar_banco_estilo(data, path)

    return {
        "ganchos_nuevos": ganchos_nuevos,
        "ctas_nuevos": ctas_nuevos,
        "top_titulos": len(top_tit),
        "campeon_top": campeon_top,
        "duracion_prom_s": dur_prom,
    }


def construir_bloque_estilo_prompt(
    n_ganchos: int = 5,
    n_ctas: int = 5,
    n_refs: int = 5,
    path: Path | None = None,
) -> str:
    """Arma un bloque compacto de estilo (perfil de voz + ganchos + CTAs + referencias + top propios) para prompts IA."""
    data = cargar_banco_estilo(path)
    pv = data.get("perfil_voz") or {}
    partes: list[str] = []

    tono = str(pv.get("tono") or "mixto").strip()
    muletillas = str(pv.get("muletillas") or "").strip()
    mains = [str(x).strip() for x in (pv.get("campeones_main") or []) if str(x).strip()]
    if tono or muletillas or mains:
        linea_pv = f"Perfil de voz del canal: tono={tono}"
        if muletillas:
            linea_pv += f" | muletillas/expresiones propias: {muletillas}"
        if mains:
            linea_pv += f" | campeones main: {', '.join(mains[:10])}"
        partes.append(linea_pv)

    top_propios = (data.get("rendimiento_propio") or {}).get("top_titulos") or []
    if top_propios:
        muestra_top = [
            f"{it['titulo']} ({_fmt_vistas_corto(it.get('vistas', 0))} vistas)"
            for it in top_propios[: max(3, n_refs)]
            if isinstance(it, dict) and it.get("titulo")
        ]
        if muestra_top:
            partes.append(
                "Títulos PROPIOS que más vistas rindieron en este canal (priorizar este estilo y ritmo, NO copiar literal): "
                + " | ".join(muestra_top)
            )

    ej = obtener_ejemplos_estilo(n_ganchos=n_ganchos, n_ctas=n_ctas, path=path)
    if ej.get("ganchos"):
        partes.append("Ejemplos de ganchos del canal (NO copiar literal, imitar ritmo): " + " | ".join(ej["ganchos"]))
    if ej.get("ctas"):
        partes.append("Ejemplos de CTAs/preguntas del canal: " + " | ".join(ej["ctas"]))

    refs_u = list(data.get("ejemplos_usuario", {}).get("referencias") or [])
    refs_inv = list(data.get("investigados", {}).get("titulos_referencia") or [])
    refs = (refs_u[:n_refs] + refs_inv[:max(0, n_refs - len(refs_u))])[:n_refs]
    if refs:
        partes.append("Títulos de referencia que le gustan al creador: " + " | ".join(refs))

    try:
        import titulos_ia as _ti
        hist = obtener_historial_copy_reciente(limite=12)
        evitar = (list(hist.get("titulos") or [])[-5:] + list(hist.get("ganchos") or [])[-5:])
        if evitar:
            partes.append("NO repetir ni calcar estructura de estos últimos clips: " + " | ".join(dict.fromkeys(evitar)))
            sig_ang = _ti.elegir_siguiente_angulo(hist)
            partes.append(f"Rotación de ángulo recomendada ahora: {sig_ang} (alternar entre desventaja, apuesta, error_polemica, reaccion).")
    except Exception:
        pass

    return "\n".join(partes).strip()


def construir_bloque_estilo_miniaturas(n_ejemplos: int = 6, path: Path | None = None) -> str:
    """Arma un bloque compacto (<=700 chars) con voz, frases de portada e insights para miniaturas."""
    data = cargar_banco_estilo(path)
    pv = data.get("perfil_voz") or {}
    partes: list[str] = []

    tono = str(pv.get("tono") or "mixto").strip().lower()
    muletillas = str(pv.get("muletillas") or "").strip()
    mains = [str(x).strip() for x in (pv.get("campeones_main") or []) if str(x).strip()]
    if (tono and tono != "mixto") or muletillas or mains:
        det = [f"tono={tono}"]
        if muletillas:
            det.append(f"muletillas={muletillas[:100]}")
        if mains:
            det.append(f"mains={', '.join(mains[:8])}")
        partes.append("Voz del canal: " + " | ".join(det))

    mins_u = list(data.get("ejemplos_usuario", {}).get("miniaturas") or [])
    mins_inv = list(data.get("investigados", {}).get("miniaturas") or [])
    mins_mix = _mezclar_prioridad(mins_u, mins_inv, [], max(1, int(n_ejemplos)))
    if mins_mix:
        partes.append("Frases de portada que le gustan al creador: " + " | ".join(mins_mix))

    top_propios = (data.get("rendimiento_propio") or {}).get("top_titulos") or []
    if top_propios:
        top3 = [
            f"{it['titulo']} ({_fmt_vistas_corto(it.get('vistas', 0))})"
            for it in top_propios[:3]
            if isinstance(it, dict) and it.get("titulo")
        ]
        if top3:
            partes.append("Títulos propios que más rindieron: " + " | ".join(top3))

    insights = str(data.get("investigados", {}).get("insights_portadas") or "").strip()
    if insights:
        partes.append("Estilo visual de portadas referentes: " + insights[:220])

    return "\n".join(partes).strip()[:700]


# ------------------------------------------------------------------ Investigación automática con yt-dlp + IA
def carpeta_portadas_referencia(base_dir: Path | None = None) -> Path:
    """Carpeta local donde se cachean las miniaturas top de los canales referentes."""
    raiz = Path(base_dir) if base_dir is not None else BASE_DIR
    return raiz / "cache_riot" / "portadas_referentes"


def _extraer_thumb_url(d: dict, video_id: str) -> str:
    t_directa = str(d.get("thumbnail") or "").strip()
    if t_directa:
        return t_directa
    thumbs = d.get("thumbnails")
    if isinstance(thumbs, list) and thumbs:
        for t_it in reversed(thumbs):
            if isinstance(t_it, dict) and str(t_it.get("url") or "").strip():
                return str(t_it["url"]).strip()
    if video_id:
        return f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"
    return ""


def _normalizar_url_canal(canal: str, pestana: str = "shorts") -> str:
    c = str(canal or "").strip()
    if c.startswith("http://") or c.startswith("https://"):
        return c
    if not c.startswith("@"):
        c = "@" + c
    return f"https://www.youtube.com/{c}/{pestana}"


def _resolver_ytdlp_bin() -> str | None:
    """Busca un ejecutable local de yt-dlp (PATH, BASE_DIR o junto al ejecutable)."""
    en_path = shutil.which("yt-dlp")
    if en_path:
        return en_path
    candidatos = [
        Path(BASE_DIR) / "yt-dlp.exe",
        Path(sys.executable).resolve().parent / "yt-dlp.exe",
    ]
    for cand in candidatos:
        try:
            if cand.is_file():
                return str(cand)
        except OSError:
            continue
    return None


def _extraer_playlist_plana_ytdlp(url: str, max_videos: int, timeout: int = 60) -> list[dict]:
    """Extrae entradas de una playlist/canal usando `yt_dlp` integrado (con respaldo CLI)."""
    limite = max(4, int(max_videos))
    try:
        import yt_dlp
    except ImportError:
        exe = _resolver_ytdlp_bin()
        if not exe:
            raise RuntimeError(
                "No se encontró 'yt_dlp' integrado ni 'yt-dlp' en el PATH. "
                "Actualizá Kira Clips o instalá yt-dlp."
            )
        cmd = [
            exe,
            "--flat-playlist",
            "--dump-json",
            "--no-warnings",
            "--extractor-args",
            "youtube:lang=es",
            "--add-header",
            "Accept-Language:es-AR,es;q=0.9",
            "--playlist-end",
            str(limite),
            url,
        ]
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                creationflags=SUBPROCESS_CREATIONFLAGS,
            )
        except FileNotFoundError:
            raise RuntimeError(
                "No se encontró 'yt_dlp' integrado ni 'yt-dlp' en el PATH. "
                "Actualizá Kira Clips o instalá yt-dlp."
            )
        except Exception as e:
            print(f"⚠️ Error consultando {url}: {e}")
            return []
        if proc.returncode != 0 and not (proc.stdout or "").strip():
            return []
        entradas: list[dict] = []
        for linea in (proc.stdout or "").splitlines():
            linea = linea.strip()
            if not linea or not linea.startswith("{"):
                continue
            try:
                d = json.loads(linea)
            except Exception:
                continue
            if isinstance(d, dict):
                entradas.append(d)
        return entradas

    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "ignoreerrors": True,
        "extract_flat": True,
        "skip_download": True,
        "playlistend": limite,
        "socket_timeout": min(30, int(timeout)),
        "extractor_args": {"youtube": {"lang": ["es"]}},
        "http_headers": {"Accept-Language": "es-AR,es;q=0.9"},
    }
    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception as e:
        print(f"⚠️ Error consultando {url}: {e}")
        return []
    if not isinstance(info, dict):
        return []
    raw_entries = info.get("entries") or []
    try:
        return [e for e in raw_entries if isinstance(e, dict)]
    except TypeError:
        return []


def extraer_metadatos_canal_ytdlp(canal: str, max_videos: int = 35) -> list[dict]:
    """Extrae título, vistas, video_id y thumbnail_url de un canal usando `yt_dlp` integrado sin descargar."""
    resultados: list[dict] = []
    for pestana in ("shorts", "videos"):
        url = _normalizar_url_canal(canal, pestana)
        entradas = _extraer_playlist_plana_ytdlp(url, max_videos=max(5, int(max_videos)), timeout=60)
        for d in entradas:
            titulo = str(d.get("title") or "").strip()
            if not titulo or titulo.lower() in ("[deleted video]", "[private video]"):
                continue
            vistas = int(d.get("view_count") or 0)
            vid = str(d.get("id") or "").strip()
            resultados.append({
                "canal": canal,
                "pestana": pestana,
                "titulo": titulo,
                "vistas": vistas,
                "video_id": vid,
                "thumbnail_url": _extraer_thumb_url(d, vid),
            })
        if len(resultados) >= 8:
            break
    # Ordenar por vistas descendente y deduplicar títulos
    resultados.sort(key=lambda x: x["vistas"], reverse=True)
    vistos: set[str] = set()
    unicos: list[dict] = []
    for r in resultados:
        k = r["titulo"].lower()
        if k not in vistos:
            vistos.add(k)
            unicos.append(r)
    return unicos[:max_videos]


def extraer_portadas_videos_ytdlp(canal: str, max_videos: int = 8) -> list[dict]:
    """Consulta videos largos (16:9) de un canal para obtener portadas reales de YouTube."""
    url = _normalizar_url_canal(canal, "videos")
    try:
        entradas = _extraer_playlist_plana_ytdlp(url, max_videos=max(4, int(max_videos)), timeout=45)
    except Exception:
        return []

    items: list[dict] = []
    for d in entradas:
        titulo = str(d.get("title") or "").strip()
        if not titulo or titulo.lower() in ("[deleted video]", "[private video]"):
            continue
        vid = str(d.get("id") or "").strip()
        turl = _extraer_thumb_url(d, vid)
        if not turl:
            continue
        items.append({
            "canal": canal,
            "titulo": titulo,
            "vistas": max(0, int(d.get("view_count") or 0)),
            "video_id": vid,
            "thumbnail_url": turl,
            "archivo_local": "",
        })
    items.sort(key=lambda x: x["vistas"], reverse=True)
    return items[:max_videos]


def descargar_portadas_referencia(
    portadas: list[dict],
    base_dir: Path | None = None,
    limite: int = 9,
) -> list[dict]:
    """Descarga y cachea localmente hasta `limite` portadas JPG de canales referentes."""
    carpeta = carpeta_portadas_referencia(base_dir)
    carpeta.mkdir(parents=True, exist_ok=True)
    salida: list[dict] = []
    vistos: set[str] = set()
    for it in (portadas or []):
        if len(salida) >= max(0, int(limite)):
            break
        if not isinstance(it, dict):
            continue
        vid = str(it.get("video_id") or "").strip()
        turl = str(it.get("thumbnail_url") or "").strip()
        clave = vid or turl
        if not clave or clave in vistos:
            continue
        vistos.add(clave)
        vid_slug = re.sub(r"[^A-Za-z0-9_-]+", "_", vid or str(len(salida) + 1)).strip("_") or f"ref_{len(salida) + 1}"
        dest = carpeta / f"{vid_slug}.jpg"
        archivo_ok = ""
        if dest.is_file() and dest.stat().st_size > 1024:
            archivo_ok = dest.name
        elif turl.startswith(("http://", "https://")):
            try:
                req = urllib.request.Request(
                    turl,
                    headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) ClipsLoL/1.0"},
                )
                with urllib.request.urlopen(req, timeout=12) as resp:
                    raw = resp.read()
                if raw and len(raw) > 512:
                    tmp = dest.with_name(dest.name + ".tmp")
                    tmp.write_bytes(raw)
                    os.replace(tmp, dest)
                    archivo_ok = dest.name
            except Exception:
                archivo_ok = ""
        salida.append({
            "canal": str(it.get("canal") or "").strip(),
            "titulo": str(it.get("titulo") or "").strip(),
            "vistas": max(0, int(it.get("vistas") or 0)),
            "video_id": vid,
            "thumbnail_url": turl,
            "archivo_local": archivo_ok,
        })
    return salida


def _destilar_patrones_con_ia(muestras: list[dict], config: dict | None = None) -> dict:
    """Usa ia_clientes._llm_chat para destilar ganchos, CTAs y frases de miniatura filtrando off-topic."""
    import ia_clientes

    resumen = [
        f"[{m['canal']} | {m['vistas']} vistas] {m['titulo']}"
        for m in muestras[:60]
    ]
    prompt = (
        "Sos un estratega de contenido de TikTok/Shorts y YouTube de League of Legends (toplaner Master/Challenger LAS, "
        "español rioplatense natural).\n"
        "Acá tenés títulos reales de Shorts/videos exitosos de referentes de LoL:\n\n"
        + "\n".join(resumen)
        + "\n\nIMPORTANTE: IGNORÁ por completo títulos IRL, drama personal, política, vlogs o temas que NO sean de "
        "League of Legends/gaming.\n"
        "Analizá qué hace que los títulos de LoL enganchen y generen debate, y generá:\n"
        "1. `ganchos`: 30 ejemplos de ganchos cortos (<=34 caracteres, SIN emojis, en español rioplatense/LAS) "
        "priorizando preguntas cortas de debate o bando A vs. B (ej: '¿Acá me regalé o el jungla durmió?', "
        "'¿Skill issue o champ roto?', '¿La peleabas o te ibas?'). Prohibido clichés ('épico', 'bestial') "
        "o descripciones planas ('Campeón vs Campeón').\n"
        "2. `ctas`: 30 ejemplos de CTAs de cierre cortos (<=34 caracteres, SIN emojis) que disparen comentarios "
        "reales en LoL. Prohibido encuestas robóticas ('1 o 2', 'A o B') y 'Seguime para más contenido'.\n"
        "3. `miniaturas`: 20 textos MUY CORTOS para portada de YouTube en MAYÚSCULAS (2 a 3 palabras, <=22 chars, "
        "SIN emojis ni doble sentido, ej: 'BUILD ROTA', 'DAÑO ABSURDO', '¿ESTÁ ROTO?', 'SOLOKILL LVL 3').\n\n"
        'Devolvé ÚNICAMENTE este JSON válido: {"ganchos": ["..."], "ctas": ["..."], "miniaturas": ["..."]}'
    )

    excluir: set[str] = set()
    ganchos: list[str] = []
    ctas: list[str] = []
    miniaturas: list[str] = []
    fuente_ok = ""

    for intento in range(2):
        texto, fuente = ia_clientes._llm_chat(
            prompt,
            temperature=0.65,
            max_tokens=8192,
            timeout=75.0,
            etiqueta="Research Estilo LoL",
            excluir=excluir,
            thinking_budget=0,
            preferir_flash=True,
        )
        if not texto:
            break
        datos = ia_clientes.extraer_json(texto)
        obj = datos[0] if (isinstance(datos, list) and datos and isinstance(datos[0], dict)) else (datos if isinstance(datos, dict) else {})
        ganchos_raw = obj.get("ganchos") if isinstance(obj, dict) else []
        ctas_raw = obj.get("ctas") if isinstance(obj, dict) else []
        mins_raw = obj.get("miniaturas") if isinstance(obj, dict) else []

        g_tmp: list[str] = []
        for g in (ganchos_raw or []):
            gl = _limpiar_frase(g, max_len=34)
            if gl and len(gl) >= 8 and gl.lower() not in {x.lower() for x in g_tmp}:
                g_tmp.append(gl)

        c_tmp: list[str] = []
        for c in (ctas_raw or []):
            cl = _limpiar_frase(c, max_len=36)
            if cl and len(cl) >= 8 and not _es_cta_encuesta_generica(cl) and cl.lower() not in {x.lower() for x in c_tmp}:
                c_tmp.append(cl)

        m_tmp: list[str] = []
        for m in (mins_raw or []):
            ml = _limpiar_frase(m, max_len=22).upper()
            if ml and len(ml) >= 4 and ml.lower() not in {x.lower() for x in m_tmp}:
                m_tmp.append(ml)

        if g_tmp and c_tmp:
            ganchos, ctas, miniaturas, fuente_ok = g_tmp, c_tmp, m_tmp, fuente
            break
        if fuente:
            excluir.add(fuente)
        if intento == 0:
            print(f"⚠️ {fuente} devolvió JSON incompleto; reintentando con siguiente proveedor de respaldo...")

    if not ganchos and not ctas:
        raise RuntimeError("No se pudieron destilar patrones válidos (JSON incompleto en los proveedores).")

    print(f"✨ Patrones destilados con {fuente_ok}: {len(ganchos)} ganchos, {len(ctas)} CTAs y {len(miniaturas)} miniaturas.")
    return {"ganchos": ganchos, "ctas": ctas, "miniaturas": miniaturas}


def investigar_canales_youtube(
    canales: list[str] | None = None,
    max_por_canal: int = 35,
    path: Path | None = None,
) -> dict:
    """Extrae metadatos y portadas con yt-dlp, destila con IA y guarda App/banco_estilo.json."""
    canales_eff = [c.strip() for c in (canales or CANALES_DEFECTO) if str(c).strip()]
    por_canal: list[list[dict]] = []
    portadas_cand: list[dict] = []
    for canal in canales_eff:
        print(f"🔎 Analizando canal {canal} (hasta {max_por_canal} Shorts/videos)...")
        items = extraer_metadatos_canal_ytdlp(canal, max_videos=max_por_canal)
        print(f"   → {len(items)} títulos obtenidos de {canal}")
        if items:
            por_canal.append(items)
        v_largos = extraer_portadas_videos_ytdlp(canal, max_videos=6)
        if v_largos:
            portadas_cand.extend(v_largos[:3])
        else:
            for it in items:
                if it.get("thumbnail_url"):
                    portadas_cand.append(it)
                    if len([p for p in portadas_cand if p.get("canal") == canal]) >= 3:
                        break

    muestras: list[dict] = []
    if por_canal:
        cupo_canal = max(8, min(len(max(por_canal, key=len)), 120 // len(por_canal)))
        for grupo in por_canal:
            muestras.extend(grupo[:cupo_canal])

    if not muestras:
        raise RuntimeError("No se pudieron extraer títulos de ningún canal. Revisá tu conexión y yt-dlp.")

    destilado = _destilar_patrones_con_ia(muestras, config=_cargar_config_seguro())
    data = cargar_banco_estilo(path)
    data["canales"] = canales_eff
    data["actualizado"] = datetime.now().isoformat(timespec="seconds")
    if destilado.get("ganchos"):
        data["investigados"]["ganchos"] = destilado["ganchos"]
    if destilado.get("ctas"):
        data["investigados"]["ctas"] = destilado["ctas"]
    if destilado.get("miniaturas"):
        data["investigados"]["miniaturas"] = destilado["miniaturas"]

    refs_guardadas: list[str] = []
    vistos_ref: set[str] = set()
    for grupo in por_canal:
        for m in grupo[:12]:
            linea_ref = f"{m['canal']}: {m['titulo']}"
            low_ref = linea_ref.lower()
            if low_ref in vistos_ref:
                continue
            vistos_ref.add(low_ref)
            refs_guardadas.append(linea_ref)
            if len(refs_guardadas) >= 120:
                break
        if len(refs_guardadas) >= 120:
            break
    data["investigados"]["titulos_referencia"] = refs_guardadas

    if portadas_cand:
        try:
            portadas_cand.sort(key=lambda x: int(x.get("vistas") or 0), reverse=True)
            base_dir_eff = Path(path).parent if path is not None else BASE_DIR
            descargadas = descargar_portadas_referencia(portadas_cand, base_dir=base_dir_eff, limite=9)
            if descargadas:
                data["investigados"]["portadas_referencia"] = descargadas
        except Exception as ex_p:
            print(f"⚠️ No se pudieron cachear portadas referentes: {ex_p}")

    ruta_guardada = guardar_banco_estilo(data, path)
    print(f"✅ Banco de estilo guardado en: {ruta_guardada}")
    return data


def analizar_portadas_referencia_ia(
    path: Path | None = None,
    base_dir: Path | None = None,
    max_imgs: int = 4,
) -> dict:
    """Usa visión de IA sobre las portadas cacheadas para extraer patrones visuales y frases cortas."""
    from PIL import Image
    import ia_clientes

    data = cargar_banco_estilo(path)
    base_eff = Path(base_dir) if base_dir is not None else (Path(path).parent if path is not None else BASE_DIR)
    portadas = list(data.get("investigados", {}).get("portadas_referencia") or [])
    if not portadas:
        raise RuntimeError("Primero tocá «Analizar canales» para traer portadas de referencia.")

    carpeta = carpeta_portadas_referencia(base_eff)
    archivos_ok: list[Path] = []
    faltan_descarga = False
    for p in portadas:
        nom = str(p.get("archivo_local") or "").strip()
        if nom and (carpeta / nom).is_file():
            archivos_ok.append(carpeta / nom)
        else:
            faltan_descarga = True
    if not archivos_ok and faltan_descarga:
        portadas = descargar_portadas_referencia(portadas, base_dir=base_eff, limite=9)
        data["investigados"]["portadas_referencia"] = portadas
        for p in portadas:
            nom = str(p.get("archivo_local") or "").strip()
            if nom and (carpeta / nom).is_file():
                archivos_ok.append(carpeta / nom)

    seleccion = archivos_ok[: max(1, int(max_imgs))]
    if not seleccion:
        raise RuntimeError("No hay imágenes de portadas disponibles en disco para analizar.")

    prompt = (
        "Analizá estas miniaturas exitosas de YouTube de League of Legends.\n"
        "Respondé en español rioplatense claro, enfocado en qué puede imitar un streamer de LoL:\n"
        "- `patrones_visuales`: resumen conciso (máx 320 caracteres) de colores, contraste, posición del texto, "
        "uso de cara/campeón y qué las hace clickeables.\n"
        "- `frases_portada`: lista de 6 a 10 frases MUY CORTAS inspiradas en estos estilos "
        "(MAYÚSCULAS, 2 a 3 palabras, máx 22 caracteres, SIN emojis ni doble sentido).\n"
        'Devolvé ÚNICAMENTE JSON válido: [{"patrones_visuales": "...", "frases_portada": ["..."]}]'
    )

    with tempfile.TemporaryDirectory(prefix="clipslol_portadas_") as td:
        partes: list[dict] = [ia_clientes._parte_texto(prompt)]
        analizadas = 0
        for idx, ruta_img in enumerate(seleccion):
            try:
                tmp_jpg = Path(td) / f"p_{idx}.jpg"
                with Image.open(ruta_img) as im:
                    im.convert("RGB").resize((480, 270), Image.Resampling.LANCZOS).save(tmp_jpg, format="JPEG", quality=82)
                partes.append(ia_clientes._parte_imagen(tmp_jpg))
                analizadas += 1
            except Exception:
                continue
        if analizadas == 0:
            raise RuntimeError("No se pudieron leer las imágenes de las portadas cacheadas.")

        datos = ia_clientes._pedir_json_ia(
            partes,
            etiqueta="analisis_portadas_referentes",
            vision=True,
            temperature=0.4,
            max_tokens=1024,
            timeout=60.0,
            preferir_flash=True,
        )

    obj = datos[0] if (isinstance(datos, list) and datos and isinstance(datos[0], dict)) else (datos if isinstance(datos, dict) else {})
    if not obj:
        raise RuntimeError("La IA no devolvió un análisis visual válido.")

    insights = str(obj.get("patrones_visuales") or "").strip()[:380]
    frases_raw = obj.get("frases_portada") if isinstance(obj.get("frases_portada"), list) else []
    mins_actuales = list(data["investigados"].get("miniaturas") or [])
    vistos = {x.lower() for x in mins_actuales}
    frases_nuevas = 0
    for f in reversed(frases_raw):
        fl = _limpiar_frase(f, max_len=22).upper()
        if fl and len(fl) >= 4 and fl.lower() not in vistos:
            mins_actuales.insert(0, fl)
            vistos.add(fl.lower())
            frases_nuevas += 1

    if insights:
        data["investigados"]["insights_portadas"] = insights
    data["investigados"]["miniaturas"] = mins_actuales[:60]
    data["actualizado"] = datetime.now().isoformat(timespec="seconds")
    guardar_banco_estilo(data, path)
    return {"insights": insights, "frases_nuevas": frases_nuevas, "analizadas": analizadas}


def _parse_args(argv=None):
    p = argparse.ArgumentParser(description="Investigador y gestor de App/banco_estilo.json para ClipsLoL")
    p.add_argument("--investigar", action="store_true", help="Investiga canales con yt-dlp y actualiza App/banco_estilo.json")
    p.add_argument("--canales", default="", help="Lista separada por comas (ej: @Werlyb,@AloisNL,@Th3Antonio,@Makkro,@Aatreuslol)")
    p.add_argument("--max", type=int, default=35, dest="max_por_canal", help="Máximo de videos a inspeccionar por canal")
    p.add_argument("--mostrar", action="store_true", help="Muestra el contenido actual de App/banco_estilo.json")
    return p.parse_args(argv)


def main(argv=None) -> int:
    args = _parse_args(argv)
    if args.investigar:
        canales = [c.strip() for c in args.canales.split(",") if c.strip()] if args.canales else CANALES_DEFECTO
        investigar_canales_youtube(canales=canales, max_por_canal=args.max_por_canal)
        return 0
    if args.mostrar or not args.investigar:
        data = cargar_banco_estilo()
        print(json.dumps(data, indent=2, ensure_ascii=False))
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
