"""
Multilingual transcription with faster-whisper.
Languages: English (en), Urdu (ur), Hindi (hi), or auto-detect.
Each sentence is stored with start and end timestamps.
Unclear or unrecognized speech is kept and flagged, not dropped.
"""

from __future__ import annotations

import json
import os
import subprocess
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np

from .video_processor import (
    OUTPUT_DIR,
    VideoProcessingError,
    extract_audio,
    get_video_info,
)

TRANSCRIPT_DIR = OUTPUT_DIR / "transcripts"
TRANSCRIPT_DIR.mkdir(parents=True, exist_ok=True)

SUPPORTED_LANGUAGES = {
    "en": "English",
    "ur": "Urdu",
    "hi": "Hindi",
}

# Segments at or beyond these thresholds are marked unclear.
NO_SPEECH_UNCLEAR = 0.60
LOGPROB_UNCLEAR = -1.0
MIN_TEXT_CHARS = 1

_model = None
_model_name: Optional[str] = None


def whisper_available() -> bool:
    try:
        import faster_whisper  # noqa: F401
        return True
    except ImportError:
        return False


def _get_model(model_size: str = "base"):
    global _model, _model_name
    if _model is not None and _model_name == model_size:
        return _model
    try:
        from faster_whisper import WhisperModel
    except ImportError as e:
        raise VideoProcessingError(
            "faster-whisper is not installed. "
            "Install with: pip install faster-whisper"
        ) from e
    # int8 keeps CPU memory low and still gives usable timestamps.
    _model = WhisperModel(model_size, device="cpu", compute_type="int8")
    _model_name = model_size
    return _model


