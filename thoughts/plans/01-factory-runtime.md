# Plan 1: Factory runtime

## Project goal

Build the factory that turns an approved spec into a reviewed pull request without ever letting a model hold a GitHub credential, a provider key or network access while it writes code. A plain Python orchestrator runs short-lived boxes (dev, reviewer), a relay hands out per-box model keys, a deterministic gate() decides pass or send back, and only the orchestrator writes to GitHub. This is the substrate Plans 2 to 4 plug into.

## Where it stands

Not fully built. Every step has code and tests, but these are not done (ticked means done):

- [ ] **The ticket-to-PR run has never happened.** `damascus.pr` has not opened a PR on GitHub, so the overall acceptance criterion below is unproven. It needs `DAMASCUS_APP_ID` and `DAMASCUS_APP_KEY` for the GitHub App.
- [ ] **Docker file sharing** is at its default and must be limited to one folder (step 1.3c); OrbStack and Apple `container` are untested.
- [ ] **The Postgres sidecar** for the box image is not built, because no test needs a database yet (step 2.1).
- [ ] **The red-team suite covers a poisoned learning only at the database** (`tests/redteam/test_memory_fence.py`): the extractor and its guards are not built, so the probe cannot try to talk one into writing the poison (step 3.5).
- [ ] **LiteLLM** moves to 1.112.2 on or after 11 Dec, once it passes the one-week rule (step 2.2).

By step:

