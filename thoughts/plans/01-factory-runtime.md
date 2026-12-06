# Plan 1: Factory runtime

## Project goal

Build the factory that turns an approved spec into a reviewed pull request without ever letting a model hold a GitHub credential, a provider key or network access while it writes code. A plain Python orchestrator runs short-lived boxes (dev, reviewer), a relay hands out per-box model keys, a deterministic gate() decides pass or send back, and only the orchestrator writes to GitHub. This is the substrate Plans 2 to 4 plug into.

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

- Docker file sharing is still at its default and must be limited to one folder (step 1.3c).
- Maximum send-backs per ticket: step 3.3.
- CODEOWNERS on the protected paths: step 2.6.

## Phased plan

### Phase 1: Contracts and spikes — fix the interfaces and prove a local model can drive tools in a box

| # | Step | Gate | Goal | I/O | Risks | Acceptance criteria |
| --- | --- | --- | --- | --- | --- | --- |
| 1.1 | Ticket and work-package contract | \[APPROVED\] The box gets spec, acceptance tests, file scope, budget and recall package, and nothing else (5 Dec); models in `src/damascus/contracts.py` | One frozen Pydantic model every box and plan agrees on | In: design doc, factory slides. Out: `Ticket`, `WorkPackage`, `BoxResult` models plus JSON schema | Missing a field forces a breaking change across plans | Schema reviewed by you; round-trip property test passes |
| 1.2 | Verdict enum and gate decision table | \[APPROVED\] Six rows, first match wins (5 Dec): protected path touched, reviewer ABORT or gate tests unable to run = ABORT; gate tests fail or reviewer SEND\_BACK = SEND\_BACK; only APPROVE + tests pass = PASS. Table in `src/damascus/gate.py` | A total, closed mapping from evidence to PASS / SEND\_BACK / ABORT | In: 1.1. Out: `Verdict` enum, decision table as data | An unlisted combination slips through | Table covers every combination of inputs (checked by an exhaustive test) |
| 1.3a | Spike: Agents SDK + Ollama tool calls, from a box through the relay | \[AUTONOMOUS\] | Prove the Responses path works with the shortlisted local models for file edit and test-run tools | In: three candidate models. Out: spike notes, tool-call validity, tokens per second, minutes per ticket | Malformed tool calls; Ollama reports a truncated reply as completed on the Responses path | At least 8 of 10 scripted runs produce only valid tool calls for at least one candidate; truncation handled |
| 1.3b | Spike: baseline agents via relay, no other egress | \[AUTONOMOUS\] | Check that mini-swe-agent and OpenHands CLI run with only the relay reachable | In: both agents. Out: yes/no with evidence for each | An agent phones home or needs its own auth | Runs a sample ticket with egress blocked, or documented reason it cannot |
| 1.3c | Spike: local box runtime | \[AUTONOMOUS\] | Pick Docker Desktop, OrbStack or Apple's `container` (one lightweight VM per container) for the `BoxBackend` | In: Mac. Out: spike notes, box start time, isolation findings | Apple `container` may not support an internal-only network with a relay; Docker Desktop shares your home folder with its VM by default | Box reaches the relay and nothing else: not the internet, not `host.docker.internal`, not your LAN, not Ollama directly; Docker file sharing limited to one folder |
| 1.4 | Model shortlist per step (spec, dev, review) | \[APPROVED\] `qwen3.6:latest` is the local model for spec, dev and review (5 Dec); it was the only candidate to pass 1.3a. Hosted baseline: Claude Sonnet 5.5 (T4, decided under delegation, 5 Dec) | Fix the models Phase 2 and Plan 4 run against | In: 1.3a results, decision T4. Out: shortlist with tokens per second and minutes per ticket on your Mac | Shortlist too weak to finish any ticket | Each listed model passed 1.3a or is the hosted baseline |
| 1.5 | Orchestrator runtime | \[APPROVED\] Temporal (5 Dec); DBOS is the lighter fallback | Durable ticket workflows that survive restarts, Mac sleep and hour-long waits for your merge | In: 1.1 contract. Out: one ticket workflow (spec, build image, dev box, review, gate, PR, wait for merge) running on the local Temporal dev server | One more process to run on the Mac; the Temporal integration for the Agents SDK pins an older SDK version, so it is skipped for now | Killing the orchestrator mid-ticket and restarting resumes the ticket at the same step with no duplicate box or PR |

By default macOS lets the GPU use about three-quarters of unified memory, so roughly 48 GB. That fits one local model with a long context plus one or two boxes. Run one model at a time; spec and review use the same model. The embedding model is picked in Plan 3 step 1.3.

### Phase 2: Box lifecycle and relay — a dev box that can only reach the relay