def _decode_audio(audio_path: Path) -> np.ndarray:
    try:
        completed = subprocess.run(
            [
                "ffmpeg", "-nostdin", "-v", "error", "-i", str(audio_path),
                "-map", "0:a:0", "-vn", "-ac", "1", "-ar", "16000",
                "-c:a", "pcm_f32le", "-f", "f32le", "pipe:1",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=int(os.getenv("NERIX_PROCESS_TIMEOUT_SECONDS", "900")),
        )
    except FileNotFoundError as e:
        raise VideoProcessingError("FFmpeg is not installed or not in PATH.") from e
    except subprocess.TimeoutExpired as e:
        raise VideoProcessingError("Audio decoding timed out.") from e

    if completed.returncode != 0:
        details = completed.stderr.decode("utf-8", errors="replace").strip()
        raise VideoProcessingError("Could not decode audio for transcription.", details=details)
    audio = np.frombuffer(completed.stdout, dtype="<f4")
    if audio.size == 0:
        raise VideoProcessingError("The uploaded video has no decodable audio.")
    return audio


def _normalize_language(language: Optional[str]) -> Optional[str]:
    if language is None:
        return None
    code = language.strip().lower()
    if code in ("", "auto", "detect"):
        return None
    aliases = {
        "english": "en",
        "urdu": "ur",
        "hindi": "hi",
    }
    code = aliases.get(code, code)
    if code not in SUPPORTED_LANGUAGES:
        raise VideoProcessingError(
            f"Unsupported language '{language}'. "
            f"Use auto, en, ur, or hi."
        )
    return code


def _is_unclear(text: str, avg_logprob: float, no_speech_prob: float) -> bool:
    cleaned = (text or "").strip()
    if len(cleaned) < MIN_TEXT_CHARS:
        return True
    if no_speech_prob >= NO_SPEECH_UNCLEAR:
        return True
    if avg_logprob <= LOGPROB_UNCLEAR:
        return True
    return False


def _sentence_from_segment(segment) -> Dict[str, Any]:
    text = (segment.text or "").strip()
    avg_logprob = float(getattr(segment, "avg_logprob", 0.0) or 0.0)
    no_speech_prob = float(getattr(segment, "no_speech_prob", 0.0) or 0.0)
    unclear = _is_unclear(text, avg_logprob, no_speech_prob)
    note = None
    if unclear:
        if not text:
            note = "No words recognized in this span."
        elif no_speech_prob >= NO_SPEECH_UNCLEAR:
            note = "Likely silence or non-speech. Text may be wrong."
        else:
            note = "Low confidence. Speech was unclear or not recognized well."
    return {
        "start": round(float(segment.start), 3),
        "end": round(float(segment.end), 3),
        "text": text,
        "unclear": unclear,
        "note": note,
        "avg_logprob": round(avg_logprob, 4),
        "no_speech_prob": round(no_speech_prob, 4),
    }


def transcribe_audio(
    audio_path: str | Path,
    language: Optional[str] = None,
    model_size: str = "base",
) -> Dict[str, Any]:
    """
    Transcribe a WAV/audio file.
    language: None or "auto" detects the language. Otherwise en, ur, or hi.
    """
    audio_path = Path(audio_path)
    if not audio_path.exists():
        raise VideoProcessingError(f"Audio file not found: {audio_path}")

    requested = _normalize_language(language)
    audio = _decode_audio(audio_path)
    model = _get_model(model_size)

    segments_iter, info = model.transcribe(
        audio,
        language=requested,
        task="transcribe",
        vad_filter=True,
        beam_size=5,
        word_timestamps=False,
        condition_on_previous_text=True,
    )

    sentences: List[Dict[str, Any]] = []
    for segment in segments_iter:
        # Skip pure padding that has no time span.
        if float(segment.end) <= float(segment.start):
            continue
        sentences.append(_sentence_from_segment(segment))

    detected = (info.language or "").lower()
    detected_name = SUPPORTED_LANGUAGES.get(detected, detected or "unknown")
    probability = float(getattr(info, "language_probability", 0.0) or 0.0)

    warning = None
    if not sentences:
        warning = "No speech was recognized. The audio may be silent, too noisy, or not one of the supported languages."
    elif all(s["unclear"] for s in sentences):
        warning = "Speech was detected but every sentence is low confidence. Try a larger model (small or medium) or pick the language explicitly."
    elif requested is None and detected not in SUPPORTED_LANGUAGES:
        warning = (
            f"Detected language '{detected_name}' is outside English, Urdu, and Hindi. "
            "Re-run with language=en, ur, or hi if you know which one it is."
        )
    elif requested is None and probability < 0.5:
        warning = "Language detection is uncertain. Set language to en, ur, or hi and transcribe again."

    return {
        "requested_language": requested or "auto",
        "language": detected,
        "language_name": detected_name,
        "language_probability": round(probability, 4),
        "duration_seconds": round(float(getattr(info, "duration", 0.0) or 0.0), 3),
        "model": model_size,
        "sentence_count": len(sentences),
        "unclear_count": sum(1 for s in sentences if s["unclear"]),
        "sentences": sentences,
        "warning": warning,
    }


def save_transcript(video_id: str, transcript: Dict[str, Any]) -> Path:
    path = TRANSCRIPT_DIR / f"{video_id}.json"
    path.write_text(json.dumps(transcript, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def load_transcript(video_id: str) -> Optional[Dict[str, Any]]:
    path = TRANSCRIPT_DIR / f"{video_id}.json"
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def transcribe_video(
    video_path: str | Path,
    language: Optional[str] = None,
    model_size: str = "base",
    video_id: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Extract 16 kHz mono audio, transcribe it, and store the sentence list.
    """
    video_path = Path(video_path)
    result: Dict[str, Any] = {
        "success": False,
        "video_id": video_id,
        "audio_path": None,
        "transcript_path": None,
        "transcript": None,
        "error": None,
    }
    try:
        info = get_video_info(video_path)
        if not info.get("has_audio"):
            raise VideoProcessingError("Video has no audio track to transcribe")

        audio_path = extract_audio(video_path, sample_rate=16000, audio_format="wav")
        transcript = transcribe_audio(audio_path, language=language, model_size=model_size)
        transcript["video_duration_seconds"] = info.get("duration_seconds")
        transcript["width"] = info.get("width")
        transcript["height"] = info.get("height")

        store_id = video_id or uuid.uuid4().hex
        transcript_path = save_transcript(store_id, transcript)

        result.update(
            {
                "success": True,
                "video_id": store_id,
                "audio_path": str(audio_path),
                "transcript_path": str(transcript_path),
                "transcript": transcript,
            }
        )
    except VideoProcessingError as e:
        result["error"] = e.message
        if e.details:
            result["error_details"] = e.details
    except Exception as e:
        result["error"] = f"Unexpected error: {e}"
    return result
