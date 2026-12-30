#!/usr/bin/env sh
# One command to run the gateway. On a machine with Python 3.10+ and nothing
# else, this creates a config with a fresh admin token on first run and starts
# the service with the built-in demo model.
set -eu
cd "$(dirname "$0")"

CONFIG="${GATEWAY_CONFIG:-config.json}"

if [ ! -f "$CONFIG" ]; then
  TOKEN=$(python3 -c 'import secrets; print(secrets.token_hex(24))')
  cat > "$CONFIG" <<JSON
{
  "host": "127.0.0.1",
  "port": 8080,
  "admin_token": "$TOKEN",
  "db_path": "state/gateway.db",
  "default_model": "qwen-demo",
  "limits": {
    "requests_per_day": 200,
    "tokens_per_day": 400000,
    "requests_per_minute": 20,
    "max_concurrent": 4
  },
  "backends": []
}
JSON
  chmod 600 "$CONFIG"
  echo "wrote $CONFIG with a fresh admin token"
fi

exec python3 -m gateway --config "$CONFIG"
