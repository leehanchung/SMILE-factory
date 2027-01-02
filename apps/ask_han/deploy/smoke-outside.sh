#!/usr/bin/env bash
# Outside-in smoke checks. Run from a machine that is NOT the VM:
#   deploy/smoke-outside.sh ask.example.com [backend-port]
# Read-only: sends `initialize` only. It never calls ask_han, so no question is stored.
set -uo pipefail
host="${1:?usage: smoke-outside.sh HOSTNAME [BACKEND_PORT]}"
port="${2:-8000}"
case "$port" in
	"" | *[!0-9]*) echo "Invalid backend port: $port" >&2; exit 2 ;;
esac
base="https://$host"
fail=0
ok() { printf 'PASS %s\n' "$1"; }
bad() { printf 'FAIL %s\n' "$1"; fail=1; }
code() { curl -sS -o /dev/null -w '%{http_code}' --max-time 20 "$@" 2>/dev/null || echo 000; }

H=(-H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream')
INIT='{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"smoke","version":"0"}}}'

# 1. DNS + TLS (curl verifies the chain and hostname by default)
if getent hosts "$host" >/dev/null 2>&1 || [ -n "$(dig +short "$host" 2>/dev/null)" ]; then ok "DNS resolves"; else bad "DNS does not resolve"; fi
if [ "$(code -I "$base/")" != 000 ]; then
	ok "TLS handshake + valid cert"
else
	bad "TLS failed"
fi

# 2. HTTP redirects to HTTPS
c="$(code "http://$host/mcp")"
case "$c" in 301 | 302 | 307 | 308) ok "http -> https ($c)" ;; *) bad "http did not redirect ($c)" ;; esac

# 3. Non-/mcp paths are 404 from the edge
if [ "$(code "$base/")" = 404 ]; then
	ok "/ is 404"
else
	bad "/ is not 404"
fi

# 4. MCP initialize works through the proxy (this is what Host/Origin protection can break)
out="$(curl -sS --max-time 20 "${H[@]}" -d "$INIT" "$base/mcp" 2>&1)"
if grep -q '"serverInfo"' <<<"$out"; then
	ok "initialize returns serverInfo"
else
	bad "initialize failed: ${out:0:200}"
fi

# 5. Request size cap (Caddy max_size 32KB) -> 413
big="$(head -c 70000 /dev/zero | tr '\0' 'a')"
c="$(code "${H[@]}" -d "{\"jsonrpc\":\"2.0\",\"id\":2,\"method\":\"x\",\"params\":{\"p\":\"$big\"}}" "$base/mcp")"
if [ "$c" = 413 ]; then
	ok "oversized body rejected (413)"
else
	bad "oversized body got $c (want 413)"
fi

# 6. A forged Host never reaches the app. Caddy has no site for it, so no MCP answer may come back.
out="$(curl -sS --max-time 20 "${H[@]}" -H 'Host: evil.example.net' -d "$INIT" "$base/mcp" 2>&1)"
if grep -q '"serverInfo"' <<<"$out"; then
	bad "forged Host got an MCP answer"
else
	ok "forged Host gets no MCP answer"
fi

# 7. Backend port is not reachable from outside
if command -v timeout >/dev/null; then tmo=(timeout 5); elif command -v gtimeout >/dev/null; then tmo=(gtimeout 5); else tmo=(); fi
if [ "${#tmo[@]}" -eq 0 ]; then
	bad "port $port check needs timeout or gtimeout (not installed)"
elif "${tmo[@]}" bash -c "exec 3<>/dev/tcp/$host/$port" 2>/dev/null; then
	bad "port $port is open to the internet"
else
	ok "port $port closed"
fi

# 8. Spoofed X-Forwarded-For must not change behaviour (cannot assert more from outside; the real check is
#    the rate-limit test in RUNBOOK.md section 11).
c="$(code "${H[@]}" -H 'X-Forwarded-For: 1.2.3.4' -d "$INIT" "$base/mcp")"
if [ "$c" = 200 ]; then
	ok "initialize with spoofed XFF still 200"
else
	bad "spoofed XFF got $c"
fi

exit "$fail"
