from typing import Literal

from pydantic import Field, model_validator

from . import ID, Contract, Record

Action = Literal[
    "opt_out",
    "report",
    "qualify",
    "delegate",
    "send",
    "quote",
    "book",
    "order",
    "monitor",
    "observe",
    "information",
    "disqualify",
]


class ActionProposal(Contract):
    kind: Action
    recipient: ID | None = None
    product: ID | None = None
    template: ID | None = None
    price_cents: int | None = Field(default=None, strict=True, ge=0)
    discount_cents: int = Field(default=0, strict=True, ge=0)
    claim: ID | None = None
    revision: ID | None = None
    target: ID | None = None
    text: str = Field(default="", max_length=800)
    evidence: list[ID] = Field(default_factory=list, max_length=8)
    scope: Literal["prospect", "work", "business"] | None = None
    forecast: int | None = Field(default=None, ge=0)
    follow_up_days: int | None = Field(default=None, ge=1, le=30)
    signed_scope: ID | None = None
    priority: int = Field(default=5, ge=0, le=10)


class PolicyDecision(Contract):
    tier: Literal["ACT", "TELL", "WAIT", "NEVER"]
    reason: str


class ActionResult(Record):
    status: Literal[
        "completed", "blocked", "rejected", "uncertain", "unbound", "failed"
    ]
    detail: str


class Decision(Contract):
    kind: Literal["action", "delegate", "information", "observe", "complete", "block"]
    action: ActionProposal | None = None
    summary: str = Field(default="", max_length=800)

    @model_validator(mode="after")
    def shape(self):
        if self.kind in ("block", "complete"):
            if self.action is not None:
                raise ValueError("Terminal action")
        elif not self.action or self.kind != (
            self.action.kind
            if self.action.kind in ("delegate", "information", "observe")
            else "action"
        ):
            raise ValueError("Decision mismatch")
        return self
