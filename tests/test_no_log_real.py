from pathlib import Path

import main


def test_no_escribe_log_real(tmp_path):
    real = Path(__file__).resolve().parent.parent.parent / "App" / "logs" / "metricas_clips.jsonl"
    before = real.read_bytes() if real.exists() else b""
    main.registrar_metricas_clip({"tipo": "test_aislado"})
    after = real.read_bytes() if real.exists() else b""
    assert before == after, "registrar_metricas_clip escribio en el log real"
    assert (tmp_path / "logs" / "metricas_clips.jsonl").exists()
