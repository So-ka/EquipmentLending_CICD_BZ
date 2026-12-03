#!/usr/bin/env python3
"""Equipment Lending CLI — a thin client over the public REST API.

By default it talks to nginx (``http://localhost:8000/api/v1``). For tests or
local development each service can be addressed directly:

    LENDING_ITEMS_API=http://127.0.0.1:8001/api/v1
    LENDING_LOANS_API=http://127.0.0.1:8002/api/v1
"""
import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_API = "http://localhost:8000/api/v1"


class CliError(Exception):
    pass


def _base(kind):
    fallback = os.environ.get("LENDING_API", DEFAULT_API)
    if kind == "equipment":
        return os.environ.get("LENDING_ITEMS_API", fallback).rstrip("/")
    return os.environ.get("LENDING_LOANS_API", fallback).rstrip("/")


def call(kind, method, path, payload=None):
    base = _base(kind) + path
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(base, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            raw = response.read()
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            body = json.loads(raw)
        except (ValueError, TypeError):
            body = {}
        message = body.get("error", {}).get("message") or f"HTTP {exc.code}"
        raise CliError(message) from None
    except (urllib.error.URLError, OSError) as exc:
        raise CliError(f"The API is unreachable at {base}.") from exc


def build_parser():
    parser = argparse.ArgumentParser(prog="lending.py", description="Equipment Lending System")
    sub = parser.add_subparsers(dest="entity", required=True)

    equipment = sub.add_parser("equipment").add_subparsers(dest="action", required=True)
    equipment.add_parser("list")
    add = equipment.add_parser("add")
    add.add_argument("--name", required=True)
    add.add_argument("--description")
    update = equipment.add_parser("update")
    update.add_argument("id", type=int)
    update.add_argument("--name")
    update.add_argument("--description")
    remove = equipment.add_parser("remove")
    remove.add_argument("id", type=int)
    search = equipment.add_parser("search")
    search.add_argument("--from", dest="from_date", required=True)
    search.add_argument("--to", dest="to_date", required=True)

    loan = sub.add_parser("loan").add_subparsers(dest="action", required=True)
    loan.add_parser("list")
    create = loan.add_parser("create")
    create.add_argument("--equipment", type=int, required=True)
    create.add_argument("--from", dest="from_date", required=True)
    create.add_argument("--to", dest="to_date", required=True)
    change = loan.add_parser("change")
    change.add_argument("id", type=int)
    change.add_argument("--from", dest="from_date")
    change.add_argument("--to", dest="to_date")
    cancel = loan.add_parser("cancel")
    cancel.add_argument("id", type=int)
    return parser


def run(args):
    entity, action = args.entity, args.action
    if entity == "equipment":
        if action in ("list", "search"):
            path = "/equipment"
            if action == "search":
                query = urllib.parse.urlencode(
                    {"available_from": args.from_date, "available_to": args.to_date}
                )
                path += f"?{query}"
            items = call("equipment", "GET", path)["items"]
            if not items:
                empty = (
                    "No equipment available in that date range."
                    if action == "search"
                    else "No equipment registered."
                )
                print(empty)
            for row in items:
                print(f"{row['id']}\t{row['name']}\t{row['description'] or ''}")
        elif action == "add":
            row = call(
                "equipment",
                "POST",
                "/equipment",
                {"name": args.name, "description": args.description},
            )
            print(f"Added equipment {row['id']}: {row['name']}")
        elif action == "update":
            fields = {key: getattr(args, key) for key in ("name", "description") if getattr(args, key) is not None}
            call("equipment", "PATCH", f"/equipment/{args.id}", fields)
            print(f"Updated equipment {args.id}")
        elif action == "remove":
            call("equipment", "DELETE", f"/equipment/{args.id}")
            print(f"Removed equipment {args.id}")
    else:
        if action == "list":
            rows = call("loans", "GET", "/loans")["items"]
            if not rows:
                print("No loans found.")
            for row in rows:
                print(
                    f"{row['id']}\tequipment={row['equipment_id']}\t"
                    f"{row['from_date']} -> {row['to_date']}\t{row['status']}"
                )
        elif action == "create":
            row = call(
                "loans",
                "POST",
                "/loans",
                {
                    "equipment_id": args.equipment,
                    "from_date": args.from_date,
                    "to_date": args.to_date,
                },
            )
            print(f"Created loan {row['id']}")
        elif action == "change":
            fields = {key: getattr(args, key) for key in ("from_date", "to_date") if getattr(args, key) is not None}
            call("loans", "PATCH", f"/loans/{args.id}", fields)
            print(f"Updated loan {args.id}")
        elif action == "cancel":
            call("loans", "POST", f"/loans/{args.id}/cancel")
            print(f"Cancelled loan {args.id}")


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        run(args)
    except CliError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
