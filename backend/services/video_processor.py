"""
Video processing with FFmpeg / ffprobe.
Metadata, audio extract, thumbnail, preview, and invalid-file errors.
"""

import json
import subprocess
import uuid
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

UPLOAD_DIR = Path("uploads")
OUTPUT_DIR = Path("outputs")
THUMBNAIL_DIR = OUTPUT_DIR / "thumbnails"
AUDIO_DIR = OUTPUT_DIR / "audio"
PREVIEW_DIR = OUTPUT_DIR / "previews"

for d in (UPLOAD_DIR, OUTPUT_DIR, THUMBNAIL_DIR, AUDIO_DIR, PREVIEW_DIR):
    d.mkdir(parents=True, exist_ok=True)


class VideoProcessingError(Exception):
    def __init__(self, message: str, details: Optional[str] = None):
        self.message = message
        self.details = details
        super().__init__(message)


def _run_command(cmd: list[str], timeout: int = 120) -> Tuple[str, str]:
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as e:
        raise VideoProcessingError("Processing timed out") from e
    except FileNotFoundError as e:
        raise VideoProcessingError(
            "FFmpeg is not installed or not in PATH. "
            "Install it with: sudo apt install ffmpeg  (or brew install ffmpeg)"
        ) from e
    if result.returncode != 0:
        raise VideoProcessingError(
            "FFmpeg/ffprobe command failed",
            details=(result.stderr or result.stdout or "").strip(),
        )
    return result.stdout, result.stderr


def check_ffmpeg_installed() -> bool:
    try:
        subprocess.run(["ffmpeg", "-version"], capture_output=True, check=True)
        subprocess.run(["ffprobe", "-version"], capture_output=True, check=True)
        return True
    except (FileNotFoundError, subprocess.CalledProcessError):
        return False


def get_video_info(video_path: str | Path) -> Dict[str, Any]:
    video_path = Path(video_path)
    if not video_path.exists():
        raise VideoProcessingError(f"File not found: {video_path}")

    stdout, _ = _run_command(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_format",
            "-show_streams",
            "-of",
            "json",
            str(video_path),
        ]
    )
    try:
        data = json.loads(stdout)
    except json.JSONDecodeError as e:
        raise VideoProcessingError("Could not parse ffprobe output", details=str(e)) from e

    streams = data.get("streams") or []
    if not streams:
        raise VideoProcessingError("No streams found – file is not a valid video")

    video_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if video_stream is None and audio_stream is None:
        raise VideoProcessingError("No audio or video stream found in file")

    timing_stream = video_stream or audio_stream

    duration = None
    raw_duration = (data.get("format") or {}).get("duration") or timing_stream.get("duration")
    if raw_duration is not None:
        try:
            duration = float(raw_duration)
        except (TypeError, ValueError):
            duration = None

    fps = None
    if video_stream:
        rate = video_stream.get("avg_frame_rate") or video_stream.get("r_frame_rate")
        if rate and rate != "0/0" and "/" in str(rate):
            try:
                num, den = map(int, str(rate).split("/"))
                if den:
                    fps = round(num / den, 3)
            except (ValueError, ZeroDivisionError):
                fps = None

    fmt = data.get("format") or {}
    return {
        "duration_seconds": duration,
        "width": video_stream.get("width") if video_stream else None,
        "height": video_stream.get("height") if video_stream else None,
        "fps": fps,
        "video_codec": video_stream.get("codec_name") if video_stream else None,
        "audio_codec": audio_stream.get("codec_name") if audio_stream else None,
        "has_audio": audio_stream is not None,
        "format_name": fmt.get("format_name"),
        "size_bytes": int(fmt.get("size") or 0),
        "bit_rate": int(fmt.get("bit_rate") or 0),
    }


