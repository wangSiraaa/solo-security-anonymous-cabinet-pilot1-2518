"""Programs, ordered products, proofing stations and the real playback entry."""

from __future__ import annotations

import secrets
from typing import Any, Dict, List

from anon_station.clockutil import iso, now
from anon_station.security import sha256_hex

from .errors import (
    DeskConflictError,
    DeskNotFoundError,
    DeskValidationError,
    PatchChannelClosedError,
    PlaybackDeniedError,
    ProvenanceBlockedError,
)
from .store import DeskStore, write_json_atomic

OUTPUT_MODES = {"segmented", "whole"}
GRID_CAP = 16  # the teaching screen only renders small grids (at most 4x4)


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _require(state: Dict[str, Any], collection: str, key: str, label: str) -> Dict[str, Any]:
    item = state[collection].get(key)
    if item is None:
        raise DeskNotFoundError(f"no such {label}", **{label: key})
    return item


def _name_prefix(clip_name: str) -> str:
    # Clips are named "<work title>#<index>"; the shared opening name is the title.
    return clip_name.split("#", 1)[0]


def _grid_for(content: str) -> List[List[str]]:
    cells = list(content[:GRID_CAP])
    while len(cells) < 4:
        cells.append("")
    width = 4
    grid = [cells[i : i + width] for i in range(0, len(cells), width)]
    for row in grid:
        row += [""] * (width - len(row))
    return grid


def _simulated_screen(blocks: List[Dict[str, Any]]) -> Dict[str, Any]:
    frames = [
        {
            "order": position,
            "clip_id": block["clip_id"],
            "work_id": block["work_id"],
            "text": block["content"],
            "grid": _grid_for(block["content"]),
        }
        for position, block in enumerate(blocks)
    ]
    return {"frames": frames, "frame_count": len(frames)}


def _product_version(
    program_id: str, mode: str, blocks: List[Dict[str, Any]], patch_clip_id: str | None
) -> str:
    basis = {
        "program": program_id,
        "mode": mode,
        "order": [b["clip_id"] for b in blocks],
        "hashes": [b["content_sha256"] for b in blocks],
        "patch": patch_clip_id,
    }
    canonical = json_dumps(basis)
    return sha256_hex(canonical)


def json_dumps(payload: Any) -> str:
    import json

    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


# ---------------------------------------------------------------------------
# Programs: allowed sources, output mode, proofing stations
# ---------------------------------------------------------------------------

def create_program(
    store: DeskStore,
    program_id: str,
    *,
    allowed_sources: List[str],
    output_mode: str,
    proof_stations: List[str],
) -> Dict[str, Any]:
    if output_mode not in OUTPUT_MODES:
        raise DeskValidationError("output_mode must be 'segmented' or 'whole'")
    if not proof_stations:
        raise DeskValidationError("a program needs at least one proofing station")
    if not allowed_sources:
        raise DeskValidationError("a program needs at least one allowed source work")

    def mutate(state: Dict[str, Any]) -> None:
        if program_id in state["programs"]:
            raise DeskConflictError("program already exists", program_id=program_id)
        for work_id in allowed_sources:
            _require(state, "works", work_id, "work")
        state["programs"][program_id] = {
            "program_id": program_id,
            "allowed_sources": list(allowed_sources),
            "output_mode": output_mode,
            "proof_stations": list(proof_stations),
            "source_history": [
                {"at": now(), "time": iso(), "event": "created", "allowed_sources": list(allowed_sources)}
            ],
            "patch_clip_id": None,
            "patch_session_open": True,
        }

    store.update(mutate)
    return {"ok": True, "program_id": program_id, "output_mode": output_mode}


