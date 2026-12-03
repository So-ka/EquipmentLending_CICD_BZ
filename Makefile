.PHONY: up down test test-db test-local logs reset

# Start the whole stack in the background -> http://localhost:8000
up:
	docker compose up --build -d --wait

# Stop it. Both PostgreSQL volumes are kept. The "test" profile is included so
# a test-db started by `make test` is stopped as well.
down:
	docker compose --profile test down

# Run the full test suite inside Docker (starts an isolated test database).
test:
	docker compose run --rm --build tests

# Start only the isolated test database (for `make test-local` / pytest in .venv).
test-db:
	docker compose up -d --wait test-db

# Run the tests with a local Python 3.12+ (creates .venv) against test-db.
test-local: test-db
	python3 -m venv .venv && .venv/bin/pip install -q -r requirements-dev.txt && .venv/bin/python -m pytest

logs:
	docker compose logs -f gateway items loans

# DANGER: stops the app AND deletes both database volumes (plus test-db).
reset:
	docker compose --profile test down -v
