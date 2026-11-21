"""RQ worker. Connect run_video_pipeline() to the Task 7 FFmpeg service."""
from datetime import datetime, timezone
import traceback
from app.database import SessionLocal
from app.models import Job, JobStatus

def update_job(job_id, status=None, progress=None, stage=None, result=None, error_message=None, finished=False):
    with SessionLocal() as db:
        job = db.get(Job, job_id)
        if job is None: return
        if status is not None: job.status = status
        if progress is not None: job.progress = max(0, min(100, progress))
        if stage is not None: job.stage = stage
        if result is not None: job.result = result
        if error_message is not None: job.error_message = error_message[:8000]
        if finished: job.finished_at = datetime.now(timezone.utc)
        db.commit()

def run_video_pipeline(job_id, data):
    # TODO: call Task 7's FFmpeg shorts generator here; persist progress after each clip.
    update_job(job_id, progress=10, stage="validating source")
    update_job(job_id, progress=35, stage="preparing clips")
    update_job(job_id, progress=70, stage="generating outputs")
    return {"message": "Worker pipeline completed. Connect Task 7 FFmpeg generation here.",
            "requested_clip_count": len(data["clip_timestamps"]), "clips": []}

def process_video_job(job_id):
    with SessionLocal() as db:
        job = db.get(Job, job_id)
        if job is None: return
        job.status = JobStatus.processing
        job.progress = 1
        job.stage = "starting worker"
        job.started_at = datetime.now(timezone.utc)
        project = job.project
        data = {"project": {"id": project.id, "name": project.name,
                "source_video_id": project.source_video_id, "source_path": project.source_path,
                "metadata": project.metadata_json},
                "clip_timestamps": job.clip_timestamps, "options": job.options}
        db.commit()
    try:
        result = run_video_pipeline(job_id, data)
        update_job(job_id, status=JobStatus.completed, progress=100, stage="completed",
                   result=result, finished=True)
    except Exception:
        update_job(job_id, status=JobStatus.failed, stage="failed",
                   error_message=traceback.format_exc(), finished=True)
        raise
