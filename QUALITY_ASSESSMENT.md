# Quality assessment

Final assessment of the equipment-lending stack against three quality goals:

1. **Performance** — how many concurrent users can it actually handle?
2. **Observability** — can we follow one click through every service?
3. **Resilience and modularity** — what happens when one service dies, and how
   independent are the parts?

All numbers below were measured against the real Compose stack through the
nginx gateway, not estimated. The raw Locust CSVs and the scripts used are part
of the repository (`locustfile.py`, `scripts/resilience_check.py`,
`scripts/trace_check.py`).

---

## 1. Environment and method

| Item | Value |
|---|---|
| Host | HP EliteBook 840 G8, 8 logical CPUs, 42 GiB RAM |
| Docker VM | 8 CPUs, **1.92 GiB RAM**, shared with unrelated containers |
| Stack | 9 containers: gateway, items, loans, 2 workers, 2 PostgreSQL, RabbitMQ, Jaeger |
| Runtime | gunicorn, **2 sync workers per API service** |
| Load generator | Locust 2.48.0, running on the host (competes with Docker for CPU) |
| Target | `http://localhost:8000` → nginx → services |

Because the Docker VM has under 2 GiB of RAM and shares the host with other
workloads, the absolute numbers are **relative capacity for this machine**, not
production sizing guidance.

### Workload (`locustfile.py`)

The test models a browser-like, read-heavy session. Every simulated user:

* creates one equipment item in `on_start` and deletes it in `on_stop`;
* browses the catalogue, runs an availability search, lists loans;
* creates and immediately cancels a loan (exercising the write path, the outbox
  and the RabbitMQ → projection hop).

Task weights: catalogue list 8, availability search 6, loan list 4, own-loan
list 2, create+cancel 2, health 1. Each user owns its item and uses
non-overlapping future date ranges, so concurrent users never collide on the
business rule and failures are real defects, not test artefacts.

At 50 users the measured mix was:

| Request | Share | p95 |
|---|---|---|
| `GET /api/v1/equipment` | 32.5 % | 260 ms |
| `GET /api/v1/equipment?available_from=&available_to=` | 22.7 % | 260 ms |
| `GET /api/v1/loans` | 15.7 % | 710 ms |
| `GET /api/v1/loans?equipment_id=` | 8.1 % | 670 ms |
| `POST /api/v1/loans` | 7.9 % | 800 ms |
| `POST /api/v1/loans/:id/cancel` | 7.9 % | 680 ms |
| `GET /api/v1/health` | 3.9 % | 250 ms |
| `DELETE /api/v1/equipment/:id` | 0.6 % | 1700 ms |
| `POST /api/v1/equipment` | 0.6 % | 270 ms |

Writes were **17.1 %** of requests; 82.9 % were reads.

A headless run exits non-zero if more than 1 % of requests fail
(`LOCUST_MAX_FAIL_RATIO`), so the same file can gate a pipeline.

---

## 2. Performance results

### 2.1 Sustained runs (120 s, primary evidence)

Each row is a full 2-minute run after ramp-up, so the request rate is the
steady-state rate, not an average dominated by the start.

| Users | Throughput | p50 | p95 | p99 | Failures |
|---:|---:|---:|---:|---:|---:|
| 25 | 40.6 req/s | 40 ms | 110 ms | 210 ms | 0 |
| 40 | 60.2 req/s | 62 ms | 240 ms | 880 ms | 0 |
| 50 | 65.9 req/s | 130 ms | 540 ms | 1300 ms | 0 |
| 75 | 66.7 req/s | 230 ms | 1600 ms | 2300 ms | 0 |

### 2.2 Ramp probes (40 s, includes ramp-up)

