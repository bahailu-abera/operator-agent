from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

import httpx

from .exceptions import InvalidOutput, Refusal


def classify(exc):
    name = type(exc).__name__
    status = getattr(exc, "status_code", None) or getattr(
        getattr(exc, "response", None), "status_code", None
    )
    code = str(getattr(exc, "code", "")).lower()
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        details = body.get("error", body)
        if isinstance(details, dict):
            code = str(details.get("code", code)).lower()
    if (
        isinstance(exc, Refusal)
        or name in ("ContentPolicyViolationError", "ContentFilterError")
        or code in ("content_filter", "content_policy_violation")
    ):
        return "refusal"
    if isinstance(exc, InvalidOutput) or name == "JSONSchemaValidationError":
        return "invalid_output"
    if name == "ContextWindowExceededError" or code == "context_length_exceeded":
        return "context"
    if name == "UnsupportedParamsError":
        return "incompatible"
    if status == 401 or name == "AuthenticationError":
        return "auth"
    if status == 403 or name == "PermissionDeniedError":
        return "permission"
    if (
        status == 404
        or name == "NotFoundError"
        or code
        in (
            "model_not_found",
            "model_decommissioned",
            "unsupported_model",
            "invalid_model",
            "model_not_supported",
        )
    ):
        return "missing"
    if (
        code in ("insufficient_quota", "quota_exhausted", "billing_hard_limit_reached")
        or status == 402
        or name == "BudgetExceededError"
    ):
        return "quota"
    if status == 429 or name == "RateLimitError":
        return (
            "shared_rate"
            if code in ("account_rate_limit", "organization_rate_limit")
            else "rate"
        )
    if (
        isinstance(exc, (TimeoutError, httpx.TimeoutException))
        or name == "Timeout"
        or status == 408
    ):
        return "timeout"
    if isinstance(status, int) and 500 <= status < 600:
        return "server"
    if isinstance(exc, (httpx.NetworkError, ConnectionError)) or name in (
        "APIConnectionError",
        "ServiceUnavailableError",
    ):
        return "network"
    return "invalid_request"


def retry_after(exc):
    headers = (
        getattr(getattr(exc, "response", None), "headers", None)
        or getattr(exc, "headers", {})
        or {}
    )
    value = headers.get("retry-after", headers.get("Retry-After", "0"))
    try:
        return max(0, float(value))
    except (ValueError, TypeError):
        try:
            return max(
                0,
                (
                    parsedate_to_datetime(value) - datetime.now(UTC)
                ).total_seconds(),
            )
        except (ValueError, TypeError, OverflowError):
            return 0


def backoff(policy, index, uniform):
    delay = min(
        policy.max_delay_seconds,
        policy.initial_delay_seconds * policy.multiplier**index,
    )
    return uniform(0, delay) if policy.jitter else delay
