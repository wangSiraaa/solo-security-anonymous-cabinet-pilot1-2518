"""Local simulated channel round-trip witnesses for the shared reporting entry.

Both clubs use the *same* reporting entry and the same witness mechanism; the
signed witness (not the displayed channel name) is what the cabinet trusts.
"""

from __future__ import annotations

import json
import secrets
from pathlib import Path
from typing import Any, Dict

from .clock import iso, now
from .errors import ValidationError, WitnessMismatchError
from .tokens import sign_token, verify_token, write_private_json
from .store import VenueStore


def perform_roundtrip(store: VenueStore, channel: str, out: str | Path | None,
                      ts: int | None = None) -> Dict[str, Any]:
    if not channel or not isinstance(channel, str):
        raise ValidationError("a channel name is required")
    with store.read() as state:
        ttl = int(state.config.get("ttl", {}).get("witness", 600))
    issued_at = now() if ts is None else int(ts)
    expires_at = issued_at + ttl
    nonce = secrets.token_hex(16)
    key = store.key()
    witness = sign_token(
        {"typ": "sd_witness", "channel": channel, "nonce": nonce,
         "iat": issued_at, "exp": expires_at},
        key,
    )
    report = {
        "schema": "shared-desk-roundtrip/1",
        "channel": channel,
        "nonce": nonce,
        "observed_at": iso(issued_at),
        "witness_expires_at": expires_at,
        "witness": witness,
    }
    report_path = None
    if out:
        report_path = write_private_json(out, report)
    return {
        "ok": True,
        "channel": channel,
        "nonce": nonce,
        "observed_at": report["observed_at"],
        "witness_expires_at": expires_at,
        "report_path": str(report_path) if report_path else None,
    }


def load_verified_witness(store: VenueStore, report_path: str | Path,
                          ts: int | None = None) -> Dict[str, Any]:
    path = Path(report_path)
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ValidationError(f"witness report not found: {path}") from exc
    except json.JSONDecodeError as exc:
        raise ValidationError(f"witness report is not JSON: {path}") from exc

    key = store.key()
    current = now() if ts is None else int(ts)
    payload = verify_token(report.get("witness"), key, expected_type="sd_witness", ts=current)
    if report.get("channel") != payload.get("channel"):
        raise WitnessMismatchError(
            "report channel does not match signed round-trip witness",
            report_channel=report.get("channel"),
            witness_channel=payload.get("channel"),
        )
    if report.get("nonce") != payload.get("nonce"):
        raise WitnessMismatchError("report nonce does not match signed witness")
    return payload
