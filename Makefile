.PHONY: up down test test-db test-local logs trace reset build-items build-loans

# Start the whole stack in the background -> http://localhost:8000
# RabbitMQ management UI -> http://localhost:15672
up:
	docker compose up --build -d --wait

# Stop it. All volumes are kept. The "test" profile is included so a test-db
# started by `make test` is stopped as well.
down:
	docker compose --profile test down

# Build one service independently (each service has its own Dockerfile).
build-items:
	docker compose build items
build-loans:
	docker compose build loans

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
	docker compose logs -f gateway items loans items-consumer loans-publisher rabbitmq jaeger

# Create a loan, follow its trace across all services and print the Jaeger URL.
# Requires a running stack (`make up`) and a local Python 3.12+.
trace:
	python3 scripts/trace_check.py

# DANGER: stops the app AND deletes all database and RabbitMQ volumes (plus test-db).
reset:
	docker compose --profile test down -v
