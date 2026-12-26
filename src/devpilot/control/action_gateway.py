import asyncio

from jsonschema.exceptions import ValidationError as SchemaError
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from devpilot.business.consent import eligible
from devpilot.business.consent import key as subject_key
from devpilot.business.evidence import Fact, passage
from devpilot.business.pipeline import metrics, transition
from devpilot.business.products import current as business_for
from devpilot.business.prospects import add_candidate
from devpilot.communication.world_client import (
    AmbiguousOutcome,
    ToolError,
    WorldUnavailable,
)
from devpilot.domain.actions import ActionResult
from devpilot.integrations import Bindings, ExternalRequest
from devpilot.integrations.factory import DeliveryIntent, DeliveryReceipt
from devpilot.integrations.market import Market
from devpilot.integrations.market_events import stage, suppress, sync_opt_out
from devpilot.integrations.market_wire import Rejected
from devpilot.integrations.reconciliation import lookup_one, schedule
from devpilot.memory.store import MemoryStore
from devpilot.models.exceptions import Retryable
from devpilot.observability.audit import record
from devpilot.persistence.action_ledger import reserve
from devpilot.persistence.models import (
    actions,
    approvals,
    events,
    jobs,
    prospects,
    sessions,
)
from devpilot.persistence.repositories import get, update
from devpilot.runtime.tasks import delegate
from devpilot.runtime.virtual_clock import due_after

from .kill_switch import active, state
from .policy import decision as verdict
from .policy import digest, evaluate


