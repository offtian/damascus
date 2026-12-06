-- One row per Slack thread, and the log of the events applied to it. The row is what the
-- orchestrator reads on restart; the log is what it was derived from and never changes.

create table threads (
    channel text not null,
    thread_ts text not null,
    state text not null check (
        state in ('DRAFTING', 'AWAITING_APPROVAL', 'BUILDING', 'IN_REVIEW', 'DONE', 'ABANDONED')
    ),
    updated_at timestamptz not null default now(),
    primary key (channel, thread_ts)
);

-- event_id is Slack's own id for the delivery, so a redelivered event is a conflict, not a row.
create table thread_events (
    seq bigint generated always as identity primary key,
    event_id text not null unique,
    channel text not null,
    thread_ts text not null,
    event text not null,
    applied_at timestamptz not null default now(),
    foreign key (channel, thread_ts) references threads
);

create index thread_events_by_thread on thread_events (channel, thread_ts, seq);

create function thread_events_are_append_only() returns trigger language plpgsql as $$
begin
    raise exception 'thread_events is append-only';
end
$$;

create trigger thread_events_append_only
    before update or delete on thread_events
    for each row execute function thread_events_are_append_only();
