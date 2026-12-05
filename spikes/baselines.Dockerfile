# Baseline coding agents, installed at build time. Releases newer than the cutoff are
# ignored, so no dependency is adopted less than a week after it came out. authlib is
# listed because openhands-sdk imports it without installing it.
FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends git tmux && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir uv && useradd --create-home box
RUN uv venv /opt/mini && VIRTUAL_ENV=/opt/mini uv pip install --exclude-newer 2026-11-28 mini-swe-agent==2.4.6 litellm==1.111.0 pytest
RUN uv venv /opt/openhands && VIRTUAL_ENV=/opt/openhands uv pip install --exclude-newer 2026-11-28 openhands==1.16.0 litellm==1.111.0 authlib pytest
RUN for v in mini openhands; do echo "import sys; sys.path.append('/spike'); import netlog" \
    > "$(/opt/$v/bin/python -c 'import site; print(site.getsitepackages()[0])')/sitecustomize.py"; done
USER box
WORKDIR /work
COPY sample.py netlog.py baseline_spike.py /spike/
