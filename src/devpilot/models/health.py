import asyncio
from collections import defaultdict
from dataclasses import dataclass


@dataclass
class State:
    failures: int = 0
    last_error: str | None = None
    success: float | None = None
    until: float = 0
    disabled: str | None = None
    probing: bool = False


class Health:
    def __init__(self, policy):
        self.policy = policy
        self.states = defaultdict(State)
        self.lock = asyncio.Lock()

    async def acquire(self, name, now):
        async with self.lock:
            s = self.states[name]
            if s.disabled or s.until > now or s.probing:
                return False
            if s.until:
                s.probing = True
            return True

    async def finish(self, names, error, now, after=0):
        async with self.lock:
            for name in names:
                s = self.states[name]
                s.probing = False
                if error == "cancel":
                    continue
                if not error:
                    s.failures = 0
                    s.success = now
                    s.last_error = None
                    if s.until <= now:
                        s.until = 0
                    continue
                s.failures += 1
                s.last_error = error
                if error in ("auth", "permission", "missing", "quota", "incompatible"):
                    s.disabled = error
                if error in ("rate", "shared_rate"):
                    after = max(after, self.policy.rate_limit_seconds)
                if s.failures >= self.policy.failure_threshold:
                    after = max(after, self.policy.transient_failure_seconds)
                if after:
                    s.until = max(s.until, now + after)
