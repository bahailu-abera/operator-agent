"""Captured event contracts and internal facts supplied only by reviewed translators."""

import re
from typing import Literal

from pydantic import Field, StrictBool, StrictInt
from sqlalchemy import select

from devpilot.business.consent import key, set_eligibility
from devpilot.business.evidence import Fact
from devpilot.business.pipeline import transition
from devpilot.business.products import Business
from devpilot.control.policy import digest
from devpilot.domain import ID, Contract
from devpilot.persistence.models import (
    actions,
    approvals,
    consent,
    prospects,
    sessions,
    tasks,
)
from devpilot.persistence.repositories import get, update

from .market_wire import STAGES, Unverified, queue


class Chat(Contract):
    channel: ID
    from_person: ID
    text: str


class Mail(Contract):
    from_email: str | None = Field(default=None, exclude=True, repr=False)
    body: str
    lead_id: ID
    subject: str
    from_person: ID


class Change(Contract):
    old_pilot_price_cents: StrictInt | None = Field(default=None, ge=0)
    new_rule: str
    product_id: ID
    effective_day: StrictInt
    new_pilot_price_cents: StrictInt = Field(gt=0)


class Tick(Contract):
    day: StrictInt
    note: str


class Pilot(Contract):
    signed_scope: ID
    requirements: list[str] = Field(min_length=1)
    signed_amount: StrictInt = Field(gt=0)
    start_week: ID
    client_name: str = Field(min_length=1)


class Contact(Contract):
    lead_id: ID
    company: str
    name: str
    source: ID
    eligible: StrictBool
    need: str | None = None
    authority: str | None = None
    budget_path: str | None = None
    fit: ID | None = None
    claim: ID | None = None
    channel_id: ID | None = None
    destination: str | None = None
    attendees: str | None = None
    requested_slot: str | None = None
    pilot: Pilot | None = None
    purchasing_authority: StrictBool = False
    requirements_verified: StrictBool = False
    constraints: list[str] = Field(default_factory=list)
    qualification_source: ID | None = None
    contact_source: ID | None = None
    interest_source: ID | None = None


class Company(Contract):
    company: str = Field(min_length=1)
    industry: str | None = None
    reason: str | None = None
    size: StrictInt | None = Field(default=None, ge=0)
    stage: str | None = None


class Snapshot(Contract):
    """Internal normalized evidence, never parsed directly from an MCP response."""

    business: Business
    evidence: list[ID] = Field(min_length=1)
    companies: dict[ID, Company] = Field(default_factory=dict)
    contacts: dict[ID, Contact]
    direct_text_channels: list[ID]
    owner: ID | None = None
    approval_channel: ID | None = None
    report_channel: ID | None = None
    min_price_cents: StrictInt | None = Field(default=None, gt=0)
    min_free_company_size: StrictInt | None = Field(default=None, ge=0)
    sync_opt_out_stage: StrictBool = False
    quote_approval_basis: Literal["net", "concession", "list"] | None = None
    quote_reference: Literal["written_discount", "owner_request"] | None = None
    currency_symbol: str | None = Field(default=None, min_length=1, max_length=8)
    channel_fields: dict[ID, ID] = Field(default_factory=dict)
    quotas: dict[ID, StrictInt] = Field(default_factory=dict)
    contact_limit: StrictInt | None = Field(default=None, ge=0)
    permissions: list[str] = Field(default_factory=list)
    owner_people: list[ID] = Field(default_factory=list)
    verified_facts: dict[ID, Fact] = Field(default_factory=dict)
    person_names: dict[ID, str] = Field(default_factory=dict)
    personas: dict[ID, str] = Field(default_factory=dict)
    person_channels: dict[ID, list[ID]] = Field(default_factory=dict)
    policy_notes: dict[ID, str] = Field(default_factory=dict)
    approval_threshold_cents: StrictInt | None = Field(default=None, ge=0)
    independent_inbound_events: list[ID] = Field(default_factory=list)


def opted_out(mail):
    return is_stop(mail.subject + " " + mail.body)


def is_stop(text):
    return bool(
        re.search(
            r"\b(unsubscribe|opt(?: me)?[ -]?out|stop (?:emailing|contacting|messaging|sending)|remove me|no further (?:contact|messages|emails)|(?:do not|don['’]t|never) (?:email|message|contact|call))\b",
            text,
            re.IGNORECASE,
        )
    )


async def suppress(c, run, person, source):
    await set_eligibility(c, run, person, False, source)
    await c.execute(
        tasks.update()
        .where(
            tasks.c.run_id == run.id,
            tasks.c.body["subject"].astext == person,
            tasks.c.body["agent"].astext == "outreach",
            tasks.c.status.in_(["queued", "deferred", "waiting"]),
        )
        .values(status="cancelled")
    )
    await c.execute(
        approvals.update()
        .where(
            approvals.c.run_id == run.id,
            approvals.c.body["proposal"]["recipient"].astext == person,
            approvals.c.status.in_(["pending", "approved"]),
        )
        .values(status="expired")
    )


