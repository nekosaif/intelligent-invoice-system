"""Task 28: locked-down containers, private mode, secrets as files, pinned images, edge headers,
and no document text in logs or DBOS tables (spec §14, docs/security.md).

The config tests run `docker compose config` only. The stack tests need a running stack and are
skipped unless DOCINTEL_EDGE_URL is set; scripts/check_private_mode.sh starts one and sets it."""

import base64
import binascii
import json
import os
import re
import ssl
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from docintel.api.app import _check_db, create_app
from docintel.config import get_settings

REPO = Path(__file__).resolve().parents[4]
EDGE = os.environ.get("DOCINTEL_EDGE_URL")  # e.g. https://localhost:8943
PROJECT = os.environ.get("DOCINTEL_STACK_PROJECT")  # that stack's compose project
EMAIL = os.environ.get("DOCINTEL_STACK_EMAIL")
PASSWORD = os.environ.get("DOCINTEL_STACK_PASSWORD")
stack = pytest.mark.skipif(not EDGE, reason="DOCINTEL_EDGE_URL unset (no stack to test)")

BASE = ("compose.yaml",)
GPU = ("compose.yaml", "compose.gpu.yaml")
PRIVATE = ("compose.yaml", "compose.private.yaml")
PRIVATE_GPU = ("compose.yaml", "compose.gpu.yaml", "compose.private.yaml")


def compose_config(
    *files: str, profiles: tuple[str, ...] = ("*",), env: dict[str, str] | None = None
) -> dict[str, Any]:
    args = [a for f in files for a in ("-f", f)] + [a for p in profiles for a in ("--profile", p)]
    out = subprocess.run(  # noqa: S603
        ["docker", "compose", *args, "config", "--format", "json"],  # noqa: S607
        cwd=REPO,
        capture_output=True,
        check=True,
        text=True,
        env={**os.environ, **(env or {})},
    ).stdout
    cfg: dict[str, Any] = json.loads(out)
    return cfg


def outbound(cfg: dict[str, Any]) -> dict[str, set[str]]:
    """service -> the non-internal networks it joins (only those with any)."""
    open_nets = {n for n, spec in cfg["networks"].items() if not spec.get("internal")}
    nets = {s: set(svc.get("networks", {})) & open_nets for s, svc in cfg["services"].items()}
    return {s: n for s, n in nets.items() if n}


# --- containers ---------------------------------------------------------------------------------


@pytest.mark.parametrize("files", [BASE, GPU, PRIVATE_GPU], ids="+".join)
def test_compose_services_are_locked_down(files: tuple[str, ...]) -> None:
    services = compose_config(*files)["services"]
    built = {svc["image"] for svc in services.values() if "build" in svc and "image" in svc}
    for name, svc in services.items():
        assert svc.get("read_only") is True, name
        assert svc.get("cap_drop") == ["ALL"], name
        assert "no-new-privileges:true" in svc.get("security_opt", []), name
        assert svc.get("user") not in (None, "", "root", "0", "0:0"), name
        # The one exception: worker and migrate run the image `api` builds (docs/security.md).
        assert "build" in svc or "@sha256:" in svc["image"] or svc["image"] in built, name
        assert svc.get("init") is True, name  # reaps healthcheck children (Caddy's ssl_client)
        assert svc.get("mem_limit") and svc.get("pids_limit"), name
        for mount in svc.get("tmpfs", []):  # Docker tmpfs is noexec unless `exec` is an option
            opts = mount.partition(":")[2].split(",")
            assert "exec" not in opts or name.startswith("vllm-"), (name, mount)
        if svc.get("restart") != "no":  # one-off jobs (migrate) need none
            # A healthcheck here, or the HEALTHCHECK of an image built here (api); none off.
            assert svc.get("healthcheck") or "build" in svc, name
            assert not svc.get("healthcheck", {}).get("disable"), name
    assert set(services["parser"]["networks"]) == {"sandbox"}


def test_dockerfiles_pin_every_base_image_by_digest() -> None:
    dockerfiles = [*REPO.glob("services/*/Dockerfile"), REPO / "web/Dockerfile"]
    dockerfiles += [*REPO.glob("infra/*/Dockerfile")]
    assert len(dockerfiles) == 5
    for df in dockerfiles:
        text = df.read_text()
        args = dict(re.findall(r"^ARG (\w+)=(\S+)", text, re.M))
        stages: set[str] = set()
        for line in text.splitlines():
            if m := re.match(r"FROM\s+(?:--platform=\S+\s+)?(\S+)(?:\s+AS\s+(\S+))?", line, re.I):
                image = re.sub(r"\$\{(\w+)\}", lambda a, v=args: v[a[1]], m[1])
                assert image in stages or "@sha256:" in image, f"{df}: {line}"
                stages.add(m[2] or "")
            if m := re.match(r"COPY\s+--from=(\S+)", line):
                assert m[1] in stages or "@sha256:" in m[1], f"{df}: {line}"


