unexport VIRTUAL_ENV

default:
    @just --list

# Install dependencies
sync:
    uv sync

# Run tests; extra arguments go to pytest
test *args:
    uv run pytest {{args}}

# Ruff lint and format check
lint:
    uv run ruff check .
    uv run ruff format --check .

# Apply ruff fixes and formatting
fix:
    uv run ruff check --fix .
    uv run ruff format .

# Pyright strict
types:
    uv run pyright

# Everything that should pass before a push
check: lint types test

# Build the box image
build:
    docker build --target box -t damascus-spike-box .

# Build the image with the baseline agents
build-baselines:
    docker build --target baselines -t damascus-spike-baselines .

# Start the box network, the stand-in relay and the box image
up:
    spikes/net.sh up

# Remove the network and the relay
down:
    spikes/net.sh down

# Local trace viewer on http://127.0.0.1:5001
mlflow:
    scripts/mlflow.sh

# Run the tool-call spike in a box and load its traces into MLflow (needs `just up` and `just mlflow`)
trace model runs="1":
    #!/bin/sh
    set -eu
    log=$(mktemp)
    digest=$(ollama list | awk -v m="{{model}}" '$1 == m {print $2}')
    # A box that dies still leaves its finished spans in the log, so load them either way.
    spikes/box.sh -e DAMASCUS_COMMIT="$(git describe --always --dirty)" -e DAMASCUS_MODEL_DIGEST="$digest" \
        damascus-spike-box python /spike/agent_spike.py "{{model}}" "{{runs}}" >"$log" || echo "box exited $?"
    grep -v '^OTLP ' "$log" || true
    PYTHONPATH=src uv run python -m damascus.tracing <"$log" || { echo "log kept at $log"; exit 1; }
    rm -f "$log"
