"""Week 2 Streamable HTTP relay with the operator v1 handlers."""

import asyncio
import json
import logging
import os
import time
from contextlib import asynccontextmanager

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from pydantic import ValidationError
from sqlalchemy import select, text

from devpilot.control.kill_switch import state
from devpilot.control.policy import digest
from devpilot.observability.console import correlate, emit, failure, operation
from devpilot.persistence.models import sessions
from devpilot.persistence.request_ledger import once

from .diagnostics import debug_payload, error_fields, validation_report
from .operator_contract import Delivery, Start, Stop
from .operator_server import describe

log = logging.getLogger(__name__)


def debug_log(label, payload, relay_key):
    if os.getenv("DEBUG_RELAY", "").strip().lower() != "true":
        return
    try:
        if isinstance(payload, dict) and payload.get("tool") == "deliver":
            from .diagnostics import shape

            payload = {**payload, "args": shape(payload.get("args"))}
        log.warning(
            "relay.%s\n%s",
            label,
            json.dumps(debug_payload(payload, relay_key), indent=2),
        )
    except Exception:  # noqa: BLE001 - Debug output must never disrupt delivery.
        log.warning("Relay debug payload unavailable")


class ToolError(RuntimeError):
    pass


async def relay_schemas(session):
    """Check the negotiated MCP contract before polling or acknowledging."""
    required = {"endpoint_inbox_next", "endpoint_inbox_ack", "endpoint_reply"}
    schemas = {}
    cursor = None
    for _ in range(100):
        page = await session.list_tools(cursor=cursor)
        schemas.update(
            {t.name: t.inputSchema for t in page.tools if t.name in required}
        )
        cursor = page.nextCursor
        if not cursor or required == schemas.keys():
            break
    if required != schemas.keys():
        raise ToolError("Incomplete relay discovery")
    return schemas


def decode(result):
    if result.isError:
        raise ToolError("Remote MCP tool failed")
    if result.structuredContent is not None:
        return result.structuredContent
    values = []
    for part in result.content:
        if part.type != "text":
            continue
        try:
            values.append(json.loads(part.text))
        except json.JSONDecodeError:
            values.append(part.text)
    return values[0] if len(values) == 1 else values or {}


class InvalidArguments(Exception):
    def __init__(self, errors):
        self.errors = errors
        super().__init__("Contract validation failed")


def validate_args(contract, args):
    try:
        return contract.model_validate(args)
    except ValidationError as exc:
        raise InvalidArguments(error_fields(exc)) from None


async def dispatch(operator, item, relay_key=""):
    if item["kind"] == "health":
        return describe()
    args = item.get("args", {})
    if item["kind"] != "call":
        raise ValueError("Unsupported message kind")
    tool = item.get("tool")
    if tool == "describe" and not args:
        return describe()
    if tool == "status" and not args:
        return await operator.status()
    if tool == "start_session":
        if isinstance(args, dict) and item.get("run_id"):
            if args.get("run_id", item["run_id"]) != item["run_id"]:
                raise ValueError("Mismatched run")
            args = {**args, "run_id": item["run_id"]}
        debug_log("start_session.args", args, relay_key)
        return await operator.start(validate_args(Start, args))
    if tool == "deliver":
        return await operator.deliver(
            validate_args(Delivery, args), expected_run=item.get("run_id")
        )
    if tool == "stop":
        return await operator.stop(
            validate_args(Stop, args), expected_run=item.get("run_id")
        )
    raise ValueError(
        "Unexpected arguments" if tool in ("describe", "status") else "Unknown tool"
    )


def message_key(item):
    scope = item.get("run_id")
    args = item.get("args")
    if item.get("tool") == "start_session" and isinstance(args, dict):
        scope = scope or args.get("run_id")
    return digest(scope, item.get("kind"), item.get("tool"), item["message_id"])


def deadline(item):
    ms = item.get("deadline_ms")
    seconds = {"describe": 5, "status": 5, "stop": 15}.get(item.get("tool"), 60)
    if ms is not None:
        value = float(ms) / 1000
        seconds = min(seconds, value - time.time() if value > 1e9 else value)
    return asyncio.get_running_loop().time() + seconds


