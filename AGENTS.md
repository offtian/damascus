# AGENTS.md

This file provides guidance to coding agents working in this repository.

## Project

Damascus is a self-improving agent harness: a software factory that turns a Slack request into a reviewed pull request, with a learning loop on top. Where the work stands is kept in `thoughts/plans/00-overview.md`, not here.

Plan steps carry gates. Do not write code for a step marked `[NEEDS APPROVAL]` until its question has been answered, by the user or under delegation (see Deciding a gate); `[APPROVED]` and `[AUTONOMOUS]` steps can proceed.

## Commands

```sh
just                                 # list the shortcuts: check, test, fix, build, up, mlflow
uv sync                              # Python 3.13, deps from uv.lock
git config core.hooksPath .githooks  # once per clone; pre-commit runs ruff format --check and ruff check, pre-push refuses a branch behind origin/main (fix: git fetch origin && git rebase origin/main)
uv run ruff check .
uv run ruff format --check .         # docs/ and thoughts/ are excluded on purpose
uv run pyright                       # strict mode, covers src/ and tests/
uv run pytest
uv run pytest tests/test_x.py::test_name   # single test
scripts/mlflow.sh                          # local trace viewer on http://127.0.0.1:5001
scripts/relay.sh up                        # the relay boxes call models through; secrets in ~/.config/damascus/relay.env
spikes/box.sh <image> <command>            # needs the relay; any box run loads its spans while mlflow.sh is up
just trace qwen3.6:latest 1                # shortcut for a traced spike run
scripts/eval.sh [--memory] --config evals/sample-40.yaml  # eval set through Harbor; needs the relay
scripts/harbor.sh view data/jobs           # Harbor's viewer for those runs
```

`tests/test_orchestrator.py` starts a local Temporal dev server, using the `temporal` CLI if it is on the PATH (`brew install temporal`) and downloading one otherwise. pytest imports from `src` through `pythonpath` in `pyproject.toml`. If `import damascus` fails outside pytest, macOS has marked the editable install's `.pth` file hidden, which Python 3.13 skips; `chflags -R nohidden .venv` clears it. A checkout inside an iCloud-synced folder is the suspected cause, and `UV_PROJECT_ENVIRONMENT` can place the virtualenv elsewhere.

If the shell has another project's virtualenv active, uv warns that `VIRTUAL_ENV` does not match; `unset VIRTUAL_ENV` first.

## Where things live

- `docs/` holds only the two authoritative documents. `docs/prd.md` says what is being built and the success criteria. `docs/decisions.md` holds the critical decisions and the decision log (T1 to T13, cited by number across the plans). These win over anything in `thoughts/`.
- `thoughts/plans/` holds the step-by-step implementation plans: `00-overview.md` (status, run order, where each component runs) and `01` to `05`, one per workstream.
- `thoughts/design-plan.md` holds the reasoning and the sketches the plans call "the design doc": the learning loop, the Postgres data model, the `EventSink` and `Recall` protocols, and the Agents SDK wiring.
- `thoughts/research/` holds point-in-time reports kept as written (blind-spot audit, open-source landscape, spike results) and `planning-alternatives-and-discussion.md`, which holds options weighed, estimates and the context behind open questions. None of it is a requirement; parts describe a dropped EKS/production direction.

When a decision changes, update `docs/decisions.md` and every plan that cites it, rather than adding a "what changed" note. Keep `docs/` to those two files; new plans, notes and research go in `thoughts/`.

## Architecture (planned)

Everything runs on one Mac (M3 Max, 64 GB) with no hosting cost; the only spend is hosted-model tokens.

