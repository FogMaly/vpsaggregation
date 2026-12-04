FROM debian:bookworm-slim

RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        ca-certificates \
        iproute2 \
        iptables \
        python3 \
        tcpdump \
    && rm -rf /var/lib/apt/lists/*

COPY tailscale /usr/local/bin/tailscale
COPY tailscaled /usr/local/bin/tailscaled
COPY app /opt/vpsaggregation/app
COPY vpsagg_data_plane.py /opt/vpsaggregation/vpsagg_data_plane.py
COPY vpsagg_agent.py /opt/vpsaggregation/vpsagg_agent.py
COPY node_enroll.py /opt/vpsaggregation/node_enroll.py

RUN chmod 0755 \
        /usr/local/bin/tailscale \
        /usr/local/bin/tailscaled \
        /opt/vpsaggregation/vpsagg_data_plane.py \
        /opt/vpsaggregation/node_enroll.py

ENV PYTHONPATH=/opt/vpsaggregation \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

CMD ["sleep", "infinity"]
