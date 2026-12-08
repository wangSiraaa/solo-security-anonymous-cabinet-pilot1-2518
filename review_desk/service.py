"""Reading-desk operations: officers, per-commission loans, one reindex, and search pages."""

from __future__ import annotations

import secrets
from typing import Any, Dict, List, Optional, Tuple

from anon_station.clockutil import iso, now
from anon_station.security import sha256_hex, sign_token, verify_token, write_private_json
from anon_station.store import Store

from .catalog import build_catalog, require_entry
from .errors import (
    DeskConflictError,
    DeskNotFoundError,
    DeskUnauthorizedError,
    DeskValidationError,
)
from .store import ReviewStore

ACTIVE = "active"
CLOSED = "closed"


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _audit(desk: Dict[str, Any], message: str, **details: Any) -> None:
    ts = now()
    desk["audit"].append({"at": ts, "time": iso(ts), "message": message, "details": details})


def _new_id(pool: Dict[str, Any], prefix: str) -> str:
    while True:
        candidate = f"{prefix}-{secrets.token_hex(4).upper()}"
        if candidate not in pool:
            return candidate


def _officer_token(desk: Dict[str, Any], store: ReviewStore, officer_id: str) -> str:
    return sign_token(
        {
            "typ": "desk_officer",
            "officer_id": officer_id,
            "iat": now(),
            "fingerprint": desk["officers"][officer_id]["fingerprint"],
        },
        store.source_store().key(),
    )


def _authenticate(desk: Dict[str, Any], store: ReviewStore, token: str) -> Dict[str, Any]:
    if not token:
        raise DeskUnauthorizedError("an officer token is required")
    try:
        payload = verify_token(token, store.source_store().key(), expected_type="desk_officer")
    except Exception as exc:  # token helpers raise anon_station errors; normalize at boundary
        raise DeskUnauthorizedError("officer token is missing or invalid") from exc
    officer = desk["officers"].get(payload.get("officer_id"))
    if officer is None or officer.get("fingerprint") != payload.get("fingerprint"):
        raise DeskUnauthorizedError("officer no longer exists or was re-registered")
    if officer.get("status") != ACTIVE:
        raise DeskUnauthorizedError("officer is not on duty", officer_id=officer["officer_id"])
    return officer


def _token_from_file(path: Optional[str]) -> Optional[str]:
    if not path:
        return None
    import json
    from pathlib import Path

    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    token = payload.get("officer_token")
    if not token:
        raise DeskValidationError("credential file has no 'officer_token' field", path=path)
    return token


# ---------------------------------------------------------------------------
# Duty roster (在场职务)
# ---------------------------------------------------------------------------

def register_officer(
    store: ReviewStore, officer_id: str, display_name: str, token_out: Optional[str] = None
) -> Dict[str, Any]:
    if not officer_id or not officer_id.strip():
        raise DeskValidationError("officer_id is required")

    saved: Dict[str, Any] = {}

    def mutate(desk: Dict[str, Any]) -> None:
        existing = desk["officers"].get(officer_id)
        fingerprint = secrets.token_hex(8)
        if existing is not None and existing.get("status") == ACTIVE:
            raise DeskConflictError(
                "officer is already on duty; retire them before re-registering",
                officer_id=officer_id,
            )
        desk["officers"][officer_id] = {
            "officer_id": officer_id,
            "display_name": display_name,
            "status": ACTIVE,
            "registered_at": now(),
            "registered_iso": iso(),
            "fingerprint": fingerprint,
        }
        _audit(desk, "officer registered", officer_id=officer_id)
        saved["token"] = _officer_token(desk, store, officer_id)

    store.update(mutate)
    result = {"ok": True, "officer_id": officer_id, "status": ACTIVE, "officer_token": saved["token"]}
    if token_out:
        result["token_path"] = str(
            write_private_json(
                token_out,
                {
                    "schema": "review-desk-officer/1",
                    "officer_id": officer_id,
                    "officer_token": saved["token"],
                    "note": "private duty credential; scope is decided per commission, not here",
                },
            )
        )
    return result


