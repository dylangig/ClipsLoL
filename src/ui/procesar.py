"""ui/procesar.py — Vista Procesar y Consola en vivo."""

import asyncio
import importlib.util
import os
import re
import shutil
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import flet as ft

try:
    import psutil as _psutil
except ImportError:
    _psutil = None

from ui.tema import (
    AMBER,
    BORDER,
    CONSOLA_BG,
    GOLD,
    GREEN,
    MUTED,
    RED,
    SURFACE,
    SURFACE_ALT,
    TEXT,
    abrir_dialogo,
    boton,
    campo,
    cerrar_dialogo,
    mostrar_toast,
    subtitulo,
    tarjeta,
    titulo_seccion,
)


ETAPAS_VALIDAS_PROGRESO = ("whisper", "eventos", "vision", "cortes", "render", "completado")
INDICE_ETAPA_STEPPER = {
    "whisper": 0,
    "eventos": 1,
    "vision": 2,
    "cortes": 3,
    "render": 4,
    "completado": 5,
}
MOTIVO_INICIO_ETAPA = {
    "whisper": "Audio / Whisper...",
    "eventos": "Eventos LoL...",
    "vision": "Visión IA...",
    "cortes": "Cortes IA...",
    "render": "Render FFmpeg...",
    "completado": "Completado",
}


def iterar_lineas_stream_bytes(stream, chunk_size: int = 256):
    """Lee un stream binario separando por b'\\r' y b'\\n'."""
    if stream is None:
        return
    buf = bytearray()
    while True:
        chunk = stream.read(chunk_size)
        if not chunk:
            break
        for b in chunk:
            if b in (10, 13):
                if buf:
                    yield buf.decode("utf-8", errors="replace")
                    buf.clear()
            else:
                buf.append(b)
    if buf:
        yield buf.decode("utf-8", errors="replace")


def _progreso_vacio(etapa: str = "") -> dict:
    return {
        "etapa": etapa,
        "visible": False,
        "actual": 0,
        "total": 0,
        "pct": 0,
        "valor": 0.0,
        "texto": "",
    }


def parsear_linea_progreso(linea: str) -> dict | None:
    """Parsea una línea estructurada ``@@PROGRESS ...``.

    Tolera ``\\r`` embebidos tomando el último segmento no vacío.
    Rechaza líneas truncadas, malformadas o con etapa desconocida devolviendo ``None``.
    """
    if not isinstance(linea, str) or "@@PROGRESS" not in linea:
        return None
    segmentos = [s.strip() for s in linea.split("\r") if s.strip()]
    if not segmentos:
        return None
    cand = segmentos[-1]
    if not cand.startswith("@@PROGRESS "):
        return None
    tokens = cand[len("@@PROGRESS "):].strip().split()
    if not tokens:
        return None
    datos: dict = {}
    for tok in tokens:
        if "=" not in tok:
            return None
        clave, valor = tok.split("=", 1)
        clave = clave.strip().lower()
        valor = valor.strip()
        if not clave or not valor:
            return None
        if clave == "etapa":
            et = valor.lower()
            if et not in ETAPAS_VALIDAS_PROGRESO:
                return None
            datos["etapa"] = et
        elif clave == "estado":
            est = valor.lower()
            if est not in ("inicio", "fin", "error"):
                return None
            datos["estado"] = est
        elif clave in ("ventana", "clip"):
            m = re.fullmatch(r"(\d+)/(\d+)", valor)
            if not m:
                return None
            actual, total = int(m.group(1)), int(m.group(2))
            if total <= 0 or actual < 0 or actual > total:
                return None
            datos["unidad"] = clave
            datos["actual"] = actual
            datos["total"] = total
        elif clave == "pct":
            if not re.fullmatch(r"\d{1,3}", valor):
                return None
            pct_val = int(valor)
            if pct_val < 0 or pct_val > 100:
                return None
            datos["pct"] = pct_val
        else:
            return None
    if "etapa" not in datos:
        return None
    if "estado" not in datos and "actual" not in datos and "pct" not in datos:
        return None
    return datos


def siguiente_estado_stepper(
    estados_actuales: list[str],
    linea: str,
    progreso_actual: dict | None = None,
) -> tuple[list[str], dict, str | None]:
    """Función pura de transición del stepper con estado explícito por paso.

    Nunca marca automáticamente pasos anteriores como ``hecho``.
    Devuelve ``(nuevos_estados, nuevo_progreso, motivo_opcional)``.
    """
    estados = list(estados_actuales) if estados_actuales else ["pendiente"] * 6
    if len(estados) < 6:
        estados.extend(["pendiente"] * (6 - len(estados)))
    prog = dict(progreso_actual) if isinstance(progreso_actual, dict) else _progreso_vacio()
    motivo: str | None = None

    ev = parsear_linea_progreso(linea)
    if ev is not None:
        etapa = ev["etapa"]
        idx = INDICE_ETAPA_STEPPER[etapa]
        estado_ev = ev.get("estado")

        if estado_ev == "inicio":
            estados[idx] = "activo"
            prog = _progreso_vacio(etapa=etapa)
            motivo = MOTIVO_INICIO_ETAPA.get(etapa)
            return estados, prog, motivo

        if estado_ev == "fin":
            estados[idx] = "hecho"
            if prog.get("etapa") == etapa or not prog.get("etapa"):
                prog = _progreso_vacio()
            return estados, prog, motivo

        if estado_ev == "error":
            estados[idx] = "error"
            prog = _progreso_vacio()
            return estados, prog, motivo

        # Progreso incremental (ventana=A/B o clip=A/B y/o pct=P)
        if estados[idx] != "hecho":
            estados[idx] = "activo"
        misma_etapa = prog.get("etapa") == etapa
        prev_actual = int(prog.get("actual") or 0) if misma_etapa else 0
        prev_pct = int(prog.get("pct") or 0) if misma_etapa else -1
        actual = int(ev.get("actual", prev_actual))
        total = int(ev.get("total", prog.get("total") or 0 if misma_etapa else 0))
        pct = int(ev.get("pct", 0 if (actual != prev_actual) else max(0, prev_pct)))

        # Ignorar actualizaciones fuera de orden dentro de la misma etapa.
        if misma_etapa and total > 0:
            if actual < prev_actual:
                return estados, prog, None
            if actual == prev_actual and pct < prev_pct:
                return estados, prog, None

        etiqueta_unidad = "Ventana" if ev.get("unidad", "ventana") == "ventana" else "Clip"
        if total > 0:
            texto = f"{etiqueta_unidad} {actual}/{total}"
            if "pct" in ev:
                texto += f" ({pct}%)"
            if etapa == "whisper":
                # Progreso global suave a través de todas las ventanas
                valor = min(1.0, max(0.0, ((max(actual, 1) - 1) + (pct / 100.0)) / total))
            else:
                valor = min(1.0, max(0.0, actual / total))
        else:
            texto = f"{MOTIVO_INICIO_ETAPA.get(etapa, etapa)} {pct}%"
            valor = min(1.0, max(0.0, pct / 100.0))

        prog = {
            "etapa": etapa,
            "visible": True,
            "actual": actual,
            "total": total,
            "pct": pct,
            "valor": valor,
            "texto": texto,
        }
        motivo = f"{MOTIVO_INICIO_ETAPA.get(etapa, etapa).rstrip('.')} · {texto}"
        return estados, prog, motivo

    # Respaldo solo con frases exactas/específicas (nunca substrings sueltos como 'visi').
    low = (linea or "").strip().lower()
    if not low:
        return estados, prog, None

    if "procesando vod:" in low:
        motivo = "Iniciando VOD..."
    elif low.startswith("🎙️ transcribiendo ") or "generar_srt_nativo" in low:
        if estados[0] != "hecho":
            estados[0] = "activo"
        motivo = "Audio / Whisper..."
    elif "registros del cliente de lol:" in low or "eventos tuyos detectados" in low:
        if estados[1] != "hecho":
            estados[1] = "activo"
        motivo = "Eventos LoL..."
    elif (
        "zoom por visión" in low
        or "corte por visión" in low
        or "analizando con visión" in low
        or "motor unificado v3" in low
    ):
        if estados[2] != "hecho":
            estados[2] = "activo"
        motivo = "Visión IA..."
    elif "analizar_por_candidatos" in low or "obtener_cortes_ia" in low or "selección final:" in low:
        if estados[3] != "hecho":
            estados[3] = "activo"
        motivo = "Cortes IA..."
    else:
        m_clip = re.search(r"\bclip\s+(\d+)\s*/\s*(\d+)\b", low)
        if m_clip and ("🎞" in linea or "renderizando" in low):
            i = int(m_clip.group(1))
            total_c = max(1, int(m_clip.group(2)))
            estados[4] = "activo"
            prog = {
                "etapa": "render",
                "visible": True,
                "actual": i,
                "total": total_c,
                "pct": int(round(i / total_c * 100)),
                "valor": min(1.0, i / total_c),
                "texto": f"Clip {i}/{total_c}",
            }
            motivo = f"Renderizando clip {i}/{total_c}..."
        elif "vod completo" in low or "proceso de vod finalizado" in low:
            estados[5] = "hecho"
            prog = _progreso_vacio()
            motivo = "Completado"

    return estados, prog, motivo


def ruta_flag_pausa_ui(base_dir: Path) -> Path:
    """Ruta del archivo-flag de pausa en disco (dentro de cache/, nunca en config.json)."""
    return Path(base_dir) / "cache" / ".pausa_motor.flag"


def formatear_tamano_archivo(num_bytes: int) -> str:
    """Formatea un tamaño en bytes a GB o MB legibles."""
    b = max(0, int(num_bytes or 0))
    if b >= 1024 ** 3:
        return f"{b / (1024 ** 3):.2f} GB"
    return f"{b / (1024 ** 2):.2f} MB"


def validar_ruta_vod_eliminable(ruta: str | Path, vods_dir: Path) -> Path | None:
    """Valida que `ruta` resuelva a un archivo existente estrictamente dentro de `vods_dir`.

    Rechaza rutas fuera de VODs/, symlinks que escapen de VODs/, directorios y la carpeta VODs en sí.
    """
    if not ruta:
        return None
    raw = str(ruta).strip()
    if not raw or raw.lower().startswith(("http://", "https://")):
        return None
    try:
        vods_root = Path(vods_dir).resolve()
        target = Path(raw).resolve()
    except OSError:
        return None
    if target == vods_root:
        return None
    try:
        target.relative_to(vods_root)
    except ValueError:
        return None
    if not target.exists() or not target.is_file():
        return None
    return target


