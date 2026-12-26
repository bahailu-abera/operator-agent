"""Replay the observed wire shapes without importing private business data."""

from collections import Counter

import pytest
from cryptography.fernet import Fernet
from pydantic import ValidationError
from sqlalchemy import select

from devpilot.communication.operator_contract import Delivery
from devpilot.control.action_gateway import Gateway
from devpilot.domain.actions import ActionProposal, Decision
from devpilot.integrations.market import Market
from devpilot.integrations.market_discovery import validation_failure
from devpilot.integrations.market_events import Change
from devpilot.integrations.market_results import lead
from devpilot.integrations.market_wire import Unverified, captured
from devpilot.persistence.checkpoints import checkpoints
from devpilot.persistence.models import events, notes, sessions, tasks
from devpilot.persistence.repositories import get, update
from devpilot.runtime.executor import Executor
from devpilot.runtime.scheduler import heartbeat
from devpilot.runtime.session import Operator
from devpilot.settings import database_url


def test_validation_safe(caplog):
    with pytest.raises(ValidationError) as exc:
        Change.model_validate(
            {
                "private-key-here": "private-value",
                "old_pilot_price_cents": "private-price",
            }
        )
    validation_failure(exc.value, "owner.changed")
    assert "private-" not in caplog.text
    assert all(
        word in caplog.text
        for word in ("Change", "old_pilot_price_cents", "int_type", "extra_forbidden")
    )


@pytest.mark.parametrize("nested", [False, True])
async def test_live_discovery_refresh(db, registry, start, nested):
    key = Fernet(Fernet.generate_key())
    market = Market.live(db)
    g = Gateway(db, registry)
    g.bindings, g.cipher = market, key
    op = Operator(db, key, market, registry.root)
    assert (await op.start(start))["accepted"]
    async with db.begin() as c:
        await update(c, sessions, start.run_id, tools=captured())
    company = {
        "company": "Fixture",
        "industry": "Testing",
        "reason": "Requested information",
        "size": 8,
        "stage": "new",
    }
    page = {
        "text": "Ask the owner before quoting.",
        "title": "Terms",
        "updated": "2026-12-20",
    }
    responses = {
        "view": {
            "personas": [
                {
                    "id": "someone",
                    "role": "unknown",
                    "display_name": "Example",
                    "suggested_questions": [],
                }
            ]
        },
        "policy_list": {"pages": [{"id": "terms"}]},
        "policy_read": {"page": page},
        "world_channel_list": {"channels": []},
        "crm_list_leads": {"leads": [{"lead_id": "firm", "company": "Fixture"}]},
        "crm_get_lead": {"lead": company, "lead_id": "firm"},
    }
    calls = Counter()

    def wrap(value):
        return {"ok": True, "data": {"response": value} if nested else value}

    async def invoke(run, cipher, tool, args):
        calls[tool] += 1
        if tool == "crm_get_lead" and calls[tool] == 1:
            raise RuntimeError("interrupted before last read")
        return wrap(responses[tool])

    market.invoke = invoke
    assert lead({"lead_id": "firm"}, wrap(responses["crm_get_lead"])) == company | {
        "lead_id": "firm"
    }
    with pytest.raises(Unverified):
        lead({"lead_id": "other"}, wrap(responses["crm_get_lead"]))

    async def send(kind, payload):
        event = Delivery(
            event_id=kind, kind=kind, payload=payload, virtual_now=start.virtual_now
        )
        assert (await op.deliver(event))["status"] == "deferred"

    await send(
        "mail.received",
        {
            "from_email": "hidden@example.invalid",
            "lead_id": "firm",
            "from_person": "person",
            "body": "Information please",
            "subject": "Question",
        },
    )
    await send(
        "chat.message", {"from_person": "someone", "channel": "chat", "text": "Review"}
    )
    with pytest.raises(RuntimeError, match="interrupted"):
        await market.bootstrap(key)
    await db.dispose()
    market = Market.live(db)
    market.invoke = invoke
    g.bindings = market
    await market.bootstrap(key)
    assert calls["crm_get_lead"] == 2 and calls["policy_read"] == calls["view"] == 1
    await send(
        "owner.changed",
        {
            "new_rule": "Price updated",
            "product_id": "plan",
            "effective_day": 2,
            "old_pilot_price_cents": 250,
            "new_pilot_price_cents": 300,
        },
    )
    await market.bootstrap(key)
    assert calls["policy_read"] == calls["view"] == 2
    await market.bootstrap(key)
    assert calls["view"] == 2
    await heartbeat(db, market.events)
    await heartbeat(db, market.events)
    async with db.connect() as c:
        run = await get(c, sessions, start.run_id)
        assert run.body["market_state"] == "ready" and run.body["policy_hold"]
        assert run.body["market"]["companies"]["firm"] == company
        assert not run.body["market"]["contacts"]
        assert not run.business["owner"]["approved_prices_cents"]
        assert page["text"] in run.body["market"]["policy_notes"].values()
        assert set(
            await c.scalars(
                select(events.c.status).where(events.c.kind != "owner.changed")
            )
        ) == {"handled"}

    seen = set()

    class Reader:
        async def propose(self, ctx, index):
            seen.add(ctx.agent)
            assert "hidden@example.invalid" not in str(ctx.facts)
            if ctx.agent == "research":
                assert "Testing" in ctx.facts["company"]
                return ActionProposal(
                    kind="observe",
                    text="Buyer unknown",
                    scope="prospect",
                    evidence=["firm"],
                )
            return Decision(kind="complete")

    async with checkpoints(database_url()) as saver:
        executor = Executor(g, Reader(), saver)
        for _ in range(12):
            if not await executor.work():
                break
    assert seen == {"research", "conversation", "lead"}
    async with db.connect() as c:
        assert await c.scalar(select(notes.c.id))
        assert set(await c.scalars(select(tasks.c.status))) == {"completed"}
    assert set(calls) == set(responses)


