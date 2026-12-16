"""Runtime settings (spec §18). Values come from the environment, or for secrets from files
in /run/secrets named after the field (e.g. /run/secrets/DATABASE_URL)."""

from functools import lru_cache
from pathlib import Path
from typing import Literal, Self

from pydantic import PositiveInt, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_SECRETS_DIR = Path("/run/secrets")
_DEFAULT_MODEL = {"claude": "claude-opus-5-5", "local": "Qwen/Qwen3.5-9B"}
_STAGE_MODELS = (
    "LLM_MODEL_EXTRACT",
    "LLM_MODEL_VERIFY",
    "LLM_MODEL_SEGMENT",
    "LLM_MODEL_MAP",
    "LLM_MODEL_QUERY",
)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(secrets_dir=_SECRETS_DIR if _SECRETS_DIR.is_dir() else None)

    LLM_PROVIDER: Literal["claude", "local"] = "claude"
    PRIVATE_MODE: bool = False
    # Empty means "the provider's default model" (filled in below).
    LLM_MODEL_EXTRACT: str = ""
    LLM_MODEL_VERIFY: str = ""
    LLM_MODEL_SEGMENT: str = ""
    LLM_MODEL_MAP: str = ""
    LLM_MODEL_QUERY: str = ""
    LLM_EFFORT: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    LLM_RPM: int = 50
    # Max in-flight calls on the `llm` queue and inside one document. One env value for api and
    # worker; unset: 2 for Claude, 4 for local (R39, set below).
    LLM_CONCURRENCY: int = 2
    LOCAL_LLM_BASE_URL: str = "http://vllm-llm:8000"
    # Hosted OpenAI-compatible server: key file sent as `Authorization: Bearer`. Unset: no header.
    LOCAL_LLM_API_KEY_FILE: Path | None = None
    OCR_ENGINE: Literal["paddleocr_vl", "rapidocr"] = "rapidocr"
    EXTRACT_SEND_IMAGES: Literal["always", "ocr_pages", "never"] = "always"  # local: ocr_pages
    EXTRACT_SINGLE_CALL_PAGES: int = 6
    SECOND_READER: Literal["always", "on_doubt", "off"] = "always"
    # contracts §5: "off" is an evaluation ablation (ungrounded values kept); the api refuses
    # to start with it unless EVAL_MODE is true.
    GROUNDING_MODE: Literal["on", "off"] = "on"
    REVIEW_THRESHOLD: float = 0.85
    MAX_FILE_MB: int = 500
    UPLOAD_DAILY_LIMIT: int = 2000  # files per user per day (spec §14), 429 rate_limited
    MAX_PDF_PAGES: int = 2000
    MAX_IMAGE_MP: int = 100
    RETENTION_DAYS: PositiveInt | None = None  # <= 0 would erase every file: refuse to start
    ANTHROPIC_INFERENCE_GEO: str | None = None
    EVAL_MODE: bool = False

    DATABASE_URL: str = "postgresql+psycopg://docintel_app@db:5432/docintel"
    S3_ENDPOINT: str = "http://blob:8333"
    S3_BUCKET: str = "docintel"
    PARSER_URL: str = "http://parser:8000"
    OCR_URL: str = "http://ocr:8000"
    EMBED_URL: str = "http://embed:80"
    # Origin a cookie request must come from; several comma-separated (the hosted demo: its public
    # host and its local site). Exact scheme://host[:port], no path.
    PUBLIC_ORIGIN: str = "https://localhost:8443"
    # Open demo (README, "Hosted demo"): POST /api/v1/auth/demo signs anyone in as this user, which
    # must have the role viewer; password login is off for it. Empty: off.
    DEMO_VIEWER_EMAIL: str = ""
    MASTER_KEY_FILE: Path = _SECRETS_DIR / "master_key"
    ANTHROPIC_API_KEY_FILE: Path = _SECRETS_DIR / "anthropic_api_key"
    S3_ACCESS_KEY_FILE: Path = _SECRETS_DIR / "s3_access_key"
    S3_SECRET_KEY_FILE: Path = _SECRETS_DIR / "s3_secret_key"
    DB_POOL_SIZE: int = 10
    DB_MAX_OVERFLOW: int = 10
    # Peers whose X-Forwarded-For is believed: Caddy only (contracts §6). Same name and syntax
    # as uvicorn's own setting.
    FORWARDED_ALLOW_IPS: str = "10.231.10.2"
    # HMAC key for auth bookkeeping (rate-limit keys, failed-login audit), ruling R38.
    SESSION_SECRET_FILE: Path = _SECRETS_DIR / "session_secret"

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.PRIVATE_MODE and self.LLM_PROVIDER != "local":
            raise ValueError("PRIVATE_MODE forbids cloud LLM providers; set LLM_PROVIDER=local")
        for name in _STAGE_MODELS:
            if not getattr(self, name):
                setattr(self, name, _DEFAULT_MODEL[self.LLM_PROVIDER])
        if self.LLM_PROVIDER == "local" and "EXTRACT_SEND_IMAGES" not in self.model_fields_set:
            self.EXTRACT_SEND_IMAGES = "ocr_pages"  # R19: local default; an explicit value wins
        if self.LLM_PROVIDER == "local" and "LLM_CONCURRENCY" not in self.model_fields_set:
            self.LLM_CONCURRENCY = 4  # R39: vLLM at 0.85 serves 4 in flight
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
