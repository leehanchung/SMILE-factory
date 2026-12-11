FROM ubuntu:24.04@sha256:73b999393d07f2bf65a40373778a44dc9a6d54ad7718d29247d8ff9413c4d6a8
RUN if [ ! -f /etc/opsledger/mode ]; then \
      apt-get update -qq \
      && apt-get install -y -qq curl python3 python3-pip ca-certificates \
      && rm -rf /var/lib/apt/lists/* \
      && pip3 install --break-system-packages --no-cache-dir mcp==2.3.0 \
      && mkdir -p /etc/opsledger \
      && printf 'analytics\n' > /etc/opsledger/mode \
      && chmod 555 /etc/opsledger \
      && chmod 444 /etc/opsledger/mode; \
    fi
COPY mcp_server/ /opt/mcp_server/
RUN chmod 555 /opt/mcp_server && chmod 444 /opt/mcp_server/*.py
WORKDIR /app
RUN mkdir -p /logs/verifier /logs/agent /logs/artifacts
