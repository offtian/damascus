-- Closes the holes an adversarial review found in the trust rule of 0003.
--
-- A worker could move any learning in or out of recall by inserting a transition for it. A
-- missing hash passed the evidence check, because a check that evaluates to NULL passes. Recall
-- could read other learnings' text through a function run before the view's filter. TRUSTED
-- rested on any outcome that existed, merged or not. A status could be written without a
-- transition. An empty text or an empty confirmer counted.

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

-- The evidence is false, not unknown, when a part of it is missing.
alter table learnings add constraint body_not_blank check (btrim(body) <> '');
alter table learnings drop constraint evidence;
alter table learnings add constraint evidence check (
  provenance = 'UNTRUSTED'
  or coalesce(
    confirmed_body_hash = encode(sha256(convert_to(body, 'UTF8')), 'hex')
    and case provenance
      when 'TRUSTED' then merged_outcome_id is not null
      else btrim(confirmed_by) <> ''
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

-- Only the orchestrator moves a learning that is TRUSTED or HUMAN. This runs as the caller, and
-- a role counts as the orchestrator by membership, so a login role granted it passes.
create function refuse_worker_moving_raised() returns trigger language plpgsql as $$
begin
  if not pg_has_role(current_user, 'memory_orchestrator', 'usage')
     and (select provenance from learnings where id = new.learning_id) <> 'UNTRUSTED' then
    raise exception 'only the orchestrator moves a TRUSTED or HUMAN learning';
  end if;
  return new;
end
$$;

create trigger transitions_of_raised_are_the_orchestrators before insert on learning_transitions
  for each row execute function refuse_worker_moving_raised();

-- A function the reader runs may not see rows before the view's filter has removed them.
alter view recallable_learnings set (security_barrier = true);
