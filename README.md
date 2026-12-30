# CodeMentor AI

CodeMentor AI is a DSA practice app that reviews submitted solutions, identifies mistake patterns, and keeps a history for revision. It uses a Streamlit interface, a FastAPI API, and a Celery worker that runs retrieval and an OpenAI review in the background.

## Features

- Register or log in, fetch a LeetCode problem by slug, and submit code for review.
- Follow review progress through server-sent events (SSE), with status polling as a fallback.
- See a redo list, due revisions, flashcards, a topic heatmap, and pattern statistics based on saved reviews.
- Inspect API and worker metrics with Prometheus and Grafana.

## Review flow

```mermaid
flowchart LR
    UI[Streamlit] -->|POST /review_code| API[FastAPI]
    API -->|task| MQ[RabbitMQ]
    MQ --> Worker[Celery worker]
    Worker --> RAG[FAISS and DSA notes]
    RAG --> AI[OpenAI review]
    AI --> Worker
    Worker --> Mongo[(MongoDB)]
    Worker --> Redis[(Valkey)]
    Redis -->|status and result| API
    API --> UI
```

1. The UI sends code and problem details to `POST /review_code` with a bearer token. The API returns a `review_id` and an initial status.
2. The worker retrieves relevant DSA notes, runs the LangGraph knowledge and review nodes, and receives a structured review.
3. For a detected mistake, the pipeline stores the review in MongoDB, adds the problem to the redo list, and schedules the pattern for revision. An optimal solution clears that problem from the redo list.
4. The worker writes the result and status to Valkey. The UI listens to `/review_stream/{review_id}` or falls back to `/review_status/{review_id}`. Status and review cache entries expire after 24 hours; saved MongoDB records remain.

The current review flow starts or resets a mistaken pattern at level 1, due in one day. `backend/app/spaced.py` defines more intervals, but this flow does not advance mastery levels.

## Run with Docker Compose

Prerequisites: Docker with Compose and an OpenAI API key. Create a root `.env` file (ignored by Git):

```dotenv
OPENAI_API_KEY=your_api_key
SECRET_KEY=replace_with_a_random_secret_at_least_32_characters_long
```

The API and worker both read this file. Start the services with:

```bash
docker compose up --build
```

| Service | Address |
| --- | --- |
| Streamlit UI | http://localhost:8501 |
| FastAPI docs | http://localhost:18000/docs |
| FastAPI metrics | http://localhost:18000/metrics |
| Prometheus | http://localhost:19090 |
| Grafana | http://localhost:13000 |
| RabbitMQ management | http://localhost:15672 |

Compose also exposes MongoDB on port `27017`, Valkey on `6379`, and RabbitMQ on `5672`. The UI reaches the API through the Compose network at `http://backend:8000`.

**Current setup caveats:** `backend/app/agents.py` imports `langgraph`, but the root `requirements.txt` does not list it, so add that dependency before building the backend and worker images. The SSE handler in `frontend/app.py` calls `json.loads` without importing `json`; its polling fallback can still retrieve a completed review.

## Repository map

| Path | Responsibility |
| --- | --- |
| `frontend/app.py` | Streamlit screens, review submission, progress display, and analytics views |
| `backend/app/main.py` | API routes, task enqueueing, SSE/status endpoints, and metrics |
| `workers/celery_app.py`, `workers/review_task.py` | Celery setup and background review task |
| `backend/app/review_pipeline.py` | Review cache, AI orchestration, persistence, and revision scheduling |
| `backend/app/agents.py` | LangGraph nodes, OpenAI prompt, and review schema |
| `backend/app/rag.py` | FAISS retrieval over DSA notes and context cache |
| `backend/app/db.py`, `backend/app/auth.py` | MongoDB collections and JWT authentication |
| `backend/app/spaced.py`, `backend/app/flashcards.py`, `backend/app/heatmap.py` | Revision intervals and learning views |
| `backend/knowledge/dsa_notes.txt`, `backend/app/faiss_index/` | Retrieval source and local FAISS index |
| `observability/prometheus.yml` | API and worker metric scrape targets |
| `SYSTEM_DESIGN.md` | Broader design notes; check current code for implementation details |

## API at a glance

| Endpoint | Purpose |
| --- | --- |
| `POST /register`, `POST /login` | Create an account and obtain a JWT |
| `GET /fetch-problem?slug=...` | Fetch problem details from LeetCode |
| `POST /review_code` | Enqueue a review; requires bearer token |
| `GET /review_stream/{review_id}`, `GET /review_status/{review_id}` | Follow a review by ID |
| `GET /revision-today`, `GET /redo-list`, `DELETE /redo-list/{slug}` | Revision and redo data; requires bearer token |
| `GET /flashcards`, `GET /heatmap`, `GET /mistake-history`, `GET /pattern-stats` | Learning data; requires bearer token |
| `GET /rag/evaluate`, `GET /metrics` | Retrieval benchmark and API metrics |

## Suggested reading order

Trace one `review_id` from `frontend/app.py` to `backend/app/main.py`, then `workers/review_task.py`, `backend/app/review_pipeline.py`, `backend/app/agents.py`, and `backend/app/rag.py`. After that, read the MongoDB-backed learning views.
