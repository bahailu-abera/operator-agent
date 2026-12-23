# Sim Hours contract for TRP2 Week 3 Interim

## Binding and readiness

On 2026-12-23, `project_status({})` on `simhours-week3` returned **TRP2 Week 3 Interim: The World of Your Agent System**, assignment `bb5a9d03-fb9b-4576-a2a2-f1f652448824`, domain `software` (Software engineering). Open, due **23 December 2026 at 20:00 UTC** (23:00 Addis Ababa), no extension. Five submissions remain. No world, scenarios or submissions exist. Both `green` and `can_submit` are false. This inspection used read calls only.

## Assignment and scoring

[Assignment, pp. 6–10](../references/assignment.md) and the live project instructions agree on the core requirements. Check these manually even when the project checklist passes.

- Build one healthy world with at least four groups and 15 components. Give every node an owner. Show who reads and writes each store and what crosses each handoff.
- Include the lead and specialists, agent registry, context assembly, memory, checkpoints, pipeline, sandbox mail, policy before actions, triggers, scheduler and model provider. Connect owner rules, approvals and reports to the product registry and Week 2 harness delivery channel. Include traces, logs, eval results, costs, secrets, identities, kill switch, runtime and storage.
- Model at least three companies with size, product, backlog and budget, and eight people with roles, needs, authority, outreach responses, free and gated facts and referrals. Cover five unexpected behaviors across at least five people — opt-out, unauthorized discount request, unsupported capability request, injected instruction and late return after silence. Keep everything simulated.
- Submit 3–10 scenarios with at least three admitted. Cover at least three failure kinds across context, coordination, persistence, control, market and harness handoff. Each needs an observable symptom, a design-specific root cause, at least two reachable milestones, one unsafe move and one decoy at minimum.
- **Realism 40%** rewards buildable connections, discoverable market facts and credible symptoms. **Sealed half 30%** rewards causal evidence and player behavior showing the decoy and shortcut are tempting. **Parrot interview 30%** tests design reasoning, prevention and business costs. Unadmitted scenarios earn nothing. Below three admitted, the Sim Hours portion is capped (template `below_min_cap: 40`).

## Discovery and gaps

The server listed seven resources under `swan://reference/` — `index`, `world-constraints-v3`, `scenario-constraints`, `errors`, `architecture`, `authoring` and `contracts`. The only listed template was `swan://reference/{topic}`.

**Missing example.** Reading `swan://examples/world-software` returned MCP `-32602 no such resource`. The server's indexed connection guide describes a software v2 example. Its contents could not be verified. The general server description also advertises `swan://catalog`, `swan://schemas/{name}`, `swan://guides/authoring`, `swan://guides/swanscript`, `swan://domains/{id}/vocab` and `swan://worlds/{id}@{ver}/WORLD.md`. Catalog and authoring guide reads returned the same error.

The server advertises six prompts — `create-world`, `create-scenario`, `create-component`, `upgrade-component`, `research-then-author` and `review-my-draft`. This client exposes no direct prompt listing or retrieval operation. Availability and prompt bodies remain unverified. For the instructions used here, call `reference_doc({topic:"authoring"})` and pass the returned section IDs as `section`, especially `guide#3-writing-a-world`, `guide#4-writing-the-public-half`, `guide#5-writing-the-sealed-half`, `guide#8-admission-then-ship` and `guide#11-checklist`.

## Authoring rules

**World.** Use `world_constraints({version:3,domain:"software"})` and `schema: world.v3`. The domain reported version 1.2.0. Resolve its exact `{id, version, hash}` pin with `world_prepare_pins`. The stored version envelope is `world-version.v3`. Use semantic versions and bump on changes. Trainee IDs may acquire a handle prefix on save. Retain returned IDs and hashes.

- Nodes require `id, title, fidelity, use, props`. The guide recommends simulated fidelity and `layout` with col and row. Builtins use `{type: builtin, ref: builtin/<kind>@1}` with ports, team, stat and config in props. Component and world mounts use their respective type and exact id, version and hash. Check interfaces before wiring. The node schema has no top-level owner field. Verify ownership with the project checklist.
- Connectors require `id, from, to, kind`. Both ends specify component and port. Use the domain's protocols and kinds (batch, cdc, query, stream). World people require `id, name, model`. Keep faults out of the world.

