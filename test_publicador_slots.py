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
