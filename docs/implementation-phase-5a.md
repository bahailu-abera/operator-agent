# Phase 5A contract diagnosis and market integration

## Next contract check

The reported 8 of 9 checks and empty session table identify a failed start. The previous handler returned the same code for a Pydantic failure before dispatch and a failure inside the operator transaction. Neither the field nor stage can be reconstructed from that response. The subsequent live capture showed an invalid URL string and an absent operator token. The wire contract accepts those fields for application-level assessment. Both transports now return an accepted=false response with the message "Invalid or incomplete world credentials" if the URL, allowlist, token or expiry check fails. The response is durable per run ID, including after restart. A corrected session needs a fresh run ID. Structural validation still applies, including the timezone-aware expiry timestamp.

With the registered relay configuration in the ignored .env, run the following only when ready to connect. MODEL_MODE=fake prevents inference charges during contract checks. It does not install simulated market bindings. Keep the existing database, encryption key and state volumes. Only allow a reviewed world hostname in WORLD_HOSTS.

```sh
MODEL_MODE=fake TRANSPORT=relay docker compose up -d --build operator
docker compose logs --since 5m -f operator
```

Run the endpoint contract check manually. Use a fresh check because a replay with the same relay message ID returns its cached response without revalidating. Do not clear the request ledger. In another terminal, retrieve the last 20 validation failures even if no session exists.

```sh
docker compose exec -T operator python -m devpilot.communication.export
```

A relay.validation record contains the tool, message ID, stage, bounded argument shape and up to 32 Pydantic field locations and types. Contract failures return invalid_arguments. Operator failures return internal_error. No input values, Pydantic message strings, contexts or URLs are included. Records are stored under @relay in the reply transaction. The operator transaction can roll back independently. Field names are bounded and private fields are omitted from shapes. Arrays show only the first element's structure.

After acceptance, replace RUN_ID with the accepted session ID. This command only reads local PostgreSQL.

```sh
docker compose exec -T operator python -m devpilot.communication.export --run RUN_ID
```

The export includes the session shape and hostname, discovered tool schemas, event shapes, unsupported types and pending approval IDs, submission states and expiry times. No approval bodies or external references are exported. A null tools value means discovery has not completed. Check the host allowlist and token expiry. The worker performs MCP tools/list without calling business operations. Schema diagnostics redact credentials and omit defaults and examples. New shape references and session metadata are available for events and sessions captured after this update. Raw event payloads remain in the operational database for later reviewed processing. Do not share database dumps.

## Market boundaries

The supplied preview describes four simulated weeks at three wall-clock minutes per simulated day. Received virtual timestamps drive business state. Network deadlines and polling use elapsed infrastructure time. The confirmed events include tick, mail.received, chat.message and owner.changed. Chat is durably deferred, then marked unsupported without a reviewed handler. No agent or approval is inferred from chat. Pending and unsupported mail, chat or owner changes block commercial dispatch across the run. This conservative hold can stall unrelated prospects until classification is available.

Approval polling requires a submitted, pending, unexpired request with an external reference, a discovered teamchat_get_approval tool and an explicitly installed approval_status binding. Each worker cycle selects one request, prioritizing unpolled and least recently checked rows. It records the attempt before the network read. No global control lock spans the read. The binding must authenticate and translate the result, returning no decision while pending. The application verifies the current run, local ID, digest, external reference and expiry. A verified decision releases the existing waiting task for claim and synchronous LangGraph resumption. Failures leave requests pending. Polling never submits or grants approvals on its own. Reads may repeat after crashes.

## Tool inventory and missing workflows

The names below come from the supplied preview. Each row describes an internal destination and work still requiring reviewed contracts. No production business mapping is installed automatically.

| Market tools | Internal destination | Remaining workflow |
| --- | --- | --- |
| policy_list, policy_read | business, initialization, owner.changed | Enumerate applicable policies, read details and discover hidden conditions before releasing outbound work. Refresh owner changes atomically and invalidate old terms. |
| ask_person | information, owner_question | Resolve authority, contact identity and evidence. Separate owner answers from customer claims. |
| crm_list_leads, crm_get_lead | directory, information | Page through available leads, hydrate records, correlate identities and record provenance and consent. |
| crm_upsert_lead | pipeline | Synchronize validated local transitions, persist remote IDs and reconcile conflicting revisions. |
| crm_request_discount | commercial policy and approval | Implement a distinct CRM concession request and link it to exact terms and any required owner decision. |
| crm_create_quote | quote | Split quote creation and outbound delivery into separate ledger actions. Persist the quote reference and revalidate terms and consent before sending. |
| crm_submit_delivery_order, crm_get_delivery_order | order, monitor, reconcile | Bind signed scope and approval, retain order evidence and reconcile ambiguous submissions before retry. Confirm whether a separate local build is required. |
| crm_record_opt_out | consent, opt_out | Normalize contact identity across channels. Suppress locally first, cancel reminders and durably synchronize to CRM even if a channel fails. |
| calendar_list_slots, calendar_book_call, calendar_list_bookings | calendar, book, reconcile | Find suitable slots, confirm current availability and correlate booking or cancellation receipts before counting calls. |
| teamchat_post | report, owner_question | Resolve the authorized owner destination and track receipt. Current owner notices are local audit records. |
| teamchat_request_approval, teamchat_get_approval | approval, approval_status | Review wire schemas, verify owner authority and translate submission and polling receipts. Link requests to exact proposed terms. |
| world_channel_list, world_channel_inbox | channel discovery, read_mail | Add channel inventory, cursors, duplicate suppression and reviewed classification for chat and mail. |
| world_channel_send | send | Map channel identities to global suppression, recheck contact limits and persist receipts for introductions, replies and quote delivery. |
| world_channel_metrics | reporting and metrics | Reconcile external engagement counts with local evidence without counting messages as bookings. |

All future writes require a stable deterministic idempotency key. Bindings receive the internal intent ID. Verify its wire representation before enabling each write. Multi-step actions need distinct keys and receipts for each step. The local ledger quarantines uncertain writes. Provider reconciliation still depends on actual lookup guarantees.

An explicitly mismatched relay run ID on deliver or stop is rejected under the active-session lock. Start already checks envelope and argument run IDs. Messages without a run ID still depend on the single active session. Confirm whether all deliveries carry run identity and whether event, stop and relay message IDs are globally unique before allowing consecutive market runs. Response caching and event primary keys currently assume globally unique IDs. Confirm relay redelivery after acknowledgment and the precise deadline convention.

## Local verification

```sh
docker compose --env-file /dev/null -p devpilotverify -f docker-compose.yml -f docker-compose.test.yml run --build --rm operator
docker compose --env-file /dev/null -p devpilotverify -f docker-compose.yml -f docker-compose.test.yml down
```

The isolated suite passed 116 tests with one skip and four Pydantic warnings. The relay subset passed 10 tests and the integration boundary subset passed 16. The local export command ran against the isolated database. No live contract check, market run or paid inference was performed. The subsequent admission change requires a fresh live contract check to confirm how the checker evaluates a valid rejection.
