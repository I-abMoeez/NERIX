from redis import Redis
from rq import Queue
from app.config import REDIS_URL
redis_connection = Redis.from_url(REDIS_URL)
job_queue = Queue("video-processing", connection=redis_connection, default_timeout=3600)
def enqueue_processing(job_id: str):
    return job_queue.enqueue("app.worker.process_video_job", job_id, job_timeout=3600, result_ttl=86400, failure_ttl=604800)
