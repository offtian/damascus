# AGENTS.md

This file provides guidance to coding agents working in this repository.

## Project

Damascus is a self-improving agent harness: a software factory that turns a Slack request into a reviewed pull request, with a learning loop on top. Where the work stands is kept in `thoughts/plans/00-overview.md`, not here.

Plan steps carry gates. Do not write code for a step marked `[NEEDS APPROVAL]` until the user has answered the question on it; `[APPROVED]` and `[AUTONOMOUS]` steps can proceed.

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

## Merging

Merging is the user's by default. An agent may merge a pull request only when every condition below holds; otherwise it leaves the PR for the user.

- Every changed file is under `thoughts/`. Nothing in `docs/`, `src/`, `tests/`, `spikes/`, `scripts/`, `.github/`, `AGENTS.md` or `CLAUDE.md`, and no protected path.
- The diff does not add, remove or change a gate marker (`[APPROVED]`, `[NEEDS APPROVAL]`, `[AUTONOMOUS]`, `[TBC]`) in any plan.
- The base branch is not `main`.
- Every required check has passed (`gh pr checks` shows none failing or pending) and the PR has no unresolved review comments.
- The merge is a plain merge commit from `gh pr merge --merge`: no `--admin`, no bypass of branch protection, no force-push.

An agent that runs under a rule against merging, such as a background job, still does not merge; this section only records what the user allows.
