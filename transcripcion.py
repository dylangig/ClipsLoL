import os
import sys
import re
import json
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

from config_utils import *
from config_utils import (
    FFMPEG_PATH,
    SUBPROCESS_CREATIONFLAGS,
    _fmt_dur,
    formato_tiempo,
    formato_tiempo_srt,
    obtener_duracion_video,
)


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



def _whispercpp_correr(wav_path: Path, salida_base: str, modelo: Path, prefijo: str = "") -> Path:
    """Ejecuta whisper-cli sobre un wav y devuelve el .srt generado (salida_base + '.srt').
    Intenta usar --prompt con vocabulario LoL/rioplatense; si el binario no lo soporta, reintenta sin él."""
    srt_generado = Path(salida_base + ".srt")
    hilos = min(8, os.cpu_count() or 4)

    def _correr(usar_prompt: bool) -> tuple[int, list[str]]:
        cmd = [
            str(WHISPER_CPP_CLI),
            "-m", str(modelo),
            "-f", str(wav_path),
            "-l", WHISPER_LANGUAGE,
            "-t", str(hilos),
            "-mc", "0",
            "-osrt",
            "-of", salida_base,
            "--print-progress",
        ]
        if usar_prompt:
            cmd += ["--prompt", WHISPER_PROMPT]
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=SUBPROCESS_CREATIONFLAGS,
        )
        ultimas: list[str] = []
        for linea in proc.stdout:
            linea = linea.rstrip()
            if not linea:
                continue
            m = re.search(r"progress\D{0,8}(\d{1,3})", linea, re.IGNORECASE)
            if m:
                print(f"   ⏳ Transcripción{prefijo}: {m.group(1):>3}%   ", end="\r")
                continue
            ultimas.append(linea)
            if len(ultimas) > 15:
                ultimas.pop(0)
        proc.wait()
        return proc.returncode, ultimas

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
            rc, lineas = _correr(False)
        if rc != 0:
            detalle = " | ".join(lineas[-5:]) or "sin detalle"
            raise RuntimeError(f"whisper-cli terminó con código {rc}: {detalle}")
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


def _transcribir_whispercpp(video_path: Path, srt_path: Path, modelo: Path | None = None) -> Path | None:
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

    print(f"🎙️ Transcribiendo audio con whisper.cpp (GPU Vulkan, modelo {modelo.name})...")

    # ---- VOD corto o partes desactivadas: una sola pasada
    if WHISPER_PARTE_S <= 0 or duracion <= WHISPER_PARTE_S * 1.2:
        wav_path = video_path.with_suffix(".whisper_tmp.wav")
        try:
            subprocess.run(
                [str(FFMPEG_PATH or "ffmpeg"), "-y", "-i", str(video_path), "-vn", "-ac", "1", "-ar", "16000",
                 "-c:a", "pcm_s16le", "-loglevel", "error", str(wav_path)],
                check=True,
                creationflags=SUBPROCESS_CREATIONFLAGS,
            )
            _whispercpp_correr(wav_path, str(srt_path.with_suffix("")), modelo)
            if not srt_path.exists():
                raise RuntimeError("whisper-cli no generó el archivo .srt esperado.")
            print(f"\n✅ Transcripción completada (whisper.cpp): {srt_path.name}")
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
    for i in range(n_partes):
        inicio = i * WHISPER_PARTE_S
        dur = min(WHISPER_PARTE_S, duracion - inicio)
        base = str(carpeta / f"parte_{i:03d}")
        srt_parte = Path(base + ".srt")
        etiqueta = f" [parte {i + 1}/{n_partes}]"
        if srt_parte.exists():
            print(f"⚡ Parte {i + 1}/{n_partes} ya transcrita. Reutilizando.")
            partes_ok.append((srt_parte, float(inicio)))
            continue
        wav = Path(base + ".wav")
        try:
            subprocess.run(
                [str(FFMPEG_PATH or "ffmpeg"), "-y", "-ss", f"{inicio:.3f}", "-t", f"{dur:.3f}", "-i", str(video_path), "-vn",
                 "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", "-loglevel", "error", str(wav)],
                check=True,
                creationflags=SUBPROCESS_CREATIONFLAGS,
            )
            _whispercpp_correr(wav, base, modelo, prefijo=etiqueta)
        finally:
            if wav.exists():
                try:
                    wav.unlink()
                except OSError:
                    pass
        print(f"   ✅ Parte {i + 1}/{n_partes} lista.            ")
        partes_ok.append((srt_parte, float(inicio)))

    total = _fusionar_srt_partes(partes_ok, srt_path)
    if not srt_path.exists():
        raise RuntimeError("No se pudo generar el .srt final a partir de las partes.")
    shutil.rmtree(carpeta, ignore_errors=True)
    print(f"\n✅ Transcripción completada (whisper.cpp, {n_partes} partes, {total} bloques): {srt_path.name}")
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


