"""The ONE processing pipeline shared by file uploads and video links.

Whatever way a video arrives, it is saved to temporary storage first, then goes through `ingest_file`:
   validate (signature + ffprobe + duration)  ->  build the record  ->  save its metadata/status.
"""
import re
from datetime import datetime, timezone
from pathlib import Path

from app.services import storage
from app.services.media_validation import validate_media


def display_name(filename: str | None) -> str:
    """A client-supplied name made safe to show/store as TEXT. It is never used as a path on disk."""
    name = Path((filename or "").replace("\\", "/")).name
    return re.sub(r"[\x00-\x1f\x7f]", "", name)[:255] or "video"


def ingest_file(
    *, video_id: str, path: Path, extension: str, original_filename: str, size_bytes: int, source_type: str = "upload", source_url: str | None = None
) -> dict:
    """Validate a saved file and register it. Raises ValidationError if it must be rejected."""
    info = validate_media(path, extension)
    record = {
        "video_id": video_id,
        "status": "uploaded",
        "original_filename": original_filename,
        "extension": extension,
        "size_bytes": size_bytes,
        "duration_sec": info.duration_sec,
        "width": info.width,
        "height": info.height,
        "has_audio": info.has_audio,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "source_type": source_type,
        "source_url": source_url,
    }
    storage.save_metadata(video_id, record)
    return record
