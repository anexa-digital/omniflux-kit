# Copyright (c) 2026 Anexa Digital. Proprietary and confidential; see LICENSE.
"""The Dynamics client against the stub: the token and its renewal, the guard, reads, pages, creations and custom
services, and what each failure means for a delivery (ADR-005)."""

from decimal import Decimal
from typing import Any

import httpx2
import pytest
from omniflux_dynamics import Connection, DynamicsClient, DynamicsError, TokenCache
from omniflux_dynamics.odata import key_of
from omniflux_dynamics.testing import DynamicsStub
from omniflux_kit.http import Call
from omniflux_kit.outcomes import Next, Outcome, Reach

pytestmark = pytest.mark.anyio
SECRET = "not-a-real-secret"


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def client(stub: DynamicsStub, calls: list[Call] | None = None, **changes: Any) -> DynamicsClient:
    values: dict[str, Any] = {
        "directory_id": "directory", "client_id": "client", "client_secret": SECRET, "resource_url": stub.resource,
        "environment": "sandbox", "app_env": "test", "requests_per_minute": 600,
    }  # fmt: skip
    clock = Clock()
    return DynamicsClient(
        Connection.model_validate(values | changes), transport=stub.transport(), tokens=TokenCache(), clock=clock,
        sleep=clock.sleep, on_call=calls.append if calls is not None else None,
    )  # fmt: skip


def stub_with_customers() -> DynamicsStub:
    stub = DynamicsStub()
    stub.add("CustomersV3", dataAreaId="c01", CustomerAccount="900", CreditLimit=Decimal("1500.25"))
    stub.add("CustomersV3", dataAreaId="c01", CustomerAccount="901", CreditLimit=Decimal("0.1"))
    return stub


async def test_the_token_is_asked_once_renewed_on_a_401_and_never_kept() -> None:
    stub, calls = stub_with_customers(), []
    async with client(stub, calls) as dynamics:
        assert len(await dynamics.rows("CustomersV3", where="dataAreaId eq 'c01'")) == 2
        await dynamics.rows("CustomersV3", where="dataAreaId eq 'c01'")
        stub.expire_tokens()
        await dynamics.rows("CustomersV3", where="dataAreaId eq 'c01'")
    assert stub.count("POST", "token") == 2
    assert [call.status_code for call in calls] == [200, 200, 200, 401, 200, 200]
    assert all(SECRET not in call.model_dump_json() and "token-" not in call.model_dump_json() for call in calls)


async def test_reads_keep_decimals_and_answer_absence() -> None:
    stub = stub_with_customers()
    async with client(stub) as dynamics:
        found = await dynamics.find("CustomersV3", where="CustomerAccount eq '901'", select=("CreditLimit",))
        assert found is not None and found["CreditLimit"] == Decimal("0.1")
        assert await dynamics.find("CustomersV3", where="CustomerAccount eq '999'") is None
        one = await dynamics.one("CustomersV3", key=key_of(dataAreaId="c01", CustomerAccount="900"))
        assert one is not None and one["CreditLimit"] == Decimal("1500.25")
        assert await dynamics.one("CustomersV3", key=key_of(dataAreaId="c01", CustomerAccount="999")) is None


async def test_long_reads_follow_the_pages() -> None:
    stub = DynamicsStub(page_size=2)
    for number in range(5):
        stub.add("Vendors", dataAreaId="c01", VendorAccount=f"V{number}")
    async with client(stub) as dynamics:
        rows, more = await dynamics.every("Vendors", where="dataAreaId eq 'c01'")
        assert [row["VendorAccount"] for row in rows] == ["V0", "V1", "V2", "V3", "V4"] and not more
        _, more = await dynamics.every("Vendors", where="dataAreaId eq 'c01'", max_pages=2)
        assert more
        pages = [page async for page in dynamics.pages("Vendors", where="dataAreaId eq 'c01'")]
        assert [len(page) for page in pages] == [2, 2, 1]


async def test_the_guard_stops_production_from_a_test_server_before_any_call() -> None:
    stub = DynamicsStub(host="acme.operations.dynamics.com")
    async with client(stub, environment="production", app_env="test") as dynamics:
        with pytest.raises(DynamicsError) as refused:
            await dynamics.rows("CustomersV3", where="dataAreaId eq 'c01'")
    assert refused.value.code == "erp_host_not_a_sandbox"
    assert refused.value.next(idempotent=True) is Next.DEAD
    assert stub.requests == []


async def test_creating_sends_exact_decimals_and_returns_what_the_server_made() -> None:
    stub = DynamicsStub()
    stub.on_create["Orders"] = lambda body, table: {"OrderNumber": f"PV-{len(table) + 1:04d}"} | body
    async with client(stub) as dynamics:
        made = await dynamics.create("Orders", {"dataAreaId": "c01", "Quantity": Decimal("1200.50")})
    assert made["OrderNumber"] == "PV-0001"
    assert stub.bodies == [{"dataAreaId": "c01", "Quantity": Decimal("1200.50")}]


