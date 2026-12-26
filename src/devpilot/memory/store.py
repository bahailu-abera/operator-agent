"""Commit a repairable index first. Materialize files atomically after commit."""

import json
import os
from tempfile import NamedTemporaryFile

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from devpilot.control.policy import digest
from devpilot.persistence.models import notes
from devpilot.persistence.repositories import get, update
from devpilot.settings import ROOT


class MemoryStore:
    def __init__(self, root=ROOT / "data/memory"):
        self.root = root

    async def write(
        self, c, run, t, agent, scope, content, source, evidence, replaces=None
    ):
        if (
            run.id != t.run_id
            or agent.id != t.agent
            or scope not in agent.writes
            or not content
            or not source
        ):
            raise PermissionError("Unauthorized memory")
        subject = t.subject or "@run"
        if scope == "prospect" and not t.subject:
            raise PermissionError("No prospect")
        identity = digest(run.id, scope, subject, source)
        if replaces:
            if replaces == identity:
                raise ValueError("Correction requires a new source")
            await self.forget(c, t, agent, replaces, identity)
        body = dict(
            id=identity,
            run=run.id,
            scope=scope,
            subject=subject,
            content=content,
            source=source,
            evidence=evidence,
            time=run.virtual_now.isoformat(),
            author=t.agent,
            verified=False,
            replaces=replaces,
        )
        await c.execute(
            insert(notes)
            .values(
                id=identity,
                run_id=run.id,
                subject=subject,
                status="pending",
                body=body,
                created_at=run.virtual_now,
            )
            .on_conflict_do_nothing()
        )
        return identity

    async def forget(self, c, t, agent, identity, replacement=None):
        row = await get(c, notes, identity, True)
        if (
            not row
            or agent.id != t.agent
            or row.run_id != t.run_id
            or row.subject != (t.subject or "@run")
            or row.body["author"] != agent.id
            or row.body["scope"] not in agent.writes
        ):
            raise PermissionError("Unrelated memory")
        await update(
            c,
            notes,
            identity,
            status="delete",
            body={k: v for k, v in row.body.items() if k not in ("content", "evidence")}
            | {"superseded_by": replacement},
        )

    async def read(self, c, t, agent, scope):
        if agent.id != t.agent or scope not in agent.reads:
            raise PermissionError("Outside memory scope")
        q = select(notes.c.body).where(
            notes.c.run_id == t.run_id,
            notes.c.subject.in_(
                [t.subject or "@run", "@run"]
                if scope == "business"
                else [t.subject or "@run"]
            ),
            notes.c.body["scope"].astext == scope,
            notes.c.status.in_(["pending", "ready"]),
        )
        if scope == "work" or ("raw_mail" in agent.exclusions and scope == "prospect"):
            q = q.where(notes.c.body["author"].astext == agent.id)
        return (await c.scalars(q.order_by(notes.c.created_at.desc()).limit(4))).all()

    async def repair(self, c):
        q = (
            select(notes)
            .where(notes.c.status.in_(["pending", "delete"]))
            .limit(50)
            .with_for_update(skip_locked=True)
        )
        for row in (await c.execute(q)).mappings():
            folder = self.root / row.body["scope"]
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / (row.id + ".json")
            if row.status == "delete":
                path.unlink(missing_ok=True)
                await update(c, notes, row.id, status="forgotten")
            else:
                with NamedTemporaryFile(dir=folder, mode="w", delete=False) as f:
                    json.dump(row.body, f, indent=2)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(f.name, path)
                await update(c, notes, row.id, status="ready")
