-- Every event of every session, append-only. The primary key carries occurred_at because
-- Postgres requires the partition key in it. Everything lands in the default partition until
-- monthly partitions are attached; attaching one for a month the default already holds rows
-- for fails, so create them ahead of time.
create table session_events (
    session_id uuid not null,
    seq bigint not null,
    parent_session_id uuid,
    agent_id text,
    event_type text not null,
    tool_name text,
    payload jsonb not null,
    occurred_at timestamptz not null,
    primary key (session_id, seq, occurred_at)
) partition by range (occurred_at);

create table session_events_default partition of session_events default;
