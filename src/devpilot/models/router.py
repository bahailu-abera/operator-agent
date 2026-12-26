import asyncio
import json
import random
import time
from collections import Counter

from sqlalchemy import select

from devpilot.observability.console import emit, failure
from devpilot.persistence.models import audit, model_results
from devpilot.persistence.repositories import get

from . import budget, provider
from .contracts import ModelResult
from .exceptions import (
    BudgetExceeded,
    ContextExceeded,
    Refusal,
    Retryable,
    RoutingError,
)
from .health import Health
from .retry import backoff, classify, retry_after


class Router:
    def __init__(
        self,
        config,
        call=provider.completion,
        clock=time.monotonic,
        sleep=asyncio.sleep,
        uniform=random.uniform,
    ):
        self.config = config
        self.groups = {}
        self.preferences = {}
        self.policy = config.router
        self.call, self.clock, self.sleep, self.uniform = call, clock, sleep, uniform
        self.health = Health(self.policy.cooldown)

    async def route(self, db, r, fixture=None):
        p = self.policy
        end = self.clock() + p.total_timeout_seconds
        async with db.connect() as c:
            cached = await get(c, model_results, r.request_id)
            attempts = (
                await c.scalars(
                    select(audit.c.body)
                    .where(
                        audit.c.run_id == r.run_id,
                        audit.c.kind == "model",
                        audit.c.body["request_id"].astext == r.request_id,
                    )
                    .order_by(audit.c.created_at)
                )
            ).all()
        if any(
            a["group"] != r.model_group or a["task"] != r.task_id or a["step"] != r.step
            for a in attempts
        ):
            raise RoutingError("inference_identity_changed")
        if cached:
            if cached.run_id != r.run_id:
                raise RoutingError("inference_identity_changed")
            return ModelResult.model_validate(cached.body)
        deployments = self.config.deployments
        names = list(
            dict.fromkeys(
                [
                    *self.preferences.get(r.agent_id, ()),
                    *self.config.groups[r.model_group].deployments,
                ]
            )
        )
        size = len(json.dumps(r.messages, ensure_ascii=False).encode()) + 256
        if not fixture:
            size += len(json.dumps(r.response_schema.model_json_schema()).encode())
        tries = Counter(a["deployment"] for a in attempts)
        if len(attempts) >= p.max_total_attempts:
            raise RoutingError("attempt_limit")
        for prior in attempts:
            if prior.get("failure") == "refusal":
                raise Refusal("refusal")
            if prior.get("failure") in ("overrun", "invalid_request"):
                raise RoutingError(prior["failure"])
        retry_at = {}
        corrections = {
            a["deployment"] for a in attempts if a.get("failure") == "invalid_output"
        }
        feedback = {}
        last = attempts[-1].get("failure") if attempts else None
        last_name = attempts[-1]["deployment"] if attempts else None
        for prior in attempts:
            if prior.get("failure") in (
                "auth",
                "missing",
                "incompatible",
                "quota",
                "permission",
            ):
                tries[prior["deployment"]] = p.max_attempts_per_model
        temporary = False
        larger_than = 0
        for attempt in range(1 + len(attempts), p.max_total_attempts + 1):
            if self.clock() >= end:
                raise Retryable("deadline")
            selected = None
            denied = None
            # Immediately try another eligible model during a transient backoff.
            for name in sorted(
                names, key=lambda n: max(0, retry_at.get(n, 0) - self.clock())
            ):
                dep = deployments[name]
                key = dep.credential()
                if (
                    not dep.enabled
                    or not dep.model
                    or not (key or fixture)
                    or not (dep.structured_output or dep.json_mode)
                ):
                    continue
                if (
                    tries[name] >= p.max_attempts_per_model
                    or dep.context_tokens <= larger_than
                ):
                    continue
                limit = min(
                    r.max_output_tokens,
                    dep.max_output_tokens,
                    dep.context_tokens - size,
                )
                if limit <= 0:
                    last = "context"
                    continue
                wait = retry_at.get(name, 0) - self.clock()
                if wait > 0:
                    if self.clock() + wait >= end:
                        raise Retryable("deadline")
                    emit(
                        "model.retry_wait",
                        run_id=r.run_id,
                        task_id=r.task_id,
                        agent_id=r.agent_id,
                        deployment=name,
                        delay_seconds=wait,
                    )
                    await self.sleep(wait)
                if not await self.health.acquire(name, self.clock()):
                    if not self.health.states[name].disabled:
                        temporary = True
                    continue
                try:
                    selected = await budget.reserve(
                        db,
                        r,
                        p,
                        name,
                        dep,
                        size,
                        limit,
                        attempt,
                        last if last_name != name else None,
                    )
                except BudgetExceeded as exc:
                    denied = exc
                    if exc.code == "tokens":
                        raise
                finally:
                    if selected is None:
                        await self.health.finish([name], "cancel", self.clock())
                if selected:
                    break
            if not selected:
                if denied:
                    raise denied
                if last == "context":
                    raise ContextExceeded("context")
                if temporary:
                    raise Retryable(last or "cooldown")
                raise RoutingError(last or "no_eligible_deployment")
            identity, limit = selected
            tries[name] += 1
            start = self.clock()
            usage = {}
            error = None
            output = None
            after = 0
            try:
                timeout = min(p.request_timeout_seconds, end - start)
                if timeout <= 0:
                    raise TimeoutError
                async with asyncio.timeout(timeout):
                    if fixture:
                        output = await provider.fake_decision(*fixture)
                        usage = {
                            "input_tokens": size,
                            "output_tokens": len(output.model_dump_json().encode()),
                        }
                    else:
                        output = await provider.generate(
                            self.call,
                            r,
                            dep,
                            key,
                            timeout,
                            limit,
                            usage,
                            feedback.get(name, name in corrections),
                        )
            except asyncio.CancelledError:
                await self.health.finish([name], "cancel", self.clock())
                raise
            except Exception as exc:  # noqa: BLE001 - Classify provider errors before reconciling usage.
                error = classify(exc)
                if error == "invalid_output":
                    feedback[name] = getattr(
                        exc, "feedback", "Check JSON structure and required fields."
                    )
                failure(
                    "model.attempt_error",
                    exc,
                    run_id=r.run_id,
                    task_id=r.task_id,
                    agent_id=r.agent_id,
                    deployment=name,
                    attempt=attempt,
                    reason=error,
                )
                after = retry_after(exc)
            if not error and self.clock() > end:
                error = "timeout"
                output = None
            elapsed = round(1000 * (self.clock() - start))
            affected = [name]
            if error in ("auth", "shared_rate", "quota"):
                affected = [k for k, d in deployments.items() if d.credential() == key]
            await self.health.finish(affected, error, self.clock(), after)
            delay = 0
            if error in ("timeout", "network", "server", "rate", "shared_rate"):
                temporary = True
                if (
                    error not in ("rate", "shared_rate")
                    and tries[name] < p.max_attempts_per_model
                    and not after
                    and attempt < p.max_total_attempts
                    and self.health.states[name].until <= self.clock()
                ):
                    delay = backoff(p.retry, tries[name] - 1, self.uniform)
                    retry_at[name] = self.clock() + delay
            elif error == "context":
                larger_than = dep.context_tokens
            elif error == "invalid_output":
                if name in corrections:
                    tries[name] = p.max_attempts_per_model
                corrections.add(name)
            result = await budget.reconcile(
                db, identity, dep, usage, output, error, elapsed, delay
            )
            if result:
                return result
            if error == "refusal":
                raise Refusal(error)
            if error == "invalid_request":
                raise RoutingError(error)
            last, last_name = error, name
        if last == "context":
            raise ContextExceeded(last)
        raise (Retryable if temporary else RoutingError)(last or "attempt_limit")