- **Orchestrator**: plain Python on Temporal, one workflow per ticket, running natively outside Docker. It is the only GitHub writer (through a GitHub App), runs the Slack bot in Socket Mode, mints per-box model keys and holds `gate()`.
- **Boxes**: short-lived hardened Docker containers (dev, reviewer, gate), started through a `BoxBackend` interface. Setup (clone, install, run the tests once) happens at image build; the box then runs on an internal Docker network whose only other member is the relay. Boxes live at most 60 minutes and hold no GitHub credential.
- **Relay**: hardened LiteLLM, the only path from a box to any model (Ollama on the Mac, or a hosted model).
- **Agent loop**: OpenAI Agents SDK on the Responses path inside each box, so local open-weights and hosted models share one code path.
- **`gate()`**: a deterministic, total mapping from verdict enums and the results of tests it runs itself in a fresh offline box to PASS / SEND_BACK / ABORT. It never reads worker prose, and GitHub Actions status is informational only.
- **Memory loop**: capture via a custom `TracingProcessor` into an append-only Postgres event log (secret scan at the writer), extract candidate learnings at ticket end, guard and gate them, group them into versioned memory releases, and package only TRUSTED and HUMAN learnings into the next `WorkPackage`.
- **Evals**: tasks mined from `openai/openai-agents-python`, run through Harbor against baseline agents; a memory release is promoted only by the paired rule in Plan 4 step 3.1.

## Rules that constrain code here

- **Protected paths**: `gate()`, the decision table, graders, the red-team suite, CI workflows, the root conftest and extractor prompts. These define what "passing" means. Agent-authored diffs must not touch them; changes need the user's explicit say-so.
- **Typing**: pyright strict, frozen Pydantic models at every boundary, verdicts as closed enums matched exhaustively, Hypothesis property tests on the orchestrator and `gate()`.
- **Trust boundaries are requirements**, not conventions: no GitHub token or provider key inside a box, no network from a box except the relay, no string input reaching `gate()`.
- **No plan or ticket references in code**: docstrings, comments, error messages, test names, commit messages and PR text describe what the code does and why. They never cite a plan, phase or step number ("Plan 1 step 1.1", "Phase 2") or a ticket id; those belong in `docs/`, `thoughts/` and the tracker. Branch names may carry them, as may Git's own merge subjects that repeat a branch name. `Ticket` as a type in the domain model is fine.
- **Dependencies**: add each one when its step starts. Pin LiteLLM by image digest, and adopt any dependency release only after it is a week old (two malicious LiteLLM releases in 2026); do not use the Temporal integration for the Agents SDK.
- **MKG**: the neo4j-labs meta-knowledge-graph repo has no licence. Reimplement from its published design; copy no code.
- **Personal project**: no firm code or notes in the repo.

## Pull requests

Open a pull request as ready for review once its work is done and `ruff`, `pyright` and `pytest` pass, and run `gh pr ready` on a draft of yours that reaches that point. Keep a PR as a draft only while work or a known failure remains, and say in its description what is left.

## Working cycle

Agents run the whole cycle without waiting for the user: pick the next step, implement it, open the PR, merge it, validate, and pick the next. The user is asked only at the stops listed below.

1. **Pick.** Take the next unbuilt step in `thoughts/plans/00-overview.md` and its plan. Proceed on `[APPROVED]` and `[AUTONOMOUS]` steps. Resolve a `[NEEDS APPROVAL]` question or a `[TBC]` item that blocks the next step as described in Deciding a gate, then proceed. `[TBC]` information is never assumed.
2. **Implement** on a branch in a worktree, test-first, with the checks from Commands passing locally.
3. **Open the PR** against `main`, ready for review once the checks pass. Update the plan and `00-overview.md` in the same PR, so what the code does and what the plans say never differ.
4. **Review.** The author never verifies its own work. Run the `adversary` subagent, which is a different model from the author, on the diff and the step's intent, without the author's conclusions. It tries to break the change, and a finding counts only if a command and its output prove it; style, naming and risks that need a future change are dropped. Fix every proven finding and run it again until it reports none, then push. Green CI alone never authorizes a merge.
5. **Merge** under the conditions below. A hook (`.claude/settings.json`) refuses a merge that breaks them.
6. **Validate.** After the merge, update the worktree to `main` and run `uv run ruff check .`, `uv run ruff format --check .`, `uv run pyright` and `uv run pytest`, plus whatever the step itself says to run (a box run, an eval). If main is broken, revert the merge through a new PR at once, and merge the revert under the same conditions, before any further work.
7. **Report and continue.** Say what merged, what was validated and what is next, then start the next step.

