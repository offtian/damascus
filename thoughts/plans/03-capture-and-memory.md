# Plan 3: Capture and memory substrate

## Project goal

Give Damascus a memory that learns from its own runs, adapted from the meta-knowledge-graph loop: capture every agent and factory event, extract candidate learnings when a ticket ends, screen them for safety and consistency, and recall only trusted ones into the next spec and dev box. Unlike the original, every learning carries provenance and lives inside a versioned memory release, so Plan 4 can prove it helps or roll it back.

## Where it stands

Ticked means built and checked; the note says what is still missing.

- [x] 1.1 Confirm the store `APPROVED`: Postgres, in use by the other steps
- [x] 1.2 Schema with provenance classes `APPROVED`: schema with the trust rule in the database
- [ ] 1.3 Embedding model `APPROVED`
- [x] 2.1 TracingProcessor to event writer, with secret scan `AUTONOMOUS`: event writer; not yet fed by a box run
- [x] 2.2 Deterministic tool-failure classifier `AUTONOMOUS`: classifier; not yet called by anything
- [x] 2.3 Ingest factory and human signals `AUTONOMOUS`: outcome rows and the merged-head rule; not yet called by the workflow
- [ ] 3.1 Reimplement the MKG extractor design (no code copied), or adopt the SDK's sandbox Memory if the spike wins `AUTONOMOUS`
- [ ] 3.2 Safety and consistency gate, guards on every candidate `AUTONOMOUS`
- [ ] 3.3 Recall and packaging `AUTONOMOUS`
- [ ] 3.4 Memory MCP tools for the spec agent `AUTONOMOUS`
- [ ] 3.5 Dev box memory scope `NEEDS APPROVAL`
- [ ] 3.6 Decay `NEEDS APPROVAL`

## Confirmed decisions

- **Capture via the Agents SDK tracing hook** (custom `TracingProcessor`, sensitive data off by default), not by patching agent code.
- **A second, unscanned view exists for debugging** (decision T13): OpenInference spans go to a local MLflow server. Memory never reads from it. The event writer is added after OpenInference's instrumentor, which replaces the SDK's own processor.
- **Only trusted-provenance learnings enter the offline dev box**, as part of the `WorkPackage` from Plan 1. Reason: the box has no other inputs, so memory is its only injection path.
- **Learnings are grouped into memory releases with rollback**; nothing goes live outside a release. Reason: outcome gate in Plan 4.
- **Outcome signals come from the factory** (send-backs, gate results, review states, merges, reverts) and from your corrections in Slack.
- **Tool failures are classified deterministically** (exit codes, exception types), not by an LLM.
- **Guards on every candidate learning.** TRUSTED describes the outcome, not the content, so every candidate learning passes the secret scan and both injection classifiers regardless of class, from the POC onward (not from Plan 5). Learnings are short and declarative.
- **Secret scan at capture:** the secret scan runs at the event writer, before anything is stored or embedded, so nothing has to be scrubbed out of append-only partitions later.
- **MKG design only, no code copied.** The meta-knowledge-graph repo has no licence, so we reimplement from its published design.
- **Injection classifiers: Horizon-Labs guard plus Prompt Guard 2** (licence check pending). ProtectAI v2 and PIGuard are dropped for about 30% false positives on tool outputs. Classifiers are tripwires; the provenance rules and the offline box are the real defence.
- **Store: Postgres + pgvector, not Neo4j** (T6).
- **Extractor and gate models run locally on Ollama** through the relay (T7).
- **Personal project on your Mac:** Postgres, the embedding model and (if T7 allows) the extractor run locally; nothing about the store needs multi-tenancy in the POC.

## Open items

