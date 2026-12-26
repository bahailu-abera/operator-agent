from devpilot.persistence.models import consent
from devpilot.persistence.repositories import get


def key(run_id, recipient):
    return f"{len(run_id)}:{run_id}{recipient}"


async def eligible(c, run_id, recipient):
    row = await get(c, consent, key(run_id, recipient), True)
    return bool(row and row.run_id == run_id and row.eligible)


async def set_eligibility(c, run, subject, eligible, source):
    from sqlalchemy.dialects.postgresql import insert

    from devpilot.observability.audit import record

    if not source:
        raise ValueError("Missing consent source")
    await c.execute(
        insert(consent)
        .values(id=key(run.id, subject), run_id=run.id, eligible=eligible)
        .on_conflict_do_update(index_elements=["id"], set_={"eligible": eligible})
    )
    if not eligible:
        from devpilot.control.policy import digest
        from devpilot.persistence.models import jobs, tasks

        follow = digest(run.id, subject, "follow-up")
        for table, states in (
            (jobs, ["scheduled", "released"]),
            (tasks, ["queued", "deferred", "waiting"]),
        ):
            await c.execute(
                table.update()
                .where(
                    table.c.run_id == run.id,
                    table.c.id == follow,
                    table.c.status.in_(states),
                )
                .values(status="cancelled")
            )
    await record(
        c,
        run.id,
        "consent",
        subject=subject,
        eligible=eligible,
        source=source,
        virtual_now=run.virtual_now.isoformat(),
    )
