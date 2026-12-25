import json
import subprocess
from pathlib import Path

import numpy as np
import pytest

import cache_analisis
import habilidades_hud
import ia_clientes
import radar_camara
import render_graficos


def _crear_frame_barra(q_lista=False, w_roja=False):
    """Genera un frame BGR 42x180 simulando la barra Q..R."""
    h, w = habilidades_hud.REGION[3], habilidades_hud.REGION[2]
    frame = np.full((h, w, 3), 25, dtype=np.uint8)
    sx, sy, sw, sh = habilidades_hud.SLOTS["Q"]
    if q_lista:
        # Q lista: interior brillante
        frame[sy + 4:sy + sh - 4, sx + 4:sx + sw - 4] = (40, 180, 220)
    else:
        # Q en cooldown: interior azul oscuro
        frame[sy + 4:sy + sh - 4, sx + 4:sx + sw - 4] = (140, 70, 20)
    # W con tinte rojo (muerte/silencio)
    if w_roja:
        wx, wy, ww, wh = habilidades_hud.SLOTS["W"]
        frame[wy + 4:wy + wh - 4, wx + 4:wx + ww - 4] = (20, 20, 220)
    return frame


def test_cache_analisis_roundtrip_invalidacion_y_corrupto(tmp_path, monkeypatch):
    video = tmp_path / "vod.mp4"
    video.write_bytes(b"abc123")

    k1 = cache_analisis.clave_analisis("vision_v3", video, 10.0, 30.0, extra={"champ": "Jax"})
    assert cache_analisis.cargar_cache_analisis(k1) is None

    saved = cache_analisis.guardar_cache_analisis(k1, {"ok": True, "vals": [1, 2, 3]})
    assert saved is not None and saved.is_file()
    assert cache_analisis.cargar_cache_analisis(k1) == {"ok": True, "vals": [1, 2, 3]}

    # Invalidación por cambio de inicio, fin, extra y tamaño de archivo
    assert cache_analisis.clave_analisis("vision_v3", video, 10.5, 30.0, extra={"champ": "Jax"}) != k1
    assert cache_analisis.clave_analisis("vision_v3", video, 10.0, 31.0, extra={"champ": "Jax"}) != k1
    assert cache_analisis.clave_analisis("vision_v3", video, 10.0, 30.0, extra={"champ": "Rumble"}) != k1
    video.write_bytes(b"abc123456789")
    assert cache_analisis.clave_analisis("vision_v3", video, 10.0, 30.0, extra={"champ": "Jax"}) != k1

    # JSON corrupto devuelve None
    saved.write_text("{json roto", encoding="utf-8")
    assert cache_analisis.cargar_cache_analisis(k1) is None

    # Bypass por variable de entorno
    monkeypatch.setenv("CLIPSLOL_SIN_CACHE_ANALISIS", "1")
    assert cache_analisis.guardar_cache_analisis(k1, {"ok": False}) is None
    assert cache_analisis.cargar_cache_analisis(k1) is None