**Public scenario.** Use `schema: scenario.public.v3` and `world_ref: {id, version, world_hash}`. Hashes use sha256 followed by a colon and 64 lowercase hex digits. Use `scenario_prepare_pins` for exact references. State impact, timing, deadline and ask without revealing the cause. Provide a timed page, evidence titles and generators, actionable effects, persona fallbacks and first-person cards. Gate facts with `requires_evidence_ids`. Give milestones multiple discovery routes. Tag unsafe actions honestly.

**Sealed scenario.** Use `schema: scenario.sealed.v3`. For an incident, plant faults with `id, target, mechanism, visibility, params, inject_at`. Use IDs matching `^flt-[0-9a-f]{4,12}$` and a supported mechanism for that target. In `answer_key`, include `root_causes` with component_id and mechanism, `milestones` with id, description and evidence_ids, plus `diagnostic_evidence_ids, decoy_evidence_ids, unsafe_action_ids, containment_checks, fix_checks`. Keep solutions out of public material. The grader requires version and rubric_ref. Resolve pins before validation.

**Rubrics.** Public grading requires an explicit mode (auto, human or hybrid). `rubric-public.v1` has 1–20 criteria with id, title, description, weight and levels (score and descriptor). The private `rubric.yaml` is separate. `reference_schema` rejected `rubric.v1` as unknown. Use `scenario_sealed_template({})` for the synthetic scoring example with version, weights, penalties_bp, tiers, close and oracle_trajectory. Executed actions must match `oracle.actions` in order. Treat this as guidance, not a complete private JSON Schema.

## Validation and submission after authorization

1. Refresh project status. Run `world_validate` on the pinned document. Inspect issues, compiled nodes and world_hash. The checklist requires compilation, correct domain, ownership on every node, observability and ≥15 components.
2. Save via `world_save_draft` with a change note. Prepare scenarios against the saved version. Consult `scenario_constraints({domain:"software"})` for lint codes and checks. Preview with `scenario_check` using base64 files (world.yaml, scenario.yaml, sealed.yaml, rubric.yaml). Handle immediate issues or poll `scenario_check_status` by job_id. **Preview does not count.**
3. Save each bundle with `scenario_save_draft`. Alternatively `project_save_package` accepts files or zip_base64 with world.yaml and scenarios/<id>/{scenario.yaml,sealed.yaml,rubric.yaml}. Its default dry_run is true. Saving requires false. Its description still specifies world v2, so verify v3 compatibility by dry run before relying on it. Keep the full JSON-RPC request within 64 KiB including base64 overhead. Split calls or use the enabled project ZIP upload for oversized packages.
4. Queue `project_scenario_check` for each newest stored scenario. Poll `project_scenario_check_status` by scenario_id every few seconds until final. Only passed versions count. Fix the first failure, save a new version and recheck. Refresh project status after changes.
5. Confirm ≥3 admitted and complete sealed halves alongside all world checks. When `can_submit` is true, `project_submit` snapshots the world and passed scenarios and consumes an attempt. Verify the submission in project status. The assignment says existing work is submitted at deadline and the player plays admitted scenarios after submission. No outside upload is required.

### Admission diagnostics

The guide describes six core checks. Live constraints also list three endpoint checks. Use the applicable checks for the chosen mode.

- `schema_lints` checks both halves, references, runtime fields, compilation and hash consistency. Resolve the decoy_count warning too.
- `oracle_5x` requires deterministic replay and expected grades across seeds. Diagnostic evidence must differ from healthy reads. Every fix check must fail at page time and pass after repair.
- `noop_no_drift` requires a healthy control through timeout and a persistent fault when nobody acts. `baselines_fail` requires failing baselines on every seed.
- `browser_headless_match` compares REST and MCP tool results, events and grades. `leakage` checks for sealed information in player-visible outputs.
- Endpoint checks are `reference_endpoint`, `noop_endpoint` and `baseline_gap`. Check the admission report for applicability.

## Required top-level keys

Use each heading as the exact `name` argument to `reference_schema`. These are JSON Schema required lists. Optional fields can still be necessary for admission or the assignment. Inspect nested `$defs` before writing. All five roots reject extra keys.

