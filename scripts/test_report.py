"""`make test-report`: run every suite with JUnit XML into docs/test-results/, the core's line
coverage into coverage.txt, then write SUMMARY.md from the XML alone (counts, durations,
failures, expected failures). Stdlib only. A failing suite does not stop the others; the exit
status is non-zero when any suite failed or did not produce its XML.

    python3 scripts/test_report.py               # every suite
    python3 scripts/test_report.py --summary     # only rewrite SUMMARY.md from the XML present
    python3 scripts/test_report.py core web      # some suites (names below)

The core integration and failure tests need the test project (`make test-report` starts it):
DOCINTEL_TEST_{DB,S3,PARSER,OCR,EMBED}_PORT and DOCINTEL_TEST_PROJECT are passed through, and
the service URLs are derived from the ports when unset. The e2e-stack suite needs the dev stack
at BASE_URL (https://localhost:8443); it skips itself when that is down.
"""

import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
OUT = REPO / "docs" / "test-results"
COVERAGE = "coverage==7.13.0"
PYTEST_ENV = {"PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}


def _env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    for name, default in (("PARSER", 58334), ("OCR", 58335), ("EMBED", 58336)):
        port = env.get(f"DOCINTEL_TEST_{name}_PORT", str(default))
        env.setdefault(f"DOCINTEL_TEST_{name}_URL", f"http://127.0.0.1:{port}")
    env.setdefault("DOCINTEL_TEST_PROJECT", "docintel-test")
    # tests/integration/test_worker.py (Task 18) names the same project with its own variables
    env.setdefault("DOCINTEL_TEST_COMPOSE_PROJECT", env["DOCINTEL_TEST_PROJECT"])
    env.setdefault(
        "DOCINTEL_TEST_COMPOSE_FILES", "compose.yaml,compose.test.yaml,compose.test-services.yaml"
    )
    return env


# name -> (working directory, command, extra env, junit file)
SUITES: dict[str, tuple[str, list[str], dict[str, str], str]] = {
    "core": (
        "services/core",
        ["uv", "run", "--with", COVERAGE, "coverage", "run", "--source=src/docintel", "-m",
         "pytest", "-m", "not gpu and not live", "-p", "no:cacheprovider",
         f"--junitxml={OUT / 'junit-core.xml'}"],
        {},
        "junit-core.xml",
    ),
    "parser": (
        "services/parser",
        ["uv", "run", "pytest", "-p", "no:cacheprovider", f"--junitxml={OUT / 'junit-parser.xml'}"],
        PYTEST_ENV,
        "junit-parser.xml",
    ),
    "ocr": (
        "services/ocr",
        ["uv", "run", "pytest", "-m", "not gpu", "-p", "no:cacheprovider",
         f"--junitxml={OUT / 'junit-ocr.xml'}"],
        PYTEST_ENV,
        "junit-ocr.xml",
    ),
    "web": (
        "web",
        ["pnpm", "exec", "vitest", "run", "--reporter=default", "--reporter=junit",
         f"--outputFile.junit={OUT / 'junit-web.xml'}"],
        {},
        "junit-web.xml",
    ),
    "e2e-mock": (
        "web",
        ["pnpm", "exec", "playwright", "test", "--project=mock", "--reporter=list,junit",
         "--output=/tmp/docintel-test-report/mock"],  # traces and screenshots of failures
        {"PLAYWRIGHT_JUNIT_OUTPUT_FILE": str(OUT / "junit-e2e-mock.xml")},
        "junit-e2e-mock.xml",
    ),
    "e2e-stack": (
        "web",
        ["pnpm", "exec", "playwright", "test", "--project=stack", "--reporter=list,junit",
         "--output=/tmp/docintel-test-report/stack"],  # traces and screenshots of failures
        {"PLAYWRIGHT_JUNIT_OUTPUT_FILE": str(OUT / "junit-e2e-stack.xml")},
        "junit-e2e-stack.xml",
    ),
}


def run(name: str) -> int:
    cwd, cmd, extra, junit = SUITES[name]
    (OUT / junit).unlink(missing_ok=True)
    print(f"\n=== {name}: {' '.join(cmd)}", flush=True)
    code = subprocess.run(cmd, cwd=REPO / cwd, env=_env() | extra, check=False).returncode  # noqa: S603
    if name == "core":
        with (OUT / "coverage.txt").open("w") as f:
            subprocess.run(  # noqa: S603
                ["uv", "run", "--with", COVERAGE, "coverage", "report", "--skip-empty"],
                cwd=REPO / cwd, env=_env(), stdout=f, check=False,
            )
    return code


def _cases(root: ET.Element) -> list[ET.Element]:
    return list(root.iter("testcase"))


def outcome(case: ET.Element) -> tuple[str, str]:
    """passed | failed | error | xfailed | skipped, with the message."""
    for tag, kind in (("failure", "failed"), ("error", "error"), ("skipped", "skipped")):
        el = case.find(tag)
        if el is not None:
            msg = (el.get("message") or el.text or "").strip()
            if kind == "skipped" and el.get("type") == "pytest.xfail":
                return "xfailed", msg
            return kind, msg
    return "passed", ""


def _name(case: ET.Element) -> str:
    cls = case.get("classname") or ""
    return f"{cls}::{case.get('name')}" if cls else str(case.get("name"))


def _one_line(text: str, n: int = 160) -> str:
    line = text.splitlines()[0] if text else ""
    return (line[: n - 1] + "…") if len(line) > n else line


def summary() -> str:
    rows, failed, xfailed, skipped, slow = [], [], [], [], []
    for name, (*_, junit) in SUITES.items():
        path = OUT / junit
        if not path.exists():
            rows.append(f"| {name} | – | – | – | – | – | – | no XML (suite not run or crashed) |")
            continue
        cases = _cases(ET.parse(path).getroot())  # noqa: S314 (our own test output)
        counts = dict.fromkeys(("passed", "failed", "error", "xfailed", "skipped"), 0)
        total_s = 0.0
        for c in cases:
            kind, msg = outcome(c)
            counts[kind] += 1
            secs = float(c.get("time") or 0)
            total_s += secs
            slow.append((secs, name, _name(c)))
            if kind in ("failed", "error"):
                failed.append(f"- **{name}** `{_name(c)}`: {_one_line(msg)}")
            elif kind == "xfailed":
                xfailed.append(f"- **{name}** `{_name(c)}`: {_one_line(msg, 240)}")
            elif kind == "skipped":
                skipped.append(f"- **{name}** `{_name(c)}`: {_one_line(msg)}")
        status = "FAIL" if counts["failed"] or counts["error"] else "pass"
        rows.append(
            f"| {name} | {len(cases)} | {counts['passed']} | {counts['failed'] + counts['error']} "
            f"| {counts['xfailed']} | {counts['skipped']} | {total_s:.1f} | {status} |"
        )
    cov = OUT / "coverage.txt"
    cov_total = next(
        (ln.split()[-1] for ln in cov.read_text().splitlines() if ln.startswith("TOTAL")), None
    ) if cov.exists() else None
    slow.sort(reverse=True)
    out = [
        "# Test results",
        "",
        f"Generated {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC by `make test-report` "
        "(scripts/test_report.py) from the JUnit XML in this folder. Do not edit by hand.",
        "",
        "| Suite | Tests | Passed | Failed | Expected failures | Skipped | Seconds | Status |",
        "|---|---|---|---|---|---|---|---|",
        *rows,
        "",
        f"Core line coverage (coverage.txt): **{cov_total or 'not measured'}**.",
        "",
        "## Failures",
        "",
        *(failed or ["None."]),
        "",
        "## Expected failures (strict xfail: `scheduled:` a fix is planned, `broken:` none is)",
        "",
        *(xfailed or ["None."]),
        "",
        "## Skipped",
        "",
        *(skipped or ["None."]),
        "",
        "## Slowest tests",
        "",
        *(f"- {s:.1f} s — {suite} `{n}`" for s, suite, n in slow[:10]),
        "",
    ]
    return "\n".join(out)


def main(argv: list[str]) -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    bad = 0
    if argv != ["--summary"]:
        for name in argv or list(SUITES):
            if run(name) != 0:
                bad += 1
    _scrub_paths(str(OUT))
    (OUT / "SUMMARY.md").write_text(summary())
    print(f"\nwrote {OUT / 'SUMMARY.md'}")
    missing = [n for n, (*_, j) in SUITES.items() if not (OUT / j).exists()]
    return 1 if bad or missing else 0


# ponytail: keep absolute home paths and the machine's hostname out of the committed JUnit files (privacy); run after the XML is written.
def _scrub_paths(folder="docs/test-results"):
    import pathlib, re
    root = str(pathlib.Path(__file__).resolve().parents[1]) + "/"
    for f in pathlib.Path(folder).glob("junit-*.xml"):
        t = f.read_text().replace(root, "./")
        t = re.sub(r"/home/[^/\s\"<]+/", "~/", t)
        f.write_text(re.sub(r'hostname="[^"]*"', 'hostname="<host>"', t))  # the test machine's name stays private too


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
