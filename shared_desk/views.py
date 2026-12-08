"""Observable layer: exactly what the public board and notices may reveal.

The public projection is a *pure function of cabinet facts + published notices*.
It never reads the booking desk's ``club_id -> order_id`` mapping, so changing
that confidential affiliation (the swap audit) cannot change any public bytes.
"""

from __future__ import annotations

import json
from typing import Any, Dict, Iterable, List

from . import cabinet as cab
from .clock import iso

PUBLIC_BOARD_SCHEMA = "shared-desk-board/1"

INTAKE_GUIDE = {
    "entry": "两家及以上社团使用同一种上报入口：python3 -m shared_desk report ...",
    "auth": "授权只认社团私密凭证 / 私下领位条 + 当前通道签名见证；命令名、通道显示名、出口名都不是身份。",
    "windows": "签约保证份额只在公示的预约窗口内办理；普通件可在截场前任一受理窗口收入。",
    "late_cell": "开柜公告生效后，晚件区额外启用一格，供晚件窗口使用。",
    "privacy_boundary": "公开看板只展示匿名格况、真实容量与到期时刻；‘哪一件半件属于哪家社团’只对持有值班凭证的内场值班者可见。",
    "repeat_query_note": "连查、换查询次序或重复轮询都返回同一投影；公开层不提供按社团反查格位的接口。",
}


def public_board(config: Dict[str, Any], cabinet: Dict[str, Any],
                 notices: List[Dict[str, Any]], ts: int,
                 *, cell_id: str | None = None, zone_id: str | None = None) -> Dict[str, Any]:
    basis = cab.capacity_basis(cabinet, ts)
    cells: List[Dict[str, Any]] = []
    for zone in cabinet["zones"]:
        if zone_id and zone["zone_id"] != zone_id:
            continue
        for cid in zone["cell_ids"]:
            cell = cabinet["cells"][cid]
            if cell_id and cid != cell_id:
                continue
            cells.append(cab.cell_public_row(cabinet, cell, ts))

    zone_summary = []
    for zone_basis in basis["zones"]:
        if zone_id and zone_basis["zone_id"] != zone_id:
            continue
        zone_summary.append(
            {
                "zone_id": zone_basis["zone_id"],
                "name": zone_basis["name"],
                "kind": zone_basis["kind"],
                "opened": zone_basis["opened"],
                "configured_capacity": zone_basis["configured_capacity"],
                "claimable_now": zone_basis["claimable_now"],
                "active_holds": zone_basis["active_hold_count"],
            }
        )

    board: Dict[str, Any] = {
        "schema": PUBLIC_BOARD_SCHEMA,
        "view": "public-board",
        "now": ts,
        "now_iso": iso(ts),
        "session_id": config["session_id"],
        "cutoff_epoch": config["cutoff_epoch"],
        "cutoff_iso": iso(config["cutoff_epoch"]),
        "windows": config["windows"],
        "zones": zone_summary,
        "totals": {
            "configured_cells": basis["total_configured_cells"],
            "claimable_now": basis["total_claimable_now"],
            "active_holds": basis["total_active_holds"],
        },
        "cells": cells,
        "published_notice_ids": [n["notice_id"] for n in notices],
        "intake_guide": INTAKE_GUIDE,
    }
    if cell_id is not None:
        board["query"] = {"filter": "cell", "cell_id": cell_id}
    if zone_id is not None:
        board["query"] = {"filter": "zone", "zone_id": zone_id}
    return board


def public_notices(notices: List[Dict[str, Any]]) -> Dict[str, Any]:
    return {
        "schema": "shared-desk-notices/1",
        "view": "public-notices",
        "count": len(notices),
        "notices": [
            {
                "notice_id": n["notice_id"],
                "seq": n["seq"],
                "kind": n["kind"],
                "title": n["title"],
                "text": n["text"],
                "published_at": n["published_at"],
                "published_iso": n["published_iso"],
                "public_facts": n.get("public_facts", {}),
            }
            for n in notices
        ],
    }


# ---------------------------------------------------------------------------
# Leak auditing for the bystander model
# ---------------------------------------------------------------------------

# Key fragments that would carry confidential attribution.  The public
# schedule legitimately contains a ``windows.booking`` *window* object, so the
# bare word "booking" is intentionally not in this list; record-level keys such
# as ``booking_id`` are.
FORBIDDEN_KEY_FRAGMENTS = (
    "club_id", "club_name", "club_token", "owner", "booking_id", "intake_id",
    "order_id", "ticket", "credential", "duty", "operator", "reassign",
)


def iter_strings(payload: Any) -> Iterable[str]:
    if isinstance(payload, str):
        yield payload
    elif isinstance(payload, dict):
        for key, value in payload.items():
            yield str(key)
            yield from iter_strings(value)
    elif isinstance(payload, (list, tuple)):
        for item in payload:
            yield from iter_strings(item)


def find_leaks(payload: Any, forbidden_strings: Iterable[str]) -> List[Dict[str, str]]:
    """Return every occurrence of a confidential token/key in a public artifact."""

    needles = [s for s in forbidden_strings if s]
    hits: List[Dict[str, str]] = []

    def walk(node: Any, path: str) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                key_l = str(key).lower()
                if any(frag in key_l for frag in FORBIDDEN_KEY_FRAGMENTS):
                    hits.append({"path": f"{path}.{key}", "kind": "forbidden_key", "value": str(key)})
                walk(value, f"{path}.{key}")
        elif isinstance(node, (list, tuple)):
            for i, item in enumerate(node):
                walk(item, f"{path}[{i}]")
        elif isinstance(node, str):
            for needle in needles:
                if needle and needle in node:
                    hits.append({"path": path, "kind": "confidential_string", "matched": needle})

    walk(payload, "$")
    return hits


def canonical_json(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
