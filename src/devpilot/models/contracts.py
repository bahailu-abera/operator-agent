from decimal import Decimal

from devpilot.domain import Contract
from devpilot.domain.actions import Decision


class ModelRequest(Contract):
    request_id: str
    run_id: str
    task_id: str
    agent_id: str
    model_group: str
    messages: list[dict[str, str]]
    response_schema: type[Decision] = Decision
    max_output_tokens: int = 2048
    step: int


class ModelResult(Contract):
    request_id: str
    deployment_id: str
    provider: str
    model: str
    output: Decision
    input_tokens: int
    output_tokens: int
    cost_usd: Decimal | None
    latency_ms: int
    attempts: int
