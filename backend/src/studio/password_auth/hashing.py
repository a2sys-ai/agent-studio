import asyncio
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from studio.core.errors import ValidationFailed

MIN_PASSWORD_LENGTH = 12
MAX_PASSWORD_LENGTH = 128

PASSWORD_TOO_SHORT = f"Use a password of at least {MIN_PASSWORD_LENGTH} characters."
PASSWORD_TOO_LONG = f"Use a password of at most {MAX_PASSWORD_LENGTH} characters."
PASSWORD_IS_EMAIL = "Use a password that is not the email address."
# The error code of each rule, so the screen can show its own text for the broken rule.
PASSWORD_RULE_CODES = {
    PASSWORD_TOO_SHORT: "password_too_short",
    PASSWORD_TOO_LONG: "password_too_long",
    PASSWORD_IS_EMAIL: "password_is_email",
}

_hasher = PasswordHasher()
# One hash holds 64 MiB. A pool of its own bounds that memory for requests nobody has signed in.
_hash_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="argon2")


async def _in_pool(function, *args):
    return await asyncio.get_running_loop().run_in_executor(_hash_pool, function, *args)


def check_password_rules(password: str, email: str) -> str | None:
    if len(password) < MIN_PASSWORD_LENGTH:
        return PASSWORD_TOO_SHORT
    if len(password) > MAX_PASSWORD_LENGTH:
        return PASSWORD_TOO_LONG
    if password.strip().lower() == email.strip().lower():
        return PASSWORD_IS_EMAIL
    return None


def require_valid_password(password: str, email: str) -> None:
    reason = check_password_rules(password, email)
    if reason is not None:
        raise ValidationFailed(reason, code=PASSWORD_RULE_CODES[reason])


# Hashing takes tens of milliseconds of CPU. A worker thread keeps the event loop free.
async def hash_password(password: str) -> str:
    return await _in_pool(_hasher.hash, password)


async def verify_password(stored_hash: str, password: str) -> bool:
    return await _in_pool(_verify, stored_hash, password)


def _verify(stored_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(stored_hash, password)
    except (VerificationError, InvalidHashError):
        return False


@lru_cache
def _decoy_hash() -> str:
    return _hasher.hash("decoy password for unknown emails")


async def verify_against_decoy(password: str) -> None:
    """Spend the time a real check takes, so an unknown email answers as slowly as a known one."""
    await verify_password(await _in_pool(_decoy_hash), password)
