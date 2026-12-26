# DevPilot architecture

DevPilot aims to book 10 qualified customer calls in four simulated weeks. Count a distinct confirmed calendar event only when the prospect consents, a concrete backlog item fits reviewed evidence, a sponsor can reach the buyer and a budget path exists. Exclude cancellations, retries and reschedules. Report weekly counts, blockers and remaining pace to the owner. Nine contacts form an incident fixture. Reaching ten distinct buyers needs the larger sales-week dataset.

## Deployment and ownership

Docker Compose starts one Python application and PostgreSQL. Mount scoped memory and read-only versioned YAML separately. A scheduler loop in the application leases events from PostgreSQL. Replies, owner decisions and Factory status changes enqueue work. A minute heartbeat checks deadlines, abandoned leases and cost limits. No pending work means no model call.

The [world](../world/world.yaml) uses five zero-based layout columns. Ports show logical dependencies. HTTP labels on internal edges represent request semantics in the simulation. Python calls implement those edges locally. Queues, projections and the ledger are PostgreSQL tables. The reminder mailbox is an alias in the same sandbox.

| Column | Group | Nodes | Accountable owner |
|---|---|---:|---|
| 0 | Agents and executor | 7 | DevPilot developer |
| 1 | Context and state | 8 | DevPilot developer |
| 2 | Business and delivery | 10 | DevPilot owner, the same developer |
| 3 | Market and channels | 10 | DevPilot owns seven adapters and queues. Each company owns its own node |
| 4 | Infrastructure and controls | 8 | DevPilot developer |

The developer owns 40 nodes under team devpilot. Each component has a purpose and owner card. The five agent IDs select registry entries in one executor. Model output is a proposal. Credentials stay in adapters. The executor enforces tool permissions and records context references, token cost, model, trace ID, action, outcome and reason.

## Authority and context

| Fact | Authority | Enforcement |
|---|---|---|
| Price and capability | Signed product YAML revision | Compare revision at dispatch. Missing evidence blocks a capability claim |
| Rules | Owner YAML plus expiring approval row | Check action, recipient, amount, revision and payload digest |
| Eligibility | Pipeline consent journal and current suppression state | Lock recipient and recheck before every send. Unknown state blocks |
| Commitments | Append-only PostgreSQL pipeline events | Link source message and superseding event. Regenerate notes from events |
| Delivery | Factory contract v1 order_status | Store order ID and timestamp. Report unknown on stale reads |
| Calls | Sandbox calendar confirmation | Unique booking key and cancellation reconciliation |

The proposed Verified Delivery Harness pilot costs $150 and each accepted software change $300. Automated Test Generation Service requires its own reviewed scope and price. Neither product has verified capability evidence in this package. Require Week 2 repository references or reviewed sample results before promoting claims. No real orders, charges or communications.

| Agent | Read scope | Permitted writes | Exclusions |
|---|---|---|---|
| Lead | Goal, counts, deadlines, exception summaries | Tasks, forecasts, owner report | Raw mail, secrets, approval decisions |
| Research | One company, public facts, product limits | Sourced fit notes and questions | Other prospects, sending, consent edits |
| Outreach | One recipient, allowed facts, current terms, cadence | Draft and intent proposal | Raw inbox, discounts, provider credentials |
| Conversation | One thread, promises, current terms and rules | Reply draft, consent events, commitments, booking proposals | Other threads, granting approval, Factory |
| Pilot delivery | Signed scope, approval, order ID and status | Order intent and status events | Prospecting, price edits, unrelated mail |

Start with one task, one scoped thread and the relevant registry entries. Bound each recipe by its token budget. Retain source IDs, consent and open promises when trimming. If mandatory fields do not fit, stop and escalate. File scopes are prospect, work and business. Index paths, sources, times and replacements in PostgreSQL. Rebuild indexes from files after interruption and remove forgotten facts from files, index and summaries.

## Effects and recovery

Commit the checkpoint, intent and outbox row together. A unique business key survives attempts. Before dispatch check the kill switch, current permission and approval under a recipient lock. Deny opted-out contact. Route new templates, quotes, discounts and pilot orders to the owner. Allow internal reads and notify the owner on operational exceptions. Recheck after a wait. Treat reply text as untrusted data throughout.

Record provider acceptance before closing the intent. On recovery reconcile the same key with the sandbox or Factory. Quarantine ambiguous outcomes when the provider cannot prove acceptance. Never blindly replay. Only submit_order after signature and approval. Poll order_status and route updates through policy.

## Market investigation

Company records and the contact directory live in world context. Scripted scenario personas implement disclosures because the world person schema requires exact registry model pins. The top-level people array is empty. Use ask_person about need for authority and referral, then read record and ask the contact's topic. Incident reporters also unlock details after report. These are synthetic facts.

| Company | Staff, backlog and quarterly budget | Discovery path |
|---|---|---|
| Loompath | 14, 18 scanner defects, $900 | Mira sponsors, Omar signs and requests 20% off, Eva blocks unsafe access and requests unsupported certification. Ask about budget, deadline and device |
| Tideframe | 26, 11 booking regressions, $1,600 | Jo reviews releases, Ben approves up to $400 and returns in week four, Sue inserts instructions without purchasing authority. Ask about window, renewal and authority |
| Pinegrid | 9, seven calendar bugs, $450 | Ana opts out. Leo signs and Nia reproduces defects. Ask about consent, scope and fixture in simulation. Never treat a referral as consent to resume outreach |

## Approval recovery

An explicitly installed approval status binding can read submitted pending requests separately from event ingestion and model execution. PostgreSQL stores the request, external reference and polling history. A matched decision releases the waiting task through the existing claim query. LangGraph resumes the same thread and reevaluates policy. Chat events remain unclassified until a reviewed handler is available.
