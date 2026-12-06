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
| Plan 1 2.5 concurrency and spend guard | Built: `boxes.start` allows 2 local-model boxes at once (waits or refuses) and caps a hosted key at what is left of $50 for the month, read from the relay's spend log |
| Plan 1 2.1 box image build | Built: `damascus.images` builds an image per (repo, commit); the suite passes at build and offline with identical results, and the token is in no layer. No Postgres sidecar yet, as no test needs one |
| Plan 1 2.4 dev worker loop | Waits on Plan 4 0.4: whether to build the loop or wrap an existing agent depends on the Phase 0 result |
| Plan 4 1.2 eval set | `damascus.evalset` written; full run in progress |

## How to use these plans

The design plan is split into five staged plans, one per workstream. Plans 1 to 4 together reach **POC Gate 1**: a coding agent you talk to in Slack that opens PRs against Damascus's own repo, plus evidence on whether the memory loop and the open-weights model earn their keep. Plan 5 only starts after Gate 1 passes. A production plan gets written after the MVP, not now.

Every step carries a gate. **\[NEEDS APPROVAL\]** means work pauses until you answer the question written on it. **\[APPROVED\]** means you have answered it, and the answer is written in its place. **\[AUTONOMOUS\]** means it follows from decisions already logged. **\[TBC\]** marks information nobody has confirmed yet; the plan does not assume it.

Decisions and open questions are in [docs/decisions.md](../../docs/decisions.md); the T-numbers the plans cite are defined there. The product requirements are in [docs/prd.md](../../docs/prd.md).

## Where things run

| Component | POC (decided: all local) | Later alternatives (not decided) |
| --- | --- | --- |
| Orchestrator, gate(), Slack bot | Your Mac, natively (not in Docker); Slack in Socket Mode, so no public endpoint | Hetzner VPS for always-on |
| Postgres + pgvector | Your Mac, natively (Postgres.app or Homebrew), outside Docker | Same VPS, or Neon |
| Dev, reviewer and gate boxes | Docker containers on the Mac, on an internal network | Modal Sandboxes ($30 credit) or Vercel Sandbox (Hobby, free) for parallel evals |
| Relay | A container on the Mac, the only thing the boxes can reach | Same, on the VPS |
| Open-weights models | Ollama on the Mac (shortlist in Plan 1 step 1.4) | vLLM on Modal GPUs if ever budgeted |
| Hosted baseline model | Through the relay; the only spend | Same |

## How the factory rules hold on local Docker

| Rule | How it is enforced locally | Holds? |
| --- | --- | --- |
| Offline after setup | Setup happens at image build: clone and install inside `docker build`, with the read-only GitHub token passed as a BuildKit secret mount, so it is never written into an image layer. Then the full test suite runs once. The box runs from that image on a network created with `docker network create --internal`, which has no route out | Yes, and simpler than cutting a live box |
| Relay-only egress | The relay container joins two networks: the internal one shared with the boxes, and a normal one for the outside. Boxes see only the relay. Spike 1.3c also checks that boxes cannot reach the Mac itself (`host.docker.internal`), your LAN or Ollama directly | Yes, to be tested |
| Per-box model keys | The orchestrator mints a LiteLLM virtual key per box with a budget and an expiry, and passes it in as an environment variable. Unlike Modal or Vercel, the key is **inside** the box, but it is scoped and short-lived. A tiny per-box proxy that adds the header would keep it out entirely (optional) | Mostly |
| No GitHub token in the box | Build-time secret mount only; the run-time box has no GitHub credential | Yes |
| One-hour box life | The orchestrator kills the container at 60 minutes and the relay key expires at the same time | Yes |
| Box hardening | Non-root user, `--cap-drop=ALL`, `--security-opt no-new-privileges`, read-only root filesystem with a writable work directory, memory, CPU and process limits, the Docker socket never mounted, no host folders mounted | Yes |

**What is weaker than a microVM sandbox:**

