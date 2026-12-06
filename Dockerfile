# One file for every image. Everything is installed at build time; a box then runs offline.
# The box target comes last, so it is what a build without --target produces.

# Baseline coding agents, installed at build time. Releases newer than the cutoff are
# ignored, so no dependency is adopted less than a week after it came out. authlib is
# listed because openhands-sdk imports it without installing it.
FROM python:3.12-slim AS baselines
RUN apt-get update && apt-get install -y --no-install-recommends git tmux && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir uv && useradd --create-home box
RUN uv venv /opt/mini && VIRTUAL_ENV=/opt/mini uv pip install --exclude-newer 2026-11-28 mini-swe-agent==2.4.6 litellm==1.111.0 pytest
RUN uv venv /opt/openhands && VIRTUAL_ENV=/opt/openhands uv pip install --exclude-newer 2026-11-28 openhands==1.16.0 litellm==1.111.0 authlib pytest
RUN for v in mini openhands; do echo "import sys; sys.path.append('/spike'); import netlog" \
    > "$(/opt/$v/bin/python -c 'import site; print(site.getsitepackages()[0])')/sitecustomize.py"; done
USER box
WORKDIR /work
COPY spikes/sample.py spikes/netlog.py spikes/baseline_spike.py /spike/

# The seed repository the eval set comes from, pinned so a rebuild sees the same
# history. Its code only ever runs inside a build or a box, never on the Mac.
FROM python:3.13-slim AS seed-history
RUN apt-get update && apt-get install -y --no-install-recommends git make procps build-essential linux-libc-dev \
    && rm -rf /var/lib/apt/lists/* && pip install --no-cache-dir uv==0.11.26 && useradd --create-home box \
    && git config --system --add safe.directory '*'
ARG SEED_HEAD=f5b9a6e8a1efd5d8fe8f3407ac1bce84775ae158
RUN git clone -q https://github.com/openai/openai-agents-python /seed && git -C /seed checkout -q "$SEED_HEAD"

# The seed repository's dependencies as locked at one commit; commits sharing a lockfile
# share the image. The project itself is not installed: a box puts its own checkout on the path.
FROM seed-history AS seed
ARG LOCK_AT=f5b9a6e8a1efd5d8fe8f3407ac1bce84775ae158
WORKDIR /seed
RUN --mount=type=cache,target=/root/.cache/uv git checkout -q "$LOCK_AT" \
    && UV_PROJECT_ENVIRONMENT=/opt/venv UV_LINK_MODE=copy \
       uv sync -q --frozen --all-extras --group dev --no-install-workspace --no-install-project
USER box
WORKDIR /work

# What a task runs in: the same dependencies and a checkout of the parent commit with no
# history, because the history holds the answer.
FROM seed-history AS seed-checkout
ARG BASE_COMMIT=f5b9a6e8a1efd5d8fe8f3407ac1bce84775ae158
RUN mkdir /repo && git -C /seed archive "$BASE_COMMIT" | tar -x -C /repo

FROM python:3.13-slim AS task
RUN apt-get update && apt-get install -y --no-install-recommends git make procps \
    && rm -rf /var/lib/apt/lists/* && useradd --create-home box
# mini-swe-agent in its own environment, so a box needs no network to install it. Harbor runs
# it as `mini-swe-agent`. Releases newer than a week before this was added are ignored.
RUN pip install --no-cache-dir uv==0.11.26 && uv venv -q /opt/mini \
    && VIRTUAL_ENV=/opt/mini uv pip install -q --exclude-newer 2026-11-28 mini-swe-agent==2.2.3 litellm==1.111.0 \
    && ln -s /opt/mini/bin/mini-swe-agent /usr/local/bin/mini-swe-agent
COPY --from=seed /opt/venv /opt/venv
COPY --from=seed-checkout --chown=box /repo /repo
ENV PATH=/opt/venv/bin:$PATH PYTHONPATH=/repo/src
USER box
WORKDIR /repo
# One commit, tagged base, with no upstream history, so a scorer can diff what an agent
# changed even if the agent commits.
RUN git init -q && git add -A && git -c user.name=base -c user.email=base@localhost commit -qm base && git tag base

# The scorer alone. Each task's verifier image copies it in when Harbor builds that image, so a
# change to the scorer reaches every task without exporting them again.
FROM scratch AS scorer
COPY src/damascus/scoring.py /score.py

# The dev worker's own environment, apart from the repository's: the Agents SDK and what it
# needs, installed from this project's lockfile so no release is adopted that the lockfile
# does not name. The worker's modules go into the same environment, so the repository's Python
# never sees them and the worker never sees the repository's packages.
FROM python:3.13-slim AS agent
RUN pip install --no-cache-dir uv==0.11.26
WORKDIR /src
COPY pyproject.toml uv.lock ./
RUN uv export --frozen --no-dev --no-emit-project --no-hashes -o requirements.txt \
    && uv venv -q /opt/agent && VIRTUAL_ENV=/opt/agent uv pip install -q -r requirements.txt
COPY src/damascus/__init__.py src/damascus/contracts.py src/damascus/tracing.py \
    src/damascus/fixed.py src/damascus/gate.py src/damascus/gatebox.py src/damascus/gateplugin.py src/damascus/settings.py \
    /opt/agent/lib/python3.13/site-packages/damascus/
COPY src/damascus/agents/ /opt/agent/lib/python3.13/site-packages/damascus/agents/

# A repository at one commit, ready for a box that has no network: dependencies installed from
# the lockfile, the tools the tests download on first use already fetched, and the whole suite
# run once with its result kept in the image. The GitHub token is a build secret read by the
# clone step alone: it is in no layer, not in the clone's config, and not visible to the tests.
# Needs the linux arm64 build of the Temporal CLI, which is what the orchestrator test starts.
FROM python:3.13-slim AS repo
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates procps \
    && rm -rf /var/lib/apt/lists/* && pip install --no-cache-dir uv==0.11.26 \
    && useradd --create-home box && git config --system --add safe.directory /repo
ADD --checksum=sha256:2f748e9411b37c9cabb57f1f08e37765388c12b5534432c7aea28b593df9145d \
    https://github.com/temporalio/cli/releases/download/v1.10.1/temporal_cli_1.10.1_linux_arm64.tar.gz /tmp/temporal.tgz
RUN tar -xzf /tmp/temporal.tgz -C /usr/local/bin temporal && rm /tmp/temporal.tgz
ARG REPO
ARG COMMIT
# One commit, tagged base, with no remote and no history, so a scorer can diff what an agent
# changed even if the agent commits.
RUN --mount=type=secret,id=github_token \
    set -eu; export GIT_TERMINAL_PROMPT=0; \
    if [ -s /run/secrets/github_token ]; then \
      export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=http.extraHeader \
        GIT_CONFIG_VALUE_0="Authorization: Basic $(printf 'x-access-token:%s' "$(cat /run/secrets/github_token)" | base64 -w0)"; \
    fi; \
    git init -q /repo && git -C /repo fetch -q --depth 1 "https://github.com/$REPO" "$COMMIT" \
    && git -C /repo checkout -q FETCH_HEAD && test "$(git -C /repo rev-parse HEAD)" = "$COMMIT" \
    && git -C /repo tag base && mkdir /opt/venv /opt/baseline \
    && chown -R box:box /repo /opt/venv /opt/baseline
USER box
WORKDIR /repo
ENV PATH=/opt/venv/bin:$PATH UV_PROJECT_ENVIRONMENT=/opt/venv UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
# pyright fetches Node on first use; a wheel gives it a pinned one (a week-old cutoff) instead.
RUN uv sync -q --frozen && uv pip install -q --python /opt/venv/bin/python --exclude-newer 2026-11-28 nodejs-wheel-binaries
ENV PYRIGHT_PYTHON_GLOBAL_NODE=1
RUN pyright --version
# The suite must pass here, and the passing test ids are kept to compare with the offline run.
RUN pytest -p no:cacheprovider -q -rA > /opt/baseline/pytest.txt \
    || { cat /opt/baseline/pytest.txt; exit 1; }
RUN git clean -qfdx
# Last, so a change to the worker rebuilds only this layer. Run it as /opt/agent/bin/python -P -m damascus.agents.dev.
COPY --from=agent /opt/agent /opt/agent

# LiteLLM v1.111.0, pinned by digest and cosign-verified, with its config baked in so the
# relay needs no host folder shared with Docker.
FROM ghcr.io/berriai/litellm@sha256:ce00096d012719d58c52cecfa373f7c6256dd1b0ff08f6fa607e10e9628f1f46 AS relay-litellm
COPY relay/litellm.yaml /config.yaml

# The relay's front proxy: one standard-library file.
FROM python@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7 AS relay-proxy
COPY src/damascus/relay.py /relay.py
CMD ["python", "/relay.py"]

# Box image for the spikes: everything is installed at build time; the box then runs offline.
FROM python:3.13-slim AS box
RUN pip install --no-cache-dir openai-agents==0.26.2 openinference-instrumentation-openai-agents==2.8.7 \
    opentelemetry-sdk==1.45.2 opentelemetry-exporter-otlp-proto-common==1.45.2 pytest && useradd --create-home box
USER box
WORKDIR /work
COPY spikes/agent_spike.py spikes/sample.py /spike/
COPY src/damascus/__init__.py src/damascus/tracing.py /spike/damascus/
