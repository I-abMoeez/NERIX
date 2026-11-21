import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

# Point the app at a throw-away folder BEFORE it is imported.
_TMP = Path(tempfile.mkdtemp(prefix="nerix-tests-"))
os.environ["TEMP_DIR"] = str(_TMP / "temp")

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

needs_ffmpeg = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="FFmpeg is not installed")


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture
def temp_dir() -> Path:
    return _TMP / "temp"


def _ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *args], check=True)


@pytest.fixture(scope="session")
def sample_mp4(tmp_path_factory) -> Path:
    """A real 2-second video with sound."""
    p = tmp_path_factory.mktemp("media") / "sample.mp4"
    _ffmpeg("-f", "lavfi", "-i", "testsrc=size=320x180:rate=25", "-f", "lavfi", "-i", "sine=frequency=440", "-t", "2", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(p))
    return p


@pytest.fixture(scope="session")
def sample_mkv(sample_mp4, tmp_path_factory) -> Path:
    p = tmp_path_factory.mktemp("media") / "sample.mkv"
    _ffmpeg("-i", str(sample_mp4), "-c", "copy", str(p))
    return p


@pytest.fixture(scope="session")
def audio_only_mp4(tmp_path_factory) -> Path:
    """Valid MP4-family container, but with no video stream."""
    p = tmp_path_factory.mktemp("media") / "audio.m4a"
    _ffmpeg("-f", "lavfi", "-i", "sine=frequency=440", "-t", "2", "-c:a", "aac", str(p))
    return p
