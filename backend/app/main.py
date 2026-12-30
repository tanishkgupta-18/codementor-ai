from fastapi import FastAPI, Query, Depends, Request, HTTPException
from starlette.responses import Response, StreamingResponse
from pydantic import BaseModel, EmailStr

from typing import List
import requests
import uuid
import os
import redis
import time
import json
import asyncio
import logging
from datetime import datetime, timezone

from prometheus_client import Counter, Histogram, generate_latest, CONTENT_TYPE_LATEST

from workers.review_task import review_code_task
from backend.app.db import users, redo_list, revision_queue, reviews
from backend.app.auth import (
    hash_password,
    verify_password,
    create_token,
    get_current_user,
)
from backend.app.heatmap import topic_heatmap
from backend.app.flashcards import get_flashcards
from backend.app.rag_eval import run_rag_evaluation


# ---------- METRICS ----------
REQUEST_COUNT = Counter(
    "fastapi_requests_total",
    "Total FastAPI Requests",
    ["method", "endpoint"]
)

REQUEST_LATENCY = Histogram(
    "fastapi_request_latency_seconds",
    "Latency per endpoint",
    ["endpoint"]
)


app = FastAPI(
    title="CodeMentor AI Gateway",
    description="Asynchronous DSA code review, RAG evaluation, and spaced repetition platform",
    version="2.0.0"
)

# ---------- LOGGING ----------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s"
)
logger = logging.getLogger(__name__)


# ---------- MIDDLEWARE FOR METRICS (WITH HIGH-CARDINALITY NORMALIZATION) ----------
@app.middleware("http")
async def metrics_middleware(request: Request, call_next):
    start_time = time.time()

    response = await call_next(request)

    latency = time.time() - start_time
    path = request.url.path

    # Normalize parameterized dynamic paths to prevent Prometheus high-cardinality memory leaks
    if path.startswith("/review_status/"):
        endpoint = "/review_status/{review_id}"
    elif path.startswith("/review_stream/"):
        endpoint = "/review_stream/{review_id}"
    elif path.startswith("/redo-list/") and request.method == "DELETE":
        endpoint = "/redo-list/{slug}"
    else:
        route = request.scope.get("route")
        endpoint = route.path if route else path

    REQUEST_COUNT.labels(request.method, endpoint).inc()
    REQUEST_LATENCY.labels(endpoint).observe(latency)

    logger.info(f"{request.method} {endpoint} | {latency:.3f}s")

    return response


# ---------- /metrics endpoint for Prometheus ----------
@app.get("/metrics")
def metrics():
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


# ---------- Valkey / Redis (review status DB) ----------
REDIS_HOST = os.getenv("REDIS_HOST", "localhost")
r = redis.Redis(host=REDIS_HOST, port=6379, db=1)


# ---------- Request Models ----------
class AuthRequest(BaseModel):
    email: str
    password: str


class ReviewRequest(BaseModel):
    code: str
    title: str
    description: str
    topics: List[str]


# ---------- AUTH ----------
@app.post("/register")
def register(data: AuthRequest):
    email = data.email.strip().lower()
    if not email or not data.password:
        raise HTTPException(status_code=400, detail="Email and password cannot be empty")

    if users.find_one({"email": email}):
        raise HTTPException(status_code=400, detail="User already exists with this email")

    users.insert_one({
        "email": email,
        "password": hash_password(data.password),
        "created_at": datetime.now(timezone.utc)
    })
    return {"message": "User registered successfully"}


@app.post("/login")
def login(data: AuthRequest):
    email = data.email.strip().lower()
    user = users.find_one({"email": email})
    if not user or not verify_password(data.password, user["password"]):
        raise HTTPException(status_code=401, detail="Invalid email or password")

    token = create_token({"email": user["email"]})
    return {"token": token}


