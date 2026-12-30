from backend.app.db import reviews
from datetime import datetime, timezone
from collections import defaultdict


def topic_heatmap(user_id: str):
    data = list(reviews.find({"user_id": user_id}))

    topic_last_date = defaultdict(lambda: None)

    for doc in data:
        doc_date = doc.get("date")
        if not doc_date:
            continue
        # Ensure UTC timezone awareness
        if doc_date.tzinfo is None:
            doc_date = doc_date.replace(tzinfo=timezone.utc)

        for t in doc.get("topics", []):
            if topic_last_date[t] is None or doc_date > topic_last_date[t]:
                topic_last_date[t] = doc_date

    result = []
    now = datetime.now(timezone.utc)

    for topic, last_date in topic_last_date.items():
        days_gap = (now - last_date).days

        if days_gap <= 2:
            status = "Fresh"
        elif days_gap <= 5:
            status = "Revise Soon"
        else:
            status = "Forgotten"

        result.append({
            "topic": topic,
            "days_since_practice": max(0, days_gap),
            "status": status
        })

    return result

