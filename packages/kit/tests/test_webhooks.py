# Copyright (c) 2026 Anexa Digital. Proprietary and confidential; see LICENSE.
"""Standard Webhooks: the published test vector, rotation, the time window and tampering."""

import pytest
from omniflux_kit import webhooks
from omniflux_kit.webhooks import Refusal, WebhookRefused

# The example of the Standard Webhooks specification.
SECRET = "whsec_MfKQ9r8GKYqrTwjUPD8ILPZIo2LaLaSw"
MSG_ID = "msg_p5jXN8AQM9LWM0D4loKWxJek"
TIMESTAMP = 1614265330
BODY = b'{"test": 2432232314}'
EXPECTED = "v1,g0hM9SsE+OTPJTGt/tmIKtSyZlE3uFJELVlNIOLJ1OE="


def test_the_published_vector() -> None:
    assert webhooks.signature(SECRET, MSG_ID, TIMESTAMP, BODY) == EXPECTED
    headers = {"Webhook-Id": MSG_ID, "Webhook-Timestamp": str(TIMESTAMP), "Webhook-Signature": EXPECTED}
    assert webhooks.verify([SECRET], headers, BODY, now=TIMESTAMP) == MSG_ID


def test_sign_then_verify_with_either_secret_of_a_rotation() -> None:
    old, new = webhooks.new_secret(), webhooks.new_secret()
    headers = webhooks.sign(old, BODY, now=1000)
    assert webhooks.verify([new, old], headers, BODY, now=1000) == headers[webhooks.ID]
    with pytest.raises(WebhookRefused) as refused:
        webhooks.verify([new], headers, BODY, now=1000)
    assert refused.value.code is Refusal.BAD_SIGNATURE


@pytest.mark.parametrize(("now", "code"), [(1000 + 301, Refusal.TOO_OLD), (1000 - 301, Refusal.TOO_NEW)])
def test_the_time_window(now: int, code: Refusal) -> None:
    headers = webhooks.sign(SECRET, BODY, now=1000)
    assert webhooks.verify([SECRET], headers, BODY, now=1000 + 300)
    with pytest.raises(WebhookRefused) as refused:
        webhooks.verify([SECRET], headers, BODY, now=now)
    assert refused.value.code is code


def test_tampering_and_missing_parts_are_refused() -> None:
    headers = webhooks.sign(SECRET, BODY, now=1000)
    cases = [
        ({**headers}, BODY + b" ", Refusal.BAD_SIGNATURE),
        ({**headers, webhooks.ID: "msg_other"}, BODY, Refusal.BAD_SIGNATURE),
        ({k: v for k, v in headers.items() if k != webhooks.SIGNATURE}, BODY, Refusal.MISSING_HEADERS),
        ({**headers, webhooks.TIMESTAMP: "soon"}, BODY, Refusal.BAD_TIMESTAMP),
    ]
    for given, body, code in cases:
        with pytest.raises(WebhookRefused) as refused:
            webhooks.verify([SECRET], given, body, now=1000)
        assert refused.value.code is code
    with pytest.raises(WebhookRefused) as refused:
        webhooks.verify([], headers, BODY, now=1000)
    assert refused.value.code is Refusal.NO_SECRET
