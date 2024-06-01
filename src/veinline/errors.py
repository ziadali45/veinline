"""Typed errors with stable codes.

Exit-code contract used by every command:
0 = the question was answered, 1 = a negative or partial answer,
2 = unusable input or environment.
"""

from __future__ import annotations


class VeinlineError(Exception):
    """Base error carrying a stable machine-readable code."""

    code = "veinline_error"
    exit_status = 2

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code


class ValidationError(VeinlineError):
    """Input that cannot be accepted as given; never silently corrected."""

    code = "validation_error"
    exit_status = 2


class NotFoundError(VeinlineError):
    """A referenced record does not exist."""

    code = "not_found"
    exit_status = 1


class ConflictError(VeinlineError):
    """The request conflicts with current state or a domain rule."""

    code = "conflict"
    exit_status = 1


class StorageError(VeinlineError):
    """The database could not be opened, migrated, or written."""

    code = "storage_error"
    exit_status = 2
