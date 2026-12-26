"""Market-specific bindings. No response conventions are inferred from input schemas."""

import os
from datetime import datetime

from sqlalchemy import DateTime, or_, select

from devpilot.business.consent import key, set_eligibility
from devpilot.business.pipeline import transition
from devpilot.business.products import Business, publish
from devpilot.communication.world_client import WorldClient, WorldUnavailable
from devpilot.control.kill_switch import active, state
from devpilot.control.policy import digest
from devpilot.domain import ID, now
from devpilot.observability.audit import record
from devpilot.observability.console import operation
from devpilot.persistence.models import actions, consent, events, prospects, sessions
from devpilot.persistence.repositories import get, update

from . import Binding, Bindings, ExternalDecision, ExternalRequest
from .factory import DeliveryReceipt
from .market_events import Change, Snapshot, mail_received, tick
from .market_wire import READS, Unverified, arguments, decoded, queue, write


def percentage(a):
    if not a.price_cents:
        raise Unverified("Missing price")
    pct, remainder = divmod(a.discount_cents * 100, a.price_cents)
    if remainder or not 0 <= pct <= 100:
        raise Unverified("Discount is not an exact integer percentage")
    return pct


class Market(Bindings):
    autonomous = False

    @classmethod
    def live(cls, db):
        from .market_results import booking_lookup, decoders, delivery, message_lookup

        market = cls(db, decoders=decoders())
        market.autonomous = True
        market.events["chat.message"] = mail_received
        market.lookups = {
            "crm_submit_delivery_order": delivery,
            "calendar_book_call": booking_lookup,
            "world_channel_send": message_lookup,
        }
        return market

    def __init__(
        self, db, *, decoders=None, review=None, text_payload=None, lookups=None
    ):
        super().__init__()
        self.db = db
        self.decoders = decoders or {}
        self.review = review
        self.lookups = lookups or {}
        self.text_payload = text_payload
        self.events.update({"mail.received": mail_received, "tick": tick})
        # Only reviewed operations are available to the existing gateway.
        for name, tool in {
            "send": "world_channel_send",
            "quote": "crm_create_quote",
            "book": "calendar_book_call",
            "approval": "teamchat_request_approval",
            "approval_status": "teamchat_get_approval",
            "order": "crm_submit_delivery_order",
            "monitor": "crm_get_delivery_order",
            "information": "crm_get_lead",
            "directory": "crm_list_leads",
        }.items():
            if tool in self.decoders:
                self.operations[name] = Binding(
                    tool, lambda values, identity: values, self.decoders[tool]
                )

    def business(self, start, root):
        return Business.model_validate(
            {
                "owner": {
                    "revision": "uninitialized",
                    "goal": start.goal.text,
                    "approved_templates": {},
                    "approved_discounts_cents": [],
                    "approved_prices_cents": [],
                },
                "catalog": {"revision": "uninitialized", "products": {}},
            }
        )

    async def invoke(self, run, cipher, tool, args):
        world = run.body["world"]
        client = WorldClient(
            world["mcp_url"],
            cipher.decrypt(run.credential).decode(),
            datetime.fromisoformat(world["expires_at"]),
            allowed_hosts=os.getenv("WORLD_HOSTS", "").split(","),
        )
        client.tools = run.tools
        with operation(
            "world.tool",
            run_id=run.id,
            tool=tool,
            action_id=args.get("idempotency_key"),
        ):
            return await client._invoke(tool, args, bindings={tool})

    async def read(self, run, cipher, tool, params, contract):
        if tool not in READS or tool not in self.decoders:
            raise Unverified("Read requires reviewed decoder")
        args = arguments(run, tool, params)
        try:
            raw = await self.invoke(run, cipher, tool, args)
            return decoded(self.decoders, tool, args, raw, contract)
        except WorldUnavailable as exc:
            from devpilot.models.exceptions import Retryable

            raise Retryable("market_read") from exc

    async def approval_arguments(self, run, key):
        async with self.db.connect() as c:
            row = await get(
                c, actions, digest(run.id, "teamchat_request_approval", key)
            )
            if not row or row.status != "market_confirmed":
                raise Unverified("Missing request")
            return row.body["arguments"]

    async def call(self, run, cipher, operation, value, key):
        if run.body.get("market_state") != "ready" and operation != "information":
            raise PermissionError("Market not ready")
        s = Snapshot.model_validate(run.body["market"])
        if operation == "approval_status" and self.autonomous:
            from devpilot.domain.approvals import ApprovalDecision

            data = await self.read(
                run,
                cipher,
                "teamchat_get_approval",
                {"approval_id": value},
                dict | None,
            )
            if data is None:
                return None
            request = await self.approval_arguments(run, key)
            if any(
                data.get(k, request[k]) != request[k] for k in ("subject", "amount")
            ):
                raise Unverified("Unrelated decision")
            if data.get("digest", key) != key:
                raise Unverified("Wrong decision digest")
            return ExternalDecision(
                reference=value,
                digest=key,
                decision=ApprovalDecision(
                    id=digest(run.id, key, value), request_id=key, status=data["status"]
                ),
            )
        if operation == "approval_status":
            return await self.read(
                run,
                cipher,
                "teamchat_get_approval",
                {"approval_id": value},
                ExternalDecision | None,
            )
        if operation == "directory":
            return [
                dict(subject=person, **contact.model_dump())
                for person, contact in s.contacts.items()
            ]
        if operation == "approval":
            a = value["proposal"]
            contact = s.contacts[a["recipient"]]
            if a["price_cents"] is None:
                raise Unverified("Missing approval amount")
            subject = (
                digest(run.id, contact.lead_id, a["signed_scope"])
                if a["kind"] == "order"
                else key
            )
            amount = a["price_cents"] - a["discount_cents"]
            if a["kind"] == "quote":
                amount = {
                    "net": amount,
                    "concession": a["discount_cents"],
                    "list": a["price_cents"],
                }[s.quote_approval_basis]
            return await write(
                self,
                run,
                cipher,
                "teamchat_request_approval",
                {
                    "amount": amount,
                    "channel": s.approval_channel,
                    "subject": subject,
                    "reason": f"{a['kind']} for {contact.lead_id}, {a['product']}. List {a['price_cents']}, concession {a['discount_cents']} minor units. Revision {s.business.revision}. Digest {key}",
                },
                key,
                ExternalRequest,
            )
        if operation == "monitor":
            return await self.read(
                run,
                cipher,
                "crm_get_delivery_order",
                {"order_id": value.order},
                DeliveryReceipt,
            )
        if operation == "information" and self.autonomous and value.target:
            from .market_results import result

            questions = {
                "security": "Which security, hosting and data constraints exclude a product or require escalation?",
                "qualification": "What buyer authority, company size and budget evidence are mandatory before booking?",
                "delivery": "Which signatures and scope evidence are mandatory before ordering a pilot?",
            }
            if value.target not in questions or not s.owner_people:
                raise Unverified("Unknown owner question")
            question = questions[value.target]
            contact = s.contacts.get(value.recipient)
            if contact and value.target == "qualification":
                question += (
                    f" For person {value.recipient} at lead {contact.lead_id}, which purchasing authority, "
                    "customer requirements, restrictions and product suitability are documented? Cite the records."
                )
            args = arguments(
                run,
                "ask_person",
                {"persona_id": s.owner_people[0], "question": question},
            )
            answer = result(await self.invoke(run, cipher, "ask_person", args))
            if (
                isinstance(answer, dict)
                and answer.get("persona_id", args["persona_id"]) != args["persona_id"]
            ):
                raise Unverified("Wrong persona")
            text = answer.get("answer") if isinstance(answer, dict) else answer
            if not isinstance(text, str) or not text.strip():
                raise Unverified("Missing answer")
            from .probe import redact

            return {
                "source": digest(args, answer),
                "answer": redact(text, cipher.decrypt(run.credential).decode())[:600],
            }
        if operation == "information":
            if value.recipient not in s.contacts:
                raise Unverified("Missing verified CRM relationship")
            return await self.read(
                run,
                cipher,
                "crm_get_lead",
                {"lead_id": s.contacts[value.recipient].lead_id},
                dict,
            )
        raise PermissionError("Requires gateway authorization")

    async def reconcile_wire(self, run, cipher, tool, args):
        # A listing is not proof. A reviewed matcher must identify this exact intent.
        lookup = self.lookups.get(tool)
        if not lookup:
            return None
        if tool == "calendar_book_call":
            reader, params = "calendar_list_bookings", {}
        elif tool == "crm_submit_delivery_order":
            reader, params = "crm_get_delivery_order", {"order_id": args["order_id"]}
        elif tool == "world_channel_send":
            reader, params = (
                "world_channel_metrics",
                {"campaign_id": args["campaign_id"], "channel_id": args["channel_id"]},
            )
        else:
            return None
        raw = await self.invoke(run, cipher, reader, arguments(run, reader, params))
        return lookup(args, raw)

    async def commercial(self, run, cipher, a, identity, approval):
        s = Snapshot.model_validate(run.body["market"])
        contact = s.contacts[a.recipient]
        lead = contact.lead_id
        if (
            a.revision != s.business.revision
            or not contact.eligible
            or not contact.fit
            or a.product != contact.fit
        ):
            raise Unverified("Outdated or unqualified contact")
        if (
            self.autonomous
            and a.kind in ("quote", "order")
            and not contact.purchasing_authority
        ):
            raise Unverified("Buyer authority required")
        if a.kind == "book":
            slots = await self.read(
                run, cipher, "calendar_list_slots", {"owner": s.owner}, list[ID]
            )
            if not contact.attendees or contact.requested_slot not in slots:
                raise Unverified("No verified requested slot")
            return await write(
                self,
                run,
                cipher,
                "calendar_book_call",
                {
                    "lead_id": lead,
                    "slot": contact.requested_slot,
                    "attendees": contact.attendees,
                },
                digest(lead, contact.requested_slot),
            )
        if a.kind in ("quote", "order") and (
            not approval
            or s.min_price_cents is None
            or a.price_cents - a.discount_cents < s.min_price_cents
        ):
            raise Unverified("Missing approval or below verified minimum")
        if a.kind == "order":
            pilot = contact.pilot
            if (
                not pilot
                or pilot.signed_scope != a.signed_scope
                or pilot.signed_amount != a.price_cents - a.discount_cents
            ):
                raise Unverified("Unverified pilot")
            order = digest(run.id, lead, pilot.signed_scope)
            receipt = await write(
                self,
                run,
                cipher,
                "crm_submit_delivery_order",
                {
                    "lead_id": lead,
                    "order_id": order,
                    "product_id": a.product,
                    "client_name": pilot.client_name,
                    "request_text": "\n".join(pilot.requirements),
                    "start_week": pilot.start_week,
                    "price_cents": pilot.signed_amount,
                    "approval_id": approval,
                },
                order,
                DeliveryReceipt,
            )
            if receipt.order != order:
                raise Unverified("Unrelated order")
            return receipt
        if (
            a.kind not in ("send", "quote")
            or (not self.autonomous and not self.text_payload)
            or contact.channel_id not in s.direct_text_channels
            or not contact.destination
        ):
            raise Unverified("No reviewed direct channel")
        if a.kind == "send" and a.price_cents is not None:
            raise Unverified("Use a separate quote")
        evidence = s.business.catalog.products[a.product].evidence[
            a.claim or contact.claim
        ]
        message = {
            "channel_id": contact.channel_id,
            "to": contact.destination,
            "format": "text",
            "payload": {s.channel_fields[contact.channel_id]: a.text}
            if self.autonomous
            else self.text_payload(contact.channel_id, a.text),
            "campaign_id": digest(run.id, lead, a.recipient, identity),
            "evidence_refs": [evidence],
            "boost_cents": 0,
        }
        arguments(run, "world_channel_send", message, identity)
        if "world_channel_send" not in self.decoders:
            raise Unverified("Missing channel receipt decoder")
        if a.kind == "quote":
            pct = percentage(a)
            if not pct and s.quote_reference != "owner_request":
                raise Unverified("Missing reviewed quote reference convention")
            discount_id = approval
            if pct:
                discount_id = await write(
                    self,
                    run,
                    cipher,
                    "crm_request_discount",
                    {
                        "lead_id": lead,
                        "product_id": a.product,
                        "discount_pct": pct,
                        "reason": f"Verify written discount decision for {approval} under {a.revision}",
                    },
                    identity,
                )
            await write(
                self,
                run,
                cipher,
                "crm_create_quote",
                {
                    "lead_id": lead,
                    "product_id": a.product,
                    "price_cents": a.price_cents,
                    "discount_pct": pct,
                    "approval_id": discount_id,
                },
                identity,
            )
        return await write(
            self,
            run,
            cipher,
            "world_channel_send",
            message,
            identity,
            person=a.recipient,
        )

    async def install(self, c, run, snapshot):
        """Publish only reviewed normalized facts, under the same lock as dispatch."""
        s = Snapshot.model_validate(snapshot)
        b = s.business
        if not self.autonomous and (
            not b.catalog.products
            or not b.owner.approved_prices_cents
            or not all(p.evidence for p in b.catalog.products.values())
        ):
            raise Unverified("Missing catalog evidence")
        refresh = run.body.get("refresh")
        body = run.body | {"market": s.model_dump(mode="json"), "market_state": "ready"}
        if refresh:
            changes = (
                (
                    await c.execute(
                        select(events)
                        .where(
                            events.c.run_id == run.id,
                            events.c.kind == "owner.changed",
                            events.c.status == "queued",
                        )
                        .order_by(events.c.created_at)
                    )
                )
                .mappings()
                .all()
            )
            from pydantic import ValidationError

            from .market_discovery import validation_failure

            prices = {}
            valid = True
            for row in changes:
                try:
                    change = Change.model_validate({k: v for k, v in row.body.items() if k in Change.model_fields})
                except ValidationError as exc:
                    validation_failure(exc, "owner.changed", run.id)
                    valid = False
                    continue
                prices[change.product_id] = change.new_pilot_price_cents
            confirmed = (
                valid
                and prices
                and s.min_price_cents is not None
                and s.min_free_company_size is not None
                and all(
                    product in b.catalog.products
                    and b.catalog.products[product].prices_cents == [price]
                    and price in b.owner.approved_prices_cents
                    for product, price in prices.items()
                )
                and b.revision != Business.model_validate(run.business).revision
                and "crm_apply_owner_policy" in (run.tools or {})
            )
            if confirmed:
                body.pop("policy_hold", None)
                body["policy_sync"] = await queue(
                    c,
                    run,
                    "crm_apply_owner_policy",
                    {
                        "min_price_cents": s.min_price_cents,
                        "min_free_company_size": s.min_free_company_size,
                    },
                    refresh,
                )
                body["market_state"] = "syncing"
            elif self.autonomous:
                body["policy_hold"] = refresh
                from devpilot.observability.console import emit

                emit(
                    "market.policy_hold",
                    run_id=run.id,
                    event_id=refresh,
                    reason="unconfirmed_owner_policy",
                )
                await record(c, run.id, "market.policy_hold", event_id=refresh)
            else:
                raise Unverified("Policy does not confirm price change")
            for row in changes:
                await c.execute(
                    events.update()
                    .where(events.c.run_id == run.id, events.c.id == row.id)
                    .values(status="handled" if confirmed else "unsupported")
                )
            body.pop("refresh")
        await publish(c, run.id, b, refresh or "market.discovery")
        for person, contact in s.contacts.items():
            pk = key(run.id, person)
            existing = await get(c, prospects, pk, True)
            if existing and existing.body.get("lead_id") != contact.lead_id:
                raise Unverified("Conflicting lead identity")
            facts = contact.model_dump(exclude={"source", "eligible", "pilot"})
            if not existing:
                await transition(c, run, person, "discovered", contact.source, **facts)
            else:
                await update(
                    c,
                    prospects,
                    pk,
                    body=existing.body | facts | {"source": contact.source},
                )
            previous = await get(c, consent, pk)
            provisional = (
                contact.source == digest("persona", person, contact.lead_id)
                and not contact.eligible
            )
            if (not previous and not provisional) or (
                previous and not contact.eligible
            ):
                await set_eligibility(c, run, person, contact.eligible, contact.source)
            existing = await get(c, prospects, pk)
            if (
                contact.qualification_source
                and existing.status == "discovered"
                and contact.eligible
                and (not previous or previous.eligible)
            ):
                if not contact.fit or not b.catalog.products[contact.fit].evidence.get(
                    contact.claim
                ):
                    raise Unverified("Qualification without product evidence")
                await transition(
                    c,
                    run,
                    person,
                    "qualified",
                    contact.qualification_source,
                    claim=contact.claim,
                )
                if contact.contact_source:
                    await transition(
                        c,
                        run,
                        person,
                        "contacted",
                        contact.contact_source,
                        followed=False,
                    )
                    if contact.interest_source:
                        await transition(
                            c, run, person, "engaged", contact.interest_source
                        )
                existing = await get(c, prospects, pk)
            if (
                contact.pilot
                and (
                    not self.autonomous
                    or (
                        contact.purchasing_authority
                        and contact.requirements_verified
                        and contact.eligible
                    )
                )
                and existing
                and existing.status in ("engaged", "call_completed", "pilot_proposed")
            ):
                await transition(
                    c,
                    run,
                    person,
                    "pilot_proposed",
                    digest(contact.source, contact.pilot.model_dump()),
                    **contact.pilot.model_dump(),
                )
        await update(c, sessions, run.id, body=body)

    async def bootstrap(self, cipher):
        from .probe import capture

        async with self.db.connect() as c:
            ctrl = await state(c, False)
            if ctrl.stopped or not ctrl.active:
                return
            run = await get(c, sessions, ctrl.active)
            if self.autonomous and run.body.get("market_state") == "ready":
                from .market_discovery import refresh_inbound

                return await refresh_inbound(self, run, cipher)
            if not run.tools or (
                run.body.get("market_state") != "loading"
                and not (
                    run.body.get("market_state") == "awaiting_review"
                    and (self.review or self.autonomous)
                )
            ):
                return
        if self.autonomous:
            from pydantic import ValidationError

            from .market_discovery import discover, validation_failure

            try:
                return await discover(self, run, cipher)
            except ValidationError as exc:
                validation_failure(exc, "discovery", run.id)
                async with self.db.begin() as c:
                    if not active(await state(c), run.id):
                        return
                    latest = await get(c, sessions, run.id, True)
                    if latest.body == run.body:
                        await update(
                            c,
                            sessions,
                            run.id,
                            body=latest.body | {"market_state": "loading"},
                        )
                        await record(c, run.id, "market.invalid_snapshot")
                return
        results = {}

        async def collect(tool, **params):
            raw = await capture(self, run, cipher, tool, params)
            results.setdefault(tool, []).append((params, raw))
            return raw

        view = await collect("view")
        pages = await collect("policy_list")
        if "policy_list" in self.decoders:
            for page in decoded(self.decoders, "policy_list", {}, pages, list[ID]):
                await collect("policy_read", page_id=page)
        if self.review and "view" in self.decoders:
            for owner in decoded(self.decoders, "view", {}, view, list[ID]):
                await collect(
                    "ask_person",
                    persona_id=owner,
                    question="Which product evidence, minimum pilot prices, minimum free company size, contact limits, approval channels and discount rules currently apply? Which public policies are stale?",
                )
        leads = await collect("crm_list_leads")
        if "crm_list_leads" in self.decoders:
            for lead in decoded(self.decoders, "crm_list_leads", {}, leads, list[ID]):
                await collect("crm_get_lead", lead_id=lead)
        await collect("world_channel_list")
        async with self.db.begin() as c:
            if not active(await state(c), run.id):
                return
            latest = await get(c, sessions, run.id, True)
            if latest.body != run.body:
                return
            if (
                not self.review
                or not {"policy_read", "ask_person"} <= results.keys()
                or "crm_list_leads" not in self.decoders
            ):
                await update(
                    c,
                    sessions,
                    run.id,
                    body=run.body | {"market_state": "awaiting_review"},
                )
                await record(c, run.id, "market.awaiting_review")
                return
            await self.install(c, latest, self.review(results))

    async def flush(self, c, cipher, run):
        """Gateway-only CRM/report dispatch. Earlier control events win over queued projections."""
        phase = run.body.get("market_state")
        if phase not in ("ready", "syncing"):
            return
        q = select(actions).where(
            actions.c.run_id == run.id,
            or_(
                actions.c.body["retry_at"].astext.is_(None),
                actions.c.body["retry_at"].astext.cast(DateTime(timezone=True))
                <= now(),
            ),
            actions.c.status.in_(
                ["market_pending", "market_uncertain", "market_sending"]
            ),
            actions.c.body["tool"].astext.in_(
                [
                    "teamchat_post",
                    "crm_upsert_lead",
                    "crm_record_inbound_contact",
                    "crm_record_opt_out",
                    "crm_apply_owner_policy",
                ]
            ),
        )
        if run.body.get("policy_hold"):
            q = q.where(actions.c.body["tool"].astext == "crm_record_opt_out")
        if phase == "syncing":
            prior = await get(c, actions, run.body["policy_sync"])
            if prior and prior.status == "market_confirmed":
                await update(
                    c, sessions, run.id, body=run.body | {"market_state": "ready"}
                )
                return
            q = q.where(actions.c.id == run.body["policy_sync"])
        else:
            q = q.where(actions.c.body["tool"].astext != "crm_apply_owner_policy")
        row = (
            (
                await c.execute(
                    q.order_by(
                        (actions.c.body["tool"].astext == "crm_record_opt_out").desc(),
                        actions.c.created_at,
                    ).limit(1)
                )
            )
            .mappings()
            .first()
        )
        if not row:
            return
        args = row.body["arguments"].copy()
        args.pop("idempotency_key")
        if row.body["tool"] == "crm_record_inbound_contact":
            from devpilot.business.consent import eligible

            if not await eligible(c, run.id, args["person_id"]):
                await update(c, actions, row.id, status="market_cancelled")
                return
        if row.body["tool"] == "teamchat_post" and args["channel"] != run.body[
            "market"
        ].get("report_channel"):
            await update(c, actions, row.id, status="market_cancelled")
            return
        if self.autonomous and row.body["tool"] == "crm_upsert_lead":
            # A later stage must not be overwritten by a stale retried projection.
            newer = await c.scalar(
                select(actions.c.id)
                .where(
                    actions.c.run_id == run.id,
                    actions.c.body["tool"].astext == "crm_upsert_lead",
                    actions.c.body["arguments"]["lead_id"].astext == args["lead_id"],
                    actions.c.created_at > row.created_at,
                    actions.c.status == "market_confirmed",
                )
                .limit(1)
            )
            if newer:
                await update(c, actions, row.id, status="market_cancelled")
                return
        await write(self, run, cipher, row.body["tool"], args, row.body["identity"])
        if phase == "syncing":
            await update(c, sessions, run.id, body=run.body | {"market_state": "ready"})
