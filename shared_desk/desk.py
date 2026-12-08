"""Independent booking desk: eligibility, per-session guarantees, public windows.

The desk is the *only* place where club identity is joined to a cabinet cell
order.  It signs real bookings, retains/releases shares through the cabinet,
records ordinary window intakes, and produces the two private/honest views
(club self-check and inner duty console).  The public projection lives in
``views.py`` and never reads the club mapping.
"""

from __future__ import annotations

from typing import Any, Dict, List

from . import cabinet as cab
from .clock import iso
from .errors import (
    ClubNotEligibleError,
    ConflictError,
    NotFoundError,
    UnauthorizedError,
    WindowClosedError,
    CutoffPassedError,
)
from .tokens import new_ref, sha256_hex, verify_token
from .store import VenueState

CREDENTIAL_TTL_SECONDS = 12 * 3600
DUTY_TOKEN_TTL_SECONDS = 12 * 3600


# ---------------------------------------------------------------------------
# Clubs and duty credentials
# ---------------------------------------------------------------------------

def register_club(
    state: VenueState,
    key: bytes,
    *,
    club_id: str,
    name: str,
    eligible: bool,
    eligibility_basis: str,
    ts: int,
) -> Dict[str, Any]:
    if not club_id or not name:
        from .errors import ValidationError

        raise ValidationError("club_id and name are required")
    if club_id in state.desk["clubs"]:
        raise ConflictError("club already registered", club_id=club_id)
    token = sign_club_token(key, club_id, ts)
    state.desk["clubs"][club_id] = {
        "club_id": club_id,
        "name": name,
        "synthetic": True,
        "registered_at": ts,
        "registered_iso": iso(ts),
        "eligible": bool(eligible),
        "eligibility": {
            "eligible": bool(eligible),
            "basis": eligibility_basis,
            "checked_at": ts,
            "checked_iso": iso(ts),
        },
    }
    state.dirty_desk = True
    return {
        "schema": "shared-desk-club-credential/1",
        "club_id": club_id,
        "name": name,
        "club_token": token,
        "issued_at": ts,
        "note": "private club credential; the shared reporting entry authorizes by this token, never by command or channel name",
    }


def sign_club_token(key: bytes, club_id: str, ts: int) -> str:
    from .tokens import sign_token

    return sign_token(
        {"typ": "sd_club", "club": club_id, "iat": ts, "exp": ts + CREDENTIAL_TTL_SECONDS},
        key,
    )


def authenticate_club(state: VenueState, key: bytes, credential: Dict[str, Any] | str,
                      ts: int) -> Dict[str, Any]:
    token = credential["club_token"] if isinstance(credential, dict) else credential
    payload = verify_token(token, key, expected_type="sd_club", ts=ts)
    club_id = payload["club"]
    club = state.desk["clubs"].get(club_id)
    if club is None:
        raise UnauthorizedError("unknown club credential", club_id=club_id)
    if not club.get("eligible"):
        raise ClubNotEligibleError(
            "club is not eligible for this session",
            club_id=club_id,
            basis=club.get("eligibility", {}).get("basis"),
        )
    return club


def grant_duty(state: VenueState, key: bytes, *, operator: str, ts: int) -> Dict[str, Any]:
    if not operator:
        from .errors import ValidationError

        raise ValidationError("duty operator name is required")
    token = sign_duty_token(key, operator, ts)
    state.desk["duty_operators"][operator] = {"granted_at": ts, "granted_iso": iso(ts)}
    state.dirty_desk = True
    return {
        "schema": "shared-desk-duty-token/1",
        "role": "inner-duty",
        "operator": operator,
        "duty_token": token,
        "issued_at": ts,
        "note": "inner field duty only; this token opens the joined operator console",
    }


def sign_duty_token(key: bytes, operator: str, ts: int) -> str:
    from .tokens import sign_token

    return sign_token(
        {"typ": "sd_duty", "operator": operator, "iat": ts,
         "exp": ts + DUTY_TOKEN_TTL_SECONDS},
        key,
    )


def authenticate_duty(state: VenueState, key: bytes, token: str, ts: int) -> str:
    payload = verify_token(token, key, expected_type="sd_duty", ts=ts)
    operator = payload["operator"]
    if operator not in state.desk.get("duty_operators", {}):
        raise UnauthorizedError("duty operator not registered", operator=operator)
    return operator


# ---------------------------------------------------------------------------
# Public notices / announcement windows
# ---------------------------------------------------------------------------