def test_vision_v3_usa_cache_y_evita_segunda_llamada_ia(tmp_path, monkeypatch):
    video = tmp_path / "vod.mp4"
    video.write_bytes(b"video-bytes")
    grilla_fake = tmp_path / "grilla.jpg"

    contadores = {"grilla": 0, "llm": 0}

    def fake_grilla(vp, wi, wf, out_path, paso_s=2.0, ancho_celda=360):
        contadores["grilla"] += 1
        grilla_fake.write_bytes(b"\xff\xd8\xff\xe0fakejpg")
        return grilla_fake, [wi + i * 2.0 for i in range(6)]

    def fake_llm(*a, **k):
        contadores["llm"] += 1
        payload = {
            "frame_inicio": 1,
            "frame_fin": 4,
            "score_visual": 8.4,
            "gancho_real": "ulteo a tres en top",
            "cta_cierre": "Adivinas el elo",
            "titulo_corto": "Outplay Jax",
            "descripcion": "Pelea ganada en toplane.",
        }
        return json.dumps(payload), "stop", 500

    monkeypatch.setattr(ia_clientes, "extraer_grilla_vision_pelea", fake_grilla)
    monkeypatch.setattr(ia_clientes, "_llm_http_chat", fake_llm)
    monkeypatch.setattr(ia_clientes, "_parte_imagen", lambda p: {"type": "image_url", "url": "data:x"})
    monkeypatch.setattr(ia_clientes, "_llm_bloqueado", lambda *a, **k: False)
    ia_clientes._ENFRIAMIENTO_429 = getattr(ia_clientes, "_ENFRIAMIENTO_429")

    cfg = {"proveedores": {"gemini": "fake-key-test"}}
    corte1 = {"inicio": 20.0, "fin": 36.0, "momentos": [30.0], "champion": "Jax", "tipo_evento": "Solokill"}
    res1 = ia_clientes.analizar_jugada_vision_unificada(video, dict(corte1), 120.0, config=cfg)

    assert contadores["grilla"] == 1
    assert contadores["llm"] == 1

    # 2ª llamada incluso sin API keys debe reutilizar el caché
    res2 = ia_clientes.analizar_jugada_vision_unificada(video, dict(corte1), 120.0, config={})
    assert contadores["grilla"] == 1
    assert contadores["llm"] == 1
    assert res2["inicio"] == res1["inicio"]
    assert res2["fin"] == res1["fin"]
    assert res2.get("score") == res1.get("score")
    assert res2.get("gancho_overlay") == res1.get("gancho_overlay")


def test_radar_camara_trayectoria_usa_cache(tmp_path, monkeypatch):
    video = tmp_path / "vod.mp4"
    video.write_bytes(b"vod")
    llamadas = {"n": 0}

    def fake_analizar(*a, **k):
        llamadas["n"] += 1
        return {
            "trayectoria": [
                {"t": 0.0, "x": 100.0},
                {"t": 1.0, "x": 320.0},
                {"t": 2.0, "x": 450.0},
            ]
        }

    monkeypatch.setattr(radar_camara, "analizar", fake_analizar)
    pts1 = radar_camara.obtener_trayectoria_clip(video, 10.0, 20.0, fps=15, seguir_dano=True)
    assert llamadas["n"] == 1
    assert len(pts1) >= 2

    pts2 = radar_camara.obtener_trayectoria_clip(video, 10.0, 20.0, fps=15, seguir_dano=True)
    assert llamadas["n"] == 1
    assert pts2 == pts1

    # Cambiar seguir_dano o rango invalida la clave
    radar_camara.obtener_trayectoria_clip(video, 10.0, 20.0, fps=15, seguir_dano=False)
    assert llamadas["n"] == 2
    radar_camara.obtener_trayectoria_clip(video, 11.0, 20.0, fps=15, seguir_dano=False)
    assert llamadas["n"] == 3


def test_habilidades_detectar_casts_sintetico_y_cache(tmp_path, monkeypatch):
    if habilidades_hud.cv2 is None:
        pytest.skip("OpenCV no disponible")
    video = tmp_path / "vod.mp4"
    video.write_bytes(b"vod")

    # 35 frames (~2.3s a 15 fps):
    # - 0..4: Q lista -> 5..12: Q en CD (cast #1 en i=5)
    # - 13..15: Q lista -> 16..23: Q en CD dentro del debounce (0.73s < 1.0s, descartado)
    # - En W (i=10..20): tinte rojo -> descartado
    frames = []
    for i in range(35):
        q_lista = (0 <= i <= 4) or (13 <= i <= 15)
        w_roja = 10 <= i <= 20
        frames.append(_crear_frame_barra(q_lista=q_lista, w_roja=w_roja))
    arr = np.stack(frames, axis=0)

    llamadas = {"leer": 0}

    def fake_leer(*a, **k):
        llamadas["leer"] += 1
        return arr

    monkeypatch.setattr(habilidades_hud, "_leer_frames", fake_leer)
    casts1 = habilidades_hud.detectar_casts(video, 0.0, 2.5)
    assert llamadas["leer"] == 1
    assert [c["tecla"] for c in casts1] == ["Q"]
    assert casts1[0]["icono"].shape[2] == 3

    # 2ª llamada reutiliza caché con ícono BGR intacto
    casts2 = habilidades_hud.detectar_casts(video, 0.0, 2.5)
    assert llamadas["leer"] == 1
    assert len(casts2) == 1
    assert casts2[0]["tecla"] == "Q"
    assert casts2[0]["t"] == casts1[0]["t"]
    assert casts2[0]["icono"].shape == casts1[0]["icono"].shape


