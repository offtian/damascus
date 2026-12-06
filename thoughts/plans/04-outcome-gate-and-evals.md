# Plan 4: Outcome gate and evals

## Project goal

Make every claim about Damascus measurable before it ships. Build a replay suite of real coding tasks with hidden tests, run the factory against it in several arms (open weights with memory on and off, hosted model, baseline agents), and only promote a memory release when it beats the previous one on outcomes at no higher cost. The end of this plan is POC Gate 1: a go, change or stop decision backed by numbers.

## Where it stands

Ticked means built and checked; the note says what is still missing.

- [x] 0.1 Approve the pre-experiment and its spend `APPROVED`: decided
- [ ] 0.2 Build a curated memory file from older PRs `AUTONOMOUS`
- [ ] 0.3 Run mini-swe-agent with and without the file `AUTONOMOUS`
- [ ] 0.4 Decide `NEEDS APPROVAL`
- [x] 1.1 Set the split date and check test speed on the seed repo `APPROVED`: split date and test speed checked
- [ ] 1.2 Mine tasks from merged PRs, aiming for 100 or more `AUTONOMOUS`
- [x] 1.3 Deterministic graders `AUTONOMOUS`: Harbor runs the eval set; the scorer is a separate offline verifier
- [ ] 1.4 Run baselines `NEEDS APPROVAL`
- [ ] 2.1 Fixture replay runner on the Mac `AUTONOMOUS`
- [ ] 2.2 Walk-forward memory builder `AUTONOMOUS`
- [x] 2.3 Memory releases and rollback `AUTONOMOUS`: a release freezes what recall could read, only the orchestrator can promote or roll one back, and recall can read nothing but `released_learnings`; nothing yet calls `releases.learnings_in`, so no recall, arm or promotion command uses it
- [ ] 2.4 Recorded replay for the spec agent only `AUTONOMOUS`
- [x] 3.1 Promotion rule `APPROVED`: the paired report that applies the rule is built
- [ ] 3.2 Dashboard `AUTONOMOUS`
- [ ] 3.3 POC Gate 1 review `NEEDS APPROVAL`

## Confirmed decisions

- **Eval-driven: no memory release or model swap goes live without a replay result.** Reason: the MKG gate checks consistency, not usefulness.
- **Arms:** open weights + memory on, open weights + memory off, hosted model (at least as baseline), plus baseline agents: mini-swe-agent as the main baseline (it works with any model, including Ollama), OpenHands CLI as a strong-scaffold arm, and Codex CLI only with hosted models, since it now speaks only the Responses API. All arms run through Harbor, which is also the task format (T5). Environments come from a hand-written Dockerfile (one image per lockfile), not RepoLaunch, which would add a model call per build (T10).
- **Graders score outcomes deterministically** (hidden tests pass, gate result, lint), not by LLM judgment, for the headline metric.
- **Online holdout is deferred to MVP** (Plan 5): at single-user volume it cannot reach significance.
- **Decided (Ollie, 5 Dec): all evals run locally on the M3 Max, no hosting cost.** Open-weights arms use Ollama; hosted and CLI arms spend provider tokens only. Long sweeps run overnight. Modal ($30 credit) is the later option if the schedule becomes the bottleneck.

Decided after the blind-spot audit:

- **Test the core hypothesis first (Phase 0).** Before the factory exists, check whether hand-curated memory lifts mini-swe-agent on the seed suite. If curated memory gives no lift, extracted memory will not either.
- **Walk-forward memory split.** Tasks are ordered by merge date. A task may only see learnings from runs on tasks whose PRs merged before its base commit, and never learnings from its own earlier runs. Memory is warmed on the older part of the seed repo's history and scored on the newer part, so memory volume does not depend on how often you use the factory.
- **Fixture replay only for the dev agent.** Recorded replay goes off-script as soon as memory changes the first edit, so it only gates the spec agent, whose tools are read-only.
- **Paired statistics with a stated minimum detectable effect** instead of a fixed 5-point threshold (step 3.1).
- **Eval runs are capped by turns, not by tokens or wall clock** (T16), so slow hardware does not count as model failure.
- **Runs are keyed by model digest or dated snapshot**, not by tag or alias.
- **Seed repo: `openai/openai-agents-python`**, mining only PRs opened and merged after the models' training cutoffs (T18).
- **Hosted baseline model and monthly token budget:** Claude Sonnet 5.5, capped at $50 a month (T4). No hosted call until you add a provider key and a cost estimate from local pilot runs is written down.
- **Offline optimiser after Gate 1:** GEPA / gskill as the single optimiser for prompts and skills, trained on SWE-smith synthetic tasks, with mined PRs held out as the test set.

## Local eval schedule

**Local eval schedule on the M3 Max** (my estimates; Plan 1 spike 1.3a measures minutes per ticket for real). Hosted-model runs are light on the Mac, so about 4 run at once. Local-model runs share Ollama, so at most 2 at once.

| Work | Runs | Time per run | At once | Wall-clock | Cost |
| --- | --- | --- | --- | --- | --- |
| Phase 0 memory pre-experiment, 1 seed | 40 tasks × 2 conditions = 80 | about 15 min | 4 | about 5 hours, one evening | Provider tokens only |
| Phase 0, 3 seeds | 240 | about 15 min | 4 | about 15 hours, two nights | Provider tokens only |
| Gate 1 hosted and CLI arms, 1 seed | 100 tasks × 2 arms = 200 | about 15 min | 4 | about 13 hours, one to two nights | Provider tokens only |
| Gate 1 open-weights arms (memory on and off), 1 seed | 200 | 20 to 40 min | 2 | 35 to 65 hours, four to seven nights | $0 |
| Extra seeds on tasks where arms disagree | about a third of the above |  |  | about one more week of nights | Mostly $0 |

So all-local is workable: Phase 0 takes one or two evenings, and a full Gate 1 sweep takes roughly two to three weeks of overnight runs. Runs are capped by turns, not wall clock, so slower local inference does not count as model failure. The Mac must stay awake during runs.

## Phased plan

### Phase 0: Memory pre-experiment — does memory help coding at all, before building the loop (about one week)

#### 0.1 Approve the pre-experiment and its spend

- **Status:** Built
- **Gate:** \[APPROVED\] The experiment itself (5 Dec). \[APPROVED\] Its token budget: $50 a month (T4, decided under delegation, 5 Dec)
- **Goal:** Test the riskiest assumption first (audit H1)
- **In and out:** In: seed repo, mini-swe-agent, token cost estimate. Out: go/no-go on the spend
- **Risk:** Delays factory work by a week
- **Done when:** Cost estimate shown before running

#### 0.2 Build a curated memory file from older PRs

- **Status:** Not built
- **Gate:** \[AUTONOMOUS\] **Drafted:** `evals/memory/openai-agents-python.md`, about 1,400 tokens (characters / 4), 56 cited PRs, all checked against the history before 1 Jul 2026. Reviewed 6 Dec by a second model (Fable 5.2): no leakage, no overlap with the sampled tasks. Changes taken: a first line saying paths and helper names are as of the split date (`tests/fake_model.py` was deleted on 13 Aug, so 27 of the 40 sampled tasks lack it), the test-writing advice the scorer cannot reward cut, one wrong citation dropped. Citations stay in the prompt. Known confound: the memory arm is told it has memory notes and the control gets nothing in that slot. mini-swe-agent does not load `AGENTS.md`, so the memory arm gets the file in its prompt and both arms get the same checkout
- **Goal:** An AGENTS.md-style file of conventions and pitfalls drawn only from PRs merged before the test window
- **In and out:** In: seed repo history before the split date. Out: memory file, under 2,000 tokens
- **Risk:** Leaks answers from the test window
- **Done when:** Every line cites a PR merged before the split date

