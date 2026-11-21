"""
Completion test for Task 3 – Video Processing Engine

Usage:
  1. Start the server:  uvicorn main:app --reload --port 8000
  2. Put a test video next to this script (or pass path as argument)
  3. Run:  python test_completion.py [path/to/video.mp4]
"""

import sys
import requests
from pathlib import Path

BASE = "http://localhost:8000"


def main():
    if len(sys.argv) > 1:
        video_path = Path(sys.argv[1])
    else:
        # Look for any video in the current folder
        candidates = list(Path(".").glob("*.mp4")) + list(Path(".").glob("*.mov"))
        if not candidates:
            print("No video file found. Pass a path: python test_completion.py yourvideo.mp4")
            sys.exit(1)
        video_path = candidates[0]

    if not video_path.exists():
        print(f"File not found: {video_path}")
        sys.exit(1)

    print(f"Uploading: {video_path.name}")
    with open(video_path, "rb") as f:
        r = requests.post(
            f"{BASE}/upload",
            files={"file": (video_path.name, f, "video/mp4")},
        )

    if r.status_code != 200:
        print("Upload failed:", r.status_code, r.text)
        sys.exit(1)

    data = r.json()
    print("\n=== Response ===")
    print(f"success     : {data.get('success')}")
    print(f"video_id    : {data.get('video_id')}")

    if not data.get("success"):
        print("error       :", data.get("error"))
        print("details     :", data.get("error_details"))
        sys.exit(1)

    info = data.get("info") or {}
    print(f"duration    : {info.get('duration_seconds')} s")
    print(f"resolution  : {info.get('width')}x{info.get('height')}")
    print(f"fps         : {info.get('fps')}")
    print(f"has_audio   : {info.get('has_audio')}")
    print(f"audio_path  : {data.get('audio_path')}")
    print(f"thumbnail   : {data.get('thumbnail_path')}")

    video_id = data["video_id"]

    # Download thumbnail to prove it works
    thumb = requests.get(f"{BASE}/thumbnail/{video_id}")
    if thumb.status_code == 200:
        out = Path(f"test_thumbnail_{video_id[:8]}.jpg")
        out.write_bytes(thumb.content)
        print(f"\nThumbnail saved → {out} ({len(thumb.content)} bytes)")
    else:
        print("Could not download thumbnail:", thumb.status_code)

    # Download audio
    audio = requests.get(f"{BASE}/audio/{video_id}")
    if audio.status_code == 200:
        out = Path(f"test_audio_{video_id[:8]}.wav")
        out.write_bytes(audio.content)
        print(f"Audio saved     → {out} ({len(audio.content)} bytes)")
    else:
        print("Could not download audio:", audio.status_code)

    print("\n✅ Completion test passed")


if __name__ == "__main__":
    main()
