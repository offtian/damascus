-- The repository a draft's ticket is for, so the service can poll and accept webhooks for the
-- repositories the factory has built something in without being told which. Rows written before
-- this have none and are not polled; a delivery for a repository with no row is ignored.

alter table thread_drafts
    add column repo text check (repo ~ '^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$');
