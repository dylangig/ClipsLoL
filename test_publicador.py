import json
import os
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import publicador


def _make_clip(tmp_path: Path, name: str = "clip1") -> Path:
    clip = tmp_path / name
    clip.mkdir(parents=True, exist_ok=True)
    (clip / "video.mp4").write_bytes(b"fake")
    (clip / "metadata.txt").write_text(
        "TÍTULO: jugada top\nDESCRIPCIÓN / RAZÓN:\nDetectado por Riot\nHASHTAGS: #lol\n",
        encoding="utf-8",
    )
    return clip


def _setup_registro(tmp_path: Path, clave: str, estado: str = "publicado",
                    video_id: str = "abc123", url: str = "https://www.youtube.com/shorts/abc123") -> Path:
    reg_path = tmp_path / "publicaciones.json"
    reg = {
        "clips": {
            clave: {
                "youtube": {
                    "estado": estado,
                    "video_id": video_id,
                    "url": url,
                    "fecha": "2026-01-01T00:00:00+00:00",
                    "plataforma": "youtube",
                },
                "tiktok": None,
            }
        },
        "youtube_hoy": {"fecha": publicador._fecha_hoy(), "cantidad": 0},
    }
    reg_path.write_text(json.dumps(reg, ensure_ascii=False), encoding="utf-8")
    return reg_path


def test_youtube_activo_se_omite(monkeypatch, tmp_path):
    clip = _make_clip(tmp_path)
    clave = clip.name
    reg_path = _setup_registro(tmp_path, clave)
    publicador.REGISTRO_PATH = reg_path

    monkeypatch.setattr(publicador, "_verificar_video_youtube", lambda vid: True)

    llamadas = {"n": 0}

    def fake_subir(*a, **k):
        llamadas["n"] += 1
        return {"estado": "publicado", "video_id": "new", "url": "newurl",
                "fecha": "f", "plataforma": "youtube"}

    monkeypatch.setattr(publicador, "subir_youtube", fake_subir)

    publicador.publicar_clips(ruta=clip, solo_youtube=True, dry_run=False)

    assert llamadas["n"] == 0


def test_youtube_borrado_limpia_y_resube(monkeypatch, tmp_path):
    clip = _make_clip(tmp_path)
    clave = clip.name
    reg_path = _setup_registro(tmp_path, clave, video_id="borrado1")
    publicador.REGISTRO_PATH = reg_path

    monkeypatch.setattr(publicador, "_verificar_video_youtube", lambda vid: False)

    llamadas = {"n": 0}

    def fake_subir(*a, **k):
        llamadas["n"] += 1
        return {"estado": "publicado", "video_id": "nuevo", "url": "https://www.youtube.com/shorts/nuevo",
                "fecha": "f", "plataforma": "youtube"}

    monkeypatch.setattr(publicador, "subir_youtube", fake_subir)

    publicador.publicar_clips(ruta=clip, solo_youtube=True, dry_run=False)

    assert llamadas["n"] == 1
    data = json.loads(reg_path.read_text(encoding="utf-8"))
    assert data["clips"][clave]["youtube"]["video_id"] == "nuevo"


def test_forzar_resube_sin_verificar(monkeypatch, tmp_path):
    clip = _make_clip(tmp_path)
    clave = clip.name
    reg_path = _setup_registro(tmp_path, clave)
    publicador.REGISTRO_PATH = reg_path

    def no_deberia_llamarse(vid):
        raise AssertionError("No debería verificar con --forzar")

    monkeypatch.setattr(publicador, "_verificar_video_youtube", no_deberia_llamarse)

    llamadas = {"n": 0}

    def fake_subir(*a, **k):
        llamadas["n"] += 1
        return {"estado": "publicado", "video_id": "forzado", "url": "https://www.youtube.com/shorts/forzado",
                "fecha": "f", "plataforma": "youtube"}

    monkeypatch.setattr(publicador, "subir_youtube", fake_subir)

    publicador.publicar_clips(ruta=clip, solo_youtube=True, dry_run=False, forzar=True)

    assert llamadas["n"] == 1
    data = json.loads(reg_path.read_text(encoding="utf-8"))
    assert data["clips"][clave]["youtube"]["video_id"] == "forzado"


