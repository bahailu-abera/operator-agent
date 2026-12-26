# DevPilot Phase 1

## Scope and structure

The existing world, scenario bundles, references and design documents are unchanged. No Sim Hours action is required to run this foundation.

```text
config/agents/                 five role definitions
config/                        owner, products, model aliases, heartbeat
prompts/                       one instruction file per role
src/devpilot/
  domain/                      validated internal contracts
  communication/               MCP server, external contract, discovery, signing, relay interface
  runtime/                     registry, context, fake provider, task executor, session and event loop
  graphs/                      shared LangGraph state, nodes and routing
  control/                     policy, approvals, dispatch gateway and kill switch
  business/                    commercial configuration, eligibility and interfaces
  persistence/                 SQLAlchemy tables, transaction helpers, ledgers and saver
  integrations/                unbound provider protocols
  memory/                      scope and storage contracts
  observability/               persisted audit, trace and cost types
migrations/versions/           application database migration
tests/{unit,integration,regression}/
data/memory/  evals/           reserved for later phases
```

The Dockerfile uses Python 3.12 and frozen uv dependencies. Compose starts PostgreSQL 17, mounts prompts and configuration read-only and persists the local encryption key separately from the database. The local fallback database password is for isolated development only. Use a secret manager and TLS termination before exposing the endpoint. Keep the token key stable across restarts and back it up separately from the database.

## Start and verify

1. Copy `.env.example` to `.env` and set a unique alphanumeric POSTGRES_PASSWORD. Leave WORLD_HOSTS empty and PUBLIC_ENDPOINT false for local tests.
2. Run `docker compose up --build -d`, then `docker compose logs operator`. The entrypoint runs `alembic upgrade head`. The application lifespan separately initializes LangGraph checkpoint tables.
3. Connect a Streamable HTTP client to `http://127.0.0.1:8000/mcp`. The expected describe result is `{"contract":"operator","contract_version":"1","name":"DevPilot","version":"0.1.0"}`. A fresh operator should be idle.
4. Run `docker compose --profile test run --build --rm tests`. To run only the incident suite, append `pytest -q tests/regression`. The test service has its own disposable PostgreSQL database.
5. Stop with `docker compose --profile test down`. Retain the state and database volumes together.

## Execution and recovery decisions

- Each task uses a stable, globally unique task ID as its thread. One graph loads the agent recipe, builds a scoped view, validates a proposal and evaluates deterministic policy. The fake provider can emit a fixed sequence. Context budgets are in characters. Only goal and revision views are supplied so far. A step ceiling bounds repeated actions.
- ACT permits an internal record or bound effect. TELL also appends an owner notice to the audit stream. WAIT creates a fingerprinted request before a separate interrupt. Only trusted application code supplies an ApprovalDecision. Resume rereads consent, kill state, owner settings and product configuration. An unchanged approval cannot override NEVER. A changed fingerprint requires a new decision or blocks the proposal. Agent definitions load at startup.
- The action key identifies a task step across retries. The fingerprint also binds role configuration and exact proposal. The gateway commits a reservation before dispatch and holds the singleton control lock through the final check and bounded adapter call. Stop takes the same lock. This intentionally limits throughput in exchange for a simple single-run boundary. A timeout or abandoned reservation requires reconciliation. Checkpoints alone cannot guarantee exactly-once external effects. Distinct tasks for the same business intent will need a shared provider key in a later phase.
- Session, delivery and stop IDs are deduplicated per operation, globally across runs. The same transaction stores the event and the durable response under the control lock. The single-open-run constraint adds a second guard. A new distinct session can start after stop. A repeated start ID returns its previous response without reopening the session.
- Incoming virtual time advances monotonically. A wall-clock poll only checks for due work. The dispatcher preserves raw event payloads and marks routed events unsupported until their schemas are known. Known deliveries return deferred. Unknown kinds are ignored. Due jobs create queued tasks. No automatic model execution or commercial effect is inferred from those tasks.
- World discovery uses a valid unexpired session, a configured comma-separated HTTPS hostname allowlist and a bearer token. The worker stores paginated input schemas. Discovery grants no execution permission. No production adapter is bound. Local HTTP is loopback only. Public mode requires WEBHOOK_SECRET and verifies the original body using Standard Webhooks with a five-minute tolerance. Duplicate webhook IDs receive HTTP 409. Signed retries need a fresh webhook ID and the same business request ID. Plan retention for stored IDs and audit records.
- Owner settings start with empty approved price, template and discount lists or maps. The two proposed prices are catalog data only. Product claims have no evidence configured. The trusted template map supplies content and commercial templates require an amount placeholder. A real renderer and signed-order checks belong at the adapter boundary before enabling writes.

## Verification record

Generated uv.lock using metadata resolution with builds and Python downloads disabled. Ruff formatting and static lint were applied. YAML syntax was checked for the nine configuration files and Compose manifest. No Docker build, database migration, MCP session, graph execution or pytest run was performed in the files-only phase. Runtime results are **unverified**. No live external integration tests were run.

The tests cover registry validation, context limits, operator tool discovery, session and event replay, concurrent delivery, virtual jobs, persistent stop, webhook authentication, mocked paginated MCP discovery, approvals across a fresh saver and executor, rejection, consent withdrawal, duplicate outreach, stale pricing, unauthorized discounts and uncertain outcomes. Restart tests reconstruct the executor against the same database rather than killing a container.

## Next steps

Run the isolated suite first. Verify the operator contract against the released harness. Obtain concrete event and relay contracts. Bind only reviewed tools, add owner authentication, provider receipt reconciliation and signed-order enforcement, then connect durable jobs to agent execution. File-backed memory indexing, real models, cost accounting, owner-facing reports and live mail, calendar and Factory operations remain pending. The default adapters cannot send messages or spend money.

## API references

- [LangGraph interrupts and resume](https://docs.langchain.com/oss/python/langgraph/interrupts)
- [PostgreSQL checkpoint setup](https://docs.langchain.com/oss/python/langgraph/add-memory)
- [MCP Python SDK v1](https://github.com/modelcontextprotocol/python-sdk/tree/v1.x)
- [Standard Webhooks Python verifier](https://github.com/standard-webhooks/standard-webhooks/tree/main/libraries/python)
