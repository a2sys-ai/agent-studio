import asyncio
import threading
import time

import pytest

from studio.core.errors import ValidationFailed
from studio.password_auth import hashing
from studio.password_auth.hashing import (
    PASSWORD_IS_EMAIL,
    PASSWORD_TOO_LONG,
    PASSWORD_TOO_SHORT,
    check_password_rules,
    hash_password,
    require_valid_password,
    verify_password,
)


@pytest.mark.parametrize(
    ("password", "email", "reason"),
    [
        ("short", "a@example.com", PASSWORD_TOO_SHORT),
        ("x" * 11, "a@example.com", PASSWORD_TOO_SHORT),
        ("x" * 129, "a@example.com", PASSWORD_TOO_LONG),
        ("Admin@Example.com", "admin@example.com", PASSWORD_IS_EMAIL),
        ("x" * 12, "a@example.com", None),
        ("x" * 128, "a@example.com", None),
    ],
)
def test_password_rules(password, email, reason):
    assert check_password_rules(password, email) == reason


def test_no_letter_class_is_required():
    assert check_password_rules("aaaaaaaaaaaa", "a@example.com") is None


def test_a_refused_password_raises_validation_failed():
    with pytest.raises(ValidationFailed, match="at least 12"):
        require_valid_password("short", "a@example.com")


async def test_a_hash_verifies_only_its_own_password():
    stored = await hash_password("correct horse battery")

    assert stored.startswith("$argon2id$")
    assert await verify_password(stored, "correct horse battery")
    assert not await verify_password(stored, "wrong horse battery")
    assert not await verify_password("not a hash", "correct horse battery")


@pytest.mark.parametrize(
    "call",
    [
        lambda: hashing.hash_password("a password"),
        lambda: hashing.verify_password("stored", "a password"),
        lambda: hashing.verify_against_decoy("a password"),
    ],
    ids=["hash", "verify", "decoy"],
)
def test_at_most_four_hashes_run_at_once(monkeypatch, call):
    lock = threading.Lock()
    running = peak = 0

    class SlowHasher:
        def hash(self, password):
            self._busy()
            return "hash"

        def verify(self, stored_hash, password):
            self._busy()
            return True

        def _busy(self):
            nonlocal running, peak
            with lock:
                running += 1
                peak = max(peak, running)
            time.sleep(0.2)
            with lock:
                running -= 1

    monkeypatch.setattr(hashing, "_hasher", SlowHasher())
    hashing._decoy_hash.cache_clear()

    async def run():
        await asyncio.gather(*(call() for _ in range(12)))

    asyncio.run(run())
    hashing._decoy_hash.cache_clear()

    assert peak == 4
