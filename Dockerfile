# syntax=docker/dockerfile:1

# ── Stage 1: build the Vue frontend ──────────────────────────────────
FROM node:20-slim AS frontend

WORKDIR /app/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# ── Stage 2: FastAPI backend that also serves the built frontend ─────
FROM python:3.10-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    WCA_HOST=0.0.0.0 \
    WCA_PORT=8000

WORKDIR /app

# Only what the web app imports at startup: fastapi/uvicorn (+ pyyaml/pyvis
# for the legacy CLI routes). LLM SDKs stay out of the image on purpose —
# the web UI never calls a model.
RUN pip install --no-cache-dir "fastapi>=0.104.0" "uvicorn>=0.24.0" "pyyaml>=6.0" "pyvis>=0.3.2" "pydantic>=2.0"

COPY api ./api
COPY reasoning ./reasoning
COPY dynamic ./dynamic
COPY static ./static
COPY core ./core
COPY fusion ./fusion
COPY query ./query
COPY visualization ./visualization
COPY main.py ./
COPY --from=frontend /app/frontend/dist ./frontend/dist

# Serve the SPA from FastAPI (see api/server.py) on the platform's port.
EXPOSE 8000
CMD ["sh", "-c", "python -m uvicorn api.server:app --host 0.0.0.0 --port ${PORT:-8000}"]
