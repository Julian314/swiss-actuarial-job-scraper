# Runs `actjobs schedule` (daily scrape at [schedule].time) by default.
#   docker build -t actjobs .
#   docker run -d --name actjobs -v "$PWD/config:/app/config" -v "$PWD/data:/app/data" \
#       -v "$PWD/reports:/app/reports" -v "$PWD/logs:/app/logs" actjobs
FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    TZ=Europe/Zurich

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv
WORKDIR /app

COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project

COPY src ./src
COPY config ./config
RUN uv sync --frozen --no-dev

RUN useradd --create-home --uid 1000 actjobs && mkdir -p data logs reports exports \
    && chown -R actjobs:actjobs /app
USER actjobs

VOLUME ["/app/data", "/app/reports", "/app/logs"]
ENTRYPOINT ["/app/.venv/bin/actjobs"]
CMD ["schedule"]
