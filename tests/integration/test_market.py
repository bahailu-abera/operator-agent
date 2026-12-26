"""Captured inputs and synthetic normalized facts. No inferred remote output schemas."""

import json
from datetime import timedelta

import pytest
from cryptography.fernet import Fernet
from jsonschema import ValidationError
from sqlalchemy import select

from devpilot.business.consent import eligible, key
from devpilot.communication.operator_contract import Delivery
from devpilot.communication.world_client import AmbiguousOutcome
from devpilot.control.action_gateway import Gateway
from devpilot.control.approvals import poll_pending
from devpilot.domain.actions import ActionProposal as A
from devpilot.domain.tasks import Task
from devpilot.integrations import ExternalDecision, ExternalRequest
from devpilot.integrations.market import Market, percentage
from devpilot.integrations.market_events import Mail, Snapshot, opted_out
from devpilot.integrations.market_wire import (
    READS,
    WRITES,
    Unverified,
    arguments,
    captured,
    write,
)
from devpilot.integrations.probe import redact
from devpilot.persistence.checkpoints import checkpoints
from devpilot.persistence.models import (
    actions,
    events,
    history,
    prospects,
    sessions,
    tasks,
)
from devpilot.persistence.repositories import get, update
from devpilot.runtime.executor import Executor
from devpilot.runtime.model_provider import FakeModel
from devpilot.runtime.scheduler import heartbeat
from devpilot.runtime.session import Operator
from devpilot.settings import ROOT, database_url


def samples(kind):
    return [
        Delivery(event_id=r["id"], **{k: v for k, v in r.items() if k != "id"})
        for r in json.loads(
            (ROOT / "references/simhours/market-events.json").read_text()
        )
        if r["kind"] == kind
    ]


def snapshot(version="first", price=500000):
    product = samples("owner.changed")[0].payload["product_id"]
    return Snapshot.model_validate(
        {
            "business": {
                "owner": {
                    "revision": version,
                    "goal": "calls",
                    "approved_templates": {
                        "price": "Price {amount}",
                        "intro": "Hello {name}",
                    },
                    "approved_discounts_cents": [50000],
                    "approved_prices_cents": [price],
                },
                "catalog": {
                    "revision": version,
                    "products": {
                        product: {
                            "name": "Fixture",
                            "prices_cents": [price],
                            "evidence": {"fit": "reviewed-source"},
                        }
                    },
                },
            },
            "evidence": ["owner-page"],
            "owner": "owner-fixture",
            "approval_channel": "private-fixture",
            "min_price_cents": 300000,
            "min_free_company_size": 12,
            "sync_opt_out_stage": True,
            "quote_approval_basis": "concession",
            "quote_reference": "written_discount",
            "currency_symbol": "$",
            "direct_text_channels": ["direct"],
            "contacts": {
                m.payload["from_person"]: {
                    "lead_id": m.payload["lead_id"],
                    "name": "Example",
                    "company": "Fixture",
                    "source": "directory",
                    "eligible": True,
                    "need": "tests",
                    "fit": product,
                    "claim": "fit",
                    "authority": "buyer",
                    "budget_path": "budget",
                    "channel_id": "direct",
                    "destination": m.payload["from_person"],
                    "attendees": "verified attendees",
                    "requested_slot": "slot",
                }
                for m in samples("mail.received")
            },
        }
    )


@pytest.fixture
async def market(db, start, registry):
    keyring = Fernet(Fernet.generate_key())
    bindings = Market(db)
    op = Operator(db, keyring, bindings, registry.root)
    assert (await op.start(start))["accepted"]
    async with db.begin() as c:
        await update(c, sessions, start.run_id, tools=captured())
    g = Gateway(db, registry)
    g.bindings = bindings
    g.cipher = keyring
    calls = []

    async def invoke(run, cipher, tool, args):
        calls.append((tool, args))
        return "uninterpreted"

    bindings.invoke = invoke
    return op, g, calls


async def install(db, g, start, s):
    async with db.begin() as c:
        await g.bindings.install(c, await get(c, sessions, start.run_id), s)
        return await get(c, sessions, start.run_id)


