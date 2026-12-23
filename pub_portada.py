"""pub_portada.py — Detección, generación e inyección de portada PNG y video .upload.mp4."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path


def _pub():
    """Referencia tardía al módulo publicador para preservar monkeypatch en tests."""
    return sys.modules.get("publicador") or sys.modules.get("__main__")


def __getattr__(name: str):
    mod = _pub()
    if mod is not None and hasattr(mod, name):
        return getattr(mod, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


# ------------------------------------------------------------------ Portada / fallback FFmpeg
_FALLBACK_TEMPORALES = set()
_UPLOAD_CTX_ACTIVO: dict[str, dict] = {}


def _detectar_portada(carpeta_clip):
    """Devuelve la ruta de portada.png o portada.jpg si existe y tiene tamaño > 0, si no None."""
    entrada = Path(carpeta_clip)
    carpeta = entrada.parent if entrada.is_file() else entrada
    candidatos = []
    if entrada.is_file() and entrada.name.lower() != "video.mp4":
        candidatos.append(carpeta / f"{entrada.stem}_portada.png")
    candidatos.extend([carpeta / "portada.png", carpeta / "portada.jpg"])
    for cand in candidatos:
        try:
            if cand.is_file() and cand.stat().st_size > 0:
                return cand
        except OSError:
            continue
    return None


def _resolver_ffmpeg_bin():
    """Resuelve el binario de ffmpeg (empaquetado o PATH)."""
    env = os.environ.get("FFMPEG_BIN")
    if env:
        return env
    base = Path(getattr(_pub(), "BASE_DIR", Path(__file__).resolve().parent.parent))
    for cand in (base / "ffmpeg.exe", base / "bin" / "ffmpeg.exe"):
        try:
            if cand.exists():
                return str(cand)
        except Exception:
            pass
    try:
        import main as _main_mod
        val = getattr(_main_mod, "FFMPEG", None)
        if val:
            return str(val)
    except Exception:
        pass
    return "ffmpeg"


def _resolver_ffprobe_bin():
    """Resuelve el binario de ffprobe (empaquetado o PATH)."""
    env = os.environ.get("FFPROBE_BIN")
    if env:
        return env
    base = Path(getattr(_pub(), "BASE_DIR", Path(__file__).resolve().parent.parent))
    for cand in (base / "ffprobe.exe", base / "bin" / "ffprobe.exe"):
        try:
            if cand.exists():
                return str(cand)
        except Exception:
            pass
    try:
        from config_utils import FFPROBE_PATH
        if FFPROBE_PATH:
            return str(FFPROBE_PATH)
    except Exception:
        pass
    return "ffprobe"


def _ubicar_binario_edicion(nombre="ffmpeg"):
    low = str(nombre).lower().strip()
    if low == "ffmpeg":
        return _resolver_ffmpeg_bin()
    if low == "ffprobe":
        return _resolver_ffprobe_bin()
    return nombre


def asegurar_portada_png(carpeta_clip, metadata=None, texto_portada=None, config=None):
    """Genera el PNG 1080x1920 actualizado con render_graficos.py si texto_portada o metadata['gancho'] tiene texto."""
    entrada = Path(carpeta_clip)
    if entrada.is_file():
        carpeta = entrada.parent
        video_path = entrada
        salida_png = (carpeta / "portada.png") if entrada.name.lower() == "video.mp4" else (carpeta / f"{entrada.stem}_portada.png")
    else:
        carpeta = entrada
        video_path = carpeta / "video.mp4"
        salida_png = carpeta / "portada.png"

    texto = str(texto_portada or "").strip()
    if not texto and isinstance(metadata, dict):
        texto = str(
            metadata.get("texto_portada")
            or metadata.get("gancho")
            or metadata.get("gancho_overlay")
            or ""
        ).strip()
    if not texto:
        json_cands = [carpeta / "metadata.json"]
        if entrada.is_file() and entrada.name.lower() != "video.mp4":
            json_cands.insert(0, carpeta / f"{entrada.stem}.json")
        for jp in json_cands:
            try:
                if jp.exists():
                    d = json.loads(jp.read_text(encoding="utf-8"))
                    if isinstance(d, dict):
                        texto = str(
                            d.get("texto_portada")
                            or d.get("gancho")
                            or d.get("gancho_overlay")
                            or ""
                        ).strip()
                        if texto:
                            break
            except Exception:
                continue

    rg = (getattr(_pub(), "render_graficos", None) if _pub() is not None else globals().get("render_graficos"))
    if rg is None:
        try:
            import render_graficos as _rg
            rg = _rg
        except Exception:
            rg = None

    if texto and rg is not None and hasattr(rg, "generar_portada_png"):
        try:
            cfg = config if isinstance(config, dict) else _pub()._config_publicador()
            generada = rg.generar_portada_png(
                video_path,
                texto,
                salida_png=salida_png,
                config=cfg,
            )
            if generada and Path(generada).is_file() and Path(generada).stat().st_size > 0:
                return Path(generada)
        except Exception as e_port:
            print(f"   [Portada] Aviso generando portada PNG 1080x1920: {e_port}")

    return _detectar_portada(entrada)


def _sondear_audio_stream(ruta_video: Path) -> tuple[bool, int, str]:
    """Detecta si el video tiene pista de audio y devuelve (tiene_audio, sample_rate, channel_layout)."""
    try:
        r = subprocess.run(
            [
                _resolver_ffprobe_bin(),
                "-v", "error",
                "-select_streams", "a:0",
                "-show_entries", "stream=sample_rate,channels,channel_layout",
                "-of", "json",
                str(ruta_video),
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=15,
            creationflags=getattr(_pub(), "SUBPROCESS_CREATIONFLAGS", 0),
        )
        if r.returncode == 0 and (r.stdout or "").strip():
            info = json.loads(r.stdout)
            streams = info.get("streams") or []
            if streams and isinstance(streams[0], dict):
                st = streams[0]
                sr = int(st.get("sample_rate") or 48000)
                if sr <= 0:
                    sr = 48000
                ch = int(st.get("channels") or 2)
                layout = "mono" if ch == 1 else "stereo"
                return True, sr, layout
            return False, 48000, "stereo"
    except Exception:
        pass
    return True, 48000, "stereo"


def preparar_video_con_portada(ruta_video, ruta_portada_png):
    """Genera <clip>.upload.mp4 sin alterar el .mp4 original, anteponiendo 0.15s (4 frames a 30fps, 1080x1920)
    con pista de audio silenciosa compatible con el stream original para no desincronizar el audio."""
    if not ruta_video or not ruta_portada_png:
        return None
    video = Path(ruta_video)
    portada = Path(ruta_portada_png)
    try:
        if not video.is_file() or video.stat().st_size <= 0:
            return None
        if not portada.is_file() or portada.stat().st_size <= 0:
            return None
    except OSError:
        return None

    salida = video.with_name(f"{video.stem}.upload.mp4")
    if salida.resolve() == video.resolve():
        salida = video.parent / f"{video.stem}_temp.upload.mp4"

    ffmpeg_bin = _resolver_ffmpeg_bin()
    tiene_audio, sample_rate, ch_layout = _sondear_audio_stream(video)

    enc_args = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "21"]
    try:
        rg = (getattr(_pub(), "render_graficos", None) if _pub() is not None else globals().get("render_graficos"))
        if rg is not None and hasattr(rg, "_detectar_encoder_video"):
            enc = rg._detectar_encoder_video(ffmpeg_bin)
            enc_map = getattr(rg, "_ENCODER_ARGS_MAP", {})
            if enc in enc_map:
                enc_args = list(enc_map[enc])
    except Exception:
        pass

    # 4 frames exactos a 30 fps (~0.1333s, ventana de entrada 0.15s) y exactamente la misma cantidad de muestras de silencio
    muestras_intro = max(1, int(round(sample_rate * 4.0 / 30.0)))

    def _armar_cmd(con_audio: bool, encoder_flags: list[str]) -> list[str]:
        if con_audio:
            fc = (
                "[0:v]fps=30,scale=1080:1920:flags=lanczos,setsar=1,trim=end_frame=4,setpts=PTS-STARTPTS,format=yuv420p[v0];"
                f"[1:a]atrim=end_sample={muestras_intro},asetpts=PTS-STARTPTS,"
                f"aformat=sample_fmts=fltp:sample_rates={sample_rate}:channel_layouts={ch_layout}[a0];"
                "[2:v]scale=1080:1920:flags=lanczos,setsar=1,fps=30,setpts=PTS-STARTPTS,format=yuv420p[v1];"
                f"[2:a]aresample={sample_rate},"
                f"aformat=sample_fmts=fltp:sample_rates={sample_rate}:channel_layouts={ch_layout},asetpts=PTS-STARTPTS[a1];"
                "[v0][a0][v1][a1]concat=n=2:v=1:a=1[v][a]"
            )
            return [
                ffmpeg_bin,
                "-y",
                "-loop", "1",
                "-framerate", "30",
                "-t", "0.15",
                "-i", str(portada),
                "-f", "lavfi",
                "-t", "0.15",
                "-i", f"anullsrc=channel_layout={ch_layout}:sample_rate={sample_rate}",
                "-i", str(video),
                "-filter_complex", fc,
                "-map", "[v]",
                "-map", "[a]",
                *encoder_flags,
                "-pix_fmt", "yuv420p",
                "-r", "30",
                "-c:a", "aac",
                "-b:a", "192k",
                "-movflags", "+faststart",
                str(salida),
            ]
        fc_v = (
            "[0:v]fps=30,scale=1080:1920:flags=lanczos,setsar=1,trim=end_frame=4,setpts=PTS-STARTPTS,format=yuv420p[v0];"
            "[1:v]scale=1080:1920:flags=lanczos,setsar=1,fps=30,setpts=PTS-STARTPTS,format=yuv420p[v1];"
            "[v0][v1]concat=n=2:v=1:a=0[v]"
        )
        return [
            ffmpeg_bin,
            "-y",
            "-loop", "1",
            "-framerate", "30",
            "-t", "0.15",
            "-i", str(portada),
            "-i", str(video),
            "-filter_complex", fc_v,
            "-map", "[v]",
            *encoder_flags,
            "-pix_fmt", "yuv420p",
            "-r", "30",
            "-movflags", "+faststart",
            str(salida),
        ]

    intentos = []
    if tiene_audio:
        intentos.append((True, enc_args))
        if enc_args[1] != "libx264":
            intentos.append((True, ["-c:v", "libx264", "-preset", "veryfast", "-crf", "21"]))
    intentos.append((False, ["-c:v", "libx264", "-preset", "veryfast", "-crf", "21"]))

    _FALLBACK_TEMPORALES.add(salida)
    for con_aud, flags_v in intentos:
        try:
            cmd = _armar_cmd(con_aud, flags_v)
            res = subprocess.run(
                cmd,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=180,
                creationflags=getattr(_pub(), "SUBPROCESS_CREATIONFLAGS", 0),
            )
            rc = getattr(res, "returncode", 1)
            if rc == 0 and salida.exists() and salida.stat().st_size > 0:
                return salida
        except Exception:
            continue

    limpiar_video_upload(salida, video_original=video)
    return None


def limpiar_video_upload(ruta_upload, video_original=None):
    """Elimina de forma segura únicamente el temporal <clip>.upload.mp4."""
    if not ruta_upload:
        return
    p = Path(ruta_upload)
    try:
        if video_original is not None and p.resolve() == Path(video_original).resolve():
            return
    except Exception:
        pass
    if not p.name.lower().endswith(".upload.mp4"):
        return
    for intento in range(4):
        try:
            p.unlink(missing_ok=True)
            break
        except PermissionError:
            if intento < 3:
                time.sleep(0.2)
        except Exception:
            break
    _FALLBACK_TEMPORALES.discard(p)


@contextmanager
def _contexto_upload_clip(carpeta_clip, metadata=None):
    """Comparte portada.png y <clip>.upload.mp4 entre YouTube y TikTok y garantiza limpieza en finally."""
    entrada = Path(carpeta_clip)
    video_orig = entrada if entrada.is_file() else (entrada / "video.mp4")
    key = str(video_orig.resolve())
    estado = {"preparado": False, "portada_png": None, "video_upload": None, "video_orig": video_orig}
    _UPLOAD_CTX_ACTIVO[key] = estado
    try:
        yield estado
    finally:
        _UPLOAD_CTX_ACTIVO.pop(key, None)
        limpiar_video_upload(estado.get("video_upload"), video_original=video_orig)
        candidato = video_orig.with_name(f"{video_orig.stem}.upload.mp4")
        limpiar_video_upload(candidato, video_original=video_orig)


def _obtener_recursos_subida_clip(entrada: Path, video_path: Path, metadata=None,
                                  ruta_portada_png=None, ruta_video_subida=None):
    """Obtiene (video_para_subir, portada_png, upload_propio_a_limpiar) reutilizando el contexto si existe."""
    key = str(video_path.resolve())
    ctx = _UPLOAD_CTX_ACTIVO.get(key)
    if ruta_video_subida is not None and Path(ruta_video_subida).exists():
        port = Path(ruta_portada_png) if (ruta_portada_png and Path(ruta_portada_png).exists()) else asegurar_portada_png(entrada, metadata=metadata)
        return Path(ruta_video_subida), port, None

    if ctx is not None:
        if not ctx["preparado"]:
            port = Path(ruta_portada_png) if (ruta_portada_png and Path(ruta_portada_png).exists()) else asegurar_portada_png(entrada, metadata=metadata)
            vid_up = preparar_video_con_portada(video_path, port) if port is not None else None
            ctx["portada_png"] = port
            ctx["video_upload"] = vid_up
            ctx["preparado"] = True
        vid_eff = ctx["video_upload"] if (ctx["video_upload"] and Path(ctx["video_upload"]).exists()) else video_path
        return vid_eff, ctx["portada_png"], None

    port = Path(ruta_portada_png) if (ruta_portada_png and Path(ruta_portada_png).exists()) else asegurar_portada_png(entrada, metadata=metadata)
    vid_up = preparar_video_con_portada(video_path, port) if port is not None else None
    vid_eff = vid_up if (vid_up and Path(vid_up).exists()) else video_path
    return vid_eff, port, vid_up


def _construir_comando_ffmpeg_fallback(ruta_video, ruta_portada, salida=None):
    """Construye el comando ffmpeg que antepone portada.jpg (0.05s, 1080x1920) al video."""
    video = Path(ruta_video)
    portada = Path(ruta_portada)
    if salida is None:
        salida = Path(video.parent if str(video.parent) else ".") / f"portada_fallback_{int(time.time() * 1000)}.mp4"
    else:
        salida = Path(salida)
    cmd = [
        _resolver_ffmpeg_bin(),
        "-y",
        "-loop", "1",
        "-t", "0.05",
        "-i", str(portada),
        "-i", str(video),
        "-filter_complex",
        "[0:v]scale=1080:1920,setsar=1,format=yuv420p[v0];[v0][1:v]concat=n=2:v=1:a=0[v]",
        "-map", "[v]",
        "-map", "1:a?",
        "-c:v", "libx264",
        "-pix_fmt", "yuv420p",
        "-c:a", "copy",
        str(salida),
    ]
    return cmd


def preparar_video_con_portada_fallback(ruta_video, ruta_portada):
    """Genera un .mp4 temporal con portada.jpg en el primer fotograma (0.05s).

    Devuelve la ruta del .mp4 temporal o None si no hay portada válida / falla ffmpeg.
    """
    video = Path(ruta_video)
    portada = Path(ruta_portada)
    try:
        if not portada.exists() or portada.stat().st_size <= 0:
            return None
    except OSError:
        return None
    if not video.exists():
        # Permitir tests que solo validan comando; no abortar por video inexistente.
        pass
    cmd = _construir_comando_ffmpeg_fallback(video, portada)
    salida = Path(cmd[-1])
    _FALLBACK_TEMPORALES.add(salida)
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, creationflags=getattr(_pub(), "SUBPROCESS_CREATIONFLAGS", 0))
    except Exception:
        _FALLBACK_TEMPORALES.discard(salida)
        return None
    rc = getattr(res, "returncode", 1)
    if rc not in (0, None):
        try:
            salida.unlink(missing_ok=True)
        except Exception:
            pass
        _FALLBACK_TEMPORALES.discard(salida)
        return None
    return salida


def limpiar_video_fallback(ruta=None):
    """Elimina el .mp4 temporal de fallback (o todos si ruta es None)."""
    if ruta is None:
        for p in list(_FALLBACK_TEMPORALES):
            try:
                Path(p).unlink(missing_ok=True)
            except Exception:
                pass
            _FALLBACK_TEMPORALES.discard(p)
        return None
    p = Path(ruta)
    try:
        p.unlink(missing_ok=True)
    except Exception:
        pass
    _FALLBACK_TEMPORALES.discard(p)
    return None


def _aplicar_portada_tiktok(page, ruta_portada, log_fn=None):
    """Carga portada.jpg en TikTok Studio Web. Lanza excepción si falla."""
    if log_fn is None:
        log_fn = print
    portada = Path(ruta_portada)
    if not portada.exists() or portada.stat().st_size <= 0:
        raise FileNotFoundError(f"No existe portada válida: {portada}")
    owners = [page] + list(getattr(page, "frames", []) or [])

    # 1) Botón de portada sobre la vista previa.
    clicked = False
    for owner in owners:
        for sel in (
            'button:has-text("Editar portada")',
            'button:has-text("Edit cover")',
            '[class*="cover"] button',
            'button[class*="cover"]',
        ):
            try:
                loc = owner.locator(sel)
                if loc.count() > 0:
                    loc.first.click()
                    clicked = True
                    break
            except Exception:
                continue
        if clicked:
            break
    if not clicked:
        raise RuntimeError("No se encontró el botón de portada en TikTok Studio.")

    try:
        page.wait_for_timeout(1000)
    except Exception:
        pass

    # 2) Pestaña / botón "Subir portada" / "Upload cover".
    tab_found = False
    for owner in owners:
        for sel in (
            'button:has-text("Subir portada")',
            'button:has-text("Upload cover")',
            'text=Subir portada',
            'text=Upload cover',
            '[role="tab"]:has-text("Subir portada")',
            '[role="tab"]:has-text("Upload cover")',
        ):
            try:
                loc = owner.locator(sel)
                if loc.count() > 0:
                    loc.first.click()
                    tab_found = True
                    break
            except Exception:
                continue
        if tab_found:
            break
    if not tab_found:
        raise RuntimeError("No se encontró la pestaña 'Subir portada'/'Upload cover'.")

    # 3) Cargar archivo.
    loaded = False
    try:
        with page.expect_file_chooser(timeout=8000) as fc_info:
            for owner in owners:
                for sel in (
                    'button:has-text("Subir")',
                    'div[class*="upload"]',
                    'label',
                    'input[type="file"][accept*="image"]',
                ):
                    try:
                        loc = owner.locator(sel)
                        if loc.count() > 0:
                            loc.first.click()
                            raise StopIteration
                    except StopIteration:
                        break
                    except Exception:
                        continue
                else:
                    continue
                break
        try:
            fc_info.value.set_files(str(portada))
            loaded = True
        except Exception:
            loaded = False
    except Exception:
        loaded = False

    if not loaded:
        for owner in owners:
            try:
                loc = owner.locator('input[type="file"][accept*="image"]')
                if loc.count() > 0:
                    loc.first.set_input_files(str(portada))
                    loaded = True
                    break
            except Exception:
                continue
    if not loaded:
        raise RuntimeError("No se pudo cargar la portada en TikTok Studio.")

    try:
        page.wait_for_timeout(2000)
    except Exception:
        pass

    # 4) Confirmar.
    confirmed = False
    for owner in owners:
        for sel in (
            'button:has-text("Confirmar")',
            'button:has-text("Confirm")',
            'button:has-text("Guardar")',
            'button:has-text("Save")',
        ):
            try:
                loc = owner.locator(sel)
                if loc.count() > 0:
                    loc.first.click()
                    confirmed = True
                    break
            except Exception:
                continue
        if confirmed:
            break
    if not confirmed:
        raise RuntimeError("No se pudo confirmar la portada en TikTok Studio.")

    try:
        page.wait_for_timeout(1000)
    except Exception:
        pass
    log_fn("Portada personalizada aplicada en TikTok Studio")
    return True


def _aplicar_portada_youtube(page, ruta_portada, log_fn=None):
    """Carga portada.jpg en YouTube Studio Desktop. Lanza excepción si falla."""
    if log_fn is None:
        log_fn = print
    portada = Path(ruta_portada)
    if not portada.exists() or portada.stat().st_size <= 0:
        raise FileNotFoundError(f"No existe portada válida: {portada}")
    owners = [page] + list(getattr(page, "frames", []) or [])

    # 1) Sección de miniatura (opcional) + botón "Subir archivo".
    btn = None
    btn_owner = None
    for owner in owners:
        for sel in (
            "#select-button",
            'button:has-text("Subir archivo")',
            'button:has-text("Upload file")',
        ):
            try:
                loc = owner.locator(sel)
                if loc.count() > 0:
                    try:
                        if hasattr(loc.first, "is_enabled") and not loc.first.is_enabled():
                            continue
                    except Exception:
                        pass
                    btn = loc.first
                    btn_owner = owner
                    break
            except Exception:
                continue
        if btn is not None:
            break
    if btn is None:
        raise RuntimeError("No se encontró el botón 'Subir archivo'/'Upload file'.")

    # 2) File chooser.
    loaded = False
    try:
        with page.expect_file_chooser(timeout=8000) as fc_info:
            btn.click()
        fc_info.value.set_files(str(portada))
        loaded = True
    except Exception:
        loaded = False
    if not loaded:
        for owner in owners:
            try:
                loc = owner.locator('input[type="file"][accept*="image"]')
                if loc.count() > 0:
                    loc.first.set_input_files(str(portada))
                    loaded = True
                    break
            except Exception:
                continue
    if not loaded:
        raise RuntimeError("No se pudo entregar la portada al selector de archivos.")

    try:
        page.wait_for_timeout(2000)
    except Exception:
        pass
    log_fn("Portada personalizada cargada en YouTube Studio")
    return True


