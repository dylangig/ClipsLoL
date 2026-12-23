"""subir_video_largo.py — Subida aislada de Videos Largos a YouTube (OAuth 2.0 resumable).

Totalmente independiente del scheduler y de la cola de Shorts/TikTok.
Usa token OAuth propio por defecto (`token_youtube_largos.json`) para no pisar
la cuenta principal cuando se sube a otro canal.
"""
from __future__ import annotations

import json
import os
import tempfile
import time
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from typing import Any, Callable

try:
    from config_utils import BASE_DIR as _CONFIG_BASE_DIR
    BASE_DIR = Path(_CONFIG_BASE_DIR)
except Exception:
    BASE_DIR = Path(__file__).resolve().parent

CLIENT_SECRETS_DEFAULT = BASE_DIR / "client_secrets.json"
TOKEN_LARGOS_DEFAULT = BASE_DIR / "token_youtube_largos.json"
SCOPES_YOUTUBE_LARGOS = ["https://www.googleapis.com/auth/youtube.upload"]
CHUNK_SIZE = 8 * 1024 * 1024
MAX_THUMB_BYTES = 1_950_000
PRIVACIDADES_VALIDAS = frozenset({"private", "unlisted", "public"})


def _escribir_bytes_atomico(destino: Path, data: bytes) -> None:
    destino.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=destino.stem + "_", suffix=".tmp", dir=str(destino.parent))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp_name, destino)
    except Exception:
        try:
            Path(tmp_name).unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _escribir_json_atomico(destino: Path, payload: dict[str, Any]) -> None:
    raw = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    _escribir_bytes_atomico(destino, raw)


def normalizar_publish_at(publish_at: str | None) -> str | None:
    """Convierte ISO-8601 o 'YYYY-MM-DD HH:MM' (hora local) a RFC3339 UTC ('...Z')."""
    raw = str(publish_at or "").strip()
    if not raw:
        return None
    limpio = raw.replace("Z", "+00:00")
    dt: datetime | None = None
    try:
        dt = datetime.fromisoformat(limpio)
    except ValueError:
        for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%d/%m/%Y %H:%M"):
            try:
                dt = datetime.strptime(raw, fmt)
                break
            except ValueError:
                continue
    if dt is None:
        raise ValueError(
            f"Formato de programación inválido: '{raw}'. Usá 'YYYY-MM-DD HH:MM' o ISO-8601."
        )
    if dt.tzinfo is None:
        dt = dt.astimezone()
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _preparar_miniatura_yt(miniatura_path: Path) -> tuple[Path, bool]:
    """Garantiza que la miniatura sea <= 1.95 MB antes de thumbnails().set.

    Devuelve (ruta_a_subir, es_temporal).
    """
    if miniatura_path.stat().st_size <= MAX_THUMB_BYTES:
        return miniatura_path, False

    from PIL import Image

    with Image.open(miniatura_path) as im:
        rgb = im.convert("RGB")
    for calidad in (90, 85, 80, 74):
        buf = BytesIO()
        rgb.save(buf, format="JPEG", quality=calidad, subsampling=0, optimize=True)
        if buf.tell() <= MAX_THUMB_BYTES:
            fd, tmp_name = tempfile.mkstemp(prefix="clipslol_yt_thumb_", suffix=".jpg")
            os.close(fd)
            tmp_path = Path(tmp_name)
            _escribir_bytes_atomico(tmp_path, buf.getvalue())
            return tmp_path, True

    # Ultimo respaldo: subsampling estandar 4:2:0
    buf = BytesIO()
    rgb.save(buf, format="JPEG", quality=78, optimize=True)
    fd, tmp_name = tempfile.mkstemp(prefix="clipslol_yt_thumb_", suffix=".jpg")
    os.close(fd)
    tmp_path = Path(tmp_name)
    _escribir_bytes_atomico(tmp_path, buf.getvalue())
    return tmp_path, True