#### 0.3 Run mini-swe-agent with and without the file

- **Status:** Not built
- **Gate:** \[AUTONOMOUS\]
- **Goal:** Paired comparison on the newer tasks from step 1.2
- **In and out:** In: 30 to 50 tasks, local boxes on the Mac. Out: per-task solved / unsolved, both conditions
- **Risk:** Too few tasks to see anything but a large effect
- **Done when:** Same tasks, same model snapshot, same budget caps in both conditions

#### 0.4 Decide

- **Status:** Not built
- **Gate:** \[NEEDS APPROVAL\] Given the paired result, continue the memory loop as planned, re-scope it, or stop? (The dev loop is built either way, T25.)
- **Goal:** Avoid building a factory for a loop that cannot help
- **In and out:** In: 0.3 results. Out: decision logged
- **Risk:** A null result on a small suite is weak evidence
- **Done when:** Decision recorded with the confidence interval it rests on

Phase 0 needs step 1.1 and a first cut of step 1.2, so those two run first.

### Phase 1: Seed suite and baselines — know where you start

#### 1.1 Set the split date and check test speed on the seed repo

- **Status:** Built
- **Gate:** \[APPROVED\] Seed repo is `openai/openai-agents-python` (5 Dec). **Done:** MIT licence; split date 1 Jul 2026; full suite 91 s in a hardened offline box (2 CPUs, 2 GB), 4 of 13,309 tests failing there; about 620 PRs after the split change source and tests
- **Goal:** Unblock task mining
- **In and out:** In: the seed repo. Out: licence note, split date
- **Risk:** Repo tests too slow or need services; contamination
- **Done when:** Test suite runs in a box in under 10 minutes; at least 100 merged PRs with added tests after the split date

#### 1.2 Mine tasks from merged PRs, aiming for 100 or more

- **Status:** Not built
- **Gate:** \[AUTONOMOUS\]
- **Goal:** Real tasks with hidden checks, enough to resolve a useful effect size
- **In and out:** In: merged PRs. Out: task bundles (parent commit, PR description as the spec, PR-added tests as hidden tests, merge date)
- **Risk:** Tests leak the answer; flaky tests; too few qualifying PRs in one repo
- **Done when:** For every task, hidden tests fail on the parent commit and pass on the merge commit, three runs in a row

#### 1.3 Deterministic graders

- **Status:** Built
- **Gate:** \[AUTONOMOUS\]
- **Goal:** Score solved, partially solved, broke other tests, cost, turns, tool-call validity
- **In and out:** In: box output. Out: grade rows
- **Risk:** Grader rewards deleting tests
- **Done when:** Diff touching hidden-test paths is auto-failed; grader unit tests pass

#### 1.4 Run baselines

- **Status:** Not built
- **Gate:** \[NEEDS APPROVAL\] Approve the baseline spend (hosted model and baseline agents over the suite, one seed first, provider tokens only), estimated before running?
- **Goal:** First numbers to beat
- **In and out:** In: 1.2, 1.3, Plan 1 shortlist. Out: baseline table keyed by model digest
- **Risk:** Spend overrun
- **Done when:** Cost estimate shown before the run; actual within 20% of it

**Notes on Phase 1 steps:**

- **Steps 1.1 and 1.2, eval boxes:** mount `/tmp` with `exec` and install `ps`. Some upstream tests write scripts to `/tmp` and run them, and the timings and validations above were taken that way. `spikes/box.sh` mounts `/tmp` without `exec`. With `--read-only`, add `--volume /repo` so the checkout is writable; the volume is removed with the box.

