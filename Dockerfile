# syntax=docker/dockerfile:1
FROM python:3.12-slim AS build

COPY --from=ghcr.io/astral-sh/uv:0.13.9 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never

WORKDIR /app
# Dependencies first, so source changes don't reinstall them.
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
COPY README.md ./
COPY src ./src
RUN uv sync --locked --no-dev --no-editable

FROM python:3.12-slim

RUN useradd --system --uid 10001 --create-home --home-dir /home/tri tri \
    && mkdir -p /data \
    && chown tri:tri /data

COPY --from=build /app/.venv /app/.venv

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    TRI_PLANNER_DB=/data/tri-planner.db \
    TRI_PLANNER_HOST=0.0.0.0 \
    TRI_PLANNER_PORT=8000

# The commit this image is built from, shown with the version in Settings. Last, so a new commit rebuilds nothing.
ARG TRI_PLANNER_COMMIT=
ENV TRI_PLANNER_COMMIT=$TRI_PLANNER_COMMIT

USER tri
WORKDIR /home/tri
VOLUME ["/data"]
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import os, urllib.request; urllib.request.urlopen(f\"http://127.0.0.1:{os.environ.get('TRI_PLANNER_PORT', '8000')}/healthz\", timeout=4)"]

CMD ["tri-planner"]
