"""SQLite/FTS5 memory backend — zero-dependency default."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional

from openjarvis.core.events import EventType, get_event_bus
from openjarvis.core.registry import MemoryRegistry
from openjarvis.tools.storage._stubs import (
    MemoryBackend,
    MemoryBackendUnavailable,
    RetrievalResult,
)


def _check_fts5(conn: sqlite3.Connection) -> bool:
    """Return True if the SQLite build includes FTS5."""
    try:
        opts = conn.execute("PRAGMA compile_options").fetchall()
        return any("FTS5" in o[0].upper() for o in opts)
    except sqlite3.Error:
        return False


@MemoryRegistry.register("sqlite")
class SQLiteMemory(MemoryBackend):
    """Full-text search memory backend using SQLite FTS5.

    Uses the built-in ``sqlite3`` module — no extra dependencies.
    """

    backend_id: str = "sqlite"

    def __init__(self, db_path: str | Path = "") -> None:
        if not db_path:
            from openjarvis.core.config import DEFAULT_CONFIG_DIR

            db_path = str(DEFAULT_CONFIG_DIR / "memory.db")

        self._db_path = str(db_path)

        from openjarvis._rust_bridge import get_rust_module

        # The Rust backend is mandatory and there is no Python fallback. When
        # the extension is missing from *this* venv, ``get_rust_module`` raises
        # ImportError; translate it into a clear, actionable error so callers
        # never degrade to a misleading "Failed to index path" or a silent
        # no-op (see #502).
        try:
            _rust = get_rust_module()
        except ImportError as exc:
            raise MemoryBackendUnavailable() from exc
        self._rust_impl = _rust.SQLiteMemory(self._db_path)
        self._conn = None  # type: ignore[assignment]

    def _create_tables(self) -> None:
        self._conn.executescript("""
            CREATE TABLE IF NOT EXISTS documents (
                id       TEXT PRIMARY KEY,
                content  TEXT NOT NULL,
                source   TEXT NOT NULL DEFAULT '',
                metadata TEXT NOT NULL DEFAULT '{}',
                created_at REAL NOT NULL
            );

            CREATE VIRTUAL TABLE IF NOT EXISTS documents_fts
            USING fts5(
                content,
                source,
                tokenize='porter unicode61'
            );
        """)

    def store(
        self,
        content: str,
        *,
        source: str = "",
        metadata: Optional[Dict[str, Any]] = None,
    ) -> str:
        """Persist *content* and return a unique document id."""
        meta_json = json.dumps(metadata) if metadata else None
        doc_id = self._rust_impl.store(content, source, meta_json)
        bus = get_event_bus()
        bus.publish(
            EventType.MEMORY_STORE,
            {
                "backend": self.backend_id,
                "doc_id": doc_id,
                "source": source,
            },
        )
        return doc_id

    def replace_source(
        self,
        source: str,
        documents: List[tuple[str, Optional[Dict[str, Any]]]],
    ) -> List[str]:
        """Atomically replace all documents associated with *source*."""
        payload = [
            (content, json.dumps(metadata) if metadata else None)
            for content, metadata in documents
        ]
        doc_ids = self._rust_impl.replace_source(source, payload)
        bus = get_event_bus()
        for doc_id in doc_ids:
            bus.publish(
                EventType.MEMORY_STORE,
                {
                    "backend": self.backend_id,
                    "doc_id": doc_id,
                    "source": source,
                },
            )
        return doc_ids

    def retrieve(
        self,
        query: str,
        *,
        top_k: int = 5,
        **kwargs: Any,
    ) -> List[RetrievalResult]:
        """Search via FTS5 MATCH with BM25 ranking — always via Rust backend."""
        if not query.strip():
            return []

        from openjarvis._rust_bridge import retrieval_results_from_json

        results = retrieval_results_from_json(
            self._rust_impl.retrieve(query, top_k),
        )
        bus = get_event_bus()
        bus.publish(
            EventType.MEMORY_RETRIEVE,
            {
                "backend": self.backend_id,
                "query": query,
                "num_results": len(results),
            },
        )
        return results

    def delete(self, doc_id: str) -> bool:
        """Delete a document by id — always via Rust backend."""
        return self._rust_impl.delete(doc_id)

    def list_documents(self, *, limit: int = 200) -> List[Dict[str, Any]]:
        """List stored documents ordered from newest to oldest."""
        conn = sqlite3.connect(self._db_path)
        try:
            has_table = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='documents'"
            ).fetchone()
            if not has_table:
                return []
            rows = conn.execute(
                "SELECT id, content, source, metadata, created_at "
                "FROM documents ORDER BY created_at DESC LIMIT ?",
                (max(1, int(limit)),),
            ).fetchall()
        finally:
            conn.close()

        items: List[Dict[str, Any]] = []
        for row_id, content, source, raw_meta, created_at in rows:
            meta: Dict[str, Any] = {}
            if raw_meta:
                try:
                    parsed = json.loads(raw_meta)
                    if isinstance(parsed, dict):
                        meta = parsed
                except (ValueError, TypeError):
                    pass
            raw_ts = float(created_at or 0.0)
            meta_ts = meta.get("created_at")
            display_ts = (
                float(meta_ts)
                if isinstance(meta_ts, (int, float)) and meta_ts > 1_000_000_000
                else (raw_ts if raw_ts > 1_000_000_000 else 0.0)
            )
            items.append(
                {
                    "id": str(row_id),
                    "content": str(content),
                    "source": str(source or meta.get("source") or ""),
                    "metadata": meta,
                    "created_at": display_ts,
                }
            )
        return items

    def get_document(self, doc_id: str) -> Optional[Dict[str, Any]]:
        """Return a single stored document by id, or ``None`` if missing."""
        conn = sqlite3.connect(self._db_path)
        try:
            row = conn.execute(
                "SELECT id, content, source, metadata, created_at "
                "FROM documents WHERE id = ?",
                (doc_id,),
            ).fetchone()
        except sqlite3.Error:
            row = None
        finally:
            conn.close()
        if row is None:
            return None
        row_id, content, source, raw_meta, created_at = row
        meta: Dict[str, Any] = {}
        if raw_meta:
            try:
                parsed = json.loads(raw_meta)
                if isinstance(parsed, dict):
                    meta = parsed
            except (ValueError, TypeError):
                pass
        raw_ts = float(created_at or 0.0)
        meta_ts = meta.get("created_at")
        display_ts = (
            float(meta_ts)
            if isinstance(meta_ts, (int, float)) and meta_ts > 1_000_000_000
            else (raw_ts if raw_ts > 1_000_000_000 else 0.0)
        )
        return {
            "id": str(row_id),
            "content": str(content),
            "source": str(source or meta.get("source") or ""),
            "metadata": meta,
            "created_at": display_ts,
        }

    def update_document(self, doc_id: str, new_content: str) -> Optional[Dict[str, Any]]:
        """Replace the content of *doc_id* while keeping FTS5 indexes updated."""
        existing = self.get_document(doc_id)
        if existing is None:
            return None
        clean = (new_content or "").strip()
        if not clean:
            return None
        self.delete(doc_id)
        new_id = self.store(
            clean,
            source=existing.get("source", ""),
            metadata=existing.get("metadata") or None,
        )
        return self.get_document(new_id) or {
            "id": new_id,
            "content": clean,
            "source": existing.get("source", ""),
            "metadata": existing.get("metadata", {}),
            "created_at": existing.get("created_at", 0.0),
        }

    def clear(self) -> None:
        """Remove all stored documents — always via Rust backend."""
        self._rust_impl.clear()

    def count(self) -> int:
        """Return the number of stored documents — always via Rust backend."""
        return self._rust_impl.count()

    def close(self) -> None:
        """Close the database connection."""
        pass


__all__ = ["SQLiteMemory"]
