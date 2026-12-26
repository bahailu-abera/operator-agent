from langgraph.types import interrupt

from devpilot.control.approvals import request
from devpilot.control.policy import digest
from devpilot.domain.actions import ActionProposal, ActionResult
from devpilot.domain.agents import AgentContext
from devpilot.domain.tasks import Task
from devpilot.observability.audit import record
from devpilot.persistence.models import tasks
from devpilot.persistence.repositories import update
from devpilot.runtime.context import scoped
from devpilot.runtime.model_provider import invoke
from devpilot.runtime.tasks import finish


class Nodes:
    def __init__(self, gateway, provider):
        self.gateway, self.provider = gateway, provider
        self.db, self.registry = gateway.db, gateway.registry

    def load(self, s):
        task = Task.model_validate(s["task"])
        self.registry.agents[task.agent]
        return {"index": s.get("index", 0)}

    def validate(self, s):
        t = Task.model_validate(s["task"])
        a = ActionProposal.model_validate(s["proposal"])
        return {
            "action_id": digest(t.run_id, t.id, s["index"]),
            "proposal": a.model_dump(),
        }

    async def policy(self, s):
        t = Task.model_validate(s["task"])
        async with self.db.begin() as c:
            d, fp = await self.gateway.inspect(
                c, t, s["action_id"], ActionProposal.model_validate(s["proposal"])
            )
            if (
                s.get("request_id")
                and s["request_id"] == s.get("digest")
                and fp != s["digest"]
            ):
                from devpilot.control.policy import decision

                d = decision("NEVER", "Approved content changed")
            await record(
                c,
                t.run_id,
                "policy",
                agent=t.agent,
                task=t.id,
                action=s["action_id"],
                decision=d.model_dump(),
            )
        return {"policy": d.model_dump(), "digest": fp}

    async def approval(self, s):
        t = Task.model_validate(s["task"])
        rid = await request(
            self.db, t.run_id, s["action_id"], s["digest"], s["proposal"]
        )
        async with self.db.begin() as c:
            await update(c, tasks, t.id, request_id=rid)
        await self.gateway.submit_approval(t, rid)
        return {"request_id": rid}

    def pause(self, s):
        answer = interrupt({"request_id": s["request_id"]})
        if answer != s["request_id"]:
            raise ValueError("Wrong request")
        return {"request_id": answer}

    async def execute(self, s):
        r = await self.gateway.execute(
            Task.model_validate(s["task"]),
            s["action_id"],
            ActionProposal.model_validate(s["proposal"]),
        )
        return {"result": r.model_dump(mode="json")}

    def block(self, s):
        reason = s["policy"]["reason"]
        return {
            "result": ActionResult(
                id=s["action_id"],
                status="rejected" if reason == "Rejected" else "blocked",
                detail=reason,
            ).model_dump(mode="json")
        }

    async def record(self, s):
        t = Task.model_validate(s["task"])
        index = s["index"] + 1
        ok = s["result"]["status"] == "completed"
        correction = s["result"]["detail"] in {
            "Owner extraction requires a cited verbatim observation",
            "Company research requires a cited prospect observation",
        }
        extraction = "extraction" in s["context"]["facts"]
        again = ((ok and not extraction) or correction) and index < min(
            t.step_limit, self.registry.agents[t.agent].step_limit
        )
        async with self.db.begin() as c:
            await record(
                c,
                t.run_id,
                "action.result",
                task=t.id,
                agent=t.agent,
                result=s["result"],
            )
            if not again:
                await finish(
                    c,
                    t,
                    "completed" if ok else "blocked",
                    s["result"] | {"evidence": s["proposal"]["evidence"]},
                )
        return {"index": index, "again": again, "request_id": None}

    async def finish(self, s):
        t = Task.model_validate(s["task"])
        blocked = s["terminal"] == "block"
        result = s.get("result", {}) | {
            "summary": s["summary"],
            "evidence": t.refs + [digest(t.run_id, t.id, i) for i in range(s["index"])],
        }
        async with self.db.begin() as c:
            await finish(c, t, "blocked" if blocked else "completed", result)
        return {"again": False}

    async def context(self, s):
        async with self.db.begin() as c:
            ctx = await scoped(c, self.gateway, Task.model_validate(s["task"]))
        if "extraction" in ctx.facts and s.get("result", {}).get("status") == "blocked":
            ctx.facts["correction"] = (
                s["result"]["detail"]
                + ". Copy the supplied evidence array exactly. No commentary."
            )
        return {"context": ctx.model_dump()}

    async def propose(self, s):
        t = Task.model_validate(s["task"])
        if s["index"] >= min(t.step_limit, self.registry.agents[t.agent].step_limit):
            raise RuntimeError("Step limit")
        d = await invoke(
            self.db,
            self.provider,
            t,
            AgentContext.model_validate(s["context"]),
            s["index"],
        )
        from devpilot.persistence.repositories import get

        async with self.db.connect() as c:
            tokens = (await get(c, tasks, t.id)).tokens
        return {
            "tokens": tokens,
            "inference_id": digest("decision", t.run_id, t.id, s["index"]),
            "proposal": d.action.model_dump() if d.action else None,
            "terminal": d.kind,
            "summary": d.summary,
        }
