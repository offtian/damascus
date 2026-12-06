-- A release froze which learnings it held but not what they said, so the orchestrator could edit a
-- confirmed learning's text after the freeze (new text, new hash, still active) and recall went on
-- reading the new text from a release that was evaluated with the old. It could also insert a
-- release already live, or already retired, and so skip the frozen -> live path or put a release
-- that never ran in line for a rollback.
--
-- Now a release holds the SHA-256 of each learning's text beside its id, and recall reads a
-- learning from a release only while its text still hashes to that value: an edited learning
-- leaves the release instead of changing it. A release can only be inserted frozen, holding
-- learnings recall could read at that moment, and the orchestrator may insert nothing but the
-- two lists.

alter table memory_releases add column learning_hashes text[];

-- Releases made before this hold no hashes. Give them the hash of the text each learning has now,
-- and an empty one, which matches nothing, for a learning that no longer exists.
alter table memory_releases disable trigger release_moves;
update memory_releases r set learning_hashes = (
  select coalesce(array_agg(coalesce(encode(sha256(convert_to(l.body, 'UTF8')), 'hex'), '')
                            order by u.position), '{}')
  from unnest(r.learning_ids) with ordinality as u(id, position)
  left join learnings l on l.id = u.id
);
alter table memory_releases enable trigger release_moves;

alter table memory_releases alter column learning_hashes set not null;
alter table memory_releases add constraint release_hashes_match_ids
  check (cardinality(learning_hashes) = cardinality(learning_ids));

create or replace function check_release_move() returns trigger language plpgsql as $$
begin
  if new.id is distinct from old.id
     or new.created_at is distinct from old.created_at
     or new.learning_ids is distinct from old.learning_ids
     or new.learning_hashes is distinct from old.learning_hashes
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

create function check_release_insert() returns trigger language plpgsql as $$
begin
  if new.status is distinct from 'frozen' or new.promoted_at is not null then
    raise exception 'a release is made frozen and is promoted afterwards';
  end if;
  if exists (
    select 1 from unnest(new.learning_ids, new.learning_hashes) as held(id, hash)
    where not exists (
      select 1 from recallable_learnings l
      where l.id = held.id and encode(sha256(convert_to(l.body, 'UTF8')), 'hex') = held.hash
    )
  ) then
    raise exception 'a release holds only learnings, with the text, that recall could read now';
  end if;
  return new;
end
$$;

create trigger release_starts_frozen before insert on memory_releases
  for each row execute function check_release_insert();

-- The orchestrator names the learnings and their text; everything else about a new release is
-- the table's default.
revoke insert on memory_releases from memory_orchestrator;
grant insert (learning_ids, learning_hashes) on memory_releases to memory_orchestrator;

create or replace view released_learnings with (security_barrier) as
  select r.id as release_id, l.id, l.project_id, l.user_id, l.scope, l.kind, l.body,
         l.task_pattern_id, l.error_signature, l.version, l.provenance
  from memory_releases r
  cross join lateral unnest(r.learning_ids, r.learning_hashes) as held(id, hash)
  join recallable_learnings l
    on l.id = held.id and encode(sha256(convert_to(l.body, 'UTF8')), 'hex') = held.hash;