def _transcribir_fasterwhisper(video_path: Path, srt_path: Path) -> Path | None:
    """Transcribe con faster-whisper en CPU (fallback). Devuelve None si no es posible."""
    # Compatibilidad: este build de PyAV no acepta metadata_errors en av.open.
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
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        print("⚠️ faster-whisper no está instalado (pip install faster-whisper).")
        return None

    usar_vad = _vad_disponible()
    if not usar_vad:
        print("⚠️ No se encontró silero_vad_v6.onnx; desactivando vad_filter para evitar fallo ONNX.")

    print(f"🎙️ Transcribiendo audio con faster-whisper '{WHISPER_MODEL_SIZE}' (CPU, esto puede tardar bastante)...")
    model = WhisperModel(WHISPER_MODEL_SIZE, device="cpu", compute_type="int8")
    wav_fallback: Path | None = None
    try:
        try:
            segments, info = model.transcribe(
                str(video_path), beam_size=5, language=WHISPER_LANGUAGE,
                vad_filter=usar_vad, initial_prompt=WHISPER_INITIAL_PROMPT,
            )
        except (IndexError, ValueError, RuntimeError) as exc_dec:
            # Fallback ante contenedores raros o sin pista compatible con PyAV (ej. 'tuple index out of range').
            wav_fallback = video_path.with_suffix(".fw_tmp.wav")
            res_wav = subprocess.run(
                [str(FFMPEG_PATH or "ffmpeg"), "-y", "-i", str(video_path), "-vn", "-ac", "1", "-ar", "16000",
                 "-c:a", "pcm_s16le", "-loglevel", "error", str(wav_fallback)],
                capture_output=True,
                creationflags=SUBPROCESS_CREATIONFLAGS,
            )
            if res_wav.returncode != 0 or not wav_fallback.exists() or wav_fallback.stat().st_size < 100:
                raise RuntimeError(f"El video no tiene pista de audio válida ({exc_dec})") from exc_dec
            segments, info = model.transcribe(
                str(wav_fallback), beam_size=5, language=WHISPER_LANGUAGE,
                vad_filter=usar_vad, initial_prompt=WHISPER_INITIAL_PROMPT,
            )
        duracion_total = float(getattr(info, "duration", 0) or 0)

        with open(srt_path, "w", encoding="utf-8") as f:
            for i, segment in enumerate(segments, start=1):
                f.write(
                    f"{i}\n"
                    f"{formato_tiempo_srt(segment.start)} --> {formato_tiempo_srt(segment.end)}\n"
                    f"{segment.text.strip()}\n\n"
                )
                if i % 10 == 0:
                    print(f"   ⏳ {formato_tiempo(segment.start)} / {formato_tiempo(duracion_total)}   ", end="\r")
    finally:
        if wav_fallback is not None and wav_fallback.exists():
            try:
                wav_fallback.unlink()
            except OSError:
                pass

    if not srt_path.exists() or srt_path.stat().st_size == 0:
        raise RuntimeError("faster-whisper no generó un .srt válido.")
    print(f"\n✅ Transcripción completada (faster-whisper): {srt_path.name}")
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


def generar_srt_nativo(video_path: Path) -> Path | None:
    """Genera el .srt del VOD si no existe, usando el backend configurado."""
    srt_path = video_path.with_suffix(".srt")
    if srt_path.exists():
        print(f"⚡ El archivo SRT ya existe. Reutilizando '{srt_path.name}'.")
        return srt_path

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
                resultado = _transcribir_whispercpp(video_path, srt_path, modelo=modelo)
            else:
                resultado = _transcribir_fasterwhisper(video_path, srt_path)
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


