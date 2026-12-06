-- What the memory loop stores, and the rule for which of it may reach a box.
--
-- Every learning is born UNTRUSTED. Only the orchestrator's role can write the class or the
-- evidence for it, and the database refuses a TRUSTED or HUMAN learning whose evidence is
-- missing or does not match its text. Recall reads one view that lists only TRUSTED and HUMAN
-- learnings. Events, transitions and injections are append-only.
--
-- Not here yet: the embedding column (it needs the pgvector extension) and session_events.

do $$
begin
  if not exists (select from pg_roles where rolname = 'memory_extractor') then
    create role memory_extractor nologin;  -- the extractor and the guard workers
  end if;
  if not exists (select from pg_roles where rolname = 'memory_orchestrator') then
    create role memory_orchestrator nologin;
  end if;
  if not exists (select from pg_roles where rolname = 'memory_recall') then
    create role memory_recall nologin;
  end if;
end
$$;

create function refuse_change() returns trigger language plpgsql as $$
begin
  raise exception '% is append-only', tg_table_name;
end
$$;

create table session_outcomes (
  session_id uuid primary key,
  success boolean,
  grader text,
  user_corrections int,
  tool_errors int,
  cost_usd numeric,
  latency_ms int
);

create table learnings (
  id uuid primary key,
  project_id text not null,
  user_id text,
  scope text not null,
  kind text not null,
  body text not null,
  task_pattern_id uuid,
  error_signature text,
  status text not null check (status in
    ('candidate', 'active', 'rejected', 'superseded', 'archived')),
  version int not null,
  created_from_session uuid,
  created_at timestamptz not null default now(),
  provenance text not null default 'UNTRUSTED'
    check (provenance in ('TRUSTED', 'HUMAN', 'UNTRUSTED')),
  merged_outcome_id uuid references session_outcomes (session_id),
  confirmed_by text,
  confirmed_body_hash text,
  -- The evidence for a raised class. The hash ties it to this exact text, so editing the text
  -- of a TRUSTED or HUMAN learning breaks the row until the orchestrator confirms the new text.
  constraint evidence check (
    provenance = 'UNTRUSTED'
    or (
      confirmed_body_hash = encode(sha256(convert_to(body, 'UTF8')), 'hex')
      and case provenance
        when 'TRUSTED' then merged_outcome_id is not null
        else confirmed_by is not null
      end
    )
  )
);

create table learning_transitions (
  learning_id uuid not null references learnings (id),
  from_status text,
  to_status text not null,
  actor text not null,
  reason text,
  at timestamptz not null default now()
);

create table learning_edges (
  src uuid not null references learnings (id),
  dst uuid not null references learnings (id),
  type text not null,
  attrs jsonb
);

create table memory_releases (
  id bigint generated always as identity primary key,
  created_at timestamptz not null default now(),
  learning_ids uuid[] not null,
  skill_version_ids uuid[],
  eval_run_id uuid,
  status text not null
);

create table injections (
  session_id uuid not null,
  learning_id uuid references learnings (id),
  skill_version_id uuid,
  rank int not null,
  score real,
  release_id bigint references memory_releases (id),
  arm text not null
);

-- A learning's status is the latest transition and nothing else.
create function apply_transition() returns trigger language plpgsql security definer
set search_path = public, pg_temp as $$
begin
  update learnings set status = new.to_status where id = new.learning_id;
  return new;
end
$$;

create trigger transition_moves_status after insert on learning_transitions
  for each row execute function apply_transition();

-- Row triggers do not fire on TRUNCATE, so each table has a statement trigger for it as well.
create trigger transitions_append_only before update or delete on learning_transitions
  for each row execute function refuse_change();
create trigger transitions_not_emptied before truncate on learning_transitions
  for each statement execute function refuse_change();
create trigger injections_append_only before update or delete on injections
  for each row execute function refuse_change();
create trigger injections_not_emptied before truncate on injections
  for each statement execute function refuse_change();

-- The only thing recall reads.
create view recallable_learnings as
  select id, project_id, user_id, scope, kind, body, task_pattern_id, error_signature,
         version, provenance
  from learnings
  where provenance in ('TRUSTED', 'HUMAN') and status = 'active';

grant insert (id, project_id, user_id, scope, kind, body, task_pattern_id, error_signature,
              status, version, created_from_session)
  on learnings to memory_extractor;
grant select on learnings, learning_edges to memory_extractor;
grant insert on learning_transitions, learning_edges to memory_extractor;

grant select, insert, update, delete on learnings, learning_edges, memory_releases,
  session_outcomes to memory_orchestrator;
grant select, insert on learning_transitions, injections to memory_orchestrator;

grant select on recallable_learnings to memory_recall;
