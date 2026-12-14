"""Verify that one request produces a multi-service trace in Jaeger.

The script creates a temporary equipment item and an active loan through the
public gateway, reads the ``X-Trace-Id`` response header, and waits for Jaeger
to expose the full trace. A successful run proves that the trace continued
across at least the loans and items services, and normally across the outbox
publisher and the items consumer as well.

Usage (stack running):

    python scripts/trace_check.py
    python scripts/trace_check.py --base http://localhost:8000 --jaeger http://localhost:16686
"""
import argparse
import json
import sys
import time
import urllib.error
import urllib.request

API = "/api/v1"
EXPECTED = {
    "equipment-lending-loans",
    "equipment-lending-items",
    "equipment-lending-loans-publisher",
    "equipment-lending-items-consumer",
}


def call(base, method, path, payload=None):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(base + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, dict(response.headers), _decode(response.read())
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), _decode(exc.read())


def _decode(raw):
    return json.loads(raw) if raw else None


def fetch_trace(jaeger, trace_id):
    url = f"{jaeger}/api/traces/{trace_id}"
    try:
        with urllib.request.urlopen(url, timeout=10) as response:
            traces = json.loads(response.read()).get("data") or []
    except (urllib.error.URLError, ValueError):
        return None
    return traces[0] if traces else None


def services_of(trace):
    return {process["serviceName"] for process in trace["processes"].values()}


def wait_for_trace(jaeger, trace_id, expected, timeout=30):
    deadline = time.time() + timeout
    last_services = set()
    while time.time() < deadline:
        trace = fetch_trace(jaeger, trace_id)
        if trace is not None:
            last_services = services_of(trace)
            if expected <= last_services:
                return trace, last_services
        time.sleep(1)
    return None, last_services


def print_tree(trace):
    processes = trace["processes"]
    spans = sorted(trace["spans"], key=lambda span: span["startTime"])
    for span in spans:
        parent = span.get("references") or []
        suffix = f" <- {parent[0]['spanID']}" if parent else ""
        print(
            f"  {processes[span['processID']]['serviceName']:<34} "
            f"{span['operationName']}{suffix}"
        )


def cleanup(base, equipment_id, loan_id):
    try:
        if loan_id is not None:
            call(base, "POST", f"{API}/loans/{loan_id}/cancel")
        if equipment_id is not None:
            call(base, "DELETE", f"{API}/equipment/{equipment_id}")
    except OSError as exc:  # keep the original result when the stack is down
        print(f"warning: cleanup failed: {exc}", file=sys.stderr)


def reset_fixture(base, name):
    """Remove leftovers from an earlier interrupted run with the same name."""
    _, _, body = call(base, "GET", f"{API}/equipment")
    for item in body["items"]:
        if item["name"] != name:
            continue
        _, _, loans = call(base, "GET", f"{API}/loans?equipment_id={item['id']}")
        for loan in loans["items"]:
            if loan["status"] == "active":
                call(base, "POST", f"{API}/loans/{loan['id']}/cancel")
        call(base, "DELETE", f"{API}/equipment/{item['id']}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="http://localhost:8000")
    parser.add_argument("--jaeger", default="http://localhost:16686")
    parser.add_argument("--name", default="Jaeger trace camera")
    args = parser.parse_args(argv)
    args.base = args.base.rstrip("/")
    args.jaeger = args.jaeger.rstrip("/")

    equipment_id = None
    loan_id = None
    try:
        reset_fixture(args.base, args.name)
        status, _, equipment = call(args.base, "POST", f"{API}/equipment", {"name": args.name})
        if status != 201:
            print(f"FAIL create equipment: {status} {equipment}")
            return 1
        equipment_id = equipment["id"]

        status, headers, loan = call(
            args.base,
            "POST",
            f"{API}/loans",
            {
                "equipment_id": equipment_id,
                "from_date": "2031-06-01",
                "to_date": "2031-06-05",
            },
        )
        if status != 201:
            print(f"FAIL create loan: {status} {loan}")
            return 1
        loan_id = loan["id"]

        trace_id = headers.get("X-Trace-Id")
        if not trace_id:
            print("FAIL the loans response has no X-Trace-Id header")
            return 1
        print(f"trace {trace_id}")

        result = wait_for_trace(args.jaeger, trace_id, EXPECTED)
        trace, seen = result
        if trace is None:
            print(f"FAIL trace did not reach all services: saw {sorted(seen)}, wanted {sorted(EXPECTED)}")
            return 1
        print("services", ", ".join(sorted(services_of(trace))))
        print_tree(trace)
        print(f"Jaeger UI: {args.jaeger}/trace/{trace_id}")
        return 0
    finally:
        cleanup(args.base, equipment_id, loan_id)


if __name__ == "__main__":
    sys.exit(main())