def test_tiktok_404_resube(monkeypatch, tmp_path):
    clip = _make_clip(tmp_path)
    clave = clip.name
    reg_path = tmp_path / "publicaciones.json"
    reg = {
        "clips": {
            clave: {
                "youtube": None,
                "tiktok": {
                    "estado": "publicado",
                    "video_id": None,
                    "url": "https://www.tiktok.com/@u/video/123",
                    "fecha": "f",
                    "plataforma": "tiktok",
                },
            }
        },
        "youtube_hoy": {"fecha": publicador._fecha_hoy(), "cantidad": 0},
    }
    reg_path.write_text(json.dumps(reg, ensure_ascii=False), encoding="utf-8")
    publicador.REGISTRO_PATH = reg_path

    def fake_urlopen(req, timeout=15):
        raise urllib.error.HTTPError(req.full_url, 404, "not found", {}, None)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    llamadas = {"n": 0}

    def fake_subir_tt(*a, **k):
        llamadas["n"] += 1
        return {"estado": "publicado", "video_id": None, "url": "https://www.tiktok.com/@u/video/999",
                "fecha": "f", "plataforma": "tiktok"}

    monkeypatch.setattr(publicador, "subir_tiktok", fake_subir_tt)

    publicador.publicar_clips(ruta=clip, solo_tiktok=True, dry_run=False)

    assert llamadas["n"] == 1


# ------------------------------------------------------------------ Nuevos tests (hardening)
def test_recuperacion_desde_bak(tmp_path):
    reg_path = tmp_path / "publicaciones.json"
    bak_path = tmp_path / "publicaciones.json.bak"
    reg_path.write_text("{corrupt", encoding="utf-8")
    valid = {"clips": {}, "youtube_hoy": {"fecha": publicador._fecha_hoy(), "cantidad": 0}}
    bak_path.write_text(json.dumps(valid), encoding="utf-8")
    publicador.REGISTRO_PATH = reg_path
    data = publicador._cargar_registro()
    assert data == valid


def test_doble_corrupcion_aborta(tmp_path):
    reg_path = tmp_path / "publicaciones.json"
    bak_path = tmp_path / "publicaciones.json.bak"
    reg_path.write_text("{corrupt", encoding="utf-8")
    bak_path.write_text("{corrupt2", encoding="utf-8")
    publicador.REGISTRO_PATH = reg_path
    with pytest.raises(RuntimeError):
        publicador._cargar_registro()
    # se creó una copia con timestamp
    copias = [p for p in tmp_path.iterdir() if "corrupto" in p.name]
    assert len(copias) >= 1


def test_lock_activo_bloquea(tmp_path):
    publicador.BASE_DIR = tmp_path
    publicador.REGISTRO_PATH = tmp_path / "publicaciones.json"
    lock = tmp_path / "publicador.lock"
    lock.write_text(str(os.getpid()), encoding="utf-8")
    with pytest.raises((RuntimeError, FileExistsError, BlockingIOError)):
        with publicador._lock_publicador():
            pass


def test_lock_pid_muerto_se_limpia(tmp_path):
    publicador.BASE_DIR = tmp_path
    publicador.REGISTRO_PATH = tmp_path / "publicaciones.json"
    lock = tmp_path / "publicador.lock"
    lock.write_text("999999", encoding="utf-8")
    with publicador._lock_publicador():
        pass
    assert not lock.exists()


def test_cuota_youtube_no_frena_tiktok(monkeypatch, tmp_path):
    clip = _make_clip(tmp_path)
    clave = clip.name
    reg_path = tmp_path / "publicaciones.json"
    reg = {
        "clips": {clave: {"youtube": None, "tiktok": None}},
        "youtube_hoy": {"fecha": publicador._fecha_hoy(), "cantidad": publicador.YT_MAX_DIARIO},
    }
    reg_path.write_text(json.dumps(reg, ensure_ascii=False), encoding="utf-8")
    publicador.REGISTRO_PATH = reg_path
    publicador.BASE_DIR = tmp_path

    def fail_yt(*a, **k):
        raise AssertionError("no debería subir youtube")

    monkeypatch.setattr(publicador, "subir_youtube", fail_yt)

    llamadas = {"n": 0}

    def fake_tt(*a, **k):
        llamadas["n"] += 1
        return {"estado": "publicado", "video_id": None, "url": "u", "fecha": "f", "plataforma": "tiktok"}

    monkeypatch.setattr(publicador, "subir_tiktok", fake_tt)

    publicador.publicar_clips(ruta=clip, dry_run=False)

    assert llamadas["n"] == 1


