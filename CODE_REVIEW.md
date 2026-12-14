# Code Review — Equipment Lending

This document answers the code-review questions from *08-Code Review* with
concrete evidence from this repository. It focuses on questions **1, 2, 3 and
5**; each section states what the code does, where to see it, and what follows
from it. The last section lists the changes made for this review.

## 1. Service boundaries

### What each service does

| Component | Owns | Does **not** do |
|---|---|---|
| **gateway** (`gateway/`) | HTTP edge: static SPA, API docs, reverse proxy, blocks `/internal/*` | business rules, database access |
| **items** (`services/items/`) | equipment catalogue and the availability read model (`busy_period`, `projection_state`); equipment CRUD; availability filtering | loan lifecycle, double-booking rules |
| **items-consumer** (`services/items/consumer.py`) | applies `loan.*` events to `busy_period`; bootstraps from a snapshot | serves HTTP, owns loans |
| **loans** (`services/loans/`) | loan lifecycle and the double-booking invariant (`loan`), transactional outbox (`outbox_event`) | equipment CRUD, availability API |
| **loans-publisher** (`services/loans/publisher.py`) | forwards committed outbox rows to RabbitMQ | serves HTTP, changes loan state |
| **rabbitmq** | durable topic exchange `lending.events`, durable queue `items.loan-events` | business logic |

Evidence:

* Equipment rules live only in `services/items/service.py`; loan rules and the
  PostgreSQL exclusion constraint live only in `services/loans/service.py` and
  `services/loans/schema.sql`.
* Availability filtering is in `services/items/service.py::list_equipment()`;
  the route supplies the local projection through `busy_ids_fn`
  (`services/items/app.py::equipment_list`).
* The loan date invariant is a database constraint, not an application-only
  check: `loan_no_overlap` in `services/loans/schema.sql`.

### Is a responsibility duplicated or split awkwardly?

There is **no duplicated business rule**. The only duplicated data is the
`busy_period` read model: it copies loan id, equipment id and dates so the items
service can answer availability locally. It is derived data with one writer
(the consumer), not a second source of truth; the loans service remains
authoritative for loan state.

One boundary is **deliberately awkward**: deleting equipment is a workflow
that spans both services. Items owns the equipment row, loans owns the loan
history, so `DELETE /api/v1/equipment/{id}` calls
`DELETE /internal/loans/by-equipment/{id}` first, then deletes the equipment
and its local projection rows. The alternatives are worse:

* letting items delete loan rows directly would break data ownership;
* leaving cancelled loans behind would create orphaned history and keep the
  projection stale.