def test_model_servers_never_download() -> None:
    services = compose_config(*GPU)["services"]
    with_weights = [n for n, s in services.items() if "HF_HUB_OFFLINE" in s.get("environment", {})]
    assert set(with_weights) == {"embed", "vllm-llm", "vllm-ocr"}
    for name in with_weights:
        assert services[name]["environment"]["HF_HUB_OFFLINE"] == "1", name
        assert all(v.get("read_only") for v in services[name]["volumes"]), name


def test_cpu_limits_cover_every_service() -> None:
    services = compose_config("compose.yaml", "compose.cpu-limits.yaml", profiles=())["services"]
    assert [n for n, s in services.items() if not s.get("cpus")] == []


# --- secrets ------------------------------------------------------------------------------------

SECRETISH = re.compile(r"PASSWORD|SECRET|TOKEN|API_KEY|MASTER_KEY|ACCESS_KEY", re.I)


def test_secrets_are_files_never_environment() -> None:
    services = compose_config(*GPU)["services"]
    for name, svc in services.items():
        for key in svc.get("environment", {}):
            assert not SECRETISH.search(key) or key.endswith("_FILE"), (name, key)
    # Only the worker calls the LLM, so only it holds the Anthropic key (an empty file in
    # local mode). The parser holds nothing.
    holders = {
        n
        for n, s in services.items()
        if any(x["source"] == "anthropic_api_key" for x in s.get("secrets", []))
    }
    assert holders == {"worker"}
    assert "secrets" not in services["parser"]
    for line in (REPO / ".env.example").read_text().splitlines():
        m = re.match(r"#?\s*(\w+)=(\S*)", line)
        if m and SECRETISH.search(m[1]):
            assert m[1].endswith("_FILE") and m[2].startswith("/run/secrets/"), line


def test_migrate_keeps_the_owner_password_out_of_argv() -> None:
    migrate = compose_config(*BASE)["services"]["migrate"]
    command = " ".join(migrate["command"])
    assert "db_owner_password" not in command and "://" not in command
    assert "dbos migrate -s" not in (REPO / "Makefile").read_text()


# --- private mode -------------------------------------------------------------------------------


@pytest.mark.parametrize("files", [PRIVATE, PRIVATE_GPU], ids="+".join)
def test_private_overlay_gives_nothing_but_caddy_a_route_out(files: tuple[str, ...]) -> None:
    cfg = compose_config(*files)
    assert outbound(cfg) == {"caddy": {"public"}}
    assert set(cfg["services"]["worker"]["networks"]) == {"data", "sandbox", "ai"}
    for name in ("api", "worker"):
        env = cfg["services"][name]["environment"]
        assert (env["PRIVATE_MODE"], env["LLM_PROVIDER"]) == ("true", "local"), name


def test_private_overlay_passes_a_cloud_provider_on_to_be_refused() -> None:
    # Not silently replaced: LLM_PROVIDER=claude reaches the services, which refuse to start.
    cfg = compose_config(*PRIVATE, env={"LLM_PROVIDER": "claude"})
    assert cfg["services"]["worker"]["environment"]["LLM_PROVIDER"] == "claude"


def test_api_and_worker_refuse_a_cloud_provider_in_private_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from docintel.pipeline import workflows

    monkeypatch.setenv("PRIVATE_MODE", "true")
    monkeypatch.setenv("LLM_PROVIDER", "claude")
    get_settings.cache_clear()
    try:
        with pytest.raises(ValidationError, match="PRIVATE_MODE"):
            create_app()
        with pytest.raises(ValidationError, match="PRIVATE_MODE"):
            workflows.main()  # before DBOS starts
    finally:
        get_settings.cache_clear()


# --- first boot ---------------------------------------------------------------------------------


def test_readyz_needs_the_schema() -> None:
    from sqlalchemy import create_engine, text

    engine = create_engine("sqlite://")
    assert _check_db(engine) == "error"  # reachable, but `make migrate` has not run
    with engine.begin() as c:
        c.execute(text("CREATE TABLE alembic_version (version_num TEXT)"))
    assert _check_db(engine) == "ok"


