import uuid

from app.config import get_settings
from tests.conftest import needs_ffmpeg

URL = "/api/videos/upload"


def post(client, name, content, ctype="video/mp4"):
    return client.post(URL, files={"file": (name, content, ctype)})


@needs_ffmpeg
def test_upload_valid_mp4_returns_id_and_status(client, sample_mp4, temp_dir):
    r = post(client, "My Holiday.mp4", sample_mp4.read_bytes())
    assert r.status_code == 201, r.text
    body = r.json()
    uuid.UUID(body["video_id"])  # a real UUID
    assert body["status"] == "uploaded"
    assert body["original_filename"] == "My Holiday.mp4"
    assert (body["width"], body["height"], body["has_audio"]) == (320, 180, True)
    assert 1.5 < body["duration_sec"] < 2.5
    # stored under OUR name, not the client's
    assert (temp_dir / f"{body['video_id']}.mp4").is_file()
    assert not (temp_dir / "My Holiday.mp4").exists()


@needs_ffmpeg
def test_every_upload_gets_a_unique_id(client, sample_mp4):
    ids = {post(client, "a.mp4", sample_mp4.read_bytes()).json()["video_id"] for _ in range(3)}
    assert len(ids) == 3


@needs_ffmpeg
def test_status_can_be_fetched_later(client, sample_mp4):
    vid = post(client, "a.mp4", sample_mp4.read_bytes()).json()["video_id"]
    r = client.get(f"/api/videos/{vid}")
    assert r.status_code == 200 and r.json()["status"] == "uploaded"
    assert client.get(f"/api/videos/{uuid.uuid4()}").status_code == 404
    assert client.get("/api/videos/not-a-uuid").status_code == 422


@needs_ffmpeg
def test_other_allowed_format_mkv(client, sample_mkv):
    r = post(client, "clip.mkv", sample_mkv.read_bytes(), "video/x-matroska")
    assert r.status_code == 201 and r.json()["extension"] == "mkv"


def test_rejects_disallowed_extension(client):
    r = post(client, "virus.exe", b"MZ\x90\x00 not a video")
    assert r.status_code == 415 and "Unsupported" in r.json()["detail"]
    assert post(client, "noextension", b"x").status_code == 415


def test_rejects_fake_video_with_video_extension(client, temp_dir):
    before = set(temp_dir.glob("*"))
    r = post(client, "fake.mp4", b"This is just a text file renamed to .mp4 " * 20)
    assert r.status_code == 415 and "don't look like" in r.json()["detail"]
    assert set(temp_dir.glob("*")) == before  # rejected file was deleted


@needs_ffmpeg
def test_rejects_extension_that_does_not_match_contents(client, sample_mkv):
    r = post(client, "really-a-mkv.mp4", sample_mkv.read_bytes())
    assert r.status_code == 415 and "don't match" in r.json()["detail"]


@needs_ffmpeg
def test_rejects_valid_container_without_video(client, audio_only_mp4):
    r = post(client, "song.mp4", audio_only_mp4.read_bytes())
    assert r.status_code == 422 and "No video stream" in r.json()["detail"]


@needs_ffmpeg
def test_rejects_truncated_corrupt_video(client, sample_mp4):
    r = post(client, "broken.mp4", sample_mp4.read_bytes()[:40])
    assert r.status_code in (415, 422)


def test_rejects_empty_file(client):
    assert post(client, "empty.mp4", b"").status_code == 400


def test_rejects_too_large(client, monkeypatch, temp_dir):
    monkeypatch.setattr(get_settings(), "max_upload_mb", 1)
    before = set(temp_dir.glob("*"))
    # 1.5 MB: passes the early Content-Length check, so the streaming counter must catch it
    r = post(client, "big.mp4", b"\x00\x00\x00\x18ftypmp42" + b"0" * (1_500_000))
    assert r.status_code == 413
    # 5 MB: rejected immediately from the declared size
    assert post(client, "huge.mp4", b"0" * 5_000_000).status_code == 413
    assert set(temp_dir.glob("*")) == before


@needs_ffmpeg
def test_rejects_too_long(client, sample_mp4, monkeypatch):
    monkeypatch.setattr(get_settings(), "max_duration_sec", 1)
    assert post(client, "a.mp4", sample_mp4.read_bytes()).status_code == 422


@needs_ffmpeg
def test_path_traversal_filename_is_harmless(client, sample_mp4, temp_dir):
    r = post(client, "../../../etc/evil.mp4", sample_mp4.read_bytes())
    assert r.status_code == 201
    body = r.json()
    assert body["original_filename"] == "evil.mp4"
    assert (temp_dir / f"{body['video_id']}.mp4").is_file()


def test_health_reports_ffprobe(client):
    assert "ffprobe" in client.get("/api/health").json()


def test_cors_allows_react_origin(client):
    r = client.options(URL, headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "POST"})
    assert r.headers.get("access-control-allow-origin") == "http://localhost:5173"
