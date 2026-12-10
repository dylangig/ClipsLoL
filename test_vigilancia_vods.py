import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import main as main_mod


def test_vigilancia_vods(tmp_path, monkeypatch):
    vods = tmp_path / "VODs"
    vods.mkdir()
    video = vods / "recording.mp4"
    video.write_bytes(b"x" * (6 * 1024 * 1024))

    estado = {}
    t = [1000.0]
    monkeypatch.setattr(main_mod.time, "time", lambda: t[0])

    # Recién creado: no listo todavía.
    assert main_mod.detectar_vods_listos_en_raiz(vods, segundos_estabilidad=10, estado_previo=estado) == []

    # Sigue "creciendo": cambia tamaño -> reinicia estabilidad.
    video.write_bytes(b"y" * (7 * 1024 * 1024))
    assert main_mod.detectar_vods_listos_en_raiz(vods, segundos_estabilidad=10, estado_previo=estado) == []

    # Estabilizado: mismo tamaño durante 10s -> listo.
    t[0] += 11
    listos = main_mod.detectar_vods_listos_en_raiz(vods, segundos_estabilidad=10, estado_previo=estado)
    assert len(listos) == 1
    assert Path(listos[0]).name == "recording.mp4"