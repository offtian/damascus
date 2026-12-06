# Planning alternatives and discussion

Moved out of `thoughts/plans/` on 6 Dec 2026 so the plans carry only what was agreed. This is a point-in-time record of options weighed, estimates and open questions. Nothing here is a requirement; where a choice was made, the plan and `docs/decisions.md` say so.

## Hosting alternatives (decided: all local, T9)

### Later alternative: Modal checked against the factory rules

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

#### Rough Modal cost (my estimates from list prices, not measured)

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

### Hosting options after the POC

Cost is the priority, so the plan takes the **cheapest path that still keeps the trust rules**. Hosting the control plane is a rounding error. The real costs are GPU hours and hosted model tokens.

#### Cheapest viable path

| Stage | Setup | Monthly cost |
| --- | --- | --- |
| 0. All local (POC start) | Orchestrator, gate(), Slack bot in Socket Mode, Postgres, relay and Ollama all on your Mac. Boxes are local containers on an internal network whose only other member is the relay. Networking can't be switched off entirely, because the box must still reach the relay | **$0** plus hosted-model tokens |
| 1. Mac + free sandbox tiers (only if evals outgrow the Mac) | As stage 0, with box fan-out on **Vercel Sandbox (Hobby, free)** or **Modal (Starter, $30 credit)**, and Modal GPUs for models too big for the Mac | **$0** inside the free tiers |
| 2. Always-on (MVP) | Control plane, Postgres and relay on a small **Hetzner VPS** (CX23, €5.49 a month from June 2026, plus VAT and IPv4). Slack stays on Socket Mode, so there is no 3-second cold-start problem. Boxes and GPUs stay on the free tiers, then pay-as-you-go | **About €6 to €10** plus usage |

Why Hetzner rather than a Modal-plus-Neon control plane: about the same price, but a plain always-on process keeps Socket Mode, needs no event-driven rewrite, and holds Postgres on the same box. The trade-off is one machine to patch and back up, and it holds the GitHub App key, so it needs the usual hardening (SSH keys only, firewall, unattended upgrades, off-box backups). Modal + Neon stays a good option if you'd rather have no server to manage: about $6 to $12 a month for Modal plus a few dollars for Neon Launch ($0.106 per CU-hour, $0.35 per GB-month; Free has 1 GB, which the event log will outgrow).

#### Can we use Vercel?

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

## Open source picks: findings behind T10

The picks below come from the [open source research](open-source-landscape.md) and were confirmed by Ollie on 5 Dec (T10). I independently checked the two claims that most change the plan: LiteLLM's two malicious releases ([March, 1.82.7 and 1.82.8](https://docs.litellm.ai/blog/security-update-march-2026); [21 Oct, 1.107.0, including Docker images](https://docs.litellm.ai/blog/security-incident-oct-21-2026)), and Codex CLI dropping Chat Completions support ([openai/codex discussion 7782](https://github.com/openai/codex/discussions/7782)). The rest are the research thread's findings, which I have not re-verified.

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

## Response to the blind-spot audit (T11)