def metadata(item):
    args = item.get("args")
    args = args if isinstance(args, dict) else {}
    return {
        "message_id": item.get("message_id"),
        "run_id": item.get("run_id") or args.get("run_id"),
        "kind": item.get("kind"),
        "tool": item.get("tool"),
        "event_id": args.get("event_id"),
    }


class Relay:
    def __init__(self, url, key):
        parsed = httpx.URL(url)
        if not key or parsed.scheme != "https" or parsed.userinfo or parsed.query:
            raise ValueError("Invalid relay configuration")
        self.url, self._key = url, key
        self.schemas = {}
        self.pending = set()
        self.slots = asyncio.Semaphore(4)

    @asynccontextmanager
    async def connect(self):
        connection = "reply" if self.schemas else "poll"
        emit("relay.connection.attempt", connection=connection)
        async with (
            httpx.AsyncClient(
                headers={"Authorization": "Bearer " + self._key},
                timeout=60,
                trust_env=False,
                follow_redirects=False,
            ) as client,
            streamable_http_client(self.url, http_client=client) as streams,
            ClientSession(*streams[:2]) as session,
        ):
            emit("relay.connection.connected", connection=connection)
            async with asyncio.timeout(15):
                with operation("relay.initialize", connection=connection):
                    await session.initialize()
                with operation("relay.discovery", connection=connection):
                    self.schemas[session] = await relay_schemas(session)
            emit(
                "relay.connection.ready",
                tools=len(self.schemas[session]),
                connection=connection,
            )
            try:
                yield session
            finally:
                self.schemas.pop(session, None)
                emit("relay.connection.closed", connection=connection)

    async def call(self, session, name, **args):
        stage = "validate"
        try:
            async with asyncio.timeout(50 if name == "endpoint_inbox_next" else 10):
                if session in self.schemas:
                    from .world_client import WorldClient

                    WorldClient.validate(self.schemas[session][name], args)
                stage = "call"
                result = await session.call_tool(name, arguments=args)
                stage = "decode"
                return decode(result)
        except Exception as exc:
            failure("relay.tool.failed", exc, relay_tool=name, stage=stage)
            raise

    async def process(self, operator, session, item, end):
        with correlate(**metadata(item)):
            await self._process(operator, session, item, end)

    async def _process(self, operator, session, item, end):
        pending_key = message_key(item)
        mid = item["message_id"]
        start = asyncio.get_running_loop().time()
        stage = "ack"

        def timing():
            current = asyncio.get_running_loop().time()
            return {
                "duration_ms": round((current - start) * 1000),
                "remaining_ms": round((end - current) * 1000),
            }

        async def handle():
            nonlocal stage
            stage = "handler"
            emit("relay.handler.start", **timing())
            try:
                async with asyncio.timeout_at(
                    end - min(1, max(0, end - asyncio.get_running_loop().time()) / 4)
                ):
                    return {"output": await dispatch(operator, item, self._key)}
            except (InvalidArguments, ValidationError) as exc:
                from devpilot.observability.audit import record

                contract = isinstance(exc, InvalidArguments)
                report = validation_report(
                    item,
                    "contract" if contract else "operator",
                    exc.errors if contract else error_fields(exc),
                    self._key,
                )
                failure("relay.validation", exc, stage=report["stage"], **timing())
                for error in report["errors"]:
                    emit(
                        "relay.field_error",
                        level=logging.WARNING,
                        location=".".join(map(str, error["loc"])),
                        error_type=error["type"],
                    )
                # Session creation may have rolled back. Persist in the outer reply transaction.
                await record(c, "@relay", "relay.validation", **report)
                return {
                    "error": {
                        "code": "invalid_arguments" if contract else "internal_error"
                    }
                }
            except (ValueError, KeyError) as exc:
                reason = (
                    "missing_field" if isinstance(exc, KeyError) else "invalid_value"
                )
                if exc.args and exc.args[0] in (
                    "Mismatched run",
                    "Unsupported message kind",
                    "Unexpected arguments",
                    "Unknown tool",
                ):
                    reason = exc.args[0]
                if isinstance(exc, KeyError) and exc.args[0:1] in (
                    ("kind",),
                    ("tool",),
                    ("args",),
                ):
                    reason = "missing_" + exc.args[0]
                failure(
                    "relay.invalid_request", exc, stage=stage, reason=reason, **timing()
                )
                return {"error": {"code": "invalid_request"}}
            except Exception as exc:  # noqa: BLE001 - Never expose handler or transport payloads.
                failure("relay.handler.failed", exc, stage=stage, **timing())
                return {"error": {"code": "internal_error"}}

        try:
            async with asyncio.timeout_at(end):
                emit("relay.ack.attempt", **timing())
                ack = await self.call(session, "endpoint_inbox_ack", message_id=mid)
                emit("relay.ack.result", acked=bool(ack.get("acked")), **timing())
                if not ack.get("acked"):
                    emit("relay.ack.declined", level=logging.WARNING, **timing())
                    return
                stage = "handler_slot"
                emit("relay.slot.wait", **timing())
                async with self.slots, operator.db.begin() as c:
                    stage = "ledger_lock"
                    emit("relay.ledger.lock", **timing())
                    scope = item.get("run_id")
                    if not scope and item.get("tool") == "start_session":
                        args = item.get("args")
                        scope = args.get("run_id") if isinstance(args, dict) else None
                    if not scope:
                        scope = (await state(c, False)).active
                    if item.get("tool") in {"deliver", "stop"} and item.get("run_id") is None:
                        # Pin unscoped first-session compatibility calls before dispatch.
                        # Once sessions overlap in history, their origin is ambiguous.
                        other = await c.scalar(select(sessions.c.id).where(sessions.c.id != scope).limit(1))
                        item = item | {"run_id": scope if scope and not other else ""}
                    identity = digest(scope, pending_key)
                    await c.execute(
                        text("SELECT pg_advisory_xact_lock(hashtextextended(:key,1))"),
                        {"key": identity},
                    )
                    stage = "ledger_lookup"
                    emit("relay.ledger.lookup", **timing())
                    response = await once(c, "relay-v2", identity, handle)
                    output = response.get("output", {})
                    if not isinstance(output, dict):
                        output = {}
                    emit(
                        "relay.handler.complete",
                        cached=stage == "ledger_lookup",
                        error_code=response.get("error", {}).get("code"),
                        **{
                            k: output[k]
                            for k in (
                                "accepted",
                                "status",
                                "stopped",
                                "state",
                                "contract",
                                "contract_version",
                            )
                            if k in output
                        },
                        **timing(),
                    )
                    stage = "ledger_commit"
                    emit("relay.ledger.commit", **timing())
                stage = "reply"
                emit("relay.reply.attempt", **timing())
                receipt = await self.call(
                    session, "endpoint_reply", message_id=mid, **response
                )
                emit(
                    "relay.reply.result",
                    result_type=type(receipt).__name__,
                    transport_completed=True,
                    **timing(),
                )
        except asyncio.CancelledError as exc:
            failure("relay.request.cancelled", exc, stage=stage, **timing())
            raise
        except TimeoutError as exc:
            failure("relay.timeout", exc, stage=stage, **timing())
        except Exception as exc:
            failure("relay.request.failed", exc, stage=stage, **timing())
            raise
        finally:
            emit("relay.request.end", stage=stage, **timing())
            self.pending.discard(pending_key)

    async def serve(self, operator):
        delay = 1
        while True:
            stage = "connect"
            try:
                async with (
                    self.connect() as poll,
                    self.connect() as reply,
                    asyncio.TaskGroup() as group,
                ):
                    while True:
                        stage = "endpoint_inbox_next"
                        result = await self.call(poll, "endpoint_inbox_next", wait_s=20)
                        stage = "inbox_decode"
                        item = result.get("item")
                        if item is None:
                            emit("relay.poll.empty", level=logging.DEBUG)
                            delay = 1
                            continue
                        emit("relay.received", **metadata(item))
                        debug_log("incoming", item, self._key)
                        mid = message_key(item)
                        if mid in self.pending:
                            emit("relay.duplicate", **metadata(item))
                            continue
                        stage = "deadline"
                        end = deadline(item)
                        self.pending.add(mid)
                        group.create_task(self.process(operator, reply, item, end))
            except Exception as exc:  # noqa: BLE001 - Never expose handler or transport payloads.
                while isinstance(exc, BaseExceptionGroup):
                    exc = exc.exceptions[0]
                failure("relay.disconnected", exc, stage=stage)
                emit("relay.reconnect", delay_seconds=delay)
                self.pending.clear()
                await asyncio.sleep(delay)
                delay = min(30, delay * 2)
