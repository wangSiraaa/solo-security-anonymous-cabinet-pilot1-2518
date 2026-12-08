"""The new receiving cabinet: zones, real capacity, committed holds, expiry.

This module is the *handler* side of the shared cabinet.  It deliberately has
no concept of a club or a booking desk: every hold is an opaque ``order_id``
backed by a private HMAC claim ticket.  The club affiliation lives only in
the independent booking desk (``desk.py``).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List

from .clock import iso
from .errors import (
    ConflictError,
    FullError,
    NotFoundError,
    UnauthorizedError,
    ValidationError,
    WitnessMismatchError,
)
from .tokens import sha256_hex, sign_token, verify_token, write_json_atomic

ACTIVE_HOLD_STATES = {"committed", "reserved", "writing", "complete"}
WRITABLE_STATES = {"committed", "reserved", "writing", "complete"}

PUBLIC_STATE_LABELS = {
    "closed": "尚未启用（公告后加开）",
    "empty": "空格可用",
    "committed": "已承诺留位（预约台签约，尚无正文）",
    "reserved": "已预约占位（等待首段）",
    "writing": "补件中（已写若干段，仍缺段）",
    "complete": "片段齐全（等待最终签收）",
    "delivered": "已交付成件（持有已释放，格位可循环）",
    "expired": "预约已过期并回收",
    "abandoned": "半件已逾期并回收",
    "released": "承诺份额已释放",
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _new_order_id(cabinet: Dict[str, Any]) -> str:
    from .tokens import new_ref

    while True:
        oid = new_ref("ORD")
        if oid not in cabinet["orders"]:
            return oid


def append_event(order: Dict[str, Any], state: str, message: str, ts: int) -> None:
    order.setdefault("events", []).append(
        {"at": ts, "time": iso(ts), "state": state, "message": message}
    )


def missing_segments(order: Dict[str, Any]) -> List[int]:
    received = {int(index) for index in order.get("segments", {})}
    return [i for i in range(int(order["segments_total"])) if i not in received]


def get_zone(cabinet: Dict[str, Any], zone_id: str) -> Dict[str, Any]:
    for zone in cabinet["zones"]:
        if zone["zone_id"] == zone_id:
            return zone
    raise NotFoundError("no such zone", zone=zone_id)


def get_cell(cabinet: Dict[str, Any], cell_id: str) -> Dict[str, Any]:
    cell = cabinet["cells"].get(cell_id)
    if cell is None:
        raise NotFoundError("no such cell", cell=cell_id)
    return cell


def _order_for_cell(cabinet: Dict[str, Any], cell: Dict[str, Any]) -> Dict[str, Any] | None:
    ref = cell.get("order_ref")
    if not ref:
        return None
    return cabinet["orders"].get(ref)


def release_cell(cabinet: Dict[str, Any], order: Dict[str, Any], ts: int) -> None:
    cell = cabinet["cells"][order["cell_id"]]
    if cell.get("order_ref") == order["order_id"]:
        cell["order_ref"] = None
        cell["state"] = "empty"
        cell["last_order_ref"] = order["order_id"]
    order["slot_released_at"] = ts
    order["slot_released_iso"] = iso(ts)


# ---------------------------------------------------------------------------
# Expiry / normal reclamation (the one real recycle the task references)
# ---------------------------------------------------------------------------

def reap_expired(cabinet: Dict[str, Any], ts: int) -> List[Dict[str, Any]]:
    """Release only holds whose explicit lifetime has ended."""

    reaped: List[Dict[str, Any]] = []
    for order in list(cabinet["orders"].values()):
        oid = order["order_id"]
        state = order["state"]
        if state in {"committed", "reserved"}:
            deadline = int(order.get("reservation_expires_at") or 0)
            if deadline and ts >= deadline:
                order["state"] = "expired"
                order["reaped_at"] = ts
                order["reaped_iso"] = iso(ts)
                append_event(order, "expired", "time-limited hold expired before first segment", ts)
                release_cell(cabinet, order, ts)
                reaped.append({"order_id": oid, "from_state": state, "cell_id": order["cell_id"]})
        elif state in {"writing", "complete"}:
            deadline = int(order.get("partial_expires_at") or 0)
            if deadline and ts >= deadline:
                previous = state
                order["state"] = "abandoned"
                order["reaped_at"] = ts
                order["reaped_iso"] = iso(ts)
                append_event(order, "abandoned", f"{previous} upload exceeded its half-item deadline", ts)
                release_cell(cabinet, order, ts)
                reaped.append({"order_id": oid, "from_state": previous, "cell_id": order["cell_id"]})
    return reaped


# ---------------------------------------------------------------------------
# Capacity basis — the evidence the new receiving cabinet must provide
# ---------------------------------------------------------------------------

def _deadline_status(order: Dict[str, Any] | None, ts: int) -> Dict[str, Any] | None:
    if order is None or order["state"] not in ACTIVE_HOLD_STATES:
        return None
    if order["state"] in {"writing", "complete"}:
        deadline = int(order.get("partial_expires_at") or 0)
        kind = "half_item"
    else:
        deadline = int(order.get("reservation_expires_at") or 0)
        kind = "first_segment"
    if not deadline:
        return None
    return {
        "deadline_kind": kind,
        "deadline_epoch": deadline,
        "deadline_iso": iso(deadline),
        "seconds_remaining": max(0, deadline - ts),
        "due": ts >= deadline,
    }


def capacity_basis(cabinet: Dict[str, Any], ts: int) -> Dict[str, Any]:
    zones: List[Dict[str, Any]] = []
    for zone in cabinet["zones"]:
        cells = [cabinet["cells"][cid] for cid in zone["cell_ids"]]
        holds: List[Dict[str, Any]] = []
        claimable = 0
        for cell in cells:
            order = _order_for_cell(cabinet, cell)
            if cell["state"] == "empty":
                claimable += 1
            elif (
                cell["state"] == "delivered"
                and order is not None
                and order.get("slot_released_at")
            ):
                claimable += 1  # released finished cell is recyclable
            if order is not None and order["state"] in ACTIVE_HOLD_STATES:
                holds.append(
                    {
                        "cell_id": cell["cell_id"],
                        "order_id": order["order_id"],
                        "state": order["state"],
                        "segments_received": len(order.get("segments", {})),
                        "segments_total": int(order["segments_total"]),
                        "expiry": _deadline_status(order, ts),
                    }
                )
        zones.append(
            {
                "zone_id": zone["zone_id"],
                "name": zone["name"],
                "kind": zone.get("kind", "existing"),
                "opened": bool(zone["enabled"]),
                "configured_capacity": len(cells),
                "claimable_now": claimable if zone["enabled"] else 0,
                "active_holds": holds,
                "active_hold_count": len(holds),
            }
        )
    return {
        "ok": True,
        "now": ts,
        "now_iso": iso(ts),
        "zones": zones,
        "total_configured_cells": sum(len(z["cell_ids"]) for z in cabinet["zones"]),
        "total_claimable_now": sum(z["claimable_now"] for z in zones),
        "total_active_holds": sum(z["active_hold_count"] for z in zones),
    }


def cell_public_row(cabinet: Dict[str, Any], cell: Dict[str, Any], ts: int) -> Dict[str, Any]:
    """Identity-free observable row.  Never contains club/booking/ticket data."""

    order = _order_for_cell(cabinet, cell)
    row: Dict[str, Any] = {
        "cell_id": cell["cell_id"],
        "zone_id": cell["zone_id"],
        "state": cell["state"],
        "label": PUBLIC_STATE_LABELS.get(cell["state"], cell["state"]),
        "occupied": bool(cell.get("order_ref")),
    }
    expiry = _deadline_status(order, ts) if order is not None else None
    if order is not None and order["state"] in ACTIVE_HOLD_STATES:
        received = len(order.get("segments", {}))
        total = int(order["segments_total"])
        row.update(
            {
                "progress": {
                    "segments_received": received,
                    "segments_total": total,
                    "missing_count": total - received,
                },
                "expiry": expiry,
            }
        )
    if cell["state"] == "delivered" and order is not None:
        row.update(
            {
                "delivered": True,
                "hold_released": bool(order.get("slot_released_at")),
                "recyclable_for_new_order": bool(order.get("slot_released_at")),
                "delivered_iso": order.get("delivered_iso"),
            }
        )
    if cell["state"] in {"expired", "abandoned", "released"}:
        row["note"] = "该格最近一次占用已按明确期限回收/释放"
    return row


# ---------------------------------------------------------------------------
# Claim / retain
# ---------------------------------------------------------------------------

def _claimable_cell(cabinet: Dict[str, Any], zone_id: str | None) -> Dict[str, Any] | None:
    zone_ids = [zone_id] if zone_id else [z["zone_id"] for z in cabinet["zones"]]
    for zid in zone_ids:
        zone = get_zone(cabinet, zid)
        if not zone["enabled"]:
            continue
        for cid in zone["cell_ids"]:
            cell = cabinet["cells"][cid]
            if cell["state"] == "empty" and not cell.get("order_ref"):
                return cell
            order = _order_for_cell(cabinet, cell)
            if (
                cell["state"] == "delivered"
                and order is not None
                and order.get("slot_released_at")
            ):
                previous = order
                previous["slot_recycled_at"] = None  # set by caller with ts
                cell["last_order_ref"] = previous["order_id"]
                return cell
    return None


def _new_order_base(cabinet: Dict[str, Any], *, cell_id: str, kind: str,
                    segments_total: int, ts: int, ttl: int) -> Dict[str, Any]:
    oid = _new_order_id(cabinet)
    order = {
        "order_id": oid,
        "cell_id": cell_id,
        "kind": kind,  # "committed" (desk-guaranteed share) or "intake" (ordinary window)
        "state": kind if kind == "committed" else "reserved",
        "segments_total": int(segments_total),
        "segments": {},
        "idempotency_keys": {},
        "ticket_hash": None,
        "bound_channel": None,
        "channel_history": [],
        "created_at": ts,
        "created_iso": iso(ts),
        "reservation_expires_at": ts + int(ttl),
        "reservation_expires_iso": iso(ts + int(ttl)),
        "partial_expires_at": None,
        "delivered_at": None,
        "delivered_iso": None,
        "signoff": None,
        "artifact_path": None,
        "delivered_artifact": None,
        "events": [],
    }
    cabinet["orders"][oid] = order
    return order


def _issue_ticket(key: bytes, order: Dict[str, Any], ts: int) -> str:
    ticket = sign_token({"typ": "sd_ticket", "ord": order["order_id"], "iat": ts}, key)
    order["ticket_hash"] = sha256_hex(ticket)
    return ticket


def retain_commit(
    cabinet: Dict[str, Any],
    key: bytes,
    *,
    zone_id: str,
    cell_id: str,
    segments_total: int,
    ts: int,
    ttl: int,
) -> Dict[str, Any]:
    """Booking desk asks the cabinet to retain a guaranteed share on a cell."""

    zone = get_zone(cabinet, zone_id)
    if not zone["enabled"]:
        raise ConflictError("zone is not open yet", code_override="ZONE_NOT_OPEN", zone=zone_id)
    cell = get_cell(cabinet, cell_id)
    if cell["zone_id"] != zone_id:
        raise ValidationError("cell does not belong to zone", cell=cell_id, zone=zone_id)
    if cell["state"] != "empty" or cell.get("order_ref"):
        raise ConflictError(
            "requested cell is not free for a committed share",
            code_override="CELL_NOT_FREE",
            cell=cell_id,
            state=cell["state"],
        )
    order = _new_order_base(
        cabinet, cell_id=cell_id, kind="committed",
        segments_total=segments_total, ts=ts, ttl=ttl,
    )
    ticket = _issue_ticket(key, order, ts)
    cell["state"] = "committed"
    cell["order_ref"] = order["order_id"]
    append_event(order, "committed", "booking desk retained a guaranteed share (club identity stays in desk)", ts)
    return {
        "order_id": order["order_id"],
        "cell_id": cell_id,
        "zone_id": zone_id,
        "ticket": ticket,
        "expires_at": order["reservation_expires_at"],
        "expires_iso": order["reservation_expires_iso"],
    }


def claim_intake(
    cabinet: Dict[str, Any],
    key: bytes,
    *,
    zone_id: str | None,
    segments_total: int,
    channel: str,
    ts: int,
    ttl: int,
) -> Dict[str, Any]:
    """Ordinary window intake: atomically claim the first claimable cell."""

    cell = _claimable_cell(cabinet, zone_id)
    if cell is None:
        basis = capacity_basis(cabinet, ts)
        raise FullError(
            "no claimable cell for ordinary intake",
            seat_held=False,
            promise="none",
            retry_allowed=True,
            capacity_basis=basis,
        )
    order = _new_order_base(
        cabinet, cell_id=cell["cell_id"], kind="intake",
        segments_total=segments_total, ts=ts, ttl=ttl,
    )
    order["bound_channel"] = channel
    order["channel_history"].append(
        {"at": ts, "time": iso(ts), "event": "reserved-at-intake", "channel": channel}
    )
    ticket = _issue_ticket(key, order, ts)
    cell["state"] = "reserved"
    cell["order_ref"] = order["order_id"]
    if cell.get("last_order_ref") and cell["last_order_ref"] != order["order_id"]:
        previous = cabinet["orders"].get(cell["last_order_ref"])
        if previous is not None:
            previous["slot_recycled_at"] = ts
            append_event(previous, "delivered", "released cell recycled for a new intake order", ts)
    append_event(order, "reserved", "ordinary window intake durably reserved the cell", ts)
    return {
        "order_id": order["order_id"],
        "cell_id": cell["cell_id"],
        "zone_id": cell["zone_id"],
        "ticket": ticket,
        "expires_at": order["reservation_expires_at"],
        "expires_iso": order["reservation_expires_iso"],
        "seat_held": True,
        "promise": "cell_held_until_first_segment_deadline",
    }


def check_ticket(key: bytes, cabinet: Dict[str, Any], ticket: str) -> Dict[str, Any]:
    payload = verify_token(ticket, key, expected_type="sd_ticket")
    order = cabinet["orders"].get(payload["ord"])
    if order is None:
        raise NotFoundError("no such upload order", order_id=payload["ord"])
    if order.get("ticket_hash") != sha256_hex(ticket):
        raise UnauthorizedError("ticket does not match this order", order_id=order["order_id"])
    return order


# ---------------------------------------------------------------------------
# Segment writes
# ---------------------------------------------------------------------------

def _check_deadlines(order: Dict[str, Any], ttl_partial: int, ts: int) -> None:
    if order["state"] in {"committed", "reserved"}:
        deadline = int(order.get("reservation_expires_at") or 0)
        if deadline and ts >= deadline:
            order["state"] = "expired"
            order["reaped_at"] = ts
            append_event(order, "expired", "hold expired before first segment", ts)
            raise ConflictError(
                "hold has expired before the first segment",
                code_override="HOLD_EXPIRED",
                order_id=order["order_id"],
            )
    if order["state"] in {"writing", "complete"}:
        deadline = int(order.get("partial_expires_at") or 0)
        if deadline and ts >= deadline:
            order["state"] = "abandoned"
            order["reaped_at"] = ts
            append_event(order, "abandoned", "half upload exceeded its deadline", ts)
            raise ConflictError(
                "half upload has exceeded its deadline",
                code_override="UPLOAD_EXPIRED",
                order_id=order["order_id"],
            )


def apply_segment(
    cabinet: Dict[str, Any],
    *,
    order: Dict[str, Any],
    index: int,
    data: str,
    witness_channel: str,
    idempotency_key: str | None,
    ts: int,
    partial_ttl: int,
) -> Dict[str, Any]:
    if order["state"] in {"expired", "abandoned", "released"}:
        raise ConflictError("order is closed", order_id=order["order_id"], state=order["state"])
    if order["state"] == "delivered":
        raise ConflictError("order is already delivered", order_id=order["order_id"])
    _check_deadlines(order, partial_ttl, ts)

    bound = order.get("bound_channel")
    if bound is None:
        order["bound_channel"] = witness_channel
        order["channel_history"].append(
            {"at": ts, "time": iso(ts), "event": "bound-on-first-segment", "channel": witness_channel}
        )
    elif bound != witness_channel:
        raise WitnessMismatchError(
            "body witness is for a different channel than the bound one",
            order_id=order["order_id"],
            bound_channel=bound,
            witness_channel=witness_channel,
        )

    total = int(order["segments_total"])
    if not 0 <= int(index) < total:
        raise ValidationError("segment index outside declared range", index=index, segments_total=total)

    digest = sha256_hex(data)
    idem = order.setdefault("idempotency_keys", {})
    if idempotency_key:
        prior = idem.get(idempotency_key)
        if prior and (prior.get("index") != int(index) or prior.get("sha256") != digest):
            raise ConflictError(
                "idempotency key reused with a different segment or body",
                code_override="IDEMPOTENCY_KEY_REUSED",
            )

    segment = order["segments"].get(str(index))
    duplicate = False
    if segment is not None:
        if segment.get("sha256") != digest:
            raise ConflictError(
                "same segment index already contains different content; refusing overwrite",
                code_override="SEGMENT_CONFLICT",
                order_id=order["order_id"],
                index=index,
                existing_sha256=segment.get("sha256"),
                incoming_sha256=digest,
            )
        duplicate = True
    else:
        order["segments"][str(index)] = {
            "index": int(index),
            "data": data,
            "sha256": digest,
            "received_at": ts,
            "received_iso": iso(ts),
            "idempotency_key": idempotency_key,
        }
        if idempotency_key:
            idem[idempotency_key] = {"index": int(index), "sha256": digest, "received_at": ts}
        if order["state"] in {"committed", "reserved"}:
            order["state"] = "writing"
            order["partial_expires_at"] = ts + int(partial_ttl)
            order["partial_expires_iso"] = iso(order["partial_expires_at"])
            append_event(order, "writing", "first durable segment written; half-item now holds the cell", ts)
        if len(order["segments"]) == total:
            order["state"] = "complete"
            order["completed_at"] = ts
            order["completed_iso"] = iso(ts)
            append_event(order, "complete", "all segments present; awaiting final sign-off", ts)

    cell = cabinet["cells"][order["cell_id"]]
    cell["state"] = order["state"]
    missing = missing_segments(order)
    return {
        "ok": True,
        "duplicate": duplicate,
        "order_id": order["order_id"],
        "cell_id": order["cell_id"],
        "index": int(index),
        "state": order["state"],
        "segments_received": len(order["segments"]),
        "segments_total": total,
        "missing_count": len(missing),
        "missing_indexes": missing,
    }


# ---------------------------------------------------------------------------
# Delivery
# ---------------------------------------------------------------------------

def deliver_order(
    cabinet: Dict[str, Any],
    *,
    order: Dict[str, Any],
    signoff: str,
    ts: int,
    deliveries_dir: Path,
) -> Dict[str, Any]:
    if not signoff or not signoff.strip():
        raise ValidationError("a final sign-off text is required")
    if order["state"] == "delivered":
        return {
            "ok": True,
            "duplicate_delivery": True,
            "order_id": order["order_id"],
            "cell_id": order["cell_id"],
            "artifact_path": order.get("artifact_path"),
            "artifact": order.get("delivered_artifact"),
        }
    if order["state"] not in ACTIVE_HOLD_STATES:
        raise ConflictError("order is closed and cannot be delivered", code_override="ORDER_NOT_DELIVERABLE")
    missing = missing_segments(order)
    if missing or order["state"] != "complete":
        raise ConflictError(
            "cannot deliver until every segment is present",
            code_override="INCOMPLETE_PACKAGE",
            missing_indexes=missing,
            state=order["state"],
        )

    segments = [order["segments"][str(i)]["data"] for i in range(int(order["segments_total"]))]
    assembled = "".join(segments)
    artifact = {
        "schema": "shared-desk-delivery/1",
        "order_id": order["order_id"],
        "cell_id": order["cell_id"],
        "delivered_at": ts,
        "delivered_iso": iso(ts),
        "segments": segments,
        "assembled": assembled,
        "sha256": sha256_hex(assembled),
        "signoff": {"text": signoff.strip(), "at": ts, "time": iso(ts)},
    }
    deliveries_dir.mkdir(parents=True, exist_ok=True)
    json_path = deliveries_dir / f"{order['order_id']}.json"
    text_path = deliveries_dir / f"{order['order_id']}.txt"
    write_json_atomic(json_path, artifact)
    text_path.write_text(assembled + "\n", encoding="utf-8")
    text_path.chmod(0o600)

    order["state"] = "delivered"
    order["delivered_at"] = ts
    order["delivered_iso"] = iso(ts)
    order["slot_released_at"] = ts
    order["slot_released_iso"] = iso(ts)
    order["package_sha256"] = artifact["sha256"]
    order["signoff"] = artifact["signoff"]
    order["artifact_path"] = str(json_path)
    order["text_artifact_path"] = str(text_path)
    order["delivered_artifact"] = artifact
    append_event(order, "delivered", f"final sign-off: {signoff.strip()}", ts)
    cell = cabinet["cells"][order["cell_id"]]
    cell["state"] = "delivered"
    cell["hold_released_at"] = ts
    return {
        "ok": True,
        "duplicate_delivery": False,
        "order_id": order["order_id"],
        "cell_id": order["cell_id"],
        "state": "delivered",
        "artifact_path": str(json_path),
        "text_artifact_path": str(text_path),
        "artifact": artifact,
    }


def clear_cell(cabinet: Dict[str, Any], *, cell_id: str, operator: str, ts: int) -> Dict[str, Any]:
    cell = get_cell(cabinet, cell_id)
    ref = cell.get("order_ref")
    if not ref:
        return {"ok": True, "already_empty": True, "cell_id": cell_id}
    order = cabinet["orders"].get(ref)
    if order is None:
        cell["order_ref"] = None
        cell["state"] = "empty"
        return {"ok": True, "already_empty": False, "cell_id": cell_id, "cleared_order": ref}
    if order["state"] not in {"delivered", "expired", "abandoned", "released"}:
        raise ConflictError(
            "cell cannot be cleared while it holds a commitment or written half-item",
            code_override="CELL_NOT_RELEASABLE",
            cell=cell_id,
            order_id=ref,
            order_state=order["state"],
            missing_indexes=missing_segments(order),
        )
    release_cell(cabinet, order, ts)
    cell["cleared_at"] = ts
    cell["cleared_by"] = operator or "operator"
    return {"ok": True, "already_empty": False, "cell_id": cell_id, "cleared_order": ref,
            "order_state": order["state"], "operator": operator}