def test_encadenamiento_cada_horas(tmp_path):
    reg_path = tmp_path / "publicaciones.json"
    now = datetime.now(timezone.utc)
    far = now + timedelta(hours=5)
    reg = {
        "clips": {
            "a": {"youtube": {"estado": "programado", "programado_para": far.isoformat()}}
        },
        "youtube_hoy": {"fecha": publicador._fecha_hoy(), "cantidad": 0},
    }
    reg_path.write_text(json.dumps(reg), encoding="utf-8")
    publicador.REGISTRO_PATH = reg_path

    slot1 = publicador._proximo_slot_youtube(reg, 2)
    assert slot1 >= far + timedelta(hours=2) - timedelta(seconds=5)

    reg["clips"].setdefault("b", {})["youtube"] = {
        "estado": "programado", "programado_para": slot1.isoformat()
    }
    slot2 = publicador._proximo_slot_youtube(reg, 2)
    assert slot2 >= slot1 + timedelta(hours=2) - timedelta(seconds=5)


def test_fallo_parcial_entre_plataformas(monkeypatch, tmp_path):
    clip = _make_clip(tmp_path)
    clave = clip.name
    reg_path = tmp_path / "publicaciones.json"
    reg = {
        "clips": {clave: {"youtube": None, "tiktok": None}},
        "youtube_hoy": {"fecha": publicador._fecha_hoy(), "cantidad": 0},
    }
    reg_path.write_text(json.dumps(reg, ensure_ascii=False), encoding="utf-8")
    publicador.REGISTRO_PATH = reg_path
    publicador.BASE_DIR = tmp_path

    def fake_yt(*a, **k):
        raise RuntimeError("yt fail")

    monkeypatch.setattr(publicador, "subir_youtube", fake_yt)

    llamadas_tt = {"n": 0}

    def fake_tt(*a, **k):
        llamadas_tt["n"] += 1
        return {"estado": "publicado", "video_id": None, "url": "tturl", "fecha": "f", "plataforma": "tiktok"}

    monkeypatch.setattr(publicador, "subir_tiktok", fake_tt)

    publicador.publicar_clips(ruta=clip, dry_run=False)

    data = json.loads(reg_path.read_text(encoding="utf-8"))
    assert data["clips"][clave]["youtube"]["estado"] == "error"
    assert data["clips"][clave]["tiktok"]["estado"] == "publicado"
    assert llamadas_tt["n"] == 1

# ------------------------------------------------------------------ Tests Playwright (TikTok)
def _fake_playwright_page():
    class _Loc:
        def __init__(self, selector=None):
            self.selector = selector or ""

        def count(self):
            s = self.selector.lower()
            if "captcha" in s:
                return 0
            if ("publicar" in s or "post" in s or "publish" in s):
                return 1
            if "input[type='file']" in s:
                return 1
            return 0

        @property
        def first(self):
            return self

        def get_attribute(self, name):
            return None

        def click(self, *a, **k):
            return None

        def set_input_files(self, *a, **k):
            return None

    class _Keyboard:
        def press(self, *a, **k):
            return None

        def insert_text(self, *a, **k):
            return None

    class _Page:
        url = "https://www.tiktok.com/tiktokstudio/upload"

        def goto(self, *a, **k):
            return None

        def wait_for_timeout(self, *a, **k):
            return None

        def wait_for_selector(self, *a, **k):
            return None

        def locator(self, sel=None, *a, **k):
            return _Loc(sel)

        def screenshot(self, *a, **k):
            return None

        @property
        def keyboard(self):
            return _Keyboard()

    return _Page()


def test_tiktok_queda_en_upload_lanza_error(monkeypatch, tmp_path):
    clip = _make_clip(tmp_path)
    page = _fake_playwright_page()
    ctx = type("Ctx", (), {"closed": False})()
    ctx.new_page = lambda: page
    ctx.close = lambda: setattr(ctx, "closed", True)

    monkeypatch.setattr(publicador, "_abrir_contexto_tiktok", lambda p: ctx)

    class _PW:
        def start(self):
            return self

    monkeypatch.setattr(publicador, "sync_playwright", lambda: _PW())

    with pytest.raises(RuntimeError):
        publicador.subir_tiktok(clip)

    assert ctx.closed is True


