import json
import pytest
import subprocess
from pathlib import Path

from PIL import Image

import config_utils
import gui
import main
import render_graficos


def _crear_video_sintetico_1080x1920(destino: Path, duracion_s: float = 6.0) -> Path:
    """Genera un MP4 real 1080x1920 con:
    - Franja superior (0..640): azul puro + rectángulo blanco fijo en (100,100)-(220,220)
      para verificar que la cámara nunca sufre zoom ni corrimiento.
    - Franja inferior (640..1920): verde con recuadro rojo centrado.
    - Pista de audio sine 440Hz.
    """
    ffmpeg_bin = str(config_utils.FFMPEG_PATH or "ffmpeg")
    fc = (
        f"color=c=0x0000FF:s=1080x640:d={duracion_s}:r=30,"
        f"drawbox=x=100:y=100:w=120:h=120:color=white:t=fill[top];"
        f"color=c=0x00AA00:s=1080x1280:d={duracion_s}:r=30,"
        f"drawbox=x=440:y=540:w=200:h=200:color=red:t=fill[gp];"
        f"[top][gp]vstack=inputs=2,format=yuv420p[v]"
    )
    cmd = [
        ffmpeg_bin, "-y",
        "-f", "lavfi", "-i", f"sine=frequency=440:duration={duracion_s}",
        "-filter_complex", fc,
        "-map", "[v]", "-map", "0:a",
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "23",
        "-c:a", "aac", "-b:a", "128k",
        "-loglevel", "error",
        str(destino),
    ]
    r = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=60,
        creationflags=config_utils.SUBPROCESS_CREATIONFLAGS,
    )
    assert r.returncode == 0, f"Error creando video sintético: {r.stderr}"
    return destino


def test_momentos_rel_guardar_metadatos_y_recortar_clip(monkeypatch, tmp_path):
    clip_dir = tmp_path / "Clip_01_Solo"
    clip_dir.mkdir()
    corte = {
        "inicio": 100.0,
        "fin": 125.0,
        "momentos": [95.0, 108.5, 114.25, 130.0],
        "score": 8.0,
        "champion": "Zaahen",
    }
    main.guardar_metadatos(clip_dir, "Solokill Zaahen", "Outplay en top", corte=corte)
    meta = json.loads((clip_dir / "metadata.json").read_text(encoding="utf-8"))
    # Solo los que caen en [0.0, 25.0]: 8.5 y 14.25
    assert meta["momentos_rel"] == [8.5, 14.25]

    # Si se vuelve a llamar guardar_metadatos sin 'momentos', conserva los existentes
    main.guardar_metadatos(clip_dir, "Solokill Zaahen v2", "Outplay", corte={"inicio": 100.0, "fin": 125.0})
    meta2 = json.loads((clip_dir / "metadata.json").read_text(encoding="utf-8"))
    assert meta2["momentos_rel"] == [8.5, 14.25]

    # Simular recortar_video_clip(inicio=5.0, fin=18.0) -> nueva_duracion=13.0
    video_path = clip_dir / "video.mp4"
    video_path.write_bytes(b"fake_video")
    meta2["duracion"] = 25.0
    (clip_dir / "metadata.json").write_text(json.dumps(meta2, indent=2), encoding="utf-8")

    monkeypatch.setattr(gui, "_obtener_duracion_video_edicion", lambda *a, **k: 25.0)
    def _fake_ffmpeg(cmd, **kw):
        Path(cmd[-1]).write_bytes(b"trimmed")
        class _R:
            returncode = 0
            stderr = ""
        return _R()
    monkeypatch.setattr(gui.subprocess, "run", _fake_ffmpeg)

    gui.recortar_video_clip(video_path, inicio_seg=5.0, fin_seg=18.0)
    meta_post = json.loads((clip_dir / "metadata.json").read_text(encoding="utf-8"))
    assert meta_post["duracion"] == 13.0
    # 8.5 - 5.0 = 3.5; 14.25 - 5.0 = 9.25 (ambos en [0.0, 13.0])
    assert meta_post["momentos_rel"] == [3.5, 9.25]