def change_source(store: DeskStore, program_id: str, work_id: str, decision: str) -> Dict[str, Any]:
    """Approve or revoke a cabinet-side approved origin for a program.

    Only the program's approved-origin list changes; existing products keep
    their recorded blocks.  The real playback entry re-checks the current list
    on every play, so revoking an origin closes playback of affected products.
    """

    if decision not in {"approve", "revoke"}:
        raise DeskValidationError("decision must be 'approve' or 'revoke'")

    def mutate(state: Dict[str, Any]) -> Dict[str, Any]:
        program = _require(state, "programs", program_id, "program")
        _require(state, "works", work_id, "work")
        allowed = program["allowed_sources"]
        changed = False
        if decision == "approve" and work_id not in allowed:
            allowed.append(work_id)
            changed = True
        if decision == "revoke" and work_id in allowed:
            allowed.remove(work_id)
            changed = True
        if changed:
            program["source_history"].append(
                {
                    "at": now(),
                    "time": iso(),
                    "event": decision,
                    "work_id": work_id,
                    "allowed_sources": list(allowed),
                }
            )
        return {"changed": changed, "allowed_sources": list(allowed)}

    result = store.update(mutate)
    program = store.read()["programs"][program_id]
    return {
        "ok": True,
        "program_id": program_id,
        "decision": decision,
        "work_id": work_id,
        "changed": result["changed"],
        "allowed_sources": program["allowed_sources"],
    }


# ---------------------------------------------------------------------------
# Building ordered, playable products
# ---------------------------------------------------------------------------

def _blocks_for(state: Dict[str, Any], clip_ids: List[str]) -> List[Dict[str, Any]]:
    if not clip_ids:
        raise DeskValidationError("a product needs at least one clip")
    if len(set(clip_ids)) != len(clip_ids):
        raise DeskValidationError("clip ids in one product must be distinct")
    blocks: List[Dict[str, Any]] = []
    for clip_id in clip_ids:
        clip = _require(state, "clips", clip_id, "clip")
        blocks.append(
            {
                "clip_id": clip_id,
                "name": clip["name"],
                "work_id": clip["work_id"],
                "work_title": clip["work_title"],
                "index": clip["index"],
                "content": clip["content"],
                "content_sha256": clip["content_sha256"],
                "entrusted_range": clip["entrusted_range"],
            }
        )
    return blocks


def _guard_same_prefix_provenance(
    state: Dict[str, Any], program: Dict[str, Any], blocks: List[Dict[str, Any]]
) -> None:
    """Block selected same-opening-name material that comes from different works.

    Two independent orders may contain identical text and even identical titles;
    the display name never proves a shared origin.  If the clips selected for one
    product share an opening name but resolve to more than one source work, the
    different-origin material is refused for this product instead of being
    silently merged.  Material that is merely present in the library but not
    selected simply never enters the product.
    """

    prefixes: Dict[str, set] = {}
    for block in blocks:
        prefixes.setdefault(_name_prefix(block["name"]), set()).add(block["work_id"])
    blocked: List[Dict[str, Any]] = []
    for prefix, work_ids in prefixes.items():
        if len(work_ids) <= 1:
            continue
        for block in blocks:
            if _name_prefix(block["name"]) == prefix:
                blocked.append(
                    {
                        "clip_id": block["clip_id"],
                        "name": block["name"],
                        "work_id": block["work_id"],
                        "reason": "selected clips share an opening name but have different origins",
                    }
                )
    if blocked:
        raise ProvenanceBlockedError(
            "same-name material from a different origin is not applicable to this product",
            program_id=program["program_id"],
            allowed_sources=program["allowed_sources"],
            blocked=blocked,
        )


def _persist_product(store: DeskStore, product: Dict[str, Any]) -> None:
    artifact_path = store.products_dir / f"{product['product_id']}.json"
    write_json_atomic(artifact_path, product)
    product["artifact_path"] = str(artifact_path)


