# DevPilot Phase 3

## What works locally

DevPilot retains the five existing operator tools, shared Operator methods, LangGraph, PostgreSQL saver, action ledger and agent registry. Migration 0003 adds the active business snapshot, external approval fields, deferred task accounting and saved inference results. The test adapter stays in tests. No live market tools are mapped by default.

The transport implementation follows the local Week 2 repository at ~/Documents/agents/delivery-harness, specifically src/delivery_harness/communication/relay.py and mcp_client.py. I inspected CLAIMS.md, RESULTS.md, discovery and checkpoint code and recovery tests. The results include failed runs. Nothing was promoted into the sales evidence registry. No Week 2 key was imported.

### Docker commands

Only Docker and Compose are needed on the host. Use a private .env based on .env.example. Set a unique alphanumeric database password before first startup and retain the generated key volume or supply a stable Fernet key. For local operation leave TRANSPORT=http, PUBLIC_ENDPOINT=false, WORLD_HOSTS empty and MODEL_MODE=fake.

```sh
docker compose up --build -d
docker compose logs operator
docker compose down
```

The test overlay selects devpilot_test with independent volumes, blank credentials, HTTP and fake inference. Keep the dedicated project name separate from the application. Fixtures truncate test data and checkpoints. Run suites serially.

```sh
docker compose -p devpilotverify -f docker-compose.yml -f docker-compose.test.yml run --build --rm operator
docker compose -p devpilotverify -f docker-compose.yml -f docker-compose.test.yml run --rm operator pytest -q tests/integration/test_relay.py tests/integration/test_live_boundaries.py
docker compose -p devpilotverify -f docker-compose.yml -f docker-compose.test.yml run --rm operator pytest -q tests/integration/test_router.py
docker compose -p devpilotverify -f docker-compose.yml -f docker-compose.test.yml down
```

### Transport and discovery

HTTP serves Streamable HTTP on /mcp and retains the existing public signing option. Relay mode starts an outbound client and exposes no HTTP operator route. Only for an authorized practice session, set TRANSPORT=relay, the Week 3 WEEK3_RELAY_KEY, RELAY_URL=https://simhours.10academy.org/api/mcp/relay and WORLD_HOSTS to the approved comma-separated market hostnames. The relay key and session operator token are separate bearer credentials. Relay needs no webhook secret. Starting the application in relay mode connects immediately.

The endpoint contract is operator@1.0.0. The describe response retains the existing major-version field contract_version "1". Both transports use describe, start_session, deliver, status and stop. The relay maintains independent initialized MCP polling and reply sessions. It polls endpoint_inbox_next with wait_s 20, acknowledges message_id via endpoint_inbox_ack and requires acked before dispatch. Health maps to describe. Calls use tool and args. endpoint_reply receives the same message_id with output or error. The MCP decoder prefers structured content and falls back to text or JSON. Unsupported envelopes are rejected.

Durable relay responses use the request ledger. A replay repeats the reply while the underlying start, delivery and stop IDs provide independent idempotency. Pending IDs suppress concurrent duplicates. Transport failures reconnect with bounded 1–30 second backoff. Handler deadlines leave time for the response. The Week 2 code logged deadline_ms without specifying its basis. DevPilot treats epoch-sized values as absolute milliseconds and smaller values as remaining milliseconds, capped by local tool limits. Confirm this interpretation and post-ack redelivery during practice. Reply recovery currently depends on relay redelivery.

Discovery, event ingestion and graph work have independent loops. The first discovery pass after acceptance checks the HTTPS allowlist and token expiry, paginates tools/list and stores sanitized tool metadata in operator_sessions.tools and a world.discovery audit record. Each event.shape record retains bounded key structure and scalar types. Keep the operational event table and checkpoints private because they retain business data. Inspect diagnostics locally with the following query, adding a run_id filter when working across sessions.

```sh
docker compose exec db psql -U devpilot -d devpilot -c "SELECT run_id, kind, body FROM audit_events WHERE kind IN ('world.discovery','event.shape') ORDER BY created_at DESC LIMIT 20"
```

### Reviewed integrations

Pass an integrations.Bindings instance into create_app from a trusted application factory. Its operations map internal names to a discovered tool, a parameter translator taking the domain value and stable intent ID, and a receipt validator. Only reviewed code may supply these callables. The MCP client requires both an explicit binding and discovery. It validates input and available output schemas and disables remote schema resolution. Tool errors, failed connections and uncertain post-dispatch outcomes are distinct. A reviewed reconcile binding may look up a confirmed receipt by intent ID. No automatic resend occurs.

The lead can request a directory through information. Normalized records project only whitelisted prospect fields. Other information requests require a bound operation and surface the result in the requesting task. An unbound question is recorded as unbound. The operation registry also provides extension points for reading mail, calendar, owner questions, pipeline synchronization and business reads. They need concrete translators and invoking workflows where applicable.

Bindings.initialize translates approved session facts and owner brief into a validated Business. Without a translator the application snapshots the conservative local YAML. A reviewed business read can publish a revised snapshot via refresh_business under the control lock. Authenticated owner.changed handlers return Business. The context builder and gateway read the same active row. A revision change expires old approvals. Reusing a prior revision for changed facts is rejected. The gateway blocks commercial dispatch while mail or owner changes are queued or unsupported, conservatively across the run.

Event handlers receive the transaction, current run and stored event. Each installed handler must authenticate and validate the event before projecting data. The built-in tick advances scheduling. Optional tick data, mail.received, call.updated and delivery.updated need reviewed mappings. Mail handlers must apply suppression before returning a subject for follow-up work. Unknown business payloads stay stored as unsupported. Requeue them only after review. No arbitrary event or model output becomes an owner decision.

