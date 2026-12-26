import json

from pydantic import ValidationError

from devpilot.domain.actions import ActionProposal, Decision

from .exceptions import InvalidOutput, Refusal


class FakeModel:
    def __init__(self, *steps):
        self.steps = steps or (ActionProposal(kind="report"),)

    async def propose(self, context, index):
        return self.steps[index] if index < len(self.steps) else None


async def fake_decision(provider, context, index):
    value = await provider.propose(context, index)
    if value is None:
        return Decision(kind="complete")
    if isinstance(value, ActionProposal):
        kind = (
            value.kind
            if value.kind in ("delegate", "information", "observe")
            else "action"
        )
        return Decision(kind=kind, action=value)
    return Decision.model_validate(value)


async def completion(**kwargs):
    import asyncio
    import importlib

    litellm = await asyncio.to_thread(importlib.import_module, "litellm")

    import logging

    for name in ("LiteLLM", "LiteLLM Router", "LiteLLM Proxy"):
        logging.getLogger(name).disabled = True
    litellm.suppress_debug_info = True
    litellm.turn_off_message_logging = True
    return await litellm.acompletion(**kwargs)


async def generate(call, request, deployment, key, timeout, limit, usage, correction):
    messages = list(request.messages)
    schema = request.response_schema
    if not deployment.structured_output:
        messages[0] = {
            **messages[0],
            "content": messages[0]["content"]
            + " Return only JSON matching "
            + json.dumps(schema.model_json_schema()),
        }
    messages[0] = {
        **messages[0],
        "content": messages[0]["content"]
        + " For observe, information or delegate, repeat kind in the nested action. Use only an allowed scope and exact source IDs for observations. For all other actions use outer kind action with nested action.kind. For complete or block omit action. Omit unused fields.",
    }
    if correction:
        messages.append(
            {
                "role": "user",
                "content": "Return only a valid decision JSON matching the schema. Check action and kind. "
                + (correction if isinstance(correction, str) else ""),
            }
        )
    options = {}
    if deployment.temperature is not None:
        options["temperature"] = deployment.temperature
    if deployment.reasoning_effort and deployment.model.startswith(
        "groq/openai/gpt-oss-"
    ):
        options["reasoning_effort"] = deployment.reasoning_effort
    response = await call(
        model=deployment.model,
        api_key=key,
        api_base=deployment.api_base,
        messages=messages,
        **options,
        max_tokens=limit,
        timeout=timeout,
        num_retries=0,
        max_retries=0,
        response_format=schema
        if deployment.structured_output
        else {"type": "json_object"},
    )
    info = getattr(response, "usage", None)
    if (
        info
        and getattr(info, "prompt_tokens", None) is not None
        and getattr(info, "completion_tokens", None) is not None
    ):
        usage.update(
            input_tokens=info.prompt_tokens, output_tokens=info.completion_tokens
        )
    if not response.choices:
        raise InvalidOutput("no_choices")
    choice = response.choices[0]
    if getattr(choice.message, "refusal", None) or choice.finish_reason in (
        "content_filter",
        "safety",
        "blocked",
    ):
        raise Refusal("refusal")
    if choice.finish_reason == "length":
        raise InvalidOutput("output_truncated")
    if not choice.message.content:
        raise InvalidOutput("empty_content")
    if getattr(choice.message, "tool_calls", None):
        raise InvalidOutput("tool_call")
    try:
        return schema.model_validate_json(choice.message.content)
    except ValidationError as exc:
        errors = exc.errors(
            include_input=False, include_context=False, include_url=False
        )
        reason = (
            "invalid_json" if errors[0]["type"] == "json_invalid" else "schema_mismatch"
        )
        from devpilot.observability.console import emit

        allowed = set(Decision.model_fields) | set(ActionProposal.model_fields)
        feedback = []
        for err in errors[:6]:
            path = (
                ".".join(
                    str(k) if k in allowed or isinstance(k, int) else "[field]"
                    for k in err["loc"]
                )
                or "decision"
            )
            emit(
                "model.validation",
                request_id=request.request_id,
                location=path,
                error_type=err["type"],
            )
            feedback.append(path + " " + err["type"])
        failure = InvalidOutput(reason)
        failure.feedback = ", ".join(feedback)
        raise failure from None
    except TypeError:
        raise InvalidOutput("empty_content") from None
