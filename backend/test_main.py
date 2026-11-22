import io
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from fastapi.testclient import TestClient

import backend.main as main


client = TestClient(main.app)


def create_wav(path):
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
            str(path),
        ],
        check=True,
        timeout=30,
    )


def create_video(path):
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "testsrc=size=160x120:rate=15:duration=1",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
            "-f", "lavfi", "-i", "anoisesrc=color=white:amplitude=0.02:duration=1",
            "-filter_complex", "[1:a][2:a]amix=inputs=2:weights='1 1'[a]",
            "-map", "0:v:0", "-map", "[a]",
            "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-c:a", "aac", str(path),
        ],
        check=True,
        timeout=30,
    )


def read_audio_samples(path):
    completed = subprocess.run(
        [
            "ffmpeg", "-v", "error", "-i", str(path), "-map", "0:a:0",
            "-ac", "1", "-ar", "48000", "-f", "s16le", "pipe:1",
        ],
        check=True,
        stdout=subprocess.PIPE,
        timeout=30,
    )
    return completed.stdout


def wait_for_job(job_id, timeout=30):
    deadline = time.time() + timeout
    while time.time() < deadline:
        response = client.get(f"/api/jobs/{job_id}")
        assert response.status_code == 200
        status = response.json()["status"]
        if status in ("completed", "failed"):
            return response.json()
        time.sleep(0.1)
    raise AssertionError("Job timed out")


def wait_for_transcript(video_id, timeout=30):
    deadline = time.time() + timeout
    while time.time() < deadline:
        response = client.get(f"/api/videos/{video_id}/transcript")
        assert response.status_code == 200
        result = response.json()
        if result["status"] in ("completed", "failed"):
            return result
        time.sleep(0.1)
    raise AssertionError("Transcription timed out")