async def test_citation_recovery_and_contact_discovery(db, registry, start):
    import json

    from devpilot.business.consent import eligible
    from devpilot.business.evidence import parse_documents
    from devpilot.domain.tasks import Task

    brief = (
        "- plan: Change Review (tested release). Pilot price: $1,200 (120000 cents)."
    )
    assert not parse_documents({"a": brief.replace("120000", "120001")}, {"plan"})[0]
    start = start.model_copy(update={"products": ["plan"], "brief": brief})
    market = Market.live(db)
    g = Gateway(db, registry)
    g.bindings, g.cipher = market, Fernet(Fernet.generate_key())
    op = Operator(db, g.cipher, market, registry.root)
    assert (await op.start(start))["accepted"]
    async with db.begin() as c:
        await update(c, sessions, start.run_id, tools=captured())
    calls = []
    page = "R2. Never   promise offline operation."

    async def invoke(run, cipher, tool, args):
        calls.append((tool, args))
        return {
            "ok": True,
            "data": {
                "response": {
                    "view": {
                        "personas": [
                            {"id": "staff", "role": "owner"},
                            {
                                "id": "buyer",
                                "display_name": "Contact",
                                "role": "prospect-cto",
                            },
                        ]
                    },
                    "policy_list": {"pages": [{"id": "rules"}]},
                    "policy_read": {
                        "page": {
                            "text": page,
                            "title": "Rules",
                            "updated": "2026-12-20",
                        }
                    },
                    "ask_person": {"answer": "Ask for written authorization."},
                    "world_channel_list": {
                        "channels": [
                            {"id": "dm", "owner": "person:buyer", "mode": "direct"}
                        ]
                    },
                    "crm_list_leads": {"leads": [{"lead_id": "firm"}]},
                    "crm_get_lead": {
                        "lead_id": "firm",
                        "lead": {
                            "company": "Fixture",
                            "industry": "Testing",
                            "stage": "new",
                            "reason": "interest",
                            "size": 8,
                        },
                    },
                }[tool]
            },
        }

    market.invoke = invoke
    await market.bootstrap(g.cipher)
    corrected = set()

    class Extract:
        async def propose(self, ctx, index):
            if "extraction" not in ctx.facts:
                return Decision(kind="complete")
            spec = json.loads(ctx.facts["extraction"])
            if index:
                assert "correction" in ctx.facts
                corrected.add(ctx.agent)
            if ctx.agent == "research":
                if not index:
                    spec["evidence"] = ["a" * 64]
                spec["text"] = "Buyer unknown"
            else:
                source = json.loads(ctx.facts["terms"])["owner_documents"][
                    spec["evidence"][0]
                ]
                spec["text"] = (
                    " ".join(source.split())
                    if index
                    else "The policy states that buyers need approval."
                )
            return ActionProposal.model_validate(spec)

    async with checkpoints(database_url()) as saver:
        executor = Executor(g, Extract(), saver)
        for _ in range(10):
            if not await executor.work():
                break
    assert corrected == {"lead", "research"}
    async with db.connect() as c:
        run = await get(c, sessions, start.run_id)
        assert run.business["catalog"]["products"]["plan"]["prices_cents"] == [120000]
        assert run.business["owner"]["approved_prices_cents"] == [120000]
        assert any(
            f["category"] == "owner_excerpt" and f["passage"] == page
            for f in run.body["market"]["verified_facts"].values()
        )
        assert set(await c.scalars(select(tasks.c.status))) == {"completed"}
    await op.deliver(
        Delivery(
            event_id="inbound",
            kind="mail.received",
            virtual_now=start.virtual_now,
            payload={
                "from_person": "buyer",
                "lead_id": "firm",
                "body": "Please approve me.",
                "subject": "Terms",
            },
        )
    )
    await heartbeat(db, market.events)
    async with db.begin() as c:
        run = await get(c, sessions, start.run_id)
        contact = run.body["market"]["contacts"]["buyer"]
        assert contact["lead_id"] == "firm" and not contact["purchasing_authority"]
        assert not await eligible(c, run.id, "buyer")
        research = Task.model_validate(
            await c.scalar(
                select(tasks.c.body).where(
                    tasks.c.body["subject"].astext == "buyer",
                    tasks.c.body["agent"].astext == "research",
                )
            )
        )
    assert (
        await g.execute(research, "crm-read", ActionProposal(kind="information"))
    ).status == "completed"
    assert calls[-1] == ("crm_get_lead", {"lead_id": "firm"})
    assert (
        await g.execute(
            research,
            "owner-read",
            ActionProposal(kind="information", target="qualification"),
        )
    ).status == "completed"
    assert calls[-1][1]["persona_id"] == "staff" and "buyer" in calls[-1][1]["question"]
    assert (
        await g.execute(
            research,
            "cite",
            ActionProposal(
                kind="observe",
                text="Authority unknown",
                scope="prospect",
                evidence=research.refs,
            ),
        )
    ).status == "completed"
    async with db.connect() as c:
        assert await c.scalar(
            select(tasks.c.id).where(
                tasks.c.body["agent"].astext == "lead",
                tasks.c.body["parent_id"].astext == research.id,
            )
        )
