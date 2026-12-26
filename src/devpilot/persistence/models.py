from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Integer,
    LargeBinary,
    MetaData,
    String,
    Table,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB

metadata = MetaData()


def table(name, *cols):
    return Table(name, metadata, Column("id", String, primary_key=True), *cols)


def col(name, t=String, nullable=False):
    return Column(name, t, nullable=nullable)


def time(name):
    return col(name, DateTime(timezone=True))


def run():
    return col("run_id")


def body():
    return col("body", JSONB)


system = table("system_state", col("stopped", Boolean), col("active", String, True))
sessions = table(
    "operator_sessions",
    col("status"),
    body(),
    col("credential", LargeBinary),
    time("virtual_now"),
    time("created_at"),
    col("tools", JSONB, True),
    col("business", JSONB, True),
)
requests = table(
    "incoming_requests", col("operation"), col("response", JSONB), time("created_at")
)
events = Table(
    "events", metadata,
    Column("id", String, primary_key=True),
    Column("run_id", String, primary_key=True),
    col("kind"),
    col("status"),
    body(),
    time("virtual_now"),
    time("created_at"),
)
tasks = table(
    "tasks",
    run(),
    col("status"),
    body(),
    col("lease", DateTime(timezone=True), True),
    col("result", JSONB, True),
    Column("tokens", Integer, server_default="0", nullable=False),
    Column("deferrals", Integer, server_default="0", nullable=False),
    col("request_id", String, True),
)
jobs = table("scheduled_jobs", run(), time("due_at"), col("status"), body())
approvals = table(
    "approval_requests",
    run(),
    col("digest"),
    col("status"),
    body(),
    col("external_ref", String, True),
    col("expires_at", DateTime(timezone=True), True),
    col("submission", String, True),
)
decisions = table(
    "approval_decisions", col("request_id"), body(), UniqueConstraint("request_id")
)
actions = table(
    "action_ledger", run(), col("digest"), col("status"), body(), time("created_at")
)
audit = table("audit_events", run(), col("kind"), body(), time("created_at"))
consent = table("consent", run(), col("eligible", Boolean))
webhooks = table("webhook_receipts", time("created_at"))


def scoped(name):
    return table(name, run(), col("subject"), col("status"), body(), time("created_at"))


prospects = scoped("prospects")
history = scoped("pipeline_events")
notes = scoped("memory_entries")
model_results = table("model_results", run(), body())
