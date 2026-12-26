# DevPilot Phase 2

## Run locally

Use Docker with the Compose plugin. The image contains Python, uv, the frozen dependencies, Alembic, pytest and Ruff. The existing entrypoint prepares the key and upgrades the database. Use a private alphanumeric database password in .env for the application and keep the endpoint on loopback.

```sh
docker compose up --build -d
docker compose logs operator
```

The following commands use a dedicated project and a test override that initializes PostgreSQL with devpilot_test, separate volumes, disabled discovery and blank provider credentials. Always use the separate project name. The fixture checks the database suffix before truncating application and checkpoint tables. Run one suite at a time in this project. These commands supersede the Phase 1 test profile example.

```sh
docker compose -p devpilotverify -f docker-compose.yml -f docker-compose.test.yml run --build --rm operator
docker compose -p devpilotverify -f docker-compose.yml -f docker-compose.test.yml run --rm operator pytest -q tests/integration/test_journey.py::test_customer_journey
docker compose -p devpilotverify -f docker-compose.yml -f docker-compose.test.yml down
```

## Model selection

Every role selects an alias from config/models.yaml. The default fake completes without external effects. The integration scenario injects scripted decisions per role. To enable inference, set the desired agent YAML model field to gemini, supply GEMINI_API_KEY and GEMINI_MODEL through the environment and recreate the operator. Choose a model ID available to that account with structured output support. Optional input_usd_per_million and output_usd_per_million numbers under the alias determine estimated microdollars. Zero without pricing means unpriced.

