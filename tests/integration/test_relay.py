import asyncio
import json
from contextlib import asynccontextmanager

import pytest
from cryptography.fernet import Fernet
from mcp.types import CallToolResult, TextContent
from sqlalchemy import func, select

from devpilot.communication.relay import Relay, ToolError, deadline, decode
from devpilot.persistence.models import events
from devpilot.runtime.session import Operator


class Session:
    def __init__(self):
        self.calls = []
        self.acked = True

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        return CallToolResult(
            content=[TextContent(type="text", text=json.dumps({"acked": self.acked}))]
        )


async def test_relay_tools_and_replay(db, start):
    op = Operator(db, Fernet(Fernet.generate_key()))
    relay = Relay("https://relay.invalid", "dummy")
    session = Session()
    time = start.virtual_now.isoformat()
    args = start.model_dump(mode="json")
    args["world"]["operator_token"] = "test-only"

    async def send(identity, tool, **arguments):
        item = {"message_id": identity, "kind": "call", "tool": tool, "args": arguments}
        await relay.process(op, session, item, deadline(item))
        ack, reply = session.calls[-2:]
        assert ack == ("endpoint_inbox_ack", {"message_id": identity})
        assert reply[0] == "endpoint_reply" and reply[1]["message_id"] == identity
        return reply[1]

    assert (await send("1", "describe"))["output"]["contract"] == "operator"
    assert (await send("2", "start_session", **args))["output"]["accepted"]
    payload = {"event_id": "event", "kind": "tick", "payload": {}, "virtual_now": time}
    first = await send("3", "deliver", **payload)
    assert first == await send("3", "deliver", **payload)
    assert (await send("4", "deliver", **payload))["output"] == first["output"]
    assert (await send("5", "status"))["output"]["state"] == "working"
    assert (await send("6", "stop", stop_id="end", reason="done", virtual_now=time))[
        "output"
    ]["stopped"]
    assert (await send("7", "deliver"))["error"]["code"] == "invalid_arguments"
    assert (await send("8", "unknown"))["error"]["code"] == "invalid_request"
    async with db.connect() as c:
        assert await c.scalar(select(func.count()).select_from(events)) == 1
    assert "test-only" not in str(session.calls)


async def test_reconnect(operator, monkeypatch):
    relay = Relay("https://relay.invalid", "dummy")
    replies = Session()
    connected = []
    reached = asyncio.Event()

    class Poll:
        async def call_tool(self, name, arguments):
            assert (name, arguments) == ("endpoint_inbox_next", {"wait_s": 20})
            if len(connected) == 2:
                raise TimeoutError()
            reached.set()
            await asyncio.Event().wait()

    @asynccontextmanager
    async def connect():
        connected.append(1)
        yield Poll() if len(connected) % 2 else replies

    monkeypatch.setattr(relay, "connect", connect)
    job = asyncio.create_task(relay.serve(operator))
    await asyncio.wait_for(reached.wait(), 3)
    assert len(connected) == 4
    job.cancel()
    with pytest.raises(asyncio.CancelledError):
        await job


async def test_deadline_ack(operator, monkeypatch):
    relay = Relay("https://relay.invalid", "dummy")
    session = Session()
    item = {"kind": "call", "tool": "status", "message_id": "x", "deadline_ms": 200}
    session.acked = False
    await relay.process(operator, session, item, deadline(item))
    assert len(session.calls) == 1
    session.acked = True
    monkeypatch.setattr(operator, "status", asyncio.Event().wait)
    await relay.process(operator, session, item, deadline(item))
    assert session.calls[-1][1]["error"]["code"] == "internal_error"
    with pytest.raises(ToolError):
        decode(CallToolResult(content=[], isError=True))
    assert decode(CallToolResult(content=[], structuredContent={"ok": True})) == {
        "ok": True
    }


