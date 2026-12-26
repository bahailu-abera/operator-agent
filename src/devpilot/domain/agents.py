from typing import Literal

from pydantic import Field

from devpilot.memory.scopes import Scope

from . import ID, Contract
from .actions import Action


class AgentDefinition(Contract):
    id: Literal["lead", "research", "outreach", "conversation", "delivery"]
    objective: str = Field(min_length=5)
    instructions: ID
    allowed: list[Action] = Field(min_length=1)
    sources: dict[ID, Literal["summary", "reference", "record"]] = Field(min_length=1)
    budget: int = Field(gt=0, le=32000)
    reads: list[Scope]
    writes: list[Scope]
    exclusions: list[ID] = Field(min_length=1)
    model: ID
    model_preferences: list[ID] = Field(default_factory=list)
    delegates: list[ID] = Field(default_factory=list)
    step_limit: int = Field(ge=1, le=20)


class AgentContext(Contract):
    agent: ID
    task_id: ID
    instructions: str
    facts: dict[str, str]
