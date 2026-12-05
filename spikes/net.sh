#!/bin/sh
# Bring up (or tear down) the internal box network, the relay and the box image.
# Usage: spikes/net.sh up | down
set -eu
cd "$(dirname "$0")"
case "${1:-up}" in
up)
    ../scripts/relay.sh up
    docker build -q --target box -t damascus-spike-box .. >/dev/null
    ;;
down)
    ../scripts/relay.sh down
    docker network rm damascus-box >/dev/null 2>&1 || true
    ;;
esac
