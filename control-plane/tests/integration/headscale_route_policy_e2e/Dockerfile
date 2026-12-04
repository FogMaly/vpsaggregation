FROM debian:bookworm-slim

RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        ca-certificates \
        curl \
        iproute2 \
        iptables \
        iputils-ping \
        python3 \
        tcpdump \
    && rm -rf /var/lib/apt/lists/*

COPY tailscale /usr/local/bin/tailscale
COPY tailscaled /usr/local/bin/tailscaled
COPY node_enroll.py /opt/vpsaggregation/node_enroll.py
COPY https_server.py /opt/vpsaggregation/https_server.py

RUN chmod 0755 \
        /usr/local/bin/tailscale \
        /usr/local/bin/tailscaled \
        /opt/vpsaggregation/node_enroll.py \
        /opt/vpsaggregation/https_server.py

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

CMD ["sleep", "infinity"]