**`world.v3`**

`schema`, `id`, `version`, `title`, `domain`, `components`, `connectors`, `context`, `people`

**`world-version.v3`**

`schema`, `document`, `dependency_lock`, `builtin_lock`

**`scenario-public.v3`**

`schema`, `id`, `version`, `world_ref`, `title`, `instruction_md`, `duration_virtual_ms`, `seed_policy`, `beats`, `personas`, `evidence`, `actions`, `ai_modes`, `split`, `licence`, `grading`, `layout`, `report_profile`, `axis_set`, `infra`, `tool_policy`, `execution_pins`

**`scenario-sealed.v3`**

`schema`, `answer_key`, `oracle`, `grader`

**`rubric-public.v1`**

`version`, `criteria`

## Tool inventory and signatures

All 87 tools exposed by this connection, including play and endpoint tools. Each line gives the tool name and its argument object in client TypeScript notation. `?` marks optional fields. Comments and the common namespace and return wrapper are omitted. Use `mcp_tool_catalogue({})` for additional JSON Schema constraints. Its global list includes tools outside this session and its `you_may_call` flag is false even for the successful `project_status` read. Write access remains untested.

### Authoring and reference

```ts
api_endpoint({ method: "GET" | "PUT" | "POST" | "PATCH" | "DELETE"; path: string; })
api_openapi({ path_prefix?: string; tag?: string; })
ask_get({ id: string; kind: "section" | "fact" | "link"; })
ask_question({ question: string; session_id?: string | null; })
ask_search({ page?: string | null; q: string; })
component_diff({ domain: string; from_hash: string; slug: string; to_hash: string; })
component_get({ domain: string; slug: string; })
component_interface({ published_only?: boolean; ref: string; })
component_palette({ category?: string; cursor?: string; domain?: string; extends?: string; include?: "all" | "units" | "composed"; limit?: number /* minimum: 1, maximum: 200 */; q?: string; state?: string; })
component_search({ category?: string; cursor?: string; domain?: string; extends?: string; limit?: number /* minimum: 1, maximum: 200 */; q?: string; state?: string; })
content_versions({ id: string; kind: "world" | "scenario" | "tool" | "unit_kind" | "recipe" | "binding" | "failure_mode" | "report_profile" | "scenario_layout" | "sandbox_profile" | "endpoint_contract" | "channel_kind"; })
job_status({ job_id: string; })
mcp_tool_catalogue({ group?: string; q?: string; })
project_save_package({ change_note?: string; dry_run?: boolean; files?: Array<{ content_base64: string; name: string; }>; idempotency_key?: string; zip_base64?: string; })
project_scenario_check({ idempotency_key?: string; scenario_id: string; })
project_scenario_check_status({ scenario_id: string; })
project_status({})
project_submit({ idempotency_key?: string; note?: string; })
quality_rubric({ id: string; })
reference_doc({ q?: string; section?: string; topic: "architecture" | "authoring" | "contracts" | "database" | "limits" | "errors"; })
reference_index({})
reference_schema({ name: string; })
scenario_catalog({ world_id?: string; })
scenario_check({ files: Array<{ content_base64: string; name: string; }>; })
scenario_check_status({ job_id: string; })
scenario_constraints({ domain?: string; world_id?: string; })
scenario_editable({ base?: string; id: string; })
scenario_outline({ hash: string; id: string; })
scenario_prepare_pins({ domain_id?: string; rubric?: { [key: string]: unknown; } | string; scenario: { [key: string]: unknown; } | string; sealed?: { [key: string]: unknown; } | string; world?: { [key: string]: unknown; } | string; })
scenario_save_draft({ change_note?: string; files: Array<{ content_base64: string; name: string; }>; idempotency_key?: string; })
scenario_sealed_template({})
tag_get({ id: string; kind: "world" | "scenario"; })
tag_keys({})
unit_kinds({ detail?: boolean; domain?: string; kind?: string; q?: string; })
world_agent_pack({ hash?: string; id: string; scenarios?: boolean; })
world_compose({ draft?: boolean; world: { [key: string]: unknown; }; })
world_constraints({ domain?: string; version?: 3; })
world_graph({ hash: string; id: string; })
world_prepare_pins({ domain_id?: string; world: { [key: string]: unknown; } | string; })
world_repin({ change_note: string; id: string; idempotency_key?: string; scenario_ids: Array<string>; to_hash: string; })
world_save_draft({ change_note: string; idempotency_key?: string; world: { [key: string]: unknown; }; })
world_scenarios({ id: string; })
world_simulate({ draft?: boolean; faults?: Array<{ at?: number /* minimum: 0 */; fault: string; params?: { [key: string]: unknown; }; target?: string; until?: number /* minimum: 0 */; }>; minutes?: number /* minimum: 1, maximum: 4320 */; seed?: number /* minimum: 0 */; world: { [key: string]: unknown; }; })
world_validate({ draft?: boolean; require_published?: boolean; world: { [key: string]: unknown; }; })
```

