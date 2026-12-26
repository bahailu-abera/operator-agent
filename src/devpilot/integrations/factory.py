"""Internal delivery references. A reviewed binding owns all wire translation."""

from typing import Protocol

from devpilot.domain import ID, Contract
from devpilot.domain.actions import ActionProposal


class DeliveryIntent(Contract):
    proposal: ActionProposal
    order: ID | None = None
    requirements: list[str]


class DeliveryReceipt(Contract):
    order: ID
    evidence: ID
    delivered: bool = False


class FactoryAdapter(Protocol):
    async def __call__(
        self, intent: DeliveryIntent, intent_id: str
    ) -> DeliveryReceipt: ...