Models by role: the author is whichever model is running the session, the `adversary` is a different one (Opus), and Fable 5.2 runs only as `gate-decider`, so the most capable model is spent on decisions, not routine edits.

Unattended runs use `/cycle` under `/loop 1h`. Each tick looks at what the last one left (open PRs, branches, the overview) and judges progress by side effects: a push, a merged PR, a changed plan row. A run that shows none for two ticks is stuck, so the next tick reports it and starts the step again from the plan rather than resuming a stalled branch. A tick that changed nothing says nothing.

Stop and ask the user, with the one question that unblocks the work, when:

- every remaining step is blocked on something only the user can supply (an account, a key, an installation) or on a decision the delegation below does not cover;
- a change would touch a protected path, `AGENTS.md` or `CLAUDE.md`, or would change a gate marker or `docs/` in any way other than recording a delegated decision;
- a review finding or a failing check cannot be fixed within the step after two honest attempts;
- an action is outward-facing or hard to undo beyond a branch and a PR on this repository (spending money, messaging people, changing repository or account settings, creating credentials).

## Deciding a gate

The user has delegated every `[NEEDS APPROVAL]` question and every `[TBC]` item to the `gate-decider` subagent, which runs the most capable model available, currently Fable 5.2, to decide in the user's interest. The agent does not decide these itself and does not wait for the user.

1. **Brief `gate-decider`.** Give it the question as written on the step, the options with their costs and what each changes, the facts found in the repo and `docs/prd.md`, and the user's stated aims (a self-improving factory that runs on one Mac with no hosting cost and spends only on hosted tokens). Do not give it the agent's own preferred answer, so it is not anchored. Ask for a recommendation, the reasoning, what would change it, and what it is least sure of.
2. **Take its decision** unless it asks for something the user alone can give (an account, a key, a personal preference nobody can infer) or the decision is outside the delegation below.
3. **Record it** where the question was asked: change the marker to `[APPROVED]` (or fill in the `[TBC]` item) with the answer, the date and "decided under delegation (Fable 5.2)", as T4, T6 and T7 are in `docs/decisions.md`; add or update the T-number there and in every plan that cites it. Put the reasoning and the doubts in `docs/decisions.md`, so the user can overturn it later.

The delegation does not cover: spending beyond a cap already in `docs/decisions.md` (the $50 a month hosted budget), anything that gives a model or box a credential or a route out, relaxing a trust boundary or a protected path, a decision to stop or change course at POC Gate 1 (Plan 4 step 3.3), or an action that is outward-facing or hard to undo. Those wait for the user. The user can overturn any delegated decision at any time, and the next agent follows the overturned decision.

## Merging

An agent may merge a pull request when every condition below holds. If any fails, it leaves the PR for the user and says which.

- The diff touches no protected path, and neither `AGENTS.md` nor `CLAUDE.md`. Those define what passing means and how agents behave, so a change to them is the user's alone, however small.
- The diff changes `docs/` and gate markers only to record a decision taken under Deciding a gate: `[NEEDS APPROVAL]` or `[TBC]` becoming `[APPROVED]` or an answer, with the date and "decided under delegation". It never removes a gate that nobody answered, and never loosens one the user set.
- The step the PR builds is `[APPROVED]` or `[AUTONOMOUS]`, including by delegation.
- Every required check has passed (`gh pr checks` shows none failing or pending), the adversary from step 4 of the cycle reported no proven finding at the head being merged, and the PR has no unresolved review comments.
- The merge is a plain merge commit from `gh pr merge --merge`: no `--admin`, no bypass of branch protection, no force-push, no edit of branch protection or workflow settings to make a check pass.

A runtime that forbids an agent to merge, such as a background job whose own rules say so, takes precedence: that agent opens the PR, reports it ready, and leaves the merge. The next agent without that restriction, or the user, merges it.
