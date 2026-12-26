from datetime import datetime, timezone
from typing import Annotated
from uuid import uuid4

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints

ID = Annotated[
    str, StringConstraints(min_length=1, max_length=240, pattern=r"^[^\s]+$")
]


def now():
    return datetime.now(timezone.utc)


def uid():
    return str(uuid4())


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


class Record(Contract):
    id: ID = Field(default_factory=uid)
    created_at: AwareDatetime = Field(default_factory=now)