- **Shared kernel.** Docker Desktop (or OrbStack) runs every container inside one Linux VM. A kernel exploit in one box reaches that VM, which also holds the other boxes and the relay with your provider keys. Modal (gVisor) and Vercel Sandbox (microVM per sandbox) give each box its own kernel boundary.
- **File sharing from the Mac.** Docker Desktop shares your home folder with its VM by default. A box that escaped could read it. Fix: limit Docker's file sharing to one empty folder, and keep the orchestrator, Postgres and the GitHub App key outside Docker.
- **Your Mac is the blast radius.** A full escape lands on your personal machine rather than a throwaway cloud host.

Why it is acceptable for the POC: the only repo is your own Damascus repo, inputs come only from you, and the red-team suite (Plan 1 step 3.5) runs against these exact fences. Before the agent touches any repo or content you didn't write, move boxes to Apple's `container` tool (one lightweight VM per container) or to Modal. Spike 1.3c tests Apple `container` now, so it could become the default if its networking supports the internal-network setup.

## Later alternative: Modal checked against the factory rules

Checked against Modal's current docs on 5 Dec ([Sandbox networking](https://modal.com/docs/guide/sandbox-networking), [outbound policies](https://modal.com/docs/guide/migrate-outbound-policy), [Sandbox reference](https://modal.com/docs/reference/modal.Sandbox), [pricing](https://modal.com/pricing)).

| Factory rule | Modal feature | Fit |
| --- | --- | --- |
| Offline after setup | Create with an outbound policy that allows the package index and GitHub, run setup, then `set_outbound_policy` to the relay only, ending in `OutboundRoute.any().block()`. `block_network=True` can only be set at creation, so it cannot be the cut | Yes |
| No GitHub token in the box | `OutboundRoute.https` header replacement injects the token on egress (needs `allow_tls_decryption` at creation), so the box never sees it | Yes, stronger than the factory slides |
| No model key in the box | Same header injection for the relay key; still issue a per-box virtual key so budgets stay per box | Yes |
| Box lives at most one hour | `timeout=3600` (default is 300 seconds), plus `idle_timeout` | Yes |
| Replay fixtures | `snapshot_filesystem()` returns an image a new Sandbox can start from; default retention is 30 days, `ttl=None` keeps it | Yes |
| Spend ceiling | Environment budgets exist only on the Team plan, not Starter | No: the orchestrator enforces its own cap (Plan 1 step 2.5) |

Assumptions not yet tested: single-host allowlists behave as documented, and outbound policy changes take effect immediately on a running box. Both need a spike if Modal is adopted.

### Rough Modal cost (my estimates from list prices, not measured)

Modal Starter includes **$30 of credit a month**. Sandboxes bill CPU at about $0.142 per core-hour and memory at about $0.024 per GiB-hour (3x the normal function rate). GPUs bill at the normal rate: an L40S (48 GB) is about $1.99 an hour, an H100 about $4.29.

| Workload | Assumption | Estimate |
| --- | --- | --- |
| One box (2 cores, 4 GiB) | 15-minute eval run | about $0.10 |
| Smoke slice | 10 tasks × 2 arms × 1 seed | about $2 |
| Phase 0 pre-experiment, boxes only | 40 tasks × 2 conditions × 3 seeds | about $25, plus the CLI's model tokens |
| Full Gate 1 sweep, boxes only | 100 tasks × 4 arms × 3 seeds | about $120 |
| Open-weights arms on vLLM | 600 runs batched about 8 at a time on one L40S | roughly 20 to 40 GPU-hours, $40 to $80 |
| Always-on control plane on Modal (MVP) | 0.125 to 0.25 cores, 256 to 512 MiB, at normal function rates | about $6 to $12 a month |

So the free $30 a month covers spikes, smoke slices and Phase 0's boxes. A full Gate 1 sweep needs roughly $150 to $200 in total, or extra credit if you have it (amount TBC). Hosted model tokens are billed by the provider, not Modal.

## Hosting options after the POC

Cost is the priority, so the plan takes the **cheapest path that still keeps the trust rules**. Hosting the control plane is a rounding error. The real costs are GPU hours and hosted model tokens.

### Cheapest viable path

