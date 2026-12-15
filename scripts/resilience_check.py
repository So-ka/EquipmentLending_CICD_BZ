"""Fault-injection check against a running Compose stack.

Each scenario stops exactly one service, verifies what still works and what
fails closed, starts the service again and checks that the system recovers.
Run from the repository root with the stack up:

    python scripts/resilience_check.py

The script needs the Docker CLI. It always tries to restart every service and
remove its own temporary equipment rows, even when a check fails.
"""
import argparse
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

BASE = "http://localhost:8000"
API = "/api/v1"
ROOT = Path(__file__).resolve().parents[1]
RUN_ID = uuid.uuid4().hex[:6]
FAILURES = []


def compose(*args, check=True):
    return subprocess.run(
        ["docker", "compose", *args],
        cwd=ROOT,
        check=check,
        capture_output=True,
        text=True,
        timeout=180,
    )


def call(method, path, payload=None, timeout=10):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, _decode(response.read())
    except urllib.error.HTTPError as exc:
        return exc.code, _decode(exc.read())
    except (urllib.error.URLError, TimeoutError, OSError):
        return 0, None


def _decode(raw):
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        return None


def check(label, condition, detail=""):
    status = "PASS" if condition else "FAIL"
    print(f"{status} {label}" + (f" ({detail})" if detail and not condition else ""), flush=True)
    if not condition:
        FAILURES.append(label)


