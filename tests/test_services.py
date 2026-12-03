"""Unit tests for the business rules, against real PostgreSQL."""
import concurrent.futures
import threading

import pytest

from services.common.dates import parse_date, ranges_overlap
from services.common.errors import ConflictError, NotFoundError, ValidationError
from services.items import service as items
from services.loans import service as loans


@pytest.fixture
def eq(items_conn):
    return items.create_equipment(items_conn, "Camera", "DSLR")["id"]


def make_loan(loans_conn, equipment_id, start="2026-11-01", end="2026-11-05"):
    return loans.create_loan(loans_conn, equipment_id, start, end)


# ----------------------------------------------------------- date handling
@pytest.mark.parametrize(
    "bad", ["2026-13-01", "2026-02-30", "01/11/2026", "20261101", "2026-1-1", "", None, 20261101]
)
def test_parse_date_rejects_bad_values(bad):
    with pytest.raises(ValidationError):
        parse_date(bad)


def test_parse_date_accepts_iso():
    assert parse_date("2026-11-01").isoformat() == "2026-11-01"


@pytest.mark.parametrize(
    "a,b,expected",
    [
        (("2026-11-01", "2026-11-05"), ("2026-11-03", "2026-11-10"), True),
        (("2026-11-01", "2026-11-05"), ("2026-11-05", "2026-11-09"), True),
        (("2026-11-01", "2026-11-05"), ("2026-11-06", "2026-11-09"), False),
        (("2026-11-01", "2026-11-30"), ("2026-11-10", "2026-11-12"), True),
        (("2026-11-10", "2026-11-12"), ("2026-11-01", "2026-11-30"), True),
        (("2026-11-01", "2026-11-01"), ("2026-11-01", "2026-11-01"), True),
    ],
)
def test_ranges_overlap(a, b, expected):
    assert ranges_overlap(parse_date(a[0]), parse_date(a[1]), parse_date(b[0]), parse_date(b[1])) is expected


# --------------------------------------------------------------- equipment
def test_equipment_name_required_and_trimmed(items_conn):
    with pytest.raises(ValidationError):
        items.create_equipment(items_conn, "   ")
    with pytest.raises(ValidationError):
        items.create_equipment(items_conn, None)
    assert items.create_equipment(items_conn, "  Laptop  ", "   ")["name"] == "Laptop"
    assert items.get_equipment(items_conn, 1)["description"] is None


def test_equipment_length_limits(items_conn):
    with pytest.raises(ValidationError):
        items.create_equipment(items_conn, "x" * 101)
    with pytest.raises(ValidationError):
        items.create_equipment(items_conn, "ok", "x" * 501)


def test_update_equipment_partial_and_validation(items_conn, eq):
    items.update_equipment(items_conn, eq, {"description": None})
    got = items.get_equipment(items_conn, eq)
    assert got["name"] == "Camera" and got["description"] is None
    with pytest.raises(ValidationError):
        items.update_equipment(items_conn, eq, {})
    with pytest.raises(ValidationError):
        items.update_equipment(items_conn, eq, {"name": ""})
    with pytest.raises(ValidationError):
        items.update_equipment(items_conn, eq, {"colour": "red"})
    with pytest.raises(NotFoundError):
        items.update_equipment(items_conn, 999, {"name": "x"})


# ------------------------------------------------------------------- loans
def test_create_loan_happy_path(loans_conn, eq):
    loan = make_loan(loans_conn, eq)
    assert loan == {
        "id": 1,
        "equipment_id": eq,
        "from_date": "2026-11-01",
        "to_date": "2026-11-05",
        "status": "active",
    }


def test_create_loan_unknown_equipment(loans_conn):
    with pytest.raises(NotFoundError):
        loans.create_loan(
            loans_conn,
            42,
            "2026-11-01",
            "2026-11-05",
            ensure_equipment=lambda _id: (_ for _ in ()).throw(
                NotFoundError("Equipment 42 does not exist.", {"equipment_id": 42})
            ),
        )


def test_create_loan_from_after_to(loans_conn, eq):
    with pytest.raises(ValidationError):
        make_loan(loans_conn, eq, "2026-11-05", "2026-11-01")


def test_one_day_loan_allowed(loans_conn, eq):
    assert make_loan(loans_conn, eq, "2026-11-01", "2026-11-01")["status"] == "active"


@pytest.mark.parametrize("bad_id", ["1", 1.5, None, True])
def test_create_loan_requires_integer_equipment_id(loans_conn, bad_id):
    with pytest.raises(ValidationError):
        make_loan(loans_conn, bad_id)


def test_overlapping_active_loan_rejected(loans_conn, eq):
    make_loan(loans_conn, eq)
    with pytest.raises(ConflictError) as err:
        make_loan(loans_conn, eq, "2026-11-05", "2026-11-09")
    assert err.value.details["conflicting_loan_id"] == 1
    assert len(loans.list_loans(loans_conn)) == 1


def test_overlap_only_applies_to_same_equipment(loans_conn, items_conn, eq):
    other = items.create_equipment(items_conn, "Laptop")["id"]
    make_loan(loans_conn, eq)
    assert make_loan(loans_conn, other)


def test_cancelled_loan_frees_the_dates(loans_conn, eq):
    loan = make_loan(loans_conn, eq)
    loans.cancel_loan(loans_conn, loan["id"])
    assert make_loan(loans_conn, eq, "2026-11-02", "2026-11-04")["status"] == "active"


