"""Durable work, scoped notes and business history."""

from alembic import op

revision = "0002"
down_revision = "0001"


def upgrade():
    op.execute("""ALTER TABLE tasks ADD COLUMN lease timestamptz,
        ADD COLUMN result jsonb, ADD COLUMN tokens integer NOT NULL DEFAULT 0,
        ADD COLUMN request_id text""")
    op.create_index("ready_tasks", "tasks", ["run_id", "status", "lease"])
    for name in ("prospects", "pipeline_events", "memory_entries"):
        op.execute(f"""CREATE TABLE {name} (id text PRIMARY KEY, run_id text NOT NULL,
            subject text NOT NULL,status text NOT NULL,body jsonb NOT NULL,
            created_at timestamptz NOT NULL)""")
        op.create_index(name + "_scope", name, ["run_id", "subject", "created_at"])


def downgrade():
    for name in ("prospects", "pipeline_events", "memory_entries"):
        op.drop_table(name)
    op.drop_index("ready_tasks", table_name="tasks")
    for name in ("request_id", "tokens", "result", "lease"):
        op.drop_column("tasks", name)
