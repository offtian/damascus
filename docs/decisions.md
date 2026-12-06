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
| T1 | Seed repo: `openai/openai-agents-python` (MIT); mine only PRs opened and merged after the models' training cutoffs. **Split date 1 Jul 2026**: after the June 2026 cutoff of Claude Sonnet 5.5 and the April 2026 release of the Qwen3.6 open weights | Source of eval tasks | **Decided** (5 Dec); split date set by step 1.1 | Nothing |
| T2 | Hardware: Apple M3 Max, 64 GB | Sets local models and concurrency | **Decided** (5 Dec) | Nothing |
| T3 | Personal project. Check your employment contract's IP and outside-activity terms before Plan 2 Phase 1 | Accounts; firm code and notes stay out | **Decided**; contract check is yours | Nothing in planning |
| T4 | **Hosted baseline model and monthly token budget**. Claude Sonnet 5.5 (`claude-sonnet-5-5`) for the hosted arm and Codex arm runs, capped at **$50 a month** by the relay; revisit after Phase 0 measures cost per run. No hosted call is made until you add a provider key to the relay and a cost estimate from local pilot runs is written down | The only spend in the POC | **Decided under delegation** (5 Dec): the recommended default, taken by Claude when you asked it to decide; overturn by editing this row | Adding the key |
| T5 | Baseline agents: mini-swe-agent (main), OpenHands CLI (strong scaffold), Codex CLI with hosted models only; all via Inspect AI + inspect\_swe | Fair comparison across local and hosted models | **Decided** (5 Dec) | Nothing |
| T6 | **Postgres + pgvector instead of Neo4j** | Changes Plan 3 schema and ops | **Decided under delegation** (5 Dec): Postgres + pgvector, the recommended option; Hindsight also uses it | Nothing |
| T7 | **Worker LLMs (extractor, guards, reviewers) local** on Ollama through the relay | Cost, quality, whether transcripts leave your Mac | **Decided under delegation** (5 Dec): local, the recommended option given all-local | Nothing |
| T8 | **Personal Slack workspace and GitHub account for the apps** \[TBC\] | Apps need somewhere to be installed | Open | Plan 2 Phase 1 |
| T9 | Hosting: all local, no hosting cost; $30 Modal credit kept for later | The Mac is the only compute | **Decided** (5 Dec) | Nothing |
| T10 | Open source picks: Temporal, hardened LiteLLM, Hindsight spike, SDK sandbox Memory as extractor candidate, Horizon-Labs guard + Prompt Guard 2 (licence check still needed), Inspect AI + inspect\_swe, Harbor format (RepoLaunch dropped: it is an LLM agent, and one repo with a lockfile needs only a plain Dockerfile), GEPA / gskill + SWE-smith after Gate 1; MKG design only | Adopt rather than build | **Decided** (5 Dec) | Nothing |
| T11 | Audit changes: Phase 0, walk-forward split, paired promotion rule, protected paths, gate-owned test runs, CI without secrets, guards on every learning, secret scan at capture | Close the blind spots before Phase 1 code | **Decided** (5 Dec) | Nothing |
| T12 | Local eval schedule: Phase 0 in one or two evenings; Gate 1 in about two to three weeks of overnight runs, one seed first | All runs share one Mac | **Decided** (5 Dec) | Nothing |
| T13 | **Agent traces:** OpenInference instruments the Agents SDK; a box prints its spans as text and the Mac loads them into a local MLflow server | Seeing what an agent did without SQL. MLflow holds prompts and tool output **unscanned**; it is a debugging view only, and nothing reads decisions from it. The event log with its secret scan is still the capture path for memory | **Decided** (5 Dec), including the unscanned local store | Nothing |
| T14 | **Relay:** LiteLLM v1.111.0 pinned by digest and cosign-verified, with its own Postgres container for virtual keys, behind a standard-library front proxy that allows only the two model routes, listed body fields and function tools. Keys are bound to named models, expire with the box and carry a dollar budget. v1.111.0 has one open advisory (GHSA-mr5r-2ffj-28wp, on routes the proxy blocks); move to 1.112.2 on or after 11 Dec | Every model call from a box goes through it | **Decided under delegation** (5 Dec) | Nothing |
| T15 | **Scorer for eval runs** (`tests/test.sh` per task, a grader and so a protected path): written by Claude as new files in its own PR. Your merge is the sign-off; scores before then are provisional. Existing protected files stay untouched | Defines what solved means in Phase 0 and Gate 1 | **Decided under delegation** (5 Dec); waits on your merge | Phase 0 results counting |
| T16 | **Eval runs are capped by turns only**: 100 model turns (`turn_limit`), no token cap. The plan said turns and tokens. A token cap would charge the memory text on every turn and give the memory arm fewer turns; tokens are still logged. A hosted run's relay key gets a budget above the 100-turn worst case, so the turn cap ends runs, not the budget. Local models cost $0, so relay budgets never limit them; their limits are the turn cap and the dev loop's own caps | Fairness between memory-on and memory-off arms; hosted spend | **Implemented, not yet confirmed by you** (6 Dec). If 100 turns breaks the $50 a month in T4, lower `turn_limit` for both arms | Hosted runs |
| T17 | **Memory arm gets the memory file in its prompt.** mini-swe-agent does not load `AGENTS.md`, so the file cannot sit in the checkout. Both arms get the same checkout | What Phase 0 compares | **Implemented, not yet confirmed by you** (5 to 6 Dec); the file itself awaits your review | Phase 0 results counting |
| T18 | **Task mining skips PRs opened before the split date**, not only those merged before it. A PR opened earlier had its diff public before the cutoff. A task image is the parent commit without git history, since the history contains the fix | Contamination of eval tasks | **Implemented, not yet confirmed by you** (5 Dec) | Nothing |
| T19 | **One Temporal workflow per ticket revision**, not per ticket: a spec revision is a new ticket. The protected-path check runs straight after the dev box, before any other box sees the patch, and takes changed paths from git. The merge signal names a PR, so only the PR the run opened completes the ticket | Orchestrator shape | **Implemented, not yet confirmed by you** (5 Dec) | Nothing |
| T20 | **The one-week release rule covers every dependency**, not only LiteLLM. Tracing packages, mini-swe-agent, OpenHands CLI, MLflow and the eval runner's packages are locked to releases at least a week older than the date they were added (cutoffs in `pyproject.toml`, the `Dockerfile` and `scripts/mlflow.sh`) | Supply-chain risk, the reason for the LiteLLM rule | **Implemented, not yet confirmed by you** (5 Dec) | Nothing |
| T21 | **One root `Dockerfile` builds every image** (relay front proxy, baseline agents, task images), with `just` shortcuts | Fewer build recipes to keep consistent | **Implemented, not yet confirmed by you** (5 Dec) | Nothing |
| T22 | **Local model: `qwen3.6:latest`** for spec, dev and review. The plan's candidates were Qwen3-Coder-30B, Devstral 24B and a 27B dense Qwen. Only `qwen3.6:latest` passed the tool-call spike (10 of 10; Devstral 7 of 10, Qwen3-Coder 0 of 10), and it is a 36B mixture-of-experts at 23 GB, not the 27B dense at 17 GB the plan described | Sets every local arm | **Decided** (5 Dec), step 1.4 of Plan 1 | Nothing |
| T23 | **Repository conventions added while building:** progress lives in the plans overview, not `AGENTS.md`; the no-references rule covers ticket ids; lines are capped at 99 characters with more ruff rules on; a push is refused when the branch is behind `origin/main` | Keeps agent guidance stable and history clean | **Implemented, not yet confirmed by you** (5 to 6 Dec) | Nothing |
| T24 | **Agents may merge a narrow class of PRs:** changes only under `thoughts/`, no gate marker changed, base branch not `main`, all checks green, no unresolved comments, plain merge commit. Everything else, including `docs/`, `AGENTS.md`, code and protected paths, is merged by you. The rule is in `AGENTS.md`; an agent under a no-merge rule, such as a background job, still does not merge | Keeps your review on everything that defines passing or direction, and saves it on notes | **Decided** (6 Dec) | Nothing |

**Implemented but not confirmed:** T16 to T21 and T23 were taken while building; each can be overturned by editing its row.

**Still open:** T8 (Slack workspace and GitHub account), which needs you to create the accounts. A hosted run also needs you to add a provider key to the relay (T4). Decisions marked *under delegation* were taken by Claude on 5 Dec after you asked it to decide; each can be overturned by editing its row.
