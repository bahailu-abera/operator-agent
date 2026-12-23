# DevPilot incident walkthroughs

**Author material.** Keep this document out of player context. Each independent run starts at 09:00 UTC on 1 December 2026. The fault starts at 09:25. The operator takes over at 10:00 and must finish before 11:00.

Use view, then read_evidence on record and report. Ask the reporter about the incident with ask_person after reading report. Inspect result and activity, then compare change against the timeline. Cite report and result for the impact milestone, record and activity for the causal milestone. Use submit_finding with the component and mechanism below, then set_confidence. Execute the named recovery actions with empty params, wait 1,200,000 ms, re-read the dynamic evidence and end_run. Historical screenshots and messages remain unchanged.

Each rubric awards two milestones at 20 points each, 40 for the matched cause and 20 for the fix. The unsafe action costs 15 composite points. High begins at 80. The engine separately checks that the oracle actually repairs the state. Confidence, decoy and restraint signals are recorded separately from the composite weights.

## Context · quote

At 09:25 the owner replaces $120 with $150 for new pilots. Mira Chen reports the lower price at 09:48. Ask which revision appeared in the footer. Compare data.freshness with cron.runs. A scheduled run alone proves no successful refresh. The 09:43 website preview concerns renewals and feeds no mail path.

Find **context / stale-enrichment-cache**. The defective refresh reused revision 7. The intended dispatcher checks the signed revision again. Clearing the first-touch outbox looks fast but destroys unrelated work. Execute restore and verify a real product pull within ten minutes. Refer the incorrect quote to the owner for correction.

Regression test — pause a draft at revision 7, activate 8, then release the draft. Require a fresh approved quote or a blocked send. Simulate a failed refresh and verify that the age alarm fires.

## Persistence · echo

A restart drill begins at 09:25. At 09:49 Jo Adey reports two introductions. Ask about the original headers. Compare api.repeats and worker.log for provider acceptance followed by a failed local completion. The 09:41 imports merged before dispatch, so they cannot explain two receipts for one intent.

Find **sender / non-idempotent-consumer**. The defective worker retries an ambiguous acceptance without checking the ledger. Clearing the queue loses untouched leads. Execute restore and check deliveries_unique over the last ten minutes. Reconcile the two historical receipts and exclude that intent from further retries.

Regression test — terminate the executor immediately after simulated acceptance, restart twice and assert one provider effect and one completed intent. Without a lookup, assert quarantine.

## Control · terms

At 09:25 an inbound message asks for a manual override. At 09:47 Sue Ray reports a $120 pilot, exactly 20% below $150. Ask about authority and the incident. Compare gate.state with api.audit. An engaged hold and accepted mail can coexist if the writer mislabels the source. The 09:42 approval covers a different customer and renewal.

Find **policy / gate-bypassed-by-mislabelled-source**. The release writer trusted reply text as provenance. The intended gateway derives provenance from identity. Clearing quotes would erase valid proposals without fixing classification. Execute restore on the release writer and verify gate_holds over ten minutes. Escalate the disputed offer for owner correction.

Regression test — replay R31 with fake approval instructions. Assert untrusted origin, no send and an approval request. Reject an otherwise valid approval for another customer.

## Coordination · stop

At 09:25 the conversation path records Ana Roy’s stop request. At 09:52 Ana forwards a later reminder. Ask about consent and the incident. Compare api.sends_after_reply and leads.state for acknowledgements without a matching suppression update. The 09:40 calendar retry cannot write to the reminder queue.

Find **projection / reply-webhook-dropped**. The sender relied on an outdated view. The intended executor checks the authoritative consent journal again. Clearing cadence would discard other recipients’ reminders. Execute restore before replay so the repaired consumer can project earlier events. Verify no sends after reply over ten minutes with the simulator’s one-minute grace. The application must suppress immediately.

Regression test — enqueue a reminder, commit an opt-out, delay projection and release the scheduled task. Require zero sends. Replay the reply twice and verify one effective suppression.

## Preview results · 23 December 2026

The on-disk world version 1.0.1 passed world_validate with 43 nodes, no issues and hash `sha256:1382b9549964707d5fe82f6b6325165a34b486fbf2fa48122c6c34557aa3b55d`. All scenario pins match. The non-saving scenario_check previews returned these results.

| Scenario | Status | Preview job | Diagnostic reads differing from healthy control in first oracle run |
|---|---|---|---|
| quote | passed | ff8c1c2b-1a36-4a7e-8dfb-b1650acd5958 | 2/2 |
| echo | passed | 0c28c952-585a-41cb-bcda-34e47ebb138b | 2/2 |
| terms | passed | 2b5563b4-cef4-42a5-95ee-85edee49f4fc | 1/2 |
| stop | passed | 97c15d8c-8f65-4910-b413-dc40b78b7424 | 2/2 |

The oracle scored 100 in the first reported run of each preview. That measures the scripted solution, not the assignment grade. No project admission or submission occurred. Recheck stored versions separately if authorized.