def retire_officer(store: ReviewStore, officer_id: str) -> Dict[str, Any]:
    def mutate(desk: Dict[str, Any]) -> None:
        officer = desk["officers"].get(officer_id)
        if officer is None:
            raise DeskNotFoundError("no such officer", officer_id=officer_id)
        officer["status"] = "retired"
        officer["retired_at"] = now()
        # Open commissions are withdrawn with the duty; their cursors stay on disk for audit.
        for commission in desk["commissions"].values():
            if commission["officer_id"] == officer_id and commission["status"] == ACTIVE:
                commission["status"] = "withdrawn"
                commission["closed_at"] = now()
                _audit(desk, "commission withdrawn with officer", commission_id=commission["commission_id"])
        _audit(desk, "officer retired", officer_id=officer_id)

    store.update(mutate)
    return {"ok": True, "officer_id": officer_id, "status": "retired"}


# ---------------------------------------------------------------------------
# Commissions and loans (每次委托调整的阅卷范围)
# ---------------------------------------------------------------------------

def open_commission(
    store: ReviewStore,
    token: Optional[str],
    *,
    scope_rids: List[str],
    purpose: str,
    ttl_seconds: int,
    commission_id_out: Optional[str] = None,
) -> Dict[str, Any]:
    if ttl_seconds <= 0:
        raise DeskValidationError("ttl_seconds must be positive", ttl_seconds=ttl_seconds)
    if not scope_rids:
        raise DeskValidationError("a commission needs a non-empty loan scope")
    scope_rids = list(dict.fromkeys(scope_rids))  # de-duplicate, keep order

    source = store.source_store()
    catalog = build_catalog(source, store.read_desk().get("title_aliases", {}))
    for rid in scope_rids:
        require_entry(catalog, rid)

    saved: Dict[str, Any] = {}

    def mutate(desk: Dict[str, Any]) -> None:
        officer = _authenticate(desk, store, token)
        commission_id = _new_id(desk["commissions"], "COM")
        ts = now()
        loan = {rid: {"since": ts, "since_iso": iso(ts)} for rid in scope_rids}
        desk["commissions"][commission_id] = {
            "commission_id": commission_id,
            "officer_id": officer["officer_id"],
            "status": ACTIVE,
            "purpose": purpose,
            "scope_rids": scope_rids,
            "loans": loan,
            "index_generation": desk["index_generation"],
            "opened_at": ts,
            "opened_iso": iso(ts),
            "expires_at": ts + int(ttl_seconds),
            "closed_at": None,
            "history": [
                {"at": ts, "time": iso(ts), "event": "opened", "scope_rids": list(scope_rids)}
            ],
        }
        desk["loans"][commission_id] = loan
        _audit(
            desk,
            "commission opened",
            commission_id=commission_id,
            officer_id=officer["officer_id"],
            scope_rids=scope_rids,
        )
        saved.update(
            {
                "commission_id": commission_id,
                "officer_id": officer["officer_id"],
                "scope_rids": scope_rids,
                "expires_at": ts + int(ttl_seconds),
            }
        )

    store.update(mutate)
    return {"ok": True, "status": ACTIVE, **saved}


def _live_commission(desk: Dict[str, Any], commission_id: str) -> Dict[str, Any]:
    commission = desk["commissions"].get(commission_id)
    if commission is None:
        raise DeskNotFoundError("no such commission", commission_id=commission_id)
    if commission["status"] != ACTIVE:
        raise DeskConflictError(
            "commission is not active",
            commission_id=commission_id,
            status=commission["status"],
        )
    if now() >= int(commission["expires_at"]):
        commission["status"] = "expired"
        commission["closed_at"] = now()
        _audit(desk, "commission expired", commission_id=commission_id)
        raise DeskConflictError(
            "commission has expired", code_override="COMMISSION_EXPIRED", commission_id=commission_id
        )
    return commission


