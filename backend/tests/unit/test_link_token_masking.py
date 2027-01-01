"""HRP-1431: the token of a link opened without a sign-in stays out of the logs.

The records are written through uvicorn's own loggers with uvicorn's own
format strings: calling the filter by hand would not notice that it is no
longer attached.
"""

import logging
import re
import time

import pytest
from app.core.logging import mask_path_tokens, setup_logging
from app.main import app
from uvicorn.logging import AccessFormatter
from uvicorn.protocols.utils import get_path_with_query_string

TOKEN = "fake-link_link-fake"
ASSESSMENT = "/api/v1/public/assessments"
CLIENT = "203.0.113.7:4021"

# Parameters of a path that identify something but open nothing.
PLAIN_PARAMS = {"slug", "name", "code", "item_type", "import_type", "version"}


def _paths() -> list[str]:
    return [path for route in app.routes if (path := getattr(route, "path", ""))]


TOKEN_PATHS = sorted({path for path in _paths() if "{token}" in path})


class _Capture(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)

    @property
    def lines(self) -> list[str]:
        return [record.getMessage() for record in self.records]


@pytest.fixture
def capture(monkeypatch):
    handler = _Capture()
    loggers = [logging.getLogger(n) for n in ("uvicorn.access", "uvicorn.error")]
    for logger in loggers:
        monkeypatch.setattr(logger, "disabled", False)
        monkeypatch.setattr(logger, "level", logging.INFO)
        logger._cache.clear()
        logger.addHandler(handler)
    yield handler
    for logger in loggers:
        logger.removeHandler(handler)
        logger._cache.clear()


def _target(path: str, query: str = "") -> str:
    """The address as uvicorn writes it: a quoted path and a raw query."""
    return get_path_with_query_string(
        {"path": path, "query_string": query.encode()}  # type: ignore[typeddict-item]
    )


def _access(path: str, query: str = "", method: str = "GET", status: int = 200) -> None:
    logging.getLogger("uvicorn.access").info(
        '%s - "%s %s HTTP/%s" %d', CLIENT, method, _target(path, query), "1.1", status
    )


# --- the routing table ------------------------------------------------------


def test_the_routing_table_has_token_routes():
    assert len(TOKEN_PATHS) >= 20


@pytest.mark.parametrize("path", TOKEN_PATHS)
def test_every_token_route_is_masked(capture, path):
    _access(path.replace("{token}", TOKEN))
    assert capture.lines == [f'{CLIENT} - "GET {_masked(path)} HTTP/1.1" 200']


def _masked(path: str) -> str:
    """The template as it is logged: only `{token}` is written unquoted."""
    return _target(path).replace("%7Btoken%7D", "{token}")


def test_a_new_path_parameter_is_named_as_a_secret_or_not():
    """A parameter with a name unknown here is a decision to take: call a
    secret `token` and add its prefix to the mask, add any other name above."""
    names = {name for path in _paths() for name in re.findall(r"\{(\w+)", path)}
    assert "token" in names
    unknown = {n for n in names if not n.endswith("_id")} - PLAIN_PARAMS - {"token"}
    assert unknown == set()


# --- the access log ---------------------------------------------------------


@pytest.mark.parametrize("method", ["GET", "POST", "PATCH", "DELETE", "OPTIONS"])
@pytest.mark.parametrize("status", [200, 404, 405, 410, 429, 500, 503])
def test_any_method_and_status(capture, method, status):
    _access(f"{ASSESSMENT}/{TOKEN}", method=method, status=status)
    assert capture.lines == [
        f'{CLIENT} - "{method} {ASSESSMENT}/{{token}} HTTP/1.1" {status}'
    ]


@pytest.mark.parametrize(
    ("path", "query", "logged"),
    [
        (f"{ASSESSMENT}/{TOKEN}/submit", "", f"{ASSESSMENT}/{{token}}/submit"),
        (f"{ASSESSMENT}/{TOKEN}", "lang=de", f"{ASSESSMENT}/{{token}}?lang=de"),
        # 307 to the address without the slash
        (f"{ASSESSMENT}/{TOKEN}/", "", f"{ASSESSMENT}/{{token}}/"),
        # what a mail client glues to the link
        (f"{ASSESSMENT}/{TOKEN}>", "", f"{ASSESSMENT}/{{token}}"),
        (f"{ASSESSMENT}/{TOKEN}).", "", f"{ASSESSMENT}/{{token}}"),
        (f"/{ASSESSMENT}/{TOKEN}", "", f"/{ASSESSMENT}/{{token}}"),
        # the address of the invite before HRP-1431, with or without its route
        (
            f"/api/recruitment/invite/{TOKEN}/context",
            "",
            "/api/recruitment/invite/{token}/context",
        ),
        ("/api/any", f"token={TOKEN}", "/api/any?token={token}"),
        ("/api/any", f"a=1&token={TOKEN}&b=2", "/api/any?a=1&token={token}&b=2"),
        # another case, a space or a quote before the value
        (f"/API/Review/{TOKEN}", "", "/API/Review/{token}"),
        ("/api/any", f"Token={TOKEN}", "/api/any?Token={token}"),
        (f"/api/review/ {TOKEN}", "", "/api/review/{token}"),
        (f'/api/review/"{TOKEN}', "", "/api/review/{token}"),
        ("/api/ws", f'token="{TOKEN}', "/api/ws?token={token}"),
        ("/api/ws", f"token= '{TOKEN}&b=2", "/api/ws?token={token}&b=2"),
    ],
)
def test_only_the_token_is_cut_out(capture, path, query, logged):
    _access(path, query)
    assert capture.lines == [f'{CLIENT} - "GET {logged} HTTP/1.1" 200']


