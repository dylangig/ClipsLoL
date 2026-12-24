import os
import sys
import re
import json
import shutil
import subprocess
import time
from datetime import datetime
from pathlib import Path

from config_utils import *
from config_utils import (
    FFMPEG_PATH,
    SUBPROCESS_CREATIONFLAGS,
    _fmt_dur,
    esperar_si_pausado,
    formato_tiempo,
    formato_tiempo_srt,
    obtener_duracion_video,
)


def _resolver_idioma_whisper() -> str:
    """Devuelve 'es' para LoL o 'auto' para Valorant/Otro según el perfil de juego activo."""
    try:
        import perfiles_juego as _pj
        return _pj.obtener_idioma_whisper()
    except Exception:
        return str(WHISPER_LANGUAGE or "es")


def _parsear_srt(texto: str) -> list[dict]:
    """Parsea un archivo SRT y devuelve una lista de bloques {'inicio', 'fin', 'texto'}."""
    bloques: list[dict] = []
    partes = re.split(r"\n\s*\n", (texto or "").strip())
    for parte in partes:
        lineas = [l.strip() for l in parte.strip().splitlines() if l.strip()]
        if len(lineas) < 2:
            continue
        idx = 0 if "-->" in lineas[0] else 1
        if idx >= len(lineas):
            continue
        m = re.match(
            r"^(\d{1,2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{1,2}):(\d{2}):(\d{2})[,.](\d{3})$",
            lineas[idx],
        )
        if not m:
            continue
        h1, m1, s1, ms1, h2, m2, s2, ms2 = [int(x) for x in m.groups()]
        inicio = h1 * 3600 + m1 * 60 + s1 + ms1 / 1000
        fin = h2 * 3600 + m2 * 60 + s2 + ms2 / 1000
        bloques.append({"inicio": inicio, "fin": fin, "texto": "\n".join(lineas[idx + 1:])})
    return bloques


def srt_a_texto_plano(texto_srt: str) -> str:
    """Convierte SRT en líneas '[HH:MM:SS] texto' limpiando etiquetas de ruido."""
    bloques = re.split(r"\n\s*\n", (texto_srt or "").strip())
    lineas_validas: list[str] = []
    for bloque in bloques:
        lineas = [l.strip() for l in bloque.splitlines() if l.strip()]
        if not lineas:
            continue
        idx = 0 if "-->" in lineas[0] else 1
        if idx < len(lineas) and "-->" in lineas[idx] and len(lineas) > idx + 1:
            tiempo_inicio = lineas[idx].split("-->")[0].strip().split(",")[0].split(".")[0]
            s = " ".join(lineas[idx + 1:])
            s = re.sub(r"<[^>]+>", "", s)
            s = re.sub(r"\*[^*]*\*", " ", s)
            s = re.sub(r"\[[^\]]*\]", " ", s)
            s = re.sub(r"\([^)]*\)", " ", s)
            s = re.sub(r"\s+", " ", s).strip()
            if s:
                lineas_validas.append(f"[{tiempo_inicio}] {s}")
    return "\n".join(lineas_validas)


def _ajustar_inicio_a_frase(inicio: float, bloques: list[dict] | None, max_extra: float = 4.0) -> float:
    if not bloques:
        return inicio
    try:
        for b in bloques:
            bi = float(b.get("inicio", b.get("start", 0)))
            bf = float(b.get("fin", b.get("end", bi)))
            if bi <= inicio <= bf + 0.5:
                candidato = max(0.0, bi - 0.1)
                if inicio - candidato <= max_extra:
                    return candidato
    except Exception:
        pass
    mejor = None
    for b in (bloques or []):
        try:
            bf = float(b.get("fin", b.get("end", 0)))
            bi = float(b.get("inicio", b.get("start", 0)))
        except (TypeError, ValueError):
            continue
        if bf < inicio and inicio - bf <= max_extra:
            if mejor is None or bf > mejor[1]:
                mejor = (bi, bf)
    if mejor is not None:
        return max(0.0, mejor[0] - 0.1)
    return inicio



_RE_WHISPER_LOAD_MS = re.compile(r"load\s+time\s*=\s*([\d.]+)\s*ms", re.IGNORECASE)


def formatear_resumen_transcripcion(stats: dict) -> str:
    """Construye el resumen legible de tiempos de la etapa de transcripción."""
    audio_s = max(0.0, float((stats or {}).get("audio_s") or 0.0))
    total_s = max(0.0, float((stats or {}).get("total_s") or 0.0))
    extraccion_s = max(0.0, float((stats or {}).get("extraccion_s") or 0.0))
    carga_s = max(0.0, float((stats or {}).get("carga_modelo_s") or 0.0))
    inferencia_s = max(0.0, float((stats or {}).get("inferencia_s") or 0.0))
    ventanas = max(0, int((stats or {}).get("ventanas") or 0))

    audio_min = audio_s / 60.0
    factor = (audio_s / total_s) if total_s > 0.0 else 0.0
    if total_s > 0.0:
        pct_ext = min(100.0, (extraccion_s / total_s) * 100.0)
        pct_carga = min(100.0, (carga_s / total_s) * 100.0)
        pct_inf = min(100.0, (inferencia_s / total_s) * 100.0)
        pct_otros = max(0.0, 100.0 - pct_ext - pct_carga - pct_inf)
    else:
        pct_ext = pct_carga = pct_inf = pct_otros = 0.0

    return (
        f"⏱️ Resumen Whisper: {audio_min:.1f} min de audio en {_fmt_dur(total_s)} "
        f"({factor:.1f}x, {ventanas} ventana(s)) | "
        f"extracción {pct_ext:.1f}% / carga de modelo {pct_carga:.1f}% / "
        f"inferencia {pct_inf:.1f}% / otros {pct_otros:.1f}%"
    )


