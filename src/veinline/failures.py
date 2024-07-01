"""Guard helpers that raise typed errors with stable codes.

``reject`` refuses unusable input (exit 2); ``block`` refuses a
request that conflicts with current state (exit 1). Every refusal in
the donations area goes through one of these, so the stable code is
always supplied explicitly at the guard site:
``block("session is full", "session_full")``.
"""

from __future__ import annotations

from typing import NoReturn

from veinline.errors import ConflictError, ValidationError


def reject(message: str, code: str) -> NoReturn:
    raise ValidationError(message, code=code)


def block(message: str, code: str) -> NoReturn:
    raise ConflictError(message, code=code)
