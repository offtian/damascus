#!/bin/sh
# Run a command in a hardened box on the internal network. Usage: spikes/box.sh [docker args --] cmd...
# The box cannot reach MLflow, so any spans it prints are loaded from here as they arrive.
root=$(cd "$(dirname "$0")/.." && pwd)
commit=$(git -C "$root" describe --always --dirty 2>/dev/null || echo unknown)
digests=$(ollama list 2>/dev/null | awk 'NR > 1 {printf "%s=%s,", $1, $2}')
unset VIRTUAL_ENV
# A per-box relay key for $DAMASCUS_MODEL that expires with the box (60 minutes) and stops at
# $1 of spend, and the hardening every box gets.
set -a; . "${XDG_CONFIG_HOME:-$HOME/.config}/damascus/relay.env"; set +a
export PYTHONPATH="$root/src"
key=$(uv run -q --project "$root" python -c 'import sys; from damascus.relay import mint_key
print(mint_key(3600, 1.0, [sys.argv[1]]))' "${DAMASCUS_MODEL:-qwen3.6:latest}")
hardening=$(uv run -q --project "$root" python -c 'from damascus.boxes import HARDENING
print(" ".join(HARDENING))')
# shellcheck disable=SC2086 # the flags hold no spaces and must split
exec uv run -q --project "$root" python -m damascus.tracing -- \
    docker run --rm --network damascus-box $hardening \
    -e DAMASCUS_RELAY_KEY="$key" -e DAMASCUS_COMMIT="$commit" -e DAMASCUS_MODEL_DIGESTS="$digests" \
    "$@"