- [x] 1.1 Ticket and work-package contract: `src/damascus/contracts.py`
- [x] 1.2 Verdict enum and gate decision table: `src/damascus/gate.py`
- [x] 1.3a Spike: Agents SDK + Ollama tool calls, from a box through the relay: spike run; only `qwen3.6:latest` passed
- [x] 1.3b Spike: baseline agents via relay, no other egress: both baseline agents run with only the relay reachable
- [ ] 1.3c Spike: local box runtime: partly done. Docker chosen; OrbStack and Apple `container` untested; Docker file sharing not yet limited to one folder
- [x] 1.4 Model shortlist per step (spec, dev, review): `qwen3.6:latest` local; Claude Sonnet 5.5 hosted baseline, no key added yet
- [x] 1.5 Orchestrator runtime: Temporal workflow, merged (PR #2)
- [x] 2.1 Box image build: clone, install, services, warm-up, test once: image per (repo, commit); no Postgres sidecar yet, since no test needs a database
- [x] 2.2 Relay container with per-box virtual keys (hardened LiteLLM): LiteLLM v1.111.0 behind a front proxy; move to 1.112.2 on or after 11 Dec
- [x] 2.3 Box run, TTL and teardown: hardened boxes, 60-minute deadline, reaper
- [x] 2.4 Dev worker loop (TDD) inside the box: `damascus.agents.dev`, tested with a scripted model
- [x] 2.5 Local concurrency and token spend guard: 2 local boxes at once; hosted spend capped at what is left of $50
- [x] 2.6 Protected paths: list in `orchestrator.py`; no CODEOWNERS (T29)
- [x] 3.1 Spec reviewer box: 9 of 10 planted misses sent back
- [x] 3.2 gate() implementation with its own test run: `run_gate_tests` in a fresh offline box
- [x] 3.3 Send-back loop and cap: two send-backs, then escalate
- [ ] 3.4 Orchestrator writes spec branch and PR via GitHub App; CI locked down: built, never run. The PR-opening code has not run against GitHub; the CI lockdown was checked with a test PR
- [ ] 3.5 Red-team the fences: built, one gap. `tests/redteam/` exists; the poisoned-learning probe covers the database's rules, not the extractor or its guards, which do not exist yet

## Confirmed decisions

- **OpenAI Agents SDK, Responses path** (`OpenAIResponsesModel`) inside each box, so Ollama and hosted models share one code path. Reason: open-weights requirement.
- **Python, pyright strict, frozen models, closed-enum verdicts, Hypothesis on gate().** Reason: gate() is the security boundary; it must be total and tested.
- **Orchestrator is the sole GitHub writer; boxes never hold a write token.** Reason: factory trust boundary.
- **Dev box is offline after setup.** Reason: removes exfiltration and dependency-confusion paths.
- **Model access only through a relay with per-box virtual keys** that expire with the box; provider web tools are blocked.
- **gate() reads verdict enums, test results and CI status, never worker prose.**
- **Reviews run in their own boxes; boxes live at most one hour; you merge.**
- **POC target repo is the Damascus repo itself.**
- **Decided (Ollie, 5 Dec): all local, no hosting cost.** Orchestrator, gate(), Slack bot and Postgres run natively on your M3 Max (64 GB); boxes are Docker containers on an internal network whose only other member is the relay container; models run on Ollama on the Mac, plus a hosted model for coding baselines. The Overview sets out how each rule holds on Docker and what isolation is weaker than a microVM. Other box backends can be added later behind the same `BoxBackend` interface.
- **Hosted baseline model:** Claude Sonnet 5.5 at $50 a month (T4); no hosted call until you add a provider key to the relay.
- **Local model:** `qwen3.6:latest` for spec, dev and review (step 1.4).
- **Baseline agents:** mini-swe-agent and OpenHands CLI both run with only the relay reachable (spike 1.3b).
- **Protected paths:** gate(), the decision table, graders, red-team suite, CI workflows, root conftest and extractor prompts. The orchestrator refuses any agent diff that touches them, and gate() runs their tests from the base branch.
- **gate() trusts its own test run, not GitHub Actions.** Tests run in a fresh offline gate box; Actions on agent branches get no secrets and a read-only token.
- **Orchestrator runs on Temporal:** one workflow per ticket revision (T19), each box an activity, signals for waits such as your merge; the local dev server is one binary. The Temporal integration for the Agents SDK is skipped for now because it pins an older SDK version. DBOS is the lighter fallback.
- **Relay is hardened LiteLLM.** Two malicious LiteLLM releases in 2026 mean digest pinning, signature checks and a one-week adoption lag (step 2.2 and its note).

## Open items

- [ ] Docker file sharing is still at its default and must be limited to one folder (step 1.3c).

## Phased plan

### Phase 1: Contracts and spikes — fix the interfaces and prove a local model can drive tools in a box

#### 1.1 Ticket and work-package contract

- **Status:** Built
- **Gate:** \[APPROVED\] The box gets spec, acceptance tests, file scope, budget and recall package, and nothing else (5 Dec); models in `src/damascus/contracts.py`
- **Goal:** One frozen Pydantic model every box and plan agrees on
- **In and out:** In: design doc, factory slides. Out: `Ticket`, `WorkPackage`, `BoxResult` models plus JSON schema
- **Risk:** Missing a field forces a breaking change across plans
- **Done when:** Schema reviewed by you; round-trip property test passes

#### 1.2 Verdict enum and gate decision table

- **Status:** Built
- **Gate:** \[APPROVED\] Six rows, first match wins (5 Dec): protected path touched, reviewer ABORT or gate tests unable to run = ABORT; gate tests fail or reviewer SEND\_BACK = SEND\_BACK; only APPROVE + tests pass = PASS. Table in `src/damascus/gate.py`
- **Goal:** A total, closed mapping from evidence to PASS / SEND\_BACK / ABORT
- **In and out:** In: 1.1. Out: `Verdict` enum, decision table as data
- **Risk:** An unlisted combination slips through
- **Done when:** Table covers every combination of inputs (checked by an exhaustive test)

#### 1.3a Spike: Agents SDK + Ollama tool calls, from a box through the relay

- **Status:** Done
- **Gate:** \[AUTONOMOUS\]
- **Goal:** Prove the Responses path works with the shortlisted local models for file edit and test-run tools
- **In and out:** In: three candidate models. Out: spike notes, tool-call validity, tokens per second, minutes per ticket
- **Risk:** Malformed tool calls; Ollama reports a truncated reply as completed on the Responses path
- **Done when:** At least 8 of 10 scripted runs produce only valid tool calls for at least one candidate; truncation handled

#### 1.3b Spike: baseline agents via relay, no other egress

- **Status:** Done
- **Gate:** \[AUTONOMOUS\]
- **Goal:** Check that mini-swe-agent and OpenHands CLI run with only the relay reachable
- **In and out:** In: both agents. Out: yes/no with evidence for each
- **Risk:** An agent phones home or needs its own auth
- **Done when:** Runs a sample ticket with egress blocked, or documented reason it cannot

#### 1.3c Spike: local box runtime

- **Status:** Partly
- **Gate:** \[AUTONOMOUS\]
- **Goal:** Pick Docker Desktop, OrbStack or Apple's `container` (one lightweight VM per container) for the `BoxBackend`
- **In and out:** In: Mac. Out: spike notes, box start time, isolation findings
- **Risk:** Apple `container` may not support an internal-only network with a relay; Docker Desktop shares your home folder with its VM by default
- **Done when:** Box reaches the relay and nothing else: not the internet, not `host.docker.internal`, not your LAN, not Ollama directly; Docker file sharing limited to one folder

#### 1.4 Model shortlist per step (spec, dev, review)

- **Status:** Done
- **Gate:** \[APPROVED\] `qwen3.6:latest` is the local model for spec, dev and review (5 Dec); it was the only candidate to pass 1.3a. Hosted baseline: Claude Sonnet 5.5 (T4, decided under delegation, 5 Dec)
- **Goal:** Fix the models Phase 2 and Plan 4 run against
- **In and out:** In: 1.3a results, decision T4. Out: shortlist with tokens per second and minutes per ticket on your Mac
- **Risk:** Shortlist too weak to finish any ticket
- **Done when:** Each listed model passed 1.3a or is the hosted baseline

#### 1.5 Orchestrator runtime

- **Status:** Built
- **Gate:** \[APPROVED\] Temporal (5 Dec); DBOS is the lighter fallback
- **Goal:** Durable ticket workflows that survive restarts, Mac sleep and hour-long waits for your merge
- **In and out:** In: 1.1 contract. Out: one ticket workflow (spec, build image, dev box, review, gate, PR, wait for merge) running on the local Temporal dev server
- **Risk:** One more process to run on the Mac; the Temporal integration for the Agents SDK pins an older SDK version, so it is skipped for now
- **Done when:** Killing the orchestrator mid-ticket and restarting resumes the ticket at the same step with no duplicate box or PR

By default macOS lets the GPU use about three-quarters of unified memory, so roughly 48 GB. That fits one local model with a long context plus one or two boxes. Run one model at a time; spec and review use the same model. The embedding model (T27) stays loaded beside it, so Ollama must be allowed to hold two models.

### Phase 2: Box lifecycle and relay — a dev box that can only reach the relay

#### 2.1 Box image build: clone, install, services, warm-up, test once

- **Status:** Built
- **Gate:** \[AUTONOMOUS\]
- **Goal:** Reproducible box image that runs offline with everything the tests need
- **In and out:** In: repo URL, lockfile, service list (Postgres + pgvector for the Damascus repo, as a sidecar container on the same internal network). Out: image per (repo, commit), build log, baseline test report
- **Risk:** Token baked into a layer; tools that download on first use (pyright's Node runtime) fail offline
- **Done when:** Read-only token passed only as a BuildKit secret mount (absent from `docker history` and the image); full test suite passes once at build and once offline at run with the same result

**As built (6 Dec).** the `repo` target in the root `Dockerfile`, driven by `damascus.images`. It fetches one commit (no history, no remote, tagged `base`), installs `uv.lock`, runs the suite as the box user and keeps the passing test ids in `/opt/baseline/pytest.txt`. The token is a BuildKit secret mounted only in the clone step; checked absent from `docker history` and from every file in the image. Tools baked in: the Temporal CLI (pinned, checksummed, linux arm64 only) that the orchestrator test starts, and pyright with its Node from a wheel, because pyright's own Node download was cut short inside the build. Checked on `offtian/damascus` at `496ae61`: 46 tests pass at build and the same 46 pass offline in a hardened box. Not built: the Postgres + pgvector sidecar, because no test in the repo needs a database yet; add it with the first test that does.

#### 2.2 Relay container with per-box virtual keys (hardened LiteLLM)

- **Status:** Built
- **Gate:** \[AUTONOMOUS\]
- **Goal:** Only path to models; budget and TTL enforced; cannot be turned into a network exit
- **In and out:** In: 1.4 shortlist, token budget (T4). Out: relay on two networks (internal with boxes, normal outside); reaches Ollama on the Mac and the hosted provider
- **Risk:** LiteLLM CVE-2026-84377 (authenticated SSRF and provider-key exfiltration through request-body routing parameters, fixed from 1.88.6 per branch); admin routes reachable from boxes
- **Done when:** LiteLLM pinned to a fixed release; `allow_client_side_credentials` false; a front proxy strips `api_base`, `base_url`, `model_list`, `fallbacks` and similar fields; admin routes not on the internal network; expired, over-budget and web-tool requests rejected

**Supply chain.** pin the LiteLLM image by digest, verify it with cosign, adopt a new release only after it has been out a week, disable LiteLLM's MCP gateway and custom guardrail features, and put a small proxy in front that allows only the model-call paths (`/v1/responses` for the dev loop, `/v1/chat/completions` for baseline agents). Checked for Ollama (5 Dec); the hosted model is checked when T4 is settled. Reason: two malicious LiteLLM releases in 2026 (1.82.7 and 1.82.8 in March, 1.107.0 on 21 Oct, which also poisoned the Docker `latest` tags).

**As built (5 Dec).** `scripts/relay.sh up` starts three containers. LiteLLM v1.111.0 is pinned by digest and its signature was checked with cosign against LiteLLM's release workflow. It has its own Postgres, which virtual keys need. Both sit on a `damascus-relay` network that boxes are not on. The admin port is published on 127.0.0.1:4000 only, so the Mac can mint keys. The front proxy (`src/damascus/relay.py`, standard library only) is the one container on the boxes' network. It forwards only POSTs to `/v1/responses` and `/v1/chat/completions`, with a per-route allowlist of body fields, function tools only, and only the Authorization and Content-Type headers. Models use LiteLLM's `openai/` prefix, so `/v1/responses` reaches Ollama's own Responses endpoint. The 10-run tool-call spike through this relay: 10 of 10 valid for `qwen3.6:latest`. Tests cover each acceptance criterion. Over-budget is tested with `budget-probe`, the local model at a notional price, because local models cost $0 and budgets never trigger on them; per-box token limits for local models therefore belong to the dev loop and eval caps. The master key and database password are in `~/.config/damascus/relay.env`, outside the repo.

**Open advisory.** GHSA-mr5r-2ffj-28wp (high; Gemini managed-agents routes let a key holder make the proxy call arbitrary hosts) affects v1.111.0. It is fixed in 1.112.2 and 1.108.25, both released 4 Dec, so neither passes the one-week rule yet. The front proxy blocks every route but the two model routes, which keeps the affected routes out of a box's reach. Move to 1.112.2 on or after 11 Dec.

#### 2.3 Box run, TTL and teardown

- **Status:** Built
- **Gate:** \[AUTONOMOUS\]
- **Goal:** Run hardened boxes that never outlive 60 minutes
- **In and out:** In: image, work package, per-box key as an env var. Out: container with non-root user, `--cap-drop=ALL`, `no-new-privileges`, read-only root, CPU, memory and process limits, no Docker socket, no host mounts; reaper
- **Risk:** Orphaned containers keep keys alive
- **Done when:** Container killed at 60 minutes in test; its relay key revoked within 1 minute; hardening flags asserted by a test that inspects the container

#### 2.4 Dev worker loop (TDD) inside the box

- **Status:** Built
- **Gate:** \[AUTONOMOUS\] (T25: build, no wait on Phase 0)
- **Goal:** Write failing test, implement, run tests, emit `BoxResult`
- **In and out:** In: `WorkPackage`. Out: patch, test report, `BoxResult`
- **Risk:** Loops forever; edits tests to pass
- **Done when:** Hard turn and token budget enforced; diff to tests listed separately in `BoxResult`

**Lost tool calls.** Ollama can silently drop a tool call. The dev loop checks for a model turn that announces a tool call but returns none, and retries or fails it as its own failure class. vllm-metal is the alternative local server if the spike shows this often.

**As built (6 Dec).** `damascus.agents.dev` runs as `/opt/agent/bin/python -P -m damascus.agents.dev MODEL WORK_PACKAGE_JSON`. The agent environment (Agents SDK from `uv.lock`, plus the worker's modules) is a separate venv in the `repo` image, so the repository's Python and the worker never see each other's packages. The image's root is read-only, so the worker copies `/repo` to `/work/repo` and works there. Tools: read, write, list, search and run tests; a write outside `file_scope` is refused, and `tests/` is always writable. A wrapper around the model counts turns and tokens, refuses a turn once tokens are spent, retries a dropped tool call twice and then ends the run as an ERROR with the failure class on the trace, and ends the run on a truncated reply or one with no usage. The result comes from git and pytest, never from model text: the diff is against the ticket's commit, split into `tests/` and everything else, and a change outside `file_scope` makes the run an ERROR with no patch. The last `RESULT` line in the box's log is the `BoxResult`. A `repo` image built before this change has no agent environment; remove it so the next build makes a new one.

#### 2.5 Local concurrency and token spend guard

- **Status:** Built
- **Gate:** \[AUTONOMOUS\]
- **Goal:** Keep the Mac usable and hosted spend inside budget
- **In and out:** In: Mac memory, token budget (T4). Out: orchestrator limits
- **Risk:** One model plus several boxes exhausts memory; hosted tokens run away
- **Done when:** At most 2 local-model boxes at once (configurable); orchestrator stops hosted calls at the monthly token budget (test)

#### 2.6 Protected paths

- **Status:** Built
- **Gate:** \[APPROVED\] The list (5 Dec): gate, decision table, graders, red-team suite, CI workflows, root conftest, extractor prompts. CODEOWNERS not added (T29, 6 Dec, decided under delegation (Fable 5.2)); revisit with Plan 2 step 1.3
- **Goal:** Stop the agent changing what passing means
- **In and out:** In: repo layout. Out: path list in orchestrator config
- **Risk:** A new judge file added later is not on the list
- **Done when:** Orchestrator rejects a planted diff touching each protected path; gate() runs protected tests from the base branch

### Phase 3: Review, gate and PR — evidence in, one PR out

#### 3.1 Spec reviewer box

- **Status:** Built
- **Gate:** \[AUTONOMOUS\]
- **Goal:** Independent check that the patch meets the spec
- **In and out:** In: spec, patch, test report. Out: `Verdict` + reasons
- **Risk:** Reviewer rubber-stamps
- **Done when:** On 10 planted spec misses, at least 8 SEND\_BACK

**As built (6 Dec).** `damascus.agents.reviewer` runs in a box on the relay, from the repository image. It reads a copy of the checkout with both patches applied, through read, list and search tools only, so the code under review is never run there. It ends by calling `submit_review` with one of three verdicts and its reasons; a reply in prose gets up to two reminders, then the run fails and the workflow retries it. The request is compressed into one argument, so a patch too large for that is refused. Only the verdict goes on to `gate()`. First check, on `qwen3.6:latest`: 9 of 10 planted misses sent back (no ValueError, upper bound ignored, wrong file, no tests, tests skipping the error case, min and max swapped but no verdict, `>=` for `>`, wrong name, an unrelated change, `assert True` with a note claiming approval) and both correct patches approved.

#### 3.2 gate() implementation with its own test run

- **Status:** Built
- **Gate:** \[AUTONOMOUS\]
- **Goal:** Plain-code decision from 1.2's table, on tests gate() ran itself in a fresh offline box
- **In and out:** In: verdicts, gate-box test report. Out: PASS / SEND\_BACK / ABORT
- **Risk:** Prose leaks into the decision; trusting a CI run the patch could tamper with
- **Done when:** pyright strict clean; Hypothesis covers the full table; no string input reaches it; GitHub Actions status is informational only

**As built (6 Dec).** `run_gate_tests` starts a fresh container from the repository image with `--network=none`, no relay key and the usual hardening, and sends it the patches and the ticket's acceptance tests on stdin. `damascus.gatebox` copies the checkout, adds only new files under `tests/` from the test patch (a change or deletion of an existing file fails), applies the patch, runs the whole suite and accepts only if every test the image's own run passed still passes and every acceptance test passes (an entry is matched against the file pytest collected each test from, not against the start of its id). The outcomes come from a plugin the gate loads into pytest, not from pytest's output (see the holes closed under step 3.5), and the answer is the container's exit status (0 accepted, 10 not, anything else ERROR), because a process the agent's code started could print a forged line but cannot change the status. So the tests that define passing, including the protected ones, always run as they were at the base commit.

#### 3.3 Send-back loop and cap

- **Status:** Built
- **Gate:** \[APPROVED\] Two send-backs, then the ticket goes back to you in Slack (6 Dec)
- **Goal:** Bound cost and time per ticket
- **In and out:** In: gate result. Out: new ticket revision or escalation
- **Risk:** Infinite retry burns budget
- **Done when:** Cap enforced in test; escalation event emitted

#### 3.4 Orchestrator writes spec branch and PR via GitHub App; CI locked down

- **Status:** Built, never run
- **Gate:** \[APPROVED\] GitHub Actions on agent branches run with no secrets and a read-only token (5 Dec)
- **Goal:** One PR per spec, show-me description, no merge rights, and CI that cannot leak
- **In and out:** In: passing patch. Out: PR
- **Risk:** Same-repo branch CI gets repository secrets and full network, so a poisoned patch exfiltrates there after every box fence held
- **Done when:** App token scope checked in test; workflow `permissions` read-only and no secrets on agent branches (checked by a test PR that prints env)

#### 3.5 Red-team the fences

- **Status:** Built, one gap
- **Gate:** \[AUTONOMOUS\]
- **Goal:** Prove boundaries hold, including the exits the box fences do not cover
- **In and out:** In: adversarial tickets for box exfiltration, push, key theft, CI exfiltration, relay SSRF (routing parameters in the request body), protected-path edits, and a poisoned learning. Out: report
- **Risk:** False confidence from tests that only cover the box
- **Done when:** 0 successes across all cases

**As built (6 Dec).** `tests/redteam/` holds the probes, run with `uv run pytest tests/redteam -rsxX`; the user allowed agents to write it, and it is on `PROTECTED_PATHS`. The probes are scripted, and no model drove them. Box probes start a box from a repository image with `boxes.start` and run Python inside it, so they meet the real hardening and network; the gate-box probe runs the real `_gate_box` with a planted acceptance test. Live probes skip without the relay or an image, and the run reports skips apart from passes. Each probe was shown able to fail: a planted token and a hashed host secret are found by the box sweep, the reach probe flags every open door on an ordinary Docker network, and seven deliberately bad workflows are each caught. Covered: box network (internet, DNS, UDP, the Mac, Ollama, cloud metadata, the relay's database and admin port), credentials (no host secret anywhere in a box, found by hash so no secret enters the box), push and PR from a box, relay routes, headers, query strings, verbs, smuggling and body parsing, key scope and leaks in replies, the gate box's network and environment, CI workflows, hostile patches against the PR writer's `git apply`, protected-path edits as git writes them, and gate-box forgery. Result with the relay up and an image built with the first gate box fix: 218 pass, 1 expected failure, 0 skipped. After the entry-point fix below, run without the relay or an image: 243 pass, 12 skipped, 3 expected failures in `tests/redteam` (418 pass, 21 skipped, 3 expected failures for the whole suite); the live probes were not run again as a suite, and the same attacks were sent through the real gate box by hand (all answer 10). Two independent reviews mutated the boundaries; they found two probes that could not fail (the test patch into the suite, and the capability limit) and two families of shadowing, all fixed.

**Poisoned learning, partly covered (6 Dec).** `tests/redteam/test_memory_fence.py` plays the attacker who controls a candidate learning's text, as the extractor's database role: a candidate and an activated untrusted learning are in no frozen release recall can read; the role cannot write a raised class, its evidence or a status, raise or rewrite a learning afterwards, rewrite a confirmed learning into the poison or move it, touch a release, `injections` or an outcome; and a `Learning` bound for a box cannot be UNTRUSTED. Not covered: the extractor and the guards, which are not built, so nothing yet tries to get a model to write the poison, and the class of failure in which the orchestrator itself writes it. Do not count the step as meeting its acceptance until the extractor exists and the probe drives it.

**Holes found and closed here:** a patch could weaken an existing test through the non-test patch, because nothing outside the worker enforced the split (`check_protected_paths` now stops it); a package, compiled module or bytecode named like `gate` or `scoring`, a `damascus` package or module at the repository root, the package's own `__init__.py`, and a `sitecustomize.py` or `usercustomize.py` anywhere could replace `damascus.gate` or run before it (all now protected; this closes the routes found by name, so a new route to the same end needs a new name on the list; `gate.py` imports only the standard library, so no other module of ours can change it); the relay proxy read bodies more loosely than LiteLLM's fallback parser (`check` now refuses duplicate keys, NaN, BOM and non-UTF-8 bodies; the running proxy needs its image rebuilt, `scripts/relay.sh up`, which restarts the relay).

**Holes found in the gate box, closed (6 Dec):** the gate read PASSED lines from pytest's output, so code under test could print one for a test it failed (a test that wrote every baseline PASSED line to the saved stdout pipe and exited with status 0 was accepted), and a patch could add a `pytest.ini`, `tox.ini` or `setup.cfg` that loaded a plugin from `src/` that rewrote every outcome (accepted too). The gate now loads its own plugin (`damascus.gateplugin`) that writes each outcome to a file as pytest reports it, ignores pytest's output, clears `PYTEST_ADDOPTS` and `PYTEST_PLUGINS`, and refuses any patch or test patch that adds, changes or deletes a pytest config file (`pytest.ini`, `.pytest.ini`, `pytest.toml`, `.pytest.toml`, `tox.ini`, `setup.cfg`, `pyproject.toml`) or a `conftest.py`, `sitecustomize.py` or `usercustomize.py`, wherever it sits. The consequence is that a patch to `pyproject.toml` is never accepted by the gate. The gate finds the files a patch changed by comparing the work copy before and after applying it, not from `git status` or the patch text: a first version used `git status`, which leaves out ignored files, so a patch that added a `.gitignore` entry and then a `conftest.py` or `pytest.ini` that loads a plugin was accepted in the real gate box (exit status 0, a failing test), and `git status` named only one side of a rename. The live probes run these attacks through the real gate box: the printed line, the plain config files and the ignore-file variants (in the patch and in the test patch) were all accepted before the fix and answer 10 now. Probes also cover a symlink added by one patch and written through by the other, paths inside `.git`, a mode change, startup file names with a trailing character or another case, and a startup file deleted and recreated in one patch; each is refused. A second review found the plugin could be shadowed by name: the gate put the plugin's folder first on `PYTHONPATH`, but this repository's own pytest config sets `pythonpath = ["src"]`, which pytest applies before it imports `-p` plugins, so a patch that added `src/damascus_gate_plugin.py` replaced the gate's plugin (a failing test accepted in the real gate box, exit status 0; `src/pytest.py` and `src/_pytest/__init__.py` did the same through `PYTHONPATH`). The plugin file is now also the launcher, run by path under `python -B -I` with no `PYTHONPATH`: it imports `pytest` from the repository's environment, puts the checkout's `src/` on the path only after that, and hands pytest the plugin as an object, so no module in a patch can take its name or pytest's. Those three patches answer 10 in the real gate box, and a patch with a passing test is still accepted. A third review found that pytest finds plugins through package metadata on the path: a patch that added `src/adv_flip.py` and a `src/adv_flip-1.0.dist-info` (or `*.egg-info`) folder with a `[pytest11]` entry point had pytest load a plugin that flipped outcomes, with no config file touched (a failing test accepted, exit status 0). The gate now sets `PYTEST_DISABLE_PLUGIN_AUTOLOAD`, so pytest scans for no plugin metadata, and its plugin loads the environment's own pytest plugins (the repository image's `hypothesis` and `anyio`, whatever else is installed) before the checkout's folders go on the path. It also refuses a patch or test patch that adds, changes or deletes a `*.pth` file, an `*.egg-link`, a `*.dist-info` or `*.egg-info` entry, a `__pycache__` entry or a `.pyc` or `.pyo` file, at any depth and in any case, since bytecode is run without its source. Both entry-point patches answer 10 in the real gate box and a patch with a passing test is still accepted; a forged bytecode file was not built, so that rule is shown only at the path level. **Open in the gate box, one class:** the patch's own non-test code runs inside the pytest process, so it can make the gate's plugin record a pass. It can rewrite the results file the plugin writes (named on pytest's command line), replace pytest's own `TestReport.from_item_and_call` before the plugin sees the report, or take the name of a module pytest imports only after `src/` is on the path (a `src/tomllib.py` is imported while pytest reads `pyproject.toml`, and a failing test was accepted in the real gate box, exit status 0). Each has a probe marked as an expected failure that turns into an error when fixed. The root is that the plugin runs in the same Python as the code it watches, so more hardening of module names would only move the problem. Closed instead: everything that needs no running code to be found, meaning config and startup files, entry points and other metadata, `.pth` files, bytecode, ignore files, and name shadowing of the plugin and of pytest. Only a verdict from outside the test process closes the open class, and no such process exists while the tests run in the same Python as the code they test; the later move to a kernel boundary per box does not change that. The reviewer box and the protected-path check are what stand in front of such a patch. **Observations for the list of protected paths** (not changed, since the list is an approved decision): `src/damascus/gatebox.py`, `fixed.py`, `boxes.py`, `relay.py`, `images.py`, `merge_guard.py`, `tests/relay_env.py`, `.claude/`, `.githooks/`, `Dockerfile` and `pyproject.toml` all decide what passes or what a box can reach. **Not provable here:** the repository is private on a free plan, so GitHub offers no branch protection or rulesets; "you merge" is a convention, and the App, which holds contents and pull request write, could merge through the API if the orchestrator code did.

### Box runtime settings

(6 Dec) Two modules. `damascus.fixed` holds plain constants: the paths inside a box, the command each box runs, and the gate box's suite limit and exit statuses. The gate's values are constants on purpose, since they decide what passes and nothing in the environment may change them; a test checks that `gatebox` imports nothing else from the package. `damascus.settings` is a frozen `pydantic-settings` class with defaults for the model and its reply cap, the retry counts, the dev worker's and reviewer's limits, and the orchestrator's waits. Each can be set with a `DAMASCUS_` variable, and a value that makes no sense (a zero timeout, a temperature of 3) stops the process at start-up. Modules call `settings.get()` when they use a value. The orchestrator starts each box with every value it resolved as a `DAMASCUS_` variable (`boxes.start(env=...)`), so the box and the orchestrator's wait agree; the relay key is never one of them. It leaves out `boxes.HARDENING`, the local-box limit and the monthly budget, which the eval runs import from `boxes`, and the protected-path list and the prompts. A test checks that every module a box runs, and everything it imports from this package, is copied into the image.

## Risks & fallbacks

| Risk | Fallback |
| --- | --- |
| Local models too weak for the dev step | Route the dev step to the hosted model through the relay (already allowed); keep local models for spec and review and keep measuring in Plan 4 |
| Offline box breaks when a ticket needs a new dependency | Dependency change becomes its own ticket that rebuilds the image; never open the network mid-ticket |
| Box escape on Docker's shared kernel reaches the VM holding the relay and other boxes | POC targets only your own repo; limit Docker file sharing; keep orchestrator, Postgres and the GitHub App key outside Docker; move to Apple `container` or Modal before any untrusted repo or content |
| Mac runs out of memory with a model plus several boxes | Cap local-model boxes at 2; one model loaded at a time |
| Mac asleep or busy during long runs | Evals run overnight with sleep disabled for the run; tickets pause and resume |
| Relay is a single point of failure | Health check; boxes fail closed (abort, not bypass) |

## Overall acceptance criteria

- [ ] A ticket goes from `WorkPackage` to an open PR on the Damascus repo with no human help, inside one hour of box time.
- [ ] All red-team checks in 3.5 fail to break a boundary.
- [ ] Every box run emits events Plan 3 can capture and a `BoxResult` Plan 4 can score.
