import json
import logging
import sys

from docintel.logging import JsonFormatter, drop_query_string


def test_json_line_carries_extras_but_not_exception_text() -> None:
    record = logging.LogRecord("x", logging.ERROR, __file__, 1, "stage %s", ("parse",), None)
    record.document_id = "d1"
    try:
        raise ValueError("secret document text")
    except ValueError:
        record.exc_info = sys.exc_info()
    line = JsonFormatter().format(record)
    assert json.loads(line) | {"ts": None} == {
        "ts": None,
        "level": "ERROR",
        "logger": "x",
        "msg": "stage parse",
        "document_id": "d1",
        "exc_type": "ValueError",
    }
    assert "secret document text" not in line


def test_access_log_drops_query_string() -> None:
    args = ("1.2.3.4:5", "GET", "/api/v1/search?q=acme+gmbh", "1.1", 200)
    fmt = '%s - "%s %s HTTP/%s" %d'
    record = logging.LogRecord("uvicorn.access", logging.INFO, "", 1, fmt, args, None)
    assert drop_query_string(record)
    assert record.getMessage() == '1.2.3.4:5 - "GET /api/v1/search HTTP/1.1" 200'
