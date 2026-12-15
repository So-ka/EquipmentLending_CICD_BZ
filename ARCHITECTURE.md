# Architecture

Equipment Lending is a small event-driven microservice stack. Each service owns
its database and is built from its own Dockerfile. Frequent loan changes travel
through RabbitMQ; the few operations that need an immediate answer use
authenticated internal HTTP.

## Runtime diagram

```mermaid
flowchart LR
    B["Browser / SPA"] -->|"HTTP :8000"| G["nginx gateway"]

    G -->|"/api/v1/equipment<br/>/api/v1/health"| I["items API"]
    G -->|"/api/v1/loans"| L["loans API"]
    G -.->|"static SPA + OpenAPI docs"| B

    subgraph Items["items service"]
        I
        C["items-consumer<br/>(worker, same image)"]
        IDB[("PostgreSQL items<br/>equipment<br/>busy_period<br/>projection_state")]
    end

    subgraph Loans["loans service"]
        L
        P["loans-publisher<br/>(worker, same image)"]
        LDB[("PostgreSQL loans<br/>loan<br/>outbox_event<br/>+ traceparent")]
    end

    J["Jaeger<br/>UI :16686<br/>OTLP/HTTP :4318"]

    I --> IDB
    C --> IDB
    L --> LDB
    P --> LDB

    L -->|"writes loan + outbox<br/>in one transaction"| LDB
    P -->|"polls unpublished outbox"| LDB
    P -->|"publish loan.created / changed /<br/>cancelled / purged"| R[("RabbitMQ<br/>lending.events topic<br/>items.loan-events queue")]
    R -->|"consume loan.*"| C

    L -->|"rare HTTP:<br/>equipment exists?"| I
    I -->|"rare HTTP:<br/>purge loan history"| L
    C -->|"startup snapshot:<br/>active loan periods"| L

    I -.->|"spans"| J
    L -.->|"spans"| J
    C -.->|"spans"| J
    P -.->|"spans"| J
```

## Distributed tracing

Every application process exports OpenTelemetry spans over OTLP/HTTP to Jaeger.
The nginx gateway is not itself instrumented, but forwards `traceparent` and
`tracestate` from instrumented clients.

| Hop | Instrumentation |
|---|---|
| browser → loans/items | Flask **SERVER** span, route and status; response has `X-Trace-Id` |
| loans → items, items → loans | HTTP **CLIENT** span with W3C context injected; the callee's SERVER span is a child |
| loans → outbox → publisher → RabbitMQ → consumer | `traceparent` stored in `outbox_event`, publisher creates a **PRODUCER** span and puts the context in the message headers, consumer creates a **CONSUMER** span as its child |
| consumer start-up snapshot | **CONSUMER** span around the HTTP snapshot call |

A single loan creation therefore appears in one trace across **four**
processes: `equipment-lending-loans`, `equipment-lending-items`,
`equipment-lending-loans-publisher` and `equipment-lending-items-consumer`.

```text
POST /api/v1/loans                      loans
├── GET http://items:8000/internal/...   loans (client)
│   └── GET /internal/equipment/<id>     items (server)
└── publish loan.created                 loans-publisher (producer)
    └── process loan.created             items-consumer (consumer)
```

Verify it with the stack running:

```powershell
.venv\Scripts\python.exe scripts\trace_check.py
```

The script creates a temporary equipment item and loan, follows the
`X-Trace-Id` response header into Jaeger, waits until all four services are
present, prints the tree above and deletes the fixture. Traces are visible at
http://localhost:16686. Jaeger all-in-one keeps them in memory, so a Jaeger
restart clears trace history but not application data.

## Quality attributes

Measured against the running stack; details and raw numbers in
`QUALITY_ASSESSMENT.md`.

| Attribute | Evidence |
|---|---|
| Performance | Locust: comfortable at 40 users (60 req/s, p95 240 ms); throughput plateaus near 66 req/s; items service is the bottleneck |
| Observability | One loan creation = one trace across loans, items, publisher and consumer; failures recorded as error spans |
| Resilience | Stopping items, loans, RabbitMQ, consumer or publisher leaves the rest usable and recovers automatically; writes never depend on the broker |
| Modularity | Separate databases and images, explicit REST/event contracts, fail-closed internal calls; shared `services/common` is the main coupling |

## Communication paths

| Path | Type | When | Failure behaviour |
|---|---|---|---|
| loans → items `GET /internal/equipment/{id}` | HTTP, token-protected | Creating a loan | `503`, no loan written |
| items → loans `DELETE /internal/loans/by-equipment/{id}` | HTTP, token-protected | Deleting equipment | `503`, equipment kept; `409` if loans are active |
| items-consumer → loans `GET /internal/loans/active-periods` | HTTP, token-protected | Consumer start-up | Retries; availability stays failed closed |
| loans → outbox → RabbitMQ → items-consumer | Async events | Every loan create/change/cancel/purge | Writes still succeed; availability is stale until the publisher catches up |

Events are written to `outbox_event` in the same database transaction as the
loan change. The publisher sends persistent messages with confirms, then marks
the outbox row as published. Delivery is at-least-once; the consumer applies
events idempotently to `busy_period`.

Availability is read from the local items projection. A projection that has
never been synchronised returns `503` instead of listing everything as free.

## Data ownership

| Data | Owner | Stored in |
|---|---|---|
| Equipment | items | `equipment` |
| Availability projection | items | `busy_period`, `projection_state` |
| Loans | loans | `loan` |
| Outbox events | loans | `outbox_event` |

There are no shared tables and no cross-database queries. The only data exchange
is internal HTTP or RabbitMQ.

## How to start

From the repository root, with Docker Desktop running:

```powershell
docker compose up --build -d --wait
```

Or, if `make` is installed:

```powershell
make up
```

### URLs

| What | URL |
|---|---|
| SPA | http://localhost:8000/ |
| REST API | http://localhost:8000/api/v1 |
| Swagger docs | http://localhost:8000/api/v1/docs |
| Health | http://localhost:8000/api/v1/health |
| RabbitMQ management | http://localhost:15672 |
| Jaeger trace UI | http://localhost:16686 |

RabbitMQ default login: `lending` / `lending`.

### Useful commands

```powershell
docker compose ps
docker compose logs -f gateway items loans items-consumer loans-publisher rabbitmq jaeger
docker compose run --rm --build tests
.venv\Scripts\python.exe scripts\trace_check.py
.venv\Scripts\python.exe -m locust -f locustfile.py --headless -u 40 -r 10 -t 120s --host http://localhost:8000 --only-summary
.venv\Scripts\python.exe scripts\resilience_check.py

# stop, keep all data
docker compose --profile test down

# DANGER: also delete the items, loans and RabbitMQ volumes
docker compose --profile test down -v
```

## Tests

The pytest suite uses real PostgreSQL and real HTTP. RabbitMQ is simulated by
`ProjectingClient`, which drains the outbox and applies events to the items
projection after each request. `tests/test_tracing.py` uses an in-memory span
exporter to assert that the trace continues through the outbox and RabbitMQ,
and across a real HTTP call between two instrumented Flask apps.
`scripts/smoke.py` exercises the real RabbitMQ hop and
`scripts/trace_check.py` the real Jaeger hop against the running Compose
stack.
