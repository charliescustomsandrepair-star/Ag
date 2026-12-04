FROM python:3.14-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends git curl tar openssh-client ca-certificates \
    && curl -fsSL https://download.docker.com/linux/static/stable/x86_64/docker-29.9.2.tgz -o /tmp/docker.tgz \
    && tar xzf /tmp/docker.tgz -C /tmp \
    && install -m 0755 /tmp/docker/docker /usr/local/bin/docker \
    && rm -rf /tmp/docker.tgz /tmp/docker /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY kai9000 ./kai9000
COPY scripts ./scripts

RUN addgroup --system kai && adduser --system --ingroup kai kai \
    && mkdir -p /data /workspace \
    && chown -R kai:kai /data /workspace

USER kai
ENV PYTHONUNBUFFERED=1 KAI9000_DB=/data/kai9000.db
EXPOSE 9000
CMD ["python", "-m", "kai9000.main"]