async def test_relay_lifespan(db, monkeypatch, start):
    from unittest.mock import AsyncMock

    monkeypatch.setattr("devpilot.main.discover_pending", AsyncMock())
    from devpilot.integrations import Bindings
    from devpilot.main import create_app
    from devpilot.persistence.models import sessions
    from devpilot.persistence.repositories import get

    monkeypatch.setenv("TRANSPORT", "relay")
    monkeypatch.setenv("RELAY_URL", "https://relay.invalid")
    monkeypatch.setenv("WEEK3_RELAY_KEY", "fixture")
    monkeypatch.setenv("PUBLIC_ENDPOINT", "true")
    ready = asyncio.Event()
    stopped = asyncio.Event()

    async def run(self, operator):
        try:
            assert (await operator.start(start))["accepted"]
            ready.set()
            await asyncio.Event().wait()
        finally:
            stopped.set()

    monkeypatch.setattr(Relay, "serve", run)
    bindings = Bindings()
    app = create_app(bindings)
    async with app.router.lifespan_context(app):
        await asyncio.wait_for(ready.wait(), 3)
        assert app.state.executor.gateway.bindings is bindings
        async with db.connect() as c:
            assert (await get(c, sessions, "run")).business
    assert stopped.is_set()


async def test_wire_lifecycle(monkeypatch):
    import httpx

    from devpilot.communication import relay

    real = httpx.AsyncClient
    calls = []

    async def reply(request):
        assert request.headers["authorization"] == "Bearer fixture"
        if request.method == "DELETE":
            return httpx.Response(204)
        data = json.loads(request.content)
        calls.append(data["method"])
        if data["method"] == "notifications/initialized":
            return httpx.Response(202)
        if data["method"] == "tools/list":
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": data["id"],
                    "result": {
                        "tools": [
                            {
                                "name": name,
                                "inputSchema": {
                                    "type": "object",
                                    "required": [
                                        "wait_s"
                                        if name == "endpoint_inbox_next"
                                        else "message_id"
                                    ],
                                },
                            }
                            for name in (
                                "endpoint_inbox_next",
                                "endpoint_inbox_ack",
                                "endpoint_reply",
                            )
                        ]
                    },
                },
            )
        if data["method"] == "initialize":
            result = {
                "protocolVersion": data["params"]["protocolVersion"],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "mock", "version": "1"},
            }
        else:
            assert data["params"]["name"] == "endpoint_inbox_next" and data["params"][
                "arguments"
            ] == {"wait_s": 20}
            result = {"content": [], "structuredContent": {"item": None}}
        return httpx.Response(
            200, json={"jsonrpc": "2.0", "id": data["id"], "result": result}
        )

    monkeypatch.setattr(
        relay.httpx,
        "AsyncClient",
        lambda **kw: real(transport=httpx.MockTransport(reply), **kw),
    )
    client = Relay("https://relay.invalid", "fixture")
    async with client.connect() as session:
        assert await client.call(session, "endpoint_inbox_next", wait_s=20) == {
            "item": None
        }
    assert [m for m in calls if m != "tools/list"] == [
        "initialize",
        "notifications/initialized",
        "tools/call",
    ]


async def test_invalid_relay_schema_blocks_ack():
    from jsonschema import ValidationError

    relay = Relay("https://relay.invalid", "fixture")
    session = Session()
    relay.schemas[session] = {
        "endpoint_inbox_ack": {"type": "object", "required": ["message_id"]}
    }
    with pytest.raises(ValidationError):
        await relay.call(session, "endpoint_inbox_ack", wrong="bad")
    assert session.calls == []