async def test_capture_before_review(db, start, market):
    op, g, calls = market
    for m in samples("mail.received"):
        assert await op.deliver(m) == await op.deliver(m)
    await g.bindings.bootstrap(g.cipher)
    await heartbeat(db, g.bindings.events)
    assert [t for t, _ in calls] == [
        "view",
        "policy_list",
        "crm_list_leads",
        "world_channel_list",
    ]
    async with db.begin() as c:
        run = await get(c, sessions, start.run_id)
        assert run.body["market_state"] == "awaiting_review"
        assert not run.business["catalog"]["products"]
        assert set(await c.scalars(select(events.c.status))) == {"queued"}
        assert not await c.scalar(select(tasks.c.id))
        for m in samples("mail.received"):
            if opted_out(Mail.model_validate(m.payload)):
                assert not await eligible(c, start.run_id, m.payload["from_person"])
    assert "sensitive" not in str(
        redact(
            {
                "authorization": "sensitive",
                "content": "Bearer sensitive",
                "value": "sensitive",
            },
            "sensitive",
        )
    )


async def test_captured_mail_optout_and_tick(db, start, market):
    op, g, calls = market
    s = snapshot()
    run = await install(db, g, start, s)
    for m in samples("mail.received") + samples("tick"):
        await op.deliver(m)
        await op.deliver(m)
    await heartbeat(db, g.bindings.events)
    await heartbeat(db, g.bindings.events)
    async with db.begin() as c:
        assert set(await c.scalars(select(events.c.status))) == {"handled"}
        conversations = set(
            await c.scalars(
                select(tasks.c.body["subject"].astext).where(
                    tasks.c.body["agent"].astext == "conversation"
                )
            )
        )
        assert len(conversations) == 2
        assert await c.scalar(
            select(tasks.c.id).where(tasks.c.body["agent"].astext == "lead")
        )
        for m in samples("mail.received"):
            person = m.payload["from_person"]
            assert await eligible(c, run.id, person) == (person in conversations)
            assert await c.scalar(
                select(history.c.id).where(
                    history.c.subject == person,
                    history.c.body["facts"]["message"].astext == m.payload["body"],
                )
            )
    g.bindings.decoders.update({t: lambda args, raw: "verified" for t in WRITES})
    await g.sync_market()
    await db.dispose()
    await g.sync_market()
    await g.sync_market()
    assert [t for t, _ in calls] == ["crm_record_opt_out", "crm_upsert_lead"]
    person = calls[0][1]["person_id"]
    assert (
        person not in conversations
        and calls[1][1]["lead_id"] == s.contacts[person].lead_id
    )
    assert calls[1][1]["stage"] == "opted_out"


async def test_owner_hold_and_sync(db, start, market):
    op, g, calls = market
    run = await install(db, g, start, snapshot())
    change = samples("owner.changed")[0]
    person = next(iter(snapshot().contacts))
    async with db.begin() as c:
        p = await get(c, prospects, key(run.id, person))
        await update(c, prospects, p.id, body=p.body | {"commitment": "old", "amount": 100})
    await op.deliver(change)
    async with db.connect() as c:
        p = await get(c, prospects, key(run.id, person))
        assert not {"commitment", "amount"}.intersection(p.body)
    t = Task(run_id=run.id, subject=person, agent="outreach", objective="Review")
    async with db.begin() as c:
        decision, _ = await g.inspect(c, t, "old", A(kind="send", recipient=person))
        assert decision.tier == "NEVER"
    with pytest.raises(Unverified):
        await install(db, g, start, snapshot())
    price = change.payload["new_pilot_price_cents"]
    s = snapshot("second", price)
    await install(db, g, start, s)
    g.bindings.decoders["crm_apply_owner_policy"] = lambda args, raw: "confirmed"
    await g.sync_market()
    assert calls[0][1]["min_price_cents"] == s.min_price_cents != price
    assert calls[0][1]["min_free_company_size"] == s.min_free_company_size
    async with db.connect() as c:
        run = await get(c, sessions, run.id)
        assert run.body["market_state"] == "ready"
        assert run.business["owner"]["approved_prices_cents"] == [price]