def eliminar_vod_seguro(
    ruta: str | Path,
    vods_dir: Path,
    reintentos: int = 5,
    espera_s: float = 0.25,
) -> dict:
    """Elimina un VOD dentro de `vods_dir` con reintentos (locks de Windows) y limpia subcarpeta VOD_* vacía."""
    target = validar_ruta_vod_eliminable(ruta, vods_dir)
    if target is None:
        return {
            "ok": False,
            "ruta": None,
            "bytes_liberados": 0,
            "carpeta_eliminada": None,
            "error": "El archivo seleccionado no es un VOD válido dentro de la carpeta VODs.",
        }
    vods_root = Path(vods_dir).resolve()
    try:
        tam_bytes = target.stat().st_size
    except OSError:
        tam_bytes = 0

    ultimo_err: Exception | None = None
    intentos = max(1, int(reintentos or 1))
    for i in range(intentos):
        try:
            target.unlink()
            ultimo_err = None
            break
        except (PermissionError, OSError) as ex:
            ultimo_err = ex
            if i + 1 < intentos and espera_s > 0:
                time.sleep(espera_s)

    if ultimo_err is not None or target.exists():
        return {
            "ok": False,
            "ruta": target,
            "bytes_liberados": 0,
            "carpeta_eliminada": None,
            "error": f"No se pudo eliminar '{target.name}': {ultimo_err or 'archivo en uso'}",
        }

    carpeta_eliminada: Path | None = None
    padre = target.parent
    try:
        if (
            padre != vods_root
            and padre.name.upper().startswith("VOD_")
            and padre.resolve().parent == vods_root
            and padre.exists()
            and not any(padre.iterdir())
        ):
            padre.rmdir()
            carpeta_eliminada = padre
    except OSError:
        carpeta_eliminada = None

    return {
        "ok": True,
        "ruta": target,
        "bytes_liberados": tam_bytes,
        "carpeta_eliminada": carpeta_eliminada,
        "error": "",
    }


def cerrar_stepper_al_finalizar(
    estados: list[str], rc: int | None, cancelado: bool = False
) -> list[str]:
    """Cierra cualquier paso que haya quedado 'activo' al finalizar el motor.

    - cancelado (Detener/Descartar): todo paso 'activo' vuelve a 'pendiente' (no error).
    - rc == 0: todo paso 'activo' pasa a 'hecho' y paso 5 ('Completado') pasa a 'hecho'.
    - rc != 0: todo paso 'activo' pasa a 'error' (si ninguno estaba activo, paso 4 -> 'error').
    """
    out = list(estados) if estados else ["pendiente"] * 6
    if len(out) < 6:
        out.extend(["pendiente"] * (6 - len(out)))
    if cancelado:
        return ["pendiente" if e == "activo" else e for e in out]
    if rc == 0:
        out = ["hecho" if e == "activo" else e for e in out]
        out[5] = "hecho"
        return out
    hubo_activo = any(e == "activo" for e in out)
    if hubo_activo:
        return ["error" if e == "activo" else e for e in out]
    out[4] = "error"
    return out


def suspender_arbol_procesos(pid: int) -> bool:
    """Suspende el árbol de procesos con psutil: primero el padre, y DESPUÉS consulta y suspende hijos."""
    if _psutil is None or not pid:
        return False
    try:
        padre = _psutil.Process(int(pid))
        padre.suspend()
        hijos = padre.children(recursive=True)
        for h in hijos:
            try:
                h.suspend()
            except Exception:
                pass
        return True
    except Exception:
        return False


def reanudar_arbol_procesos_detallado(pid: int) -> tuple[bool, list[str]]:
    """Reanuda el árbol de procesos (hijos primero, luego padre) devolviendo logs por proceso."""
    if _psutil is None or not pid:
        return False, ["[PAUSA] psutil no disponible o PID inválido."]
    mensajes: list[str] = []
    ok_total = True
    try:
        padre = _psutil.Process(int(pid))
        hijos = padre.children(recursive=True)
        orden = list(reversed(hijos)) + [padre]
        for proc_i in orden:
            try:
                nombre = proc_i.name()
            except Exception:
                nombre = "proceso"
            try:
                proc_i.resume()
                mensajes.append(f"[PAUSA] PID {proc_i.pid} ({nombre}): reanudado")
            except Exception as ex:
                ok_total = False
                mensajes.append(f"[PAUSA] PID {proc_i.pid} ({nombre}): error al reanudar ({ex})")
        return ok_total, mensajes
    except Exception as ex:
        return False, [f"[PAUSA] PID {pid}: error al reanudar árbol ({ex})"]


def reanudar_arbol_procesos(pid: int) -> bool:
    """Reanuda el árbol de procesos con psutil: primero los hijos, luego el padre."""
    ok, _ = reanudar_arbol_procesos_detallado(pid)
    return ok


def detener_arbol_procesos(proceso, creationflags: int = 0) -> bool:
    """Detiene el proceso y todos sus hijos (taskkill /F /T /PID en Windows + terminate/kill)."""
    if proceso is None:
        return False
    pid = getattr(proceso, "pid", None)
    if os.name == "nt" and pid:
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(pid)],
                capture_output=True,
                creationflags=creationflags or getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
            )
        except Exception:
            pass
    try:
        if proceso.poll() is None:
            proceso.terminate()
    except Exception:
        pass
    try:
        if proceso.poll() is None:
            proceso.kill()
    except Exception:
        pass
    return True


def tomar_foto_salida(clips_listos_dir: Path, clips_vod_dir: Path | None = None) -> dict:
    """Toma una foto (snapshot) de carpetas Clip_* y archivos video.part.mp4 ya existentes."""
    clips_existentes: set[Path] = set()
    parciales_existentes: set[Path] = set()
    raiz = Path(clips_listos_dir)
    if raiz.is_dir():
        for p in raiz.rglob("Clip_*"):
            if p.is_dir() and "_descartados" not in p.parts:
                try:
                    clips_existentes.add(p.resolve())
                except OSError:
                    clips_existentes.add(p)
    if clips_vod_dir is not None:
        vd = Path(clips_vod_dir)
        if vd.is_dir():
            for p in vd.rglob("Clip_*"):
                if p.is_dir() and "_descartados" not in p.parts:
                    try:
                        clips_existentes.add(p.resolve())
                    except OSError:
                        clips_existentes.add(p)
            for p in vd.rglob("video.part.mp4"):
                if p.is_file() and "_descartados" not in p.parts:
                    try:
                        parciales_existentes.add(p.resolve())
                    except OSError:
                        parciales_existentes.add(p)
    return {"clips": clips_existentes, "parciales": parciales_existentes}


def detectar_clips_nuevos_corrida(
    clips_listos_dir: Path,
    foto: dict,
    clips_vod_dir: Path | None = None,
) -> list[Path]:
    """Devuelve carpetas Clip_* creadas durante la corrida (ausentes en la foto inicial)."""
    previos = set((foto or {}).get("clips") or set())
    base = Path(clips_vod_dir) if (clips_vod_dir is not None and Path(clips_vod_dir).is_dir()) else Path(clips_listos_dir)
    if not base.is_dir():
        return []
    nuevos: list[Path] = []
    for p in sorted(base.rglob("Clip_*")):
        if not p.is_dir() or "_descartados" in p.parts:
            continue
        try:
            clave = p.resolve()
        except OSError:
            clave = p
        if clave not in previos:
            nuevos.append(p)
    return nuevos


def mover_clips_a_descartados(clips_nuevos: list[Path], carpeta_base: Path) -> list[Path]:
    """Mueve las carpetas de clips nuevos a '<carpeta_base>/_descartados/' sin borrarlas."""
    if not clips_nuevos:
        return []
    destino_root = Path(carpeta_base) / "_descartados"
    destino_root.mkdir(parents=True, exist_ok=True)
    movidos: list[Path] = []
    for clip_dir in clips_nuevos:
        src = Path(clip_dir)
        if not src.exists():
            continue
        cand = destino_root / src.name
        n = 1
        while cand.exists():
            cand = destino_root / f"{src.name}_{n}"
            n += 1
        try:
            shutil.move(str(src), str(cand))
            movidos.append(cand)
        except OSError:
            continue
    return movidos


def limpiar_parciales_corrida(clips_vod_dir: Path, foto_o_parciales) -> list[Path]:
    """Borra solo los 'video.part.mp4' dentro de clips_vod_dir que NO estaban en la foto inicial."""
    carpeta = Path(clips_vod_dir)
    if not carpeta.is_dir():
        return []
    if isinstance(foto_o_parciales, dict):
        previos = set(foto_o_parciales.get("parciales") or set())
    else:
        previos = set(foto_o_parciales or set())
    borrados: list[Path] = []
    for p in carpeta.rglob("video.part.mp4"):
        if not p.is_file() or "_descartados" in p.parts:
            continue
        try:
            clave = p.resolve()
        except OSError:
            clave = p
        if clave in previos:
            continue
        try:
            p.unlink(missing_ok=True)
            borrados.append(p)
        except OSError:
            continue
    return borrados


class CronometroPausable:
    """Cronómetro que acumula segundos solo mientras NO está pausado."""

    def __init__(self, clock=None) -> None:
        self._clock = clock or time.monotonic
        self._acumulado = 0.0
        self._ultimo_t = float(self._clock())
        self._pausado = False

    def pausar(self) -> None:
        if not self._pausado:
            ahora = float(self._clock())
            self._acumulado += max(0.0, ahora - self._ultimo_t)
            self._ultimo_t = ahora
            self._pausado = True

    def reanudar(self) -> None:
        if self._pausado:
            self._ultimo_t = float(self._clock())
            self._pausado = False

    def segundos(self) -> float:
        ahora = float(self._clock())
        if self._pausado:
            return self._acumulado
        return self._acumulado + max(0.0, ahora - self._ultimo_t)

    def formatear(self) -> str:
        mm, ss = divmod(int(self.segundos()), 60)
        return f"{mm:02d}:{ss:02d}"


