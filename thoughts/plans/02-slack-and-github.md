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
- [x] 2.3 Approve and revise buttons `AUTONOMOUS`: `damascus.chat`; no Slack listener calls it yet
- [x] 2.4 Mid-run messages `AUTONOMOUS`: `damascus.chat` and `damascus.tickets`; cancelled box removal tested on a Temporal server
- [x] 3.1 Progress posts `AUTONOMOUS`: `damascus.progress` and the workflow; `damascus.service` calls `flush` on a timer once given a sender, and no Slack sender exists yet
- [x] 3.2 Capture thread corrections `AUTONOMOUS`: `human_signals`; nothing yet reads them
- [x] 3.3 Capture GitHub outcomes `AUTONOMOUS`: `damascus.github_events`, polled by `damascus.service` and, if turned on, received by `damascus.webhook`; neither has run against GitHub, which has no App yet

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

If code-owner review can be required here, add CODEOWNERS for the protected paths in this step (T29), with a test that it covers the orchestrator's rule. That needs a paid plan or a public repository, which is your call.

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

- **Status:** Built
- **Gate:** \[AUTONOMOUS\]
- **Goal:** Only your button press turns a spec into a `Ticket` (Plan 1 step 1.1)
- **In and out:** In: spec draft. Out: ticket
- **Risk:** Approval spoofed by another user
- **Done when:** Button handler checks user id against the allowlist

**As built (6 Dec).** `damascus.chat.Chat.on_button` hears only users on the allowlist (anyone else is logged and ignored) and acts only on the newest draft: a press on an older one answers `STALE`. Approve applies `APPROVED` and starts the ticket's workflow; revise applies `SPEC_REVISED` and asks for a new draft. `on_draft` stores the spec agent's `SpecDraft`, its base commit and a revision number in `thread_drafts` (migration `0011`), and the button carries that revision. The ticket id is derived from the thread and revision, so a press delivered twice starts the same workflow, and `TemporalBuilds` starts it with an id policy that refuses to run a finished ticket again. Tests: a stranger's approve does nothing; an old draft's button does nothing; a repeated press asks for one ticket. Not done: no Slack listener (Bolt, T28) turns a press into this call, because step 1.2 is not done; the base commit is still passed in by the caller: `pr.head_commit` reads the default branch's tip through the API (and `installation_token` can ask for read-only permissions for it), but nothing calls it until the listener exists.

#### 2.4 Mid-run messages

- **Status:** Built
- **Gate:** \[AUTONOMOUS\]
- **Goal:** A new message during BUILDING becomes a spec revision and a new ticket, never a live edit to a running box
- **In and out:** In: message. Out: revision event, new ticket
- **Risk:** Old and new box both open PRs
- **Done when:** Old box cancelled before the new ticket starts (test)

**As built (6 Dec).** A message while a ticket is BUILDING or IN_REVIEW applies `SPEC_REVISED`, records the correction and calls `Builds.cancel` for the running revision. `TemporalBuilds.cancel` returns only when the workflow has ended, and the box activities heartbeat and are started with `WAIT_CANCELLATION_COMPLETED`, so the activity's `finally` has removed the box by then (checked on a real Temporal server with a box that takes 0.5 s to remove itself; with `TRY_CANCEL` the test fails). Approving a later revision cancels every earlier one first, so a message that never reached the handler cannot leave two tickets running. An open PR of the superseded revision is left for you to close. Not done: no Slack listener calls it.

### Phase 3: Feedback and signal capture — you see what is happening, the loop sees how it went

#### 3.1 Progress posts

- **Status:** Built
- **Gate:** \[AUTONOMOUS\]
- **Goal:** Post box started, gate result, send-back reason (enum, not prose), PR link, cost
- **In and out:** In: orchestrator events. Out: Slack messages
- **Risk:** Noisy threads
- **Done when:** At most one message per state change

**As built (6 Dec).** The workflow calls the `post_progress` activity at box start, send-back, escalation, abort, gate pass, PR opened and merge. `damascus.progress.record` stores one row in `progress_posts`, unique on (ticket, kind, attempt), so a retried activity or a replayed workflow posts once, and builds the text from enums and numbers only; the one string is the PR's `https://` address. A PR-opened post also moves the thread to IN_REVIEW, and an escalation or abort sends it back to drafting, which closes the note that `BUILD_ESCALATED` was applied by hand. `flush` sends unsent posts oldest first and stops at the first failure, so an outage only delays them; a post sent just before a crash is sent again. A thread that cannot be told never stops the ticket (tested). `damascus.service` calls `flush` every `DAMASCUS_FLUSH_SECONDS` (15), on a worker thread with its own connection, through the sender passed to `service.main(post=...)`; with none, the posts stay queued and the log says so. Not done: no Slack sender exists yet, and the merged post is queued by the workflow, so it waits for the merge signal that the GitHub side sends.

#### 3.2 Capture thread corrections

