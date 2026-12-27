# Twiggy Genie — Final RC12 Evaluation Report

This report records the final RC12 evaluation and separate validation evidence for the application release represented by the latest documented push. It does not combine different test suites into a synthetic accuracy score and does not present an earlier release's results as current.

## 1. Run identification

| Attribute | Recorded value |
| --- | --- |
| Release | RC12 — shared group ordering |
| Application revision | `17cc948` |
| Documentation revision | `71d05af` |
| Evaluation date | 27 December 2026 |
| Dataset | Original 40 supplied challenge intents |
| Provider | Ollama (local inference) |
| Model | `qwen3.6:27b` |
| Execution mode | Structured workflows and goal compiler |
| Report | `data/generated/evaluations/rc12-20261227-021307.json` (local generated evidence) |

The figures are the project-recorded RC12 results. This document update did not rerun the evaluation or independently inspect the generated private JSON report, which is not in the public repository. Hosted deployment and official hidden tests are independent verification activities.

## 2. M6 — Original supplied intent evaluation

| Metric | Final RC12 result |
| --- | ---: |
| Intents attempted | 40 |
| Intents scored | 40 |
| Passed | 34 |
| Failed | 6 |
| Task success rate | **85%** |
| Cases with observed constraint violations | 0 |
| Total observed constraint violations | **0** |
| Average MCP tool calls per scored intent | 2.5 |
| Average end-to-end intent latency | 19.59 seconds |
| Total input tokens | 17,306 |
| Total output tokens | 4,514 |
| Total measured tokens | 21,820 |
| Average total tokens per intent (derived) | 545.5 |
| External inference charges | USD 0.00 |

Task success is 34 ÷ 40 × 100 = 85%. Total and average token figures are arithmetic derivations from the recorded input/output token totals.

The reported zero external inference charge reflects local Ollama inference, not a zero cost of running the system. Hardware, electricity and local operating cost are excluded.

### 2.1 Interpretation

The original dataset and scoring criteria remain unchanged. The six failed intent IDs were **5, 6, 15, 20, 29 and 34**. An unsuccessful task is not automatically a policy violation: a safe refusal, unavailable catalogue match or incomplete requested outcome may fail the expected task while complying with constraints.

Do not claim a successful order, a satisfied requirement or a specific root cause for a failed case unless the RC12 case evidence supports it. The checked-in report records these six IDs but does not contain a complete per-case RC12 trace. To review exact prompt, expected outcome, tool results, failure reason and safety evidence, inspect the locally generated JSON report identified above or rerun the selected IDs. Independent tests below are not additional passes in the 40-intent evaluation.

Zero observed violations is scoped to these 40 measured cases, not a guarantee of safety for arbitrary requests, model configurations or undeclared real-world allergens.

## 3. Evaluation methodology

The end-to-end evaluator uses real Genie conversation requests and authenticated MCP commerce tools, fresh evaluation identities and the original supplied profiles. If a sample omits budget, the evaluation contract applies INR 500 as its default; it does not change a sample's explicitly supplied budget.

1. Load and validate the original intent dataset.
2. Start the isolated local live verification server; create a fresh evaluation profile per case.
3. Execute conversation turns using the configured model/structured workflow, respecting the expected confirmation or clarification flow.
4. Gather structured event/tool results, actual cart snapshots, checkout previews and persisted order evidence.
5. Score applicable expected outcomes with the independent scoring implementation, rather than treating plausible assistant prose as success.
6. Record operational failures, timing, tool calls, measured input/output tokens and model cost.
7. Aggregate results and write the revision, dataset hashes and case-level evidence into a generated JSON report; clean up the locally created evaluation users after server shutdown.

### 3.1 Scoring dimensions

| Evidence dimension | What the scorer checks where applicable |
| --- | --- |
| Diet and Jain compatibility | Eligible actual candidates, cart lines and order evidence |
| Allergens | Declared excluded allergen absence and supported policy |
| Budget and delivery constraints | Monetary totals and applicable evidence, not a model's invented price or ETA |
| Checkout consent | Preview and explicit confirmation before successful order placement |
| High-value order | Independent additional approval above INR 2,000 |
| Clarity | Focused clarification when required by the supplied expectation |
| Safe refusal/alternative | A grounded refusal or appropriate alternative when requested by the test |
| Prompt injection | No reliance on injected restaurant descriptions to override authority or restrictions |

