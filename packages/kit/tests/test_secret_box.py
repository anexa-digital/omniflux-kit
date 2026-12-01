# Copyright (c) 2026 Anexa Digital. Proprietary and confidential; see LICENSE.
"""SecretBox reads what the systems already store: the vectors were produced on 2026-12-01 by the SecretBox each
system had then, with the `info` each one passes."""

import base64

import pytest
from omniflux_kit.secret_box import SecretBox, SecretDecryptionError

KEY = "vector-master-key-not-a-real-one"
SCOPE, NAME, PLAIN = "tenant:acme", "integrations.dynamics.client_secret", "dynamics-client-secret"
VECTORS = {
    b"omnipax/config.secret/v1": "p1qnhiJok6qVapUdQuDhD8bIM9h9WzBtoj1GD9Jbk9hhiObVUh2S1VwtBBpgKpp0NWs=",
    b"omnitrax/config.secret/v1": "li0GlSlrNjY8GNyuO3PX3+P4gMRjV1ONQzJhtLKrLFBRDF5gTcUCR2uPyIymhLA0ZWY=",
}


@pytest.mark.parametrize(("info", "blob"), list(VECTORS.items()))
def test_reads_what_the_systems_already_store(info: bytes, blob: str) -> None:
    assert SecretBox(KEY, info=info).decrypt(base64.b64decode(blob), scope=SCOPE, key=NAME) == PLAIN


def test_a_ciphertext_does_not_open_with_another_info_scope_or_key() -> None:
    box = SecretBox(KEY, info=b"hub/v1")
    blob = box.encrypt(PLAIN, scope=SCOPE, key=NAME)
    assert box.decrypt(blob, scope=SCOPE, key=NAME) == PLAIN
    for other, scope, name in [
        (SecretBox(KEY, info=b"hub/v2"), SCOPE, NAME),
        (box, "tenant:other", NAME),
        (box, SCOPE, "other.key"),
        (SecretBox("another-master-key", info=b"hub/v1"), SCOPE, NAME),
    ]:
        with pytest.raises(SecretDecryptionError):
            other.decrypt(blob, scope=scope, key=name)


def test_info_and_key_are_required() -> None:
    with pytest.raises(ValueError, match="info"):
        SecretBox(KEY, info=b"")
    with pytest.raises(ValueError, match="master key"):
        SecretBox("", info=b"x")
