#!/bin/sh
# Bring up (or tear down) the internal box network, the stand-in relay and the box image.
# Usage: spikes/net.sh up | down
set -eu
cd "$(dirname "$0")"
case "${1:-up}" in
up)
    docker network inspect damascus-box >/dev/null 2>&1 || docker network create --internal damascus-box >/dev/null
    docker rm -f damascus-relay >/dev/null 2>&1 || true
    docker run -d --name damascus-relay -v "$PWD/relay.conf:/etc/nginx/conf.d/default.conf:ro" nginx:alpine >/dev/null
    docker network connect --alias relay damascus-box damascus-relay
    docker build -q --build-context damascus=../src/damascus -t damascus-spike-box . >/dev/null
    ;;
down)
    docker rm -f damascus-relay >/dev/null 2>&1 || true
    docker network rm damascus-box >/dev/null 2>&1 || true
    ;;
esac
