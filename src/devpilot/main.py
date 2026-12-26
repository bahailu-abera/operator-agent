import asyncio
import os
from contextlib import asynccontextmanager, suppress

from .communication.operator_server import server
from .communication.signing import Signed
from .communication.world_client import discover_pending
from .control.action_gateway import Gateway
from .observability.console import configure
from .persistence.checkpoints import checkpoints
from .persistence.database import database
from .runtime.executor import Executor
from .runtime.model_provider import configured
from .runtime.registry import Registry
from .runtime.scheduler import worker
from .runtime.session import Operator
from .settings import cipher, database_url


def create_app(bindings=None):
    from starlette.applications import Starlette

    from .communication.relay import Relay
    from .integrations.market import Market

    configure()
    mode = os.getenv("TRANSPORT", "http")
    if mode not in ("http", "relay"):
        raise ValueError("Invalid transport")
    relay = (
        Relay(os.environ["RELAY_URL"], os.getenv("WEEK3_RELAY_KEY"))
        if mode == "relay"
        else None
    )
    registry = Registry()
    url = database_url()
    db = database(url)
    if bindings is None:
        bindings = Market.live(db)
    key = cipher()
    operator = Operator(db, key, bindings, registry.root)
    app = Starlette() if relay else server(operator).streamable_http_app()
    original = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(app):
        try:
            async with checkpoints(url) as saver, original(app):
                app.state.executor = Executor(
                    Gateway(db, registry), configured(registry), saver
                )
                app.state.executor.gateway.bindings = bindings
                app.state.executor.gateway.cipher = key
                transport = (
                    asyncio.create_task(relay.serve(operator)) if relay else None
                )
                job = asyncio.create_task(
                    worker(
                        db,
                        lambda: discover_pending(db, key),
                        registry.settings["heartbeat_seconds"],
                        app.state.executor,
                    )
                )
                try:
                    yield
                finally:
                    job.cancel()
                    if transport:
                        transport.cancel()
                        with suppress(asyncio.CancelledError):
                            await transport
                    with suppress(asyncio.CancelledError):
                        await job
        finally:
            await db.dispose()

    app.router.lifespan_context = lifespan
    if relay:
        return app
    public = os.getenv("PUBLIC_ENDPOINT", "false").lower()
    if public not in ("false", "true"):
        raise ValueError("Invalid PUBLIC_ENDPOINT")
    if public == "true":
        if not os.getenv("WEBHOOK_SECRET"):
            raise ValueError("Missing webhook secret")
        return Signed(app, db, os.environ["WEBHOOK_SECRET"])
    return app
