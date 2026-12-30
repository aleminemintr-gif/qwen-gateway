# API reference

Base URL `http://<host>:<port>`. JSON in, JSON out. Errors use the OpenAI shape:

```json
{ "error": { "message": "unknown API key", "type": "authentication_error", "code": 401 } }
```

Two credentials exist:

- **user key** — `Authorization: Bearer sk-…`, created by an admin, subject to limits
- **admin token** — `Authorization: Bearer <admin_token>`, only for `/admin/*`

## GET /healthz

No auth. Cheap: it reports backend state without calling them.

```json
{
  "status": "ok",
  "version": "1.0.0",
  "uptime_s": 42.1,
  "backends": [{ "name": "primary", "kind": "http", "alive": true, "model": "qwen" }],
  "backends_alive": 1,
  "limits": { "requests_per_day": 200, "tokens_per_day": 400000, "requests_per_minute": 20, "max_concurrent": 4 }
}
```

## GET /v1/models

Auth: user key. Returns the union of what the live backends report, always including the demo models when the demo backend is on.

```json
{ "object": "list", "data": [{ "id": "qwen-demo", "object": "model", "owned_by": "local" }] }
```

## POST /v1/chat/completions

Auth: user key. Body is the OpenAI chat body. Supported passthrough fields: `temperature`, `top_p`, `max_tokens`, `max_completion_tokens`, `stop`, `presence_penalty`, `frequency_penalty`, `seed`, `response_format`, `tools`, `tool_choice`, `n`, `user`. Extra field: `use_memory` (default `true`) controls whether saved facts are injected.

```json
{ "model": "qwen", "messages": [{ "role": "user", "content": "hello" }], "stream": false }
```

Non-streaming returns the upstream body unchanged (including its `usage`). Streaming returns `text/event-stream` with `data: {...}` chunks and a final `data: [DONE]`, exactly as an OpenAI client expects. Usage is recorded either way.

Status codes:

| code | meaning |
|---|---|
| 200 | answered |
| 400 | body is not JSON, `messages` missing or empty, a message has no role |
| 401 | no key, unknown key |
| 403 | key disabled |
| 413 | body over 2 MB |
| 429 | daily request cap, daily token cap, per-minute cap, or at capacity (`Retry-After` set) |
| 502 | no backend could answer |
| 500 | unexpected server error |

## GET /v1/me

```json
{ "name": "amin", "limits": {…}, "usage_today": { "requests": 3, "tokens": 113 }, "memory_facts": 1 }
```

## /v1/memory

- `GET` → `{"facts": [{"id": 1, "text": "…", "created_at": "…"}]}`
- `POST {"text": "…"}` → `201 {"id": 1, "text": "…"}`. Text is trimmed, limited to 1000 characters, and capped at 200 facts per user.
- `DELETE` → `{"deleted": n}`, clears every fact for the caller.

Facts are injected at the start of the message list as a `system` message ("Known facts about the user, saved by them: …"). If the request already starts with a system message, the facts are appended to it.

## Admin

All admin routes need `Authorization: Bearer <admin_token>`. A wrong token is `401`.

| method | path | body | result |
|---|---|---|---|
| GET | `/admin/users` | — | `{"users": [{id, name, key_hint, created_at, disabled, requests_per_day, tokens_per_day}]}` |
| POST | `/admin/users` | `{"name": "sara", "requests_per_day": 50, "tokens_per_day": 100000}` | `201 {"name", "key"}` — the key is shown once |
| POST | `/admin/users/{name}/disable` | — | `{"name", "disabled": true}` |
| POST | `/admin/users/{name}/enable` | — | `{"name", "disabled": false}` |
| POST | `/admin/users/{name}/rotate` | — | `{"name", "key"}` — the old key stops working |
| GET | `/admin/usage` | — | `{"since", "usage": [{"name", "requests", "tokens"}]}` |
| GET | `/admin/config` | — | effective config, `api_key` and `admin_token` removed |

`409` if the name exists, `400` if the name is not letters/digits/`-`/`_`, `404` for an unknown user or action.

## GET /metrics

Prometheus text:

```
gateway_uptime_seconds 42.1
gateway_backend_requests_total{backend="primary"} 12
gateway_backend_failures_total{backend="primary"} 1
gateway_tokens_total{direction="prompt"} 4100
gateway_tokens_total{direction="completion"} 2200
gateway_last_request_seconds 0.84
gateway_http_requests_total{method="POST",path="/v1/chat/completions"} 12
```
