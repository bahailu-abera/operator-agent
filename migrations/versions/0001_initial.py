"""Operator state only. The PostgreSQL saver owns checkpoint tables."""

from alembic import op

revision = "0001"
down_revision = None


def upgrade():
    for sql in (
        "operator_sessions (id text primary key,status text not null,body jsonb not null,credential bytea not null,virtual_now timestamptz not null,created_at timestamptz not null,tools jsonb)",
        "incoming_requests (id text primary key,operation text not null,response jsonb not null,created_at timestamptz not null)",
        "events (id text primary key,run_id text not null,kind text not null,status text not null,body jsonb not null,virtual_now timestamptz not null,created_at timestamptz not null)",
        "tasks (id text primary key,run_id text not null,status text not null,body jsonb not null)",
        "scheduled_jobs (id text primary key,run_id text not null,due_at timestamptz not null,status text not null,body jsonb not null)",
        "approval_requests (id text primary key,run_id text not null,digest text not null,status text not null,body jsonb not null)",
        "approval_decisions (id text primary key,request_id text unique not null,body jsonb not null)",
        "action_ledger (id text primary key,run_id text not null,digest text not null,status text not null,body jsonb not null,created_at timestamptz not null)",
        "audit_events (id text primary key,run_id text not null,kind text not null,body jsonb not null,created_at timestamptz not null)",
        "system_state (id text primary key check(id='operator'),stopped boolean not null,active text)",
        "consent (id text primary key,run_id text not null,eligible boolean not null)",
        "webhook_receipts (id text primary key,created_at timestamptz not null)",
    ):
        op.execute("CREATE TABLE " + sql)
    op.execute("INSERT INTO system_state(id,stopped) VALUES ('operator',false)")
    op.execute(
        "CREATE UNIQUE INDEX one_open_run ON operator_sessions(status) WHERE status='open'"
    )
    op.create_index("event_queue", "events", ["run_id", "status", "created_at"])
    op.create_index("job_due", "scheduled_jobs", ["run_id", "status", "due_at"])


def downgrade():
    for name in "webhook_receipts consent system_state audit_events action_ledger approval_decisions approval_requests scheduled_jobs tasks events incoming_requests operator_sessions".split():
        op.drop_table(name)
