"""JSON logging configuration for all processes (API, Celery worker, beat)."""

import logging
import logging.config
import re
import sys
from typing import Any

from pythonjsonlogger.json import JsonFormatter

# Links that open without a sign-in: the token in the address is the only
# credential. A route with `{token}` under a new prefix has to be added here
# (test_link_token_masking.py walks the routing table). `recruitment/invite`
# stays even with no route behind it: a token from an old letter still opens
# the invite at its present address. A space or a quote may stand before the
# token (Sentry decodes the address); `*+` keeps a long run of them linear.
_PATH_TOKEN = re.compile(
    r"(/api/(?:auth/invitations|review|recruitment/(?:consent|invite)|reports/share"
    r"|v1/public/assessments|public-check/(?:checks|confirm|unsubscribe|mine))/)"
    r"[\s\"']*+[^/?#\s\"']+",
    re.IGNORECASE,
)
# `^`: Sentry keeps the query apart from the address, without the `?`.
_QUERY_TOKEN = re.compile(r"((?:^|[?&])token=)[\s\"']*+[^&\s\"']+", re.IGNORECASE)


def mask_path_tokens(text: str) -> str:
    """Put `{token}` in place of a link or session token in an address."""
    return _QUERY_TOKEN.sub(r"\1{token}", _PATH_TOKEN.sub(r"\1{token}", text))


class PathTokenFilter(logging.Filter):
    """Cut tokens out of the addresses uvicorn logs; drops no record.

    It runs while uvicorn sends the response, so it must not raise, and the
    arguments keep their shape and types: the status is formatted with `%d`.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and args:
            record.args = tuple(_mask_value(value) for value in args)
        elif isinstance(args, dict) and args:
            record.args = {key: _mask_value(value) for key, value in args.items()}
        elif not args:
            # With arguments the message is a template: a mask over its `%s`
            # would leave an argument without a place.
            record.msg = _mask_value(record.msg)
        return True


def _mask_value(value: Any) -> Any:
    return mask_path_tokens(value) if isinstance(value, str) else value


# One instance, so a second setup_logging() does not add a second filter.
_path_token_filter = PathTokenFilter()


class HRPulsarJsonFormatter(JsonFormatter):
    """JSON formatter that includes standard fields in every log entry."""

    def __init__(self, **kwargs):
        super().__init__(
            fmt="%(asctime)s %(levelname)s %(name)s %(message)s",
            rename_fields={"asctime": "timestamp", "levelname": "level"},
            **kwargs,
        )

    def add_fields(self, log_record, record, message_dict):
        super().add_fields(log_record, record, message_dict)
        log_record.setdefault("service", "hrpulsar")

        # Inject request context (set by RequestIdMiddleware)
        from app.core.middleware import request_id_var, tenant_id_var, user_id_var

        rid = request_id_var.get("")
        if rid:
            log_record["request_id"] = rid
        tenant = tenant_id_var.get(None)
        if tenant is not None:
            log_record["tenant_id"] = tenant
        user = user_id_var.get(None)
        if user is not None:
            log_record["user_id"] = user

        if record.exc_info and not log_record.get("exc_info"):
            log_record["exc_info"] = self.formatException(record.exc_info)


def setup_logging(level: str = "INFO") -> None:
    """Configure root logger with JSON output to stderr."""
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(HRPulsarJsonFormatter())

    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level.upper())

    # Force uvicorn loggers to use root JSON handler instead of their own
    # plain-text handlers (prevents multi-line tracebacks from splitting
    # into separate log entries in Loki/Grafana).
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        uv_logger = logging.getLogger(name)
        uv_logger.handlers.clear()
        uv_logger.propagate = True

    # On the loggers, not on the handler: Sentry's breadcrumbs are taken
    # after the filters of a logger, so they are clean too.
    for name in ("uvicorn.access", "uvicorn.error"):
        logging.getLogger(name).addFilter(_path_token_filter)

    # Suppress noisy libraries
    logging.getLogger("asyncpg").setLevel(logging.WARNING)
    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)
