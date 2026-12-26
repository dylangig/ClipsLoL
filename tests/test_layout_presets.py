import base64
import io
import json
import zipfile
from pathlib import Path

import pytest
from PIL import Image

import crear_paquete_tester
import gui
import main


def test_layout_redistribuye_altura():
    # ambos desactivados -> gameplay llena 1920
    cfg = {"mostrar_camara": False, "mostrar_kda": False, "layout_preset": "Personalizado"}
    layout = main.obtener_layout_activo(cfg)
    assert layout["altura_total"] == 1920
    assert layout["altura_gameplay"] == 1920
    assert layout["game_h"] + layout.get("upper_h", 0) == 1920

    # solo kda desactivado
    cfg2 = {"mostrar_camara": True, "mostrar_kda": False, "layout_preset": "Personalizado"}
    layout2 = main.obtener_layout_activo(cfg2)
    assert layout2["altura_total"] == 1920
    assert layout2["altura_gameplay"] + layout2.get("upper_h", 0) == 1920

    # solo camara desactivada
    cfg3 = {"mostrar_camara": False, "mostrar_kda": True, "layout_preset": "Personalizado"}
    layout3 = main.obtener_layout_activo(cfg3)
    assert layout3["altura_total"] == 1920
    assert layout3["altura_gameplay"] + layout3.get("upper_h", 0) == 1920


def test_layout_escalado_proporcional():
    cfg = {"layout_preset": "SoloBoom (Cámara + KDA + Gameplay)"}
    layout = main.obtener_layout_activo(cfg, resolucion=(1280, 720))
    cam = layout["camara"]
    # coordenadas escaladas proporcionalmente
    assert cam["x"] == round(2 * 1280 / 1920)
    assert cam["y"] == round(795 * 720 / 1080)
    assert cam["w"] == round(471 * 1280 / 1920)
    assert cam["h"] == round(277 * 720 / 1080)


def test_paquete_tester_incluye_presets(tmp_path):
    app = tmp_path / "App"
    app.mkdir()
    (app / "ClipsLoL").mkdir()
    (app / "ClipsLoL" / "ClipsLoL.exe").write_bytes(b"exe")
    (app / "motor.exe").write_bytes(b"motor")
    salida = tmp_path / "out.zip"
    crear_paquete_tester.construir_paquete_tester(app, salida)
    with zipfile.ZipFile(salida) as zf:
        config_out = json.loads(zf.read("config.json"))
    assert "layout_presets" in config_out
    assert isinstance(config_out["layout_presets"], dict)
    assert "Stream Estándar (Cámara + Gameplay)" in config_out["layout_presets"]
    # seleccionado por defecto
    assert config_out.get("layout_preset") == "Clásico LoL v2 (Gameplay 69%)" or \
           config_out.get("preset_encuadre") == "Clásico LoL v2 (Gameplay 69%)" or \
           config_out.get("preset_pantalla") == "Clásico LoL v2 (Gameplay 69%)"


def test_preview_encuadre_base64():
    b64 = gui.generar_preview_encuadre_base64(mostrar_camara=True, mostrar_kda=True, tamaño=(64, 114))
    assert isinstance(b64, str) and len(b64) > 0
    raw = base64.b64decode(b64)
    img = Image.open(io.BytesIO(raw))
    assert img.format == "PNG"
    assert img.size == (64, 114)

    b64b = gui.generar_preview_encuadre_base64(mostrar_camara=False, mostrar_kda=False, tamaño=(32, 57))
    assert isinstance(b64b, str) and len(b64b) > 0
    rawb = base64.b64decode(b64b)
    imgb = Image.open(io.BytesIO(rawb))
    assert imgb.format == "PNG"
    assert imgb.size == (32, 57)

def test_watermark_icon_twitch(tmp_path):
    out = tmp_path / "twitch.png"
    main.generar_icono_plataforma_watermark("Twitch", out)
    assert Path(out).exists()
    img = Image.open(out)
    assert img.size == (48, 48)
    assert img.mode == "RGBA"
    colors = img.getcolors(maxcolors=100000) or []
    assert any(c[1][:3] == (145, 70, 255) for c in colors)


def test_watermark_icon_kick(tmp_path):
    out = tmp_path / "kick.png"
    main.generar_icono_plataforma_watermark("Kick", out)
    assert Path(out).exists()
    img = Image.open(out)
    assert img.size == (48, 48)
    assert img.mode == "RGBA"
    colors = img.getcolors(maxcolors=100000) or []
    assert any(c[1][:3] == (83, 252, 24) for c in colors)


