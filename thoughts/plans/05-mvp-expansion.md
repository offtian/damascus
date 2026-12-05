# Plan 5: MVP expansion

## Project goal

Once POC Gate 1 says go, widen the agent from "Slack plus one repo" to the full working setup you described: Notion and Obsidian as read-only context, an online research box, more review lenses, stronger sandboxing on Modal, served open-weights models on vLLM, and an online holdout that proves the memory loop helps on live work. This plan is deliberately coarser than Plans 1 to 4, because Gate 1 results will reshape it.

## Confirmed decisions

- **Starts only after a Gate 1 go** (Plan 4 step 3.3).
- **Notion and Obsidian are read-only context**, never write targets, at least for MVP.
- **Research runs in its own online box** that receives only the question and returns structured results; the dev box stays offline.
- **External content passes a secret scan and two injection classifiers; either can block.** Reason: factory trust boundary.
- **Personal project** (Ollie, 5 Dec): no Kubernetes, no EKS, no multi-tenancy. The MVP runtime is your Mac plus Modal (an MVP option; the POC is all local, decided by Ollie on 5 Dec, and the $30 Modal credit stays unused until then): Modal Sandboxes for every box, vLLM on Modal GPUs for open-weights models that do not fit the Mac.

## Key unresolved issues

- **Gate 1 outcome** \[TBC\] · may change which steps are worth doing · Plan 4. **Phase 1 should not start before it.**
- **Obsidian access path** \[TBC\] · git-synced vault cloned read-only (proposed) vs a local plugin or MCP · you.
- **Notion scope** \[TBC\] · which pages; official Notion MCP read-only vs export · you.
- **Monthly Modal ceiling** \[TBC\] · sets how many boxes and GPU hours the MVP can use · you.
- **Secret scanner** \[TBC\] · the open source research recommends Betterleaks or gitleaks in offline mode; not yet confirmed · you. Injection classifiers are decided in Plan 3 (Horizon-Labs guard plus Prompt Guard 2, licence check pending).
- **Notion and Obsidian readers** \[TBC\] · the open source research found nothing to adopt off the shelf and recommends thin read-only readers over the hosted Notion MCP and community Obsidian MCPs; this bears on step 1.1 · you.

## Phased plan

### Phase 1: Decisions and guards — make external content safe before it arrives

| # | Step | Gate | Goal | I/O | Risks | Acceptance criteria |
| --- | --- | --- | --- | --- | --- | --- |
| 1.1 | Obsidian and Notion access | \[NEEDS APPROVAL\] Obsidian via a read-only git clone of the vault, and Notion via the official MCP restricted to named pages — agreed, and which pages and folders? | Fix the context surface | In: your vault and workspace layout. Out: access config | Private notes leak into prompts or hosted models | Only approved paths readable (test with a planted out-of-scope note) |
| 1.2 | Guards on inbound content | \[AUTONOMOUS\] | Reuse Plan 3's secret scan and injection classifiers on Notion, Obsidian and research results | In: content. Out: allow/block with reason enum | False blocks starve context; misses let injections through | Blocks at least 95% of a planted injection set; false-blocks at most 5% on 50 real notes |
| 1.3 | Modal budget for MVP | \[NEEDS APPROVAL\] Monthly ceiling for Modal boxes and GPUs, and do you move to the Team plan for its environment budgets? | Fix what MVP can spend | In: Gate 1 cost numbers. Out: ceiling in the orchestrator's spend guard | Idle GPUs or forgotten boxes burn credit | Spend guard stops new work at the ceiling (test) |

### Phase 2: More capability — research and review lenses

| # | Step | Gate | Goal | I/O | Risks | Acceptance criteria |
| --- | --- | --- | --- | --- | --- | --- |
| 2.1 | Research box | \[AUTONOMOUS\] | Online box that gets only a question and returns results.json with sources | In: question from the spec agent. Out: results.json | Research box receives code or secrets | Package to the research box is the question only (asserted); results pass 1.2 guards |
| 2.2 | Security and standards reviewers | \[AUTONOMOUS\] | Add the two lenses POC send-back data says are missing | In: Plan 4 dashboard send-backs per lens. Out: reviewer boxes | Extra reviewers add cost without catching anything | Each new lens catches at least one planted issue type the spec reviewer misses |
| 2.3 | Skills consolidation | \[NEEDS APPROVAL\] Should consolidated skills go live automatically when a release passes, or only after you activate each one? | Bring back MKG skills (TaskPattern + Leiden) now volume allows | In: Plan 3 learnings. Out: skill candidates | Skills encode bad habits | Skills only enter a release through Plan 4's gate |

### Phase 3: Production runtime and live proof

| # | Step | Gate | Goal | I/O | Risks | Acceptance criteria |
| --- | --- | --- | --- | --- | --- | --- |
| 3.1 | Move all tickets to Modal Sandboxes | \[NEEDS APPROVAL\] Switch every ticket from local containers to Modal, so nothing model-written runs on your Mac? | Stronger isolation without running a cluster | In: a Modal `BoxBackend` built for this step. Out: Modal as default `BoxBackend` | Behaviour drift between backends; cost | Plan 4 suite results within noise of the local backend; Plan 1 red-team suite passes unchanged |
| 3.2 | vLLM serving on Modal GPUs | \[AUTONOMOUS\] | Serve the shortlisted open-weights models that do not fit the Mac, scale to zero when idle | In: 1.3 budget. Out: OpenAI-compatible endpoints behind the Modal relay | Cold starts loading 15 to 40 GB of weights; tool-call parser differences from Ollama | Plan 1 spike 1.3a validity rate holds on vLLM; idle GPU cost is zero |
| 3.3 | Trace viewer | \[AUTONOMOUS\] | Debug a stuck box without SQL (audit, deferrable) | In: event log and the local MLflow traces (T13). Out: spans findable by ticket id in MLflow | Another system to run | A run's spans viewable by ticket id |
| 3.4 | Online holdout | \[AUTONOMOUS\] | A fixed share of live tickets runs with the previous release | In: live tickets. Out: holdout comparison | Too few tickets for significance | Holdout share and minimum sample set before reading results |

## Risks & fallbacks

| Risk | Fallback |
| --- | --- |
| Notion or Obsidian content carries injections | Guards block; content only ever reaches the spec agent and research box, never the dev box directly |
| Modal cost grows past free credit | Keep small models on the Mac; run full sweeps only before promotions; Team plan budgets if spend becomes regular |
| Dependence on one hosted sandbox vendor | Keep the `BoxBackend` interface; local containers stay as a working fallback |
| The project later moves into a firm | Re-plan the runtime then (self-hosted sandboxes, compliance review); nothing in the POC assumes it |
| Holdout never reaches significance | Lean on replay results; treat holdout as a regression alarm only |

## Overall acceptance criteria

- MVP exit: memory-on beats the holdout on merged-with-no-human-commits rate for two consecutive weeks, with cost per merged PR flat or lower.
- Every inbound external document passes through the guards, shown by logs.
- No model-written code runs on your Mac, and the Plan 1 red-team suite still passes on Modal.
