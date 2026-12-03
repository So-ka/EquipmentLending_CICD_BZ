# Equipment Lending System

![CI](https://github.com/OWNER/REPO/actions/workflows/ci.yml/badge.svg) ![Quality](https://github.com/OWNER/REPO/actions/workflows/quality.yml/badge.svg)
<!-- replace OWNER/REPO with your GitHub path -->

Equipment lending for a university lab, as a small microservice stack:

```
browser ──▶ nginx gateway ──▶ items service ──▶ PostgreSQL (items)
               │  static SPA        ▲
               │  /api/v1/equipment │ internal calls (X-Internal-Token)
               └──▶ loans service ───┘
                       │
                       └──▶ PostgreSQL (loans)
```

* **gateway** — nginx. Serves the static single-page app and the API docs, and
  proxies `/api/v1/equipment*` and `/api/v1/health` to the items service,
  `/api/v1/loans*` to the loans service. It contains no business logic.
* **items service** — Flask + psycopg 3. Owns the equipment catalogue and asks
  the loans service which items are busy.
* **loans service** — Flask + psycopg 3. Owns loans and the double-booking
  invariant, and asks the items service whether an item exists.
* Each service has **its own PostgreSQL database**. No shared tables, no
  cross-database queries, no ORM.
* Internal endpoints under `/internal/*` require `X-Internal-Token` and are
  blocked at nginx. Cross-service calls use short timeouts and **fail closed**
  (a dependency outage returns `503`, never a guessed answer).

**Web address (Docker Compose): http://localhost:8000**

| What | URL |
|---|---|
| SPA (equipment + loans) | http://localhost:8000/ |
| REST API base | http://localhost:8000/api/v1 |
| Interactive API docs (Swagger UI from a CDN) | http://localhost:8000/api/v1/docs |
| OpenAPI spec | http://localhost:8000/api/v1/openapi.yaml |

The public URLs, payloads and status codes are the same as in Checkpoint 3;
only a documented `503 service_unavailable` is new.

## Commands (from a fresh checkout)

Requires Docker with the Compose plugin. `make` is convenient but optional.

```bash
git clone <your-repo-url> equipment-lending && cd equipment-lending

make up      # build + start everything, waits until healthy -> http://localhost:8000
make down    # stop and remove the containers (both databases are kept)
make test    # run the test suite in Docker against an isolated PostgreSQL
```

Without `make`:

```bash
docker compose up --build -d --wait          # start
docker compose down                          # stop
docker compose run --rm --build tests        # tests (uses the "test" profile)
```

Other helpers: `make logs`, `make reset` (**deletes both database volumes**),
`make test-db` + `make test-local` (pytest in `.venv` against `localhost:55432`).

Optional `.env` overrides: `ITEMS_DB_PASSWORD`, `LOANS_DB_PASSWORD`,
`INTERNAL_TOKEN` (defaults are development-only).

## Data persistence

Each service has a named volume: `items-data` and `loans-data`. They survive
`make down`/`make up`, rebuilds and container removal; only
`docker compose down -v` / `make reset` deletes them. The test stack uses a
separate, throw-away `test-db` container and never touches development data.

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
| `GET /api/v1/equipment[?available_from=&available_to=]` | items | List (optionally only free in range) | 200 |
| `POST /api/v1/equipment` | items | Add | 201 + `Location` |
| `GET /api/v1/equipment/{id}` | items | Read | 200 |
| `PATCH /api/v1/equipment/{id}` | items | Update name/description | 200 |
| `DELETE /api/v1/equipment/{id}` | items | Remove (purges cancelled history) | 204 |
| `GET /api/v1/loans[?equipment_id=&status=]` | loans | List | 200 |
| `POST /api/v1/loans` | loans | Create (checks the item exists) | 201 + `Location` |
| `GET /api/v1/loans/{id}` | loans | Read | 200 |
| `PATCH /api/v1/loans/{id}` | loans | Change dates (active loans only) | 200 |
| `POST /api/v1/loans/{id}/cancel` | loans | Cancel (idempotent) | 200 |
| `GET /api/v1/health` | items | Health check (items DB) | 200 |

Errors always look like `{"error": {"code", "message", "details"}}` with status
400 (validation), 404, 405, 409 (conflict), 415, 500 or 503 (dependency
unreachable).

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
* Only active loans can be changed; cancelling twice is harmless.
* Equipment with active loans cannot be removed (409). Cancelled loans are
  removed together with the equipment. The purge is protected by a
  per-equipment advisory lock; a very narrow race remains documented below.
* Equipment name is required (max 100 chars); description max 500.
* Availability is computed from the loans database; if the loans service is
  unreachable the request fails with 503 instead of listing everything as free.

### Known limitation

Deleting an item purges its loans, then deletes the row in the items database.
Those are two databases, so a loan created in the tiny window between the two
steps could survive with a dangling `equipment_id`. Avoiding this completely
would need a saga/outbox or a single database; the window is kept short and
documented deliberately.

## Tests

The suite runs against **real PostgreSQL** over real HTTP: `tests/conftest.py`
starts both Flask apps in threaded Werkzeug servers, each connected to its own
database, and auto-creates the test databases.

* `tests/test_services.py` — rules, real SQL, exclusion constraint, concurrency.
* `tests/test_api.py` — URLs, methods, status codes, JSON, fail-closed paths,
  internal-token protection.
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
| Tests + full Compose build + smoke test | `ci.yml` → **Docker Compose build & smoke test** | `docker-build` |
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

The Docker job runs the tests in the `test` image, starts the whole stack with
Compose, drives the real HTTP API through nginx with `scripts/smoke.py`
(including availability via the loans service), then restarts the stack to
prove both PostgreSQL volumes survived.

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

## Layout

```
gateway/            nginx.conf, Dockerfile, static SPA, docs, openapi.yaml
services/common/    errors, dates, PostgreSQL helpers, HTTP client, web helpers
services/items/     equipment schema, rules, internal client, Flask app, wsgi
services/loans/     loans schema (exclusion constraint), rules, client, Flask app
lending.py          CLI over the public REST API
db/test-init.sql    creates the second database in the test container
tests/              pytest suite (real HTTP + real PostgreSQL)
Dockerfile          stages: base, items, loans, test
docker-compose.yml  gateway, two services, two databases, test profile
.github/workflows/  ci.yml, quality.yml      .gitlab-ci.yml
scripts/            smoke.py (Compose end-to-end), junit_summary.py
Makefile, requirements*.txt, .coveragerc, ruff.toml
```