@pytest.mark.parametrize("internal", [False, True])
async def test_safe_validation_diagnostics(db, start, caplog, monkeypatch, internal):
    from devpilot.communication.operator_contract import Start
    from devpilot.persistence.models import audit, sessions

    op = Operator(db, Fernet(Fernet.generate_key()))
    session = Session()
    relay = Relay("https://relay.invalid", "private-relay")
    args = start.model_dump(mode="json")
    args["world"]["operator_token"] = "private-operator"
    args["brief"] = {
        "api_key": "private-key",
        "notes": ["private-notes"],
        "private-relay": "redact",
    }

    async def broken(value):
        Start.model_validate({"run_id": "private-secret value"})

    if internal:
        monkeypatch.setattr(op, "start", broken)
    else:
        args["world"]["expires_at"] = "private-invalid"
    item = {
        "kind": "call",
        "tool": "start_session",
        "message_id": "msg-7",
        "args": args,
    }
    await relay.process(op, session, item, deadline(item))
    assert session.calls[-1][1]["error"]["code"] == (
        "internal_error" if internal else "invalid_arguments"
    )
    async with db.connect() as c:
        assert not await c.scalar(select(sessions.c.id))
        report = await c.scalar(
            select(audit.c.body).where(audit.c.kind == "relay.validation")
        )
        from devpilot.communication.export import export

        assert (await export(c))["validation"] == [report]
    assert report["stage"] == ("operator" if internal else "contract")
    assert report["tool"] == "start_session" and report["message_id"] == "msg-7"
    assert report["structure"]["brief"]["notes"] == ["str"]
    assert report["errors"][0]["loc"] == (
        ["run_id"] if internal else ["world", "expires_at"]
    )
    assert all(set(e) == {"loc", "type"} for e in report["errors"])
    assert "relay.validation" in caplog.text
    assert "private-" not in caplog.text + str(report) + str(session.calls)


@pytest.mark.parametrize("tool", ["deliver", "stop"])
async def test_stale_relay_run(operator, start, tool):
    relay = Relay("https://relay.invalid", "fixture")
    session = Session()
    args = (
        {"event_id": "late", "kind": "tick", "payload": {}}
        if tool == "deliver"
        else {"stop_id": "late", "reason": "done"}
    )
    args["virtual_now"] = start.virtual_now.isoformat()
    item = {
        "kind": "call",
        "tool": tool,
        "message_id": "late",
        "run_id": "previous",
        "args": args,
    }
    await relay.process(operator, session, item, deadline(item))
    assert session.calls[-1][1]["error"]["code"] == "invalid_request"
    assert await operator.status() == {"state": "idle"}


async def test_debug_relay_two_views(db, start, monkeypatch, caplog):
    from copy import deepcopy

    from devpilot.communication.relay import debug_log

    monkeypatch.delenv("DEBUG_RELAY", raising=False)
    debug_log("incoming", {"probe": "disabled"}, "")
    assert "disabled" not in caplog.text
    monkeypatch.setenv("DEBUG_RELAY", "true")
    relay = Relay("https://relay.invalid", "relay-value")
    operator = Operator(db, Fernet(Fernet.generate_key()))
    args = start.model_dump(mode="json")
    args.pop("run_id")
    args["world"].update(
        operator_token="operator-value",
        mcp_url="https://user:pass@world.invalid:8443/mcp?x=1&api%5Fkey=query-value&x=2",
    )
    args["brief"] = {
        "default": 0,
        "examples": [False, 4],
        "api_key": "",
        "secret": None,
        "Authorization": "Bearer header-value",
        "relayKey": "relay-value",
        "LLM_PAID_TUTOR_KEY": "tutor-value",
    }
    item = {
        "kind": "call",
        "message_id": "m-debug",
        "run_id": "run",
        "tool": "start_session",
        "args": args,
    }
    original = deepcopy(item)
    done = asyncio.Event()
    inbox = [item]

    @asynccontextmanager
    async def connect():
        yield Session()

    async def call(session, name, **kwargs):
        if name == "endpoint_inbox_next":
            if inbox:
                return {"item": inbox.pop()}
            await asyncio.Event().wait()
        if name == "endpoint_reply":
            assert kwargs["output"]["accepted"] is False  # URL contains userinfo.
            done.set()
        return {"acked": True}

    monkeypatch.setattr(relay, "connect", connect)
    monkeypatch.setattr(relay, "call", call)
    job = asyncio.create_task(relay.serve(operator))
    try:
        await asyncio.wait_for(done.wait(), 3)
    finally:
        job.cancel()
        with pytest.raises(asyncio.CancelledError):
            await job
    assert item == original
    logs = [
        r.getMessage().split("\n", 1)
        for r in caplog.records
        if r.getMessage().startswith(("relay.incoming", "relay.start_session.args"))
    ]
    assert [r[0] for r in logs] == ["relay.incoming", "relay.start_session.args"]
    before, after = [json.loads(r[1]) for r in logs]
    assert before["message_id"] == "m-debug" and "run_id" not in before["args"]
    assert after == before["args"] | {"run_id": "run"}
    assert (
        after["world"]["mcp_url"]
        == "https://world.invalid:8443/mcp?x=1&api%5Fkey=[redacted]&x=2"
    )
    assert after["world"]["operator_token"] == "[redacted]"
    assert after["brief"] == {
        **args["brief"],
        "Authorization": "[redacted]",
        "relayKey": "[redacted]",
        "LLM_PAID_TUTOR_KEY": "[redacted]",
    }
    assert "user:pass" not in caplog.text and "-value" not in caplog.text


