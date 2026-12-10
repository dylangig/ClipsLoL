"""Tests unitarios para el módulo updater."""

from __future__ import annotations

import io
import urllib.error
from unittest.mock import patch

import updater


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
        return _FakeResponse("https://github.com/dylangig/ClipsLoL/releases/tag/v1.2.0")

    with patch("urllib.request.urlopen", side_effect=fake_urlopen):
        res = updater.verificar_actualizacion(repo="dylangig/ClipsLoL", timeout=5)

    assert len(llamadas) == 2
    assert llamadas[0][0] == "https://api.github.com/repos/dylangig/ClipsLoL/releases/latest"
    assert llamadas[0][2] == "ClipsLoL-Updater"
    assert llamadas[1][0] == "https://github.com/dylangig/ClipsLoL/releases/latest"
    assert llamadas[1][2] == "ClipsLoL-Updater"
    assert res["disponible"] is True
    assert res["version_nueva"] == "1.2.0"
    assert res["url_zip"] == "https://github.com/dylangig/ClipsLoL/releases/download/v1.2.0/ClipsLoL_Tester.zip"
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
