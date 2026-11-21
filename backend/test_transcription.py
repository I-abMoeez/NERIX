"""
Completion check for Task 5.

Usage (server must be running):
  python test_transcription.py sample_en.mp4 en
  python test_transcription.py sample_ur.mp4 ur
  python test_transcription.py sample_hi.mp4 hi
"""

import json
import sys
from pathlib import Path

import requests

BASE = "http://localhost:8000"


def main():
    if len(sys.argv) < 2:
        print("Usage: python test_transcription.py <video-or-audio> [en|ur|hi|auto]")
        sys.exit(1)

    media = Path(sys.argv[1])
    language = sys.argv[2] if len(sys.argv) > 2 else "auto"
    if not media.exists():
        print(f"File not found: {media}")
        sys.exit(1)

    with media.open("rb") as handle:
        uploaded = requests.post(f"{BASE}/upload", files={"file": (media.name, handle)})
    uploaded.raise_for_status()
    video_id = uploaded.json()["video_id"]
    print("uploaded", video_id)

    transcribed = requests.post(
        f"{BASE}/transcribe/{video_id}",
        params={"language": language, "model": "base"},
        timeout=600,
    )
    transcribed.raise_for_status()
    body = transcribed.json()
    if not body.get("success"):
        print(json.dumps(body, ensure_ascii=False, indent=2))
        sys.exit(1)

    transcript = body["transcript"]
    print(f"language={transcript['language']} probability={transcript['language_probability']}")
    print(f"sentences={transcript['sentence_count']} unclear={transcript['unclear_count']}")
    if transcript.get("warning"):
        print("warning:", transcript["warning"])
    for sentence in transcript["sentences"]:
        flag = " unclear" if sentence["unclear"] else ""
        print(f"  {sentence['start']:7.2f} -> {sentence['end']:7.2f}{flag}  {sentence['text']}")

    stored = requests.get(f"{BASE}/transcript/{video_id}")
    stored.raise_for_status()
    assert stored.json()["transcript"]["sentences"] == transcript["sentences"]
    print("stored transcript matches response")


if __name__ == "__main__":
    main()
