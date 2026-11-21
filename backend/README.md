# NERIX Backend — Task 8 (Video links)

Adds `POST /api/videos/from-url`. It includes everything from Tasks 1–2 (health check, CORS, file upload), and a video that arrives by link goes through **exactly the same** validation and storage pipeline as an uploaded file.

## Requirements
- Python 3.9+
- **FFmpeg** (provides `ffprobe`): Windows `winget install Gyan.FFmpeg` · Mac `brew install ffmpeg` · Linux `sudo apt install ffmpeg`

## Run it
Open a terminal **inside this `backend` folder**.

**Windows**
```
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
uvicorn app.main:app --reload
```
**Mac / Linux**
```
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
uvicorn app.main:app --reload
```

## Switch the feature on
Links are **off until you say which websites you authorise**. In `.env`:
```
ALLOWED_URL_HOSTS=cdn.mycompany.com,*.my-storage.com
```
`cdn.mycompany.com` = exactly that host · `*.my-storage.com` = any sub-domain (not `my-storage.com` itself). Restart the server. `GET /api/health` now shows `"url_import_enabled": true`.

## Completion test
**Easiest: test on your own computer** (no public website needed).

1. Put a video named `clip.mp4` in an empty folder. Open a **second terminal** there and run:
   ```
   python -m http.server 9100 --bind 127.0.0.1
   ```
2. In `.env` set these three lines (**testing only**), then restart uvicorn:
   ```
   ALLOWED_URL_HOSTS=127.0.0.1
   URL_IMPORT_ALLOW_HTTP=true
   ALLOW_PRIVATE_URL_HOSTS=true
   ```
3. Open **http://localhost:8000/docs** → `POST /api/videos/from-url` → **Try it out** and send:
   ```json
   { "url": "http://127.0.0.1:9100/clip.mp4" }
   ```
4. Expect **201**:
   ```json
   {
     "video_id": "3b5c5c8f-....",
     "status": "uploaded",
     "original_filename": "clip.mp4",
     "extension": "mp4",
     "size_bytes": 82365,
     "duration_sec": 5.0,
     "width": 640,
     "height": 360,
     "has_audio": true,
     "created_at": "2026-...",
     "source_type": "url",
     "source_url": "http://127.0.0.1:9100/clip.mp4"
   }
   ```
   `GET /api/videos/{video_id}` returns the same record later.

**For real use**, remove the last two lines (`URL_IMPORT_ALLOW_HTTP`, `ALLOW_PRIVATE_URL_HOSTS`) and use an `https://` link on a host you listed in `ALLOWED_URL_HOSTS`.

## What counts as a "supported source"
A **direct link to a video file** (`.mp4 .mov .m4v .webm .mkv .avi`) on a host **you authorised**. Pages from video platforms (YouTube, TikTok, …) are deliberately **not** scraped — that usually breaks their terms of service and it is fragile. Download the file and upload it instead.

## How a link is checked
| # | Check | Rejects with |
|---|---|---|
| 1 | Link is `https://` (http only if you allow it), no `user:pass@`, standard port | 400 |
| 2 | Host is on `ALLOWED_URL_HOSTS` — **re-checked on every redirect** | 403 |
| 3 | Host resolves **only to public IP addresses** (blocks localhost, `10.x`, `192.168.x`, `169.254.169.254`, IPv6 internals…) | 403 |
| 4 | Connects to the **exact IP that was checked** while still verifying the website's certificate for its real name, so DNS can't be swapped after the check | 502 |
| 5 | At most 3 redirects | 502 |
| 6 | `Content-Type` is `video/*` (or generic binary) | 415 |
| 7 | Size ≤ `MAX_UPLOAD_MB` — checked from the header **and** while streaming | 413 |
| 8 | Total download time ≤ `URL_DOWNLOAD_TIMEOUT_SEC` | 504 |
| 9 | Then the same checks as an upload: file signature, `ffprobe` finds a real video stream, duration ≤ `MAX_DURATION_SEC` | 415 / 422 |

Any rejected or partial download is deleted. The stored `source_url` has its **query string removed** (it can contain secret tokens).

## Calling it from React
```js
const res = await fetch('http://localhost:8000/api/videos/from-url', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({ url }),
})
const data = await res.json()   // success: { video_id, status, ... }  failure: { detail: "message to show the user" }
```