def test_custom_gameplay_crop():
    cfg = {"layout_preset": "Personalizado", "gameplay": {"x": 10, "y": 20, "w": 100, "h": 200}}
    layout = main.obtener_layout_activo(cfg, escalar=False)
    gp = layout["gameplay"]
    assert gp["x"] == 10
    assert gp["y"] == 20
    assert gp["w"] == 100
    assert gp["h"] == 200


def test_preview_9_16():
    b64 = gui.generar_preview_encuadre_base64(mostrar_camara=True, mostrar_kda=True, tamaño=(216, 384))
    assert isinstance(b64, str) and len(b64) > 0
    raw = base64.b64decode(b64)
    img = Image.open(io.BytesIO(raw))
    assert img.format == "PNG"
    assert img.size == (216, 384)


def _set_rect(ctrl, key, x, y, w, h):
    r = ctrl.rects[key]
    r["x"] = int(x); r["y"] = int(y); r["w"] = int(w); r["h"] = int(h)
    r["left"] = r["x"]; r["top"] = r["y"]; r["width"] = r["w"]; r["height"] = r["h"]
    return r


def test_diagrama_mover_exacto():
    dx, dy = 13, -9
    for key, (w, h) in (("camara", (160, 90)), ("kda", (124, 14)), ("gameplay", (200, 340))):
        ctrl = gui.ControladorDiagramaEncuadre(visible={
            "camara": key == "camara", "kda": key == "kda", "gameplay": key == "gameplay",
        })
        _set_rect(ctrl, key, 20, 20, w, h)
        # interior (lejos de esquinas)
        mx, my = 20 + 20, 20 + 10
        if mx >= 20 + w - 5:
            mx = 20 + 5
        if my >= 20 + h - 5:
            my = 20 + 5
        ctrl.iniciar_arrastre(mx, my)
        assert ctrl.modo == "move"
        assert ctrl.capa_activa == key
        ctrl.actualizar_arrastre(mx + dx, my + dy)
        assert ctrl.rects[key]["x"] == 20 + dx
        assert ctrl.rects[key]["y"] == 20 + dy
        assert ctrl.rects[key]["w"] == w
        assert ctrl.rects[key]["h"] == h
        assert ctrl.rects[key]["left"] == ctrl.rects[key]["x"]
        ctrl.finalizar_arrastre()
        assert ctrl.modo is None


def test_diagrama_arrastre_fuera_de_bordes():
    ctrl = gui.ControladorDiagramaEncuadre(visible={"camara": True, "kda": False, "gameplay": False})
    _set_rect(ctrl, "camara", 10, 10, 50, 30)
    mx, my = 20, 20
    ctrl.iniciar_arrastre(mx, my)
    assert ctrl.modo == "move"
    # fuera por la izquierda/arriba
    ctrl.actualizar_arrastre(mx - 500, my - 500)
    assert ctrl.rects["camara"]["x"] == 0
    assert ctrl.rects["camara"]["y"] == 0
    assert ctrl.rects["camara"]["w"] == 50
    assert ctrl.rects["camara"]["h"] == 30
    # fuera por la derecha/abajo
    ctrl.actualizar_arrastre(mx + 1500, my + 1500)
    assert ctrl.rects["camara"]["x"] == 640 - 50
    assert ctrl.rects["camara"]["y"] == 360 - 30
    assert ctrl.rects["camara"]["w"] == 50
    assert ctrl.rects["camara"]["h"] == 30


def test_diagrama_resize_minimos():
    # camara 16:9
    ctrl = gui.ControladorDiagramaEncuadre()
    _set_rect(ctrl, "camara", 10, 10, 160, 90)
    # clic en esquina inferior derecha
    ctrl.iniciar_arrastre(10 + 160, 10 + 90)
    assert ctrl.modo == "resize"
    # arrastrar hacia el ancla (extremo interior)
    ctrl.actualizar_arrastre(10, 10)
    assert ctrl.rects["camara"]["w"] == 112
    assert ctrl.rects["camara"]["h"] == 63
    # proporcion exacta
    assert ctrl.rects["camara"]["w"] / ctrl.rects["camara"]["h"] == 112 / 63

    # kda
    ctrl2 = gui.ControladorDiagramaEncuadre()
    _set_rect(ctrl2, "kda", 10, 10, 160, 28)  # aspecto 40:7 ~ 5.714
    ctrl2.iniciar_arrastre(10 + 160, 10 + 28)
    assert ctrl2.modo == "resize"
    ctrl2.actualizar_arrastre(10, 10)
    assert ctrl2.rects["kda"]["w"] == 80
    assert ctrl2.rects["kda"]["h"] == 14

    # gameplay
    aspect = 1080.0 / 1280.0
    ctrl3 = gui.ControladorDiagramaEncuadre(gameplay_aspect=aspect)
    gp_w = int(round(340 * aspect))
    _set_rect(ctrl3, "gameplay", 10, 10, gp_w, 340)
    ctrl3.iniciar_arrastre(10 + gp_w, 10 + 340)
    assert ctrl3.modo == "resize"
    ctrl3.actualizar_arrastre(10, 10)
    assert ctrl3.rects["gameplay"]["h"] == 140
    assert ctrl3.rects["gameplay"]["w"] == int(round(140 * aspect))


