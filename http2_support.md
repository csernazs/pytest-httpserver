# Plan / Design Notes: HTTP/2 support for pytest-httpserver

> Status: **POC**. Core works end-to-end (HTTP/2 over TLS via Hypercorn, plus
> Hypercorn HTTP/1.1 cleartext). README "Missing features" entry, `reno` note,
> and a `doc/` how-to are intentionally postponed.

## Why this is non-trivial

The library is built on Werkzeug's `make_server` (`BaseWSGIServer`), a
synchronous **WSGI** server. WSGI (PEP 3333) is HTTP/1.1-only and cannot carry
HTTP/2, so the existing backend cannot be upgraded — instead the **server
backend is made pluggable** and the *same* Werkzeug WSGI `application()` runs
under Hypercorn when HTTP/2 (or Hypercorn's HTTP/1.1) is requested.

The Werkzeug `Request`/`Response` objects, all matchers and every
`respond_with_*` method are preserved because Hypercorn simply wraps the
existing WSGI app — only the transport changes.

### Hypercorn facts that shaped the design (verified on 0.18.0)
- `hypercorn.run.run(config)` takes **only** `config` (no app/sockets args on
  this version). The programmatic entry point is
  `hypercorn.asyncio.run.worker_serve(app_wrapper, config, sockets=..., shutdown_trigger=...)`.
- An `AppWrapper` is built from a WSGI app via `hypercorn.utils.wrap_app(app, wsgi_max_body_size, "wsgi")`.
- `Config` enables TLS only when given `certfile` + `keyfile` **file paths**; it
  does **not** accept an `ssl.SSLContext` object. So HTTP/2 TLS is configured via
  cert/key files (generated in-memory by `trustme` and written to a temp dir).
- `alpn_protocols` defaults to `["h2", "http/1.1"]`; set to `["http/1.1"]` for
  HTTP/1.1-only.
- A `Sockets` namedtuple (`secure_sockets` / `insecure_sockets` / `quic_sockets`)
  is passed to `worker_serve`; we create the listening socket ourselves to learn
  the ephemeral port (mirrors werkzeug's `make_server`).

## Final design

### Backend selection
A new `backend` keyword argument selects the transport, defaulting to the
existing stdlib/Werkzeug server so the default install is unchanged:

- `backend="werkzeug"` (default) — original `make_server`. HTTP/1.1 only;
  requesting `protocol="http/2"` raises `HTTPServerError`.
- `backend="hypercorn"` — Hypercorn. `protocol` selects `http/1.1` (cleartext) or
  `http/2` (TLS, ALPN). For `http/2`, TLS is mandatory; when no `certfile`/
  `keyfile` is supplied, `trustme` generates a self-signed cert automatically.

Params added to `HTTPServerBase.__init__` (and forwarded by `HTTPServer` and
`BlockingHTTPServer`): `backend`, `protocol`, `certfile`, `keyfile`, `ca_certs`,
`keyfile_password`. `client_ssl_context` is exposed on the instance for test
clients to verify the auto-generated cert.

### `pytest_httpserver/hypercorn_support.py` (availability gate)
Keeps the package importable **without** the optional `http2` extra:
- Tries to import `hypercorn` and `trustme`; exposes `is_hypercorn_available()`.
- When unavailable, `HypercornBackend` is a stub that raises `RuntimeError` on
  construction. When available, it re-exports the real `HypercornBackend`.
- `httpserver.py` imports `HypercornBackend` / `is_hypercorn_available` from here,
  **not** directly from `hypercorn_backend`, so the heavy imports never run
  unless the extra is present.

### `pytest_httpserver/hypercorn_backend.py`
`HypercornBackend` builds a `Config`, wraps the WSGI app with `wrap_app(..., "wsgi")`,
creates the listening socket, and serves via `worker_serve` in a daemon thread's
asyncio loop. `shutdown_trigger` awaits an `asyncio.Event` set by `stop()`
(`loop.call_soon_threadsafe`), mirroring werkzeug's `shutdown()`.

### `pytest_httpserver/httpserver.py`
- `_start_hypercorn()` builds the backend and updates `self.port`,
  `self.ssl_context` (so `url_for()` returns `https://`), and
  `self.client_ssl_context`.
- `start()` / `stop()` / `is_running()` branch on `self.backend`.
- `wait_for_server_ready()` passes `client_ssl_context` to `urllib` for TLS.

### `pytest_httpserver/pytest_plugin.py`
Session fixtures `httpserver_backend` and `httpserver_protocol` default to env
vars `PYTEST_HTTPSERVER_BACKEND` / `PYTEST_HTTPSERVER_PROTOCOL` (default
`werkzeug` / `http/1.1`), threaded into `make_httpserver` / `_ipv4` / `_ipv6`.

## Dependencies (`pyproject.toml`)
- Optional extra `http2 = ["hypercorn", "trustme"]` under
  `[project.optional-dependencies]`.
- `httpx = { extras = ["http2"] }` added to `[tool.poetry.group.test]`
  (`requests` cannot speak HTTP/2).
- `make dev` forwards `EXTRA` to `poetry install --extras` (used by CI to install
  the `http2` extra). mypy has an `ignore_missing_imports` override for
  `hypercorn`/`trustme` so `make mypy` passes without the extra.

## Public API
- `HTTPServer(host, port, backend="hypercorn", protocol="http/2", ...)`
  (and `BlockingHTTPServer`).
- `server.client_ssl_context` — `ssl.SSLContext` trusting the auto-generated CA
  (for `httpx.Client(http2=True, verify=server.client_ssl_context)`).

## Tests (`tests/test_http2.py`)
Marked `pytest.mark.ssl` **and** `skipif(not is_hypercorn_available(), ...)`.
Covers HTTP/2 JSON response + h2 negotiation, matchers over HTTP/2, Hypercorn
HTTP/1.1 cleartext, and blocking-mode HTTP/2.

## CI (`.github/workflows/ci.yml`, single-Python, no matrix)
- `test-import-without-http2` — installs only the `test` group (no `http2`
  extra) and asserts `import pytest_httpserver` works and
  `is_hypercorn_available() is False`; the HTTP/2 tests are confirmed skipped.
- `test-http2` — installs the `http2` extra and actually runs
  `tests/test_http2.py --ssl`.
- The setup composite action gained an optional `extras` input; the venv cache
  key includes extras so the two venvs don't contaminate each other.

## Gotchas / notes
- Hypercorn cannot take an `ssl.SSLContext`; we always configure via
  cert/key **files** (trustme or explicit).
- The `backend="hypercorn"` path ignores a passed `ssl_context` (not
  translatable to files); pass `certfile`/`keyfile` instead, or rely on trustme.
- `threaded` is irrelevant for the async Hypercorn backend.

## Postponed (not required for the POC)
- Remove `HTTP/2` from README "Missing features"; add a `doc/` how-to.
- Add a `reno` release note under `releasenotes/`.