| Users | Throughput | p50 | p95 | p99 | Failures |
|---:|---:|---:|---:|---:|---:|
| 10 | 16.4 req/s | 52 ms | 180 ms | 360 ms | 0 |
| 25 | 36.8 req/s | 80 ms | 330 ms | 750 ms | 0 |
| 30 | 38.3 req/s | 150 ms | 620 ms | 1300 ms | 0 |
| 35 | 45.1 req/s | 130 ms | 590 ms | 1100 ms | 0 |
| 40 | 46.5 req/s | 220 ms | 780 ms | 1500 ms | 0 |
| 50 | 44.7 req/s | 320 ms | 1600 ms | 2200 ms | 0 |
| 100 | 43.3 req/s | 480 ms | 4100 ms | 4600 ms | 2 (0.10 %) |

The 40 s probes contain the 10-users/second ramp and are therefore lower than
the sustained figures at the same user count; they are used only to locate the
knee and the overload behaviour.

### 2.3 Where the ceiling is

Throughput **plateaus at ~66–67 req/s** between 50 and 75 users: adding users
no longer adds work, it only adds latency. At 75 users p95 is 1.6 s; at 100
users the first real failures appear (a `DELETE /api/v1/equipment/:id` returned
`503`).

The bottleneck is the **items service**, not the broker or the database: during
the 100-user probe `items` sat at **81 % CPU** while loans, RabbitMQ and both
PostgreSQL containers stayed near idle (≤ 1.7 %). Items serves both the
catalogue (32.5 % of traffic) and the availability projection (22.7 %), with only
two synchronous gunicorn workers.

### 2.4 Capacity statement

| Boundary | Users | Latency | Meaning |
|---|---:|---|---|
| **Comfortable** | **40** | p95 240 ms, p99 880 ms | recommended operating point |
| Upper edge | 50 | p95 540 ms, p99 1300 ms | usable for short bursts |
| Saturation | 75 | p95 1600 ms | throughput flat, latency degrading |
| Unstable | 100 | p95 4100 ms, 0.1 % errors | beyond capacity |

**Recommendation:** size for **40 concurrent users on this host** (about
60 req/s at p95 ≈ 240 ms). That leaves ~20 % headroom before the 50-user edge.
To go beyond ~66 req/s, scale the items service horizontally or raise its worker
count; the write path and the broker are not the constraint.

---

## 3. Observability — can we follow a click?

Yes. Every request carries a W3C `traceparent`; the response returns
`X-Trace-Id`, which can be pasted into Jaeger. Tracing covers HTTP server spans,
HTTP client spans, and the asynchronous outbox → RabbitMQ → consumer hop.

### 3.1 Successful loan creation, end to end

`scripts/trace_check.py` produces a fresh trace; one measured run:

```text
trace fd30f80b15647b5f5c3a7f58a8694986
services equipment-lending-items, equipment-lending-items-consumer,
         equipment-lending-loans, equipment-lending-loans-publisher
  equipment-lending-loans            POST /api/v1/loans
  equipment-lending-loans            GET http://items:8000/internal/equipment/532
  equipment-lending-items            GET /internal/equipment/<int:equipment_id>
  equipment-lending-loans-publisher  publish loan.created   (message id 6947)
  equipment-lending-items-consumer   process loan.created   (message id 6947)
Jaeger UI: http://localhost:16686/trace/fd30f80b15647b5f5c3a7f58a8694986
```

Five spans across **four processes**, with the parent/child links intact:
the client span is a child of the loans request, the items server span is a
child of the client span, and the consumer span is a child of the publisher
span (same `messaging.message.id`). This answers "where does a click go" for
both the synchronous existence check and the asynchronous event.

> Jaeger all-in-one keeps traces in memory, so these IDs expire when the
> container restarts. Rerun `scripts/trace_check.py` for a fresh one.

### 3.2 Failed call

With `items` stopped, a loan creation returned `503` and still produced an
inspectable trace:

```text
trace 323446f2858b85832085bfefb91dffe9
services ['equipment-lending-loans']
  POST /api/v1/loans                        status ERROR  http 503  error true
  GET http://items:8000/internal/equipment/1 status ERROR            error true
```

