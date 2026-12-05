# Plan 3: Capture and memory substrate

## Project goal

Give Damascus a memory that learns from its own runs, adapted from the meta-knowledge-graph loop: capture every agent and factory event, extract candidate learnings when a ticket ends, screen them for safety and consistency, and recall only trusted ones into the next spec and dev box. Unlike the original, every learning carries provenance and lives inside a versioned memory release, so Plan 4 can prove it helps or roll it back.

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
- **Personal project on your Mac:** Postgres, the embedding model and (if T7 allows) the extractor run locally; nothing about the store needs multi-tenancy in the POC.

## Key unresolved issues

- **Store: Postgres 16 + pgvector instead of Neo4j** \[TBC\] (decision T6) · changes schema, ops and graph jobs · you, step 1.1. **Phase 2 should not start until this is answered.**
- **Recall store: own tables or Hindsight** \[TBC\] · spike Hindsight (MIT, pgvector) before step 3.3, then you decide; ours must still keep provenance, releases and the outcome hook.
- **Extractor: our own, or the Agents SDK's sandbox Memory** \[TBC\] · spike in step 3.1: the SDK's Memory runs in the box as the candidate extractor, with the orchestrator gating its output and mounting only read-only releases.
- **Prompt Guard 2 licence** \[TBC\] · needs a licence check before use · you, step 3.2.
- **Embedding model** \[TBC\] · a small local model on Ollama, given all-local · you, step 1.3.
- **Extractor and gate models** \[TBC\] (decision T7) · all-local points to Ollama · you.
- **Decay rule** \[TBC\] · default proposed: unused for 30 days and not in any passing release → archived · you, step 3.6.

## Phased plan

### Phase 1: Store and schema — decide what a learning is before writing any

| # | Step | Gate | Goal | I/O | Risks | Acceptance criteria |
| --- | --- | --- | --- | --- | --- | --- |
| 1.1 | Confirm the store | \[NEEDS APPROVAL\] Postgres + pgvector (one database for events, learnings, releases, evals) or Neo4j (native graph, second database)? | Fix the substrate | In: design doc storage section. Out: decision logged | Picking Neo4j adds a second system to run for little POC gain | Decision recorded with reason |
| 1.2 | Schema with provenance classes | \[NEEDS APPROVAL\] Are these provenance classes right: TRUSTED (from gate PASS + your merge), HUMAN (your correction), UNTRUSTED (anything from repo text, Slack paste, web)? | Make the trust rule enforceable in SQL | In: design doc data model. Out: migration for session\_events, learnings, learning\_transitions, learning\_edges, memory\_releases, injections, session\_outcomes | A class too coarse lets untrusted text in | Migration applies cleanly; a CHECK or view stops UNTRUSTED rows from being packaged |
| 1.3 | Embedding model | \[NEEDS APPROVAL\] Local (e.g. via Ollama) or hosted, and which one? | Fix vector dimensions before data exists | In: decision T2, T7. Out: model id, dimension | Changing later means re-embedding everything | Recall smoke test returns the planted learning first on 10 of 10 queries |

### Phase 2: Capture — every event lands, nothing slows the agent

| # | Step | Gate | Goal | I/O | Risks | Acceptance criteria |
| --- | --- | --- | --- | --- | --- | --- |
| 2.1 | TracingProcessor to event writer, with secret scan | \[AUTONOMOUS\] | Append spans as ordered `session_events`, redacting secrets before they are written | In: SDK spans. Out: event rows | Blocking writes add latency; spans lost on crash; env dumps and config files stored in clear | Adds at most 5 ms p95 per span before scanning (scan cost measured separately); crash test loses no committed events; 20 planted secrets never appear in stored rows or embeddings |
| 2.2 | Deterministic tool-failure classifier | \[AUTONOMOUS\] | Label failures (timeout, test fail, lint fail, missing dep, network blocked, permission) | In: tool results. Out: `failure_class` on events | Network errors from the offline box misfiled as missing deps, so memory learns workarounds for an infrastructure bug | At least 90% correct on 50 hand-labelled failures; network-blocked is its own class |
| 2.3 | Ingest factory and human signals | \[AUTONOMOUS\] | Store gate verdicts, send-backs, Slack corrections and GitHub outcomes (Plan 2 Phase 3) as `session_outcomes`, including whether you added commits before merging | In: Plan 1 and Plan 2 events. Out: outcome rows | Outcome not joined to the right session; your fix-ups counted as agent wins | Every outcome row references a session and ticket; merged-with-human-commits is a separate flag |