The approval node persists a request, reserves submission and passes the full request plus its digest through the reviewed approval binding. A successful mapping returns an external reference and virtual expiry. The authenticated approval.decided handler must return an ExternalDecision matching the run, reference, request and action digest, which includes the role, proposal and business snapshot. Duplicate decisions are idempotent. The worker resumes the waiting thread and rechecks policy. Ambiguous submissions require reconciliation. No external approval service has been connected.

DeliveryIntent and DeliveryReceipt are internal records. A live translator must supply a confirmed order reference and supporting evidence. Monitoring must match the stored order. The Week 2 local build requirement remains unresolved. No build harness or Factory wire schema is assumed.

## LiteLLM router
See [current model routing](model-routing.md) for the expanded deployment groups, per-agent overrides, paid registry and independent smoke command. The table below records the original Phase 3 defaults.

The graph calls runtime/model_provider.py. All five roles share one in-process router in real mode. The default fake override makes no provider calls. Real inference never switches to fake. Set MODEL_MODE=real and supply available complete model identifiers and matching credentials. Recreate the operator after configuration changes.

| Group | Agents | Priority |
| --- | --- | --- |
| reasoning | lead, conversation | Gemini primary, secondary, OpenRouter |
| fast | research, outreach | Gemini secondary, primary, OpenRouter |
| general | delivery | Gemini primary, OpenRouter, secondary |

Use GEMINI_PRIMARY_MODEL and GEMINI_SECONDARY_MODEL with the form `gemini/<available-id>` and GEMINI_API_KEY. Use OPENROUTER_MODEL in the form `openrouter/<provider>/<available-id>` with OPENROUTER_API_KEY. Add another deployment in config/models.yaml with a qualified model or environment placeholder, api_key_env, max_output_tokens, context_tokens and structured_output. Pass new environment names through Compose and blank them in the isolated overlay. Add its name to a priority group or create a group and select it in config/agents/<role>.yaml. Set structured_output false and json_mode true only for verified JSON-only models. Disable both for incompatible deployments. New providers must be supported by the installed LiteLLM and accept the requested parameters.

The pinned LiteLLM version is 1.115.0. Async acompletion receives separate system and user messages, no tools, zero SDK retries, a bounded timeout and either the Decision schema or JSON mode with schema instructions. Local Pydantic validation always runs. Invalid output gets one correction when limits permit. Content refusal ends routing. Authentication and explicit account quota errors disable shared credentials. Model-specific failures disable one deployment. Temporary throttling honors Retry-After. Process-local health resets on restart and limits a recovering deployment to one probe.

Defaults allow four total attempts, two per deployment, 20 seconds per attempt and 55 seconds per routing invocation. Retry delay is capped exponential backoff with optional full jitter. Another eligible deployment can run immediately. Health and retry delays use monotonic time. Temporary outages defer work by 30, 60 and 120 real seconds at most. Saved attempts, token reservations and validated results survive restarts. Direct execution, claiming and resume use the same task and subject advisory locks. Lock contention defers claimed tasks briefly. Every graph invocation requests synchronous durability.

Configure router.request_tokens, Task.token_limit, router.session_micros and router.agent_daily_micros. The latter maps agent IDs to integer microdollars per simulated day within a run. Set both input_usd_per_million and output_usd_per_million on each deployment from reviewed pricing. Unknown cost stays null and disqualifies a deployment under a monetary cap. An attempt reserves a conservative UTF-8 estimate plus output allowance under PostgreSQL locks, then reconciles provider usage in integer microdollars. Missing usage retains the estimate. Crashed attempts remain reserved. These are local controls, with no exact upstream billing guarantee.

The model audit rows include request, run, task, group, deployment, attempt, status, token estimates, price, delay, failure and latency. The run summary is available through devpilot.models.budget.summary(connection, run_id). It groups distinct requests and attempts by model, counts fallbacks, totals tokens and reports costs per agent and virtual day.

For an optional paid connectivity check, export GEMINI_API_KEY and GEMINI_PRIMARY_MODEL in the shell first. This sends a synthetic prompt to the configured provider.

```sh
docker compose -p devpilotverify -f docker-compose.yml -f docker-compose.test.yml run --rm -e GEMINI_API_KEY -e GEMINI_PRIMARY_MODEL -e RUN_GEMINI_SMOKE=1 operator pytest -q tests/integration/test_controls.py::test_real_gemini
```

## Verification and remaining external blockers

- Before editing, the Phase 2 suite passed 35 tests with one skip in 8.91 seconds.
- The upgraded isolated project passed 79 tests with one skip in 23.49 seconds. A fresh project called devpilotphase3check applied the migrations and passed 79 with one skip in 23.52 seconds. Docker ran the lockfile update, build, Ruff formatting, selected lint checks and all tests.
- The SDK transport test exercises bearer authentication, initialization, notifications, automatic tool listing and polling over mocked HTTP. Other tests exercise the five operator calls, duplicate messages, reconnect, timeout, cancellation, discovery redaction, schema validation, decisions, concurrency, recovery, delivery simulation and model routing. The installed LiteLLM was also exercised with mock responses for both provider families.
- The opt-in live inference test was skipped. No live Sim Hours request, graded run, submission, paid provider request or local Week 2 build was performed.
- Practice must establish the actual market schemas, event authentication, trusted owner brief mapping, approved templates and pricing, receipt and reconciliation semantics, decision expiry and delivery evidence. Review the captured records before installing each binding. Confirm whether a local build is required. Until then, the test journey is simulated and real writes remain unbound.
