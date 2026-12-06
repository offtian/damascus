# Plan 2: Slack and GitHub surface

## Project goal

Let you build with the agent from a Slack thread: describe what you want, agree a spec with a spec agent, approve it with a button, watch progress, and get a PR link back. Every human signal along the way (corrections in the thread, PR review states, merge, close, revert) is captured as an event, because those are the reward signals the learning loop runs on.

## Where it stands

Ticked means built and checked; the note says what is still missing.

- [ ] 1.1 GitHub App with minimal permissions `NEEDS APPROVAL`
- [ ] 1.2 Slack app in Socket Mode with an allowlist `NEEDS APPROVAL`
- [ ] 1.3 Branch protection on the Damascus repo `NEEDS APPROVAL`
- [x] 2.1 Thread state machine `AUTONOMOUS`: pure transition table and a Postgres store; nothing sends it events yet
- [x] 2.2 Spec agent `AUTONOMOUS`: runs in a box from the repository image; nothing starts it yet
- [ ] 2.3 Approve and revise buttons `AUTONOMOUS`
- [ ] 2.4 Mid-run messages `AUTONOMOUS`
- [ ] 3.1 Progress posts `AUTONOMOUS`
- [ ] 3.2 Capture thread corrections `AUTONOMOUS`
- [ ] 3.3 Capture GitHub outcomes `AUTONOMOUS`

## Confirmed decisions

- **POC integrations are Slack and GitHub only**; Notion and Obsidian are MVP (Plan 5). Reason: keep the trust surface small until Gate 1.
- **Orchestrator is the only GitHub writer, through a GitHub App.** Boxes and the Slack bot never hold a write token.
- **You merge.** The App has no merge permission.
- **The spec agent has no code execution and no write access**; it only drafts the spec the orchestrator turns into a ticket.
- **Human corrections are a reward signal** for the learning loop (design doc, Gap 2).

## Open items

- [ ] Slack workspace and GitHub owner for the apps (T8). Phase 1 cannot start without it.
- [ ] Employment contract check before Phase 1 (T3).
- [ ] Allowlist: step 1.2. Bot framework: Bolt for Python in Socket Mode inside the orchestrator (T28, decided under delegation (Fable 5.2), 6 Dec), added when Phase 2 starts.
- [ ] Target turnaround (time to first PR) is not set; it is tracked from day one (see Risks).

## Phased plan

### Phase 1: Accounts and permissions — the apps exist with the least access that works

#### 1.1 GitHub App with minimal permissions

- **Status:** Not built
- **Gate:** \[NEEDS APPROVAL\] Is this permission set right: contents read/write on the Damascus repo only, pull requests write, checks read, no admin, no merge?
- **Goal:** Credential the orchestrator uses for clone tokens and PRs
- **In and out:** In: GitHub owner (T8). Out: App id, private key in a secret store
- **Risk:** Over-broad scopes; key on disk
- **Done when:** App installed on one repo only; key only in the secret store; scope list matches the approved set

#### 1.2 Slack app in Socket Mode with an allowlist

- **Status:** Not built
- **Gate:** \[NEEDS APPROVAL\] Are these scopes right (app\_mentions:read, chat:write, channels:history for one channel, reactions:read), and is the allowlist just you?
- **Goal:** Bot that only hears allowed users in allowed channels
- **In and out:** In: Slack workspace (T8). Out: app tokens in secret store
- **Risk:** Anyone in the channel can drive the agent
- **Done when:** Message from a non-allowlisted user is ignored and logged

#### 1.3 Branch protection on the Damascus repo

- **Status:** Not built
- **Gate:** \[NEEDS APPROVAL\] Require one human approval and passing CI on main, and block the App from bypassing?
- **Goal:** Make "you merge" a platform rule, not a convention
- **In and out:** In: repo admin. Out: protection rules
- **Risk:** App or admin bypass left on
- **Done when:** Test PR from the App cannot merge without your review

