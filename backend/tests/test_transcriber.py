from pathlib import Path
import subprocess
from types import SimpleNamespace

import numpy as np

from services import transcriber


def test_decode_audio_returns_16khz_float_samples(tmp_path):
    audio_path = tmp_path / "tone.wav"
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error", "-f", "lavfi",
            "-i", "sine=frequency=440:duration=1", str(audio_path),
        ],
        check=True,
        timeout=30,
    )

    audio = transcriber._decode_audio(audio_path)

    assert audio.dtype == np.float32
    assert audio.shape == (16000,)


def test_transcribe_audio_passes_ffmpeg_decoded_samples_to_model(tmp_path, monkeypatch):
    audio_path = tmp_path / "voice.wav"
    audio_path.touch()
    samples = np.zeros(16000, dtype=np.float32)
    observed = {}

    class FakeModel:
        def transcribe(self, audio, **options):
            observed["audio"] = audio
            observed["options"] = options
            segment = SimpleNamespace(
                start=0.1,
                end=0.8,
                text="Hello world.",
                avg_logprob=-0.2,
                no_speech_prob=0.01,
            )
            info = SimpleNamespace(language="en", language_probability=0.98, duration=1.0)
            return iter([segment]), info

    monkeypatch.setattr(transcriber, "_decode_audio", lambda path: samples)
    monkeypatch.setattr(transcriber, "_get_model", lambda model_size: FakeModel())

    transcript = transcriber.transcribe_audio(audio_path, language="en")

    assert observed["audio"] is samples
    assert observed["options"]["language"] == "en"
    assert transcript["sentences"][0]["text"] == "Hello world."
    assert transcript["sentences"][0]["start"] == 0.1
    assert transcript["sentences"][0]["end"] == 0.8
