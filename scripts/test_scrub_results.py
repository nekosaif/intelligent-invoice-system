"""Check of scripts/scrub_results.py on made-up hosts. Run: python3 scripts/test_scrub_results.py"""
import json
import shlex
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from scrub_results import scrub_dir, scrubber  # noqa: E402

MAP = [[r"https://llm\.example\.org", "<owner-hosted endpoint>"], [r"(?<![\w-])(?:host|HOST )1(?![\w-])", "DGX Spark (GB10)"],
       [r"(?<![\w-])ab12(?![\w-])", "DGX Spark (GB10)"]]
SETS = {"pool_members": "DGX Spark (GB10)"}
UUID = "01a274d1-bc09-7173-ab12-3485b3b4d4e4"
RUN_INFO = {"host": "q4-pool: members host1,ab12; HOST 1 via Cloudflare (https://llm.example.org)", "pool_members": "host1,ab12",
            "member_health_log": "/home/someone/.claude/jobs/abc/tmp/q4eval/member-health.log"}
CMD = shlex.join(["python", "-m", "eval.run", "--data-dir", "/home/someone/github/x/data", "--run-info", f"host={RUN_INFO['host']}",
                  "--run-info", f"pool_members={RUN_INFO['pool_members']}", "--run-info", f"member_health_log={RUN_INFO['member_health_log']}"])
RESULT = {"run_id": "synth-test-local-baseline-host1-x", "command": CMD, "run_info": RUN_INFO, "wall_s": 12.5, "n": 3,
          "documents": [{"id": UUID, "note": "/home/someone/data", "score": 0.9}]}


def test() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        f, log = Path(tmp) / "r.json", Path(tmp) / "logs" / "a.log"
        f.write_text(json.dumps(RESULT, indent=1))
        log.parent.mkdir()
        log.write_text("compose ~/.claude/jobs/abc/tmp/dev.yaml on host1\n")
        scrub = scrubber(MAP)
        assert len(scrub_dir(Path(tmp), scrub, SETS)) == 2
        d = json.loads(f.read_text())
        ri = d["run_info"]
        assert ri["host"] == "q4-pool: members DGX Spark (GB10),DGX Spark (GB10); DGX Spark (GB10) via Cloudflare (<owner-hosted endpoint>)"
        assert ri["pool_members"] == "DGX Spark (GB10)"  # --set: the whole value
        assert ri["member_health_log"] == "<job dir>/q4eval/member-health.log"
        toks = shlex.split(d["command"])
        assert "~/github/x/data" in toks
        # each --run-info K=V is still one token and equals the scrubbed run_info value
        pairs = dict(toks[i + 1].split("=", 1) for i, t in enumerate(toks) if t == "--run-info")
        assert pairs == ri
        # nothing outside command and run_info changes: ids that look like host ids inside UUIDs, run_id, numbers
        assert {k: v for k, v in d.items() if k not in ("command", "run_info")} == {k: v for k, v in RESULT.items() if k not in ("command", "run_info")}
        assert log.read_text() == "compose <job dir>/dev.yaml on DGX Spark (GB10)\n"
        scrubbed = json.dumps({"command": d["command"], "run_info": ri}) + log.read_text()
        assert not any(s in scrubbed for s in ("someone", "llm.example.org", "ab12", "host1", ".claude"))
        before = f.read_text()
        assert scrub_dir(Path(tmp), scrub, SETS) == [] and f.read_text() == before  # idempotent


if __name__ == "__main__":
    test()
    print("ok")
