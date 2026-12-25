"""Tests unitarios para el mÃ³dulo updater."""

from __future__ import annotations

import io
import urllib.error
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest
import updater


class _FakeDownloadResponse:
    def __init__(self, body: bytes):
        self._buf = io.BytesIO(body)
        self.headers = {"Content-Length": str(len(body))}

    def read(self, size: int = -1) -> bytes:
        return self._buf.read(size)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class _FakeResponse:
    def __init__(self, url: str, body: bytes = b""):
        self._url = url
        self._body = body

    def geturl(self) -> str:
        return self._url

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def test_fallback_403_rate_limit_resuelve_tag_desde_web_redirect():
    llamadas = []

    def fake_urlopen(req, timeout=8):
        llamadas.append((req.full_url, req.get_method(), req.get_header("User-agent")))
        if "api.github.com" in req.full_url:
            raise urllib.error.HTTPError(
                req.full_url,
                403,
                "rate limit exceeded",
                hdrs=None,
                fp=io.BytesIO(b"rate limit exceeded"),
            )
        return _FakeResponse("https://github.com/dylangig/ClipsLoL/releases/tag/v99.0.0")

    with patch("urllib.request.urlopen", side_effect=fake_urlopen):
        res = updater.verificar_actualizacion(repo="dylangig/ClipsLoL", timeout=5)

    assert len(llamadas) == 2
    assert llamadas[0][0] == "https://api.github.com/repos/dylangig/ClipsLoL/releases/latest"
    assert llamadas[0][2] == "ClipsLoL-Updater"
    assert llamadas[1][0] == "https://github.com/dylangig/ClipsLoL/releases/latest"
    assert llamadas[1][2] == "ClipsLoL-Updater"
    assert res["disponible"] is True
    assert res["version_nueva"] == "99.0.0"
    assert res["url_zip"] == "https://github.com/dylangig/ClipsLoL/releases/download/v99.0.0/ClipsLoL_Tester.zip"
    assert "error" not in res


def test_fallback_sin_release_publicada_no_devuelve_error():
    def fake_urlopen(req, timeout=8):
        if "api.github.com" in req.full_url:
            raise urllib.error.HTTPError(
                req.full_url,
                403,
                "rate limit exceeded",
                hdrs=None,
                fp=io.BytesIO(b"rate limit exceeded"),
            )
        return _FakeResponse("https://github.com/dylangig/ClipsLoL/releases")

    with patch("urllib.request.urlopen", side_effect=fake_urlopen):
        res = updater.verificar_actualizacion(repo="dylangig/ClipsLoL", timeout=5)

    assert res["disponible"] is False
    assert "error" not in res


def _construir_zip_memoria(prefijo: str = "") -> bytes:
    buf = io.BytesIO()
    base = f"{prefijo.strip('/')}/" if prefijo else ""
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(f"{base}motor.exe", b"MZ-motor")
        zf.writestr(f"{base}ClipsLoL/ClipsLoL.exe", b"MZ-gui")
        zf.writestr(f"{base}ClipsLoL/_internal/app.dll", b"DLL")
    return buf.getvalue()


def test_app_version_es_1_0_2():
    assert updater.parsear_version(updater.APP_VERSION) >= (1, 0, 3)


