#!/bin/sh
# Harbor 0.28.0, with its usage reporting off. Its own dependencies are held to releases at
# least a week old; LiteLLM is pinned to the relay's version.
HARBOR_TELEMETRY=0 exec uvx -q --exclude-newer 2026-11-29 --exclude-newer-package harbor=2026-12-04 \
    --with litellm==1.111.0 harbor@0.28.0 "$@"