def extract_audio(
    video_path: str | Path,
    output_path: Optional[str | Path] = None,
    audio_format: str = "wav",
    sample_rate: int = 16000,
) -> Path:
    video_path = Path(video_path)
    if not video_path.exists():
        raise VideoProcessingError(f"File not found: {video_path}")

    info = get_video_info(video_path)
    if not info["has_audio"]:
        raise VideoProcessingError("Video has no audio track")

    if output_path is None:
        output_path = AUDIO_DIR / f"{video_path.stem}_{uuid.uuid4().hex[:8]}.{audio_format}"
    else:
        output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    if audio_format == "wav":
        cmd = [
            "ffmpeg",
            "-y",
            "-i",
            str(video_path),
            "-vn",
            "-acodec",
            "pcm_s16le",
            "-ar",
            str(sample_rate),
            "-ac",
            "1",
            str(output_path),
        ]
    elif audio_format == "mp3":
        cmd = [
            "ffmpeg",
            "-y",
            "-i",
            str(video_path),
            "-vn",
            "-acodec",
            "libmp3lame",
            "-b:a",
            "192k",
            str(output_path),
        ]
    else:
        cmd = ["ffmpeg", "-y", "-i", str(video_path), "-vn", str(output_path)]

    _run_command(cmd, timeout=300)
    if not output_path.exists() or output_path.stat().st_size == 0:
        raise VideoProcessingError("Audio extraction produced an empty file")
    return output_path


def generate_thumbnail(
    video_path: str | Path,
    output_path: Optional[str | Path] = None,
    time_seconds: float = 1.0,
    width: int = 320,
) -> Path:
    video_path = Path(video_path)
    if not video_path.exists():
        raise VideoProcessingError(f"File not found: {video_path}")

    if output_path is None:
        output_path = THUMBNAIL_DIR / f"{video_path.stem}_{uuid.uuid4().hex[:8]}.jpg"
    else:
        output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    _run_command(
        [
            "ffmpeg",
            "-y",
            "-ss",
            str(time_seconds),
            "-i",
            str(video_path),
            "-vframes",
            "1",
            "-vf",
            f"scale={width}:-1",
            "-q:v",
            "2",
            str(output_path),
        ],
        timeout=60,
    )
    if not output_path.exists() or output_path.stat().st_size == 0:
        raise VideoProcessingError("Thumbnail generation failed – empty output")
    return output_path


def generate_preview(
    video_path: str | Path,
    output_path: Optional[str | Path] = None,
    max_duration: float = 10.0,
    width: int = 480,
) -> Path:
    video_path = Path(video_path)
    if output_path is None:
        output_path = PREVIEW_DIR / f"{video_path.stem}_{uuid.uuid4().hex[:8]}_preview.mp4"
    else:
        output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    _run_command(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(video_path),
            "-t",
            str(max_duration),
            "-vf",
            f"scale={width}:-2",
            "-c:v",
            "libx264",
            "-preset",
            "fast",
            "-crf",
            "28",
            "-c:a",
            "aac",
            "-b:a",
            "96k",
            "-movflags",
            "+faststart",
            "-threads",
            "4",
            str(output_path),
        ],
        timeout=180,
    )
    if not output_path.exists() or output_path.stat().st_size == 0:
        raise VideoProcessingError("Preview generation failed – empty output")
    return output_path


def process_video(
    video_path: str | Path,
    extract_audio_flag: bool = True,
    generate_thumb: bool = True,
    generate_preview_flag: bool = False,
) -> Dict[str, Any]:
    video_path = Path(video_path)
    result: Dict[str, Any] = {
        "original_path": str(video_path),
        "info": None,
        "audio_path": None,
        "thumbnail_path": None,
        "preview_path": None,
        "success": False,
        "error": None,
    }
    try:
        info = get_video_info(video_path)
        result["info"] = info
        if extract_audio_flag and info["has_audio"]:
            result["audio_path"] = str(extract_audio(video_path))
        if generate_thumb:
            t = 1.0
            if info["duration_seconds"] and info["duration_seconds"] > 3:
                t = min(1.0, info["duration_seconds"] * 0.1)
            result["thumbnail_path"] = str(generate_thumbnail(video_path, time_seconds=t))
        if generate_preview_flag:
            result["preview_path"] = str(generate_preview(video_path))
        result["success"] = True
    except VideoProcessingError as e:
        result["error"] = e.message
        if e.details:
            result["error_details"] = e.details
    except Exception as e:
        result["error"] = f"Unexpected error: {e}"
    return result
