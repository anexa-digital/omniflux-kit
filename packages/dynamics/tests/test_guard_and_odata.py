# Copyright (c) 2026 Anexa Digital. Proprietary and confidential; see LICENSE.
"""The environment guard and the OData helpers."""

from decimal import Decimal

import pytest
from omniflux_dynamics.guard import instance_problem, stub_in_force
from omniflux_dynamics.odata import dumps, error_text, key_of, loads, query_path, quoted

SANDBOX = "acme-uat.sandbox.operations.dynamics.com"
PRODUCTION = "acme.operations.dynamics.com"


@pytest.mark.parametrize(
    ("host", "environment", "app_env", "problem"),
    [
        (SANDBOX, "sandbox", "test", None),
        (SANDBOX, "sandbox", "prod", None),
        (PRODUCTION, "production", "prod", None),
        (PRODUCTION, "production", "test", "erp_host_not_a_sandbox"),  # the test server never calls production
        (PRODUCTION, "sandbox", "prod", "erp_host_not_a_sandbox"),
        (SANDBOX, "production", "prod", "erp_host_is_a_sandbox"),
        ("", "sandbox", "test", "erp_host_missing"),
    ],
)
def test_the_guard(host: str, environment: str, app_env: str, problem: str | None) -> None:
    assert instance_problem(host, environment=environment, app_env=app_env) == problem


def test_a_stub_counts_only_on_dev_and_test_servers() -> None:
    stub = "http://127.0.0.1:8099"
    assert stub_in_force("http://127.0.0.1:8099/", app_env="test", stub_url=stub)
    assert not stub_in_force("http://127.0.0.1:8099", app_env="prod", stub_url=stub)
    assert not stub_in_force("http://127.0.0.1:8100", app_env="test", stub_url=stub)
    assert instance_problem("127.0.0.1", environment="sandbox", app_env="test", stub=True) is None
    assert instance_problem("127.0.0.1", environment="sandbox", app_env="staging", stub=True) is not None


def test_query_paths() -> None:
    assert query_path("Lines", where="dataAreaId eq 'x' and Name eq 'O''Neil'", select=("A", "B"), top=5) == (
        "/data/Lines?cross-company=true&$filter=dataAreaId%20eq%20'x'%20and%20Name%20eq%20'O''Neil'&$select=A,B&$top=5"
    )
    assert query_path("Orders", key=key_of(dataAreaId="x", Number="P'1")) == (
        "/data/Orders(dataAreaId='x',Number='P''1')?cross-company=true"
    )
    assert quoted("O'Neil") == "O''Neil"


def test_decimals_never_pass_through_a_float() -> None:
    text = dumps({"qty": Decimal("1234.500"), "price": Decimal("0.1"), "lines": [Decimal("2E+3")], "n": None})
    assert text == '{"qty":1234.500,"price":0.1,"lines":[2000],"n":null}'
    assert loads('{"price": 0.1}')["price"] == Decimal("0.1")


def test_error_texts() -> None:
    odata = '{"error":{"message":"Write failed.","innererror":{"message":"Customer 9 does not exist."}}}'
    assert error_text(odata) == "Write failed. | Customer 9 does not exist."
    assert error_text('{"Message":"  Purchase\\n  refused  "}') == "Purchase refused"
    assert error_text("<html>gateway</html>") == "<html>gateway</html>"
