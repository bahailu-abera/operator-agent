from sqlalchemy.ext.asyncio import create_async_engine

from devpilot.settings import sql_url


def database(url):
    return create_async_engine(
        sql_url(url),
        hide_parameters=True,
        pool_pre_ping=True,
        connect_args={"connect_timeout": 3},
    )
