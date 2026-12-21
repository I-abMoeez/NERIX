# NERIX

NERIX is a full-stack media workspace for cleaning audio, preparing short-form clips, generating thumbnails and previews, and transcribing video speech. The project combines a React/Vite frontend with a FastAPI backend powered by FFmpeg, yt-dlp, faster-whisper, NumPy, and RNNoise.

## Features

- Upload video or audio from the browser
- Import a public YouTube or YouTube Shorts link
- Extract audio and metadata
- Clean speech noise with FFmpeg's RNNoise filter
- Generate a 10-second preview and thumbnail
- Transcribe English, Urdu, and Hindi content
- Select clips and processing options
- Download processed video and cleaned audio
- View health and API documentation in Swagger UI
- Run the full frontend and API together with Docker

## Technology

| Area | Technology |
|---|---|
| Frontend | React 18, Vite 6, Tailwind CSS, Framer Motion, Lucide React |
| API | Python, FastAPI, Uvicorn |
| Media processing | FFmpeg, FFprobe |
| YouTube imports | yt-dlp, curl-cffi |
| Transcription | faster-whisper, NumPy |
| Storage | Local filesystem |
| Container | Docker, Docker Compose |

## Project structure

```text
NERIX/
├── Frontend/
│   ├── src/
│   │   ├── App.jsx
│   │   ├── main.jsx
│   │   └── index.css
│   ├── package.json
│   └── vite.config.js
├── backend/
│   ├── main.py
│   ├── requirements.txt
│   ├── requirements-dev.txt
│   ├── app/
│   ├── tests/
│   ├── models/
│   └── storage/
├── Dockerfile
└── docker-compose.yml
```

## Requirements

### Local development

- Windows, macOS, or Linux
- Node.js 20 or newer
- npm
- Python 3.12 or newer
- FFmpeg and FFprobe available on `PATH`
- A network connection for initial faster-whisper model downloads

FFmpeg is required for media validation, audio extraction, thumbnails, previews, and noise cleaning.

### Docker deployment

- Docker Desktop or Docker Engine
- Docker Compose

## Local setup on Windows

### 1. Install frontend dependencies

```powershell
cd "C:\Users\UT HP\NERIX\Frontend"
npm ci
```

### 2. Create the backend environment

```powershell
cd "C:\Users\UT HP\NERIX\backend"
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements-dev.txt
```