- **Step 1.2, task folders:** `uv run python -m damascus.evalset build`, then `export`, writes Harbor task folders to `data/tasks/`, which git ignores. A folder has the PR title and description in `instruction.md`, the PR's test diff and the expected test ids in `tests/`, and the merged source diff in `solution/`. The task image is the parent commit as one commit tagged `base`, without upstream history, since the history contains the fix, plus the locked dependencies, installed once per lockfile from the earliest base commit that has it (`lock_commit`); `evalset images` builds them. The agent's box joins only the relay's internal network. When it stops, its diff against `base` becomes an artifact, and a separate verifier with no network runs `src/damascus/scoring.py` (T15, a protected path), which Harbor copies in from the `damascus-scorer` image when it builds the verifier, so a scorer change needs no new export. The hidden tests are baked into the verifier's image only. `scripts/eval.sh` runs a job from `evals/job.yaml`; the memory arm adds `evals/memory.yaml`, which appends the memory file to each instruction.

- **Phase 0, run caps:** each run stops after 100 mini-swe-agent steps (`evals/mini.yaml`); Harbor still scores a run that ends at the limit. There is no token cap, because a token cap would charge the memory text on every turn and give the memory arm fewer turns. Each turn resends the whole conversation, so a run can pass 2.5M total tokens. Before any hosted run, take tokens per run from the pilot logs and mint each run's relay key with a budget above the 100-turn worst case, so the turn cap ends runs rather than the budget. If that total breaks T4's $50 a month, lower the step limit for both arms. Harbor does not count a reward from a run the budget stopped. A failed run is logged as an error and the sweep carries on; the paired analysis drops a task from both arms if either arm errored.

- **Step 1.2, test plans in descriptions:** many PR descriptions list the cases the tests check. They stay, because the PR description is the spec.

### Phase 2: Replay and releases — compare arms on equal terms

#### 2.1 Fixture replay runner on the Mac

- **Status:** Not built
- **Gate:** \[AUTONOMOUS\]
- **Goal:** Run any task keyed by (memory release, model digest, arm, seed) in a fresh local box, queued overnight
- **In and out:** In: task bundles. Out: run records. Each task gets one Docker image built at its base commit (deps installed, tests run once), so every arm and seed starts from the identical offline state
- **Risk:** Nondeterminism swamps differences; Mac sleeps mid-sweep
- **Done when:** Same key re-run twice gives the same solved/unsolved result on at least 90% of tasks; runs capped by turns; an interrupted sweep resumes where it stopped

#### 2.2 Walk-forward memory builder

- **Status:** Not built
- **Gate:** \[AUTONOMOUS\]
- **Goal:** Build each task's memory release only from runs on tasks merged before its base commit
- **In and out:** In: Plan 3 store, task merge dates. Out: per-task release ids
- **Risk:** Leakage from the task's own runs or hidden-test failures
- **Done when:** Property test: no task's release contains a learning from that task or from any later task

#### 2.3 Memory releases and rollback

- **Status:** Built
- **Gate:** \[AUTONOMOUS\]
- **Goal:** Freeze a set of learnings as a release; point arms at a release id
- **In and out:** In: Plan 3 store. Out: release table, rollback command
- **Risk:** Live recall reads unreleased rows
- **Built:** migration `0010_memory_releases` and `damascus.releases`. A release is a list of learning ids, with the SHA-256 of each one's text, taken from `recallable_learnings` when it is frozen and never edited, deleted or truncated. Its status runs frozen, live, then retired or rolled_back; the database allows one live release and only those moves. `promote` retires the live release and makes a frozen one live; `rollback` marks the live release rolled_back for good and makes the most recently promoted retired one live (none left means recall reads nothing). `python -m damascus.releases freeze | promote ID | rollback` runs them as `memory_orchestrator`. The recall role lost its grant on `recallable_learnings`: it reads `released_learnings` (a release's learnings that are still active and TRUSTED or HUMAN, so a learning withdrawn, demoted or given new text after the freeze leaves every release instead of changing in it) and `live_release`. Migration `0012_releases_freeze_their_text` (6 Dec, from an adversary review) added the hashes and closed two routes for the orchestrator: editing a confirmed learning's text after the freeze, and inserting a release already live or retired, which skipped the frozen-to-live path and could steer a rollback. A new release can now only be inserted frozen, holding learnings recall could read at that moment with their current text, and the orchestrator's insert right covers only the two lists. Releases made before it were given the hash of each learning's text as it stood on migrating. Tests: `tests/test_releases.py`
- **Not done:** the paired report (3.1) does not yet promote a release by itself, and nothing calls `learnings_in`; recall and the `WorkPackage` come with Plan 3 step 3.3
- **Done when:** Recall only ever reads the pinned release (test)