def test_encontrar_origen_actualizacion_raiz_y_subcarpetas(tmp_path: Path):
    # Caso 1: archivos en la raÃ­z del zip
    raiz = tmp_path / "caso_raiz"
    (raiz / "ClipsLoL").mkdir(parents=True)
    (raiz / "ClipsLoL" / "ClipsLoL.exe").write_bytes(b"exe")
    (raiz / "motor.exe").write_bytes(b"exe")
    assert updater._encontrar_origen_actualizacion(raiz) == raiz

    # Caso 2: dentro de una subcarpeta Ãºnica
    sub_unica = tmp_path / "caso_sub"
    inner = sub_unica / "ClipsLoL_Tester_v1.0.2"
    (inner / "ClipsLoL").mkdir(parents=True)
    (inner / "ClipsLoL" / "ClipsLoL.exe").write_bytes(b"exe")
    (inner / "motor.exe").write_bytes(b"exe")
    assert updater._encontrar_origen_actualizacion(sub_unica) == inner

    # Caso 3: subcarpeta contenedora llamada tambiÃ©n "ClipsLoL"
    sub_homonima = tmp_path / "caso_homonima"
    inner_homonima = sub_homonima / "ClipsLoL"
    (inner_homonima / "ClipsLoL").mkdir(parents=True)
    (inner_homonima / "ClipsLoL" / "ClipsLoL.exe").write_bytes(b"exe")
    (inner_homonima / "motor.exe").write_bytes(b"exe")
    assert updater._encontrar_origen_actualizacion(sub_homonima) == inner_homonima


@pytest.mark.parametrize("prefijo_zip", ["", "ClipsLoL_Release", "ClipsLoL"])
def test_descargar_e_instalar_genera_bat_robusto_con_espacios(tmp_path: Path, prefijo_zip: str):
    fake_temp = tmp_path / "Temp Usuario Con Espacios"
    fake_temp.mkdir(parents=True)
    destino_app = tmp_path / "Mis Clips TikTok" / "App"
    destino_app.mkdir(parents=True)

    zip_bytes = _construir_zip_memoria(prefijo=prefijo_zip)
    progreso: list[int] = []

    with (
        patch("tempfile.gettempdir", return_value=str(fake_temp)),
        patch("urllib.request.urlopen", return_value=_FakeDownloadResponse(zip_bytes)),
        patch("subprocess.Popen") as mock_popen,
    ):
        ok = updater.descargar_e_instalar_actualizacion(
            "https://github.com/dylangig/ClipsLoL/releases/download/v1.0.2/ClipsLoL_Tester.zip",
            destino_app,
            callback_progreso=progreso.append,
        )

    assert ok is True
    assert progreso and progreso[-1] == 100
    mock_popen.assert_called_once()

    bat_path = fake_temp / "actualizar_clipslol.bat"
    assert bat_path.is_file()
    contenido = bat_path.read_text(encoding="utf-8")

    esperado_origen = fake_temp / "ClipsLoL_Update" / "extraido"
    if prefijo_zip:
        esperado_origen = esperado_origen / prefijo_zip

    assert f'set "ORIGEN={esperado_origen.resolve()}"' in contenido
    assert f'set "DESTINO={destino_app.resolve()}"' in contenido
    assert "taskkill /F /IM ClipsLoL.exe /T >nul 2>&1" in contenido
    assert "taskkill /F /IM motor.exe /T >nul 2>&1" in contenido
    assert "timeout /t 3 /nobreak >nul" in contenido
    assert (
        'robocopy "%ORIGEN%\\ClipsLoL" "%DESTINO%\\ClipsLoL" /MIR /R:5 /W:1 /LOG:"%TEMP%\\clipslol_update.log"'
        in contenido
    )
    assert 'copy /Y "%ORIGEN%\\motor.exe" "%DESTINO%\\motor.exe" >>"%TEMP%\\clipslol_update.log" 2>&1' in contenido
    assert "if errorlevel 8 goto :error" in contenido
    assert "if errorlevel 1 goto :error" in contenido
    assert 'start "" "%DESTINO%\\ClipsLoL\\ClipsLoL.exe"' in contenido
    assert "%TEMP%\\clipslol_update.log" in contenido
    assert "pause" in [ln.strip() for ln in contenido.splitlines()]
    assert b"\r\r\n" not in bat_path.read_bytes()


def test_obtener_notas_patch_estructuradas():
    notas = updater.obtener_notas_patch("4.6.1")
    assert notas["version"] == "4.6.1"
    assert notas["fecha"]
    assert len(notas["nuevas"]) >= 1
    assert len(notas["corregido"]) >= 1
    assert "releases" in notas["url_releases"]




