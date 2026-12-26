import os
import re
from decimal import Decimal
from typing import Literal

from pydantic import (
    Field,
    NonNegativeInt,
    PositiveFloat,
    PositiveInt,
    field_validator,
    model_validator,
)

from devpilot.domain import Contract


class Retry(Contract):
    initial_delay_seconds: PositiveFloat = 1
    multiplier: PositiveFloat = 2
    max_delay_seconds: PositiveFloat = 15
    jitter: bool = True


class Cooldown(Contract):
    rate_limit_seconds: PositiveFloat = 60
    transient_failure_seconds: PositiveFloat = 30
    failure_threshold: PositiveInt = 3


class Policy(Contract):
    max_total_attempts: PositiveInt = 4
    max_attempts_per_model: PositiveInt = 2
    request_timeout_seconds: PositiveFloat = 20
    total_timeout_seconds: PositiveFloat = 55
    request_tokens: PositiveInt = 48000
    request_micros: NonNegativeInt | None = None
    task_micros: NonNegativeInt | None = None
    session_micros: NonNegativeInt | None = None
    agent_daily_micros: dict[str, NonNegativeInt] = Field(default_factory=dict)
    retry: Retry = Retry()
    cooldown: Cooldown = Cooldown()


class Deployment(Contract):
    enabled: bool = True
    model: str = ""
    api_key_env: str = Field(pattern="^[A-Z][A-Z0-9_]*$")
    api_base: str | None = None
    tier: str | None = None
    max_output_tokens: PositiveInt = 2048
    context_tokens: PositiveInt = 32768
    temperature: float | None = Field(default=0.2, ge=0, le=2)
    reasoning_effort: Literal["low", "medium", "high"] | None = None
    structured_output: bool = True
    json_mode: bool = True
    input_usd_per_million: Decimal | None = Field(None, ge=0)
    output_usd_per_million: Decimal | None = Field(None, ge=0)

    def credential(self):
        return os.getenv(self.api_key_env, "").strip()

    @field_validator("api_base")
    @classmethod
    def endpoint(cls, value):
        from urllib.parse import urlsplit

        if value is None:
            return value
        url = urlsplit(value)
        if (
            url.scheme != "https"
            or not url.hostname
            or url.username is not None
            or url.query
            or url.fragment
        ):
            raise ValueError("Expected a credential-free HTTPS endpoint")
        return value.rstrip("/")

    @field_validator("model")
    @classmethod
    def qualified(cls, value):
        match = re.fullmatch(r"\$\{([A-Z0-9_]+)\}", value)
        if match:
            value = os.getenv(match[1], "")
        if value and (
            not re.fullmatch(r"[a-z0-9_-]+/[A-Za-z0-9_.:/-]+", value)
            or value.startswith("openrouter/")
            and value.count("/") < 2
        ):
            raise ValueError("Expected provider-qualified model ID")
        return value


class PaidModel(Deployment):
    """A registry entry contains a credential reference, never a credential."""

    model: str = Field(min_length=1)
    tier: str = Field(pattern=r"^[a-z][a-z0-9_-]*$")
    api_base: str
    api_key_env: str = Field(pattern=r"^LLM_PAID_[A-Z0-9_]+_KEY$")
    input_usd_per_million: Decimal = Field(ge=0, allow_inf_nan=False)
    output_usd_per_million: Decimal = Field(ge=0, allow_inf_nan=False)

    @model_validator(mode="after")
    def check_tutor(self):
        if (
            not self.model.startswith("openrouter/")
            or self.api_base != "https://openrouter.ai/api/v1"
        ):
            raise ValueError("Unreviewed tutor endpoint")
        return self


class Group(Contract):
    strategy: Literal["priority"] = "priority"
    deployments: list[str] = Field(min_length=1)


class Config(Contract):
    router: Policy = Policy()
    deployments: dict[str, Deployment]
    groups: dict[str, Group]

    @model_validator(mode="after")
    def known(self):
        for group in self.groups.values():
            if set(group.deployments) - self.deployments.keys() or len(
                set(group.deployments)
            ) != len(group.deployments):
                raise ValueError("Invalid group deployments")
        return self

    @classmethod
    def load(cls, data):
        """Merge the tutor list into trusted YAML without overriding local aliases."""
        from pydantic import TypeAdapter, ValidationError

        raw = os.getenv("LLM_PAID_MODELS_JSON", "").strip() or "[]"
        try:
            paid = TypeAdapter(list[PaidModel]).validate_json(raw)
        except ValidationError:
            raise ValueError(
                "Invalid LLM_PAID_MODELS_JSON. Check model, tier, endpoint, key variable and prices."
            ) from None
        deployments = dict(data["deployments"])
        tutor = []
        for item in paid:
            base = "tutor_" + item.tier
            name = base
            index = 1
            while name in tutor:
                index += 1
                name = f"{base}_{index}"
            if name in deployments:
                raise ValueError("Duplicate tutor deployment alias")
            tutor.append(name)
            deployments[name] = item
        groups = {}
        for name, group in data["groups"].items():
            names = []
            for entry in group["deployments"]:
                if entry.startswith("tutor:") and entry != "tutor:*":
                    names.extend(
                        n
                        for n in tutor
                        if deployments[n].tier == entry.split(":", 1)[1]
                    )
                    continue
                names.extend(tutor if entry == "tutor:*" else [entry])
            groups[name] = {**group, "deployments": names}
        policy = dict(data.get("router", {}))
        for field, env in {
            "max_total_attempts": "LLM_MAX_TOTAL_ATTEMPTS",
            "max_attempts_per_model": "LLM_ATTEMPTS_PER_MODEL",
            "request_timeout_seconds": "LLM_REQUEST_TIMEOUT",
            "total_timeout_seconds": "LLM_TOTAL_TIMEOUT",
            "request_tokens": "LLM_REQUEST_TOKENS",
            "request_micros": "LLM_REQUEST_MICROS",
            "task_micros": "LLM_TASK_MICROS",
            "session_micros": "LLM_SESSION_MICROS",
        }.items():
            if os.getenv(env):
                policy[field] = os.environ[env]
        if os.getenv("LLM_COOLDOWN_SECONDS"):
            policy["cooldown"] = {
                **policy.get("cooldown", {}),
                "rate_limit_seconds": os.environ["LLM_COOLDOWN_SECONDS"],
            }
        return cls.model_validate(
            {**data, "deployments": deployments, "groups": groups, "router": policy}
        )
