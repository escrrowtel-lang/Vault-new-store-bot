"""Encryption-at-rest for sensitive account fields stored in MongoDB.

Fields encrypted: ``session_string`` (Telethon StringSession) and
``twofa_password``.  Values are stored as ``enc:v1:<fernet-token>``.

Setup
-----
    python secure_store.py genkey        # prints a new key
    # put it in .env:  SESSION_ENC_KEY=<key>

Key rotation: set ``SESSION_ENC_KEY=<new_key>,<old_key>``.  The first key
encrypts; every listed key can decrypt.  Keep a safe offline backup of the
key: without it the stored sessions can never be recovered.

Existing plaintext records keep working and are encrypted automatically at
startup by ``migrate_plaintext``.
"""

from __future__ import annotations

import logging
import os
import sys

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

PREFIX = "enc:v1:"
ENCRYPTED_FIELDS = ("session_string", "twofa_password")

_fernet: MultiFernet | None = None


def _get() -> MultiFernet:
    global _fernet
    if _fernet is None:
        raw = os.getenv("SESSION_ENC_KEY", "").strip()
        if not raw:
            raise RuntimeError(
                "SESSION_ENC_KEY is missing. Generate one with "
                "`python secure_store.py genkey` and add it to .env"
            )
        keys = [k.strip() for k in raw.split(",") if k.strip()]
        try:
            _fernet = MultiFernet([Fernet(k.encode()) for k in keys])
        except Exception as exc:  # malformed key
            raise RuntimeError(
                "SESSION_ENC_KEY is invalid (must be a Fernet key from "
                "`python secure_store.py genkey`)"
            ) from exc
    return _fernet


def require_key() -> None:
    """Fail fast at startup if the key is missing or malformed."""
    _get()


def is_encrypted(value) -> bool:
    return isinstance(value, str) and value.startswith(PREFIX)


def encrypt_value(value):
    if value is None or value == "" or is_encrypted(value):
        return value
    return PREFIX + _get().encrypt(str(value).encode()).decode()


def decrypt_value(value):
    if not is_encrypted(value):
        return value  # legacy plaintext (until migrated)
    try:
        return _get().decrypt(value[len(PREFIX):].encode()).decode()
    except InvalidToken as exc:
        raise RuntimeError(
            "Could not decrypt a stored value: SESSION_ENC_KEY does not match "
            "the key that encrypted it."
        ) from exc


def encrypt_doc(doc):
    if not isinstance(doc, dict):
        return doc
    out = dict(doc)
    for f in ENCRYPTED_FIELDS:
        if f in out:
            out[f] = encrypt_value(out[f])
    return out


def decrypt_doc(doc):
    if not isinstance(doc, dict):
        return doc
    out = dict(doc)
    for f in ENCRYPTED_FIELDS:
        if f in out:
            out[f] = decrypt_value(out[f])
    return out


def _encrypt_update(update):
    if not isinstance(update, dict):
        return update
    out = dict(update)
    for op in ("$set", "$setOnInsert"):
        if isinstance(out.get(op), dict):
            out[op] = encrypt_doc(out[op])
    return out


def _guard_filter(filt):
    """Equality filters on encrypted fields can never match (random IV).

    Raise loudly instead of silently returning nothing.
    """
    if isinstance(filt, dict):
        for key, val in filt.items():
            if key in ENCRYPTED_FIELDS and not isinstance(val, dict):
                raise ValueError(
                    f"Cannot filter by encrypted field '{key}'. "
                    "Query by other fields and compare in Python."
                )
            if key in ("$or", "$and", "$nor") and isinstance(val, list):
                for sub in val:
                    _guard_filter(sub)
    return filt


class _DecryptCursor:
    """Wraps a Motor cursor; decrypts documents as they are read."""

    def __init__(self, cursor):
        self._cur = cursor

    def __getattr__(self, name):
        attr = getattr(self._cur, name)
        if not callable(attr):
            return attr

        def call(*args, **kwargs):
            res = attr(*args, **kwargs)
            return self if res is self._cur else res

        return call

    def __aiter__(self):
        return self._iterate()

    async def _iterate(self):
        async for doc in self._cur:
            yield decrypt_doc(doc)

    async def to_list(self, *args, **kwargs):
        return [decrypt_doc(d) for d in await self._cur.to_list(*args, **kwargs)]


class EncryptedCollection:
    """Drop-in wrapper for the ``accounts`` Motor collection."""

    _BLOCKED = {"replace_one", "find_one_and_replace", "bulk_write"}

    def __init__(self, collection):
        self._col = collection

    async def find_one(self, filt=None, *args, **kwargs):
        doc = await self._col.find_one(_guard_filter(filt or {}), *args, **kwargs)
        return decrypt_doc(doc)

    def find(self, filt=None, *args, **kwargs):
        return _DecryptCursor(self._col.find(_guard_filter(filt or {}), *args, **kwargs))

    def aggregate(self, pipeline, *args, **kwargs):
        return _DecryptCursor(self._col.aggregate(list(pipeline), *args, **kwargs))

    async def insert_one(self, doc, *args, **kwargs):
        return await self._col.insert_one(encrypt_doc(doc), *args, **kwargs)

    async def insert_many(self, docs, *args, **kwargs):
        return await self._col.insert_many([encrypt_doc(d) for d in docs], *args, **kwargs)

    async def update_one(self, filt, update, *args, **kwargs):
        return await self._col.update_one(
            _guard_filter(filt), _encrypt_update(update), *args, **kwargs
        )

    async def update_many(self, filt, update, *args, **kwargs):
        return await self._col.update_many(
            _guard_filter(filt), _encrypt_update(update), *args, **kwargs
        )

    async def find_one_and_update(self, filt, update, *args, **kwargs):
        doc = await self._col.find_one_and_update(
            _guard_filter(filt), _encrypt_update(update), *args, **kwargs
        )
        return decrypt_doc(doc)

    async def delete_one(self, filt, *args, **kwargs):
        return await self._col.delete_one(_guard_filter(filt), *args, **kwargs)

    def __getattr__(self, name):
        if name in self._BLOCKED:
            raise AttributeError(
                f"{name} is not supported on EncryptedCollection (would bypass encryption)"
            )
        return getattr(self._col, name)


async def migrate_plaintext(raw_collection) -> int:
    """Encrypt any legacy plaintext values. Returns the number of documents updated."""
    query = {"$or": [{f: {"$type": "string"}} for f in ENCRYPTED_FIELDS]}
    updated = 0
    async for doc in raw_collection.find(query):
        patch = {
            f: encrypt_value(doc[f])
            for f in ENCRYPTED_FIELDS
            if isinstance(doc.get(f), str) and doc[f] and not is_encrypted(doc[f])
        }
        if patch:
            await raw_collection.update_one({"_id": doc["_id"]}, {"$set": patch})
            updated += 1
    if updated:
        logging.info("🔐 Encrypted %d legacy plaintext account record(s).", updated)
    return updated


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "genkey":
        print(Fernet.generate_key().decode())
    else:
        print("usage: python secure_store.py genkey")
