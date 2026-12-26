"""A pending audit row is also a durable reservation, even after a crash."""

from decimal import Decimal
from math import ceil

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from devpilot.control.kill_switch import active, state
from devpilot.domain import now, uid
from devpilot.observability.console import emit
from devpilot.persistence.models import audit, model_results, sessions, tasks
from devpilot.persistence.repositories import get, update

from .contracts import ModelResult
from .exceptions import BudgetExceeded, RoutingError


def cost(dep, inp, out):
    if dep.input_usd_per_million is None or dep.output_usd_per_million is None:
        return None
    return ceil(dep.input_usd_per_million * inp + dep.output_usd_per_million * out)


async def reserve(db, r, policy, name, dep, inp, limit, attempt, reason):
    async with db.begin() as c:
        if not active(await state(c), r.run_id):
            raise RoutingError("inactive")
        task = await get(c, tasks, r.task_id, True)
        if not task or task.run_id != r.run_id or task.body["agent"] != r.agent_id:
            raise RoutingError("task_mismatch")
        run = await get(c, sessions, r.run_id)
        from devpilot.domain.tasks import Task

        deadline = Task.model_validate(task.body).deadline
        if deadline and run.virtual_now > deadline:
            raise RoutingError("task_expired")
        if task.status in ("cancelled", "failed", "blocked", "completed"):
            raise RoutingError("inactive_task")
        day = run.virtual_now.date().isoformat()
        b = audit.c.body
        base = [audit.c.run_id == r.run_id, audit.c.kind == "model"]
        used = (
            await c.scalar(
                select(
                    func.sum(
                        b["input_tokens"].as_integer() + b["output_tokens"].as_integer()
                    )
                ).where(*base, b["request_id"].astext == r.request_id)
            )
            or 0
        )
        limit = min(
            limit,
            policy.request_tokens - used - inp,
            task.body["token_limit"] - task.tokens - inp,
        )
        if limit <= 0:
            raise BudgetExceeded("tokens")
        amount = cost(dep, inp, limit)
        for cap, criteria in [
            (policy.session_micros, []),
            (policy.request_micros, [b["request_id"].astext == r.request_id]),
            (policy.task_micros, [b["task"].astext == r.task_id]),
            (
                policy.agent_daily_micros.get(r.agent_id),
                [b["agent"].astext == r.agent_id, b["day"].astext == day],
            ),
        ]:
            if cap is None:
                continue
            if amount is None:
                raise BudgetExceeded("unpriced")
            spent, unknown = (
                await c.execute(
                    select(
                        func.sum(b["cost_micros"].as_integer()),
                        func.count().filter(b["cost_micros"].astext.is_(None)),
                    ).where(*base, *criteria)
                )
            ).one()
            if unknown or (spent or 0) + amount > cap:
                raise BudgetExceeded("spending")
        await update(c, tasks, r.task_id, tokens=task.tokens + inp + limit)
        identity = uid()
        body = {
            "request_id": r.request_id,
            "task": r.task_id,
            "agent": r.agent_id,
            "group": r.model_group,
            "step": r.step,
            "day": day,
            "deployment": name,
            "tier": dep.tier,
            "payer": "fake"
            if dep.model.startswith("fake/")
            else "tutor"
            if dep.api_key_env.startswith("LLM_PAID_")
            else "personal",
            "provider": dep.model.split("/")[0],
            "model": dep.model,
            "attempt": attempt,
            "fallback_reason": reason,
            "status": "reserved",
            "input_tokens": inp,
            "output_tokens": limit,
            "cost_micros": amount,
            "estimated": True,
        }
        await c.execute(
            audit.insert().values(
                id=identity, run_id=r.run_id, kind="model", body=body, created_at=now()
            )
        )
        emit(
            "model.selected",
            run_id=r.run_id,
            task_id=r.task_id,
            agent_id=r.agent_id,
            request_id=r.request_id,
            deployment=name,
            model=dep.model,
            attempt=attempt,
            fallback_reason=reason,
            payer=body["payer"],
        )
        return identity, limit


