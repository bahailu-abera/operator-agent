"""Fictional, in-process test bindings. No external contract implied."""

import yaml

from devpilot.business.consent import key, set_eligibility
from devpilot.business.pipeline import transition
from devpilot.business.prospects import discover
from devpilot.control.approvals import decide
from devpilot.domain.approvals import ApprovalDecision
from devpilot.persistence.models import prospects
from devpilot.persistence.repositories import get


class World:
    def __init__(self, registry):
        self.accepted = {}
        self.fail = set()
        self.adapters = {
            kind: self.effect for kind in ("send", "quote", "order", "book", "monitor")
        }
        self.bindings = {
            "tick": self.directory,
            "call.updated": self.call_completed,
            "mail.received": self.reply,
            "delivery.updated": self.signed,
        }
        for filename in ("owner", "products"):
            path = registry.root / f"config/{filename}.yaml"
            data = yaml.safe_load(path.read_text())
            if filename == "owner":
                data["approved_templates"]["hello"] = (
                    "Hello {name}, can we discuss {need}?"
                )
                data["approved_discounts_cents"] = [3000]
            else:
                data["products"]["harness"]["evidence"] = {"coverage": "fixture-1"}
            path.write_text(yaml.safe_dump(data))

    async def facts(self, run_id, recipient):
        if recipient != "omar":
            raise LookupError
        return dict(
            source="directory-1",
            company="Loompath",
            name="Omar",
            need="scanner defects",
            authority="Founder",
            budget_path="quarterly budget",
            fit="harness",
        )

    async def directory(self, c, run, row):
        if not await get(c, prospects, key(run.id, "omar")):
            await discover(c, run, "omar", self)
            await set_eligibility(c, run, "omar", True, "fixture-opt-in")

    async def effect(self, a, key):
        if key not in self.accepted:
            self.accepted[key] = a
            if a.kind in self.fail:
                raise TimeoutError
        return "delivered" if a.kind == "monitor" else "receipt-" + key

    async def reply(self, c, run, row):
        p = await get(c, prospects, key(run.id, "omar"))
        if row.body.get("optout"):
            await set_eligibility(c, run, "omar", False, row.id)
        await transition(
            c,
            run,
            "omar",
            "engaged" if p.status == "contacted" else p.status,
            row.id,
            message=row.body["text"],
        )
        return "omar"

    async def call_completed(self, c, run, row):
        await transition(c, run, "omar", "call_completed", row.id)

    async def signed(self, c, run, row):
        await transition(
            c,
            run,
            "omar",
            "pilot_proposed",
            row.id,
            signed_scope="scope-1",
            requirements=["scanner fixture"],
            signed_amount=12000,
        )
        return "omar"

    async def approve(self, db, rid):
        await decide(db, ApprovalDecision(request_id=rid, status="approved"))
