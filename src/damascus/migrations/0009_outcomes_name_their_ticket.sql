-- An outcome row says which ticket revision it is for, how often it was sent back, and which
-- commit the pull request was opened at, so that a later merge of a different commit shows a
-- human added work. Rows written before this migration are left as they are.
alter table session_outcomes
  add column ticket_id uuid,
  add column spec_revision int,
  add column send_backs int not null default 0,
  add column pr_head_sha text,
  add constraint outcome_names_its_ticket
    check (ticket_id is not null and spec_revision is not null) not valid,
  add constraint pr_head_is_a_commit check (pr_head_sha ~ '^[0-9a-f]{40}$');
