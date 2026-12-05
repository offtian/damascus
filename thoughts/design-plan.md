# Damascus: design plan

Dec 5, 2026 · @Ollie Tian

## Recommendation

Build on the **OpenAI Agents SDK (Python)** so the agent loop can run open-weights models (Ollama on your Mac for the POC, vLLM later if local serving becomes the limit) as well as hosted ones. Keep the learning substrate harness-agnostic, store it in **Postgres + pgvector** (recommended; your confirmation is decision T6), and add the one thing the Neo4j reference design lacks: **outcome-gated promotion**, so a learning, skill or model change only goes live when evals show it helps.

- **Highest-leverage insight.** The neo4j-labs MKG loop (capture, extract, gate, consolidate, recall) is well engineered, but its gate judges *consistency and safety*, never *usefulness*. Nothing measures whether injected memory improves task outcomes, and its system prompt and extraction prompt are deliberately frozen. A harness that is "self-improving" in a measurable sense needs an outcome signal, holdouts and a replay eval before promotion. Part 1A names exactly this, an evaluation gate with human feedback as its reward signal because "frequency is not correctness", but marks it as a next step; the repo does not build it. This plan builds it first, using human corrections plus programmatic task outcomes as the signal.
- **SDK.** Running non-Claude models, including local open-weights models, is a requirement, and that decides it. The OpenAI Agents SDK runs any OpenAI-compatible endpoint through `OpenAIChatCompletionsModel` or LiteLLM, lets each agent use a different model, and runs in-process. You give up Claude's richer hooks: capture moves to a custom `TracingProcessor`, and blocking moves to tool guardrails. Claude Code can be pointed at Ollama's Anthropic-compatible API, but that is not a supported Agent SDK path and its long Claude-tuned system prompt suits small local models poorly.
- **Model becomes a variable the loop can tune.** With open weights in play, the replay evals compare model choices as well as memory releases, so Damascus can learn which model to route each task pattern to. Expect open-weights models to need more memory and skills support for tool use, which makes the outcome gate more important, not less.
- **Storage.** Postgres is enough. MKG's graph work (per-project PageRank, Leiden clustering, short traversals) already has pure-Python fallbacks in the repo, and per-project memory graphs are small. Keep Neo4j only if you later link decision traces to a large enterprise knowledge graph that already lives there.
- **Phasing.** Phase 0 tests whether curated memory helps a coding agent at all. The POC (Plans 1 to 4) builds the factory and the memory loop and ends at Gate 1. The MVP (Plan 5) adds Notion, Obsidian, a research box, Modal boxes and an online holdout. A production plan is written after the MVP. Every phase exits on an eval gate, not a feature list.
- **First use case: an AI SDLC coding agent** in Slack, shipping through GitHub, and from the MVP reading Notion and an Obsidian vault. Its outcomes (CI, merges, review rounds) make the outcome gate concrete from the start. It needs a sandbox from day one and per-step model routing, because open-weights models are weaker at long coding tasks.

## First use case: AI SDLC coding agent

A coding agent that builds with you in Slack, reads context from Notion and Obsidian, and ships through GitHub is a strong first use case, mainly because its outcomes are machine-checkable: CI passes, PRs merge, reviewers push back. That gives the outcome gate a real reward signal from day one. It also changes three things in the plan: the sandbox is needed immediately, the model question gets harder, and prompt injection arrives through issues, PR comments and Notion pages.

### Why it fits, and what it changes

