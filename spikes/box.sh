#!/bin/sh
# Run a command in a hardened box on the internal network. Usage: spikes/box.sh [docker args --] cmd...
exec docker run --rm --network damascus-box --cap-drop=ALL --security-opt no-new-privileges \
    --read-only --tmpfs /tmp --tmpfs /work:uid=1000,gid=1000,exec --pids-limit 256 --memory 2g --cpus 2 \
    "$@"
