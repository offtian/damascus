#!/bin/sh
# Runs before every shell command. Anything that mentions a merge goes to damascus.merge_guard,
# and a guard that cannot run blocks the command instead of letting it through. The project
# directory is the main checkout even inside a worktree, so the guard's code comes from there.
input=$(cat)
case "$input" in
  *merge*) ;;
  *) exit 0 ;;
esac
printf '%s' "$input" | uv run --quiet --project "$CLAUDE_PROJECT_DIR" python -m damascus.merge_guard || {
  status=$?
  [ "$status" -eq 2 ] || echo "merge guard could not run (status $status); merge refused" >&2
  exit 2
}
