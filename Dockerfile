# syntax=docker/dockerfile:1

# ---------- Frontend build ----------
FROM node:20-alpine AS frontend-build
WORKDIR /src/frontend
COPY frontend/package.json ./
RUN npm install --no-audit --no-fund
COPY frontend/ ./
ARG VITE_BASE=/agent_scope/
ARG VITE_API_BASE=/agent_scope/api
ENV VITE_BASE=${VITE_BASE} \
    VITE_API_BASE=${VITE_API_BASE}
RUN npm run build

# ---------- Backend runtime ----------
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1
WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*

COPY backend/requirements.txt /app/backend/requirements.txt
RUN pip install --upgrade pip && pip install -r /app/backend/requirements.txt

COPY backend /app/backend
COPY scope /app/scope
COPY deploy /app/deploy
COPY --from=frontend-build /src/frontend/dist /app/frontend/dist

RUN mkdir -p /app/backend/uploads/agents \
    && useradd --create-home --uid 10001 appuser \
    && chown -R appuser:appuser /app/backend /app/scope /app/frontend
USER appuser

WORKDIR /app/backend
EXPOSE 8000
VOLUME ["/app/backend/uploads"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8000/api/health || exit 1

CMD ["python", "run.py"]
