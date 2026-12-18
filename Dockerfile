# The FastAPI image serves the built SPA: one deployable, no CORS.

FROM node:24-alpine AS spa
WORKDIR /build/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
# The Guide screen bundles these pages, read from the repository root as in a checkout.
COPY docs/guide/ ../docs/guide/
COPY frontend/ ./
RUN npm run build


FROM python:3.12-slim AS runtime

# Task sync fetches task.toml files with git; reading them one by one over REST hits the rate limit.
RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.11.26 /uv /usr/local/bin/uv

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH=/opt/venv/bin:$PATH

WORKDIR /app

COPY backend/pyproject.toml backend/uv.lock backend/README.md* ./backend/
RUN uv sync --frozen --no-dev --no-install-project --no-install-local --project backend

COPY backend/ ./backend/
RUN uv sync --frozen --no-dev --project backend

# studio.main serves index.html from ./static under WORKDIR.
COPY --from=spa /build/frontend/dist ./static

RUN useradd --create-home --uid 10001 studio && chown -R studio:studio /app
USER studio

# Changes on every commit, so it comes last to keep the uv sync cache.
ARG GIT_SHA=unknown
ENV COMMIT_SHA=${GIT_SHA}

EXPOSE 8000

CMD ["uvicorn", "studio.main:app", "--host", "0.0.0.0", "--port", "8000"]
