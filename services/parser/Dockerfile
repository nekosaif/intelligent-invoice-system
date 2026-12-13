FROM python:3.13-slim-trixie@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7 AS build
COPY --from=ghcr.io/astral-sh/uv:0.12.23@sha256:61d393e44e249f2e4b526b6c7ddcecce245946826e608e11c93ad4f5bba55b21 /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev
FROM python:3.13-slim-trixie@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7
RUN apt-get update && apt-get install -y --no-install-recommends libmagic1t64 && rm -rf /var/lib/apt/lists/* \
 && useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin parser
WORKDIR /app
COPY --from=build /app/.venv /app/.venv
COPY src/ /app/src/
ENV PATH=/app/.venv/bin:$PATH PYTHONPATH=/app/src PYTHONDONTWRITEBYTECODE=1 CACHE_DIR=/tmp/blobs
USER 10001
EXPOSE 8000
# 2 workers x 2 parse children (Limits.max_children); 150 s worker timeout > PARSE_TIMEOUT_S 120 + 10 s slot wait; /tmp is a tmpfs at runtime (read-only root fs)
CMD ["gunicorn", "parser_svc.app:create_app()", "-k", "uvicorn_worker.UvicornWorker", "-w", "2", "-t", "150", "-b", "0.0.0.0:8000"]
