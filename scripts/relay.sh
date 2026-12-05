#!/bin/sh
# Start (or stop) the relay: Postgres and LiteLLM on their own network, and the front proxy
# on that network and the boxes' internal one. Only the proxy is reachable from a box.
# LiteLLM's admin port is published on 127.0.0.1:4000 for the orchestrator to mint keys.
# Usage: scripts/relay.sh up | down
set -eu
root=$(cd "$(dirname "$0")/.." && pwd)
LITELLM=ghcr.io/berriai/litellm@sha256:ce00096d012719d58c52cecfa373f7c6256dd1b0ff08f6fa607e10e9628f1f46  # v1.111.0, cosign-verified
POSTGRES=postgres@sha256:f9cf3e1f0066f0eb0c48707d864f0ac5941e9ff454a072077d97a4d278d07d73  # 17-alpine
secrets="${XDG_CONFIG_HOME:-$HOME/.config}/damascus/relay.env"
harden="--cap-drop=ALL --security-opt no-new-privileges --read-only --tmpfs /tmp"
case "${1:-up}" in
up)
    if [ ! -f "$secrets" ]; then
        mkdir -p "$(dirname "$secrets")"
        umask 077
        printf 'LITELLM_MASTER_KEY=sk-%s\nPOSTGRES_PASSWORD=%s\n' \
            "$(openssl rand -hex 24)" "$(openssl rand -hex 24)" > "$secrets"
    fi
    . "$secrets"
    docker network inspect damascus-box >/dev/null 2>&1 || docker network create --internal damascus-box >/dev/null
    docker network inspect damascus-relay >/dev/null 2>&1 || docker network create damascus-relay >/dev/null
    docker rm -f damascus-relay damascus-litellm damascus-relay-db >/dev/null 2>&1 || true
    docker run -d --name damascus-relay-db --network damascus-relay -v damascus-relay-db:/var/lib/postgresql/data \
        -e POSTGRES_USER=litellm -e POSTGRES_PASSWORD="$POSTGRES_PASSWORD" "$POSTGRES" >/dev/null
    until docker exec damascus-relay-db pg_isready -q -U litellm; do sleep 1; done
    docker run -d --name damascus-litellm --network damascus-relay -p 127.0.0.1:4000:4000 \
        --cap-drop=ALL --security-opt no-new-privileges \
        -v "$root/relay/litellm.yaml:/config.yaml:ro" \
        -e LITELLM_MASTER_KEY="$LITELLM_MASTER_KEY" \
        -e DATABASE_URL="postgresql://litellm:$POSTGRES_PASSWORD@damascus-relay-db:5432/litellm" \
        -e LITELLM_LOCAL_MODEL_COST_MAP=True -e NO_DOCS=True -e NO_OPENAPI=True \
        "$LITELLM" --config /config.yaml --port 4000 >/dev/null
    docker build -q --target relay-proxy -t damascus-relay-proxy "$root" >/dev/null
    # shellcheck disable=SC2086
    docker run -d --name damascus-relay --network damascus-relay --user 65532 $harden \
        -e UPSTREAM=http://damascus-litellm:4000 damascus-relay-proxy >/dev/null
    docker network connect --alias relay damascus-box damascus-relay
    until curl -sf -o /dev/null http://127.0.0.1:4000/health/liveliness; do sleep 2; done
    ;;
down)
    docker rm -f damascus-relay damascus-litellm damascus-relay-db >/dev/null 2>&1 || true
    ;;
esac
