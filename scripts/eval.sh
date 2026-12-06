#!/bin/sh
# Run the eval set through Harbor. Needs the relay (scripts/relay.sh up) and exported tasks.
#   scripts/eval.sh [--memory] --config evals/sample-40.yaml   # or --path data/tasks, plus options
# Results go to data/jobs; scripts/harbor.sh view data/jobs shows them.
set -eu
cd "$(dirname "$0")/.."
unset VIRTUAL_ENV
export PYTHONPATH=src
set -a; . "${XDG_CONFIG_HOME:-$HOME/.config}/damascus/relay.env"; set +a
configs="--config evals/job.yaml"
if [ "${1:-}" = --memory ]; then
    configs="$configs --config evals/memory.yaml"
    shift
fi
uv run -q python -m damascus.evalset images
DAMASCUS_RELAY_KEY=$(uv run -q python -c 'from damascus.relay import mint_key
print(mint_key(12 * 3600, 1.0, ["qwen3.6:latest"]))')
export DAMASCUS_RELAY_KEY
# shellcheck disable=SC2086 # two config flags, no spaces inside
exec scripts/harbor.sh run $configs --yes "$@"
