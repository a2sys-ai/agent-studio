"""Trace id of one trial, derived from the run id and trial name.

Derived rather than random, so a running trial's trace can be found without asking the agent.
"""

import hashlib

# `run_id` is DNS-1123 and cannot contain `:`, so two different pairs never join to one string.
_SEPARATOR = "::"

# OTLP trace ids are 16 bytes, which is 32 hex characters, the same shape as `uuid4().hex`.
_LENGTH = 32


def session_id(run_id: str, trial_name: str) -> str:
    """Trace id of this (run, trial) pair; the same pair always gives the same value.

    Hashed because the joined names are not hex. 128 bits of sha256 make collisions negligible.
    """
    key = f"{run_id}{_SEPARATOR}{trial_name}".encode()
    return hashlib.sha256(key).hexdigest()[:_LENGTH]
