# Open-source landscape for Damascus

Dec 5, 2026 · @Ollie Tian

> **Point-in-time research, kept as written.** The picks Ollie confirmed are in decision T10 in `docs/decisions.md`; the findings behind them are in [planning-alternatives-and-discussion.md](planning-alternatives-and-discussion.md). This report was written while a production deployment on EKS was still on the table. That direction has been dropped (personal project, all local), so the EKS, Agent Sandbox, Nitro, Airflow, Datadog and production-model rows describe options that are not planned. Where this report and the plans disagree, the plans win.

The plan's direction holds: no open-source project does outcome-gated self-improvement for a coding factory, so that stays ours to build. But about ten components should be adopted instead of built, and seven findings change current decisions, led by LiteLLM's two 2026 supply-chain compromises, a durable workflow engine for the orchestrator, and Codex CLI dropping Chat Completions.

## Findings that change the plan

These seven go to the staged implementation plans first. Each is backed by a source I or a research pass opened; the strength column says how hard the evidence is.

| # | Current decision | Finding | Proposed change | Evidence strength |
| --- | --- | --- | --- | --- |
| 1 | LiteLLM proxy as the relay | LiteLLM shipped malicious releases twice in 2026: 1.82.7 and 1.82.8 in March (credential stealer via a compromised Trivy dependency), and 1.107.0 on 21 Oct, which also poisoned the `latest` and `main-stable` Docker tags for about two hours and targeted proxy DB credentials and cloud keys. A KEV-listed CVE in its MCP stdio feature was exploited in the wild ([LiteLLM incident post](https://docs.litellm.ai/blog/security-incident-oct-21-2026), [oss-security](https://openwall.com/lists/oss-security/2026/03/25/5), [The Hacker News](https://thehackernews.com/2026/06/litellm-vulnerability-chain-lets-low.html)) | Keep LiteLLM, but treat it as hostile supply chain: digest-pinned, cosign-verified image mirrored to ECR, at least a week behind release, no IAM role, MCP and custom-code guardrails off, admin API on its own listener, and a front proxy (Envoy or agentgateway) that lets boxes reach only `/v1/chat/completions` and `/v1/embeddings`. Keep a tested Bifrost config as break-glass | Strong: vendor post plus independent coverage |
| 2 | SQS + K8s jobs + Airflow for orchestration | Per-ticket work waits hours to days on human merges and loops on send-backs. Temporal gives signals, durable timers, retries and replayable history; its OpenAI Agents SDK integration is GA but pins `openai-agents<0.25` | Run the plain-code orchestrator as one Temporal workflow per ticket; each box is one activity with a 60-minute timeout. Keep the Agents SDK loop inside the box as a plain process, without the Temporal integration for now. Airflow only for nightly evals and consolidation | Strong on fit; the pin lag is verified on PyPI |
| 3 | Codex-style CLI as the baseline arm | Codex CLI removed `wire_api = "chat"`; it now speaks only the Responses API, including for Ollama ([Codex discussion #7782](https://github.com/openai/codex/discussions/7782)). Against open models it would compare two API translation paths, not two agents | Make mini-swe-agent (MIT, bash-only, LiteLLM Chat Completions) the primary baseline for open models. Keep Codex as a hosted-model arm, run through `inspect_swe` with web search disabled | Strong: source code and maintainer discussion |
| 4 | gVisor on EKS for prod boxes | gVisor does not run on EKS Auto Mode. AWS launched Nitro Sandboxes on 9 Nov 2026: a per-pod Nitro microVM via `runtimeClassName: isolated-sandbox`, no extra charge, named by AWS as an Agent Sandbox runtime ([AWS blog](https://aws.amazon.com/blogs/containers/aws-nitro-sandboxes-hardware-enforced-workload-isolation-on-amazon-eks/)). Caveats: four weeks old, no GPUs, needs Kubernetes 1.36+ and Pod Identity | Keep Agent Sandbox. Make RuntimeClass a template value and benchmark Nitro against gVisor on clone, install and test workloads before committing | Strong on facts; maturity is the open risk |
| 5 | Learnings store built from scratch on Postgres | No library does extraction, consolidation, recall and outcome gating together. But the SDK's own sandbox `Memory` does in-box extraction and consolidation, and Hindsight (MIT, Postgres + pgvector, OpenAI Agents SDK integration) does fact retention and recall | Use SDK `Memory` inside boxes as the candidate extractor; the orchestrator gates its output and mounts a read-only memory release into each new box. Spike Hindsight for one to two weeks as the recall store behind a thin interface. Keep gate, provenance, release and outcome tables our own | Medium: features verified from docs, not yet tested by us |
| 6 | Replay suite from merged PRs only | GEPA's gskill learns per-repo SKILL.md files from tasks SWE-smith synthesises from the repo's own commits: mini-swe-agent on gpt-5-mini went from 24% to 93% on one repo in under 300 rollouts ([GEPA blog](https://gepa-ai.github.io/gepa/blog/2026/02/18/automatically-learning-skills-for-coding-agents)). A young repo has too few merged PRs to drive an optimiser | Add SWE-smith-style synthetic tasks as the optimiser's training set; keep mined merged PRs as the held-out promotion gate. Adopt GEPA as the single offline optimiser | Medium: vendor-reported numbers |
| 7 | Two open injection classifiers as a guard | An independent re-evaluation ([arXiv 2610.03448](https://arxiv.org/pdf/2610.03448)) found the usual picks fail on agent tool outputs: ProtectAI v2 caught 0.5% of AgentDojo attacks with about 30% false positives, PIGuard 2.1% with 29.5%. Horizon-Labs guard (Apache-2.0) caught 82.2% at 0% benign false positives; Prompt Guard 2 caught 69.4% but carries the Llama 4 licence. Adaptive attacks beat every classifier over 90% of the time | Use Horizon-Labs plus Prompt Guard 2 (if legal clears it) as tripwires and telemetry, not the boundary. The offline box, single writer and deterministic gate are the real defence. Measure false positives on our own Notion, Obsidian and README corpus first | Strong: peer research, one paper |

Three smaller corrections: install the custom trace processor with `set_trace_processors()`, never `add_trace_processor()`, or spans still go to OpenAI. Do not adopt TensorZero: it was archived on 12 June 2026. And the neo4j-labs meta-knowledge-graph repo has no licence file, so borrow its design but copy no code.

## What this means for the all-local Mac POC

The POC runs entirely on an M3 Max with 64 GB: Docker boxes, local Postgres, a local model server, hosted tokens only. The EKS choices above apply from MVP; for the POC:

- Boxes: the SDK Docker client, but on an internal-only Docker network whose only peer is the LiteLLM container, not `network_mode="none"`, which would also cut the relay. The orchestrator switches the box from the setup network to the internal one.
- Models: Qwen3.8-27B at Q4 (about 17 GB) leaves room for Postgres, LiteLLM and a 9B extractor in 64 GB. Try vllm-metal before Ollama; if Ollama stays, add the lost-tool-call guard on day one.
- Orchestrator: Temporal's single-binary dev server (`temporal server start-dev`) costs nothing to run locally, so the workflow code is production-shaped from the start. DBOS on the same local Postgres is the lighter alternative.
- Evals: Inspect AI with its Docker sandbox and `inspect_swe` arms runs locally; overnight open-weights runs fit the existing plan.
- LiteLLM: pin by digest even locally, since the October compromise poisoned Docker tags.

## Recommended stack at a glance

Adopt means take the project as a dependency; build means our own code, usually thin. Licences and dates were checked on 5 Dec 2026.

| Component | Adopt | Licence | Build ourselves | Avoid |
| --- | --- | --- | --- | --- |
| Agent loop | OpenAI Agents SDK 0.26.2+ (unchanged) | MIT | Recall injection, tool wrappers, trace processor | Embedding OpenHands SDK as the loop |
| Orchestrator runtime | Temporal (self-hosted on EKS or Temporal Cloud) | MIT | Workflow per ticket, gate(), GitHub writes | Restate (BUSL), Inngest (SSPL) |
| In-box memory extraction | SDK sandbox `Memory` | MIT | Gate and release publishing | Mem0 as source of truth |
| Recall store | Hindsight (spike first) | MIT | Gate, provenance, outcome and release tables | Cognee, Graphiti, MemOS, Letta |
| Optimiser | GEPA `optimize_anything` and gskill; DSPy for judge and extraction prompts | MIT | Fitness function from replay and gate | TextGrad, DGM, SICA, OpenEvolve |
| Skill format | Agent Skills (SKILL.md) | Apache-2.0 | Postgres storage, release materialisation | Custom skill format |
| Sandbox | Agent Sandbox v1.0.x; RuntimeClass gVisor or Nitro `isolated-sandbox` | Apache-2.0 | Box recipes, two-phase egress switch | Daytona OSS (frozen), bespoke Firecracker |
| Egress | Plain NetworkPolicy for dev boxes; Cilium FQDN policy for research boxes | Apache-2.0 | Policy swap after setup | kindnet on laptops (ignores NetworkPolicy) |
| Injection guards | Horizon-Labs guard; Prompt Guard 2 if legal clears it | Apache-2.0; Llama 4 Community | Corpus false-positive test | ProtectAI v2, PIGuard |
| Secret scanning | Betterleaks or gitleaks, offline mode; GitHub push protection | MIT | Two-way scan hook | TruffleHog in boxes (AGPL, needs egress) |
| Eval runner | Inspect AI + `inspect_swe` + k8s sandbox | MIT | Agents SDK solver, Postgres loader | promptfoo (OpenAI-owned), SaaS evals |
| Task format and env build | Harbor task directories; RepoLaunch per repo snapshot | Apache-2.0; MIT | PR miner, oracle validation | SWE-Factory (non-commercial licence) |
| Model relay | LiteLLM, hardened (finding 1) | MIT core | Key minting and revocation from orchestrator | TensorZero (archived), Portkey (stalled) |
| Tracing | SDK processor to Postgres; OpenInference to OTel Collector to Datadog | MIT; Apache-2.0 | Span schema | Langfuse, Opik, MLflow as extra stores |
| Slack | Bolt for Python, Socket Mode, agent threads and streaming | MIT | Thread to spec flow | Slack MCP server (acts as a user) |
| GitHub | github-mcp-server read-only for workers; REST from orchestrator | MIT | Writer service | MCP for writes |
| Notion and Obsidian | None off the shelf | n/a | Thin read-only readers in research boxes | Notion hosted MCP, community Obsidian MCPs |
| Baseline arms | mini-swe-agent (primary), OpenHands CLI, Codex CLI (hosted only) | MIT; MIT; Apache-2.0 | Arm configs | Crush (FSL), Aider (slowing) |

## Memory and self-learning layers

Build the loop on MKG's design, but take the plumbing: SDK `Memory` as the in-box extractor and Hindsight as the candidate recall store. Gate decisions, provenance, memory releases and outcome scores stay in our own tables, because no library models them and they are the part that makes the loop self-improving.

| Project | Licence | Latest | Verdict | Why |
| --- | --- | --- | --- | --- |
| [Hindsight](https://github.com/vectorize-io/hindsight) | MIT | hindsight-api 1.3.1, 2 Dec 2026 | Adopt after a spike | Only permissive option on Postgres + pgvector with an OpenAI Agents SDK integration. Retain, recall, reflect; background consolidation into evidence-backed observations. On the Thoughtworks Radar. Single-vendor, so wrap it behind a `MemoryStore` interface |
| [OpenAI Agents SDK sandbox Memory](https://openai.github.io/openai-agents-python/sandbox/memory/) | MIT | Since v0.14.0 | Adopt as in-box extractor | Extraction then consolidation into `MEMORY.md` and a `skills/` folder; read-only mode with `generate=None`. Files only, no gating. Not yet confirmed on the Chat Completions path: test it with Ollama first |
| [Mem0](https://github.com/mem0ai/mem0) | Apache-2.0 | 2.2.1, Sep 2026 | Borrow ideas | pgvector supported, but extraction is now add-only (nothing superseded), which fights our contradiction gate. Best benchmark numbers and graph memory are on the paid platform |
| [Graphiti / Zep](https://github.com/getzep/graphiti) | Apache-2.0 | 0.32.1, Nov 2026 | Borrow ideas | No Postgres backend. Borrow bi-temporal `valid_at` and `invalid_at` windows for superseded learnings |
| [Cognee](https://github.com/topoteretes/cognee) | Apache-2.0 | 1.6.12, Dec 2026 | Avoid | Postgres graph mode is labelled a demo; the production version is a licensed product |
| [Letta](https://github.com/letta-ai/letta) | Apache-2.0 | Python server archived | Avoid as library | Development moved to `letta-code`, a TypeScript harness. Borrow sleep-time consolidation and git-versioned memory |
| [MemOS](https://github.com/MemTensor/MemOS), [Supermemory](https://github.com/supermemoryai/supermemory), [MIRIX](https://github.com/Mirix-AI/MIRIX), [Memobase](https://github.com/memodb-io/memobase) | Apache-2.0 or MIT | Mixed | Avoid | No Postgres, enterprise split, or stalling releases |
| [LangMem](https://github.com/langchain-ai/langmem), [A-MEM](https://github.com/agiresearch/A-mem) | MIT | Pre-1.0, research | Borrow ideas | LangMem's procedural prompt optimiser; A-MEM's linking of neighbouring notes |
| [neo4j-labs/meta-knowledge-graph](https://github.com/neo4j-labs/meta-knowledge-graph) | None (no licence file) | Last push 7 Nov 2026 | Borrow design only | Unlicensed code is all rights reserved. Reference for error-to-fix learnings, safety-then-consistency gate, keep-both on ambiguity |

How the pieces fit: SDK `Memory` runs inside the dev box and writes candidate learnings to its workspace. The orchestrator collects them as untrusted, runs the safety, consistency and outcome gates, and publishes a versioned read-only release that the next box mounts. Rollback is mounting release N-1. That matches the factory's single-writer rule without new trust boundaries.

## Prompt and skill optimisation

Use GEPA as the one offline optimiser for three targets: the extraction prompt, worker instructions and per-repo SKILL.md bundles. Fitness is the replay score (hidden PR tests plus gate() pass) minus cost; send-back reasons and reviewer verdicts are the text feedback its reflection step reads. Nothing it produces goes live except through the memory-release gate.

| Approach | Licence | Latest | Verdict | Role here |
| --- | --- | --- | --- | --- |
| [GEPA](https://github.com/gepa-ai/gepa) `optimize_anything` and [gskill](https://gepa-ai.github.io/gepa/blog/2026/02/18/automatically-learning-skills-for-coding-agents) | MIT | 0.1.4, Jul 2026 | Adopt | Reflective, Pareto search over any text using full traces. Budget about 300 replay rollouts per target. gskill already chains SWE-smith task synthesis to SKILL.md output |
| [DSPy](https://github.com/stanfordnlp/dspy) (GEPA, MIPROv2, SIMBA) | MIT | 3.5.0, Nov 2026 | Adopt narrowly | Only for single-call steps: the extraction prompt and the safety and consistency judges, tuned on a labelled set of kept and rejected learnings. Do not port the agent loop |
| [Agent Skills](https://github.com/agentskills/agentskills) (SKILL.md) | Apache-2.0 | Open spec | Adopt as format | Used by Claude Code, Codex, Letta Code and GEPA. Store in Postgres, materialise each release as folders, so the Codex arm gets the same skills and arms stay fair |
| [ACE](https://arxiv.org/abs/2510.04618) (Agentic Context Engineering) | Apache-2.0 (Kayba implementation) | 0.13.0, Sep 2026 | Borrow ideas | Itemised delta edits to a skillbook instead of rewrites, which avoids context collapse. Use for the consolidation step; gate each delta |
| [ReasoningBank](https://github.com/google-research/reasoning-bank), Training-Free GRPO | Apache-2.0; custom Tencent licence | Research code | Borrow ideas | Distil strategies from failures as well as successes, contrasting rollouts on the same task. Fits send-backs as negative examples |
| OpenAI self-evolving agents cookbook | MIT | Reference | Borrow ideas | Confirms versioned prompts, grader mix and rollback; warns optimisation often fails and needs human approval |
| TensorZero optimisation recipes | Apache-2.0 | Archived Jun 2026 | Avoid | Copy its inference-to-feedback schema only (see tracing) |
| TextGrad, Darwin Godel Machine, SICA, OpenEvolve | MIT or Apache-2.0 | Dormant or research | Avoid | Self-rewriting code is expensive and has documented benchmark gaming; OpenEvolve targets numeric fitness, not prompts |

Online candidate generation (ACE-style deltas, ReasoningBank-style contrasts) can run continuously, but its output is only ever a candidate. Promotion stays offline, eval-gated and, for the first releases, human-approved.

## Coding agents and baseline arms

Keep our own coding loop on the OpenAI Agents SDK; nothing found justifies replacing it. Embedding the OpenHands SDK would bring a second event model, a second pinned LiteLLM and its own tracing, and leave the memory hooks partly outside our control. Instead, copy three OpenHands ideas into our loop and run the best OSS agents as eval arms.

Ideas to copy from OpenHands: a prompt-based tool-calling fallback for open models without reliable native function calling, context condensation for long runs, and a per-action risk analyser with a confirmation policy.

| Agent | Licence | Latest | Verdict | Notes |
| --- | --- | --- | --- | --- |
| [mini-swe-agent](https://github.com/SWE-agent/mini-swe-agent) | MIT | 2.4.6; pushed Nov 2026 | Adopt: primary baseline | Bash only, no tool-calling API needed, LiteLLM Chat Completions straight to our relay, each action a subprocess so it runs in the offline box. Reference harness for SWE-bench bash-only. Measures model plus memory with the least scaffold noise |
| [OpenHands CLI](https://github.com/OpenHands/OpenHands-CLI) and [Software Agent SDK](https://github.com/OpenHands/software-agent-sdk) | MIT | SDK 1.66.0, 2 Dec 2026 | Adopt as strong-scaffold arm; borrow ideas | `--headless --json` mode. SDK hard-pins `litellm<1.109`, another reason not to embed it |
| [Codex CLI](https://github.com/openai/codex) | Apache-2.0 | 0.174.0, 4 Dec 2026 | Adopt for hosted models only | Responses API only now (finding 3). Releases every few days, so pin. Disable its web search, which otherwise works even with no sandbox network |
| [Qwen Code](https://github.com/QwenLM/qwen-code) | Apache-2.0 | 0.29.4, 4 Dec 2026 | Optional arm | Headless `qwen -p`, tuned for Qwen models; useful if production runs a Qwen coder |
| [OpenCode](https://github.com/anomalyco/opencode) | MIT | 1.19.6, Nov 2026 | Borrow ideas | Local server had an RCE (CVE-2026-22812). Its web search cannot be turned off under Inspect |
| [Robin, formerly Open SWE](https://github.com/langchain-ai/open-swe) | MIT | Pushed Nov 2026 | Borrow ideas | Closest prior art: Slack and GitHub triggers, per-thread sandboxes, review agents that learn repo review preferences, CI baby-sitting. Its sandboxes hold installation-wide GitHub access and network, the opposite of our factory. Needs LangSmith-managed Deep Agents; not accepting contributions |
| [Goose](https://github.com/aaif-goose/goose), [Cline](https://github.com/cline/cline), [Kilo Code](https://github.com/Kilo-Org/kilocode) | Apache-2.0 or MIT | Active | Avoid | Rust or TypeScript, IDE-first or general-purpose |
| [Crush](https://github.com/charmbracelet/crush) | FSL-1.1-MIT | Active | Avoid | Not an OSI licence yet |
| [Aider](https://github.com/Aider-AI/aider), SWE-agent, Moatless, Agentless, Sweep | Apache-2.0 or MIT | Slowing or stale | Avoid | SWE-agent's own team says default to mini; Agentless's localise, repair, test-select pipeline is worth reading |

## Orchestration and durable execution

Build the orchestrator on Temporal. With a queue plus jobs we would hand-write a state machine, idempotency keys, retry and timeout bookkeeping, and a way to resume when a merge arrives days later. Temporal gives all of that plus a replayable history we can mine for reward events.

One workflow per ticket runs the factory chain: Slack request, spec, dev box, gate(), review boxes, send-back loop, PR, then a signal plus timer waiting on the human merge, then CI or change-request reward events. Workflows and activities run outside the boxes and alone hold the GitHub App credentials, which keeps the single-writer rule enforceable. Each box is one activity that creates the sandbox, heartbeats and collects the artefact; the box itself never talks to Temporal.

| Engine | Licence | Latest | Verdict | Trade-off |
| --- | --- | --- | --- | --- |
| [Temporal](https://github.com/temporalio/temporal) | MIT | Python SDK 1.37.0, Nov 2026 | Adopt | Most mature signals, timers and replay. Costs a cluster (Postgres-backed is fine) or Temporal Cloud, plus determinism rules to learn. Its [OpenAI Agents SDK integration](https://docs.temporal.io/develop/python/integrations/openai-agents) 2.0.0 is GA but pins `openai-agents<0.25` and its sandbox support is pre-release, so skip it for the inner loop for now |
| [DBOS](https://github.com/dbos-inc/dbos-transact-py) | MIT | 3.7.0, Nov 2026 | Runner-up | Durable workflows as a library on the Postgres we already run: no new cluster, lowest ops. Smaller ecosystem; its Agents SDK integration is beta and stale since Feb 2026 |
| [Hatchet](https://github.com/hatchet-dev/hatchet) | MIT | 2.0.2, Dec 2026 | Borrow ideas | Good Postgres-backed fan-out, weaker workflow semantics |
| Airflow 3 | Apache-2.0 | 3.4.0, Nov 2026 | Keep for batch only | Nightly replay evals, consolidation and learnings ETL. Not for thousands of event-driven, long-waiting tickets |
| [Restate](https://github.com/restatedev/restate), [Inngest](https://github.com/inngest/inngest) | BUSL-1.1; SSPL | Active | Avoid | Licences |
| Prefect | Apache-2.0 | 3.9.6 | Avoid | Pipeline-oriented; weak pause and resume |

If one fewer stateful service matters more than maturity for the POC, start on DBOS and keep the workflow code engine-agnostic. My recommendation is Temporal from the start, since the merge-wait and send-back loops are the core of the factory.

## Sandboxing

Agent Sandbox is still the right control plane. It reached v1.0.0 on 28 Aug 2026 with a stable `v1beta1` API, ships weekly patches (v1.0.12 on 20 Nov), and has warm pools plus a Python client with TTL and suspend that fits one-hour boxes. The open choice is the runtime underneath it on EKS.

| Option | Licence | Status | Verdict | Trade-off |
| --- | --- | --- | --- | --- |
| [Agent Sandbox](https://github.com/kubernetes-sigs/agent-sandbox) | Apache-2.0 | v1.0.12, 20 Nov 2026 | Adopt | Pin it; weekly releases. An OpenAI Agents SDK client integration ([PR #1388](https://github.com/kubernetes-sigs/agent-sandbox/pull/1388)) was approved in Sept; merge not confirmed. Fallback is the SDK's documented custom-provider contract |
| [AWS Nitro Sandboxes](https://aws.amazon.com/blogs/containers/aws-nitro-sandboxes-hardware-enforced-workload-isolation-on-amazon-eks/) (`isolated-sandbox`) | AWS feature, no extra charge | Launched 9 Nov 2026 | Benchmark first | Per-pod Nitro microVM, no shim to maintain, works on Auto Mode. Needs Kubernetes 1.36+ and Pod Identity; SMT halves usable vCPUs on x86; isolation is one-directional against a compromised node ([InfoQ](https://infoq.com/news/2026/11/aws-nitro-sandboxes-eks)) |
| gVisor | Apache-2.0 | Mature | Adopt for laptops and standard EKS | Not supported on EKS Auto Mode; needs a Karpenter NodePool with AL2023 user data ([awslabs ai-on-eks](https://awslabs.github.io/ai-on-eks/ko/docs/infra/agents/agent-sandbox)) |
| OpenAI SDK Docker client | MIT | Current | Dev inner loop only | Only `network_mode="none"`; cannot express relay-only egress. Use an internal Docker network with LiteLLM as the only peer |
| Kata + Firecracker on EKS | Apache-2.0 | Self-managed nodes only | Avoid for now | Superseded on EKS by Nitro |
| Daytona OSS | AGPL-3.0 | Frozen at v0.190.0 since Jun 2026 | Avoid | Core development went private |
| E2B, Modal, Docker Sandboxes, microsandbox | Mixed | Active | Avoid for prod | Code leaves the VPC or semantics differ from Kubernetes. Borrow Docker Sandboxes' host-side secret-injecting proxy idea |

Laptop POC that matches prod semantics: kind with Cilium (kindnet silently ignores NetworkPolicy, so the box would look offline without being offline), gVisor in the kind node, Agent Sandbox with a small warm pool, LiteLLM as an in-cluster Service pointing at the host model server, and a NetworkPolicy that allows only DNS and the LiteLLM Service after setup. Pre-pull images, because image pulls happen on the node outside pod egress policy. The orchestrator, never the box, flips the policy from setup to offline.

## Prompt-injection and secret guards

Architecture is the defence; classifiers are tripwires. Under adaptive attack, PromptGuard and Model Armor were bypassed over 90% of the time and spotlighting over 95%, while deterministic out-of-band designs held up far better: Progent had 2.6% attack success ([arXiv 2606.26479](https://arxiv.org/html/2606.26479v1)). The factory's offline box, plain-code single writer, deterministic gate and human merge already implement the CaMeL and FIDES ideas.

Detection on AgentDojo tool outputs at a fixed 1% false-positive budget, from the independent re-evaluation [arXiv 2610.03448](https://arxiv.org/pdf/2610.03448):

| Detector | Licence | Attacks caught | Benign tool outputs flagged | Verdict |
| --- | --- | --- | --- | --- |
| [Horizon-Labs prompt-injection-guard-base](https://huggingface.co/Horizon-Labs/prompt-injection-guard-base) | Apache-2.0, ungated | 82.2% | 0.0% | Adopt as classifier 1; its own card admits 47.5% false positives on terse tool status lines, so route logs around it |
| [Llama Prompt Guard 2 86M](https://huggingface.co/meta-llama/Llama-Prompt-Guard-2-86M) | Llama 4 Community (gated, attribution, AUP) | 69.4% | 0.6% | Adopt as classifier 2 if legal clears the licence; otherwise Granite Guardian or gpt-oss-safeguard on flagged items only |
| [PIGuard](https://huggingface.co/leolee99/PIGuard) | MIT | 2.1% | 29.5% | Avoid as a gate |
| ProtectAI deberta-v3 v2 | Apache-2.0 | 0.5% | 30.1% | Avoid |

Before adopting either classifier, measure false positives on our own Notion pages, Obsidian notes, READMEs and code at a 1% budget. Strip markup first: it cut README false positives two to four times in the paper. Qwen3Guard covers jailbreaks, not injection. IBM's Granite 4.1 LLMON preview is a model trained to resist injection, worth adding to the model eval matrix rather than the guard layer.

Secrets: run [Betterleaks](https://appsecsanta.com/secret-scanning-tools) (MIT, by the original gitleaks author, drop-in for gitleaks configs) or gitleaks both ways in the orchestrator, with network verification off. Turn on GitHub push protection on the target repo as the backstop. Avoid TruffleHog inside boxes: AGPL, and its verification needs egress. For MVP, Snyk agent-scan (formerly Invariant mcp-scan) can check MCP servers for tool poisoning.

## Evals and replay

Adopt Inspect AI as the eval runner and Harbor's task directory as the replay task format, instead of building either. Inspect gives tasks, solvers, scorers, epochs for seeds, Docker and Kubernetes sandboxes, and logs that load into pandas and then Postgres. `inspect_swe` already wraps Codex CLI, OpenCode and mini-swe-agent as Inspect agents with model calls proxied back through Inspect, so any model works.

The pipeline from a merged PR to a gated release:

1. Build the environment once per repo snapshot with [RepoLaunch](https://github.com/microsoft/RepoLaunch) (MIT, LiteLLM-native, from SWE-bench-Live). Freeze its Dockerfile, test command and log parser, and reuse the image across commits.
2. Mine each merged PR into a [Harbor](https://harborframework.com) task: `instruction.md` is the issue, `tests/test.sh` applies the PR's test patch and checks FAIL\_TO\_PASS and PASS\_TO\_PASS, `solution/` is the merged diff. SWE-rebench V2.1 ships 21,272 tasks in this format.
3. Admit a task only if the oracle solution passes and an empty patch fails.
4. Add SWE-smith synthetic tasks as the optimiser's training set; mined PRs stay held out.
5. Run arms in Inspect: our Agents SDK loop as a custom solver, mini-swe-agent, OpenHands CLI, and Codex for hosted models, keyed by memory release and model, k epochs each, k8s sandbox with the chosen RuntimeClass on EKS.
6. Load one row per sample into Postgres: arm, memory release, model, CLI, seed, task, score, cost, tokens, trace id.

| Tool | Licence | Latest | Verdict | Note |
| --- | --- | --- | --- | --- |
| [Inspect AI](https://github.com/UKGovernmentBEIS/inspect_ai) | MIT | 0.3.295, 4 Dec 2026 | Adopt | UK AISI; near-daily releases on a 0.x API, so pin |
| [inspect\_swe](https://github.com/meridianlabs-ai/inspect_swe) | MIT | 0.3.4, 1 Dec 2026 | Adopt | Baseline arms ready-made; agent transcripts are self-reported |
| inspect\_k8s\_sandbox | Licence not verified | 0.14.0, Oct 2026 | Adopt for EKS | Helm per sample adds start-up overhead |
| [Harbor](https://harborframework.com) | Apache-2.0 | 0.28.0, 3 Dec 2026 | Adopt the format | Official Terminal-Bench 2.0 harness; runner optional |
| [RepoLaunch](https://github.com/microsoft/RepoLaunch) | MIT | 1.4.3, Sep 2026 | Adopt | Reports 98% build success and 82% lower model cost by reusing one build per repo |
| [SWE-bench harness](https://github.com/SWE-bench/SWE-bench) | MIT | 5.0.2, Aug 2026 | Borrow | The hidden-test grading contract and log parsers |
| [SWE-rebench V2](https://github.com/SWE-rebench/SWE-rebench-V2) | No licence file | n/a | Borrow ideas only | Mining filters, clarity scoring, log-parser prompts; reimplement, do not vendor |
| [SWE-smith](https://github.com/SWE-bench/SWE-smith) | MIT | 0.0.9, Feb 2026 | Borrow | Synthetic bug injection for training tasks |
| SWE-Factory | Non-commercial AGPL; commercial licence needed | n/a | Avoid | Licence |
| promptfoo | MIT | 0.127.0 | Avoid for core | Acquired by OpenAI in Mar 2026; Node and YAML-centric |
| DeepEval | Apache-2.0 | 4.3.7 | Borrow | Judge rubrics for spec and standards reviews |

Statistics: pair every arm on the same task ids, average epochs within a task first, then compare per-task differences with an exact McNemar or sign test for resolved or not, and a paired bootstrap for continuous scores (scipy and statsmodels). Cluster errors by repo. With 50 to 100 tasks, expect to detect only swings of 10 to 15 points, so gate releases on non-inferiority within a preset margin rather than on p < 0.05.

## Tracing, observability and model gateway

Keep LiteLLM as the relay, hardened per finding 1. Its free tier covers exactly what the plan uses: virtual keys, teams, spend tracking, budgets, rate limits, fallbacks and Prometheus. SSO, JWT auth, audit logs, secret managers and key rotation are enterprise-only, so mint and revoke per-box keys from the orchestrator through the admin API and keep provider keys in Kubernetes secrets. Key TTL in the free tier was not explicitly verified.

Tracing: install our Postgres exporter with `set_trace_processors()`, with redaction inside that exporter, because processors run independently and a failed redactor does not stop the others. Emit OTel once through the OpenInference instrumentor to an OTel Collector, and fan out to Datadog, which now ingests OTel GenAI 1.37+ and OpenInference spans natively over OTLP when `dd_llmobs_enabled=true` is set ([Datadog docs](https://docs.datadoghq.com/llm_observability/instrument/otel_instrumentation.md)). The OTel GenAI conventions moved to their own repo and are still in Development status with breaking renames, so store spans in our own schema and map at export.

| Project | Licence | Latest | Verdict | Note |
| --- | --- | --- | --- | --- |
| LiteLLM proxy | MIT except `enterprise/` | 1.112.2, 4 Dec 2026 | Adopt, hardened | Two supply-chain compromises and a KEV-listed CVE in 2026 |
| [Bifrost](https://github.com/maximhq/bifrost) | Apache-2.0 | v2.8.0, 2 Dec 2026 | Break-glass fallback | Virtual keys and budgets are open source; guardrails and clustering are enterprise |
| [agentgateway](https://github.com/agentgateway/agentgateway), Envoy AI Gateway | Apache-2.0 | Active | Use as the front proxy | Path allowlist and hosted-tool stripping in front of LiteLLM |
| [TensorZero](https://github.com/tensorzero/tensorzero) | Apache-2.0 | Archived 12 Jun 2026 | Avoid | Copy its schema: inference rows keyed by trace, memory release, model and variant; feedback rows by metric and source (review, gate, CI, merge); experiment assignment. Three Postgres tables |
| Portkey gateway | MIT | 1.15.2, Jan 2026 | Avoid | Acquired by Palo Alto Networks; open-source cadence stalled |
| OpenInference openai-agents instrumentor | Apache-2.0 | 2.9.0, 3 Dec 2026 | Adopt | OTel emitter for Datadog |
| Arize Phoenix | Elastic-2.0 | 22.1.0, Nov 2026 | Optional dev viewer | Fine for internal use; not OSI |
| Langfuse | MIT core plus `ee/` | Dec 2026 | Avoid | Acquired by ClickHouse; self-host needs Postgres, ClickHouse, Redis and MinIO, duplicating Datadog |
| Opik, MLflow 3, OpenLLMetry, OpenLIT, Laminar | Apache-2.0 | Active | Avoid | Duplicate stores; Traceloop joined ServiceNow |

## Slack, GitHub, Notion and Obsidian integrations

Adopt MCP only where the vendor maintains the server and it has a real read-only mode, which today means GitHub's. Slack, Notion and Obsidian go through first-party SDKs or thin readers we own.

| System | Adopt | Verdict | Why |
| --- | --- | --- | --- |
| Slack | [Bolt for Python](https://github.com/slackapi/bolt-python) v1.31.0 (4 Dec 2026), Socket Mode, agent threads, `chat.startStream` streaming | Adopt, in the orchestrator only | The official [Slack MCP server](https://docs.slack.dev/ai/slack-mcp-server.md) (GA Feb 2026) uses user tokens, so the agent would act as a person: wrong identity for a bot. Slack text passes through the injection guards |
| GitHub reads | [github-mcp-server](https://github.com/github/github-mcp-server) v2.0.2 (MIT), local, `--read-only`, `--tools` allowlist, lockdown mode | Adopt for workers | Short-lived GitHub App token scoped to one repo. Never pair an untrusted-read tool with a write tool in one agent: that is how the 2025 public-issue exfiltration attack worked |
| GitHub writes | Plain REST from the orchestrator, separate GitHub App with contents and pull\_requests write | Build | Keeps the single-writer rule; installation tokens last an hour, matching box lifetime |
| Notion | Thin read-only reader on the REST API with a read-content integration, in a research box | Build (about 200 lines) | Hosted Notion MCP needs browser OAuth with rotating refresh tokens and has no read-only scope; the open-source [notion-mcp-server](https://github.com/makenotion/notion-mcp-server) is "not actively monitored" |
| Obsidian | Git-synced vault, or [Obsidian Headless](https://obsidian.md/help/sync/headless) pull-only sync (needs a Sync subscription), parsed as Markdown in a research box | Build | The official Obsidian CLI (GA Feb 2026) remote-controls the desktop app and has an `eval` command that runs arbitrary JavaScript. Community MCP servers are single-maintainer and need the app running |

OpenAI Agents SDK MCP client caveats ([docs](https://openai.github.io/openai-agents-python/mcp)): tools not named in `require_approval` run without approval, including tools a server adds later, and the approval callable does not see arguments. Pin `openai-agents>=0.26.2`, which fixes a rejected-call bypass, use static `tool_filter` allowlists with `cache_tools_list=True`, pin server versions and hash tool descriptions, failing closed on change, and do argument-level approval in our own wrapper. Build any thin MCP servers to the stateless [2026-07-28 MCP spec](https://modelcontextprotocol.io/specification/2026-07-28/changelog.md), which drops the session handshake and suits Kubernetes.

## Open-weights coding models and serving

Shortlist below, but rank by our own replay suite: independent runs land well below vendor numbers, and new releases now report SWE-bench Pro and Terminal-Bench rather than SWE-bench Verified. Scores here are mostly vendor-reported via aggregators and are the least verified part of this doc.

| Role | Model | Licence | Size | Why |
| --- | --- | --- | --- | --- |
| Laptop dev default | Qwen3.8-27B | Apache-2.0 | 27B dense, 262K context | About 17 GB at Q4; fits a 32 GB+ Mac or one H100 at BF16. Vendor reports SWE-bench Pro 61.7; independent agentic scores are far lower |
| Second dev family | Devstral Small 2 | Apache-2.0 | 24B, 256K | Different family for diversity; [Mistral](https://mistral.ai/news/devstral-2-vibe-cli/) reports SWE-bench Verified 68.0 |
| Prod coding, 8x H100 | [GLM-5.3-Flash](https://huggingface.co/zai-org/GLM-5.3-Flash) | MIT | 320B total, 18B active | Clean licence, FP8 fits 8x H100; head-to-head against Qwen3.5-397B-A17B on our suite |
| Prod coding alternative | Qwen3.5-397B-A17B | Apache-2.0 | 397B, 17B active | Top open model on BFCL v4 tool calling (0.729, self-reported) |
| Worker and extractor | Qwen3.5-9B, then Qwen3.5-35B-A3B | Apache-2.0 | 9B; 35B with 3B active | Use structured outputs or guided JSON rather than free-form tool calls |
| Hosted ceiling baselines | GLM-5.3 (753B), Kimi K3 (2.8T) | Custom; internal use allowed | Too large to self-host | Open-model ceiling arms through the relay |

Licences to keep off the allowlist until legal reviews them: MiniMax M3 (non-commercial base grant, written permission needed above $20M revenue), Qwen3.8-Flash-Next (`qwen-community-1.0`), Devstral 2 123B (modified MIT), and Llama-licensed models. Add a licence allowlist to the model registry or LiteLLM config. DeepSeek V4.1-Flash is MIT but ships no Jinja chat template, so generic vLLM tool parsers are risky.

Dev server: Ollama silently drops tool calls in at least four open issues as of v0.40.12 (27 Oct 2026). Each returns HTTP 200 with `done_reason: "stop"` and no `tool_calls` ([write-up](https://baeseokjae.github.io/posts/ollama-tool-call-history-corruption-2026/)). [vllm-metal](https://vllm.ai/blog/2026-09-22-vllm-metal-v0-28-0) runs vLLM's frontend, including its tool parsers, on Apple Silicon, so dev would share prod's parsing path. Recommendation: vllm-metal as the main dev server, Ollama as a fallback, and in either case a client guard that treats an empty stop with no tool calls as a lost call and retries or fails, never appending it to history. This weakens the plan's "Ollama in dev" default; confirm vllm-metal's parser parity before switching.

## What was verified and what was not

Licences, versions and dates came from PyPI, npm, Docker Hub, raw LICENSE and README files, and vendor docs, read on 5 Dec 2026. The seven plan-changing findings were each re-checked against a second search: the LiteLLM October compromise, the TensorZero archive, AWS Nitro Sandboxes, Codex dropping Chat Completions, Hindsight, the detector re-evaluation paper, the Temporal integration, and GLM-5.3-Flash's MIT licence.

Not verified, and worth checking before relying on them:

- Whether the SDK sandbox `Memory` capability works on the Chat Completions path with non-OpenAI models.
- Whether Agent Sandbox PR #1388 (OpenAI SDK client) has merged and been published.
- Whether LiteLLM's free tier supports key TTL and expiry.
- vllm-metal tool-parser parity with upstream vLLM.
- Most model benchmark scores, which are vendor-reported through aggregators; star counts for several repos.
- Licences for LLM Guard, NeMo Guardrails, Granite Guardian 4.1, gpt-oss-safeguard, inspect\_k8s\_sandbox and E2B infra.

Inferred, not measured: that a young repo has too few merged PRs to drive GEPA, and that 50 to 100 paired tasks detect only 10 to 15 point swings.

## Sources

Key pages opened on 5 Dec 2026; project repos are linked in each table above.

- [LiteLLM: security incident, 21 Oct 2026](https://docs.litellm.ai/blog/security-incident-oct-21-2026)
- [oss-security: LiteLLM PyPI compromise, Mar 2026](https://openwall.com/lists/oss-security/2026/03/25/5)
- [The Hacker News: LiteLLM vulnerability chain](https://thehackernews.com/2026/06/litellm-vulnerability-chain-lets-low.html)
- [Codex discussion #7782: deprecating chat/completions](https://github.com/openai/codex/discussions/7782)
- [AWS: Nitro Sandboxes on EKS](https://aws.amazon.com/blogs/containers/aws-nitro-sandboxes-hardware-enforced-workload-isolation-on-amazon-eks/)
- [InfoQ: AWS Nitro Sandboxes](https://infoq.com/news/2026/11/aws-nitro-sandboxes-eks)
- [awslabs ai-on-eks: Agent Sandbox](https://awslabs.github.io/ai-on-eks/ko/docs/infra/agents/agent-sandbox)
- [Agent Sandbox PR #1388](https://github.com/kubernetes-sigs/agent-sandbox/pull/1388)
- [OpenAI Agents SDK: sandbox memory](https://openai.github.io/openai-agents-python/sandbox/memory/)
- [OpenAI Agents SDK: MCP](https://openai.github.io/openai-agents-python/mcp)
- [Temporal: OpenAI Agents SDK integration](https://docs.temporal.io/develop/python/integrations/openai-agents)
- [GEPA: learning skills for coding agents](https://gepa-ai.github.io/gepa/blog/2026/02/18/automatically-learning-skills-for-coding-agents)
- [arXiv 2610.03448: re-evaluating prompt-injection detectors](https://arxiv.org/pdf/2610.03448)
- [arXiv 2606.26479: adaptive attacks on defences](https://arxiv.org/html/2606.26479v1)
- [Llama Prompt Guard 2 model card](https://huggingface.co/meta-llama/Llama-Prompt-Guard-2-86M)
- [Datadog: OTel instrumentation for LLM observability](https://docs.datadoghq.com/llm_observability/instrument/otel_instrumentation.md)
- [MCP spec 2026-07-28 changelog](https://modelcontextprotocol.io/specification/2026-07-28/changelog.md)
- [Slack MCP server docs](https://docs.slack.dev/ai/slack-mcp-server.md)
- [Ollama silent tool-call failures write-up](https://baeseokjae.github.io/posts/ollama-tool-call-history-corruption-2026/)
- [vllm-metal v0.28.0](https://vllm.ai/blog/2026-09-22-vllm-metal-v0-28-0)
- [GLM-5.3-Flash model card](https://huggingface.co/zai-org/GLM-5.3-Flash)
- [Thoughtworks Radar: Hindsight](https://www.thoughtworks.com/radar/languages-and-frameworks/hindsight)
