from typing import Protocol


class Prospects(Protocol):
    async def facts(self, run_id: str, recipient: str) -> dict[str, str]: ...


async def discover(c, run, subject, provider: Prospects):

    facts = await provider.facts(run.id, subject)
    await add_candidate(c, run, subject, facts)


async def add_candidate(c, run, subject, facts):
    from devpilot.persistence.models import prospects
    from devpilot.persistence.repositories import get

    from .consent import key
    from .pipeline import transition

    if await get(c, prospects, key(run.id, subject)):
        return
    source = facts["source"]
    await transition(
        c,
        run,
        subject,
        "discovered",
        source,
        **{
            k: facts[k]
            for k in ("company", "name", "need", "authority", "budget_path", "fit")
            if k in facts
        },
    )
