"""Network isolation (spec §5): only Caddy (public) and the worker (egress, for the cloud LLM)
sit on a network with a route out; compose.private.yaml (Task 28) takes the worker's away."""

import json
import os
import subprocess
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[4]


def _config(*files: str) -> dict[str, Any]:
    args = [a for f in files for a in ("-f", f)]
    out = subprocess.run(  # noqa: S603
        ["docker", "compose", *args, "config", "--format", "json"],  # noqa: S607
        cwd=REPO,
        env={**os.environ, "IIS_LLM_BASE_URL": "https://llm.example.org"},  # compose.public.yaml requires it
        capture_output=True,
        check=True,
        text=True,
    ).stdout
    result: dict[str, Any] = json.loads(out)
    return result


def _outbound(cfg: dict[str, Any]) -> dict[str, set[str]]:
    """service -> the non-internal networks it joins."""
    open_nets = {n for n, spec in cfg["networks"].items() if not spec.get("internal")}
    return {name: set(svc.get("networks", {})) & open_nets for name, svc in cfg["services"].items()}


ROUTES_OUT = {"caddy": {"public"}, "worker": {"egress"}}


def test_only_caddy_and_the_worker_have_a_route_out() -> None:
    outbound = {s: nets for s, nets in _outbound(_config("compose.yaml")).items() if nets}
    assert outbound == ROUTES_OUT


def test_gpu_overlay_adds_no_route_out() -> None:
    cfg = _config("compose.yaml", "compose.gpu.yaml")
    outbound = {s: nets for s, nets in _outbound(cfg).items() if nets}
    assert outbound == ROUTES_OUT


def test_sandboxed_services_have_one_internal_network() -> None:
    services = _config("compose.yaml")["services"]
    assert set(services["parser"]["networks"]) == {"sandbox"}
    assert set(services["ocr"]["networks"]) == {"ai"}
    # R42: api reaches embed over `search` only, never `ai` or `egress`.
    assert set(services["api"]["networks"]) == {"edge", "data", "search"}
    assert set(services["embed"]["networks"]) == {"ai", "search"}
    assert set(services["worker"]["networks"]) == {"data", "sandbox", "ai", "egress"}


def test_web_is_internal_only_and_hardened() -> None:
    web = _config("compose.yaml")["services"]["web"]
    assert set(web["networks"]) == {"edge"}
    assert web["read_only"] is True
    assert web["cap_drop"] == ["ALL"]
    assert web["security_opt"] == ["no-new-privileges:true"]
    assert web["pids_limit"] and web["mem_limit"]
    assert "secrets" not in web


def test_public_overlay_keeps_routes_and_never_reuses_dev_images() -> None:
    """compose.public.yaml (hosted demo, project iis) runs beside the dev stack: same routes out,
    its own image tags, the web app built under its base path."""
    cfg = _config("compose.yaml", "compose.public.yaml")
    assert cfg["name"] == "iis"
    assert {s: n for s, n in _outbound(cfg).items() if n} == ROUTES_OUT
    services = cfg["services"]
    for name in ("api", "worker", "db"):  # migrate (profile tools) too, in the overlay
        assert services[name]["image"].endswith(":iis"), name
    web, base = services["web"], "/intelligent-invoice-system"
    assert web["build"]["args"]["NEXT_PUBLIC_BASE_PATH"] == base
    assert f"{base}/login" in " ".join(web["healthcheck"]["test"])
    worker = services["worker"]
    assert worker["environment"]["LOCAL_LLM_API_KEY_FILE"] == "/run/secrets/qwen4_api_key"
    assert "qwen4_api_key" in {s["source"] for s in worker["secrets"]}
    assert "qwen4_api_key" not in {s["source"] for s in services["api"]["secrets"]}
    origins = services["api"]["environment"]["PUBLIC_ORIGIN"].split(",")
    assert "https://projects.nekosaif.com" in origins
    # open to anyone, read-only: visitors enter as this viewer without a password
    assert services["api"]["environment"]["DEMO_VIEWER_EMAIL"] == "demo-viewer@docintel.local"
    assert "DEMO_VIEWER_EMAIL" not in _config("compose.yaml")["services"]["api"]["environment"]
