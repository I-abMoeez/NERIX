import asyncio
import json
import math
import os
import shutil
import subprocess
import threading
import time
import uuid
import sys
from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import numpy as np
from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field


BASE_DIR = Path(os.getenv("NERIX_STORAGE", str(Path(__file__).parent / "storage"))).resolve()
UPLOAD_DIR = BASE_DIR / "uploads"
OUTPUT_DIR = BASE_DIR / "outputs"
RNNOISE_MODEL_FILE = Path(os.getenv(
    "NERIX_RNNOISE_MODEL",
    str(Path(__file__).parent / "models" / "sh.rnnn"),
)).resolve()
WHISPER_MODEL_NAME = os.getenv("NERIX_WHISPER_MODEL", "small")
MAX_UPLOAD_BYTES = int(os.getenv("NERIX_MAX_UPLOAD_BYTES", str(250 * 1024 * 1024)))
JOB_RETENTION_SECONDS = int(os.getenv("NERIX_JOB_RETENTION_SECONDS", str(24 * 60 * 60)))
ALLOWED_EXTENSIONS = {".mp4", ".mov", ".webm", ".mkv", ".avi", ".mp3", ".wav", ".m4a", ".aac"}
ALLOWED_MIME_PREFIXES = ("video/", "audio/")

UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="NERIX API", version="1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[origin.strip() for origin in os.getenv("NERIX_CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173").split(",")],
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)

jobs = {}
jobs_lock = threading.RLock()
rate_buckets = defaultdict(deque)
rate_lock = threading.Lock()
executor = ThreadPoolExecutor(max_workers=int(os.getenv("NERIX_WORKERS", "2")), thread_name_prefix="nerix")
whisper_model = None
whisper_model_lock = threading.Lock()
whisper_inference_lock = threading.Lock()


class ProcessRequest(BaseModel):
    mode: str = Field(pattern="^(clean|shorts|full)$")
    language: str = "Auto detect"
    subtitle_language: str = "English"
    clip_count: int = Field(default=5, ge=1, le=5)
    aspect_ratio: str = "9:16"
    noise_strength: int = Field(default=70, ge=0, le=100)
    voice_enhancement: bool = True


class TranscriptionRequest(BaseModel):
    language: Literal["auto", "en", "ur", "hi"] = "auto"


class UrlBody(BaseModel):
    url: str = Field(min_length=12, max_length=500)


def check_rate_limit(request: Request) -> None:
    now = time.monotonic()
    key = request.client.host if request.client else "unknown"
    window = 60
    limit = int(os.getenv("NERIX_UPLOAD_RATE_LIMIT", "10"))
    with rate_lock:
        bucket = rate_buckets[key]
        while bucket and now - bucket[0] > window:
            bucket.popleft()
        if len(bucket) >= limit:
            raise HTTPException(status_code=429, detail="Upload rate limit exceeded. Try again later.")
        bucket.append(now)


def run_process(command, timeout=None):
    completed = subprocess.run(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=timeout or int(os.getenv("NERIX_PROCESS_TIMEOUT_SECONDS", "900")),
    )
    if completed.returncode != 0:
        raise RuntimeError(completed.stderr[-4000:] or "Media processing failed.")


def validate_media(path: Path) -> dict:
    command = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "format=duration:stream=codec_type,width,height,avg_frame_rate,r_frame_rate",
        "-of",
        "json",
        str(path),
    ]
    completed = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=30)
    if completed.returncode != 0:
        raise RuntimeError("The file is not a valid or supported media file.")
    try:
        metadata = json.loads(completed.stdout)
        duration = float(metadata["format"]["duration"])
    except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
        raise RuntimeError("The media file has no readable duration.") from exc
    if duration <= 0:
        raise RuntimeError("The media file has no readable duration.")
    streams = metadata.get("streams", [])
    if not any(stream.get("codec_type") in ("audio", "video") for stream in streams):
        raise RuntimeError("The file contains no audio or video streams.")
    video_stream = next((stream for stream in streams if stream.get("codec_type") == "video"), None)
    has_audio = any(stream.get("codec_type") == "audio" for stream in streams)
    width = video_stream.get("width") if video_stream else None
    height = video_stream.get("height") if video_stream else None
    frame_rate = None
    if video_stream:
        try:
            frame_rate = float(Fraction(video_stream.get("avg_frame_rate") or video_stream.get("r_frame_rate", "")))
        except (ValueError, ZeroDivisionError):
            pass
    return {
        "duration": duration,
        "width": width,
        "height": height,
        "resolution": f"{width}x{height}" if width and height else None,
        "frame_rate": frame_rate,
        "has_video": video_stream is not None,
        "has_audio": has_audio,
    }


