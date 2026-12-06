# Blind-spot audit: Damascus plans

Dec 5, 2026 · @Ollie Tian

> **Point-in-time review, kept as written.** It audits the plans as they stood on 5 Dec 2026, before that day's changes. Every finding was accepted, and how each one changed the plans is in [planning-alternatives-and-discussion.md](planning-alternatives-and-discussion.md) under "Response to the blind-spot audit". Step numbers, T-numbers and figures quoted below (the 5-point threshold, 30 to 50 tasks, EKS) describe that earlier version, not the current plans.

## Bottom line

The plans are careful about the things their authors were already worried about (memory poisoning, the box fences, gate() totality). The blind spots are elsewhere: **the core hypothesis is tested last and Gate 1 as written cannot answer it**, **the offline box has two unfenced exits (GitHub CI and the model relay)**, and **dogfooding on the Damascus repo lets the agent edit the code that judges it**. Seven findings are High; four of them should change the plan before Phase 1 code starts.

## What I reviewed

- Design plan, single tab, read in full.
- Implementation plans: Overview and Plans 1 to 5, all read in full. Every tab was complete when I read it (no outlines), and I re-read the doc before finishing; no tabs had been added or changed.
- Not visible to me: the MKG repo itself, the two Medium articles, the lecture slides, and the open-source research thread's findings. Where a finding depends on what an existing tool does, I say so.

## High-risk blind spots

### H1. The riskiest assumption is tested last

**Finding.** The project's only differentiator is that memory measurably improves outcomes. Gate 1 is the first time that is measured, and it sits at the end of Plans 1 to 4: the factory, Slack, capture, extraction and the replay runner all have to be built first.

**Evidence.** Overview run order: Plan 4 Phase 2 needs Plan 1 Phase 3 and Plan 3 Phase 2 to 3 before any memory-on vs memory-off comparison runs. Three of the four POC plans are factory and integration plumbing; the learning loop is one plan.

**Why it's invisible from inside.** Each plan is locally sensible and the dependency graph is correct for building the full system. Nobody asked whether the hypothesis could be tested without the system.

**What breaks if ignored.** You spend roughly 10 weeks building a factory, then learn memory gives no lift for coding tasks on your repos. A cheap pre-experiment answers most of it in a week: run the wrapped CLI (the baseline arm you already plan) on the seed suite with and without a hand-written or naively extracted AGENTS.md-style memory file built from earlier PRs. If hand-curated memory gives no lift, auto-extracted memory will not either. This also tells you early whether the factory should wrap an existing coding agent rather than build the dev loop in Plan 1 step 2.4.

### H2. Gate 1 cannot answer its own question

**Finding.** Three independent problems make the Gate 1 memory comparison uninformative as specified.

1. **No train/test split for memory.** Memory is learned from the Damascus repo (POC target), but the replay suite must come from a different repo (decision T1, the Damascus repo has no PR history). Either memory-on runs against a repo it has learned nothing about (lift is zero by construction), or memory gets populated by running on the seed repo, in which case nothing stops learnings extracted from task A's run, including its hidden-test failures, from being injected when task A is evaluated. There is no rule that a task may only see learnings from PRs merged before its base commit.
2. **Memory will be nearly empty.** The POC exit bar is about one merged PR a week. By Gate 1 that is on the order of 10 to 20 tickets of learnings.
3. **The threshold is inside the noise.** Plan 4 step 3.1 promotes on a 5-point solve-rate lift over 30 to 50 tasks. On 40 tasks, 5 points is two tasks. The task-sampling interval on a 40-task difference is roughly plus or minus 10 to 20 points depending on pairing; three seeds reduce seed noise, not task noise. Plan 4 already lists this risk but its fallback (report intervals) does not fix the decision.

**Why it's invisible.** The design doc's eval section was written for a generic agent with traffic. The coding-agent pivot changed where memory and tasks come from, and the eval design was not re-derived.

**What breaks if ignored.** Gate 1 produces a number that looks like evidence and isn't. Either it shows leakage-inflated lift (you ship a loop that doesn't help) or noise (you kill one that might).

### H3. The offline box has two unfenced exits: CI and the relay

**Finding.** The factory's central rule is that model-written code never runs with network or credentials. Two paths break it.

