#!/bin/sh
# Run a command in a hardened box on the internal network. Usage: spikes/box.sh [docker args --] cmd...
# The box cannot reach MLflow, so any spans it prints are loaded from here as they arrive.
root=$(cd "$(dirname "$0")/.." && pwd)
commit=$(git -C "$root" describe --always --dirty 2>/dev/null || echo unknown)
digests=$(ollama list 2>/dev/null | awk 'NR > 1 {printf "%s=%s,", $1, $2}')
unset VIRTUAL_ENV
# A per-box relay key for the local model that expires with the box (60 minutes) and stops
# at $1 of spend.
set -a; . "${XDG_CONFIG_HOME:-$HOME/.config}/damascus/relay.env"; set +a
key=$(PYTHONPATH="$root/src" uv run -q --project "$root" python -c \
    'from damascus.relay import mint_key; print(mint_key(3600, 1.0, ["qwen3.6:latest"]))')
PYTHONPATH="$root/src" exec uv run -q --project "$root" python -m damascus.tracing -- \
    docker run --rm --network damascus-box --cap-drop=ALL --security-opt no-new-privileges \
    --read-only --tmpfs /tmp --tmpfs /work:uid=1000,gid=1000,exec --pids-limit 256 --memory 2g --cpus 2 \
    -e DAMASCUS_RELAY_KEY="$key" -e DAMASCUS_COMMIT="$commit" -e DAMASCUS_MODEL_DIGESTS="$digests" \
    "$@"
