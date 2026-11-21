"""Response models: this is the contract the React frontend relies on."""
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

# "uploaded" = stored and validated, waiting to be processed. Later tasks add processing / completed / failed.
VideoStatus = Literal["uploaded", "processing", "completed", "failed"]

from pydantic import BaseModel, Field
class ClipTimestamp(BaseModel):
    start_seconds: float = Field(ge=0)
    end_seconds: float | None = Field(default=None, gt=0)
class CreateJobRequest(BaseModel):
    video_id: str = Field(min_length=1, max_length=100)
    project_name: str = Field(default="Untitled project", max_length=200)
    project_metadata: dict = Field(default_factory=dict)
    clip_timestamps: list[ClipTimestamp] = Field(default_factory=list, max_length=100)
    options: dict = Field(default_factory=dict)

class VideoOut(BaseModel):
    video_id: str
    status: VideoStatus
    original_filename: str
    extension: str
    size_bytes: int
    duration_sec: float
    width: int | None
    height: int | None
    has_audio: bool
    created_at: datetime
    source_type: Literal["upload", "url"] = "upload"
    source_url: str | None = None  # for links: scheme://host/path (query string removed on purpose)


class FromUrlRequest(BaseModel):
    url: str = Field(min_length=8, max_length=2048, description="Direct link to a video file, e.g. https://cdn.example.com/clip.mp4")
