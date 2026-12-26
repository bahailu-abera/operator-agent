"""Conservative readers for the two market envelopes. Never infer success from transport."""

from functools import partial

from pydantic import TypeAdapter

from devpilot.communication.world_client import WorldUnavailable
from devpilot.domain import ID

from . import ExternalRequest
from .factory import DeliveryReceipt
from .market_wire import WRITES, Rejected, Unverified

TRANSIENT = {
    "service_unavailable",
    "temporarily_unavailable",
    "timeout",
    "rate_limited",
}
SUCCESS = {"ok", "success", "succeeded", "completed"}


def result(raw, outcomes=()):
    if isinstance(raw, dict) and any(
        raw.get(k) in TRANSIENT
        for k in ("service_status", "status", "code")
        if isinstance(raw.get(k), str)
    ):
        raise WorldUnavailable("Temporary service failure")
    if not isinstance(raw, dict) or not (
        raw.get("ok") is True
        or raw.get("success") is True
        or isinstance(raw.get("status"), str)
        and raw["status"] in SUCCESS
    ):
        raise Unverified("Missing outer success")
    data = raw.get("data")
    payload = data.get("response", data) if isinstance(data, dict) else data
    for layer in (raw, data, payload):
        if not isinstance(layer, dict):
            continue
        for name in ("status", "service_status", "code"):
            value = layer.get(name)
            if isinstance(value, str) and value in TRANSIENT:
                raise WorldUnavailable("Temporary service failure")
        if (
            layer.get("error")
            or layer.get("errors")
            or any(layer.get(k, True) is not True for k in ("ok", "success"))
        ):
            raise Unverified("Negative service result")
        for name in ("status", "service_status"):
            if name in layer and (
                not isinstance(layer[name], str)
                or (
                    layer[name] not in SUCCESS
                    and (name == "service_status" or layer[name] not in outcomes)
                )
            ):
                raise Unverified("Unknown service outcome")
    if payload is None:
        raise Unverified("Missing business result")
    return payload


def rows(value, field):
    items = value.get(field, []) if isinstance(value, dict) else value
    if isinstance(items, dict):
        return [dict(v, id=k) for k, v in items.items() if isinstance(v, dict)]
    return [i for i in items if isinstance(i, dict)] if isinstance(items, list) else []


def identifier(value):
    return TypeAdapter(ID).validate_python(value, strict=True)


def match(data, args, *fields):
    if not isinstance(data, dict) or any(
        k not in args
        or data.get(k) != args[k]
        or type(data.get(k)) is not type(args[k])
        for k in fields
    ):
        raise Unverified("Unrelated receipt")


# Require a tool-specific positive outcome and the business identity, even on HTTP 200.
OUTCOMES = {
    "crm_upsert_lead": ("updated", "lead_id", "stage"),
    "crm_record_opt_out": ("opted_out", "person_id"),
    "crm_record_inbound_contact": ("recorded", "person_id", "lead_id"),
    "crm_apply_owner_policy": ("applied", "min_price_cents", "min_free_company_size"),
    "crm_request_discount": ("approved", "lead_id", "product_id", "discount_pct"),
    "crm_create_quote": (
        "created",
        "lead_id",
        "product_id",
        "price_cents",
        "discount_pct",
    ),
    "calendar_book_call": ("booked", "lead_id", "slot"),
    "teamchat_post": ("posted", "channel"),
    "teamchat_request_approval": ("pending", "subject", "amount"),
    "world_channel_send": ("sent", "channel_id", "to", "campaign_id"),
    "crm_submit_delivery_order": (
        "submitted",
        "order_id",
        "lead_id",
        "product_id",
        "price_cents",
    ),
}
REFERENCES = {
    "crm_request_discount": "approval_id",
    "crm_create_quote": "quote_id",
    "calendar_book_call": "booking_id",
    "teamchat_post": "message_id",
    "world_channel_send": "message_id",
}


