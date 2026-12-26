from alembic import context
from sqlalchemy import create_engine

from devpilot.persistence.models import metadata
from devpilot.settings import database_url, sql_url


def migrate():
    engine = create_engine(sql_url(database_url()), hide_parameters=True)
    with engine.connect() as conn:
        context.configure(connection=conn, target_metadata=metadata)
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


migrate()
