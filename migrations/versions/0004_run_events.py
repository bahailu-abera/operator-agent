"""Keep wire event IDs intact across independent operator sessions."""

from alembic import op

revision = "0004"
down_revision = "0003"


def upgrade():
    op.execute("ALTER TABLE events DROP CONSTRAINT events_pkey, ADD PRIMARY KEY (run_id,id)")
    # Only persisted events establish ownership of a legacy delivery receipt.
    # A global stop receipt has no such proof and must never suppress a new stop.
    op.execute("""
        INSERT INTO incoming_requests (id, operation, response, created_at)
        SELECT 'v2:deliver:' || length(e.run_id) || ':' || e.run_id || e.id,
               r.operation, r.response, r.created_at
        FROM events e JOIN incoming_requests r ON r.id = 'deliver:' || e.id
        WHERE r.operation = 'deliver' AND r.response->>'event_id' = e.id
        ON CONFLICT DO NOTHING
    """)


def downgrade():
    # PostgreSQL refuses a downgrade if IDs overlap. Never discard history.
    op.execute("ALTER TABLE events DROP CONSTRAINT events_pkey, ADD PRIMARY KEY (id)")
