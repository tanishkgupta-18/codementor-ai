from .celery_app import celery_app
from backend.app.review_pipeline import run_full_review_pipeline
import redis
import os
import json
import time
import logging
from prometheus_client import Counter, Histogram, start_http_server

# ---------- Prometheus for Worker ----------
try:
    start_http_server(9100)
except Exception:
    # Handle port re-use during reload
    pass

TASK_COUNT = Counter(
    "celery_tasks_total",
    "Total Celery Tasks Executed"
)

TASK_LATENCY = Histogram(
    "celery_task_latency_seconds",
    "Time spent processing review task"
)

# ---------- Logging ----------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s"
)
logger = logging.getLogger(__name__)

# ---------- Redis ----------
REDIS_HOST = os.getenv("REDIS_HOST", "localhost")
r = redis.Redis(host=REDIS_HOST, port=6379, db=1)


@celery_app.task(
    queue="review_queue",
    bind=True,
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_kwargs={"max_retries": 3}
)
def review_code_task(self, review_id, code, user_id, title, description, topics):
    start_time = time.time()
    TASK_COUNT.inc()

    logger.info(f"Started review task | review_id={review_id}")

    # Emit initial progress to Redis Pub/Sub for SSE listeners
    channel = f"channel:review:{review_id}"
    try:
        r.publish(channel, json.dumps({
            "review_id": review_id,
            "status": "PROCESSING",
            "step": "WORKER_RECEIVED",
            "message": "Worker dequeued task from review_queue"
        }))
    except Exception:
        pass

    try:
        r.set(f"review:{review_id}", "PROCESSING", ex=86400)

        result = run_full_review_pipeline(
            code, user_id, title, description, topics, review_id=review_id
        )

        review_text = result["review"]

        r.set(f"review:{review_id}:result", review_text, ex=86400)
        r.set(f"review:{review_id}", "DONE", ex=86400)

        latency = time.time() - start_time
        TASK_LATENCY.observe(latency)

        logger.info(f"Completed review | review_id={review_id} | {latency:.2f}s")

    except Exception as e:
        logger.error(f"Error in review task | review_id={review_id} | {str(e)}")
        # Check if max retries reached or in final attempt
        is_final_failure = getattr(self.request, "retries", 0) >= 3
        if is_final_failure:
            r.set(f"review:{review_id}", "FAILED", ex=86400)
            r.set(f"review:{review_id}:error", str(e), ex=86400)
            try:
                r.publish(channel, json.dumps({
                    "review_id": review_id,
                    "status": "FAILED",
                    "step": "ERROR",
                    "error": str(e)
                }))
            except Exception:
                pass
        else:
            r.set(f"review:{review_id}:error", f"Retrying: {str(e)}", ex=86400)
            try:
                r.publish(channel, json.dumps({
                    "review_id": review_id,
                    "status": "RETRYING",
                    "step": "RETRY",
                    "error": str(e)
                }))
            except Exception:
                pass
        raise e
