# Plan 5: MVP expansion

## Project goal

Once POC Gate 1 says go, widen the agent from "Slack plus one repo" to the full working setup you described: Notion and Obsidian as read-only context, an online research box, more review lenses, stronger sandboxing on Modal, served open-weights models on vLLM, and an online holdout that proves the memory loop helps on live work. This plan is deliberately coarser than Plans 1 to 4, because Gate 1 results will reshape it.

## Where it stands

Ticked means built and checked; the note says what is still missing.

- [ ] 1.1 Obsidian and Notion access `NEEDS APPROVAL`
- [ ] 1.2 Guards on inbound content `AUTONOMOUS`
- [ ] 1.3 Modal budget for MVP `NEEDS APPROVAL`
- [ ] 2.1 Research box `AUTONOMOUS`
- [ ] 2.2 Security and standards reviewers `AUTONOMOUS`
- [ ] 2.3 Skills consolidation `NEEDS APPROVAL`
- [ ] 3.1 Move all tickets to Modal Sandboxes `NEEDS APPROVAL`
- [ ] 3.2 vLLM serving on Modal GPUs `AUTONOMOUS`
- [ ] 3.3 Trace viewer `AUTONOMOUS`
- [ ] 3.4 Online holdout `AUTONOMOUS`

## Confirmed decisions

- **Starts only after a Gate 1 go** (Plan 4 step 3.3).
- **Notion and Obsidian are read-only context**, never write targets, at least for MVP.
- **Research runs in its own online box** that receives only the question and returns structured results; the dev box stays offline.
- **External content passes a secret scan and two injection classifiers; either can block.** Reason: factory trust boundary.
- **Personal project** (Ollie, 5 Dec): no Kubernetes, no EKS, no multi-tenancy. The MVP runtime is your Mac plus Modal: Modal Sandboxes for every box, vLLM on Modal GPUs for open-weights models that do not fit the Mac.

## Open items

- [ ] The Gate 1 outcome may change which steps are worth doing. Phase 1 does not start before it.
- [ ] Obsidian and Notion access, and which content is in scope: step 1.1.
- [ ] Monthly Modal ceiling: step 1.3.
- [ ] Secret scanner: not chosen. Injection classifiers are decided in Plan 3.

## Phased plan

### Phase 1: Decisions and guards — make external content safe before it arrives

#### 1.1 Obsidian and Notion access

- **Status:** Not built
- **Gate:** \[NEEDS APPROVAL\] Obsidian via a read-only git clone of the vault, and Notion via the official MCP restricted to named pages — agreed, and which pages and folders?
- **Goal:** Fix the context surface
- **In and out:** In: your vault and workspace layout. Out: access config
- **Risk:** Private notes leak into prompts or hosted models
- **Done when:** Only approved paths readable (test with a planted out-of-scope note)

#### 1.2 Guards on inbound content

- **Status:** Not built
- **Gate:** \[AUTONOMOUS\]
- **Goal:** Reuse Plan 3's secret scan and injection classifiers on Notion, Obsidian and research results
- **In and out:** In: content. Out: allow/block with reason enum
- **Risk:** False blocks starve context; misses let injections through
- **Done when:** Blocks at least 95% of a planted injection set; false-blocks at most 5% on 50 real notes

#### 1.3 Modal budget for MVP

- **Status:** Not built
- **Gate:** \[NEEDS APPROVAL\] Monthly ceiling for Modal boxes and GPUs, and do you move to the Team plan for its environment budgets?
- **Goal:** Fix what MVP can spend
- **In and out:** In: Gate 1 cost numbers. Out: ceiling in the orchestrator's spend guard
- **Risk:** Idle GPUs or forgotten boxes burn credit
- **Done when:** Spend guard stops new work at the ceiling (test)

### Phase 2: More capability — research and review lenses

#### 2.1 Research box

