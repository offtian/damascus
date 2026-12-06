-- Row triggers do not fire on TRUNCATE, so the append-only memory tables could still be emptied.
create trigger transitions_not_emptied before truncate on learning_transitions
  for each statement execute function refuse_change();
create trigger injections_not_emptied before truncate on injections
  for each statement execute function refuse_change();
