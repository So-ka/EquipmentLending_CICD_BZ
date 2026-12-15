# Equipment Lending System

![CI](https://github.com/OWNER/REPO/actions/workflows/ci.yml/badge.svg) ![Quality](https://github.com/OWNER/REPO/actions/workflows/quality.yml/badge.svg)
<!-- replace OWNER/REPO with your GitHub path -->

Equipment lending for a university lab, built as a small event-driven
microservice stack. Each service owns its data and is built from its own
Dockerfile. Frequent loan changes travel through RabbitMQ; the few operations
that need an immediate answer use authenticated internal HTTP.

## Architecture

```
browser ──▶ nginx gateway ──▶ items service ──▶ PostgreSQL (items)
               │  static SPA        │  busy_period read model
               │  /api/v1/equipment │        ▲
               └──▶ loans service    │        │ loan.* events
                       │             │        │
                       ├──▶ PostgreSQL (loans) ──▶ loans-publisher ──▶ RabbitMQ
                       │                                                   │
                       └─────── HTTP snapshot ◀── items-consumer ◀─────────┘
```

All four application processes export OpenTelemetry spans to Jaeger over
OTLP/HTTP; see **Distributed tracing — Jaeger** below.

### Services and boundaries

| Component | Responsibility | Data it owns |
|---|---|---|
| **gateway** | nginx edge: serves the static SPA and API docs, proxies `/api/v1/equipment*` and `/api/v1/health` to items, `/api/v1/loans*` to loans, blocks `/internal/*`. No business logic. | none |
| **items service** | Equipment catalogue (create/read/update/delete) and availability queries. Serves availability from a local projection, not from a synchronous loans call. | `equipment`, `busy_period`, `projection_state` in the **items** database |
| **items-consumer** | Same image as items, separate process. Declares the durable queue, bootstraps the projection from a snapshot, then applies `loan.*` events. | writes the items read model |
| **loans service** | Loan lifecycle and the double-booking invariant. Checks that the equipment exists before accepting a loan. Records every change in a transactional outbox. | `loan`, `outbox_event` in the **loans** database |
| **loans-publisher** | Same image as loans, separate process. Publishes unpublished outbox rows to RabbitMQ with publisher confirms, then marks them as sent. | writes `outbox_event.published_at` |
| **rabbitmq** | Durable topic exchange `lending.events`; durable queue `items.loan-events` bound with `loan.*`. | — |
| **jaeger** | All-in-one OpenTelemetry trace backend and UI. Receives spans over OTLP/HTTP. | in-memory traces (development) |

Physical boundaries:

* Each service has **its own PostgreSQL database** and its own `DATABASE_URL`.
  There are no shared tables, no cross-database queries and no ORM.
* Each service has **its own Dockerfile**: `services/items/Dockerfile`,
  `services/loans/Dockerfile`; the test runner has `tests/Dockerfile`. Each
  application image copies only `services/common` and that service's package.
* Internal endpoints under `/internal/*` require `X-Internal-Token` and are
  blocked at nginx.

### Communication

**Synchronous HTTP — only for rare operations.** Calls use a 2-second timeout
(`UPSTREAM_TIMEOUT`) and fail closed with `503 service_unavailable`; they never
guess an answer.

| Caller → callee | When | Failure behaviour |
|---|---|---|
| loans → items `GET /internal/equipment/{id}` | Creating a loan (one existence check) | Loan creation returns `503`; nothing is written |
| items → loans `DELETE /internal/loans/by-equipment/{id}` | Deleting equipment (history purge) | Delete returns `503`; the item stays in place. `409` if a loan is still active |
| items-consumer → loans `GET /internal/loans/active-periods` | Consumer start-up snapshot | Retries after 5 s; availability stays failed closed until a snapshot arrives |

**Asynchronous events — for frequent loan changes.** Every committed loan
change appends an `outbox_event` in the *same database transaction*. The
publisher forwards rows to RabbitMQ and only then marks them published, so a
broker outage delays events but never loses a committed change. Messages are
persistent, published with confirms and `mandatory=True`; delivery is
at-least-once. The consumer applies events idempotently (`UPSERT` on `loan_id`)
and deletes the projection row on `loan.cancelled` or `loan.purged`.

Consequences:

* A loan can be created/changed/cancelled while RabbitMQ is down. The API write
  succeeds; availability becomes stale until the publisher catches up.
* A cold projection (new volume, consumer never ran) makes availability return
  `503`, rather than pretending that every item is free.
* The web API processes do not need a RabbitMQ connection. Only the two worker
  processes do, which is why the unit tests run without a broker.

**Web address (Docker Compose): http://localhost:8000**

| What | URL |
|---|---|
| SPA (equipment + loans) | http://localhost:8000/ |
| REST API base | http://localhost:8000/api/v1 |
| Interactive API docs (Swagger UI from a CDN) | http://localhost:8000/api/v1/docs |
| OpenAPI spec | http://localhost:8000/api/v1/openapi.yaml |
| RabbitMQ management UI | http://localhost:15672 (`lending` / `lending` by default) |
| Jaeger trace UI | http://localhost:16686 |

### Distributed tracing — Jaeger (Checkpoint 7)

All application processes use the OpenTelemetry SDK and export spans over
OTLP/HTTP to the `jaeger` container (`http://jaeger:4318`). The nginx gateway
is not instrumented itself, but it forwards `traceparent` and `tracestate`
headers from instrumented callers.

What the trace covers:

* **HTTP server spans** — every Flask request (public and internal) with method,
  route, status code and service name. The response carries `X-Trace-Id`, which
  makes a request easy to find in Jaeger.
* **HTTP client spans** — every `services/common/http.py` call, with the W3C
  context injected into the outgoing headers. A `loans → items` existence check
  therefore appears as a child of the loans request, with the items server span
  as its child.
* **Asynchronous events** — the current `traceparent` is stored in
  `outbox_event` in the same transaction as the loan change. The publisher
  creates a `PRODUCER` span and puts the context in the RabbitMQ message
  headers; the items consumer creates a `CONSUMER` span as its child. One
  loan creation is thus one trace across **loans, items, loans-publisher and
  items-consumer**, even though the last hop is asynchronous.
* **Projection bootstrap** — the consumer's start-up snapshot has its own span
  and continues into the loans service.

Generate a fresh trace and verify it end to end:

```powershell
.venv\Scripts\python.exe scripts\trace_check.py
# or, on macOS/Linux:
python3 scripts/trace_check.py
```

The script creates a temporary equipment item and loan through the gateway,
reads the `X-Trace-Id` response header, waits for Jaeger to show all four
services, prints the span tree and removes the fixture. Example output:

```text
trace 4ceecc09eddec0e910919fa1bb14b227
services equipment-lending-items, equipment-lending-items-consumer,
         equipment-lending-loans, equipment-lending-loans-publisher
  equipment-lending-loans            POST /api/v1/loans
  equipment-lending-loans            GET http://items:8000/internal/equipment/3
  equipment-lending-items            GET /internal/equipment/<int:equipment_id>
  equipment-lending-loans-publisher  publish loan.created
  equipment-lending-items-consumer   process loan.created
Jaeger UI: http://localhost:16686/trace/4ceecc09eddec0e910919fa1bb14b227
```

Open the printed URL, or browse http://localhost:16686 and select a service
such as `equipment-lending-loans`. Spans are exported in about one-second
batches. The all-in-one Jaeger container stores traces in memory, so restarting
it clears trace history; this does not affect application data. Tracing is
disabled when `OTEL_EXPORTER_OTLP_ENDPOINT` is empty, which is how the unit
suite runs without a collector.

The public URLs, payloads and status codes are unchanged from Checkpoint 3;
the documented `503 service_unavailable` is still the only new failure mode.

## Performance and resilience (Checkpoint 8)

`locustfile.py` defines a browser-like, read-heavy workload (browse catalogue,
search availability, list loans, create and cancel a loan). Every simulated user
owns one equipment item and cleans it up, so runs are repeatable and do not
collide on the overlap rule.

```bash
make load                                   # 25 users, 5/s ramp, 60 s
make load USERS=40 RATE=10 TIME=120s        # sustained capacity run
make resilience                             # stop/start each critical part
```

Measured on this machine (Docker VM: 8 CPUs, 1.92 GiB RAM, shared host):

| Users | Throughput | p50 | p95 | p99 | Failures |
|---:|---:|---:|---:|---:|---:|
| 25 | 40.6 req/s | 40 ms | 110 ms | 210 ms | 0 |
| 40 | 60.2 req/s | 62 ms | 240 ms | 880 ms | 0 |
| 50 | 65.9 req/s | 130 ms | 540 ms | 1300 ms | 0 |
| 75 | 66.7 req/s | 230 ms | 1600 ms | 2300 ms | 0 |
| 100 (40 s probe) | 43.3 req/s | 480 ms | 4100 ms | 4600 ms | 0.10 % |

* **Comfortable capacity: 40 concurrent users** (≈ 60 req/s, p95 240 ms).
* Throughput plateaus at **≈ 66 req/s** beyond 50 users; the items service is the
  bottleneck (81 % CPU, 2 sync workers), not the broker or the databases.
* 100 users is beyond capacity: p95 above 4 s and the first `503`s.

`scripts/resilience_check.py` stops `items`, `loans`, `rabbitmq`,
`items-consumer` and `loans-publisher` one at a time, verifies what still works
and what fails closed, then restarts each and confirms recovery. All five
scenarios pass; writes survive broker and worker outages through the outbox and
the projection catches up after restart.

Full method, trace evidence (success and error), the failure matrix and the
modularity review are in **`QUALITY_ASSESSMENT.md`**.

## Commands (from a fresh checkout)

Requires Docker with the Compose plugin. `make` is convenient but optional.

```bash
git clone <your-repo-url> equipment-lending && cd equipment-lending

make up          # build + start everything, waits until healthy -> http://localhost:8000
make down        # stop and remove the containers (all data volumes are kept)
make test        # run the test suite in Docker against an isolated PostgreSQL
make logs        # follow all application, worker and broker logs
make trace       # create a loan and print its multi-service Jaeger trace
make load        # Locust load test (USERS/RATE/TIME overridable)
make resilience  # stop/start each critical service and verify recovery
```

Without `make`:

```bash
docker compose up --build -d --wait          # start
docker compose down                          # stop
docker compose run --rm --build tests        # tests (uses the "test" profile)
docker compose build items                   # build one service image only
docker compose build loans
```

Other helpers: `make build-items`, `make build-loans`, `make reset`
(**deletes all database and RabbitMQ volumes**), `make test-db` +
`make test-local` (pytest in `.venv` against `localhost:55432`),
`make load` and `make resilience`.

Optional `.env` overrides: `ITEMS_DB_PASSWORD`, `LOANS_DB_PASSWORD`,
`RABBITMQ_PASSWORD`, `INTERNAL_TOKEN` (defaults are development-only).

## Data persistence

Each component has a named volume:

* `items-data` and `loans-data` — the two PostgreSQL databases;
* `rabbitmq-data` — the durable exchange/queue and undelivered messages.

Jaeger all-in-one intentionally has **no volume**: traces live in memory for the
life of the container. This keeps the demo lightweight and prevents unbounded
trace storage; restarting Jaeger does not affect application data.

They survive `make down`/`make up`, rebuilds and container removal; only
`docker compose down -v` / `make reset` deletes them. The test stack uses a
separate, throw-away `test-db` container and never touches development data.

The availability projection is derived data: on start-up the consumer replaces
it with a snapshot from the loans service, then resumes consuming. Deleting the
items volume therefore does not delete loans, but availability stays `503`
until the consumer has synchronised.

There is no automatic import of the old SQLite database: the services use
PostgreSQL schemas. Create data through the SPA or the API.

## Web app

The frontend is a static SPA (`gateway/html`) using hash routes, so nginx only
serves files. It calls the public API through the gateway.

| Workflow | Where |
|---|---|
| Add / edit / remove equipment | **Equipment** page |
| Find equipment free during a date range | **Equipment** page → "Availability radar" |
| Create a loan | **Loans** page → "Create a loan" |
| View / filter loans | **Loans** page |
| Change loan dates / cancel a loan | **Loans** page → *Change* / *Cancel* |

The UI is progressive within the SPA, but JavaScript is required; the REST API
works without it.

## REST API summary

Full details, parameters, examples and error responses are in
`gateway/html/openapi.yaml` (served at `/api/v1/openapi.yaml`).

| Method & URL | Routed to | Purpose | Success |
|---|---|---|---|
| `GET /api/v1/equipment[?available_from=&available_to=]` | items | List (optionally only free in range, from the local projection) | 200 |
| `POST /api/v1/equipment` | items | Add | 201 + `Location` |
| `GET /api/v1/equipment/{id}` | items | Read | 200 |
| `PATCH /api/v1/equipment/{id}` | items | Update name/description | 200 |
| `DELETE /api/v1/equipment/{id}` | items | Remove (purges cancelled history via loans) | 204 |
| `GET /api/v1/loans[?equipment_id=&status=]` | loans | List | 200 |
| `POST /api/v1/loans` | loans | Create (checks the item exists) | 201 + `Location` |
| `GET /api/v1/loans/{id}` | loans | Read | 200 |
| `PATCH /api/v1/loans/{id}` | loans | Change dates (active loans only) | 200 |
| `POST /api/v1/loans/{id}/cancel` | loans | Cancel (idempotent) | 200 |
| `GET /api/v1/health` | items | Health check (items DB) | 200 |

Internal, token-protected endpoints (never proxied by nginx):

| Method & URL | Service | Purpose |
|---|---|---|
| `GET /internal/equipment/{id}` | items | Existence/read check used by loans |
| `GET /internal/health/projection` | items | Projection state and busy-period count |
| `GET /internal/loans/active-periods` | loans | Snapshot used to bootstrap the projection |
| `DELETE /internal/loans/by-equipment/{id}` | loans | Purge cancelled history when an item is deleted |

Errors always look like `{"error": {"code", "message", "details"}}` with status
400 (validation), 404, 405, 409 (conflict), 415, 500 or 503 (dependency or
projection unavailable).

```bash
curl -X POST localhost:8000/api/v1/equipment -H 'Content-Type: application/json' \
     -d '{"name":"Projector","description":"HD projector"}'
curl -X POST localhost:8000/api/v1/loans -H 'Content-Type: application/json' \
     -d '{"equipment_id":1,"from_date":"2026-11-01","to_date":"2026-11-05"}'
# overlapping request -> 409
curl -i -X POST localhost:8000/api/v1/loans -H 'Content-Type: application/json' \
     -d '{"equipment_id":1,"from_date":"2026-11-03","to_date":"2026-11-10"}'
curl -X POST localhost:8000/api/v1/loans/1/cancel
```

## Business rules (tested in `tests/test_services.py`)

* Dates are `YYYY-MM-DD`, real calendar dates; `from_date` ≤ `to_date`; ranges are inclusive.
* Active loans of the same equipment may not overlap. This is enforced by a
  PostgreSQL **exclusion constraint** (`btree_gist` + `daterange(..., '[]')`,
  filtered to `status = 'active'`), so concurrent requests cannot both win.
  Cancelled loans never conflict.
* Only active loans can be changed; cancelling twice is harmless and records
  only one `loan.cancelled` event.
* Equipment with active loans cannot be removed (409). Cancelled loans are
  removed together with the equipment. The purge is protected by a
  per-equipment advisory lock; a very narrow cross-service race remains
  documented below.
* Equipment name is required (max 100 chars); description max 500.
* Availability is answered from the items service's **local projection** of
  active loan periods. If that projection has never been synchronised, the
  request fails with `503` instead of listing everything as free.

### Consistency and known limitations

The availability read model is **eventually consistent**: a loan created or
cancelled is visible in the loans API immediately, while availability may take
a moment (publisher poll interval + consumer) to reflect it. This is the
trade-off for not calling loans on every availability request. Clients that
need a strict answer immediately after a write should re-read through the
loans API.

Deleting an item is still a two-step cross-service workflow: the loans service
purges the item's history, then the items service deletes the equipment row.
A loan created in the tiny window between the two steps could survive with a
dangling `equipment_id`. Removing this race would need a saga/tombstone or
moving both pieces of data into one database; the window is kept short,
protected by a per-equipment advisory lock inside loans, and documented
deliberately.

## Tests

The suite runs against **real PostgreSQL** over real HTTP: `tests/conftest.py`
starts both Flask apps in threaded Werkzeug servers, each connected to its own
database, and auto-creates the test databases. RabbitMQ is not required: the
`ProjectingClient` used by API tests drains the loans outbox and applies each
event to the items projection after the HTTP request, simulating the broker
hop. `tests/test_messaging.py` tests the publisher, consumer callback and
topology with a fake channel against real PostgreSQL.

* `tests/test_services.py` — rules, real SQL, exclusion constraint, concurrency,
  outbox events, projection idempotency and snapshot replacement.
* `tests/test_api.py` — URLs, methods, status codes, JSON, fail-closed paths,
  internal-token protection, availability from the projection.
* `tests/test_messaging.py` — outbox publishing/rollback, event application,
  ack/nack behaviour and snapshot bootstrap.
* `tests/test_tracing.py` — trace continuation through the outbox and RabbitMQ,
  plus W3C context propagation over a real HTTP call between two Flask apps.
* `tests/test_cli.py` — the CLI as an HTTP client.
* `tests/test_openapi.py` — spec validity and that nginx/services expose exactly
  the documented public surface.
* `tests/test_spa.py` — SPA shell, assets and relative API base.

Run locally:

```bash
docker compose up -d --wait test-db
.venv/Scripts/python -m pytest        # Windows
# or
python3 -m pytest                     # macOS/Linux
```

The test DSNs default to `postgresql://lending:lending@localhost:55432/items_test`
and `.../loans_test`; override them with `ITEMS_DATABASE_URL` and
`LOANS_DATABASE_URL`.

## Continuous integration (Checkpoint 4)

| | GitHub Actions | GitLab CI |
|---|---|---|
| Build + unit tests (PostgreSQL service) | `.github/workflows/ci.yml` → **Build & unit tests** | `.gitlab-ci.yml` → `unit-tests` |
| Tests + full Compose build + smoke test + Jaeger trace check | `ci.yml` → **Docker Compose build & smoke test** | `docker-build` |
| Extra check: lint (ruff) + coverage ≥ 90 % | `.github/workflows/quality.yml` | `lint`, `coverage` |

All run on every push and pull request / merge request. Local equivalents:

```bash
pip install -r requirements-dev.txt
python -m pytest --junitxml=junit.xml      # tests
ruff check .                               # lint
python -m pytest --cov                     # coverage, fails under 90 % (see .coveragerc)
```

**Where results are visible**
* GitHub: the run page's *Summary* shows a test-result table and a coverage table; lint findings appear as inline annotations; `junit-report` and `coverage-report` (HTML) are downloadable artifacts; the README badges show pass/fail.
* GitLab: the pipeline's *Tests* tab (JUnit), coverage % on the `coverage` job, code-quality report, `htmlcov` artifact.

The Docker job builds the `tests` image (which uses `tests/Dockerfile`), runs
the tests, starts the whole stack with Compose, and drives the real HTTP API
through nginx with `scripts/smoke.py`. The smoke test waits for the
asynchronous projection: it checks that a new loan makes the item unavailable,
that cancelling makes it available again, and that a second active loan is
still visible after a restart. It then restarts the stack and checks that the
two PostgreSQL databases survived; the availability projection can always be
rebuilt from the loans snapshot, even if the queue is lost.

### Publishing and demonstrating (what to do once)

```bash
git init -b main && git add . && git commit -m "Checkpoint 4: microservices + CI"
git remote add origin https://github.com/OWNER/REPO.git       # create an empty repo first
git push -u origin main                                       # -> both workflows run; wait for green
git remote add gitlab https://gitlab.<university>/<you>/REPO.git
git push gitlab main                                          # -> GitLab pipeline runs
```

Failing run, then the fix (on a branch, so `main` stays green):

```bash
git switch -c demo/broken-overlap
# in services/common/dates.py, ranges_overlap(): change
#   a_from <= b_to and b_from <= a_to
# into
#   a_from <  b_to and b_from <  a_to
git commit -am "Break overlap rule (demo)" && git push -u origin demo/broken-overlap
# -> CI fails: the overlap tests go red.
#    save this run's URL as the "failed run" link; push to GitLab too.
git revert HEAD --no-edit && git push                         # -> green again; the "fixed run"
# open a pull request / merge into main so that main's latest run is green
```

Note: the HTTP API's overlap answer comes from the PostgreSQL exclusion
constraint, so breaking `ranges_overlap()` alone does not make the API accept a
double booking. The unit test `test_ranges_overlap[...]` still fails, which is
enough for the CI demonstration. To break the API too, temporarily drop or
disable `loan_no_overlap` in `services/loans/schema.sql` (and reset the
volumes), then revert.

Submit: the workflow YAML files, the GitHub run URLs (green on `main`, red on
the demo branch, green after the fix) and the equivalent GitLab pipeline URLs.

## CLI (still available)

The CLI is now a thin HTTP client; it needs a running stack (or direct service
URLs) instead of a local SQLite file.

```bash
python lending.py equipment list
python lending.py equipment add --name "Projector" --description "HD"
python lending.py loan create --equipment 1 --from 2026-11-01 --to 2026-11-05
python lending.py loan list
```

Environment: `LENDING_API` (default `http://localhost:8000/api/v1`), or
`LENDING_ITEMS_API` / `LENDING_LOANS_API` to bypass the gateway.

## Code review

`CODE_REVIEW.md` answers the course's code-review questions with concrete
evidence from this repository: service boundaries, communication and failure
modes, data ownership, and independence. It also explains which problems the
event-driven redesign solved and which trade-offs remain.

## Layout

```
gateway/                 nginx.conf, Dockerfile, static SPA, docs, openapi.yaml
services/common/         errors, dates, PostgreSQL helpers, HTTP client, messaging
services/items/          equipment schema/rules, app, projection, consumer, Dockerfile
services/loans/          loans schema/rules, app, outbox publisher, Dockerfile
tests/                   pytest suite (real HTTP + real PostgreSQL) + Dockerfile
scripts/                 smoke.py, trace_check.py, resilience_check.py,
                         junit_summary.py
locustfile.py            Locust performance test (browse + borrow + cancel)
lending.py               CLI over the public REST API
db/test-init.sql         creates the second database in the test container
docker-compose.yml       gateway, services, workers, RabbitMQ, two databases
.github/workflows/       ci.yml, quality.yml        .gitlab-ci.yml
Makefile, requirements*.txt, .coveragerc, ruff.toml
CODE_REVIEW.md, QUALITY_ASSESSMENT.md
```
