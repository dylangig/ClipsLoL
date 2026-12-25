from pathlib import Path

import main
import publicador


def _setup(tmp_path, monkeypatch):
    base = tmp_path / "App"
    cola = base / "Clips_Para_Publicar"
    pub = base / "Clips_Publicados"
    cola.mkdir(parents=True, exist_ok=True)
    pub.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(main, "BASE_DIR", base)
    monkeypatch.setattr(publicador, "BASE_DIR", base)
    return base, cola, pub


def test_youtube_ok_tiktok_error_permanece(tmp_path, monkeypatch):
    base, cola, pub = _setup(tmp_path, monkeypatch)
    clip_dir = cola / "clip1"
    clip_dir.mkdir()
    (clip_dir / "video.mp4").write_bytes(b"x")
    (clip_dir / "metadata.json").write_text("{}", encoding="utf-8")
    (clip_dir / "subtitulos.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nhola\n", encoding="utf-8")

    estado = {"youtube": {"estado": "publicado"}, "tiktok": {"estado": "error"}}
    res = main.archivar_clip_publicado(clip_dir, estado, "ambas", base)
    assert res is None
    assert clip_dir.exists()
    assert (clip_dir / "video.mp4").exists()
    assert not (pub / "clip1").exists()


def test_ambas_completas_mueve_carpeta(tmp_path, monkeypatch):
    base, cola, pub = _setup(tmp_path, monkeypatch)
    clip_dir = cola / "clip2"
    clip_dir.mkdir()
    (clip_dir / "video.mp4").write_bytes(b"x")
    (clip_dir / "metadata.json").write_text("{}", encoding="utf-8")
    (clip_dir / "subtitulos.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nhola\n", encoding="utf-8")

    estado = {"youtube": {"estado": "publicado"}, "tiktok": {"estado": "programado"}}
    res = main.archivar_clip_publicado(clip_dir, estado, "ambas", base)
    assert res is not None
    assert not clip_dir.exists()
    assert (pub / "clip2").exists()
    assert (pub / "clip2" / "video.mp4").exists()
    assert (pub / "clip2" / "metadata.json").exists()
    assert (pub / "clip2" / "subtitulos.srt").exists()


def test_publicador_helper_alias_funciona(tmp_path, monkeypatch):
    base, cola, pub = _setup(tmp_path, monkeypatch)
    clip_dir = cola / "clip3"
    clip_dir.mkdir()
    (clip_dir / "video.mp4").write_bytes(b"x")
    estado = {"youtube": "publicado", "tiktok": "publicado"}
    res = publicador.archivar_clip_publicado(clip_dir, estado, ["youtube", "tiktok"], base)
    assert res is not None
    assert (pub / "clip3").exists()