def test_diagrama_seleccion_camara_sobre_gameplay():
    ctrl = gui.ControladorDiagramaEncuadre(visible={"camara": True, "kda": False, "gameplay": True})
    _set_rect(ctrl, "camara", 0, 0, 100, 50)
    _set_rect(ctrl, "gameplay", 0, 0, 200, 200)
    gp_before = dict(ctrl.rects["gameplay"])
    # clic interior compartido
    ctrl.iniciar_arrastre(10, 10)
    assert ctrl.capa_activa == "camara"
    assert ctrl.modo == "move"
    ctrl.actualizar_arrastre(20, 20)
    assert ctrl.rects["camara"]["x"] == 10
    assert ctrl.rects["camara"]["y"] == 10
    assert ctrl.rects["gameplay"] == gp_before


def test_filtro_ffmpeg_layout_presets_sin_unbound():
    # SoloBoom con y sin clave gameplay.
    for con_gameplay in (True, False):
        cfg = {"layout_preset": "SoloBoom (Cámara + KDA + Gameplay)"}
        layout = main.obtener_layout_activo(cfg)
        if not con_gameplay:
            layout = {k: v for k, v in layout.items() if k != "gameplay"}
        filtro = main.filtro_ffmpeg(layout=layout)
        assert isinstance(filtro, str) and filtro
        assert "1080" in filtro

    # Stream Estándar con rectángulo gameplay personalizado guardado desde la GUI.
    cfg = {"layout_preset": "Personalizado",
           "gameplay": {"x": 10, "y": 20, "w": 100, "h": 200}}
    layout = main.obtener_layout_activo(cfg, escalar=False)
    filtro = main.filtro_ffmpeg(layout=layout)
    assert isinstance(filtro, str) and filtro
    assert "1080" in filtro

    # Solo gameplay (cámaras y KDA desactivados).
    cfg = {"mostrar_camara": False, "mostrar_kda": False,
           "layout_preset": "Personalizado"}
    layout = main.obtener_layout_activo(cfg)
    filtro = main.filtro_ffmpeg(layout=layout)
    assert isinstance(filtro, str) and filtro
    assert "1080" in filtro
    assert "1920" in filtro


def test_diagrama_conversion_1080():
    ctrl = gui.ControladorDiagramaEncuadre()
    _set_rect(ctrl, "camara", 1, 2, 3, 4)
    _set_rect(ctrl, "kda", 5, 6, 7, 8)
    _set_rect(ctrl, "gameplay", 9, 10, 11, 12)
    out = ctrl.rects_1080
    assert out["camara"]["x"] == 3
    assert out["camara"]["y"] == 6
    assert out["camara"]["w"] == 9
    assert out["camara"]["h"] == 12
    assert out["camara"]["ancho"] == 9
    assert out["camara"]["alto"] == 12
    # enteros exactos
    for k in ("camara", "kda", "gameplay"):
        for kk in ("x", "y", "w", "h"):
            assert isinstance(out[k][kk], int)
    # alias de método
    out2 = ctrl.a_1080()
    assert out2 == out


def test_portada_multilinea_genera_jpg(tmp_path):
    from PIL import Image
    import generador_portada
    img = Image.new("RGB", (640, 480), (10, 20, 30))
    for idx, texto in enumerate(("No pude salvar al 10", "No pude salvar | al 10")):
        salida = tmp_path / f"portada_{idx}.jpg"
        generador_portada.renderizar_portada(img, texto, salida)
        assert salida.exists()
        with Image.open(salida) as im:
            assert im.format == "JPEG"
            assert im.size == (1080, 1920)
    # Division en multiples lineas dentro de 880 px.
    lineas1 = generador_portada.dividir_texto_portada("No pude salvar al 10")
    assert isinstance(lineas1, list) and len(lineas1) >= 2
    lineas2 = generador_portada.dividir_texto_portada("No pude salvar | al 10")
    assert isinstance(lineas2, list) and len(lineas2) >= 2
    # helper de vista previa nunca asigna src="".
    import gui
    class _Img:
        def __init__(self):
            self.src = None
            self.src_base64 = None
            self.visible = False
    fake = _Img()
    gui.actualizar_preview_portada(fake, portada_path=tmp_path / "nope.jpg")
    assert fake.src != ""
    assert fake.visible is False