## Settings (`.env`)
New: `ALLOWED_URL_HOSTS` · `URL_DOWNLOAD_TIMEOUT_SEC` (300) · `URL_IMPORT_MAX_REDIRECTS` (3) · `URL_IMPORT_CA_BUNDLE` · and the two dev-only flags above.
Shared with uploads: `MAX_UPLOAD_MB` (500) · `MAX_DURATION_SEC` (10800) · `ALLOWED_EXTENSIONS` · `TEMP_DIR` · `TEMP_TTL_HOURS` · `FFPROBE_BIN`.

## Good to know
- **Duration is checked after the download.** The size cap (`MAX_UPLOAD_MB`) is what bounds the download itself, so keep it sensible.
- The request **waits while the download happens**. That is fine for the sizes above; a background job queue is the next upgrade for very large videos.
# Task 9 — Jobs, Database and Storage

FastAPI starter with PostgreSQL persistence, Redis/RQ background jobs, progress tracking, project metadata, clip timestamps, and temporary upload cleanup.

## Important integration note
This project expects Task 2 uploads in `temp_uploads/` named `<video_id>.<extension>`. Set `UPLOAD_DIR` if your upload directory differs. The RQ worker currently has a testable placeholder pipeline in `app/worker.py`; connect `run_video_pipeline()` to the real Task 7 FFmpeg shorts-generation service to create actual clips. Persistent jobs, progress, queueing, and error handling are implemented.

## Start services
Install Docker Desktop, then run:
```bash
docker compose up -d
```

## Install Python dependencies
```bash
python -m venv .venv
```
Windows PowerShell:
```powershell
.venv\\Scripts\\Activate.ps1
```
macOS/Linux:
```bash
source .venv/bin/activate
```
Then:
```bash
pip install -r requirements.txt
```

Copy `.env.example` to `.env` and adjust values if needed. Export those variables in your terminal or use a dotenv loader; defaults match the included Docker Compose setup.

## Run API and worker
Terminal 1:
```bash
uvicorn app.main:app --reload
```
Terminal 2:
```bash
rq worker video-processing
```
Docs: http://127.0.0.1:8000/docs

## Completion test
1. Upload a video using Task 2 `POST /api/videos/upload`; copy its `video_id`.
2. Call `POST /api/jobs`:
```json
{
  "video_id": "PASTE_TASK_2_VIDEO_ID",
  "project_name": "My shorts project",
  "project_metadata": {"language": "English"},
  "clip_timestamps": [
    {"start_seconds": 15, "end_seconds": 45},
    {"start_seconds": 80, "end_seconds": 110}
  ],
  "options": {"target_duration_seconds": 30, "vertical_9_16": true, "captions": true}
}
```
3. Poll `GET /api/jobs/{job_id}` to see status, progress, and stage.
4. Restart FastAPI only, then call the same GET endpoint. PostgreSQL retains the job record.
5. `GET /api/projects/{project_id}` returns project metadata and related jobs.

## Endpoints
- `POST /api/jobs` — save project/job and enqueue work
- `GET /api/jobs/{job_id}` — progress and result
- `GET /api/projects/{project_id}` — project details and jobs
- `GET /api/projects` — list projects
- `POST /api/admin/cleanup` — delete old uploads not used by active jobs
- `GET /api/health` — health check

## Notes
- States: `uploaded`, `processing`, `completed`, `failed`.
- Cleanup default TTL is 24 hours; active-job source files are protected.
- The cleanup endpoint must be protected with authentication before deployment.
- Use Alembic migrations instead of `create_all()` in production.
- Add authentication, queue monitoring, retries, retention rules, and object storage for production.
- Docker Compose credentials are local-development defaults only. Never commit secrets or uploaded/generated media to GitHub.

- "Authorised" here means *you* chose the allowed websites. When you add user accounts, add a per-user check in `import_from_url`.
- Never turn on `ALLOW_PRIVATE_URL_HOSTS` on a real server: it removes the protection against links that point at your own internal network.

## Tests
```
pip install -r requirements-dev.txt
pytest          # 56 tests
```
They use real local HTTP and HTTPS servers (certificates are generated with `openssl`; those two tests are skipped if it isn't installed).

## Files
```
app/main.py                      app, CORS, routers, health
app/config.py                    settings
app/schemas.py                   request/response models
app/routers/videos.py            upload, from-url, get status
app/services/ingest.py           THE shared pipeline (validate -> record -> save)
app/services/url_fetch.py        safe link downloader
app/services/media_validation.py signature + ffprobe checks
app/services/storage.py          temp storage + metadata
tests/                           56 tests
```