def test_construir_mapeo_tiempo_y_remapear_srt(tmp_path):
    # Setup 0..6.5 a 1.3x (dura 5.0s), normal 6.5..8.5 (2.0s), slowmo 8.5..8.9 a 0.5x (0.8s), normal 8.9..12.0 (3.1s)
    tramos = [(0.0, 6.5, 1.3), (8.5, 8.9, 0.5)]
    mapear = render_graficos.construir_mapeo_tiempo(12.0, tramos)

    assert mapear(0.0) == 0.0
    assert abs(mapear(6.5) - 5.0) < 1e-3
    assert abs(mapear(8.5) - 7.0) < 1e-3
    assert abs(mapear(8.9) - 7.8) < 1e-3
    assert abs(mapear(12.0) - 10.9) < 1e-3

    # Monotonía estricta
    muestras = [mapear(t * 0.5) for t in range(25)]
    assert all(muestras[i] < muestras[i + 1] for i in range(len(muestras) - 1))

    srt_orig = tmp_path / "orig.srt"
    srt_orig.write_text(
        "1\n00:00:00,000 --> 00:00:06,500\nArmando jugada\n\n"
        "2\n00:00:08,500 --> 00:00:08,900\n¡Impacto!\n",
        encoding="utf-8",
    )
    srt_dest = tmp_path / "dest.srt"
    render_graficos.remapear_srt(srt_orig, srt_dest, mapear)
    txt = srt_dest.read_text(encoding="utf-8")
    assert "00:00:00,000 --> 00:00:05,000" in txt
    assert "00:00:07,000 --> 00:00:07,800" in txt


def test_nomenclatura_incremental_vN_y_prioridad_orig(tmp_path):
    base = tmp_path / "Clip_01_Test"
    base.mkdir()
    v2 = render_graficos._siguiente_carpeta_version(base)
    assert v2.name == "Clip_01_Test_v2"
    v2.mkdir()
    v3 = render_graficos._siguiente_carpeta_version(base)
    assert v3.name == "Clip_01_Test_v3"
    # Partiendo desde _v2 NO debe generar _v2_v2 sino _v3
    v3_desde_v2 = render_graficos._siguiente_carpeta_version(v2)
    assert v3_desde_v2.name == "Clip_01_Test_v3"


