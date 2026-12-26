from datetime import datetime, timedelta


def advance(current: datetime, incoming: datetime) -> datetime:
    return max(current, incoming)


def due_after(virtual_now: datetime, days: int) -> datetime:
    return virtual_now + timedelta(days=days)
