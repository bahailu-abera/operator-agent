from sqlalchemy.dialects.postgresql import insert
from standardwebhooks.webhooks import Webhook
from starlette.requests import Request
from starlette.responses import PlainTextResponse

from devpilot.domain import now
from devpilot.persistence.models import webhooks


class Signed:
    """Wrap the stateless MCP app at a public endpoint. SDK verifies ±5 minutes."""

    def __init__(self, app, db, secret):
        self.app, self.db, self.verifier = app, db, Webhook(secret)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        request = Request(scope, receive)
        body = await request.body()
        try:
            self.verifier.verify(body, dict(request.headers))
            identity = request.headers["webhook-id"]
        except Exception:
            return await PlainTextResponse("Invalid signature", 401)(
                scope, receive, send
            )
        async with self.db.begin() as c:
            stmt = (
                insert(webhooks)
                .values(id=identity, created_at=now())
                .on_conflict_do_nothing()
                .returning(webhooks.c.id)
            )
            if not await c.scalar(stmt):
                return await PlainTextResponse("Duplicate webhook", 409)(
                    scope, receive, send
                )
        sent = False

        async def replay():
            nonlocal sent
            if sent:
                return await receive()
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}

        return await self.app(scope, replay, send)
