from typing import Literal

from pydantic import AwareDatetime, Field

from . import ID, Record


class Task(Record):
    run_id: ID
    agent: ID
    objective: str
    status: Literal[
        "queued", "running", "waiting", "completed", "blocked", "failed", "cancelled"
    ] = "queued"
    parent_id: ID | None = None
    event_id: ID | None = None
    subject: ID | None = None
    refs: list[ID] = Field(default_factory=list)
    priority: int = Field(default=5, ge=0, le=10)
    deadline: AwareDatetime | None = None
    step_limit: int = Field(default=3, ge=1, le=20)
    token_limit: int = Field(default=48000, gt=0, le=100000)
    depth: int = Field(default=0, ge=0, le=3)
