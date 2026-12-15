"""Locust load test for the public equipment-lending API.

Run against the Compose stack through nginx:

    locust -f locustfile.py --host http://localhost:8000
    locust -f locustfile.py --headless -u 50 -r 5 -t 60s --host http://localhost:8000

Each simulated user creates one equipment item on start and removes it on
stop. The mixed workload is read-heavy, with a write flow that creates and
immediately cancels a loan so the availability projection and the RabbitMQ
event path are exercised too. Every user owns its equipment, so loan date
ranges never collide between users.
"""
import itertools
import os
import uuid
from datetime import date, timedelta

from locust import HttpUser, between, events, task
from locust.exception import StopUser

API = "/api/v1"
RUN_ID = uuid.uuid4().hex[:8]
USER_IDS = itertools.count(1)


def _date_range(sequence):
    """Non-overlapping future range for this user's n-th loan."""
    start = date(2032, 1, 1) + timedelta(days=sequence * 10)
    return start.isoformat(), (start + timedelta(days=4)).isoformat()


@events.test_start.add_listener
def _announce_run(environment, **_kwargs):
    print(f"load-test run id: {RUN_ID}")


class LendingUser(HttpUser):
    """One browser-like user: browse, search availability, borrow, cancel."""

    wait_time = between(0.2, 1.0)

    def on_start(self):
        self.equipment_id = None
        self.loan_id = None
        self.sequences = itertools.count()
        self.equipment_name = f"load-{RUN_ID}-{next(USER_IDS)}"
        response = self.client.post(
            f"{API}/equipment",
            json={"name": self.equipment_name},
            name="POST /api/v1/equipment",
        )
        if response.status_code != 201:
            raise StopUser()
        self.equipment_id = response.json()["id"]

    def on_stop(self):
        if self.loan_id is not None:
            self.client.post(f"{API}/loans/{self.loan_id}/cancel", name="POST /api/v1/loans/:id/cancel")
            self.loan_id = None
        if self.equipment_id is None:
            return
        # Cancel anything still active, including leftovers from a failed task.
        response = self.client.get(
            f"{API}/loans",
            params={"equipment_id": self.equipment_id},
            name="GET /api/v1/loans?equipment_id=",
        )
        if response.status_code == 200:
            for loan in response.json()["items"]:
                if loan["status"] == "active":
                    self.client.post(
                        f"{API}/loans/{loan['id']}/cancel",
                        name="POST /api/v1/loans/:id/cancel",
                    )
        self.client.delete(
            f"{API}/equipment/{self.equipment_id}", name="DELETE /api/v1/equipment/:id"
        )

    @task(8)
    def list_equipment(self):
        self.client.get(f"{API}/equipment", name="GET /api/v1/equipment")

    @task(6)
    def search_availability(self):
        self.client.get(
            f"{API}/equipment",
            params={"available_from": "2032-01-02", "available_to": "2032-01-03"},
            name="GET /api/v1/equipment?available_from=&available_to=",
        )

    @task(4)
    def list_loans(self):
        self.client.get(f"{API}/loans", name="GET /api/v1/loans")

    @task(2)
    def read_own_equipment_loans(self):
        self.client.get(
            f"{API}/loans",
            params={"equipment_id": self.equipment_id},
            name="GET /api/v1/loans?equipment_id=",
        )

    @task(2)
    def create_and_cancel_loan(self):
        if self.equipment_id is None:
            return
        from_date, to_date = _date_range(next(self.sequences))
        with self.client.post(
            f"{API}/loans",
            json={
                "equipment_id": self.equipment_id,
                "from_date": from_date,
                "to_date": to_date,
            },
            name="POST /api/v1/loans",
            catch_response=True,
        ) as response:
            if response.status_code != 201:
                response.failure(f"expected 201, got {response.status_code}")
                return
            self.loan_id = response.json()["id"]
        self.client.post(
            f"{API}/loans/{self.loan_id}/cancel",
            name="POST /api/v1/loans/:id/cancel",
        )
        self.loan_id = None

    @task(1)
    def health(self):
        self.client.get(f"{API}/health", name="GET /api/v1/health")


@events.quitting.add_listener
def _fail_on_error_ratio(environment, **_kwargs):
    """Make a headless run exit non-zero if too many requests failed."""
    if environment.stats.total.fail_ratio > float(os.environ.get("LOCUST_MAX_FAIL_RATIO", "0.01")):
        environment.process_exit_code = 1
    else:
        environment.process_exit_code = 0