def narrow_commission(store: ReviewStore, token: Optional[str], commission_id: str, keep_rids: List[str]) -> Dict[str, Any]:
    """缩权：只收窄、绝不扩大。离开的引句随贷款记录一起吊销。"""

    keep_rids = list(dict.fromkeys(keep_rids))

    def mutate(desk: Dict[str, Any]) -> None:
        officer = _authenticate(desk, store, token)
        commission = _live_commission(desk, commission_id)
        if commission["officer_id"] != officer["officer_id"]:
            raise DeskUnauthorizedError("commission belongs to another officer")
        current = set(commission["scope_rids"])
        keep = set(keep_rids)
        if not keep <= current:
            raise DeskValidationError(
                "narrowing can only remove rids, never add them",
                current=sorted(current),
                requested=sorted(keep),
            )
        removed = sorted(current - keep)
        ts = now()
        commission["scope_rids"] = [rid for rid in commission["scope_rids"] if rid in keep]
        for rid in removed:
            commission["loans"].pop(rid, None)
            desk["loans"][commission_id].pop(rid, None)
        commission["history"].append(
            {"at": ts, "time": iso(ts), "event": "narrowed", "removed_rids": removed, "kept_rids": list(commission["scope_rids"])}
        )
        # 旧游标不重写：下一次翻页按新范围重算，离开的条目在该页被剔除。
        _audit(desk, "commission narrowed", commission_id=commission_id, removed_rids=removed)

    store.update(mutate)
    return {"ok": True, "commission_id": commission_id, "scope_rids": _scope_snapshot(store, commission_id)}


def replace_officer_same_scope(
    store: ReviewStore, token: Optional[str], commission_id: str, new_officer_id: str
) -> Dict[str, Any]:
    """范围不变、只换阅卷职务；旧职务的在场身份随即失效于本委托。"""

    def mutate(desk: Dict[str, Any]) -> None:
        _authenticate(desk, store, token)
        commission = _live_commission(desk, commission_id)
        new_officer = desk["officers"].get(new_officer_id)
        if new_officer is None or new_officer.get("status") != ACTIVE:
            raise DeskValidationError("new officer must be on duty first", officer_id=new_officer_id)
        previous = commission["officer_id"]
        if previous == new_officer_id:
            raise DeskValidationError("new officer is already the holder")
        ts = now()
        commission["officer_id"] = new_officer_id
        commission["history"].append(
            {"at": ts, "time": iso(ts), "event": "officer_replaced", "from": previous, "to": new_officer_id}
        )
        _audit(
            desk,
            "officer replaced with scope unchanged",
            commission_id=commission_id,
            **{"from": previous, "to": new_officer_id},
        )

    store.update(mutate)
    return {"ok": True, "commission_id": commission_id, "officer_id": new_officer_id}


def close_commission(store: ReviewStore, token: Optional[str], commission_id: str) -> Dict[str, Any]:
    def mutate(desk: Dict[str, Any]) -> None:
        officer = _authenticate(desk, store, token)
        commission = desk["commissions"].get(commission_id)
        if commission is None:
            raise DeskNotFoundError("no such commission", commission_id=commission_id)
        if commission["officer_id"] != officer["officer_id"]:
            raise DeskUnauthorizedError("commission belongs to another officer")
        if commission["status"] == ACTIVE:
            commission["status"] = CLOSED
            commission["closed_at"] = now()
            commission["history"].append(
                {"at": now(), "time": iso(), "event": "closed", "scope_rids": list(commission["scope_rids"])}
            )
        _audit(desk, "commission closed", commission_id=commission_id)

    store.update(mutate)
    return {"ok": True, "commission_id": commission_id, "status": CLOSED}


def _scope_snapshot(store: ReviewStore, commission_id: str) -> List[str]:
    desk = store.read_desk()
    return list(desk["commissions"][commission_id]["scope_rids"])


# ---------------------------------------------------------------------------
# Clerk-controlled title register (片名登记)
# ---------------------------------------------------------------------------