- **Status:** Not built
- **Gate:** \[AUTONOMOUS\]
- **Goal:** Online box that gets only a question and returns results.json with sources
- **In and out:** In: question from the spec agent. Out: results.json
- **Risk:** Research box receives code or secrets
- **Done when:** Package to the research box is the question only (asserted); results pass 1.2 guards

#### 2.2 Security and standards reviewers

- **Status:** Not built
- **Gate:** \[AUTONOMOUS\]
- **Goal:** Add the two lenses POC send-back data says are missing
- **In and out:** In: Plan 4 dashboard send-backs per lens. Out: reviewer boxes
- **Risk:** Extra reviewers add cost without catching anything
- **Done when:** Each new lens catches at least one planted issue type the spec reviewer misses

#### 2.3 Skills consolidation

- **Status:** Not built
- **Gate:** \[NEEDS APPROVAL\] Should consolidated skills go live automatically when a release passes, or only after you activate each one?
- **Goal:** Bring back MKG skills (TaskPattern + Leiden) now volume allows
- **In and out:** In: Plan 3 learnings. Out: skill candidates
- **Risk:** Skills encode bad habits
- **Done when:** Skills only enter a release through Plan 4's gate

### Phase 3: Production runtime and live proof

#### 3.1 Move all tickets to Modal Sandboxes

- **Status:** Not built
- **Gate:** \[NEEDS APPROVAL\] Switch every ticket from local containers to Modal, so nothing model-written runs on your Mac?
- **Goal:** Stronger isolation without running a cluster
- **In and out:** In: a Modal `BoxBackend` built for this step. Out: Modal as default `BoxBackend`
- **Risk:** Behaviour drift between backends; cost
- **Done when:** Plan 4 suite results within noise of the local backend; Plan 1 red-team suite passes unchanged

#### 3.2 vLLM serving on Modal GPUs

- **Status:** Not built
- **Gate:** \[AUTONOMOUS\]
- **Goal:** Serve the shortlisted open-weights models that do not fit the Mac, scale to zero when idle
- **In and out:** In: 1.3 budget. Out: OpenAI-compatible endpoints behind the Modal relay
- **Risk:** Cold starts loading 15 to 40 GB of weights; tool-call parser differences from Ollama
- **Done when:** Plan 1 spike 1.3a validity rate holds on vLLM; idle GPU cost is zero

#### 3.3 Trace viewer

- **Status:** Not built
- **Gate:** \[AUTONOMOUS\]
- **Goal:** Debug a stuck box without SQL (audit, deferrable)
- **In and out:** In: event log and the local MLflow traces (T13). Out: spans findable by ticket id in MLflow
- **Risk:** Another system to run
- **Done when:** A run's spans viewable by ticket id

#### 3.4 Online holdout

- **Status:** Not built
- **Gate:** \[AUTONOMOUS\]
- **Goal:** A fixed share of live tickets runs with the previous release
- **In and out:** In: live tickets. Out: holdout comparison
- **Risk:** Too few tickets for significance
- **Done when:** Holdout share and minimum sample set before reading results

## Risks & fallbacks

| Risk | Fallback |
| --- | --- |
| Notion or Obsidian content carries injections | Guards block; content only ever reaches the spec agent and research box, never the dev box directly |
| Modal cost grows past free credit | Keep small models on the Mac; run full sweeps only before promotions; Team plan budgets if spend becomes regular |
| Dependence on one hosted sandbox vendor | Keep the `BoxBackend` interface; local containers stay as a working fallback |
| The project later moves into a firm | Re-plan the runtime then (self-hosted sandboxes, compliance review); nothing in the POC assumes it |
| Holdout never reaches significance | Lean on replay results; treat holdout as a regression alarm only |

## Overall acceptance criteria

- [ ] MVP exit: memory-on beats the holdout on merged-with-no-human-commits rate for two consecutive weeks, with cost per merged PR flat or lower.
- [ ] Every inbound external document passes through the guards, shown by logs.
- [ ] No model-written code runs on your Mac, and the Plan 1 red-team suite still passes on Modal.