@pytest.mark.parametrize(
    ("fault", "code", "outcome", "reach", "next_step"),
    [
        ({"status": 400, "message": "Customer does not exist."}, "erp_rejected", Outcome.BUSINESS, Reach.ANSWERED,
         Next.REJECTED),
        ({"status": 403}, "erp_forbidden", Outcome.PERMISSION, Reach.ANSWERED, Next.DEAD),
        ({"status": 429, "retry_after": "30"}, "erp_throttled", Outcome.THROTTLED, Reach.NOT_SENT, Next.WAIT),
        ({"status": 503}, "erp_unavailable", Outcome.TRANSIENT, Reach.ANSWERED, Next.UNCONFIRMED),
        ({"status": None}, "erp_unreachable", Outcome.TRANSIENT, Reach.NO_ANSWER, Next.UNCONFIRMED),
        ({"status": None, "after_write": True}, "erp_unreachable", Outcome.TRANSIENT, Reach.NO_ANSWER,
         Next.UNCONFIRMED),
        ({"refused_connection": True}, "erp_unreachable", Outcome.TRANSIENT, Reach.NOT_SENT, Next.RETRY),
    ],
)  # fmt: skip
async def test_what_a_failed_creation_means(
    fault: dict[str, Any], code: str, outcome: Outcome, reach: Reach, next_step: Next
) -> None:
    stub = DynamicsStub()
    stub.fail("POST", "Orders", **fault)
    async with client(stub) as dynamics:
        with pytest.raises(DynamicsError) as failed:
            await dynamics.create("Orders", {"dataAreaId": "c01"})
    error = failed.value
    assert (error.code, error.outcome, error.reach) == (code, outcome, reach)
    assert error.next(idempotent=False) is next_step
    assert stub.count("POST", "Orders") == 1  # never sent twice by the client
    if fault.get("after_write"):
        assert len(stub.table("Orders")) == 1  # it arrived: only a search can tell


async def test_a_custom_service_answers_its_refusals_and_raises_when_unsure() -> None:
    stub = DynamicsStub()
    stub.service("Group/Service/insertPurchase", lambda body: (200, {"Success": True, "Echo": body["Weight"]}))
    stub.service("Group/Service/refuse", lambda _: (400, {"Message": "Vendor  blocked"}))
    async with client(stub) as dynamics:
        answer = await dynamics.service("Group/Service/insertPurchase", {"Weight": Decimal("12.340")})
        assert answer.status_code == 200 and answer.payload == {"Success": True, "Echo": Decimal("12.340")}
        refused = await dynamics.service("Group/Service/refuse", "{}")
        assert refused.outcome is Outcome.BUSINESS and refused.payload == {"Message": "Vendor  blocked"}
        stub.fail("POST", "services/Group/Service/insertPurchase", status=500, message="half done")
        with pytest.raises(DynamicsError) as unsure:
            await dynamics.service("Group/Service/insertPurchase", {"Weight": 1})
    assert unsure.value.next(idempotent=False) is Next.UNCONFIRMED
    assert unsure.value.detail == "half done"


async def test_a_refused_token_names_the_provider_code_not_its_description() -> None:
    stub = DynamicsStub(token_status=401)
    async with client(stub) as dynamics:
        with pytest.raises(DynamicsError) as refused:
            await dynamics.rows("CustomersV3", where="dataAreaId eq 'c01'")
    assert refused.value.code == "erp_token_refused" and refused.value.detail == "invalid_client"
    assert refused.value.next(idempotent=True) is Next.DEAD


async def test_calls_are_paced_by_the_connection() -> None:
    stub = stub_with_customers()
    dynamics = client(stub, requests_per_minute=30)
    for _ in range(3):
        await dynamics.rows("CustomersV3", where="dataAreaId eq 'c01'")
    await dynamics.aclose()
    clock = dynamics._clock
    assert isinstance(clock, Clock) and clock.slept == [2.0, 2.0, 2.0]


async def test_a_long_read_takes_only_the_first_rows_when_asked() -> None:
    stub = DynamicsStub(page_size=2)
    for number in range(5):
        stub.add("Vendors", dataAreaId="c01", VendorAccount=f"V{number}")
    async with client(stub) as dynamics:
        pages = [page async for page in dynamics.pages("Vendors", where="dataAreaId eq 'c01'", top=3)]
        assert [[row["VendorAccount"] for row in page] for page in pages] == [["V0", "V1", "V2"]]
        assert stub.count("GET", "Vendors") == 1


@pytest.mark.parametrize("body", ['{"values": []}', '{"value": "none"}'])
async def test_an_answer_without_its_rows_is_a_failure_not_an_empty_read(body: str) -> None:
    def handle(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/token"):
            return httpx2.Response(200, json={"access_token": "t", "expires_in": 3600})
        return httpx2.Response(200, text=body)

    connection = Connection(
        directory_id="directory", client_id="client", client_secret=SECRET, environment="sandbox", app_env="test",
        resource_url="https://unit-test.sandbox.operations.dynamics.com", requests_per_minute=6000,
    )  # fmt: skip
    async with DynamicsClient(connection, transport=httpx2.MockTransport(handle), tokens=TokenCache()) as dynamics:
        for read in (
            dynamics.rows("Vendors", where="dataAreaId eq 'c01'"),
            dynamics.find("Vendors", where="dataAreaId eq 'c01'"),
            dynamics.every("Vendors", where="dataAreaId eq 'c01'"),
        ):
            with pytest.raises(DynamicsError) as failure:
                await read
            assert failure.value.code == "erp_answer_not_rows"
            assert failure.value.next(idempotent=True) is Next.RETRY
        with pytest.raises(DynamicsError) as failure:
            [page async for page in dynamics.pages("Vendors")]
        assert failure.value.code == "erp_answer_not_rows"
