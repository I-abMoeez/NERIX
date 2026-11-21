"""
Important-moment detection for long videos.

Uses the timestamped transcript. Each sentence is scored for relevance,
key information, and completeness. Nearby high-scoring sentences are merged
into clip proposals. Optional scene changes and audio energy nudge the
boundaries. Nothing is exported.
"""

from __future__ import annotations

import json
import math
import re
import struct
import subprocess
import wave
from pathlib import Path
from typing import Any, Dict, List, Optional

from .video_processor import OUTPUT_DIR

MOMENTS_DIR = OUTPUT_DIR / "moments"
MOMENTS_DIR.mkdir(parents=True, exist_ok=True)

_WORD = re.compile(r"[^\W\d_]+|\d+(?:\.\d+)?", re.UNICODE)
_NUMBER = re.compile(r"\d")

# Words that rarely carry the point of a clip, in English, Urdu, and Hindi.
_FILLER = {
    "a", "an", "the", "and", "or", "but", "if", "to", "of", "in", "on", "for",
    "with", "is", "are", "was", "were", "be", "been", "it", "this", "that",
    "i", "you", "we", "they", "he", "she", "um", "uh", "hmm", "like", "okay",
    "ok", "hello", "hi", "hey", "thanks", "thank", "please", "guys", "subscribe",
    "اور", "تو", "میں", "ہے", "ہوں", "کا", "کی", "کے", "یہ", "وہ", "نہ", "بھی", "کو",
    "और", "तो", "मैं", "है", "हूं", "हूँ", "का", "की", "के", "यह", "वह", "भी", "को", "में",
}


def _tokens(text: str) -> List[str]:
    return [t.lower() for t in _WORD.findall(text or "")]


def _content_tokens(text: str) -> List[str]:
    return [t for t in _tokens(text) if t not in _FILLER and len(t) > 1]