### Phase 3: Learn and recall — the loop closes

| # | Step | Gate | Goal | I/O | Risks | Acceptance criteria |
| --- | --- | --- | --- | --- | --- | --- |
| 3.1 | Reimplement the MKG extractor design (no code copied), or adopt the SDK's sandbox Memory if the spike wins | \[AUTONOMOUS\] | At ticket end, propose create / update / ignore learnings, including error learnings from failures | In: session events and outcomes, with repo and tool content marked as data. Out: candidate learnings | Extracts noise; the extractor itself is an LLM reading untrusted text | On 20 labelled sessions, at least 70% of extracted learnings judged useful by you in a 10-minute review |
| 3.2 | Safety and consistency gate, guards on every candidate | \[AUTONOMOUS\] | Secret scan and two injection classifiers on every candidate whatever its provenance; then reject contradictions, supersede, or keep both with a CONTRADICTS edge | In: candidates. Out: transitions | A successful ticket that read a planted instruction yields a TRUSTED learning containing it | Blocks at least 95% of 40 planted bad learnings, including 10 that arrive through a successful ticket's transcript; false-blocks at most 5% of 40 good ones |
| 3.3 | Recall and packaging | \[AUTONOMOUS\] | Cosine recall with thresholds (0.75 learnings, 0.8 skills), never re-inject the same session's notes, TRUSTED and HUMAN only into the dev box | In: prompt, release id. Out: `RecallResult` in the `WorkPackage` | Untrusted learning leaks into a package | Property test: no generated package ever contains an UNTRUSTED row |
| 3.4 | Memory MCP tools for the spec agent | \[AUTONOMOUS\] | Three tools: search, cite, flag-wrong | In: store. Out: MCP server | Spec agent writes memory directly | Tools are read plus flag only; writes go through 3.2 |
| 3.5 | Dev box memory scope | \[NEEDS APPROVAL\] Should the dev box get only the pre-built package (proposed), or also read-only search during the ticket? | Fix the dev box's memory surface | In: 3.3. Out: decision | Live search reopens an injection path | Decision logged; package-only enforced if chosen |
| 3.6 | Decay | \[NEEDS APPROVAL\] Is the proposed decay rule right (unused 30 days and not in a passing release → archived)? | Stop memory growing without bound | In: injection and outcome history. Out: nightly job | Archives something still useful | Archived learnings are restorable; job is idempotent |

The vector column's dimension is set only after step 1.3 picks the embedding model; the design doc's `vector(1536)` is a placeholder.

## Risks & fallbacks

| Risk | Fallback |
| --- | --- |
| Extraction quality from local models is poor | Run the extractor on the hosted model through the relay (if T7 allows); keep candidates out of releases until reviewed |
| Memory adds tokens and cost without lift | Plan 4 rolls back the release; recall is per-arm so memory-off stays available |
| Learnings poisoned via repo or Slack text | Provenance classes plus the gate; UNTRUSTED never packaged |
| Skills consolidation (Leiden) not worth it at POC volume | Defer skills to Plan 5; keep flat learnings in the POC |
| The Hindsight spike shows it fits well | Adopt it behind the `Recall` and `EventSink` protocols from the design doc; keep provenance and releases in our tables |

## Overall acceptance criteria

- Every ticket's events, outcomes and resulting learnings are queryable by ticket id.
- Any memory release can be rolled back in one command, and the next box gets the previous package.
- No untrusted learning ever reaches a dev box (property test plus red-team case from Plan 1 step 3.5).
