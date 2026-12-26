# Evidence and reconciliation hotfix

## What failed

The three rejected owner proposals cited the assigned reference but supplied text that did not occur in the stored source, even after whitespace normalization. The old importer kept just the first 900 characters. The rejected company observation used a hash where the task required a CRM lead reference. All five uncertain actions were information reads. Three lacked a recipient and two named subjects absent from the contact map. The old lookup indexed that map before invoking MCP and the general exception handler classified the failures as ambiguous writes.

## What changes for new discovery

* The original document is retained for verification. Extraction context provides a bounded source excerpt and the expected evidence array. The graph can request correction within the step budget. Verified observations preserve original lines including surrounding qualifications. The model cannot publish prices or grant permissions.
* Session product IDs and unambiguous, mutually consistent dollar and cent values can populate the price registry. Numbered rules and evidence catalogue lines retain source references. Ownership, offer permissions, approval thresholds and product-to-claim links still require independent verification.
* Direct channel ownership, a prospect persona and a known CRM company linked through an inbound sender or explicit relationship permit scoped research. Owner answers are advisory. A cited person observation schedules a deduplicated lead review. CRM confirmation of eligibility and buyer facts remains separate from identity. A missing or suppressed contact cannot authorize a send.
* Commercial sends, bookings and orders with uncertain receipts can schedule a run-scoped lookup in the action ledger. The worker checks the original intent against channel metrics, calendar bookings or order status. After four inconclusive checks the lookup is quarantined. Reconciliation never sends the mutation again. A changed policy or revoked consent can prevent local projection of an already confirmed effect. No lookup is inferred for a quote creation that lacks its own receipt.
* Groq Fast is first in the five agent groups. The YAML deadlines are 9 seconds per attempt and 25 seconds overall. The environment overrides both. Validation feedback contains only known schema paths and error codes.

## Verification and rollout

Use a separate Compose project and the test override. Keep live secrets out of the test environment.

```sh
docker compose --env-file /dev/null -p devpilotverify -f docker-compose.yml -f docker-compose.test.yml run --build --rm operator pytest -q
```

After the current run ends, with the normal local relay and model environment configured, recreate only the operator.

```sh
LLM_REQUEST_TIMEOUT=9 LLM_TOTAL_TIMEOUT=25 MODEL_MODE=real TRANSPORT=relay DEBUG_RELAY=false docker compose up -d --build --no-deps --force-recreate operator
docker compose logs --tail=100 -f operator
```

No migration, historical replay, or cleanup is required. Existing completed snapshots and blocked tasks are not rewritten. The read-only replay combined the initial brief and saved policy notes to exercise the parser only. It did not approve those prices after any policy change. Provider outcome handling still requires correlated business receipts.