@pytest.mark.slow
def test_edicion_no_destructiva_y_preview_ffmpeg_real(tmp_path):
    clip_dir = tmp_path / "Clip_01_Sintetico"
    clip_dir.mkdir()
    # video.mp4 "sucio" y video.orig.mp4 "limpio" -> debe leer prioritariamente video.orig.mp4
    _crear_video_sintetico_1080x1920(clip_dir / "video.orig.mp4", duracion_s=6.0)
    (clip_dir / "video.mp4").write_bytes(b"NO_DEBE_LEERSE_SI_EXISTE_ORIG")
    bytes_orig_antes = (clip_dir / "video.orig.mp4").stat().st_size

    (clip_dir / "metadata.txt").write_text("TÍTULO:\nTest\n", encoding="utf-8")
    (clip_dir / "metadata.json").write_text(
        json.dumps({"titulo": "Test", "momentos_rel": [2.5]}, indent=2),
        encoding="utf-8",
    )
    (clip_dir / "subtitulos.srt").write_text(
        "1\n00:00:01,000 --> 00:00:03,000\nMira esta jugada\n",
        encoding="utf-8",
    )

    cfg = {"layout_preset": "Clásico LoL v2 (Gameplay 69%)"}
    # 1) Versión editada con zoom + pulso (sin overlays para verificar franja superior pura)
    v2_dir = render_graficos.generar_version_editada_clip(
        clip_dir,
        puntos_zoom=[2.5],
        intensidad="fuerte",
        foco=(0.5, 0.5),
        pulso_impacto=True,
        aplicar_overlays=False,
        config=cfg,
    )
    assert v2_dir.name == "Clip_01_Sintetico_v2"
    v2_video = v2_dir / "video.mp4"
    assert v2_video.is_file() and v2_video.stat().st_size > 0
    # Carpeta original preservada intacta
    assert (clip_dir / "video.orig.mp4").stat().st_size == bytes_orig_antes
    assert (clip_dir / "video.mp4").read_bytes() == b"NO_DEBE_LEERSE_SI_EXISTE_ORIG"

    # Resolución 1080x1920
    res = render_graficos._resolucion_video(v2_video)
    assert res == (1080, 1920)

    # Extraer frame en el pico del zoom (t=2.5s) y verificar que la franja superior NO sufrió zoom/corrimiento
    frame_png = tmp_path / "frame_pico.png"
    subprocess.run(
        [
            str(config_utils.FFMPEG_PATH or "ffmpeg"), "-y",
            "-ss", "2.5", "-i", str(v2_video),
            "-frames:v", "1", "-loglevel", "error", str(frame_png),
        ],
        check=True,
        creationflags=config_utils.SUBPROCESS_CREATIONFLAGS,
    )
    with Image.open(frame_png) as im:
        im_rgb = im.convert("RGB")
        # Pixel dentro del recuadro blanco fijo (150, 150) debe seguir blanco
        r_w, g_w, b_w = im_rgb.getpixel((150, 150))
        assert r_w > 220 and g_w > 220 and b_w > 220, f"Recuadro blanco se movió: {(r_w, g_w, b_w)}"
        # Pixel azul justo fuera del recuadro blanco (80, 150) debe seguir azul
        r_b, g_b, b_b = im_rgb.getpixel((80, 150))
        assert b_b > 200 and r_b < 50 and g_b < 50, f"Fondo azul superior alterado: {(r_b, g_b, b_b)}"

    meta_v2 = json.loads((v2_dir / "metadata.json").read_text(encoding="utf-8"))
    assert meta_v2["version_editada"] is True
    assert meta_v2["clip_origen"] == "Clip_01_Sintetico"
    assert meta_v2["edicion_receta"]["foco"] == [0.5, 0.5]
    assert meta_v2["edicion_receta"]["pulso_impacto"] is True
    assert (v2_dir / "metadata.txt").is_file()
    assert (v2_dir / "subtitulos.srt").is_file()

    # 2) Preview rápido (540x960) invocando con config=None (cubre _cargar_config_seguro)
    prev = render_graficos.generar_preview_edicion_clip(
        clip_dir,
        puntos_zoom=[2.5],
        intensidad="medio",
        foco="centro",
        pulso_impacto=True,
        config=None,
    )
    assert prev.is_file() and prev.stat().st_size > 0
    assert render_graficos._resolucion_video(prev) == (540, 960)

    # 3) Versión con acelerar_setup + slowmo_impacto y config=None (verifica trim/atempo/concat + _cargar_config_seguro)
    v3_dir = render_graficos.generar_version_editada_clip(
        clip_dir,
        puntos_zoom=[4.8],
        intensidad="suave",
        foco="centro",
        slowmo_impacto=True,
        acelerar_setup=True,
        aplicar_overlays=False,
        config=None,
    )
    assert v3_dir.name == "Clip_01_Sintetico_v3"
    assert (v3_dir / "video.mp4").is_file() and (v3_dir / "video.mp4").stat().st_size > 0
    assert render_graficos._resolucion_video(v3_dir / "video.mp4") == (1080, 1920)