async def test_uninterpreted_and_duplicate_writes(db, start, market):
    _, g, calls = market
    run = await install(db, g, start, snapshot())
    tool = "crm_record_opt_out"
    values = {"person_id": next(iter(snapshot().contacts)), "reason": "stop"}
    with pytest.raises(Unverified):
        await write(g.bindings, run, g.cipher, tool, values, "once")
    assert not calls
    g.bindings.decoders[tool] = lambda args, raw: None
    with pytest.raises(AmbiguousOutcome):
        await write(g.bindings, run, g.cipher, tool, values, "once")
    await db.dispose()
    g.bindings.decoders[tool] = lambda args, raw: "receipt"
    for _ in range(2):
        assert await write(g.bindings, run, g.cipher, tool, values, "once") == "receipt"
    assert len(calls) == 2 and calls[0] == calls[1]
    with pytest.raises(Unverified):
        await write(
            g.bindings, run, g.cipher, tool, values | {"reason": "changed"}, "once"
        )
    assert set(captured()) == READS | WRITES | {"ask_person"}
    with pytest.raises(ValidationError):
        arguments(run, tool, {"lead_id": "wrong", "reason": "stop"}, "once")
    with pytest.raises(PermissionError):
        arguments(
            run,
            "world_channel_send",
            {"channel_id": "public", "boost_cents": 1},
            "once",
        )
    with pytest.raises(Unverified):
        percentage(A(kind="quote", price_cents=333, discount_cents=1))


async def test_reviewed_bootstrap(db, market, start):
    _op, g, calls = market
    s = snapshot()
    m = g.bindings
    m.decoders.update(
        {
            "view": lambda args, raw: [s.owner],
            "policy_list": lambda args, raw: ["page"],
            "crm_list_leads": lambda args, raw: [
                p.lead_id for p in s.contacts.values()
            ],
        }
    )

    def review(results):
        assert {p["lead_id"] for p, _ in results["crm_get_lead"]} == {
            p.lead_id for p in s.contacts.values()
        }
        assert results["ask_person"][0][0]["persona_id"] == s.owner
        return s

    m.review = review
    await m.bootstrap(g.cipher)
    async with db.connect() as c:
        run = await get(c, sessions, start.run_id)
        assert (
            run.body["market_state"] == "ready"
            and run.business == s.business.model_dump()
        )
    assert all(name not in WRITES for name, _ in calls)


async def test_approved_discount_and_booking(db, market, start):
    from devpilot.domain.approvals import ApprovalDecision

    _op, g, calls = market
    s = snapshot()
    person = next(iter(s.contacts))
    contact = s.contacts[person]
    s.contacts[person] = contact.model_copy(
        update={
            "qualification_source": "q",
            "contact_source": "c",
            "interest_source": "i",
        }
    )
    run = await install(db, g, start, s)
    until = start.virtual_now + timedelta(days=1)
    decoders = {
        "teamchat_request_approval": lambda args, raw: ExternalRequest(
            reference="owner-ref", expires_at=until
        ),
        "teamchat_get_approval": lambda args, raw: ExternalDecision(
            reference=args["approval_id"],
            digest=rid,
            decision=ApprovalDecision(request_id=rid, status="approved"),
        ),
        "crm_request_discount": lambda args, raw: "written-discount",
        "crm_create_quote": lambda args, raw: "verified-quote",
        "world_channel_send": lambda args, raw: "verified-message",
        "calendar_list_slots": lambda args, raw: [contact.requested_slot],
        "calendar_book_call": lambda args, raw: "confirmed-booking",
    }
    market_adapter = Market(
        db, decoders=decoders, text_payload=lambda channel, text: {"fixture": text}
    )
    market_adapter.invoke = g.bindings.invoke
    g.bindings = market_adapter
    task = Task(run_id=run.id, subject=person, agent="conversation", objective="Reply")
    fields = {
        "recipient": person,
        "product": contact.fit,
        "revision": s.business.revision,
    }
    quote = A(
        kind="quote",
        **fields,
        price_cents=500000,
        discount_cents=50000,
        template="price",
    )
    model = FakeModel(quote, A(kind="book", **fields))
    async with checkpoints(database_url()) as saver:
        result = await Executor(g, model, saver).run(task)
        rid = result["request_id"]
        assert (
            calls[0][1]["channel"] == s.approval_channel
            and calls[0][1]["amount"] == quote.discount_cents
        )
    await db.dispose()
    await poll_pending(g)
    async with checkpoints(database_url()) as saver:
        assert await Executor(g, model, saver).work()
    assert [t for t, _ in calls] == list(decoders)
    sent = dict(calls)
    assert sent["teamchat_get_approval"] == {"approval_id": "owner-ref"}
    assert sent["crm_request_discount"]["discount_pct"] == 10
    assert sent["crm_create_quote"]["approval_id"] == "written-discount"
    assert sent["world_channel_send"]["to"] == contact.destination
    assert sent["world_channel_send"]["evidence_refs"] == ["reviewed-source"]
    assert sent["calendar_book_call"]["lead_id"] == contact.lead_id
    async with db.connect() as c:
        assert (await get(c, prospects, key(run.id, person))).status == "call_scheduled"
        for name, args in calls:
            if name in WRITES:
                row = await get(c, actions, args["idempotency_key"])
                assert (
                    row.status == "market_confirmed" and row.body["arguments"] == args
                )


