# DevPilot

Phase 5C of the TRP2 operator agent. One Python process serves the operator MCP endpoint, coordinates LangGraph tasks and runs a virtual-time heartbeat. PostgreSQL holds operational state and graph checkpoints.

## Run locally

Docker Compose is the only host prerequisite. For a private local run, copy `.env.example` to `.env` and choose a unique alphanumeric PostgreSQL password before creating the database volume. Keep the endpoint on loopback.

```sh
docker compose up --build -d
docker compose logs -f operator
```

Connect a Streamable HTTP MCP client to `http://127.0.0.1:8000/mcp`. Call `describe` and `status` without arguments. The endpoint also exposes `start_session`, `deliver` and `stop`. HTTP and deterministic inference are the local defaults. Relay and LiteLLM configuration are documented in the implementation notes. See [autonomous market operations](docs/implementation-phase-5c.md) for live deployment, supported response formats, approval safeguards and remaining compatibility limits.

## Model configuration

See [LiteLLM deployments and budgets](docs/model-routing.md) for per-agent preferences and the tutor registry. Check deployment readiness offline without starting the operator or database.

```sh
docker compose run --build --rm --no-deps --entrypoint python operator -m devpilot.models.smoke --list
```

## Test in isolation

```sh
docker compose -p devpilotverify -f docker-compose.yml -f docker-compose.test.yml run --build --rm operator
```

This command starts a separate PostgreSQL test database, applies migrations and runs pytest in the container. The test fixtures truncate application tables in the dedicated test database. Never point tests at operational data. To stop containers while retaining application state, use `docker compose -p devpilotverify -f docker-compose.yml -f docker-compose.test.yml down`.

See [contract diagnostics and market gaps](docs/implementation-phase-5a.md), [agent workflows](docs/implementation-phase-4.md), [transport notes](docs/implementation-phase-3.md), [architecture](docs/architecture.md) and [incident walkthroughs](docs/scenario-walkthroughs.md).

## Operational logs

Set `LOG_LEVEL=INFO` and `DEBUG_RELAY=false` in the local .env for normal operation. Supported levels are DEBUG, INFO, WARNING and ERROR. INFO shows the relay and business lifecycle. Empty inbox polls appear only at DEBUG. DEBUG alone never enables payload dumps. DEBUG_RELAY is a separate opt-in for sanitized relay diagnostics at WARNING severity. Delivery arguments are reduced to field types. Start arguments can include private business data, so leave detailed logging off outside a controlled check. Do not publish raw logs.

Compose reads environment changes when the operator is recreated. In relay mode starting the container immediately connects to the configured endpoint. Only do this when ready to connect.

```sh
LOG_LEVEL=INFO DEBUG_RELAY=false docker compose up -d --build --force-recreate operator
docker compose logs --since 15m -f operator
```

For a timeout, follow one message_id from relay.received through acknowledgment, slot acquisition, ledger lock, handler, commit and reply. duration_ms measures elapsed request processing time. remaining_ms measures the time left on the existing relay deadline. Both use the event loop clock. relay.reply.result describes completion of the MCP call. It does not certify that the market accepted a business operation.

- A gap between relay.ledger.lock and relay.ledger.lookup points to the database lock. A cached handler result skips dispatch.
- For start_session, look for session.state_lock, session.ledger, world.hostname.checked, session.insert, session.business, session.activate and session.transaction.commit. Only session.accepted confirms the transaction returned successfully. Earlier audit events can precede rollback.
- relay.invalid_request records the exception class, safe reason and source location. Compare event.run_mismatch or session.stop_run_mismatch with the last accepted run. An absent active run can explain follow-on errors. Do not infer the original timeout cause from this alone.
- Correlate run_id, event_id, task_id, agent_id, request_id, action_id and approval_id across the scheduler, graph, model attempts and gateway. Model usage indicates whether it is estimated. Unknown prices stay null.

The application logs selected metadata and avoids exception text, raw model prompts, customer message bodies and world tool arguments. Keep logs local and treat identifiers as sensitive.
