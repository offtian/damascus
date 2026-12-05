# Damascus: decisions

The critical decisions behind Damascus and the questions still open. This file wins over anything in `thoughts/`. All decisions here were made by Ollie on 5 Dec 2026 unless a row says otherwise. What is being built and why is in the [PRD](prd.md).

## At a glance

- **All local, no hosting cost.** Everything runs on your M3 Max (64 GB): orchestrator, gate(), Slack bot, relay, Postgres, Ollama models, and the worker boxes as local Docker containers. The only spend is hosted-model tokens for the coding baselines. Modal (your $30 credit), Vercel Sandbox and an always-on Hetzner server are kept as later alternatives.
- **Personal project.** No Kubernetes, EKS or multi-tenancy. Check your employment contract's IP and outside-activity terms before Plan 2 Phase 1.
- **Eval repo:** `openai/openai-agents-python`.
- **Memory is tested first.** Plan 4 Phase 0 tests whether memory helps a coding agent at all, before the factory is built.
- **Three fences beyond the box (Plan 1):** gate() runs its own tests instead of trusting GitHub Actions, the relay is hardened against a real LiteLLM advisory, and the agent cannot edit protected paths such as gate() and the graders.
- **Trade-off accepted:** Docker on a Mac isolates boxes less well than a microVM sandbox. What holds and what is weaker is set out in the [plans overview](../thoughts/plans/00-overview.md).

## Confirmed decisions

These apply to every plan and are not re-argued in them.

- **Agent loop on OpenAI Agents SDK, Responses path** (`OpenAIResponsesModel`). You want open-weights models (Ollama) in the loop; Ollama serves the Responses API, so local and hosted models can share one code path. Ollama reports a reply cut off by the output limit as completed, so the loop detects truncation from the output token count.
- **Python throughout**, with pyright strict, frozen models, closed-enum verdicts and Hypothesis tests on the orchestrator and gate(). One language keeps the ML, eval and agent code in one toolchain.
- **Models:** open weights via Ollama in dev; a hosted model is allowed for coding steps, at least as an eval baseline.
- **Baseline arms:** mini-swe-agent (main, works with any model), OpenHands CLI (strong scaffold) and Codex CLI (hosted models only) run in the evals through Inspect AI + inspect\_swe, so Damascus has to beat something real.
- **Software factory trust boundaries:** plain-code orchestrator is the only GitHub writer; dev box offline after setup; model keys only via a relay with per-box keys; plain-code gate() reads verdicts and the results of tests it runs itself, never worker prose or GitHub Actions status; the agent cannot edit protected paths; reviews run in their own boxes; boxes live at most one hour; you merge.
- **Learning loop on top of the factory:** send-backs, gate results, review states and merges are the outcome signal; only trusted-provenance learnings enter the offline box.
- **First use case:** AI SDLC coding agent via Slack. POC scope is Slack plus GitHub against Damascus's own repo, PRs only. Notion and Obsidian are MVP.
- **Scope today:** planning only. No code or PRs until you approve a plan's Phase 1.

## Decision log

The plans cite these by T-number. Decided items stay listed so the numbers keep working.

| # | Item | Why it matters | Status | Blocks |
| --- | --- | --- | --- | --- |
| T1 | Seed repo: `openai/openai-agents-python` (MIT); mine only PRs merged after the models' training cutoffs. **Split date 1 Jul 2026**: after the June 2026 cutoff of Claude Sonnet 5.5 and the April 2026 release of the Qwen3.6 open weights | Source of eval tasks | **Decided** (5 Dec); split date set by step 1.1 | Nothing |
| T2 | Hardware: Apple M3 Max, 64 GB | Sets local models and concurrency | **Decided** (5 Dec) | Nothing |
| T3 | Personal project. Check your employment contract's IP and outside-activity terms before Plan 2 Phase 1 | Accounts; firm code and notes stay out | **Decided**; contract check is yours | Nothing in planning |
| T4 | **Hosted baseline model and monthly token budget** \[TBC\]. Recommended default: Claude Sonnet 5.5 (`claude-sonnet-5-5`) for the hosted arm and Codex arm runs, capped at **$50 a month** by the relay; revisit after Phase 0 measures cost per run | The only spend in the POC | Open: you name the model and figure, or accept the default | Plan 4 Phase 0 run |
| T5 | Baseline agents: mini-swe-agent (main), OpenHands CLI (strong scaffold), Codex CLI with hosted models only; all via Inspect AI + inspect\_swe | Fair comparison across local and hosted models | **Decided** (5 Dec) | Nothing |
| T6 | **Postgres + pgvector instead of Neo4j** \[TBC\] | Changes Plan 3 schema and ops | Open (recommended: Postgres + pgvector, which Hindsight also uses) | Plan 3 Phase 2 |
| T7 | **Worker LLMs (extractor, guards, reviewers) local or hosted** \[TBC\] | Cost, quality, whether transcripts leave your Mac | Open (recommended: local on Ollama, given all-local) | Plan 3 Phase 3 |
| T8 | **Personal Slack workspace and GitHub account for the apps** \[TBC\] | Apps need somewhere to be installed | Open | Plan 2 Phase 1 |
| T9 | Hosting: all local, no hosting cost; $30 Modal credit kept for later | The Mac is the only compute | **Decided** (5 Dec) | Nothing |
| T10 | Open source picks: Temporal, hardened LiteLLM, Hindsight spike, SDK sandbox Memory as extractor candidate, Horizon-Labs guard + Prompt Guard 2 (licence check still needed), Inspect AI + inspect\_swe, Harbor format (RepoLaunch dropped: it is an LLM agent, and one repo with a lockfile needs only a plain Dockerfile), GEPA / gskill + SWE-smith after Gate 1; MKG design only | Adopt rather than build | **Decided** (5 Dec) | Nothing |
| T11 | Audit changes: Phase 0, walk-forward split, paired promotion rule, protected paths, gate-owned test runs, CI without secrets, guards on every learning, secret scan at capture | Close the blind spots before Phase 1 code | **Decided** (5 Dec) | Nothing |
| T12 | Local eval schedule: Phase 0 in one or two evenings; Gate 1 in about two to three weeks of overnight runs, one seed first | All runs share one Mac | **Decided** (5 Dec) | Nothing |
| T13 | **Agent traces:** OpenInference instruments the Agents SDK; a box prints its spans as text and the Mac loads them into a local MLflow server | Seeing what an agent did without SQL. MLflow holds prompts and tool output **unscanned**; it is a debugging view only, and nothing reads decisions from it. The event log with its secret scan is still the capture path for memory | **Decided** (5 Dec), including the unscanned local store | Nothing |

**Still open:** T4 (hosted model and budget, with a recommended default), T6, T7 and T8. Phase 0 can start as soon as T4 is settled.
