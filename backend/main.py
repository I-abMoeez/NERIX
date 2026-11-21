"""
NERIX transcription and important-moment detection.
Upload a video, transcribe it, then review proposed clip timestamps.
No clip is exported.
"""

import shutil
import uuid
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, File, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel

from services.moments import load_moments, propose_clips, save_moments
from services.transcriber import (
    SUPPORTED_LANGUAGES,
    load_transcript,
    transcribe_video,
    whisper_available,
)
from services.video_processor import UPLOAD_DIR, check_ffmpeg_installed, process_video

app = FastAPI(
    title="NERIX Important Moments",
    description="Transcription plus proposed clip timestamps. Nothing is exported.",
    version="0.4.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

videos: dict[str, dict] = {}


class UploadResponse(BaseModel):
    video_id: str
    success: bool
    info: Optional[dict] = None
    audio_path: Optional[str] = None
    thumbnail_path: Optional[str] = None
    error: Optional[str] = None
    error_details: Optional[str] = None


class TranscriptResponse(BaseModel):
    video_id: str
    success: bool
    transcript: Optional[dict] = None
    error: Optional[str] = None
    error_details: Optional[str] = None


class MomentsResponse(BaseModel):
    video_id: str
    success: bool
    moments: Optional[dict] = None
    error: Optional[str] = None


@app.on_event("startup")
async def startup_event():
    print("FFmpeg ready:" if check_ffmpeg_installed() else "FFmpeg missing.", check_ffmpeg_installed())
    print("faster-whisper ready:" if whisper_available() else "faster-whisper not installed.", whisper_available())


@app.get("/")
async def root():
    return {
        "service": "NERIX Important Moments",
        "languages": SUPPORTED_LANGUAGES,
        "ffmpeg": check_ffmpeg_installed(),
        "faster_whisper": whisper_available(),
        "endpoints": [
            "POST /upload",
            "POST /transcribe/{video_id}?language=auto|en|ur|hi",
            "GET /transcript/{video_id}",
            "POST /moments/{video_id}",
            "GET /moments/{video_id}",
            "GET /audio/{video_id}",
            "GET /health",
        ],
    }


@app.get("/health")
async def health():
    return {
        "status": "healthy",
        "ffmpeg": check_ffmpeg_installed(),
        "faster_whisper": whisper_available(),
        "videos": len(videos),
        "languages": list(SUPPORTED_LANGUAGES),
    }


@app.post("/upload", response_model=UploadResponse)
async def upload_video(file: UploadFile = File(...)):
    if not file.filename:
        raise HTTPException(status_code=400, detail="No filename provided")

    allowed = {".mp4", ".mov", ".avi", ".mkv", ".webm", ".m4v", ".wav", ".mp3", ".m4a"}
    ext = Path(file.filename).suffix.lower()
    if ext not in allowed:
        raise HTTPException(status_code=400, detail=f"Unsupported type '{ext}'")

    video_id = str(uuid.uuid4())
    save_path = UPLOAD_DIR / f"{video_id}{ext}"
    try:
        with open(save_path, "wb") as buffer:
            shutil.copyfileobj(file.file, buffer)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to save: {e}") from e
    finally:
        await file.close()

    if ext in {".wav", ".mp3", ".m4a"}:
        from services.video_processor import get_video_info

        try:
            info = get_video_info(save_path)
        except Exception as e:
            save_path.unlink(missing_ok=True)
            return UploadResponse(video_id=video_id, success=False, error=str(e))
        videos[video_id] = {
            "path": str(save_path),
            "original_name": file.filename,
            "info": info,
            "audio_path": str(save_path),
            "thumbnail_path": None,
            "transcript": None,
        }
        return UploadResponse(video_id=video_id, success=True, info=info, audio_path=str(save_path))

    result = process_video(save_path, extract_audio_flag=True, generate_thumb=True)
    if not result["success"]:
        save_path.unlink(missing_ok=True)
        return UploadResponse(
            video_id=video_id,
            success=False,
            error=result.get("error"),
            error_details=result.get("error_details"),
        )

    videos[video_id] = {
        "path": str(save_path),
        "original_name": file.filename,
        "info": result["info"],
        "audio_path": result.get("audio_path"),
        "thumbnail_path": result.get("thumbnail_path"),
        "transcript": None,
    }
    return UploadResponse(
        video_id=video_id,
        success=True,
        info=result["info"],
        audio_path=result.get("audio_path"),
        thumbnail_path=result.get("thumbnail_path"),
    )


@app.post("/transcribe/{video_id}", response_model=TranscriptResponse)
async def transcribe(
    video_id: str,
    language: str = Query("auto", description="auto, en, ur, or hi"),
    model: str = Query("base", description="tiny, base, small, or medium"),
):
    if video_id not in videos:
        raise HTTPException(status_code=404, detail="Video not found. Upload first.")
    if model not in {"tiny", "base", "small", "medium", "large-v3"}:
        raise HTTPException(status_code=400, detail="model must be tiny, base, small, medium, or large-v3")

    entry = videos[video_id]
    result = transcribe_video(
        entry["path"],
        language=language,
        model_size=model,
        video_id=video_id,
    )
    if not result["success"]:
        return TranscriptResponse(
            video_id=video_id,
            success=False,
            error=result.get("error"),
            error_details=result.get("error_details"),
        )

    entry["transcript"] = result["transcript"]
    entry["transcript_path"] = result["transcript_path"]
    if result.get("audio_path"):
        entry["audio_path"] = result["audio_path"]

    return TranscriptResponse(video_id=video_id, success=True, transcript=result["transcript"])


@app.get("/transcript/{video_id}")
async def get_transcript(video_id: str):
    if video_id in videos and videos[video_id].get("transcript"):
        return {"video_id": video_id, "transcript": videos[video_id]["transcript"]}
    stored = load_transcript(video_id)
    if stored is None:
        raise HTTPException(status_code=404, detail="Transcript not found. Call /transcribe first.")
    return {"video_id": video_id, "transcript": stored}


def _transcript_for(video_id: str) -> dict:
    if video_id in videos and videos[video_id].get("transcript"):
        return videos[video_id]["transcript"]
    stored = load_transcript(video_id)
    if stored is None:
        raise HTTPException(status_code=404, detail="Transcript not found. Call /transcribe first.")
    return stored


@app.post("/moments/{video_id}", response_model=MomentsResponse)
async def create_moments(
    video_id: str,
    top: int = Query(8, ge=1, le=20),
    use_cues: bool = Query(True, description="Use scene changes and audio energy when available"),
):
    """
    Rank important moments and return proposed clip start/end times.
    Does not cut or export a video.
    """
    transcript = _transcript_for(video_id)
    entry = videos.get(video_id, {})
    moments = propose_clips(
        transcript,
        video_path=entry.get("path"),
        audio_path=entry.get("audio_path"),
        top=top,
        use_cues=use_cues,
    )
    save_moments(video_id, moments)
    if video_id in videos:
        videos[video_id]["moments"] = moments
    return MomentsResponse(video_id=video_id, success=True, moments=moments)


@app.get("/moments/{video_id}")
async def get_moments(video_id: str):
    if video_id in videos and videos[video_id].get("moments"):
        return {"video_id": video_id, "moments": videos[video_id]["moments"]}
    stored = load_moments(video_id)
    if stored is None:
        raise HTTPException(status_code=404, detail="No proposals yet. Call POST /moments first.")
    return {"video_id": video_id, "moments": stored}


@app.get("/audio/{video_id}")
async def download_audio(video_id: str):
    if video_id not in videos:
        raise HTTPException(status_code=404, detail="Video not found")
    path = videos[video_id].get("audio_path")
    if not path or not Path(path).exists():
        raise HTTPException(status_code=404, detail="Audio not available")
    return FileResponse(path, media_type="audio/wav", filename=f"{video_id}.wav")


@app.get("/info/{video_id}")
async def get_info(video_id: str):
    if video_id not in videos:
        raise HTTPException(status_code=404, detail="Video not found")
    entry = videos[video_id]
    transcript = entry.get("transcript") or {}
    moments = entry.get("moments") or {}
    return {
        "video_id": video_id,
        "original_name": entry["original_name"],
        "info": entry["info"],
        "language": transcript.get("language"),
        "sentence_count": transcript.get("sentence_count"),
        "proposed_clips": moments.get("proposed_count"),
    }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)
