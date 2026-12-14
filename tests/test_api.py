"""HTTP-level tests: URLs, methods, status codes, JSON shapes.

The two services run over real HTTP, each connected to its own PostgreSQL
database, exactly as they do in production behind nginx.
"""
API = "/api/v1"


def loan_body(eq_id, f="2026-11-01", t="2026-11-05"):
    return {"equipment_id": eq_id, "from_date": f, "to_date": t}


def assert_error(resp, status, code):
    assert resp.status_code == status
    body = resp.get_json()
    assert body["error"]["code"] == code
    assert body["error"]["message"] and isinstance(body["error"]["details"], dict)


def test_health(client):
    assert client.get(f"{API}/health").get_json() == {"status": "ok"}


# --------------------------------------------------------------- equipment
def test_equipment_crud_flow(client):
    r = client.post(f"{API}/equipment", json={"name": "Projector", "description": "HD"})
    assert r.status_code == 201
    assert r.get_json() == {"id": 1, "name": "Projector", "description": "HD"}
    assert r.headers["Location"].endswith("/api/v1/equipment/1")

    assert client.get(f"{API}/equipment/1").get_json()["name"] == "Projector"
    assert client.get(f"{API}/equipment").get_json() == {"items": [r.get_json()], "count": 1}

    r = client.patch(f"{API}/equipment/1", json={"name": "Beamer"})
    assert r.status_code == 200 and r.get_json()["name"] == "Beamer"

    assert client.delete(f"{API}/equipment/1").status_code == 204
    assert_error(client.get(f"{API}/equipment/1"), 404, "not_found")


def test_equipment_validation_errors(client):
    assert_error(client.post(f"{API}/equipment", json={}), 400, "validation_error")
    assert_error(client.post(f"{API}/equipment", json={"name": 5}), 400, "validation_error")
    assert_error(client.post(f"{API}/equipment", json={"name": "a", "colour": "red"}), 400, "validation_error")
    assert_error(client.post(f"{API}/equipment", json=["x"]), 400, "validation_error")
    assert_error(client.post(f"{API}/equipment", data="{bad", content_type="application/json"), 400, "validation_error")
    assert_error(client.post(f"{API}/equipment", data="name=a"), 415, "unsupported_media_type")
    assert_error(client.patch(f"{API}/equipment/99", json={"name": "x"}), 404, "not_found")


def test_unknown_route_and_method_return_json(client):
    assert_error(client.get(f"{API}/nope"), 404, "not_found")
    assert_error(client.get(f"{API}/equipment/abc"), 404, "not_found")
    r = client.put(f"{API}/equipment/1", json={})
    assert_error(r, 405, "method_not_allowed")
    assert "GET" in r.headers["Allow"]


def test_equipment_availability_query(client, projector):
    client.post(f"{API}/equipment", json={"name": "Camera"})
    assert client.post(f"{API}/loans", json=loan_body(projector["id"])).status_code == 201
    r = client.get(f"{API}/equipment?available_from=2026-11-03&available_to=2026-11-04")
    assert [e["name"] for e in r.get_json()["items"]] == ["Camera"]
    assert_error(client.get(f"{API}/equipment?available_from=2026-11-03"), 400, "validation_error")
    assert_error(client.get(f"{API}/equipment?available_from=x&available_to=y"), 400, "validation_error")


def test_delete_equipment_with_active_loan_is_409(client, projector):
    loan = client.post(f"{API}/loans", json=loan_body(projector["id"])).get_json()
    r = client.delete(f"{API}/equipment/{projector['id']}")
    assert_error(r, 409, "conflict")
    assert r.get_json()["error"]["details"]["active_loan_ids"] == [loan["id"]]


def test_delete_equipment_purges_cancelled_history(client, projector):
    loan = client.post(f"{API}/loans", json=loan_body(projector["id"])).get_json()
    client.post(f"{API}/loans/{loan['id']}/cancel")
    assert client.get(f"{API}/loans").get_json()["count"] == 1
    assert client.delete(f"{API}/equipment/{projector['id']}").status_code == 204
    assert client.get(f"{API}/loans").get_json() == {"items": [], "count": 0}


# ------------------------------------------------------------------- loans
def test_loan_lifecycle(client, projector):
    r = client.post(f"{API}/loans", json=loan_body(projector["id"]))
    assert r.status_code == 201
    loan = r.get_json()
    assert loan["status"] == "active" and r.headers["Location"].endswith(f"/loans/{loan['id']}")

    assert client.get(f"{API}/loans/{loan['id']}").get_json() == loan
    r = client.patch(f"{API}/loans/{loan['id']}", json={"to_date": "2026-11-07"})
    assert r.status_code == 200 and r.get_json()["to_date"] == "2026-11-07"

    r = client.post(f"{API}/loans/{loan['id']}/cancel")
    assert r.status_code == 200 and r.get_json()["status"] == "cancelled"
    assert client.post(f"{API}/loans/{loan['id']}/cancel").status_code == 200
    assert_error(client.patch(f"{API}/loans/{loan['id']}", json={"to_date": "2026-11-09"}), 409, "conflict")

    assert client.get(f"{API}/loans?status=cancelled").get_json()["count"] == 1
    assert client.get(f"{API}/loans?status=active").get_json()["count"] == 0
    assert client.get(f"{API}/loans?equipment_id={projector['id']}").get_json()["count"] == 1


