"""Only trusted source adapters and the gateway project business facts."""

from sqlalchemy import func, select

from devpilot.control.policy import digest
from devpilot.persistence.models import audit, history, prospects
from devpilot.persistence.repositories import get, update

from .consent import key

NEXT = {
    None: {"discovered"},
    "discovered": {"qualified", "disqualified"},
    "qualified": {"contacted", "disqualified"},
    "contacted": {"engaged", "disqualified"},
    "engaged": {"call_scheduled", "pilot_proposed", "disqualified"},
    "call_scheduled": {"call_completed", "engaged"},
    "call_completed": {"pilot_proposed"},
    "pilot_proposed": {"pilot_approved"},
    "pilot_approved": {"delivery_in_progress"},
    "delivery_in_progress": {"delivered", "delivery_failed", "delivery_uncertain"},
    "delivery_uncertain": {"delivered", "delivery_failed", "delivery_in_progress"},
    "delivery_failed": {"delivery_in_progress"},
}


async def transition(c, run, subject, stage, source, **facts):
    if not source:
        raise ValueError("Missing evidence")
    pk = key(run.id, subject)
    row = await get(c, prospects, pk, True)
    identity = digest(run.id, subject, stage, source)
    if await get(c, history, identity):
        return
    previous = row.status if row else None
    if stage not in NEXT.get(previous, set()) and not (
        stage == previous and stage is not None
    ):
        raise ValueError("Invalid pipeline transition")
    if stage == "qualified" and not all(
        row.body.get(k) for k in ("need", "authority", "budget_path", "fit", "source")
    ):
        raise ValueError("Incomplete qualification")
    if (
        stage == "call_scheduled"
        and previous != "call_scheduled"
        and not facts.get("booking")
    ):
        raise ValueError("Missing calendar confirmation")
    if "booking" in facts and stage != "call_scheduled":
        raise ValueError("Booking requires calendar event")
    if (
        stage == "pilot_proposed"
        and previous != stage
        and (not facts.get("requirements") or not facts.get("signed_scope"))
    ):
        raise ValueError("Missing pilot requirements")
    if stage == "delivery_in_progress" and previous != stage and not facts.get("order"):
        raise ValueError("Missing order receipt")
    if stage in ("delivery_failed", "delivery_uncertain") and not facts.get("outcome"):
        raise ValueError("Missing delivery evidence")
    if stage == "delivered" and previous != stage and not facts.get("outcome"):
        raise ValueError("Missing delivery outcome")
    if previous == "call_scheduled" and stage == "engaged":
        facts["booking"] = None
    values = {
        "run_id": run.id,
        "subject": subject,
        "status": stage,
        "created_at": run.virtual_now,
    }
    await c.execute(
        history.insert().values(
            **values, id=identity, body={"source": source, "facts": facts}
        )
    )
    if row:
        await update(c, prospects, pk, status=stage, body=row.body | facts)
    else:
        await c.execute(
            prospects.insert().values(**values, id=pk, body=facts | {"source": source})
        )


async def metrics(c, run):
    counts = dict(
        (
            await c.execute(
                select(prospects.c.status, func.count())
                .where(prospects.c.run_id == run.id)
                .group_by(prospects.c.status)
            )
        ).all()
    )
    actual = await c.scalar(
        select(func.count(func.distinct(prospects.c.body["booking"].astext))).where(
            prospects.c.run_id == run.id
        )
    )
    predicted = await c.scalar(
        select(audit.c.body["forecast"].as_integer())
        .where(
            audit.c.run_id == run.id,
            audit.c.kind == "owner.notice",
            audit.c.body["forecast"].astext.is_not(None),
        )
        .order_by(audit.c.created_at.desc())
        .limit(1)
    )
    goal = run.body["goal"]
    target = goal["measure"]
    measure = target.get("metric", "") if isinstance(target, dict) else ""
    if isinstance(target, dict):
        target = target.get("target")
    metric = str(measure or goal["text"]).lower()
    measured = (
        actual
        if "call" in metric
        else counts.get(metric, 0)
        if metric in NEXT or metric == "delivered"
        else None
    )
    return {
        "goal": goal,
        "stages": counts,
        "confirmed_calls": actual,
        "measured": measured,
        "remaining": max(0, target - measured)
        if isinstance(target, int) and measured is not None
        else None,
        "forecast": predicted,
        "error": actual - predicted if predicted is not None else None,
    }
