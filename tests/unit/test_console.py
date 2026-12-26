import logging

import pytest

from devpilot.communication.relay import debug_log
from devpilot.observability.console import configure, emit, failure


@pytest.mark.parametrize("level", ["DEBUG", "INFO", "WARNING", "ERROR"])
def test_levels(level, monkeypatch, caplog):
    logger = logging.getLogger("devpilot")
    monkeypatch.setattr(logger, "level", logger.level)
    monkeypatch.setenv("LOG_LEVEL", level)
    monkeypatch.setenv("GEMINI_API_KEY", "hidden-key")
    configure()
    emit(
        "relay.test",
        run_id="hidden-key",
        authorization="hidden-value",
        operator_token="hidden-token",
    )
    failure("relay.error", KeyError("hidden-key"))
    assert ("relay.test" in caplog.text) == (level in ("DEBUG", "INFO"))
    assert "KeyError" in caplog.text
    assert "hidden-" not in caplog.text


def test_debug_omits_mail(monkeypatch, caplog):
    monkeypatch.setenv("DEBUG_RELAY", "true")
    debug_log(
        "incoming",
        {
            "tool": "deliver",
            "args": {
                "payload": {"text": "private-customer", "api_key": "secret-value"}
            },
        },
        "key",
    )
    assert "relay.incoming" in caplog.text
    assert "private-customer" not in caplog.text and "secret-value" not in caplog.text
