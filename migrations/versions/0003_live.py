"""Session authority, external decisions and restartable inference."""

from alembic import op

revision = "0003"
down_revision = "0002"


def upgrade():
    op.execute("ALTER TABLE operator_sessions ADD COLUMN business jsonb")
    op.execute(
        "ALTER TABLE approval_requests ADD COLUMN external_ref text, ADD COLUMN expires_at timestamptz, ADD COLUMN submission text, ADD UNIQUE(run_id,external_ref)"
    )
    op.execute("ALTER TABLE tasks ADD COLUMN deferrals integer NOT NULL DEFAULT 0")
    op.execute(
        "CREATE TABLE model_results (id text PRIMARY KEY,run_id text NOT NULL,body jsonb NOT NULL)"
    )
    op.create_index("run_attempts", "audit_events", ["run_id", "kind"])


def downgrade():
    op.drop_index("run_attempts", table_name="audit_events")
    op.drop_table("model_results")
    op.drop_column("tasks", "deferrals")
    for col in ("external_ref", "expires_at", "submission"):
        op.drop_column("approval_requests", col)
    op.drop_column("operator_sessions", "business")