async def test_synthetic_start_relay(db, synthetic_start):
    operator = Operator(db, Fernet(Fernet.generate_key()))
    relay = Relay("https://relay.invalid", "fixture")
    session = Session()
    item = {
        "message_id": "probe",
        "kind": "call",
        "tool": "start_session",
        "run_id": None,
        "args": synthetic_start,
    }
    await relay.process(operator, session, item, deadline(item))
    assert session.calls[-1] == (
        "endpoint_reply",
        {
            "message_id": "probe",
            "output": {
                "accepted": False,
                "message": "Invalid or incomplete world credentials",
            },
        },
    )


async def test_relay_stage_logs(db, start, caplog, monkeypatch):
    import logging

    caplog.set_level(logging.INFO, logger="devpilot")
    monkeypatch.setenv("DEBUG_RELAY", "false")
    relay = Relay("https://relay.invalid", "sensitive-relay")
    op = Operator(db, Fernet(Fernet.generate_key()))
    session = Session()
    args = start.model_dump(mode="json")
    args["brief"] = "private-customer"
    args["world"]["operator_token"] = "sensitive-operator"
    item = {
        "kind": "call",
        "tool": "start_session",
        "args": args,
        "message_id": "trace",
    }
    await relay.process(op, session, item, deadline(item))
    messages = [r.getMessage() for r in caplog.records]
    stages = [
        "relay.ack.attempt",
        "relay.ack.result",
        "relay.handler.start",
        "session.state_lock.start",
        "world.hostname.checked",
        "session.insert.complete",
        "session.transaction.commit",
        "session.accepted",
        "relay.handler.complete",
        "relay.reply.attempt",
        "relay.reply.result",
        "relay.request.end",
    ]
    indexes = [
        next(i for i, m in enumerate(messages) if m.startswith(stage + " "))
        for stage in stages
    ]
    assert indexes == sorted(indexes)
    completion = json.loads(messages[indexes[-4]].split(" ", 1)[1])
    assert completion["message_id"] == "trace" and completion["run_id"] == "run"
    assert (
        completion["accepted"]
        and completion["remaining_ms"] > 0
        and completion["duration_ms"] >= 0
    )
    assert "sensitive-" not in caplog.text and "private-customer" not in caplog.text


