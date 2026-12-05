# Plan 2: Slack and GitHub surface

## Project goal

Let you build with the agent from a Slack thread: describe what you want, agree a spec with a spec agent, approve it with a button, watch progress, and get a PR link back. Every human signal along the way (corrections in the thread, PR review states, merge, close, revert) is captured as an event, because those are the reward signals the learning loop runs on.

## Confirmed decisions

- **POC integrations are Slack and GitHub only**; Notion and Obsidian are MVP (Plan 5). Reason: keep the trust surface small until Gate 1.
- **Orchestrator is the only GitHub writer, through a GitHub App.** Boxes and the Slack bot never hold a write token.
- **You merge.** The App has no merge permission.
- **The spec agent has no code execution and no write access**; it only drafts the spec the orchestrator turns into a ticket.
- **Human corrections are a reward signal** for the learning loop (design doc, Gap 2).

## Key unresolved issues

- **Personal project** (Ollie, 5 Dec): personal Slack workspace and personal GitHub account. Before Phase 1, check that your employment contract's IP and outside-activity terms allow a personal project in this area, and keep firm code and notes out of it (audit H6). This is a check for you, not a blocker on design work.
- **Slack workspace and GitHub owner for the apps** \[TBC\] (decision T8) · which personal workspace and account · you. **Phase 1 cannot start without it.**
- **Who may talk to the bot** \[TBC\] · default proposed: only you, by Slack user id · you, step 1.2.
- **Slack bot framework** \[TBC\] · the open source research recommends Bolt for Python in Socket Mode, inside the orchestrator only; not yet confirmed · you.
- **Turnaround the POC needs** \[TBC\] · each round trip can take up to an hour of box time; if that is slower than doing the work yourself, usage drops and the loop starves (audit M3) · you: what time to first PR would make you actually use it?

## Phased plan

### Phase 1: Accounts and permissions — the apps exist with the least access that works

| # | Step | Gate | Goal | I/O | Risks | Acceptance criteria |
| --- | --- | --- | --- | --- | --- | --- |
| 1.1 | GitHub App with minimal permissions | \[NEEDS APPROVAL\] Is this permission set right: contents read/write on the Damascus repo only, pull requests write, checks read, no admin, no merge? | Credential the orchestrator uses for clone tokens and PRs | In: GitHub owner (T8). Out: App id, private key in a secret store | Over-broad scopes; key on disk | App installed on one repo only; key only in the secret store; scope list matches the approved set |
| 1.2 | Slack app in Socket Mode with an allowlist | \[NEEDS APPROVAL\] Are these scopes right (app\_mentions:read, chat:write, channels:history for one channel, reactions:read), and is the allowlist just you? | Bot that only hears allowed users in allowed channels | In: Slack workspace (T8). Out: app tokens in secret store | Anyone in the channel can drive the agent | Message from a non-allowlisted user is ignored and logged |
| 1.3 | Branch protection on the Damascus repo | \[NEEDS APPROVAL\] Require one human approval and passing CI on main, and block the App from bypassing? | Make "you merge" a platform rule, not a convention | In: repo admin. Out: protection rules | App or admin bypass left on | Test PR from the App cannot merge without your review |

### Phase 2: Conversation to spec — a thread becomes an approved ticket

| # | Step | Gate | Goal | I/O | Risks | Acceptance criteria |
| --- | --- | --- | --- | --- | --- | --- |
| 2.1 | Thread state machine | \[AUTONOMOUS\] | Each Slack thread is one spec with states DRAFTING, AWAITING\_APPROVAL, BUILDING, IN\_REVIEW, DONE, ABANDONED | In: Slack events. Out: state rows in Postgres | Lost state on restart | Restart mid-thread resumes in the right state (test) |
| 2.2 | Spec agent | \[AUTONOMOUS\] | Draft a spec with acceptance tests from the conversation, using recall (Plan 3) once available | In: thread text, repo file tree (read only). Out: spec draft | Injection via pasted text steers the spec | Spec agent has no tools beyond read-only repo listing and memory recall; tool list asserted in test |
| 2.3 | Approve and revise buttons | \[AUTONOMOUS\] | Only your button press turns a spec into a `Ticket` (Plan 1 step 1.1) | In: spec draft. Out: ticket | Approval spoofed by another user | Button handler checks user id against the allowlist |
| 2.4 | Mid-run messages | \[AUTONOMOUS\] | A new message during BUILDING becomes a spec revision and a new ticket, never a live edit to a running box | In: message. Out: revision event, new ticket | Old and new box both open PRs | Old box cancelled before the new ticket starts (test) |

### Phase 3: Feedback and signal capture — you see what is happening, the loop sees how it went

| # | Step | Gate | Goal | I/O | Risks | Acceptance criteria |
| --- | --- | --- | --- | --- | --- | --- |
| 3.1 | Progress posts | \[AUTONOMOUS\] | Post box started, gate result, send-back reason (enum, not prose), PR link, cost | In: orchestrator events. Out: Slack messages | Noisy threads | At most one message per state change |
| 3.2 | Capture thread corrections | \[AUTONOMOUS\] | Store your corrections and revisions as `human_signal` events for Plan 3 | In: Slack events. Out: events | Missing the link between a correction and the ticket it corrects | Every correction event carries ticket id and spec revision |
| 3.3 | Capture GitHub outcomes | \[AUTONOMOUS\] | Store PR review states, merge, close without merge, revert within 14 days | In: GitHub webhooks via the App. Out: events | Webhook delivery gaps | Nightly reconcile against the GitHub API finds no missing outcomes |

## Risks & fallbacks

| Risk | Fallback |
| --- | --- |
| Prompt injection through Slack text or pasted content | Allowlisted users only; spec agent has no write tools; Plan 3 guards every candidate learning; Plan 5 adds guards on Notion and Obsidian content |
| Token leak from the Slack or GitHub side | Only the orchestrator holds the App key; it mints short-lived installation tokens per action |
| Slack Socket Mode needs the orchestrator online | Orchestrator runs on your Mac; when the Mac sleeps, tickets pause and resume (no public endpoint needed) |
| Too slow to be worth using | Track time to first PR from day one; shrink tickets before adding features |
| Slack outage stalls work | Tickets keep running; posts queue and replay |

## Overall acceptance criteria

- You can go from a Slack message to an open PR without touching any other tool, and nobody else can.
- Every PR outcome and thread correction appears as an event within 5 minutes (or after the nightly reconcile).
- No credential with write access exists outside the orchestrator.