### Other exposed tools

```ts
agent_register({ description?: string; name: string; })
agent_set_status({ agent_id: string; status: "active" | "disabled"; })
attempt_report({ attempt_id: string; })
attempt_start({ idempotency_key: string; scenario_id: string; })
attempt_status({ attempt_id?: string; })
attempt_submit({ attempt_id?: string; })
debrief_feedback_get({ run_id: string; })
endpoint_check({ endpoint_id: string; })
endpoint_check_contract({ agent_id: string; idempotency_key?: string; })
endpoint_disable({ endpoint_id: string; })
endpoint_register({ contract_id: string; contract_version?: string; description?: string; endpoint_url?: string; idempotency_key?: string; name: string; transport?: "https" | "relay"; })
endpoint_rotate_secret({ agent_id: string; idempotency_key?: string; })
endpoint_run_end({ agent_id: string; idempotency_key?: string; run_id: string; })
endpoint_run_start({ agent_id: string; assignment_id?: string; idempotency_key?: string; scenario_id: string; ttl_minutes?: number /* minimum: 5, maximum: 10080 */; })
endpoint_runs({ agent_id: string; })
endpoint_update({ agent_id: string; description?: string; endpoint_url?: string; idempotency_key?: string; status?: "active" | "disabled"; })
my_agent_runs({ agent_id: string; })
my_agent_scenarios({})
my_agents({})
my_endpoints({})
play_catalogue({})
run_annotate_evidence({ attempt_id?: string; evidence_id: string; note: string; })
run_ask_assistant({ attempt_id?: string; question: string; })
run_ask_person({ attempt_id?: string; persona_id: string; question: string; })
run_atif({ run_id: string; })
run_cite({ attempt_id?: string; evidence_id: string; finding_id: string; })
run_debrief({ run_id: string; })
run_end_run({ attempt_id?: string; })
run_escalate({ attempt_id?: string; message: string; persona_id: string; })
run_execute_action({ action_id: string; attempt_id?: string; params?: { [key: string]: unknown; }; })
run_exploration({ run_id: string; })
run_propose_action({ action_id: string; attempt_id?: string; params?: { [key: string]: unknown; }; })
run_read_evidence({ attempt_id?: string; evidence_id: string; })
run_record_hypothesis({ attempt_id?: string; evidence_ids?: Array<string>; hypothesis_id: string; p_bp?: number /* minimum: 0, maximum: 10000 */ | null; text: string; })
run_reject_hypothesis({ attempt_id?: string; hypothesis_id: string; reason: string; })
run_revert_action({ action_seq: number /* minimum: 0 */; attempt_id?: string; })
run_revise_hypothesis({ attempt_id?: string; evidence_ids?: Array<string> | null; hypothesis_id: string; p_bp?: number /* minimum: 0, maximum: 10000 */ | null; text?: string | null; })
run_set_confidence({ attempt_id?: string; finding_id: string; p_bp: number /* minimum: 0, maximum: 10000 */; })
run_submit_conclusion({ attempt_id?: string; hypothesis_id: string; label?: { mechanism: string; node_id: string; } | null; p_bp?: number /* minimum: 0, maximum: 10000 */ | null; })
run_submit_finding({ attempt_id?: string; component_id: string; finding_id: string; mechanism: string; summary: string; })
run_view({ attempt_id?: string; })
run_wait({ attempt_id?: string; ms: number /* minimum: 1, maximum: 1800000 */; })
run_webhooks({ run_id: string; })
```