def iterar_lineas_stream_bytes(stream, chunk_size: int = 256):
    """Lee un stream binario separando por b'\\r' y b'\\n' sin perder líneas de progreso."""
    if stream is None:
        return
    buf = bytearray()
    while True:
        chunk = stream.read(chunk_size)
        if not chunk:
            break
        for b in chunk:
            if b in (10, 13):  # '\n' o '\r'
                if buf:
                    yield buf.decode("utf-8", errors="replace")
                    buf.clear()
            else:
                buf.append(b)
    if buf:
        yield buf.decode("utf-8", errors="replace")


def construir_prompt_con_campeones(base: str, campeones: list[str] | None = None, max_chars: int = 240) -> str:
    """Agrega los nombres de campeones de la partida al prompt de Whisper sin exceder max_chars."""
    texto_base = str(base or "").strip()
    if not campeones:
        return texto_base
    vistos: set[str] = set()
    extras: list[str] = []
    for c in campeones:
        cs = str(c or "").strip()
        if not cs:
            continue
        k = cs.lower()
        if k in vistos or k in texto_base.lower():
            continue
        vistos.add(k)
        extras.append(cs)
    if not extras:
        return texto_base
    sufijo = " Campeones: " + ", ".join(extras) + "."
    combinado = (texto_base + sufijo).strip()
    return combinado[:max_chars] if len(combinado) > max_chars else combinado