| Plan element | Generic agent | AI SDLC coding agent |
| --- | --- | --- |
| Session | A conversation | A Slack thread, tied to one branch and one PR |
| Outcome signal | Grader plus user corrections | CI green on first push, PR merged, review rounds, changes requested in the thread, revert within 14 days, cost per merged PR |
| Human reward signal (Part 1A's eval gate) | Explicit feedback | PR approval vs "request changes", and corrections in the Slack thread |
| Most valuable memory | Domain facts | Repo conventions, build and test commands, error-and-fix pairs (MKG's `kind = error` learnings fit exactly), reviewer preferences, past decisions |
| Replay suite | Hand-built tasks | Mined from merged PRs on the seed repo (`openai/openai-agents-python`): the PR description, the base commit, and the tests the PR added as hidden checks, run as fixture replay in a box |
| Sandbox | Optional in POC | Required from day one: repo checkout, shell, test runs |
| Biggest risk | Memory poisoning | Instructions planted in issues, PR comments, READMEs or Notion pages, executed with repo write access |

### Integrations

| System | Role | How | When |
| --- | --- | --- | --- |
| Slack | The interface: one thread is one task | Socket Mode, so no public endpoint; Bolt for Python is recommended but not yet confirmed; Damascus posts progress, send-back reasons and PR links, and a button approves each spec | POC |
| GitHub | Code, PRs, CI results, review comments | GitHub App with per-repo installation and minimal permissions; only the orchestrator (plain code) writes: it pushes the spec branch and opens one PR; boxes get a read-only clone token at setup only; branch protection keeps the default branch human-merged | POC |
| Notion | Specs, ADRs, team decisions: Part 1A's organisational intent | Read-only; the official MCP restricted to named pages, or a thin REST reader (Plan 5 step 1.1) | MVP |
| Obsidian | Your personal notes and design thinking | There is no official Obsidian MCP server and community ones need the desktop app running. Sync the vault to a private Git repo and give the agent read-only access to it like any other repo | MVP |

### Models for coding

Open-weights models are behind frontier hosted models on long, multi-file coding tasks, so do not assume one local model can do the whole job. Route by step: a small local model for triage, summarising Slack threads and Notion pages, and memory extraction; the strongest coding model your constraints allow for planning and editing, whether the best local coder that fits the Mac or a hosted model through the relay. The fixture replay suite decides which model handles which step, which is exactly the self-improving routing the plan already describes.

### Build the loop, or wrap an existing coding agent?

The alternative is to run an existing coding CLI (Codex, Claude Code, OpenCode and similar) inside the sandbox and attach the memory layer through its hooks, as MKG does. That gets a mature coding loop on day one. Building the loop on the OpenAI Agents SDK is still the recommendation, because the self-improving parts need control a third-party CLI does not give you: holdout arms, per-step model routing, budgets and outcome capture. Existing agents run as baseline arms in the replay suite: mini-swe-agent (the main one, since it works with any model), OpenHands CLI (a strong scaffold) and Codex CLI (hosted models only, because it speaks only the Responses API). Plan 4 Phase 0 tests curated memory on mini-swe-agent before the dev loop is built; if our loop cannot beat the baselines, that is the signal to wrap one instead.

### Software factory pipeline (adopted from the lecture)

Adopt the lecture's factory as the coding agent's runtime. Its core rule: no box that sees untrusted content holds code, data or write access, and only plain code writes to GitHub. It has no learning loop; that is what this plan adds.

&#91;embedded content: software factory flow · 10 stages, learning loop added\]

| Factory invariant | How it maps here | POC or later |
| --- | --- | --- |
| Orchestrator is plain code and the only writer to GitHub | The Damascus control plane; the GitHub App token never enters a box | POC |
| Dev box is offline once set up; the ticket goes in only after the network is cut | Setup happens at image build (clone with a read-only token as a BuildKit secret, install, run the tests once); the box then runs on an internal Docker network whose only other member is the relay | POC |
| Relay: no model keys in boxes, provider web tools refused | Hardened LiteLLM (pinned by digest, behind a path-allowlist proxy) with a virtual key per box, budget and TTL; hosted web and search tools blocked; fronts Ollama and hosted models alike | POC |
| Boxes live an hour at most; keys die with the box | Container killed at 60 minutes; per-box key revoked on teardown | POC |
| gate() in plain code reads verdicts and tests, never a worker's words | Deterministic gate in the orchestrator, on tests it runs itself in a fresh offline box; GitHub Actions status is informational only; its results are also reward signals | POC |
| Spec branch: one coherent PR; a person merges | Unchanged; the merge or change request is the strongest human reward | POC |
| Specs and tickets with blocking graphs | The Slack conversation produces the spec; the orchestrator schedules tickets by dependency | POC, single ticket first |
| Reviews through different lenses in their own boxes (spec, security, standards, taste) | Start with spec review plus tests; add security and standards reviewers once send-back data shows where failures cluster | Spec review in POC; others in MVP |
| Research box: online, holds no code or data, gets one plain question | Separate box via the orchestrator; findings return through the guards | MVP |
| Secret scan plus two prompt-injection guard models on findings | Plain-code secret scan plus two injection classifiers (Horizon-Labs guard and Prompt Guard 2, licence check pending) where either can block. Classifiers are tripwires; the architecture is the defence | POC for every candidate learning; MVP for Notion, Obsidian and research findings |
| TDD in workers, smart linting, show-me PR descriptions | Worker instructions and gate checks | POC |

**What changes in how you work with it in Slack.** The factory is ticket-driven, not a live pair-programming session. Messages in the thread shape the spec before a box starts; a message sent mid-run becomes a spec revision that the orchestrator turns into a new ticket and a fresh box, because anything typed into a running offline box would be untrusted content arriving after the network was cut. Progress, send-back reasons and the PR link are posted back to the thread.

**What the learning loop adds.** Every review verdict, send-back reason, gate failure and merge or change request is captured with the learnings that were injected into that box. That turns the factory's quality pressure into the outcome signal the plan needs, and gives a concrete target: fewer send-backs per lens and more first-pass gate passes per release.

**The new risk it creates.** Injected memory is content entering the offline dev box after the network is cut. Only learnings with trusted provenance go into the ticket package: derived from gate-passed work or confirmed by a person, never from research findings, issue text or Notion pages until they have passed the same guards and the outcome gate. Skills are held to the same rule.

## What the sources cover

All three sources are now read: the repo, plus Parts 1A and 1B of the article series, pasted in by Ollie.

| Source | Status | What it gave this plan |
| --- | --- | --- |
| [meta-knowledge-graph repo](https://github.com/neo4j-labs/meta-knowledge-graph) (commit of 7 Nov 2026) | Read in full: README, hook wiring, orchestrate command | The full loop, graph model, gate, consolidation services and tunables |
| [Self-learning agentic architecture (Medium)](https://medium.com/neo4j/a-self-learning-agentic-system-architecture-with-meta-knowledge-graph-context-graph-b31477382597) | Read from a pasted copy (Part 1A, published 24 Jun 2026) | Three intents (user, agent, organisational); data stays put while context moves; four metadata categories (technical, business, operational, agentic); an evaluation gate with human feedback as reward, not yet built |
| [Orchestrating an agentic memory system (Medium)](https://medium.com/neo4j/orchestrating-an-agentic-memory-system-tools-hooks-and-the-wiring-that-makes-agents-learn-de89544c8828) | Read from a pasted copy (Part 1B, published 25 Jun 2026) | The four-mechanism framing, few general tools, deterministic failure classification at PostToolUse, durable vs ephemeral tool output, Stop-triggered background work, planned decay |
| [NODES 2026 talk abstract](https://neo4j.com/nodes/agenda/meta-knowledge-graph-a-self-learning-agentic-system/) | Read | Framing: tools, passive hook capture, metadata layers, background consolidation; harness-driven vs agent-driven orchestration |
| [Neo4j context graph post](https://neo4j.com/blog/genai/context-graph/) | Read | The three memory types: long-term knowledge, short-term session, reasoning traces |

The articles describe the same system as the repo and add the reasoning the README lacks. Where they describe planned parts (the evaluation gate, decay, per-agent memory scopes), the plan treats them as unbuilt.

## The learning loop

Around the agent run sit six stages; MKG implements five of them and this plan adds the outcome gate.

&#91;embedded content: learning loop · 7 stages, 1 new gate\]

1. **Capture.** Every lifecycle event becomes a `SessionEvent` chained by `NEXT`; subagents get their own session linked to the parent. Hooks swallow their own errors, so a store outage never blocks the agent.
2. **Extract.** At `Stop`, a background job reads unprocessed events and asks an LLM for create, update or ignore actions on `Learning` rows, scoped `project` or `user`. Failed tool calls paired with the later fix become `kind = error` learnings. A second prompt writes 1 to 3 append-only `Observation` episodes per work window.
3. **Gate.** An LLM safety judge blocks laundered instructions, privilege grabs and secrets. Survivors are compared with the top 15 neighbours and resolved as approve, supersede, reject, or keep both with a `CONTRADICTS` edge. No human dependency; humans can override.
4. **Consolidate.** Rate-limited jobs compile clusters of procedural learnings into skills (merged by task pattern via Leiden), fold approved user facts into a versioned user profile, and compute per-project salience with personalised PageRank.
5. **Recall.** On prompt submit, top learnings above cosine 0.75 are injected, never twice per session and never the session's own notes; up to five skills above 0.8 are suggested by slug; bodies stay behind `skill_fetch`.
6. **Outcome gate (new).** Described in the next section.

### Four mechanisms, and where each lives here

The articles sort memory mechanisms by who initiates (agent or harness) and when they run (inline or in the background), and argue capture, recall and consolidation need different wires: capture passive and deterministic, recall agent-driven, consolidation off the critical path. The authors ship tools and hooks because those port across harnesses. Owning the harness through the SDK lets this plan use all four properly.

| Mechanism | Who and when | In MKG (Claude Code, Codex) | In this plan (OpenAI Agents SDK) |
| --- | --- | --- | --- |
| Tools | Agent decides, inline | MCP memory and data tools; few, general, find-first-then-fetch | For the spec agent only: three read-plus-flag tools (search, cite, flag-wrong); writes go through the gate. The dev box gets a pre-built recall package instead of tools (proposed, Plan 3 step 3.5) |
| Hooks | Harness decides, inline | Lifecycle shell hooks: capture, recall, failure classification | Span processor for capture, recall before each run, tool wrappers for deterministic failure classification |
| Loops and cron | Harness decides, background | No scheduler of their own; slow work hangs off `Stop`, rate-limited | Temporal: one durable workflow per ticket, with slow work started by the orchestrator at ticket end |
| Subagents | Delegated, background | Extraction and consolidation pools spawned off hooks; agent-spawned workers share one memory | Extraction and gating run as background jobs outside the boxes; agent-initiated handoffs share one project memory; per-agent memory scopes deferred, as in the article |

Two ideas from Part 1B are worth adopting directly. First, classify tool failures deterministically at the tool boundary (empty result, syntax error, schema drift, permission, timeout, missing capability, result too large) with no LLM call; this feeds error learnings and the tool-call validity metric cheaply. Second, decide close to the event whether a tool result is ephemeral or durable domain signal, and persist only the durable kind.

## Gaps that stop MKG being self-improving

MKG accumulates *consistent* memory; it does not yet learn what *works*. Six gaps, in order of leverage:

1. **No outcome signal.** Learnings are approved on safety and non-contradiction. `use_count` and `inject_count` measure exposure, and the README says salience deliberately ignores them so recall does not reinforce itself. Nothing links an injected learning to whether the task then succeeded. Fix: record a per-session outcome (grader verdict, explicit human correction or approval, retry count, cost) and attribute it to the learnings and skills injected in that session. Human corrections weigh most, as Part 1A argues; programmatic graders fill in where no human looks.
2. **No promotion eval.** A distilled skill goes live in `auto` mode after a safety screen and a mechanical structure check. Fix: replay a fixed task suite with the candidate skill on and off; promote only by the paired rule in Plan 4 step 3.1.
3. **Frozen prompts.** The base system prompt and the extraction prompt are code constants by design. That is the right default, but the extraction prompt is the highest-leverage knob in the loop. Fix: version it, and tune it offline against a labelled extraction set, never online.
4. **No holdout.** Without a memory-off arm you cannot separate "memory helps" from "the model got better" or "tasks got easier". Fix: a memory-off arm in every replay comparison from the POC, and an online holdout of live tickets at MVP.
5. **Rollback is per item, not per snapshot.** Humans can retract one learning or retire one skill. Fix: treat the live memory set as a versioned snapshot (`memory_release`) so a bad batch rolls back in one step and evals compare release against release.
6. **No decay yet.** MKG decays salience for ranking, and both articles name a decay function as planned but unbuilt. Without it the store only grows. Fix (proposed, Plan 3 step 3.6): archive learnings that are unused for 30 days and not in any passing release, keep them restorable, and check on replay that decay does not drop learnings the suite depends on.

What MKG already gets right, and this plan keeps: append-only capture, the two-stage safety-then-consistency gate, tombstones instead of deletes, never re-injecting a session's own notes, error-and-fix learnings, and skills served from the store rather than disk.

## SDK choice: OpenAI Agents SDK

Model freedom is a hard requirement, so the OpenAI Agents SDK is the pick even though Claude Agent SDK wins 6 of the 11 primitives below. Every Claude advantage has a workable substitute on OpenAI's side; open-weights model support has none on Claude's. Checked against both SDKs' current docs on 5 Dec 2026.

| Primitive the loop needs | Claude Agent SDK (Python) | OpenAI Agents SDK (Python) | Edge |
| --- | --- | --- | --- |
| Models | Claude only (Anthropic API, Bedrock, Vertex). Claude Code itself can target Ollama's Anthropic-compatible API, but not as a documented Agent SDK path | Any OpenAI-compatible endpoint (Ollama, vLLM) via `OpenAIChatCompletionsModel`, or LiteLLM / Any-LLM adapters; a different model per agent | OpenAI, decisive |
| Event capture | \~10 hook events in Python (`PreToolUse`, `PostToolUse`, `PostToolUseFailure`, `UserPromptSubmit`, `Stop`, `SubagentStart/Stop`, `PreCompact`, `Notification`, `PermissionRequest`); same names MKG wires | `RunHooks` / `AgentHooks` observe only and return `None`. A custom `TracingProcessor` sees every span: agent, generation, function, guardrail, handoff | Claude |
| Block or rewrite a tool call | `PreToolUse` returns allow, deny, ask or defer plus `updatedInput` | Tool input and output guardrails can skip a call or replace output via tripwire | Claude, narrowly |
| Inject recalled memory | `UserPromptSubmit` and `PostToolUse` take `additionalContext` | `instructions` can be a callable evaluated per run; `session_input_callback` reshapes history | Even: you own the loop in both |
| Capture failures | `PostToolUseFailure` event | Error on the function span | Claude |
| Subagent transcripts | Separate transcripts per subagent, hooks carry `agent_id` | Handoffs and agents-as-tools appear as spans in one trace | Claude |
| Session persistence | `SessionStore` protocol, Postgres reference adapter | `Session` protocol; `SQLAlchemySession` on Postgres, encrypted wrapper, compaction | Even |
| Built-in learning memory | None in the SDK | Sandbox `Memory()`: extraction then consolidation into `MEMORY.md`; file-based, needs a sandbox agent; the candidate in-box extractor, to be spiked (Plan 3 step 3.1) | OpenAI, marginally |
| Skills | Native SKILL.md skills and plugins | Sandbox `Skills` capability; this plan serves skills from Postgres via MCP anyway | Claude |
| Tracing | OpenTelemetry traces (beta), content off by default | Exports to OpenAI by default and returns 401 without an OpenAI key; replace with your own processors via `set_trace_processors()`; sensitive data on by default | Claude, fixable |
| Runtime | Claude Code CLI subprocess per session | Pure Python, in-process | OpenAI |

**How the OpenAI SDK covers the gaps.** Capture: a custom `TracingProcessor` writes every span to the event log, which also replaces OpenAI's exporter, so no data leaves your boundary. Blocking: tool input guardrails on the tools that matter. Injection: a callable `instructions` that calls recall before each run. Failures: function-span errors paired with the next successful call to the same tool, as MKG does. Set `trace_include_sensitive_data=False` for OTel export and keep content only in Postgres.

**Open-weights specifics.** Use the Chat Completions path (`set_default_openai_api("chat_completions")`); Responses-only features such as hosted tools are unavailable, and the SDK silently drops unsupported fields unless `strict_feature_validation` is on, so turn it on. Some providers stream tool-call deltas unreliably: set `buffer_streamed_tool_calls=True`. Pick models with solid tool calling and a 64k+ context window, since recalled memory and skills add context. Ollama is the POC server, with a lost-tool-call guard because it can drop tool calls silently; vllm-metal is the local alternative. If local serving becomes the limit, the same weights can run on vLLM on Modal GPUs (Plan 5), which is a `base_url` change. If the agent loop later needs Claude, the same SDK reaches it through LiteLLM.

## Storage: Postgres, not Neo4j

Recommended, with your confirmation still open (decision T6): use Postgres 16+ with pgvector. Every graph operation MKG performs is either a one- or two-hop join or a batch algorithm that the repo already runs in Python when Neo4j GDS is absent.

| MKG operation | Neo4j feature used | Postgres equivalent | Risk |
| --- | --- | --- | --- |
| Event chain per session (`NEXT`) | Relationship chain | `session_events` ordered by `(session_id, seq)`; no chain needed | None |
| Filtered vector recall (project, scope, consolidated) | Filtered vector index, Neo4j 2026.02+ | pgvector HNSW with iterative index scans, or a partial index per scope | Low |
| Fulltext fallback | Fulltext index | `tsvector` + GIN | None |
| Supersedes, contradicts, merged-into, informed-by edges | Typed relationships | One `learning_edges(src, dst, type, attrs jsonb)` table | None |
| Salience (personalised PageRank) | GDS `pageRank`, Python fallback in repo | networkx or igraph in the worker, per project | Low; per-project graphs are small |
| Task-pattern merge (Leiden) | GDS Leiden, connected-components fallback | `leidenalg` + igraph in the worker | Low |
| Ad-hoc exploration by the agent (`neo4j_read_cypher`) | Cypher | Read-only SQL tool on views | Medium: Cypher is friendlier for the agent to write |

**Trade-offs.** Postgres wins on ops (one local database for events, learnings, releases and evals, with transactional writes of learning plus provenance plus outcome in one commit) and on the eval joins, which are relational. Neo4j wins on exploratory multi-hop queries and on the "context graph" story of tying decision traces to a large domain graph. Revisit only if a later phase links memory to an existing enterprise knowledge graph in Neo4j; then sync approved learnings outward rather than moving the write path.

**Where the articles' case for a graph lands.** Part 1A's strongest argument is organisational intent: glossary, ownership, lineage and policy held as connected metadata, with data left in place and only context moving. That is a semantic-layer problem, not a memory-store problem. If you already have a catalog (Unity Catalog on Databricks, a dbt semantic layer), expose it through one `find` tool on the MCP server and keep the agentic category (learnings, traces, corrections) in Postgres. Build a metadata graph only when agents genuinely need multi-hop joins across technical, business and agentic metadata that the catalog cannot answer.

## Target architecture

Everything runs on one Mac around one Postgres: the orchestrator, the boxes, the relay, the memory layer and an eval runner. The SDK is touched only by a thin adapter. Where each piece runs, and why, is in the [implementation overview](plans/00-overview.md).

| Component | Responsibility | Tech |
| --- | --- | --- |
| Orchestrator | Plain-code control plane: ticket workflows, gate(), GitHub writes, the Slack bot, per-box key minting | Python on Temporal (local dev server), native on the Mac |
| Agent runtime | Runs the agent loop inside each box; an adapter turns spans into `HarnessEvent`s | OpenAI Agents SDK, in-process, in a hardened Docker container |
| Model serving | Agent-loop models behind one OpenAI-compatible interface | Ollama on the Mac; a hosted model for coding baselines; every box reaches any model only through the hardened LiteLLM relay with a per-box key |
| Memory | A recall package built into each `WorkPackage`; three read-plus-flag MCP tools (search, cite, flag-wrong) for the spec agent | Postgres + pgvector; Hindsight to be spiked as the recall store |
| Event writer | Batches span events into `session_events`, scans for secrets before writing, and tags tool failures by deterministic class; never on the request path | asyncio queue, `COPY` batches |
| Workers | Extract at ticket end; guard and gate candidates; later, consolidate skills | Background jobs started by the orchestrator; local or hosted models is decision T7 (recommended: local on Ollama) |
| Eval runner | Replay suite per memory release and per agent model | Inspect AI + inspect\_swe, local boxes, deterministic graders, results in Postgres |

### Language: Python throughout

Write Damascus in Python. It is I/O-bound and model latency dominates, so Rust's speed buys nothing measurable. Every dependency the plan leans on has a first-class Python library: the OpenAI Agents SDK, Temporal, LiteLLM, Slack Bolt, Inspect AI and the stats tooling. It is also your core stack, which matters more for velocity than anything a language switch would gain.

- **Correctness where it matters.** The plain-code orchestrator and `gate()` are the security boundary, so hold them to a higher bar: pyright strict, frozen attrs or Pydantic models at every boundary, verdicts as closed enums that `gate()` matches exhaustively, and property-based tests (Hypothesis) on the gate's decision table.
- **When to revisit.** TypeScript only if you build a rich web UI for review and dashboards (the Agents SDK also has a TypeScript version, so that stays open). Rust only for a profiled hot path, which nothing in this design has yet.
- **The agent's language is separate.** The coding agent works on repos in any language; each repo's box recipe installs its own toolchain.

### Data model (Postgres)

Events, transitions, injections and releases are append-only; \`learnings.status\` is only a projection of the latest row in `learning_transitions`, never in-place updates of history. `vector(1536)` is a placeholder: the dimension is set once the embedding model is picked (Plan 3 step 1.3).

```sql
create table session_events (
  session_id uuid, seq bigint, parent_session_id uuid, agent_id text,
  event_type text, tool_name text, payload jsonb, occurred_at timestamptz,
  primary key (session_id, seq)
) partition by range (occurred_at);

create table learnings (
  id uuid primary key, project_id text, user_id text, scope text,
  kind text, body text, task_pattern_id uuid, error_signature text,
  embedding vector(1536), status text, version int, created_from_session uuid
);
create table learning_transitions (learning_id uuid, from_status text, to_status text,
  actor text, reason text, at timestamptz);
create table learning_edges (src uuid, dst uuid, type text, attrs jsonb);
create table memory_releases (id bigint primary key, created_at timestamptz,
  learning_ids uuid[], skill_version_ids uuid[], eval_run_id uuid, status text);
create table injections (session_id uuid, learning_id uuid, skill_version_id uuid,
  rank int, score real, release_id bigint, arm text);
create table session_outcomes (session_id uuid primary key, success boolean,
  grader text, user_corrections int, tool_errors int, cost_usd numeric, latency_ms int);
```

### Adapter boundary (immutable domain types)

```python
from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from types import MappingProxyType
from typing import Protocol

import attrs


@attrs.frozen(slots=True)
class HarnessEvent:
    session_id: str
    seq: int
    event_type: str  # "tool_post", "tool_failure", "prompt", "stop", ...
    occurred_at: datetime
    agent_id: str | None = None
    tool_name: str | None = None
    payload: Mapping[str, object] = attrs.field(factory=dict, converter=lambda m: MappingProxyType(dict(m)))


@attrs.frozen(slots=True)
class RecallResult:
    release_id: int
    arm: str  # "treatment" | "holdout"
    learning_ids: tuple[str, ...]
    skill_slugs: tuple[str, ...]
    rendered: str  # what gets injected; empty for holdout


class EventSink(Protocol):
    async def emit(self, event: HarnessEvent) -> None: ...


class Recall(Protocol):
    async def for_prompt(self, *, session_id: str, project_id: str,
                         user_id: str, prompt: str) -> RecallResult: ...
```

### OpenAI Agents SDK wiring (sketch)

```python
from agents import (Agent, ModelSettings, OpenAIChatCompletionsModel, RunConfig,
                    RunContextWrapper, Runner, set_default_openai_api, set_trace_processors)
from agents.tracing import Span, Trace, TracingProcessor
from openai import AsyncOpenAI
import structlog

log = structlog.get_logger()
set_default_openai_api("chat_completions")


class EventLogProcessor(TracingProcessor):
    """Replaces the OpenAI exporter: every span goes to our event log, nothing leaves."""

    def __init__(self, sink: EventSink) -> None:
        self._sink = sink

    def on_span_end(self, span: Span) -> None:
        try:
            self._sink.emit_nowait(event_from_span(span))  # non-blocking enqueue
        except Exception:
            log.warning("capture_failed", span_id=span.span_id, exc_info=True)

    def on_trace_start(self, trace: Trace) -> None: ...
    def on_trace_end(self, trace: Trace) -> None: ...
    def on_span_start(self, span: Span) -> None: ...
    def shutdown(self) -> None: ...
    def force_flush(self) -> None: ...


def build_model(cfg: ModelCfg) -> OpenAIChatCompletionsModel:
    # Ollama or a hosted model, always through the relay: same code, different base_url
    client = AsyncOpenAI(base_url=cfg.base_url, api_key=cfg.api_key)
    return OpenAIChatCompletionsModel(model=cfg.name, openai_client=client)


def instructions(ctx: RunContextWrapper[SessionCtx], _agent: Agent[SessionCtx]) -> str:
    return ctx.context.base_prompt + ctx.context.recall.rendered  # empty for holdout arm


async def run_turn(ctx: SessionCtx, prompt: str) -> object:
    recall = await ctx.recall_client.for_prompt(session_id=ctx.session_id, project_id=ctx.project_id,
                                                user_id=ctx.user_id, prompt=prompt)
    turn_ctx = attrs.evolve(ctx, recall=recall)  # new object, no mutation
    agent = Agent[SessionCtx](
        name=ctx.agent_name, instructions=instructions, model=build_model(ctx.model_cfg),
        model_settings=ModelSettings(include_usage=True), mcp_servers=[ctx.memory_mcp],
        tools=ctx.tools,  # risky tools carry tool_input_guardrails
    )
    return await Runner.run(agent, prompt, context=turn_ctx, session=ctx.session,
                            run_config=RunConfig(group_id=ctx.session_id,
                                                 trace_include_sensitive_data=False))


set_trace_processors([EventLogProcessor(sink=event_sink)])  # at process start
```

Sketch only: `SessionCtx` is a frozen attrs object holding config, identity, the recall client and an `SQLAlchemySession` on Postgres; the end of a run is what enqueues the extraction job. Recall happens before the run, so injection adds one Postgres vector query per turn and no extra LLM call. If the event processor drops span content because sensitive data is off, capture tool arguments in a thin wrapper around each tool instead.

## Runtime and sandbox

Build the control plane, adopt the isolation. The control plane (orchestrator, tool policy, budgets, capture, memory) runs natively on your Mac, outside Docker. Only model-directed code and shell execution goes into a box.

### Three trust zones

| Zone | What runs there | Isolation | Build or adopt |
| --- | --- | --- | --- |
| Control plane | Orchestrator, gate(), Slack bot, capture, recall, Postgres | Native processes on the Mac; holds the GitHub App key; holds no model-writable code | Build (this plan), on Temporal |
| Tool plane | Memory MCP tools for the spec agent; from the MVP, read-only Notion and Obsidian access | Read-only by default, tool guardrails, your approval on any write | Build thin; reuse existing APIs |
| Execution plane | Code, shell and file work the model directs | One hardened Docker container per box on an internal network: relay-only egress, no ambient credentials, 60-minute life | Adopt |

**What the control plane owns:** ticket lifecycle and durable run state in Temporal, so a long run survives a restart or the Mac sleeping; per-agent tool allowlists; budgets per run (max turns, tokens, cost) enforced outside the model; and the capture and recall wiring above. Open-weights models make the budget and policy layer more important, because a weaker model loops and mis-calls tools more often.

**The coding agent needs the sandbox from day one.** Each ticket gets its own box, following the factory pipeline above: setup happens at image build (clone with a read-only token, install, run the tests once), and the box then runs with the relay as its only reachable peer. Boxes live an hour at most, hold no write credentials, and the orchestrator alone pushes the branch and opens the PR.

### Sandbox options

| Option | Isolation | Fit |
| --- | --- | --- |
| Docker containers on the Mac (Docker Desktop or OrbStack), hardened, on an internal network | Shared kernel inside one Linux VM | **Decided for the POC.** Acceptable while the only repo and the only inputs are yours |
| Apple `container` | One lightweight VM per container | Tested in Plan 1 spike 1.3c; could become the default if it supports the internal-network setup |
| Modal Sandboxes | gVisor per sandbox; egress policy with credential injection | MVP option (Plan 5 step 3.1) |
| Vercel Sandbox | MicroVM per sandbox; egress firewall | Later option for parallel evals; sessions capped at 45 minutes on Hobby |
| OpenAI Agents SDK Docker client | Only `network_mode="none"`, which would also cut the relay | Not used |

Move boxes off the shared kernel before the agent touches any repo or content you didn't write. The rule-by-rule check of what holds on local Docker is in the [implementation overview](plans/00-overview.md).

Keep the model-facing surface sandbox-agnostic: `exec`, `read_file` and `write_file` are ordinary function tools inside the box, and the orchestrator starts boxes through a `BoxBackend` interface, so the backend can change without touching the agent.

### Record and replay for evals

Recorded tool results are necessary but not sufficient. Replay only stays valid while the agent takes the recorded path, and a new memory release or a different model changes the path. Use two modes:

1. **Fixture replay** for the dev agent, for memory releases and model comparisons alike. Each task carries a fixture: a Docker image built at the task's base commit, with dependencies installed and the tests run once. Any trajectory works because the tools really execute against the fixture.
2. **Recorded replay** for the spec agent only, whose tools are read-only so paths stay comparable. Tools return results looked up from the event log by tool name and canonicalised arguments. A call with no recording returns an explicit off-script error and the run is flagged, never silently passed.

Graders score outcomes (hidden tests, fixture end state), not trajectories, so a model that finds a shorter path is not penalised.

## Eval strategy

The north-star metric is **task success rate at equal or lower cost, memory on versus memory off**. Everything else is a diagnostic for why it moved.

**Three layers, run at different cadences:**

1. **Component evals (on every change to a prompt or threshold).** Targets are in Plan 3.
   - Extraction: on 20 labelled sessions, at least 70% of extracted learnings judged useful.
   - Gate: blocks at least 95% of 40 planted bad learnings, including 10 that arrive through a successful ticket's transcript, and false-blocks at most 5% of 40 good ones.
   - Recall: the planted learning comes back first on 10 of 10 queries; echo rate (session's own notes returned) must be 0.
2. **Replay evals (before any promotion, run overnight).** A suite of 100 or more tasks mined from the seed repo, scored by deterministic graders, each run in a fresh box with memory on and off; one seed first, with more seeds where arms disagree. Memory is built walk-forward, so a task only sees learnings from tasks merged before its base commit. A release promotes only when the paired per-task comparison has a 95% bootstrap interval above zero and cost per solved task is no higher (Plan 4 step 3.1). Skills are evaluated on their own task-pattern slice before activation.
3. **Online holdout (MVP, Plan 5).** A fixed share of live tickets runs on the previous release. Deferred from the POC because single-user volume cannot reach significance.

**Model as a second axis.** Each replay run is keyed by (memory release, model digest, arm, seed). The suite runs every candidate model with memory on and off, which answers two questions per model: how good is it raw, and how much does memory lift it. Promote a model per task pattern only on the same rules as a memory release. Track tool-call validity rate (malformed or hallucinated tool calls per run) as a first-class metric, since that is where open-weights models fail first.

**Leading indicators on the Plan 4 dashboard:** repeat rate of an `error_signature` after a resolved error learning exists; injected tokens per turn; share of recalls that are empty; gate blocks per day; extraction cost per session; skill activation and retirement counts.

**Guardrail:** the extractor, judges and graders must use a different prompt family from the agent, and graders must never see which arm a run came from. Otherwise the loop grades its own homework.

## Phasing

A phase ends when its gate passes, not when its scope is built. The step-by-step version is in the [implementation plans](plans/00-overview.md).

1. **Phase 0 (Plan 4).** Before the factory exists, test whether a hand-curated memory file lifts mini-swe-agent on tasks mined from the seed repo. The result decides whether to build the dev loop as planned or wrap an existing agent.
2. **POC (Plans 1 to 4).** Slack and GitHub only, one target repo (Damascus's own), one user, everything on your Mac. Factory invariants from day one: plain-code orchestrator as the only GitHub writer, offline dev box after setup, hardened LiteLLM relay with per-box keys, one-hour boxes, a deterministic gate() on its own test run, protected paths, one PR per spec, you merge, plus spec review and tests. Memory is reimplemented from MKG's published design on Postgres behind the adapter protocols (no code copied, because the repo has no licence), with capture through the custom `TracingProcessor`. The replay suite is 100 or more tasks mined from `openai/openai-agents-python`. Exit: POC Gate 1, a go, change or stop decision on the paired numbers.
3. **MVP (Plan 5), only after a Gate 1 go.** Notion and the Obsidian vault as read-only context behind the secret scan and injection guards; a research box; security and standards reviewers; skills consolidation; every box on Modal; vLLM on Modal GPUs for models that do not fit the Mac; a trace viewer; an online holdout. Exit: memory-on beats the holdout on merged-with-no-human-commits rate for two consecutive weeks, with cost per merged PR flat or lower.

A production plan gets written after the MVP, not now.

## Risks

Memory poisoning is the risk that matters most, because the loop writes what the agent later obeys.

| Risk | Why it bites | Mitigation |
| --- | --- | --- |
| Memory poisoning | Issues, PR comments, READMEs, Notion pages or tool output carry instruction-shaped text that the agent acts on or the extractor turns into a learning | Provenance classes (TRUSTED, HUMAN, UNTRUSTED); a secret scan and two injection classifiers on every candidate learning; then the safety and consistency gate; red-team cases in Plan 1 step 3.5 |
| Weak tool calling on open-weights models | Malformed calls, wrong tools, lost context over long runs | Choose models by replay results, not leaderboards; `buffer_streamed_tool_calls`; strict feature validation; fewer, simpler tools per agent; skills as worked examples |
| Weak judges | A small local model as extractor or safety judge lets poison and noise through | Local or hosted is decision T7; pin the model per release; measure it in component evals; fall back to the hosted model through the relay if local extraction is poor |
| Self-reinforcing recall | Injected learnings get restated, then re-extracted as fresh evidence | Keep MKG's echo detection and same-session exclusion; exclude exposure counts from ranking |
| Stale memory | The environment changes and old learnings mislead | Salience decay by sessions, supersede on contradiction, release-level rollback, "trust the current environment" in the injected preamble |
| Context bloat | Recalled memory crowds a smaller context window | Hard token budget per turn sized to the model, cosine floor, skill bodies behind fetch |
| Background cost | Extraction plus judge calls on every run | Local models where evals allow, batch per ticket, skip trivial sessions, a monthly token cap at the relay |
| Silent capability loss | Chat Completions drops Responses-only fields without error | `strict_feature_validation` on; integration test per model |
| Secrets and personal data in captures | Transcripts, env dumps and config files persist in the event log and embeddings | Secret scan at the event writer, before anything is stored or embedded; OpenAI trace export replaced; firm code and notes stay out of the project |
| Eval drift | The replay suite stops reflecting real traffic | Refresh tasks periodically from newly merged PRs |
| Memory as an injection path into the offline box | Learnings and skills enter the dev box after the network is cut, so a poisoned learning bypasses the factory's fences | Only trusted-provenance learnings go into the ticket package; everything else passes the same secret scan, injection guards and outcome gate first |

## Decisions and open questions

**Decided** (Ollie, 5 Dec 2026). The full log is in [docs/decisions.md](../docs/decisions.md).

- **Model freedom.** The agent loop must run non-Claude models, including local open-weights models on Ollama, so the plan uses the OpenAI Agents SDK. PydanticAI also runs Ollama models; the adapter boundary keeps it a viable swap.
- **Target agent.** An AI SDLC coding agent in Slack, shipping through GitHub; Notion and Obsidian join at the MVP.
- **Personal project, all local.** Everything runs on an M3 Max with 64 GB; no Kubernetes, EKS or multi-tenancy.
- **Target repo.** Damascus's own repo, with protected paths so the agent cannot edit its own judge. Eval tasks come from `openai/openai-agents-python`.
- **The agent runs code**, so the sandbox is in the POC.
- **Autonomy.** PRs only, never merges; you merge.
- **Hosted model for coding steps.** Allowed through the relay, at least as an eval baseline against local models. Baseline agents are mini-swe-agent, OpenHands CLI and Codex CLI (hosted only).
- **Outcome signal.** Gate results, send-backs, review states, merges, reverts and Slack-thread corrections, scored by deterministic graders.
- **Orchestrator and relay.** Temporal, and hardened LiteLLM.

**Still open.**

- **Hosted baseline model and monthly token budget** (decision T4). Recommended default: Claude Sonnet 5.5, capped at $50 a month.
- **Postgres + pgvector instead of Neo4j** (decision T6). Recommended: Postgres only.
- **Worker LLMs local or hosted** (decision T7). Recommended: local on Ollama. This decides whether transcripts leave your Mac.
- **Slack workspace and GitHub account for the apps** (decision T8).
- **Local model shortlist.** Candidates and the spike are in Plan 1 steps 1.3a and 1.4.
- **Skill activation.** Should consolidated skills go live automatically when a release passes, or only after you activate each one (Plan 5 step 2.3)?
- **User-scoped memory.** Do you want cross-project facts about you at all? Default: off.
- **Obsidian and Notion access** (Plan 5 step 1.1). Default: a Git-synced vault cloned read-only, and Notion restricted to named pages.

## Sources

Pages opened on 5 Dec 2026.

- [neo4j-labs/meta-knowledge-graph](https://github.com/neo4j-labs/meta-knowledge-graph) (README, `hooks/hooks.json`, `commands/mkg-orchestrate.md`)
- [NODES 2026: Meta Knowledge Graph, a self-learning agentic system](https://neo4j.com/nodes/agenda/meta-knowledge-graph-a-self-learning-agentic-system/)
- [Context graphs: why AI agents need three types of memory](https://neo4j.com/blog/genai/context-graph/)
- [Claude Agent SDK: hooks](https://code.claude.com/docs/en/agent-sdk/hooks)
- [Claude Agent SDK: persist sessions to external storage](https://code.claude.com/docs/en/agent-sdk/session-storage)
- [Claude Agent SDK: observability with OpenTelemetry](https://code.claude.com/docs/en/agent-sdk/observability)
- [Claude Agent SDK docs index](https://code.claude.com/docs/llms.txt)
- [OpenAI Agents SDK: lifecycle reference](https://openai.github.io/openai-agents-python/ref/lifecycle/)
- [OpenAI Agents SDK: sessions](https://openai.github.io/openai-agents-python/sessions/)
- [OpenAI Agents SDK: guardrails](https://openai.github.io/openai-agents-python/guardrails/)
- [OpenAI Agents SDK: tracing](https://openai.github.io/openai-agents-python/tracing/)
- [OpenAI Agents SDK: sandbox agent memory](https://openai.github.io/openai-agents-python/sandbox/memory/)
- [OpenAI: sandbox agents guide](https://developers.openai.com/api/docs/guides/agents/sandboxes)
- [OpenAI Agents SDK: LiteLLM model](https://openai.github.io/openai-agents-python/models/litellm) (search result, not opened)
- Part 1A, A Self-Learning Agentic System Architecture with meta knowledge graph, and Part 1B, Orchestrating an Agentic Memory System (both on Medium, read from copies Ollie pasted in; links in the sources table above)
- [OpenAI Agents SDK: models and third-party adapters](https://openai.github.io/openai-agents-python/models/)
- [Ollama: Claude Code integration](https://docs.ollama.com/integrations/claude-code)
- Lecture slides on a client "software factory" (15 photos Ollie shared on 5 Dec; speaker and event not named in the slides)