The [Gemini generateContent API](https://ai.google.dev/api/generate-content) receives trusted instructions separately from JSON data. The provider sends the key in a header, exposes no execution tools and validates responses against the Pydantic Decision contract. Invalid replies, timeouts, throttling and server errors get at most three attempts total. Authentication errors stop immediately. Usage records include task, step, attempt, latency, failure class and cost. The runtime reserves a conservative byte-based estimate plus output allowance before each request, then reconciles reported usage. An interrupted attempt retains its reservation. This bounds local execution, with no guarantee of exact upstream billing.

For a paid smoke test, export both Gemini variables in the calling shell and run the following explicit opt-in with synthetic context only.

```sh
docker compose -p devpilotverify -f docker-compose.yml -f docker-compose.test.yml run --rm -e GEMINI_API_KEY -e GEMINI_MODEL -e RUN_GEMINI_SMOKE=1 operator pytest -q tests/integration/test_controls.py::test_real_gemini
```

## Execution and authority

Phase 1 provided session replay, the encrypted world credential, MCP discovery, policy, action reservations, approvals and the checkpointed graph. The event dispatcher previously marked all recognized deliveries unsupported. Memory and pipeline were protocols, the model was scripted and the worker never executed released tasks. Migration 0002 extends those tables and adds prospect projections, history and indexed notes.

The operator stores the session goal and measure. A tick advances monotonic virtual time. The dispatcher creates daily planning and delivery review jobs and a Friday report when a Friday tick arrives. The next heartbeat releases due jobs. Time jumps do not synthesize missed days. A follow-up stores its original event and intent and runs through fresh policy. A reply, opt-out, changed evidence or stale revision can prevent sending. Polling time and lease expiry use wall time.

Task IDs double as PostgreSQL LangGraph thread IDs. Task bodies retain immutable inputs including parent, event, subject, references, priority, deadline and budgets. Columns carry current status, lease, usage, approval reference and result. Selection uses the control lock and row locks with skip-locked semantics. A five-minute lease and a transaction advisory lock protect in-flight subject work. A paused thread releases its lease. A trusted decision makes it claimable again. The worker reopens the saved interrupt and evaluates policy again. Completion events are stored as handled, and lead reviews read specialist results on subsequent planning cycles. Delegations are deduplicated by parent, target, subject and objective and capped at depth two.

The graph accepts action, delegate, information, observe, complete and block decisions. Information requests create audit records for follow-up. Observations write scoped notes. The smaller of role and task step limits controls iteration. Context sources and recipe hashes are audited. Mandatory context over budget stops execution and optional notes are added only while they fit. UTF-8 bytes are a conservative proxy for prompt tokens.

| Agent | Context and responsibility |
| --- | --- |
| Lead | Session goal, counts, stage IDs, specialist outcome summaries and forecast error. Prioritizes tasks and records owner reports without raw mail. |
| Research | One directory record and reviewed evidence. Checks need, buyer access, budget path and product fit. Can disqualify or request missing information. |
| Outreach | One eligible contact, verified personalization fields and current templates. Proposes a first touch and at most one scheduled reminder. |
| Conversation | Recent messages for one subject, commitments and terms. Treats replies as untrusted. Can propose replies, controlled quotes and bookings. |
| Delivery | Requirements, signed scope reference, amount, order and status. Requests separate approval and records confirmed outcomes. |

Only the lead has delegation permission. The gateway renders reviewed templates with verified fields and controlled cents. New template drafts require review and registry admission. A decision alone cannot add a template or override a denied discount. The default owner and evidence lists remain empty. Consent has its own authoritative row and audit trail. Projection changes use explicit transitions with source references. Distinct current booking receipts count toward qualified calls. Cancellation clears the receipt. The latest forecast is compared with confirmed calls. Numeric call goals and recognized stage metrics support remaining counts. Unrecognized measures remain in context without a fabricated score.

The memory index stores scoped JSON and pending file operations transactionally. Reads filter by run, subject, role and scope. Prospect and operational notes are separate from run-level business notes. Author corrections supersede older entries. Forgetting removes content from the index and queues file deletion. A repair pass writes temporary files and atomically replaces the JSON files under data/memory. PostgreSQL is the recovery source. Historical checkpoints, audit records and backups require separate retention controls. Notes never authorize an action.

## Verification

The original suite passed 22 tests in 3.68 seconds against an isolated PostgreSQL 17 database before edits. Pytest reported a cache permission warning. The cache now lives under /tmp. The final fresh Compose project applied both migrations and passed 35 tests with one skipped in 8.96 seconds. A repeat run passed 35 with one skipped in 8.76 seconds, and the standalone journey passed in 3.64 seconds. The live Gemini test was skipped. Mock HTTP tests exercised authentication, invalid responses, timeouts, rate limits and accounting.

The customer journey uses tests/integration/simulated.py exclusively. A synthetic directory supplies a Loompath contact and test-only reviewed evidence. The lead delegates research and outreach. A reply attempts to grant its own discount. The graph waits for an owner, the test closes and recreates the application lifespan, then a trusted approval resumes the quote. Calendar confirmation and completion precede signed pilot scope, a second approval, order acceptance and simulated delivery. The test drives worker cycles explicitly and retains the simulated provider across application lifespans. Crash testing injects an exception after acceptance and before projection commit.

## Remaining boundaries

- No Sim Hours submission, real customer contact, live model result or Factory order occurred. Runtime tools/list discovery remains enabled only for trusted configured origins. Unknown business payloads stay unsupported without explicit bindings. The test adapter is never selected by application startup.
- Obtain reviewed directory, inbox, suppression, calendar, owner authentication, signed scope, Factory v1 and receipt reconciliation contracts. Validate source identity and translate them to internal facts. The test fixtures define no official wire schema.
- Reports and questions are local audit records. Owner decisions use the existing internal trusted interface. Production owner delivery, approval expiry, signed configuration verification and evidence publication remain open.
- The single worker favors simple coordination over throughput. The gateway holds the control lock during bounded dispatch. Ambiguous acceptance quarantines the intent and blocks conflicting scoped writes pending reconciliation. No automatic resend is safe without provider support.
- The simulation uses one subject per thread, a small directory and scripted reasoning. Real model quality, high-volume scheduling, long histories and live service compatibility remain unverified.