def score_sentences(sentences: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    Score each transcript sentence from 0 to 1.
    Relevance: distinctive content words shared with the rest of the video.
    Key information: numbers and terms that appear rarely.
    Completeness: enough words, a usable duration, and not flagged unclear.
    """
    docs = [_content_tokens(s.get("text") or "") for s in sentences]
    df: Dict[str, int] = {}
    for doc in docs:
        for token in set(doc):
            df[token] = df.get(token, 0) + 1
    n = max(len(sentences), 1)

    scored: List[Dict[str, Any]] = []
    for sentence, doc in zip(sentences, docs):
        text = (sentence.get("text") or "").strip()
        start = float(sentence.get("start") or 0)
        end = float(sentence.get("end") or start)
        duration = max(0.0, end - start)
        words = _tokens(text)
        unclear = bool(sentence.get("unclear"))

        if not doc:
            info = 0.0
        else:
            rare = sum(1 for token in set(doc) if df.get(token, 0) <= max(2, n // 8))
            info = rare / len(set(doc))
        if _NUMBER.search(text):
            info = min(1.0, info + 0.25)

        if len(words) >= 8:
            completeness = 1.0
        elif len(words) >= 4:
            completeness = 0.65
        else:
            completeness = 0.25
        if duration < 0.8:
            completeness *= 0.45
        elif duration > 20:
            completeness *= 0.75
        if unclear:
            completeness *= 0.2

        # Relevance is how much of this sentence is real content, not filler.
        relevance = (len(doc) / len(words)) if words else 0.0
        relevance = min(1.0, relevance)

        score = (0.4 * relevance) + (0.35 * info) + (0.25 * completeness)
        if unclear:
            score *= 0.35
        score = max(0.0, min(1.0, score))

        scored.append(
            {
                "start": round(start, 3),
                "end": round(end, 3),
                "text": text,
                "unclear": unclear,
                "score": round(score, 4),
                "relevance": round(relevance, 4),
                "key_information": round(info, 4),
                "completeness": round(completeness, 4),
            }
        )
    return scored


def _apply_energy(scored: List[Dict[str, Any]], audio_path: Optional[str]) -> None:
    if not audio_path or not Path(audio_path).exists():
        return
    try:
        with wave.open(str(audio_path), "rb") as handle:
            channels = handle.getnchannels()
            width = handle.getsampwidth()
            rate = handle.getframerate()
            frames = handle.readframes(handle.getnframes())
    except (wave.Error, EOFError, FileNotFoundError):
        return
    if width != 2 or rate <= 0 or not frames:
        return

    samples = struct.unpack("<" + "h" * (len(frames) // 2), frames[: len(frames) // 2 * 2])
    if channels > 1:
        samples = samples[::channels]
    window = max(1, int(rate * 0.5))
    energy: List[float] = []
    for index in range(0, len(samples), window):
        chunk = samples[index : index + window]
        if not chunk:
            continue
        rms = math.sqrt(sum(v * v for v in chunk) / len(chunk))
        energy.append(rms)
    if not energy:
        return
    ordered = sorted(energy)
    median = ordered[len(ordered) // 2] or 1.0

    for sentence in scored:
        start_bin = int(sentence["start"] * 2)
        end_bin = max(start_bin + 1, int(sentence["end"] * 2))
        span = energy[start_bin:end_bin] or [median]
        level = sum(span) / len(span) / median
        # A small nudge only. Quiet unclear audio should not outrank real points.
        if level >= 1.15:
            sentence["score"] = round(min(1.0, sentence["score"] + 0.05), 4)
        elif level < 0.45:
            sentence["score"] = round(max(0.0, sentence["score"] - 0.05), 4)
        sentence["audio_energy"] = round(level, 3)


def detect_scene_changes(video_path: Optional[str], threshold: float = 0.35) -> List[float]:
    if not video_path or not Path(video_path).exists():
        return []
    try:
        result = subprocess.run(
            [
                "ffmpeg",
                "-hide_banner",
                "-i",
                str(video_path),
                "-filter:v",
                f"select='gt(scene,{threshold})',showinfo",
                "-f",
                "null",
                "-",
            ],
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return []
    times = []
    for match in re.finditer(r"pts_time:([0-9.]+)", result.stderr or ""):
        times.append(round(float(match.group(1)), 3))
    return times


def _group_sentences(scored: List[Dict[str, Any]]) -> List[List[Dict[str, Any]]]:
    groups: List[List[Dict[str, Any]]] = []
    current: List[Dict[str, Any]] = []

    def keep(sentence: Dict[str, Any]) -> bool:
        if sentence["score"] < 0.42 or sentence["unclear"]:
            return False
        return len(_content_tokens(sentence["text"])) >= 4

    for sentence in scored:
        if not keep(sentence):
            if current:
                groups.append(current)
                current = []
            continue
        if current and sentence["start"] - current[-1]["end"] > 2.0:
            groups.append(current)
            current = []
        current.append(sentence)
    if current:
        groups.append(current)
    return groups


def _merge_groups(groups: List[List[Dict[str, Any]]]) -> List[List[Dict[str, Any]]]:
    if not groups:
        return []
    merged = [list(groups[0])]
    for group in groups[1:]:
        gap = group[0]["start"] - merged[-1][-1]["end"]
        if gap <= 2.5:
            merged[-1].extend(group)
        else:
            merged.append(list(group))
    return merged


def _snap(value: float, scenes: List[float], toward: str) -> float:
    if not scenes:
        return value
    if toward == "start":
        candidates = [t for t in scenes if 0 <= value - t <= 0.8]
        return max(candidates) if candidates else value
    candidates = [t for t in scenes if 0 <= t - value <= 0.8]
    return min(candidates) if candidates else value


def _clip_from_group(
    group: List[Dict[str, Any]],
    duration: Optional[float],
    scenes: List[float],
) -> Dict[str, Any]:
    start = max(0.0, group[0]["start"] - 0.35)
    end = group[-1]["end"] + 0.45
    if duration is not None:
        end = min(duration, end)
    start = _snap(start, scenes, "start")
    end = _snap(end, scenes, "end")
    if end - start < 4.0:
        end = start + 4.0
        if duration is not None and end > duration:
            end = duration
            start = max(0.0, end - 4.0)
    if end - start > 45.0:
        end = start + 45.0

    weights = [max(s["score"], 0.05) for s in group]
    score = sum(s["score"] * w for s, w in zip(group, weights)) / sum(weights)
    # Prefer clips that include more than a fragment.
    if len(group) >= 2:
        score = min(1.0, score + 0.05)
    reasons = []
    if sum(s["key_information"] for s in group) / len(group) >= 0.45:
        reasons.append("key information")
    if sum(s["relevance"] for s in group) / len(group) >= 0.55:
        reasons.append("on topic")
    if sum(s["completeness"] for s in group) / len(group) >= 0.7:
        reasons.append("complete thought")
    if not reasons:
        reasons.append("stronger than the surrounding sentences")

    return {
        "start": round(start, 3),
        "end": round(end, 3),
        "score": round(score, 4),
        "reason": ", ".join(reasons),
        "sentences": [
            {"start": s["start"], "end": s["end"], "text": s["text"], "score": s["score"]}
            for s in group
        ],
    }


def propose_clips(
    transcript: Dict[str, Any],
    video_path: Optional[str] = None,
    audio_path: Optional[str] = None,
    top: int = 8,
    use_cues: bool = True,
) -> Dict[str, Any]:
    sentences = list(transcript.get("sentences") or [])
    duration = transcript.get("video_duration_seconds")
    if duration is None:
        duration = transcript.get("duration_seconds")

    scored = score_sentences(sentences)
    scenes: List[float] = []
    if use_cues:
        _apply_energy(scored, audio_path)
        scenes = detect_scene_changes(video_path)

    groups = _merge_groups(_group_sentences(scored))
    clips = [
        _clip_from_group(group, float(duration) if duration else None, scenes)
        for group in groups
    ]
    clips.sort(key=lambda clip: clip["score"], reverse=True)
    for rank, clip in enumerate(clips, start=1):
        clip["rank"] = rank

    selected = clips[: max(1, top)] if clips else []
    return {
        "method": "algorithm",
        "exported": False,
        "sentence_count": len(scored),
        "scene_changes": scenes[:40],
        "proposed_count": len(selected),
        "clips": selected,
        "note": "Review these timestamps before exporting. No clip file was created.",
    }


def save_moments(video_id: str, payload: Dict[str, Any]) -> Path:
    path = MOMENTS_DIR / f"{video_id}.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def load_moments(video_id: str) -> Optional[Dict[str, Any]]:
    path = MOMENTS_DIR / f"{video_id}.json"
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))