class ControladorConsola:
    """Consola en vivo append-only con lock, keys estables y modo debug opcional."""

    def __init__(
        self,
        log_view,
        placeholder,
        base_dir: Path | None = None,
        max_visibles: int = 1000,
        max_historial: int = 3000,
    ) -> None:
        self.log_view = log_view
        self.placeholder = placeholder
        self.max_visibles = int(max_visibles)
        self.max_historial = int(max_historial)
        self.lock = threading.Lock()
        self.historial: list[dict] = []
        self.filtro: dict[str, str] = {"modo": "todo"}
        self._seq = 0
        self._debug_log_path = (Path(base_dir) / "cache" / "consola_debug.log") if base_dir is not None else None

    @staticmethod
    def _acepta(entrada: dict, modo: str) -> bool:
        if modo == "aviso":
            return (entrada or {}).get("nivel") == "aviso"
        if modo == "error":
            return (entrada or {}).get("nivel") == "error"
        return True

    @staticmethod
    def _texto_entrada(entrada: dict) -> str:
        texto = str((entrada or {}).get("texto", ""))
        try:
            rep = int((entrada or {}).get("repeticiones", 1) or 1)
        except Exception:
            rep = 1
        return f"{texto} (×{rep})" if rep > 1 else texto

    @staticmethod
    def _color_entrada(entrada: dict, texto: str) -> str:
        nivel_ln = (entrada or {}).get("nivel", "info")
        if nivel_ln == "error":
            return RED
        if nivel_ln == "aviso":
            return AMBER
        if "[OK]" in texto or "✅" in texto:
            return GREEN
        return "#C3D0E0"

    def _crear_control(self, entrada: dict) -> ft.Text:
        if "seq" not in entrada:
            self._seq += 1
            entrada["seq"] = self._seq
        texto = self._texto_entrada(entrada)
        return ft.Text(
            texto,
            size=12,
            font_family="Consolas",
            color=self._color_entrada(entrada, texto),
            key=f"log_{entrada['seq']}",
        )

    def _escribir_debug(self, seq: int, mensaje: str) -> None:
        if os.environ.get("CLIPSLOL_CONSOLA_DEBUG") != "1" or self._debug_log_path is None:
            return
        try:
            self._debug_log_path.parent.mkdir(parents=True, exist_ok=True)
            hora = datetime.now().strftime("%H:%M:%S.%f")[:-3]
            hilo = threading.current_thread().name
            with self._debug_log_path.open("a", encoding="utf-8") as f:
                f.write(f"{hora} seq={seq} thread={hilo} | {mensaje}\n")
        except OSError:
            pass

    def _quitar_placeholder_si_esta(self) -> None:
        ctrls = self.log_view.controls
        if len(ctrls) == 1 and ctrls[0] is self.placeholder:
            ctrls.clear()
        elif self.placeholder in ctrls:
            try:
                ctrls.remove(self.placeholder)
            except ValueError:
                pass

    def agregar_mensaje(self, mensaje: str, nivel: str) -> bool:
        """Agrega una línea en modo append-only sin reconstruir toda la lista.

        Devuelve True si cambió la vista visible.
        """
        cambio_vista = False
        with self.lock:
            modo = self.filtro.get("modo", "todo")
            if self.historial and self.historial[-1].get("texto") == mensaje:
                entrada = self.historial[-1]
                entrada["repeticiones"] = int(entrada.get("repeticiones", 1) or 1) + 1
                entrada["nivel"] = nivel
                if "seq" not in entrada:
                    self._seq += 1
                    entrada["seq"] = self._seq
                self._escribir_debug(entrada["seq"], mensaje)
                if self._acepta(entrada, modo):
                    clave_esp = f"log_{entrada['seq']}"
                    ctrls = self.log_view.controls
                    if ctrls and getattr(ctrls[-1], "key", None) == clave_esp:
                        nuevo_txt = self._texto_entrada(entrada)
                        ctrls[-1].value = nuevo_txt
                        ctrls[-1].color = self._color_entrada(entrada, nuevo_txt)
                    else:
                        self._quitar_placeholder_si_esta()
                        ctrls.append(self._crear_control(entrada))
                        if len(ctrls) > self.max_visibles:
                            del ctrls[: len(ctrls) - self.max_visibles]
                    cambio_vista = True
            else:
                self._seq += 1
                entrada = {"seq": self._seq, "nivel": nivel, "texto": mensaje, "repeticiones": 1}
                self.historial.append(entrada)
                if len(self.historial) > self.max_historial:
                    del self.historial[: len(self.historial) - self.max_historial]
                self._escribir_debug(self._seq, mensaje)
                if self._acepta(entrada, modo):
                    self._quitar_placeholder_si_esta()
                    ctrls = self.log_view.controls
                    ctrls.append(self._crear_control(entrada))
                    if len(ctrls) > self.max_visibles:
                        del ctrls[: len(ctrls) - self.max_visibles]
                    cambio_vista = True
        return cambio_vista

    def actualizar_vista(self, page=None) -> None:
        try:
            self.log_view.update()
            return
        except Exception:
            pass
        if page is not None:
            try:
                page.update()
            except Exception:
                pass

    def reconstruir(self, page=None) -> None:
        """Reconstruye log_view.controls solo al cambiar filtro o limpiar."""
        with self.lock:
            modo = self.filtro.get("modo", "todo")
            filtradas = [e for e in self.historial if self._acepta(e, modo)]
            visibles = filtradas[-self.max_visibles:]
            try:
                self.log_view.controls.clear()
            except Exception:
                pass
            for entrada in visibles:
                try:
                    self.log_view.controls.append(self._crear_control(entrada))
                except Exception:
                    pass
            if not self.log_view.controls:
                try:
                    self.log_view.controls.append(self.placeholder)
                except Exception:
                    pass
        self.actualizar_vista(page)

    def limpiar(self, page=None) -> None:
        with self.lock:
            self.historial.clear()
            try:
                self.log_view.controls.clear()
                self.log_view.controls.append(self.placeholder)
            except Exception:
                pass
        self.actualizar_vista(page)

    def texto_para_copiar(self) -> str:
        with self.lock:
            modo = self.filtro.get("modo", "todo")
            return "\n".join(
                self._texto_entrada(e) for e in self.historial if self._acepta(e, modo)
            )


_ENV_KEYS_IA = (
    "GEMINI_API_KEY",
    "GROQ_API_KEY",
    "COHERE_API_KEY",
    "CLOUDFLARE_API_TOKEN",
    "SAMBANOVA_API_KEY",
    "NVIDIA_API_KEY",
    "MISTRAL_API_KEY",
    "OPENROUTER_API_KEY",
    "OPENAI_API_KEY",
)


def diagnosticar_requisitos_proceso(
    config: dict | None,
    base_dir: Path | str,
    fuente_vod: str = "",
    *,
    env: dict[str, str] | None = None,
    tiene_faster_whisper: bool | None = None,
) -> list[dict[str, Any]]:
    """Devuelve los requisitos faltantes para recortar un VOD (ordenados por prioridad).

    Cada item contiene: ``id``, ``texto``, ``accion``, ``seccion_config`` y ``bloqueante``.
    """
    cfg = config if isinstance(config, dict) else {}
    entorno = env if env is not None else os.environ
    faltantes: list[dict[str, Any]] = []

    # 1) API key de al menos un proveedor de IA
    provs = cfg.get("proveedores") if isinstance(cfg.get("proveedores"), dict) else {}
    tiene_key = any(str(v or "").strip() for k, v in provs.items() if k != "cloudflare_account")
    if not tiene_key:
        for k_legacy in ("gemini_api_key", "openai_api_key"):
            if str(cfg.get(k_legacy, "") or "").strip():
                tiene_key = True
                break
    if not tiene_key:
        tiene_key = any(str(entorno.get(k, "") or "").strip() for k in _ENV_KEYS_IA)
    if not tiene_key:
        faltantes.append(
            {
                "id": "api_key",
                "texto": "Falta tu API key gratuita de IA",
                "accion": "Configurar",
                "seccion_config": "Proveedores de IA",
                "bloqueante": True,
            }
        )

    # 2) Modelo local de Whisper (whisper.cpp ggml-*.bin o fallback faster-whisper)
    base_p = Path(base_dir)
    w_dir = base_p / "whisper.cpp"
    tiene_ggml = False
    try:
        env_mod = str(entorno.get("WHISPER_CPP_MODEL", "") or "").strip()
        if env_mod:
            p_env = Path(env_mod)
            if not p_env.is_absolute():
                p_env = w_dir / env_mod
            if p_env.is_file() and p_env.stat().st_size > 1_000_000:
                tiene_ggml = True
        if not tiene_ggml and w_dir.is_dir():
            for p_bin in w_dir.glob("ggml-*.bin"):
                if p_bin.is_file() and p_bin.stat().st_size > 1_000_000:
                    tiene_ggml = True
                    break
    except OSError:
        pass

    if not tiene_ggml:
        if tiene_faster_whisper is None:
            try:
                tiene_faster_whisper = importlib.util.find_spec("faster_whisper") is not None
            except Exception:
                tiene_faster_whisper = False
        if not tiene_faster_whisper:
            faltantes.append(
                {
                    "id": "whisper",
                    "texto": "Falta descargar el modelo de Whisper",
                    "accion": "Descargar",
                    "seccion_config": "Avanzado",
                    "bloqueante": True,
                }
            )
        else:
            faltantes.append(
                {
                    "id": "whisper",
                    "texto": "El modelo de voz se descarga solo al procesar (~466 MB)",
                    "accion": "Descargar",
                    "seccion_config": "Avanzado",
                    "bloqueante": False,
                }
            )

    # 3) VOD o link de entrada
    if not str(fuente_vod or "").strip():
        faltantes.append(
            {
                "id": "vod",
                "texto": "Elegí un VOD o pegá un link de Twitch",
                "accion": "",
                "seccion_config": "",
                "bloqueante": True,
            }
        )

    return faltantes