### Phase 2: Conversation to spec — a thread becomes an approved ticket

#### 2.1 Thread state machine

- **Status:** Built
- **Gate:** \[AUTONOMOUS\]
- **Goal:** Each Slack thread is one spec with states DRAFTING, AWAITING\_APPROVAL, BUILDING, IN\_REVIEW, DONE, ABANDONED
- **In and out:** In: Slack events. Out: state rows in Postgres
- **Risk:** Lost state on restart
- **Done when:** Restart mid-thread resumes in the right state (test)

#### 2.2 Spec agent

- **Status:** Built
- **Gate:** \[AUTONOMOUS\]
- **Goal:** Draft a spec with acceptance tests from the conversation, using recall (Plan 3) once available
- **In and out:** In: thread text, repo file tree (read only). Out: spec draft
- **Risk:** Injection via pasted text steers the spec
- **Done when:** Spec agent has no tools beyond read-only repo listing and memory recall; tool list asserted in test

#### 2.3 Approve and revise buttons

- **Status:** Not built
- **Gate:** \[AUTONOMOUS\]
- **Goal:** Only your button press turns a spec into a `Ticket` (Plan 1 step 1.1)
- **In and out:** In: spec draft. Out: ticket
- **Risk:** Approval spoofed by another user
- **Done when:** Button handler checks user id against the allowlist

#### 2.4 Mid-run messages

- **Status:** Not built
- **Gate:** \[AUTONOMOUS\]
- **Goal:** A new message during BUILDING becomes a spec revision and a new ticket, never a live edit to a running box
- **In and out:** In: message. Out: revision event, new ticket
- **Risk:** Old and new box both open PRs
- **Done when:** Old box cancelled before the new ticket starts (test)

### Phase 3: Feedback and signal capture — you see what is happening, the loop sees how it went

#### 3.1 Progress posts

- **Status:** Not built
- **Gate:** \[AUTONOMOUS\]
- **Goal:** Post box started, gate result, send-back reason (enum, not prose), PR link, cost
- **In and out:** In: orchestrator events. Out: Slack messages
- **Risk:** Noisy threads
- **Done when:** At most one message per state change

#### 3.2 Capture thread corrections

- **Status:** Not built
- **Gate:** \[AUTONOMOUS\]
- **Goal:** Store your corrections and revisions as `human_signal` events for Plan 3
- **In and out:** In: Slack events. Out: events
- **Risk:** Missing the link between a correction and the ticket it corrects
- **Done when:** Every correction event carries ticket id and spec revision

#### 3.3 Capture GitHub outcomes

- **Status:** Not built
- **Gate:** \[AUTONOMOUS\]
- **Goal:** Store PR review states, merge, close without merge, revert within 14 days
- **In and out:** In: GitHub webhooks via the App. Out: events
- **Risk:** Webhook delivery gaps
- **Done when:** Nightly reconcile against the GitHub API finds no missing outcomes

## Risks & fallbacks

| Risk | Fallback |
| --- | --- |
| Prompt injection through Slack text or pasted content | Allowlisted users only; spec agent has no write tools; Plan 3 guards every candidate learning; Plan 5 adds guards on Notion and Obsidian content |
| Token leak from the Slack or GitHub side | Only the orchestrator holds the App key; it mints short-lived installation tokens per action |
| Slack Socket Mode needs the orchestrator online | Orchestrator runs on your Mac; when the Mac sleeps, tickets pause and resume (no public endpoint needed) |
| Too slow to be worth using | Track time to first PR from day one; shrink tickets before adding features |
| Slack outage stalls work | Tickets keep running; posts queue and replay |

## Overall acceptance criteria

- [ ] You can go from a Slack message to an open PR without touching any other tool, and nobody else can.
- [ ] Every PR outcome and thread correction appears as an event within 5 minutes (or after the nightly reconcile).
- [ ] No credential with write access exists outside the orchestrator.