def transcribir_ventanas(video_path: Path, ventanas: list[tuple[float, float]]) -> Path | None:
    """Transcribe SOLO las ventanas de los clips (no las 8 horas) y devuelve un .srt 'ralo' con tiempos del VOD.
    Usa whisper.cpp si está disponible y cae automáticamente a faster-whisper ('small' en CPU) si no lo está.
    Se guarda en <vod>.ventanas/ventanas.srt para que no se confunda con una transcripción completa."""
    if not ventanas:
        return None

    modelo_cpp = WHISPER_CPP_MODEL if WHISPER_CPP_MODEL.exists() else WHISPER_CPP_MODEL_FALLBACK
    usar_cpp = bool(WHISPER_CPP_CLI.exists() and modelo_cpp.exists())
    fw_model = None
    usar_vad = False

    if not usar_cpp:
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
        try:
            from faster_whisper import WhisperModel
            usar_vad = _vad_disponible()
            if not usar_vad:
                print("⚠️ No se encontró silero_vad_v6.onnx; desactivando vad_filter en ventanas.")
            fw_model = WhisperModel(WHISPER_MODEL_SIZE, device="cpu", compute_type="int8")
        except Exception as e:
            print(f"ℹ️ whisper.cpp y faster-whisper no están disponibles ({e}): los clips saldrán sin diálogo para los títulos.")
            return None

    carpeta = video_path.with_suffix(".ventanas")
    carpeta.mkdir(exist_ok=True)
    partes: list[tuple[Path, float]] = []
    total_s = sum(max(0.0, f - i) for i, f in ventanas)
    etiqueta_backend = f"whisper.cpp ({modelo_cpp.name})" if usar_cpp else f"faster-whisper '{WHISPER_MODEL_SIZE}' (CPU)"
    print(f"🎙️ Transcribiendo solo {len(ventanas)} ventana(s) de clip ({_fmt_dur(total_s)} de audio) "
          f"con {etiqueta_backend}...")
    for n, (ini, fin) in enumerate(ventanas, start=1):
        base = str(carpeta / f"v_{int(ini):06d}_{int(fin):06d}")
        srt_v = Path(base + ".srt")
        if not srt_v.exists():
            wav = Path(base + ".wav")
            try:
                subprocess.run(
                    [str(FFMPEG_PATH or "ffmpeg"), "-y", "-ss", f"{ini:.3f}", "-t", f"{max(1.0, fin - ini):.3f}", "-i", str(video_path),
                     "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", "-loglevel", "error", str(wav)],
                    check=True,
                    creationflags=SUBPROCESS_CREATIONFLAGS,
                )
                if usar_cpp:
                    _whispercpp_correr(wav, base, modelo_cpp, prefijo=f" [ventana {n}/{len(ventanas)}]")
                else:
                    print(f"   ⏳ Transcripción [ventana {n}/{len(ventanas)}]...", end="\r")
                    segments, _info = fw_model.transcribe(
                        str(wav), beam_size=5, language=WHISPER_LANGUAGE,
                        vad_filter=usar_vad, initial_prompt=WHISPER_INITIAL_PROMPT,
                    )
                    bloques_v = []
                    for idx_s, seg in enumerate(segments, start=1):
                        texto_s = (seg.text or "").strip()
                        if texto_s:
                            bloques_v.append(
                                f"{idx_s}\n{formato_tiempo_srt(seg.start)} --> {formato_tiempo_srt(seg.end)}\n{texto_s}"
                            )
                    srt_v.write_text("\n\n".join(bloques_v) + ("\n" if bloques_v else ""), encoding="utf-8")
            except Exception as e:
                print(f"\n⚠️ No se pudo transcribir la ventana {n}/{len(ventanas)} ({e}).")
                continue
            finally:
                if wav.exists():
                    try:
                        wav.unlink()
                    except OSError:
                        pass
        if srt_v.exists():
            partes.append((srt_v, float(ini)))
    print()
    if not partes:
        return None
    destino = carpeta / "ventanas.srt"
    _fusionar_srt_partes(partes, destino)
    depurar_repeticiones_srt(destino)
    return destino