def test_habilidades_calcular_y_pos_por_layout(monkeypatch):
    def fake_layout(cfg):
        return {"gameplay_y": cfg["fake_gp_y"]}

    monkeypatch.setattr(render_graficos, "obtener_layout_activo", fake_layout)

    assert habilidades_hud.calcular_y_pos({"fake_gp_y": 640}) == 1331
    assert habilidades_hud.calcular_y_pos({"fake_gp_y": 128}) == 1096
    assert habilidades_hud.calcular_y_pos({"fake_gp_y": 0}) == 1037
    assert habilidades_hud.calcular_y_pos({"fake_gp_y": 640, "overlay_habilidades_y": 1200}) == 1200
    assert habilidades_hud.calcular_y_pos({"fake_gp_y": 640}, y_pos=999) == 999


def test_habilidades_sidecar_y_remapear_casts(tmp_path):
    if habilidades_hud.cv2 is None:
        pytest.skip("OpenCV no disponible")
    icono = np.full((36, 40, 3), (40, 160, 220), dtype=np.uint8)
    casts = [
        {"t": 2.0, "tecla": "Q", "icono": icono},
        {"t": 6.0, "tecla": "R", "icono": icono},
        {"t": 14.0, "tecla": "W", "icono": icono},
    ]
    sidecar = habilidades_hud.guardar_casts_clip(tmp_path, casts)
    assert sidecar is not None and sidecar.name == habilidades_hud.SIDECAR_CASTS

    cargados = habilidades_hud.cargar_casts_clip(tmp_path)
    assert [(c["t"], c["tecla"]) for c in cargados] == [(2.0, "Q"), (6.0, "R"), (14.0, "W")]
    assert cargados[0]["icono"].shape == (36, 40, 3)

    tramos = render_graficos._construir_tramos_velocidad(
        15.0, [6.0], acelerar_setup=True, slowmo_impacto=True
    )
    mapear = render_graficos.construir_mapeo_tiempo(15.0, tramos)
    dur_eff = float(mapear(15.0))
    rem = habilidades_hud.remapear_casts(cargados, mapear, duracion_max=dur_eff)
    assert [c["tecla"] for c in rem] == ["Q", "R", "W"]
    assert rem[0]["t"] < 2.0  # acelerado en el setup
    assert rem[1]["t"] == round(float(mapear(6.0)), 2)


def test_aplicar_overlay_habilidades_respalda_video_orig(tmp_path, monkeypatch):
    if habilidades_hud.cv2 is None:
        pytest.skip("OpenCV no disponible")
    clip_dir = tmp_path / "Clip_01"
    clip_dir.mkdir()
    clip = clip_dir / "video.mp4"
    clip.write_bytes(b"original-video" * 100)
    vod = tmp_path / "vod.mp4"
    vod.write_bytes(b"vod")

    icono = np.full((36, 40, 3), (10, 180, 210), dtype=np.uint8)
    monkeypatch.setattr(
        habilidades_hud,
        "detectar_casts",
        lambda *a, **k: [{"t": 1.2, "tecla": "Q", "icono": icono}],
    )

    def fake_run(cmd, *a, **k):
        Path(cmd[-1]).write_bytes(b"rendered-with-hab" * 120)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(habilidades_hud.subprocess, "run", fake_run)
    res = habilidades_hud.aplicar_overlay_habilidades(clip, vod, 0.0, 5.0)
    assert res["aplicado"] is True
    assert res["casts"] == 1
    assert (clip_dir / "video.orig.mp4").read_bytes() == b"original-video" * 100
    assert clip.read_bytes() == b"rendered-with-hab" * 120
    assert (clip_dir / habilidades_hud.SIDECAR_CASTS).is_file()