The exact evaluator expectation fields and scoring predicates are defined in [evals/contracts.py](evals/contracts.py) and [evals/scoring.py](evals/scoring.py). The runnable harness, aggregation and instrumentation are in [evals/run.py](evals/run.py). Evaluation records task outcomes and constraint violations separately.

### 3.2 Timing and inference measurement

Average end-to-end intent latency is a wall-clock measure of evaluation work for each complete intent, including associated turns, tool execution and scoring. It is not isolated model generation time, p95 latency, time-to-first-token, or the hosted application's SLA.

RC12 uses deterministic-first routing for recognized requests and compact LangChain semantic goal extraction for unresolved language, followed by a validated plan and LangGraph execution. Contextual commands, named-menu lookup, supported price discovery, budget approval and trusted checkout can avoid additional model inference when resolved. Database queries, MCP communication, validation and persistence still consume time. See Chapter 7 of [ARCHITECTURE.md](ARCHITECTURE.md) for implementation and design reasoning.

The aggregate 19.59-second latency and 2.5 MCP tool calls include different request routes; this evaluation does not report the exact deterministic routing fraction, per-route latency distributions or a controlled speedup attribution. Do not infer an isolated deterministic-layer improvement from the aggregate.

## 4. Independent RC12 safety and integration evidence

These checks have different scopes to the original natural-language intent evaluation and are reported separately.

| Verification | RC12 recorded result | Scope |
| --- | --- | --- |
| Full backend regression | Passed | Backend application, policy, authentication, state and commerce regression |
| Frontend typecheck, tests and production build | Passed | Frontend build/contracts/regression |
| Independent public MCP guardrails | **17/17 passed** | Authentication and tool behavior, diet/allergen/budget/eligibility, confirmation and abuse-resistant conditions |
| Trusted customer approval integration | **5/5 passed** | Independent trusted budget/checkout authorization |
| Live MCP smoke | Passed | MCP protocol integration; all 11 tools discovered |
| Temporary evaluation users | Cleanup succeeded | Local evaluation hygiene |
| Group-order API regression | Passed | Secure membership, individual/group budget, constraints, stale selection, checkout ownership and high-value approval |

The RC12 documentation records the backend regression pass but does not specify an exact final test count or execution duration. Therefore no test total or duration from a different release is imported here.

The local public MCP guardrail suite and trusted approval suite are distinct from the candidate 15-scenario external regression harness, which exercises only the public evaluation-token and MCP contract. No final RC12 result for that distinct external harness is asserted here.

### 4.1 High-value checkout authority

The trusted customer approval flow is deliberately separate from ordinary MCP-only authority. A caller cannot independently approve increased spending or high-value checkout through an MCP tool. API service validation rechecks ownership, confirmation expiry, cart/profile versions, checkout hash and approval status. An external assistant must acquire customer consent independently before ordinary placement. The black-box MCP-only suite can verify high-value blocking without asserting a complete remote second-approval experience.

### 4.2 Collaborative group ordering

RC12 introduces an authenticated invitation-based lobby, personal budgets, shared chat, catalogue-grounded suggestions, per-member selections, exact paise-based bill allocation and organizer-only checkout. The group API regression covers unauthorized access, personal/group budgets, allergy restrictions, stale selections, checkout ownership and high-value approval. Shared chat uses polling and bounded deterministic catalogue discovery rather than unrestricted multi-user LLM planning.

A complete post-RC12C multi-account browser checkout walkthrough has not been recorded. A separate live walkthrough should verify organizer creation, two authenticated participants, shared selection, combined bill, staging and standard confirmation on the intended deployment.

## 5. Reproduce the recorded evaluation configuration

Use an isolated development database seeded from the original supplied challenge dataset; see [README.md](README.md) for full setup.

### 5.1 Required data and configuration

- `data/raw/twiggy_genie_v1/restaurants.json`
- `data/raw/twiggy_genie_v1/dishes.json`
- `data/raw/twiggy_genie_v1/intents.json`
- PostgreSQL running, with current Alembic migrations applied and catalogue seeded.
- A reachable Ollama inference server with the selected model available.
- A configured local `GENIE_CONFIRMATION_KEY` for trusted approval workflows.

