"""Reviewed market inputs. A decoder is trusted application code, never an MCP field."""

import json
from datetime import timedelta
from functools import lru_cache

from pydantic import TypeAdapter
from sqlalchemy.dialects.postgresql import insert

from devpilot.communication.world_client import (
    AmbiguousOutcome,
    WorldClient,
    WorldUnavailable,
)
from devpilot.control.policy import digest
from devpilot.domain import ID, now
from devpilot.models.exceptions import Retryable
from devpilot.persistence.models import actions
from devpilot.persistence.repositories import get, update
from devpilot.settings import ROOT

READS = {
    "view",
    "policy_list",
    "policy_read",
    "crm_list_leads",
    "crm_get_lead",
    "world_channel_list",
    "world_channel_inbox",
    "world_channel_metrics",
    "calendar_list_slots",
    "calendar_list_bookings",
    "crm_get_delivery_order",
    "teamchat_get_approval",
}
WRITES = {
    "crm_upsert_lead",
    "crm_record_opt_out",
    "crm_record_inbound_contact",
    "crm_apply_owner_policy",
    "crm_request_discount",
    "crm_create_quote",
    "calendar_book_call",
    "teamchat_post",
    "teamchat_request_approval",
    "world_channel_send",
    "crm_submit_delivery_order",
}
STAGES = {
    "discovered": "new",
    "qualified": "qualified",
    "contacted": "contacted",
    "call_scheduled": "call_booked",
    "quote_sent": "proposal_sent",
    "delivery_in_progress": "pilot_ordered",
    "opted_out": "opted_out",
}


class Rejected(ValueError):
    """The provider explicitly rejected this exact intent."""


class Unverified(ValueError):
    pass


@lru_cache
def captured():
    return json.loads((ROOT / "references/simhours/market-discovery.json").read_text())[
        "tools"
    ]


def arguments(run, tool, values, identity=None):
    if tool not in READS | WRITES | {"ask_person"} or tool not in (run.tools or {}):
        raise PermissionError("Undiscovered market operation")
    args = dict(values)
    if tool in WRITES:
        if not identity or "idempotency_key" in args:
            raise PermissionError("Missing or overridden business identity")
        args["idempotency_key"] = digest(run.id, tool, identity)
    if tool == "world_channel_send" and (
        args.get("format") != "text"
        or not args.get("to")
        or not args.get("payload")
        or args.get("boost_cents", 0) != 0
        or not args.get("campaign_id")
        or not args.get("evidence_refs")
    ):
        raise PermissionError("Direct evidence-backed text only")
    for registry in (captured(), run.tools):
        WorldClient.validate(registry[tool]["inputSchema"], args)
    return args


async def queue(c, run, tool, values, identity):
    """Transactional outbox for CRM projections and owner reports."""
    if tool not in {
        "crm_upsert_lead",
        "crm_record_opt_out",
        "crm_record_inbound_contact",
        "crm_apply_owner_policy",
        "teamchat_post",
    }:
        raise PermissionError("Not a projection")
    args = arguments(run, tool, values, identity)
    key = args["idempotency_key"]
    body = {"tool": tool, "arguments": args, "identity": identity}
    await c.execute(
        insert(actions)
        .values(
            id=key,
            run_id=run.id,
            body=body,
            digest=digest(body),
            status="market_pending",
            created_at=now(),
        )
        .on_conflict_do_nothing()
    )
    if (await get(c, actions, key)).digest != digest(body):
        raise Unverified("Conflicting projection")
    return key


def decoded(decoders, tool, args, raw, contract=ID):
    if tool not in decoders:
        raise Unverified("Response review required")
    # Decoders must verify business success and correlate to the exact input.
    value = decoders[tool](args, raw)
    return TypeAdapter(contract).validate_python(value, strict=True)


def check_order(tool, args, receipt):
    if tool == "crm_submit_delivery_order" and receipt.order != args["order_id"]:
        raise Unverified("Unrelated order")


