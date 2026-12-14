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
        LDB[("PostgreSQL loans<br/>loan<br/>outbox_event")]
    end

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
```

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

RabbitMQ default login: `lending` / `lending`.

### Useful commands

```powershell
docker compose ps
docker compose logs -f gateway items loans items-consumer loans-publisher rabbitmq
docker compose run --rm --build tests

# stop, keep all data
docker compose --profile test down

# DANGER: also delete the items, loans and RabbitMQ volumes
docker compose --profile test down -v
```

## Tests

The pytest suite uses real PostgreSQL and real HTTP. RabbitMQ is simulated by
`ProjectingClient`, which drains the outbox and applies events to the items
projection after each request. `scripts/smoke.py` exercises the real RabbitMQ
hop against the running Compose stack.
