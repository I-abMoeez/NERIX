"""Application entry point.

Run from the backend/ folder with:   uvicorn app.main:app --reload
Then open:                           http://localhost:8000/docs
"""
import shutil
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import get_settings
from app.routers import videos
from app.services import storage

settings = get_settings()

from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4
import logging
from fastapi import Depends, FastAPI, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.config import UPLOAD_DIR, OUTPUT_DIR, TEMP_FILE_TTL_HOURS
from app.database import Base, engine, get_db
from app.models import Job, JobStatus, Project
from app.schemas import CreateJobRequest
from app.queue import enqueue_processing

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)
app = FastAPI(title="Jobs, Database and Storage API", version="1.0.0")

@app.on_event("startup")
def startup():
    Base.metadata.create_all(bind=engine)
    Path(UPLOAD_DIR).mkdir(parents=True, exist_ok=True)
    Path(OUTPUT_DIR).mkdir(parents=True, exist_ok=True)

def serialize_job(job):
    return {"job_id": job.id, "project_id": job.project_id, "status": job.status.value,
            "progress": job.progress, "stage": job.stage, "clip_timestamps": job.clip_timestamps,
            "options": job.options, "result": job.result, "error_message": job.error_message,
            "created_at": job.created_at, "updated_at": job.updated_at,
            "started_at": job.started_at, "finished_at": job.finished_at}

@app.get("/api/health")
def health(): return {"status": "ok"}

@app.post("/api/jobs", status_code=201)
def create_job(payload: CreateJobRequest, db: Session = Depends(get_db)):
    matches = [p for p in Path(UPLOAD_DIR).glob(f"{payload.video_id}.*") if p.is_file()]
    if not matches:
        raise HTTPException(404, "Uploaded source video not found. Check Task 2 and UPLOAD_DIR.")
    project_id, job_id = str(uuid4()), str(uuid4())
    project = Project(id=project_id, name=payload.project_name, source_video_id=payload.video_id,
                      source_path=str(matches[0].resolve()), metadata_json=payload.project_metadata)
    job = Job(id=job_id, project_id=project_id, status=JobStatus.uploaded, progress=0,
              stage="queued", clip_timestamps=[x.model_dump() for x in payload.clip_timestamps],
              options=payload.options)
    db.add_all([project, job]); db.commit()
    try: enqueue_processing(job_id)
    except Exception as exc:
        job.status = JobStatus.failed
        job.stage = "queue unavailable"
        job.error_message = f"Could not enqueue processing job: {exc}"
        job.finished_at = datetime.now(timezone.utc)
        db.commit()
        raise HTTPException(503, "Job was saved but Redis queue is unavailable.")
    db.refresh(job)
    return serialize_job(job)

@app.get("/api/jobs/{job_id}")
def get_job(job_id: str, db: Session = Depends(get_db)):
    job = db.get(Job, job_id)
    if job is None: raise HTTPException(404, "Job not found.")
    return serialize_job(job)

@app.get("/api/projects/{project_id}")
def get_project(project_id: str, db: Session = Depends(get_db)):
    project = db.get(Project, project_id)
    if project is None: raise HTTPException(404, "Project not found.")
    return {"project_id": project.id, "name": project.name,
            "source_video_id": project.source_video_id, "metadata": project.metadata_json,
            "created_at": project.created_at, "jobs": [serialize_job(j) for j in project.jobs]}

@app.get("/api/projects")
def list_projects(db: Session = Depends(get_db)):
    rows = db.scalars(select(Project).order_by(Project.created_at.desc())).all()
    return [{"project_id": p.id, "name": p.name, "source_video_id": p.source_video_id,
             "created_at": p.created_at} for p in rows]

@app.post("/api/admin/cleanup")
def cleanup_temporary_files(db: Session = Depends(get_db)):
    root = Path(UPLOAD_DIR); root.mkdir(parents=True, exist_ok=True)
    cutoff = datetime.now(timezone.utc) - timedelta(hours=TEMP_FILE_TTL_HOURS)
    active = set(db.scalars(select(Project.source_path).join(Job, Job.project_id == Project.id)
                .where(Job.status.in_([JobStatus.uploaded, JobStatus.processing]))).all())
    deleted = []
    for path in root.iterdir():
        if not path.is_file() or str(path.resolve()) in active: continue
        modified = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
        if modified < cutoff:
            path.unlink(missing_ok=True); deleted.append(path.name)
    return {"deleted_count": len(deleted), "deleted_files": deleted, "ttl_hours": TEMP_FILE_TTL_HOURS}

@asynccontextmanager
async def lifespan(app: FastAPI):
    storage.temp_dir()  # make sure the temp folder exists
    storage.cleanup_old_uploads()  # drop uploads older than TEMP_TTL_HOURS
    yield


app = FastAPI(title=settings.app_name, version=settings.version, lifespan=lifespan)

# CORS: lets the React app (a different origin, e.g. localhost:5173) call this API from the browser.
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(videos.router)


@app.get("/api/health", tags=["system"], summary="Health check")
def health():
    """Returns 200 when the backend is running. `ffprobe` = video validation available; `url_import_enabled` = links feature on."""
    return {
        "status": "ok",
        "service": settings.app_name,
        "version": settings.version,
        "ffprobe": shutil.which(settings.ffprobe_bin) is not None,
        "url_import_enabled": settings.url_import_enabled,
        "time": datetime.now(timezone.utc).isoformat(),
    }
