"""Tests unitarios para el Módulo 1: fuentes OFL, escala, estilos de texto (incl. sin fondo) y vista previa."""

from __future__ import annotations

import base64
from pathlib import Path

from PIL import Image

import render_graficos
import subtitulos_ass


def test_cinco_fuentes_ofl_presentes_y_cargables():
    for fid in ("montserrat", "poppins", "anton", "bebas", "bangers"):
        ruta = render_graficos._resolver_ruta_fuente_texto(fid)
        assert ruta is not None and Path(ruta).is_file(), f"Falta fuente {fid}"
        fnt = render_graficos._cargar_fuente_overlay(44, estilo_texto={"fuente": fid})
        assert fnt is not None


def test_normalizar_estilo_texto_clampa_escala_y_valores_invalidos():
    est = render_graficos.normalizar_estilo_texto({
        "fuente": "inexistente",
        "escala": 9.9,
        "estilo_tarjeta": "raro",
        "color_acento": "rojo",
    })
    assert est["fuente"] == "sistema"
    assert est["escala"] == 1.40
    assert est["estilo_tarjeta"] == "clasico"
    assert est["color_acento"] == "#C8AA6E"


def test_todos_los_estilos_tarjeta_renderizan_y_sin_fondo_no_dibuja_caja():
    img_clasico = render_graficos._crear_imagen_overlay_rgba(
        "Solokill limpia en top",
        estilo="gancho",
        estilo_texto={"fuente": "montserrat", "escala": 1.0, "estilo_tarjeta": "clasico"},
    )
    img_sin_fondo = render_graficos._crear_imagen_overlay_rgba(
        "Solokill limpia en top",
        estilo="gancho",
        estilo_texto={"fuente": "anton", "escala": 1.1, "estilo_tarjeta": "sin_fondo"},
    )
    img_shooter = render_graficos._crear_imagen_overlay_rgba(
        "Clutch 1v3",
        estilo="gancho",
        estilo_texto={"fuente": "bebas", "escala": 1.2, "estilo_tarjeta": "shooter_impacto", "color_acento": "#FF4655"},
    )
    img_blanco = render_graficos._crear_imagen_overlay_rgba(
        "Seguime para más",
        estilo="cta",
        estilo_texto={"fuente": "poppins", "escala": 0.9, "estilo_tarjeta": "blanco_clean"},
    )
    assert all(im is not None and im.size == (1080, 1920) for im in (img_clasico, img_sin_fondo, img_shooter, img_blanco))

    # Sin fondo debe tener muchos menos píxeles opacos que clásico (no tiene caja rellena detrás)
    px_clasico = sum(1 for a in img_clasico.getchannel("A").getdata() if a > 100)
    px_sin_fondo = sum(1 for a in img_sin_fondo.getchannel("A").getdata() if a > 100)
    assert px_sin_fondo > 500
    assert px_sin_fondo < px_clasico * 0.65


def test_burbuja_subtitulo_sin_fondo_con_avatar(tmp_path: Path):
    av = tmp_path / "av.png"
    Image.new("RGBA", (64, 64), (200, 50, 50, 255)).save(av, format="PNG")
    out_clasico = tmp_path / "b_clasico.png"
    out_sin_fondo = tmp_path / "b_sin_fondo.png"

    subtitulos_ass.renderizar_burbuja_subtitulo_png(
        "Mirá ese one tap",
        out_clasico,
        icono_path=av,
        estilo_texto={"fuente": "montserrat", "escala": 1.0, "estilo_tarjeta": "clasico"},
    )
    subtitulos_ass.renderizar_burbuja_subtitulo_png(
        "Mirá ese one tap",
        out_sin_fondo,
        icono_path=av,
        estilo_texto={"fuente": "bangers", "escala": 1.1, "estilo_tarjeta": "sin_fondo", "color_acento": "#FACC15"},
    )
    assert out_clasico.is_file() and out_sin_fondo.is_file()
    with Image.open(out_clasico) as ic, Image.open(out_sin_fondo) as isf:
        px_c = sum(1 for a in ic.getchannel("A").getdata() if a > 150)
        px_sf = sum(1 for a in isf.getchannel("A").getdata() if a > 150)
        assert px_sf > 1000
        assert px_sf < px_c * 0.75


def test_generar_preview_estilo_texto_base64_valido():
    b64 = render_graficos.generar_preview_estilo_texto_base64(
        {"fuente": "anton", "escala": 1.15, "estilo_tarjeta": "shooter_impacto", "color_acento": "#FF4655"},
        watermark_preview=("Twitch", "@MiCanal", "minimal_blanco"),
    )
    raw = base64.b64decode(b64)
    assert raw[:8] == b"\x89PNG\r\n\x1a\n"
    assert len(raw) > 5000