def test_overlap_is_409_with_details(client, projector):
    first = client.post(f"{API}/loans", json=loan_body(projector["id"])).get_json()
    r = client.post(f"{API}/loans", json=loan_body(projector["id"], "2026-11-03", "2026-11-10"))
    assert_error(r, 409, "conflict")
    assert r.get_json()["error"]["details"]["conflicting_loan_id"] == first["id"]


def test_loan_validation_errors(client, projector):
    eq = projector["id"]
    assert_error(client.post(f"{API}/loans", json=loan_body(eq, "2026-11-09", "2026-11-01")), 400, "validation_error")
    assert_error(client.post(f"{API}/loans", json=loan_body(eq, "tomorrow", "2026-11-01")), 400, "validation_error")
    assert_error(client.post(f"{API}/loans", json={"equipment_id": eq}), 400, "validation_error")
    assert_error(client.post(f"{API}/loans", json=loan_body("1")), 400, "validation_error")
    assert_error(client.post(f"{API}/loans", json=loan_body(999)), 404, "not_found")
    assert_error(client.get(f"{API}/loans?status=weird"), 400, "validation_error")
    assert_error(client.get(f"{API}/loans?equipment_id=abc"), 400, "validation_error")
    assert_error(client.get(f"{API}/loans/999"), 404, "not_found")
    assert_error(client.post(f"{API}/loans/999/cancel"), 404, "not_found")
    assert_error(client.patch(f"{API}/loans/999", json={"to_date": "2026-11-09"}), 404, "not_found")


# ------------------------------------------------------- persistence + misc
def test_data_persists_in_postgres(client, items_conn, loans_conn):
    item = client.post(f"{API}/equipment", json={"name": "Drone"}).get_json()
    client.post(f"{API}/loans", json=loan_body(item["id"]))
    assert items_conn.execute("SELECT name FROM equipment WHERE id = %s", (item["id"],)).fetchone()["name"] == "Drone"
    assert loans_conn.execute("SELECT count(*) AS n FROM loan").fetchone()["n"] == 1


def test_unexpected_error_returns_json_500(client, monkeypatch):
    from services.items import service as items_service

    monkeypatch.setattr(items_service, "list_equipment", lambda *a, **k: 1 / 0)
    assert_error(client.get(f"{API}/equipment"), 500, "internal_error")


def test_other_http_errors_use_envelope(client):
    r = client.post(f"{API}/equipment", data=b"x" * 10, content_type="application/json")
    assert_error(r, 400, "validation_error")
    r = client.get(f"{API}/equipment", headers={"Content-Type": "text/plain"})
    assert r.status_code == 200


# ------------------------------------------------------ cross-service paths
def test_availability_fails_closed_before_projection_is_ready(client, projector):
    r = client.get(f"{API}/equipment?available_from=2026-11-01&available_to=2026-11-02")
    assert_error(r, 503, "service_unavailable")


def test_availability_validates_dates_before_checking_projection(client):
    r = client.get(f"{API}/equipment?available_from=x&available_to=y")
    assert_error(r, 400, "validation_error")


def test_availability_uses_projection_when_loans_is_down(stack, projector, monkeypatch):
    assert stack.client.post(f"{API}/loans", json=loan_body(projector["id"])).status_code == 201
    monkeypatch.setitem(stack.items_app.config, "LOANS_URL", "http://127.0.0.1:9")
    r = stack.client.get(f"{API}/equipment?available_from=2026-11-03&available_to=2026-11-04")
    assert r.status_code == 200 and r.get_json()["items"] == []


def test_delete_equipment_fails_closed_when_loans_is_down(stack, projector, monkeypatch):
    monkeypatch.setitem(stack.items_app.config, "LOANS_URL", "http://127.0.0.1:9")
    r = stack.client.delete(f"{API}/equipment/{projector['id']}")
    assert_error(r, 503, "service_unavailable")


def test_loan_creation_fails_closed_when_items_is_down(stack, monkeypatch):
    monkeypatch.setitem(stack.loans_app.config, "ITEMS_URL", "http://127.0.0.1:9")
    r = stack.client.post(f"{API}/loans", json=loan_body(1))
    assert_error(r, 503, "service_unavailable")


def test_loan_creation_checks_equipment_in_items(client):
    assert_error(client.post(f"{API}/loans", json=loan_body(12345)), 404, "not_found")


def test_internal_endpoints_are_token_protected(client):
    item = client.post(f"{API}/equipment", json={"name": "Secret"}).get_json()
    assert client.get(f"/internal/equipment/{item['id']}").status_code == 404
    with_token = client.get(
        f"/internal/equipment/{item['id']}", headers={"X-Internal-Token": "test-internal-token"}
    )
    assert with_token.status_code == 200 and with_token.get_json()["name"] == "Secret"
    assert client.get("/internal/health/projection").status_code == 404
    health = client.get(
        "/internal/health/projection", headers={"X-Internal-Token": "test-internal-token"}
    )
    assert health.status_code == 200 and health.get_json()["busy_periods"] == 0


def test_internal_active_periods_is_token_protected(client, projector):
    loan = client.post(f"{API}/loans", json=loan_body(projector["id"])).get_json()
    assert client.get("/internal/loans/active-periods").status_code == 404
    r = client.get(
        "/internal/loans/active-periods", headers={"X-Internal-Token": "test-internal-token"}
    )
    assert r.status_code == 200
    assert r.get_json()["items"] == [
        {
            "loan_id": loan["id"],
            "equipment_id": projector["id"],
            "from_date": "2026-11-01",
            "to_date": "2026-11-05",
        }
    ]
