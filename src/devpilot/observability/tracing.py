from typing import Protocol


class TraceSink(Protocol):
    async def emit(self, task_id: str, agent: str, step: str) -> None: ...