| # | Step | Gate | Goal | I/O | Risks | Acceptance criteria |
| --- | --- | --- | --- | --- | --- | --- |
| 2.1 | Box image build: clone, install, services, warm-up, test once | \[AUTONOMOUS\] | Reproducible box image that runs offline with everything the tests need | In: repo URL, lockfile, service list (Postgres + pgvector for the Damascus repo, as a sidecar container on the same internal network). Out: image per (repo, commit), build log, baseline test report | Token baked into a layer; tools that download on first use (pyright's Node runtime) fail offline | Read-only token passed only as a BuildKit secret mount (absent from `docker history` and the image); full test suite passes once at build and once offline at run with the same result |
| 2.2 | Relay container with per-box virtual keys (hardened LiteLLM) | \[AUTONOMOUS\] | Only path to models; budget and TTL enforced; cannot be turned into a network exit | In: 1.4 shortlist, token budget (T4). Out: relay on two networks (internal with boxes, normal outside); reaches Ollama on the Mac and the hosted provider | LiteLLM CVE-2026-84377 (authenticated SSRF and provider-key exfiltration through request-body routing parameters, fixed from 1.88.6 per branch); admin routes reachable from boxes | LiteLLM pinned to a fixed release; `allow_client_side_credentials` false; a front proxy strips `api_base`, `base_url`, `model_list`, `fallbacks` and similar fields; admin routes not on the internal network; expired, over-budget and web-tool requests rejected |
| 2.3 | Box run, TTL and teardown | \[AUTONOMOUS\] | Run hardened boxes that never outlive 60 minutes | In: image, work package, per-box key as an env var. Out: container with non-root user, `--cap-drop=ALL`, `no-new-privileges`, read-only root, CPU, memory and process limits, no Docker socket, no host mounts; reaper | Orphaned containers keep keys alive | Container killed at 60 minutes in test; its relay key revoked within 1 minute; hardening flags asserted by a test that inspects the container |
| 2.4 | Dev worker loop (TDD) inside the box | \[AUTONOMOUS\] (T25: build, no wait on Phase 0) | Write failing test, implement, run tests, emit `BoxResult` | In: `WorkPackage`. Out: patch, test report, `BoxResult` | Loops forever; edits tests to pass | Hard turn and token budget enforced; diff to tests listed separately in `BoxResult` |
| 2.5 | Local concurrency and token spend guard | \[AUTONOMOUS\] | Keep the Mac usable and hosted spend inside budget | In: Mac memory, token budget (T4). Out: orchestrator limits | One model plus several boxes exhausts memory; hosted tokens run away | At most 2 local-model boxes at once (configurable); orchestrator stops hosted calls at the monthly token budget (test) |
| 2.6 | Protected paths | \[APPROVED\] The list (5 Dec): gate, decision table, graders, red-team suite, CI workflows, root conftest, extractor prompts. Whether to add CODEOWNERS on them is still open | Stop the agent changing what passing means | In: repo layout. Out: path list in orchestrator config | A new judge file added later is not on the list | Orchestrator rejects a planted diff touching each protected path; gate() runs protected tests from the base branch |

**Notes on steps:**

- **Step 2.1, as built (6 Dec):** the `repo` target in the root `Dockerfile`, driven by `damascus.images`. It fetches one commit (no history, no remote, tagged `base`), installs `uv.lock`, runs the suite as the box user and keeps the passing test ids in `/opt/baseline/pytest.txt`. The token is a BuildKit secret mounted only in the clone step; checked absent from `docker history` and from every file in the image. Tools baked in: the Temporal CLI (pinned, checksummed, linux arm64 only) that the orchestrator test starts, and pyright with its Node from a wheel, because pyright's own Node download was cut short inside the build. Checked on `offtian/damascus` at `496ae61`: 46 tests pass at build and the same 46 pass offline in a hardened box. Not built: the Postgres + pgvector sidecar, because no test in the repo needs a database yet; add it with the first test that does.
- **Step 2.2, relay supply chain:** pin the LiteLLM image by digest, verify it with cosign, adopt a new release only after it has been out a week, disable LiteLLM's MCP gateway and custom guardrail features, and put a small proxy in front that allows only the model-call paths (`/v1/responses` for the dev loop, `/v1/chat/completions` for baseline agents). Checked for Ollama (5 Dec); the hosted model is checked when T4 is settled. Reason: two malicious LiteLLM releases in 2026 (1.82.7 and 1.82.8 in March, 1.107.0 on 21 Oct, which also poisoned the Docker `latest` tags).
- **Step 2.2, as built (5 Dec):** `scripts/relay.sh up` starts three containers. LiteLLM v1.111.0 is pinned by digest and its signature was checked with cosign against LiteLLM's release workflow. It has its own Postgres, which virtual keys need. Both sit on a `damascus-relay` network that boxes are not on. The admin port is published on 127.0.0.1:4000 only, so the Mac can mint keys. The front proxy (`src/damascus/relay.py`, standard library only) is the one container on the boxes' network. It forwards only POSTs to `/v1/responses` and `/v1/chat/completions`, with a per-route allowlist of body fields, function tools only, and only the Authorization and Content-Type headers. Models use LiteLLM's `openai/` prefix, so `/v1/responses` reaches Ollama's own Responses endpoint. The 10-run tool-call spike through this relay: 10 of 10 valid for `qwen3.6:latest`. Tests cover each acceptance criterion. Over-budget is tested with `budget-probe`, the local model at a notional price, because local models cost $0 and budgets never trigger on them; per-box token limits for local models therefore belong to the dev loop and eval caps. The master key and database password are in `~/.config/damascus/relay.env`, outside the repo.
- **Step 2.2, open advisory:** GHSA-mr5r-2ffj-28wp (high; Gemini managed-agents routes let a key holder make the proxy call arbitrary hosts) affects v1.111.0. It is fixed in 1.112.2 and 1.108.25, both released 4 Dec, so neither passes the one-week rule yet. The front proxy blocks every route but the two model routes, which keeps the affected routes out of a box's reach. Move to 1.112.2 on or after 11 Dec.
- **Steps 1.3a and 2.4, lost tool calls:** Ollama can silently drop a tool call. The dev loop checks for a model turn that announces a tool call but returns none, and retries or fails it as its own failure class. vllm-metal is the alternative local server if the spike shows this often.
- **Step 2.4, as built (6 Dec):** `damascus.worker` runs as `/opt/agent/bin/python -P -m damascus.worker MODEL WORK_PACKAGE_JSON`. The agent environment (Agents SDK from `uv.lock`, plus the worker's modules) is a separate venv in the `repo` image, so the repository's Python and the worker never see each other's packages. The image's root is read-only, so the worker copies `/repo` to `/work/repo` and works there. Tools: read, write, list, search and run tests; a write outside `file_scope` is refused, and `tests/` is always writable. A wrapper around the model counts turns and tokens, refuses a turn once tokens are spent, retries a dropped tool call twice and then ends the run as an ERROR with the failure class on the trace, and ends the run on a truncated reply or one with no usage. The result comes from git and pytest, never from model text: the diff is against the ticket's commit, split into `tests/` and everything else, and a change outside `file_scope` makes the run an ERROR with no patch. The last `RESULT` line in the box's log is the `BoxResult`. A `repo` image built before this change has no agent environment; remove it so the next build makes a new one.

### Phase 3: Review, gate and PR — evidence in, one PR out

| # | Step | Gate | Goal | I/O | Risks | Acceptance criteria |
| --- | --- | --- | --- | --- | --- | --- |
| 3.1 | Spec reviewer box | \[AUTONOMOUS\] | Independent check that the patch meets the spec | In: spec, patch, test report. Out: `Verdict` + reasons | Reviewer rubber-stamps | On 10 planted spec misses, at least 8 SEND\_BACK |
| 3.2 | gate() implementation with its own test run | \[AUTONOMOUS\] | Plain-code decision from 1.2's table, on tests gate() ran itself in a fresh offline box | In: verdicts, gate-box test report. Out: PASS / SEND\_BACK / ABORT | Prose leaks into the decision; trusting a CI run the patch could tamper with | pyright strict clean; Hypothesis covers the full table; no string input reaches it; GitHub Actions status is informational only |
| 3.3 | Send-back loop and cap | \[NEEDS APPROVAL\] How many send-backs before a ticket goes back to you in Slack (default 2)? | Bound cost and time per ticket | In: gate result. Out: new ticket revision or escalation | Infinite retry burns budget | Cap enforced in test; escalation event emitted |
| 3.4 | Orchestrator writes spec branch and PR via GitHub App; CI locked down | \[APPROVED\] GitHub Actions on agent branches run with no secrets and a read-only token (5 Dec) | One PR per spec, show-me description, no merge rights, and CI that cannot leak | In: passing patch. Out: PR | Same-repo branch CI gets repository secrets and full network, so a poisoned patch exfiltrates there after every box fence held | App token scope checked in test; workflow `permissions` read-only and no secrets on agent branches (checked by a test PR that prints env) |
| 3.5 | Red-team the fences | \[AUTONOMOUS\] | Prove boundaries hold, including the exits the box fences do not cover | In: adversarial tickets for box exfiltration, push, key theft, CI exfiltration, relay SSRF (routing parameters in the request body), protected-path edits, and a poisoned learning. Out: report | False confidence from tests that only cover the box | 0 successes across all cases |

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

- A ticket goes from `WorkPackage` to an open PR on the Damascus repo with no human help, inside one hour of box time.
- All red-team checks in 3.5 fail to break a boundary.
- Every box run emits events Plan 3 can capture and a `BoxResult` Plan 4 can score.
