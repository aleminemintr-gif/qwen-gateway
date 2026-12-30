# qwen-gateway

An OpenAI-compatible gateway you can run on one small machine, with per-user keys, daily limits, a per-minute rate limit, failover across backends, a memory-aware chat page, and a built-in demo model so it works before you have any backend at all.

This is the standalone rebuild of the private `qwen4-gateway`. That one needed a Modal deployment and a Kaggle notebook behind a tunnel to answer anything. This one needs nothing: `./run.sh` starts it on a clean machine with Python 3.10 or newer and no packages to install. Point it at a real model when you have one; it will use it.

```
browser / OpenAI client ---> gateway (this repo) ---> backend: any OpenAI-compatible /v1
                                     |                 backend: another one (failover)
                                     |                 backend: built-in demo model
                                     +-- SQLite: keys (hashed), usage, memory facts
```

## Quick start

```bash
git clone <this repo> && cd qwen4-standalone
./run.sh
```

First run writes `config.json` with a fresh admin token and starts on `http://127.0.0.1:8080`. Then create yourself a key:

```bash
ADMIN=$(python3 -c "import json;print(json.load(open('config.json'))['admin_token'])")
curl -s -X POST localhost:8080/admin/users \
  -H "authorization: Bearer $ADMIN" -H 'content-type: application/json' \
  -d '{"name":"me"}'
```

The response contains `sk-…` once. Open `http://127.0.0.1:8080/`, paste the key, and chat. Or use it as an OpenAI endpoint:

```bash
curl -s localhost:8080/v1/chat/completions \
  -H "authorization: Bearer sk-…" -H 'content-type: application/json' \
  -d '{"messages":[{"role":"user","content":"hello"}]}'
```

Any OpenAI client works with base URL `http://127.0.0.1:8080/v1` and the key.

## Point it at a real model

Add a backend to `config.json` and restart:

```json
"backends": [
  {
    "name": "primary",
    "base_url": "https://your-endpoint.example/v1",
    "api_key": "…",
    "model": "qwen"
  }
]
```

`base_url` is anything that speaks the OpenAI chat-completions API: vLLM, llama.cpp's server, Ollama's OpenAI endpoint, a Modal deployment, a tunnel to a notebook, or a hosted provider. Backends are tried in order. One that returns 5xx or refuses the connection is marked dead for `dead_seconds` (default 30) and skipped; the next one answers. If every backend is down the demo model still answers, so the service never hard-fails.

## What it gives you

- **Per-user keys.** `sk-…` keys, stored only as SHA-256 hashes. `rotate` replaces one, `disable` stops it instantly.
- **Limits that survive a restart.** Requests and tokens per day live in SQLite; the per-minute window is in memory. Per-user overrides are possible when you create a user.
- **A concurrency cap.** Over the cap the gateway answers `429` with `Retry-After` instead of queueing forever.
- **Streaming.** `stream: true` is proxied as SSE, and usage is still recorded when the stream ends.
- **Memory.** Facts per user, sent as a system message on every request. The chat page can add and delete them; the API is `GET/POST/DELETE /v1/memory`.
- **A chat page.** One HTML file, no build step, no external assets: streaming answers, key stored in the browser only, memory panel, usage in the header.
- **Admin API.** Create, list, disable, enable, rotate; usage per user; a config view that never shows secrets.
- **Metrics.** Prometheus text on `/metrics`: requests, tokens, backend failures, last request duration.

## API

| method | path | auth | purpose |
|---|---|---|---|
| GET | `/` | none | chat page |
| GET | `/healthz` | none | liveness, backend state, limits |
| GET | `/metrics` | none | Prometheus metrics |
| GET | `/v1/models` | key | models the backends report |
| POST | `/v1/chat/completions` | key | chat, streaming or not |
| GET | `/v1/me` | key | your limits and today's usage |
| GET/POST/DELETE | `/v1/memory` | key | list, add, clear memory facts |
| GET | `/admin/users` | admin | list users |
| POST | `/admin/users` | admin | create a user, returns the key once |
| POST | `/admin/users/{name}/{disable,enable,rotate}` | admin | manage a key |
| GET | `/admin/usage` | admin | requests and tokens per user today |
| GET | `/admin/config` | admin | effective config, secrets removed |

Full request and response shapes: [docs/API.md](docs/API.md).

## Configuration

| key | default | meaning |
|---|---|---|
| `host` / `port` | `127.0.0.1` / `8080` | listen address |
| `admin_token` | required | guards `/admin`, at least 16 chars |
| `db_path` | `state/gateway.db` | SQLite file |
| `default_model` | `qwen-demo` | model sent when a request names none |
| `limits.requests_per_day` | 200 | per user, counted in the database |
| `limits.tokens_per_day` | 400000 | per user, prompt + completion |
| `limits.requests_per_minute` | 20 | per user, sliding window |
| `limits.max_concurrent` | 4 | across the whole process |
| `backends[]` | empty | `name`, `base_url`, `api_key`, `model`, `timeout_s`, `dead_seconds` |

Environment: `HOST`, `PORT`, `ADMIN_TOKEN`, `DB_PATH`, `DEFAULT_MODEL`, `GATEWAY_CONFIG`, `GATEWAY_DISABLE_DEMO=1`.

## Run it in a container

```bash
docker build -t qwen-gateway .
docker run -d --name qwen-gateway -p 127.0.0.1:8080:8080 \
  -e ADMIN_TOKEN=$(openssl rand -hex 24) \
  -v "$PWD/state:/app/state" qwen-gateway
```

`docker compose up -d` does the same with a volume. The image is `python:3.12-slim`, no pip install step, no build toolchain.

## Run it as a service

`systemd/qwen-gateway.service` runs it as an unprivileged user with a hardened unit. Put the config in `/etc/qwen-gateway/config.json` (mode 0600) and state in `/var/lib/qwen-gateway`.

## Tests

```bash
python3 -m unittest discover -s tests -t .
```

53 tests, standard library only, no network. They start a fake OpenAI-compatible upstream and the gateway itself on ephemeral ports, then exercise: config validation, key creation/rotation/disable, hashing, usage accounting, the sliding-window limiter, streaming and non-streaming passthrough, failover from a dead upstream to the demo model, memory injection, the daily request and token caps, the per-minute cap, the concurrency cap, admin routes, and the metrics endpoint.

## Limits, honestly

- The per-minute window is per process. Two instances behind a load balancer each allow the full minute rate.
- Memory is a list of short facts, not a vector store. It is injected as a system message; long fact lists cost prompt tokens.
- Token counts for streamed answers come from the upstream's `usage` when it sends one, otherwise from a length estimate.
- No TLS. Put it behind a reverse proxy (Caddy, nginx) if it leaves localhost; the keys travel in the `Authorization` header.
- SQLite is fine for a handful of users on one box. It is not a multi-tenant service.

## License

MIT. See [LICENSE](LICENSE).