def register_title_alias(
    store: ReviewStore, token: Optional[str], rid: str, alias: str
) -> Dict[str, Any]:
    """Record a display name for a delivered item. Names never cross rids.

    Renaming is a catalog change: it updates the entry fingerprint, so a cursor
    opened before the rename is rejected with content drift rather than silently
    changing the officer's hits, order or end-of-results hint.
    """

    alias = alias.strip()
    if not alias:
        raise DeskValidationError("alias must not be empty")

    def mutate(desk: Dict[str, Any]) -> None:
        _authenticate(desk, store, token)
        catalog = build_catalog(store.source_store(), desk.get("title_aliases", {}))
        require_entry(catalog, rid)
        # One display string may only ever name one rid; no silent hijacking.
        for other_rid, names in desk.setdefault("title_aliases", {}).items():
            if other_rid != rid and alias in names:
                raise DeskConflictError(
                    "alias is already registered to another item",
                    alias=alias,
                    rid=other_rid,
                )
        names = desk["title_aliases"].setdefault(rid, [])
        if alias not in names:
            names.append(alias)
        _audit(desk, "title alias registered", rid=rid, alias=alias)

    store.update(mutate)
    aliases = store.read_desk()["title_aliases"].get(rid, [])
    return {"ok": True, "rid": rid, "aliases": aliases}


# ---------------------------------------------------------------------------
# The single nightly reindex (收窄后的阅卷索引)
# ---------------------------------------------------------------------------

def reindex(store: ReviewStore, token: Optional[str]) -> Dict[str, Any]:
    """Rebuild exactly one new index generation from genuinely delivered items."""

    result: Dict[str, Any] = {}

    def mutate(desk: Dict[str, Any]) -> None:
        _authenticate(desk, store, token)
        generations = desk["index_generation"]
        limit = int(store.config()["max_index_generations"])
        if generations >= limit:
            raise DeskConflictError(
                "tonight's single reindex has already been used",
                code_override="REINDEX_BUDGET_EXHAUSTED",
                generation=generations,
                limit=limit,
            )
        catalog = build_catalog(store.source_store(), desk.get("title_aliases", {}))
        generation = generations + 1
        ordered = [
            {
                "position": position,
                "rid": entry["rid"],
                "title": entry["title"],
                "aliases": entry["aliases"],
                "delivered_at": entry["delivered_at"],
                "package_sha256": entry["package_sha256"],
                "fingerprint": ReviewStore.fingerprint(entry),
            }
            for position, entry in enumerate(catalog)
        ]
        store.write_index(
            generation,
            {
                "schema": "review-desk-index/1",
                "generation": generation,
                "built_at": now(),
                "built_iso": iso(),
                "entries": ordered,
            },
        )
        desk["index_generation"] = generation
        desk["indexes"][str(generation)] = {
            "generation": generation,
            "built_at": now(),
            "entry_count": len(ordered),
            "rids": [item["rid"] for item in ordered],
        }
        _audit(desk, "index rebuilt", generation=generation, entry_count=len(ordered))
        result.update({"ok": True, "generation": generation, "entry_count": len(ordered)})

    store.update(mutate)
    return result


# ---------------------------------------------------------------------------
# Search and pagination (逐次检索校实有效范围 — the chosen delivery mode)
# ---------------------------------------------------------------------------

def _matches(entry: Dict[str, Any], query: str) -> bool:
    needle = query.strip().lower()
    haystacks = [entry["rid"], entry.get("title", ""), entry.get("caption_blob", ""), *entry.get("aliases", [])]
    return any(needle in str(text).lower() for text in haystacks if text)


def _visible_catalog(
    store: ReviewStore, commission: Dict[str, Any], desk: Dict[str, Any]
) -> List[Dict[str, Any]]:
    """Re-verify the live cabinet on every query and intersect with the loan."""

    catalog = build_catalog(store.source_store(), desk.get("title_aliases", {}))
    allowed = set(commission["scope_rids"])
    return [entry for entry in catalog if entry["rid"] in allowed]


