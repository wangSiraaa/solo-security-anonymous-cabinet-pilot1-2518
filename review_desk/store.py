"""Durable review-desk state: its own lock and atomic JSON, never the upload lock."""

from __future__ import annotations

import fcntl
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Dict, Iterator

from anon_station.clockutil import iso, now
from anon_station.security import sha256_hex
from anon_station.store import Store, read_json, write_json_atomic

from .errors import DeskConflictError, DeskValidationError

DEFAULT_CONFIG: Dict[str, Any] = {
    "version": 1,
    "page_size": 3,
    # 今夜只够重排一次索引：初始代为 0，最多再建一代（generation 1）。
    "max_index_generations": 1,
}


class ReviewStore:
    """File-backed reading-desk state rooted beside (never inside) an upload cabinet."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.source_root = self.root / "source-cabinet.link"

    # ------------------------------------------------------------------ paths
    @property
    def config_path(self) -> Path:
        return self.root / "desk-config.json"

    @property
    def desk_path(self) -> Path:
        return self.root / "desk.json"

    @property
    def lock_path(self) -> Path:
        return self.root / "desk.lock"

    @property
    def index_dir(self) -> Path:
        return self.root / "indexes"

    # ------------------------------------------------------------- lifecycle
    @classmethod
    def initialize(
        cls,
        root: str | Path,
        source_cabinet: str | Path,
        page_size: int = 3,
        force: bool = False,
    ) -> "ReviewStore":
        if page_size < 1:
            raise DeskValidationError("page_size must be >= 1", page_size=page_size)
        source = Store(source_cabinet)
        source.require_initialized()  # fail early if the intake side is missing

        desk = cls(root)
        desk.root.mkdir(parents=True, exist_ok=True)
        if desk.config_path.exists() or desk.desk_path.exists():
            if not force:
                raise DeskConflictError(
                    "review desk is already initialized; use --force to reset",
                    root=str(desk.root),
                )
            desk.desk_path.unlink(missing_ok=True)
            desk.config_path.unlink(missing_ok=True)
        config = dict(DEFAULT_CONFIG)
        config["page_size"] = int(page_size)
        config["source_cabinet"] = str(Path(source_cabinet))
        config["created_at"] = now()
        config["created_iso"] = iso()
        write_json_atomic(desk.config_path, config)
        # The link is a plain pointer file, not a mount: provenance is always
        # re-verified through the upload cabinet's own signed/hashed records.
        write_json_atomic(
            desk.source_root,
            {"schema": "review-desk-source/1", "source_cabinet": str(Path(source_cabinet))},
        )
        desk.index_dir.mkdir(parents=True, exist_ok=True)
        desk._write_desk(
            {
                "version": 1,
                "officers": {},
                "commissions": {},
                "loans": {},
                "title_aliases": {},
                "index_generation": 0,
                "indexes": {},
                "cursors": {},
                "audit": [],
            }
        )
        return desk

    def require_initialized(self) -> None:
        if not self.config_path.exists() or not self.desk_path.exists():
            raise DeskConflictError(
                "review desk is not initialized; run `desk-init` first",
                root=str(self.root),
            )

    def config(self) -> Dict[str, Any]:
        self.require_initialized()
        return read_json(self.config_path)

    def source_store(self) -> Store:
        config = self.config()
        return Store(config["source_cabinet"])

    # ------------------------------------------------------------- locking IO
    def _write_desk(self, desk: Dict[str, Any]) -> None:
        write_json_atomic(self.desk_path, desk)

    def read_desk(self) -> Dict[str, Any]:
        self.require_initialized()
        with self._locked(shared=True):
            return read_json(self.desk_path)

    def update(self, mutator: Callable[[Dict[str, Any]], Any]) -> Any:
        self.require_initialized()
        with self._locked(shared=False):
            desk = read_json(self.desk_path)
            result = mutator(desk)
            self._write_desk(desk)
            return result

    @contextmanager
    def _locked(self, shared: bool = False) -> Iterator[None]:
        self.root.mkdir(parents=True, exist_ok=True)
        with self.lock_path.open("a+") as handle:
            flag = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
            fcntl.flock(handle.fileno(), flag)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    # ------------------------------------------------------------ index files
    def index_path(self, generation: int) -> Path:
        return self.index_dir / f"index-gen-{generation:03d}.json"

    def write_index(self, generation: int, payload: Dict[str, Any]) -> None:
        write_json_atomic(self.index_path(generation), payload)

    def read_index(self, generation: int) -> Dict[str, Any]:
        return read_json(self.index_path(generation))

    @staticmethod
    def fingerprint(entry: Dict[str, Any]) -> str:
        """Order-independent content fingerprint of one catalog entry."""
        basis = {
            "rid": entry["rid"],
            "package_sha256": entry["package_sha256"],
            "title": entry.get("title"),
            "aliases": sorted(entry.get("aliases", [])),
            "delivered_at": entry.get("delivered_at"),
        }
        return sha256_hex(__import__("json").dumps(basis, sort_keys=True, ensure_ascii=False))