# ---------- FETCH PROBLEM ----------
@app.get("/fetch-problem")
def fetch_problem(slug: str = Query(...)):
    clean_slug = slug.strip().lower()
    url = "https://leetcode.com/graphql"
    query = """
    query getQuestion($titleSlug: String!) {
      question(titleSlug: $titleSlug) {
        title
        content
        topicTags { name }
      }
    }
    """
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Referer": "https://leetcode.com"
    }

    try:
        res = requests.post(
            url,
            json={"query": query, "variables": {"titleSlug": clean_slug}},
            headers=headers,
            timeout=10
        )
        if res.status_code != 200:
            raise HTTPException(status_code=502, detail="Failed to connect to LeetCode API")

        body = res.json()
        q = body.get("data", {}).get("question")
        if not q:
            raise HTTPException(status_code=404, detail=f"Problem '{clean_slug}' not found on LeetCode")

        return {
            "title": q["title"],
            "description": q["content"] or "",
            "topics": [t["name"] for t in q.get("topicTags", [])]
        }
    except HTTPException:
        raise
    except requests.exceptions.RequestException as e:
        raise HTTPException(status_code=504, detail=f"LeetCode request error: {str(e)}")


# ---------- REVIEW CODE (ASYNC WITH CELERY) ----------
@app.post("/review_code")
def review_code(req: ReviewRequest, user_id: str = Depends(get_current_user)):
    review_id = str(uuid.uuid4())

    logger.info(f"Review requested by {user_id} | title={req.title}")

    # Mark as PROCESSING initially with 24h TTL
    r.set(f"review:{review_id}", "PROCESSING", ex=86400)

    review_code_task.delay(
        review_id,
        req.code,
        user_id,
        req.title,
        req.description,
        req.topics
    )

    return {"review_id": review_id, "status": "PROCESSING"}


# ---------- REVIEW STATUS (SHORT POLLING) ----------
@app.get("/review_status/{review_id}")
def review_status(review_id: str):
    status = r.get(f"review:{review_id}")

    if not status:
        return {"status": "NOT_FOUND"}

    status_str = status.decode()

    if status_str == "DONE":
        result_bytes = r.get(f"review:{review_id}:result")
        result = result_bytes.decode() if result_bytes else ""
        return {"status": "DONE", "result": result}
    elif status_str == "FAILED":
        err_bytes = r.get(f"review:{review_id}:error")
        error_msg = err_bytes.decode() if err_bytes else "Internal error during review execution"
        return {"status": "FAILED", "error": error_msg}
    elif status_str == "RETRYING":
        err_bytes = r.get(f"review:{review_id}:error")
        error_msg = err_bytes.decode() if err_bytes else "Retrying"
        return {"status": "RETRYING", "error": error_msg}

    return {"status": "PROCESSING"}


# ---------- REVIEW STATUS (REAL-TIME SSE STREAMING) ----------
@app.get("/review_stream/{review_id}")
async def review_stream(review_id: str):
    """
    Server-Sent Events (SSE) endpoint providing real-time progress updates
    for an in-flight review task. Emits progress milestones and the final result.
    """
    async def event_generator():
        # Check initial status in Valkey
        initial_status = r.get(f"review:{review_id}")
        if not initial_status:
            yield f"event: error\ndata: {json.dumps({'status': 'NOT_FOUND', 'message': 'Review task not found or expired'})}\n\n"
            return

        status_str = initial_status.decode()
        if status_str == "DONE":
            result_bytes = r.get(f"review:{review_id}:result")
            result = result_bytes.decode() if result_bytes else ""
            yield f"event: result\ndata: {json.dumps({'status': 'DONE', 'result': result})}\n\n"
            return
        elif status_str == "FAILED":
            err_bytes = r.get(f"review:{review_id}:error")
            error_msg = err_bytes.decode() if err_bytes else "Internal execution error"
            yield f"event: error\ndata: {json.dumps({'status': 'FAILED', 'error': error_msg})}\n\n"
            return

        # Emit initial progress milestone
        yield f"event: progress\ndata: {json.dumps({'status': 'PROCESSING', 'step': 'INITIALIZED', 'message': 'Connected to review task stream'})}\n\n"

        pubsub = r.pubsub()
        channel_name = f"channel:review:{review_id}"
        pubsub.subscribe(channel_name)

        timeout_seconds = 60
        start_wait = time.time()

        try:
            while time.time() - start_wait < timeout_seconds:
                # Non-blocking read from Redis Pub/Sub
                message = pubsub.get_message(ignore_subscribe_messages=True, timeout=0.5)
                if message and message.get("type") == "message":
                    raw_data = message.get("data")
                    if raw_data:
                        msg_str = raw_data.decode() if isinstance(raw_data, bytes) else str(raw_data)
                        try:
                            event_data = json.loads(msg_str)
                            if event_data.get("status") == "DONE":
                                yield f"event: result\ndata: {msg_str}\n\n"
                                return
                            elif event_data.get("status") == "FAILED":
                                yield f"event: error\ndata: {msg_str}\n\n"
                                return
                            else:
                                yield f"event: progress\ndata: {msg_str}\n\n"
                        except json.JSONDecodeError:
                            yield f"event: progress\ndata: {json.dumps({'message': msg_str})}\n\n"

                # Double check Valkey key in case pubsub event occurred before subscription
                current_status = r.get(f"review:{review_id}")
                if current_status:
                    cur_str = current_status.decode()
                    if cur_str == "DONE":
                        result_bytes = r.get(f"review:{review_id}:result")
                        result = result_bytes.decode() if result_bytes else ""
                        yield f"event: result\ndata: {json.dumps({'status': 'DONE', 'result': result})}\n\n"
                        return
                    elif cur_str == "FAILED":
                        err_bytes = r.get(f"review:{review_id}:error")
                        err_str = err_bytes.decode() if err_bytes else "Task failed"
                        yield f"event: error\ndata: {json.dumps({'status': 'FAILED', 'error': err_str})}\n\n"
                        return

                await asyncio.sleep(0.4)

            yield f"event: timeout\ndata: {json.dumps({'status': 'TIMEOUT', 'message': 'Task streaming reached 60s timeout guard'})}\n\n"
        finally:
            pubsub.unsubscribe(channel_name)
            pubsub.close()

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no"
        }
    )