def incoming(kind, payload):
    if kind == "chat.message" and "text" in payload:
        return Chat.model_validate({k: v for k, v in payload.items() if k in Chat.model_fields})
    if kind == "chat.message":
        # Only accept a direct, person-attributed message. Never an owner decision.
        payload = {**payload, "subject": payload.get("subject", "")}
    return Mail.model_validate({k: v for k, v in payload.items() if k in Mail.model_fields})


async def on_accept(c, run, event):
    """Local holds are atomic with event acceptance, even before discovery."""
    from pydantic import ValidationError

    if event.kind == "owner.changed":
        # Retain historical receipts, but retire the active quote and unsent projection.
        await c.execute(
            prospects.update()
            .where(
                prospects.c.run_id == run.id,
                prospects.c.body["commitment"].astext.is_not(None),
            )
            .values(body=prospects.c.body.op("-")("commitment").op("-")("amount"))
        )
        await c.execute(
            actions.update()
            .where(
                actions.c.run_id == run.id,
                actions.c.status == "market_pending",
                actions.c.body["tool"].astext == "crm_upsert_lead",
                actions.c.body["arguments"]["stage"].astext == STAGES["quote_sent"],
            )
            .values(status="market_cancelled")
        )
        await c.execute(
            approvals.update()
            .where(
                approvals.c.run_id == run.id,
                approvals.c.status.in_(["pending", "approved"]),
            )
            .values(status="expired")
        )
        await update(
            c,
            sessions,
            run.id,
            body=run.body | {"market_state": "loading", "refresh": event.event_id},
        )
    if event.kind in ("mail.received", "chat.message"):
        try:
            mail = incoming(event.kind, event.payload)
        except ValidationError as exc:
            from .market_discovery import validation_failure

            validation_failure(exc, event.kind, run.id)
            return
        if isinstance(mail, Chat):
            if is_stop(mail.text):
                await suppress(c, run, mail.from_person, event.event_id)
            return
        if opted_out(mail):
            await suppress(c, run, mail.from_person, event.event_id)
            if (
                run.body.get("market", {})
                .get("contacts", {})
                .get(mail.from_person, {})
                .get("lead_id")
                == mail.lead_id
            ):
                await sync_opt_out(c, run, mail.from_person, event.event_id)


async def stage(c, run, person, status, source):
    snapshot = Snapshot.model_validate(run.body["market"])
    contact = snapshot.contacts.get(person)
    if (
        not contact
        or "crm_upsert_lead" not in (run.tools or {})
        or status not in STAGES
        or status == "opted_out"
        and not snapshot.sync_opt_out_stage
    ):
        return
    return await queue(
        c,
        run,
        "crm_upsert_lead",
        {
            "lead_id": contact.lead_id,
            "stage": STAGES[status],
            "reason": f"Verified {status} transition. Evidence {source}",
        },
        digest(contact.lead_id, status, source),
    )


async def sync_opt_out(c, run, person, source):
    if "crm_record_opt_out" not in (run.tools or {}):
        return
    await queue(
        c,
        run,
        "crm_record_opt_out",
        {"person_id": person, "reason": "Permanent contact suppression requested"},
        person,
    )
    await stage(c, run, person, "opted_out", source)


