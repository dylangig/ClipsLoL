import subprocess
from pathlib import Path

import main


def test_margen_ventanas_pre8_post5():
    pre = float(main.PRE_ROLL)
    post = float(main.POST_ROLL)
    assert pre == 8.0
    assert post == 5.0
    # primera kill a los 10s, ultima a los 25s en un VOD de 120s
    inicio_evento = 10.0
    fin_evento = 25.0
    dur_total = 120.0
    inicio = max(0.0, inicio_evento - pre)
    fin = min(dur_total, fin_evento + post)
    assert inicio <= inicio_evento
    assert fin - inicio >= 20.0


def test_modo_margen_manual_mantiene_gancho_y_cta():
    cfg = main.merge_config_defaults({"modo_margen_manual": True})
    quemar_gancho = bool(cfg.get("quemar_gancho_video", True))
    quemar_cta = bool(cfg.get("quemar_cta_cierre", True))
    if main.modo_margen_manual_activo(cfg):
        # El modo manual solo omite el corte fino por vision; gancho y CTA se mantienen.
        pass
    assert main.modo_margen_manual_activo(cfg) is True
    assert quemar_gancho is True
    assert quemar_cta is True


def test_inyectar_overlays_enable(monkeypatch, tmp_path):
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"x")

    calls = []

    def fake_run(cmd, *a, **k):
        calls.append(list(cmd))
        if "ffprobe" in str(cmd[0]):
            return subprocess.CompletedProcess(cmd, 0, stdout="14.5\n", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(main.subprocess, "run", fake_run)
    monkeypatch.setattr(main, "_detectar_encoder_video", lambda x: "libx264")

    def fake_gen(texto, salida, **kw):
        p = Path(salida)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"png")
        return str(p)

    monkeypatch.setattr(main, "generar_overlay_png", fake_gen)

    main.inyectar_overlays_clip(
        video, gancho_texto="Hook test", cta_texto="CTA test",
        config={"quemar_gancho_video": True, "quemar_cta_cierre": True},
    )
    joined = [" ".join(str(x) for x in c) for c in calls]
    assert any("between(t,0,2.5)" in s for s in joined)
    assert any("between(t,12.3,14.5)" in s for s in joined)