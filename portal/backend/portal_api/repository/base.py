"""Storage seam.

The API only talks to `Repository`. PORTAL_STORE chooses what is behind it:

    json      `JsonRepository`      data/portal_store.json (default)
    postgres  `PostgresRepository`  the portal's own database (db/portal_database)

Records are plain dicts in the API's wire format (camelCase).

Later the same methods can be implemented against EVA's database; nothing else in the API changes. Proposed
EVA_CONFIG table per collection (see db/DATABASE_ARCHITECTURE.md):

    clients            -> "EVA_CONFIG"."Extraction_Client"
    sapConnections     -> "EVA_CONFIG"."Extraction_Connection"  (Conn_Kind = 'SAP')
    pgConnections      -> "EVA_CONFIG"."Extraction_Connection"  (Conn_Kind = 'POSTGRES')
    pipelines          -> "EVA_CONFIG"."Extraction_Pipeline" + "Extraction_Pipeline_Table"
    pipelineVersions   -> "EVA_CONFIG"."Extraction_Pipeline_Version"
    executions         -> "EVA_CONFIG"."Extraction_Run" + "Extraction_Run_Table"
    logs               -> "EVA_CONFIG"."Extraction_Run_Log"
    users              -> "EVA_CONFIG"."Portal_User"
    sessions           -> "EVA_CONFIG"."Portal_Session"
    activity           -> "EVA_CONFIG"."Portal_Activity_Log"
    sqlTemplates       -> "EVA_CONFIG"."Transform_Template"
    transformations    -> "EVA_CONFIG"."Transform_Step" (+ "Transform_Step_Version" for the history)
    meta               -> (store bookkeeping, e.g. "seededFromEnv"; no table needed)
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from contextlib import contextmanager
from typing import Any, Callable, Dict, Iterable, Iterator

COLLECTIONS = ("clients", "sapConnections", "pgConnections", "pipelines", "pipelineVersions", "executions", "logs",
               "users", "sessions", "activity", "sqlTemplates", "transformations")

Record = Dict[str, Any]


class Repository(ABC):
    """Minimal CRUD over named collections. Implementations must be thread-safe."""

    @abstractmethod
    def list(self, collection: str, where: Callable[[Record], bool] | None = None) -> list[Record]: ...

    @abstractmethod
    def get(self, collection: str, record_id: str) -> Record | None: ...

    @abstractmethod
    def insert(self, collection: str, record: Record) -> Record: ...

    @abstractmethod
    def update(self, collection: str, record_id: str, changes: Record) -> Record: ...

    @abstractmethod
    def delete(self, collection: str, record_id: str) -> bool: ...

    @abstractmethod
    def get_meta(self, key: str, default: Any = None) -> Any: ...

    @abstractmethod
    def set_meta(self, key: str, value: Any) -> None: ...

    # convenience -------------------------------------------------------
    @contextmanager
    def transaction(self) -> Iterator[None]:
        """Changes made inside are saved together or not at all, where the store supports it (JSON does not)."""
        yield

    def find_one(self, collection: str, where: Callable[[Record], bool]) -> Record | None:
        for r in self.list(collection, where):
            return r
        return None

    def insert_many(self, collection: str, records: Iterable[Record]) -> None:
        for r in records:
            self.insert(collection, r)