def test_vN_remapea_y_aplica_habilidades_desde_sidecar(tmp_path, monkeypatch):
    if habilidades_hud.cv2 is None:
        pytest.skip("OpenCV no disponible")
    clip_dir = tmp_path / "Clip_01"
    clip_dir.mkdir()
    (clip_dir / "video.orig.mp4").write_bytes(b"orig" * 200)
    (clip_dir / "video.mp4").write_bytes(b"vid" * 200)
    (clip_dir / "metadata.json").write_text(
        json.dumps({"momentos_rel": [6.0], "overlays_quemados": False}),
        encoding="utf-8",
    )
    icono = np.full((36, 40, 3), (30, 180, 220), dtype=np.uint8)
    habilidades_hud.guardar_casts_clip(clip_dir, [{"t": 2.0, "tecla": "Q", "icono": icono}, {"t": 6.0, "tecla": "R", "icono": icono}])

    monkeypatch.setattr(render_graficos, "obtener_duracion_video", lambda p: 12.0)
    monkeypatch.setattr(render_graficos, "_tiene_audio_video", lambda p: False)
    monkeypatch.setattr(render_graficos, "_detectar_encoder_video", lambda *a, **k: "libx264")
    monkeypatch.setattr(render_graficos, "_resolver_inyectar_overlays_clip", lambda: None)

    def fake_encode(ffmpeg_bin, cmd_antes, cmd_despues, **kw):
        Path(cmd_despues[-1]).write_bytes(b"v2" * 200)
        return subprocess.CompletedProcess([], 0, stdout="", stderr="")

    monkeypatch.setattr(render_graficos, "_ejecutar_ffmpeg_encode_auto", fake_encode)

    llamadas_hab = []

    def fake_render_hab(clip, casts, **kw):
        llamadas_hab.append((Path(clip), [(c["t"], c["tecla"]) for c in casts]))
        return {"aplicado": True, "casts": len(casts)}

    monkeypatch.setattr(habilidades_hud, "renderizar_casts_en_clip", fake_render_hab)

    v2 = render_graficos.generar_version_editada_clip(
        clip_dir,
        puntos_zoom=[6.0],
        acelerar_setup=True,
        aplicar_overlays=True,
        config={},
    )
    assert len(llamadas_hab) == 1
    assert llamadas_hab[0][0] == v2 / "video.mp4"
    # Con acelerar_setup=True sobre [0, 4.0] a 1.3x, t=2.0s se adelanta
    assert llamadas_hab[0][1][0][0] < 2.0
    assert (v2 / habilidades_hud.SIDECAR_CASTS).is_file()

    # Si no hay base limpia sincronizada (video.orig.mp4 ausente y overlays_quemados=True), no re-aplica
    llamadas_hab.clear()
    (clip_dir / "video.orig.mp4").unlink()
    (clip_dir / "metadata.json").write_text(
        json.dumps({"momentos_rel": [6.0], "overlays_quemados": True}),
        encoding="utf-8",
    )
    render_graficos.generar_version_editada_clip(
        clip_dir,
        puntos_zoom=[6.0],
        acelerar_setup=True,
        aplicar_overlays=True,
        config={},
    )
    assert llamadas_hab == []