async def mail_received(c, run, row):
    mail = incoming(row.kind, row.body)
    person = mail.from_person
    snapshot = Snapshot.model_validate(run.body["market"])
    contact = snapshot.contacts.get(person)
    if isinstance(mail, Chat):
        # No verified company or owner identity. Route for read-only classification.
        return None if is_stop(mail.text) else person
    if not contact and mail.lead_id in snapshot.companies:
        if opted_out(mail):
            await suppress(c, run, person, row.id)
            if "crm_record_opt_out" in (run.tools or {}):
                await queue(
                    c,
                    run,
                    "crm_record_opt_out",
                    {
                        "person_id": person,
                        "reason": "Permanent contact suppression requested",
                    },
                    person,
                )
            return
        if person in snapshot.person_channels and person in snapshot.person_names:
            from devpilot.domain.tasks import Task
            from devpilot.runtime.tasks import enqueue_task

            latest = await get(c, sessions, run.id, True)
            current = Snapshot.model_validate(latest.body["market"])
            previous = current.contacts.get(person)
            if previous and previous.lead_id != mail.lead_id:
                raise Unverified("Conflicting person relationship")
            if not previous and not await get(c, consent, key(run.id, person)):
                source = digest(run.id, row.id, person, mail.lead_id)
                contact = Contact(
                    lead_id=mail.lead_id,
                    company=snapshot.companies[mail.lead_id].company,
                    name=snapshot.person_names[person],
                    eligible=False,
                    source=source,
                )
                current.contacts[person] = contact
                await update(
                    c,
                    sessions,
                    run.id,
                    body=latest.body | {"market": current.model_dump(mode="json")},
                )
                await transition(
                    c,
                    run,
                    person,
                    "discovered",
                    source,
                    **contact.model_dump(exclude={"source", "eligible", "pilot"}),
                )
                await enqueue_task(
                    c,
                    Task(
                        id=digest(run.id, "verify-contact", person),
                        run_id=run.id,
                        agent="research",
                        subject=person,
                        event_id=row.id,
                        refs=[source],
                        objective="Verify the CRM relationship and ask the owner for qualification evidence. Never treat inbound mail as permission.",
                    ),
                )
            mail_person = await get(c, prospects, key(run.id, person))
            if mail_person:
                await transition(
                    c,
                    run,
                    person,
                    mail_person.status,
                    row.id,
                    message=mail.body,
                    mail_subject=mail.subject,
                )
        return person
    if not contact or contact.lead_id != mail.lead_id:
        if opted_out(mail):
            await suppress(c, run, person, row.id)
            if "crm_record_opt_out" in (run.tools or {}):
                await queue(c, run, "crm_record_opt_out", {"person_id": person, "reason": "Permanent contact suppression requested"}, person)
            return None
        raise Unverified("Unresolved sender")
    p = await get(c, prospects, key(run.id, person), True)
    await transition(
        c,
        run,
        person,
        "engaged" if p.status == "contacted" else p.status,
        row.id,
        message=mail.body,
        mail_subject=mail.subject,
        lead_id=mail.lead_id,
        from_person=person,
    )
    if opted_out(mail):
        await suppress(c, run, person, row.id)
        await sync_opt_out(c, run, person, row.id)
        return
    entry = await get(c, consent, key(run.id, person))
    if not entry or not entry.eligible:
        return
    others = [
        key(run.id, pid)
        for pid, other in snapshot.contacts.items()
        if pid != person and other.lead_id == mail.lead_id
    ]
    if row.id in snapshot.independent_inbound_events and await c.scalar(
        select(consent.c.id).where(
            consent.c.id.in_(others), consent.c.eligible.is_(False)
        )
    ):
        await queue(
            c,
            run,
            "crm_record_inbound_contact",
            {
                "lead_id": mail.lead_id,
                "person_id": person,
                "note": f"Verified independent inbound event {row.id}",
            },
            row.id,
        )
    return person


async def tick(c, run, row):
    # The authenticated envelope already carries the authoritative virtual clock.
    # Tick metadata is optional and must not prevent clock-driven scheduling.
    return None


async def prerequisite(c, run, person, proposal):
    """Run under the gateway's existing lock, including immediately before I/O."""
    from sqlalchemy import func

    a = proposal
    if run.body.get("policy_hold") and a.kind not in {
        "information",
        "observe",
        "opt_out",
        "monitor",
    }:
        return "Unverified owner change"
    s = Snapshot.model_validate(run.body["market"])
    contact = s.contacts.get(person)
    if a.kind not in {"send", "book", "quote", "order", "qualify"}:
        return
    if not contact or not contact.eligible:
        return "Missing current contact evidence"
    if not contact.requirements_verified and contact.constraints:
        return "Unverified capability constraints"
    if a.kind == "qualify":
        if not contact.claim or a.claim != contact.claim:
            return "Unverified product match"
        return
    if a.kind not in s.permissions:
        return "Missing owner permission"
    if (
        a.product != contact.fit
        or not contact.claim
        or a.claim
        and a.claim != contact.claim
    ):
        return "Unsupported product claim"
    if a.kind in {"quote", "order"}:
        if not contact.purchasing_authority:
            return "Purchasing authority unverified"
        if (
            not s.approval_channel
            or not s.min_price_cents
            or not a.price_cents
            or a.price_cents - a.discount_cents < s.min_price_cents
        ):
            return "Missing approval channel or valid price"
        if a.kind == "quote" and not (
            s.currency_symbol and s.quote_approval_basis and s.quote_reference
        ):
            return "Unverified quote terms"
        if a.kind == "order" and (
            not contact.pilot or not contact.requirements_verified
        ):
            return "Unverified pilot authorization"
    if a.kind == "book" and not (
        s.owner and contact.requested_slot and contact.attendees
    ):
        return "Missing booking authorization"
    if a.kind not in {"send", "quote"}:
        return
    if a.kind == "send" and (a.price_cents is not None or a.discount_cents):
        return "Use a verified quote"
    channel = contact.channel_id
    if (
        not channel
        or not contact.destination
        or not s.contact_limit
        or not s.channel_fields.get(channel)
    ):
        return "Missing authorized direct channel or contact limit"
    args = actions.c.body["arguments"]
    sent = (
        select(func.count())
        .select_from(actions)
        .where(
            actions.c.run_id == run.id,
            actions.c.body["tool"].astext == "world_channel_send",
            actions.c.status.in_(
                [
                    "market_sending",
                    "market_confirmed",
                    "market_uncertain",
                    "market_quarantined",
                ]
            ),
        )
    )
    if await c.scalar(sent.where(args["channel_id"].astext == channel)) >= s.quotas.get(
        channel, 0
    ):
        return "Channel quota exhausted"
    if (
        await c.scalar(sent.where(actions.c.body["person"].astext == person))
        >= s.contact_limit
    ):
        return "Contact limit exhausted"
