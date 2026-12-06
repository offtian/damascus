-- The thread log records every delivery, including the ones the state machine rejected, so a
-- delivery that was rejected once is a duplicate when it comes again instead of being applied
-- against whatever state the thread has by then. An id only has to be unique within its thread,
-- which is the scope the per-thread lock protects, and the log can no longer be emptied.

alter table thread_events add column applied boolean not null default true;

alter table thread_events drop constraint thread_events_event_id_key;
alter table thread_events add constraint thread_events_event_id_in_thread
    unique (channel, thread_ts, event_id);

-- A rejected delivery can belong to a thread that was never opened, which has no threads row.
alter table thread_events drop constraint thread_events_channel_thread_ts_fkey;

create trigger thread_events_cannot_be_emptied
    before truncate on thread_events
    for each statement execute function thread_events_are_append_only();
