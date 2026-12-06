---
name: cycle
description: Run the working cycle in AGENTS.md from the next unbuilt plan step to a merged, validated change, then continue. Start it with /cycle, or arm it with /loop 1h to run unattended.
disable-model-invocation: true
---

Follow the Working cycle, Deciding a gate and Merging sections of `AGENTS.md`. They are the
rules; this is only the order of work for one pass.

1. Read `thoughts/plans/00-overview.md` and look at what is open: `gh pr list`, `git worktree list`.
   Finish or merge an open PR of yours before starting a new step. Judge a run that seems stalled
   by side effects (a push, a merge, a changed plan row), not by what it says; if two passes show
   none, say so and start the step again from the plan rather than resume the stalled branch.
2. Pick the next step whose gate is `[APPROVED]` or `[AUTONOMOUS]`. If the only blocker is a
   `[NEEDS APPROVAL]` question or a `[TBC]` item, brief `gate-decider` with the options and facts
   (not your preference), record its decision as AGENTS.md says, and take that step.
3. Work in a worktree. Write the test first, then the code, with the checks in AGENTS.md passing.
4. Open the PR ready for review with the plan and overview updated. Run the `adversary` subagent
   on the diff and the step's intent; fix each proven finding and run it again until it reports
   none.
5. When CI is green, merge with `gh pr merge --merge`. The hook refuses a merge that breaks the
   conditions; do not work around it, leave the PR and say which condition failed.
6. Update the checkout to `main` and run the checks from AGENTS.md plus whatever the step names.
   If `main` is broken, revert through a PR at once.
7. Report what merged and what is next in a few lines, and take the next step. When nothing
   changed since the last pass, stay quiet. Stop and ask only for the cases AGENTS.md lists.

A session that is not allowed to merge opens the PR, reports it ready and stops there.
