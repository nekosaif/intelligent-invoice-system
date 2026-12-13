# ocr: page reader

PNG in, text lines with pixel boxes and confidences out. The worker sends a page here when it has no usable text layer: scanned PDFs, photos, image files, and PDF pages the parser flagged for OCR. The service does no binarization, thresholding or sharpening; current readers do worse with it.

## Engines

`OCR_ENGINE` is checked at startup. Any value other than the two below stops the container before uvicorn starts.

| Value | Engine | Runs on |
|---|---|---|
| `rapidocr` (default) | PP-OCRv6 detection and recognition (small models) through RapidOCR 3.10.1 and ONNX Runtime. One span per text line, with real confidences. The weights ship inside the Python wheel, so nothing is downloaded at runtime | CPU, about 4.3 s per A4 page |
| `paddleocr_vl` (opt-in) | An HTTP client for PaddleOCR-VL-1.8's `Spotting:` prompt on a separate vLLM server (`vllm-ocr`). Line boxes are decoded from the model's location tokens and mapped back to the input image's pixels | GPU, in the `vllm-ocr` container |

RapidOCR is the default because it matched the VL reader on the measurements made for this project (text recall on 30 pages each: 0.934 against 0.941 on synthetic invoices, 0.893 against 0.892 on CORD receipts), needs no GPU, and did not loop. The VL reader looped on 2 of 30 receipts and dropped accents. Source: §4 of `docs/design/design-spec.md`.

To use the VL reader, start the GPU overlay with the `vl-reader` profile. The local LLM must then give up some GPU memory:

```bash
OCR_ENGINE=paddleocr_vl LLM_GPU_UTIL=0.62 LLM_CONCURRENCY=2 \
  docker compose -f compose.yaml -f compose.gpu.yaml --profile vl-reader up -d
```

Pages under 1500 px on the long side are scaled up 2x for the VL reader, and the image sent never exceeds 2048 x 28 x 28 pixels. If the VL reader fails on a page (HTTP error, a 30 s timeout, or `finish_reason == "length"`, which is how a loop ends), RapidOCR reads the whole page and the response says `engine: "rapidocr"`. One response never mixes engines.

## Synthetic confidence on the VL reader

The VL reader reports every span with `conf` 0.9. That number is a constant, not a measurement. Confidence calibration in the core is fitted on RapidOCR confidences, and `quality.mean_conf` only means something for `rapidocr`. A side effect: the low-confidence rotation trigger below cannot see an upside-down page on the VL engine, so such pages are not corrected there.

## Endpoints

`POST /ocr` takes a PNG body (`Content-Type: image/png`) and returns:

```json
{
  "engine": "rapidocr",
  "width": 2480, "height": 3508,
  "spans": [{"text": "INVOICE 1001", "bbox": [120, 88, 610, 140], "conf": 0.98}],
  "rotation_applied": 0,
  "png_b64": null,
  "quality": {"blur": 812.4, "mean_conf": 0.96}
}
```

Boxes are in pixels of the returned page, origin top-left. `png_b64` is set only when the page the boxes refer to differs from the input (it was rotated, or the engine returned its own frame); the caller then stores that image as the page. `quality.blur` is the variance of the Laplacian.

`POST /ocr?rotation=off` reads once with no rotation retry. It is meant for strips of cropped evidence lines, where a rotation guess would be wrong. The core's visible-text check (`pipeline/visible.py`) uses it.

`GET /healthz` returns `{"engine": ...}`.

## Rotation recovery

The page is read upright first. If the mean confidence is below 0.8, or most multi-character lines are taller than they are wide (a sideways page), the service also reads it at 90, 180 and 270 degrees. Each read is scored by confidence-weighted character count, with sideways layouts scored down. A rotated read replaces the upright one only if it scores at least 15% higher. `rotation_applied` reports the counter-clockwise angle used. RapidOCR's own 180-degree line classifier is turned off, because it would flip upside-down text silently and hide a wrong page.

Upright pages score above 0.95 mean confidence; upside-down pages were measured at 0.57 to 0.65. Poor but upright scans (0.5 to 0.8) also trigger the extra reads. That costs time only, since the upright read is kept unless a rotation clearly wins.

## Errors and admission

Every error body is `{"reason": ...}`.

| Status | Reason |
|---|---|
| 413 | `too_large` (body over 50 MB) |
| 422 | `not_a_png`, `too_many_pixels` (over 16 megapixels), `bad_request` |
| 503 | `busy`: the engine failed, or the worker is at its connection limit |
| 500 | `error`: a bug |

The service runs 2 uvicorn workers with `--limit-concurrency 5` each. Uvicorn counts open connections, including health checks and idle keep-alives, so each worker serves 4 requests and keeps 1 connection for health. The core sends at most 4 OCR calls at a time across all workers and treats 503 `busy` as retryable with backoff. Uvicorn's own 503 body is replaced so it is JSON too.

Threads are capped per worker (ONNX Runtime intra-op 2 and inter-op 1, OpenCV 2, `OPENBLAS_NUM_THREADS=1` in the image). Without the OpenBLAS cap each worker started one thread per host core at import.

Logs carry the engine, durations, span counts and exception types. They never carry recognised text, exception messages or tracebacks.

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `OCR_ENGINE` | `rapidocr` | `rapidocr` or `paddleocr_vl` |
| `VLLM_OCR_URL` | `http://vllm-ocr:8000/v1` | The VL reader's server |
| `VLLM_OCR_MODEL` | `PaddleOCR-VL-1.8-0.9B` | Served model name |
| `VLLM_OCR_TIMEOUT_S` | 30 | One VL call; a timeout falls back to RapidOCR |
| `MAX_BODY_BYTES` | 52428800 | Request body cap |
| `MAX_PIXELS` | 16000000 | Image size cap. The parser never renders more than 3500 x 3500 |

The container sits on the internal `ai` network only, read-only, non-root, with a 4 GB memory limit.

## Tests

```bash
make test-ocr
# or
cd services/ocr && PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 uv run pytest -m "not gpu" -v
```

The default run covers the API, error mapping, rotation recovery, the VL client against a fake server, and static checks of the deployment values. Tests marked `gpu` need `vllm-ocr` serving PaddleOCR-VL-1.8 (compose profile `vl-reader`).
