# Phase 4 agent workflows

## Baseline

Phase 3 already provided five registry entries, one shared LangGraph, synchronous PostgreSQL checkpoints, structured Pydantic decisions, approvals, consent, action reservations, simulated adapters and a LiteLLM router. The previous journey scheduled outreach before qualification completed. Research could qualify but could not hand its findings back to a lead task. The isolated baseline passed 105 tests and skipped one.

## Execution and routing

Each role consumes a scoped AgentContext and returns a Decision containing at most one ActionProposal. YAML controls allowed actions, memory scopes and groups. Each row below adds personal OpenRouter as the last fallback. The attempt limit may stop a request earlier. xAI remains opt-in.

| Role | Ordered choices | Responsibility and scope |
| --- | --- | --- |
| Research | Groq fast, secondary Gemini, tutor economy | Review one record, note findings and cite its source to lead |
| Lead | Groq, secondary Gemini, tutor economy | Review pipeline summaries and assigned qualification facts without raw mail, qualify and delegate |
| Outreach | Primary Gemini, Groq, tutor economy | Use controlled templates, consent, stage and due follow-up state |
| Conversation | Primary Gemini, tutor economy, tutor premium | Review recent messages as untrusted data, suppress contact, propose quotes and calls |
| Delivery | Primary Gemini, tutor economy, tutor premium | Match signed requirements and amount, request order approval, track receipts and report exceptions |

The planning lead delegates research, research delegates a scoped review to lead, then lead can delegate outreach. The three-edge limit prevents further recursion. Within a parent task, assignment identity depends on run, parent, target and recipient. Changing objective wording cannot create another assignment. Research retains its existing evidence-checked qualification permission. A prospect must have consent and verified fit before outreach. Missing authority or budget evidence prevents qualification.

The shared policy uses ACT and TELL for permitted effects, WAIT for owner review and NEVER for denial. The gateway rechecks before dispatch. A due reminder requires a released job and an unanswered introduction. Suppression cancels outstanding reminder jobs and pending reminder tasks. The conversation role cannot grant consent. Order fingerprints include requirements and signed amounts. A change on resume blocks the old proposal. Delivery failure and uncertainty have evidence-backed states. An ambiguous write stays quarantined in the ledger pending a reviewed lookup. PostgreSQL cannot guarantee exactly-once external effects.

Graph state includes the inference ID and cumulative tokens. Task and approval events, waiting duration, policy decisions, interruptions, resumes and external outcomes are recorded in PostgreSQL. Attempt records include funding source. The routing summary separates tokens and microdollars by payer. Personal deployments lack configured per-million prices by default. A missing price produces an unknown cost and excludes the route under monetary caps. The router checks virtual task expiry before each reservation. Infrastructure time controls backoff. Premium fallback follows YAML order and the attempt budget, with no separate complexity classifier.

## Local verification

Use HTTP mode locally. The relay connects immediately when selected. Set MODEL_MODE=real only for intentional model usage.

```sh
TRANSPORT=http MODEL_MODE=fake docker compose up --build -d
docker compose --env-file /dev/null -p devpilotverify -f docker-compose.yml -f docker-compose.test.yml run --build --rm operator
```

Phase 4 passed 110 tests with one skip and four warnings. The simulated journey covers evidence handoff, introduction, pricing and discount review, restart, resumption, booking, separate delivery approval, delivery evidence and stop. Branches cover opt-out and changed requirements. Separate tests exercise rejection. The simulated adapter supplies fictional facts and signed scope. Live channel, calendar, policy and delivery mappings still require reviewed contracts. See the [market integration inventory](implementation-phase-5a.md).
