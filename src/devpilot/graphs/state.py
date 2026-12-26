from typing import TypedDict


class State(TypedDict, total=False):
    task: dict
    context: dict
    proposal: dict | None
    tokens: int
    inference_id: str
    index: int
    action_id: str
    policy: dict
    digest: str
    request_id: str | None
    result: dict
    again: bool
    terminal: str
    summary: str