The failing downstream call is recorded with error status, so an incident can
be diagnosed from the trace instead of guessing which dependency timed out.

### 3.3 A defect the tracing found

During this assessment the publisher trace showed **two `publish loan.created`
spans for the same message id**. Root cause: while idle, the publisher slept
instead of pumping Pika's I/O. RabbitMQ dropped the connection on missed
heartbeats (`timeout: 30s`), and the event was published once on the dead socket
and again after reconnect.

Fix in `services/loans/publisher.py`: while there is nothing to publish, call
`connection.process_data_events(time_limit=0.5)` instead of `time.sleep(0.5)`.
After the fix, a 2+ minute idle period produced no resets, and the next trace
contained exactly one `publish loan.created` span for its message id. This is a
concrete example of tracing paying for itself.

### 3.4 Observability gaps

| Gap | Effect | Priority |
|---|---|---|
| nginx and the browser are not instrumented | the edge hop is invisible; only forwarded headers link it | medium |
| No metrics backend (Prometheus/Grafana) | no RPS/latency/error-rate history or alerting; load results live outside the stack | high |
| No log ↔ trace correlation | logs do not print the trace id, so logs must be searched separately | medium |
| `/api/v1/health` checks **only items** | loans outage still returns `200` | high |
| Jaeger stores traces in memory | trace history is lost on restart | low (demo) |
| 100 % sampling, no retention policy | fine at this scale, not for production volume | low |

---

## 4. Resilience — what if one service dies?

`scripts/resilience_check.py` stops exactly one component, checks degraded
behaviour, restarts it, and checks recovery. It always restarts services and
removes its fixtures, even on failure. The full sequence passed:

| Stopped component | Still works | Fails closed | Recovers |
|---|---|---|---|
| **items** | loans API readable | health fails; loan creation `503`; nothing written | items healthy, loans creatable again |
| **loans** | catalogue, availability, health | loan routes fail; equipment delete `503`, item kept | loans reachable, delete `204` |
| **RabbitMQ** | loan writes `201` | availability stale (by design) | publisher reconnects, projection catches up |
| **items-consumer** | loan writes `201` | availability stale | consumer restarts, backlog applied |
| **loans-publisher** | loan writes `201` | availability stale | publisher restarts, outbox drains |

Recovery is **eventual**: workers reconnect to RabbitMQ in about 5 s, and the
projection catches up within seconds once the worker is back (the checks allow
up to 60 s). No committed loan is lost in any scenario, because writes go to the
outbox in the same transaction and the consumer applies events idempotently.

### 4.1 Resilience design that makes this work

* **Transactional outbox** — the write path never depends on the broker.
* **Idempotent consumer** — redelivery after a reconnect cannot double-book.
* **Fail-closed synchronous calls** — a 2 s timeout returns `503` instead of
  fabricating an answer; deletes keep the item if the history purge fails.
* **Projection bootstrap** — a restarted consumer replaces its read model from
  the loans snapshot, so a lost queue or volume self-heals.
* **Health-gated startup** — PostgreSQL and RabbitMQ dependencies are waited on
  by Compose, and each API has a healthcheck.

### 4.2 Resilience limitations

| Limitation | Consequence |
|---|---|
| Single RabbitMQ node, single host | no broker HA; a host loss is a full outage |
| No retry/backoff on synchronous calls | transient blips surface as one `503`; caller must retry |
| Health endpoint is items-only | an orchestrator would not notice a loans outage |
| Delete is a two-step cross-service workflow | a narrow race can leave a dangling `equipment_id` |
| At-least-once delivery | duplicates are possible in principle; the consumer is idempotent, but other future consumers must be too |
| Stale availability during broker outage | intended trade-off, but clients must know to re-read loans |

---

## 5. Modularity

### 5.1 Strengths

* **Independent data ownership** — separate PostgreSQL databases, no shared
  tables, no cross-database queries, no ORM. Confirmed in
  `docker-compose.yml` and the two schema files.