Consequences: the delete operation depends synchronously on loans (it returns
`503` if loans is unavailable and `409` if an active loan exists), and there is
a small window between the purge and the local delete in which a new loan could
be created. The window is documented in
[README.md](README.md#consistency-and-known-limitations); closing it completely
would need a saga/tombstone or a single database. The current code keeps the
window short and uses a per-equipment advisory lock inside loans
(`services/loans/service.py::_lock_equipment`).

## 2. Communication

### Synchronous HTTP: rare operations only

The shared client is `services/common/http.py::Upstream`. It has a short
timeout (`UPSTREAM_TIMEOUT`, default 2 s), converts connection failures and
timeouts into `UpstreamError`, and the error handler maps that to
`503 service_unavailable`. A request either gets a real answer or fails closed;
it never guesses.

| Caller → callee | Endpoint | Why synchronous | Failure result |
|---|---|---|---|
| loans → items | `GET /internal/equipment/{id}` | A loan needs an immediate existence answer before it is written | `503`, no loan inserted |
| items → loans | `DELETE /internal/loans/by-equipment/{id}` | The purge must finish before the equipment row is deleted | `503`, equipment kept; `409` if loans are active |
| items-consumer → loans | `GET /internal/loans/active-periods` | One snapshot when the consumer starts; the only way to recover a projection that missed events while offline | retries every 5 s; availability stays failed closed |

Evidence: `services/loans/app.py::loans_create`, `services/items/app.py::
equipment_delete`, `services/items/clients.py`, `services/items/consumer.py::
sync_snapshot`.

### Asynchronous events: frequent changes

Every committed loan change writes one `outbox_event` in the **same database
transaction** (`services/loans/service.py::_record_event`, called from
`create_loan`, `change_loan`, `cancel_loan`, `purge_equipment`). The publisher
reads unpublished rows with `FOR UPDATE SKIP LOCKED`, publishes persistent
messages with publisher confirms and `mandatory=True`, and marks the row
published in the same transaction (`services/loans/publisher.py::
publish_pending`). The consumer applies events through
`services/items/projection.py::apply_event`, using an upsert keyed by `loan_id`
and deleting rows on cancel/purge (`services/items/consumer.py::on_message`).

The topology is declared by both sides
(`services/common/messaging.py::declare_topology`): durable topic exchange
`lending.events`, durable queue `items.loan-events`, binding `loan.*`. Events
are `loan.created`, `loan.changed`, `loan.cancelled`, `loan.purged`.

### What happens when something is down?

| Failure | Effect on writes | Effect on availability |
|---|---|---|
| **items** unreachable | `POST /loans` returns `503`; no loan row is written | unchanged (items is the one that is down) |
| **loans** unreachable | `DELETE /equipment` returns `503`; equipment stays | availability still works from the local projection; consumer snapshot retries |
| **RabbitMQ** unreachable | loan writes still succeed; outbox rows accumulate | stale (old projection) until the publisher reconnects and drains the outbox |
| **consumer** down | loan writes still succeed; queue holds events | stale until the consumer restarts; the start-up snapshot replaces the projection |
| **publisher** down | loan writes still succeed; outbox grows | stale until the publisher restarts |
| **cold projection** (no snapshot, no event ever applied) | not applicable | `503 service_unavailable`, never “everything is free” |

Consequences:

* The write path is not coupled to the broker. A broker outage delays
  availability updates but cannot lose a committed loan change.
* Delivery is at-least-once. A crash after publishing but before marking the
  row can resend an event; the consumer's upsert/delete operations are
  idempotent, so this is harmless. This is stated in the publisher’s docstring
  and covered by `tests/test_messaging.py`.
* The availability endpoint is eventually consistent. After a write there is a
  short propagation delay (publisher poll + consumer). That is the price of
  removing the synchronous loans call from the read path.
* Poison messages are dropped (`nack(requeue=False)`) after a JSON/shape error;
  transient failures (database/network) are requeued (`nack(requeue=True)`).
  See `services/items/consumer.py::on_message`.

## 3. Data ownership

### Who owns what

| Data | Owner | Stored in | Written by |
|---|---|---|---|
| Equipment rows | items | `equipment` in the items database | items API |
| Availability projection | items | `busy_period`, `projection_state` in the items database | items-consumer |
| Loan rows | loans | `loan` in the loans database | loans API |
| Outbox events | loans | `outbox_event` in the loans database | loans API, in the loan transaction |
| Published marker | loans | `outbox_event.published_at` | loans-publisher |

Evidence:

* `services/items/schema.sql` creates only equipment/projection tables;
  `services/loans/schema.sql` creates only loan/outbox tables. Neither schema
  references the other database.
* Each service is configured with exactly one `DATABASE_URL`, pointing at its
  own database (`docker-compose.yml`, service blocks `items` and `loans`).
* The gateway has no database configuration at all.
* Availability no longer reads loans: `services/items/app.py::equipment_list`
  calls `projection.busy_equipment_ids` against the items database.

### Does one service access another service’s database directly?

**No.** There is no shared schema, no cross-database query, and no SQL in one
service that names the other service’s tables. The only ways data crosses the
boundary are:

1. **HTTP** for the three rare operations listed in section 2;
2. **RabbitMQ** for loan lifecycle events.

This is visible in `services/items/clients.py` (HTTP only) and
`services/items/consumer.py` (events only). The loans service never opens the
items database; it only calls `GET /internal/equipment/{id}`.

### Consequences and trade-offs

* Cross-service referential integrity is not enforced by a foreign key. A
  purge/delete race can leave a loan with a dangling `equipment_id`; this is
  accepted, bounded with an advisory lock inside loans, and documented in the
  README. The alternative (shared database) would remove the race but also
  remove service independence.
* The items database contains duplicated loan dates. This is intentional
  CQRS/read-model duplication. It is derived, rebuildable from the snapshot,
  and never used to authorize a loan; loans remains the source of truth.
* Deleting an item removes its projection rows in the items transaction
  (`services/items/service.py::delete_equipment`) after loans has accepted the
  purge. There is no cross-database transaction; consistency is repaired by
  the snapshot on consumer restart.

## 5. Independence

### What can be built, tested and deployed separately

* **Separate Dockerfiles and images.** `services/items/Dockerfile` builds
  `equipment-lending-items`; `services/loans/Dockerfile` builds
  `equipment-lending-loans`; `tests/Dockerfile` builds the test runner. Each
  application image copies only `services/common` and its own service
  directory, not the other service.
* **Separate build commands.** `docker compose build items` and
  `docker compose build loans` (also `make build-items` / `make build-loans`)
  rebuild one image without rebuilding the other.
* **Separate data stores.** Each service has its own PostgreSQL container,
  credentials and volume. The tests can start either Flask app with the other
  service pointed at an unreachable URL (`tests/test_api.py` fail-closed tests).
* **Separate worker processes.** The consumer and publisher reuse their
  service image with a different `command`; either can be restarted without
  touching the APIs. The publisher is deliberately a **single** process: it
  publishes in outbox-id order and the projection relies on that order.
  `SKIP LOCKED` prevents two transactions from claiming the same row, but it
  does not provide global ordering, so running two publisher instances could
  apply a `loan.created` after its `loan.cancelled` and resurrect a stale busy
  period.
* **Service-level tests.** `tests/test_services.py` exercises items and loans
  rules directly against their separate databases; `tests/test_messaging.py`
  tests the publisher/consumer boundary with a fake channel and does not
  require a real broker. The tests are not split into per-service CI jobs (see
  point 6 below), but neither service needs the other's source code to run its
  own rules.

### What dependencies make independence difficult?

1. **`services/common` is shared code**, not a published library. A change
   there requires rebuilding both images. It is deliberately small (dates,
   errors, DB helpers, HTTP client, messaging topology) and contains no
   business rules, but it is a build-time coupling.
2. **Internal HTTP contracts are a runtime coupling.** `GET
   /internal/equipment/{id}`, `DELETE /internal/loans/by-equipment/{id}` and
   `GET /internal/loans/active-periods` must stay compatible. They are
   token-protected and versioned only by convention (paths), not by a schema
   registry or contract tests.
3. **Event payloads are a runtime coupling.** The consumer expects
   `id/equipment_id/from_date/to_date` for create/change/cancel and
   `equipment_id` for purge. Adding fields is safe; renaming or removing them
   would require a coordinated deploy.
4. **One Compose stack and one CI pipeline.** The full smoke test needs
   gateway + both services + both databases + RabbitMQ. That is appropriate for
   an integration test, but it means the repository is deployed as a stack, not
   as independently versioned services.
5. **Schema creation happens at service start-up** (`db.init_schema`), not
   through a separate migration tool. It is idempotent and serialized with a
   PostgreSQL advisory lock, but a schema change still requires deploying the
   owning service.
6. **The test suite is a single pytest run.** It is organized by service but not
   split into separate CI jobs/images. A failure in the shared test harness can
   block both services’ pipelines.

These are normal trade-offs for a small teaching system. The important point
is that no service needs the other’s code or database to build; only the
integration test and the running system need both.

## Changes made for this review

The starting point had two services with separate databases and Dockerfiles,
but availability was computed by a synchronous call from items to loans on
every equipment list request, and there was no event channel. This review
changed that:

| Before | After |
|---|---|
| items called loans on every availability request (`active-equipment`) | items reads a local `busy_period` projection; loans changes arrive as `loan.*` events |
| no transactional event log | `outbox_event` written in the same transaction as each loan change; publisher confirms and marks published |
| one root multi-stage Dockerfile for everything | `services/items/Dockerfile`, `services/loans/Dockerfile`, `tests/Dockerfile`; each app image contains only its service |
| no broker, no eventual consistency | RabbitMQ durable topic exchange/queue; consumer with ack/nack, idempotent upsert and start-up snapshot |
| availability and delete failed only on direct HTTP errors | availability fails closed when the projection is cold; delete still fails closed when loans is down |
| tests exercised only direct HTTP | tests cover outbox publishing/rollback, event application, ack/nack, snapshot replacement and projection idempotency; `ProjectingClient` simulates the broker hop without requiring RabbitMQ |
| smoke test assumed immediate consistency | smoke test waits for the projection and verifies cancel/restart behaviour |

## Recommended next change

Add **contract tests for the internal endpoints and event payloads** (for
example, JSON-schema checks shared by both test suites). That would catch a
rename in the equipment-existence response or a loan-event field before it
becomes a production `503` or a silently stale projection. It directly reduces
the runtime coupling described in section 5 without giving up separate
databases.
