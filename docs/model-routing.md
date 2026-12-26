# LiteLLM deployments and budgets

Set `MODEL_MODE=real` for the shared LiteLLM router or `MODEL_MODE=fake` for deterministic local operation. The isolated Compose overlay blanks credentials and selects fake mode. Real mode never falls back to fake. Keep keys in the ignored .env or a secret manager. Avoid sharing expanded Compose configuration.

| Deployment | Provider-qualified model variable | Credential variable |
| --- | --- | --- |
| gemini_primary, gemini_secondary | GEMINI_PRIMARY_MODEL, GEMINI_SECONDARY_MODEL | GEMINI_API_KEY |
| groq, groq_fast | GROQ_MODEL, GROQ_FAST_MODEL | GROQ_API_KEY |
| xai | XAI_MODEL | XAI_API_KEY |
| openrouter_fallback | OPENROUTER_MODEL | OPENROUTER_API_KEY |
| tutor_economy, tutor_premium | LLM_PAID_MODELS_JSON entries | LLM_PAID_TUTOR_KEY |

Use complete IDs such as `groq/<id>`, `xai/<id>`, `gemini/<id>` and `openrouter/<provider>/<id>`. Set each model to one authorized for the corresponding account. The base URLs are in config/models.yaml. Groq and xAI default to JSON mode. Groq GPT-OSS models use low reasoning effort. Gemini and xAI omit temperature to use provider defaults. Set structured_output to false for other deployments that require JSON mode. All responses must validate as a Decision.

## Paid deployments

Use the supplied JSON array as a single-quoted value of LLM_PAID_MODELS_JSON. Each record requires model, tier, api_base, api_key_env, input_usd_per_million and output_usd_per_million. Use decimal prices in USD per million tokens. Inline keys are rejected. The current tutor registry accepts the reviewed OpenRouter endpoint https://openrouter.ai/api/v1 and dedicated variable names matching `LLM_PAID_<NAME>_KEY`. Compose passes LLM_PAID_TUTOR_KEY. Additional names require explicit pass-through and a blank test override. Missing credentials skip the deployment. Personal OpenRouter credentials are never substituted for tutor credentials.

Each record gets a `tutor_<tier>` alias. Repeated tiers get suffixes _2, _3 and so on. In a group's deployments list, `"tutor:*"` expands to those aliases in registry order. The selectors `"tutor:economy"` and `"tutor:premium"` expand only the matching tier. Active groups end in personal OpenRouter. xAI requires explicit selection. Remove this marker from groups that should exclude paid models, and check their agent overrides. A routed request can incur charges if a paid deployment is selected. Price and usage are accounted separately for each alias even when two aliases share the same model ID.

## Agent preferences and limits

Choose a group in the relevant config/agents YAML. An optional ordered list of deployment aliases is tried first. The group's remaining entries follow in order, with duplicates removed. For example, to prefer Groq followed by xAI for one agent, set these two fields in its existing file.

```yaml
model: fast
model_preferences: [groq_fast, xai]
```

The full attempt cap includes retries and fallbacks. With all credentials configured, a short attempt budget may end before later providers are reached. Missing credentials and disabled or cooling deployments do not consume an attempt. Authentication errors disable deployments sharing that credential. Unsupported models are skipped. Transient failures use capped exponential backoff with jitter and can switch immediately to an eligible alternative.

Configure defaults in config/models.yaml. Nonempty environment variables override the corresponding settings.

- LLM_MAX_TOTAL_ATTEMPTS and LLM_ATTEMPTS_PER_MODEL limit attempts per inference and deployment.
- LLM_REQUEST_TIMEOUT, LLM_TOTAL_TIMEOUT and LLM_COOLDOWN_SECONDS control per-call timeout, overall timeout and rate-limit cooldown in seconds.
- LLM_REQUEST_TOKENS caps input and output across attempts. Task.token_limit controls cumulative task tokens.
- LLM_REQUEST_MICROS, LLM_TASK_MICROS and LLM_SESSION_MICROS set integer microdollar limits. Use router.agent_daily_micros for per-agent simulated-day caps. Blank values retain YAML settings. The default monetary caps are unset.
- Configure both prices for personal deployments when using cost limits. Unknown prices are recorded as unknown and excluded under an applicable monetary cap. Each estimate rounds up to an integer microdollar. PostgreSQL reservations are reconciled with reported usage. Audit events retain model, deployment, tier, latency, fallback reason, usage and cost. The run summary includes deployment_micros.

## Independent smoke check

These commands bypass the normal database entrypoint and relay. The first reads configuration only. The second makes one potentially billable request to the selected deployment, with no fallback. Replace groq_fast with any configured alias. The standalone check applies configured token and cost ceilings to the individual probe. It does not consult or update a running session's cumulative ledger.

```sh
docker compose run --build --rm --no-deps --entrypoint python operator -m devpilot.models.smoke --list
docker compose run --rm --no-deps --entrypoint python operator -m devpilot.models.smoke --live groq_fast
```

Run the isolated suite without live provider traffic.

```sh
docker compose -p devpilotverify -f docker-compose.yml -f docker-compose.test.yml run --build --rm operator
```

Smoke checks allow up to 1,024 output tokens for Gemini, Groq and xAI and 256 for OpenRouter, subject to deployment limits. Failures include a sanitized reason and HTTP status when available. The offline tests in `tests/unit/test_provider_wire.py` exercise LiteLLM request construction with mocked HTTP responses. Only a live check verifies account access and model availability.