def _ordered_search(
    desk: Dict[str, Any],
    store: ReviewStore,
    commission: Dict[str, Any],
    query: Optional[str],
) -> Tuple[List[Dict[str, Any]], int]:
    entries = _visible_catalog(store, commission, desk)
    if query:
        entries = [entry for entry in entries if _matches(entry, query)]
    # Stable, deterministic order: delivery time then rid. Independent of the
    # query wording, so renaming an unlicensed title cannot move a licensed hit.
    entries.sort(key=lambda item: (item["delivered_at"], item["rid"]))

    generation = desk["index_generation"]
    if generation:
        index = store.read_index(generation)
        positions = {item["rid"]: item["position"] for item in index["entries"]}
        known = set(positions)
        if not {entry["rid"] for entry in entries} <= known:
            # Newly delivered items postdate the index: surface honestly instead
            # of silently serving a stale order.
            raise DeskConflictError(
                "visible catalog is newer than the current index; a reindex is required",
                code_override="INDEX_STALE",
            )
        entries.sort(key=lambda entry: positions[entry["rid"]])
    return entries, generation


def _public_view(entry: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "rid": entry["rid"],
        "title": entry["title"],
        "delivered_iso": entry.get("delivered_iso"),
        "package_sha256": entry["package_sha256"],
        "lineage": entry["lineage"],
        "fragments": entry["fragments"],
        "summary": "；".join(fragment["caption"] for fragment in entry["fragments"]),
    }


def _facets(entries: List[Dict[str, Any]]) -> Dict[str, Any]:
    by_channel: Dict[str, int] = {}
    for entry in entries:
        for event in entry["lineage"]:
            channel = event.get("to_channel") or event.get("channel")
            by_channel[channel] = by_channel.get(channel, 0) + 1
    return {
        "count": len(entries),
        "channels": dict(sorted(by_channel.items())),
        "fragment_count": sum(len(entry["fragments"]) for entry in entries),
    }


def search(
    store: ReviewStore,
    token: Optional[str],
    commission_id: str,
    query: Optional[str] = None,
    page_size: Optional[int] = None,
) -> Dict[str, Any]:
    """A fresh search: no prior cursor. Returns page one and a resumable cursor."""

    config = store.config()
    size = int(page_size or config["page_size"])
    if size < 1:
        raise DeskValidationError("page_size must be >= 1")

    def mutate(desk: Dict[str, Any]) -> Dict[str, Any]:
        officer = _authenticate(desk, store, token)
        commission = _live_commission(desk, commission_id)
        if commission["officer_id"] != officer["officer_id"]:
            raise DeskUnauthorizedError("commission belongs to another officer")
        entries, generation = _ordered_search(desk, store, commission, query)
        page = entries[:size]
        cursor_id = _new_id(desk["cursors"], "CUR")
        ts = now()
        # The cursor pins query, order and the exact visible rid sequence; it
        # never grants access — authorization is re-checked on every page turn.
        cursor = {
            "cursor_id": cursor_id,
            "commission_id": commission_id,
            "officer_id": officer["officer_id"],
            "query": query,
            "page_size": size,
            "index_generation": generation,
            "ordered_rids": [entry["rid"] for entry in entries],
            "ordered_fingerprints": [
                ReviewStore.fingerprint(entry) for entry in entries
            ],
            "next_offset": len(page),
            "opened_at": ts,
            "last_used_at": ts,
        }
        desk["cursors"][cursor_id] = cursor
        _audit(
            desk,
            "search opened",
            commission_id=commission_id,
            query=query,
            hits=len(entries),
            cursor_id=cursor_id,
        )
        return _page_response(store, desk, commission, cursor, entries, page)

    return store.update(mutate)