@pytest.mark.slow
def test_margen_superior_gameplay_suavizado_multipunto_y_overlays(tmp_path):
    # 1) Verificar que el filtro respeta el margen superior de resguardo (fy reducido respecto al pedido)
    fc, _, _ = render_graficos._construir_filtro_edicion_clip(
        duracion=12.0,
        puntos_zoom_eff=[(3.0, 0.2, 0.5), (4.2, 0.8, 1.0)],
        gameplay_y=640,
        factor_zoom=1.4,
        mantener_s=1.0,
        fx=0.5,
        fy=0.5,
        pulso_impacto=False,
        tiene_audio=False,
    )
    # Con fy=0.5 y margen_sup=round(1280*0.08)=102px -> fy_eff=0.4203; segundo punto fy=1.0 -> clipeado a 0.78 (delta +0.3597)
    assert "0.4203+0.3597*clip(" in fc
    assert "0.2000+0.6000*clip(" in fc  # fx transiciona suavemente de 0.2 a 0.8
    # Timing ágil: entrada 0.22s, salida 0.35s
    assert "/0.220\\,0\\,1)" in fc
    assert "/0.350\\,0\\,1)" in fc

    # 2) Resolución segura de inyectar_overlays_clip sin NameError
    fn_ov = render_graficos._resolver_inyectar_overlays_clip()
    assert callable(fn_ov)
    assert fn_ov is main.inyectar_overlays_clip

    # 3) Prueba real con FFmpeg aplicando overlays (gancho_overlay en metadata.json) y múltiples puntos cercanos
    clip_dir = tmp_path / "Clip_02_Overlays"
    clip_dir.mkdir()
    _crear_video_sintetico_1080x1920(clip_dir / "video.mp4", duracion_s=5.0)
    (clip_dir / "metadata.json").write_text(
        json.dumps({
            "titulo": "Doble kill",
            "momentos_rel": [2.0, 3.0],
            "gancho_overlay": "No respeto el dano",
        }, indent=2),
        encoding="utf-8",
    )
    v2_dir = render_graficos.generar_version_editada_clip(
        clip_dir,
        puntos_zoom=[2.0, 3.0],
        intensidad="medio",
        foco=(0.5, 0.6),
        pulso_impacto=True,
        aplicar_overlays=True,
        config={"layout_preset": "Clásico LoL v2 (Gameplay 69%)"},
    )
    assert (v2_dir / "video.mp4").is_file() and (v2_dir / "video.mp4").stat().st_size > 0
    assert (v2_dir / "video.orig.mp4").is_file()
    assert render_graficos._resolucion_video(v2_dir / "video.mp4") == (1080, 1920)


def test_presets_edicion_independientes_sin_tocar_config(tmp_path):
    cfg_path = tmp_path / "config.json"
    cfg_orig = json.dumps({"score_minimo": 6.2}, indent=2)
    cfg_path.write_text(cfg_orig, encoding="utf-8")

    # Sin archivo -> devuelve los 3 presets por defecto
    defaults = render_graficos.cargar_presets_edicion(tmp_path)
    assert "Zoom clásico (limpio)" in defaults
    assert "Impacto TikTok" in defaults
    assert "Ritmo rápido" in defaults
    assert defaults["Impacto TikTok"]["pulso_impacto"] is True
    assert defaults["Impacto TikTok"]["slowmo_impacto"] is True
    assert defaults["Ritmo rápido"]["acelerar_setup"] is True

    # Guardar preset propio escribe solo presets_edicion.json y no toca config.json
    render_graficos.guardar_preset_edicion(
        "Mi preset top",
        {"intensidad": "fuerte", "pulso_impacto": True, "slowmo_impacto": True, "acelerar_setup": True},
        base_dir=tmp_path,
    )
    assert (tmp_path / "presets_edicion.json").is_file()
    recargados = render_graficos.cargar_presets_edicion(tmp_path)
    assert recargados["Mi preset top"]["intensidad"] == "fuerte"
    assert recargados["Mi preset top"]["slowmo_impacto"] is True
    assert cfg_path.read_text(encoding="utf-8") == cfg_orig


def test_quedarse_con_version_mueve_hermanas_a_descartados(tmp_path):
    vod = tmp_path / "VOD_01"
    c1 = vod / "Clip_01_Solo"
    c1_v2 = vod / "Clip_01_Solo_v2"
    c1_v3 = vod / "Clip_01_Solo_v3"
    c2 = vod / "Clip_02_Otro"
    for d in (c1, c1_v2, c1_v3, c2):
        d.mkdir(parents=True)
        (d / "video.mp4").write_bytes(b"mp4")
    (c1_v2 / "metadata.json").write_text(
        json.dumps({"version_editada": True, "clip_origen": "Clip_01_Solo"}), encoding="utf-8"
    )
    (c1_v3 / "metadata.json").write_text(
        json.dumps({"version_editada": True, "clip_origen": "Clip_01_Solo"}), encoding="utf-8"
    )

    variantes = render_graficos.listar_variantes_familia_clip(c1_v2)
    assert [v.name for v in variantes] == ["Clip_01_Solo", "Clip_01_Solo_v2", "Clip_01_Solo_v3"]

    movidas = render_graficos.quedarse_con_version_clip(c1_v2)
    assert len(movidas) == 2
    assert c1_v2.is_dir() and c2.is_dir()
    assert not c1.exists() and not c1_v3.exists()
    assert (vod / "_descartados" / "Clip_01_Solo").is_dir()
    assert (vod / "_descartados" / "Clip_01_Solo_v3").is_dir()


