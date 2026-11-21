"""
AI Noise Remover for NERIX (Task 4)
- Extract / convert audio to model-friendly format
- Pretrained speech enhancement (DeepFilterNet preferred)
- Fallback to noisereduce or FFmpeg afftdn
- Chunk processing for long audio
- Re-mux cleaned audio with original video (sync preserved)
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Optional, Dict, Any, Tuple

import numpy as np

from .video_processor import (
    VideoProcessingError,
    _run_command,
    get_video_info,
    extract_audio,
    OUTPUT_DIR,
)

CLEANED_DIR = OUTPUT_DIR / "cleaned"
CLEANED_DIR.mkdir(parents=True, exist_ok=True)

TARGET_SR = 48000  # DeepFilterNet expects 48 kHz


def _load_audio(path: Path, target_sr: int = TARGET_SR) -> Tuple[np.ndarray, int]:
    try:
        import soundfile as sf
        import librosa
    except ImportError as e:
        raise VideoProcessingError(
            "Missing audio libraries. Install: pip install soundfile librosa"
        ) from e

    audio, sr = sf.read(str(path), always_2d=False)
    if audio.ndim > 1:
        audio = audio.mean(axis=1)
    if sr != target_sr:
        audio = librosa.resample(audio.astype(np.float32), orig_sr=sr, target_sr=target_sr)
        sr = target_sr
    return audio.astype(np.float32), sr


def _save_audio(path: Path, audio: np.ndarray, sr: int) -> None:
    import soundfile as sf
    path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(path), audio, sr, subtype="PCM_16")


def _enhance_deepfilternet(audio: np.ndarray, sr: int) -> np.ndarray:
    try:
        from df import enhance, init_df
        import torch
    except ImportError as e:
        raise VideoProcessingError(
            "DeepFilterNet not installed. "
            "pip install torch torchaudio deepfilternet"
        ) from e

    if sr != 48000:
        raise VideoProcessingError("DeepFilterNet requires 48 kHz audio")

    model, df_state, _ = init_df()
    if audio.ndim == 1:
        audio_t = torch.from_numpy(audio).unsqueeze(0)
    else:
        audio_t = torch.from_numpy(audio)

    enhanced = enhance(model, df_state, audio_t)
    if hasattr(enhanced, "cpu"):
        enhanced = enhanced.squeeze().cpu().numpy()
    return enhanced.astype(np.float32)


def _enhance_noisereduce(audio: np.ndarray, sr: int) -> np.ndarray:
    try:
        import noisereduce as nr
    except ImportError as e:
        raise VideoProcessingError(
            "noisereduce not installed. pip install noisereduce"
        ) from e

    cleaned = nr.reduce_noise(y=audio, sr=sr, stationary=False, prop_decrease=0.85)
    return cleaned.astype(np.float32)


def _enhance_ffmpeg_afftdn(input_wav: Path, output_wav: Path) -> None:
    cmd = [
        "ffmpeg", "-y",
        "-i", str(input_wav),
        "-af", "highpass=f=80,afftdn=nf=-25,loudnorm",
        str(output_wav),
    ]
    _run_command(cmd, timeout=300)


def denoise_audio_file(
    noisy_wav: Path,
    method: str = "auto",
    chunk_seconds: float = 30.0,
) -> Path:
    noisy_wav = Path(noisy_wav)
    if not noisy_wav.exists():
        raise VideoProcessingError(f"Audio file not found: {noisy_wav}")

    out_path = CLEANED_DIR / f"{noisy_wav.stem}_cleaned_{uuid.uuid4().hex[:8]}.wav"

    if method == "auto":
        try:
            import df  # noqa: F401
            method = "deepfilternet"
        except ImportError:
            try:
                import noisereduce  # noqa: F401
                method = "noisereduce"
            except ImportError:
                method = "ffmpeg"

    if method == "ffmpeg":
        _enhance_ffmpeg_afftdn(noisy_wav, out_path)
        return out_path

    target_sr = TARGET_SR if method == "deepfilternet" else 16000
    audio, sr = _load_audio(noisy_wav, target_sr=target_sr)

    chunk_samples = int(chunk_seconds * sr)
    if len(audio) <= chunk_samples:
        chunks = [audio]
    else:
        chunks = [audio[i : i + chunk_samples] for i in range(0, len(audio), chunk_samples)]

    cleaned_chunks = []
    for chunk in chunks:
        if method == "deepfilternet":
            cleaned = _enhance_deepfilternet(chunk, sr)
        else:
            cleaned = _enhance_noisereduce(chunk, sr)
        cleaned_chunks.append(cleaned)

    cleaned_audio = np.concatenate(cleaned_chunks)
    if len(cleaned_audio) > len(audio):
        cleaned_audio = cleaned_audio[: len(audio)]
    elif len(cleaned_audio) < len(audio):
        cleaned_audio = np.pad(cleaned_audio, (0, len(audio) - len(cleaned_audio)))

    _save_audio(out_path, cleaned_audio, sr)
    return out_path


def replace_audio_in_video(
    video_path: Path,
    clean_audio_path: Path,
    output_path: Optional[Path] = None,
) -> Path:
    video_path = Path(video_path)
    clean_audio_path = Path(clean_audio_path)

    if not video_path.exists():
        raise VideoProcessingError(f"Video not found: {video_path}")
    if not clean_audio_path.exists():
        raise VideoProcessingError(f"Clean audio not found: {clean_audio_path}")

    if output_path is None:
        output_path = CLEANED_DIR / f"{video_path.stem}_denoised_{uuid.uuid4().hex[:8]}.mp4"
    else:
        output_path = Path(output_path)

    output_path.parent.mkdir(parents=True, exist_ok=True)

    cmd = [
        "ffmpeg", "-y",
        "-i", str(video_path),
        "-i", str(clean_audio_path),
        "-map", "0:v:0",
        "-map", "1:a:0",
        "-c:v", "copy",
        "-c:a", "aac",
        "-b:a", "192k",
        "-shortest",
        "-movflags", "+faststart",
        str(output_path),
    ]
    _run_command(cmd, timeout=600)

    if not output_path.exists() or output_path.stat().st_size == 0:
        raise VideoProcessingError("Failed to produce cleaned video")
    return output_path


def denoise_video(
    video_path: Path,
    method: str = "auto",
    keep_intermediate: bool = True,
) -> Dict[str, Any]:
    video_path = Path(video_path)
    result: Dict[str, Any] = {
        "success": False,
        "original_video": str(video_path),
        "noisy_audio": None,
        "cleaned_audio": None,
        "cleaned_video": None,
        "method_used": None,
        "info": None,
        "error": None,
    }

    try:
        info = get_video_info(video_path)
        result["info"] = info
        if not info.get("has_audio"):
            raise VideoProcessingError("Video has no audio track to denoise")

        noisy_wav = extract_audio(video_path, audio_format="wav")
        result["noisy_audio"] = str(noisy_wav)

        actual_method = method
        if method == "auto":
            try:
                import df  # noqa
                actual_method = "deepfilternet"
            except ImportError:
                try:
                    import noisereduce  # noqa
                    actual_method = "noisereduce"
                except ImportError:
                    actual_method = "ffmpeg"

        cleaned_wav = denoise_audio_file(noisy_wav, method=actual_method)
        result["cleaned_audio"] = str(cleaned_wav)
        result["method_used"] = actual_method

        cleaned_video = replace_audio_in_video(video_path, cleaned_wav)
        result["cleaned_video"] = str(cleaned_video)
        result["success"] = True

    except VideoProcessingError as e:
        result["error"] = e.message
        if e.details:
            result["error_details"] = e.details
    except Exception as e:
        result["error"] = f"Unexpected error: {str(e)}"

    return result
