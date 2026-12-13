import pytest

from docintel.config import Settings


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    # Settings must see only what each test passes, never the developer's shell.
    for name in Settings.model_fields:
        monkeypatch.delenv(name, raising=False)


def test_private_mode_rejects_cloud_provider() -> None:
    with pytest.raises(ValueError, match="PRIVATE_MODE"):
        Settings(PRIVATE_MODE=True, LLM_PROVIDER="claude")


def test_private_mode_accepts_local_provider() -> None:
    assert Settings(PRIVATE_MODE=True, LLM_PROVIDER="local").PRIVATE_MODE


@pytest.mark.parametrize("days", [-1, 0])
def test_retention_days_must_be_positive(days: int) -> None:
    """A bad value refuses to start instead of erasing every file (fix round 1)."""
    with pytest.raises(ValueError, match="RETENTION_DAYS"):
        Settings(RETENTION_DAYS=days)


def test_grounding_mode() -> None:
    assert Settings().GROUNDING_MODE == "on"
    assert Settings(GROUNDING_MODE="off").GROUNDING_MODE == "off"
    with pytest.raises(ValueError, match="GROUNDING_MODE"):
        Settings(GROUNDING_MODE="maybe")


def test_defaults() -> None:
    s = Settings()
    assert (s.REVIEW_THRESHOLD, s.MAX_PDF_PAGES, s.EXTRACT_SINGLE_CALL_PAGES) == (0.85, 2000, 6)
    assert (s.LLM_PROVIDER, s.PRIVATE_MODE, s.RETENTION_DAYS, s.EVAL_MODE) == (
        "claude",
        False,
        None,
        False,
    )


def test_stage_models_default_per_provider() -> None:
    assert Settings().LLM_MODEL_EXTRACT == "claude-opus-5-5"
    local = Settings(LLM_PROVIDER="local", LLM_MODEL_QUERY="my/model")
    assert (local.LLM_MODEL_SEGMENT, local.LLM_MODEL_QUERY) == ("Qwen/Qwen3.5-9B", "my/model")


def test_env_overrides_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REVIEW_THRESHOLD", "0.9")
    assert Settings().REVIEW_THRESHOLD == 0.9


def test_effort_and_concurrency() -> None:
    s = Settings()
    assert (s.LLM_EFFORT, s.LLM_CONCURRENCY) == ("medium", 2)
    # One value for api and worker: the local default (R39) comes from Settings, not compose.
    assert Settings(LLM_PROVIDER="local").LLM_CONCURRENCY == 4
    assert Settings(LLM_PROVIDER="local", LLM_CONCURRENCY=2).LLM_CONCURRENCY == 2
    with pytest.raises(ValueError, match="LLM_EFFORT"):
        Settings(LLM_EFFORT="extreme")


def test_ocr_engine_has_no_auto() -> None:
    assert Settings().OCR_ENGINE == "rapidocr"
    with pytest.raises(ValueError, match="OCR_ENGINE"):
        Settings(OCR_ENGINE="auto")


def test_api_refuses_grounding_off_outside_eval() -> None:
    from docintel.api.app import create_app

    with pytest.raises(RuntimeError, match="EVAL_MODE"):
        create_app(Settings(GROUNDING_MODE="off"))
    assert create_app(Settings(GROUNDING_MODE="off", EVAL_MODE=True))