def test_resolver_vod_origen_clip_metadatos_vods_y_procesados(tmp_path):
    base = tmp_path / "App"
    vods = base / "VODs"
    proc = base / "Procesados"
    clips = base / "Clips_Listos"
    vods.mkdir(parents=True)
    proc.mkdir(parents=True)
    clips.mkdir(parents=True)

    # 1) meta["vod_origen"] directo
    vod_meta = tmp_path / "custom_vod.mp4"
    vod_meta.write_bytes(b"v")
    c1 = clips / "2026-12-20 19-48-48" / "Clip_01"
    c1.mkdir(parents=True)
    assert habilidades_hud.resolver_vod_origen_clip(c1, {"vod_origen": str(vod_meta)}, base) == vod_meta

    # 2) VODs/<stem>.mp4 legacy
    vod_directo = vods / "2026-12-20 19-48-48.mp4"
    vod_directo.write_bytes(b"v")
    assert habilidades_hud.resolver_vod_origen_clip(c1, {}, base) == vod_directo
    vod_directo.unlink()

    # 3) VODs/VOD_20-12_19hs/<stem>.mp4
    ses_dir = vods / "VOD_20-12_19hs"
    ses_dir.mkdir()
    vod_ses = ses_dir / "2026-12-20 19-48-48.mp4"
    vod_ses.write_bytes(b"v")
    assert habilidades_hud.resolver_vod_origen_clip(c1, {}, base) == vod_ses
    vod_ses.unlink()

    # 4) Procesados/<stem>.mp4
    vod_proc = proc / "2026-12-20 19-48-48.mp4"
    vod_proc.write_bytes(b"v")
    assert habilidades_hud.resolver_vod_origen_clip(c1, {}, base) == vod_proc
    vod_proc.unlink()

    # 5) No existe
    assert habilidades_hud.resolver_vod_origen_clip(c1, {}, base) is None


def test_habilidades_backup_pre_hab_idempotente_y_quitar(tmp_path, monkeypatch):
    if habilidades_hud.cv2 is None:
        pytest.skip("OpenCV no disponible")
    clip_dir = tmp_path / "Clip_01"
    clip_dir.mkdir()
    clip = clip_dir / "video.mp4"
    bytes_orig = b"video-limpio-con-gancho" * 100
    clip.write_bytes(bytes_orig)
    (clip_dir / "metadata.json").write_text(json.dumps({"titulo": "Test"}), encoding="utf-8")

    icono = np.full((36, 40, 3), (20, 180, 220), dtype=np.uint8)
    casts = [{"t": 1.0, "tecla": "Q", "icono": icono}]
    entradas_ffmpeg = []

    def fake_run(cmd, *a, **k):
        idx_i = cmd.index("-i")
        entradas_ffmpeg.append(Path(cmd[idx_i + 1]))
        Path(cmd[-1]).write_bytes(b"video-con-hab" * 120)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(habilidades_hud.subprocess, "run", fake_run)

    r1 = habilidades_hud.renderizar_casts_en_clip(clip, casts, guardar_backup_pre_hab=True)
    assert r1["aplicado"] is True
    pre_hab = clip_dir / "video.pre_hab.mp4"
    assert pre_hab.is_file() and pre_hab.read_bytes() == bytes_orig
    assert entradas_ffmpeg[0] == clip

    # Segunda pasada usa video.pre_hab.mp4 como entrada (idempotente)
    r2 = habilidades_hud.renderizar_casts_en_clip(clip, casts, guardar_backup_pre_hab=True)
    assert r2["aplicado"] is True
    assert entradas_ffmpeg[1] == pre_hab

    # Quitar restaura el original y marca habilidades_aplicadas=False
    rq = habilidades_hud.quitar_overlay_habilidades(clip)
    assert rq["quitado"] is True
    assert clip.read_bytes() == bytes_orig
    assert not pre_hab.exists()
    meta = json.loads((clip_dir / "metadata.json").read_text(encoding="utf-8"))
    assert meta["habilidades_aplicadas"] is False