def autenticar_youtube_largos(
    token_path: str | Path | None = None,
    client_secrets_path: str | Path | None = None,
) -> Any:
    """Devuelve el cliente de YouTube Data API v3 autenticado con token aislado."""
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build

    tok = Path(token_path) if token_path else TOKEN_LARGOS_DEFAULT
    secrets = Path(client_secrets_path) if client_secrets_path else CLIENT_SECRETS_DEFAULT

    creds = None
    if tok.is_file():
        try:
            creds = Credentials.from_authorized_user_file(str(tok), SCOPES_YOUTUBE_LARGOS)
        except Exception:
            creds = None

    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
        except Exception:
            creds = None

    if not creds or not creds.valid:
        if not secrets.is_file():
            raise FileNotFoundError(
                f"No se encontró {secrets.name} en {secrets.parent}. "
                "Descargalo desde Google Cloud Console (OAuth Desktop App)."
            )
        flow = InstalledAppFlow.from_client_secrets_file(str(secrets), SCOPES_YOUTUBE_LARGOS)
        try:
            creds = flow.run_local_server(port=0, timeout_seconds=180)
        except TypeError:
            creds = flow.run_local_server(port=0)
        if not creds or not getattr(creds, "valid", True):
            raise TimeoutError("Tiempo de espera agotado (3 min) esperando autorización OAuth de YouTube en el navegador.")

    _escribir_bytes_atomico(tok, creds.to_json().encode("utf-8"))
    return build("youtube", "v3", credentials=creds, cache_discovery=False)


def cargar_registros_subida(plan_json_path: str | Path) -> list[dict[str, Any]]:
    p = Path(plan_json_path)
    if not p.is_file():
        return []
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(doc, dict) and isinstance(doc.get("subidas_youtube"), list):
            return [x for x in doc["subidas_youtube"] if isinstance(x, dict)]
    except Exception:
        pass
    return []


def obtener_ultima_subida(plan_json_path: str | Path) -> dict[str, Any] | None:
    regs = cargar_registros_subida(plan_json_path)
    return regs[-1] if regs else None


def guardar_registro_subida(plan_json_path: str | Path, registro: dict[str, Any]) -> Path:
    """Agrega de forma atómica un registro en `subidas_youtube` dentro del JSON del plan."""
    p = Path(plan_json_path)
    doc: dict[str, Any] = {}
    if p.is_file():
        try:
            loaded = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                doc = loaded
        except Exception:
            doc = {}
    lista = doc.get("subidas_youtube")
    if not isinstance(lista, list):
        lista = []
    lista.append(registro)
    doc["subidas_youtube"] = lista
    _escribir_json_atomico(p, doc)
    return p