def test_dbos_migration_reads_the_owner_url_inside_the_process(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from docintel.cli import dbos_owner_url

    url = "postgresql+psycopg://docintel_owner:p%40ss@127.0.0.1:5/docintel"
    monkeypatch.setenv("DATABASE_OWNER_URL", url)
    assert dbos_owner_url() == "postgresql://docintel_owner:p%40ss@127.0.0.1:5/docintel_dbos"


# --- the running stack --------------------------------------------------------------------------


def _edge(path: str) -> dict[str, str]:
    ctx = ssl.create_default_context()
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE  # Caddy's internal CA
    try:
        with urllib.request.urlopen(f"{EDGE}{path}", context=ctx) as r:  # noqa: S310
            return {k.lower(): v for k, v in r.headers.items()}
    except urllib.error.HTTPError as e:
        return {k.lower(): v for k, v in e.headers.items()}


@pytest.mark.integration
@stack
def test_security_headers() -> None:
    h = _edge("/")
    assert "max-age=" in h["strict-transport-security"] and h["x-content-type-options"] == "nosniff"
    csp = h["content-security-policy"]
    assert "frame-ancestors 'none'" in csp and "default-src 'self'" in csp
    # /api/* keeps contracts §6's stricter policy; anything the web app sends without a CSP
    # (assets outside its middleware) gets Caddy's fallback.
    api = _edge("/api/v1/healthz")["content-security-policy"]
    assert api == "default-src 'none'; frame-ancestors 'none'"
    fallback = _edge("/favicon.ico")["content-security-policy"]
    assert "frame-ancestors 'none'" in fallback and "default-src 'self'" in fallback


SENTINEL = "ZZSENTINEL99"


def _pdf_containing(word: str) -> bytes:
    stream = f"BT /F1 20 Tf 72 700 Td (Invoice {word} total 100.00) Tj ET".encode()
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
    ]
    out, offsets = b"%PDF-1.4\n", []
    for i, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (i, body)
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    return out


def _compose(*args: str) -> str:
    assert PROJECT and PROJECT != "docintel", "never the dev stack"
    return subprocess.run(  # noqa: S603
        ["docker", "compose", "-p", PROJECT, *args],  # noqa: S607
        cwd=REPO,
        capture_output=True,
        check=True,
        text=True,
    ).stdout


def _all_logs() -> str:
    """Every container of the project, whatever overlays started it (vllm-llm included)."""
    label = f"label=com.docker.compose.project={PROJECT}"
    ids = subprocess.run(  # noqa: S603
        ["docker", "ps", "-aq", "--filter", label],  # noqa: S607
        capture_output=True,
        check=True,
        text=True,
    ).stdout.split()
    assert ids
    out = []
    for i in ids:
        r = subprocess.run(["docker", "logs", i], capture_output=True, check=True, text=True)  # noqa: S603, S607
        out += [r.stdout, r.stderr]
    return "".join(out)


def _holds(row: str, word: str) -> bool:
    """`word` in a row, plain or inside any base64 token (DBOS stores pickles as base64)."""
    if word in row:
        return True
    for token in re.findall(r"[A-Za-z0-9+/]{16,}={0,2}", row):
        try:
            if word.encode() in base64.b64decode(token + "=" * (-len(token) % 4)):
                return True
        except (binascii.Error, ValueError):
            continue
    return False


@pytest.mark.integration
@pytest.mark.needs_pipeline
@pytest.mark.skipif(not (EDGE and PROJECT and EMAIL and PASSWORD), reason="no stack to test")
def test_document_text_never_reaches_logs_or_workflow_tables() -> None:
    import httpx2

    with httpx2.Client(
        base_url=f"{EDGE}/api/v1", verify=False, headers={"Origin": EDGE or ""}
    ) as api:
        assert api.post("/auth/login", json={"email": EMAIL, "password": PASSWORD}).is_success
        r = api.post("/files", files=[("files", ("s.pdf", _pdf_containing(SENTINEL)))])
        assert r.status_code == 202, r.text
        fid = r.json()[0]["id"]
        end = time.monotonic() + 300
        while (f := api.get(f"/files/{fid}").json())["status"] not in {
            "completed",
            "completed_with_errors",
            "failed",
            "rejected",
        }:
            assert time.monotonic() < end, f["status"]
            time.sleep(1)
    assert f["status"] != "rejected", f
    # Positive control: the sentinel was read and stored, so its absence below means something.
    app_db = ("exec", "-T", "db", "psql", "-U", "postgres", "-d", "docintel", "-At", "-c")
    stored = f"SELECT count(*) FROM pages WHERE lines::text LIKE '%{SENTINEL}%'"  # noqa: S608
    assert int(_compose(*app_db, stored)) >= 1
    assert SENTINEL not in _all_logs()
    psql = ("exec", "-T", "db", "psql", "-U", "postgres", "-d", "docintel_dbos", "-At", "-c")
    tables = _compose(*psql, "SELECT tablename FROM pg_tables WHERE schemaname = 'dbos'").split()
    assert tables
    for t in tables:
        rows = _compose(*psql, f'SELECT row_to_json(x)::text FROM dbos."{t}" x')  # noqa: S608
        assert not any(_holds(row, SENTINEL) for row in rows.splitlines()), t