def test_health():
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_cors_allows_vite_dev_origin():
    response = client.options(
        "/api/health",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "http://localhost:5173"


def test_rejects_unsupported_extension():
    response = client.post(
        "/api/uploads",
        files={"file": ("document.txt", b"not media", "text/plain")},
    )
    assert response.status_code == 415


def test_rejects_malformed_media(tmp_path):
    response = client.post(
        "/api/videos/upload",
        files={"file": ("broken.mp4", b"not a real mp4", "video/mp4")},
    )
    assert response.status_code == 415
    assert "valid or supported media" in response.json()["detail"]


def test_video_upload_validates_media_and_returns_unique_job_ids(tmp_path):
    source = tmp_path / "source.mp4"
    create_video(source)
    upload_file = ("source.mp4", source.read_bytes(), "video/mp4")

    first = client.post("/api/videos/upload", files={"file": upload_file})
    second = client.post("/api/videos/upload", files={"file": upload_file})

    assert first.status_code == 200
    assert second.status_code == 200
    first_job = first.json()
    second_job = second.json()
    assert first_job["status"] == "uploaded"
    assert first_job["id"]
    assert first_job["id"] != second_job["id"]
    assert Path(main.jobs[first_job["id"]]["source"]).is_file()
    metadata_response = client.get(f"/api/videos/{first_job['id']}")
    assert metadata_response.status_code == 200
    metadata = metadata_response.json()["metadata"]
    assert metadata["duration"] == 1.0
    assert metadata["resolution"] == "160x120"
    assert metadata["frame_rate"] == 15.0
    assert metadata["has_audio"] is True
    assert metadata["has_video"] is True

    for asset_key, content_type in (
        ("audio_url", "audio/mpeg"),
        ("thumbnail_url", "image/jpeg"),
        ("preview_url", "video/mp4"),
    ):
        asset_response = client.get(metadata_response.json()[asset_key])
        assert asset_response.status_code == 200
        assert asset_response.headers["content-type"].startswith(content_type)
        assert len(asset_response.content) > 0


def test_rejects_oversized_upload():
    original_limit = main.MAX_UPLOAD_BYTES
    main.MAX_UPLOAD_BYTES = 32
    try:
        response = client.post(
            "/api/uploads",
            files={"file": ("small.wav", b"x" * 64, "audio/wav")},
        )
        assert response.status_code == 413
    finally:
        main.MAX_UPLOAD_BYTES = original_limit


def test_clean_upload_completes_and_downloads(tmp_path):
    source = tmp_path / "tone.wav"
    create_wav(source)
    response = client.post(
        "/api/uploads",
        files={"file": ("urdu-tone.wav", source.read_bytes(), "audio/wav")},
    )
    assert response.status_code == 200
    job_id = response.json()["id"]
    response = client.post(
        f"/api/jobs/{job_id}/process",
        json={
            "mode": "clean",
            "language": "Urdu",
            "subtitle_language": "Urdu",
        },
    )
    assert response.status_code == 200
    job = wait_for_job(job_id)
    assert job["status"] == "completed"
    assert job["download_url"] == f"/api/jobs/{job_id}/download"
    download = client.get(job["download_url"])
    assert download.status_code == 200
    assert download.headers["content-type"].startswith("video/mp4")
    assert len(download.content) > 0
    cleaned_audio = client.get(job["cleaned_audio_url"])
    assert cleaned_audio.status_code == 200
    assert cleaned_audio.headers["content-type"].startswith("audio/mpeg")
    assert len(cleaned_audio.content) > 0


def test_full_processing_options_complete_and_download(tmp_path):
    source = tmp_path / "source.mp4"
    create_video(source)
    upload = client.post(
        "/api/videos/upload",
        files={"file": ("source.mp4", source.read_bytes(), "video/mp4")},
    )
    assert upload.status_code == 200
    job_id = upload.json()["id"]

    start = client.post(
        f"/api/jobs/{job_id}/process",
        json={
            "mode": "full",
            "clip_count": 1,
            "aspect_ratio": "1:1 · Square",
            "noise_strength": 60,
            "voice_enhancement": True,
        },
    )
    assert start.status_code == 200
    job = wait_for_job(job_id, timeout=60)
    assert job["status"] == "completed", job["error"]

    download = client.get(job["download_url"])
    assert download.status_code == 200
    assert len(download.content) > 0


def test_clean_video_preserves_sync_and_changes_audio(tmp_path):
    source = tmp_path / "noisy-source.mp4"
    create_video(source)
    upload = client.post(
        "/api/videos/upload",
        files={"file": ("noisy-source.mp4", source.read_bytes(), "video/mp4")},
    )
    assert upload.status_code == 200

    start = client.post(
        f"/api/jobs/{upload.json()['id']}/process",
        json={"mode": "clean", "noise_strength": 90},
    )
    assert start.status_code == 200
    job = wait_for_job(upload.json()["id"])
    assert job["status"] == "completed", job["error"]

    download = client.get(job["download_url"])
    assert download.status_code == 200
    cleaned = tmp_path / "cleaned.mp4"
    cleaned.write_bytes(download.content)
    source_metadata = main.validate_media(source)
    cleaned_metadata = main.validate_media(cleaned)
    assert abs(source_metadata["duration"] - cleaned_metadata["duration"]) < 0.1
    assert cleaned_metadata["resolution"] == source_metadata["resolution"]
    assert read_audio_samples(source) != read_audio_samples(cleaned)


def test_processing_failure_is_reported(tmp_path, monkeypatch):
    source = tmp_path / "tone.wav"
    create_wav(source)
    upload = client.post(
        "/api/videos/upload",
        files={"file": ("tone.wav", source.read_bytes(), "audio/wav")},
    )
    assert upload.status_code == 200
    job_id = upload.json()["id"]

    def fail_processing(command, timeout=None):
        raise RuntimeError("Simulated FFmpeg failure.")

    monkeypatch.setattr(main, "run_process", fail_processing)
    start = client.post(f"/api/jobs/{job_id}/process", json={"mode": "clean"})
    assert start.status_code == 200
    job = wait_for_job(job_id)
    assert job["status"] == "failed"
    assert "Simulated FFmpeg failure" in job["error"]


def test_transcription_languages_timestamps_and_uncertainty(tmp_path, monkeypatch):
    source = tmp_path / "voice.wav"
    create_wav(source)
    upload = client.post(
        "/api/videos/upload",
        files={"file": ("voice.wav", source.read_bytes(), "audio/wav")},
    )
    assert upload.status_code == 200
    video_id = upload.json()["id"]
    expected = {
        "en": ("Hello ", "world.", "Hello world."),
        "ur": ("السلام ", "علیکم۔", "السلام علیکم۔"),
        "hi": ("नमस्ते ", "दुनिया।", "नमस्ते दुनिया।"),
    }
    requested_languages = []

    class FakeWhisperModel:
        def transcribe(self, audio, language, **options):
            assert isinstance(audio, np.ndarray)
            assert audio.dtype == np.float32
            assert audio.shape == (16000,)
            requested_languages.append(language)
            actual_language = language or "ur"
            first, second, text = expected[actual_language]
            probability = 0.2 if actual_language == "hi" else 0.95
            segment = SimpleNamespace(
                start=0.1,
                end=0.8,
                text=text,
                avg_logprob=-1.2 if actual_language == "hi" else -0.2,
                no_speech_prob=0.01,
                words=[
                    SimpleNamespace(word=first, start=0.1, end=0.35, probability=probability),
                    SimpleNamespace(word=second, start=0.4, end=0.8, probability=probability),
                ],
            )
            info = SimpleNamespace(language=actual_language, language_probability=0.98)
            return iter([segment]), info

    monkeypatch.setattr(main, "load_whisper_model", lambda: FakeWhisperModel())
    for language in ("en", "ur", "hi", "auto"):
        start = client.post(
            f"/api/videos/{video_id}/transcribe",
            json={"language": language},
        )
        assert start.status_code == 200
        result = wait_for_transcript(video_id)
        detected_language = "ur" if language == "auto" else language
        assert result["status"] == "completed"
        assert result["language"] == detected_language
        assert requested_languages[-1] == (None if language == "auto" else language)
        sentence = result["transcript"]["sentences"][0]
        assert sentence["text"] == expected[detected_language][2]
        assert sentence["start"] == 0.1
        assert sentence["end"] == 0.8
        assert sentence["uncertain"] is (detected_language == "hi")