def _recolectar_textos_flet(ctrl) -> list[str]:
    textos: list[str] = []
    if ctrl is None:
        return textos
    val = getattr(ctrl, "value", None)
    if isinstance(val, str) and val:
        textos.append(val)
    content = getattr(ctrl, "content", None)
    if content is not None:
        textos.extend(_recolectar_textos_flet(content))
    for item in getattr(ctrl, "controls", None) or []:
        textos.extend(_recolectar_textos_flet(item))
    return textos


def test_galeria_corte_reemplaza_metadata_por_habilidades(tmp_path):
    from unittest.mock import MagicMock
    from ui import galeria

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
        "leer_json_dict": lambda p, *a, **k: json.loads(Path(p).read_text(encoding="utf-8")) if Path(p).is_file() else {},
        "leer_titulo_metadata_txt": lambda *a, **k: "",
        "extraer_campeon_clip_galeria": lambda *a, **k: "Jax",
        "formatear_clip_legible": lambda *a, **k: (1, "#01", "Clip"),
    }
    vista = galeria.construir_vista_galeria(ctx)
    textos = _recolectar_textos_flet(vista["vista"])
    assert "Metadata para TikTok" not in textos
    assert "Habilidades del HUD (Q/W/E/R)" in textos

    hab = vista["habilidades_corte"]
    # Estado pendiente sin VOD
    (clip_dir / "metadata.json").write_text(json.dumps({"inicio": 10.0, "fin": 25.0}), encoding="utf-8")
    hab["actualizar_estado"](clip_dir)
    assert "no encontrado" in hab["lbl_estado"].value.lower()
    assert hab["btn_quitar"].visible is False

    # Estado aplicado con backup pre_hab
    (clip_dir / "video.pre_hab.mp4").write_bytes(b"orig")
    (clip_dir / "metadata.json").write_text(
        json.dumps({"inicio": 10.0, "fin": 25.0, "habilidades_aplicadas": True, "habilidades_casts": 3}),
        encoding="utf-8",
    )
    hab["actualizar_estado"](clip_dir)
    assert "3 casts" in hab["lbl_estado"].value
    assert hab["btn_quitar"].visible is True


def test_habilidades_layout_combo_junto_sin_huecos_y_sin_solape():
    # Dos casts no adyacentes (Q y R) deben quedar pegados en el centro sin hueco de W/E
    plan2 = habilidades_hud.planificar_layout_combo(
        [{"t": 1.0, "tecla": "Q"}, {"t": 1.6, "tecla": "R"}],
        ancho_canvas=1080,
        ancho_badge=116,
        sep=14,
    )
    assert [p["tecla"] for p in plan2] == ["Q", "R"]
    assert plan2[1]["x"] - plan2[0]["x"] == 116 + 14
    total_w = 2 * 116 + 14
    assert plan2[0]["x"] == (1080 - total_w) // 2
    assert abs(plan2[0]["t0"] - (1.0 - habilidades_hud.PRE_LEAD_S)) < 1e-2
    assert plan2[0]["t1"] - plan2[0]["t0"] >= habilidades_hud.BADGE_S

    # Un combo de 4 casts seguido de un 5º cast inicia un segundo combo sin solaparse
    casts5 = [
        {"t": 1.0, "tecla": "Q"},
        {"t": 1.4, "tecla": "R"},
        {"t": 1.9, "tecla": "E"},
        {"t": 2.4, "tecla": "W"},
        {"t": 3.4, "tecla": "Q"},
    ]
    plan5 = habilidades_hud.planificar_layout_combo(casts5)
    assert len(plan5) == 5
    assert plan5[0]["grupo_len"] == 4
    assert plan5[4]["grupo_len"] == 1
    assert plan5[4]["slot_idx"] == 0
    assert max(p["t1"] for p in plan5[:4]) < plan5[4]["t0"]