def prepare_media_assets(path: Path, job_dir: Path, metadata: dict) -> dict:
    timeout = int(os.getenv("NERIX_ASSET_TIMEOUT_SECONDS", "180"))
    assets = {}
    if metadata["has_audio"]:
        audio_path = job_dir / "audio.mp3"
        run_process([
            "ffmpeg", "-y", "-v", "error", "-i", str(path),
            "-map", "0:a:0", "-vn", "-c:a", "libmp3lame", "-q:a", "4", str(audio_path),
        ], timeout=timeout)
        assets["audio"] = str(audio_path)

    if metadata["has_video"]:
        thumbnail_path = job_dir / "thumbnail.jpg"
        preview_path = job_dir / "preview.mp4"
        run_process([
            "ffmpeg", "-y", "-v", "error", "-ss", f"{metadata['duration'] / 2:.3f}", "-i", str(path),
            "-frames:v", "1", "-vf", "scale='min(640,iw)':-2", "-q:v", "3", str(thumbnail_path),
        ], timeout=timeout)
        run_process([
            "ffmpeg", "-y", "-v", "error", "-i", str(path),
            "-t", f"{min(10.0, metadata['duration']):.3f}",
            "-map", "0:v:0", "-map", "0:a:0?",
            "-vf", "scale='min(640,iw)':-2", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30",
            "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", str(preview_path),
        ], timeout=timeout)
        assets.update({"thumbnail": str(thumbnail_path), "preview": str(preview_path)})
    return assets


def probe_duration(path: Path) -> float:
    completed = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=30,
    )
    if completed.returncode != 0:
        raise RuntimeError("Could not determine the media duration.")
    try:
        duration = float(json.loads(completed.stdout)["format"]["duration"])
    except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
        raise RuntimeError("Could not determine the media duration.") from exc
    if duration <= 0:
        raise RuntimeError("The media file has no readable duration.")
    return duration


def youtube_host(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower().removeprefix("www.")
    return host in {"youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be"} or host.endswith(".youtube.com")


def download_youtube(url: str, destination: Path) -> None:
    """Download one YouTube video to destination. Raises FileNotFoundError or RuntimeError."""
    timeout = int(os.getenv("NERIX_YOUTUBE_TIMEOUT_SECONDS", "300"))
    retries = int(os.getenv("NERIX_YOUTUBE_RETRIES", "2"))
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "yt_dlp",
            "--impersonate", "chrome",
            "-f", "b[height<=360][ext=mp4]/bv*[height<=360][ext=mp4]+ba[ext=m4a]/b[ext=mp4]/b",
            "--merge-output-format", "mp4",
            "--no-playlist",
            "--no-warnings",
            "--no-part",
            "--socket-timeout", "30",
            "--retries", str(retries),
            "--fragment-retries", str(retries),
            "--extractor-retries", str(retries),
            "--concurrent-fragments", "4",
            "--max-filesize", str(MAX_UPLOAD_BYTES),
            "-o", str(destination),
            url,
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=timeout,
    )
    if completed.returncode != 0:
        message = (completed.stderr or completed.stdout or "yt-dlp failed.").strip()
        raise RuntimeError(message[-800:])
    if not destination.is_file():
        produced = sorted(destination.parent.glob("source.*"))
        if not produced:
            raise RuntimeError("yt-dlp finished without a video file.")
        produced[0].replace(destination)
    if destination.stat().st_size > MAX_UPLOAD_BYTES:
        raise RuntimeError(f"That video is larger than the {MAX_UPLOAD_BYTES // 1024 // 1024} MB limit.")
    if destination.stat().st_size == 0:
        raise RuntimeError("The downloaded file is empty.")