def build_product(
    store: DeskStore,
    program_id: str,
    clip_ids: List[str],
    *,
    kind: str = "program",
    include_patch: bool = False,
) -> Dict[str, Any]:
    saved: Dict[str, Any] = {}

    def mutate(state: Dict[str, Any]) -> None:
        program = _require(state, "programs", program_id, "program")
        blocks = _blocks_for(state, clip_ids)
        _guard_same_prefix_provenance(state, program, blocks)
        for block in blocks:
            if block["work_id"] not in program["allowed_sources"]:
                raise ProvenanceBlockedError(
                    "clip origin work is not an allowed source",
                    program_id=program_id,
                    clip_id=block["clip_id"],
                    work_id=block["work_id"],
                    allowed_sources=program["allowed_sources"],
                    blocked=[
                        {
                            "clip_id": block["clip_id"],
                            "name": block["name"],
                            "work_id": block["work_id"],
                            "reason": "origin work is not an allowed source",
                        }
                    ],
                )

        patch_clip_id: str | None = None
        if include_patch:
            if program["output_mode"] != "segmented":
                raise DeskValidationError(
                    "only segmented programs may carry the optional supplementary clip"
                )
            patch_clip_id = program.get("patch_clip_id")
            if not patch_clip_id:
                raise DeskValidationError("no supplementary clip has been accepted for this program")
            patch_clip = _require(state, "clips", patch_clip_id, "clip")
            if patch_clip["work_id"] not in program["allowed_sources"]:
                raise ProvenanceBlockedError(
                    "supplementary clip origin is not an allowed source",
                    clip_id=patch_clip_id,
                    work_id=patch_clip["work_id"],
                    allowed_sources=program["allowed_sources"],
                    blocked=[
                        {
                            "clip_id": patch_clip_id,
                            "name": patch_clip["name"],
                            "work_id": patch_clip["work_id"],
                            "reason": "supplement origin is not an allowed source",
                        }
                    ],
                )
            blocks.append(
                {
                    "clip_id": patch_clip_id,
                    "name": patch_clip["name"],
                    "work_id": patch_clip["work_id"],
                    "work_title": patch_clip["work_title"],
                    "index": patch_clip["index"],
                    "content": patch_clip["content"],
                    "content_sha256": patch_clip["content_sha256"],
                    "entrusted_range": patch_clip["entrusted_range"],
                    "optional_supplement": True,
                }
            )

        mode = program["output_mode"]
        product_id = "P-" + secrets.token_hex(5).upper()
        product = {
            "schema": "production-desk-product/1",
            "product_id": product_id,
            "program_id": program_id,
            "kind": kind,
            "mode": mode,
            "clip_ids": [b["clip_id"] for b in blocks],
            "blocks": blocks,
            "simulated_screen": _simulated_screen(blocks),
            "includes_patch": patch_clip_id,
            "created_at": now(),
            "created_iso": iso(),
            "approvals": {},
            "proofed": False,
            "proofed_at": None,
        }
        product["version_sha256"] = _product_version(program_id, mode, blocks, patch_clip_id)
        _persist_product(store, product)
        state["products"][product_id] = product
        saved["product"] = product

    store.update(mutate)
    return {"ok": True, **saved["product"]}


def blend_two_clips(store: DeskStore, program_id: str, first_clip_id: str, second_clip_id: str) -> Dict[str, Any]:
    """Run the two approved clips through one ordered reading (a blend)."""

    return build_product(store, program_id, [first_clip_id, second_clip_id], kind="blend")


# ---------------------------------------------------------------------------
# Proofing stations
# ---------------------------------------------------------------------------

def proof_product(store: DeskStore, product_id: str, station: str, operator: str) -> Dict[str, Any]:
    def mutate(state: Dict[str, Any]) -> None:
        product = _require(state, "products", product_id, "product")
        program = _require(state, "programs", product["program_id"], "program")
        if station not in program["proof_stations"]:
            raise DeskValidationError(
                "station is not part of this program's proofing line",
                station=station,
                proof_stations=program["proof_stations"],
            )
        already = product["approvals"].get(station)
        if already is None:
            product["approvals"][station] = {
                "at": now(),
                "time": iso(),
                "by": operator or "proof-reader",
            }
        if set(product["approvals"]) == set(program["proof_stations"]) and not product["proofed"]:
            product["proofed"] = True
            product["proofed_at"] = now()
            product["proofed_iso"] = iso()
            _persist_product(store, product)

    store.update(mutate)
    product = store.read()["products"][product_id]
    return {
        "ok": True,
        "product_id": product_id,
        "approvals": product["approvals"],
        "proofed": product["proofed"],
        "version_sha256": product["version_sha256"],
    }


# ---------------------------------------------------------------------------
# Playback grants and the real playback entry
# ---------------------------------------------------------------------------

