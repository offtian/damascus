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

# Run the tool-call spike in a box (needs `just up`; its traces load if `just mlflow` is running)
trace model runs="1":
    DAMASCUS_MODEL="{{model}}" spikes/box.sh damascus-spike-box python /spike/agent_spike.py "{{model}}" "{{runs}}"

# Run the orchestrator: the Temporal worker, the GitHub poll and the thread-post sender (needs a Temporal server on DAMASCUS_TEMPORAL_ADDRESS)
serve:
    uv run python -m damascus.service
