"""Guard helpers that raise typed errors with stable codes.

``reject`` refuses unusable input (exit 2); ``block`` refuses a
request that conflicts with current state (exit 1); ``missing``
reports a referenced record that does not exist (exit 1). Every
refusal goes through one of these, so the stable code is always
supplied explicitly at the guard site:
``block("session is full", "session_full")``.
"""

from __future__ import annotations

from typing import NoReturn

from veinline.errors import ConflictError, NotFoundError, ValidationError


def reject(message: str, code: str) -> NoReturn:
    raise ValidationError(message, code=code)


def block(message: str, code: str) -> NoReturn:
    raise ConflictError(message, code=code)


def block_if(refusal: str | None, message: str) -> None:
    """Block with a domain refusal code when one was returned.

    Domain ``*_refusal`` helpers answer ``None`` for allowed and a
    stable code for refused; stores spell the guard once through
    here instead of repeating the ``is not None`` check per area.
    """
    if refusal is not None:
        block(message, refusal)


def missing(message: str, code: str) -> NoReturn:
    raise NotFoundError(message, code=code)
