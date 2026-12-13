FROM python:3.13-slim-trixie@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7 AS build
COPY --from=ghcr.io/astral-sh/uv:0.12.23@sha256:61d393e44e249f2e4b526b6c7ddcecce245946826e608e11c93ad4f5bba55b21 /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev
FROM python:3.13-slim-trixie@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 libglib2.0-0t64 && rm -rf /var/lib/apt/lists/* \
 && useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin ocr
WORKDIR /app
COPY --from=build /app/.venv /app/.venv
COPY src/ /app/src/
# RapidOCR's PP-OCRv6 ONNX weights ship inside the wheel (.venv/.../rapidocr/models): no download at runtime.
# The paddleocr_vl engine is an HTTP client to vllm-ocr (compose profile vl-reader); no extra packages.
# OPENBLAS_NUM_THREADS=1: numpy's and cv2's bundled OpenBLAS each start one thread per host core at import (measured:
# 59 idle threads per worker on 30 cores without it; task 8c: 7 per worker after reads, 9 under load, with it).
# ORT and cv2 caps live in engines.py.
ENV PATH=/app/.venv/bin:$PATH PYTHONPATH=/app/src PYTHONDONTWRITEBYTECODE=1 HOME=/tmp OCR_ENGINE=rapidocr \
    OPENBLAS_NUM_THREADS=1
USER 10001
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=5s --start-period=30s --retries=3 \
  CMD ["python", "-c", "import urllib.request as u; u.urlopen('http://127.0.0.1:8000/healthz', timeout=3)"]
# --limit-concurrency is per worker and counts open connections (healthchecks and idle keep-alives too), the new one
# included: 5 = 4 requests + 1 for health/keep-alive (ruling R44). The app
# rewrites uvicorn's 503 body to {"reason":"busy"}.
# Settings are checked before uvicorn starts: a bad OCR_ENGINE would otherwise crash workers that the supervisor
# respawns forever, and the container would never exit.
CMD ["sh", "-c", "python -c 'from ocr_svc.engines import Settings; Settings()' && exec uvicorn ocr_svc.app:create_app --factory --host 0.0.0.0 --port 8000 --workers 2 --limit-concurrency 5"]
