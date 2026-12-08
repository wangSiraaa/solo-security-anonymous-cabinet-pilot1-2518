"""Durable production-desk state: one locked, atomically replaced JSON file."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Dict, Iterator

from anon_station.security import load_or_create_key
from anon_station.store import read_json, write_json_atomic

from .errors import DeskValidationError


def empty_state() -> Dict[str, Any]:
    return {
        "version": 1,
        # sha256(content) -> list of clip ids carrying that exact content.
        "content_index": {},
        "works": {},
        "clips": {},
        "programs": {},
        "terminals": {},
        "products": {},
        "imports": [],
    }


class DeskStore:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)

    @property
    def desk_path(self) -> Path:
        return self.root / "desk.json"

    @property
    def lock_path(self) -> Path:
        return self.root / "desk.lock"

    @property
    def key_path(self) -> Path:
        return self.root / "desk.key"

    @property
    def products_dir(self) -> Path:
        return self.root / "products"

    @classmethod
    def initialize(cls, root: str | Path, force: bool = False) -> "DeskStore":
        store = cls(root)
        store.root.mkdir(parents=True, exist_ok=True)
        if store.desk_path.exists():
            if not force:
                raise DeskValidationError(
                    "desk state is already initialized; use --force to reset",
                    root=str(store.root),
                )
            store.desk_path.unlink()
        load_or_create_key(store.key_path)
        write_json_atomic(store.desk_path, empty_state())
        store.products_dir.mkdir(parents=True, exist_ok=True)
        return store

    def require_initialized(self) -> None:
        if not self.desk_path.exists():
            raise DeskValidationError(
                "desk is not initialized; run `desk-init` first", root=str(self.root)
            )

    def key(self) -> bytes:
        self.require_initialized()
        return load_or_create_key(self.key_path)

    @contextmanager
    def _locked(self) -> Iterator[None]:
        self.root.mkdir(parents=True, exist_ok=True)
        with self.lock_path.open("a+") as handle:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def read(self) -> Dict[str, Any]:
        self.require_initialized()
        with self._locked():
            return read_json(self.desk_path)

    def update(self, mutator: Callable[[Dict[str, Any]], Any]) -> Any:
        self.require_initialized()
        with self._locked():
            state = read_json(self.desk_path)
            result = mutator(state)
            write_json_atomic(self.desk_path, state)
            return result