If PowerShell blocks activation, run:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
```

### 3. Start the backend

From the repository root:

```powershell
cd "C:\Users\UT HP\NERIX"
.\backend\.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8002
```

The API is available at:

- Backend root: http://127.0.0.1:8002/
- Swagger API docs: http://127.0.0.1:8002/docs
- Health check: http://127.0.0.1:8002/api/health

Port `8002` matches the local development setup used by this workspace. Docker uses port `8000`.

### 4. Start the frontend

In another terminal:

```powershell
cd "C:\Users\UT HP\NERIX\Frontend"
npm run dev -- --host 127.0.0.1
```

Open http://127.0.0.1:5173/.

The Vite proxy sends `/api` requests to the backend configured in `Frontend/vite.config.js`.

## Docker setup

Build and start the combined frontend/API container:

```powershell
cd "C:\Users\UT HP\NERIX"
docker compose up --build
```

Open:

- Combined application: http://localhost:8000/
- Swagger API docs: http://localhost:8000/docs
- Health check: http://localhost:8000/api/health

The Docker container:

- Builds the frontend
- Copies the frontend into the backend image
- Installs FFmpeg
- Installs Python dependencies
- Stores uploads and generated media in the `/data` volume

Stop the container:

```powershell
docker compose down
```

## API overview

The main backend routes are:

| Method | Route | Purpose |
|---|---|---|
| `POST` | `/api/videos/upload` | Upload and validate local media |
| `POST` | `/api/videos/from-url` | Start a YouTube/Shorts import |
| `GET` | `/api/videos/{video_id}` | Retrieve media status and metadata |
| `POST` | `/api/videos/{video_id}/transcribe` | Start transcription |
| `GET` | `/api/videos/{video_id}/transcript` | Read transcription progress/results |
| `GET` | `/api/videos/{video_id}/audio` | Download extracted source audio |
| `GET` | `/api/videos/{video_id}/thumbnail` | Download source thumbnail |
| `GET` | `/api/videos/{video_id}/preview` | Download source preview |
| `POST` | `/api/jobs/{job_id}/process` | Start a clean, shorts, or full workflow |
| `GET` | `/api/jobs/{job_id}` | Retrieve processing status |
| `GET` | `/api/jobs/{job_id}/download` | Download processed video |
| `GET` | `/api/jobs/{job_id}/audio` | Download cleaned audio |
| `GET` | `/api/health` | Health check |

Use `/docs` for interactive request and response testing.

## Supported source formats

Uploads accept:

- MP4
- MOV
- WEBM
- MKV
- AVI
- MP3
- WAV
- M4A
- AAC

YouTube imports accept public YouTube and YouTube Shorts URLs.

## Configuration

Environment variables used by the primary backend:

| Variable | Default | Purpose |
|---|---:|---|
| `NERIX_STORAGE` | `backend/storage` | Upload and generated-media directory |
| `NERIX_RNNOISE_MODEL` | `backend/models/sh.rnnn` | RNNoise model path |
| `NERIX_WHISPER_MODEL` | `small` | Faster-whisper model |
| `NERIX_MAX_UPLOAD_BYTES` | 250 MB | Maximum source size |
| `NERIX_JOB_RETENTION_SECONDS` | 24 hours | Completed-job retention |
| `NERIX_WORKERS` | `2` | Concurrent processing workers |
| `NERIX_ASSET_TIMEOUT_SECONDS` | `180` | Thumbnail, preview, and audio preparation timeout |
| `NERIX_YOUTUBE_TIMEOUT_SECONDS` | `300` | YouTube import timeout |
| `NERIX_YOUTUBE_RETRIES` | `2` | YouTube download retry count |
| `NERIX_CORS_ORIGINS` | Vite localhost origins | Allowed browser origins |

Example Windows PowerShell setup:

```powershell
$env:NERIX_STORAGE = "C:\Users\UT HP\NERIX\backend\storage"
$env:NERIX_WORKERS = "2"
```

## Processing workflow

1. The user uploads a file or pastes a YouTube URL.
2. FastAPI validates the source and stores it under the job directory.
3. FFprobe reads duration, resolution, frame rate, and audio/video streams.
4. The backend extracts the source audio and creates preview/thumbnail assets.
5. The user selects a processing mode:
   - Clean
   - Shorts
   - Full
6. FFmpeg processes the media.
7. Faster-whisper can add sentence-level transcription when requested.
8. The frontend polls the job status and exposes download links.

YouTube imports are processed in the background so the browser receives an import job quickly.

## Testing

Run backend tests from the backend directory:

```powershell
cd "C:\Users\UT HP\NERIX\backend"
.\.venv\Scripts\python.exe -m pytest -q
```

Build the frontend:

```powershell
cd "C:\Users\UT HP\NERIX\Frontend"
npm run build
```

## Troubleshooting

### Frontend cannot reach the API

- Confirm the backend is running.
- Confirm `Frontend/vite.config.js` points to the active backend port.
- Open the backend health check directly.
- Restart Vite after changing `vite.config.js`.

### FFmpeg or FFprobe is missing

```powershell
ffmpeg -version
ffprobe -version
```

If the commands are not found, install FFmpeg and add its `bin` directory to `PATH`.

### YouTube import is slow or fails

- Check the network connection.
- Try a shorter public YouTube or Shorts URL.
- Update yt-dlp:

```powershell
.\backend\.venv\Scripts\python.exe -m pip install --upgrade yt-dlp curl-cffi
```

- Confirm no old `yt-dlp` processes are still running.
- YouTube can block automated downloads or require browser cookies depending on region and account restrictions.

### Port already in use

Choose an available port and update the Vite proxy:

```powershell
.\backend\.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8003
```

Then set `/api` proxy target in `Frontend/vite.config.js` to `http://127.0.0.1:8003`.

## Security and deployment notes

- This project is currently configured for local development.
- Add authentication before exposing write endpoints publicly.
- Put NERIX behind HTTPS for production use.
- Use an object store or persistent volume for media in a deployed environment.
- Add a persistent queue and worker for multiple concurrent imports or processing jobs.
- Keep RNNoise models and downloaded transcription models outside source control.
- Do not commit secrets, uploaded media, or generated output.