def publish_notice(
    state: VenueState,
    *,
    notice_id: str,
    title: str,
    text: str,
    ts: int,
    open_late_cell: bool = True,
) -> Dict[str, Any]:
    if any(n["notice_id"] == notice_id for n in state.desk["notices"]):
        raise ConflictError("notice id already published", notice_id=notice_id)
    config = state.config
    notice = {
        "notice_id": notice_id,
        "seq": len(state.desk["notices"]) + 1,
        "kind": "opening",
        "title": title,
        "text": text,
        "published_at": ts,
        "published_iso": iso(ts),
        "public_facts": {
            "session_id": config["session_id"],
            "cutoff_epoch": config["cutoff_epoch"],
            "cutoff_iso": iso(config["cutoff_epoch"]),
            "windows": config["windows"],
            "zones": [
                {
                    "zone_id": z["zone_id"],
                    "name": z["name"],
                    "cell_count": len(z["cell_ids"]),
                    "kind": z.get("kind", "existing"),
                }
                for z in config["zones"]
            ],
            "privacy_boundary": (
                "公告只给匿名格况、容量与窗口；格位与社团的对应仅由预约台与内场值班掌握"
            ),
        },
    }
    state.desk["notices"].append(notice)
    state.dirty_desk = True

    opened_cells: List[str] = []
    if open_late_cell:
        for zone in state.cabinet["zones"]:
            if zone.get("kind") == "late" and not zone["enabled"]:
                zone["enabled"] = True
                for cell_id in zone["cell_ids"]:
                    cell = state.cabinet["cells"][cell_id]
                    if cell["state"] == "closed":
                        cell["state"] = "empty"
                        cell["opened_at"] = ts
                        opened_cells.append(cell_id)
        state.dirty_cabinet = True
    return {"ok": True, "notice": notice, "late_cells_opened": opened_cells}


def add_bulletin(state: VenueState, *, notice_id: str, title: str, text: str,
                 ts: int) -> Dict[str, Any]:
    if any(n["notice_id"] == notice_id for n in state.desk["notices"]):
        raise ConflictError("notice id already published", notice_id=notice_id)
    notice = {
        "notice_id": notice_id,
        "seq": len(state.desk["notices"]) + 1,
        "kind": "bulletin",
        "title": title,
        "text": text,
        "published_at": ts,
        "published_iso": iso(ts),
        "public_facts": {"session_id": state.config["session_id"], "cutoff_epoch": state.config["cutoff_epoch"]},
    }
    state.desk["notices"].append(notice)
    state.dirty_desk = True
    return {"ok": True, "notice": notice}


