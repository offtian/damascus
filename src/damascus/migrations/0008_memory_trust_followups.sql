-- Three more holes a second adversarial review found in the trust rule of 0006.
--
-- What counts as text came from the database's locale (`\s`), so U+0085 passed on one, and
-- every non-ASCII space on a database made with locale C, and invisible characters (soft
-- hyphen, fillers, variation selectors) passed on all. A change of class set the status with no
-- transition, so an archived learning came back as a candidate with nothing in the log. A row
-- that has no text could not be moved at all, because its status update re-checked the text.

drop trigger class_change_needs_activation on learnings;
drop function reactivate_on_class_change();
alter table learnings drop constraint body_has_text;
alter table learnings drop constraint evidence;

-- Text is any character that is not a space, a control, a format or filler character, a
-- variation selector or a combining mark on its own. The characters are named, not classed, so
-- the answer is the same on every database.
create or replace function has_text(text) returns boolean language sql immutable as $$
  select coalesce(
    $1 ~ '[^\u0001- \u007f- ­̀-ͯ͏ᅟᅠ ᠎ -‏ -  -⁯⠀　ㅤ︀-️﻿ﾠ\U000e0000-\U000e007f\U000e0100-\U000e01ef]',
    false)
$$;

-- Rows the stricter rule refuses. A HUMAN row without a name or text, and a TRUSTED row without
-- text, go back to UNTRUSTED. A row with no text at all is given a placeholder and rejected
-- through a transition, so that its status is logged like any other.
update learnings set provenance = 'UNTRUSTED', confirmed_by = null, confirmed_body_hash = null
  where (provenance = 'HUMAN' and not (has_text(body) and has_text(confirmed_by)))
     or (provenance = 'TRUSTED' and not has_text(body));
update learnings set body = '[no text]' where not has_text(body);
insert into learning_transitions (learning_id, from_status, to_status, actor, reason)
  select id, status, 'rejected', 'migration', 'a learning with no text'
  from learnings where body = '[no text]' and status <> 'rejected';

alter table learnings add constraint body_has_text check (has_text(body));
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

-- A change of class sends a learning back to candidate, and says so in the log: the move is a
-- transition like any other, made by the role that changed the class. A worker-activated
-- UNTRUSTED learning therefore needs an orchestrator transition after it is raised.
create function log_class_change() returns trigger language plpgsql set search_path = '' as $$
begin
  insert into public.learning_transitions (learning_id, from_status, to_status, actor, reason)
    values (new.id, new.status, 'candidate', 'class change',
            old.provenance || ' to ' || new.provenance);
  return null;
end
$$;

create trigger class_change_is_a_transition after update of provenance on learnings
  for each row
  when (old.provenance is distinct from new.provenance and new.status <> 'candidate')
  execute function log_class_change();
