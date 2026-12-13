"""Task 8c deployment values: PaddleX path gone, process/admission caps, the vl-reader service (merged into the
repo's compose.yaml / compose.gpu.yaml). Static checks; the
docker run in the task report is the live proof."""
from pathlib import Path

import yaml  # PyYAML comes with rapidocr

from ocr_svc.engines import Settings

ROOT = Path(__file__).resolve().parent.parent
REPO = ROOT.parent.parent


def test_paddlex_path_is_gone():
    lock = (ROOT / "uv.lock").read_text().lower()
    assert 'name = "paddleocr"' not in lock and 'name = "paddlex"' not in lock and "paddlepaddle" not in lock
    docker = (ROOT / "Dockerfile").read_text()
    assert "WITH_VL" not in docker and "paddlex" not in docker.lower()
    assert "VL_DOC_PREPROCESS" not in Settings.model_fields


def test_uvicorn_workers_and_admission_limit():
    cmd = (ROOT / "Dockerfile").read_text()
    assert "--workers 2 --limit-concurrency 5" in cmd and "OPENBLAS_NUM_THREADS=1" in cmd


def test_ocr_compose_pids_limit():
    ocr = yaml.safe_load((REPO / "compose.yaml").read_text())["services"]["ocr"]
    assert ocr["pids_limit"] == 256 and ocr["read_only"] and ocr["networks"] == ["ai"]
    assert ocr["environment"]["OCR_ENGINE"] == "${OCR_ENGINE:-rapidocr}"


def test_vl_reader_service():
    gpu = yaml.safe_load((REPO / "compose.gpu.yaml").read_text())
    services = gpu["services"]
    assert "vllm-ocr-model" not in services and "ocr" not in services  # no fetch service, no ocr override
    assert "volumes" not in gpu and "networks" not in gpu  # no paddleocr-vl-model volume, no egress
    v = services["vllm-ocr"]
    assert v["profiles"] == ["vl-reader"] and v["networks"] == ["ai"]
    assert v["image"].startswith("vllm/vllm-openai:v0.35.0@sha256:626d4b15")  # no Baidu image
    cmd = v["command"]
    assert "--trust-remote-code" not in cmd and "--trust-request-mm-kwargs" not in cmd
    flag = lambda f: cmd[cmd.index(f) + 1]  # noqa: E731
    assert flag("--max-num-batched-tokens") == "8192" and flag("--gpu-memory-utilization") == "0.15"
    assert flag("--served-model-name") == Settings().VLLM_OCR_MODEL
    assert all(vol.endswith(":ro") for vol in v["volumes"]) and v["environment"]["HF_HUB_OFFLINE"] == "1"
    assert v["read_only"] and v["tmpfs"] and v["user"] and v["mem_limit"] and v["pids_limit"]
