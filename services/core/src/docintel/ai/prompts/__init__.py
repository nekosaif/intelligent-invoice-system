import hashlib
from functools import cache
from pathlib import Path

# The live file of each prompt: {name}.v{N}.md. A change gets a new N (its hash changes anyway;
# the number tells a reader which runs used which text); older files stay, so a stored run's
# prompt_version (first 12 hex chars of the SHA-256) can be traced to its text. ACC1: extract,
# verify and segment v2 (v1 hashes fa326806eab3, 7055bce32103, d78df867ee12).
PROMPT_VERSIONS = {"extract": 2, "verify": 2, "segment": 2, "map_columns": 1, "query": 1}
PROMPT_NAMES = tuple(PROMPT_VERSIONS)


@cache
def load_prompt(name: str) -> tuple[str, str]:
    """Return (text, version); version is the first 12 hex chars of the file's SHA-256."""
    if name not in PROMPT_NAMES:
        raise ValueError(f"unknown prompt: {name}")
    data = Path(__file__).with_name(f"{name}.v{PROMPT_VERSIONS[name]}.md").read_bytes()
    return data.decode("utf-8"), hashlib.sha256(data).hexdigest()[:12]
