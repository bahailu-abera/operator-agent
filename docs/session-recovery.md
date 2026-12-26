# Recovering an abandoned operator session

Use the Compose project and environment that own the existing application database. Check the local slot without printing credentials.

```sh
docker compose exec -T db psql -U devpilot -d devpilot -c "SELECT stopped, active FROM system_state WHERE id='operator';"
```

Confirm independently in Sim Hours that this exact remote run has ended. If it is still live, leave it open. A new start never displaces a valid session. After confirmation, set RUN_ID to the abandoned run ID and use the local command below. Stop the old operator first so it cannot process events during the schema upgrade.

```sh
docker compose stop operator
docker compose build operator
docker compose up -d --wait db
docker compose run --rm --no-deps operator python -m devpilot.runtime.close_run --run "$RUN_ID" --confirm-remote-ended
```

The entrypoint applies migrations. The command takes the same PostgreSQL lock as stop, checks the active ID, cancels queued work, expires pending approvals, clears the credential, releases the slot and appends an administrative audit record. It does not contact Sim Hours. A wrong or already closed run fails without changing session state. Historical receipts, checkpoints and uncertain writes remain available. Check for stopped=true and active=NULL before restarting.

```sh
TRANSPORT=relay MODEL_MODE=real DEBUG_RELAY=false docker compose up -d --no-deps --force-recreate operator
docker compose logs --tail=60 operator
```

Use the existing Week 3 relay credential, world host allowlist and model credentials. Starting the relay connects to its inbox. The previously rejected start remains rejected under that run ID. Use a fresh authorized run ID for the next attempt.

## Replay boundaries

* Start receipts remain keyed by run. Delivery and stop receipts use the run plus the original request ID. Migration 0004 preserves old rows and copies legacy deliveries only where a persisted event establishes ownership. Unattributed global stop receipts cannot close a different run.
* Relay message deduplication is distinct from operator receipt lookup. Supply the run ID in the relay envelope. After multiple sessions an unscoped relay mutation cannot be safely attributed and is rejected. Direct HTTP has no run field on delivery or stop and relies on the single active session. Do not forward delayed traffic from a prior run to that endpoint.
* The event primary key includes the run. Scheduled and delegated work uses run-derived IDs. Direct tasks use unique IDs and the executor checks stored task identity before opening the existing checkpoint thread. Approval digests, external decision storage and gateway action keys include the run. Provider idempotency and uncertain-write handling are unchanged.
* Only outgoing replies are projected. They omit cost_usd and stringify any remaining floating values recursively. Accounting remains unchanged. A deferred receipt confirms queue acceptance only.
