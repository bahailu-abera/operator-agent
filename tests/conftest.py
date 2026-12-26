import os
import shutil
from datetime import timedelta

import pytest
import yaml
from cryptography.fernet import Fernet
from sqlalchemy import text

from devpilot.communication.operator_contract import Start
from devpilot.domain import now
from devpilot.persistence.database import database
from devpilot.runtime.registry import Registry
from devpilot.runtime.session import Operator
from devpilot.settings import ROOT


@pytest.fixture
def registry(tmp_path):
    for folder in ["config", "prompts"]:
        shutil.copytree(ROOT / folder, tmp_path / folder)
    owner = tmp_path / "config/owner.yaml"
    data = yaml.safe_load(owner.read_text())
    data.update(
        approved_templates={"reviewed": "Approved amount {amount}"},
        approved_prices_cents=[15000],
    )
    owner.write_text(yaml.safe_dump(data))
    return Registry(tmp_path)


@pytest.fixture
async def db():
    url = os.environ.get("DATABASE_URL", "")
    if not url.endswith("/devpilot_test"):
        pytest.skip("Only the isolated devpilot_test database may be reset")
    engine = database(url)
    try:
        async with engine.begin() as c:
            await c.execute(
                text(
                    "TRUNCATE model_results,prospects,pipeline_events,memory_entries,operator_sessions,incoming_requests,events,tasks,scheduled_jobs,approval_requests,approval_decisions,action_ledger,audit_events,consent,webhook_receipts"
                )
            )
            if await c.scalar(text("SELECT to_regclass('public.checkpoints')")):
                await c.execute(
                    text("TRUNCATE checkpoints,checkpoint_blobs,checkpoint_writes")
                )
            await c.execute(text("UPDATE system_state SET active=NULL, stopped=false"))
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture
def start(monkeypatch):
    monkeypatch.setenv("WORLD_HOSTS", "world.invalid")
    return Start(
        run_id="run",
        client_name="sandbox",
        brief={},
        goal={"text": "Calls", "measure": 10},
        world={
            "mcp_url": "https://world.invalid/mcp",
            "operator_token": "test-only",
            "expires_at": now() + timedelta(hours=1),
        },
        virtual_now=now(),
    )


@pytest.fixture
def synthetic_start():
    timestamp = "2026-01-05T08:00:00+00:00"
    return {
        "run_id": "check-run_id",
        "client_name": "check-client_name",
        "brief": "check-brief",
        "goal": {"text": "check-text", "measure": "check-measure"},
        "world": {"mcp_url": "invalid HTTP URL", "expires_at": timestamp},
        "virtual_now": timestamp,
    }


@pytest.fixture
async def operator(db, start):
    op = Operator(db, Fernet(Fernet.generate_key()))
    assert await op.start(start) == {"accepted": True}
    return op