| Stage | Setup | Monthly cost |
| --- | --- | --- |
| 0. All local (POC start) | Orchestrator, gate(), Slack bot in Socket Mode, Postgres, relay and Ollama all on your Mac. Boxes are local containers on an internal network whose only other member is the relay. Networking can't be switched off entirely, because the box must still reach the relay | **$0** plus hosted-model tokens |
| 1. Mac + free sandbox tiers (only if evals outgrow the Mac) | As stage 0, with box fan-out on **Vercel Sandbox (Hobby, free)** or **Modal (Starter, $30 credit)**, and Modal GPUs for models too big for the Mac | **$0** inside the free tiers |
| 2. Always-on (MVP) | Control plane, Postgres and relay on a small **Hetzner VPS** (CX23, €5.49 a month from June 2026, plus VAT and IPv4). Slack stays on Socket Mode, so there is no 3-second cold-start problem. Boxes and GPUs stay on the free tiers, then pay-as-you-go | **About €6 to €10** plus usage |

Why Hetzner rather than a Modal-plus-Neon control plane: about the same price, but a plain always-on process keeps Socket Mode, needs no event-driven rewrite, and holds Postgres on the same box. The trade-off is one machine to patch and back up, and it holds the GitHub App key, so it needs the usual hardening (SSH keys only, firewall, unattended upgrades, off-box backups). Modal + Neon stays a good option if you'd rather have no server to manage: about $6 to $12 a month for Modal plus a few dollars for Neon Launch ($0.106 per CU-hour, $0.35 per GB-month; Free has 1 GB, which the event log will outgrow).

### Can we use Vercel?

**For the boxes, yes, and it may be the cheapest option. For the control plane, no.**

**Vercel Sandbox** fits the factory rules as well as Modal does, and on the free Hobby plan:

- An egress firewall with a deny-all policy and domain or IP allowlists, changeable while the sandbox runs, with **credential injection**, so the box never sees the GitHub or relay token. Available on Hobby since Aug 2026.
- Billing counts **active CPU only**; time spent waiting on the model is not charged. Hobby includes 5 active CPU-hours, 420 GB-hours of memory and 5,000 sandbox creations a month, with 10 sandboxes at once and sessions of up to **45 minutes**. When the quota runs out, creation pauses until the next cycle, with no surprise bill.
- Snapshots (kept 30 days after last use by default, or indefinitely), and a Python SDK at 1.0.
- Rough capacity (my estimate): a 15-minute box with 2 vCPUs and 4 GB at about 10% CPU uses about 0.05 CPU-hours and 1 GB-hour, so Hobby covers roughly 100 such runs a month. Test-heavy runs use more CPU. On Pro ($20 a month including $20 of usage), the same run costs about $0.03.
- The 45-minute Hobby session is under our 60-minute box limit, so on Hobby box TTL becomes 45 minutes.

**Vercel Functions** do not suit the control plane on Hobby: functions are capped at 300 seconds, cron jobs run at most **once a day**, and there are no GPUs. Python is supported, so that is not the problem. Pro raises function limits (800 seconds, per-minute cron), but at $20 a month it costs more than a VPS and still needs an event-driven rewrite.

**Decision (Ollie, 5 Dec): all local for the POC, no hosting cost.** Modal (with your $30 credit) and Vercel Sandbox are the later options for parallel or better-isolated boxes, and a Hetzner server is the later option for always-on. Each would slot in behind the same `BoxBackend` interface without changing the plans.

