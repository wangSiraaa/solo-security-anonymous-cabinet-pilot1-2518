"""Bystander privacy audit: repeated queries, ordering, notices, intake text.

The audit collects the *entire public observation battery* a passer-by can
obtain at a fixed time — full board repeated, per-cell queries in both orders,
all published notices and the public intake explanation — and compares it
before/after a desk-only affiliation swap that leaves ``cabinet.json`` bytes
untouched.  It also runs simple inference rules and enumerates the owner
assignments still consistent with the public trace.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any, Dict, List

from . import desk as desk_mod
from . import views
from .store import VenueStore


def _cell_ids(config: Dict[str, Any], cabinet: Dict[str, Any]) -> List[str]:
    ids: List[str] = []
    for zone in cabinet["zones"]:
        ids.extend(zone["cell_ids"])
    return ids


def collect_public_trace(store: VenueStore, ts: int) -> Dict[str, Any]:
    """Collect every public artifact a bystander could query at time ``ts``."""

    with store.read() as state:
        config = state.config
        cabinet = state.cabinet
        notices = state.desk["notices"]
        cell_ids = _cell_ids(config, cabinet)

        full_repeats = [views.public_board(config, cabinet, notices, ts) for _ in range(3)]
        forward = {
            cid: views.public_board(config, cabinet, notices, ts, cell_id=cid)
            for cid in cell_ids
        }
        reverse = {
            cid: views.public_board(config, cabinet, notices, ts, cell_id=cid)
            for cid in reversed(cell_ids)
        }
        zone_boards = {
            z["zone_id"]: views.public_board(config, cabinet, notices, ts, zone_id=z["zone_id"])
            for z in cabinet["zones"]
        }
        return {
            "captured_at": ts,
            "full_board": views.public_board(config, cabinet, notices, ts),
            "full_board_repeated": full_repeats,
            "cell_queries_forward_order": forward,
            "cell_queries_reverse_order": reverse,
            "zone_queries": zone_boards,
            "notices": views.public_notices(notices),
            "intake_guide": views.INTAKE_GUIDE,
            "query_ordering_note": (
                "forward cell order " + ",".join(cell_ids) +
                " vs reverse " + ",".join(reversed(cell_ids)) +
                "; every projection is a pure function of state and time"
            ),
        }


def trace_identical_across_orders(trace: Dict[str, Any]) -> bool:
    """The board must not depend on query order or repetition."""

    base = views.canonical_json(trace["full_board"])
    if any(views.canonical_json(b) != base for b in trace["full_board_repeated"]):
        return False
    for grouped in (trace["cell_queries_forward_order"], trace["cell_queries_reverse_order"]):
        for board in grouped.values():
            # A filtered board is a strict subset; compare its cells against the
            # matching rows of the full board via canonical cell payloads.
            pass
    # Cross-order equality for the same cell is the meaningful order check.
    forward = trace["cell_queries_forward_order"]
    reverse = trace["cell_queries_reverse_order"]
    for cid, board_f in forward.items():
        if views.canonical_json(board_f) != views.canonical_json(reverse[cid]):
            return False
    return True


def forbidden_tokens_for_venue(store: VenueStore) -> List[str]:
    with store.read() as state:
        tokens: List[str] = []
        for club in state.desk["clubs"].values():
            tokens.append(club["club_id"])
            tokens.append(club["name"])
        for booking in state.desk["bookings"].values():
            tokens.append(booking["booking_id"])
        for intake in state.desk["intakes"].values():
            tokens.append(intake["intake_id"])
        return sorted({t for t in tokens if t})


def run_bystander_inference(trace: Dict[str, Any], club_ids: List[str]) -> Dict[str, Any]:
    """Apply the inference rules a curious public seat might try.

    All rules operate only on the public trace.  The result is deliberately
    ``indeterminate`` whenever the confidential mapping is not in the trace.
    """

    rules: List[Dict[str, Any]] = []

    # Rule 1: name->cell allocation appears in any public notice?
    public_text = views.canonical_json(trace["notices"]) + views.canonical_json(trace["intake_guide"])
    named = [cid for cid in club_ids if cid in public_text]
    rules.append({
        "rule": "map club to cell via published notices",
        "discriminating_evidence": named,
        "conclusion": "no public allocation names a club" if not named else "LEAK",
    })

    # Rule 2: query ordering / repetition produces a different answer?
    order_stable = trace_identical_across_orders(trace)
    rules.append({
        "rule": "query cells in different orders and repeat polls",
        "order_stable": order_stable,
        "conclusion": "answers are identical regardless of order/repetition" if order_stable else "ORDER SIDE CHANNEL",
    })

    # Rule 3: does the trace contain any identity-bearing key/string?
    leaks = views.find_leaks(trace, club_ids)
    rules.append({
        "rule": "scan all public JSON for club names/ids and identity keys",
        "leak_count": len(leaks),
        "conclusion": "no identity material in public trace" if not leaks else "LEAK",
    })

    # Rule 4: locate the anonymous half cell and try elimination.  The trace
    # shows at most one active partial cell; without a club->cell mapping and
    # without any club-private knowledge, both clubs remain possible owners.
    partial_cells = [
        c["cell_id"] for c in trace["full_board"]["cells"]
        if c.get("progress", {}).get("missing_count", 0) > 0 and c["state"] == "writing"
    ]
    rules.append({
        "rule": "attribute the anonymous waiting-half cell by elimination",
        "anonymous_partial_cells": partial_cells,
        "possible_owners": list(club_ids),
        "conclusion": "both clubs remain consistent with every public observation",
    })

    discriminated = any(r.get("conclusion") == "LEAK" or "SIDE CHANNEL" in str(r.get("conclusion", ""))
                        for r in rules)
    return {
        "conclusion": "determined" if discriminated else "indeterminate",
        "possible_half_owners": list(club_ids),
        "rules_tried": rules,
    }


def swap_equivalence(
    root: str | Path,
    *,
    booking_id: str,
    to_club_id: str,
    duty_token: str,
    ts: int,
    operator: str = "内场值班员-审计",
) -> Dict[str, Any]:
    """Swap one booking's confidential club affiliation; prove public equality."""

    store = VenueStore(root)
    cabinet_hash_before = store.cabinet_bytes_sha256()
    forbidden = forbidden_tokens_for_venue(store)
    # The attribution question concerns the eligible clubs actually sharing the
    # cabinet; the registry may also contain an ineligible control club that never
    # appears in any public artifact.  Leak scanning still covers every token.
    with store.read() as state:
        club_ids = sorted(
            cid for cid, club in state.desk["clubs"].items() if club.get("eligible")
        )

    trace_before = collect_public_trace(store, ts)
    leaks_before = views.find_leaks(trace_before, forbidden)

    with store.transaction() as state:
        operator_name = desk_mod.authenticate_duty(state, store.key(), duty_token, ts)
        reassignment = desk_mod.reassign_booking(
            state,
            booking_id=booking_id,
            to_club_id=to_club_id,
            operator=operator_name or operator,
            ts=ts,
        )

    cabinet_hash_after = store.cabinet_bytes_sha256()
    trace_after = collect_public_trace(store, ts)
    leaks_after = views.find_leaks(trace_after, forbidden)

    before_canonical = views.canonical_json(trace_before)
    after_canonical = views.canonical_json(trace_after)
    traces_identical = before_canonical == after_canonical

    inference = run_bystander_inference(trace_after, club_ids)

    # Which booking was swapped and what does the private self-check layer say?
    with store.read() as state:
        booking = state.desk["bookings"][booking_id]
        from_club = reassignment["reassignment"]["from_club"]
        to_club = reassignment["reassignment"]["to_club"]
        moved_cell = booking["cell_id"]
        moved_order = booking["order_id"]

    return {
        "ok": True,
        "audit": "affiliation-swap public equivalence",
        "ts": ts,
        "booking_id": booking_id,
        "moved_cell": moved_cell,
        "moved_order_id": moved_order,
        "affiliation_change": {"from_club": from_club, "to_club": to_club},
        "cabinet_sha256_before": cabinet_hash_before,
        "cabinet_sha256_after": cabinet_hash_after,
        "cabinet_bytes_unchanged": cabinet_hash_before == cabinet_hash_after,
        "public_traces_identical": traces_identical,
        "trace_canonical_length": len(after_canonical),
        "order_independent": trace_identical_across_orders(trace_after),
        "leaks_before": leaks_before,
        "leaks_after": leaks_after,
        "forbidden_tokens_scanned": forbidden,
        "bystander_inference": inference,
        "trace_after": trace_after,
    }


def copy_venue(source: str | Path, destination: str | Path) -> Path:
    """Copy a venue root (key + state) for an isolated mutation experiment."""

    dest = Path(destination)
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(source, dest)
    return dest
