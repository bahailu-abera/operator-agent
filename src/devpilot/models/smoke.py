"""Check a single deployment without the operator, database, relay or fallback."""

import argparse
import asyncio
import json
import time

from devpilot.runtime.registry import Registry

from . import provider
from .budget import cost
from .contracts import ModelRequest
from .exceptions import RoutingError
from .retry import classify


async def check(config, name, call=provider.completion):
    if name not in config.deployments:
        raise RoutingError("unknown_deployment")
    dep = config.deployments[name]
    key = dep.credential()
    if not (
        dep.enabled and key and dep.model and (dep.structured_output or dep.json_mode)
    ):
        raise RoutingError("unavailable")
    req = ModelRequest(
        request_id="smoke",
        run_id="smoke",
        task_id="smoke",
        agent_id="smoke",
        model_group="smoke",
        step=0,
        messages=[
            {
                "role": "system",
                "content": 'Return exactly this JSON object, without any other fields or prose: {"kind":"complete","action":null,"summary":"ok"}',
            },
            {"role": "user", "content": "Connectivity check. Return JSON."},
        ],
    )
    policy = config.router
    limit = min(
        256 if dep.model.startswith("openrouter/") else 1024, dep.max_output_tokens
    )
    size = (
        len(json.dumps(req.messages).encode())
        + len(json.dumps(req.response_schema.model_json_schema()).encode())
        + 256
    )
    estimate = cost(dep, size, limit)
    if size + limit > min(dep.context_tokens, policy.request_tokens):
        raise RoutingError("token_cap")
    for cap in (policy.request_micros, policy.task_micros, policy.session_micros):
        if cap is not None and (estimate is None or estimate > cap):
            raise RoutingError("unpriced" if estimate is None else "spending_cap")
    usage = {}
    start = time.monotonic()
    timeout = min(policy.request_timeout_seconds, policy.total_timeout_seconds)
    async with asyncio.timeout(timeout):
        result = await provider.generate(
            call, req, dep, key, timeout, limit, usage, False
        )
    if result.kind != "complete":
        raise RoutingError("unexpected_decision")
    return dict(
        deployment=name,
        status="ok",
        latency_ms=round((time.monotonic() - start) * 1000),
        cost_micros=cost(dep, usage["input_tokens"], usage["output_tokens"])
        if usage
        else None,
        **usage,
    )


def failure(exc):
    """Only emit fixed categories. Provider messages can include prompts or credentials."""
    reason = exc.code if isinstance(exc, RoutingError) else classify(exc)
    result = {"status": "failed", "reason": reason}
    status = getattr(exc, "status_code", None) or getattr(
        getattr(exc, "response", None), "status_code", None
    )
    if isinstance(status, int) and 100 <= status <= 599:
        result["http_status"] = status
    message = str(exc).lower()
    for label, patterns in {
        "billing": ("credits", "billing", "spending limit", "insufficient balance"),
        "model_access": (
            "does not have access",
            "model not found",
            "model is not available",
        ),
        "temperature": ("temperature",),
        "reasoning_effort": ("reasoning_effort",),
        "response_format": ("response_format", "json_schema", "json schema"),
        "token_limit": ("max_tokens", "max_completion_tokens"),
    }.items():
        if any(word in message for word in patterns):
            result["detail"] = label
            break
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--list", action="store_true", help="Check configuration offline")
    mode.add_argument(
        "--live",
        metavar="DEPLOYMENT",
        help="Send one potentially billable synthetic request",
    )
    args = parser.parse_args()
    try:
        config = Registry().models
        if args.list:
            for name, d in config.deployments.items():
                ready = (
                    d.enabled
                    and d.model
                    and d.credential()
                    and (d.structured_output or d.json_mode)
                )
                print(name, "configured" if ready else "unavailable")
            return 0
        print(json.dumps(asyncio.run(check(config, args.live))))
        return 0
    except Exception as exc:
        print(json.dumps(failure(exc)))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
