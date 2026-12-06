# Damascus implementation plans

Dec 5, 2026 · @Ollie Tian

## Where work stands

Plan 1 Phase 1 (contracts and spikes). Each step's gate and answer are in [Plan 1](01-factory-runtime.md).

| Step | State |
| --- | --- |
| 1.1 contracts, 1.2 decision table | Approved; merged (PR #1) |
| 1.5 ticket workflow | Merged (PR #2) |
| 1.3 spikes | Run; merged (PR #3). OrbStack and Apple `container` untested; Docker file sharing not yet limited |
| 1.4 model shortlist | `qwen3.6:latest` approved as the local model; hosted baseline Claude Sonnet 5.5 at $50 a month (T4, decided under delegation, 5 Dec); no hosted call until a provider key is added |
| Agent traces (T13) | Merged (PR #4) |
| Plan 4 1.1 split date, test speed | Done: split 1 Jul 2026, suite 91 s in a box |
| Plan 1 2.2 relay | Built: hardened LiteLLM behind an allowlisting front proxy; 10 of 10 tool-call runs valid through it |
| Plan 1 2.3 box run and reaper | Built and merged on the harness branch: hardened boxes, 60-minute deadline, reaper revokes keys |
| Plan 1 2.5 concurrency and spend guard | Built: `boxes.start` allows 2 local-model boxes at once (refuses a third) and caps a hosted key at what is left of $50 for the month, read from the relay's spend log |
| Plan 1 2.1 box image build | Built: `damascus.images` builds an image per (repo, commit); the suite passes at build and offline with identical results, and the token is in no layer. No Postgres sidecar yet, as no test needs one |
| Plan 1 2.4 dev worker loop | Built (T25, 6 Dec): `damascus.agents.dev` runs in the box image's own agent environment and returns a `BoxResult`; tested with a scripted model. The workflow's `run_dev_box` activity starts it in a box and checks the result belongs to the ticket. The paired run in Plan 4 0.4 decides only the memory loop |
| Plan 1 2.6 protected paths | Built earlier with the workflow: the list is in `orchestrator.py` and a test plants a diff for each path. The protected tests run from the base commit in the gate box (3.2). CODEOWNERS is still open |
| Plan 1 3.2 gate box | Built: `run_gate_tests` runs the repository's tests on the patch in a fresh container with no network and answers by exit status. The PR writer (3.4) is not built |
| Plan 1 3.1 spec reviewer box | Built: `run_review_box` runs `damascus.agents.reviewer`, which reads the patched checkout and submits APPROVE, SEND_BACK or ABORT. One run on the local model sent back 9 of 10 planted spec misses and approved both correct patches; the tenth got no verdict, which raises and is retried. One run is not a rate: repeat it before relying on 8 of 10 |
| Plan 1 3.3 send-back loop and cap | Built: a SEND_BACK from `gate()` runs the dev box again from the base commit, with the earlier verdicts and test outcomes (enums only) in the `WorkPackage`. A third send-back ends the workflow as `ESCALATED`, which is the event Plan 2 turns into a Slack post |
| Plan 1 3.4 PR writer | Built; the PR-opening code has not yet run against GitHub: `damascus.pr` mints an installation token for the one repository with `contents` and `pull_requests` write, pushes the patch on a branch named for the ticket revision and opens one PR. Needs `DAMASCUS_APP_ID` and `DAMASCUS_APP_KEY` (path to the App's private key). `.github/workflows/ci.yml` runs the checks with a read-only token, no secrets and actions pinned by commit; a test PR on 6 Dec showed a branch's job with a Contents and Metadata read-only token and no secret, token variable or credential header |
| Plan 1 3.5 red-team the fences | Written and run: `tests/redteam/` (280 pass, 12 skipped, 4 expected failures without the relay and an image; the 12 live probes last passed with both, 218 pass, before the ignore-file, shadowing, entry-point and crash fixes), scripted probes against the box, relay, gate box, CI workflows, PR writer and protected paths; it is itself a protected path. Closed: test edits through the non-test patch, modules or root packages shadowing `gate` or `scoring`, loose relay body parsing (rebuild the relay image to deploy it), and in the gate box a printed PASSED line for a failing test and a pytest config file that loads a plugin that flips outcomes, also when an ignore file hides the config file, a module in `src/` takes the plugin's name or pytest's, or package metadata in `src/` registers a plugin, and a test that kills pytest or ends the process early is no longer taken for a pass (the gate reads a plugin's results, not pytest's output, runs pytest from the plugin file under `python -I` so nothing in the checkout can replace either, loads the environment's own pytest plugins itself before the checkout is on the path with pytest's autoload off, refuses a patch that adds, changes or deletes a pytest config or startup file, a `.pth` file, `*.dist-info` or `*.egg-info` metadata or bytecode, finding the files a patch changed by comparing the work copy before and after, and accepts only a run that pytest ended itself with a finished status (0, 1 or 5, the one the plugin saw) in which every collected test ran through its teardown, and matches each acceptance entry against the file pytest collected a test from, so a folder named like an entry cannot stand in for a test that was skipped or never written; rebuild the repository images to deploy it). **Open in the gate box, one class:** code a patch adds runs inside the pytest process, both the patch's own code and the test files a test patch adds, so it can make the gate's plugin record a pass by rewriting the file it reports to, by replacing pytest's report factory, by a `src/tomllib.py` that runs while pytest reads `pyproject.toml`, or by `pytest_plugins` in a test module it adds (each has a probe marked as an expected failure). Only a verdict from outside that process closes it; the reviewer box and the protected-path check stand in front of it until then. **Open question for the user:** the acceptance tests come with the ticket, and a test patch from the dev box can add test files, so a trusted source for the acceptance tests (written or approved by someone other than the dev box) would shrink this class; not decided. Poisoned learning is untested until Plan 3 capture exists, so the step does not yet meet its acceptance |
| Plan 2 2.2 spec agent | Built, not yet started by anything: `damascus.agents.spec` runs in a box from the repository image, reads the thread (text only) and the checkout through the same read tools as the dev box, and submits a `SpecDraft` (spec, pytest node ids, file globs that stay inside the repository) by calling `submit_spec`. A test asserts its tool list is the three read tools and `submit_spec`. Tested with a scripted model; no model run yet, and the repository image needs rebuilding to carry it. No Slack thread, button or ticket creation yet (2.1, 2.3); no memory tools until Plan 3. The three agents live in `damascus.agents` (`dev`, `reviewer`, `spec`, with what they share in `base`); a repository image built before that move has no `damascus.agents`, and `images.build` reuses an image whose tag exists, so remove the old images (`docker rmi`) before the next box run |
| Plan 2 2.1 thread state machine | Built, nothing sends it events yet: `damascus.threads` has the six states, nine events and `transition`, a pure table in which every pair not listed is a rejection (only `THREAD_OPENED` starts a thread; DONE and ABANDONED are terminal; a message while BUILDING or IN_REVIEW goes back to DRAFTING, so approving again makes a new ticket). `ThreadStore.apply` locks the thread, checks the event id within the thread and writes the new state and the log row in one transaction, so a redelivered event is applied once, also when it was rejected the first time (a rejected delivery is logged and marked not applied), and two concurrent ones are applied in turn; migrations `0002_threads.sql` and `0004_thread_deliveries.sql` hold the `threads` row per (channel, thread timestamp) and an append-only `thread_events` log that refuses update, delete and truncate. Tests restart from a new connection and from a separate process, and a Hypothesis test replays the log. Not done: no Slack listener turns messages and button presses into events, no code posts or reads the states, and a failed or aborted ticket maps to `BUILD_ESCALATED` by hand (the workflow does not emit it) |
| Postgres layer (Plans 2 and 3) | Built: `damascus.db` connects with `DAMASCUS_DATABASE_URL` (default `postgresql:///damascus`) and `migrate` applies numbered SQL files from `src/damascus/migrations`, each in its own transaction, once. Tests get an empty cluster from `tests/pg_env.py`, started in a temporary folder from `initdb` on the PATH, in Homebrew's keg or in `/usr/lib/postgresql` (the CI runner has it there); a missing Postgres fails the tests. Needs `brew install postgresql@17` and `createdb damascus` to run the orchestrator against a real database; pgvector is not needed until recall |
| Plan 3 2.2 failure classifier | Built, not yet called by anything: `damascus.failures.classify(output, exit_code, timed_out=)` returns timeout, network_blocked, permission, missing_dep, lint_fail, test_fail or other, and `None` for exit 0. Checked in that order, so an install that fails because the box has no network is network_blocked and never missing_dep. 58 labelled samples in `tests/failure_samples.json` (50 written by the author in the shapes tools print, 8 captured from real runs; the real runs found two misses, fixed), all labelled correctly; the plan asks for 90%. The same author wrote the samples and the patterns, so a second set of samples from someone else is the real test. The event writer is to store the class as `failure_class` once both are merged |
| Plan 3 1.2 memory schema | Built: migration `0003_memory` creates `learnings`, `learning_transitions`, `learning_edges`, `memory_releases`, `injections` and `session_outcomes`, and the trust rule is in the database. A learning is born UNTRUSTED. Three roles: `memory_extractor` (the extractor and guards) can insert a learning but has no privilege on the class, the evidence columns or the text after insert; `memory_orchestrator` writes them; `memory_recall` reads only the `recallable_learnings` view (TRUSTED or HUMAN, status active). A check constraint refuses a TRUSTED learning without a merged outcome that exists, a HUMAN one without a confirmer, and either whose stored hash is not the SHA-256 of its text, so editing a confirmed learning breaks it. A learning's status is set by its latest transition, and transitions and injections cannot be updated, deleted or truncated (`0005_memory_not_emptied.sql`; row triggers do not fire on TRUNCATE). Not done: the `vector(1024)` embedding column, which needs the pgvector extension (not installed here, and the CI runner has none; adding it to CI is a workflow change and so the user's); `session_events` (with the event writer); the guard that the "none of your commits" part of TRUSTED holds, which needs the merge outcome flag from Plan 3 2.3. Review fixes in `0006_memory_trust`: only a member of `memory_orchestrator` can move a TRUSTED or HUMAN learning, checked where the move is applied, after waiting for any transaction raising that learning, with qualified table names and the real database role recorded on each transition (a worker cannot name itself the orchestrator, and a temporary table of the same name changes nothing); raising a learning sends it back to candidate; a missing hash, a blank or whitespace-only text and a blank confirmer fail the evidence check (the text check is `NOT VALID`, so rows already there are left alone); the view is a security barrier, so a function the reader runs cannot see rows the view filters out; a status is set only by a transition and no role can insert or update it; TRUSTED needs an outcome with `gate_passed`, `merged` and `human_commits = false` (a null counts as not qualifying, so nothing is TRUSTED until the ingest step records the commits), enforced by a foreign key that also stops the outcome being edited afterwards. A database that already holds rows from the looser rules migrates: its TRUSTED rows, and HUMAN rows with no confirmer or text, go back to UNTRUSTED. Accepted: recall can learn how common a guessed text is among learnings it may not read, from the planner's row estimates, but no text. The roles are created per cluster, so the first migration on a real database must run as a role allowed to create roles |
| Plan 3 2.1 event writer | Built, not yet fed by a box run: `damascus.events.events_from_line` turns a span line a box prints (the OpenInference path of `damascus.tracing`) into `HarnessEvent`s, and `EventWriter` stores them in `session_events` (migration `0001`, partitioned by month on `occurred_at`, one default partition so far) from a background thread. `emit` only queues; the thread numbers events per session, runs every string through `damascus.scan.scan` (key blocks, Authorization and Bearer headers, `NAME=value` and `"name": "value"` for secret-like names, URL passwords, GitHub, Slack, OpenAI, Anthropic, AWS, Google, GitLab, npm and Hugging Face tokens, JWTs, long random-looking tokens) and commits each batch in one transaction. Tests: 20 planted secrets in tool arguments, tool output and prompts are in no stored row; a SIGKILLed writer loses no event it reported committed, leaves no seq gap and a restart continues the numbering; `emit` p95 0.009 ms over 3000 spans (limit 5 ms), scan 0.47 ms per 2 KB span; Hypothesis checks that no planted secret survives `scan` and that scanning twice changes nothing. The box only prints lines, so no route from a box to Postgres exists. Not done: nothing calls `events_from_line` on a running box's output yet (`damascus.tracing.follow` still feeds only MLflow); the scan runs on the writer's thread and holds the interpreter lock for its 0.5 ms per span; the queue is unbounded, so a slow database grows memory instead of slowing the agent; events still queued when the process dies are lost, as only committed ones are kept; Postgres requires the partition key in the primary key, so `(session_id, seq)` is unique by the writer's numbering, not by the database; monthly partitions are not created; embeddings do not exist yet, so "never in an embedding" holds because nothing unscanned is stored |
| Plan 4 1.2 eval set | `damascus.evalset` written; full run in progress |
| Plan 4 1.3 scorer and runner | Harbor runs the eval set (T5); the scorer runs as each task's separate offline verifier, signed off with PR #14 (T15) |
| Plan 4 3.1 paired report | Built early, for step 0.4: `uv run python -m damascus.paired FIRST_JOB SECOND_JOB` pairs the tasks scored in both Harbor job directories and prints the lift, its 95% bootstrap interval, the smallest lift that many tasks can detect and cost per solved task, and says whether the promotion rule holds. Tried on the baseline job in progress; no memory-arm job exists yet, so step 0.4 is still open |

## How to use these plans

The design plan is split into five staged plans, one per workstream. Plans 1 to 4 together reach **POC Gate 1**: a coding agent you talk to in Slack that opens PRs against Damascus's own repo, plus evidence on whether the memory loop and the open-weights model earn their keep. Plan 5 only starts after Gate 1 passes. A production plan gets written after the MVP, not now. The POC handles single-ticket specs only; stacked multi-ticket specs are revisited at Gate 1.

Every step carries a gate. **\[NEEDS APPROVAL\]** means work pauses until you answer the question written on it. **\[APPROVED\]** means you have answered it, and the answer is written in its place. **\[AUTONOMOUS\]** means it follows from decisions already logged. **\[TBC\]** marks information nobody has confirmed yet; the plan does not assume it.

Decisions are in [docs/decisions.md](../../docs/decisions.md); the T-numbers the plans cite are defined there. The product requirements are in [docs/prd.md](../../docs/prd.md). The plans hold only what was agreed. Options weighed, estimates and the context behind open questions are in [research/planning-alternatives-and-discussion.md](../research/planning-alternatives-and-discussion.md); do not build from it.

## Where things run

Everything runs on the Mac (T9). Boxes start through the `BoxBackend` interface, so a different backend can be added later without changing the plans.

| Component | Where it runs |
| --- | --- |
| Orchestrator, gate(), Slack bot | Your Mac, natively (not in Docker); Slack in Socket Mode, so no public endpoint |
| Postgres + pgvector | Your Mac, natively (Postgres.app or Homebrew), outside Docker |
| Dev, reviewer and gate boxes | Docker containers on the Mac, on an internal network |
| Relay | A container on the Mac, the only thing the boxes can reach |
| Open-weights models | Ollama on the Mac (`qwen3.6:latest`, Plan 1 step 1.4) |
| Hosted baseline model | Through the relay; the only spend |

## How the factory rules hold on local Docker

| Rule | How it is enforced locally | Holds? |
| --- | --- | --- |
| Offline after setup | Setup happens at image build: clone and install inside `docker build`, with the read-only GitHub token passed as a BuildKit secret mount, so it is never written into an image layer. Then the full test suite runs once. The box runs from that image on a network created with `docker network create --internal`, which has no route out | Yes, and simpler than cutting a live box |
| Relay-only egress | The relay container joins two networks: the internal one shared with the boxes, and a normal one for the outside. Boxes see only the relay. Spike 1.3c also checks that boxes cannot reach the Mac itself (`host.docker.internal`), your LAN or Ollama directly | Yes, to be tested |
| Per-box model keys | The orchestrator mints a LiteLLM virtual key per box with a budget and an expiry, and passes it in as an environment variable. The key is **inside** the box, but it is scoped and short-lived | Mostly |
| No GitHub token in the box | Build-time secret mount only; the run-time box has no GitHub credential | Yes |
| One-hour box life | The orchestrator kills the container at 60 minutes and the relay key expires at the same time | Yes |
| Box hardening | Non-root user, `--cap-drop=ALL`, `--security-opt no-new-privileges`, read-only root filesystem with a writable work directory, memory, CPU and process limits, the Docker socket never mounted, no host folders mounted | Yes |

**What is weaker than a microVM sandbox:**

- **Shared kernel.** Docker Desktop (or OrbStack) runs every container inside one Linux VM. A kernel exploit in one box reaches that VM, which also holds the other boxes and the relay with your provider keys.
- **File sharing from the Mac.** Docker Desktop shares your home folder with its VM by default. A box that escaped could read it. Fix: limit Docker's file sharing to one empty folder, and keep the orchestrator, Postgres and the GitHub App key outside Docker.
- **Your Mac is the blast radius.** A full escape lands on your personal machine rather than a throwaway cloud host.

Why it is acceptable for the POC: the only repo is your own Damascus repo, inputs come only from you, and the red-team suite (Plan 1 step 3.5) runs against these exact fences. Before the agent touches any repo or content you didn't write, boxes move to a backend with its own kernel boundary per box.

## Plans and run order

| Plan | Workstream | Starts when | Blocks |
| --- | --- | --- | --- |
| 1. Factory runtime | Orchestrator, local box backend, relay, reviewers, gate(), PR writer, protected paths | Now (Phase 1 contracts and spikes) | Plans 2, 3 capture, 4 Phase 2 |
| 2. Slack and GitHub | Accounts, conversation to spec, feedback capture | After Plan 1 Phase 1 contracts are approved | Human-signal half of Plan 3 |
| 3. Capture and memory | Event log with secret scan, extraction, guards, recall, packaging | Schema decisions now; capture after Plan 1 Phase 2 | Plan 4 Phase 2 memory arms |
| 4. Outcome gate and evals | Phase 0 memory pre-experiment, replay suite, baselines, releases, Gate 1 | Now (mine tasks, then Phase 0) | Plan 1 Phase 2 (via Phase 0), Gate 1, Plan 5 |
| 5. MVP expansion | Notion, Obsidian, research box, more reviewers, all boxes on Modal, vLLM, holdout | After Gate 1 go | MVP exit |

Suggested order: run **Plan 4 steps 1.1 and 1.2 and Phase 0** (the memory pre-experiment) alongside **Plan 1 Phase 1** (contracts and spikes). Phase 0's result decides whether the memory loop continues; the dev loop is built either way (T25). Make Plan 3's Phase 1 decisions alongside. Plan 2 Phase 1 (accounts) can also run in parallel because it is mostly approvals. Plan 3 Phase 2 capture waits for Plan 1's box lifecycle so there are real events to capture.

```mermaid
flowchart LR
  P4a["Plan 4 1.1-1.2<br/>mine tasks"] --> P40["Plan 4 Ph0<br/>memory pre-experiment"]
  P1a["Plan 1 Ph1<br/>contracts, spikes"] --> P1b["Plan 1 Ph2<br/>boxes, relay"] --> P1c["Plan 1 Ph3<br/>review, gate, PR"]
  P40 --> P1b
  P1a --> P2["Plan 2<br/>Slack, GitHub"]
  P3a["Plan 3 Ph1<br/>store, schema"] --> P3b["Plan 3 Ph2-3<br/>capture, memory"]
  P1b --> P3b
  P2 --> P3b
  P40 --> P4b["Plan 4 Ph1-3<br/>baselines, replay, releases"]
  P1c --> P4b
  P3b --> P4b
  P4b --> G1{"POC Gate 1"}
  G1 --> P5["Plan 5<br/>MVP expansion"]
```

## POC Gate 1 (end of Plans 1 to 4)

- The factory turns a Slack request into a reviewed PR on the Damascus repo, end to end, with every trust boundary tested by a red-team check.
- On the seed replay suite, the open-weights arm with memory on is compared with memory off, the hosted arm and the baseline agents (one seed first, more where arms disagree), with cost per solved task.
- You decide go, change course, or stop, with the numbers in front of you.
