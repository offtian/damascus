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

# Box image for the spikes: everything is installed at build time; the box then runs offline.
FROM python:3.13-slim AS box
RUN pip install --no-cache-dir openai-agents==0.26.2 openinference-instrumentation-openai-agents==2.8.7 \
    opentelemetry-sdk==1.45.2 opentelemetry-exporter-otlp-proto-common==1.45.2 pytest && useradd --create-home box
USER box
WORKDIR /work
COPY spikes/agent_spike.py spikes/sample.py /spike/
COPY src/damascus/__init__.py src/damascus/tracing.py /spike/damascus/
