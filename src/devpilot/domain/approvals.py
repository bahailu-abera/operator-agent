from typing import Literal

from . import ID, Record
from .actions import ActionProposal


class ApprovalRequest(Record):
    run_id: ID
    action_id: ID
    digest: ID
    proposal: ActionProposal
    status: Literal["pending", "approved", "rejected"] = "pending"


class ApprovalDecision(Record):
    request_id: ID
    status: Literal["approved", "rejected"]
