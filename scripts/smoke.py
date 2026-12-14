#!/usr/bin/env python3
"""End-to-end smoke test against a *running* stack (stdlib only).

    python scripts/smoke.py http://localhost:8000 write   # create data, check rules
    python scripts/smoke.py http://localhost:8000 read    # check the data survived a restart
Exit code 0 = pass. The URL is the nginx gateway, so this exercises routing,
both services, both databases and the RabbitMQ projection hop.
"""
import json
import sys
import time
import urllib.error
import urllib.request


def call(base, method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


def check(label, got, want):
    ok = got == want
    print(("PASS" if ok else "FAIL"), label, "" if ok else f"(got {got!r}, wanted {want!r})")
    if not ok:
        sys.exit(1)


def wait_for(label, fn, want, seconds=30):
    """Wait for an eventually consistent read (the RabbitMQ projection)."""
    deadline, last = time.time() + seconds, None
    while time.time() < deadline:
        try:
            last = fn()
        except Exception:
            last = None
        if last == want:
            print("PASS", label)
            return
        time.sleep(0.5)
    print("FAIL", label, f"(got {last!r}, wanted {want!r})")
    sys.exit(1)


def availability_ids(base, api, start, end):
    _, body = call(base, "GET", f"{api}/equipment?available_from={start}&available_to={end}")
    return {item["id"] for item in body["items"]}


def has_equipment(base, api, start, end, equipment_id):
    return equipment_id in availability_ids(base, api, start, end)


def reset_smoke_equipment(base, api, name="CI projector"):
    """Remove leftovers from an earlier smoke run (this fixture only)."""
    _, body = call(base, "GET", f"{api}/equipment")
    for item in body["items"]:
        if item["name"] != name:
            continue
        _, loans = call(base, "GET", f"{api}/loans?equipment_id={item['id']}")
        for loan in loans["items"]:
            if loan["status"] == "active":
                call(base, "POST", f"{api}/loans/{loan['id']}/cancel")
        call(base, "DELETE", f"{api}/equipment/{item['id']}")


def wait_ready(base, seconds=60):
    for _ in range(seconds):
        try:
            if call(base, "GET", "/api/v1/health")[0] == 200:
                return
        except OSError:
            pass
        time.sleep(1)
    print("FAIL server never became healthy")
    sys.exit(1)


def main():
    base, mode = sys.argv[1].rstrip("/"), sys.argv[2]
    wait_ready(base)
    api = "/api/v1"
    if mode == "write":
        reset_smoke_equipment(base, api)
        s, eq = call(base, "POST", f"{api}/equipment", {"name": "CI projector"})
        check("create equipment -> 201", s, 201)
        eq_id = eq["id"]
        s, loan = call(base, "POST", f"{api}/loans",
                       {"equipment_id": eq_id, "from_date": "2030-01-01", "to_date": "2030-01-05"})
        check("create loan -> 201", s, 201)
        s, body = call(base, "POST", f"{api}/loans",
                       {"equipment_id": eq_id, "from_date": "2030-01-05", "to_date": "2030-01-09"})
        check("overlapping loan -> 409", (s, body["error"]["code"]), (409, "conflict"))

        # The busy item must disappear only after the loan event crossed RabbitMQ.
        wait_for(
            "busy equipment not offered",
            lambda: has_equipment(base, api, "2030-01-02", "2030-01-03", eq_id),
            False,
        )

        s, _ = call(base, "POST", f"{api}/loans/{loan['id']}/cancel")
        check("cancel loan -> 200", s, 200)
        wait_for(
            "equipment free after cancel",
            lambda: has_equipment(base, api, "2030-01-02", "2030-01-03", eq_id),
            True,
        )

        # A second, still-active loan is used by read mode after the restart.
        s, active = call(base, "POST", f"{api}/loans",
                         {"equipment_id": eq_id, "from_date": "2030-02-01", "to_date": "2030-02-05"})
        check("create second loan -> 201", s, 201)
        wait_for(
            "active projection updated",
            lambda: has_equipment(base, api, "2030-02-02", "2030-02-03", eq_id),
            False,
        )

        s, body = call(base, "GET", f"{api}/loans?equipment_id={eq_id}")
        check("both smoke loans kept", sorted(x["status"] for x in body["items"]), ["active", "cancelled"])
        s = urllib.request.urlopen(base + "/", timeout=5).status
        check("static SPA / -> 200", s, 200)
        s = urllib.request.urlopen(base + "/api/v1/docs", timeout=5).status
        check("API docs -> 200", s, 200)
    elif mode == "read":
        s, body = call(base, "GET", f"{api}/equipment")
        matches = [e for e in body["items"] if e["name"] == "CI projector"]
        check("equipment survived restart", len(matches), 1)
        eq_id = matches[0]["id"]
        s, body = call(base, "GET", f"{api}/loans?equipment_id={eq_id}")
        check("loans survived restart", sorted(x["status"] for x in body["items"]), ["active", "cancelled"])
        wait_for(
            "cancelled loan is free after restart",
            lambda: has_equipment(base, api, "2030-01-02", "2030-01-03", eq_id),
            True,
        )
        wait_for(
            "active projection survived restart",
            lambda: has_equipment(base, api, "2030-02-02", "2030-02-03", eq_id),
            False,
        )
    else:
        sys.exit("mode must be 'write' or 'read'")
    print("smoke test OK")


if __name__ == "__main__":
    main()
