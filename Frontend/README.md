# NERIX — Media Processing Platform

A responsive React frontend concept for one AI platform with two main tools:
- **AI Noise Remover** — interface for cleaning audio in videos.
- **AI Shorts Generator** — interface for finding important moments in long videos.
- Shared dashboard, projects, exports and video editor screens.

## Tech stack
- React + Vite
- Tailwind CSS
- Framer Motion
- Lucide React icons
- FastAPI
- FFmpeg

## Run locally

Install Node.js (LTS), then run from the repository root:

```bash
cd Frontend
npm install
npm run dev
```

In another terminal, start the API:

```bash
python3 -m venv backend/.venv
source backend/.venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r backend/requirements.txt
python -m uvicorn backend.main:app --reload --port 8000
```

Open the Vite URL printed in the terminal. The Vite server proxies `/api` requests to port 8000. FastAPI's interactive documentation is available at [http://localhost:8000/docs](http://localhost:8000/docs), and the health check is at [http://localhost:8000/api/health](http://localhost:8000/api/health). Uploads use `POST /api/videos/upload`; accepted files are size-, extension-, and media-validated before a job ID is returned. `GET /api/videos/{id}` returns duration, resolution, frame rate, and generated asset URLs; the original audio, thumbnail, and preview are available at `/audio`, `/thumbnail`, and `/preview` under that video URL. Start transcription with `POST /api/videos/{id}/transcribe` and `{"language":"auto"}`, or select `en`, `ur`, or `hi`; poll `GET /api/videos/{id}/transcript` for sentence text, timestamps, confidence, and review flags. Completed cleaning jobs expose the denoised audio at `GET /api/jobs/{id}/audio`.

## Test

Run from the `Frontend/` directory:

```bash
npm run build
npm run test:backend
```

The integration suite covers health checks, unsupported file types, malformed media, oversized uploads, multilingual metadata, processing completion, and downloads.

## Production deployment

Build and run the combined frontend/API container:

```bash
docker compose up --build
```

The API and built frontend are available on port 8000. `/data` is mounted to a persistent volume for uploads and processed files.

Configure these environment variables:

- `NERIX_STORAGE`: persistent storage directory
- `NERIX_MAX_UPLOAD_BYTES`: upload size limit
- `NERIX_UPLOAD_RATE_LIMIT`: uploads allowed per client per minute
- `NERIX_JOB_RETENTION_SECONDS`: retention before cleanup
- `NERIX_WORKERS`: concurrent media worker count
- `NERIX_CORS_ORIGINS`: comma-separated browser origins
- `NERIX_RNNOISE_MODEL`: optional path to an FFmpeg-compatible RNNoise model (defaults to `backend/models/sh.rnnn`)
- `NERIX_WHISPER_MODEL`: faster-whisper model name or local model path (defaults to `small`)

The faster-whisper model is downloaded and cached on the first transcription request, so the backend needs network access once or a pre-cached/local model. Inference runs locally on CPU using int8; FFmpeg decodes audio to 16 kHz samples before inference to avoid PyAV file-decoding compatibility issues. Deploy behind HTTPS with an object store and queue for multi-instance production workloads. FFmpeg must remain installed on processing hosts.
## Important
Clean/full processing uses FFmpeg's `arnndn` filter with the pretrained RNNoise speech model `somnolent-hogwash` from [GregorR/rnnoise-models](https://github.com/GregorR/rnnoise-models/tree/3eee541a283fd3b8f81b85b1748e3b9ccbefa04d/somnolent-hogwash-2018-09-01); its checksum is `70bb6685eb0c2a1d18e2918dca3fbfbd39317010b1802eb1b6ea73a92f3fdec0`. FFmpeg processes decoded audio as a stream, so the complete audio is not loaded into memory, and the original video stream is copied into the cleaned output to preserve timing. Multilingual transcription uses faster-whisper locally with sentence timestamps and uncertainty flags. This implementation also provides secure upload, media validation, metadata extraction, audio extraction, thumbnails, preview clips, status polling, cleanup, and downloads. Highlight selection remains deterministic rather than trained AI inference.
