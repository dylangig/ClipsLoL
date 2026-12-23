"""pub_youtube.py — Autenticación OAuth, subida de Shorts, miniaturas y comentarios de YouTube."""

from __future__ import annotations

import json
import random as _rnd
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path


def _pub():
    """Referencia tardía al módulo publicador para preservar monkeypatch en tests."""
    return sys.modules.get("publicador") or sys.modules.get("__main__")


# ------------------------------------------------------------------ YouTube Shorts
def _token_tiene_todos_los_scopes(token_path: Path, creds=None, requeridos=None) -> bool:
    """Verifica que el token guardado y las credenciales contengan todos los scopes requeridos."""
    req = set(requeridos or _pub().SCOPES_YOUTUBE)
    if not req:
        return True
    try:
        if token_path.exists():
            raw = json.loads(token_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                scopes_json: set[str] = set()
                if isinstance(raw.get("scopes"), list):
                    scopes_json.update(str(s).strip() for s in raw["scopes"] if str(s).strip())
                elif isinstance(raw.get("scope"), str):
                    scopes_json.update(s.strip() for s in raw["scope"].split() if s.strip())
                if scopes_json and not req.issubset(scopes_json):
                    return False
    except Exception:
        return False
    if creds is not None:
        try:
            if hasattr(creds, "has_scopes"):
                if not creds.has_scopes(list(req)):
                    return False
            else:
                c_scopes = getattr(creds, "scopes", None)
                if c_scopes is not None and not req.issubset(set(c_scopes)):
                    return False
        except Exception:
            return False
    return True


def _autenticar_youtube():
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from google.auth.transport.requests import Request
    from googleapiclient.discovery import build

    creds = None
    if _pub().TOKEN_YOUTUBE.exists():
        if not _token_tiene_todos_los_scopes(_pub().TOKEN_YOUTUBE, creds=None, requeridos=_pub().SCOPES_YOUTUBE):
            print(
                "⚠️ [YouTube] token_youtube.json no incluye todos los scopes requeridos "
                "(falta youtube.force-ssl para comentar). Se solicitará reautenticación OAuth."
            )
            creds = None
        else:
            try:
                creds = Credentials.from_authorized_user_file(str(_pub().TOKEN_YOUTUBE), _pub().SCOPES_YOUTUBE)
                if not _token_tiene_todos_los_scopes(_pub().TOKEN_YOUTUBE, creds=creds, requeridos=_pub().SCOPES_YOUTUBE):
                    print(
                        "⚠️ [YouTube] Credenciales sin scope youtube.force-ssl. Se solicitará reautenticación OAuth."
                    )
                    creds = None
            except Exception:
                creds = None
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            try:
                creds.refresh(Request())
            except Exception:
                creds = None
        if not creds or not creds.valid:
            if not _pub().CLIENT_SECRETS.exists():
                raise FileNotFoundError(f"No se encontró {_pub().CLIENT_SECRETS}")
            flow = InstalledAppFlow.from_client_secrets_file(str(_pub().CLIENT_SECRETS), _pub().SCOPES_YOUTUBE)
            try:
                creds = flow.run_local_server(port=0, timeout_seconds=180)
            except TypeError:
                creds = flow.run_local_server(port=0)
            if not creds or not getattr(creds, "valid", True):
                raise TimeoutError("Tiempo de espera agotado esperando autorización OAuth de YouTube en el navegador.")
        _pub().TOKEN_YOUTUBE.parent.mkdir(parents=True, exist_ok=True)
        _pub().TOKEN_YOUTUBE.write_text(creds.to_json(), encoding="utf-8")
    try:
        youtube = build("youtube", "v3", credentials=creds, cache_discovery=False)
    except TypeError:
        youtube = build("youtube", "v3", credentials=creds)
    return youtube


def _verificar_video_youtube(video_id: str) -> bool:
    """Verifica si un video sigue existiendo/activo en YouTube.

    Reutiliza _autenticar_youtube(). Devuelve True por seguridad ante errores.
    """
    try:
        youtube = _pub()._autenticar_youtube()
        resp = youtube.videos().list(part="status", id=video_id).execute()
        items = resp.get("items", []) if hasattr(resp, "get") else []
        if not items:
            return False
        status = items[0].get("status", {}) if isinstance(items[0], dict) else {}
        upload_status = status.get("uploadStatus") if isinstance(status, dict) else None
        if upload_status in ("deleted", "rejected"):
            return False
        return True
    except Exception as e:
        print(f"⚠️ No se pudo verificar el video {video_id} en YouTube: {e}")
        return True


def _formatear_error_youtube(exc: Exception) -> str:
    """Extrae el código y detalle HTTP real de un error de YouTube Data API."""
    status_http = getattr(getattr(exc, "resp", None), "status", None)
    reason_http = getattr(getattr(exc, "resp", None), "reason", "")
    content_http = getattr(exc, "content", None)
    if isinstance(content_http, bytes):
        detalle = content_http.decode("utf-8", errors="replace").strip()
    elif content_http:
        detalle = str(content_http).strip()
    else:
        detalle = ""
    if status_http:
        cab = f"HTTP {status_http}" + (f" ({reason_http})" if reason_http else "")
        return f"{cab}: {detalle}" if detalle else f"{cab}: {exc}"
    return str(exc)


def _esperar_procesamiento_youtube(youtube, video_id: str, intervalo_s: float = 5.0, timeout_s: float = 90.0) -> str:
    """Sondea videos().list(part='processingDetails', id=video_id) cada 5s (hasta 90s)
    hasta que processingDetails.processingStatus sea 'succeeded' (o deje de estar en 'processing')."""
    if not video_id:
        return "unknown"
    deadline = time.time() + max(0.0, float(timeout_s))
    paso = max(0.1, float(intervalo_s))
    ultimo_estado = "unknown"
    while True:
        try:
            resp = youtube.videos().list(part="processingDetails", id=video_id).execute()
        except Exception as e_proc:
            print(f"   [YouTube] Error consultando processingDetails ({video_id}): {_formatear_error_youtube(e_proc)}")
            return ultimo_estado

        items = resp.get("items", []) if isinstance(resp, dict) else []
        status_proc = ""
        if items and isinstance(items[0], dict):
            proc_details = items[0].get("processingDetails")
            if isinstance(proc_details, dict):
                status_proc = str(proc_details.get("processingStatus") or "").strip().lower()

        if status_proc:
            ultimo_estado = status_proc
        if status_proc == "succeeded" or (status_proc and status_proc != "processing"):
            return status_proc
        if not status_proc and not items:
            # Si la API aún no indexó items tras insert, esperar un ciclo si queda tiempo
            if time.time() + paso > deadline:
                break
            time.sleep(paso)
            continue

        if time.time() + paso > deadline:
            break
        time.sleep(paso)
    return ultimo_estado


def _aplicar_miniatura_youtube(youtube, video_id: str, ruta_portada: Path, max_reintentos: int = 2) -> bool:
    """Ejecuta thumbnails().set(...) con hasta 2 reintentos y registra el resultado HTTP real."""
    from googleapiclient.http import MediaFileUpload as _MFU

    suf = ruta_portada.suffix.lower()
    mime = "image/png" if suf == ".png" else "image/jpeg"
    total_intentos = max(1, int(max_reintentos) + 1)

    for intento in range(total_intentos):
        media_thumb = None
        try:
            media_thumb = _MFU(str(ruta_portada), mimetype=mime, resumable=False)
            youtube.thumbnails().set(videoId=video_id, media_body=media_thumb).execute()
            print("[YouTube] Portada aplicada correctamente")
            return True
        except Exception as e_thumb:
            err_real = _formatear_error_youtube(e_thumb)
            if intento + 1 < total_intentos:
                print(f"   [YouTube] Reintento {intento + 1}/{max_reintentos} de portada tras error: {err_real}")
                time.sleep(3.0)
            else:
                print(f"   [YouTube] Error aplicando portada ({ruta_portada.name}): {err_real}")
        finally:
            try:
                fd_t = getattr(media_thumb, "_fd", None)
                if fd_t is not None and not fd_t.closed:
                    fd_t.close()
            except Exception:
                pass
    return False


def _elegir_texto_comentario_youtube(metadata: dict | None = None, config: dict | None = None) -> str:
    """Elige una pregunta corta para publicar como primer comentario en YouTube Shorts."""
    import random as _rnd
    meta = metadata if isinstance(metadata, dict) else {}
    if meta.get("comentar_youtube") is False:
        return ""

    manual = str(meta.get("comentario_youtube") or meta.get("primer_comentario") or "").strip()
    if manual:
        return manual[:200]

    _ti = getattr(_pub(), "titulos_ia", None)
    _be = getattr(_pub(), "banco_estilo", None)
    if _ti is None:
        try:
            import titulos_ia as _ti  # type: ignore[no-redef]
        except Exception:
            _ti = None
    if _be is None:
        try:
            import banco_estilo as _be  # type: ignore[no-redef]
        except Exception:
            _be = None

    candidato = str(meta.get("cta") or meta.get("cta_overlay") or "").strip()
    low = candidato.lower()
    if candidato and not any(bad in low for bad in ("seguime", "twitch.tv", "http://", "https://", "streams en vivo")):
        if _ti is not None and hasattr(_ti, "sanitizar_texto_overlay_ti"):
            candidato = _ti.sanitizar_texto_overlay_ti(candidato)
        if len(candidato) >= 6:
            return candidato[:200]

    # Buscar en banco_estilo (prioriza CTAs del usuario e investigados)
    if _be is not None and hasattr(_be, "obtener_pool_ctas_fallback"):
        try:
            pool = _be.obtener_pool_ctas_fallback()
            if pool:
                return str(_rnd.choice(pool[:12])).strip()[:200]
        except Exception:
            pass

    # Fallback local variado
    fallback = [
        "¿Acá me regalé o el jungla durmió?",
        "¿Qué elo le das a esto?",
        "¿Skill issue o champ roto?",
        "¿La peleabas o te ibas?",
        "¿Flasheabas ahí o te la bancabas?",
    ]
    return _rnd.choice(fallback)


def publicar_comentario_youtube(youtube, video_id: str, texto_comentario: str) -> bool:
    """Publica el primer comentario en un Short de YouTube usando commentThreads().insert.

    Devuelve True si se publicó, False si falló (nunca lanza excepción para no romper la subida).
    """
    texto = str(texto_comentario or "").strip()
    if not video_id or not texto:
        return False
    try:
        youtube.commentThreads().insert(
            part="snippet",
            body={
                "snippet": {
                    "videoId": str(video_id),
                    "topLevelComment": {
                        "snippet": {
                            "textOriginal": texto,
                        }
                    },
                }
            },
        ).execute()
        print(f"   [YouTube] Primer comentario publicado: '{texto}'")
        return True
    except Exception as e_com:
        err_str = _formatear_error_youtube(e_com)
        if "insufficient" in err_str.lower() or "403" in err_str or "scope" in err_str.lower():
            print(
                f"   ⚠️ [YouTube] No se pudo publicar el comentario automático (el video sí se subió bien). "
                f"Si el video está programado/privado o el token es viejo, reautenticá YouTube si hace falta: {err_str[:180]}"
            )
        else:
            print(f"   ⚠️ [YouTube] Aviso publicando comentario automático: {err_str[:180]}")
        return False


def subir_youtube(carpeta_clip, metadata=None, cada_horas: int = 0, indice: int = 0,
                  programar: bool | None = None, programado_para=None,
                  ruta_portada_png=None, ruta_video_subida=None) -> dict:
    """Sube un clip a YouTube Shorts usando <clip>.upload.mp4 y aplica portada PNG tras procesamiento."""
    entrada = Path(carpeta_clip)
    if entrada.is_file():
        carpeta = entrada.parent
        video_path = entrada
    else:
        carpeta = entrada
        video_path = carpeta / "video.mp4"
    if metadata is None:
        metadata = _pub().leer_metadata(entrada)
    if not video_path.exists():
        raise FileNotFoundError(f"No existe video en {entrada}")

    if programar is None:
        programar = (cada_horas and cada_horas > 0 and indice > 0)

    video_para_subir, portada_path, upload_propio = _pub()._obtener_recursos_subida_clip(
        entrada,
        video_path,
        metadata=metadata,
        ruta_portada_png=ruta_portada_png,
        ruta_video_subida=ruta_video_subida,
    )
    media = None
    try:
        youtube = _pub()._autenticar_youtube()

        from googleapiclient.http import MediaFileUpload

        yt_title = metadata["youtube_titulo"]
        yt_desc = metadata["youtube_descripcion"]
        hashtags = metadata.get("hashtags", "")

        body = {
            "snippet": {
                "title": yt_title,
                "description": yt_desc,
                "categoryId": "20",
                "defaultLanguage": "es",
            },
            "status": {
                # La API exige 'private' + publishAt para programar; si no, se usa la visibilidad elegida.
                "privacyStatus": "private" if programar else _pub().VISIBILIDADES[_pub()._visibilidad_actual()]["youtube"],
                "selfDeclaredMadeForKids": False,
            },
        }
        tags = [t.lstrip("#") for t in _pub()._filtrar_hashtags_pub(hashtags, incluir_shorts=True) if t.startswith("#")]
        if tags:
            body["snippet"]["tags"] = tags[:30]

        if programar:
            if programado_para is None:
                base = datetime.now(timezone.utc) + timedelta(hours=cada_horas * max(indice, 1))
            elif isinstance(programado_para, str):
                base = datetime.fromisoformat(programado_para.replace("Z", "+00:00"))
                if base.tzinfo is None:
                    base = base.replace(tzinfo=timezone.utc)
            else:
                base = programado_para
                if getattr(base, "tzinfo", None) is None:
                    base = base.replace(tzinfo=timezone.utc)
            body["status"]["publishAt"] = base.strftime("%Y-%m-%dT%H:%M:%S.000Z")

        media = MediaFileUpload(str(video_para_subir), chunksize=10 * 1024 * 1024, resumable=True)
        request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)

        response = None
        while response is None:
            status, response = request.next_chunk()
            if status:
                print(f"   YouTube upload: {int(status.progress() * 100)}%")

        video_id = response.get("id")
        url = f"https://www.youtube.com/shorts/{video_id}" if video_id else ""

        # Esperar fin de procesamiento en YouTube antes de aplicar portada PNG
        if portada_path is not None and Path(portada_path).exists() and video_id:
            estado_proc = _esperar_procesamiento_youtube(youtube, video_id, intervalo_s=5.0, timeout_s=90.0)
            print(f"   [YouTube] Procesamiento finalizado con estado '{estado_proc}'. Aplicando portada...")
            _aplicar_miniatura_youtube(youtube, video_id, Path(portada_path), max_reintentos=2)

        # Subtítulos (solo si no están quemados)
        if (not _pub().SUBTITULOS_QUEMADOS):
            srt_path = carpeta / "subtitulos.srt"
            if srt_path.exists() and video_id:
                media_cap = None
                try:
                    from googleapiclient.http import MediaFileUpload as MFU
                    media_cap = MFU(str(srt_path), mimetype="application/x-subrip", resumable=False)
                    youtube.captions().insert(
                        part="snippet",
                        body={
                            "snippet": {
                                "videoId": video_id,
                                "language": "es",
                                "name": "Español",
                                "isDraft": False,
                            }
                        },
                        media_body=media_cap,
                    ).execute()
                    print("   Subtítulos subidos a YouTube.")
                except Exception as e:
                    print(f"   ⚠️ No se pudo subir la pista de subtítulos: {e}")
                finally:
                    try:
                        fd_c = getattr(media_cap, "_fd", None)
                        if fd_c is not None and not fd_c.closed:
                            fd_c.close()
                    except Exception:
                        pass

        # Primer comentario automático para disparar interacción (si está activado en config.json)
        comentario_publicado = False
        comentario_texto = ""
        comentario_pendiente = ""
        try:
            cfg_pub_yt = _pub()._config_publicador()
            if video_id and bool(cfg_pub_yt.get("auto_comentar_youtube", True)):
                texto_com = _elegir_texto_comentario_youtube(metadata=metadata, config=cfg_pub_yt)
                if texto_com:
                    if programar:
                        comentario_pendiente = texto_com
                        comentario_publicado = False
                        print(
                            f"   [YouTube] Short programado: primer comentario guardado como pendiente ('{texto_com}')."
                        )
                    else:
                        comentario_publicado = _pub().publicar_comentario_youtube(youtube, video_id, texto_com)
                        comentario_texto = texto_com
        except Exception as e_com_auto:
            print(f"   ⚠️ [YouTube] No se pudo procesar el comentario automático: {e_com_auto}")

        estado = "programado" if programar else "publicado"
        programado_str = body["status"].get("publishAt") if programar else None
        res_yt = {
            "estado": estado,
            "video_id": video_id,
            "youtube_id": video_id,
            "url": url,
            "fecha": _pub()._ahora_iso(),
            "programado_para": programado_str,
            "plataforma": "youtube",
            "comentario_publicado": comentario_publicado,
        }
        if comentario_texto:
            res_yt["comentario_texto"] = comentario_texto
        if comentario_pendiente:
            res_yt["comentario_pendiente"] = comentario_pendiente
        return res_yt
    finally:
        try:
            fd_m = getattr(media, "_fd", None)
            if fd_m is not None and not fd_m.closed:
                fd_m.close()
        except Exception:
            pass
        if upload_propio is not None:
            _pub().limpiar_video_upload(upload_propio, video_original=video_path)


