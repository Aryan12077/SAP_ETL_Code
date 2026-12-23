"""JSON-file implementation of the Repository (interim, until the database is ready).

- One file: data/portal_store.json. Human-readable, easy to back up or reset.
- Writes are atomic (temp file + os.replace) and serialised with a lock.
- Holds NO secrets: passwords live in Windows Credential Manager or the PICFARE .env;
  records only carry a `secretRef`.
"""
from __future__ import annotations

import copy
import json
import os
import threading
from pathlib import Path
from typing import Any, Callable

from .base import COLLECTIONS, Record, Repository

STORE_VERSION = 1


class JsonRepository(Repository):
    def __init__(self, path: Path):
        self._path = path
        self._lock = threading.RLock()
        self._data = self._load()

    # -- file handling --------------------------------------------------
    def _empty(self) -> dict[str, Any]:
        return {"storeVersion": STORE_VERSION, "meta": {}, **{c: [] for c in COLLECTIONS}}

    def _load(self) -> dict[str, Any]:
        if not self._path.exists():
            return self._empty()
        with self._path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        base = self._empty()
        base.update(data)
        for c in COLLECTIONS:
            base.setdefault(c, [])
        return base

    def _flush(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(".json.tmp")
        with tmp.open("w", encoding="utf-8") as fh:
            json.dump(self._data, fh, indent=2, ensure_ascii=False)
        os.replace(tmp, self._path)

    def _coll(self, collection: str) -> list[Record]:
        if collection not in COLLECTIONS:
            raise KeyError(f"Unknown collection {collection}")
        return self._data[collection]

    # -- Repository -----------------------------------------------------
    def list(self, collection: str, where: Callable[[Record], bool] | None = None) -> list[Record]:
        with self._lock:
            items = self._coll(collection)
            return [copy.deepcopy(r) for r in items if where is None or where(r)]

    def get(self, collection: str, record_id: str) -> Record | None:
        with self._lock:
            for r in self._coll(collection):
                if r.get("id") == record_id:
                    return copy.deepcopy(r)
            return None

    def insert(self, collection: str, record: Record) -> Record:
        with self._lock:
            self._coll(collection).append(copy.deepcopy(record))
            self._flush()
            return copy.deepcopy(record)

    def insert_many(self, collection: str, records) -> None:
        """One file write for many records (run logs arrive in batches)."""
        with self._lock:
            self._coll(collection).extend(copy.deepcopy(list(records)))
            self._flush()

    def update(self, collection: str, record_id: str, changes: Record) -> Record:
        with self._lock:
            for r in self._coll(collection):
                if r.get("id") == record_id:
                    r.update(copy.deepcopy(changes))
                    for k in [k for k, v in changes.items() if v is _DELETE]:
                        r.pop(k, None)
                    self._flush()
                    return copy.deepcopy(r)
            raise KeyError(record_id)

    def delete(self, collection: str, record_id: str) -> bool:
        with self._lock:
            items = self._coll(collection)
            keep = [r for r in items if r.get("id") != record_id]
            if len(keep) == len(items):
                return False
            self._data[collection] = keep
            self._flush()
            return True

    def get_meta(self, key: str, default: Any = None) -> Any:
        with self._lock:
            return copy.deepcopy(self._data["meta"].get(key, default))

    def set_meta(self, key: str, value: Any) -> None:
        with self._lock:
            self._data["meta"][key] = copy.deepcopy(value)
            self._flush()


class _DeleteMarker:
    """Pass as a value in `update(changes)` to remove that key from the record."""
    def __repr__(self) -> str:  # pragma: no cover
        return "DELETE"

    def __deepcopy__(self, memo):  # keep identity through deepcopy
        return self


_DELETE = _DeleteMarker()
DELETE = _DELETE