def load_whisper_model():
    global whisper_model
    with whisper_model_lock:
        if whisper_model is None:
            from faster_whisper import WhisperModel

            whisper_model = WhisperModel(WHISPER_MODEL_NAME, device="cpu", compute_type="int8")
        return whisper_model


def decode_whisper_audio(path: str) -> np.ndarray:
    completed = subprocess.run(
        [
            "ffmpeg", "-nostdin", "-v", "error", "-i", path,
            "-map", "0:a:0", "-vn", "-ac", "1", "-ar", "16000",
            "-c:a", "pcm_f32le", "-f", "f32le", "pipe:1",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=int(os.getenv("NERIX_PROCESS_TIMEOUT_SECONDS", "900")),
    )
    if completed.returncode != 0:
        message = completed.stderr.decode("utf-8", errors="replace")
        raise RuntimeError(message[-4000:] or "Could not decode audio for transcription.")
    audio = np.frombuffer(completed.stdout, dtype="<f4")
    if audio.size == 0:
        raise RuntimeError("The uploaded video has no decodable audio for transcription.")
    return audio


def build_transcript_sentences(segments, duration: float) -> list:
    sentence_endings = (".", "?", "!", "۔", "؟", "।", "॥", "。", "！", "？")
    sentences = []

    def add_sentence(text, start, end, segment, probabilities):
        text = text.strip()
        if not text:
            return
        start = min(max(float(start), 0.0), duration)
        end = min(max(float(end), start), duration)
        avg_logprob = float(getattr(segment, "avg_logprob", 0.0))
        no_speech_prob = float(getattr(segment, "no_speech_prob", 0.0))
        confidence = (
            sum(probabilities) / len(probabilities)
            if probabilities
            else math.exp(max(-20.0, min(0.0, avg_logprob)))
        )
        sentences.append({
            "text": text,
            "start": round(start, 3),
            "end": round(end, 3),
            "confidence": round(confidence, 3),
            "uncertain": no_speech_prob > 0.6 or avg_logprob < -1.0 or confidence < 0.35,
        })

    for segment in segments:
        words = getattr(segment, "words", None) or []
        if not words:
            add_sentence(segment.text, segment.start, segment.end, segment, [])
            continue
        text = ""
        probabilities = []
        sentence_start = None
        sentence_end = segment.start
        for word in words:
            token = getattr(word, "word", "")
            if not token:
                continue
            word_start = getattr(word, "start", None)
            word_end = getattr(word, "end", None)
            word_start = segment.start if word_start is None else word_start
            word_end = word_start if word_end is None else word_end
            if sentence_start is None:
                sentence_start = word_start
            text += token
            sentence_end = word_end
            probability = getattr(word, "probability", None)
            if probability is not None:
                probabilities.append(float(probability))
            if token.rstrip().endswith(sentence_endings):
                add_sentence(text, sentence_start, sentence_end, segment, probabilities)
                text = ""
                probabilities = []
                sentence_start = None
        if text:
            add_sentence(text, sentence_start, sentence_end, segment, probabilities)
    return sentences


def transcribe_video(video_id: str, language: str) -> None:
    try:
        with jobs_lock:
            job = jobs[video_id]
            audio_path = job.get("audio")
            duration = job["metadata"]["duration"]
        if not audio_path or not Path(audio_path).is_file():
            raise RuntimeError("The uploaded video has no audio track to transcribe.")
        update_job(video_id, transcription_status="processing", transcription_error=None, updated_at=time.time())
        audio = decode_whisper_audio(audio_path)
        model = load_whisper_model()
        with whisper_inference_lock:
            raw_segments, info = model.transcribe(
                audio,
                language=None if language == "auto" else language,
                beam_size=5,
                vad_filter=True,
                word_timestamps=True,
                condition_on_previous_text=False,
            )
            sentences = build_transcript_sentences(raw_segments, duration)
        probability = getattr(info, "language_probability", None)
        transcript = {
            "language": info.language,
            "language_probability": round(float(probability), 3) if probability is not None else None,
            "text": " ".join(sentence["text"] for sentence in sentences),
            "sentences": sentences,
        }
        update_job(
            video_id,
            transcription_status="completed",
            transcription_language=info.language,
            transcript=transcript,
            updated_at=time.time(),
        )
    except Exception as exc:
        update_job(
            video_id,
            transcription_status="failed",
            transcription_error=str(exc),
            updated_at=time.time(),
        )


def update_job(job_id: str, **changes) -> None:
    with jobs_lock:
        jobs[job_id].update(changes)


def public_job(job_id: str) -> dict:
    with jobs_lock:
        job = jobs[job_id].copy()
    result = {
        "id": job_id,
        "status": job["status"],
        "mode": job["mode"],
        "created_at": job["created_at"],
        "updated_at": job["updated_at"],
        "download_url": None,
        "error": job["error"],
        "metadata": job.get("metadata"),
        "audio_url": f"/api/videos/{job_id}/audio" if job.get("audio") else None,
        "thumbnail_url": f"/api/videos/{job_id}/thumbnail" if job.get("thumbnail") else None,
        "preview_url": f"/api/videos/{job_id}/preview" if job.get("preview") else None,
        "cleaned_audio_url": f"/api/jobs/{job_id}/audio" if job.get("cleaned_audio") else None,
        "transcription_status": job.get("transcription_status", "not_started"),
    }
    if job["status"] == "completed":
        result["download_url"] = f"/api/jobs/{job_id}/download"
    return result


def process_job(job_id: str) -> None:
    with jobs_lock:
        job = jobs[job_id]
        source = Path(job["source"])
        mode = job["mode"]
        language = job["language"]
        subtitle_language = job["subtitle_language"]
        aspect_ratio = job["aspect_ratio"]
        clip_count = job["clip_count"]
        noise_strength = job["noise_strength"]
        voice_enhancement = job["voice_enhancement"]
    try:
        update_job(job_id, status="processing", updated_at=time.time())
        validate_media(source)

        output_dir = OUTPUT_DIR / job_id
        output_dir.mkdir(parents=True, exist_ok=True)
        cleaned = output_dir / "cleaned.mp4"
        final_output = output_dir / "nerix-output.mp4"

        if mode in ("clean", "full"):
            if not RNNOISE_MODEL_FILE.is_file():
                raise RuntimeError(f"RNNoise model file not found: {RNNOISE_MODEL_FILE}")
            model_path = str(RNNOISE_MODEL_FILE).replace("\\", "\\\\").replace(":", "\\:")
            filters = []
            if voice_enhancement:
                filters.append("highpass=f=80")
            filters.append(f"arnndn=m={model_path}:mix={noise_strength / 100:.2f}")
            if voice_enhancement:
                filters.extend(["lowpass=f=12000", "loudnorm"])
            run_process([
                "ffmpeg", "-y", "-v", "error", "-i", str(source),
                "-af", ",".join(filters),
                "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", str(cleaned),
            ])

        if mode in ("shorts", "full"):
            clip_source = cleaned if mode == "full" else source
            vf = "scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920"
            if aspect_ratio.startswith("16:9"):
                vf = "scale=1920:1080:force_original_aspect_ratio=increase,crop=1920:1080"
            elif aspect_ratio.startswith("1:1"):
                vf = "scale=1080:1080:force_original_aspect_ratio=increase,crop=1080:1080"
            media_duration = probe_duration(clip_source)
            segment_duration = min(30.0, media_duration)
            available = max(media_duration - segment_duration, 0.0)
            segment_files = []
            for index in range(clip_count):
                start = (available * index / max(clip_count - 1, 1)) if clip_count > 1 else 0.0
                segment = output_dir / f"clip-{index + 1}.mp4"
                run_process([
                    "ffmpeg", "-y", "-v", "error", "-ss", f"{start:.3f}", "-i", str(clip_source),
                    "-t", f"{segment_duration:.3f}", "-vf", vf, "-c:v", "libx264", "-preset", "veryfast",
                    "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(segment),
                ])
                segment_files.append(segment)
            if len(segment_files) == 1:
                shutil.move(str(segment_files[0]), str(final_output))
            else:
                concat_file = output_dir / "clips.txt"
                concat_file.write_text("".join(f"file '{segment.as_posix()}'\n" for segment in segment_files), encoding="utf-8")
                run_process([
                    "ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(concat_file),
                    "-c", "copy", "-movflags", "+faststart", str(final_output),
                ])
        else:
            shutil.move(str(cleaned), str(final_output))

        output_metadata = validate_media(final_output)
        cleaned_audio = None
        if output_metadata["has_audio"]:
            cleaned_audio_path = output_dir / "cleaned-audio.mp3"
            run_process([
                "ffmpeg", "-y", "-v", "error", "-i", str(final_output),
                "-map", "0:a:0", "-vn", "-c:a", "libmp3lame", "-q:a", "4", str(cleaned_audio_path),
            ])
            cleaned_audio = str(cleaned_audio_path)

        update_job(
            job_id,
            status="completed",
            output=str(final_output),
            cleaned_audio=cleaned_audio,
            language=language,
            subtitle_language=subtitle_language,
            updated_at=time.time(),
        )
    except Exception as exc:
        update_job(job_id, status="failed", error=str(exc), updated_at=time.time())


def cleanup_expired() -> None:
    cutoff = time.time() - JOB_RETENTION_SECONDS
    expired_ids = []
    with jobs_lock:
        for job_id, job in list(jobs.items()):
            if job["created_at"] < cutoff:
                expired_ids.append(job_id)
    for job_id in expired_ids:
        with jobs_lock:
            job = jobs.pop(job_id)
        for path in (job["source"], job.get("output")):
            if path:
                target = Path(path)
                if target.exists():
                    if target.is_dir():
                        shutil.rmtree(target, ignore_errors=True)
                    else:
                        target.unlink(missing_ok=True)
                        parent = target.parent
                        if parent != OUTPUT_DIR and parent != UPLOAD_DIR:
                            shutil.rmtree(parent, ignore_errors=True)


def cleanup_loop() -> None:
    while True:
        time.sleep(60 * 15)
        cleanup_expired()


@app.on_event("startup")
def start_cleanup() -> None:
    threading.Thread(target=cleanup_loop, name="nerix-cleanup", daemon=True).start()


def store_uploaded_job(job_id: str, destination: Path, metadata: dict, assets: dict) -> dict:
    now = time.time()
    with jobs_lock:
        jobs[job_id] = {
            "status": "uploaded",
            "mode": None,
            "source": str(destination),
            "output": None,
            "error": None,
            "language": "Auto detect",
            "subtitle_language": "English",
            "aspect_ratio": "9:16",
            "metadata": metadata,
            "transcription_status": "not_started",
            "transcription_requested_language": None,
            "transcription_language": None,
            "transcription_error": None,
            "transcript": None,
            **assets,
            "created_at": now,
            "updated_at": now,
        }
    return public_job(job_id)


@app.post("/api/videos/upload")
@app.post("/api/uploads", include_in_schema=False)
async def upload(request: Request, file: UploadFile = File(...)):
    check_rate_limit(request)
    if not file.filename:
        raise HTTPException(status_code=400, detail="A file name is required.")
    suffix = Path(file.filename).suffix.lower()
    if suffix not in ALLOWED_EXTENSIONS:
        raise HTTPException(status_code=415, detail="Unsupported file type.")
    if file.content_type and not (file.content_type.startswith(ALLOWED_MIME_PREFIXES)):
        raise HTTPException(status_code=415, detail="The upload is not video or audio.")

    job_id = str(uuid.uuid4())
    job_dir = UPLOAD_DIR / job_id
    job_dir.mkdir(parents=True)
    destination = job_dir / f"source{suffix}"
    written = 0
    try:
        with destination.open("wb") as output:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                written += len(chunk)
                if written > MAX_UPLOAD_BYTES:
                    raise HTTPException(status_code=413, detail=f"Upload exceeds the {MAX_UPLOAD_BYTES // 1024 // 1024} MB limit.")
                output.write(chunk)
    except Exception:
        shutil.rmtree(job_dir, ignore_errors=True)
        raise
    finally:
        await file.close()

    try:
        metadata = await asyncio.to_thread(validate_media, destination)
        assets = await asyncio.to_thread(prepare_media_assets, destination, job_dir, metadata)
    except (RuntimeError, subprocess.TimeoutExpired, OSError) as exc:
        shutil.rmtree(job_dir, ignore_errors=True)
        status = 500 if isinstance(exc, OSError) else 415
        detail = str(exc) if status == 415 else f"Could not prepare uploaded media: {exc}"
        raise HTTPException(status_code=status, detail=detail) from exc

    return store_uploaded_job(job_id, destination, metadata, assets)


@app.post("/api/videos/from-url")
async def import_from_url(request: Request, body: UrlBody):
    """Download one public YouTube video into the same job pipeline as an upload."""
    check_rate_limit(request)
    url = body.url.strip()
    if not url.startswith(("https://", "http://")):
        raise HTTPException(status_code=400, detail="Enter a valid http or https video URL.")
    if not youtube_host(url):
        raise HTTPException(status_code=400, detail="Paste a YouTube link (youtube.com, youtu.be, or a Shorts link).")

    job_id = str(uuid.uuid4())
    job_dir = UPLOAD_DIR / job_id
    job_dir.mkdir(parents=True)
    destination = job_dir / "source.mp4"

    now = time.time()
    with jobs_lock:
        jobs[job_id] = {
            "status": "importing",
            "mode": None,
            "source": None,
            "output": None,
            "error": None,
            "language": "Auto detect",
            "subtitle_language": "English",
            "aspect_ratio": "9:16",
            "metadata": None,
            "transcription_status": "not_started",
            "transcription_requested_language": None,
            "transcription_language": None,
            "transcription_error": None,
            "transcript": None,
            "created_at": now,
            "updated_at": now,
        }

    def import_in_background() -> None:
        try:
            download_youtube(url, destination)
            metadata = validate_media(destination)
            assets = prepare_media_assets(destination, job_dir, metadata)
            store_uploaded_job(job_id, destination, metadata, assets)
        except FileNotFoundError:
            shutil.rmtree(job_dir, ignore_errors=True)
            update_job(job_id, status="failed", error="yt-dlp is not installed.", updated_at=time.time())
        except subprocess.TimeoutExpired:
            shutil.rmtree(job_dir, ignore_errors=True)
            update_job(job_id, status="failed", error="The YouTube download timed out.", updated_at=time.time())
        except RuntimeError as exc:
            shutil.rmtree(job_dir, ignore_errors=True)
            update_job(job_id, status="failed", error=f"Could not import that video. {exc}", updated_at=time.time())
        except OSError as exc:
            shutil.rmtree(job_dir, ignore_errors=True)
            update_job(job_id, status="failed", error=f"Could not prepare the downloaded video: {exc}", updated_at=time.time())

    executor.submit(import_in_background)
    return public_job(job_id)


@app.get("/api/videos/{video_id}")
def get_video(video_id: str):
    with jobs_lock:
        if video_id not in jobs:
            raise HTTPException(status_code=404, detail="Video not found.")
    return public_job(video_id)


@app.post("/api/videos/{video_id}/transcribe")
def start_transcription(video_id: str, request: TranscriptionRequest):
    with jobs_lock:
        job = jobs.get(video_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Video not found.")
        if not job.get("audio"):
            raise HTTPException(status_code=422, detail="The uploaded video has no audio track to transcribe.")
        if job.get("transcription_status") in ("queued", "processing"):
            raise HTTPException(status_code=409, detail="Transcription is already in progress.")
        job.update({
            "transcription_status": "queued",
            "transcription_requested_language": request.language,
            "transcription_language": None,
            "transcription_error": None,
            "transcript": None,
            "updated_at": time.time(),
        })
    executor.submit(transcribe_video, video_id, request.language)
    return {
        "id": video_id,
        "status": "queued",
        "language": request.language,
    }


@app.get("/api/videos/{video_id}/transcript")
def get_transcript(video_id: str):
    with jobs_lock:
        job = jobs.get(video_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Video not found.")
        return {
            "id": video_id,
            "status": job.get("transcription_status", "not_started"),
            "requested_language": job.get("transcription_requested_language"),
            "language": job.get("transcription_language"),
            "transcript": job.get("transcript"),
            "error": job.get("transcription_error"),
        }


def video_asset(video_id: str, asset_key: str, media_type: str, filename: str):
    with jobs_lock:
        job = jobs.get(video_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Video not found.")
        asset_path = job.get(asset_key)
    if not asset_path or not Path(asset_path).is_file():
        raise HTTPException(status_code=404, detail="Media asset is not available.")
    return FileResponse(asset_path, media_type=media_type, filename=filename)


@app.get("/api/videos/{video_id}/audio")
def get_video_audio(video_id: str):
    return video_asset(video_id, "audio", "audio/mpeg", f"{video_id}.mp3")


@app.get("/api/videos/{video_id}/thumbnail")
def get_video_thumbnail(video_id: str):
    return video_asset(video_id, "thumbnail", "image/jpeg", f"{video_id}.jpg")


@app.get("/api/videos/{video_id}/preview")
def get_video_preview(video_id: str):
    return video_asset(video_id, "preview", "video/mp4", f"{video_id}-preview.mp4")


@app.post("/api/jobs/{job_id}/process")
def start_processing(job_id: str, request: ProcessRequest):
    with jobs_lock:
        if job_id not in jobs:
            raise HTTPException(status_code=404, detail="Job not found.")
        if jobs[job_id]["status"] in ("queued", "processing"):
            raise HTTPException(status_code=409, detail="This job is already being processed.")
        if jobs[job_id]["status"] == "completed":
            raise HTTPException(status_code=409, detail="This job is already completed.")
        jobs[job_id].update({
            "mode": request.mode,
            "language": request.language,
            "subtitle_language": request.subtitle_language,
            "clip_count": request.clip_count,
            "aspect_ratio": request.aspect_ratio,
            "noise_strength": request.noise_strength,
            "voice_enhancement": request.voice_enhancement,
            "status": "queued",
            "error": None,
            "updated_at": time.time(),
        })
    executor.submit(process_job, job_id)
    return public_job(job_id)


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str):
    with jobs_lock:
        if job_id not in jobs:
            raise HTTPException(status_code=404, detail="Job not found.")
    return public_job(job_id)


@app.get("/api/jobs/{job_id}/download")
def download_job(job_id: str):
    with jobs_lock:
        if job_id not in jobs:
            raise HTTPException(status_code=404, detail="Job not found.")
        job = jobs[job_id]
    if job["status"] != "completed" or not job["output"]:
        raise HTTPException(status_code=409, detail="The processed file is not ready.")
    output = Path(job["output"])
    if not output.is_file():
        raise HTTPException(status_code=404, detail="Processed file no longer exists.")
    return FileResponse(output, media_type="video/mp4", filename="nerix-output.mp4")


@app.get("/api/jobs/{job_id}/audio")
def download_job_audio(job_id: str):
    with jobs_lock:
        if job_id not in jobs:
            raise HTTPException(status_code=404, detail="Job not found.")
        job = jobs[job_id]
    if job["status"] != "completed" or not job.get("cleaned_audio"):
        raise HTTPException(status_code=409, detail="The processed audio is not ready.")
    audio = Path(job["cleaned_audio"])
    if not audio.is_file():
        raise HTTPException(status_code=404, detail="Processed audio no longer exists.")
    return FileResponse(audio, media_type="audio/mpeg", filename="nerix-cleaned-audio.mp3")


@app.get("/api/health")
def health():
    return {"status": "ok"}


@app.get("/", include_in_schema=False)
def backend_home():
    return RedirectResponse(url="/docs")


DIST_DIR = (Path(__file__).resolve().parent.parent / "dist").resolve()
if DIST_DIR.is_dir():
    app.mount("/", StaticFiles(directory=DIST_DIR, html=True), name="frontend")
