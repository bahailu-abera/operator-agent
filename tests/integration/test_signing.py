import secrets
from base64 import b64encode
from datetime import timedelta

import httpx
from standardwebhooks.webhooks import Webhook
from starlette.requests import Request
from starlette.responses import Response

from devpilot.communication.signing import Signed
from devpilot.domain import now


async def test_signed_body_timestamp_and_duplicate(db):
    secret = "whsec_" + b64encode(secrets.token_bytes(32)).decode()
    raw = '{"event": 1}'

    async def echo(scope, receive, send):
        payload = await Request(scope, receive).body()
        await Response(payload)(scope, receive, send)

    def signed(t):
        return {
            "webhook-id": "fixture",
            "webhook-timestamp": str(int(t.timestamp())),
            "webhook-signature": Webhook(secret).sign("fixture", t, raw),
        }

    transport = httpx.ASGITransport(app=Signed(echo, db, secret))
    async with httpx.AsyncClient(
        transport=transport, base_url="https://localhost"
    ) as client:
        headers = signed(now())
        assert (
            await client.post("/", headers=headers, content=raw + " ")
        ).status_code == 401
        assert (
            await client.post(
                "/", headers=signed(now() - timedelta(minutes=6)), content=raw
            )
        ).status_code == 401
        assert (await client.post("/", headers=headers, content=raw)).text == raw
        assert (await client.post("/", headers=headers, content=raw)).status_code == 409