def test_publicar_clips_tiktok_upload_no_marca_publicado(monkeypatch, tmp_path):
    clip = _make_clip(tmp_path)
    clave = clip.name
    reg_path = tmp_path / "publicaciones.json"
    reg = {"clips": {clave: {"youtube": None, "tiktok": None}},
           "youtube_hoy": {"fecha": publicador._fecha_hoy(), "cantidad": 0}}
    reg_path.write_text(json.dumps(reg, ensure_ascii=False), encoding="utf-8")
    publicador.REGISTRO_PATH = reg_path
    publicador.BASE_DIR = tmp_path

    page = _fake_playwright_page()
    ctx = type("Ctx", (), {"closed": False})()
    ctx.new_page = lambda: page
    ctx.close = lambda: setattr(ctx, "closed", True)

    monkeypatch.setattr(publicador, "_abrir_contexto_tiktok", lambda p: ctx)

    class _PW:
        def start(self):
            return self

    monkeypatch.setattr(publicador, "sync_playwright", lambda: _PW())

    publicador.publicar_clips(ruta=clip, solo_tiktok=True, dry_run=False)

    data = json.loads(reg_path.read_text(encoding="utf-8"))
    assert data["clips"][clave]["tiktok"]["estado"] != "publicado"
    assert ctx.closed is True


# ------------------------------------------------------------------ Tests carpeta curada
def test_descubrimiento_mixto_y_orden_cronologico(tmp_path):
    cola = tmp_path / "cola"
    cola.mkdir()
    # carpeta de clip
    folder = cola / "ClipCarpeta"
    folder.mkdir()
    (folder / "video.mp4").write_bytes(b"x")
    # mp4 suelto sin metadata
    loose1 = cola / "sueto1.mp4"
    loose1.write_bytes(b"x")
    os.utime(loose1, (1000, 1000))
    # mp4 suelto con json
    loose2 = cola / "conjson.mp4"
    loose2.write_bytes(b"x")
    (cola / "conjson.json").write_text(json.dumps({"titulo": "json title"}), encoding="utf-8")
    os.utime(loose2, (2000, 2000))
    # ajustar mtime de la carpeta para que quede primero
    os.utime(folder / "video.mp4", (500, 500))

    publicador.BASE_DIR = tmp_path
    clips = publicador.descubrir_clips(cola)
    ids = [ (c.stem if c.is_file() else c.name) for c in clips ]
    assert "ClipCarpeta" in ids
    assert "sueto1" in ids
    assert "conjson" in ids
    # orden cronológico ascendente
    mtimes = [ (c.stat().st_mtime if c.is_file() else (c / "video.mp4").stat().st_mtime) for c in clips ]
    assert mtimes == sorted(mtimes)


def test_clave_estable(tmp_path):
    carpeta = tmp_path / "MiClip"
    carpeta.mkdir()
    (carpeta / "video.mp4").write_bytes(b"x")
    suelto = tmp_path / "Sueto.mp4"
    suelto.write_bytes(b"x")
    assert publicador._clave_clip(carpeta) == "MiClip"
    assert publicador._clave_clip(suelto) == "Sueto"


def test_leer_metadata_mp4_suelto_sin_json(tmp_path):
    suelto = tmp_path / "Mi_Clip_Suelto.mp4"
    suelto.write_bytes(b"x")
    meta = publicador.leer_metadata(suelto)
    assert "Mi Clip Suelto" in meta["titulo"] or "Mi_Clip_Suelto" in meta["titulo"]


def test_mover_al_publicar_true_mueve_clip(monkeypatch, tmp_path):
    cola = tmp_path / "Clips_Para_Publicar"
    cola.mkdir()
    clip_dir = cola / "clipmove"
    clip_dir.mkdir()
    (clip_dir / "video.mp4").write_bytes(b"fake")
    (clip_dir / "metadata.txt").write_text(
        "TÍTULO: jugada top\nDESCRIPCIÓN / RAZÓN:\nDetectado por Riot\nHASHTAGS: #lol\n",
        encoding="utf-8",
    )
    (tmp_path / "config.json").write_text(
        json.dumps({"carpeta_cola": "Clips_Para_Publicar", "intervalo_horas": 4, "mover_al_publicar": True}),
        encoding="utf-8",
    )
    publicador.BASE_DIR = tmp_path
    publicador.REGISTRO_PATH = tmp_path / "publicaciones.json"

    monkeypatch.setattr(publicador, "subir_youtube", lambda *a, **k: {
        "estado": "publicado", "video_id": "v", "url": "u", "fecha": "f", "plataforma": "youtube"})
    monkeypatch.setattr(publicador, "subir_tiktok", lambda *a, **k: {
        "estado": "publicado", "video_id": None, "url": "u", "fecha": "f", "plataforma": "tiktok"})

    publicador.publicar_clips(ruta=cola, dry_run=False)

    assert not clip_dir.exists()
    assert (tmp_path / "Clips_Publicados" / "clipmove").exists()