def cargar_word_timestamps(srt_path: str | Path) -> list[dict]:
    """Lee timestamps por palabra (<srt>.words.json) si existen; si no, devuelve []."""
    p = Path(srt_path)
    cand = p.with_name(p.name + ".words.json")
    if not cand.is_file():
        return []
    try:
        data = json.loads(cand.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return [w for w in data if isinstance(w, dict) and "inicio" in w and "fin" in w and "palabra" in w]
    except Exception:
        pass
    return []


def _guardar_word_timestamps(palabras: list[dict], srt_path: Path) -> Path | None:
    if not palabras:
        return None
    dest = srt_path.with_name(srt_path.name + ".words.json")
    try:
        tmp = dest.with_suffix(".tmp")
        tmp.write_text(json.dumps(palabras, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, dest)
        return dest
    except Exception:
        return None


def _whispercpp_correr(wav_path: Path, salida_base: str, modelo: Path, prefijo: str = "",
                       timings_out: dict | None = None,
                       ventana_idx: int | None = None,
                       ventana_total: int | None = None,
                       prompt_override: str | None = None,
                       word_timestamps: bool = False,
                       progress_callback=None) -> Path:
    """Ejecuta whisper-cli sobre un wav y devuelve el .srt generado (salida_base + '.srt').
    Intenta usar --prompt con vocabulario LoL/rioplatense; si el binario no lo soporta, reintenta sin él."""
    srt_generado = Path(salida_base + ".srt")
    hilos = min(8, os.cpu_count() or 4)
    lang_w = _resolver_idioma_whisper()

    def _correr(usar_prompt: bool) -> tuple[int, list[str]]:
        cmd = [
            str(WHISPER_CPP_CLI),
            "-m", str(modelo),
            "-f", str(wav_path),
            "-l", lang_w,
            "-t", str(hilos),
            "-mc", "0",
            "-osrt",
            "-of", salida_base,
            "--print-progress",
        ]
        if usar_prompt:
            cmd += ["--prompt", prompt_override if prompt_override else WHISPER_PROMPT]
        if word_timestamps:
            cmd += ["--max-len", "1", "--split-on-word"]
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            bufsize=0,
            creationflags=SUBPROCESS_CREATIONFLAGS,
        )
        ultimas: list[str] = []
        ultimo_pct = -1
        for linea in iterar_lineas_stream_bytes(proc.stdout):
            linea = linea.strip()
            if not linea:
                continue
            m = re.search(r"progress\D{0,8}(\d{1,3})", linea, re.IGNORECASE)
            if m:
                pct = max(0, min(100, int(m.group(1))))
                if pct != ultimo_pct:
                    ultimo_pct = pct
                    v_i = ventana_idx if ventana_idx is not None else 1
                    v_t = ventana_total if ventana_total is not None else 1
                    print(
                        f"@@PROGRESS etapa=whisper ventana={v_i}/{v_t} pct={pct}",
                        flush=True,
                    )
                    if callable(progress_callback):
                        try:
                            progress_callback(int(v_i), int(v_t), int(pct))
                        except Exception:
                            pass
                continue
            ultimas.append(linea)
            if len(ultimas) > 15:
                ultimas.pop(0)
        proc.wait()
        return proc.returncode, ultimas

    t0_run = time.perf_counter()
    rc, lineas = _correr(True)
    if rc != 0:
        detalle = " | ".join(lineas[-5:]) or "sin detalle"
        if "prompt" in detalle.lower() or "unknown" in detalle.lower() or "invalid" in detalle.lower():
            print("\n⚠️ whisper-cli no aceptó --prompt; reintentando sin prompt...")
            # limpiar posible salida parcial
            try:
                srt_generado.unlink(missing_ok=True)
            except OSError:
                pass
            t0_run = time.perf_counter()
            rc, lineas = _correr(False)
        if rc != 0:
            detalle = " | ".join(lineas[-5:]) or "sin detalle"
            raise RuntimeError(f"whisper-cli terminó con código {rc}: {detalle}")
    dt_run = max(0.0, time.perf_counter() - t0_run)
    if isinstance(timings_out, dict):
        load_s = 0.0
        for _ln in lineas:
            _ml = _RE_WHISPER_LOAD_MS.search(_ln)
            if _ml:
                try:
                    load_s = max(0.0, float(_ml.group(1)) / 1000.0)
                except ValueError:
                    load_s = 0.0
        load_s = min(load_s, dt_run)
        timings_out["carga_modelo_s"] = load_s
        timings_out["inferencia_s"] = max(0.0, dt_run - load_s)
    if not srt_generado.exists():
        raise RuntimeError("whisper-cli no generó el archivo .srt esperado.")
    return srt_generado


def _fusionar_srt_partes(partes: list[tuple[Path, float]], destino: Path) -> int:
    """Une los .srt de cada parte sumando el desfase de tiempo de la parte. Devuelve la cantidad de bloques."""
    bloques_srt: list[str] = []
    n = 0
    for ruta, desfase in partes:
        try:
            texto = ruta.read_text(encoding="utf-8-sig")
        except OSError:
            continue
        for b in _parsear_srt(texto):
            n += 1
            bloques_srt.append(
                f"{n}\n{formato_tiempo_srt(b['inicio'] + desfase)} --> {formato_tiempo_srt(b['fin'] + desfase)}\n{b['texto']}"
            )
    destino.write_text("\n\n".join(bloques_srt) + ("\n" if bloques_srt else ""), encoding="utf-8")
    return n


def _transcribir_whispercpp(video_path: Path, srt_path: Path, modelo: Path | None = None,
                           prompt_override: str | None = None,
                           progress_callback=None) -> Path | None:
    """Transcribe con whisper-cli.exe (backend Vulkan en la GPU). Los VODs largos se procesan por partes
    (WHISPER_PARTE_S segundos) y, si algo falla, la siguiente corrida retoma desde la última parte terminada."""
    modelo = modelo or WHISPER_CPP_MODEL
    if not WHISPER_CPP_CLI.exists():
        print(f"⚠️ No se encontró '{WHISPER_CPP_CLI.name}' en {WHISPER_CPP_DIR}.")
        return None
    if not modelo.exists():
        print(f"⚠️ No se encontró el modelo de whisper.cpp: '{modelo.name}'.")
        return None

    try:
        duracion = obtener_duracion_video(video_path)
    except (subprocess.SubprocessError, OSError, ValueError):
        duracion = 0.0

    print("@@PROGRESS etapa=whisper estado=inicio", flush=True)
    print(f"🎙️ Transcribiendo audio con whisper.cpp (GPU Vulkan, modelo {modelo.name})...")
    t_total_0 = time.perf_counter()
    extraccion_s = 0.0
    carga_modelo_s = 0.0
    inferencia_s = 0.0

    # ---- VOD corto o partes desactivadas: una sola pasada
    if WHISPER_PARTE_S <= 0 or duracion <= WHISPER_PARTE_S * 1.2:
        wav_path = video_path.with_suffix(".whisper_tmp.wav")
        try:
            t_ext0 = time.perf_counter()
            subprocess.run(
                [str(FFMPEG_PATH or "ffmpeg"), "-y", "-i", str(video_path), "-vn", "-ac", "1", "-ar", "16000",
                 "-c:a", "pcm_s16le", "-loglevel", "error", str(wav_path)],
                check=True,
                creationflags=SUBPROCESS_CREATIONFLAGS,
            )
            extraccion_s += time.perf_counter() - t_ext0
            t_cpp: dict = {}
            _whispercpp_correr(wav_path, str(srt_path.with_suffix("")), modelo, timings_out=t_cpp, ventana_idx=1, ventana_total=1, prompt_override=prompt_override, progress_callback=progress_callback)
            carga_modelo_s += float(t_cpp.get("carga_modelo_s", 0.0))
            inferencia_s += float(t_cpp.get("inferencia_s", 0.0))
            if not srt_path.exists():
                raise RuntimeError("whisper-cli no generó el archivo .srt esperado.")
            print(f"✅ Transcripción completada (whisper.cpp): {srt_path.name}")
            print(formatear_resumen_transcripcion({
                "audio_s": duracion,
                "total_s": time.perf_counter() - t_total_0,
                "extraccion_s": extraccion_s,
                "carga_modelo_s": carga_modelo_s,
                "inferencia_s": inferencia_s,
                "ventanas": 1,
            }))
            print("@@PROGRESS etapa=whisper estado=fin", flush=True)
            return srt_path
        finally:
            if wav_path.exists():
                try:
                    wav_path.unlink()
                except OSError:
                    pass

    # ---- VOD largo: por partes, reanudable
    carpeta = video_path.with_suffix(".whisper_parts")
    carpeta.mkdir(exist_ok=True)
    n_partes = int(-(-duracion // WHISPER_PARTE_S))
    partes_ok: list[tuple[Path, float]] = []
    audio_proc_s = 0.0
    ventanas_proc = 0
    for i in range(n_partes):
        inicio = i * WHISPER_PARTE_S
        dur = min(WHISPER_PARTE_S, duracion - inicio)
        base = str(carpeta / f"parte_{i:03d}")
        srt_parte = Path(base + ".srt")
        etiqueta = f" [parte {i + 1}/{n_partes}]"
        if srt_parte.exists():
            print(f"⚡ Parte {i + 1}/{n_partes} ya transcrita. Reutilizando.")
            print(f"@@PROGRESS etapa=whisper ventana={i + 1}/{n_partes} pct=100", flush=True)
            if callable(progress_callback):
                try:
                    progress_callback(int(i + 1), int(n_partes), 100)
                except Exception:
                    pass
            partes_ok.append((srt_parte, float(inicio)))
            continue
        wav = Path(base + ".wav")
        try:
            t_ext0 = time.perf_counter()
            subprocess.run(
                [str(FFMPEG_PATH or "ffmpeg"), "-y", "-ss", f"{inicio:.3f}", "-t", f"{dur:.3f}", "-i", str(video_path), "-vn",
                 "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", "-loglevel", "error", str(wav)],
                check=True,
                creationflags=SUBPROCESS_CREATIONFLAGS,
            )
            extraccion_s += time.perf_counter() - t_ext0
            t_cpp = {}
            _whispercpp_correr(wav, base, modelo, prefijo=etiqueta, timings_out=t_cpp, ventana_idx=i + 1, ventana_total=n_partes, prompt_override=prompt_override, progress_callback=progress_callback)
            carga_modelo_s += float(t_cpp.get("carga_modelo_s", 0.0))
            inferencia_s += float(t_cpp.get("inferencia_s", 0.0))
            audio_proc_s += max(0.0, float(dur))
            ventanas_proc += 1
        finally:
            if wav.exists():
                try:
                    wav.unlink()
                except OSError:
                    pass
        print(f"   ✅ Parte {i + 1}/{n_partes} lista.")
        partes_ok.append((srt_parte, float(inicio)))

    total = _fusionar_srt_partes(partes_ok, srt_path)
    if not srt_path.exists():
        raise RuntimeError("No se pudo generar el .srt final a partir de las partes.")
    shutil.rmtree(carpeta, ignore_errors=True)
    print(f"✅ Transcripción completada (whisper.cpp, {n_partes} partes, {total} bloques): {srt_path.name}")
    print(formatear_resumen_transcripcion({
        "audio_s": audio_proc_s,
        "total_s": time.perf_counter() - t_total_0,
        "extraccion_s": extraccion_s,
        "carga_modelo_s": carga_modelo_s,
        "inferencia_s": inferencia_s,
        "ventanas": ventanas_proc,
    }))
    print("@@PROGRESS etapa=whisper estado=fin", flush=True)
    return srt_path


def _vad_disponible() -> bool:
    """Verifica si silero_vad_v6.onnx existe en faster_whisper o en _MEIPASS."""
    candidatos: list[Path] = []
    try:
        from faster_whisper.utils import get_assets_path
        assets_dir = get_assets_path()
        if assets_dir:
            candidatos.append(Path(assets_dir) / "silero_vad_v6.onnx")
    except Exception:
        pass
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidatos.append(Path(meipass) / "faster_whisper" / "assets" / "silero_vad_v6.onnx")
    return any(p.is_file() for p in candidatos)


_FW_MODEL_CACHE: dict[tuple, object] = {}


def _parchear_pyav_compat() -> None:
    """Parchea av.open para builds de PyAV que no aceptan metadata_errors."""
    try:
        import av as _av
        if not getattr(_av, "_open_patched", False):
            _orig_av_open = _av.open
            def _av_open_compat(*args, **kwargs):
                kwargs.pop("metadata_errors", None)
                return _orig_av_open(*args, **kwargs)
            _av.open = _av_open_compat
            _av._open_patched = True
            try:
                import faster_whisper.audio as _fw_audio
                _fw_audio.av.open = _av_open_compat
            except Exception:
                pass
    except Exception:
        pass


def _obtener_faster_whisper_model():
    """Devuelve una instancia cacheada de faster-whisper en CPU con cpu_threads acotado."""
    _parchear_pyav_compat()
    from faster_whisper import WhisperModel

    cpu_threads = max(2, min(6, (os.cpu_count() or 4) // 2 or 2))
    cache_key = (WhisperModel, WHISPER_MODEL_SIZE, "int8", cpu_threads)
    modelo = _FW_MODEL_CACHE.get(cache_key)
    if modelo is not None:
        return modelo, 0.0
    t_carga0 = time.perf_counter()
    try:
        modelo = WhisperModel(WHISPER_MODEL_SIZE, device="cpu", compute_type="int8", cpu_threads=cpu_threads)
    except TypeError:
        modelo = WhisperModel(WHISPER_MODEL_SIZE, device="cpu", compute_type="int8")
    carga_s = time.perf_counter() - t_carga0
    _FW_MODEL_CACHE[cache_key] = modelo
    return modelo, carga_s


def _transcribir_fasterwhisper(video_path: Path, srt_path: Path, prompt_override: str | None = None,
                               word_timestamps: bool = False,
                               progress_callback=None) -> Path | None:
    """Transcribe con faster-whisper en CPU (fallback). Devuelve None si no es posible."""
    try:
        model, carga_modelo_s = _obtener_faster_whisper_model()
    except ImportError:
        print("⚠️ faster-whisper no está instalado (pip install faster-whisper).")
        return None

    usar_vad = _vad_disponible()
    if not usar_vad:
        print("⚠️ No se encontró silero_vad_v6.onnx; desactivando vad_filter para evitar fallo ONNX.")

    print("@@PROGRESS etapa=whisper estado=inicio", flush=True)
    print(f"🎙️ Transcribiendo audio con faster-whisper '{WHISPER_MODEL_SIZE}' (CPU, esto puede tardar bastante)...")
    t_total_0 = time.perf_counter()
    extraccion_s = 0.0
    inferencia_s = 0.0
    wav_fallback: Path | None = None
    try:
        t_inf0 = time.perf_counter()
        _lang_w = _resolver_idioma_whisper()
        _lang_fw = None if _lang_w == "auto" else _lang_w
        try:
            segments, info = model.transcribe(
                str(video_path), beam_size=2, language=_lang_fw,
                vad_filter=usar_vad, initial_prompt=(prompt_override if prompt_override else WHISPER_INITIAL_PROMPT),
                word_timestamps=bool(word_timestamps),
            )
        except (IndexError, ValueError, RuntimeError) as exc_dec:
            # Fallback ante contenedores raros o sin pista compatible con PyAV (ej. 'tuple index out of range').
            wav_fallback = video_path.with_suffix(".fw_tmp.wav")
            t_ext0 = time.perf_counter()
            res_wav = subprocess.run(
                [str(FFMPEG_PATH or "ffmpeg"), "-y", "-i", str(video_path), "-vn", "-ac", "1", "-ar", "16000",
                 "-c:a", "pcm_s16le", "-loglevel", "error", str(wav_fallback)],
                capture_output=True,
                creationflags=SUBPROCESS_CREATIONFLAGS,
            )
            extraccion_s += time.perf_counter() - t_ext0
            if res_wav.returncode != 0 or not wav_fallback.exists() or wav_fallback.stat().st_size < 100:
                raise RuntimeError(f"El video no tiene pista de audio válida ({exc_dec})") from exc_dec
            t_inf0 = time.perf_counter()
            segments, info = model.transcribe(
                str(wav_fallback), beam_size=2, language=_lang_fw,
                vad_filter=usar_vad, initial_prompt=(prompt_override if prompt_override else WHISPER_INITIAL_PROMPT),
                word_timestamps=bool(word_timestamps),
            )
        duracion_total = float(getattr(info, "duration", 0) or 0)

        with open(srt_path, "w", encoding="utf-8") as f:
            for i, segment in enumerate(segments, start=1):
                f.write(
                    f"{i}\n"
                    f"{formato_tiempo_srt(segment.start)} --> {formato_tiempo_srt(segment.end)}\n"
                    f"{segment.text.strip()}\n\n"
                )
                if i % 10 == 0 and duracion_total > 0:
                    pct_fw = max(0, min(100, int(round(segment.start / duracion_total * 100))))
                    print(f"@@PROGRESS etapa=whisper ventana=1/1 pct={pct_fw}", flush=True)
                    if callable(progress_callback):
                        try:
                            progress_callback(1, 1, int(pct_fw))
                        except Exception:
                            pass
        inferencia_s += time.perf_counter() - t_inf0
    finally:
        if wav_fallback is not None and wav_fallback.exists():
            try:
                wav_fallback.unlink()
            except OSError:
                pass

    if not srt_path.exists() or srt_path.stat().st_size == 0:
        raise RuntimeError("faster-whisper no generó un .srt válido.")
    print(f"✅ Transcripción completada (faster-whisper): {srt_path.name}")
    print(formatear_resumen_transcripcion({
        "audio_s": duracion_total,
        "total_s": time.perf_counter() - t_total_0,
        "extraccion_s": extraccion_s,
        "carga_modelo_s": carga_modelo_s,
        "inferencia_s": inferencia_s,
        "ventanas": 1,
    }))
    print("@@PROGRESS etapa=whisper estado=fin", flush=True)
    return srt_path


_ALUCINACIONES_WHISPER = re.compile(
    r"^\W*(subt[ií]tulos?( realizados?| hechos?)?( por la comunidad de)? ?amara\.org|amara\.org|"
    r"gracias por ver (el|este) v[ií]deo|suscr[ií]bete( al canal)?|\[?\(?m[uú]sica\)?\]?)\W*$",
    re.IGNORECASE,
)


def depurar_repeticiones_srt(srt_path: Path, ventana_s: float = 90.0) -> int:
    """Elimina bloques de subtítulo cuyo texto repite el bloque anterior dentro de una ventana corta."""
    try:
        texto = srt_path.read_text(encoding="utf-8-sig")
    except OSError:
        return 0

    bloques: list[tuple[float, float, list[str]]] = []
    for parte in re.split(r"\n\s*\n", texto.strip()):
        lineas = [l for l in parte.splitlines() if l.strip()]
        if not lineas:
            continue
        idx = 0 if "-->" in lineas[0] else 1
        if idx >= len(lineas) or "-->" not in lineas[idx]:
            continue
        marcas = lineas[idx].split("-->")
        inicio = _segundos_de_marca_srt(marcas[0])
        fin = _segundos_de_marca_srt(marcas[1]) if len(marcas) > 1 else None
        cuerpo = lineas[idx + 1:]
        if inicio is None or fin is None or not cuerpo:
            continue
        bloques.append((inicio, fin, cuerpo))

    limpios: list[tuple[float, float, list[str]]] = []
    eliminados = 0
    for inicio, fin, cuerpo in bloques:
        clave = " ".join(cuerpo).strip().lower()
        if _ALUCINACIONES_WHISPER.match(clave):
            eliminados += 1
            continue
        if limpios:
            prev_inicio, prev_clave = limpios[-1][0], " ".join(limpios[-1][2]).strip().lower()
            if clave == prev_clave and inicio - prev_inicio <= ventana_s:
                eliminados += 1
                continue
        limpios.append((inicio, fin, cuerpo))

    if not eliminados or not limpios:
        return 0

    partes = [
        f"{i}\n{formato_tiempo_srt(inicio)} --> {formato_tiempo_srt(fin)}\n" + "\n".join(cuerpo)
        for i, (inicio, fin, cuerpo) in enumerate(limpios, start=1)
    ]
    try:
        srt_path.write_text("\n\n".join(partes) + "\n", encoding="utf-8")
    except OSError:
        return 0
    return eliminados


def _segundos_de_marca_srt(marca: str) -> float | None:
    m = re.match(r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{3})", marca.strip())
    if not m:
        return None
    h, mi, s, ms = (int(x) for x in m.groups())
    return h * 3600 + mi * 60 + s + ms / 1000


def _resolver_prompts_whisper_perfil(campeones_prompt: list[str] | None = None) -> tuple[str, str]:
    base_cpp = WHISPER_PROMPT
    base_fw = WHISPER_INITIAL_PROMPT
    try:
        import perfiles_juego as _pj
        p_cpp, p_fw = _pj.obtener_whisper_prompts()
        if p_cpp:
            base_cpp = p_cpp
        if p_fw:
            base_fw = p_fw
    except Exception:
        pass
    return (
        construir_prompt_con_campeones(base_cpp, campeones_prompt),
        construir_prompt_con_campeones(base_fw, campeones_prompt),
    )


def generar_srt_nativo(video_path: Path, campeones_prompt: list[str] | None = None,
                       progress_callback=None) -> Path | None:
    """Genera el .srt del VOD si no existe, usando el backend configurado."""
    srt_path = video_path.with_suffix(".srt")
    if srt_path.exists():
        print(f"⚡ El archivo SRT ya existe. Reutilizando '{srt_path.name}'.")
        return srt_path

    prompt_cpp, prompt_fw = _resolver_prompts_whisper_perfil(campeones_prompt)

    backend = TRANSCRIBE_BACKEND
    intentos: list[tuple[str, Path | None]] = []
    if backend == "whispercpp":
        intentos = [("whispercpp", WHISPER_CPP_MODEL)]
        if WHISPER_CPP_MODEL_FALLBACK != WHISPER_CPP_MODEL and WHISPER_CPP_MODEL_FALLBACK.exists():
            intentos.append(("whispercpp", WHISPER_CPP_MODEL_FALLBACK))
    elif backend == "fasterwhisper":
        intentos = [("fasterwhisper", None)]
    else:
        if backend != "auto":
            print(f"⚠️ TRANSCRIBE_BACKEND desconocido ('{backend}'). Usando 'auto'.")
        intentos = [("whispercpp", WHISPER_CPP_MODEL)]
        if WHISPER_CPP_MODEL_FALLBACK != WHISPER_CPP_MODEL and WHISPER_CPP_MODEL_FALLBACK.exists():
            intentos.append(("whispercpp", WHISPER_CPP_MODEL_FALLBACK))
        intentos.append(("fasterwhisper", None))

    for nombre, modelo in intentos:
        etiqueta = nombre if modelo is None else f"{nombre} [{modelo.name}]"
        try:
            if nombre == "whispercpp":
                resultado = _transcribir_whispercpp(video_path, srt_path, modelo=modelo, prompt_override=prompt_cpp, progress_callback=progress_callback)
            else:
                resultado = _transcribir_fasterwhisper(video_path, srt_path, prompt_override=prompt_fw, progress_callback=progress_callback)
            if resultado is not None and resultado.exists():
                repetidos = depurar_repeticiones_srt(resultado)
                if repetidos:
                    print(f"🧹 {repetidos} bloque(s) de subtítulo repetido(s) eliminados (loop de alucinación).")
                return resultado
        except Exception as e:
            print(f"⚠️ El intento '{etiqueta}' falló: {e}")
        if srt_path.exists():
            try:
                srt_path.unlink()
            except OSError:
                pass

    print(f"❌ No se pudo transcribir '{video_path.name}' con ningún backend disponible.")
    return None


def leer_srt_texto(srt_path: Path) -> str:
    with open(srt_path, "r", encoding="utf-8-sig") as f:
        texto = f.read()
    texto_limpio = srt_a_texto_plano(texto)
    if not texto_limpio:
        raise ValueError(f"Transcripción vacía o mal formateada en '{srt_path}'.")
    return texto_limpio


def limpiar_temporales_ventanas(carpeta: Path) -> int:
    """Elimina archivos .tmp huérfanos y .srt vacíos (0 bytes) de una carpeta .ventanas."""
    carpeta = Path(carpeta)
    if not carpeta.is_dir():
        return 0
    eliminados = 0
    for p in list(carpeta.iterdir()):
        try:
            if not p.is_file():
                continue
            nombre_l = p.name.lower()
            if nombre_l.endswith(".tmp") or nombre_l.endswith(".tmp.srt"):
                p.unlink(missing_ok=True)
                eliminados += 1
            elif nombre_l.endswith(".srt") and p.stat().st_size == 0:
                p.unlink(missing_ok=True)
                eliminados += 1
        except OSError:
            continue
    return eliminados


def _srt_ventana_valido(path: Path) -> bool:
    try:
        return path.is_file() and path.stat().st_size > 0
    except OSError:
        return False


def transcribir_ventanas(video_path: Path, ventanas: list[tuple[float, float]], campeones_prompt: list[str] | None = None,
                         progress_callback=None) -> Path | None:
    """Transcribe SOLO las ventanas de los clips (no las 8 horas) y devuelve un .srt 'ralo' con tiempos del VOD.
    Usa whisper.cpp si está disponible y cae automáticamente a faster-whisper ('small' en CPU) si no lo está.
    Se guarda en <vod>.ventanas/ventanas.srt para que no se confunda con una transcripción completa."""
    if not ventanas:
        return None
    prompt_cpp, prompt_fw = _resolver_prompts_whisper_perfil(campeones_prompt)

    t_total_0 = time.perf_counter()
    extraccion_s = 0.0
    carga_modelo_s = 0.0
    inferencia_s = 0.0
    audio_proc_s = 0.0
    ventanas_proc = 0

    modelo_cpp = WHISPER_CPP_MODEL if WHISPER_CPP_MODEL.exists() else WHISPER_CPP_MODEL_FALLBACK
    usar_cpp = bool(WHISPER_CPP_CLI.exists() and modelo_cpp.exists())
    fw_model = None
    usar_vad = False

    def _cargar_fw_ventanas() -> bool:
        nonlocal fw_model, usar_vad, carga_modelo_s
        if fw_model is not None:
            return True
        try:
            usar_vad = _vad_disponible()
            if not usar_vad:
                print("⚠️ No se encontró silero_vad_v6.onnx; desactivando vad_filter en ventanas.")
            fw_model, c_s = _obtener_faster_whisper_model()
            carga_modelo_s += c_s
            return True
        except Exception as e:
            print(f"ℹ️ faster-whisper no está disponible ({e}).")
            return False

    if not usar_cpp:
        if not _cargar_fw_ventanas():
            print("ℹ️ whisper.cpp y faster-whisper no están disponibles: los clips saldrán sin diálogo para los títulos.")
            return None

    carpeta = video_path.with_suffix(".ventanas")
    carpeta.mkdir(exist_ok=True)
    limpiar_temporales_ventanas(carpeta)
    partes: list[tuple[Path, float]] = []
    total_v = len(ventanas)
    total_s = sum(max(0.0, f - i) for i, f in ventanas)
    etiqueta_backend = f"whisper.cpp ({modelo_cpp.name})" if usar_cpp else f"faster-whisper '{WHISPER_MODEL_SIZE}' (CPU)"
    print("@@PROGRESS etapa=whisper estado=inicio", flush=True)
    print(f"🎙️ Transcribiendo solo {total_v} ventana(s) de clip ({_fmt_dur(total_s)} de audio) "
          f"con {etiqueta_backend}...")
    ventanas_cacheadas = 0
    ventanas_fallidas = 0
    resueltas_batch: set[Path] = set()

    # Optimización: cuando usar_cpp está activo y hay >=2 ventanas pendientes (<=25 min total),
    # concatenar los WAV con 1.5s de silencio separador y correr whisper-cli UNA SOLA VEZ
    # (carga el modelo de ~1.5 GB 1 sola vez en lugar de N veces).
    pendientes_batch = [
        (n, float(ini), float(fin), carpeta / f"v_{int(ini):06d}_{int(fin):06d}.srt")
        for n, (ini, fin) in enumerate(ventanas, start=1)
        if not _srt_ventana_valido(carpeta / f"v_{int(ini):06d}_{int(fin):06d}.srt")
    ]
    dur_pend_total = sum(max(1.0, fin - ini) for _, ini, fin, _ in pendientes_batch)
    if usar_cpp and len(pendientes_batch) >= 2 and dur_pend_total <= 1500.0:
        import wave
        batch_wav = carpeta / f"_batch_{os.getpid()}.wav"
        batch_base = str(carpeta / f"_batch_{os.getpid()}.tmp")
        batch_srt = Path(batch_base + ".srt")
        wavs_tmp: list[Path] = []
        mapa_batch: list[tuple[float, float, float, Path]] = []
        try:
            silencio_s = 1.5
            silencio_frames = int(16000 * silencio_s)
            silencio_bytes = b"\x00" * (silencio_frames * 2)
            offset_frames = 0
            with wave.open(str(batch_wav), "wb") as wf_out:
                wf_out.setnchannels(1)
                wf_out.setsampwidth(2)
                wf_out.setframerate(16000)
                for n_b, ini_b, fin_b, srt_v_b in pendientes_batch:
                    esperar_si_pausado(f"Whisper extracción batch {n_b}/{total_v}")
                    dur_b = max(1.0, fin_b - ini_b)
                    w_seg = carpeta / f"_bseg_{n_b:04d}.wav"
                    wavs_tmp.append(w_seg)
                    t_ext0 = time.perf_counter()
                    subprocess.run(
                        [str(FFMPEG_PATH or "ffmpeg"), "-y", "-ss", f"{ini_b:.3f}", "-t", f"{dur_b:.3f}",
                         "-i", str(video_path), "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
                         "-loglevel", "error", str(w_seg)],
                        check=True,
                        creationflags=SUBPROCESS_CREATIONFLAGS,
                    )
                    extraccion_s += time.perf_counter() - t_ext0
                    with wave.open(str(w_seg), "rb") as wf_in:
                        pcm = wf_in.readframes(wf_in.getnframes())
                        n_fr = len(pcm) // 2
                    if n_fr <= 0:
                        continue
                    ini_off_s = offset_frames / 16000.0
                    dur_real_s = n_fr / 16000.0
                    wf_out.writeframes(pcm)
                    wf_out.writeframes(silencio_bytes)
                    offset_frames += n_fr + silencio_frames
                    mapa_batch.append((ini_off_s, ini_off_s + dur_real_s, dur_real_s, srt_v_b))
                    try:
                        w_seg.unlink(missing_ok=True)
                    except OSError:
                        pass

            if len(mapa_batch) >= 2:
                print(
                    f"⚡ Modo batch whisper.cpp: transcribiendo {len(mapa_batch)} ventanas en 1 sola carga de modelo "
                    f"({_fmt_dur(sum(m[2] for m in mapa_batch))} de audio)..."
                )
                t_cpp_b: dict = {}
                _whispercpp_correr(
                    batch_wav, batch_base, modelo_cpp,
                    prefijo=f" [batch {len(mapa_batch)} ventanas]",
                    timings_out=t_cpp_b,
                    ventana_idx=1,
                    ventana_total=1,
                    prompt_override=prompt_cpp,
                    progress_callback=progress_callback,
                )
                carga_modelo_s += float(t_cpp_b.get("carga_modelo_s", 0.0))
                inferencia_s += float(t_cpp_b.get("inferencia_s", 0.0))
                bloques_batch = _parsear_srt(batch_srt.read_text(encoding="utf-8-sig")) if batch_srt.exists() else []
                por_ventana: list[list[dict]] = [[] for _ in mapa_batch]
                for blk in bloques_batch:
                    mid = 0.5 * (float(blk["inicio"]) + float(blk["fin"]))
                    for idx_m, (o_ini, o_fin, d_real, _sv) in enumerate(mapa_batch):
                        if (o_ini - 0.35) <= mid <= (o_fin + 0.35):
                            s_rel = max(0.0, min(d_real, float(blk["inicio"]) - o_ini))
                            e_rel = max(s_rel + 0.05, min(d_real, float(blk["fin"]) - o_ini))
                            por_ventana[idx_m].append({"inicio": s_rel, "fin": e_rel, "texto": blk["texto"]})
                            break
                for idx_m, (_o_ini, _o_fin, d_real, srt_v_b) in enumerate(mapa_batch):
                    srt_tmp_b = srt_v_b.with_suffix(".tmp.srt")
                    blks_v = por_ventana[idx_m]
                    if blks_v:
                        txt_v = "\n\n".join(
                            f"{i_b}\n{formato_tiempo_srt(b['inicio'])} --> {formato_tiempo_srt(b['fin'])}\n{b['texto']}"
                            for i_b, b in enumerate(blks_v, start=1)
                        ) + "\n"
                    else:
                        txt_v = "\n"
                    srt_tmp_b.write_text(txt_v, encoding="utf-8")
                    os.replace(srt_tmp_b, srt_v_b)
                    resueltas_batch.add(srt_v_b)
                    audio_proc_s += d_real
                    ventanas_proc += 1
        except Exception as e_batch:
            print(f"⚠️ Batch whisper.cpp no completó ({e_batch}); reintentando ventana por ventana.")
        finally:
            for _f_b in [batch_wav, batch_srt, *wavs_tmp]:
                try:
                    if _f_b.exists():
                        _f_b.unlink()
                except OSError:
                    pass

    try:
        for n, (ini, fin) in enumerate(ventanas, start=1):
            esperar_si_pausado(f"Whisper ventana {n}/{total_v}")
            base = str(carpeta / f"v_{int(ini):06d}_{int(fin):06d}")
            srt_v = Path(base + ".srt")
            if srt_v in resueltas_batch:
                partes.append((srt_v, float(ini)))
                continue
            if not _srt_ventana_valido(srt_v):
                if srt_v.exists():
                    try:
                        srt_v.unlink()
                    except OSError:
                        pass
                wav = Path(base + ".wav")
                base_tmp = base + ".tmp"
                srt_tmp = Path(base_tmp + ".srt")
                dur_v = max(1.0, float(fin) - float(ini))
                print(f"@@PROGRESS etapa=whisper ventana={n}/{total_v} pct=0", flush=True)
                if callable(progress_callback):
                    try:
                        progress_callback(int(n), int(total_v), 0)
                    except Exception:
                        pass
                try:
                    t_ext0 = time.perf_counter()
                    subprocess.run(
                        [str(FFMPEG_PATH or "ffmpeg"), "-y", "-ss", f"{ini:.3f}", "-t", f"{dur_v:.3f}", "-i", str(video_path),
                         "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", "-loglevel", "error", str(wav)],
                        check=True,
                        creationflags=SUBPROCESS_CREATIONFLAGS,
                    )
                    extraccion_s += time.perf_counter() - t_ext0
                    if usar_cpp:
                        try:
                            t_cpp: dict = {}
                            _whispercpp_correr(
                                wav, base_tmp, modelo_cpp,
                                prefijo=f" [ventana {n}/{total_v}]",
                                timings_out=t_cpp,
                                ventana_idx=n,
                                ventana_total=total_v,
                                prompt_override=prompt_cpp,
                                progress_callback=progress_callback,
                            )
                            carga_modelo_s += float(t_cpp.get("carga_modelo_s", 0.0))
                            inferencia_s += float(t_cpp.get("inferencia_s", 0.0))
                            if not _srt_ventana_valido(srt_tmp):
                                srt_tmp.write_text("\n", encoding="utf-8")
                            os.replace(srt_tmp, srt_v)
                        except Exception as e_cpp:
                            # Si Vulkan/whisper-cli falla (iGPU antigua/driver), caer automáticamente a faster-whisper CPU.
                            if _cargar_fw_ventanas():
                                print(
                                    f"⚠️ whisper.cpp falló en ventana {n}/{total_v} ({e_cpp}); "
                                    f"cambiando automáticamente a faster-whisper '{WHISPER_MODEL_SIZE}' (CPU)."
                                )
                                usar_cpp = False
                            else:
                                raise
                    if not usar_cpp:
                        t_inf0 = time.perf_counter()
                        _lang_v = _resolver_idioma_whisper()
                        _lang_fw_v = None if _lang_v == "auto" else _lang_v
                        segments, _info = fw_model.transcribe(
                            str(wav), beam_size=2, language=_lang_fw_v,
                            vad_filter=usar_vad, initial_prompt=prompt_fw,
                        )
                        bloques_v = []
                        for idx_s, seg in enumerate(segments, start=1):
                            texto_s = (seg.text or "").strip()
                            if texto_s:
                                bloques_v.append(
                                    f"{idx_s}\n{formato_tiempo_srt(seg.start)} --> {formato_tiempo_srt(seg.end)}\n{texto_s}"
                                )
                        inferencia_s += time.perf_counter() - t_inf0
                        contenido_srt = "\n\n".join(bloques_v) + "\n"
                        srt_tmp.write_text(contenido_srt, encoding="utf-8")
                        os.replace(srt_tmp, srt_v)
                    audio_proc_s += dur_v
                    ventanas_proc += 1
                    print(f"@@PROGRESS etapa=whisper ventana={n}/{total_v} pct=100", flush=True)
                    if callable(progress_callback):
                        try:
                            progress_callback(int(n), int(total_v), 100)
                        except Exception:
                            pass
                except Exception as e:
                    ventanas_fallidas += 1
                    print(f"⚠️ No se pudo transcribir la ventana {n}/{total_v} ({e}).")
                    continue
                finally:
                    for _tmp_f in (wav, srt_tmp):
                        if _tmp_f.exists():
                            try:
                                _tmp_f.unlink()
                            except OSError:
                                pass
            else:
                ventanas_cacheadas += 1
                print(f"@@PROGRESS etapa=whisper ventana={n}/{total_v} pct=100", flush=True)
            if _srt_ventana_valido(srt_v):
                partes.append((srt_v, float(ini)))
            if n % 10 == 0 and n < total_v:
                print(f"🎙️ Whisper: {n}/{total_v} ventanas procesadas...")
        print(
            f"✅ Whisper completado: {len(partes)}/{total_v} ventanas listas "
            f"(nuevas={ventanas_proc}, cacheadas={ventanas_cacheadas}, fallidas={ventanas_fallidas})."
        )
        print(formatear_resumen_transcripcion({
            "audio_s": audio_proc_s,
            "total_s": time.perf_counter() - t_total_0,
            "extraccion_s": extraccion_s,
            "carga_modelo_s": carga_modelo_s,
            "inferencia_s": inferencia_s,
            "ventanas": ventanas_proc,
        }))
    finally:
        print("@@PROGRESS etapa=whisper estado=fin", flush=True)
    if not partes:
        return None
    destino = carpeta / "ventanas.srt"
    _fusionar_srt_partes(partes, destino)
    depurar_repeticiones_srt(destino)
    return destino

