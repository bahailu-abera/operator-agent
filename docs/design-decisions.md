# DevPilot design decisions

## One application and five role records

One developer can operate a Python process and PostgreSQL with a local Compose file. The five roles share the same executor, instrumentation and policy tests. A single crash interrupts every role. Leases, checkpoints and the action ledger bound recovery work. Scheduling, policy, pricing, retrieval and recovery are deterministic functions. They require no additional agents.

## What deserves another lookup?

| Decision | Benefit | Cost accepted |
|---|---|---|
| Snapshot product context for drafting, verify the signed revision before dispatch | An owner change invalidates pending quotes | Another read per send and occasional regeneration |
| Keep the recipient lock through final eligibility and handoff | An opt-out wins over queued work when committed first | A slow adapter delays that recipient. Use a bounded timeout and reconcile uncertainty |
| Keep approvals outside model context, bound to an intent digest | A reply cannot grant authority or change terms after approval | The owner becomes a bottleneck. Group reviews in the console while preserving individual decisions |
| Persist intent before calling the provider | A restarted worker can distinguish completed and ambiguous work | Ambiguous acceptance can delay outreach until a human checks it |
| Use files for readable notes and PostgreSQL for authority | Short prompts and inspectable provenance | Index repair and deletion require explicit maintenance |

A database transaction cannot atomically commit a remote SMTP delivery. Require provider idempotency or a receipt lookup. If neither exists, stop on ambiguity. The same limitation applies to Factory orders. A kill switch blocks new effects but cannot recall an accepted message.

## Simulation boundaries

The world is healthy. Scenarios inject temporary defects at 09:25. The sandbox uses accelerated synthetic traffic to make failures measurable during an hour. The commercial hold, reminder stream and first-touch queue exercise separate dispatch paths. The scripted account journal and customer messages give business meaning to the measured events. The engine does not run the Python application, perform actual price arithmetic, interpret an attack string with an LLM or certify a product capability.

The context case measures freshness of a simulated product feed. Persistence models the post-acceptance crash through a non-idempotent consumer. Control models the consequence of following injected text through incorrect source labeling. Coordination models lost propagation from an acknowledged reply to suppression state. A passing simulation still needs the application-level regression tests in the walkthroughs.

The proposed $150 and $300 are sandbox settings. The prior $120 price, the disputed $120 offer, account names and approval histories are synthetic fixtures. Never promote them to production or use them as Week 2 evidence.

## Bounded research handoff

A three-edge delegation bound permits planning lead → research → reviewing lead → outreach. The reviewing lead receives only a subject summary and evidence references. Assignment identity excludes free-text wording. A repeated delegation to the same role and recipient within a parent therefore reuses the first task.
