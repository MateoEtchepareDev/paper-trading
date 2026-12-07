# F02 Sandbox socket and speed prototype

Status: **done** (2026-12-07). Requirements: R10. Build order step 1: prove the riskiest part of the architecture first.

## Goal

Prove that the app can talk to a sandbox container with **no network** through a socket on a shared volume, and measure how many candles per second a round trip allows. The result decides whether the one-message-per-candle design holds (see [architecture.md](../architecture.md#architecture)).

## Scope

In: the message protocol, framing, a sandbox server, an app-side client, an echo strategy, a benchmark, and a Docker test.
Out: running real strategy code with limits (F09), the engine (F06).

## Files

```
protocol/src/pt_protocol/messages.py   # message types, encode/decode
protocol/src/pt_protocol/framing.py    # length-prefixed frames over asyncio streams
protocol/src/pt_protocol/address.py    # parse "unix:/path" or "tcp:host:port"
protocol/tests/test_messages.py
protocol/tests/test_framing.py
sandbox/src/pt_sandbox/server.py       # asyncio server, one session per connection
sandbox/src/pt_sandbox/__main__.py     # python -m pt_sandbox --listen <address>
sandbox/tests/test_server.py
backend/src/papertrading/adapters/outbound/sandbox/__init__.py
backend/src/papertrading/adapters/outbound/sandbox/client.py
backend/tests/adapters/test_sandbox_client.py
backend/tests/docker/test_sandbox_docker.py   # marked docker
scripts/bench_sandbox.py               # prints candles per second
docker-compose.yml, sandbox/Dockerfile # update: real sandbox command, socket path
```

## Interfaces

**Address.** `parse_address("unix:/run/pt/sandbox.sock")` or `parse_address("tcp:127.0.0.1:8711")`. TCP is for tests on Windows, where asyncio has no Unix sockets. Inside Docker, Unix only. Setting `PT_SANDBOX_ADDRESS` (default `unix:/run/pt/sandbox.sock`).

**Framing.** Each frame is a 4-byte big-endian length followed by UTF-8 JSON. The maximum frame is 8 MiB; bigger frames raise `FrameTooLarge`. `async write_frame(writer, obj)` and `async read_frame(reader) -> dict`. `read_frame` raises `ConnectionClosed` on a clean end of stream.

**Messages** (stdlib only, frozen dataclasses with `to_dict()` and `from_dict()`; `decode(dict)` picks the class by the `type` field):

| type | Direction | Fields |
|------|-----------|--------|
| `load` | app → sandbox | `session_id: str`, `code: str`, `params: dict` |
| `ready` | sandbox → app | `session_id: str` |
| `candle` | app → sandbox | `t: int` (ms), `o, h, l, c, v: float`, `portfolio: dict` |
| `orders` | sandbox → app | `orders: list[dict]` |
| `error` | sandbox → app | `code: str`, `message: str`, `line: int \| None`, `hint: str \| None` |
| `close` | app → sandbox | none |

An unknown `type` raises `UnknownMessage`.

**Server.** Accepts connections. For each one: expect `load`, reply `ready`, then answer every `candle` with `orders`, until `close` or a disconnect. In F02 the strategy is fixed: if `code == "echo"` it returns no orders, and if `code == "buy_every_10"` it returns one market buy on every 10th candle. Any other code returns `error` with code `strategy_unknown`. A message out of order returns `error` with code `protocol_order`. One broken session never stops the server.

**Client** (backend adapter): `SandboxClient(address)` with `async open(session_id, code, params)`, `async send_candle(candle) -> list[dict]`, `async close()`. It raises a typed `SandboxError(code, message, line, hint)` when the sandbox returns `error`, and `SandboxUnavailable` when it cannot connect.

**Benchmark.** `uv run python scripts/bench_sandbox.py --address tcp:127.0.0.1:8711 --candles 20000` prints `candles_per_second=<n>`. Inside Docker it is run from the app container over the Unix socket.

**Compose.** The sandbox runs `python -m pt_sandbox --listen unix:/run/pt/sandbox.sock`. The socket file must be usable by the app container (permissions 0666 or the same user id).

Sandbox hardening (added in review of F01): a non-root user (uid 10001) in `sandbox/Dockerfile`, `cap_drop: [ALL]`, `security_opt: [no-new-privileges:true]`, `pids_limit: 128`, a small `tmpfs` at `/tmp`, and the existing `read_only`, `mem_limit`, `cpus` and `network_mode: none`. The app container runs as the same uid, so the socket is shared without 0666 if possible.

- **AC8** (docker) Inside the sandbox container, `id -u` is not 0, and writing outside `/tmp` and `/run/pt` fails.

## Tasks

1. Builder A: protocol and sandbox server with their tests.
2. Builder B (after A): client, benchmark, Compose and the Docker test.

## Acceptance criteria

- **AC1** Every message type survives encode → frame → decode unchanged. Unknown types and frames over 8 MiB are rejected with the named errors.
- **AC2** Over TCP on the host, a client session loads `buy_every_10`, sends 100 candles and receives exactly 10 buy orders.
- **AC3** `strategy_unknown`, `protocol_order` and a client disconnect mid-session are handled, and the server still serves a new session afterwards.
- **AC4** The benchmark reports candles per second over TCP on the host.
- **AC5** (docker) With `docker compose up`, the app container runs the benchmark over the Unix socket and gets a result.
- **AC6** (docker) From inside the sandbox container, opening a TCP connection to `1.1.1.1:53` fails.
- **AC7** All quality gates are clean (pytest, ruff, pyright).

**Speed target:** at least 2,000 candles per second over the Unix socket in Docker (1 year of 1-hour candles in under 5 seconds). The result is written in the Result section either way. Below the target means a design change: batching candles, or running the strategy loop inside the sandbox.

## Test plan

Unit tests for AC1–AC3. The benchmark for AC4. A `docker`-marked test that runs `docker compose` for AC5 and AC6.

## Progress

- 2026-12-07: spec written. Hardening added after F01 review. Builder started (tasks 1 and 2 in one builder).

## Result

**Finished:** 2026-12-07.

**Speed:** 3,313 to 3,533 candles per second over the Unix socket in Docker, and about 5,250 over TCP on the host (20,000 candles, echo strategy). The 2,000 target is met, so the one-message-per-candle design stays.

**How to test it:**

```
uv run pytest protocol/tests sandbox/tests backend/tests/adapters
uv run pytest -m docker            # builds and starts the stack, ~35 s
uv run python -m pt_sandbox --listen tcp:127.0.0.1:8711 &
uv run python scripts/bench_sandbox.py --address tcp:127.0.0.1:8711 --candles 20000
MSYS_NO_PATHCONV=1 docker compose exec -T app python /app/scripts/bench_sandbox.py --address unix:/run/pt/sandbox.sock --candles 20000
```

**How it was tested:**

- 44 unit tests (protocol, framing, address, server, client) and 3 Docker tests (benchmark over the Unix socket, no internet from the sandbox, non-root user with a read-only filesystem).
- The tester repeated by hand: a candle before load, a disconnect mid-session, a 9 MiB frame header, and the benchmark on the host and in Docker. `docker inspect` showed CapDrop ALL, no-new-privileges, PidsLimit 128, read-only root, network none, 1 GiB and uid 10001.
- The tester found that a malformed candle (`"o": null`) dropped the session without an error frame. The lead fixed it (`protocol_order: malformed message`), added regression tests for it and for oversize frames at the server level, and made the Docker assertions check the real cause (`Network is unreachable`, `Read-only file system`).

**Known limits and notes:**

- Extra error code `protocol_frame` for oversize or invalid frames. After `strategy_unknown` the server closes the connection.
- The socket is mode 0666 on a volume shared only by the two containers.
- The F02 order format (`{"side": "buy", "type": "market", "size": 1}`) is a placeholder. F09 replaces it with the F06 intents (`OrderRequest` fields).
- F09 must run strategy code as a different user from the sandbox server.
- In Git Bash, use `MSYS_NO_PATHCONV=1` for manual `docker compose exec` commands.
