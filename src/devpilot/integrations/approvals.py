from typing import Protocol

from devpilot.domain.actions import ActionProposal


class ApprovalsAdapter(Protocol):
    """Unbound until a world schema and authorization mapping are reviewed."""

    async def __call__(self, proposal: ActionProposal, intent_id: str) -> None: ...
