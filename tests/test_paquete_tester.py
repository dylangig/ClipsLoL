import json
import zipfile
from pathlib import Path

import crear_paquete_tester


def _crear_app(tmp_path: Path) -> Path:
    app = tmp_path / "App"
    app.mkdir()

    clipslol = app / "ClipsLoL"
    clipslol.mkdir()
    (clipslol / "ClipsLoL.exe").write_bytes(b"exe")
    (clipslol / "motor.exe").write_bytes(b"motor")
    internal = clipslol / "_internal"
    internal.mkdir()
    (internal / "base.dll").write_bytes(b"dll")

    (app / "motor.exe").write_bytes(b"motor-root")
    (app / "ffmpeg.exe").write_bytes(b"ffmpeg")
    (app / "ffprobe.exe").write_bytes(b"ffprobe")

    config = {
        "proveedores": {
            "gemini": "CLAVE_SECRETA_GEMINI",
            "cohere": "CLAVE_SECRETA_COHERE",
            "groq": "CLAVE_SECRETA_GROQ",
        },
        "score_minimo": 7.0,
        "separacion_minima": 25.0,
        "modo_analisis": "candidatos",
        "vision": True,
        "max_clips_por_vod": 20,
        "carpeta_cola": "Clips_Para_Publicar",
        "intervalo_horas": 9,
        "mover_al_publicar": False,
        "estilo_copy": "mixto",
        "cta_principal": "Seguime en mi canal personal",
        "link_principal": "https://www.twitch.tv/usuario_privado",
        "email_contacto": "privado@example.com",
        "ruta_privada": "C:\\Users\\privado\\Videos",
        "hashtags_base": ["#LoL"],
    }
    (app / "config.json").write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")

    (app / "token_youtube.json").write_text('{"token": "secreto"}', encoding="utf-8")
    (app / "client_secrets.json").write_text('{"secret": "secreto"}', encoding="utf-8")
    (app / "publicaciones.json").write_text("{}", encoding="utf-8")
    (app / "log.txt").write_text("log privado", encoding="utf-8")
    perfil = app / "perfil_tiktok"
    perfil.mkdir()
    (perfil / "cookies.txt").write_text("privado", encoding="utf-8")
    debug = app / "debug_tiktok"
    debug.mkdir()
    (debug / "trace.log").write_text("privado", encoding="utf-8")

    (app / "video.mp4").write_bytes(b"video")
    (app / "audio.wav").write_bytes(b"wav")
    (app / "sub.srt").write_text("1\n00:00 --> 00:01\ntexto\n", encoding="utf-8")

    return app


def test_paquete_tester_basico(tmp_path):
    app = _crear_app(tmp_path)
    salida = tmp_path / "kira_clips.zip"
    resultado = crear_paquete_tester.construir_paquete_tester(app, salida)
    assert Path(resultado) == salida
    assert salida.exists()

    with zipfile.ZipFile(salida) as zf:
        names = zf.namelist()

        assert "ClipsLoL/ClipsLoL.exe" in names
        assert "ClipsLoL/motor.exe" in names
        assert "ClipsLoL/_internal/base.dll" in names
        assert "motor.exe" in names
        assert "ffmpeg.exe" in names
        assert "ffprobe.exe" in names
        assert "config.json" in names
        assert "LEEME.txt" in names

        for carpeta in ("VODs/", "Clips_Listos/", "Clips_Para_Publicar/", "Clips_Publicados/"):
            assert carpeta in names
            assert not any(n.startswith(carpeta) and n != carpeta for n in names)

        config_out = json.loads(zf.read("config.json"))
        assert config_out["proveedores"]["gemini"] == ""
        assert config_out["proveedores"]["cohere"] == ""
        assert config_out["proveedores"]["groq"] == ""
        assert config_out["intervalo_horas"] == 4
        assert config_out["mover_al_publicar"] is True
        assert config_out["auto_rellenar_cola"] is True
        assert config_out["cta_principal"] == ""
        assert config_out["link_principal"] == ""
        assert config_out["email_contacto"] == ""
        assert config_out["ruta_privada"] == ""

        assert "token_youtube.json" not in names
        assert "client_secrets.json" not in names
        assert "publicaciones.json" not in names
        assert "log.txt" not in names
        assert not any("perfil_tiktok" in n for n in names)
        assert not any("debug_tiktok" in n for n in names)
        assert not any(n.endswith(".mp4") for n in names)
        assert not any(n.endswith(".wav") for n in names)
        assert not any(n.endswith(".srt") for n in names)
        assert not any(n.endswith(".mp3") for n in names)


def test_paquete_tester_sin_config(tmp_path):
    app = tmp_path / "App"
    app.mkdir()
    (app / "ClipsLoL").mkdir()
    (app / "ClipsLoL" / "ClipsLoL.exe").write_bytes(b"exe")
    salida = tmp_path / "out.zip"
    crear_paquete_tester.construir_paquete_tester(app, salida)
    with zipfile.ZipFile(salida) as zf:
        config_out = json.loads(zf.read("config.json"))
        assert config_out["intervalo_horas"] == 4
        assert config_out["mover_al_publicar"] is True
        assert config_out["auto_rellenar_cola"] is True
        assert config_out["proveedores"]["gemini"] == ""
        assert config_out["modo_margen_manual"] is False
        assert "banco_estilo.json" in crear_paquete_tester.EXCLUDED_NAMES


def test_leeme_y_logger_flag(tmp_path):
    main_py = Path(__file__).resolve().parent.parent / "src" / "main.py"
    contenido = main_py.read_text(encoding="utf-8")
    assert "--logger" in contenido
    assert "lol_logger" in contenido

    app = _crear_app(tmp_path)
    salida = tmp_path / "out2.zip"
    crear_paquete_tester.construir_paquete_tester(app, salida)
    with zipfile.ZipFile(salida) as zf:
        leeme = zf.read("LEEME.txt").decode("utf-8")
    assert "Iniciar Logger" in leeme
    assert "aistudio.google.com/apikey" in leeme
    assert "console.groq.com/keys" in leeme
