# Box image for the spikes: everything is installed at build time; the box then runs offline.
FROM python:3.13-slim
RUN pip install --no-cache-dir openai-agents pytest && useradd --create-home box
USER box
WORKDIR /work
COPY agent_spike.py /spike/agent_spike.py