# ------------------------------------------------------------------ Tests interceptación publicador / comando_publicador
def test_main_intercepta_publicar_sin_vod(monkeypatch):
    import main

    called = {}

    def fake_publicador_main(argv=None):
        called["argv"] = list(argv) if argv is not None else None
        return 0

    monkeypatch.setattr("publicador.main", fake_publicador_main, raising=False)
    # Asegurar que el módulo publicador esté disponible en sys.modules
    import sys
    sys.modules.setdefault("publicador", __import__("publicador"))
    monkeypatch.setattr(sys.modules["publicador"], "main", fake_publicador_main)

    rc = main.main(["--publicar"])
    assert rc == 0
    assert "argv" in called


def test_comando_publicador_resuelve_motor_exe_en_base(monkeypatch, tmp_path):
    import gui

    monkeypatch.setattr(gui, "FROZEN", True)
    monkeypatch.setattr(gui, "BASE_DIR", tmp_path)
    motor = tmp_path / "motor.exe"
    motor.write_bytes(b"x")

    cmd = gui.comando_publicador()
    assert cmd
    assert cmd[0] == str(motor)
    assert "--publicar" in cmd


def test_comando_publicador_resuelve_motor_exe_en_parent(monkeypatch, tmp_path):
    import gui

    child = tmp_path / "ClipsLoL"
    child.mkdir()
    monkeypatch.setattr(gui, "FROZEN", True)
    monkeypatch.setattr(gui, "BASE_DIR", child)
    motor = tmp_path / "motor.exe"
    motor.write_bytes(b"x")

    cmd = gui.comando_publicador()
    assert cmd
    assert cmd[0] == str(motor)
    assert "--publicar" in cmd



def test_titulo_manual_prevalece_y_tiktok_sin_shorts(tmp_path):
    clip = tmp_path / "clipmanual"
    clip.mkdir()
    (clip / "video.mp4").write_bytes(b"fake")
    manual = "Mi titulo manual"
    (clip / "metadata.json").write_text(
        json.dumps({
            "titulo_youtube": manual,
            "titulo": manual,
            "caption_tiktok": "Caption manual",
            "hashtags": "#lol #Shorts",
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    (clip / "metadata.txt").write_text(
        f"TÍTULO: {manual}\nDESCRIPCIÓN / RAZÓN:\nDesc\nHASHTAGS: #lol #Shorts\n",
        encoding="utf-8",
    )
    publicador.BASE_DIR = tmp_path
    meta = publicador.leer_metadata(clip)
    assert meta["youtube_titulo"] == manual
    assert "#Shorts" not in meta["tiktok_texto"]
    assert meta["caption_tiktok"] == "Caption manual"


def test_resolver_base_dir_exe_en_subcarpeta_clipslol(tmp_path, monkeypatch):
    """Cuando sys.frozen y el exe corre en .../App/ClipsLoL/, BASE_DIR debe ser .../App/."""
    import sys as _sys

    app_dir = tmp_path / "App"
    exe_dir = app_dir / "ClipsLoL"
    exe_dir.mkdir(parents=True)
    exe = exe_dir / "ClipsLoL.exe"
    exe.touch()
    (app_dir / "config.json").write_text("{}", encoding="utf-8")

    monkeypatch.setattr(_sys, "frozen", True, raising=False)
    monkeypatch.setattr(_sys, "executable", str(exe))

    import main
    import generador_copy
    gui = pytest.importorskip("gui")
    monkeypatch.setattr(gui, "FROZEN", True)

    mods = [m for m in (main, generador_copy, gui) if hasattr(m, "_resolver_base_dir")]
    publicador_mod = pytest.importorskip("publicador")
    mods.append(publicador_mod)

    for mod in mods:
        base = mod._resolver_base_dir()
        assert base.resolve() == app_dir.resolve(), (
            f"{getattr(mod, '__name__', mod)}: {base} != {app_dir}"
        )