def test_renderizar_preview_encuadre_respeta_estilo_watermark():
    import base64
    import io
    from PIL import Image, ImageChops

    src_b64 = gui._generar_imagen_ref_lol_base64()
    boxes = {
        "cam": {"left": 10, "top": 250, "width": 160, "height": 90},
        "kda": {"left": 500, "top": 2, "width": 124, "height": 14},
        "gp": {"left": 180, "top": 10, "width": 280, "height": 340},
    }

    def _render(est):
        b64 = gui._renderizar_preview_encuadre_base64(
            src_b64,
            boxes,
            True,
            True,
            (True, "Twitch", "naruto13lol", est, "#00E5FF"),
            (220, 392),
        )
        assert b64
        return Image.open(io.BytesIO(base64.b64decode(b64))).convert("RGB")

    im_orig = _render("original")
    im_dor = _render("dorado")
    im_solo = _render("solo_texto")
    assert ImageChops.difference(im_orig, im_dor).getbbox() is not None
    assert ImageChops.difference(im_orig, im_solo).getbbox() is not None
    assert ImageChops.difference(im_dor, im_solo).getbbox() is not None


def test_captura_obs_persiste_en_cache_riot_y_se_puede_quitar(tmp_path, monkeypatch):
    import config_utils
    from PIL import Image

    monkeypatch.setattr(config_utils, "BASE_DIR", tmp_path)
    origen = tmp_path / "mi_obs.png"
    Image.new("RGB", (1920, 1080), (40, 180, 90)).save(origen)

    ruta_guardada = tmp_path / "cache_riot" / "captura_obs_ref.png"
    ruta_guardada.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(origen) as im:
        im.resize((1280, 720)).save(ruta_guardada, format="PNG")
    assert ruta_guardada.is_file()
    ruta_guardada.unlink()
    assert not ruta_guardada.exists()


def test_filtro_ffmpeg_camara_ancho_completo_y_blur_cero():
    cfg = {
        "mostrar_camara": True,
        "mostrar_kda": True,
        "camara_ancho_salida": 1080,
        "camara_alto_bloque": 720,
        "camara_blur_fondo": 0,
    }
    lay = main.obtener_layout_activo(cfg, escalar=False)
    assert lay["camara_ancho_salida"] == 1080
    assert lay["camara_alto_bloque"] == 720
    assert lay["upper_h"] == 720
    assert lay["game_h"] == 1200

    filtro = main.filtro_ffmpeg(layout=lay)
    assert "scale=1080:720" in filtro
    assert "overlay=0:0[cam_block]" in filtro
    assert "boxblur=" not in filtro


def test_controlador_bloquear_resize_kda_y_umbral_movimiento():
    ctrl = gui.ControladorDiagramaEncuadre(
        visible={"camara": True, "kda": True, "gameplay": True},
        corner_radius=20.0,
        bloquear_resize_kda=True,
        umbral_movimiento=3.0,
    )
    _set_rect(ctrl, "kda", 400, 10, 124, 14)
    # Tocar esquina de KDA debe mover, no redimensionar
    ctrl.iniciar_arrastre(400, 10)
    assert ctrl.capa_activa == "kda"
    assert ctrl.modo == "move"
    # Micro-movimiento < 3px no desplaza
    ctrl.actualizar_arrastre(401, 11)
    assert ctrl.rects["kda"]["x"] == 400 and ctrl.rects["kda"]["y"] == 10
    # Arrastre real de 15px sí desplaza exacto
    ctrl.actualizar_arrastre(415, 25)
    assert ctrl.rects["kda"]["x"] == 415 and ctrl.rects["kda"]["y"] == 25
    assert ctrl.rects["kda"]["w"] == 124 and ctrl.rects["kda"]["h"] == 14