def subir_video_largo(
    video_path: str | Path,
    *,
    titulo: str,
    descripcion: str = "",
    tags: list[str] | None = None,
    privacy_status: str = "private",
    publish_at: str | None = None,
    miniatura_path: str | Path | None = None,
    category_id: str = "20",
    default_language: str = "es",
    token_path: str | Path | None = None,
    client_secrets_path: str | Path | None = None,
    plan_json_path: str | Path | None = None,
    progress_callback: Callable[[float, str], None] | None = None,
) -> dict[str, Any]:
    """Sube un video largo a YouTube con carga resumable (8 MB/chunk) y miniatura opcional."""
    from googleapiclient.errors import HttpError
    from googleapiclient.http import MediaFileUpload

    vp = Path(video_path)
    if not vp.is_file():
        raise FileNotFoundError(f"No se encontró el video renderizado: {vp}")

    titulo_limpio = str(titulo or vp.stem).strip()[:100]
    if not titulo_limpio:
        titulo_limpio = vp.stem[:100]

    priv = str(privacy_status or "private").strip().lower()
    if priv not in PRIVACIDADES_VALIDAS:
        priv = "private"

    publish_rfc = normalizar_publish_at(publish_at)
    if publish_rfc:
        # Regla de YouTube API: publishAt solo se permite con privacyStatus="private"
        priv = "private"

    status_body: dict[str, Any] = {
        "privacyStatus": priv,
        "selfDeclaredMadeForKids": False,
    }
    if publish_rfc:
        status_body["publishAt"] = publish_rfc

    snippet_body: dict[str, Any] = {
        "title": titulo_limpio,
        "description": str(descripcion or "").strip()[:5000],
        "categoryId": str(category_id or "20"),
        "defaultLanguage": str(default_language or "es"),
    }
    if tags:
        snippet_body["tags"] = [str(t).strip() for t in tags if str(t).strip()][:30]

    body = {"snippet": snippet_body, "status": status_body}

    def _avisar(progreso: float, msg: str) -> None:
        if callable(progress_callback):
            try:
                progress_callback(min(max(float(progreso), 0.0), 1.0), msg)
            except Exception:
                pass

    _avisar(0.02, "Autenticando cuenta de YouTube...")
    youtube = autenticar_youtube_largos(token_path=token_path, client_secrets_path=client_secrets_path)

    _avisar(0.05, f"Iniciando subida resumable ({vp.name})...")
    media = MediaFileUpload(str(vp), chunksize=CHUNK_SIZE, resumable=True, mimetype="video/*")
    request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)

    response = None
    reintentos = 0
    try:
        while response is None:
            try:
                status, response = request.next_chunk()
                if status is not None:
                    pct = float(status.progress())
                    _avisar(0.05 + pct * 0.85, f"Subiendo video... {int(round(pct * 100))}%")
                reintentos = 0
            except HttpError as ex:
                status_code = getattr(getattr(ex, "resp", None), "status", 0)
                if status_code in (500, 502, 503, 504) and reintentos < 3:
                    reintentos += 1
                    time.sleep(2 ** reintentos)
                    continue
                raise
            except OSError:
                if reintentos < 3:
                    reintentos += 1
                    time.sleep(2 ** reintentos)
                    continue
                raise
    finally:
        try:
            fd_m = getattr(media, "_fd", None)
            if fd_m is not None and not fd_m.closed:
                fd_m.close()
        except Exception:
            pass

    video_id = str((response or {}).get("id") or "").strip()
    if not video_id:
        raise RuntimeError("YouTube no devolvió video_id tras completar la subida.")
    url_video = f"https://youtu.be/{video_id}"

    miniatura_subida = False
    miniatura_error = ""
    if miniatura_path:
        mp = Path(miniatura_path)
        if mp.is_file():
            _avisar(0.93, "Subiendo miniatura personalizada...")
            ruta_thumb, es_tmp = _preparar_miniatura_yt(mp)
            media_thumb = None
            try:
                mime = "image/png" if ruta_thumb.suffix.lower() == ".png" else "image/jpeg"
                media_thumb = MediaFileUpload(str(ruta_thumb), mimetype=mime, resumable=False)
                youtube.thumbnails().set(videoId=video_id, media_body=media_thumb).execute()
                miniatura_subida = True
            except Exception as ex_th:
                miniatura_error = str(ex_th)
            finally:
                try:
                    fd_t = getattr(media_thumb, "_fd", None) if media_thumb is not None else None
                    if fd_t is not None and not fd_t.closed:
                        fd_t.close()
                except Exception:
                    pass
                if es_tmp:
                    try:
                        ruta_thumb.unlink(missing_ok=True)
                    except OSError:
                        pass

    registro: dict[str, Any] = {
        "video_id": video_id,
        "url": url_video,
        "titulo": titulo_limpio,
        "archivo": str(vp),
        "privacy_status": priv,
        "publish_at": publish_rfc,
        "miniatura_subida": miniatura_subida,
        "miniatura_error": miniatura_error,
        "subido_en": datetime.now(timezone.utc).isoformat(),
        "token_archivo": str(Path(token_path) if token_path else TOKEN_LARGOS_DEFAULT),
    }

    if plan_json_path:
        guardar_registro_subida(plan_json_path, registro)

    _avisar(1.0, f"Subida completa: {url_video}")
    return registro


__all__ = [
    "CHUNK_SIZE",
    "CLIENT_SECRETS_DEFAULT",
    "MAX_THUMB_BYTES",
    "SCOPES_YOUTUBE_LARGOS",
    "TOKEN_LARGOS_DEFAULT",
    "autenticar_youtube_largos",
    "cargar_registros_subida",
    "guardar_registro_subida",
    "normalizar_publish_at",
    "obtener_ultima_subida",
    "subir_video_largo",
]
