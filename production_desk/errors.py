"""Stable machine-readable error codes for the production desk CLI."""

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


class DeskValidationError(DeskError):
    code = "DESK_VALIDATION_ERROR"
    exit_code = 2


class DeskNotFoundError(DeskError):
    code = "DESK_NOT_FOUND"
    exit_code = 6


class DeskConflictError(DeskError):
    code = "DESK_CONFLICT"
    exit_code = 5


class ProvenanceBlockedError(DeskError):
    """A same-prefix item whose work is not an allowed source for the program."""

    code = "PROVENANCE_BLOCKED"
    exit_code = 9


class PlaybackDeniedError(DeskError):
    """The real playback entry refuses to play (capability, source, proof, grant)."""

    code = "PLAYBACK_DENIED"
    exit_code = 10


class PatchChannelClosedError(DeskError):
    """A program session may accept at most one supplementary clip."""

    code = "PATCH_ALREADY_ACCEPTED"
    exit_code = 11