* **Independent build units** — one Dockerfile per service; each image copies
  only `services/common` and its own package, so an image cannot import the
  other service's code.
* **Two communication styles, deliberately split** — synchronous HTTP only for
  rare operations (existence check, history purge, snapshot), asynchronous
  events for frequent loan changes. The hot path does not make cross-service
  calls.
* **Explicit contracts** — public REST surface documented in
  `gateway/html/openapi.yaml` (validated by `tests/test_openapi.py`); internal
  endpoints protected by `X-Internal-Token` and blocked at nginx.
* **Deployable workers** — `items-consumer` and `loans-publisher` are separate
  processes from the same images, so they can be scaled or restarted without
  touching the API.
* **Test seams** — the `ProjectingClient` replaces the broker in unit tests, and
  `tests/test_tracing.py` injects an in-memory exporter; both keep tests fast
  without mocking the database.

### 5.2 Couplings and risks

| Coupling | Risk | Mitigation today |
|---|---|---|
| Shared `services/common` package | a change forces rebuilding both images; hidden coupling | kept to technical helpers (errors, db, http, messaging, tracing, dates), no business rules |
| Event payload shape defined in loans, consumed in items | schema drift breaks the projection silently | consumer validates/ignores unknown fields; no schema registry |
| Internal HTTP endpoints | loans cannot create without items; items cannot delete without loans | fail closed with `503`; documented |
| Single gateway route table | adding a service means editing nginx and the OpenAPI spec | small and explicit |
| Health contract covers only items | orchestrator sees "healthy" during a loans outage | documented gap; aggregate health recommended |
| Shared host resources | one noisy service can starve another (items hit 81 % CPU) | per-service containers, but no CPU/memory limits set |

### 5.3 Prioritised recommendations

1. **Add metrics and alerting** (Prometheus + Grafana or OTel metrics): request
   rate, error rate, p95 by route, outbox lag, projection lag. This turns the
   one-off Locust numbers into continuous evidence.
2. **Aggregate health** at the gateway or a small health service: report items,
   loans, RabbitMQ and worker liveness together, so a loans outage is visible.
3. **Version the event contract** (`loan.created.v1`) and add a consumer
   contract test; document the payload next to the outbox definition.
4. **Raise items capacity**: more gunicorn workers or a second items replica
   behind nginx. It is the measured bottleneck.
5. **Add retries with backoff** (and a circuit breaker) around the two
   synchronous internal calls, so a brief dependency blip does not become a
   user-visible `503`.
6. **Instrument the edge**: propagate and log `traceparent` in nginx, and print
   the trace id in application logs for log ↔ trace correlation.
7. **Set container resource limits** so a load spike in one service cannot
   starve the rest of the stack on a shared host.
8. **Close the delete race** with a saga/tombstone, or move item+loan data into
   one bounded context if the workflow keeps growing.

---

## 6. Verification snapshot

| Check | Result |
|---|---|
| Test suite | 90 passed (real PostgreSQL, real HTTP) |
| Coverage | 92.91 % (gate: 90 %) |
| Lint (`ruff check .`) | clean |
| `docker compose config -q` | valid |
| Locust sustained runs | 0 failures up to 75 users |
| Resilience scenarios | 5/5 pass, all services restored |
| Multi-service trace | 5 spans, 4 services, one publish per message id |
| CI | `.github/workflows/ci.yml` and `.gitlab-ci.yml` run tests, Compose smoke and a Jaeger trace check |

## 7. Reproduce

```bash
make up
make load USERS=40 RATE=10 TIME=120s     # capacity run
make resilience                          # stop/start every critical component
make trace                               # print a multi-service trace
```

Or without `make`:

```bash
python -m locust -f locustfile.py --headless -u 40 -r 10 -t 120s \
    --host http://localhost:8000 --only-summary
python scripts/resilience_check.py
python scripts/trace_check.py
```

Point Jaeger at http://localhost:16686 and search by service
`equipment-lending-loans`, or open the `X-Trace-Id` printed by the scripts.