@pytest.mark.slow
def test_publicador_deduplica_versiones_vN_y_evita_reencolar_hermanas(tmp_path):
    import shutil
    import publicador

    listos = tmp_path / "Clips_Listos" / "VOD_01"
    cola = tmp_path / "Clips_Para_Publicar"
    pub_dir = tmp_path / "Clips_Publicados"
    cola.mkdir(parents=True)
    pub_dir.mkdir(parents=True)

    c_orig = listos / "Clip_01_Solo"
    c_v2 = listos / "Clip_01_Solo_v2"
    for d, meta in (
        (c_orig, {"titulo": "Solo", "score": 9.0}),
        (c_v2, {"titulo": "Solo", "score": 8.5, "version_editada": True, "clip_origen": "Clip_01_Solo"}),
    ):
        d.mkdir(parents=True)
        (d / "video.mp4").write_bytes(b"mp4")
        (d / "metadata.json").write_text(json.dumps(meta), encoding="utf-8")

    cfg = {"auto_rellenar_cola": True, "puntaje_minimo_auto": 0}
    # 1) Ante original + _v2, debe elegir solo _v2 (salteando el original aunque tenga mayor score)
    movido = publicador.auto_rellenar_cola_desde_listos(tmp_path, cfg)
    assert movido is not None
    assert Path(movido).name == "Clip_01_Solo_v2"
    assert c_orig.exists()  # original quedó en Clips_Listos

    # 2) Simulamos que _v2 se publicó (se mueve a Clips_Publicados) y la cola queda vacía:
    #    su hermana original Clip_01_Solo NO debe auto-encolarse después.
    shutil.move(str(movido), str(pub_dir / Path(movido).name))
    movido2 = publicador.auto_rellenar_cola_desde_listos(tmp_path, cfg)
    assert movido2 is None