Sources: [Vercel Sandbox pricing and limits](https://vercel.com/docs/sandbox/pricing), [Vercel Sandbox egress firewall on Hobby](https://vercel.com/changelog/full-sandbox-egress-firewall-now-available-on-hobby-plan), [Vercel Sandbox Python SDK 1.0](https://vercel.com/changelog/vercel-sandbox-python-sdk-1-0-is-now-available), [Vercel Functions limits](https://vercel.com/docs/functions/limits), [Vercel cron limits](https://vercel.com/docs/cron-jobs/usage-and-pricing), [Hetzner 2026 price adjustment](https://docs.hetzner.com/general/infrastructure-and-availability/price-adjustment/), [Neon pricing](https://neon.com/pricing), [Fly.io pricing](https://docs.fly.io/about/pricing) (shared-cpu-1x 512 MB from $3.69 a month in US regions, but no free allowance and managed Postgres from $38), [Modal cold starts](https://modal.com/docs/guide/cold-start).

## Plans and run order

| Plan | Workstream | Starts when | Blocks |
| --- | --- | --- | --- |
| 1. Factory runtime | Orchestrator, local box backend, relay, reviewers, gate(), PR writer, protected paths | Now (Phase 1 contracts and spikes) | Plans 2, 3 capture, 4 Phase 2 |
| 2. Slack and GitHub | Accounts, conversation to spec, feedback capture | After Plan 1 Phase 1 contracts are approved | Human-signal half of Plan 3 |
| 3. Capture and memory | Event log with secret scan, extraction, guards, recall, packaging | Schema decisions now; capture after Plan 1 Phase 2 | Plan 4 Phase 2 memory arms |
| 4. Outcome gate and evals | Phase 0 memory pre-experiment, replay suite, baselines, releases, Gate 1 | Now (mine tasks, then Phase 0) | Plan 1 Phase 2 (via Phase 0), Gate 1, Plan 5 |
| 5. MVP expansion | Notion, Obsidian, research box, more reviewers, all boxes on Modal, vLLM, holdout | After Gate 1 go | MVP exit |

Suggested order: run **Plan 4 steps 1.1 and 1.2 and Phase 0** (the memory pre-experiment) alongside **Plan 1 Phase 1** (contracts and spikes). Phase 0's result decides whether Plan 1 Phase 2 builds the dev loop as planned or wraps an existing coding agent. Make Plan 3's Phase 1 decisions alongside. Plan 2 Phase 1 (accounts) can also run in parallel because it is mostly approvals. Plan 3 Phase 2 capture waits for Plan 1's box lifecycle so there are real events to capture.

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

## Open source picks

The picks below come from the [open source research](../research/open-source-landscape.md) and were confirmed by Ollie on 5 Dec (T10). I independently checked the two claims that most change the plan: LiteLLM's two malicious releases ([March, 1.82.7 and 1.82.8](https://docs.litellm.ai/blog/security-update-march-2026); [21 Oct, 1.107.0, including Docker images](https://docs.litellm.ai/blog/security-incident-oct-21-2026)), and Codex CLI dropping Chat Completions support ([openai/codex discussion 7782](https://github.com/openai/codex/discussions/7782)). The rest are the research thread's findings, which I have not re-verified.

| Finding | Change | Where |
| --- | --- | --- |
| LiteLLM had two malicious releases in 2026 and a known-exploited MCP CVE | Keep LiteLLM as the relay, but pin it by image digest, verify signatures with cosign, adopt releases only after a week, disable its MCP and custom guardrail features, and front it with a path-allowlist proxy | Plan 1 step 2.2 |
| Orchestrator should not be a hand-written queue | **Temporal**: one workflow per ticket, each box an activity, signals for waits such as your merge; the local dev server is a single binary. **DBOS** is the lighter fallback. Skip the Temporal–Agents SDK integration for now (it pins an older SDK) | Plan 1 step 1.5 |
| Codex CLI only speaks the Responses API, so it can't drive Ollama models fairly | **mini-swe-agent** is the main baseline arm (works with any model), **OpenHands CLI** a strong-scaffold arm, Codex only with hosted models. All run through **Inspect AI + inspect\_swe** | Plan 4; decision T5 |
| Task mining | **Harbor** task format. RepoLaunch dropped: it is an LLM agent, and for one repo with a lockfile a plain Dockerfile is enough (T10) | Plan 4 step 1.2 |
| Memory layer | The MKG repo has **no licence**, so we borrow its design only. Candidate extractor: the Agents SDK's sandbox Memory, running in-box, with the orchestrator gating results and mounting read-only releases. Spike **Hindsight** (MIT, pgvector) as the recall store | Plan 3 |
| Offline optimiser | **GEPA / gskill** as the single optimiser for prompts and skills, trained on **SWE-smith** synthetic tasks, with mined PRs held out as the test set | Plan 4, after Gate 1 |
| Injection classifiers | **Horizon-Labs guard** plus **Prompt Guard 2** (licence check needed). Drop ProtectAI v2 and PIGuard, which flag about 30% of tool outputs falsely. Classifiers are tripwires; the architecture is the defence | Plan 3 step 3.2, Plan 5 |
| Ollama sometimes drops tool calls silently | Add a lost-call guard to the dev loop; consider vllm-metal for local serving | Plan 1 steps 1.3a and 2.4 |
| Tracing | Replace the SDK's processors, never only add to them, so nothing is sent to OpenAI. OpenInference replaces them and feeds a local MLflow debugging view (T13); the event writer is added beside it | Plan 3 step 2.1; decision T13 |

## Response to the blind-spot audit

The [audit](../research/blind-spot-audit.md) found seven high and four medium risks. All were accepted and are folded into the plans; Ollie confirmed the changes on 5 Dec (T11). The one factual claim I checked independently is the LiteLLM advisory. It is real: CVE-2026-84377, published 1 Oct 2026, is an authenticated SSRF and provider-key exfiltration through request-body routing parameters, rated CVSS 6.5 and fixed from 1.88.6 onward on each release branch ([Corgea](https://corgea.com/advisories/vulnerabilities/CVE-2026-84377), [GitLab advisory](https://advisories.gitlab.com/pypi/litellm/CVE-2026-84377/)).

| Finding | View | Where it changed |
| --- | --- | --- |
| H1. Core hypothesis tested last | Agree | Plan 4 Phase 0: curated memory vs none on mini-swe-agent, about a week |
| H2. Gate 1 cannot answer its question | Agree on leakage and noise. On "memory will be nearly empty": fixed differently, by warming memory on the seed repo's older history (walk-forward), so volume does not depend on how much you use the factory | Plan 4 steps 1.2, 2.2, 3.1: 100+ tasks, walk-forward split, paired bootstrap rule with a stated minimum detectable effect |
| H3. CI and relay are unfenced exits | Agree. A per-box key limits the damage, but the box can still send hostile request bodies, so the relay is hardened | Plan 1 steps 2.2, 3.2, 3.4, 3.5 |
| H4. Agent can edit its own judge | Agree. The Damascus repo stays the target, with protected paths | Plan 1 step 2.6 |
| H5. Eval matrix does not fit one machine | Agree. Sweeps run overnight on the Mac over two to three weeks, one seed first (T12). Turn and token caps replace wall clock for eval runs | Plan 4 confirmed decisions, schedule and risks |
| H6. Personal or firm | Answered: personal. Contract check added; EKS, gVisor and multi-tenancy dropped | Plan 2 unresolved issues; Plan 5 |
| H7. TRUSTED labels the outcome, not the content | Agree | Plan 3 step 3.2: guards on every candidate learning from the POC on |
| M1. Recorded replay cannot test dev-agent memory | Agree | Plan 4 step 2.4: spec agent only |
| M2. Offline box breaks on Damascus's own tests | Agree | Plan 1 step 2.1: services, tool warm-up, full test run before the cut; Plan 3 step 2.2: network-blocked failure class |
| M3. Human signal thin and biased | Agree | Plan 4 step 3.2 and Plan 3 step 2.3: merged with no human commits tracked separately, time to first PR; Plan 2 turnaround question |
| M4. Secrets captured before scrubbing exists | Agree | Plan 3 step 2.1: secret scan at the event writer |
| Deferrable items | Model digests adopted now (Plan 4); trace viewer in Plan 5 step 3.3; vector dimension noted in Plan 3; multi-ticket specs stay deferred to Gate 1; OSS overlap is covered by the open source picks above |  |

## POC Gate 1 (end of Plans 1 to 4)

- The factory turns a Slack request into a reviewed PR on the Damascus repo, end to end, with every trust boundary tested by a red-team check.
- On the seed replay suite, the open-weights arm with memory on is compared with memory off, the hosted arm and the baseline agents (one seed first, more where arms disagree), with cost per solved task.
- You decide go, change course, or stop, with the numbers in front of you.