def next_page(store: ReviewStore, token: Optional[str], cursor_id: str) -> Dict[str, Any]:
    """Resume a prior search. Scope narrowing between pages is handled here."""

    def mutate(desk: Dict[str, Any]) -> Dict[str, Any]:
        officer = _authenticate(desk, store, token)
        cursor = desk["cursors"].get(cursor_id)
        if cursor is None:
            raise DeskNotFoundError("no such cursor", cursor_id=cursor_id)
        commission = _live_commission(desk, commission_id=cursor["commission_id"])
        if commission["officer_id"] != officer["officer_id"]:
            raise DeskUnauthorizedError("cursor belongs to another officer or a replaced duty")

        # Recompute the same query against the *current* live, narrowed scope.
        entries, generation = _ordered_search(desk, store, commission, cursor["query"])
        live_by_rid = {entry["rid"]: entry for entry in entries}
        prior_sequence = cursor["ordered_rids"]
        prior_fingerprints = dict(zip(cursor["ordered_rids"], cursor["ordered_fingerprints"]))
        surviving = [rid for rid in prior_sequence if rid in live_by_rid]
        removed = [rid for rid in prior_sequence if rid not in live_by_rid]

        # Order drift: among items still on loan, the relative order must match
        # the pinned sequence. Narrowing only removes items, so it never reorders.
        if surviving != [entry["rid"] for entry in entries]:
            raise DeskConflictError(
                "result order changed since the cursor was issued; start a new search",
                code_override="CURSOR_ORDER_DRIFT",
            )
        # Content drift: a surviving item whose caption/hash changed invalidates
        # the earlier promise rather than silently changing a page the officer saw.
        for rid in surviving:
            if ReviewStore.fingerprint(live_by_rid[rid]) != prior_fingerprints[rid]:
                raise DeskConflictError(
                    "a catalog item changed under the cursor; start a new search",
                    code_override="CURSOR_CONTENT_DRIFT",
                    rid=rid,
                )
        if generation != cursor["index_generation"]:
            raise DeskConflictError(
                "the index was rebuilt under this cursor; start a new search",
                code_override="CURSOR_INDEX_DRIFT",
                cursor_generation=cursor["index_generation"],
                current_generation=generation,
            )

        offset = cursor["next_offset"]
        # Walk the pinned old sequence (minus revoked loans) from the committed
        # offset. Items already promised on earlier pages keep their position.
        remaining_sequence = [rid for rid in prior_sequence[offset:] if rid in live_by_rid]
        page_rids = remaining_sequence[: cursor["page_size"]]
        page = [live_by_rid[rid] for rid in page_rids]
        # Offset always counts positions in the *pinned* sequence, including any
        # revoked slots, so a removal between pages never re-orders a later page.
        new_offset = offset
        if page_rids:
            new_offset = prior_sequence.index(page_rids[-1], offset) + 1
        cursor["next_offset"] = new_offset
        cursor["last_used_at"] = now()
        if removed:
            cursor.setdefault("revoked_notices", []).append(
                {"at": now(), "time": iso(), "removed_rids": removed}
            )
            _audit(desk, "cursor page with revoked loans", cursor_id=cursor_id, removed_rids=removed)
        _audit(desk, "page served", cursor_id=cursor_id, offset=cursor["next_offset"])
        return _page_response(
            store, desk, commission, cursor, entries, page,
            removed_rids=removed, surviving_sequence=surviving,
        )

    return store.update(mutate)


def _page_response(
    store: ReviewStore,
    desk: Dict[str, Any],
    commission: Dict[str, Any],
    cursor: Dict[str, Any],
    all_entries: List[Dict[str, Any]],
    page: List[Dict[str, Any]],
    *,
    removed_rids: Optional[List[str]] = None,
    surviving_sequence: Optional[List[str]] = None,
) -> Dict[str, Any]:
    new_offset = cursor["next_offset"]
    page_start = new_offset - len(page) if page else new_offset
    sequence = surviving_sequence if surviving_sequence is not None else cursor["ordered_rids"]
    has_next = any(rid in set(sequence) for rid in cursor["ordered_rids"][new_offset:])
    response = {
        "ok": True,
        "commission_id": commission["commission_id"],
        "officer_id": commission["officer_id"],
        "query": cursor["query"],
        "cursor_id": cursor["cursor_id"],
        "index_generation": cursor["index_generation"],
        "page_size": cursor["page_size"],
        "total_hits": len(all_entries),
        "offset": page_start,
        "next_offset": new_offset if has_next else None,
        "has_next_page": has_next,
        "end_of_results_hint": (
            "已到本次委托可阅范围的页尾" if not has_next else "后续仍有可阅页"
        ),
        "facets": _facets(all_entries),
        "hits": [_public_view(entry) for entry in page],
        "scope_rids": list(commission["scope_rids"]),
    }
    if removed_rids:
        response["revoked_loans"] = removed_rids
        response["revoked_notice"] = (
            f"以下单号的外借已在两次翻页之间收回，未在本页出现，也不会再出现：{', '.join(removed_rids)}"
        )
    return response