- **Status:** Built
- **Gate:** \[AUTONOMOUS\]
- **Goal:** Store your corrections and revisions as `human_signal` events for Plan 3
- **In and out:** In: Slack events. Out: events
- **Risk:** Missing the link between a correction and the ticket it corrects
- **Done when:** Every correction event carries ticket id and spec revision

**As built (6 Dec).** A message while a draft is waiting, a ticket is building or a PR is open, and a press of revise, each store a `human_signals` row (migration `0011`): kind, user, thread state, and the ticket id and spec revision it corrects. A correction can name its ticket before the ticket exists because ids are derived from the thread and revision. The table has no text column, the message goes only to the spec agent, and the rows cannot be updated, deleted or truncated; a redelivered event stores one row. Not done: nothing reads these rows yet (Plan 3's capture), and `outcomes.record_correction`, which counts corrections on a session's outcome row, is not called from here since a correction can come before any session exists.

#### 3.3 Capture GitHub outcomes

- **Status:** Built
- **Gate:** \[AUTONOMOUS\]
- **Goal:** Store PR review states, merge, close without merge, revert within 14 days
- **In and out:** In: GitHub webhooks via the App. Out: events
- **Risk:** Webhook delivery gaps
- **Done when:** Nightly reconcile against the GitHub API finds no missing outcomes

**As built (6 Dec).** `damascus.github_events` checks a webhook's `X-Hub-Signature-256` over the raw body, then stores what a delivery says in `github_outcomes` (opened, review approved, changes requested or commented, merged, closed without a merge, reverted within 14 days of the merge; a revert is a PR whose body says `Reverts owner/repo#N`). Only a PR on a branch the factory named, for a ticket a thread produced for that same repository (`thread_drafts.repo`), is ours, so a pull request that borrows another ticket's branch name in a different repository is ignored. A merge moves the thread to DONE, a close to ABANDONED, records the merge on the ticket's outcome row and signals the workflow; the head the PR was opened at comes only from the `opened` delivery, so a merge seen first by reconcile leaves human commits unknown, which never earns TRUSTED. `reconcile` reads every PR and its reviews through the API and stores what is missing; it returns the number it added, so 0 means no delivery was lost (tested by dropping the deliveries for one PR). **The service (6 Dec).** `python -m damascus.service` (`just serve`) is the process that runs this. Polling is the primary path, since a Mac behind a router has no address GitHub can reach: `reconcile` runs at start and then every `DAMASCUS_RECONCILE_SECONDS` (300), on a worker thread so the blocking API calls never stall the Temporal worker; the workflow signal for a merge goes back to the main loop. The service is not tied to one repository: a draft now stores the repository its ticket is for (`thread_drafts.repo`, migration `0013`, set by `damascus.chat`; earlier drafts have none and are not polled), and each run reconciles every repository that has a ticket with no merge or close recorded, one after another, each with its own read-only installation token and connection. A repository that fails is logged and the others still run; with no tickets nothing is asked of GitHub. It needs `DAMASCUS_APP_ID` and `DAMASCUS_APP_KEY`; if one is missing or the key is not a file, reconcile is off, the log names what is missing and the rest keeps running. A tick that fails is logged and tried again at the next interval. SIGINT or SIGTERM stops the jobs and the server, then the worker (running box activities get 30 seconds to clean up); a second signal ends the process at once. The Temporal address and namespace are the `DAMASCUS_TEMPORAL_ADDRESS` (`localhost:7233`) and `DAMASCUS_TEMPORAL_NAMESPACE` settings, read by `tickets.connect`, which the Slack side should use for its own client. The Slack sender and listener are not imported: `service.main(post=..., jobs=[...], listeners=[...])` takes them, so wiring a Slack app in is a few lines in a separate entry point.

The webhook server (`damascus.webhook`) is off unless `DAMASCUS_WEBHOOK_ENABLED=true`, and also needs `DAMASCUS_WEBHOOK_SECRET` in the environment, never a setting since settings are handed to every box. After the signature check it reads `repository.full_name` from the payload, checks it against the repository pattern a ticket uses, and ignores, with a log line, a delivery for a repository no ticket here was made for. It listens on `127.0.0.1:8787` (`DAMASCUS_WEBHOOK_HOST`, `DAMASCUS_WEBHOOK_PORT`), answers only `POST /github`, refuses a body over `DAMASCUS_WEBHOOK_MAX_BYTES` (1,000,000) without reading it, checks the signature over the raw body before parsing, and answers 204 only after the handlers have committed (500 otherwise, and the next poll finds the fact). A delivery repeated by GitHub is stored once, by the writer's unique key. Exposing it to GitHub needs a tunnel (for example `cloudflared` or `ngrok`) or a port forward that the owner sets up and points the App's webhook URL at, with the same secret; nothing here sets one up. Not done: the App's webhook secret and the App itself do not exist (steps 1.1 and 1.3), so neither path has run against GitHub; the poll's blocking calls are not cancelled on shutdown, so a stop waits for a poll in progress.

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
