"""Check that an uploaded file really is a video, not just named like one.

Three layers, cheapest first:
  1. extension is on the allow-list            (done in the router)
  2. the first bytes match that format family   (sniff_family)
  3. ffprobe parses it and finds a video stream (probe)  <- the definitive check
"""
import json
import subprocess
from dataclasses import dataclass

from app.config import get_settings


class ValidationError(Exception):
    """A user-presentable rejection. `status_code` is the HTTP status to answer with."""

    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.message = message


@dataclass
class MediaInfo:
    duration_sec: float
    width: int | None
    height: int | None
    has_audio: bool


# Which container family each allowed extension belongs to.
EXTENSION_FAMILY = {"mp4": "iso", "m4v": "iso", "mov": "iso", "webm": "ebml", "mkv": "ebml", "avi": "riff"}

_ISO_BOX_TYPES = (b"ftyp", b"moov", b"mdat", b"wide", b"free", b"skip")


def sniff_family(head: bytes) -> str | None:
    """Identify the container from the file's first bytes ("magic numbers")."""
    if len(head) >= 8 and head[4:8] in _ISO_BOX_TYPES:
        return "iso"  # MP4 / MOV / M4V
    if head[:4] == b"\x1a\x45\xdf\xa3":
        return "ebml"  # WebM / Matroska (MKV)
    if head[:4] == b"RIFF" and head[8:12] == b"AVI ":
        return "riff"  # AVI
    return None


def _family_from_ffprobe(format_name: str) -> str | None:
    names = set(format_name.split(","))
    if names & {"mp4", "mov"}:
        return "iso"
    if names & {"matroska", "webm"}:
        return "ebml"
    if "avi" in names:
        return "riff"
    return None


def probe(path) -> tuple[MediaInfo, str | None]:
    settings = get_settings()
    cmd = [settings.ffprobe_bin, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    except FileNotFoundError:
        raise ValidationError(503, "The server can't verify videos because FFmpeg (ffprobe) is not installed.") from None
    except subprocess.TimeoutExpired:
        raise ValidationError(422, "The file took too long to analyse and was rejected.") from None
    if proc.returncode != 0:
        raise ValidationError(422, "This file is not a valid, readable video.")
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError:
        raise ValidationError(422, "This file is not a valid, readable video.") from None

    streams = data.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")), None)
    if video is None:
        raise ValidationError(422, "No video stream found in this file.")
    try:
        duration = float(data.get("format", {}).get("duration") or video.get("duration") or 0)
    except (TypeError, ValueError):
        duration = 0.0
    if duration <= 0:
        raise ValidationError(422, "Could not determine the video's duration.")

    info = MediaInfo(
        duration_sec=round(duration, 3),
        width=int(video["width"]) if video.get("width") else None,
        height=int(video["height"]) if video.get("height") else None,
        has_audio=any(s.get("codec_type") == "audio" for s in streams),
    )
    return info, _family_from_ffprobe(data.get("format", {}).get("format_name", ""))


def validate_media(path, extension: str) -> MediaInfo:
    """Run layers 2 and 3. Raises ValidationError if the file should be rejected."""
    settings = get_settings()
    expected = EXTENSION_FAMILY[extension]

    with open(path, "rb") as fh:
        head = fh.read(16)
    sniffed = sniff_family(head)
    if sniffed is None:
        raise ValidationError(415, "The file's contents don't look like a supported video format.")
    if sniffed != expected:
        raise ValidationError(415, f"The file's contents don't match its '.{extension}' extension.")

    info, probed_family = probe(path)
    if probed_family != expected:
        raise ValidationError(415, f"The file's contents don't match its '.{extension}' extension.")
    if info.duration_sec > settings.max_duration_sec:
        raise ValidationError(422, f"Video is {info.duration_sec / 60:.0f} min long; the limit is {settings.max_duration_sec // 60} min.")
    return info