def test_cancel_is_idempotent(loans_conn, eq):
    loan = make_loan(loans_conn, eq)
    assert loans.cancel_loan(loans_conn, loan["id"])["status"] == "cancelled"
    assert loans.cancel_loan(loans_conn, loan["id"])["status"] == "cancelled"
    with pytest.raises(NotFoundError):
        loans.cancel_loan(loans_conn, 999)


def test_change_loan_keeps_missing_fields(loans_conn, eq):
    loan = make_loan(loans_conn, eq)
    out = loans.change_loan(loans_conn, loan["id"], {"to_date": "2026-11-07"})
    assert (out["from_date"], out["to_date"]) == ("2026-11-01", "2026-11-07")


def test_change_loan_can_overlap_itself_but_not_others(loans_conn, eq):
    first = make_loan(loans_conn, eq)
    make_loan(loans_conn, eq, "2026-11-10", "2026-11-12")
    assert loans.change_loan(loans_conn, first["id"], {"to_date": "2026-11-09"})
    with pytest.raises(ConflictError):
        loans.change_loan(loans_conn, first["id"], {"to_date": "2026-11-10"})
    assert loans.get_loan(loans_conn, first["id"])["to_date"] == "2026-11-09"


def test_change_loan_rules(loans_conn, eq):
    loan = make_loan(loans_conn, eq)
    with pytest.raises(ValidationError):
        loans.change_loan(loans_conn, loan["id"], {"from_date": "2026-11-09"})
    with pytest.raises(ValidationError):
        loans.change_loan(loans_conn, loan["id"], {})
    with pytest.raises(NotFoundError):
        loans.change_loan(loans_conn, 999, {"to_date": "2026-11-09"})
    loans.cancel_loan(loans_conn, loan["id"])
    with pytest.raises(ConflictError):
        loans.change_loan(loans_conn, loan["id"], {"to_date": "2026-11-09"})


def test_list_loans_filters(loans_conn, items_conn, eq):
    other = items.create_equipment(items_conn, "Laptop")["id"]
    first = make_loan(loans_conn, eq, "2026-11-01", "2026-11-02")
    make_loan(loans_conn, other, "2026-11-01", "2026-11-02")
    loans.cancel_loan(loans_conn, first["id"])
    assert [x["id"] for x in loans.list_loans(loans_conn, status="active")] == [2]
    assert [x["id"] for x in loans.list_loans(loans_conn, equipment_id=eq)] == [1]
    with pytest.raises(ValidationError):
        loans.list_loans(loans_conn, status="bogus")


# ------------------------------------------------------------ availability
def test_availability_search(items_conn, loans_conn, eq):
    other = items.create_equipment(items_conn, "Laptop")["id"]
    make_loan(loans_conn, eq)
    busy = lambda start, end: loans.active_equipment_ids(loans_conn, start, end)  # noqa: E731
    free = items.list_equipment(items_conn, "2026-11-04", "2026-11-08", busy_ids_fn=busy)
    assert [e["id"] for e in free] == [other]
    assert len(items.list_equipment(items_conn, "2026-11-06", "2026-11-08", busy_ids_fn=busy)) == 2


def test_availability_ignores_cancelled_loans(items_conn, loans_conn, eq):
    loan = make_loan(loans_conn, eq)
    loans.cancel_loan(loans_conn, loan["id"])
    busy = lambda start, end: loans.active_equipment_ids(loans_conn, start, end)  # noqa: E731
    assert len(items.list_equipment(items_conn, "2026-11-01", "2026-11-05", busy_ids_fn=busy)) == 1


def test_availability_needs_both_dates_in_order(items_conn):
    with pytest.raises(ValidationError):
        items.list_equipment(items_conn, "2026-11-01", None)
    with pytest.raises(ValidationError):
        items.list_equipment(items_conn, "2026-11-05", "2026-11-01")


# ----------------------------------------------------------- deleting
def test_delete_blocked_by_active_loan_but_removes_history(items_conn, loans_conn, eq):
    active = make_loan(loans_conn, eq)
    purge = lambda eid: loans.purge_equipment(loans_conn, eid)  # noqa: E731
    with pytest.raises(ConflictError) as err:
        items.delete_equipment(items_conn, eq, purge_fn=purge)
    assert err.value.details["active_loan_ids"] == [active["id"]]
    loans.cancel_loan(loans_conn, active["id"])
    items.delete_equipment(items_conn, eq, purge_fn=purge)
    assert loans.list_loans(loans_conn) == [] and items.list_equipment(items_conn) == []
    with pytest.raises(NotFoundError):
        items.delete_equipment(items_conn, eq, purge_fn=purge)


# ---------------------------------------------------------- concurrency
def test_concurrent_overlapping_requests_only_one_wins(client, projector):
    """The PostgreSQL exclusion constraint is the authority: exactly one wins."""
    barrier = threading.Barrier(8)

    def worker(_):
        barrier.wait()
        response = client.post(
            "/api/v1/loans",
            json={"equipment_id": projector["id"], "from_date": "2026-11-01", "to_date": "2026-11-05"},
        )
        return response.status_code

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(worker, range(8)))

    assert results.count(201) == 1 and results.count(409) == 7
    assert client.get("/api/v1/loans").get_json()["count"] == 1
