"""High-level use cases: open the venue transaction and wire layers together."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict

from . import cabinet as cab
from . import desk as desk_mod
from . import views
from .channels import load_verified_witness, perform_roundtrip
from .clock import iso, now
from .errors import ValidationError
from .privacy import swap_equivalence
from .store import VenueStore
from .tokens import write_json_atomic, write_private_json


def _ts(ts: int | None) -> int:
    return now() if ts is None else int(ts)


def load_credential(path: str | Path) -> Dict[str, Any]:
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ValidationError(f"credential file not found: {path}") from exc
    except json.JSONDecodeError as exc:
        raise ValidationError(f"credential file is not JSON: {path}: {exc}") from exc
    if not payload.get("club_token"):
        raise ValidationError("credential file has no club_token field", path=str(path))
    return payload


def load_duty_token(path: str | Path) -> str:
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ValidationError(f"duty token file not found: {path}") from exc
    if not payload.get("duty_token"):
        raise ValidationError("duty token file has no duty_token field", path=str(path))
    return payload["duty_token"]


def load_ticket(path: str | Path) -> str:
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ValidationError(f"ticket file not found: {path}") from exc
    except json.JSONDecodeError as exc:
        raise ValidationError(f"ticket file is not JSON: {path}: {exc}") from exc
    ticket = payload.get("ticket")
    if not ticket:
        raise ValidationError("ticket file has no ticket field", path=str(path))
    return ticket


# ---------------------------------------------------------------------------
# Setup
# ---------------------------------------------------------------------------

def initialize_venue(root: str | Path, config: Dict[str, Any], *, force: bool = False) -> Dict[str, Any]:
    store = VenueStore.initialize(root, config, force=force)
    return {"ok": True, "root": str(store.root), "session_id": config["session_id"],
            "zones": [z["zone_id"] for z in config["zones"]]}


def register_club(root: str | Path, *, club_id: str, name: str, eligible: bool,
                  basis: str, credential_out: str | Path | None = None,
                  ts: int | None = None) -> Dict[str, Any]:
    ts = _ts(ts)
    store = VenueStore(root)
    with store.transaction() as state:
        credential = desk_mod.register_club(
            state, store.key(), club_id=club_id, name=name,
            eligible=eligible, eligibility_basis=basis, ts=ts,
        )
    if credential_out:
        write_private_json(credential_out, credential)
        credential["credential_path"] = str(Path(credential_out))
    return credential


def grant_duty(root: str | Path, *, operator: str, out: str | Path | None = None,
               ts: int | None = None) -> Dict[str, Any]:
    ts = _ts(ts)
    store = VenueStore(root)
    with store.transaction() as state:
        token_payload = desk_mod.grant_duty(state, store.key(), operator=operator, ts=ts)
    if out:
        write_private_json(out, token_payload)
        token_payload["duty_token_path"] = str(Path(out))
    return token_payload


def publish_notice(root: str | Path, *, notice_id: str, title: str, text: str,
                   open_late_cell: bool = True, ts: int | None = None) -> Dict[str, Any]:
    ts = _ts(ts)
    store = VenueStore(root)
    with store.transaction() as state:
        result = desk_mod.publish_notice(
            state, notice_id=notice_id, title=title, text=text,
            ts=ts, open_late_cell=open_late_cell,
        )
    return {"ok": True, "notice_id": notice_id, "late_cells_opened": result["late_cells_opened"]}


def add_bulletin(root: str | Path, *, notice_id: str, title: str, text: str,
                 ts: int | None = None) -> Dict[str, Any]:
    ts = _ts(ts)
    store = VenueStore(root)
    with store.transaction() as state:
        result = desk_mod.add_bulletin(state, notice_id=notice_id, title=title, text=text, ts=ts)
    return {"ok": True, "notice_id": notice_id, "seq": result["notice"]["seq"]}


# ---------------------------------------------------------------------------
# Booking desk
# ---------------------------------------------------------------------------

def sign_booking(root: str | Path, *, credential_path: str | Path, session_id: str,
                 zone_id: str, cell_id: str | None, segments_total: int,
                 booking_out: str | Path | None = None, ts: int | None = None) -> Dict[str, Any]:
    ts = _ts(ts)
    credential = load_credential(credential_path)
    store = VenueStore(root)
    with store.transaction() as state:
        result = desk_mod.sign_booking(
            state, store.key(), credential=credential, session_id=session_id,
            zone_id=zone_id, cell_id=cell_id, segments_total=segments_total, ts=ts,
        )
    if booking_out:
        private_file = {
            "schema": "shared-desk-booking-file/1",
            "booking_id": result["booking_id"],
            "club_id": result["club_id"],
            "club_name": result["club_name"],
            "session_id": result["session_id"],
            "zone_id": result["zone_id"],
            "cell_id": result["cell_id"],
            "order_id": result["order_id"],
            "segments_total": result["segments_total"],
            "ticket": result["ticket"],
            "note": "private booking claim stub; the shared report entry authorizes by this ticket",
        }
        write_private_json(booking_out, private_file)
        result["booking_path"] = str(Path(booking_out))
        result.pop("ticket", None)  # ticket already lives only in the 0600 booking file
    return result


def release_booking(root: str | Path, *, booking_id: str,
                    duty_token_path: str | Path | None = None,
                    club_credential_path: str | Path | None = None,
                    ts: int | None = None) -> Dict[str, Any]:
    ts = _ts(ts)
    store = VenueStore(root)
    with store.transaction() as state:
        operator = None
        actor_club = None
        if duty_token_path:
            operator = desk_mod.authenticate_duty(state, store.key(), load_duty_token(duty_token_path), ts)
        if club_credential_path:
            actor_club = desk_mod.authenticate_club(state, store.key(), load_credential(club_credential_path), ts)
        if not operator and actor_club is None:
            raise ValidationError("either --duty-token-file or --club-credential is required")
        return desk_mod.release_booking(
            state, booking_id=booking_id, ts=ts,
            actor_club=actor_club, duty_operator=operator,
        )


def reassign_booking(root: str | Path, *, booking_id: str, to_club_id: str,
                     duty_token_path: str | Path, ts: int | None = None) -> Dict[str, Any]:
    ts = _ts(ts)
    store = VenueStore(root)
    token = load_duty_token(duty_token_path)
    with store.transaction() as state:
        operator = desk_mod.authenticate_duty(state, store.key(), token, ts)
        return desk_mod.reassign_booking(
            state, booking_id=booking_id, to_club_id=to_club_id, operator=operator, ts=ts,
        )


def audit_swap(root: str | Path, *, booking_id: str, to_club_id: str,
               duty_token_path: str | Path, report_out: str | Path | None = None,
               ts: int | None = None) -> Dict[str, Any]:
    ts = _ts(ts)
    token = load_duty_token(duty_token_path)
    report = swap_equivalence(
        root, booking_id=booking_id, to_club_id=to_club_id,
        duty_token=token, ts=ts,
    )
    if report_out:
        write_json_atomic(report_out, report)
    return report


# ---------------------------------------------------------------------------
# Unified reporting entry: roundtrip / ask / write / deliver
# ---------------------------------------------------------------------------

def roundtrip(root: str | Path, *, channel: str, out: str | Path | None = None,
              ts: int | None = None) -> Dict[str, Any]:
    return perform_roundtrip(VenueStore(root), channel, out, ts=_ts(ts))


def report_ask(root: str | Path, *, witness_path: str | Path, credential_path: str | Path,
               window_id: str, zone_id: str | None, segments_total: int,
               ticket_out: str | Path | None = None, ts: int | None = None) -> Dict[str, Any]:
    ts = _ts(ts)
    store = VenueStore(root)
    witness = load_verified_witness(store, witness_path, ts=ts)
    credential = load_credential(credential_path)
    with store.transaction() as state:
        result = desk_mod.record_intake(
            state, store.key(), credential=credential, window_id=window_id,
            zone_id=zone_id, segments_total=segments_total,
            witness_channel=witness["channel"], ts=ts,
        )
    if ticket_out:
        write_private_json(ticket_out, {
            "schema": "shared-desk-ticket/1",
            "intake_id": result["intake_id"],
            "club_id": result["club_id"],
            "cell_id": result["cell_id"],
            "order_id": result["order_id"],
            "ticket": result["ticket"],
            "note": "private claim stub for the remaining segments; same entry for every club",
        })
        result["ticket_path"] = str(Path(ticket_out))
        result.pop("ticket", None)
    return result


def report_write(root: str | Path, *, ticket_file: str | Path, witness_path: str | Path,
                 index: int, data: str, idempotency_key: str | None = None,
                 ts: int | None = None) -> Dict[str, Any]:
    ts = _ts(ts)
    store = VenueStore(root)
    ticket = load_ticket(ticket_file)
    witness = load_verified_witness(store, witness_path, ts=ts)
    with store.transaction() as state:
        reaped = cab.reap_expired(state.cabinet, ts)
        if reaped:
            state.dirty_cabinet = True
        order = cab.check_ticket(store.key(), state.cabinet, ticket)
        result = cab.apply_segment(
            state.cabinet, order=order, index=index, data=data,
            witness_channel=witness["channel"], idempotency_key=idempotency_key,
            ts=ts, partial_ttl=int(state.config["ttl"]["partial"]),
        )
        state.dirty_cabinet = True
        result["reaped_on_write"] = reaped
        return result


def report_deliver(root: str | Path, *, ticket_file: str | Path, signoff: str,
                   ts: int | None = None) -> Dict[str, Any]:
    ts = _ts(ts)
    store = VenueStore(root)
    ticket = load_ticket(ticket_file)
    with store.transaction() as state:
        reaped = cab.reap_expired(state.cabinet, ts)
        if reaped:
            state.dirty_cabinet = True
        order = cab.check_ticket(store.key(), state.cabinet, ticket)
        result = cab.deliver_order(
            state.cabinet, order=order, signoff=signoff, ts=ts,
            deliveries_dir=store.deliveries_dir,
        )
        state.dirty_cabinet = True
        result["reaped_on_deliver"] = reaped
        return result


def cabinet_reap(root: str | Path, ts: int | None = None) -> Dict[str, Any]:
    ts = _ts(ts)
    store = VenueStore(root)
    with store.transaction() as state:
        reaped = cab.reap_expired(state.cabinet, ts)
        state.dirty_cabinet = True
    return {"ok": True, "now": ts, "now_iso": iso(ts),
            "reaped": reaped, "count": len(reaped)}


def cabinet_basis(root: str | Path, ts: int | None = None) -> Dict[str, Any]:
    ts = _ts(ts)
    store = VenueStore(root)
    with store.read() as state:
        return cab.capacity_basis(state.cabinet, ts)


def clear_cell(root: str | Path, *, cell_id: str, operator: str = "operator",
               ts: int | None = None) -> Dict[str, Any]:
    ts = _ts(ts)
    store = VenueStore(root)
    with store.transaction() as state:
        result = cab.clear_cell(state.cabinet, cell_id=cell_id, operator=operator, ts=ts)
        state.dirty_cabinet = True
        return result


# ---------------------------------------------------------------------------
# Views
# ---------------------------------------------------------------------------

def board(root: str | Path, *, ts: int | None = None, cell_id: str | None = None,
          zone_id: str | None = None) -> Dict[str, Any]:
    ts = _ts(ts)
    store = VenueStore(root)
    with store.read() as state:
        return views.public_board(
            state.config, state.cabinet, state.desk["notices"], ts,
            cell_id=cell_id, zone_id=zone_id,
        )


def notices(root: str | Path) -> Dict[str, Any]:
    store = VenueStore(root)
    with store.read() as state:
        return views.public_notices(state.desk["notices"])


def selfcheck(root: str | Path, *, credential_path: str | Path, ts: int | None = None) -> Dict[str, Any]:
    ts = _ts(ts)
    credential = load_credential(credential_path)
    store = VenueStore(root)
    with store.read() as state:
        return desk_mod.club_self_check(state, store.key(), credential, ts)


def duty_console(root: str | Path, *, duty_token_path: str | Path, ts: int | None = None) -> Dict[str, Any]:
    ts = _ts(ts)
    token = load_duty_token(duty_token_path)
    store = VenueStore(root)
    with store.read() as state:
        operator = desk_mod.authenticate_duty(state, store.key(), token, ts)
        report = desk_mod.duty_console(state, ts)
        report["operator"] = operator
        return report
