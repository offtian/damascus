# Box image for the spikes: everything is installed at build time; the box then runs offline.
FROM python:3.13-slim
RUN pip install --no-cache-dir openai-agents==0.26.2 openinference-instrumentation-openai-agents==2.9.0 \
    opentelemetry-sdk==1.46.1 opentelemetry-exporter-otlp-proto-common==1.46.1 pytest && useradd --create-home box
USER box
WORKDIR /work
COPY agent_spike.py sample.py /spike/
COPY --from=damascus __init__.py tracing.py /spike/damascus/
