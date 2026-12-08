"""Stable machine-readable errors for the shared desk CLI."""

from __future__ import annotations

from typing import Any, Dict


class DeskError(Exception):
    code = "DESK_ERROR"
    exit_code = 1

    def __init__(
        self,
        message: str,
        *,
        code_override: str | None = None,
        exit_code_override: int | None = None,
        **details: Any,
    ) -> None:
        super().__init__(message)
        self.message = message
        if code_override:
            self.code = code_override
        if exit_code_override is not None:
            self.exit_code = exit_code_override
        self.details = details

    def to_dict(self) -> Dict[str, Any]:
        body = {"ok": False, "code": self.code, "error": self.message}
        body.update(self.details)
        return body


class ValidationError(DeskError):
    code = "VALIDATION_ERROR"
    exit_code = 2


class FullError(DeskError):
    code = "CABINET_FULL"
    exit_code = 3


class UnauthorizedError(DeskError):
    code = "UNAUTHORIZED"
    exit_code = 4


class TokenError(UnauthorizedError):
    code = "INVALID_TOKEN"


class WitnessMismatchError(UnauthorizedError):
    code = "WITNESS_CHANNEL_MISMATCH"


class ConflictError(DeskError):
    code = "CONFLICT"
    exit_code = 5


class WindowClosedError(ConflictError):
    code = "WINDOW_CLOSED"


class CutoffPassedError(ConflictError):
    code = "CUTOFF_PASSED"


class ClubNotEligibleError(UnauthorizedError):
    code = "CLUB_NOT_ELIGIBLE"


class NotFoundError(DeskError):
    code = "NOT_FOUND"
    exit_code = 6


class StateError(DeskError):
    code = "STATE_ERROR"
    exit_code = 8