def test_variaciones_watermark_estilos_y_sin_fondo(tmp_path: Path):
    salidas: dict[str, Path] = {}
    for est in ("original", "sin_fondo", "minimal_blanco", "dorado", "color_acento", "solo_texto"):
        out = tmp_path / f"wm_{est}.png"
        res = render_graficos.generar_watermark_overlay_png(
            "Twitch",
            "@TesterPro",
            out,
            gameplay_y=590,
            log=False,
            estilo_watermark=est,
            color_acento="#22D3EE",
        )
        assert res is not None and out.is_file()
        salidas[est] = out

    with Image.open(salidas["original"]) as io_orig, Image.open(salidas["sin_fondo"]) as io_sf, Image.open(salidas["solo_texto"]) as io_txt:
        px_orig = sum(1 for a in io_orig.getchannel("A").get_flattened_data() if a > 100)
        px_sf = sum(1 for a in io_sf.getchannel("A").get_flattened_data() if a > 100)
        px_txt = sum(1 for a in io_txt.getchannel("A").get_flattened_data() if a > 100)
        assert px_sf > 500
        assert px_sf < px_orig * 0.70
        assert px_txt > 300
        assert px_txt < px_sf


def test_retencion_keyword_highlight_barra_progreso_y_micro_zoom(tmp_path: Path):
    # 1) Keyword highlight
    assert subtitulos_ass._es_keyword_hype("CLUTCH!") is True
    assert subtitulos_ass._es_keyword_hype("pentakill") is True
    assert subtitulos_ass._es_keyword_hype("mesa") is False

    out_kw = tmp_path / "kw.png"
    subtitulos_ass.renderizar_burbuja_subtitulo_png(
        "Mirá ese CLUTCH con ONE TAP",
        out_kw,
        estilo_texto={"fuente": "montserrat", "estilo_tarjeta": "clasico", "color_acento": "#FF4655", "resaltar_keywords": True},
    )
    assert out_kw.is_file()
    with Image.open(out_kw) as im_kw:
        # Debe haber píxeles rojos del color acento (#FF4655) pintados en el texto
        rojos = sum(1 for r, g, b, a in im_kw.get_flattened_data() if a > 200 and r > 220 and g < 100 and b < 110)
        assert rojos > 80

    # 2) Filtro barra de progreso y micro-zoom
    fb = render_graficos.construir_filtro_barra_progreso(18.5, "#FACC15")
    assert "drawbox=" in fb and "0xFACC15" in fb and "18.500" in fb

    fz = render_graficos.construir_filtro_micro_zoom(9.0, 18.5, factor=1.15)
    assert fz is not None and "between(t,8.65,9.85)" in fz and "1.15" in fz
    assert render_graficos.construir_filtro_micro_zoom(1.0, 2.0) is None

    # 3) Preview con barra de progreso activa
    b64_bar = render_graficos.generar_preview_estilo_texto_base64(
        {"fuente": "anton", "estilo_tarjeta": "sin_fondo", "color_acento": "#FACC15", "barra_progreso": True}
    )
    assert base64.b64decode(b64_bar)[:8] == b"\x89PNG\r\n\x1a\n"


def test_onboarding_condicion_y_construccion(monkeypatch):
    from ui import onboarding

    for k in ("GEMINI_API_KEY", "GROQ_API_KEY", "OPENAI_API_KEY", "MISTRAL_API_KEY"):
        monkeypatch.delenv(k, raising=False)

    assert onboarding.debe_mostrar_onboarding({}) is True
    assert onboarding.debe_mostrar_onboarding({"onboarding_completado": True}) is False
    assert onboarding.debe_mostrar_onboarding({"proveedores": {"groq": "gsk_123"}}) is False

    class _P:
        overlay = []
        def show_dialog(self, d): self.dlg = d
        def pop_dialog(self): pass
        def update(self): pass

    p = _P()
    cfg = {}
    dlg = onboarding.abrir_asistente_bienvenida(p, cfg, lambda _c: None)
    assert dlg is not None and getattr(p, "dlg", None) is dlg

    # Novedades tras actualizar: solo se muestra si cambia la versión
    assert onboarding.debe_mostrar_novedades({}, "4.6.1") is True
    assert onboarding.debe_mostrar_novedades({"ultima_version_vista": "4.6.0"}, "4.6.1") is True
    assert onboarding.debe_mostrar_novedades({"ultima_version_vista": "4.6.1"}, "4.6.1") is False
    dlg_nov = onboarding.abrir_dialogo_novedades(p, cfg, "4.6.1", lambda _c: None)
    assert dlg_nov is not None and getattr(p, "dlg", None) is dlg_nov




