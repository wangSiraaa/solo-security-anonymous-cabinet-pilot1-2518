"""Durable venue state: one directory, two independently-owned state files.

``cabinet.json`` is the receiving cabinet's backend (zones, cells, orders and
their segment lifecycle).  ``desk.json`` is the independent booking desk
(clubs, eligibility, windows, notices, bookings/intakes and the confidential
``order_id -> club_id`` mapping).  They are written atomically and only the
files actually dirtied by a transaction are replaced — the privacy swap check
relies on the cabinet file being byte-untouched by a desk-only reassignment.
"""

from __future__ import annotations

import fcntl
import json
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator

from .errors import StateError
from .tokens import load_or_create_key, write_json_atomic


class VenueState:
    def __init__(self, store: "VenueStore", config: Dict[str, Any],
                 cabinet: Dict[str, Any], desk: Dict[str, Any]) -> None:
        self.store = store
        self.config = config
        self.cabinet = cabinet
        self.desk = desk
        self.dirty_config = False
        self.dirty_cabinet = False
        self.dirty_desk = False

    def mark_config(self) -> None:
        self.dirty_config = True

    def mark_cabinet(self) -> None:
        self.dirty_cabinet = True

    def mark_desk(self) -> None:
        self.dirty_desk = True


class VenueStore:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)

    @property
    def config_path(self) -> Path:
        return self.root / "venue.json"

    @property
    def cabinet_path(self) -> Path:
        return self.root / "cabinet.json"

    @property
    def desk_path(self) -> Path:
        return self.root / "desk.json"

    @property
    def key_path(self) -> Path:
        return self.root / "venue.key"

    @property
    def lock_path(self) -> Path:
        return self.root / "venue.lock"

    @property
    def deliveries_dir(self) -> Path:
        return self.root / "deliveries"

    def key(self) -> bytes:
        if not self.config_path.exists():
            raise StateError("venue is not initialized; run init-venue first", root=str(self.root))
        return load_or_create_key(self.key_path)

    def _read(self, path: Path) -> Dict[str, Any]:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise StateError(f"state file not found: {path}", path=str(path)) from exc
        except json.JSONDecodeError as exc:
            raise StateError(f"state file is corrupt: {path}: {exc}", path=str(path)) from exc

    @classmethod
    def initialize(
        cls,
        root: str | Path,
        config: Dict[str, Any],
        *,
        force: bool = False,
    ) -> "VenueStore":
        store = cls(root)
        store.root.mkdir(parents=True, exist_ok=True)
        if store.config_path.exists() or store.cabinet_path.exists() or store.desk_path.exists():
            if not force:
                raise StateError(
                    "venue directory is already initialized; use --force to reset",
                    root=str(store.root),
                )
            store.config_path.unlink(missing_ok=True)
            store.cabinet_path.unlink(missing_ok=True)
            store.desk_path.unlink(missing_ok=True)
        load_or_create_key(store.key_path)
        write_json_atomic(store.config_path, config)

        zones = config["zones"]
        cabinet = {
            "version": 1,
            # Runtime zone records mirror topology but carry opening/capacity state.
            "zones": [
                {
                    "zone_id": z["zone_id"],
                    "name": z["name"],
                    "kind": z.get("kind", "existing"),
                    "enabled": bool(z.get("enabled_at_init", z.get("kind") == "existing")),
                    "cell_ids": list(z["cell_ids"]),
                }
                for z in zones
            ],
            "cells": {},
            "orders": {},
        }
        for zone in zones:
            for cell_id in zone["cell_ids"]:
                state = "empty" if zone.get("enabled_at_init", zone.get("kind") == "existing") else "closed"
                cabinet["cells"][cell_id] = {
                    "cell_id": cell_id,
                    "zone_id": zone["zone_id"],
                    "state": state,
                    "order_ref": None,
                    "last_order_ref": None,
                    "opened_at": config.get("now_ts") if state == "empty" else None,
                }
        write_json_atomic(store.cabinet_path, cabinet)

        desk = {
            "version": 1,
            "clubs": {},
            "duty_operators": {},
            "notices": [],
            "bookings": {},
            "intakes": {},
            "reassignments": [],
            "events": [],
        }
        write_json_atomic(store.desk_path, desk)
        store.deliveries_dir.mkdir(parents=True, exist_ok=True)
        return store

    @contextmanager
    def _locked(self, shared: bool) -> Iterator[None]:
        self.root.mkdir(parents=True, exist_ok=True)
        with self.lock_path.open("a+") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_SH if shared else fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def load_state(self) -> VenueState:
        config = self._read(self.config_path)
        cabinet = self._read(self.cabinet_path)
        desk = self._read(self.desk_path)
        return VenueState(self, config, cabinet, desk)

    @contextmanager
    def read(self) -> Iterator[VenueState]:
        with self._locked(shared=True):
            yield self.load_state()

    @contextmanager
    def transaction(self) -> Iterator[VenueState]:
        with self._locked(shared=False):
            state = self.load_state()
            yield state
            if state.dirty_config:
                write_json_atomic(self.config_path, state.config)
            if state.dirty_cabinet:
                write_json_atomic(self.cabinet_path, state.cabinet)
            if state.dirty_desk:
                write_json_atomic(self.desk_path, state.desk)

    def cabinet_bytes_sha256(self) -> str:
        from .tokens import sha256_hex

        return sha256_hex(self.cabinet_path.read_bytes())