@pytest.mark.parametrize("stage", ["ack", "handler", "reply"])
async def test_timeout_stage(operator, monkeypatch, caplog, stage):
    relay = Relay("https://relay.invalid", "dummy")
    item = {"message_id": "msg", "tool": "status", "kind": "call"}

    async def timeout():
        raise TimeoutError("Authorization: Bearer hidden-value")

    async def call(session, name, **kwargs):
        if (stage == "ack" and name == "endpoint_inbox_ack") or (
            stage == "reply" and name == "endpoint_reply"
        ):
            await timeout()
        return {"acked": True}

    if stage == "handler":
        monkeypatch.setattr(operator, "status", timeout)
    monkeypatch.setattr(relay, "call", call)
    await relay.process(operator, Session(), item, deadline(item))
    assert f'"stage":"{stage}"' in caplog.text
    assert '"exception":"TimeoutError"' in caplog.text
    assert "hidden-value" not in caplog.text


@pytest.mark.parametrize(
    "change,reason",
    [
        ({"tool": "other"}, "Unknown tool"),
        ({"args": {"unexpected": "hidden-value"}}, "Unexpected arguments"),
        ({"kind": "other"}, "Unsupported message kind"),
        (
            {
                "tool": "stop",
                "args": {
                    "stop_id": "stop",
                    "reason": "hidden-value",
                    "virtual_now": "2026-01-05T08:00:00Z",
                },
                "run_id": "previous",
            },
            "Mismatched run",
        ),
    ],
)
async def test_invalid_request_reason(operator, caplog, change, reason):
    item = {"message_id": "msg", "tool": "status", "kind": "call"} | change
    session = Session()
    await Relay("https://relay.invalid", "dummy").process(
        operator, session, item, deadline(item)
    )
    assert session.calls[-1][1]["error"]["code"] == "invalid_request"
    assert "relay.invalid_request" in caplog.text and reason in caplog.text
    assert "hidden-value" not in caplog.text


async def test_missing_kind_diagnostic(operator, caplog):
    relay = Relay("https://relay.invalid", "dummy")
    session = Session()
    item = {
        "message_id": "missing-kind",
        "tool": "deliver",
        "args": {"text": "private-text"},
    }
    await relay.process(operator, session, item, deadline(item))
    assert session.calls[-1][1]["error"]["code"] == "invalid_request"
    assert "missing_kind" in caplog.text and "KeyError" in caplog.text
    assert "private-text" not in caplog.text


async def test_interrupted_handler_reports_stage(operator, caplog, monkeypatch):
    relay = Relay("https://relay.invalid", "dummy")
    item = {"message_id": "cancelled", "tool": "status", "kind": "call"}
    entered = asyncio.Event()

    async def blocked():
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(operator, "status", blocked)
    job = asyncio.create_task(relay.process(operator, Session(), item, deadline(item)))
    await asyncio.wait_for(entered.wait(), 2)
    job.cancel()
    with pytest.raises(asyncio.CancelledError):
        await job
    assert (
        "relay.request.cancelled" in caplog.text and '"stage":"handler"' in caplog.text
    )