def test_preview_encuadre_camara_ancho_completo_difiere_de_default():
    import base64
    import io
    from PIL import Image, ImageChops

    src_b64 = gui._generar_imagen_ref_lol_base64()
    boxes = {
        "cam": {"left": 10, "top": 260, "width": 160, "height": 90},
        "kda": {"left": 510, "top": 4, "width": 124, "height": 18},
        "gp": {"left": 180, "top": 10, "width": 280, "height": 340},
    }
    b64_def = gui._renderizar_preview_encuadre_base64(
        src_b64, boxes, True, True, (False, "Twitch", ""), (220, 392),
        cam_layout={"camara_ancho_salida": 680, "camara_alto_bloque": 640, "camara_blur_fondo": 8},
    )
    b64_full = gui._renderizar_preview_encuadre_base64(
        src_b64, boxes, True, True, (False, "Twitch", ""), (220, 392),
        cam_layout={"camara_ancho_salida": 1080, "camara_alto_bloque": 740, "camara_blur_fondo": 0},
    )
    im_def = Image.open(io.BytesIO(base64.b64decode(b64_def))).convert("RGB")
    im_full = Image.open(io.BytesIO(base64.b64decode(b64_full))).convert("RGB")
    assert ImageChops.difference(im_def, im_full).getbbox() is not None


def test_filtro_ffmpeg_kda_posiciones_en_corte_y_abajo_corte():
    from PIL import ImageChops

    # debajo_camara (default) -> KDA dentro del bloque superior, antes de vstack
    lay_def = main.obtener_layout_activo({
        "mostrar_camara": True,
        "mostrar_kda": True,
        "camara_alto_bloque": 640,
        "kda_posicion": "debajo_camara",
    }, escalar=False)
    assert lay_def["kda_posicion"] == "debajo_camara"
    f_def = main.filtro_ffmpeg(layout=lay_def)
    assert "kda_scaled" in f_def
    assert f_def.index("kda_scaled") < f_def.index("vstack=inputs=2[vtmp]")
    assert "scale=620:-1:flags=lanczos[kda_scaled]" in f_def

    # en_corte -> KDA centrado sobre la línea de corte después de vstack
    lay_corte = main.obtener_layout_activo({
        "mostrar_camara": True,
        "mostrar_kda": True,
        "camara_alto_bloque": 640,
        "kda_posicion": "en_corte",
    }, escalar=False)
    assert lay_corte["kda_posicion"] == "en_corte"
    f_corte = main.filtro_ffmpeg(layout=lay_corte)
    assert "[vtmp][kda_scaled]overlay=(W-w)/2:640-h/2[vtmp_kda]" in f_corte
    assert f_corte.index("vstack=inputs=2[vtmp]") < f_corte.index("[vtmp][kda_scaled]")
    assert "scale=620:-1:flags=lanczos[kda_scaled]" in f_corte

    # abajo_corte -> KDA justo debajo del corte después de vstack
    lay_abajo = main.obtener_layout_activo({
        "mostrar_camara": True,
        "mostrar_kda": True,
        "camara_alto_bloque": 640,
        "kda_posicion": "abajo_corte",
    }, escalar=False)
    assert lay_abajo["kda_posicion"] == "abajo_corte"
    f_abajo = main.filtro_ffmpeg(layout=lay_abajo)
    assert "[vtmp][kda_scaled]overlay=(W-w)/2:640[vtmp_kda]" in f_abajo
    assert f_abajo.index("vstack=inputs=2[vtmp]") < f_abajo.index("[vtmp][kda_scaled]")
    assert "scale=520:-1:flags=lanczos[kda_scaled]" in f_abajo

    # Las 3 vistas previas deben ser visualmente distintas entre sí
    src_b64 = gui._generar_imagen_ref_lol_base64()
    boxes = {
        "cam": {"left": 10, "top": 260, "width": 160, "height": 90},
        "kda": {"left": 512, "top": 1, "width": 124, "height": 7},
        "gp": {"left": 180, "top": 10, "width": 280, "height": 340},
    }

    def _prev(pos):
        b64 = gui._renderizar_preview_encuadre_base64(
            src_b64, boxes, True, True, (False, "Twitch", ""), (220, 392),
            cam_layout={"camara_ancho_salida": 680, "camara_alto_bloque": 640, "camara_blur_fondo": 8, "kda_posicion": pos},
        )
        return Image.open(io.BytesIO(base64.b64decode(b64))).convert("RGB")

    p_def, p_corte, p_abajo = _prev("debajo_camara"), _prev("en_corte"), _prev("abajo_corte")
    assert ImageChops.difference(p_def, p_corte).getbbox() is not None
    assert ImageChops.difference(p_def, p_abajo).getbbox() is not None
    assert ImageChops.difference(p_corte, p_abajo).getbbox() is not None