The [audit](blind-spot-audit.md) found seven high and four medium risks. All were accepted and are folded into the plans; Ollie confirmed the changes on 5 Dec (T11). The one factual claim I checked independently is the LiteLLM advisory. It is real: CVE-2026-84377, published 1 Oct 2026, is an authenticated SSRF and provider-key exfiltration through request-body routing parameters, rated CVSS 6.5 and fixed from 1.88.6 onward on each release branch ([Corgea](https://corgea.com/advisories/vulnerabilities/CVE-2026-84377), [GitLab advisory](https://advisories.gitlab.com/pypi/litellm/CVE-2026-84377/)).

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

## Local model candidates for spike 1.3a

Results are in [box-and-tool-call-spikes.md](box-and-tool-call-spikes.md); `qwen3.6:latest` was the only candidate to pass.

**Local shortlist for the M3 Max, 64 GB** (candidates for spike 1.3a, taken from third-party roundups dated Nov 2026 and not yet verified by us):

| Candidate | Size at 4-bit | Why it is on the list |
| --- | --- | --- |
| Qwen3-Coder-30B-A3B | about 19 GB | MoE with about 3B active parameters, so the fastest of the three on Apple silicon; 256K context. First choice for the dev step if its tool calls are valid |
| Devstral 24B | about 14 GB | The only one with a published SWE-bench Verified score in those roundups (46.8%); built for coding agents |
| A 27B-class dense Qwen model (listed as Qwen3.6-27B in Ollama roundups) | about 17 GB | Dense all-rounder recommended for 64 GB Macs; slower than the MoE, possibly stronger |

By default macOS lets the GPU use about three-quarters of unified memory, so roughly 48 GB. That fits one of these models with a long context plus one or two boxes. Run one model at a time; spec and review can use the same model. Embedding model: a small local one via Ollama, picked in Plan 3 step 1.3. Nothing larger than about 35 GB runs locally, and the POC is all local, so the hosted model is the only stronger option.

## Open questions that were listed in the plans

Each is still undecided unless it says otherwise. The step that gates it is in brackets; the plan holds the gate, this holds the context.

### Plan 1
- **Local container runtime** [spike 1.3c]: Docker Desktop, OrbStack or Apple's `container`. Docker Desktop passed the network checks; the other two were not installed, so untested.
- **Baseline agents offline** [spike 1.3b]: answered, both mini-swe-agent and OpenHands CLI run with only the relay reachable (see `box-and-tool-call-spikes.md`).
- **Max send-backs per ticket** [step 3.3]: default proposed is 2.
- **CODEOWNERS on protected paths** [step 2.6]: whether to add it is open.

### Plan 2
- **Slack workspace and GitHub owner for the apps** (T8): which personal workspace and account. Phase 1 cannot start without it.
- **Who may talk to the bot** [step 1.2]: default proposed is only you, by Slack user id.
- **Slack bot framework**: the open source research recommends Bolt for Python in Socket Mode, inside the orchestrator only; not yet confirmed.
- **Turnaround the POC needs**: each round trip can take up to an hour of box time. If that is slower than doing the work yourself, usage drops and the loop starves (audit M3). Question: what time to first PR would make you use it?
- **Employment contract check** (T3, audit H6): whether IP and outside-activity terms allow a personal project in this area. A check for you, not a blocker on design work.

### Plan 3
- **Recall store: own tables or Hindsight** [before step 3.3]: spike Hindsight (MIT, pgvector), then decide. Ours must still keep provenance, releases and the outcome hook.
- **Extractor: our own or the Agents SDK's sandbox Memory** [step 3.1]: the SDK's Memory would run in the box as the candidate extractor, with the orchestrator gating its output and mounting only read-only releases.
- **Prompt Guard 2 licence** [step 3.2]: needs a licence check before use.
- **Embedding model** [step 1.3]: a small local model on Ollama, given all-local.
- **Decay rule** [step 3.6]: default proposed is unused for 30 days and not in any passing release, then archived.
- **Provenance classes** [step 1.2]: proposed TRUSTED (gate PASS plus your merge), HUMAN (your correction), UNTRUSTED (repo text, Slack paste, web).
- **Dev box memory scope** [step 3.5]: package only (proposed), or also read-only search during the ticket.

### Plan 5
- **Gate 1 outcome** may change which steps are worth doing. Phase 1 should not start before it.
- **Obsidian access path**: git-synced vault cloned read-only (proposed) vs a local plugin or MCP.
- **Notion scope**: which pages; official Notion MCP read-only vs export. The open source research found nothing to adopt off the shelf and recommends thin read-only readers over the hosted Notion MCP and community Obsidian MCPs.
- **Monthly Modal ceiling**: sets how many boxes and GPU hours the MVP can use; whether to move to the Team plan for its environment budgets.
- **Secret scanner**: the open source research recommends Betterleaks or gitleaks in offline mode; not confirmed.
- **Skills consolidation** [step 2.3]: whether consolidated skills go live automatically when a release passes, or only after you activate each one.

## Blind-spot audit: status check (6 Dec 2026)

Each finding and question in [blind-spot-audit.md](blind-spot-audit.md), checked against the current plans and `docs/decisions.md`. All were accepted on 5 Dec (T11); this records where each now lives.

| Item | Where it is reflected | State |
| --- | --- | --- |
| H1 core hypothesis tested last | Plan 4 Phase 0; PRD | Memory file drafted and mini-swe-agent runner built; the paired run is not done |
| H2 Gate 1 cannot answer its question | Plan 4 walk-forward split, steps 1.2, 2.2, 3.1 (paired bootstrap, stated MDE); PRD | In plan; not yet run |
| H3 CI and relay are unfenced exits | Plan 1 steps 2.2, 3.2, 3.4, 3.5; T14 | Relay built and tested; CI lock-down and red-team not yet built |
| H4 agent edits its own judge | Plan 1 step 2.6 and confirmed decisions; PRD; protected paths in `orchestrator.py` | Partly built: gate, scorer, workflows, conftest. Red-team suite and extractor prompts are listed but the files do not exist yet |
| H5 eval matrix does not fit one machine | Plan 4 schedule; T12; T16 | Local schedule and turn cap in place |
| H6 personal or firm | T3; Plan 2 open items | Answered: personal. The contract check is yours |
| H7 TRUSTED labels the outcome | Plan 3 confirmed decisions and step 3.2 | In plan; not yet built |
| M1 recorded replay | Plan 4 step 2.4 (spec agent only) | In plan |
| M2 offline box breaks on own tests | Plan 1 step 2.1; Plan 3 step 2.2 | In plan; box image built |
| M3 thin human signal | Plan 4 steps 3.2; Plan 3 step 2.3; Plan 2 risks | In plan. The usage rate the POC needs is still not set (Plan 2 open items) |
| M4 secrets captured before scrubbing | Plan 3 step 2.1 | In plan |
| Model digests | Plan 4 confirmed decisions, step 2.1 | In plan |
| Trace viewer | T13 (MLflow, built); Plan 5 step 3.3 | Pulled forward as a local debugging view |
| `vector(1536)` | Plan 3 note under Phase 3 | In plan |
| Multi-ticket specs | Plan overview: single-ticket only, revisit at Gate 1 | Added 6 Dec; it had been dropped from the plans |
| Rebuilding what exists | T10 and the open source picks above | Done |

Answers to the six questions:

1. Personal or firm: personal (T3). The contract check is still yours.
2. Pre-experiment: yes, Plan 4 Phase 0.
3. Target repo: keep the Damascus repo, with protected paths (Plan 1 step 2.6).
4. Memory split: yes, walk-forward; seed-repo learnings come from warming memory on the repo's older history (Plan 4 step 2.2).
5. CI trust: gate() runs its own tests in a fresh offline box; agent-branch CI gets no secrets (Plan 1 steps 3.2, 3.4).
6. Eval compute: all local on the Mac, overnight, one seed first (T9, T12). A hosted open-weights endpoint for the eval arms was **not adopted**; Modal is the later option if the schedule becomes the bottleneck. This answer had not been written down before.
