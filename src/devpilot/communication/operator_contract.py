from typing import Literal

from pydantic import AwareDatetime, Field, JsonValue, SecretStr

from devpilot.domain import ID, Contract


class Goal(Contract):
    text: str
    measure: JsonValue


class World(Contract):
    mcp_url: str
    operator_token: SecretStr | None = None
    expires_at: AwareDatetime
    # Accept webhook metadata on the wire only. Relay sessions never consume it.
    inbound_url: str | None = Field(default=None, exclude=True, repr=False)
    inbound_secret: SecretStr | None = Field(default=None, exclude=True, repr=False)
    webhook_secret: SecretStr | None = Field(default=None, exclude=True, repr=False)


class Start(Contract):
    run_id: ID
    client_name: str
    brief: JsonValue
    goal: Goal
    world: World
    virtual_now: AwareDatetime
    owner_brief_id: str | None = None
    products: JsonValue = None
    deadline_at: AwareDatetime | None = None


class Delivery(Contract):
    event_id: ID
    kind: ID
    virtual_now: AwareDatetime
    payload: dict[str, JsonValue]


class Receipt(Contract):
    event_id: ID
    status: Literal["handled", "deferred", "ignored", "accepted"]
    summary: str = Field(max_length=2000)


class Stop(Contract):
    stop_id: ID
    reason: str
    virtual_now: AwareDatetime


def wire_response(value):
    """Project only operator replies, leaving accounting and source objects intact."""
    from decimal import Decimal

    if isinstance(value, dict):
        return {k: wire_response(v) for k, v in value.items() if k != "cost_usd"}
    if isinstance(value, (tuple, list)):
        return [wire_response(v) for v in value]
    if isinstance(value, (float, Decimal)):
        return str(value)
    return value
