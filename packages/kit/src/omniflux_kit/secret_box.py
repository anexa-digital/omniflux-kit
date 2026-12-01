# Copyright (c) 2026 Anexa Digital. Proprietary and confidential; see LICENSE.
"""Encryption of configuration secrets kept in a database.

AES-256-GCM with a key derived by HKDF-SHA256 from a master key that never lives in the database. `info` names the
use of the key (each application passes its own, so the ciphertexts it already stores keep decrypting). The
associated data binds each ciphertext to its scope and key: a ciphertext copied to another row does not decrypt.
Stored format: ``nonce (12 bytes) || ciphertext+tag``.
"""

import secrets

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

NONCE_BYTES = 12


class SecretDecryptionError(Exception):
    """Wrong key, tampered ciphertext or ciphertext moved to another row."""


def derive_key(master_key: str, info: bytes) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=info).derive(master_key.encode("utf-8"))


class SecretBox:
    def __init__(self, master_key: str, *, info: bytes) -> None:
        if not master_key:
            raise ValueError("the master key is empty")
        if not info:
            raise ValueError("info names the use of the key; it cannot be empty")
        self._aead = AESGCM(derive_key(master_key, info))

    @staticmethod
    def associated_data(scope: str, key: str) -> bytes:
        return f"{scope}|{key}".encode()

    def encrypt(self, plaintext: str, *, scope: str, key: str) -> bytes:
        nonce = secrets.token_bytes(NONCE_BYTES)
        return nonce + self._aead.encrypt(nonce, plaintext.encode("utf-8"), self.associated_data(scope, key))

    def decrypt(self, blob: bytes, *, scope: str, key: str) -> str:
        nonce, ciphertext = blob[:NONCE_BYTES], blob[NONCE_BYTES:]
        try:
            return self._aead.decrypt(nonce, ciphertext, self.associated_data(scope, key)).decode("utf-8")
        except InvalidTag as error:
            raise SecretDecryptionError(key) from error
