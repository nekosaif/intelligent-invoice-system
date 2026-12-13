# Post-freeze report

Status: DONE. Source only; nothing rebuilt or restarted. The evaluated images lack this fix.

- I1: `LLMRefused`, `LLMInvalidOutput` and `LLMContextOverflow` in `ai/provider.py` now define `__reduce__`. The first two rebuild with no arguments. The third uses `partial(cls, estimate=, limit=)`. `errors.py` was already fine and is unchanged.
- Test: `services/core/tests/unit/test_error_pickle.py` round-trips all 7 error classes (PermanentError, TransientError, PageRejected, StaleRun and the 3 LLM errors). It checks type, message, args and `__dict__`. Before the fix, 3 cases failed with TypeError. After it, all pass.
- D6: the `pipeline/ground.py` docstring now says money is "kept as printed (to NUMERIC(18,4))". The code has no quantize on the value path. `_CENT` is used only for comparison.
- Unit tests: 760 passed, 2 skipped. `make lint` is green (ruff, format, mypy).