def construir_vista_procesar(ctx: dict) -> dict:
    """Construye la vista Procesar junto con la Consola en vivo y devuelve controles/callbacks."""
    page = ctx["page"]
    config = ctx["config"]
    estado = ctx["estado"]
    cola_logs = ctx["cola_logs"]
    log_fn = ctx["log_fn"]
    dispatch_ui_fn = ctx["dispatch_ui_fn"]
    main_mod = ctx.get("main_mod")
    titulos_ia = ctx.get("titulos_ia")
    BASE_DIR = ctx["BASE_DIR"]
    SIN_VENTANA = ctx["SIN_VENTANA"]
    COOLDOWN_VOD_FALLIDO_S = ctx["COOLDOWN_VOD_FALLIDO_S"]
    comando_logger = ctx["comando_logger"]
    comando_motor = ctx["comando_motor"]
    entorno_desde_config = ctx["entorno_desde_config"]
    escanear_vods = ctx["escanear_vods"]
    guardar_config = ctx["guardar_config"]
    abrir_en_explorador = ctx["abrir_en_explorador"]
    eventos_dir_fn = ctx["eventos_dir_fn"]
    seleccionar_archivo_nativo_windows = ctx["seleccionar_archivo_nativo_windows"]
    notificar_escritorio = ctx["notificar_escritorio"]
    clasificar_log = ctx["clasificar_log"]
    capturar_salida_fn = ctx["capturar_salida_fn"]
    refrescar_chip_fn = ctx["refrescar_chip_fn"]
    chip_procesando = ctx["chip_procesando"]
    actualizar_barra_estado_fn = ctx["actualizar_barra_estado_fn"]
    ir_a_fn = ctx["ir_a_fn"]
    ir_a_config_fn = ctx.get("ir_a_config_fn")
    idx_galeria = ctx["idx_galeria"]
    cargar_galeria_fn = ctx["cargar_galeria_fn"]

    # ---------------------------------------------------------- Consola
    placeholder = ft.Container(
        padding=ft.Padding.symmetric(vertical=48, horizontal=16),
        alignment=ft.Alignment.CENTER,
        content=ft.Column(
            [
                ft.Icon(ft.Icons.TERMINAL, size=28, color=MUTED),
                ft.Text(
                    "Pegá un link de Twitch o elegí un VOD detectado para empezar",
                    size=12.5,
                    color=MUTED,
                    text_align=ft.TextAlign.CENTER,
                ),
                ft.Text(
                    "La salida del proceso y los logs en vivo van a aparecer acá.",
                    size=11,
                    color=ft.Colors.with_opacity(0.7, MUTED),
                    italic=True,
                    text_align=ft.TextAlign.CENTER,
                ),
            ],
            spacing=6,
            tight=True,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
        ),
    )
    log_view = ft.ListView(expand=True, spacing=3, auto_scroll=True, padding=12)
    log_view.controls.append(placeholder)

    consola = ft.Container(
        content=log_view,
        bgcolor=CONSOLA_BG,
        border_radius=12,
        border=ft.Border.all(1, BORDER),
        expand=True,
    )

    ctrl_consola = ControladorConsola(log_view, placeholder, base_dir=BASE_DIR)
    filtro_consola = ctrl_consola.filtro
    historial_consola = ctrl_consola.historial

    def _renderizar_consola() -> None:
        ctrl_consola.reconstruir(page)

    async def bombear_logs() -> None:
        while True:
            hubo_cambio = False
            while not cola_logs.empty():
                mensaje = cola_logs.get_nowait()
                nivel = clasificar_log(mensaje)
                if ctrl_consola.agregar_mensaje(mensaje, nivel):
                    hubo_cambio = True
            if hubo_cambio:
                ctrl_consola.actualizar_vista(page)
            await asyncio.sleep(0.05)

    def limpiar_consola(e=None) -> None:
        ctrl_consola.limpiar(page)
        mostrar_toast("Consola limpiada", page=page)

    def _copiar_consola(e=None) -> None:
        try:
            page.set_clipboard(ctrl_consola.texto_para_copiar())
        except Exception:
            pass
        mostrar_toast("Consola copiada al portapapeles", page=page)

    btn_filtro_todo = ft.TextButton(content="Todo", style=ft.ButtonStyle(color="#B1A9FF"), on_click=lambda e: _set_filtro_consola("todo"))
    btn_filtro_avisos = ft.TextButton(content="Avisos", style=ft.ButtonStyle(color=MUTED), on_click=lambda e: _set_filtro_consola("aviso"))
    btn_filtro_errores = ft.TextButton(content="Errores", style=ft.ButtonStyle(color=MUTED), on_click=lambda e: _set_filtro_consola("error"))

    def _set_filtro_consola(modo: str) -> None:
        filtro_consola["modo"] = modo
        try:
            btn_filtro_todo.bgcolor = GOLD if modo == "todo" else None
            btn_filtro_todo.color = "#FFFFFF" if modo == "todo" else MUTED
            btn_filtro_avisos.bgcolor = GOLD if modo == "aviso" else None
            btn_filtro_avisos.color = "#FFFFFF" if modo == "aviso" else MUTED
            btn_filtro_errores.bgcolor = GOLD if modo == "error" else None
            btn_filtro_errores.color = "#FFFFFF" if modo == "error" else MUTED
        except Exception:
            pass
        _renderizar_consola()

    try:
        estado["consola"] = {
            "historial": historial_consola,
            "filtro": filtro_consola,
            "log_view": log_view,
            "renderizar": _renderizar_consola,
            "limpiar": limpiar_consola,
            "copiar": _copiar_consola,
            "set_filtro": _set_filtro_consola,
        }
    except Exception:
        pass

    try:
        _set_filtro_consola("todo")
    except Exception:
        pass

    cabecera_consola = ft.Row(
        [
            titulo_seccion("Consola en vivo", ft.Icons.TERMINAL),
            ft.Row(
                [btn_filtro_todo, btn_filtro_avisos, btn_filtro_errores],
                spacing=4,
                tight=True,
            ),
            ft.Row(
                [
                    ft.IconButton(
                        icon=ft.Icons.CLEAR_ALL,
                        icon_size=18,
                        icon_color=MUTED,
                        tooltip="Limpiar",
                        on_click=limpiar_consola,
                    ),
                    ft.IconButton(
                        icon=ft.Icons.CONTENT_COPY,
                        icon_size=18,
                        icon_color=MUTED,
                        tooltip="Copiar",
                        on_click=_copiar_consola,
                    ),
                ],
                spacing=4,
                tight=True,
            ),
        ],
        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
        height=28,
    )

    # ---------------------------------------------------------- Logger
    btn_logger = boton(
        "Iniciar logger",
        icono=ft.Icons.PLAY_ARROW,
        primario=True,
        on_click=lambda e: alternar_logger(),
    )

    def alternar_logger() -> None:
        proceso = estado["logger"]
        if proceso is None:
            cmd = comando_logger()
            if not cmd:
                log_fn("[ERROR] No se pudo iniciar el logger: motor.exe no encontrado.")
                return
            try:
                env_logger = os.environ.copy()
                env_logger["PYTHONUNBUFFERED"] = "1"
                env_logger["PYTHONIOENCODING"] = "utf-8"
                proceso = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                    env=env_logger,
                    cwd=str(BASE_DIR),
                    creationflags=SIN_VENTANA,
                )
            except Exception as ex:
                log_fn(f"[ERROR] No se pudo iniciar el logger: {ex}")
                return

            estado["logger"] = proceso
            btn_logger.content = "Detener logger"
            btn_logger.icon = ft.Icons.STOP
            btn_logger.icon_color = TEXT
            btn_logger.bgcolor = "#8E2338"
            btn_logger.color = TEXT
            refrescar_chip_fn(True)
            log_fn("[LOGGER] Iniciado. Los eventos se guardan en Eventos_LoL/")

            def leer():
                try:
                    for linea in proceso.stdout:
                        log_fn(f"[logger] {linea.rstrip()}")
                except Exception:
                    pass
                # Si el proceso terminó inesperadamente, volver el botón a "Iniciar logger".
                if estado.get("logger") is proceso:
                    estado["logger"] = None
                    try:
                        btn_logger.content = "Iniciar logger"
                        btn_logger.icon = ft.Icons.PLAY_ARROW
                        btn_logger.icon_color = "#FFFFFF"
                        btn_logger.bgcolor = GOLD
                        btn_logger.color = "#FFFFFF"
                        refrescar_chip_fn(False)
                    except Exception:
                        pass
                log_fn("[LOGGER] El proceso terminó.")
                dispatch_ui_fn(page.update)

            threading.Thread(target=leer, daemon=True).start()
        else:
            try:
                proceso.terminate()
            except Exception:
                pass
            estado["logger"] = None
            btn_logger.content = "Iniciar logger"
            btn_logger.icon = ft.Icons.PLAY_ARROW
            btn_logger.icon_color = "#FFFFFF"
            btn_logger.bgcolor = GOLD
            btn_logger.color = "#FFFFFF"
            refrescar_chip_fn(False)
            log_fn("[LOGGER] Detenido por el usuario.")
        page.update()

    tarjeta_logger = tarjeta(
        titulo_seccion("Logger de partidas", ft.Icons.SPORTS_ESPORTS),
        subtitulo(
            "Dejalo prendido mientras jugás: registra en vivo los eventos de cada partida "
            "para recortar los clips usando los eventos del cliente de LoL."
        ),
        ft.Row(
            [
                btn_logger,
                ft.TextButton(
                    content="Abrir carpeta",
                    icon=ft.Icons.FOLDER,
                    icon_color=MUTED,
                    style=ft.ButtonStyle(color=MUTED),
                    on_click=lambda e: (abrir_en_explorador(eventos_dir_fn()), page.update()),
                ),
            ],
            spacing=8,
            wrap=True,
        ),
    )

    # ---------------------------------------------------------- Vigilancia automática
    vigilar_switch = ft.Switch(
        label="Vigilar VODs (auto-iniciar con OBS)",
        value=bool(config.get("vigilar_vods", False)),
        active_color=GOLD,
    )

    estado_vigilancia = {"estado_previo": {}, "activo": False, "fallidos": {}, "cola_pendiente": []}

    def _procesar_vod_detectado(vod_path: Path, clave_vod=None) -> bool:
        clave = str(clave_vod if clave_vod is not None else vod_path)
        exitoso = False
        try:
            estado["procesando"] = True
            if main_mod is not None:
                try:
                    main_mod.BASE_DIR = BASE_DIR
                    main_mod.VOD_DIR = BASE_DIR / "VODs"
                except Exception:
                    pass
                carpeta = vod_path
                try:
                    carpeta = main_mod.resolver_carpeta_vod(vod_path, mover=True)
                except Exception:
                    carpeta = vod_path.parent if vod_path.is_file() else vod_path
                log_fn(f"[VOD] VOD estabilizado detectado: {Path(carpeta).name}")
                dispatch_ui_fn(page.update)
                try:
                    main_mod.imprimir_config_efectiva(config)
                except Exception:
                    pass
                try:
                    with capturar_salida_fn(log_fn):
                        resultado = main_mod.main([str(carpeta)])
                    # main() devuelve 0 si terminó bien; 1/otro indica fallo.
                    exitoso = resultado in (None, 0)
                    if not exitoso:
                        log_fn(f"[AVISO] El VOD '{Path(carpeta).name}' no se pudo procesar (código {resultado}). Queda en cuarentena.")
                except SystemExit as ex:
                    exitoso = ex.code in (None, 0)
                    if not exitoso:
                        log_fn(f"[AVISO] El VOD '{Path(carpeta).name}' terminó con código {ex.code}. Queda en cuarentena.")
                except Exception as ex:
                    log_fn(f"[ERROR] Error procesando VOD automático: {ex}")
            else:
                log_fn("[AVISO] Módulo main no disponible para procesar VOD automático.")
        except Exception as ex:
            try:
                log_fn(f"[ERROR] Error procesando VOD automático: {ex}")
            except Exception:
                pass
        finally:
            estado["procesando"] = False
            try:
                fallidos = estado_vigilancia.setdefault("fallidos", {})
                if exitoso:
                    fallidos.pop(clave, None)
                else:
                    fallidos[clave] = time.time()
            except Exception:
                pass
            try:
                chip_procesando.visible = False
            except Exception:
                pass
            dispatch_ui_fn(page.update)
        return exitoso

    def _vigilar_vods_loop() -> None:
        estado_vigilancia["activo"] = True
        while vigilar_switch.value:
            if not estado.get("procesando", False):
                try:
                    vods_dir = BASE_DIR / "VODs"
                    listos = []
                    if main_mod is not None:
                        listos = main_mod.detectar_vods_listos_en_raiz(
                            vods_dir, segundos_estabilidad=10,
                            estado_previo=estado_vigilancia["estado_previo"],
                        )
                    fallidos = estado_vigilancia.setdefault("fallidos", {})
                    ahora = time.time()
                    # Purgar cuarentenas vencidas.
                    for _clave, _ts in list(fallidos.items()):
                        try:
                            if ahora - float(_ts) >= COOLDOWN_VOD_FALLIDO_S:
                                fallidos.pop(_clave, None)
                        except (TypeError, ValueError):
                            fallidos.pop(_clave, None)
                    for vod in listos:
                        clave = str(vod)
                        ts = fallidos.get(clave)
                        if ts is not None:
                            try:
                                if ahora - float(ts) < COOLDOWN_VOD_FALLIDO_S:
                                    continue  # ya falló: no reintentar en bucle
                            except (TypeError, ValueError):
                                pass
                        p_vod = Path(vod)
                        if p_vod not in estado_vigilancia["cola_pendiente"]:
                            estado_vigilancia["cola_pendiente"].append(p_vod)
                    if estado_vigilancia["cola_pendiente"] and not estado.get("procesando", False):
                        siguiente = estado_vigilancia["cola_pendiente"].pop(0)
                        threading.Thread(
                            target=_procesar_vod_detectado, args=(siguiente, str(siguiente)), daemon=True
                        ).start()
                except Exception as ex:
                    try:
                        log_fn(f"[AVISO] Vigilancia VODs: {ex}")
                    except Exception:
                        pass
            try:
                time.sleep(5)
            except Exception:
                break
        estado_vigilancia["activo"] = False

    def _on_vigilar_change(e=None) -> None:
        try:
            config["vigilar_vods"] = bool(vigilar_switch.value)
            guardar_config(config)
        except Exception:
            pass
        if vigilar_switch.value and not estado_vigilancia.get("activo", False):
            threading.Thread(target=_vigilar_vods_loop, daemon=True).start()

    vigilar_switch.on_change = _on_vigilar_change

    tarjeta_vigilancia = tarjeta(
        titulo_seccion("Vigilancia automática", ft.Icons.VISIBILITY),
        subtitulo("Detecta grabaciones nuevas de OBS y las procesa al terminar de escribirse."),
        vigilar_switch,
    )

    if bool(config.get("vigilar_vods", False)):
        threading.Thread(target=_vigilar_vods_loop, daemon=True).start()

    # ---------------------------------------------------------- Recortar VOD + Stepper
    vod_input = campo(
        "Link del VOD de Twitch o ruta de un archivo / carpeta",
        hint_text="https://www.twitch.tv/videos/...   ·   VODs\\video.mp4",
        expand=True,
    )

    banner_requisitos_col = ft.Column(spacing=6, tight=True)
    banner_requisitos = ft.Container(
        visible=False,
        bgcolor=ft.Colors.with_opacity(0.09, AMBER),
        border=ft.Border.all(1, ft.Colors.with_opacity(0.35, AMBER)),
        border_radius=10,
        padding=ft.Padding.symmetric(horizontal=10, vertical=8),
        content=banner_requisitos_col,
    )

    def _resolver_requisito(seccion: str) -> None:
        if callable(ir_a_config_fn):
            try:
                ir_a_config_fn(seccion)
            except Exception:
                pass

    def refrescar_requisitos(actualizar_ui: bool = True) -> list[dict[str, Any]]:
        fuente_actual = (vod_input.value or "").strip()
        faltantes = diagnosticar_requisitos_proceso(config, BASE_DIR, fuente_actual)
        cfg_items = [it for it in faltantes if it["id"] != "vod"]

        banner_requisitos_col.controls.clear()
        hay_bloqueante_cfg = any(it.get("bloqueante") for it in cfg_items)
        for it in cfg_items:
            color_it = RED if it.get("bloqueante") else AMBER
            ico_it = ft.Icons.ERROR_OUTLINE if it.get("bloqueante") else ft.Icons.INFO_OUTLINE
            fila_ctrls: list[ft.Control] = [
                ft.Icon(ico_it, size=15, color=color_it),
                ft.Text(it["texto"], size=11.5, color=TEXT, expand=True),
            ]
            if it.get("seccion_config") and callable(ir_a_config_fn):
                sec = str(it["seccion_config"])
                fila_ctrls.append(
                    ft.TextButton(
                        content=f"{it.get('accion') or 'Resolver'} >",
                        style=ft.ButtonStyle(
                            color="#B1A9FF",
                            padding=ft.Padding.symmetric(horizontal=8, vertical=2),
                            text_style=ft.TextStyle(size=11.5, weight=ft.FontWeight.W_600),
                        ),
                        on_click=lambda _e, s=sec: _resolver_requisito(s),
                    )
                )
            banner_requisitos_col.controls.append(
                ft.Row(fila_ctrls, spacing=6, vertical_alignment=ft.CrossAxisAlignment.CENTER)
            )
        banner_requisitos.visible = bool(cfg_items)
        banner_requisitos.bgcolor = ft.Colors.with_opacity(0.10, RED if hay_bloqueante_cfg else AMBER)
        banner_requisitos.border = ft.Border.all(
            1, ft.Colors.with_opacity(0.40, RED if hay_bloqueante_cfg else AMBER)
        )

        # Estado visual del botón principal "Recortar clips"
        try:
            if estado.get("procesando"):
                btn_procesar.disabled = True
                btn_procesar.bgcolor = SURFACE_ALT
                btn_procesar.color = MUTED
                btn_procesar.icon_color = MUTED
                btn_procesar.opacity = 0.55
                btn_procesar.tooltip = "Procesamiento en curso"
            else:
                bloqueantes = [it for it in faltantes if it.get("bloqueante")]
                deshab = bool(bloqueantes)
                btn_procesar.disabled = deshab
                btn_procesar.bgcolor = SURFACE_ALT if deshab else GOLD
                btn_procesar.color = MUTED if deshab else "#FFFFFF"
                btn_procesar.icon_color = MUTED if deshab else "#FFFFFF"
                btn_procesar.opacity = 0.62 if deshab else 1.0
                btn_procesar.tooltip = bloqueantes[0]["texto"] if bloqueantes else "Iniciar recorte de clips"
        except Exception:
            pass

        if actualizar_ui:
            try:
                page.update()
            except Exception:
                pass
        return faltantes

    try:
        vod_input.on_change = lambda _e: refrescar_requisitos(True)
    except Exception:
        pass

    def _on_vod_dropdown_select(e) -> None:
        val = getattr(e.control, "value", None) or getattr(e, "value", None) or ""
        vod_input.value = val
        refrescar_requisitos(True)

    vod_dropdown = ft.Dropdown(
        label="VODs detectados",
        hint_text="Sueltos o en sesiones VOD_*",
        options=[
            ft.DropdownOption(key=str(p), text=etiqueta)
            for p, etiqueta in escanear_vods()
        ],
        on_select=_on_vod_dropdown_select,
        expand=True,
        dense=True,
        height=40,
    )

    def refrescar_vod_dropdown() -> None:
        try:
            vod_dropdown.options = [
                ft.DropdownOption(key=str(p), text=etiqueta)
                for p, etiqueta in escanear_vods()
            ]
            page.update()
        except Exception:
            pass

    def _on_eliminar_vod_click(e=None) -> None:
        if estado.get("procesando", False):
            mostrar_toast(
                "No podés eliminar un VOD mientras el motor está procesando.",
                tipo="error",
                page=page,
            )
            return

        sel_raw = (vod_dropdown.value or "").strip() or (vod_input.value or "").strip()
        if not sel_raw:
            mostrar_toast("Seleccioná un VOD para eliminar.", tipo="aviso", page=page)
            return

        vods_dir = Path(BASE_DIR) / "VODs"
        target = validar_ruta_vod_eliminable(sel_raw, vods_dir)
        if target is None:
            mostrar_toast(
                "Solo se pueden eliminar archivos existentes dentro de la carpeta VODs.",
                tipo="error",
                page=page,
            )
            return

        try:
            tam_txt = formatear_tamano_archivo(target.stat().st_size)
        except OSError:
            tam_txt = "0.00 MB"

        def _confirmar_eliminar(ev=None) -> None:
            cerrar_dialogo(dlg_elim, page)
            btn_eliminar_vod.disabled = True
            try:
                page.update()
            except Exception:
                pass

            def _worker_eliminar() -> None:
                res = eliminar_vod_seguro(target, vods_dir)

                def _finalizar_ui() -> None:
                    btn_eliminar_vod.disabled = False
                    if res.get("ok"):
                        vod_dropdown.value = None
                        try:
                            actual_inp = (vod_input.value or "").strip()
                            if actual_inp and Path(actual_inp).resolve() == target:
                                vod_input.value = ""
                        except Exception:
                            if (vod_input.value or "").strip() == sel_raw:
                                vod_input.value = ""
                        refrescar_vod_dropdown()
                        refrescar_requisitos(False)
                        liberado = formatear_tamano_archivo(res.get("bytes_liberados", 0))
                        extra = ""
                        if res.get("carpeta_eliminada") is not None:
                            extra = f" y carpeta {res['carpeta_eliminada'].name}"
                        log_fn(f"[VOD] Eliminado {target.name}{extra} ({liberado} liberados).")
                        mostrar_toast(
                            f"VOD eliminado: {liberado} liberados.",
                            page=page,
                        )
                    else:
                        mostrar_toast(
                            str(res.get("error") or "No se pudo eliminar el VOD."),
                            tipo="error",
                            page=page,
                        )
                    try:
                        page.update()
                    except Exception:
                        pass

                dispatch_ui_fn(_finalizar_ui)

            threading.Thread(target=_worker_eliminar, daemon=True).start()

        dlg_elim = ft.AlertDialog(
            modal=True,
            title=ft.Text("Eliminar VOD"),
            content=ft.Text(
                f"¿Eliminar definitivamente {target.name} ({tam_txt})? Esta acción no se puede deshacer.",
                size=12.5,
            ),
            actions=[
                ft.TextButton(content="Cancelar", on_click=lambda ev: cerrar_dialogo(dlg_elim, page)),
                boton("Eliminar", icono=ft.Icons.DELETE_OUTLINE, primario=True, on_click=_confirmar_eliminar),
            ],
        )
        abrir_dialogo(dlg_elim, page)

    btn_eliminar_vod = ft.IconButton(
        icon=ft.Icons.DELETE_OUTLINE,
        icon_size=18,
        icon_color=RED,
        tooltip="Eliminar VOD seleccionado",
        width=40,
        height=40,
        on_click=_on_eliminar_vod_click,
    )

    btn_procesar = boton(
        "Recortar clips",
        icono=ft.Icons.MOVIE_CREATION,
        primario=True,
        on_click=lambda e: lanzar_proceso(),
        height=44,
        expand=True,
    )

    def _elegir_vod_nativo(e=None) -> None:
        def _worker():
            path = seleccionar_archivo_nativo_windows(
                "Videos (*.mp4;*.mkv;*.flv;*.ts;*.mov)\0*.mp4;*.mkv;*.flv;*.ts;*.mov\0"
            )
            if path:
                def _upd():
                    vod_input.value = path
                    refrescar_requisitos(True)
                dispatch_ui_fn(_upd)
        threading.Thread(target=_worker, daemon=True).start()

    btn_elegir = ft.IconButton(
        icon=ft.Icons.FOLDER_OPEN,
        icon_size=18,
        icon_color=TEXT,
        tooltip="Elegir archivo",
        width=40,
        height=40,
        on_click=_elegir_vod_nativo,
    )

    def _set_chip_procesando_texto(texto: str, color: str = GOLD, visible: bool = True) -> None:
        try:
            chip_procesando.visible = visible
            row = getattr(chip_procesando, "content", None)
            ctrls = getattr(row, "controls", None) or []
            for c in ctrls:
                if isinstance(c, ft.Text):
                    c.value = texto
                    c.color = color
                elif isinstance(c, ft.Icon):
                    c.color = color
        except Exception:
            pass

    proc_ctrl = {
        "proceso": None,
        "pausado_flag": False,
        "pausado_inmediato": False,
        "cancelado": False,
        "borrar_clips": False,
        "vod_stem": "",
        "foto": {"clips": set(), "parciales": set()},
        "crono": None,
        "cola_total": 1,
        "vods_iniciados": 0,
    }

    def _contar_vods_en_fuente(fuente: str) -> int:
        if not fuente or fuente.lower().startswith("http"):
            return 1
        p = Path(fuente)
        if p.is_dir():
            clips_root = Path(BASE_DIR) / "Clips_Listos"
            vids = [
                v for v in p.rglob("*")
                if v.is_file() and v.suffix.lower() in {".mp4", ".mkv", ".webm"} and clips_root not in v.parents
            ]
            return max(1, len(vids))
        return 1

    def _vods_pendientes_cola() -> int:
        pend_motor = max(0, int(proc_ctrl.get("cola_total") or 1) - max(1, int(proc_ctrl.get("vods_iniciados") or 1)))
        pend_vig = len(estado_vigilancia.get("cola_pendiente") or [])
        return pend_motor + pend_vig

    def _carpeta_clips_vod_actual() -> Path | None:
        stem = str(proc_ctrl.get("vod_stem") or "").strip()
        if not stem:
            return None
        return Path(BASE_DIR) / "Clips_Listos" / stem

    def _limpiar_flag_pausa() -> None:
        try:
            ruta_flag_pausa_ui(BASE_DIR).unlink(missing_ok=True)
        except OSError:
            pass
        proc_ctrl["pausado_flag"] = False

    _limpiar_flag_pausa()

    def _actualizar_cronometro_pausa() -> None:
        crono = proc_ctrl.get("crono")
        if crono is None:
            return
        if proc_ctrl["pausado_flag"] or proc_ctrl["pausado_inmediato"]:
            crono.pausar()
        else:
            crono.reanudar()

    def _actualizar_botones_control(corriendo: bool) -> None:
        try:
            btn_pausar.disabled = not corriendo
            btn_pausar.content = "Reanudar" if proc_ctrl["pausado_flag"] else "Pausar"
            btn_pausar.icon = ft.Icons.PLAY_ARROW if proc_ctrl["pausado_flag"] else ft.Icons.PAUSE

            if _psutil is None:
                btn_pausa_inmediata.disabled = True
                btn_pausa_inmediata.tooltip = "Requiere psutil instalado para pausa inmediata"
            else:
                btn_pausa_inmediata.disabled = not corriendo
                btn_pausa_inmediata.content = "Reanudar ya" if proc_ctrl["pausado_inmediato"] else "Pausa inmediata"
                btn_pausa_inmediata.icon = ft.Icons.PLAY_CIRCLE if proc_ctrl["pausado_inmediato"] else ft.Icons.PAUSE_CIRCLE

            btn_detener.disabled = not corriendo
            btn_descartar.disabled = not corriendo
        except Exception:
            pass

    def _alternar_pausa_flag(e=None) -> None:
        if not estado.get("procesando"):
            return
        fp = ruta_flag_pausa_ui(BASE_DIR)
        if not proc_ctrl["pausado_flag"]:
            try:
                fp.parent.mkdir(parents=True, exist_ok=True)
                fp.write_text("pausa\n", encoding="utf-8")
                proc_ctrl["pausado_flag"] = True
                _actualizar_cronometro_pausa()
                _set_chip_procesando_texto("Pausado", color=AMBER, visible=True)
                proc_status_text.value = "Pausado (entre clips/ventanas)..."
                log_fn("[PAUSA] Pausa solicitada: el motor se detendrá al terminar el paso actual.")
            except Exception as ex:
                log_fn(f"[ERROR] No se pudo crear flag de pausa: {ex}")
        else:
            _limpiar_flag_pausa()
            _actualizar_cronometro_pausa()
            _set_chip_procesando_texto("Procesando...", color=GOLD, visible=True)
            proc_status_text.value = "Reanudando..."
            log_fn("[PAUSA] Proceso reanudado.")
        _actualizar_botones_control(True)
        try:
            page.update()
        except Exception:
            pass

    def _alternar_pausa_inmediata(e=None) -> None:
        if _psutil is None or not estado.get("procesando"):
            return
        proc = proc_ctrl.get("proceso")
        if proc is None or proc.poll() is not None:
            return
        if proc_ctrl["pausado_inmediato"]:
            ok_rean, detalles_rean = reanudar_arbol_procesos_detallado(proc.pid)
            for linea_r in detalles_rean:
                log_fn(linea_r)
            if ok_rean:
                proc_ctrl["pausado_inmediato"] = False
                _actualizar_cronometro_pausa()
                _set_chip_procesando_texto("Procesando...", color=GOLD, visible=True)
                proc_status_text.value = "Reanudado."
                _actualizar_botones_control(True)
                try:
                    page.update()
                except Exception:
                    pass
            return

        def _confirmar_pausa_inmediata(ev=None):
            cerrar_dialogo(dlg_pausa, page)
            if proc.poll() is None and suspender_arbol_procesos(proc.pid):
                proc_ctrl["pausado_inmediato"] = True
                _actualizar_cronometro_pausa()
                _set_chip_procesando_texto("Pausado", color=AMBER, visible=True)
                proc_status_text.value = "Pausado (inmediato)"
                log_fn("[PAUSA] Árbol de procesos suspendido inmediatamente (padre + hijos).")
                _actualizar_botones_control(True)
                try:
                    page.update()
                except Exception:
                    pass

        dlg_pausa = ft.AlertDialog(
            modal=True,
            title=ft.Text("Confirmar pausa inmediata"),
            content=ft.Text(
                "Esto congela el motor y sus subprocesos (ffmpeg, whisper-cli) al instante.\n\n"
                "Avisos importantes:\n"
                "• La VRAM de la GPU NO se libera mientras esté pausado.\n"
                "• Los pedidos de red en curso a APIs de IA pueden dar timeout al reanudar.",
                size=12.5,
            ),
            actions=[
                ft.TextButton(content="Cancelar", on_click=lambda ev: cerrar_dialogo(dlg_pausa, page)),
                boton("Suspender ahora", icono=ft.Icons.PAUSE_CIRCLE, primario=True, on_click=_confirmar_pausa_inmediata),
            ],
        )
        abrir_dialogo(dlg_pausa, page)

    def _ejecutar_detencion(borrar_clips: bool = False) -> None:
        if not estado.get("procesando"):
            return
        pend_cancelados = _vods_pendientes_cola()
        estado_vigilancia["cola_pendiente"].clear()
        proc_ctrl["cancelado"] = True
        proc_ctrl["borrar_clips"] = bool(borrar_clips)
        _limpiar_flag_pausa()
        proc = proc_ctrl.get("proceso")
        etiqueta_acc = "Descartando corrida" if borrar_clips else "Deteniendo proceso"
        if pend_cancelados > 0:
            log_fn(f"[CONTROL] {etiqueta_acc} (cancelando también {pend_cancelados} VOD(s) en cola)...")
        else:
            log_fn(f"[CONTROL] {etiqueta_acc}...")
        proc_status_text.value = f"{etiqueta_acc}..."
        _actualizar_botones_control(False)
        try:
            page.update()
        except Exception:
            pass

        def _matar():
            detener_arbol_procesos(proc, creationflags=SIN_VENTANA)

        threading.Thread(target=_matar, daemon=True).start()

    def _on_detener_click(e=None) -> None:
        if not estado.get("procesando"):
            return
        pend = _vods_pendientes_cola()
        if pend > 0:
            def _confirmar_det(ev=None):
                cerrar_dialogo(dlg_det, page)
                _ejecutar_detencion(borrar_clips=False)

            dlg_det = ft.AlertDialog(
                modal=True,
                title=ft.Text("Detener procesamiento"),
                content=ft.Text(
                    f"Se detendrá el VOD actual y se cancelarán {pend} VOD(s) en cola.\n"
                    "Los clips ya renderizados se conservan.",
                    size=12.5,
                ),
                actions=[
                    ft.TextButton(content="Cancelar", on_click=lambda ev: cerrar_dialogo(dlg_det, page)),
                    boton("Detener", icono=ft.Icons.STOP, primario=True, on_click=_confirmar_det),
                ],
            )
            abrir_dialogo(dlg_det, page)
            return
        _ejecutar_detencion(borrar_clips=False)

    def _on_descartar_click(e=None) -> None:
        if not estado.get("procesando"):
            return
        clips_root = Path(BASE_DIR) / "Clips_Listos"
        nuevos = detectar_clips_nuevos_corrida(
            clips_root, proc_ctrl["foto"], clips_vod_dir=_carpeta_clips_vod_actual()
        )
        pend = _vods_pendientes_cola()
        muestra = "\n".join(f"  • {p.name}" for p in nuevos[:8])
        if len(nuevos) > 8:
            muestra += f"\n  … y {len(nuevos) - 8} más"
        aviso_cola = f"\nSe cancelarán {pend} VOD(s) en cola." if pend > 0 else ""
        detalle_clips = (
            f"Clips nuevos en esta corrida ({len(nuevos)}):\n{muestra}"
            if nuevos
            else "Todavía no se generaron clips nuevos en esta corrida."
        )
        chk_borrar = ft.Checkbox(
            label=f"Mover también los {len(nuevos)} clip(s) de esta corrida a _descartados",
            value=bool(nuevos),
            active_color=RED,
        )

        def _confirmar_descartar(ev=None):
            cerrar_dialogo(dlg_desc, page)
            _ejecutar_detencion(borrar_clips=bool(chk_borrar.value))

        dlg_desc = ft.AlertDialog(
            modal=True,
            title=ft.Text("Descartar procesamiento"),
            content=ft.Column(
                [
                    ft.Text(
                        "Se detendrá el motor y se limpiarán los archivos temporales parciales de esta corrida."
                        + aviso_cola,
                        size=12.5,
                    ),
                    ft.Text(detalle_clips, size=11.5, color=MUTED),
                    chk_borrar,
                ],
                tight=True,
                spacing=10,
            ),
            actions=[
                ft.TextButton(content="Cancelar", on_click=lambda ev: cerrar_dialogo(dlg_desc, page)),
                boton("Confirmar descarte", icono=ft.Icons.DELETE_FOREVER, primario=True, on_click=_confirmar_descartar),
            ],
        )
        abrir_dialogo(dlg_desc, page)

    btn_pausar = boton(
        "Pausar",
        icono=ft.Icons.PAUSE,
        on_click=_alternar_pausa_flag,
        disabled=True,
    )
    btn_pausa_inmediata = boton(
        "Pausa inmediata",
        icono=ft.Icons.PAUSE_CIRCLE,
        on_click=_alternar_pausa_inmediata,
        disabled=True,
        tooltip="Congela el árbol de procesos" if _psutil is not None else "Requiere psutil instalado para pausa inmediata",
    )
    btn_detener = boton(
        "Detener",
        icono=ft.Icons.STOP,
        on_click=_on_detener_click,
        disabled=True,
    )
    btn_descartar = boton(
        "Descartar",
        icono=ft.Icons.DELETE_SWEEP,
        on_click=_on_descartar_click,
        disabled=True,
    )
    barra_acciones_proceso = ft.Row(
        [btn_pausar, btn_pausa_inmediata, btn_detener, btn_descartar],
        spacing=8,
        wrap=True,
    )

    def lanzar_proceso() -> None:
        if estado["procesando"]:
            log_fn("[AVISO] Ya hay un proceso en curso.")
            return
        fuente = (vod_input.value or "").strip()
        if not fuente:
            log_fn("[AVISO] Pegá un link de Twitch o elegí un archivo primero.")
            mostrar_toast("Elegí un VOD o pegá un link de Twitch primero.", tipo="error", page=page)
            refrescar_requisitos(True)
            return

        faltantes_bloq = [
            it for it in diagnosticar_requisitos_proceso(config, BASE_DIR, fuente)
            if it.get("bloqueante") and it["id"] != "vod"
        ]
        if faltantes_bloq:
            primero = faltantes_bloq[0]
            log_fn(f"[AVISO] {primero['texto']}.")
            refrescar_requisitos(True)
            sec_obj = str(primero.get("seccion_config") or "Proveedores de IA")

            def _ir_resolver(_ev=None):
                cerrar_dialogo(dlg_req, page)
                _resolver_requisito(sec_obj)

            acciones_dlg: list[ft.Control] = [
                ft.TextButton(content="Cerrar", on_click=lambda _ev: cerrar_dialogo(dlg_req, page)),
            ]
            if callable(ir_a_config_fn):
                acciones_dlg.append(
                    boton(
                        f"{primero.get('accion') or 'Resolver'} >",
                        icono=ft.Icons.SETTINGS,
                        primario=True,
                        on_click=_ir_resolver,
                    )
                )
            dlg_req = ft.AlertDialog(
                modal=True,
                title=ft.Text("Falta configurar antes de recortar"),
                content=ft.Text(
                    "\n".join(f"• {it['texto']}" for it in faltantes_bloq),
                    size=13,
                ),
                actions=acciones_dlg,
            )
            abrir_dialogo(dlg_req, page)
            return

        _limpiar_flag_pausa()
        vod_stem_ini = Path(fuente).stem if (fuente and not fuente.lower().startswith("http") and not Path(fuente).is_dir()) else ""
        clips_root_ini = Path(BASE_DIR) / "Clips_Listos"
        clips_vod_ini = (clips_root_ini / vod_stem_ini) if vod_stem_ini else None
        crono = CronometroPausable()
        proc_ctrl.update({
            "proceso": None,
            "pausado_flag": False,
            "pausado_inmediato": False,
            "cancelado": False,
            "borrar_clips": False,
            "vod_stem": vod_stem_ini,
            "foto": tomar_foto_salida(clips_root_ini, clips_vod_ini),
            "crono": crono,
            "cola_total": _contar_vods_en_fuente(fuente),
            "vods_iniciados": 0,
        })
        estado["procesando"] = True
        _set_chip_procesando_texto("Procesando...", color=GOLD, visible=True)
        btn_procesar.disabled = True
        _actualizar_botones_control(True)
        clip_count = {"n": 0}
        log_fn("─" * 72)
        log_fn(f"[PROCESO] Procesando: {fuente}")

        # Reset progreso
        estados_stepper[:] = ["pendiente"] * len(PASOS_PROCESO)
        progreso_etapa.clear()
        progreso_etapa.update(_progreso_vacio())
        proc_progress_bar.value = 0
        proc_status_text.value = "Iniciando..."
        proc_timer_text.value = "00:00"
        etapa_progress_text.value = ""
        etapa_progress_bar.value = 0
        etapa_progress_box.visible = False
        proc_success_row.controls.clear()
        proc_success_row.visible = False
        proc_progress_ring.visible = True
        renderizar_stepper("Iniciando VOD...")

        cronometro_stop = threading.Event()

        def cronometro():
            while estado["procesando"] and not cronometro_stop.is_set():
                def _upd(t=crono.formatear()):
                    proc_timer_text.value = t
                    page.update()

                dispatch_ui_fn(_upd)
                cronometro_stop.wait(1.0)

        threading.Thread(target=cronometro, daemon=True).start()

        ultimo_estado_ui = {
            "estados": list(estados_stepper),
            "progreso": dict(progreso_etapa),
            "motivo": "Iniciando VOD...",
        }

        def actualizar_progreso(linea: str) -> None:
            nuevos_est, nuevo_prog, motivo = siguiente_estado_stepper(
                estados_stepper, linea, progreso_etapa
            )
            low = linea.lower()
            if not linea.lstrip().startswith("@@PROGRESS"):
                if "procesando vod:" in low:
                    proc_ctrl["vods_iniciados"] = int(proc_ctrl.get("vods_iniciados") or 0) + 1
                    nombre_v = linea.split(":", 1)[-1].strip()
                    if nombre_v:
                        proc_ctrl["vod_stem"] = Path(nombre_v).stem
                if "clip generado:" in low:
                    clip_count["n"] += 1
                if "vod completo" in low or "proceso de vod finalizado" in low:
                    proc_progress_bar.value = 1.0
                    motivo = f"VOD procesado: {clip_count['n']} clips listos"

            motivo_eff = motivo or ""
            cambio_est = nuevos_est != ultimo_estado_ui["estados"]
            cambio_prog = nuevo_prog != ultimo_estado_ui["progreso"]
            cambio_motivo = bool(motivo_eff) and motivo_eff != ultimo_estado_ui["motivo"]
            if not (cambio_est or cambio_prog or cambio_motivo):
                return

            estados_stepper[:] = nuevos_est
            progreso_etapa.clear()
            progreso_etapa.update(nuevo_prog)
            ultimo_estado_ui["estados"] = list(nuevos_est)
            ultimo_estado_ui["progreso"] = dict(nuevo_prog)
            if motivo_eff:
                ultimo_estado_ui["motivo"] = motivo_eff

            if nuevo_prog.get("visible"):
                etapa_progress_text.value = str(nuevo_prog.get("texto") or "")
                etapa_progress_bar.value = float(nuevo_prog.get("valor") or 0.0)
                etapa_progress_box.visible = True
                if nuevo_prog.get("etapa") == "render":
                    proc_progress_bar.value = float(nuevo_prog.get("valor") or 0.0)
            else:
                etapa_progress_text.value = ""
                etapa_progress_bar.value = 0
                etapa_progress_box.visible = False

            renderizar_stepper(motivo_eff)

        env = entorno_desde_config(config)

        def trabajador():
            returncode = None
            try:
                proceso = subprocess.Popen(
                    comando_motor(fuente),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    bufsize=0,
                    env=env,
                    cwd=str(BASE_DIR),
                    creationflags=SIN_VENTANA,
                )
                proc_ctrl["proceso"] = proceso
                for linea in iterar_lineas_stream_bytes(proceso.stdout):
                    if proc_ctrl["cancelado"]:
                        break
                    linea_limpia = linea.rstrip()
                    if not linea_limpia:
                        continue
                    if parsear_linea_progreso(linea_limpia) is not None:
                        dispatch_ui_fn(lambda l=linea_limpia: actualizar_progreso(l))
                        continue
                    log_fn(linea_limpia)
                    dispatch_ui_fn(lambda l=linea_limpia: actualizar_progreso(l))
                try:
                    proceso.wait(timeout=5)
                except Exception:
                    detener_arbol_procesos(proceso, creationflags=SIN_VENTANA)
                returncode = proceso.returncode
                if not proc_ctrl["cancelado"]:
                    log_fn(f"[OK] Proceso finalizado (código {proceso.returncode}).")
            except Exception as ex:
                if not proc_ctrl["cancelado"]:
                    log_fn(f"[ERROR] Error al ejecutar main.py: {ex}")
                returncode = -1
            finally:
                cronometro_stop.set()
                _limpiar_flag_pausa()
                cancelado = bool(proc_ctrl["cancelado"])
                borrar_clips = bool(proc_ctrl["borrar_clips"])
                clips_root = Path(BASE_DIR) / "Clips_Listos"
                clips_vod_dir = _carpeta_clips_vod_actual()
                if cancelado:
                    if clips_vod_dir is not None:
                        parciales = limpiar_parciales_corrida(clips_vod_dir, proc_ctrl["foto"])
                        if parciales:
                            log_fn(f"[CONTROL] Limpiados {len(parciales)} archivo(s) parcial(es) video.part.mp4.")
                    if borrar_clips:
                        nuevos = detectar_clips_nuevos_corrida(clips_root, proc_ctrl["foto"], clips_vod_dir=clips_vod_dir)
                        carpeta_desc = clips_vod_dir if (clips_vod_dir is not None and clips_vod_dir.is_dir()) else clips_root
                        movidos = mover_clips_a_descartados(nuevos, carpeta_desc)
                        log_fn(f"[CONTROL] Movidos {len(movidos)} clip(s) de esta corrida a _descartados.")
                proc_ctrl["proceso"] = None
                proc_ctrl["pausado_inmediato"] = False
                proc_ctrl["crono"] = None

                def _fin_proceso(rc=returncode, clips=clip_count["n"], fue_cancelado=cancelado, fue_descartado=borrar_clips):
                    estado["procesando"] = False
                    progreso_etapa.clear()
                    progreso_etapa.update(_progreso_vacio())
                    etapa_progress_text.value = ""
                    etapa_progress_bar.value = 0
                    etapa_progress_box.visible = False
                    _set_chip_procesando_texto("Procesando...", color=GOLD, visible=False)
                    try:
                        actualizar_barra_estado_fn(False, "")
                    except Exception:
                        pass
                    btn_procesar.disabled = False
                    refrescar_requisitos(False)
                    _actualizar_botones_control(False)
                    proc_progress_ring.visible = False
                    estados_stepper[:] = cerrar_stepper_al_finalizar(
                        estados_stepper, rc, cancelado=fue_cancelado
                    )
                    if fue_cancelado:
                        motivo = "Corrida descartada por el usuario" if fue_descartado else "Proceso detenido por el usuario"
                        proc_progress_bar.value = 0
                        proc_status_text.value = motivo
                        renderizar_stepper(motivo)
                        try:
                            mostrar_toast(motivo, page=page)
                        except Exception:
                            pass
                    elif rc == 0:
                        renderizar_stepper(f"VOD procesado: {clips} clips listos")
                        proc_progress_bar.value = 1.0
                        proc_status_text.value = f"VOD procesado: {clips} clips listos"
                        btn_ir_galeria = boton(
                            "Ir a Galería",
                            icono=ft.Icons.VIDEO_LIBRARY,
                            primario=True,
                            on_click=lambda e: (ir_a_fn(idx_galeria), cargar_galeria_fn()),
                        )
                        proc_success_row.controls = [btn_ir_galeria]
                        proc_success_row.visible = True
                        try:
                            import winsound
                            winsound.MessageBeep(winsound.MB_ICONASTERISK)
                        except Exception:
                            pass
                        try:
                            mostrar_toast(f"VOD procesado: {clips} clips listos", page=page)
                        except Exception:
                            pass
                        try:
                            notificar_escritorio("VOD procesado", f"{clips} clips listos")
                        except Exception:
                            pass
                    else:
                        motivo = "Proceso detenido" if (rc is not None and rc < 0) else f"Error (código {rc})"
                        renderizar_stepper(motivo)
                        proc_status_text.value = motivo
                        try:
                            import winsound
                            winsound.MessageBeep(winsound.MB_ICONHAND)
                        except Exception:
                            pass
                        try:
                            mostrar_toast(motivo, tipo="error", page=page)
                        except Exception:
                            pass
                    try:
                        cargar_galeria_fn()
                    except Exception:
                        pass
                    page.update()

                dispatch_ui_fn(_fin_proceso)

        threading.Thread(target=trabajador, daemon=True).start()
        page.update()

    PASOS_PROCESO = [
        ("Audio / Whisper", ft.Icons.GRAPHIC_EQ),
        ("Eventos LoL", ft.Icons.SPORTS_ESPORTS),
        ("Visión IA", ft.Icons.VISIBILITY),
        ("Cortes IA", ft.Icons.CONTENT_CUT),
        ("Render FFmpeg", ft.Icons.MOVIE_CREATION),
        ("Completado", ft.Icons.TASK_ALT),
    ]
    step_icons: list[ft.Container] = []
    step_labels: list[ft.Text] = []
    step_lines: list[ft.Container] = []
    for nombre_paso, icono_paso in PASOS_PROCESO:
        step_icons.append(
            ft.Container(
                width=30,
                height=30,
                border_radius=15,
                bgcolor=SURFACE_ALT,
                border=ft.Border.all(1, BORDER),
                alignment=ft.Alignment.CENTER,
                content=ft.Icon(icono_paso, size=16, color=MUTED),
            )
        )
        step_labels.append(
            ft.Text(nombre_paso, size=10.5, color=MUTED, text_align=ft.TextAlign.CENTER)
        )
    stepper_controls: list[ft.Control] = []
    for idx_paso in range(len(PASOS_PROCESO)):
        stepper_controls.append(
            ft.Column(
                [step_icons[idx_paso], step_labels[idx_paso]],
                spacing=5,
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                tight=True,
            )
        )
        if idx_paso < len(PASOS_PROCESO) - 1:
            linea_seg = ft.Container(height=2, bgcolor=BORDER, border_radius=1, expand=True)
            step_lines.append(linea_seg)
            stepper_controls.append(
                ft.Container(
                    expand=True,
                    padding=ft.Padding.only(bottom=18),
                    content=ft.Row([linea_seg], spacing=0),
                )
            )

    proc_progress_ring = ft.ProgressRing(width=16, height=16, stroke_width=2, color=GOLD, visible=False)
    proc_status_text = ft.Text("En espera...", size=12, color=MUTED)
    proc_progress_bar = ft.ProgressBar(value=0, color=GOLD, bgcolor=SURFACE_ALT, visible=True)
    proc_timer_text = ft.Text("00:00", size=12, color=MUTED)
    proc_success_row = ft.Row([], spacing=10, visible=False)
    etapa_progress_text = ft.Text("", size=11.5, color=GOLD)
    etapa_progress_bar = ft.ProgressBar(value=0, color=GOLD, bgcolor=SURFACE_ALT)
    etapa_progress_box = ft.Column(
        [etapa_progress_text, etapa_progress_bar],
        spacing=4,
        visible=False,
        tight=True,
    )
    estados_stepper: list[str] = ["pendiente"] * len(PASOS_PROCESO)
    progreso_etapa: dict = _progreso_vacio()

    tarjeta_progreso = ft.Container(
        bgcolor=SURFACE,
        border=ft.Border.all(1, BORDER),
        border_radius=12,
        padding=14,
        content=ft.Column(
            [
                ft.Row(
                    [titulo_seccion("Progreso del procesamiento", ft.Icons.TIMELINE), proc_timer_text],
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                ),
                ft.Row(
                    stepper_controls,
                    spacing=6,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                etapa_progress_box,
                ft.Row([proc_progress_ring, proc_status_text], spacing=8),
                proc_progress_bar,
                barra_acciones_proceso,
                proc_success_row,
            ],
            spacing=10,
            tight=True,
        ),
    )

    def renderizar_stepper(motivo: str = "") -> None:
        for idx, (_, icono_base) in enumerate(PASOS_PROCESO):
            est = estados_stepper[idx] if idx < len(estados_stepper) else "pendiente"
            if est in ("hecho", "completado"):
                step_icons[idx].bgcolor = ft.Colors.with_opacity(0.16, GREEN)
                step_icons[idx].border = ft.Border.all(1, GREEN)
                step_icons[idx].content = ft.Icon(ft.Icons.CHECK, size=16, color=GREEN)
                step_labels[idx].color = GREEN
            elif est == "activo":
                step_icons[idx].bgcolor = GOLD
                step_icons[idx].border = ft.Border.all(1, GOLD)
                step_icons[idx].content = ft.Icon(icono_base, size=16, color="#FFFFFF")
                step_labels[idx].color = GOLD
            elif est == "error":
                step_icons[idx].bgcolor = RED
                step_icons[idx].border = ft.Border.all(1, RED)
                step_icons[idx].content = ft.Icon(ft.Icons.CLOSE, size=16, color="#FFFFFF")
                step_labels[idx].color = RED
            else:
                step_icons[idx].bgcolor = SURFACE_ALT
                step_icons[idx].border = ft.Border.all(1, BORDER)
                step_icons[idx].content = ft.Icon(icono_base, size=16, color=MUTED)
                step_labels[idx].color = MUTED
        for l_idx, linea_ctrl in enumerate(step_lines):
            est_izq = estados_stepper[l_idx] if l_idx < len(estados_stepper) else "pendiente"
            if est_izq in ("hecho", "completado"):
                linea_ctrl.bgcolor = GREEN
            elif est_izq == "activo":
                linea_ctrl.bgcolor = ft.Colors.with_opacity(0.45, GOLD)
            else:
                linea_ctrl.bgcolor = BORDER
        if motivo:
            proc_status_text.value = motivo
            try:
                actualizar_barra_estado_fn(estado.get("procesando", False), motivo)
            except Exception:
                pass
        try:
            page.update()
        except Exception:
            pass

    def set_paso(i: int, estado_paso: str, motivo: str = "") -> None:
        if 0 <= i < len(estados_stepper):
            estados_stepper[i] = "hecho" if estado_paso == "completado" else estado_paso
        renderizar_stepper(motivo)

    tarjeta_vod = tarjeta(
        titulo_seccion("Recortar VOD", ft.Icons.MOVIE_CREATION),
        banner_requisitos,
        ft.Row([vod_input, btn_elegir], spacing=8),
        ft.Row([vod_dropdown, btn_eliminar_vod], spacing=8),
        btn_procesar,
    )

    refrescar_requisitos(False)

    gancho_input = campo(
        "Gancho inicial (vacío = automático variado)",
        hint_text="Dejalo vacío para gancho automático variado",
        expand=True,
    )

    def _generar_ideas_async(btn, campo_txt, asignar_primera: bool = False) -> None:
        base = (campo_txt.value or "").strip()
        try:
            btn.disabled = True
            page.update()
        except Exception:
            pass

        def _worker() -> None:
            try:
                ideas = []
                if titulos_ia is not None:
                    try:
                        ideas = titulos_ia.generar_ideas_gancho(base or "clip de LoL", campeon="", cantidad=4)
                    except Exception:
                        ideas = []
                if asignar_primera and ideas:
                    campo_txt.value = ideas[0]
                log_fn("Ideas de gancho: " + " | ".join(ideas))
            except Exception:
                pass
            finally:
                try:
                    btn.disabled = False
                    page.update()
                except Exception:
                    pass

        threading.Thread(target=_worker, daemon=True).start()

    def _generar_ideas_gancho_ui(e=None) -> None:
        _generar_ideas_async(btn_generar_ideas, gancho_input, asignar_primera=False)

    btn_generar_ideas = boton(
        "Generar ideas",
        icono=ft.Icons.AUTO_AWESOME,
        on_click=_generar_ideas_gancho_ui,
    )

    tarjeta_gancho = ft.Container(
        bgcolor=SURFACE,
        border=ft.Border.all(1, BORDER),
        border_radius=12,
        padding=ft.Padding.symmetric(horizontal=8, vertical=2),
        content=ft.ExpansionTile(
            title=titulo_seccion("Gancho para este lote (opcional)", ft.Icons.AUTO_AWESOME),
            subtitle=ft.Text("Vacío = automático variado por clip", size=11, color=MUTED),
            expanded=False,
            dense=True,
            icon_color=GOLD,
            collapsed_icon_color=MUTED,
            controls_padding=ft.Padding.only(left=8, right=8, bottom=12, top=4),
            controls=[
                ft.Column([gancho_input, btn_generar_ideas], spacing=10, tight=True),
            ],
        ),
    )

    vista_procesar = ft.Row(
        [
            ft.Column(
                [
                    tarjeta_vod,
                    tarjeta_gancho,
                    tarjeta_logger,
                    tarjeta_vigilancia,
                ],
                expand=7,
                spacing=12,
                scroll=ft.ScrollMode.AUTO,
            ),
            ft.Column(
                [
                    tarjeta_progreso,
                    ft.Column(
                        [cabecera_consola, consola],
                        expand=True,
                        spacing=8,
                    ),
                ],
                expand=13,
                spacing=12,
            ),
        ],
        spacing=14,
        expand=True,
        vertical_alignment=ft.CrossAxisAlignment.START,
    )

    return {
        "vista": vista_procesar,
        "alternar_logger": alternar_logger,
        "bombear_logs": bombear_logs,
        "refrescar_vod_dropdown": refrescar_vod_dropdown,
        "refrescar_requisitos": refrescar_requisitos,
    }


__all__ = [
    "ControladorConsola",
    "CronometroPausable",
    "cerrar_stepper_al_finalizar",
    "construir_vista_procesar",
    "detectar_clips_nuevos_corrida",
    "detener_arbol_procesos",
    "diagnosticar_requisitos_proceso",
    "eliminar_vod_seguro",
    "formatear_tamano_archivo",
    "iterar_lineas_stream_bytes",
    "limpiar_parciales_corrida",
    "mover_clips_a_descartados",
    "parsear_linea_progreso",
    "reanudar_arbol_procesos",
    "reanudar_arbol_procesos_detallado",
    "ruta_flag_pausa_ui",
    "siguiente_estado_stepper",
    "suspender_arbol_procesos",
    "tomar_foto_salida",
    "validar_ruta_vod_eliminable",
]
