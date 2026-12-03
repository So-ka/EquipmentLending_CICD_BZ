"""The OpenAPI contract is served statically by nginx and must stay accurate."""
import re
from pathlib import Path

import yaml
from openapi_spec_validator import validate

ROOT = Path(__file__).resolve().parent.parent
SPEC = ROOT / "gateway" / "html" / "openapi.yaml"
SERVICES = [ROOT / "services" / "items" / "app.py", ROOT / "services" / "loans" / "app.py"]

ROUTE_RE = re.compile(r'@api\.(get|post|put|patch|delete)\("(/api/v1/[^"]*)"\)')
PARAM_NAMES = {"equipment_id": "equipmentId", "loan_id": "loanId"}


def documented_routes():
    routes = set()
    for source in SERVICES:
        for method, path in ROUTE_RE.findall(source.read_text(encoding="utf-8")):
            path = path[len("/api/v1") :]
            path = re.sub(
                r"<int:(\w+)>",
                lambda match: "{" + PARAM_NAMES[match.group(1)] + "}",
                path,
            )
            routes.add((path, method.upper()))
    return routes


def spec_routes(spec):
    return {
        (path, method.upper())
        for path, item in spec["paths"].items()
        for method in item
        if method in ("get", "post", "put", "patch", "delete")
    }


def test_spec_is_valid():
    validate(yaml.safe_load(SPEC.read_text(encoding="utf-8")))


def test_every_public_route_is_documented():
    spec = yaml.safe_load(SPEC.read_text(encoding="utf-8"))
    assert documented_routes() == spec_routes(spec)


def test_docs_page_points_at_the_spec():
    docs = (ROOT / "gateway" / "html" / "docs.html").read_text(encoding="utf-8")
    assert "/api/v1/openapi.yaml" in docs


def test_nginx_route_map_matches_the_public_surface():
    conf = (ROOT / "gateway" / "nginx.conf").read_text(encoding="utf-8")
    for path in ("/api/v1/equipment", "/api/v1/loans", "/api/v1/health"):
        assert f"location {path}" in conf or f"location = {path}" in conf
    assert "location /internal/" in conf
    assert "proxy_pass http://items;" in conf
    assert "proxy_pass http://loans;" in conf
