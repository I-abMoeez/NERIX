"""Temporary storage for uploaded videos.

Layout:   <TEMP_DIR>/<video_id>.<ext>     the video (named by us; the client's file name is never used on disk)
          <TEMP_DIR>/<video_id>.json      its metadata/status
"""
import json
import os
import time
import uuid
from pathlib import Path

from app.config import get_settings


def temp_dir() -> Path:
    path = get_settings().temp_dir.resolve()
    path.mkdir(parents=True, exist_ok=True)
    return path


def new_video_id() -> str:
    return str(uuid.uuid4())


def video_file_path(video_id: str, extension: str) -> Path:
    uuid.UUID(video_id)  # raises ValueError for anything that isn't a UUID -> no path tricks possible
    return temp_dir() / f"{video_id}.{extension}"


def _meta_path(video_id: str) -> Path:
    uuid.UUID(video_id)
    return temp_dir() / f"{video_id}.json"


def save_metadata(video_id: str, data: dict) -> None:
    """Write atomically so a reader never sees a half-written file."""
    final = _meta_path(video_id)
    tmp = final.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(tmp, final)


def load_metadata(video_id: str) -> dict | None:
    path = _meta_path(video_id)
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def delete_quietly(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def cleanup_old_uploads() -> int:
    """Delete files older than TEMP_TTL_HOURS. Called once at server start."""
    cutoff = time.time() - get_settings().temp_ttl_hours * 3600
    removed = 0
    for item in temp_dir().iterdir():
        if item.is_file() and item.stat().st_mtime < cutoff:
            delete_quietly(item)
            removed += 1
    return removed
