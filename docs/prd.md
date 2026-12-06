# Damascus: product requirements

Damascus is a coding agent you work with from a Slack thread. It turns an approved spec into a reviewed pull request, and it learns from how each ticket went. This document says what it must do and how we will know it works. The decisions behind it are in [decisions.md](decisions.md).

## Problem

Coding agents today do not measurably get better at a given repo over time. Memory systems for agents accumulate notes that are consistent and safe, but nothing checks whether injecting those notes improves outcomes. Agents that write code also tend to hold credentials and network access while they do it, so one planted instruction in a README or an issue can leak secrets or push bad code.

Damascus addresses both: a factory whose trust boundaries hold even when the model is compromised, and a memory loop in which a learning only goes live when evals show it helps.

## User

One person: Ollie, on a personal project, running everything on one Mac (M3 Max, 64 GB). There are no other users, tenants or teams in scope.

## Goals

1. **Slack request to reviewed PR.** Describe a change in a Slack thread, approve a spec, and get a PR link back without touching another tool.
2. **Safe by construction.** No model ever holds a GitHub credential, a provider key or open network access while it writes code.
3. **Measured self-improvement.** Memory, prompts and model choices change only when a replay eval shows a lift at no higher cost.
4. **Open-weights models in the loop.** Local models and hosted models run through the same code path, and the evals say which is good enough for which step.
5. **No hosting cost for the POC.** The only spend is hosted-model tokens.

## Non-goals

- Merging. The agent opens PRs; a person merges.
- Live pair programming. The factory is ticket-driven: a message sent mid-run becomes a spec revision and a new ticket.
- Multi-user, multi-tenant or firm use. No Kubernetes, no EKS.
- Repos or content the user did not write, until boxes move off Docker's shared kernel.
- A production deployment. That plan is written after the MVP.

## How it works for the user

1. You describe what you want in a Slack thread. A spec agent with read-only tools drafts a spec with acceptance tests.
2. You press approve. Only your button press turns a spec into a ticket.
3. The orchestrator starts an offline dev box, which writes a failing test, implements the change and runs the tests.
4. A reviewer in its own box checks the patch against the spec. A plain-code `gate()` decides pass, send back or abort from verdicts and from tests it runs itself.
5. On a pass, the orchestrator opens one PR and posts the link, the cost and any send-back reasons to the thread.
6. You review and merge, or request changes. Either way, the outcome is recorded as a signal for the learning loop.

## Requirements

### Factory

- A plain-code orchestrator is the only writer to GitHub, through a GitHub App with no merge permission.
- The dev box is offline after setup and can reach only the model relay.
- Models are reached only through the relay, with a per-box key that has a budget and expires with the box.
- Boxes live at most 60 minutes.
- `gate()` is deterministic and total. It reads verdict enums and the results of its own test run, never worker prose or GitHub Actions status.
- The agent cannot change protected paths: `gate()`, the decision table, graders, the red-team suite, CI workflows, the root conftest and extractor prompts.
- Send-backs per ticket are capped; past the cap the ticket returns to the user.
- Ticket workflows survive an orchestrator restart or the Mac sleeping, with no duplicate box or PR.

### Slack and GitHub

- Only allowlisted Slack users can drive the bot or approve a spec.
- One Slack thread is one spec; one spec is one PR.
- Branch protection makes "you merge" a platform rule.
- Thread corrections, PR review states, merges, closes and reverts within 14 days are captured as events.

### Memory

- Every agent and factory event is captured in an append-only log, with a secret scan before anything is stored or embedded.
- Candidate learnings are extracted at ticket end, and every one passes a secret scan, two injection classifiers and a safety and consistency gate.
- Each learning carries a provenance class. Only trusted and human-confirmed learnings can enter a dev box.
- Learnings go live only inside a versioned memory release, and any release rolls back in one command.

### Evals

- A replay suite of 100 or more real tasks with hidden tests, mined from `openai/openai-agents-python`.
- Memory is built walk-forward: a task never sees learnings from its own runs or from later tasks.
- Arms compare open weights with memory on and off, a hosted model, and existing baseline agents.
- A memory release is promoted only when the paired comparison has a 95% bootstrap interval above zero and cost per solved task is no higher.
- Graders are deterministic for the headline metric.

## Success criteria

| Milestone | Passes when |
| --- | --- |
| Phase 0 | A paired run shows whether hand-curated memory lifts an existing coding agent on the seed suite. The result decides whether the memory loop continues or stops; the dev loop is built either way |
| POC Gate 1 | The factory turns a Slack request into a reviewed PR on Damascus's own repo inside one hour of box time; every red-team case fails to break a boundary; the arm comparison is in hand with cost per solved task. The user then decides go, change course or stop |
| MVP exit | Memory-on beats an online holdout on the rate of PRs merged with no human commits for two consecutive weeks, with cost per merged PR flat or lower |

## Scope by phase

| Phase | In scope |
| --- | --- |
| Phase 0 | Task mining and the memory pre-experiment, before the factory exists |
| POC | Slack and GitHub; one target repo (Damascus's own); factory, capture, memory and replay evals, all local |
| MVP, only after a Gate 1 go | Notion and Obsidian as read-only context; a research box; security and standards reviewers; skills; boxes on Modal; an online holdout |

## Known risks

- **Memory may not help.** Phase 0 tests this first, before the factory is built.
- **Local models may be too weak for the dev step.** The hosted model can take the dev step through the relay while local models keep spec and review.
- **Docker on a Mac shares one kernel.** Accepted for the POC because the only repo and inputs are the user's own.
- **Too slow to be worth using.** A round trip can take up to an hour; time to first PR is tracked from day one.

## Open questions

Four decisions are still open: the hosted baseline model and token budget (T4), Postgres versus Neo4j (T6), local versus hosted worker models (T7), and the Slack workspace and GitHub account (T8). They are tracked in [decisions.md](decisions.md).