def grant_playback(store: DeskStore, terminal_id: str, product_id: str, operator: str) -> Dict[str, Any]:
    def mutate(state: Dict[str, Any]) -> None:
        terminal = _require(state, "terminals", terminal_id, "terminal")
        _require(state, "products", product_id, "product")
        terminal["playback_grants"][product_id] = {
            "at": now(),
            "time": iso(),
            "by": operator or "operator",
        }

    store.update(mutate)
    return {"ok": True, "terminal_id": terminal_id, "product_id": product_id, "granted": True}


def revoke_playback(store: DeskStore, terminal_id: str, product_id: str, operator: str) -> Dict[str, Any]:
    def mutate(state: Dict[str, Any]) -> None:
        terminal = _require(state, "terminals", terminal_id, "terminal")
        if product_id not in terminal["playback_grants"]:
            raise DeskNotFoundError("terminal holds no playback grant for that product", product_id=product_id)
        del terminal["playback_grants"][product_id]
        terminal["revoked_grants"].append(
            {"product_id": product_id, "at": now(), "time": iso(), "by": operator or "operator"}
        )

    store.update(mutate)
    return {"ok": True, "terminal_id": terminal_id, "product_id": product_id, "revoked": True}


def play(store: DeskStore, terminal_id: str, product_id: str) -> Dict[str, Any]:
    """The single real playback entry; every rule is re-checked here."""

    state = store.read()
    terminal = state["terminals"].get(terminal_id)
    if terminal is None:
        raise PlaybackDeniedError("unknown terminal", terminal_id=terminal_id, reason="unknown_terminal")
    product = state["products"].get(product_id)
    if product is None:
        raise PlaybackDeniedError("unknown product", product_id=product_id, reason="unknown_product")

    program = state["programs"][product["program_id"]]
    allowed = set(program["allowed_sources"])
    bad_origins = sorted({b["work_id"] for b in product["blocks"] if b["work_id"] not in allowed})
    if bad_origins:
        raise PlaybackDeniedError(
            "a block origin is no longer an approved source",
            reason="origin_revoked",
            product_id=product_id,
            origins=bad_origins,
        )
    if not product["proofed"]:
        raise PlaybackDeniedError(
            "product has not cleared every proofing station",
            reason="not_proofed",
            product_id=product_id,
            approvals=list(product["approvals"]),
        )
    if product["mode"] not in terminal["read_modes"]:
        raise PlaybackDeniedError(
            "terminal generation cannot read this output mode",
            reason="mode_unsupported",
            terminal_generation=terminal["generation"],
            product_mode=product["mode"],
            terminal_read_modes=terminal["read_modes"],
        )
    if product_id not in terminal["playback_grants"]:
        raise PlaybackDeniedError(
            "terminal has no playback grant for this product",
            reason="grant_revoked_or_missing",
            product_id=product_id,
        )

    return {
        "ok": True,
        "played": True,
        "terminal_id": terminal_id,
        "terminal_generation": terminal["generation"],
        "product_id": product_id,
        "mode": product["mode"],
        "version_sha256": product["version_sha256"],
        "ordered_clip_ids": product["clip_ids"],
        "simulated_screen": product["simulated_screen"],
    }


# ---------------------------------------------------------------------------
# The one-shot supplementary-clip channel
# ---------------------------------------------------------------------------

def accept_patch(store: DeskStore, program_id: str, clip_id: str) -> Dict[str, Any]:
    def mutate(state: Dict[str, Any]) -> None:
        program = _require(state, "programs", program_id, "program")
        clip = _require(state, "clips", clip_id, "clip")
        if program.get("patch_clip_id") is not None:
            raise PatchChannelClosedError(
                "this program session already accepted its one supplementary clip",
                program_id=program_id,
                existing_patch=program["patch_clip_id"],
                rejected_clip=clip_id,
            )
        program["patch_clip_id"] = clip_id
        program["patch_session_open"] = False
        program["patch_record"] = {
            "clip_id": clip_id,
            "work_id": clip["work_id"],
            "at": now(),
            "time": iso(),
            "note": "adjacent optional explanation; accepted once for this session",
        }

    store.update(mutate)
    program = store.read()["programs"][program_id]
    return {
        "ok": True,
        "program_id": program_id,
        "patch_clip_id": program["patch_clip_id"],
        "session_open": program["patch_session_open"],
    }
