from datetime import datetime, timedelta

import publicador as pub


def _reg():
    ahora = datetime.now().astimezone()
    return {
        "clips": {
            "Clip_A": {"youtube": {"estado": "programado", "video_id": "AAA",
                                   "programado_para": (ahora - timedelta(hours=1)).isoformat()}},
            "Clip_B": {"youtube": {"estado": "programado", "video_id": "BBB",
                                   "programado_para": (ahora + timedelta(hours=2)).isoformat()},
                       "tiktok": {"estado": "programado",
                                  "programado_para": (ahora + timedelta(hours=1)).isoformat()}},
            "Clip_C": {"tiktok": {"estado": "error", "error": "x"}},
        }
    }


def test_reconciliar_y_resumen():
    reg = _reg()
    assert pub.reconciliar_programados(reg) == 1
    assert reg["clips"]["Clip_A"]["youtube"]["estado"] == "publicado"
    res = pub.resumen_publicaciones(reg)
    assert [i["clave"] for i in res["programados"]] == ["Clip_B", "Clip_B"]
    assert res["programados"][0]["plataforma"] == "tiktok"
    assert len(res["errores"]) == 1
    assert res["historial"][0]["video_id"] == "AAA"


def test_visibilidad():
    assert pub._normalizar_visibilidad(None) == "publico"
    assert pub._normalizar_visibilidad("no_listado") == "no_listado"
    assert pub._normalizar_visibilidad("Privado / Solo yo") == "privado"


def test_estadisticas_lotes():
    reg = {"clips": {f"c{i}": {"youtube": {"estado": "publicado", "video_id": f"v{i}"}} for i in range(120)}}
    llamadas = []

    class _Req:
        def __init__(self, ids):
            self.ids = ids

        def execute(self):
            llamadas.append(len(self.ids))
            return {"items": [{"id": i, "snippet": {"title": i, "publishedAt": "2026-01-01T00:00:00Z"},
                               "statistics": {"viewCount": "10", "likeCount": "2", "commentCount": "1"}}
                              for i in self.ids]}

    class _Vids:
        def list(self, part, id):
            return _Req(id.split(","))

    class _YT:
        def videos(self):
            return _Vids()

    data = pub.obtener_estadisticas_youtube(reg, youtube=_YT())
    assert llamadas == [50, 50, 20]
    assert data["totales"] == {"vistas": 1200, "likes": 240, "comentarios": 120, "videos": 120}


def test_fecha_hora_pildora():
    f = datetime(2026, 12, 9, 20, 10)
    assert pub._fecha_texto_coincide("9 dic 2026", f)
    assert pub._fecha_texto_coincide("2026-12-09", f)
    assert pub._fecha_texto_coincide("9 Dec 2026", f)
    assert not pub._fecha_texto_coincide("10 dic 2026", f)
    assert pub._RE_FECHA_TXT.search("9 dic. 2026")
    assert pub._RE_HORA_TXT.match(" 20:10 ")
    assert not pub._RE_HORA_TXT.match("Programar 20:10")
    assert "Todo el mundo" in pub.VISIBILIDADES["publico"]["tiktok"]
    assert pub._RE_ZONA_TXT.search("(GMT-3) Hora local")
    assert pub._RE_ZONA_TXT.search("Local time")
    ahora = datetime(2026, 12, 9, 20, 0)
    objetivo = datetime(2026, 12, 9, 20, 25)
    assert pub._hora_ui_aceptable("20:20", objetivo, ahora=ahora)
    assert pub._hora_ui_aceptable("20:30", objetivo, ahora=ahora)
    assert not pub._hora_ui_aceptable("20:10", objetivo, ahora=ahora)  # < 15 min a futuro y >= 15 min diff
    assert not pub._hora_ui_aceptable("23:00", objetivo, ahora=ahora)  # >= 10 min diff
    assert "Amigos" in pub.VISIBILIDADES["no_listado"]["tiktok"]
    assert "Solo yo" in pub.VISIBILIDADES["privado"]["tiktok"]


def test_modal_confirmacion_no_clica_fuera_de_modal():
    clics = []

    class _Btn:
        def __init__(self, txt, e2e=""):
            self._txt = txt
            self._e2e = e2e

        def is_visible(self):
            return True

        def get_attribute(self, k):
            return self._e2e if k == "data-e2e" else None

        def click(self, **kw):
            clics.append(self._txt)

    class _List:
        def __init__(self, items):
            self._items = items

        def count(self):
            return len(self._items)

        def nth(self, i):
            return self._items[i]

        def filter(self, has_text=None):
            if has_text is None:
                return self
            return _List([x for x in self._items if has_text.search(x._txt)])

    class _Modal:
        def __init__(self, btns):
            self._btns = btns

        def is_visible(self):
            return True

        def locator(self, sel):
            return _List(self._btns)

    class _Owner:
        def __init__(self, modales):
            self._modales = modales

        def locator(self, sel):
            return _List(self._modales) if "dialog" in sel else _List([])

    # Sin modal abierto: nunca debe hacer clic global
    assert pub._confirmar_modal_tiktok(None, [_Owner([])]) is False
    assert clics == []

    # Con modal abierto: clica el botón de confirmación dentro del modal
    modal = _Modal([_Btn("Cancelar"), _Btn("Programar")])
    assert pub._confirmar_modal_tiktok(None, [_Owner([modal])]) is True
    assert clics == ["Programar"]
