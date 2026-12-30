# Architecture

## Pieces

```
gateway/config.py     validate configuration once, at boot
gateway/store.py      SQLite: users, usage, memory
gateway/backends.py   HTTP backends, the demo model, failover router
gateway/limits.py     sliding one-minute window
gateway/app.py        HTTP routes, auth, chat proxy, admin
gateway/ui.py         the single-file chat page
```

No third-party packages. `http.server` for the listener, `http.client` for upstreams, `sqlite3` for state, `threading` for concurrency.

## Request path for a chat call

1. **Authenticate** — bearer key → SHA-256 → row in `users`. Missing or unknown is `401`, disabled is `403`.
2. **Check limits** — daily requests and tokens are read from `usage` for the current UTC day; the per-minute window is checked in memory; the concurrency semaphore is taken without blocking, so a full server answers `429` immediately instead of building a queue nobody can see.
3. **Compose the upstream body** — the caller's messages, the whitelisted sampling fields, and the user's memory facts as a system message.
4. **Route** — backends in configured order, alive ones first. Connection errors and 5xx mark a backend dead for `dead_seconds` and move to the next. If everything fails the demo model answers.
5. **Relay** — non-streaming: the upstream body is passed through byte for byte, so the caller sees exactly what the model said, including `usage`. Streaming: chunked SSE is relayed chunk by chunk as it arrives.
6. **Record** — one `usage` row per request with prompt and completion tokens, the backend name, and whether it streamed.

## Why the demo backend exists

A gateway that cannot start without a GPU is hard to test and hard to demonstrate. The demo model is deterministic, needs no network, and exercises the same code path as a real backend (streaming included), so the test suite covers the real path rather than a mock of it.

## Why limits are split between SQLite and memory

Daily caps must survive a restart, so they are counted from the `usage` table. The per-minute window is intentionally volatile: after a restart a user gets a fresh minute. That is the right trade for a single-box service and avoids a table that grows every second.

## Concurrency

`ThreadingHTTPServer` with one thread per connection, plus a `BoundedSemaphore` for the model calls. The semaphore is what keeps a slow backend from turning into hundreds of open upstream connections. It is acquired non-blocking and released in `finally`.

## Streaming details

The gateway sets `transfer-encoding: chunked` and writes each upstream chunk with HTTP chunk framing as it arrives, then a terminating zero chunk. `x-accel-buffering: no` keeps reverse proxies from buffering. Usage for a stream is taken from the upstream's final `usage` object when present, otherwise estimated from the accumulated text.

## What is deliberately not here

- No TLS, no Caddy, no compose-with-proxy: that belongs to the deployment, not the gateway.
- No accounts, passwords or sessions: keys are issued by an admin and rotated by an admin.
- No vector store: memory is a short list of facts, injected as text.
- No retries within a backend: failover is across backends, which is the failure that actually happens (a sleeping endpoint).
