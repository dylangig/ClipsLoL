"""Tests unitarios para 1er comentario automático en YouTube y scopes OAuth."""

import json
import sys
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import publicador


def test_leer_metadata_y_elegir_comentario_respetan_manual_y_desactivado(tmp_path, monkeypatch):
    monkeypatch.setattr(publicador, "BASE_DIR", tmp_path)

    # Caso 1: comentario_youtube manual tiene prioridad absoluta sobre cta
    clip1 = tmp_path / "Clip_01"
    clip1.mkdir()
    (clip1 / "metadata.json").write_text(
        json.dumps(
            {
                "titulo": "Aatrox 1v2",
                "cta": "¿Gap de top o pura suerte?",
                "comentario_youtube": "¿Acá me regalé o el jungla durmió?",
                "comentar_youtube": True,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    meta1 = publicador.leer_metadata(clip1)
    assert meta1["comentario_youtube"] == "¿Acá me regalé o el jungla durmió?"
    assert meta1["comentar_youtube"] is True
    assert publicador._elegir_texto_comentario_youtube(meta1) == "¿Acá me regalé o el jungla durmió?"

    # Caso 2: comentar_youtube=False devuelve "" incluso si hay comentario manual y cta
    clip2 = tmp_path / "Clip_02"
    clip2.mkdir()
    (clip2 / "metadata.json").write_text(
        json.dumps(
            {
                "titulo": "Yone solokill",
                "cta": "¿La peleabas o te ibas?",
                "primer_comentario": "¿Qué elo le das a esto?",
                "comentar_youtube": False,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    meta2 = publicador.leer_metadata(clip2)
    assert meta2["comentario_youtube"] == "¿Qué elo le das a esto?"
    assert meta2["comentar_youtube"] is False
    assert publicador._elegir_texto_comentario_youtube(meta2) == ""


def _instalar_mocks_subir_youtube(monkeypatch, tmp_path):
    clip = tmp_path / "Clip_Test"
    clip.mkdir(parents=True, exist_ok=True)
    video = clip / "video.mp4"
    video.write_bytes(b"fake-mp4")

    class _FakeUploadReq:
        def next_chunk(self):
            return None, {"id": "VID_ABC123"}

    fake_youtube = MagicMock()
    fake_youtube.videos.return_value.insert.return_value = _FakeUploadReq()
    fake_youtube.commentThreads.return_value.insert.return_value.execute.return_value = {"id": "COM_1"}

    monkeypatch.setattr(publicador, "BASE_DIR", tmp_path)
    monkeypatch.setattr(publicador, "_autenticar_youtube", lambda: fake_youtube)
    monkeypatch.setattr(
        publicador,
        "_obtener_recursos_subida_clip",
        lambda entrada, vp, **kw: (vp, None, None),
    )
    monkeypatch.setattr(
        publicador,
        "_config_publicador",
        lambda: {"auto_comentar_youtube": True, "visibilidad": "publico"},
    )

    fake_http_mod = types.ModuleType("googleapiclient.http")

    class _FakeMediaFileUpload:
        def __init__(self, filename, **kwargs):
            self.filename = filename
            self._fd = None

    fake_http_mod.MediaFileUpload = _FakeMediaFileUpload
    monkeypatch.setitem(sys.modules, "googleapiclient.http", fake_http_mod)
    return clip, fake_youtube


def test_subir_youtube_programado_no_comenta_y_guarda_pendiente(tmp_path, monkeypatch):
    clip, fake_youtube = _instalar_mocks_subir_youtube(monkeypatch, tmp_path)
    meta = {
        "youtube_titulo": "Aatrox 1v2",
        "youtube_descripcion": "Desc",
        "hashtags": "#lol",
        "comentario_youtube": "¿Skill issue o champ roto?",
        "comentar_youtube": True,
    }
    futuro = datetime.now(timezone.utc) + timedelta(hours=3)
    res = publicador.subir_youtube(clip, metadata=meta, programar=True, programado_para=futuro)

    assert res["estado"] == "programado"
    assert res["comentario_publicado"] is False
    assert res["comentario_pendiente"] == "¿Skill issue o champ roto?"
    fake_youtube.commentThreads.return_value.insert.assert_not_called()


def test_subir_youtube_inmediato_publica_comentario(tmp_path, monkeypatch):
    clip, fake_youtube = _instalar_mocks_subir_youtube(monkeypatch, tmp_path)
    meta = {
        "youtube_titulo": "Aatrox 1v2",
        "youtube_descripcion": "Desc",
        "hashtags": "#lol",
        "comentario_youtube": "¿La peleabas o te ibas?",
        "comentar_youtube": True,
    }
    res = publicador.subir_youtube(clip, metadata=meta, programar=False)

    assert res["estado"] == "publicado"
    assert res["comentario_publicado"] is True
    assert res["comentario_texto"] == "¿La peleabas o te ibas?"
    assert "comentario_pendiente" not in res
    fake_youtube.commentThreads.return_value.insert.assert_called_once()


def test_publicar_comentarios_pendientes_youtube_reconciliados(monkeypatch):
    fake_youtube = MagicMock()
    fake_youtube.commentThreads.return_value.insert.return_value.execute.return_value = {"id": "COM_OK"}

    pasado = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    futuro = (datetime.now(timezone.utc) + timedelta(hours=4)).isoformat()

    registro = {
        "clips": {
            "Clip_Vencido": {
                "youtube": {
                    "estado": "programado",
                    "video_id": "VID_VENCIDO",
                    "programado_para": pasado,
                    "comentario_pendiente": "¿Qué elo le das a esto?",
                    "comentario_publicado": False,
                }
            },
            "Clip_Futuro": {
                "youtube": {
                    "estado": "programado",
                    "video_id": "VID_FUTURO",
                    "programado_para": futuro,
                    "comentario_pendiente": "¿Flasheabas ahí o te la bancabas?",
                    "comentario_publicado": False,
                }
            },
        }
    }

    # reconciliar_programados es puro en memoria y pasa Clip_Vencido a publicado
    cambios = publicador.reconciliar_programados(registro)
    assert cambios == 1
    assert registro["clips"]["Clip_Vencido"]["youtube"]["estado"] == "publicado"
    assert registro["clips"]["Clip_Futuro"]["youtube"]["estado"] == "programado"

    # publicar_comentarios_pendientes_youtube solo comenta el ya publicado
    n_pub = publicador.publicar_comentarios_pendientes_youtube(registro=registro, youtube=fake_youtube)
    assert n_pub == 1

    yt_venc = registro["clips"]["Clip_Vencido"]["youtube"]
    assert yt_venc["comentario_publicado"] is True
    assert yt_venc["comentario_texto"] == "¿Qué elo le das a esto?"
    assert "comentario_pendiente" not in yt_venc

    yt_fut = registro["clips"]["Clip_Futuro"]["youtube"]
    assert yt_fut["comentario_publicado"] is False
    assert yt_fut["comentario_pendiente"] == "¿Flasheabas ahí o te la bancabas?"
    fake_youtube.commentThreads.return_value.insert.assert_called_once()


def test_autenticar_youtube_detecta_token_sin_scope_force_ssl(tmp_path, monkeypatch):
    token_path = tmp_path / "token_youtube.json"
    secrets_path = tmp_path / "client_secrets.json"
    # Token viejo que solo tiene youtube.upload (sin youtube.force-ssl)
    token_path.write_text(
        json.dumps(
            {
                "token": "old_tok",
                "refresh_token": "old_ref",
                "scopes": ["https://www.googleapis.com/auth/youtube.upload"],
            }
        ),
        encoding="utf-8",
    )
    secrets_path.write_text(json.dumps({"installed": {"client_id": "x"}}), encoding="utf-8")

    monkeypatch.setattr(publicador, "TOKEN_YOUTUBE", token_path)
    monkeypatch.setattr(publicador, "CLIENT_SECRETS", secrets_path)

    flujo_disparado = {"llamado": False}

    class _FakeNewCreds:
        valid = True
        expired = False
        refresh_token = "new_ref"
        scopes = list(publicador.SCOPES_YOUTUBE)

        def has_scopes(self, req):
            return set(req).issubset(set(self.scopes))

        def to_json(self):
            return json.dumps({"token": "new_tok", "scopes": self.scopes})

    class _FakeFlow:
        def run_local_server(self, port=0):
            flujo_disparado["llamado"] = True
            return _FakeNewCreds()

    fake_creds_mod = types.ModuleType("google.oauth2.credentials")
    fake_creds_mod.Credentials = MagicMock()

    fake_flow_mod = types.ModuleType("google_auth_oauthlib.flow")
    fake_flow_mod.InstalledAppFlow = MagicMock()
    fake_flow_mod.InstalledAppFlow.from_client_secrets_file.return_value = _FakeFlow()

    fake_req_mod = types.ModuleType("google.auth.transport.requests")
    fake_req_mod.Request = MagicMock()

    fake_disc_mod = types.ModuleType("googleapiclient.discovery")
    fake_disc_mod.build = MagicMock(return_value="FAKE_YT_CLIENT")

    monkeypatch.setitem(sys.modules, "google.oauth2.credentials", fake_creds_mod)
    monkeypatch.setitem(sys.modules, "google_auth_oauthlib.flow", fake_flow_mod)
    monkeypatch.setitem(sys.modules, "google.auth.transport.requests", fake_req_mod)
    monkeypatch.setitem(sys.modules, "googleapiclient.discovery", fake_disc_mod)

    cli = publicador._autenticar_youtube()
    assert cli == "FAKE_YT_CLIENT"
    assert flujo_disparado["llamado"] is True

    # Verificamos que sobreescribió token_youtube.json con los scopes completos
    guardado = json.loads(token_path.read_text(encoding="utf-8"))
    assert "https://www.googleapis.com/auth/youtube.force-ssl" in guardado["scopes"]