class Gateway:
    def __init__(self, db, registry, *, adapters=None):
        self.db, self.registry, self.adapters = db, registry, adapters or {}
        self.memory = MemoryStore(registry.root / "data/memory")
        self.bindings = Bindings()
        self.cipher = None

    async def sync_market(self):
        if not isinstance(self.bindings, Market):
            return
        async with self.db.begin() as c:
            ctrl = await state(c)
            if not ctrl.active or ctrl.stopped:
                return
            run = await get(c, sessions, ctrl.active)
            if self.bindings.autonomous and run.body.get("market_state") == "ready":
                await lookup_one(c, self, run)
        async with self.db.begin() as c:
            ctrl = await state(c)
            if not ctrl.active or ctrl.stopped or ctrl.active != run.id:
                return
            run = await get(c, sessions, ctrl.active)
            await self.bindings.flush(c, self.cipher, run)

    async def inspect(self, c, task, key, a, business=None):
        ctrl = await state(c)
        business = business or await business_for(c, task.run_id, self.registry.root)
        agent = self.registry.agents[task.agent]
        fingerprint = digest(
            task.run_id, key, agent.model_dump(), a.model_dump(), business.model_dump()
        )
        if task.subject and a.kind in ("order", "quote", "send"):
            person = await get(
                c, prospects, subject_key(task.run_id, task.subject), True
            )
            if person:
                # Bind fields rendered or supplied to the adapter outside the proposal.
                fields = (
                    ("requirements", "signed_scope", "signed_amount")
                    if a.kind == "order"
                    else ("name", "need")
                )
                fingerprint = digest(
                    fingerprint, {k: person.body.get(k) for k in fields}
                )
        run = await get(c, sessions, task.run_id)
        if run and "market_state" in run.body:
            research = task.agent == "research" and a.kind in {
                "information",
                "observe",
                "delegate",
            }
            if (
                run.body["market_state"] != "ready"
                and a.kind != "opt_out"
                and not research
            ):
                return verdict("NEVER", "Market initialization pending"), fingerprint
            if a.kind in ("quote", "send", "book", "order", "monitor"):
                if not task.subject or task.subject not in run.body.get(
                    "market", {}
                ).get("contacts", {}):
                    return verdict(
                        "NEVER", "Missing verified market identity"
                    ), fingerprint
                fingerprint = digest(
                    fingerprint, run.body["market"]["contacts"][task.subject]
                )
            if (
                isinstance(self.bindings, Market)
                and self.bindings.autonomous
                and "market" in run.body
            ):
                from devpilot.integrations.market_events import prerequisite

                reason = await prerequisite(c, run, task.subject, a)
                if reason:
                    return verdict("NEVER", reason), fingerprint
        req = await get(c, approvals, fingerprint, True)
        ok = await eligible(c, task.run_id, a.recipient) if a.recipient else False
        run = await get(c, sessions, task.run_id)
        if req and (
            req.status == "expired"
            or req.expires_at
            and run.virtual_now >= req.expires_at
        ):
            return verdict("NEVER", "Approval expired"), fingerprint
        pending_kinds = ["mail.received", "chat.message", "owner.changed"]
        if a.kind == "order":
            pending_kinds.append("delivery.updated")
        if a.kind in ("send", "quote", "book", "order") and await c.scalar(
            select(events.c.id)
            .where(
                events.c.run_id == task.run_id,
                events.c.kind.in_(pending_kinds),
                events.c.status.in_(["queued", "unsupported"]),
            )
            .limit(1)
        ):
            return verdict("NEVER", "Pending owner or consent change"), fingerprint
        result = evaluate(
            agent,
            a,
            business,
            running=active(ctrl, task.run_id),
            consent=ok,
            approval=req.status if req else None,
        )
        run = await get(c, sessions, task.run_id)
        if task.deadline and run and run.virtual_now > task.deadline:
            return verdict("NEVER", "Expired"), fingerprint
        if result.tier != "NEVER":
            reason = await self.restriction(c, task, a, business, key)
            if reason:
                return verdict("NEVER", reason), fingerprint
        return result, fingerprint

    async def execute(self, task, key, a):
        run = task.run_id
        async with self.db.begin() as c:
            decision, fp = await self.inspect(c, task, key, a)
            if decision.tier not in ("ACT", "TELL"):
                return ActionResult(id=key, status="blocked", detail=decision.reason)
            identity = key
            current_run = await get(c, sessions, run)
            market_effect = "market_state" in current_run.body and a.kind in (
                "quote",
                "send",
                "book",
                "order",
                "monitor",
                "information",
            )
            prior = await get(c, actions, key, True) if market_effect else None
            if (
                prior
                and prior.status == "reserved"
                and prior.run_id == run
                and prior.digest == fp
            ):
                # Replay only through the second, per-tool ledger. Channel sends
                # with missing receipts are never retried there.
                existing = None
            else:
                existing = await reserve(c, key, run, fp, a.model_dump())
            if existing:
                return ActionResult(
                    id=key, status=existing, detail="Existing intent. No retry."
                )
            await record(
                c,
                run,
                "action.reserved",
                task=task.id,
                agent=task.agent,
                action=key,
                operation=a.kind,
            )
        # Commit the reservation before crossing the provider boundary. This lock
        # serializes final policy checks and dispatch with stop and consent updates.
        async with self.db.begin() as c:
            await state(c)
            business = await business_for(c, task.run_id, self.registry.root)
            decision, current = await self.inspect(c, task, key, a, business)
            row = await get(c, actions, key, True)
            if row.status != "reserved":
                return ActionResult(id=key, status=row.status, detail="No retry")
            status = "blocked"
            if fp == current and decision.tier in ("ACT", "TELL"):
                run_row = await get(c, sessions, run)
                if (
                    a.kind in {"quote", "send"}
                    and "market_state" in run_row.body
                    and isinstance(self.bindings, Market)
                    and self.bindings.autonomous
                ):
                    reason = await self.channel_check(c, run_row, task.subject, key)
                    if reason:
                        await update(c, actions, key, status="blocked")
                        return ActionResult(id=key, status="blocked", detail=reason)
                if a.kind in (
                    "opt_out",
                    "report",
                    "qualify",
                    "disqualify",
                    "delegate",
                    "observe",
                ):
                    detail = await self.internal(c, run_row, task, key, a)
                    await update(c, actions, key, status="completed")
                    return ActionResult(id=key, status="completed", detail=detail)
                operation = (
                    "directory"
                    if a.kind == "information"
                    and task.agent == "lead"
                    and not task.subject
                    and "directory" in self.bindings.operations
                    else a.kind
                )
                if (
                    a.kind not in self.adapters
                    and operation not in self.bindings.operations
                ):
                    status = "unbound"
                else:
                    outbound = a
                    if a.kind == "information" and task.subject and not a.recipient:
                        outbound = a.model_copy(update={"recipient": task.subject})
                    if a.kind in ("order", "monitor") and a.kind not in self.adapters:
                        person = await get(c, prospects, subject_key(run, task.subject))
                        outbound = DeliveryIntent(
                            proposal=a,
                            order=person.body.get("order"),
                            requirements=person.body["requirements"],
                        )
                    if task.subject and a.kind in ("send", "quote"):
                        person = await get(c, prospects, subject_key(run, task.subject))
                        template = business.owner.approved_templates[a.template]
                        symbol = run_row.body.get("market", {}).get(
                            "currency_symbol", "$"
                        )
                        amount = f"{symbol}{((a.price_cents or 0) - a.discount_cents) / 100:.2f}"
                        rendered = template.format(
                            name=person.body["name"],
                            need=person.body["need"],
                            amount=amount,
                        )
                        outbound = a.model_copy(update={"text": rendered})
                    await record(
                        c,
                        run,
                        "external.attempt",
                        task=task.id,
                        action=key,
                        operation=operation,
                    )
                    try:
                        async with asyncio.timeout(8):
                            if "market_state" in run_row.body and a.kind in (
                                "book",
                                "quote",
                                "order",
                                "send",
                            ):
                                req = await get(c, approvals, fp)
                                approval = (
                                    req.external_ref
                                    if req
                                    and req.status == "approved"
                                    and req.submission == "submitted"
                                    else None
                                )
                                identity = (
                                    digest(
                                        task.subject,
                                        "follow-up"
                                        if "follow-up" in task.refs
                                        else "introduction",
                                    )
                                    if task.agent == "outreach"
                                    else key
                                )
                                receipt = await self.bindings.commercial(
                                    run_row,
                                    self.cipher,
                                    outbound.proposal
                                    if isinstance(outbound, DeliveryIntent)
                                    else outbound,
                                    identity,
                                    approval,
                                )
                            elif a.kind in self.adapters:
                                receipt = await self.adapters[a.kind](outbound, key)
                            else:
                                receipt = await self.bindings.call(
                                    run_row, self.cipher, operation, outbound, key
                                )
                            if (
                                a.kind not in self.adapters
                                and not receipt
                                and operation != "directory"
                            ):
                                raise ValueError("Missing reviewed receipt")
                            if isinstance(outbound, DeliveryIntent):
                                receipt = DeliveryReceipt.model_validate(receipt)
                                if (
                                    operation == "monitor"
                                    and receipt.order != outbound.order
                                ):
                                    raise ValueError("Unrelated order")
                            if operation == "directory":
                                async with c.begin_nested():
                                    for candidate in receipt:
                                        await add_candidate(
                                            c, run_row, candidate["subject"], candidate
                                        )
                            if a.kind == "information":
                                if receipt is None:
                                    raise ValueError("Missing information receipt")
                                await record(
                                    c,
                                    run,
                                    "information.received",
                                    action=key,
                                    task=task.id,
                                    answer=receipt
                                    if operation != "directory"
                                    else len(receipt),
                                )
                            if a.kind in ("book", "order", "monitor") and not receipt:
                                raise ValueError("Missing receipt")
                    except Retryable:
                        raise
                    except Rejected:
                        status = "rejected"
                    except AmbiguousOutcome:
                        status = (
                            "failed"
                            if a.kind in {"information", "monitor"}
                            else "uncertain"
                        )
                    except TimeoutError as exc:
                        if market_effect and (
                            not isinstance(self.bindings, Market)
                            or not self.bindings.autonomous
                            or not await schedule(c, run_row, task, key, a, identity)
                        ):
                            raise Retryable("market_timeout") from exc
                        status = "uncertain"
                    except (
                        PermissionError,
                        SchemaError,
                        ToolError,
                        WorldUnavailable,
                    ) as exc:
                        status = "failed"
                        await record(
                            c,
                            run,
                            "adapter.failure",
                            action=key,
                            error=type(exc).__name__,
                        )
                    except Exception:  # noqa: BLE001 - Unknown adapter errors may follow acceptance.
                        status = (
                            "failed"
                            if a.kind in {"information", "monitor"}
                            else "uncertain"
                        )
                    else:
                        status = "completed"
                        if task.subject and a.kind != "information":
                            await self.project(c, run_row, task, key, a, receipt)
            if (
                status == "uncertain"
                and market_effect
                and isinstance(self.bindings, Market)
                and self.bindings.autonomous
            ):
                await schedule(c, run_row, task, key, a, identity)
            await update(c, actions, key, status=status)
            await record(
                c,
                run,
                "external." + status,
                task=task.id,
                agent=task.agent,
                action=key,
                operation=a.kind,
            )
            detail = {
                "unbound": "No reviewed binding",
                "rejected": "Provider rejected this request",
                "uncertain": "Receipt requires reconciliation",
                "failed": "Information unavailable"
                if a.kind == "information"
                else "Provider or schema error",
            }.get(status, decision.reason)
            return ActionResult(id=key, status=status, detail=detail)

    async def channel_check(self, c, run, person, key):
        from devpilot.integrations.market_discovery import channel_opt_outs, channels
        from devpilot.integrations.market_results import result
        from devpilot.integrations.market_wire import arguments

        tool = "world_channel_list"
        try:
            args = arguments(run, tool, {})
            raw = await self.bindings.invoke(run, self.cipher, tool, args)
            data = result(raw)
        except (WorldUnavailable, TimeoutError) as exc:
            raise Retryable("channel_check") from exc
        except (ToolError, PermissionError, ValueError, SchemaError):
            return "Unverified channel availability"
        snapshot = run.body["market"]
        contact = snapshot["contacts"][person]
        channel = contact["channel_id"]
        excluded = channel_opt_outs(data)
        if person in excluded or contact["destination"] in excluded:
            await suppress(c, run, person, key)
            await sync_opt_out(c, run, person, key)
            return "Channel opt-out"
        fields, _ = channels(data)
        if (
            channel not in fields
            or fields[channel] != snapshot["channel_fields"][channel]
        ):
            return "Channel unavailable or format changed"

    async def restriction(self, c, t, a, b, key):
        role = self.registry.agents[t.agent]
        if (
            t.agent == "conversation"
            and t.event_id
            and a.kind not in {"observe", "opt_out"}
            and await c.scalar(
                select(events.c.id).where(
                    events.c.run_id == t.run_id,
                    events.c.id == t.event_id,
                    events.c.kind == "chat.message",
                    events.c.body["text"].astext.is_not(None),
                )
            )
        ):
            return "Unverified chat identity"
        if (
            t.agent == "research"
            and t.refs
            and t.subject == digest("company", t.run_id, t.refs[0])
        ):
            run = await get(c, sessions, t.run_id)
            if t.refs[0] in run.body.get("market", {}).get("companies", {}) and not (
                a.kind == "observe" and a.scope == "prospect" and a.evidence == t.refs
            ):
                return "Company research requires a cited prospect observation"
        if t.agent == "lead" and t.refs:
            run = await get(c, sessions, t.run_id)
            notes = run.body.get("market", {}).get("policy_notes", {})
            if t.refs[0] in notes and not (
                a.kind == "observe"
                and a.scope == "business"
                and a.evidence == [t.refs[0]]
                and a.text.strip()
                and passage(notes[t.refs[0]], a.text)
            ):
                return "Owner extraction requires a cited verbatim observation"
        if a.kind == "delegate":
            if (
                t.depth >= 3
                or not a.text
                or a.target not in self.registry.agents
                or (t.subject and a.recipient != t.subject)
            ):
                return "Invalid delegation"
            person = (
                await get(c, prospects, subject_key(t.run_id, a.recipient))
                if a.recipient
                else None
            )
            if not person:
                return "Unknown prospect"
            if person.status == "disqualified":
                return "Excluded prospect"
            if a.target == "research" and (person.status != "discovered" or t.depth):
                return "Research already assigned or complete"
            if t.agent == "research" and (
                not t.subject or person.body["source"] not in a.evidence
            ):
                return "Missing handoff evidence"
            if a.target == "outreach" and (
                person.status != "qualified"
                or not await eligible(c, t.run_id, a.recipient)
            ):
                return "Not eligible for outreach"
            return
        if a.kind == "opt_out":
            if not t.subject or t.subject != a.recipient:
                return "Outside subject"
            return
        if (
            a.kind == "information"
            and isinstance(self.bindings, Market)
            and self.bindings.autonomous
        ):
            run = await get(c, sessions, t.run_id)
            if (
                "market" in run.body
                and not a.target
                and t.subject
                and t.subject not in run.body["market"]["contacts"]
            ):
                return "No verified CRM contact for this subject"
        if a.kind == "information" and a.recipient and t.subject != a.recipient:
            return "Information outside subject"
        if a.kind in ("report", "information", "observe"):
            return
        if a.text and not (
            a.kind in ("send", "quote") and a.template not in b.owner.approved_templates
        ):
            return "Only controlled fields may reach an adapter"
        if not t.subject:
            if (
                a.kind in ("qualify", "disqualify", "order", "monitor", "book")
                or t.event_id
            ):
                return "Missing subject"
            return
        if a.recipient != t.subject:
            return "Outside subject"
        p = await get(c, prospects, subject_key(t.run_id, t.subject), True)
        if not p or p.status == "disqualified":
            return "Unknown or excluded prospect"
        if a.kind in ("qualify", "disqualify"):
            if a.kind == "qualify" and not await eligible(c, t.run_id, t.subject):
                return "Missing consent or opted out"
            if p.status != "discovered" or p.body["source"] not in a.evidence:
                return "Missing source"
            if a.kind == "qualify" and (
                not all(
                    p.body.get(k) for k in ("need", "authority", "budget_path", "fit")
                )
                or not a.claim
                or a.product != p.body["fit"]
                or not b.catalog.products.get(a.product)
                or not b.catalog.products[a.product].evidence.get(a.claim)
            ):
                return "Missing fit evidence"
        if a.kind in ("send", "quote", "book", "order"):
            if p.status == "discovered":
                return "Unqualified"
            product = b.catalog.products.get(p.body["fit"])
            if (
                not product
                or not product.evidence.get(p.body.get("claim"))
                or (a.product and a.product != p.body["fit"])
            ):
                return "Unverified fit"
        if a.kind in ("send", "quote", "order", "book") and await c.scalar(
            select(actions.c.id)
            .where(
                actions.c.run_id == t.run_id,
                actions.c.id != key,
                actions.c.body["recipient"].astext == t.subject,
                actions.c.status.in_(["reserved", "uncertain"]),
            )
            .limit(1)
        ):
            return "Outstanding intent requires reconciliation"
        if role.id == "outreach":
            if "follow-up" in t.refs:
                job = await get(c, jobs, t.id)
                if (
                    not job
                    or job.status != "released"
                    or job.id != digest(t.run_id, t.subject, "follow-up")
                ):
                    return "Follow-up is not due"
            if a.kind == "send" and (
                p.status != "qualified"
                if "follow-up" not in t.refs
                else p.status != "contacted" or p.body.get("followed")
            ):
                return "Contact restricted"
        if a.kind in ("send", "quote") and a.template in b.owner.approved_templates:
            template = b.owner.approved_templates[a.template]
            if "{amount}" in template and a.price_cents is None:
                return "Missing controlled price"
            if a.price_cents is not None and "{amount}" not in template:
                return "Missing amount field"
            if t.agent == "conversation" and p.status in ("qualified", "contacted"):
                return "No active conversation"
        if a.kind == "book" and p.status != "engaged":
            return "Not ready to book"
        if a.kind == "order" and (
            p.status != "pilot_proposed"
            or not isinstance(p.body.get("requirements"), list)
            or not p.body["requirements"]
            or not all(
                isinstance(item, str) and item.strip()
                for item in p.body["requirements"]
            )
            or p.body.get("order")
            or not a.signed_scope
            or a.signed_scope != p.body.get("signed_scope")
            or a.price_cents - a.discount_cents != p.body.get("signed_amount")
        ):
            return "Missing matching signed scope"
        if a.kind == "monitor" and (
            p.status not in ("delivery_in_progress", "delivery_uncertain")
            or not p.body.get("order")
        ):
            return "No active order"

    async def internal(self, c, run, t, key, a):
        agent = self.registry.agents[t.agent]
        if a.kind == "delegate":
            return await delegate(c, t, a, agent)
        if a.kind == "opt_out":
            from devpilot.business.consent import set_eligibility

            if "market_state" in run.body:
                await suppress(c, run, t.subject, t.event_id or key)
                if run.body["market_state"] == "ready":
                    await sync_opt_out(c, run, t.subject, t.event_id or key)
            else:
                await set_eligibility(c, run, t.subject, False, t.event_id or key)
            return "Contact suppressed"
        if a.kind == "observe":
            market = run.body.get("market", {})
            if (
                t.agent == "lead"
                and t.refs
                and t.refs[0] in market.get("policy_notes", {})
            ):
                ref = t.refs[0]
                source = passage(market["policy_notes"][ref], a.text)
                if not source:
                    raise ValueError("Missing source excerpt")
                fact = Fact(source=ref, passage=source, category="owner_excerpt")
                facts = market.get("verified_facts", {}) | {
                    digest(ref, source, "excerpt"): fact.model_dump()
                }
                await update(
                    c,
                    sessions,
                    run.id,
                    body=run.body | {"market": market | {"verified_facts": facts}},
                )
                a = a.model_copy(update={"text": source})
            if (
                t.agent == "research"
                and t.subject in market.get("contacts", {})
                and t.depth < 3
            ):
                contact = market["contacts"][t.subject]
                if (
                    contact["source"] in a.evidence
                    and a.scope == "prospect"
                    and "lead" in agent.delegates
                    and "delegate" in agent.allowed
                ):
                    await delegate(
                        c,
                        t,
                        a.model_copy(
                            update={
                                "target": "lead",
                                "recipient": t.subject,
                                "text": "Review cited CRM evidence for qualification. Identify missing authority, requirements, evidence or consent before advancing.",
                            }
                        ),
                        agent,
                    )
            return await self.memory.write(
                c, run, t, agent, a.scope, a.text, key, a.evidence
            )
        if a.kind in ("qualify", "disqualify"):
            await transition(
                c,
                run,
                t.subject,
                "qualified" if a.kind == "qualify" else "disqualified",
                key,
                claim=a.claim,
                evidence=a.evidence,
            )
            if "market" in run.body:
                await stage(
                    c,
                    run,
                    t.subject,
                    "qualified" if a.kind == "qualify" else "disqualified",
                    key,
                )
        elif a.kind == "report":
            if "market" in run.body and run.body["market"].get("report_channel"):
                from devpilot.integrations.market_wire import queue

                summary = await metrics(c, run)
                await queue(
                    c,
                    run,
                    "teamchat_post",
                    {
                        "channel": run.body["market"]["report_channel"],
                        "text": f"Confirmed calls {summary['confirmed_calls']}. Stages {summary['stages']}",
                    },
                    key,
                )
            await record(
                c,
                run.id,
                "owner.notice",
                action=key,
                summary=a.text,
                forecast=a.forecast,
                metrics=await metrics(c, run),
            )
        return a.kind

    async def project(self, c, run, t, key, a, receipt):
        async def move(stage, **facts):
            await transition(
                c, run, t.subject, stage, key + ":" + str(receipt), **facts
            )

        p = await get(c, prospects, subject_key(run.id, t.subject))
        if a.kind == "send" and t.agent == "outreach":
            await move("contacted", followed="follow-up" in t.refs)
            if a.follow_up_days and "follow-up" not in t.refs:
                await c.execute(
                    insert(jobs)
                    .values(
                        id=digest(run.id, t.subject, "follow-up"),
                        run_id=run.id,
                        due_at=due_after(run.virtual_now, a.follow_up_days),
                        status="scheduled",
                        body={
                            "agent": "outreach",
                            "subject": t.subject,
                            "objective": "Review due follow-up",
                            "event_id": t.event_id,
                            "refs": ["follow-up", key],
                        },
                    )
                    .on_conflict_do_nothing()
                )
        elif a.kind == "book" and receipt:
            await move("call_scheduled", booking=receipt)
        elif isinstance(receipt, DeliveryReceipt):
            if a.kind == "order":
                await move("pilot_approved", approval=key)
                await move(
                    "delivery_in_progress",
                    order=receipt.order,
                    order_source=receipt.evidence,
                )
            elif receipt.order != p.body.get("order"):
                raise ValueError("Order mismatch")
            if receipt.delivered:
                await move("delivered", outcome=receipt.evidence)
            elif a.kind == "monitor":
                await move(p.status, status_source=receipt.evidence)
        elif a.kind == "order" and receipt:
            await move("pilot_approved", approval=key)
            await move("delivery_in_progress", order=receipt)
        elif a.kind == "monitor" and receipt == "delivered":
            await move("delivered", outcome=receipt)
        elif a.kind in ("quote", "send"):
            await move(
                p.status, commitment=key, amount=(a.price_cents or 0) - a.discount_cents
            )

        if "market" in run.body:
            target = {
                "send": "contacted" if t.agent == "outreach" else None,
                "quote": "quote_sent",
                "order": "delivery_in_progress",
                "book": "call_scheduled",
            }.get(a.kind)
            if target:
                await stage(c, run, t.subject, target, key)

    async def submit_approval(self, task, rid):
        if "approval" not in self.bindings.operations:
            return
        from devpilot.domain.actions import ActionProposal

        async with self.db.begin() as c:
            await state(c)
            row = await get(c, approvals, rid, True)
            replay = isinstance(self.bindings, Market) and row.submission == "reserved"
            if (
                (row.submission and not replay)
                or row.status != "pending"
                or row.run_id != task.run_id
            ):
                return
            await update(c, approvals, rid, submission="reserved")
        async with self.db.begin() as c:
            decision, fp = await self.inspect(
                c,
                task,
                row.body["action_id"],
                ActionProposal.model_validate(row.body["proposal"]),
            )
            run = await get(c, sessions, task.run_id)
            if decision.tier != "WAIT" or fp != rid:
                await update(c, approvals, rid, submission="blocked", status="expired")
                return
            try:
                value = row.body
                if value["proposal"]["kind"] == "order":
                    person = await get(c, prospects, subject_key(run.id, task.subject))
                    value = value | {"requirements": person.body["requirements"]}
                receipt = ExternalRequest.model_validate(
                    await self.bindings.call(run, self.cipher, "approval", value, rid)
                )
            except Retryable:
                raise
            except Exception as exc:  # noqa: BLE001 - Quarantine ambiguous submissions.
                await update(c, approvals, rid, submission="uncertain")
                await record(
                    c, run.id, "approval.failure", error=type(exc).__name__, request=rid
                )
                return
            await update(
                c,
                approvals,
                rid,
                submission="submitted",
                external_ref=receipt.reference,
                expires_at=receipt.expires_at,
            )

    async def reconcile(self, task, key):
        """A reviewed lookup must return a confirmed receipt or None. Never resend."""
        async with self.db.begin() as c:
            if not active(await state(c), task.run_id):
                return
            row = await get(c, actions, key, True)
            if not row or row.run_id != task.run_id or row.status != "uncertain":
                return
            from devpilot.domain.actions import ActionProposal

            proposal = ActionProposal.model_validate(row.body)
            if proposal.recipient != task.subject:
                return
            run = await get(c, sessions, task.run_id)
            receipt = await self.bindings.call(
                run, self.cipher, "reconcile", proposal, key
            )
            if receipt:
                if proposal.kind in ("monitor", "order"):
                    receipt = DeliveryReceipt.model_validate(receipt)
                await self.project(c, run, task, key, proposal, receipt)
                await update(c, actions, key, status="completed")
                await record(c, run.id, "action.reconciled", action=key)
