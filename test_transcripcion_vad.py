import sys
import types
from pathlib import Path
from unittest.mock import MagicMock

import transcripcion


def test_fasterwhisper_desactiva_vad_si_falta_onnx(tmp_path, monkeypatch):
    """Si silero_vad_v6.onnx no existe, _transcribir_fasterwhisper usa vad_filter=False."""
    video = tmp_path / "vod.mp4"
    video.write_bytes(b"fake")
    srt = tmp_path / "vod.srt"

    monkeypatch.setattr(transcripcion, "_vad_disponible", lambda: False)

    fake_segment = types.SimpleNamespace(start=0.0, end=1.0, text="hola")
    mock_model = MagicMock()
    mock_model.transcribe.return_value = ([fake_segment], types.SimpleNamespace(duration=1.0))

    fake_fw = types.ModuleType("faster_whisper")
    fake_fw.WhisperModel = MagicMock(return_value=mock_model)
    monkeypatch.setitem(sys.modules, "faster_whisper", fake_fw)

    res = transcripcion._transcribir_fasterwhisper(video, srt)

    assert res == srt
    assert srt.exists()
    _, kwargs = mock_model.transcribe.call_args
    assert kwargs["vad_filter"] is False
