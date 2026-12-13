"""eval/ablate.sh with docker, curl, uv and sleep stubbed on PATH: no stack, no containers."""
import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "ablate.sh"


def _run(tmp_path, abl, check_ok, labels="/w/compose.yaml,/w/compose.gpu.yaml|/w", provider_after="local"):
    bin_, log = tmp_path / "bin", tmp_path / "log"
    bin_.mkdir()
    stubs = {
        "docker": 'echo "docker $*" >> "$LOG"; case "$*" in *printenv*) v="${@: -1}"; grep -h "^$v=" "$EVAL_ABL_ENV_COPY" | cut -d= -f2- ;; *config_files*) echo "$STUB_LABELS" ;; *inspect*) echo 2026-12-13T10:00:00Z ;; *psql*) echo "2026-12-13 10:00:05+00" ;; *"ps -q"*) echo cid ;; esac; '
                  'case "$*" in *force-recreate*) [ -n "${EVAL_ABL_ENV:-}" ] && cp "$EVAL_ABL_ENV" "$EVAL_ABL_ENV_COPY" ;; esac; exit 0',
        "curl": "exit 0",
        "sleep": "exit 0",
        "uv": f'echo "uv $*" >> "$LOG"; case "$*" in *eval.run*) exit 0 ;; *"python -c"*) cat "$PROVIDER_FILE"; exit 0 ;; *) cat >/dev/null; exit {0 if check_ok else 1} ;; esac',
    }
    for name, body in stubs.items():
        (bin_ / name).write_text("#!/usr/bin/env bash\n" + body + "\n")
        (bin_ / name).chmod(0o755)
    (tmp_path / "envcopy").write_text("")
    # first read (before) is "local"; the stub then serves provider_after for every later read
    (tmp_path / "provider").write_text("local\n")
    stubs_uv = bin_ / "uv"
    stubs_uv.write_text(stubs_uv.read_text().replace('cat "$PROVIDER_FILE"; exit 0', f'cat "$PROVIDER_FILE"; echo {provider_after} > "$PROVIDER_FILE"; exit 0'))
    env = {**os.environ, "PATH": f"{bin_}:{os.environ['PATH']}", "LOG": str(log), "EVAL_ABL_ENV_COPY": str(tmp_path / "envcopy"),
           "STUB_LABELS": labels, "PROVIDER_FILE": str(tmp_path / "provider")}
    p = subprocess.run(["bash", str(SCRIPT), abl], env=env, capture_output=True, text=True, timeout=60)
    return p, log.read_text()


def test_ablate_fails_when_config_never_shows_the_setting(tmp_path):
    p, log = _run(tmp_path, "no_second_reader", check_ok=False)
    assert p.returncode != 0 and "never showed second_reader=off" in p.stderr
    assert "eval.run" not in log and log.count("python - second_reader=off") == 30
    assert any("up -d --no-deps worker" in ln for ln in log.splitlines()[-4:])  # restored on the way out


def test_ablate_uses_the_compose_files_of_the_running_worker(tmp_path):
    p, log = _run(tmp_path, "none", check_ok=True)
    assert p.returncode == 0, p.stderr
    ups = [ln for ln in log.splitlines() if "up -d --no-deps" in ln]
    assert ups and all("--project-directory /w -f /w/compose.yaml -f /w/compose.gpu.yaml" in ln for ln in ups)


def test_ablate_falls_back_to_gpu_overlay_when_no_worker_runs(tmp_path):
    p, log = _run(tmp_path, "none", check_ok=True, labels="")
    assert p.returncode == 0, p.stderr
    assert "-f compose.yaml" in log and "no running worker" in p.stderr


def test_ablate_fails_loudly_when_the_provider_changed_after_restore(tmp_path):
    p, log = _run(tmp_path, "local", check_ok=True, provider_after="claude")
    assert p.returncode != 0 and "after restore, was 'local'" in p.stderr


@pytest.mark.parametrize("abl,flag", [("no_second_reader", "--ablation no_second_reader"), ("text_image", "--ablation text_image"), ("none", "--ablation none")])
def test_ablate_runs_with_the_matching_flag_when_config_shows_it(tmp_path, abl, flag):
    p, log = _run(tmp_path, abl, check_ok=True)
    assert p.returncode == 0, p.stderr
    run = [ln for ln in log.splitlines() if "eval.run" in ln]
    assert len(run) == 1 and flag in run[0] and f"--label {abl}" in run[0]
    if abl == "none":
        assert "python - extract_send_images=ocr_pages second_reader=always grounding_mode=on" in log
