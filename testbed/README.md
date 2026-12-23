# RCA Bench testbed

Four Go services and postgres for fault-injection experiments. Contracts: "RCA Bench — component contracts v0".

For isolated parallel stands use `../experiments/MULTISTAND.md`. Compose accepts
`CONTAINER_PREFIX`, `NETWORK_NAME`, `POSTGRES_CONTAINER`, and the four
`GATEWAY_PORT`, `ORDERS_PORT`, `INVENTORY_PORT`, `PAYMENTS_PORT` variables.
Ports bind to localhost; defaults preserve the original single-stand names.

| Service | Port | Calls | Database |
|---|---|---|---|
| gateway | 8080 | orders, inventory | — |
| orders | 8081 | inventory, payments | orders |
| inventory | 8082 | — | inventory |
| payments | 8083 | — | payments |
| postgres | internal only | — | one per service |

## Run

```sh
docker compose up -d --build
./scripts/smoke.sh        # pilot checklist, needs Linux, bash 4+, curl, jq, docker
docker compose down -v    # drop the stack and the seeded data
```

If a container named `postgres` already exists on the host, set another name for this one:
`POSTGRES_CONTAINER=rca-postgres docker compose up -d`. Services reach it by the compose service name either way.

## Layout

- `cmd/<service>` — HTTP handlers of each service.
- `internal/service` — lifecycle, instrumentation, `/health/*`, `/metrics`, `/internal/faults`, `/internal/reset`.
- `internal/faults` — Fault API: high_latency, error_rate, db_slow, db_pool_exhaustion, cpu_hog, memory_leak. Crash is `docker kill` / `docker start`.
- `internal/db`, `internal/upstream` — pool and HTTP client that write `db_query` and `upstream_call` lines.
- `internal/telemetry` — JSONL logger and Prometheus metrics.
- `postgres/init.sql` — schema and seed, applied on first start of an empty volume.

## Behaviour worth knowing

- Request handling is not cancelled when the caller gives up, so a slow callee logs its full latency and finishes its write.
- Reservations and charges are idempotent by `X-Request-ID`: a retry returns the stored response.
- Not found, out of stock and declined payments roll back their transaction but log the query as `ok`.
- gateway maps a 5xx answer from a dependency to 502 `upstream_error` and keeps 4xx; 504 (timeout) and 503 (connection refused) come only from its own transport failures, on any route (or from a fault injected into gateway itself).
- Order ids keep growing across resets.
