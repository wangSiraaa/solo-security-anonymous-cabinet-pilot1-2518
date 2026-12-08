"""Verifiable work/clip registry and terminal bookkeeping."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

from anon_station.security import sha256_hex

from .errors import DeskConflictError, DeskNotFoundError, DeskValidationError
from .store import DeskStore, write_json_atomic  # noqa: F401  (re-exported for callers)


# ---------------------------------------------------------------------------
# Importing a cabinet delivery
# ---------------------------------------------------------------------------

def _delivery_artifact(cabinet_state: Path, rid: str) -> Dict[str, Any]:
    path = Path(cabinet_state) / "deliveries" / f"{rid}.json"
    if not path.exists():
        raise DeskNotFoundError(
            "no delivered artifact for that order in the cabinet",
            rid=rid,
            expected_path=str(path),
        )
    artifact = json.loads(path.read_text(encoding="utf-8"))
    if artifact.get("schema") != "anon-station-delivery/1":
        raise DeskValidationError("file is not an anon-station delivery/1 artifact", path=str(path))
    return artifact


def import_delivery(
    store: DeskStore,
    cabinet_state: str | Path,
    rid: str,
    *,
    title: str | None = None,
) -> Dict[str, Any]:
    """Register every actually signed-off segment of one cabinet delivery.

    Each segment becomes a *clip* that points back to the verifiable source
    *work* (the whole delivery), carrying its order index and the exact
    entrusted read range (cumulative offsets inside the assembled piece).
    Re-importing the same delivery is an idempotent confirmation.
    """

    artifact = _delivery_artifact(Path(cabinet_state), rid)
    segments: List[str] = artifact["segments"]
    assembled = artifact["assembled"]
    if sha256_hex(assembled) != artifact["sha256"]:
        raise DeskValidationError("delivery artifact fails its own sha256 check", rid=rid)

    work_id = "WORK-" + rid
    created_clips: List[str] = []

    def mutate(state: Dict[str, Any]) -> None:
        existing = state["works"].get(work_id)
        if existing is not None:
            if existing["source_sha256"] != artifact["sha256"]:
                raise DeskConflictError(
                    "work id is already registered with different content",
                    work_id=work_id,
                )
            return  # idempotent re-import; nothing new to register

        work_title = title or rid
        work = {
            "work_id": work_id,
            "title": work_title,
            "kind": "cabinet_delivery",
            "source_rid": rid,
            "source_state": str(Path(cabinet_state)),
            "segments_total": len(segments),
            "assembled": assembled,
            "source_sha256": artifact["sha256"],
            "signoff": artifact["signoff"]["text"],
            "delivered_at": artifact["delivered_at"],
        }
        state["works"][work_id] = work

        offset = 0
        for index, content in enumerate(segments):
            start = offset
            end = start + len(content.encode("utf-8"))
            offset = end
            clip_id = f"{work_id}.C{index:02d}"
            digest = sha256_hex(content)
            clip = {
                "clip_id": clip_id,
                "name": f"{work_title}#{index}",
                "work_id": work_id,
                "work_title": work_title,
                "index": index,
                "content": content,
                "content_sha256": digest,
                "entrusted_range": {"start": start, "end": end},
                "source_sha256": artifact["sha256"],
            }
            state["clips"][clip_id] = clip
            state["content_index"].setdefault(digest, []).append(clip_id)
            created_clips.append(clip_id)

        state["imports"].append(
            {
                "work_id": work_id,
                "rid": rid,
                "source_sha256": artifact["sha256"],
                "clips": list(created_clips),
            }
        )

    store.update(mutate)
    work = store.read()["works"][work_id]
    return {
        "ok": True,
        "work_id": work_id,
        "idempotent": not created_clips,
        "title": work["title"],
        "source_sha256": work["source_sha256"],
        "clips_created": list(created_clips),
        "clips_total": work["segments_total"],
    }


def locate_original(store: DeskStore, content: str) -> Dict[str, Any]:
    """Locate a late-arriving true segment back to its registered original.

    Matching is on the content hash, never on the display name.  The same
    text delivered in two independent orders stays two independent entries.
    """

    digest = sha256_hex(content)
    state = store.read()
    clip_ids = state["content_index"].get(digest, [])
    matches = []
    for clip_id in clip_ids:
        clip = state["clips"][clip_id]
        matches.append(
            {
                "clip_id": clip_id,
                "work_id": clip["work_id"],
                "work_title": clip["work_title"],
                "index": clip["index"],
                "entrusted_range": clip["entrusted_range"],
                "source_sha256": clip["source_sha256"],
            }
        )
    return {
        "ok": True,
        "content_sha256": digest,
        "located": bool(matches),
        "matches": matches,
    }


# ---------------------------------------------------------------------------
# Terminals (old vs new playback machines)
# ---------------------------------------------------------------------------

def register_terminal(
    store: DeskStore,
    terminal_id: str,
    *,
    generation: str,
) -> Dict[str, Any]:
    if generation not in {"legacy", "modern"}:
        raise DeskValidationError("generation must be 'legacy' or 'modern'")

    def mutate(state: Dict[str, Any]) -> None:
        if terminal_id in state["terminals"]:
            raise DeskConflictError("terminal already registered", terminal_id=terminal_id)
        state["terminals"][terminal_id] = {
            "terminal_id": terminal_id,
            "generation": generation,
            # Old machines read a whole compatible lesson disc only.
            "read_modes": ["whole"] if generation == "legacy" else ["whole", "segmented"],
            "playback_grants": {},
            "revoked_grants": [],
        }

    store.update(mutate)
    return {"ok": True, "terminal_id": terminal_id, "generation": generation}