def container_status(service):
    container = compose("ps", "-a", "-q", service).stdout.strip()
    if not container:
        return "missing"
    result = subprocess.run(
        ["docker", "inspect", "--format", "{{.State.Status}}", container],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    return result.stdout.strip() or "unknown"


def container_health(service):
    container = compose("ps", "-a", "-q", service).stdout.strip()
    if not container:
        return "missing"
    result = subprocess.run(
        [
            "docker",
            "inspect",
            "--format",
            "{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}",
            container,
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    return result.stdout.strip() or "unknown"


def wait_status(service, wanted, timeout=60):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if container_status(service) in wanted:
            return True
        time.sleep(1)
    return False


def wait_health_state(service, wanted="healthy", timeout=60):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if container_health(service) == wanted:
            return True
        time.sleep(1)
    return False


def stop_service(service):
    print(f"\n--- stop {service} ---", flush=True)
    compose("stop", service)
    check(f"{service} stopped", wait_status(service, {"exited", "created", "missing"}, 30))


def start_service(service, wait_for="healthy"):
    compose("start", service)
    if wait_for == "healthy":
        okay = wait_health_state(service, "healthy", 60)
    else:
        okay = wait_status(service, {"running"}, 60)
    check(f"{service} restarted", okay)


def wait_health(timeout=60):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if call("GET", f"{API}/health")[0] == 200:
            return True
        time.sleep(1)
    return False


def wait_available(equipment_id, wanted, timeout=60, start="2032-03-02", end="2032-03-03"):
    deadline = time.time() + timeout
    while time.time() < deadline:
        status, body = call(
            "GET", f"{API}/equipment?available_from={start}&available_to={end}"
        )
        if status == 200:
            current = equipment_id in {item["id"] for item in body["items"]}
            if current is wanted:
                return True
        time.sleep(1)
    return False


def create_equipment(label):
    status, body = call("POST", f"{API}/equipment", {"name": f"resilience-{RUN_ID}-{label}"})
    if status != 201:
        raise RuntimeError(f"cannot create equipment: {status} {body}")
    return body["id"]


def create_loan(equipment_id, start="2032-02-01", end="2032-02-05"):
    return call(
        "POST",
        f"{API}/loans",
        {"equipment_id": equipment_id, "from_date": start, "to_date": end},
    )


def cleanup_equipment(name):
    status, body = call("GET", f"{API}/equipment")
    if status != 200:
        return
    for item in body["items"]:
        if item["name"] != name:
            continue
        status, loans = call("GET", f"{API}/loans?equipment_id={item['id']}")
        if status == 200:
            for loan in loans["items"]:
                if loan["status"] == "active":
                    call("POST", f"{API}/loans/{loan['id']}/cancel")
        call("DELETE", f"{API}/equipment/{item['id']}")


def scenario_items():
    """Items down: loan reads still work, loan creation fails closed."""
    name = f"resilience-{RUN_ID}-items"
    equipment_id = create_equipment("items")
    stop_service("items")
    check("health fails when items is down", call("GET", f"{API}/health")[0] != 200)
    check("loans still readable when items is down", call("GET", f"{API}/loans")[0] == 200)
    status, _ = create_loan(equipment_id)
    check("loan creation fails closed without items", status == 503, f"got {status}")

    start_service("items")
    check("items health recovers", wait_health())
    check("equipment readable after items restart", call("GET", f"{API}/equipment")[0] == 200)
    status, loan = create_loan(equipment_id, "2032-02-06", "2032-02-10")
    check("loan creation works after items restart", status == 201, f"got {status}")
    if status == 201:
        call("POST", f"{API}/loans/{loan['id']}/cancel")
    cleanup_equipment(name)


def scenario_loans():
    """Loans down: catalogue and availability still work, deletes fail closed."""
    equipment_id = create_equipment("loans")
    stop_service("loans")
    check("health still works when loans is down", call("GET", f"{API}/health")[0] == 200)
    check("equipment readable when loans is down", call("GET", f"{API}/equipment")[0] == 200)
    check("availability readable when loans is down", wait_available(equipment_id, True, 10))
    check("loans endpoint fails when loans is down", call("GET", f"{API}/loans")[0] in (502, 503, 504))
    status, _ = call("DELETE", f"{API}/equipment/{equipment_id}")
    check("equipment delete fails closed without loans", status == 503, f"got {status}")

    start_service("loans")
    deadline = time.time() + 60
    while time.time() < deadline and call("GET", f"{API}/loans")[0] != 200:
        time.sleep(1)
    check("loans endpoint recovers", call("GET", f"{API}/loans")[0] == 200)
    status, _ = call("DELETE", f"{API}/equipment/{equipment_id}")
    check("equipment delete works after loans restart", status == 204, f"got {status}")


def scenario_rabbitmq():
    """Broker down: writes still commit, availability stays stale, then catches up."""
    name = f"resilience-{RUN_ID}-rabbitmq"
    stop_service("rabbitmq")
    equipment_id = create_equipment("rabbitmq")
    status, loan = create_loan(equipment_id)
    check("loan write works without RabbitMQ", status == 201, f"got {status}")
    time.sleep(2)
    check(
        "availability is stale without RabbitMQ",
        wait_available(equipment_id, True, 5, "2032-02-02", "2032-02-03"),
    )

    start_service("rabbitmq")
    check(
        "availability catches up after RabbitMQ restart",
        wait_available(equipment_id, False, 60, "2032-02-02", "2032-02-03"),
    )
    if status == 201:
        call("POST", f"{API}/loans/{loan['id']}/cancel")
    cleanup_equipment(name)


def scenario_consumer():
    """Consumer down: API writes work, projection stays stale, then resumes."""
    name = f"resilience-{RUN_ID}-consumer"
    equipment_id = create_equipment("consumer")
    stop_service("items-consumer")
    status, loan = create_loan(equipment_id, "2032-02-11", "2032-02-15")
    check("loan write works without the consumer", status == 201, f"got {status}")
    check(
        "availability is stale without the consumer",
        wait_available(equipment_id, True, 5, "2032-02-12", "2032-02-13"),
    )

    start_service("items-consumer", wait_for="running")
    check(
        "availability catches up after consumer restart",
        wait_available(equipment_id, False, 60, "2032-02-12", "2032-02-13"),
    )
    if status == 201:
        call("POST", f"{API}/loans/{loan['id']}/cancel")
    cleanup_equipment(name)


def scenario_publisher():
    """Publisher down: outbox accumulates, writes work, then the backlog drains."""
    name = f"resilience-{RUN_ID}-publisher"
    equipment_id = create_equipment("publisher")
    stop_service("loans-publisher")
    status, loan = create_loan(equipment_id, "2032-02-16", "2032-02-20")
    check("loan write works without the publisher", status == 201, f"got {status}")
    check(
        "availability is stale without the publisher",
        wait_available(equipment_id, True, 5, "2032-02-17", "2032-02-18"),
    )

    start_service("loans-publisher", wait_for="running")
    check(
        "availability catches up after publisher restart",
        wait_available(equipment_id, False, 60, "2032-02-17", "2032-02-18"),
    )
    if status == 201:
        call("POST", f"{API}/loans/{loan['id']}/cancel")
    cleanup_equipment(name)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--only",
        nargs="+",
        choices=["items", "loans", "rabbitmq", "consumer", "publisher"],
        help="run only the selected scenarios (default: all)",
    )
    args = parser.parse_args(argv)
    scenarios = {
        "items": scenario_items,
        "loans": scenario_loans,
        "rabbitmq": scenario_rabbitmq,
        "consumer": scenario_consumer,
        "publisher": scenario_publisher,
    }
    selected = args.only or list(scenarios)

    print(f"resilience run {RUN_ID}", flush=True)
    if call("GET", f"{API}/health")[0] != 200:
        print("FAIL stack is not healthy; start it first", flush=True)
        return 1
    try:
        for name in selected:
            scenarios[name]()
    finally:
        # Always leave every service running and remove our own fixtures.
        for service in ("items", "loans", "rabbitmq", "items-consumer", "loans-publisher"):
            compose("start", service, check=False)
        wait_health(60)
        for label in ("items", "loans", "rabbitmq", "consumer", "publisher"):
            cleanup_equipment(f"resilience-{RUN_ID}-{label}")
    if FAILURES:
        print(f"\n{len(FAILURES)} check(s) failed: {FAILURES}", flush=True)
        return 1
    print("\nresilience checks OK", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