async def write(
    market, run, cipher, tool, values, identity, contract=ID, *, person=None
):
    """Gateway holds the control lock. Commit wire arguments independently before I/O."""
    if tool not in WRITES or tool not in market.decoders:
        raise Unverified("Unreviewed write")
    args = arguments(run, tool, values, identity)
    key = args["idempotency_key"]
    body = {"tool": tool, "arguments": args, "identity": identity}
    if person and market.autonomous:
        body["person"] = person
    async with market.db.begin() as c:
        row = await get(c, actions, key, True)
        attempts = row.body.get("attempts", 0) if row else 0
        if row:
            if row.run_id != run.id or row.digest != digest(body):
                raise Unverified("Intent changed")
            if row.status == "market_rejected":
                raise Rejected
            if row.status == "market_confirmed":
                return TypeAdapter(contract).validate_python(row.body["receipt"])
            if row.status in ("market_sending", "market_uncertain"):
                found = await market.reconcile_wire(run, cipher, tool, args)
                if found is not None:
                    adapter = TypeAdapter(contract)
                    receipt = adapter.validate_python(found, strict=True)
                    check_order(tool, args, receipt)
                    await update(
                        c,
                        actions,
                        key,
                        status="market_confirmed",
                        body=body
                        | {"receipt": adapter.dump_python(receipt, mode="json")},
                    )
                    return receipt
                if tool in market.lookups or tool == "world_channel_send":
                    raise AmbiguousOutcome("Reconciliation required")
            if row.status not in (
                "market_pending",
                "market_sending",
                "market_uncertain",
            ):
                raise Unverified("Inactive operation")
            args = row.body["arguments"]
            if attempts >= 4:
                raise AmbiguousOutcome("Retry budget exhausted")
            await update(
                c,
                actions,
                key,
                status="market_sending",
                body=body | {"attempts": attempts + 1},
            )
        else:
            await c.execute(
                actions.insert().values(
                    id=key,
                    run_id=run.id,
                    digest=digest(body),
                    body=body | {"attempts": 1},
                    status="market_sending",
                    created_at=now(),
                )
            )
    try:
        raw = await market.invoke(run, cipher, tool, args)
        receipt = decoded(market.decoders, tool, args, raw, contract)
        check_order(tool, args, receipt)
        saved = TypeAdapter(contract).dump_python(receipt, mode="json")
    except Rejected:
        async with market.db.begin() as c:
            await update(c, actions, key, status="market_rejected")
        raise
    except Exception as exc:
        async with market.db.begin() as c:
            retry_at = now() + timedelta(seconds=2**attempts)
            await update(
                c,
                actions,
                key,
                status="market_uncertain" if attempts < 3 else "market_quarantined",
                body=body
                | {"attempts": attempts + 1, "retry_at": retry_at.isoformat()},
            )
        if market.autonomous and tool in market.lookups:
            try:
                found = await market.reconcile_wire(run, cipher, tool, args)
                if found is not None:
                    adapter = TypeAdapter(contract)
                    receipt = adapter.validate_python(found, strict=True)
                    check_order(tool, args, receipt)
                    async with market.db.begin() as c:
                        await update(
                            c,
                            actions,
                            key,
                            status="market_confirmed",
                            body=body
                            | {"receipt": adapter.dump_python(receipt, mode="json")},
                        )
                    return receipt
            except (WorldUnavailable, ValueError, TypeError, TimeoutError):
                pass
        if (
            isinstance(exc, (WorldUnavailable, TimeoutError))
            and tool != "world_channel_send"
            and tool not in market.lookups
        ):
            raise Retryable("repeat_safe_market_operation") from exc
        raise AmbiguousOutcome("Unconfirmed market write") from exc
    async with market.db.begin() as c:
        await update(
            c, actions, key, status="market_confirmed", body=body | {"receipt": saved}
        )
    return receipt
