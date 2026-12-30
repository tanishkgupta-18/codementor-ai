from pymongo import MongoClient
import os
import logging

logger = logging.getLogger(__name__)

MONGO_URI = os.getenv("MONGO_URI", "mongodb://localhost:27017")
try:
    client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=2000)
    db = client["codementor"]
except Exception as e:
    logger.warning(f"Failed to initialize MongoClient with MONGO_URI ({e}). Falling back to local MongoDB.")
    client = MongoClient("mongodb://localhost:27017", serverSelectionTimeoutMS=2000)
    db = client["codementor"]


reviews = db["reviews"]
users = db["users"]
redo_list = db["redo_list"]
revision_queue = db["revision_queue"]

# Ensure essential indexes for performance and uniqueness
try:
    users.create_index("email", unique=True)
    reviews.create_index([("user_id", 1), ("date", -1)])
    revision_queue.create_index([("user_id", 1), ("pattern", 1)])
    redo_list.create_index([("user_id", 1), ("slug", 1)])
except Exception:
    pass