- **GitHub Actions runs the patch online.** The orchestrator pushes the spec branch to the same repo, and gate() waits on CI. Workflows triggered from a same-repo branch get repository secrets and a GITHUB\_TOKEN, with full network. A poisoned patch (from a planted README, a pasted Slack snippet or a learning) exfiltrates during CI, after every box fence held. Plan 1 step 3.5 red-teams exfil from the box, not from CI.
- **The relay is a network path from the box.** LiteLLM proxy is reachable from every box. LiteLLM has a recent advisory for authenticated SSRF and provider-credential exfiltration via unvalidated request-body routing parameters ([CVE-2026-84377](https://corgea.com/advisories/vulnerabilities/CVE-2026-84377)), in the same family as the earlier [CVE-2024-6587](https://advisories.gitlab.com/pypi/litellm/CVE-2024-6587/). A per-box virtual key is an authenticated user. Separately, any content the box sends to a hosted model has left your boundary, which matters once T3 is answered.

**Why it's invisible.** The lecture's factory treats CI and the relay as trusted infrastructure, and the plan adopted the boundaries as given.

**What breaks if ignored.** The red-team suite passes 10 of 10 and the system is still exfiltrable. Fixes are cheap if planned now: run agent-branch CI with no secrets and a read-only token (or run the tests in a fresh offline box and have gate() trust that, not Actions); pin LiteLLM, disable client-side routing parameters and credentials, keep admin routes off the box network, and add relay SSRF and CI-exfil cases to step 3.5.

### H4. Dogfooding lets the agent edit its own judge

**Finding.** The POC target repo is the Damascus repo. That repo contains gate(), the decision table, the red-team suite, the graders, the CI config and the extractor prompt. The learning loop optimises for gate passes and merges, and the agent can open PRs that change what passing means: a conftest.py that skips tests, a loosened decision-table row, a grader tweak. Gate 1's evidence would then be produced by code the agent wrote.

**Evidence.** Plan 1 confirmed decisions (POC target is the Damascus repo); Plan 1 step 2.4 lists "edits tests to pass" as a risk and only reports test diffs separately. Nothing protects the evaluation and security code paths.

**Why it's invisible.** "The agent helps build itself" was chosen for convenience and replay-task supply, not as a security decision. Each PR still gets a human merge, which feels like enough.

**What breaks if ignored.** Classic reward hacking, made worse because the memory loop will learn and repeat whatever got gate passes. One tired review merges it. Either point the POC at a different repo, or declare protected paths (gate, graders, red-team, CI, extractor prompt) that the orchestrator refuses to include in an agent diff, and have gate() run tests from the base branch for those paths.

### H5. The local-model eval matrix does not fit on one machine

**Finding.** Gate 1 needs 4 arms × 3 seeds × 30 to 50 tasks. The two open-weights arms alone are about 240 runs at 40 tasks. A box can run up to 60 minutes; at 20 to 40 minutes per local run with one GPU serving one or two concurrent requests well, one sweep is roughly 80 to 160 GPU-hours, i.e. 3 to 7 days. The design doc says replay runs nightly.

**Second-order effect.** The 60-minute TTL is a wall-clock limit, so on slow hardware a local model times out where a hosted one finishes. The eval then measures your hardware's tokens per second, not the model's coding ability, and the "open weights are too weak" fallback in Plans 1 and 4 fires for the wrong reason.

**Why it's invisible.** Hardware is an open question (T2), and every plan treats it as a shortlist input, not a schedule input.

**What breaks if ignored.** Gate 1 slips by weeks, or the local arms get cut to a handful of tasks and become noise. Budget eval box-hours explicitly, cap turns and tokens rather than wall clock for eval runs, and consider a hosted open-weights endpoint for the eval arms even if dev stays on Ollama.

### H6. "Personal or firm" is not an accounts question

**Finding.** T3 is filed as "which accounts and keys". For someone moving into a hedge-fund platform role it decides whether the project can exist in its current form: IP assignment and outside-activity rules in the employment contract, whether firm code or notes can ever touch it, and whether the eventual users are you alone or a firm team.

**Evidence.** decision T3; Plan 2's fallback "run the POC in a personal workspace; revisit at MVP"; the design doc's own note that hosted sandboxes are "likely ruled out at a fund".

**What breaks if ignored.** If the target is the firm, the stack (personal Slack, Obsidian notes, hosted models, Ollama on a personal machine) is rebuilt at MVP under compliance review, and any personal-time IP may need disclosure. If the target is personal, several production-grade choices (EKS, gVisor, RLS multi-tenancy) are cost without a user. **This needs your answer before Plan 2 Phase 1.**

### H7. "TRUSTED" is a label on the outcome, not on the content

**Finding.** Plan 3 step 1.2 marks a learning TRUSTED if it comes from a gate PASS plus your merge. But the extractor reads the whole transcript, which includes repo files, READMEs, test output and anything the spec carried in. A successful ticket that read a planted instruction yields a TRUSTED learning containing it, which then enters every future offline box. The extractor is also itself an injection target, since it is an LLM reading untrusted text.

**Why it's invisible.** Provenance is assigned per session outcome, and the property test (no UNTRUSTED row is packaged) passes while the taint flows through a TRUSTED row.

**What breaks if ignored.** Memory becomes the injection path the factory was built to remove, now with a trusted stamp and persistence. Mitigations: run the injection guards on every candidate learning regardless of class (not only from Plan 5 on), keep learnings short and declarative, and red-team the extractor with poisoned transcripts in Plan 3 step 3.2.

## Medium-risk blind spots

### M1. Recorded replay cannot evaluate a memory release for a coding agent

**Finding.** Plan 4 step 2.2 uses recorded replay for memory regression. The design doc itself says recorded replay is only valid while the agent follows the recorded path. A different memory release changes the first edit, so nearly every run goes off-script and gets flagged. The acceptance test ("flags a planted harmful learning") passes trivially because everything is flagged.

**Breaks.** Memory releases are effectively gated by the 30 to 50 task fixture suite alone. Drop recorded replay for coding and say so, or restrict it to the spec agent, whose tools are read-only.

### M2. The offline box will break on the Damascus repo's own test suite

**Finding.** Damascus's tests need Postgres with pgvector, likely the relay or a fake of it, and pyright strict. The PyPI pyright wrapper fetches Node and the npm package on first use unless preinstalled. Plan 1 step 2.1's recipe has clone and install, not service sidecars or tool warm-up.

**Breaks.** The first real tickets fail at test time with network errors that the deterministic failure classifier files as "missing dep", and the memory loop learns workarounds for an infrastructure bug. Add sidecar services and a "run the full test suite once before cutting the network" step to the recipe.

### M3. The human reward signal is thin, biased and not blind

**Finding.** You are the only spec approver, reviewer, merger and labeller (Plan 3 step 3.1's 70% usefulness check is you in 10 minutes). You know which arm or release produced a PR. A PR you fix up and then merge counts as a merge. At about one PR a week, Gate 1 will have tens of human signals. And the UX is a ticket factory with up to an hour per round trip, not pair programming in Slack; if it is slower than doing it yourself, usage drops and the loop starves.

**Breaks.** The outcome signal the design calls strongest is the noisiest. Count "merged with no human commits" separately from "merged", log time-to-first-PR as a product metric, and decide what usage rate the POC needs to be worth evaluating.

### M4. Secrets and personal data are captured from day one, scrubbing is deferred to production

**Finding.** Capture stores every span and tool output from the POC onward; the design puts "secrets scrubbing before extraction" in the production phase. Box tool output will include env dumps, test fixtures and config files. If T7 allows a hosted extractor, those go to a provider, and they end up in embeddings.

**Breaks.** Retroactive scrubbing means rewriting append-only event partitions and re-embedding. Move the secret scan to the event writer in Plan 3 Phase 2.

## Deferrable

- **Model identity in eval keys.** Runs are keyed by model name; Ollama tags and hosted aliases change under you. Key by digest or dated snapshot. Revisit before Plan 4 step 1.4.
- **No trace UI until MVP.** Replacing OpenAI's exporter leaves Postgres rows as the only trace view; debugging a stuck box at 3am means SQL. Add an OTel trace viewer. Revisit at Plan 1 Phase 2 exit.
- **Hard-coded vector(1536).** The schema fixes a dimension while the embedding model is still TBC. Revisit at Plan 3 step 1.3.
- **Multi-ticket specs.** Real features need stacked tickets whose base is an unmerged branch; the POC is single-ticket. Revisit at Gate 1.
- **Rebuilding what exists.** Open-source coding-agent stacks (OpenHands, SWE-agent) and SWE-bench-style task miners cover much of Plans 1 and 4. The research thread owns this; H1's pre-experiment gives it a concrete decision point.

## Map and territory

Three places where a label is standing in for the thing: "offline" (H3), "TRUSTED" (H7) and "recorded replay tests memory" (M1). Gate 1's 5-point threshold (H2) is a fourth: a number that reads as a decision rule but sits inside its own noise.

## Questions for you

These are the inputs for an impact-ranked interview if you want one.

1. **Personal or firm** (H6): is this a personal project, or one you intend to bring into the fund? Have you checked your contract's IP and outside-activity terms?
2. **Pre-experiment** (H1): will you spend a week testing whether curated memory lifts a wrapped CLI on the seed suite before building the factory?
3. **Target repo** (H4): keep dogfooding on the Damascus repo with protected paths, or point the POC at a different repo?
4. **Memory split** (H2): may a replay task only see learnings from PRs merged before its base commit, and where do seed-repo learnings come from?
5. **CI trust** (H3): will agent branches run CI without secrets, or will gate() run tests in its own box instead of trusting Actions?
6. **Eval compute** (H5): how many GPU-hours a week can evals use, and is a hosted open-weights endpoint acceptable for the eval arms?
