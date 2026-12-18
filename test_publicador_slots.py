import json
import sys
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock

import publicador


def test_clip_omitido_no_desperdicia_slot_tiktok(monkeypatch, tmp_path):
    cola = tmp_path / "Clips_Para_Publicar"
    c1 = cola / "Clip_01_YaEnTikTok"
    c2 = cola / "Clip_02_Nuevo"
    c1.mkdir(parents=True)
    c2.mkdir(parents=True)
    (c1 / "video.mp4").write_bytes(b"mp4")
    (c2 / "video.mp4").write_bytes(b"mp4")
    (c1 / "metadata.json").write_text(json.dumps({"titulo": "C1", "score": 9.0}), encoding="utf-8")
    (c2 / "metadata.json").write_text(json.dumps({"titulo": "C2", "score": 8.0}), encoding="utf-8")

    ar = timezone(timedelta(hours=-3))
    ultimo_tt = (datetime.now(ar) + timedelta(hours=2)).replace(second=0, microsecond=0)
    ayer_str = (datetime.now(ar) - timedelta(days=1)).date().isoformat()
    reg_path = tmp_path / "publicaciones.json"
    reg_path.write_text(
        json.dumps(
            {
                "clips": {
                    "Clip_01_YaEnTikTok": {
                        "youtube": None,
                        "tiktok": {
                            "estado": "programado",
                            "programado_para": ultimo_tt.isoformat(),
                            "plataforma": "tiktok",
                        },
                    }
                },
                "youtube_hoy": {"fecha": ayer_str, "cantidad": 2},
                "ultimo_slot_tiktok": ultimo_tt.isoformat(),
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(publicador, "BASE_DIR", tmp_path)
    monkeypatch.setattr(publicador, "REGISTRO_PATH", reg_path)
    monkeypatch.setattr(publicador, "LOCK_PATH", tmp_path / "publicador.lock")
    monkeypatch.setattr(
        publicador,
        "_config_publicador",
        lambda: {"max_publicaciones_dia": 2, "intervalo_horas": 4, "mover_al_publicar": False},
    )
    monkeypatch.setattr(publicador, "reconciliar_y_guardar", lambda: 0)

    class _FakePW:
        def start(self):
            return self
        def stop(self):
            pass

    fake_ctx = MagicMock()
    fake_ctx.new_page.return_value = MagicMock()
    monkeypatch.setattr(publicador, "_abrir_contexto_tiktok", lambda pw: fake_ctx)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", types.SimpleNamespace(sync_playwright=lambda: _FakePW()))

    recibidos = []

    def _fake_subir_tt(clip, metadata=None, page=None, fecha_programada=None, programar=None, cada_horas=0, indice=0, programado_para=None, **kw):
        recibidos.append((Path(clip).name, programar, fecha_programada, indice))
        return {"estado": "programado", "programado_para": fecha_programada.isoformat(), "plataforma": "tiktok"}

    monkeypatch.setattr(publicador, "subir_tiktok", _fake_subir_tt)

    publicador.publicar_clips(ruta=cola, cada_horas=4, solo_tiktok=True)
    assert len(recibidos) == 1
    nom, prog, dt_sched, idx_usado = recibidos[0]
    assert nom == "Clip_02_Nuevo"
    assert prog is True
    assert idx_usado == 0
    diff_h = (dt_sched - ultimo_tt).total_seconds() / 3600.0
    assert abs(diff_h - 4.0) < 0.01


def test_fijar_hora_tiktok_multiplo_de_5_elige_columna_correcta(monkeypatch):
    clics = []

    class _FakeEl:
        def __init__(self, label, x, y=100, text=None):
            self.label = label
            self._x = x
            self._y = y
            self._text = text or label
        def is_visible(self):
            return True
        def bounding_box(self):
            return {"x": self._x, "y": self._y, "width": 40, "height": 30}
        def scroll_into_view_if_needed(self, timeout=2000):
            pass
        def click(self, **kw):
            clics.append(self.label)
        def evaluate(self, js):
            return "div"
        def inner_text(self, **kw):
            return self._text
        def input_value(self, **kw):
            raise RuntimeError("not input")

    class _FakeLoc:
        def __init__(self, items):
            self._items = items
        def count(self):
            return len(self._items)
        def nth(self, i):
            return self._items[i]
        @property
        def first(self):
            return self._items[0]
        @property
        def last(self):
            return self._items[-1]
        def filter(self, **kw):
            return _FakeLoc([])

    class _FakeOwner:
        def __init__(self):
            self.hora_ctl = _FakeEl("hora_ctl", 300, 500, text="20:40")
            self.by_text = {
                "00": [_FakeEl("hora_00_izq", x=310), _FakeEl("min_00_der", x=390)],
                "20": [_FakeEl("hora_20_izq", x=310), _FakeEl("min_20_der", x=390)],
            }
        def locator(self, sel):
            return _FakeLoc([])
        def get_by_text(self, txt, exact=True):
            return _FakeLoc(self.by_text.get(str(txt), []))
        def get_by_role(self, role, name=None):
            return _FakeLoc([])
        def wait_for_timeout(self, ms):
            pass

    owner = _FakeOwner()
    monkeypatch.setattr(publicador, "_primer_control_fecha_hora", lambda owners, tipo: (owner, owner.hora_ctl))
    ok = publicador._fijar_hora_tiktok(owner, [owner], datetime(2026, 12, 15, 0, 20))
    assert ok is True
    assert clics == ["hora_ctl", "hora_00_izq", "min_20_der"]


def _extraer_textos_ft(ctrl) -> list[str]:
    """Recorre un árbol de controles Flet y devuelve todos los textos visibles."""
    out = []
    if ctrl is None:
        return out
    val = getattr(ctrl, "value", None)
    if isinstance(val, str) and val:
        out.append(val)
    content = getattr(ctrl, "content", None)
    if content is not None:
        out.extend(_extraer_textos_ft(content))
    controls = getattr(ctrl, "controls", None)
    if isinstance(controls, (list, tuple)):
        for c in controls:
            out.extend(_extraer_textos_ft(c))
    return out


def test_clip_parcial_tiktok_visible_en_cola_y_badge_parcial(tmp_path):
    import flet as ft
    from ui.publicador import calcular_estado_badge_cola, construir_vista_publicador

    cola = tmp_path / "Clips_Para_Publicar"
    c_parcial_yt = cola / "Montaje_Kalista_2"
    c_parcial_tt = cola / "Clip_Falta_TT"
    c_completo = cola / "Clip_Completo"
    c_pendiente = cola / "Clip_Pendiente"
    for c in (c_parcial_yt, c_parcial_tt, c_completo, c_pendiente):
        c.mkdir(parents=True)
        (c / "video.mp4").write_bytes(b"mp4")

    reg_path = tmp_path / "publicaciones.json"
    clips_reg = {
        "Montaje_Kalista_2": {
            "youtube": None,
            "tiktok": {"estado": "publicado", "fecha": "2026-12-15T00:59:16+00:00", "plataforma": "tiktok"},
        },
        "Clip_Falta_TT": {
            "youtube": {"estado": "publicado", "video_id": "abc123", "plataforma": "youtube"},
            "tiktok": None,
        },
        "Clip_Completo": {
            "youtube": {"estado": "publicado", "video_id": "xyz999", "plataforma": "youtube"},
            "tiktok": {"estado": "publicado", "plataforma": "tiktok"},
        },
    }
    reg_path.write_text(json.dumps({"clips": clips_reg}, ensure_ascii=False), encoding="utf-8")

    # 1) Verificación directa de badges según plataformas objetivo
    txt_yt, _ = calcular_estado_badge_cola("Montaje_Kalista_2", clips_reg, "Ambas (YouTube + TikTok)")
    assert txt_yt == "Parcial (falta YT)"

    txt_tt, _ = calcular_estado_badge_cola("Clip_Falta_TT", clips_reg, "Ambas (YouTube + TikTok)")
    assert txt_tt == "Parcial (falta TT)"

    txt_ok, _ = calcular_estado_badge_cola("Clip_Completo", clips_reg, "Ambas (YouTube + TikTok)")
    assert txt_ok == "Publicado"

    # Si el filtro es Solo TikTok, Montaje_Kalista_2 ya cumplió su única plataforma objetivo
    txt_solo_tt, _ = calcular_estado_badge_cola("Montaje_Kalista_2", clips_reg, "Solo TikTok")
    assert txt_solo_tt == "Publicado"

    # 2) Verificación de cargar_cola() en la vista real: no oculta los parciales y sí oculta el completo
    page = MagicMock()
    page.services = []
    page.overlay = []
    page.update = lambda *a, **k: None

    pub_ui = construir_vista_publicador(
        {
            "page": page,
            "config": {"intervalo_horas": 4},
            "log_fn": lambda *a, **k: None,
            "dispatch_ui_fn": lambda fn: fn(),
            "publicador": publicador,
            "BASE_DIR": tmp_path,
            "SCRIPT_DIR": Path(publicador.__file__).resolve().parent,
            "SIN_VENTANA": 0,
            "TIENE_VIDEO": False,
            "player_host": ft.Container(),
            "seek_player_async": lambda *a, **k: None,
            "borrar_ruta_con_reintentos": lambda *a, **k: None,
            "fmt_seg": lambda s: f"{s:.1f}",
            "comando_publicador": lambda *a: [],
            "guardar_config": lambda *a, **k: None,
            "abrir_en_explorador": lambda *a, **k: None,
            "obtener_duracion_video_edicion": lambda *a, **k: 15.0,
            "recortar_video_clip": lambda *a, **k: None,
            "actualizar_preview_portada": lambda *a, **k: None,
            "base_dir_fn": lambda: tmp_path,
            "config_path_fn": lambda: tmp_path / "config.json",
            "clips_dir_fn": lambda: tmp_path / "Clips_Listos",
            "cola_dir_fn": lambda: cola,
            "registro_path_fn": lambda: reg_path,
            "chip_proxima_pub": ft.Container(),
        }
    )

    pub_ui["cargar_cola"]()
    textos_cola = []
    for item in pub_ui["lista_cola"].controls:
        textos_cola.extend(_extraer_textos_ft(item))

    assert "Montaje_Kalista_2" in textos_cola
    assert "Parcial (falta YT)" in textos_cola
    assert "Clip_Falta_TT" in textos_cola
    assert "Parcial (falta TT)" in textos_cola
    assert "Clip_Pendiente" in textos_cola
    assert "Clip_Completo" not in textos_cola


def test_montaje_sin_score_y_parciales_no_sufren_inanicion(monkeypatch, tmp_path):
    cola = tmp_path / "Clips_Para_Publicar"
    c_nuevo_top = cola / "Clip_Nuevo_Alto"
    c_montaje_nuevo = cola / "Montaje_Sin_Score"
    c_nuevo_bajo = cola / "Clip_Nuevo_Bajo"
    c_parcial_reciente = cola / "Clip_Parcial_Hoy"
    c_parcial_viejo = cola / "Montaje_Parcial_Viejo"

    specs = [
        (c_nuevo_top, {"titulo": "Top nuevo", "score": 9.2}),
        (c_montaje_nuevo, {"titulo": "Montaje nuevo", "es_montaje": True, "score": None}),
        (c_nuevo_bajo, {"titulo": "Clip bajo", "score": 7.0}),
        (c_parcial_reciente, {"titulo": "Parcial reciente", "score": 9.8}),
        (c_parcial_viejo, {"titulo": "Montaje viejo esperando YT", "es_montaje": True}),
    ]
    for carpeta, meta in specs:
        carpeta.mkdir(parents=True)
        (carpeta / "video.mp4").write_bytes(b"mp4")
        (carpeta / "metadata.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")

    ahora = datetime(2026, 12, 17, 22, 0, tzinfo=timezone.utc)
    hace_2_dias = (ahora - timedelta(days=2)).isoformat()
    hace_3_horas = (ahora - timedelta(hours=3)).isoformat()

    registro = {
        "clips": {
            "Montaje_Parcial_Viejo": {
                "youtube": None,
                "tiktok": {"estado": "publicado", "fecha": hace_2_dias, "plataforma": "tiktok"},
            },
            "Clip_Parcial_Hoy": {
                "youtube": None,
                "tiktok": {"estado": "publicado", "fecha": hace_3_horas, "plataforma": "tiktok"},
            },
        },
        "youtube_hoy": {"fecha": "2026-12-16", "cantidad": 2},
    }

    # 1) Verificación directa del ordenamiento
    ordenados = publicador.ordenar_cola_publicacion(
        [c_nuevo_top, c_montaje_nuevo, c_nuevo_bajo, c_parcial_reciente, c_parcial_viejo],
        registro=registro,
        ahora=ahora,
    )
    nombres = [p.name for p in ordenados]
    assert nombres == [
        "Montaje_Parcial_Viejo",  # parcial con >24h esperando va primero aunque no tenga score
        "Clip_Parcial_Hoy",       # parcial reciente va antes que cualquier clip nuevo sin empezar
        "Clip_Nuevo_Alto",        # nuevo con score 9.2
        "Montaje_Sin_Score",      # montaje con score=None usa score neutro 7.5 (> 7.0)
        "Clip_Nuevo_Bajo",        # nuevo con score 7.0
    ]

    # 2) Verificación integrada en publicar_clips con cupo diario YT = 2:
    # los 2 cupos de YouTube los consumen los parciales pendientes y no quedan desplazados por Clip_Nuevo_Alto
    reg_path = tmp_path / "publicaciones.json"
    reg_path.write_text(json.dumps(registro, ensure_ascii=False), encoding="utf-8")

    monkeypatch.setattr(publicador, "BASE_DIR", tmp_path)
    monkeypatch.setattr(publicador, "REGISTRO_PATH", reg_path)
    monkeypatch.setattr(publicador, "LOCK_PATH", tmp_path / "publicador.lock")
    monkeypatch.setattr(publicador, "reconciliar_y_guardar", lambda: 0)
    monkeypatch.setattr(
        publicador,
        "_config_publicador",
        lambda: {"max_publicaciones_dia": 2, "mover_al_publicar": False},
    )

    subidos_yt = []

    def _fake_subir_yt(clip, **kw):
        subidos_yt.append(Path(clip).name)
        return {
            "estado": "publicado",
            "video_id": f"yt_{len(subidos_yt)}",
            "url": f"https://www.youtube.com/shorts/yt_{len(subidos_yt)}",
            "fecha": publicador._ahora_iso(),
            "plataforma": "youtube",
        }

    monkeypatch.setattr(publicador, "subir_youtube", _fake_subir_yt)

    publicador.publicar_clips(ruta=cola, solo_youtube=True)
    assert subidos_yt == ["Montaje_Parcial_Viejo", "Clip_Parcial_Hoy"]



def test_hashtags_base_usuario_se_conservan_sin_tope_y_filtra_basura():
    base = [
        "#lollatam", "#twitchlatam", "#clipslatam", "#leagueoflegends", "#lol",
        "#toplane", "#gaming", "#lolclips", "#outplay", "#esports", "#67",
    ]
    validos = normalizar = publicador.normalizar_hashtags_usuario(base)
    assert len(validos) == 10 and "#67" not in normalizar

    texto = "Ulti perfecta\nQue te parece?\n#leagueoflegends #67 #lol"
    res_yt = publicador.asegurar_hashtags_usuario(texto, base, campeon="Rumble", incluir_shorts=True)
    tags = set(t.lower() for t in publicador._RE_TAG_TEXTO.findall(res_yt))
    for t in validos:
        assert t.lower() in tags
    assert "#rumble" in tags
    assert "#67" not in res_yt
    # Sin duplicados
    lista = [t.lower() for t in publicador._RE_TAG_TEXTO.findall(res_yt)]
    assert len(lista) == len(set(lista)) == 11
