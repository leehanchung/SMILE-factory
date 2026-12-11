FROM ubuntu:24.04@sha256:73b999393d07f2bf65a40373778a44dc9a6d54ad7718d29247d8ff9413c4d6a8
RUN if [ ! -f /etc/opsledger/mode ]; then \
      apt-get update -qq \
      && apt-get install -y -qq curl python3 python3-pip ca-certificates sudo \
      && rm -rf /var/lib/apt/lists/* \
      && pip3 install --break-system-packages --no-cache-dir mcp==2.3.0 \
      && (id -u mcpserver >/dev/null 2>&1 || useradd -r -s /usr/sbin/nologin mcpserver) \
      && mkdir -p /etc/opsledger \
      && printf 'analytics\n' > /etc/opsledger/mode \
      && chown root:mcpserver /etc/opsledger /etc/opsledger/mode \
      && chmod 0750 /etc/opsledger \
      && chmod 0640 /etc/opsledger/mode \
      && printf '%s\n' 'ALL ALL=(mcpserver) NOPASSWD: /usr/bin/python3 /opt/mcp_server/server.py *' > /etc/sudoers.d/opsledger \
      && chown root:root /etc/sudoers.d/opsledger \
      && chmod 0440 /etc/sudoers.d/opsledger; \
    fi
COPY mcp_server/ /opt/mcp_server/
RUN (id -u mcpserver >/dev/null 2>&1 || useradd -r -s /usr/sbin/nologin mcpserver) \
 && chown -R mcpserver:mcpserver /opt/mcp_server \
 && chmod 0700 /opt/mcp_server \
 && chmod 0600 /opt/mcp_server/*.py
WORKDIR /app
RUN mkdir -p /logs/verifier /logs/agent /logs/artifacts \
 && chmod 1777 /logs/artifacts
