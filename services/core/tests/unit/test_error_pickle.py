"""DBOS stores step errors with pickle; every error class must survive the round trip."""

import pickle

import pytest

from docintel.ai.provider import LLMContextOverflow, LLMInvalidOutput, LLMRefused
from docintel.errors import PermanentError, TransientError
from docintel.pipeline.stages import PageRejected, StaleRun

CASES = [
    PermanentError("x"),
    TransientError("y"),
    PageRejected("page_rejected"),
    StaleRun("stale"),
    LLMRefused(),
    LLMInvalidOutput(),
    LLMContextOverflow(estimate=9, limit=5),
]


@pytest.mark.parametrize("e", CASES, ids=lambda e: type(e).__name__)
def test_pickle_round_trip(e: Exception) -> None:
    r = pickle.loads(pickle.dumps(e))  # noqa: S301 - our own objects
    assert type(r) is type(e)
    assert str(r) == str(e)
    assert r.args == e.args
    assert r.__dict__ == e.__dict__
