-- A memory release is a frozen list of learnings, and recall reads one release and nothing else.
--
-- Before this, recall read every active TRUSTED or HUMAN learning, so a learning that became
-- active after an evaluation started reached the next box without having been evaluated. Now
-- recall can read only `released_learnings`, a view of the learnings a release holds that are
-- still recallable, and a release is chosen by its id: the one `live_release` names, or the one
-- an evaluation arm is pinned to.
--
-- A release's status runs frozen -> live -> retired or rolled_back. A newer release going live
-- retires the one before it; a rollback marks the live release rolled_back and makes the most
-- recently promoted retired one live again. A rolled-back release stays rolled back.

alter table memory_releases alter column status set default 'frozen';
alter table memory_releases add column promoted_at timestamptz;
alter table memory_releases add constraint release_status
  check (status in ('frozen', 'live', 'retired', 'rolled_back')) not valid;

create unique index one_live_release on memory_releases ((true)) where status = 'live';

create function check_release_move() returns trigger language plpgsql as $$
begin
  if new.id is distinct from old.id
     or new.created_at is distinct from old.created_at
     or new.learning_ids is distinct from old.learning_ids
     or new.skill_version_ids is distinct from old.skill_version_ids then
    raise exception 'a release is frozen';
  end if;
  if new.status is distinct from old.status then
    if (old.status, new.status) not in
       (('frozen', 'live'), ('live', 'retired'), ('live', 'rolled_back'), ('retired', 'live')) then
      raise exception 'a release cannot go from % to %', old.status, new.status;
    end if;
    if old.status = 'frozen' then
      new.promoted_at := clock_timestamp();
    end if;
  end if;
  return new;
end
$$;

create trigger release_moves before update on memory_releases
  for each row execute function check_release_move();
create trigger releases_not_deleted before delete on memory_releases
  for each row execute function refuse_change();
create trigger releases_not_emptied before truncate on memory_releases
  for each statement execute function refuse_change();

-- The orchestrator freezes releases and moves them; it cannot rewrite or remove one.
revoke update, delete on memory_releases from memory_orchestrator;
grant update (status) on memory_releases to memory_orchestrator;
grant select on recallable_learnings to memory_orchestrator;

-- What recall reads. The release's own list is joined to the recallable view, so a learning
-- withdrawn or demoted after the freeze drops out of every release that held it.
create view released_learnings with (security_barrier) as
  select r.id as release_id, l.id, l.project_id, l.user_id, l.scope, l.kind, l.body,
         l.task_pattern_id, l.error_signature, l.version, l.provenance
  from memory_releases r
  join recallable_learnings l on l.id = any (r.learning_ids);

create view live_release with (security_barrier) as
  select id from memory_releases where status = 'live';

revoke select on recallable_learnings from memory_recall;
grant select on released_learnings, live_release to memory_recall;
grant select on live_release to memory_orchestrator;
