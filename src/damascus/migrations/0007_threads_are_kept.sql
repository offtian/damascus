-- A thread's row is the state the orchestrator resumes from, and the log refers to it by name
-- only, so deleting the row would leave a finished thread to be opened again from nothing.

create function threads_are_kept() returns trigger language plpgsql as $$
begin
    raise exception 'threads are kept';
end
$$;

create trigger threads_not_deleted
    before delete on threads
    for each row execute function threads_are_kept();

create trigger threads_not_emptied
    before truncate on threads
    for each statement execute function threads_are_kept();