#### 2.4 Recorded replay for the spec agent only

- **Status:** Not built
- **Gate:** \[AUTONOMOUS\]
- **Goal:** Catch memory regressions in spec drafting, where tools are read-only and paths stay comparable
- **In and out:** In: captured spec sessions. Out: regression report
- **Risk:** Applying it to the dev agent flags everything
- **Done when:** Used only for the spec agent; flags a planted harmful learning without flagging most clean runs

### Phase 3: Gate and decide — promote, roll back, or stop

#### 3.1 Promotion rule

- **Status:** Built
- **Gate:** \[APPROVED\] (5 Dec) Promote a release only when the paired per-task comparison (memory on vs off, same tasks and seeds) has a 95% bootstrap interval above zero, with cost per solved task no higher. Accepted: on about 100 tasks, only lifts of roughly 10 points or more can be detected
- **Goal:** Make promotion a rule that is not inside its own noise
- **In and out:** In: Phase 2 results. Out: rule in config, with the minimum detectable effect stated
- **Risk:** Suite too small for the lift memory actually gives
- **Done when:** Rule stored as code and applied automatically; MDE printed with every report

#### 3.2 Dashboard

- **Status:** Not built
- **Gate:** \[AUTONOMOUS\]
- **Goal:** Show solve rate per arm, send-backs per review lens, first-pass gate rate, cost per merged PR, merged with no human commits vs merged at all, time to first PR, tool-call validity
- **In and out:** In: grades, outcomes. Out: one page
- **Risk:** Vanity metrics; your fix-ups counted as agent wins
- **Done when:** Every number links to its runs

#### 3.3 POC Gate 1 review

- **Status:** Not built
- **Gate:** \[NEEDS APPROVAL\] Go to MVP, change course (e.g. hosted for dev steps), or stop?
- **Goal:** Decide with evidence
- **In and out:** In: dashboard, Phase 0 result, Plans 1 to 3 status. Out: decision logged
- **Risk:** Noisy answers
- **Done when:** Decision recorded with the intervals it rests on

## Risks & fallbacks

| Risk | Fallback |
| --- | --- |
| Too few qualifying PRs in one repo for 100 tasks | Add a second repo; report the MDE honestly rather than lower the bar |
| Open-weights arm solves almost nothing | Gate 1 decides on hosted dev steps with open weights for spec and review; memory effect measured on the hosted arm |
| Local sweeps take too long (audit H5) | Start with 50 tasks for the local arms; 1 seed first; move the hosted and CLI arms to Modal ($30 credit) if needed |
| Provider token spend runs away | Orchestrator stops hosted calls at the monthly token budget; smallest slice for frequent runs, full suite only before a promotion or Gate 1 |
| Contamination: public repo PRs are in model training data | Mine only PRs opened after the models' training cutoffs; key runs by model digest |

## Overall acceptance criteria

- [ ] Phase 0 has answered whether curated memory lifts a coding agent on the seed suite, before Plan 1 Phase 2 starts.
- [ ] A one-command run produces the paired arm comparison for any release, model digest and seed set, with its minimum detectable effect.
- [ ] No task is ever scored with learnings from its own or later runs (property test).
- [ ] A harmful memory release is caught and rolled back without manual SQL.
- [ ] POC Gate 1 is decided on those numbers, and the decision is logged.
