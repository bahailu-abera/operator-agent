from pydantic import NonNegativeInt

from devpilot.domain import ID, Contract
from devpilot.runtime.registry import read
from devpilot.settings import ROOT


class Product(Contract):
    name: str
    prices_cents: list[NonNegativeInt]
    evidence: dict[ID, ID]


class Products(Contract):
    revision: ID
    products: dict[ID, Product]


class Owner(Contract):
    revision: ID
    goal: str
    approved_templates: dict[ID, str]
    approved_discounts_cents: list[NonNegativeInt]
    approved_prices_cents: list[NonNegativeInt]


class Business(Contract):
    owner: Owner
    catalog: Products

    @property
    def revision(self):
        return self.owner.revision + "/" + self.catalog.revision

    @classmethod
    def load(cls, root=ROOT):
        return cls(
            owner=read(root / "config/owner.yaml"),
            catalog=read(root / "config/products.yaml"),
        )


async def current(c, run_id, root=ROOT):
    from devpilot.persistence.models import sessions
    from devpilot.persistence.repositories import get

    row = await get(c, sessions, run_id)
    if row and row.business:
        return Business.model_validate(row.business)
    return Business.load(root)


async def publish(c, run_id, config: Business, source):
    """Caller holds the control lock and has authenticated the source."""
    from sqlalchemy import select

    from devpilot.control.policy import digest
    from devpilot.observability.audit import record
    from devpilot.persistence.models import approvals, audit, sessions
    from devpilot.persistence.repositories import get, update

    row = await get(c, sessions, run_id, True)
    if not row or row.status != "open":
        raise ValueError("Closed run")
    body = Business.model_validate(config).model_dump(mode="json")
    if row.business == body:
        return
    if row.business:
        if await c.scalar(
            select(audit.c.id)
            .where(
                audit.c.run_id == run_id,
                audit.c.kind == "business.revision",
                audit.c.body["revision"].astext == config.revision,
            )
            .limit(1)
        ):
            raise ValueError("Revision reused")
        await c.execute(
            approvals.update()
            .where(
                approvals.c.run_id == run_id,
                approvals.c.status.in_(["pending", "approved"]),
            )
            .values(status="expired")
        )
    await update(c, sessions, run_id, business=body)
    await record(
        c,
        run_id,
        "business.revision",
        source=source,
        revision=config.revision,
        digest=digest(body),
        snapshot=body,
    )
