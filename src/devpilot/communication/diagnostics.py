"""Bounded, run-scoped diagnostic views. Do not retain sample scalar values."""

import os
import re

from devpilot.observability.audit import record

_WEBHOOK_FIELDS = {"inbound_url", "inbound_secret", "webhook_secret"}

private = re.compile(
    r"token|authorization|cookie|password|secret|relay.?key|token.?key|LLM_PAID_.*_KEY|api.?key|credential|signature",
    re.IGNORECASE,
)


def sanitize(value, *secrets):
    hidden = [
        s
        for s in (*secrets, *(os.getenv(k) for k in os.environ if private.search(k)))
        if s
    ]

    def clean(v):
        if isinstance(v, dict):
            return {
                clean(k): (
                    "[redacted]"
                    if private.search(k) and not isinstance(x, dict)
                    else clean(x)
                )
                for k, x in v.items()
                if k not in ("examples", "example", "default")
            }
        if isinstance(v, list):
            return [clean(x) for x in v]
        if isinstance(v, str):
            for s in hidden:
                v = v.replace(s, "[redacted]")
            return re.sub(r"(?i)bearer\s+\S+", "[redacted]", v)
        return v

    return clean(value)


def shape(value, depth=0, remaining=None):
    if remaining is None:
        remaining = [128]
    remaining[0] -= 1
    if depth >= 6 or remaining[0] <= 0:
        return "nested"
    if isinstance(value, dict):
        return {
            (
                k if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]{0,63}", k) else "[field]"
            ): shape(v, depth + 1, remaining)
            for k, v in list(value.items())[:40]
            if remaining[0] > 0 and k not in _WEBHOOK_FIELDS and not private.search(k)
        }
    if isinstance(value, list):
        return [shape(value[0], depth + 1, remaining)] if value else []
    return type(value).__name__


async def capture(c, run, event, token):
    from devpilot.control.policy import digest

    await record(
        c,
        run.id,
        "event.shape",
        ref=digest(run.id, event.event_id),
        event=sanitize(event.kind, token),
        structure=sanitize(shape(event.payload), token),
    )


def error_fields(exc):
    """Pydantic messages, context and input can contain arbitrary caller values."""
    return [
        {"loc": list(error["loc"]), "type": error["type"]}
        for error in exc.errors(
            include_input=False, include_context=False, include_url=False
        )[:32]
    ]


def validation_report(item, stage, errors, relay_key):
    args = item.get("args", {})
    world = args.get("world") if isinstance(args, dict) else None
    secrets = [relay_key]
    if isinstance(world, dict):
        secrets.extend(
            world[k]
            for k in _WEBHOOK_FIELDS | {"operator_token"}
            if isinstance(world.get(k), str)
        )

    def label(value):
        if isinstance(value, int):
            return value
        if not isinstance(value, str) or not re.fullmatch(
            r"[a-zA-Z_][a-zA-Z0-9_.-]{0,63}", value
        ):
            return "[field]"
        return sanitize(value, *secrets)

    mid = item.get("message_id")
    return {
        "tool": item.get("tool")
        if item.get("tool")
        in ("start_session", "deliver", "stop", "describe", "status")
        else "unknown",
        "message_id": sanitize(mid, *secrets)
        if isinstance(mid, str) and re.fullmatch(r"[\w.:/-]{1,240}", mid)
        else "[id]",
        "stage": stage,
        "errors": [
            {"loc": [label(part) for part in e["loc"]], "type": label(e["type"])}
            for e in errors
        ],
        "structure": sanitize(shape(args), *secrets),
    }


def debug_payload(payload, relay_key):
    """Build a separate diagnostic view without dropping nulls or empty fields."""
    from urllib.parse import unquote_plus, urlsplit

    def sensitive(name):
        key = re.sub(r"[^a-z0-9]", "", name.lower())
        return (
            bool(re.match(r"(?i)^LLM_PAID_.*_KEY$", name))
            or key.endswith(
                (
                    "token",
                    "apikey",
                    "relaykey",
                    "authorization",
                    "secret",
                    "secrets",
                    "secretkey",
                    "signingkey",
                    "apikeys",
                    "tokenkey",
                    "password",
                    "signature",
                    "credential",
                    "credentials",
                    "cookie",
                    "privatekey",
                    "accesskey",
                )
            )
            or key in {"key", "auth", "sig", "bearer", "passphrase"}
        )

    hidden = {relay_key, *(v for k, v in os.environ.items() if private.search(k))}
    mask = "[redacted]"

    def url(value):
        try:
            parsed = urlsplit(value)
            if not parsed.hostname:
                return mask
            query = []
            for field in parsed.query.split("&"):
                name, sep, data = field.partition("=")
                if (
                    sensitive(unquote_plus(name))
                    or unquote_plus(name).lower() == "code"
                ) and data:
                    hidden.add(unquote_plus(data))
                    data = mask
                query.append(name + sep + data)
            return parsed._replace(
                netloc=parsed.netloc.rsplit("@", 1)[-1],
                query="&".join(query),
                fragment=mask
                if re.search(
                    r"(?i)token|secret|key|auth|password|signature", parsed.fragment
                )
                else parsed.fragment,
            ).geturl()
        except ValueError:
            return mask

    def visit(value, field="", protected=False):
        protected = protected or sensitive(field)
        if isinstance(value, dict):
            return {k: visit(v, k, protected) for k, v in value.items()}
        if isinstance(value, list):
            return [visit(v, field, protected) for v in value]
        if value is None or value == "":
            return value
        if protected:
            if isinstance(value, str):
                hidden.add(value)
            return mask
        if isinstance(value, str) and (
            field == "mcp_url" or value.lower().startswith(("https://", "http://"))
        ):
            return url(value)
        return value

    view = visit(payload)
    secrets = sorted((v for v in hidden if v), key=len, reverse=True)

    def scrub(value):
        if isinstance(value, dict):
            return {k: scrub(v) for k, v in value.items() if k not in _WEBHOOK_FIELDS}
        if isinstance(value, list):
            return [scrub(v) for v in value]
        if isinstance(value, str) and value != mask:
            for secret in secrets:
                if len(secret) >= 8 or value == secret:
                    value = value.replace(secret, mask)
            return re.sub(r"(?i)\bBearer\s+\S+", "Bearer " + mask, value)
        return value

    return scrub(view)
