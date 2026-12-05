#!/bin/sh
# Run the local MLflow server that box traces are loaded into: http://127.0.0.1:5001
# Port 5000 is taken by AirPlay on macOS. Releases newer than the cutoff are ignored.
set -eu
data="$HOME/.damascus/mlflow"
mkdir -p "$data"
cd "$data"
MLFLOW_DISABLE_TELEMETRY=true exec uvx --exclude-newer 2026-11-28 mlflow@3.18.0 server \
    --host 127.0.0.1 --port 5001 --backend-store-uri "sqlite:///$data/mlflow.db"
