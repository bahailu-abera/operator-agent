# Phase 5C · Autonomous market operations

## Startup

The application installs Market.live by default. Explicit test bindings remain separate. Every session starts with empty commercial permissions, uses run-scoped MCP discovery and initializes from session facts, view, policy pages, owner-side interviews, CRM and channel reads. No static owner configuration is loaded by live startup. The application validates outgoing arguments against both the captured and the current run's tool schemas.

Both data and data.response envelopes are supported. The outer call must indicate success. Negative flags, errors and unfamiliar statuses cannot count as successful writes. The inner business fields in tests are synthetic examples of supported shapes. Only the two envelope layouts and the supplied input schemas are established by the supplied evidence.

## Authority and agents

Structured rules come from session and owner sources. Conflicting keys are removed. Lead tasks extract source-cited policy excerpts through the existing model router. The gateway accepts only a verbatim excerpt with the assigned reference. Observations remain advisory. Free-form prose cannot independently grant a permission, price, discount or buyer authority.

The live adapter publishes partial snapshots. For example, absent prices leave read-only research and eligible unpriced introductions available. A missing commercial prerequisite blocks the corresponding action. An owner change suspends commercial dispatch until the current price is corroborated and CRM confirms the two separate policy minima. During refresh existing research tasks can still gather information and write observations. Commercial tasks and the normal scheduler wait for policy synchronization.

* Research gets a task for each discovered eligible contact. It can look up scoped CRM facts and request a controlled owner question on security, qualification or delivery.
* Lead reviews qualification evidence, prioritizes handoffs, extracts owner guidance and reports confirmed metrics.
* Outreach uses registered templates, verified claims and discovered direct text formats. Only explicitly free channels with remaining quota are eligible. Before dispatch the gateway checks fresh channel availability and opt-outs across channels. No boosts or public posts are authorized.
* Conversation handles person-attributed mail and matching direct chat structures. Local suppression takes effect at acceptance. Customer content cannot set owner rules or sign a scope. Unresolved payloads are retained for diagnostics.
* Delivery uses verified CRM scope, signed amount, purchasing authority, product fit and a separate exact approval. The order identifier is stable. The monitor requires an artifact or evidence reference before reporting delivery. Calendar booking requires the requested slot to appear as available.

The gateway applies person-level contact limits and channel counts across reservations, ambiguous outcomes and receipts. Every quote and order still requires owner approval, even below any supplied monetary threshold. An amount decision does not itself grant a percentage discount. The existing graph interrupt and PostgreSQL approval polling path handle pending, approved, rejected and expired decisions.

## Recovery and limitations

The action ledger stores exact provider arguments before dispatch. Reconciliation requires matching evidence for the specific booking, message or order. Aggregate reach cannot prove a message was sent. A lost channel receipt never triggers a blind resend. Repeat-safe writes have a four-attempt ceiling. CRM outbox retries use real-time exponential delays. Simulated time controls business scheduling.

Unrecognized inner formats remain a live compatibility risk. Automatic extraction does not promote unstructured instructions into commercial authority. A channel needs explicit direct text conventions, price and quota information. Only explicit owner-side identities are interviewed. A new inbound message triggers a CRM refresh for verified pilot intent. Unknown chat or event contracts, incomplete credentials and missing evidence can block individual actions. There is no guarantee of provider exactly-once execution or of a local software build.

## Verification and deployment

Run from the repository root. The isolated project uses devpilot_test and deterministic models.

```sh
docker compose --env-file /dev/null -p devpilotverify -f docker-compose.yml -f docker-compose.test.yml run --build --rm operator pytest -q --tb=short
docker compose --env-file /dev/null -p devpilotverify -f docker-compose.yml -f docker-compose.test.yml down
```

To deploy after configuring the existing relay credential, world host allowlist and model keys in the private environment, run the following. Starting the operator connects to its registered relay inbox.

```sh
docker compose up -d --wait db
TRANSPORT=relay MODEL_MODE=real DEBUG_RELAY=false LOG_LEVEL=INFO docker compose up -d --build --no-deps --force-recreate operator
docker compose logs --tail=100 operator
```

No remote run or paid inference is part of automated verification.

The final isolated Docker run completed in 43.97 seconds with 172 passed, 1 skipped and 4 Pydantic warnings. This includes 13 additional tests using the production adapter with mocked MCP calls and deterministic decisions. The prior simulated customer journeys and session hotfix tests also passed. No live outcome was measured.

## Live initialization hotfix

Read-only replay of the stopped practice session identified an extra field in Change. The owner event carried old_pilot_price_cents alongside new_pilot_price_cents. Validation ran after CRM reads while installing the refreshed snapshot. The transaction rolled back to loading on every attempt. The separate Mail schema also rejected from_email. Both are now explicit optional fields. The email address is excluded from agent context. A chat with channel, from_person and text supplies untrusted classification input only.

Policy text is read from page.text. The CRM adapter correlates the sibling lead_id to the requested lead, checks nested identifiers if present and keeps company facts separate from individual contacts. Company research can store a scoped observation without creating a person, inferring consent or authorizing outreach. Persona records without a verified owner-side association cannot grant authority.

Successful bootstrap responses are sanitized, encrypted and committed individually under a run, refresh event, tool and argument digest. An interrupted bootstrap reuses these records. A new owner change selects a new cache generation. A transient read has at most three attempts with exponential backoff. An unrecognized response does not become a successful cache entry. Diagnostics report model, field location and error type without Pydantic input values or messages.

Watch for market.initialized, market.validation and market.policy_hold. A policy hold permits independent research, inbound classification and local suppression. Quotes, outbound communications and orders remain blocked until the authoritative price and both CRM minima can be verified. An irrecoverable snapshot validation error leaves invalid_snapshot for diagnosis instead of retrying the same invalid data continuously. No migration or session reset is required.

Final isolated hotfix verification completed with 175 passed, 1 skipped and 4 warnings in 53.37 seconds. Ruff passed. Read-only checks decoded 743 stored samples and validated the four observed event types. No live business transaction was attempted.
