from devpilot.domain import now, uid
from devpilot.persistence.models import audit


async def record(c, run_id, kind, **body):
    await c.execute(
        audit.insert().values(
            id=uid(), run_id=run_id, kind=kind, body=body, created_at=now()
        )
    )

    # Console output is an allowlisted projection, never the full audit body.
    from .console import emit

    if kind.startswith(
        (
            "task.",
            "graph.",
            "approval.",
            "external.",
            "action.",
            "request.",
            "event.",
            "session.",
            "adapter.",
        )
    ) or kind in {"policy", "consent", "context"}:
        if kind == "event.shape":
            return
        fields = {
            k: body[k]
            for k in ("event_id", "operation", "status", "error", "wait_ms", "eligible")
            if k in body
        }
        for key in ("agent", "action", "task", "approval"):
            if key in body:
                fields[key + "_id"] = body[key]
        if kind == "policy":
            fields.update(
                tier=body["decision"]["tier"], reason=body["decision"]["reason"]
            )
        if kind == "action.result":
            fields.update(
                action_id=body["result"]["id"], status=body["result"]["status"]
            )
        emit("agent.selected" if kind == "context" else kind, run_id=run_id, **fields)
