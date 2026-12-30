from datetime import datetime, timezone
from backend.app.patterns import normalize_pattern
from backend.app.db import reviews, redo_list, revision_queue
from backend.app.spaced import next_date
from backend.app.agents import build_graph
import re
import os
import hashlib
import json
import redis
import logging

logger = logging.getLogger(__name__)

graph = build_graph()

# Valkey / Redis
REDIS_HOST = os.getenv("REDIS_HOST", "localhost")
r = redis.Redis(host=REDIS_HOST, port=6379, db=1)


def publish_sse_progress(review_id: str, step: str, message: str, status: str = "PROCESSING", extra: dict = None):
    """Publishes a real-time progress event to Redis Pub/Sub for SSE listeners."""
    if not review_id:
        return
    try:
        payload = {
            "review_id": review_id,
            "status": status,
            "step": step,
            "message": message,
            "timestamp": datetime.now(timezone.utc).isoformat()
        }
        if extra:
            payload.update(extra)
        channel = f"channel:review:{review_id}"
        r.publish(channel, json.dumps(payload))
    except Exception as e:
        logger.debug(f"Redis publish skipped or failed ({e})")


def extract(field, text):
    """
    Safely extracts the section text for a given field header,
    taking all content up to the next recognized header or end of text.
    """
    if not text:
        return "Unknown"

    headers = ["MISTAKE", "PATTERN", "COMPLEXITY", "REMINDER", "CORRECTED CODE"]

    # Match target header with optional markdown asterisks (e.g. **PATTERN:** or PATTERN:)
    header_pattern = rf"(?:^|\n)\s*(?:\*+|#+)?\s*{re.escape(field)}\s*(?:\*+)?\s*:\s*"
    match = re.search(header_pattern, text, re.IGNORECASE)
    if not match:
        return "Unknown"

    start_pos = match.end()
    remaining = text[start_pos:]

    # Match the earliest occurrence of any other header
    other_headers = [h for h in headers if h.upper() != field.upper()]
    other_pattern = r"(?:^|\n)\s*(?:\*+|#+)?\s*(?:" + "|".join(other_headers) + r")\s*(?:\*+)?\s*:\s*"
    next_match = re.search(other_pattern, remaining, re.IGNORECASE)

    if next_match:
        extracted = remaining[:next_match.start()]
    else:
        extracted = remaining

    extracted = extracted.strip()
    extracted = re.sub(r"^\*+|\*+$", "", extracted).strip()
    return extracted if extracted else "Unknown"


def run_full_review_pipeline(code, user_id, title, description, topics, review_id=None):
    clean_slug = title.strip().lower().replace(" ", "-")

    # ---------- 1. COMPOSITE REVIEW CACHE (User + Problem + Code Hash) ----------
    code_hash = hashlib.sha256(code.strip().encode()).hexdigest()
    review_cache_key = f"review_cache:{user_id}:{clean_slug}:{code_hash}"

    cached_review = r.get(review_cache_key)
    if cached_review:
        logger.info(f"Composite review cache HIT | key={review_cache_key}")
        result_dict = json.loads(cached_review)
        publish_sse_progress(
            review_id,
            step="CACHE_HIT",
            message="Retrieved review instantly from in-memory cache",
            status="DONE",
            extra={"result": result_dict.get("review", "")}
        )
        return result_dict

    # ---------- 2. ACTUAL AI REVIEW VIA LANGGRAPH ----------
    publish_sse_progress(review_id, step="RETRIEVING_CONTEXT", message="Querying FAISS vector index for algorithmic invariants")
    
    result = graph.invoke({
        "title": title,
        "description": description,
        "code": code,
        "context": "",
        "review": "",
        "structured_review": None
    })

    publish_sse_progress(review_id, step="AI_EVALUATION", message="Evaluating code invariants & pattern taxonomy via GPT-4.1-mini")

    review_text = result["review"]
    structured_review = result.get("structured_review") or {}
    now = datetime.now(timezone.utc)

    # ---------- 3. HANDLE OPTIMAL SOLUTION (NO MISTAKE) ----------
    is_optimal = structured_review.get("is_optimal", False) or ("NO_MISTAKE" in review_text)

    if is_optimal:
        try:
            # If user successfully solved it, remove from redo list
            redo_list.delete_one({"user_id": user_id, "slug": clean_slug})
        except Exception as e:
            logger.warning(f"Failed to clear redo list entry for {clean_slug}: {e}")

        final_result = {
            "review": "Your solution is already optimal. No mistakes detected.",
            "structured": {
                "is_optimal": True,
                "mistake": "NO_MISTAKE",
                "pattern": "NO_MISTAKE",
                "complexity": "Optimal",
                "reminder": "Maintain current optimal invariants",
                "corrected_code": code
            }
        }
        r.set(review_cache_key, json.dumps(final_result), ex=86400)
        publish_sse_progress(
            review_id,
            step="COMPLETED",
            message="Optimal solution validated",
            status="DONE",
            extra={"result": final_result["review"]}
        )
        return final_result

    # ---------- 4. PARSE MISTAKE & PATTERN WITH STRUCTURED PRIORITY ----------
    raw_pattern = structured_review.get("pattern")
    if not raw_pattern or raw_pattern == "Unknown":
        raw_pattern = extract("PATTERN", review_text)
    pattern = normalize_pattern(raw_pattern)

    mistake = structured_review.get("mistake")
    if not mistake or mistake == "Unknown":
        mistake = extract("MISTAKE", review_text)

    publish_sse_progress(review_id, step="PERSISTING_DATA", message=f"Updating spaced repetition for pattern: {pattern}")

    # ---------- 5. SPACED REPETITION (RELAPSE LOGIC) ----------
    try:
        rq = revision_queue.find_one({"user_id": user_id, "pattern": pattern})
        if not rq:
            # New pattern failure -> Schedule initial review for tomorrow (Level 1)
            revision_queue.insert_one({
                "user_id": user_id,
                "pattern": pattern,
                "level": 1,
                "next_revision": next_date(1),
                "created_at": now,
                "updated_at": now
            })
        else:
            # Relapse: User failed this pattern again -> Reset level to 1 (review tomorrow)
            revision_queue.update_one(
                {"_id": rq["_id"]},
                {"$set": {"level": 1, "next_revision": next_date(1), "updated_at": now}}
            )
    except Exception as e:
        logger.error(f"Error updating revision_queue: {e}")

    # ---------- 6. SAVE REVIEW HISTORY ----------
    try:
        reviews.insert_one({
            "user_id": user_id,
            "title": title,
            "slug": clean_slug,
            "topics": topics,
            "pattern": pattern,
            "mistake": mistake,
            "review": review_text,
            "date": now
        })
    except Exception as e:
        logger.error(f"Error saving review to MongoDB: {e}")

    # ---------- 7. UPDATE REDO LIST ----------
    try:
        if not redo_list.find_one({"user_id": user_id, "slug": clean_slug}):
            redo_list.insert_one({
                "user_id": user_id,
                "title": title,
                "slug": clean_slug,
                "pattern": pattern,
                "mistake": mistake,
                "added_on": now
            })
    except Exception as e:
        logger.error(f"Error updating redo_list: {e}")

    final_result = {
        "review": review_text,
        "structured": structured_review
    }

    # ---------- 8. STORE REVIEW CACHE (24h TTL) ----------
    r.set(review_cache_key, json.dumps(final_result), ex=86400)

    publish_sse_progress(
        review_id,
        step="COMPLETED",
        message="Review pipeline completed successfully",
        status="DONE",
        extra={"result": review_text}
    )

    return final_result