def test_selector_foco_calculo_y_propagacion_a_edicion(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from unittest.mock import MagicMock
    import flet as ft
    from ui import galeria

    # 1) Normalización y clamping desde ft.Offset, dict y atributos sueltos
    ev_off = SimpleNamespace(local_position=ft.Offset(40.5, 216.0))
    assert galeria.calcular_foco_desde_evento(ev_off, 162, 288) == (0.25, 0.75)

    ev_dict = SimpleNamespace(local_position={"x": 162.0, "y": 0.0})
    assert galeria.calcular_foco_desde_evento(ev_dict, 162, 288) == (1.0, 0.0)

    ev_clamp = SimpleNamespace(local_x=-20.0, local_y=500.0)
    assert galeria.calcular_foco_desde_evento(ev_clamp, 162, 288) == (0.0, 1.0)

    # 2) Integración en la vista: clic actualiza estado/label/marcador y propaga (fx, fy) a preview y _vN
    clip_dir = tmp_path / "Clips_Listos" / "VOD_1" / "Clip_01"
    clip_dir.mkdir(parents=True)
    (clip_dir / "video.mp4").write_bytes(b"mp4")

    page = MagicMock()
    page.update = lambda *a, **k: None
    page.overlay = []
    ctx = {
        "page": page,
        "config": {},
        "log_fn": lambda *a, **k: None,
        "dispatch_ui_fn": lambda fn: fn(),
        "TIENE_VIDEO": False,
        "SIN_VENTANA": 0,
        "escanear_clips": lambda: [],
        "clips_dir_fn": lambda: tmp_path / "Clips_Listos",
        "cola_dir_fn": lambda: tmp_path / "Clips_Para_Publicar",
        "registro_path_fn": lambda: tmp_path / "publicaciones.json",
        "abrir_en_explorador": lambda *a, **k: None,
        "ubicar_binario_edicion": lambda n: n,
        "obtener_duracion_video_edicion": lambda *a, **k: 20.0,
        "recortar_video_clip": lambda *a, **k: None,
        "enviar_clip_a_cola_fn": lambda *a, **k: None,
        "mtime_fn": lambda *a, **k: 0.0,
        "leer_json_dict": lambda *a, **k: {},
        "leer_titulo_metadata_txt": lambda *a, **k: "",
        "extraer_campeon_clip_galeria": lambda *a, **k: "Jax",
        "formatear_clip_legible": lambda *a, **k: (1, "#01", "Clip"),
    }
    vista = galeria.construir_vista_galeria(ctx)
    vista["clip_actual"]["carpeta"] = clip_dir
    ed = vista["edicion_rapida"]

    # Simular clic en (28.5, 151.5) sobre el selector 114x202 -> (0.25, 0.75)
    ed["on_tap_foco"](SimpleNamespace(local_position=ft.Offset(28.5, 151.5)))
    assert ed["foco_state"]["fx"] == 0.25
    assert ed["foco_state"]["fy"] == 0.75
    assert ed["foco_lbl"].value == "Foco: (0.25, 0.75)"
    assert abs(ed["foco_marker"].left - (28.5 - 11)) < 1e-3
    assert abs(ed["foco_marker"].top - (151.5 - 11)) < 1e-3

    recibidos = {}
    class _SyncThread:
        def __init__(self, target=None, daemon=True):
            self._target = target
        def start(self):
            if self._target:
                self._target()

    monkeypatch.setattr(galeria.threading, "Thread", _SyncThread)
    monkeypatch.setattr(
        render_graficos,
        "generar_preview_edicion_clip",
        lambda *a, **kw: (recibidos.__setitem__("preview_foco", kw.get("foco")) or (clip_dir / "_prev.mp4")),
    )
    monkeypatch.setattr(
        render_graficos,
        "generar_version_editada_clip",
        lambda *a, **kw: (recibidos.__setitem__("version_foco", kw.get("foco")) or (clip_dir.parent / "Clip_01_v2")),
    )

    ed["lanzar_preview"]()
    ed["lanzar_generar"]()
    # Clic en (0.25, 0.75) sobre canvas 9:16 (gameplay_y=640/1920=0.3333) -> gameplay (0.25, 0.625)
    assert recibidos["preview_foco"] == (0.25, 0.625)
    assert recibidos["version_foco"] == (0.25, 0.625)

    # Mapeo directo canvas -> gameplay
    assert render_graficos.mapear_foco_canvas_a_gameplay(0.89, 0.58, gameplay_y=640, canvas_h=1920) == (0.89, 0.37)
    assert render_graficos.mapear_foco_canvas_a_gameplay(0.50, 0.10, gameplay_y=640, canvas_h=1920) == (0.5, 0.0)


@pytest.mark.slow
def test_zoom_desplaza_realmente_el_encuadre_segun_foco_ffmpeg_real(tmp_path):
    """Verifica píxel a píxel con FFmpeg real que fx=0.1 enfoca el lado izquierdo (verde)
    y fx=0.9 enfoca el lado derecho (rojo), sin quedarse clavado en x=0."""
    ff = str(config_utils.FFMPEG_PATH or "ffmpeg")
    src = tmp_path / "mitades.mp4"
    subprocess.run(
        [
            ff, "-y", "-filter_complex",
            "color=c=blue:s=540x320:d=5:r=10[t];"
            "color=c=green:s=270x640:d=5:r=10[l];"
            "color=c=red:s=270x640:d=5:r=10[r];"
            "[l][r]hstack=inputs=2[g];[t][g]vstack=inputs=2,format=yuv420p[v]",
            "-map", "[v]", "-c:v", "libx264", "-preset", "ultrafast", str(src),
        ],
        check=True,
        capture_output=True,
        creationflags=config_utils.SUBPROCESS_CREATIONFLAGS,
    )

    colores_centro = {}
    for fx in (0.10, 0.90):
        fc, vout, _ = render_graficos._construir_filtro_edicion_clip(
            duracion=5.0,
            puntos_zoom_eff=[2.5],
            gameplay_y=320,
            factor_zoom=1.5,
            mantener_s=1.0,
            fx=fx,
            fy=0.5,
            pulso_impacto=False,
            tiene_audio=False,
            out_w=540,
            out_h=960,
        )
        out_mp4 = tmp_path / f"zoom_{fx}.mp4"
        subprocess.run(
            [ff, "-y", "-i", str(src), "-filter_complex", fc, "-map", vout,
             "-c:v", "libx264", "-preset", "ultrafast", str(out_mp4)],
            check=True,
            capture_output=True,
            creationflags=config_utils.SUBPROCESS_CREATIONFLAGS,
        )
        png = tmp_path / f"pico_{fx}.png"
        subprocess.run(
            [ff, "-y", "-ss", "2.5", "-i", str(out_mp4), "-frames:v", "1", str(png)],
            check=True,
            capture_output=True,
            creationflags=config_utils.SUBPROCESS_CREATIONFLAGS,
        )
        with Image.open(png) as im:
            colores_centro[fx] = im.convert("RGB").getpixel((270, 640))

    r_izq, g_izq, _ = colores_centro[0.10]
    r_der, g_der, _ = colores_centro[0.90]
    assert g_izq > 100 and r_izq < 40, f"fx=0.10 debió enfocar lado verde, obtuvo {colores_centro[0.10]}"
    assert r_der > 200 and g_der < 40, f"fx=0.90 debió enfocar lado rojo, obtuvo {colores_centro[0.90]}"


@pytest.mark.slow
def test_recortar_clip_sincroniza_video_orig_y_preserva_duracion_en_v2(tmp_path):
    """Recortar un clip que ya tiene video.orig.mp4 debe recortar también video.orig.mp4,
    respaldar el completo en video.full.orig.mp4 y mantener la duración recortada al generar _v2."""
    clip_dir = tmp_path / "Clip_01_Recorte"
    clip_dir.mkdir()
    _crear_video_sintetico_1080x1920(clip_dir / "video.mp4", duracion_s=10.0)
    _crear_video_sintetico_1080x1920(clip_dir / "video.orig.mp4", duracion_s=10.0)
    (clip_dir / "metadata.json").write_text(
        json.dumps({"titulo": "Test recorte", "duracion": 10.0, "momentos_rel": [5.0]}, indent=2),
        encoding="utf-8",
    )

    # Recortar de 2.0s a 6.0s -> debe quedar en ~4.0s tanto video.mp4 como video.orig.mp4
    gui.recortar_video_clip(clip_dir / "video.mp4", inicio_seg=2.0, fin_seg=6.0)

    full_bak = clip_dir / "video.full.orig.mp4"
    assert full_bak.is_file() and full_bak.stat().st_size > 0
    assert abs(config_utils.obtener_duracion_video(full_bak) - 10.0) < 0.4
    assert abs(config_utils.obtener_duracion_video(clip_dir / "video.mp4") - 4.0) < 0.4
    assert abs(config_utils.obtener_duracion_video(clip_dir / "video.orig.mp4") - 4.0) < 0.4

    # Al generar _v2 (o aplicar overlays), lee video.orig.mp4 ya recortado -> mantiene ~4.0s, NO vuelve a 10s
    v2_dir = render_graficos.generar_version_editada_clip(
        clip_dir,
        puntos_zoom=[2.0],
        intensidad="medio",
        foco=(0.5, 0.5),
        aplicar_overlays=False,
        config={"layout_preset": "Clásico LoL v2 (Gameplay 69%)"},
    )
    dur_v2 = config_utils.obtener_duracion_video(v2_dir / "video.mp4")
    assert abs(dur_v2 - 4.0) < 0.5, f"_v2 volvió a la duración sin recortar: {dur_v2}s"


@pytest.mark.slow
def test_generar_version_ignora_orig_desfasado_y_no_duplica_overlays(monkeypatch, tmp_path):
    """Si video.orig.mp4 quedó desfasado (ej. 10s viejo mientras video.mp4 está recortado a 4s),
    generar_version_editada_clip debe respetar los 4s y NO re-quemar overlays duplicados."""
    clip_dir = tmp_path / "Clip_02_Desfasado"
    clip_dir.mkdir()
    _crear_video_sintetico_1080x1920(clip_dir / "video.orig.mp4", duracion_s=10.0)
    _crear_video_sintetico_1080x1920(clip_dir / "video.mp4", duracion_s=4.0)
    (clip_dir / "metadata.json").write_text(
        json.dumps({
            "titulo": "Clip desfasado",
            "duracion": 4.0,
            "momentos_rel": [2.0],
            "gancho_overlay": "El gank que nunca falla",
            "cta_overlay": "Te hacen este gank seguido?",
            "overlays_quemados": True,
        }, indent=2),
        encoding="utf-8",
    )

    llamadas_ov = []
    monkeypatch.setattr(
        render_graficos,
        "_resolver_inyectar_overlays_clip",
        lambda: (lambda *a, **kw: llamadas_ov.append((a, kw))),
    )

    v2_dir = render_graficos.generar_version_editada_clip(
        clip_dir,
        puntos_zoom=[2.0],
        intensidad="medio",
        foco=(0.5, 0.5),
        aplicar_overlays=True,
        config={"layout_preset": "Clásico LoL v2 (Gameplay 69%)"},
    )
    dur_v2 = config_utils.obtener_duracion_video(v2_dir / "video.mp4")
    assert abs(dur_v2 - 4.0) < 0.5, f"Debió respetar la duración recortada (4s), obtuvo {dur_v2}s"
    assert len(llamadas_ov) == 0, "No debió re-quemar overlays sobre un video sin base limpia sincronizada"


@pytest.mark.slow
def test_portada_evita_tramo_con_zoom_en_clip_vN(tmp_path):
    """_seleccionar_seeks_portada y generar_portada_png deben elegir un frame fuera de la ventana
    de zoom activo en clips _vN para no magnificar el gameplay ni el watermark detrás del gancho."""
    # En un clip de 10s con zoom en t=5.5s (ventana activa ~4.70..7.05), 55% (5.5s) queda descartado
    seeks = render_graficos._seleccionar_seeks_portada(10.0, puntos_zoom=[5.5], usando_orig=True)
    assert len(seeks) >= 1
    primero = float(seeks[0])
    assert not (4.70 <= primero <= 7.05), f"Primer seek cayó dentro del zoom: {seeks}"

    # Sin zoom -> conserva los seeks estándar centrados en 55%
    seeks_normal = render_graficos._seleccionar_seeks_portada(10.0, puntos_zoom=[], usando_orig=True)
    assert seeks_normal[0] == "5.50"

    # Prueba con clip _v2 real y metadata con edicion_receta
    clip_dir = tmp_path / "Clip_01_ZoomPortada"
    clip_dir.mkdir()
    _crear_video_sintetico_1080x1920(clip_dir / "video.mp4", duracion_s=8.0)
    (clip_dir / "metadata.json").write_text(
        json.dumps({"titulo": "Rumble solokill", "momentos_rel": [4.4]}, indent=2),
        encoding="utf-8",
    )
    v2_dir = render_graficos.generar_version_editada_clip(
        clip_dir,
        puntos_zoom=[4.4],
        intensidad="fuerte",
        foco=(0.9, 0.2),
        aplicar_overlays=False,
        config={"layout_preset": "Clásico LoL v2 (Gameplay 69%)"},
    )
    out_png = render_graficos.generar_portada_png(
        v2_dir / "video.mp4",
        "Warwick se creyo inmortal",
        config={"layout_preset": "Clásico LoL v2 (Gameplay 69%)"},
    )
    assert out_png is not None and Path(out_png).is_file() and Path(out_png).stat().st_size > 0

