# Phase 5B market integration

## Current operating boundary

The two captures in `references/simhours` establish 24 tool input contracts and examples of three event payloads. They do not establish response contracts. The default live operator starts with an empty catalog and no commercial authority. It collects read samples after tool discovery, then enters `awaiting_review`. Events remain durable and commercial dispatch stays paused. No practice transaction or local build was verified.

## Authorized practice discovery

With the application database running and an already authorized active practice session, set RUN_ID to its identifier. The following command uses the saved encrypted token and checks the active run. It does not start a session.

```sh
docker compose run --rm --no-deps operator python -m devpilot.integrations.probe --run "$RUN_ID"
```

The default reads are view, policy_list, crm_list_leads, world_channel_list, calendar_list_bookings and world_channel_metrics. Select one read with `--tool` and pass a JSON object with `--args`. Use only observed identifiers. For example, set PAGE_ARGS to a JSON object containing the page_id obtained from the policy listing.

```sh
docker compose run --rm --no-deps operator python -m devpilot.integrations.probe --run "$RUN_ID" --tool policy_read --args "$PAGE_ARGS"
```

The read allowlist also includes crm_get_lead, calendar_list_slots, world_channel_inbox, teamchat_get_approval and crm_get_delivery_order. The CLI excludes ask_person and every keyed write. Sanitized results are printed and stored as run-scoped market.sample audit records. Treat them as private business data. Review free text before sharing. The probe requests fresh results, while initialization reuses samples for the current refresh.

## Reviewed translation and workflow

* The existing application binding argument accepts a Market instance. Supply trusted Python decoders keyed by tool, a review function that converts collected evidence into the internal Snapshot, a reviewed direct-text payload builder and optional reconciliation matchers. The test functions demonstrate this interface using synthetic data only. Never use those functions in a live run.
* With reviewed selectors, bootstrap reads the listed policy pages, asks identified owner personas about missing rules via ask_person, reads individual leads and collects channels. Snapshot publication requires catalog evidence and approved prices. Owner changes immediately hold dispatch, expire approvals and retire current quote references. A refreshed revision must confirm the event prices. crm_apply_owner_policy must confirm both independently verified minima before dispatch resumes.
* mail.received resolves the sender against the lead before adding history and scheduling conversation work. Explicit opt-outs suppress the person locally even during initialization. crm_record_opt_out uses the person ID. crm_record_inbound_contact requires separate evidence of independent inbound contact. A colleague cannot restore another person's consent. crm_upsert_lead projects only mapped stages. tick uses the existing virtual scheduler. chat.message and unverified decision payloads retain the existing review boundary.
* The gateway submits teamchat_request_approval in minor units and polls teamchat_get_approval through the existing interrupt workflow. A written discount reference from crm_request_discount is required for a percentage concession. crm_create_quote and world_channel_send have separate receipts. Sends require a reviewed direct channel, recipient, campaign, evidence and zero boost. Reports use teamchat_post.
* calendar_book_call requires a requested slot in calendar_list_slots. crm_submit_delivery_order requires approved terms and signed requirements. The order ID is stable and receipts must match it. crm_get_delivery_order monitors outcomes.
* Each keyed write is validated against both captured and active input schemas. PostgreSQL stores exact arguments before dispatch and rejects changes under the same identity. Ten captured key descriptions explicitly promise repeat safety. An uncertain channel send requires positive reconciliation and is never automatically resent. Booking, delivery and campaign lookups require reviewed matchers. A successful MCP exchange alone cannot confirm a business outcome.

## Remaining verification

Collect actual response samples and review pagination, policy precedence, product evidence, people, independent inbound provenance, approval channels and amount conventions, discount and quote references, slot and attendee semantics, channel payload formats, and order and failure receipts. Install reviewed translators and test against authorized practice operations before enabling sales. The current explicit opt-out detector covers observed wording and is not a general language classifier. Approval events still need an observed schema. There is no assumed Factory build or exactly-once guarantee.

## Local verification

```sh
docker compose --env-file /dev/null -p devpilotverify -f docker-compose.yml -f docker-compose.test.yml run --build --rm operator pytest -q --tb=short
docker compose --env-file /dev/null -p devpilotverify -f docker-compose.yml -f docker-compose.test.yml down
```

The isolated Docker suite passed 154 tests with 1 skipped and 4 Pydantic warnings in 37.05 seconds. Nine market tests use captured inputs and mocked world responses.
