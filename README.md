# Damascus

A self-improving agent harness: a software factory that turns a Slack request into a reviewed pull request, with a learning loop on top.

Status: **planning**. No factory code yet; Plan 1 Phase 1 (contracts and spikes) is next and its steps 1.1 and 1.2 need approval first.

- [docs/prd.md](docs/prd.md): what is being built and how we will know it works
- [docs/decisions.md](docs/decisions.md): the critical decisions and the questions still open
- [thoughts/](thoughts/): working material for coding agents (step-by-step plans, the design plan, research), starting with the [plans overview](thoughts/plans/00-overview.md)

## Development

```sh
uv sync                 # Python 3.13, deps from uv.lock
git config core.hooksPath .githooks   # once per clone: ruff format + lint before each commit
uv run ruff check .
uv run ruff format --check .
uv run pyright          # strict
uv run pytest
```
