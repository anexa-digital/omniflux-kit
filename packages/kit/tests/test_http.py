# Copyright (c) 2026 Anexa Digital. Proprietary and confidential; see LICENSE.
"""The base client: one call per request (it never retries), what is kept of a call, the reach of a network error
and the pace between calls."""

import httpx2
import pytest
from omniflux_kit.http import MAX_BODY, Call, HttpClient, NoResponse
from omniflux_kit.outcomes import Outcome, Reach
from omniflux_kit.testing import RecordingTransport, failing, respond

pytestmark = pytest.mark.anyio


class Clock:
    def __init__(self) -> None:
        self.now = 100.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


async def test_a_failure_is_answered_once_and_kept_with_its_call() -> None:
    transport, calls = RecordingTransport(lambda _: respond(503, text="down")), []
    async with HttpClient("https://dest.example", destination="dest", transport=transport,
                          on_call=calls.append) as client:  # fmt: skip
        answer = await client.request("POST", "/things", body='{"a":1}')
    assert answer.status_code == 503 and answer.outcome is Outcome.TRANSIENT
    assert len(transport.requests) == 1  # never retried by the client
    assert calls == [answer.call]
    assert answer.call.request_body == '{"a":1}' and answer.call.response_body == "down"


async def test_bodies_are_bounded_and_a_form_is_never_kept() -> None:
    transport, calls = RecordingTransport(lambda _: respond(200, text="x" * (MAX_BODY + 50))), []
    async with HttpClient("https://dest.example", destination="dest", transport=transport,
                          on_call=calls.append) as client:  # fmt: skip
        answer = await client.request("POST", "/token", form={"client_secret": "s3cr3t"})
    assert len(answer.text) == MAX_BODY + 50  # read whole
    assert answer.call.response_body is not None and len(answer.call.response_body) == MAX_BODY + 1
    assert answer.call.request_body is None
    assert "s3cr3t" not in calls[0].model_dump_json()
    assert transport.requests[0].content == b"client_secret=s3cr3t"


@pytest.mark.parametrize(
    ("error", "reach"),
    [(httpx2.ConnectError, Reach.NOT_SENT), (httpx2.ConnectTimeout, Reach.NOT_SENT),
     (httpx2.ReadTimeout, Reach.NO_ANSWER), (httpx2.RemoteProtocolError, Reach.NO_ANSWER)],
)  # fmt: skip
async def test_a_network_error_says_whether_the_request_left(error: type[httpx2.RequestError], reach: Reach) -> None:
    calls: list[Call] = []
    async with HttpClient("https://dest.example", destination="dest", transport=httpx2.MockTransport(failing(error)),
                          on_call=calls.append) as client:  # fmt: skip
        with pytest.raises(NoResponse) as raised:
            await client.request("POST", "/things", body="{}")
    assert raised.value.call.reach is reach and raised.value.call.status_code is None
    assert raised.value.call.error == error.__name__
    assert calls == [raised.value.call]


async def test_calls_are_spaced_by_the_requests_per_minute() -> None:
    clock = Clock()
    transport = httpx2.MockTransport(lambda _: respond(200))
    async with HttpClient(
        "https://dest.example", destination="dest", requests_per_minute=60, clock=clock, sleep=clock.sleep,
        transport=transport,
    ) as client:  # fmt: skip
        for _ in range(3):
            await client.request("GET", "/x")
    assert clock.slept == [1.0, 1.0]


async def test_headers_are_sent_but_never_kept() -> None:
    transport = RecordingTransport(lambda _: respond(200, json={"ok": True}))
    async with HttpClient("https://dest.example", destination="dest", transport=transport) as client:
        answer = await client.request("GET", "/x", headers={"Authorization": "Bearer abc"})
    assert transport.requests[0].headers["authorization"] == "Bearer abc"
    assert "abc" not in answer.call.model_dump_json()
