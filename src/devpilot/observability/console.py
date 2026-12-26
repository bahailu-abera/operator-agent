"""Operational metadata only. Never format exceptions, SQL parameters or model text."""

import json
import logging
import os
import re
import time
from contextlib import contextmanager
from contextvars import ContextVar

_context = ContextVar("log_context", default=None)
_secret = re.compile(
    r"key|token|secret|password|authorization|database_url", re.IGNORECASE
)


def configure():
    level = os.getenv("LOG_LEVEL", "INFO").strip().upper()
    if level not in {"DEBUG", "INFO", "WARNING", "ERROR"}:
        level = "INFO"
    logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("devpilot").setLevel(level)
    for name in ("httpx", "httpcore", "mcp", "sqlalchemy.engine", "LiteLLM", "openai"):
        logging.getLogger(name).setLevel(logging.CRITICAL)


@contextmanager
def correlate(**ids):
    token = _context.set((_context.get() or {}) | ids)
    try:
        yield
    finally:
        _context.reset(token)


def emit(event, *, level=logging.INFO, **fields):
    logger = logging.getLogger("devpilot." + event.partition(".")[0])
    if not logger.isEnabledFor(level):
        return
    data = (_context.get() or {}) | fields
    secrets = [v for k, v in os.environ.items() if v and _secret.search(k)]

    def safe(value):
        if isinstance(value, str):
            if re.search(r"(?i)bearer\s|authorization|://", value):
                return "[redacted]"
            for secret in secrets:
                if value == secret or len(secret) >= 8 and secret in value:
                    return "[redacted]"
            return value[:240]
        if isinstance(value, (bool, int, float)) or value is None:
            return value
        return "[omitted]"

    logger.log(
        level,
        "%s %s",
        event,
        json.dumps(
            {
                k: safe(v)
                for k, v in data.items()
                if not _secret.search(k) or k in ("input_tokens", "output_tokens")
            },
            separators=(",", ":"),
        ),
    )


def failure(event, exc, **fields):
    # Record the point of failure, never exception text or traceback locals.
    tb = exc.__traceback__
    while tb and tb.tb_next:
        tb = tb.tb_next
    if tb:
        frame = tb.tb_frame
        fields["origin"] = (
            f"{frame.f_globals.get('__name__')}.{frame.f_code.co_name}:{tb.tb_lineno}"
        )
    if isinstance(exc, TimeoutError):
        fields.setdefault("reason", "timeout")
    if isinstance(exc, KeyError):
        fields.setdefault("reason", "missing_field")
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    if isinstance(status, int):
        fields["http_status"] = status
    emit(event, level=logging.ERROR, exception=type(exc).__name__, **fields)


@contextmanager
def operation(event, **fields):
    start = time.monotonic()
    emit(event + ".start", **fields)
    try:
        yield
    except BaseException as exc:
        failure(
            event + ".failed",
            exc,
            duration_ms=round(1000 * (time.monotonic() - start)),
            **fields,
        )
        raise
    else:
        emit(
            event + ".complete",
            duration_ms=round(1000 * (time.monotonic() - start)),
            **fields,
        )