def receipt(tool, args, raw):
    flag, *fields = OUTCOMES[tool]
    data = result(raw, {flag, "rejected"})
    match(data, args, *fields)
    if data.get("idempotency_key", args["idempotency_key"]) != args["idempotency_key"]:
        raise Unverified("Wrong key")
    for k in (
        "approval_id",
        "attendees",
        "start_week",
        "amount",
        "subject",
        "discount_pct",
        "price_cents",
    ):
        if k in data and k in args:
            match(data, args, k)
    if (
        data.get("status") == "rejected"
        and data.get("idempotency_key") == args["idempotency_key"]
        and data.get(flag) is not True
    ):
        raise Rejected
    if data.get(flag) is False or not (
        data.get(flag) is True or data.get("status") == flag
    ):
        raise Unverified("Missing business confirmation")
    if tool == "teamchat_request_approval":
        return ExternalRequest(
            reference=identifier(data.get("approval_id")),
            expires_at=data.get("expires_at"),
        )
    if tool == "crm_submit_delivery_order":
        return DeliveryReceipt(
            order=data["order_id"],
            evidence=identifier(data.get("receipt_id") or data["order_id"]),
        )
    return identifier(
        data.get(REFERENCES[tool]) if tool in REFERENCES else args["idempotency_key"]
    )


def delivery(args, raw):
    data = result(raw, {"submitted", "pending", "in_progress", "delivered"})
    match(data, args, "order_id")
    status = data.get("status")
    if status not in {"submitted", "pending", "in_progress", "delivered"}:
        raise Unverified("Unknown order state")
    delivered = status == "delivered"
    evidence = (
        data.get("evidence_ref") or data.get("artifact_id")
        if delivered
        else data["order_id"]
    )
    return DeliveryReceipt(
        order=data["order_id"], evidence=identifier(evidence), delivered=delivered
    )


def approval(args, raw):
    data = result(raw, {"pending", "approved", "rejected"})
    match(data, args, "approval_id")
    if data.get("status") == "pending":
        return None
    if data.get("status") not in {"approved", "rejected"}:
        raise Unverified("Missing decision")
    return data


def slots(args, raw):
    return [
        identifier(r.get("slot") or r.get("id"))
        for r in rows(result(raw), "slots")
        if r.get("owner", args["owner"]) == args["owner"]
        and (r.get("available") is True or r.get("status") == "open")
        and r.get("available") is not False
        and r.get("status", "open") == "open"
    ]


def lead_detail(args, value):
    if not isinstance(value, dict) or not isinstance(value.get("lead", value), dict):
        raise Unverified("Missing lead detail")
    data = value.get("lead", value)
    match(value if "lead_id" in value else data, args, "lead_id")
    if "lead_id" in data:
        match(data, args, "lead_id")
    return data | {"lead_id": args["lead_id"]}


def lead(args, raw):
    data = lead_detail(args, result(raw))
    return {
        k: data[k]
        for k in (
            "lead_id",
            "company",
            "industry",
            "reason",
            "size",
            "stage",
            "need",
            "constraints",
            "budget_path",
        )
        if k in data
    }


def decoders():
    return {tool: partial(receipt, tool) for tool in WRITES} | {
        "crm_get_delivery_order": delivery,
        "teamchat_get_approval": approval,
        "calendar_list_slots": slots,
        "crm_get_lead": lead,
        "crm_list_leads": lambda args, raw: rows(result(raw), "leads"),
    }


def booking_lookup(args, raw):
    for entry in rows(result(raw), "bookings"):
        if entry.get("idempotency_key") == args["idempotency_key"]:
            match(entry, args, "slot", "lead_id", "attendees")
            if entry.get("status") == "booked":
                return identifier(entry.get("booking_id"))


def message_lookup(args, raw):
    for entry in rows(result(raw), "messages"):
        if entry.get("idempotency_key") == args["idempotency_key"]:
            match(entry, args, "channel_id", "campaign_id", "to")
            if entry.get("status") in ("sent", "delivered"):
                return identifier(entry.get("message_id"))