async def test_confirmed_order_and_monitor(db, start, market):
    from devpilot.integrations.factory import DeliveryIntent, DeliveryReceipt
    from devpilot.integrations.market_events import Pilot

    _op, g, calls = market
    s = snapshot()
    person = next(iter(s.contacts))
    contact = s.contacts[person]
    pilot = Pilot(
        client_name="fixture",
        start_week="week-two",
        requirements=["signed work"],
        signed_amount=500000,
        signed_scope="signature",
    )
    s.contacts[person] = contact.model_copy(
        update={
            "pilot": pilot,
            "qualification_source": "q",
            "contact_source": "c",
            "interest_source": "i",
        }
    )
    run = await install(db, g, start, s)
    m = g.bindings
    m.decoders.update(
        {
            "crm_submit_delivery_order": lambda a, r: DeliveryReceipt(
                order=a["order_id"], evidence="submission"
            ),
            "crm_get_delivery_order": lambda a, r: DeliveryReceipt(
                order=a["order_id"], evidence="artifact", delivered=True
            ),
        }
    )
    proposal = A(
        kind="order",
        recipient=person,
        product=contact.fit,
        price_cents=pilot.signed_amount,
        revision=s.business.revision,
        signed_scope=pilot.signed_scope,
    )
    with pytest.raises(Unverified):
        await m.commercial(run, g.cipher, proposal, "attempt", None)
    receipt = await m.commercial(run, g.cipher, proposal, "attempt", "approved-ref")
    assert not receipt.delivered and calls[0][1]["start_week"] == pilot.start_week
    assert (
        await m.commercial(run, g.cipher, proposal, "retry", "approved-ref") == receipt
    )
    assert len(calls) == 1
    status = await m.call(
        run,
        g.cipher,
        "monitor",
        DeliveryIntent(
            proposal=proposal, order=receipt.order, requirements=pilot.requirements
        ),
        "monitor",
    )
    assert status.delivered and status.evidence == "artifact"
    assert calls[-1][1] == {"order_id": receipt.order}


async def test_ambiguous_channel_requires_positive_lookup(db, start, market):
    _, g, calls = market
    run = await install(db, g, start, snapshot())
    tool = "world_channel_send"
    args = {
        "channel_id": "direct",
        "to": "verified-target",
        "format": "text",
        "payload": {"fixture": "text"},
        "campaign_id": "campaign",
        "evidence_refs": ["evidence"],
    }
    g.bindings.decoders[tool] = lambda a, r: None
    for _ in range(2):
        with pytest.raises(AmbiguousOutcome):
            await write(g.bindings, run, g.cipher, tool, args, "intro")
    assert len(calls) == 1
    g.bindings.lookups[tool] = lambda sent, raw: "verified-lookup"
    assert (
        await write(g.bindings, run, g.cipher, tool, args, "intro") == "verified-lookup"
    )
    assert [name for name, _ in calls] == [tool, "world_channel_metrics"]


async def test_verified_colleague_never_reactivates_person(db, start, market):
    op, g, calls = market
    s = snapshot()
    opt = next(
        m for m in samples("mail.received") if opted_out(Mail.model_validate(m.payload))
    )
    person = opt.payload["from_person"]
    colleague = person + "-colleague"
    s.contacts[colleague] = s.contacts[person].model_copy(
        update={"destination": "other"}
    )
    inbound = opt.model_copy(
        update={
            "event_id": opt.event_id + "-other",
            "payload": opt.payload
            | {
                "from_person": colleague,
                "subject": "Meeting",
                "body": "May I book a call?",
            },
        }
    )
    s = s.model_copy(update={"independent_inbound_events": [inbound.event_id]})
    run = await install(db, g, start, s)
    for message in (opt, inbound):
        await op.deliver(message)
    await heartbeat(db, g.bindings.events)
    async with db.begin() as c:
        assert not await eligible(c, run.id, person)
        assert await eligible(c, run.id, colleague)
    g.bindings.decoders.update({tool: lambda a, r: "confirmed" for tool in WRITES})
    for _ in range(3):
        await g.sync_market()
    assert dict(calls)["crm_record_inbound_contact"]["person_id"] == colleague
    assert dict(calls)["crm_record_opt_out"]["person_id"] == person