# ---------- RAG EVALUATION BENCHMARK ----------
@app.get("/rag/evaluate")
def evaluate_rag_endpoint(top_k: int = Query(4, ge=1, le=10)):
    """
    Executes automated RAG evaluation benchmark measuring Precision@1, Recall@K,
    Mean Reciprocal Rank (MRR), and cache acceleration factor across canonical DSA queries.
    """
    return run_rag_evaluation(top_k=top_k)


# ---------- ANALYTICS ----------
@app.get("/heatmap")
def get_heatmap(user_id: str = Depends(get_current_user)):
    return topic_heatmap(user_id)


@app.get("/flashcards")
def flashcards(user_id: str = Depends(get_current_user)):
    return get_flashcards(user_id)


@app.get("/revision-today")
def revision_today(user_id: str = Depends(get_current_user)):
    now = datetime.now(timezone.utc)
    return list(
        revision_queue.find(
            {"user_id": user_id, "next_revision": {"$lte": now}},
            {"_id": 0}
        ).sort("next_revision", 1)
    )


@app.get("/redo-list")
def get_redo_list(user_id: str = Depends(get_current_user)):
    return list(redo_list.find({"user_id": user_id}, {"_id": 0}))


@app.delete("/redo-list/{slug}")
def remove_redo(slug: str, user_id: str = Depends(get_current_user)):
    redo_list.delete_one({"user_id": user_id, "slug": slug})
    return {"message": "Removed"}


@app.get("/mistake-history")
def mistake_history(user_id: str = Depends(get_current_user)):
    pipeline = [
        {"$match": {"user_id": user_id}},
        {"$group": {"_id": "$pattern", "count": {"$sum": 1}}},
        {"$project": {"pattern": "$_id", "count": 1, "_id": 0}},
        {"$sort": {"count": -1}}
    ]
    return list(reviews.aggregate(pipeline))


@app.get("/pattern-stats")
def pattern_stats(user_id: str = Depends(get_current_user)):
    pipeline = [
        {"$match": {"user_id": user_id}},
        {
            "$group": {
                "_id": "$pattern",
                "count": {"$sum": 1},
                "last_date": {"$max": "$date"}
            }
        },
        {"$project": {"pattern": "$_id", "count": 1, "last_date": 1, "_id": 0}},
        {"$sort": {"count": -1}}
    ]

    data = list(reviews.aggregate(pipeline))

    for d in data:
        if d["count"] >= 4:
            d["status"] = "Critical"
        elif d["count"] >= 2:
            d["status"] = "Weak"
        else:
            d["status"] = "Improving"

    return data
