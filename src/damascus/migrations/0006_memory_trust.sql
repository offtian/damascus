-- Closes the holes an adversarial review found in the trust rule of 0003.
--
-- A worker could move any learning in or out of recall by inserting a transition for it. A
-- missing hash passed the evidence check, because a check that evaluates to NULL passes. Recall
-- could read other learnings' text through a function run before the view's filter. TRUSTED
-- rested on any outcome that existed, merged or not. A status could be written without a
-- transition. An empty text or an empty confirmer counted, and so did one made of whitespace.
--
-- Known and accepted: the planner's row estimates for the view come from statistics over every
-- learning, so a reader that runs EXPLAIN on a guessed text learns how common that text is among
-- learnings it may not read. It learns no text.

-- Rows written under the looser rules go back to UNTRUSTED when the new rules would refuse them,
-- so that the migration applies to a database that already holds some. No outcome qualified
-- before this migration, so no TRUSTED row can stay.
update learnings set provenance = 'UNTRUSTED', confirmed_by = null, confirmed_body_hash = null
  where provenance = 'TRUSTED';
update learnings set merged_outcome_id = null where merged_outcome_id is not null;

-- Text that is more than whitespace: spaces, tabs, line breaks, no-break and zero-width spaces.
create function has_text(text) returns boolean language sql immutable as $$
  select coalesce($1 ~ '[^\s ​-‍⁠﻿]', false)
$$;

update learnings set provenance = 'UNTRUSTED', confirmed_by = null, confirmed_body_hash = null
  where provenance = 'HUMAN' and not (has_text(body) and has_text(confirmed_by)
                                       and confirmed_body_hash is not null);

-- Status is set only by a transition, so a learning is always born a candidate.
alter table learnings alter column status set default 'candidate';
revoke insert (status) on learnings from memory_extractor;
revoke insert, update on learnings from memory_orchestrator;
grant insert (id, project_id, user_id, scope, kind, body, task_pattern_id, error_signature,
              version, created_from_session, provenance, merged_outcome_id, confirmed_by,
              confirmed_body_hash)
  on learnings to memory_orchestrator;
grant update (body, provenance, merged_outcome_id, confirmed_by, confirmed_body_hash)
  on learnings to memory_orchestrator;

-- The evidence is false, not unknown, when a part of it is missing. Rows written before this
-- migration that have no text are left as they are and only new rows are held to it.
alter table learnings add constraint body_has_text check (has_text(body)) not valid;
alter table learnings drop constraint evidence;
alter table learnings add constraint evidence check (
  provenance = 'UNTRUSTED'
  or coalesce(
    confirmed_body_hash = encode(sha256(convert_to(body, 'UTF8')), 'hex')
    and case provenance
      when 'TRUSTED' then merged_outcome_id is not null
      else has_text(confirmed_by)
    end,
    false
  )
);

-- TRUSTED rests on an outcome that passed the gate and merged with none of the user's commits.
-- Unknown commits (null) do not count, so nothing qualifies until the ingest step records them.
alter table session_outcomes
  add column gate_passed boolean not null default false,
  add column merged boolean not null default false,
  add column human_commits boolean,
  add column qualifies_for_trust boolean generated always as
    (gate_passed and merged and human_commits is false) stored,
  add constraint session_outcomes_qualifies_key unique (session_id, qualifies_for_trust);

-- A learning that cites an outcome always cites "qualifies", and the foreign key then holds only
-- while the outcome does, so the outcome cannot be edited into one that does not.
alter table learnings drop constraint learnings_merged_outcome_id_fkey;
alter table learnings
  add column outcome_qualifies boolean generated always as
    (case when merged_outcome_id is null then null else true end) stored,
  add constraint learnings_outcome_qualifies_fkey
    foreign key (merged_outcome_id, outcome_qualifies)
    references session_outcomes (session_id, qualifies_for_trust);

-- A transition records the database role that made it, whatever the caller writes, and only a
-- member of memory_orchestrator may move a TRUSTED or HUMAN learning. The check sits in the
-- trigger that applies the move, after its update has waited for any transaction that is raising
-- the learning, so it sees the class the learning has by then. Its table names are qualified, so a
-- temporary table of the same name changes nothing.
alter table learning_transitions add column db_role text;

create function record_db_role() returns trigger language plpgsql set search_path = '' as $$
begin
  new.db_role := current_user;
  return new;
end
$$;

create trigger transitions_record_role before insert on learning_transitions
  for each row execute function record_db_role();

create or replace function apply_transition() returns trigger language plpgsql security definer
set search_path = pg_catalog, public, pg_temp as $$
declare
  held text;
begin
  update public.learnings set status = new.to_status
    where id = new.learning_id returning provenance into held;
  if held <> 'UNTRUSTED'
     and not coalesce(pg_has_role(new.db_role::name, 'memory_orchestrator', 'usage'), false) then
    raise exception 'only the orchestrator moves a TRUSTED or HUMAN learning';
  end if;
  return new;
end
$$;

-- Raising a learning sends it back to candidate, so a status a worker gave it while it was
-- UNTRUSTED does not carry over; the orchestrator activates it afterwards.
create function reactivate_on_class_change() returns trigger language plpgsql as $$
begin
  if new.provenance is distinct from old.provenance then
    new.status := 'candidate';
  end if;
  return new;
end
$$;

create trigger class_change_needs_activation before update of provenance on learnings
  for each row execute function reactivate_on_class_change();

-- A function the reader runs may not see rows before the view's filter has removed them.
alter view recallable_learnings set (security_barrier = true);
