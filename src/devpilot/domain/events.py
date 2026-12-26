from typing import Literal

from pydantic import AwareDatetime, JsonValue

from . import ID, Record


class Event(Record):
    run_id: ID
    kind: ID
    virtual_now: AwareDatetime
    payload: dict[str, JsonValue]
    status: Literal["queued", "unsupported", "ignored", "handled", "cancelled"] = "queued"