@pytest.mark.parametrize(
    ("path", "query"),
    [
        ("/api/public-check/checks", ""),
        ("/api/public-check/checks/", ""),
        ("/api/public-check/links", ""),
        ("/api/employees/550e8400-e29b-41d4-a716-446655440000/events", "page=2"),
        ("/api/any", "page_token=2"),
        # a doubled slash inside the prefix opens nothing (404); SECURITY.md
        # names it as a place where a token can still be seen
        (f"{ASSESSMENT}//{TOKEN}", ""),
        (f"/api//v1/public/assessments/{TOKEN}", ""),
    ],
)
def test_other_addresses_are_logged_as_they_are(capture, path, query):
    _access(path, query, method="POST", status=404)
    assert capture.lines == [f'{CLIENT} - "POST {_target(path, query)} HTTP/1.1" 404']


def test_probes_are_logged_only_when_they_fail(capture):
    for path in ("/health", "/metrics"):
        _access(path, status=200)
        _access(path, status=503)
    assert capture.lines == [
        f'{CLIENT} - "GET /health HTTP/1.1" 503',
        f'{CLIENT} - "GET /metrics HTTP/1.1" 503',
    ]


def test_the_arguments_keep_their_shape(capture):
    """uvicorn's own formatter unpacks five arguments and reads the status
    as a number."""
    _access(f"{ASSESSMENT}/{TOKEN}", status=410)
    [record] = capture.records
    assert record.args == (CLIENT, "GET", f"{ASSESSMENT}/{{token}}", "1.1", 410)
    line = AccessFormatter("%(request_line)s %(status_code)s", use_colors=False)
    assert line.format(record) == f"GET {ASSESSMENT}/{{token}} HTTP/1.1 410 Gone"


# --- the websocket, logged by uvicorn.error ---------------------------------


@pytest.mark.parametrize(
    ("template", "status"),
    [
        ('%s - "WebSocket %s" [accepted]', ()),
        ('%s - "WebSocket %s" 403', ()),
        ('%s - "WebSocket %s" %d', (401,)),
    ],
)
def test_the_session_token_of_a_websocket(capture, template, status):
    target = _target("/api/ws", "token=aaa.bbb-b.ccc_c")
    logging.getLogger("uvicorn.error").info(template, CLIENT, target, *status)
    assert capture.lines == [
        template % (CLIENT, "/api/ws?token={token}", *status),
    ]


# --- records of any other shape ---------------------------------------------


@pytest.mark.parametrize("name", ["uvicorn.access", "uvicorn.error"])
@pytest.mark.parametrize(
    ("msg", "args", "line"),
    [
        ("Started server process [%d]", (4711,), "Started server process [4711]"),
        ("Application startup complete.", (), "Application startup complete."),
        ("Application startup complete.", None, "Application startup complete."),
        ("100% of %(what)s", None, "100% of %(what)s"),
        ("%(n)d of %(what)s", {"n": 3, "what": "x"}, "3 of x"),
        (ValueError("boom"), (), "boom"),
        (None, None, "None"),
    ],
)
def test_other_records_pass_unchanged(capture, name, msg, args, line):
    logger = logging.getLogger(name)
    record = logger.makeRecord(name, logging.INFO, __file__, 0, msg, (), None)
    record.args = args
    logger.handle(record)
    assert capture.records == [record]
    assert (record.msg, record.args) == (msg, args)
    assert record.getMessage() == line


def test_a_token_in_a_dict_or_in_a_ready_line(capture):
    logger = logging.getLogger("uvicorn.error")
    logger.info("%(n)d %(path)s", {"n": 3, "path": f"/api/review/{TOKEN}"})
    logger.info(f"GET /api/review/{TOKEN} 100%")
    assert capture.lines == ["3 /api/review/{token}", "GET /api/review/{token} 100%"]


def test_a_second_setup_adds_no_second_filter(monkeypatch):
    root = logging.getLogger()
    monkeypatch.setattr(root, "handlers", list(root.handlers))
    monkeypatch.setattr(root, "level", root.level)
    loggers = [logging.getLogger(n) for n in ("uvicorn.access", "uvicorn.error")]
    before = [list(logger.filters) for logger in loggers]
    assert all(before)
    setup_logging()
    assert [logger.filters for logger in loggers] == before


def test_a_query_without_its_question_mark():
    """Sentry keeps the query apart from the address."""
    assert mask_path_tokens(f"token={TOKEN}&x=1") == "token={token}&x=1"


@pytest.mark.parametrize("lead", [" ", '"', "'", ' "', "\t"])
def test_a_decoded_address(lead):
    """Sentry decodes the address, so the space or the quote comes as it is."""
    url = f"https://x.test/api/review/{lead}{TOKEN}/submit"
    assert mask_path_tokens(url) == "https://x.test/api/review/{token}/submit"
    assert mask_path_tokens(f"token={lead}{TOKEN}&x=1") == "token={token}&x=1"


@pytest.mark.parametrize("prefix", ["/api/review/", "?token="])
@pytest.mark.parametrize("filler", [" ", '"', " \"'"])
def test_a_long_run_of_spaces_and_quotes_costs_linear_time(prefix, filler):
    """The mask runs while the response is sent. A quadratic one would need
    minutes here, a linear one takes milliseconds."""
    run = filler * 200_000
    # `&` and `/` end the run with no value after it: nothing to cut out
    text = f"{prefix}{run}{'/' if prefix.endswith('/') else '&'}" + run
    started = time.perf_counter()
    assert mask_path_tokens(text) == text
    mask_path_tokens(prefix * 20_000 + run)
    assert time.perf_counter() - started < 5