async def reconcile(db, identity, dep, usage, output, error, latency, delay):
    async with db.begin() as c:
        entry = await get(c, audit, identity, True)
        b = entry.body
        if b["status"] != "reserved":
            raise RoutingError("already_reconciled")
        reserved = b["input_tokens"] + b["output_tokens"]
        if usage:
            b.update(usage, estimated=False)
        inp, out = b["input_tokens"], b["output_tokens"]
        amount = cost(dep, inp, out)
        task = await get(c, tasks, b["task"], True)
        await update(c, tasks, task.id, tokens=task.tokens + inp + out - reserved)
        if inp + out > reserved:
            error = "overrun"
        b.update(
            status="failed" if error else "success",
            failure=error,
            latency_ms=latency,
            retry_delay=delay,
            validated=output is not None,
            cost_micros=amount,
        )
        await update(c, audit, identity, body=b)
        emit(
            "model." + b["status"],
            run_id=task.run_id,
            task_id=task.id,
            agent_id=b["agent"],
            request_id=b["request_id"],
            deployment=b["deployment"],
            attempt=b["attempt"],
            latency_ms=latency,
            input_tokens=inp,
            output_tokens=out,
            estimated=b["estimated"],
            cost_micros=amount,
            retry_delay=delay,
            failure=error,
        )
        if not error:
            result = ModelResult(
                request_id=b["request_id"],
                deployment_id=b["deployment"],
                provider=b["provider"],
                model=dep.model,
                output=output,
                input_tokens=inp,
                output_tokens=out,
                cost_usd=None if amount is None else Decimal(amount) / 1000000,
                latency_ms=latency,
                attempts=b["attempt"],
            )
            await c.execute(
                insert(model_results)
                .values(
                    id=result.request_id,
                    run_id=task.run_id,
                    body=result.model_dump(mode="json"),
                )
                .on_conflict_do_nothing()
            )
            return result
    if error == "overrun":
        raise BudgetExceeded("usage_overrun")


async def summary(c, run_id):
    rows = (
        await c.scalars(
            select(audit.c.body).where(
                audit.c.run_id == run_id,
                audit.c.kind == "model",
                audit.c.body["request_id"].astext.is_not(None),
            )
        )
    ).all()
    models = {}
    ids = {}
    by_agent, by_day = {}, {}
    by_deployment = {}
    payer_cost, payer_tokens = {}, {}
    for b in rows:
        payer = b.get("payer", "unknown")
        payer_tokens[payer] = (
            payer_tokens.get(payer, 0) + b["input_tokens"] + b["output_tokens"]
        )
        m = models.setdefault(
            b["model"], {"attempts": 0, "success": 0, "failed": 0, "reserved": 0}
        )
        m["attempts"] += 1
        ids.setdefault(b["model"], set()).add(b["request_id"])
        m["requests"] = len(ids[b["model"]])
        m[b["status"]] += 1
        for group, key in (
            (payer_cost, payer),
            (by_agent, b["agent"]),
            (by_day, b["day"]),
            (by_deployment, b["deployment"]),
        ):
            value = group.setdefault(key, 0)
            group[key] = (
                value + b["cost_micros"]
                if value is not None and b["cost_micros"] is not None
                else None
            )
    latencies = [b["latency_ms"] for b in rows if "latency_ms" in b]
    return {
        "models": models,
        "payer_micros": payer_cost,
        "payer_tokens": payer_tokens,
        "retries": sum(b["attempt"] > 1 and not b["fallback_reason"] for b in rows),
        "agent_micros": by_agent,
        "deployment_micros": by_deployment,
        "day_micros": by_day,
        "tokens": sum(b["input_tokens"] + b["output_tokens"] for b in rows),
        "fallbacks": sum(bool(b["fallback_reason"]) for b in rows),
        "average_latency_ms": sum(latencies) / len(latencies) if latencies else None,
    }
