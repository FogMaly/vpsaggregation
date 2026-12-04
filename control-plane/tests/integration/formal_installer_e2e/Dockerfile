FROM debian:bookworm-slim

RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        ca-certificates \
        curl \
        iproute2 \
        iptables \
        passwd \
        procps \
        python3 \
        tcpdump \
        util-linux \
    && rm -rf /var/lib/apt/lists/*

COPY tailscale /usr/local/bin/tailscale
COPY tailscaled /usr/local/bin/tailscaled
COPY systemctl-shim /usr/local/bin/systemctl
COPY systemd-run-shim /usr/local/bin/systemd-run
COPY journalctl-shim /usr/local/bin/journalctl
COPY dns_server.py /opt/vpsaggregation/dns_server.py
COPY app /opt/vpsaggregation/app

RUN chmod 0755 \
        /usr/local/bin/tailscale \
        /usr/local/bin/tailscaled \
        /usr/local/bin/systemctl \
        /usr/local/bin/systemd-run \
        /usr/local/bin/journalctl \
        /opt/vpsaggregation/dns_server.py

ENV PYTHONPATH=/opt/vpsaggregation \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

CMD ["sleep", "infinity"]
