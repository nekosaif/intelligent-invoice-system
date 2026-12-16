"""Privacy scrub of eval result files before they are published. Stdlib only.

    python3 scripts/scrub_results.py --map PRIVATE_MAP.json [eval/results]

In each result JSON only the string values under `command` and `run_info` change (the fields that record where a run
happened); every number, metric and per-document record is left as it was, and the script checks that. Other text files
under the folder (logs) are scrubbed as a whole.

Rules, in order:
1. the private map: a JSON list of [regex, replacement] pairs, kept outside the repository because it names the private
   hosts, users and endpoint it hides (e.g. a host id -> "DGX Spark (GB10)", an endpoint URL -> "<owner-hosted endpoint>");
2. a job directory under a home directory (`/home/u/.claude/jobs/ID/...` or `~/.claude/jobs/ID/...`) -> `<job dir>/...`;
3. any other home directory `/home/u/...` -> `~/...`.
`--set KEY=VALUE` replaces the whole value of `run_info[KEY]` (and its `--run-info KEY=...` token) where the key exists,
for values that describe the serving setup rather than the run (pool members, tunnels, per-machine builds).
`command` is split with shlex, scrubbed token by token and joined again, so each `--run-info K=V` stays one token.
Running it twice changes nothing.
"""
import argparse
import json
import re
import shlex
import sys
from pathlib import Path

GENERIC = [(r"(?:/home/[^/\s'\"]+|~)/\.claude/jobs/[^/\s'\"]+/(?:tmp/)?", "<job dir>/"), (r"/home/[^/\s'\"]+/", "~/")]


def scrubber(private: list) -> "callable":
    rules = [(re.compile(p), r) for p, r in [*private, *GENERIC]]

    def scrub(s: str) -> str:
        for p, r in rules:
            s = p.sub(r, s)
        return s
    return scrub


def _deep(o, scrub):
    if isinstance(o, str):
        return scrub(o)
    if isinstance(o, dict):
        return {k: _deep(v, scrub) for k, v in o.items()}
    if isinstance(o, list):
        return [_deep(v, scrub) for v in o]
    return o


def scrub_result(d: dict, scrub, overrides: dict | None = None) -> dict:
    out, sets = dict(d), overrides or {}
    if isinstance(d.get("command"), str):
        toks = shlex.split(d["command"])
        for i in range(1, len(toks)):
            k = toks[i].split("=", 1)[0]
            if toks[i - 1] == "--run-info" and k in sets:
                toks[i] = f"{k}={sets[k]}"
        out["command"] = shlex.join(scrub(t) for t in toks)
    if "run_info" in d:
        out["run_info"] = {k: sets.get(k, v) for k, v in _deep(d["run_info"], scrub).items()}
    rest = lambda x: {k: v for k, v in x.items() if k not in ("command", "run_info")}  # noqa: E731
    assert rest(out) == rest(d), "only command and run_info may change"
    return out


def scrub_dir(folder: Path, scrub, overrides: dict | None = None) -> list:
    changed = []
    for f in sorted(folder.rglob("*")):
        if not f.is_file():
            continue
        text = f.read_text()
        if f.suffix == ".json":
            new = json.dumps(scrub_result(json.loads(text), scrub, overrides), indent=1) + ("\n" if text.endswith("\n") else "")  # eval/run.py's format
        else:
            new = scrub(text)
        if new != text:
            f.write_text(new)
            changed.append(f)
    return changed


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="scripts/scrub_results.py")
    ap.add_argument("folder", nargs="?", type=Path, default=Path(__file__).resolve().parents[1] / "eval/results")
    ap.add_argument("--map", type=Path, required=True, help="JSON list of [regex, replacement] pairs; keep it out of the repository")
    ap.add_argument("--set", action="append", default=[], metavar="KEY=VALUE", help="replace the whole run_info value of KEY")
    a = ap.parse_args(argv)
    sets = dict(s.split("=", 1) for s in a.set)
    for f in scrub_dir(a.folder, scrubber(json.loads(a.map.read_text())), sets):
        print(f"scrubbed {f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