async def test_practice_session_then_mail(db, start, registry, monkeypatch, caplog):
    from pydantic import SecretStr, ValidationError

    from devpilot.communication.export import export
    from devpilot.communication.operator_contract import Start
    from devpilot.communication.relay import debug_log
    from devpilot.control.action_gateway import Gateway
    from devpilot.domain.tasks import Task
    from devpilot.persistence.models import audit, sessions
    from devpilot.persistence.repositories import get
    from devpilot.runtime.context import scoped

    monkeypatch.setenv("DEBUG_RELAY", "true")
    cipher = Fernet(Fernet.generate_key())
    operator = Operator(db, cipher)
    relay = Relay("https://relay.invalid", "fixture")
    session = Session()
    args = start.model_dump(mode="json")
    webhook = {
        "inbound_url": "https://inbound.invalid/private-route",
        "inbound_secret": "private-inbound-value",
        "webhook_secret": "private-webhook-value",
    }
    args["world"].update(webhook, operator_token="private-operator-value")
    parsed = Start.model_validate(args)
    assert isinstance(parsed.world.inbound_secret, SecretStr)
    assert isinstance(parsed.world.webhook_secret, SecretStr)
    with pytest.raises(ValidationError) as invalid:
        Start.model_validate({**args, "world": {**args["world"], "unknown": 1}})
    assert invalid.value.errors()[0]["type"] == "extra_forbidden"

    async def send(mid, tool, arguments):
        item = {
            "kind": "call",
            "run_id": start.run_id,
            "message_id": mid,
            "tool": tool,
            "args": arguments,
        }
        debug_log("incoming", item, "fixture")
        await relay.process(operator, session, item, deadline(item))
        return session.calls[-1][1]["output"]

    assert await send("start", "start_session", args) == {"accepted": True}
    assert await send("retry", "start_session", args) == {"accepted": True}
    mail = {
        "event_id": "mail-1",
        "kind": "mail.received",
        "virtual_now": args["virtual_now"],
        "payload": {},
    }
    receipt = await send("mail", "deliver", mail)
    assert receipt["status"] == "deferred"
    async with db.begin() as c:
        run = await get(c, sessions, start.run_id)
        assert set(run.body["world"]) == {"mcp_url", "expires_at"}
        assert cipher.decrypt(run.credential) == b"private-operator-value"
        event = await get(c, events, "mail-1")
        assert (event.run_id, event.kind, event.status) == (
            start.run_id,
            "mail.received",
            "queued",
        )
        task = Task(run_id=start.run_id, agent="lead", objective="Review pipeline")
        context = await scoped(c, Gateway(db, registry), task)
        diagnostics = await export(c, start.run_id)
        records = (await c.scalars(select(audit.c.body))).all()
    output = str((run.body, context, diagnostics, records, caplog.text, session.calls))
    assert "private-operator-value" not in output
    for name, value in webhook.items():
        assert name not in output and value not in output


async def test_reused_relay_identity(operator, start):
    relay = Relay("https://relay.invalid", "dummy")
    session = Session()

    async def send(run, tool, args):
        item = {
            "kind": "call",
            "message_id": "same-" + tool,
            "run_id": run,
            "tool": tool,
            "args": args | {"virtual_now": start.virtual_now.isoformat()},
        }
        await relay.process(operator, session, item, deadline(item))
        return session.calls[-1][1]

    stop = {"stop_id": "same", "reason": "done"}
    event = {"event_id": "same", "kind": "tick", "payload": {}}
    assert (await send(start.run_id, "deliver", event))["output"]["status"] == "deferred"
    assert (await send(start.run_id, "stop", stop))["output"]["stopped"]
    assert (await operator.start(start.model_copy(update={"run_id": "next"})))["accepted"]
    assert (await send(None, "stop", stop))["error"]["code"] == "invalid_request"
    assert (await send(start.run_id, "stop", stop))["output"]["stopped"]
    assert await operator.status() == {"state": "idle"}
    result = await send("next", "deliver", event | {"kind": "unknown"})
    assert result["output"]["event_id"] == "same"
    assert result["output"]["status"] == "ignored"
    assert (await send("next", "stop", stop))["output"]["stopped"]
    assert await operator.status() == {"state": "stopped"}


async def test_nested_wire_usage(operator, monkeypatch):
    from devpilot.communication.operator_server import server

    async def status():
        return {"state": "working", "usage": {"cost_usd": 0.001, "detail": [2, 1.25]}}

    monkeypatch.setattr(operator, "status", status)
    expected = {"state": "working", "usage": {"detail": [2, "1.25"]}}
    _, structured = await server(operator).call_tool("status", {})
    assert structured == expected
    relay = Relay("https://relay.invalid", "dummy")
    session = Session()
    item = {"kind": "call", "message_id": "float-check", "tool": "status"}
    for _ in range(2):
        await relay.process(operator, session, item, deadline(item))
        assert session.calls[-1][1]["output"] == expected