- [ ] Recall store (own tables or Hindsight): decided after the Hindsight spike, before step 3.3.
- [ ] Extractor (own or the Agents SDK's sandbox Memory): decided by the spike in step 3.1.
- [ ] Prompt Guard 2 licence check: step 3.2.
- [ ] Decay rule: step 3.6. The embedding model's id and dimension (T27) are read from a real embed response before the migration.

## Phased plan

### Phase 1: Store and schema — decide what a learning is before writing any

#### 1.1 Confirm the store

- **Status:** Built
- **Gate:** \[APPROVED\] Postgres + pgvector (T6, decided under delegation, 5 Dec)
- **Goal:** Fix the substrate
- **In and out:** In: design doc storage section. Out: decision logged
- **Risk:** Picking Neo4j adds a second system to run for little POC gain
- **Done when:** Decision recorded with reason

#### 1.2 Schema with provenance classes

- **Status:** Built
- **Gate:** \[APPROVED\] Three classes, every learning born UNTRUSTED and raised only by the orchestrator: TRUSTED on a gate PASS plus your merge with none of your commits, HUMAN when you confirm that exact text, UNTRUSTED for the rest (T26, decided under delegation (Fable 5.2), 6 Dec)
- **Goal:** Make the trust rule enforceable in SQL
- **In and out:** In: design doc data model. Out: migration for session\_events, learnings, learning\_transitions, learning\_edges, memory\_releases, injections, session\_outcomes
- **Risk:** A class too coarse lets untrusted text in
- **Done when:** Migration applies cleanly; a view that allowlists TRUSTED and HUMAN is the only thing recall reads, and the extractor and guard workers' role cannot write the class

#### 1.3 Embedding model

- **Status:** Not built
- **Gate:** \[APPROVED\] `qwen3-embedding:0.6b` on Ollama, 1024 dimensions, called by the memory workers directly and not through the relay (T27, decided under delegation (Fable 5.2), 6 Dec)
- **Goal:** Fix vector dimensions before data exists
- **In and out:** In: decision T2, T7. Out: model id, dimension
- **Risk:** Changing later means re-embedding everything
- **Done when:** Recall smoke test returns the planted learning first on 10 of 10 queries

### Phase 2: Capture — every event lands, nothing slows the agent

#### 2.1 TracingProcessor to event writer, with secret scan

- **Status:** Built
- **Gate:** \[AUTONOMOUS\]
- **Goal:** Append spans as ordered `session_events`, redacting secrets before they are written
- **In and out:** In: SDK spans. Out: event rows
- **Risk:** Blocking writes add latency; spans lost on crash; env dumps and config files stored in clear
- **Done when:** Adds at most 5 ms p95 per span before scanning (scan cost measured separately); crash test loses no committed events; 20 planted secrets never appear in stored rows or embeddings

#### 2.2 Deterministic tool-failure classifier

- **Status:** Built
- **Gate:** \[AUTONOMOUS\]
- **Goal:** Label failures (timeout, test fail, lint fail, missing dep, network blocked, permission)
- **In and out:** In: tool results. Out: `failure_class` on events
- **Risk:** Network errors from the offline box misfiled as missing deps, so memory learns workarounds for an infrastructure bug
- **Done when:** At least 90% correct on 50 hand-labelled failures; network-blocked is its own class

#### 2.3 Ingest factory and human signals

- **Status:** Built
- **Gate:** \[AUTONOMOUS\]
- **Goal:** Store gate verdicts, send-backs, Slack corrections and GitHub outcomes (Plan 2 Phase 3) as `session_outcomes`, including whether you added commits before merging
- **In and out:** In: Plan 1 and Plan 2 events. Out: outcome rows
- **Risk:** Outcome not joined to the right session; your fix-ups counted as agent wins
- **Done when:** Every outcome row references a session and ticket; merged-with-human-commits is a separate flag

### Phase 3: Learn and recall — the loop closes

#### 3.1 Reimplement the MKG extractor design (no code copied), or adopt the SDK's sandbox Memory if the spike wins

- **Status:** Not built
- **Gate:** \[AUTONOMOUS\]
- **Goal:** At ticket end, propose create / update / ignore learnings, including error learnings from failures
- **In and out:** In: session events and outcomes, with repo and tool content marked as data. Out: candidate learnings
- **Risk:** Extracts noise; the extractor itself is an LLM reading untrusted text
- **Done when:** On 20 labelled sessions, at least 70% of extracted learnings judged useful by you in a 10-minute review

#### 3.2 Safety and consistency gate, guards on every candidate

- **Status:** Not built
- **Gate:** \[AUTONOMOUS\]
- **Goal:** Secret scan and two injection classifiers on every candidate whatever its provenance; then reject contradictions, supersede, or keep both with a CONTRADICTS edge
- **In and out:** In: candidates. Out: transitions
- **Risk:** A successful ticket that read a planted instruction yields a TRUSTED learning containing it
- **Done when:** Blocks at least 95% of 40 planted bad learnings, including 10 that arrive through a successful ticket's transcript; false-blocks at most 5% of 40 good ones

#### 3.3 Recall and packaging

- **Status:** Not built
- **Gate:** \[AUTONOMOUS\]
- **Goal:** Cosine recall with thresholds (0.75 learnings, 0.8 skills, recalibrated for the embedding model, T27), never re-inject the same session's notes, TRUSTED and HUMAN only into the dev box
- **In and out:** In: prompt, release id. Out: `RecallResult` in the `WorkPackage`
- **Risk:** Untrusted learning leaks into a package
- **Done when:** Property test: no generated package ever contains an UNTRUSTED row

#### 3.4 Memory MCP tools for the spec agent

- **Status:** Not built
- **Gate:** \[AUTONOMOUS\]
- **Goal:** Three tools: search, cite, flag-wrong
- **In and out:** In: store. Out: MCP server
- **Risk:** Spec agent writes memory directly
- **Done when:** Tools are read plus flag only; writes go through 3.2

#### 3.5 Dev box memory scope

- **Status:** Not built
- **Gate:** \[NEEDS APPROVAL\] Should the dev box get only the pre-built package (proposed), or also read-only search during the ticket?
- **Goal:** Fix the dev box's memory surface
- **In and out:** In: 3.3. Out: decision
- **Risk:** Live search reopens an injection path
- **Done when:** Decision logged; package-only enforced if chosen

#### 3.6 Decay

- **Status:** Not built
- **Gate:** \[NEEDS APPROVAL\] Is the proposed decay rule right (unused 30 days and not in a passing release → archived)?
- **Goal:** Stop memory growing without bound
- **In and out:** In: injection and outcome history. Out: nightly job
- **Risk:** Archives something still useful
- **Done when:** Archived learnings are restorable; job is idempotent

The vector column is `vector(1024)` (T27), after the dimension is confirmed against Ollama.

## Risks & fallbacks

| Risk | Fallback |
| --- | --- |
| Extraction quality from local models is poor | Run the extractor on the hosted model through the relay (if T7 allows); keep candidates out of releases until reviewed |
| Memory adds tokens and cost without lift | Plan 4 rolls back the release; recall is per-arm so memory-off stays available |
| Learnings poisoned via repo or Slack text | Provenance classes plus the gate; UNTRUSTED never packaged |
| Skills consolidation (Leiden) not worth it at POC volume | Defer skills to Plan 5; keep flat learnings in the POC |
| The Hindsight spike shows it fits well | Adopt it behind the `Recall` and `EventSink` protocols from the design doc; keep provenance and releases in our tables |

## Overall acceptance criteria

- [ ] Every ticket's events, outcomes and resulting learnings are queryable by ticket id.
- [ ] Any memory release can be rolled back in one command, and the next box gets the previous package.
- [ ] No untrusted learning ever reaches a dev box (property test plus red-team case from Plan 1 step 3.5).