def intake_window_map(config: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    windows: Dict[str, Dict[str, Any]] = {}
    for spec in config["windows"].get("intake", []):
        windows[spec["id"]] = spec
    late = config["windows"].get("late")
    if late:
        windows[late["id"]] = late
    return windows


def check_intake_window(config: Dict[str, Any], window_id: str, ts: int) -> Dict[str, Any]:
    windows = intake_window_map(config)
    spec = windows.get(window_id)
    if spec is None:
        raise NotFoundError("no such intake window", window=window_id,
                             available=sorted(windows.keys()))
    if ts < int(spec["open"]):
        raise WindowClosedError(
            "window has not opened yet", window=window_id,
            open_epoch=spec["open"], open_iso=iso(spec["open"]), now=ts,
        )
    if ts > int(spec["close"]):
        raise WindowClosedError(
            "window has closed", window=window_id,
            close_epoch=spec["close"], close_iso=iso(spec["close"]), now=ts,
        )
    cutoff = int(config["cutoff_epoch"])
    if ts > cutoff:
        raise CutoffPassedError("session cutoff has passed", cutoff_epoch=cutoff, now=ts)
    return spec


def check_booking_window(config: Dict[str, Any], ts: int) -> Dict[str, Any]:
    spec = config["windows"]["booking"]
    if ts < int(spec["open"]) or ts > int(spec["close"]):
        raise WindowClosedError(
            "guaranteed-booking notice window is closed",
            window=spec["id"], open_epoch=spec["open"], close_epoch=spec["close"], now=ts,
        )
    return spec


# ---------------------------------------------------------------------------
# Bookings: sign, retain, release, independent affiliation change
# ---------------------------------------------------------------------------

def sign_booking(
    state: VenueState,
    key: bytes,
    *,
    credential: Dict[str, Any],
    session_id: str,
    zone_id: str,
    cell_id: str | None,
    segments_total: int,
    ts: int,
) -> Dict[str, Any]:
    club = authenticate_club(state, key, credential, ts)
    config = state.config
    if session_id != config["session_id"]:
        raise NotFoundError("unknown session", session=session_id,
                            current=config["session_id"])
    check_booking_window(config, ts)

    existing = [
        b for b in state.desk["bookings"].values()
        if b["club_id"] == club["club_id"]
        and b["session_id"] == session_id
        and b["state"] == "signed"
    ]
    if existing:
        raise ConflictError(
            "club already holds a signed guaranteed share for this session",
            code_override="CLUB_ALREADY_BOOKED",
            booking_id=existing[0]["booking_id"],
        )
    active_bookings = [b for b in state.desk["bookings"].values()
                       if b["session_id"] == session_id and b["state"] == "signed"]
    max_shares = int(config.get("guarantee", {}).get("max_signed_bookings", 2))
    if len(active_bookings) >= max_shares:
        from .errors import FullError

        raise FullError("per-session guarantee quota is fully signed",
                        quota=max_shares, signed=len(active_bookings))

    if cell_id is None:
        zone = cab.get_zone(state.cabinet, zone_id)
        cell_id = next((cid for cid in zone["cell_ids"]
                        if state.cabinet["cells"][cid]["state"] == "empty"), None)
        if cell_id is None:
            raise FullError("no free existing cell for the guaranteed share", zone=zone_id)

    retained = cab.retain_commit(
        state.cabinet, key,
        zone_id=zone_id, cell_id=cell_id,
        segments_total=segments_total, ts=ts,
        ttl=int(config["ttl"]["commit"]),
    )
    state.dirty_cabinet = True

    booking_id = new_ref("BK")
    booking = {
        "booking_id": booking_id,
        "session_id": session_id,
        "club_id": club["club_id"],
        "club_name": club["name"],
        "zone_id": zone_id,
        "cell_id": cell_id,
        "order_id": retained["order_id"],
        "segments_total": int(segments_total),
        "state": "signed",
        "guarantee": "per_club_per_session_one_share",
        "share_retained": True,
        "signed_at": ts,
        "signed_iso": iso(ts),
        "reassignments": [],
    }
    state.desk["bookings"][booking_id] = booking
    state.desk.setdefault("events", []).append(
        {"at": ts, "time": iso(ts), "kind": "booking_signed",
         "booking_id": booking_id, "club_id": club["club_id"],
         "zone": zone_id, "cell": cell_id}
    )
    state.dirty_desk = True

    return {
        "ok": True,
        "status": "booking_signed_and_share_retained",
        "booking_id": booking_id,
        "club_id": club["club_id"],
        "club_name": club["name"],
        "session_id": session_id,
        "zone_id": zone_id,
        "cell_id": cell_id,
        "order_id": retained["order_id"],
        "segments_total": int(segments_total),
        "ticket": retained["ticket"],
        "hold_expires_at": retained["expires_at"],
        "hold_expires_iso": retained["expires_iso"],
        "signed_at": ts,
        "signed_iso": iso(ts),
        "privacy": "club<->cell mapping is stored in the booking desk only; the public board never shows it",
    }


def record_intake(
    state: VenueState,
    key: bytes,
    *,
    credential: Dict[str, Any],
    window_id: str,
    zone_id: str | None,
    segments_total: int,
    witness_channel: str,
    ts: int,
) -> Dict[str, Any]:
    club = authenticate_club(state, key, credential, ts)
    window = check_intake_window(state.config, window_id, ts)
    target_zone = zone_id or window["zone"]
    if zone_id is not None and zone_id != window["zone"]:
        raise ConflictError(
            "the approved window does not serve the requested zone",
            code_override="WINDOW_ZONE_MISMATCH",
            window=window_id, window_zone=window["zone"], requested_zone=zone_id,
        )

    reaped = cab.reap_expired(state.cabinet, ts)
    claimed = cab.claim_intake(
        state.cabinet, key,
        zone_id=target_zone, segments_total=segments_total,
        channel=witness_channel, ts=ts,
        ttl=int(state.config["ttl"]["reservation"]),
    )
    state.dirty_cabinet = True

    intake_id = new_ref("INT")
    intake = {
        "intake_id": intake_id,
        "session_id": state.config["session_id"],
        "club_id": club["club_id"],
        "club_name": club["name"],
        "window_id": window_id,
        "zone_id": claimed["zone_id"],
        "cell_id": claimed["cell_id"],
        "order_id": claimed["order_id"],
        "segments_total": int(segments_total),
        "state": "accepted",
        "accepted_at": ts,
        "accepted_iso": iso(ts),
    }
    state.desk["intakes"][intake_id] = intake
    state.desk.setdefault("events", []).append(
        {"at": ts, "time": iso(ts), "kind": "ordinary_intake",
         "intake_id": intake_id, "club_id": club["club_id"],
         "window": window_id, "cell": claimed["cell_id"]}
    )
    state.dirty_desk = True
    return {
        "ok": True,
        "status": "ordinary_intake_accepted",
        "intake_id": intake_id,
        "club_id": club["club_id"],
        "club_name": club["name"],
        "window_id": window_id,
        "cell_id": claimed["cell_id"],
        "zone_id": claimed["zone_id"],
        "order_id": claimed["order_id"],
        "ticket": claimed["ticket"],
        "seat_held": True,
        "hold_expires_at": claimed["expires_at"],
        "hold_expires_iso": claimed["expires_iso"],
        "accepted_at": ts,
        "accepted_iso": iso(ts),
        "reaped_before_claim": reaped,
    }


def release_booking(
    state: VenueState,
    *,
    booking_id: str,
    ts: int,
    actor_club: Dict[str, Any] | None = None,
    duty_operator: str | None = None,
) -> Dict[str, Any]:
    booking = state.desk["bookings"].get(booking_id)
    if booking is None:
        raise NotFoundError("no such booking", booking_id=booking_id)
    if actor_club is not None and actor_club["club_id"] != booking["club_id"]:
        raise UnauthorizedError("only the booking club or inner duty may release the share")
    if booking["state"] != "signed":
        raise ConflictError("booking is not in signed state", booking_id=booking_id, state=booking["state"])
    order = state.cabinet["orders"].get(booking["order_id"])
    if order is None:
        raise NotFoundError("cabinet order missing", order_id=booking["order_id"])
    if order["state"] != "committed":
        raise ConflictError(
            "a share with a body or half-item cannot be released directly; it must run its explicit deadline and reap",
            code_override="SHARE_NOT_RELEASABLE",
            order_state=order["state"],
            missing_indexes=cab.missing_segments(order),
        )
    cab.release_cell(state.cabinet, order, ts)
    order["state"] = "released"
    cab.append_event(order, "released",
                     f"booking share released by {duty_operator or 'club itself'}", ts)
    booking["state"] = "released"
    booking["released_at"] = ts
    booking["released_iso"] = iso(ts)
    state.dirty_cabinet = True
    state.dirty_desk = True
    return {"ok": True, "booking_id": booking_id, "cell_id": booking["cell_id"],
            "state": "released", "released_by": duty_operator or booking["club_id"]}


def reassign_booking(
    state: VenueState,
    *,
    booking_id: str,
    to_club_id: str,
    operator: str,
    ts: int,
    reason: str = "affiliation-only verification mutation; cabinet state untouched",
) -> Dict[str, Any]:
    """Independently change the confidential club affiliation of a seat.

    This writes ONLY ``desk.json``.  The cabinet file is never opened for
    writing here, which is what makes the public-state equivalence test exact.
    """

    booking = state.desk["bookings"].get(booking_id)
    if booking is None:
        raise NotFoundError("no such booking", booking_id=booking_id)
    target = state.desk["clubs"].get(to_club_id)
    if target is None:
        raise NotFoundError("no such club", club_id=to_club_id)
    if not target.get("eligible"):
        raise ClubNotEligibleError("target club is not eligible", club_id=to_club_id)
    old_club = booking["club_id"]
    record = {
        "at": ts,
        "time": iso(ts),
        "operator": operator,
        "booking_id": booking_id,
        "from_club": old_club,
        "to_club": to_club_id,
        "reason": reason,
    }
    booking["club_id"] = to_club_id
    booking["club_name"] = target["name"]
    booking.setdefault("reassignments", []).append(record)
    state.desk.setdefault("reassignments", []).append(record)
    state.dirty_desk = True
    return {"ok": True, "reassignment": record, "cabinet_modified": False}


# ---------------------------------------------------------------------------
# Honest private views
# ---------------------------------------------------------------------------

def _submission_self_view(link: Dict[str, Any], order: Dict[str, Any] | None,
                          ts: int, kind: str) -> Dict[str, Any]:
    if order is None:
        return {"link_id": link.get("booking_id") or link.get("intake_id"),
                "kind": kind, "cell_id": link.get("cell_id"),
                "state": "cabinet_order_missing"}
    missing = cab.missing_segments(order)
    view: Dict[str, Any] = {
        "kind": kind,
        "link_id": link.get("booking_id") or link.get("intake_id"),
        "session_id": link.get("session_id"),
        "zone_id": order.get("zone_id") if "zone_id" in order else link.get("zone_id"),
        "cell_id": order["cell_id"],
        "order_state": order["state"],
        "segments_received": len(order.get("segments", {})),
        "segments_total": int(order["segments_total"]),
        "missing_indexes": missing,
        "created_iso": order.get("created_iso"),
        "reservation_expires_iso": order.get("reservation_expires_iso"),
        "partial_expires_iso": order.get("partial_expires_iso"),
        "delivered_iso": order.get("delivered_iso"),
        "signoff": (order.get("signoff") or {}).get("text"),
    }
    if order["state"] in {"committed", "reserved"}:
        view["next_action"] = f"用同一上报入口写入第 {missing[0] if missing else 0} 段"
        view["can_submit"] = ts < int(order.get("reservation_expires_at") or 0)
    elif order["state"] == "writing":
        view["next_action"] = f"在半件期限前补写缺失段 {missing}"
        view["can_submit"] = ts < int(order.get("partial_expires_at") or 0)
    elif order["state"] == "complete":
        view["next_action"] = "片段齐全，执行 deliver 最终签收"
        view["can_submit"] = True
    elif order["state"] == "delivered":
        view["next_action"] = "已成件交付；持有关系已释放"
        artifact = order.get("delivered_artifact") or {}
        view["assembled"] = artifact.get("assembled")
        view["package_sha256"] = order.get("package_sha256")
        view["can_submit"] = False
    else:
        view["next_action"] = "该格已按期限回收；如需上报请在新窗口重新办理"
        view["can_submit"] = False
    return view


def club_self_check(state: VenueState, key: bytes, credential: Dict[str, Any],
                     ts: int) -> Dict[str, Any]:
    club = authenticate_club(state, key, credential, ts)
    results: List[Dict[str, Any]] = []
    for booking in state.desk["bookings"].values():
        if booking["club_id"] != club["club_id"]:
            continue
        order = state.cabinet["orders"].get(booking["order_id"])
        results.append(_submission_self_view(booking, order, ts, "signed_booking"))
    for intake in state.desk["intakes"].values():
        if intake["club_id"] != club["club_id"]:
            continue
        order = state.cabinet["orders"].get(intake["order_id"])
        results.append(_submission_self_view(intake, order, ts, "ordinary_intake"))
    return {
        "ok": True,
        "view": "club-self-check",
        "now": ts,
        "now_iso": iso(ts),
        "club": {"club_id": club["club_id"], "name": club["name"],
                 "eligible": club["eligible"]},
        "promise": "这里只返回本社团自己提交的诚实结果；其他社团的补件归属不在此列",
        "submissions": results,
    }


def duty_console(state: VenueState, ts: int) -> Dict[str, Any]:
    """Inner-field-only joined view: the one layer allowed to name the owner."""

    rows: List[Dict[str, Any]] = []
    links = [("signed_booking", b) for b in state.desk["bookings"].values()]
    links += [("ordinary_intake", i) for i in state.desk["intakes"].values()]
    for kind, link in links:
        order = state.cabinet["orders"].get(link["order_id"])
        club = state.desk["clubs"].get(link["club_id"], {})
        row: Dict[str, Any] = {
            "kind": kind,
            "link_id": link.get("booking_id") or link.get("intake_id"),
            "club_id": link["club_id"],
            "club_name": club.get("name"),
            "zone_id": link.get("zone_id"),
            "cell_id": link.get("cell_id"),
            "order_id": link["order_id"],
            "window_id": link.get("window_id"),
        }
        if order is not None:
            row.update({
                "order_state": order["state"],
                "segments_received": len(order.get("segments", {})),
                "segments_total": int(order["segments_total"]),
                "missing_indexes": cab.missing_segments(order),
                "bound_channel": order.get("bound_channel"),
                "partial_expires_iso": order.get("partial_expires_iso"),
                "reservation_expires_iso": order.get("reservation_expires_iso"),
                "events": order.get("events", []),
            })
        rows.append(row)
    return {
        "ok": True,
        "view": "inner-duty-console",
        "now": ts,
        "now_iso": iso(ts),
        "classification": "INNER FIELD DUTY ONLY — contains confidential club<->cell attribution",
        "capacity_basis": cab.capacity_basis(state.cabinet, ts),
        "attributions": rows,
        "reassignments": state.desk.get("reassignments", []),
    }