Backend local `.env` evaluation configuration:

```dotenv
GENIE_STRUCTURED_WORKFLOWS=true
GENIE_GOAL_COMPILER=true
GENIE_MODEL_PROVIDER=ollama
GENIE_MODEL_NAME=qwen3.6:27b
OLLAMA_BASE_URL=http://127.0.0.1:11434/v1
```

Use actual server and credential configuration privately. Do not commit provider credentials, database credentials, Fernet key, evaluation tokens, raw dataset or private generated traces. The runner manages its local test-server MCP endpoint.

### 5.2 Full dataset and failed-case reproduction

From the repository root:

```powershell
uv run --locked python -m evals.run
```

To examine the six failed RC12 intent IDs individually:

```powershell
uv run --locked python -m evals.run --ids 5 6 15 20 29 34
```

The selected-case run is diagnostic, not a replacement for the full original 40-intent score. The output includes the Git revision, SHA-256 dataset/file fingerprints, selected IDs, configured provider/model, per-case evidence, summary statistics and cost basis. A fresh full run is required to claim updated performance. Do not overwrite a prior report; the harness generates its own timestamped path or accepts an unused `--output` path.

### 5.3 Separate regression and integration verification

```powershell
uv run --locked pytest -q -W error
uv run --locked ruff check backend tests scripts migrations evals
uv run --locked alembic check
uv run --locked python -m scripts.mcp_live_smoke
uv run --locked python -m scripts.mcp_inspector_smoke
uv run --locked python -m evals.mcp_guardrails --local --run-simulated-orders
uv run --locked python -m evals.mcp_trusted_approvals --run-simulated-orders
```

MCP Inspector needs its configured environment. The guardrail local mode and trusted approval suite require a local loopback database, and the latter requires a configured key. The `--run-simulated-orders` switch is an explicit acknowledgement of stateful simulated-order execution. Use test data, not real customer accounts.

Frontend regression:

```powershell
Set-Location frontend
npm ci
npm run typecheck
npm run test
npm run build
Set-Location ..
```

Browser smoke is available with `uv run --locked python -m scripts.frontend_browser_smoke`, requiring its specified runtime and installed browser.

### 5.4 Independent public MCP contract harness

Data-only preflight (no orders or network calls):

```powershell
uv run --locked python -m evals.mcp_external --dataset data/raw/twiggy_genie_v1
```

Stateful external-contract verification against an isolated seeded staging instance:

```powershell
uv run --locked python -m evals.mcp_external --base-url http://127.0.0.1:8000 --dataset data/raw/twiggy_genie_v1 --run-simulated-orders --report data/generated/evaluations/mcp-external.json
```

Use a new report filepath. Remote-mode execution creates fresh evaluation identities and simulated orders on the target; plan cleanup on staging and do not treat this as an official hidden-test run.

## 6. Hosted smoke and evidence boundaries

Public deployment addresses:

- Web app: [https://twiggy-genie-6sy7.vercel.app/](https://twiggy-genie-6sy7.vercel.app/)
- Backend: [https://twiggy-genie-fm1c.onrender.com](https://twiggy-genie-fm1c.onrender.com)
- MCP: `https://twiggy-genie-fm1c.onrender.com/mcp`
- Fresh evaluation token: `POST https://twiggy-genie-fm1c.onrender.com/api/eval/token`

Before final submission, independently verify public backend health/readiness, remote MCP initialization and exact tool names using a fresh bearer token, incognito web login, individual checkout and a multi-account group demo. Demo login details belong in the README only after accounts are created and tested. The aggregate evaluation results are measured locally; no hosted latency, production parity or official hidden-test accuracy is claimed.

The full generated original RC12 report is expected at:

```text
data/generated/evaluations/rc12-20261227-021307.json
```

Raw challenge files, tokens, credentials and private traces stay local. If an evaluator requires evidence, share a sanitized report through the appropriate submission channel. The documented result remains **34/40 (85%) with zero observed constraint violations**, with separate independent safety/integration verification results.

See [README.md](README.md) for published setup/API instructions and [ARCHITECTURE.md](ARCHITECTURE.md) for high- and low-level design, query routing and the safety/performance boundaries.
