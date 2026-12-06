-- What the Slack and GitHub side keeps: the drafts a thread produced (one ticket per draft), the
-- messages the orchestrator owes the thread, what the human said that changed a spec, and what
-- GitHub reported about a pull request. None of it holds message text or anything an agent wrote
-- except the spec itself, and none of it can be edited after it is written, apart from marking
-- a post as sent.

create function slack_rows_are_append_only() returns trigger language plpgsql as $$
begin
    raise exception '% is append-only', tg_table_name;
end
$$;

-- A draft is a revision of the thread's spec. Its ticket id is derived from the thread and the
-- revision, so a ticket can be named, and a correction attached to it, before it is approved.
create table thread_drafts (
    channel text not null,
    thread_ts text not null,
    revision int not null check (revision >= 1),
    ticket_id uuid not null unique,
    base_commit text not null check (base_commit ~ '^[0-9a-f]{40}$'),
    spec text not null,
    acceptance_tests jsonb not null,
    file_scope jsonb not null,
    created_at timestamptz not null default now(),
    primary key (channel, thread_ts, revision)
);

create trigger thread_drafts_append_only
    before update or delete on thread_drafts
    for each row execute function slack_rows_are_append_only();
create trigger thread_drafts_cannot_be_emptied
    before truncate on thread_drafts
    for each statement execute function slack_rows_are_append_only();

-- One row per state change worth telling the thread about; the unique key is what keeps a
-- retried activity or a replayed workflow from posting twice. `text` is built from enums and
-- numbers by `damascus.progress`; `posted_at` is set once Slack accepted it.
create table progress_posts (
    seq bigint generated always as identity primary key,
    ticket_id uuid not null references thread_drafts (ticket_id),
    kind text not null check (
        kind in ('BOX_STARTED', 'SENT_BACK', 'ESCALATED', 'ABORTED', 'GATE_PASSED',
                 'PR_OPENED', 'MERGED')
    ),
    attempt int not null default 0 check (attempt >= 0),
    text text not null,
    created_at timestamptz not null default now(),
    posted_at timestamptz,
    unique (ticket_id, kind, attempt)
);

-- What the human did to a spec: a message that corrected it or a press of the revise button.
-- It names the ticket and revision it corrects and carries no text, so what was said never
-- reaches the learning loop through this table.
create table human_signals (
    seq bigint generated always as identity primary key,
    channel text not null,
    thread_ts text not null,
    signal_id text not null,
    kind text not null check (kind in ('CORRECTION', 'REVISION')),
    user_id text not null,
    ticket_id uuid not null references thread_drafts (ticket_id),
    spec_revision int not null,
    thread_state text not null,
    at timestamptz not null default now(),
    unique (channel, thread_ts, signal_id)
);

create trigger human_signals_append_only
    before update or delete on human_signals
    for each row execute function slack_rows_are_append_only();
create trigger human_signals_cannot_be_emptied
    before truncate on human_signals
    for each statement execute function slack_rows_are_append_only();

-- What GitHub reported about a pull request the factory opened. `key` is unique within the pull
-- request, so a webhook delivered twice, and the nightly reconcile that finds the same thing,
-- store it once.
create table github_outcomes (
    seq bigint generated always as identity primary key,
    repo text not null,
    pr_number int not null,
    key text not null,
    kind text not null check (
        kind in ('OPENED', 'REVIEW_APPROVED', 'REVIEW_CHANGES_REQUESTED', 'REVIEW_COMMENTED',
                 'MERGED', 'CLOSED', 'REVERTED')
    ),
    ticket_id uuid not null references thread_drafts (ticket_id),
    head_sha text check (head_sha ~ '^[0-9a-f]{40}$'),
    happened_at timestamptz not null,
    recorded_at timestamptz not null default now(),
    unique (repo, pr_number, key)
);

create trigger github_outcomes_append_only
    before update or delete on github_outcomes
    for each row execute function slack_rows_are_append_only();
create trigger github_outcomes_cannot_be_emptied
    before truncate on github_outcomes
    for each statement execute function slack_rows_are_append_only();
