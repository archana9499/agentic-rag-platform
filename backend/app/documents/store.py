from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID

from app.documents.processing import Extraction


class DuplicateDocument(Exception):
    def __init__(self, document_id: str):
        self.document_id = document_id


class DocumentStore:
    def __init__(self, root: Path, *, demo: bool = False):
        self.uploads = root / "uploads"
        self.database = root / "documents.sqlite3"
        self.demo = demo

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.database, timeout=15)
        try:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            with connection:
                yield connection
        finally:
            connection.close()

    def initialize(self) -> None:
        self.uploads.mkdir(parents=True, exist_ok=True)
        with self.connect() as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            uniqueness = "" if self.demo else "UNIQUE"
            connection.executescript(f"""
                CREATE TABLE IF NOT EXISTS documents (
                    id TEXT PRIMARY KEY,
                    filename TEXT NOT NULL,
                    sha256 TEXT NOT NULL {uniqueness},
                    size_bytes INTEGER NOT NULL,
                    page_count INTEGER NOT NULL,
                    chunk_count INTEGER NOT NULL,
                    pages_without_text TEXT NOT NULL,
                    chunk_size INTEGER NOT NULL,
                    chunk_overlap INTEGER NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS chunks (
                    document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
                    page_number INTEGER NOT NULL,
                    chunk_index INTEGER NOT NULL,
                    char_start INTEGER NOT NULL,
                    char_end INTEGER NOT NULL,
                    text TEXT NOT NULL,
                    PRIMARY KEY (document_id, page_number, chunk_index)
                );
                CREATE INDEX IF NOT EXISTS documents_created
                    ON documents (created_at DESC, id DESC);
                CREATE TABLE IF NOT EXISTS document_index (
                    document_id TEXT PRIMARY KEY REFERENCES documents(id) ON DELETE CASCADE,
                    indexing_status TEXT NOT NULL,
                    indexing_error TEXT,
                    index_target TEXT NOT NULL,
                    indexed_chunk_count INTEGER NOT NULL
                );
            """)
            if self.demo:
                connection.execute("""
                    CREATE TABLE IF NOT EXISTS demo_owners (
                        document_id TEXT PRIMARY KEY REFERENCES documents(id) ON DELETE CASCADE,
                        owner TEXT NOT NULL,
                        sha256 TEXT NOT NULL,
                        UNIQUE(owner, sha256)
                    )
                """)
            connection.execute("""
                UPDATE document_index SET indexing_status = 'failed',
                    indexing_error = 'Indexing was interrupted. Retry indexing.'
                WHERE indexing_status = 'indexing'
            """)

    def find_duplicate(self, sha256: str, owner: str | None = None) -> str | None:
        with self.connect() as connection:
            return self._find_duplicate(connection, sha256, owner)

    def _find_duplicate(self, connection: sqlite3.Connection, sha256: str, owner: str | None = None) -> str | None:
        row = connection.execute(
            "SELECT document_id AS id FROM demo_owners WHERE owner = ? AND sha256 = ?", (owner, sha256)
        ).fetchone() if self.demo else connection.execute(
            "SELECT id FROM documents WHERE sha256 = ?", (sha256,)
        ).fetchone()
        return row["id"] if row else None

    def save(self, document: dict, extraction: Extraction, staged: Path, *, owner: str | None = None) -> None:
        final = self.uploads / f"{UUID(document['id'])}.pdf"
        moved = False
        try:
            with self.connect() as connection:
                connection.execute("BEGIN IMMEDIATE")
                duplicate = self._find_duplicate(connection, document["sha256"], owner)
                if duplicate:
                    raise DuplicateDocument(duplicate)
                connection.execute("""
                    INSERT INTO documents (
                        id, filename, sha256, size_bytes, page_count, chunk_count,
                        pages_without_text, chunk_size, chunk_overlap, created_at
                    ) VALUES (
                        :id, :filename, :sha256, :size_bytes, :page_count, :chunk_count,
                        :pages_without_text, :chunk_size, :chunk_overlap, :created_at
                    )
                """, {**document, "pages_without_text": json.dumps(extraction.pages_without_text)})
                if self.demo:
                    connection.execute("INSERT INTO demo_owners VALUES (?, ?, ?)",
                                       (document["id"], owner, document["sha256"]))
                connection.executemany("""
                    INSERT INTO chunks VALUES (?, ?, ?, ?, ?, ?)
                """, (
                    (
                        document["id"], chunk.page_number, chunk.chunk_index,
                        chunk.char_start, chunk.char_end, chunk.text,
                    )
                    for chunk in extraction.chunks
                ))
                staged.replace(final)
                moved = True
        except Exception:
            if moved:
                final.unlink(missing_ok=True)
            raise

    @staticmethod
    def _metadata(row: sqlite3.Row) -> dict:
        document = dict(row)
        document["pages_without_text"] = json.loads(row["pages_without_text"])
        document["indexing_status"] = document.get("indexing_status") or "pending"
        document["indexed_chunk_count"] = document.get("indexed_chunk_count") or 0
        return document

    def list(self) -> list[dict]:
        with self.connect() as connection:
            rows = connection.execute("""
                SELECT documents.*, indexing_status, indexing_error, indexed_chunk_count
                FROM documents LEFT JOIN document_index ON documents.id = document_index.document_id
                ORDER BY created_at DESC, id DESC
            """)
            return [self._metadata(row) for row in rows]

    def detail(self, document_id: UUID, offset: int, limit: int,
               coordinates: tuple[int, int] | None = None) -> dict | None:
        with self.connect() as connection:
            connection.execute("BEGIN")
            row = connection.execute(
                """
                SELECT documents.*, indexing_status, indexing_error, index_target, indexed_chunk_count
                FROM documents LEFT JOIN document_index ON documents.id = document_index.document_id
                WHERE documents.id = ?
                """, (str(document_id),)
            ).fetchone()
            if row is None:
                return None
            if coordinates is not None:
                page, index = coordinates
                exists = connection.execute(
                    "SELECT 1 FROM chunks WHERE document_id = ? AND page_number = ? AND chunk_index = ?",
                    (str(document_id), page, index),
                ).fetchone()
                if not exists:
                    return None
                rank = connection.execute(
                    "SELECT count(*) FROM chunks WHERE document_id = ? AND (page_number, chunk_index) < (?, ?)",
                    (str(document_id), page, index),
                ).fetchone()[0]
                offset = rank // limit * limit
            chunks = connection.execute("""
                SELECT * FROM chunks WHERE document_id = ?
                ORDER BY page_number, chunk_index LIMIT ? OFFSET ?
            """, (str(document_id), limit, offset))
            return {
                **self._metadata(row),
                "chunks": [{**dict(chunk), "filename": row["filename"]} for chunk in chunks],
                "chunk_offset": offset,
            }

    def set_index_state(
        self, document_id: str, target: str, status: str, error: str | None = None, count: int = 0
    ) -> None:
        with self.connect() as connection:
            connection.execute("""
                INSERT INTO document_index VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(document_id) DO UPDATE SET
                    indexing_status = excluded.indexing_status,
                    indexing_error = excluded.indexing_error,
                    index_target = excluded.index_target,
                    indexed_chunk_count = excluded.indexed_chunk_count
            """, (document_id, status, error, target, count))

    def adapt_index_chunks(
        self, document_id: str,
        split: Callable[[list[str]], list[list[tuple[int, int]]]],
    ) -> None:
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            pages = connection.execute(
                "SELECT DISTINCT page_number FROM chunks WHERE document_id = ?", (document_id,)
            ).fetchall()
            added = 0
            for (page,) in pages:
                chunks = connection.execute("""
                    SELECT char_start, text FROM chunks
                    WHERE document_id = ? AND page_number = ? ORDER BY chunk_index
                """, (document_id, page)).fetchall()
                parts = split([row["text"] for row in chunks])
                if all(len(spans) == 1 for spans in parts):
                    continue
                spans = {}
                for (offset, text), slices in zip(chunks, parts, strict=True):
                    for start, end in slices:
                        spans[offset + start, offset + end] = text[start:end]
                connection.execute(
                    "DELETE FROM chunks WHERE document_id = ? AND page_number = ?", (document_id, page)
                )
                connection.executemany("INSERT INTO chunks VALUES (?, ?, ?, ?, ?, ?)", (
                    (document_id, page, index, start, end, spans[start, end])
                    for index, (start, end) in enumerate(sorted(spans))
                ))
                added += len(spans) - len(chunks)
            if added:
                connection.execute(
                    "UPDATE documents SET chunk_count = chunk_count + ? WHERE id = ?", (added, document_id)
                )

    def indexed_ids(self, target: str) -> set[str]:
        with self.connect() as connection:
            rows = connection.execute("""
                SELECT document_id FROM document_index
                WHERE indexing_status = 'indexed' AND index_target = ?
            """, (target,))
            return {row["document_id"] for row in rows}

    def scoped_list(self, scope: frozenset[UUID] | None, limit: int) -> list[dict]:
        if scope is not None and not scope:
            return []
        where = "" if scope is None else "WHERE documents.id IN (" + ",".join("?" for _ in scope) + ")"
        params = () if scope is None else tuple(str(key) for key in scope)
        with self.connect() as connection:
            rows = connection.execute(f"""
                SELECT documents.id AS document_id, filename, page_count,
                       COALESCE(indexing_status, 'pending') AS indexing_status
                FROM documents LEFT JOIN document_index ON documents.id = document_index.document_id
                {where} ORDER BY created_at DESC, id DESC LIMIT ?
            """, (*params, limit))
            return [dict(row) for row in rows]

    def source_chunk(self, document_id: UUID, page: int, index: int, limit: int) -> dict | None:
        with self.connect() as connection:
            row = connection.execute("""
                SELECT document_id, filename, page_number, chunk_index, char_start, char_end,
                       substr(text, 1, ?) AS text
                FROM chunks JOIN documents ON documents.id = chunks.document_id
                WHERE document_id = ? AND page_number = ? AND chunk_index = ?
            """, (limit + 1, str(document_id), page, index)).fetchone()
            return dict(row) if row else None

    def page_excerpt(self, document_id: UUID, page: int, limit: int) -> dict | None:
        with self.connect() as connection:
            connection.execute("BEGIN")
            document = connection.execute(
                "SELECT filename, page_count FROM documents WHERE id = ?", (str(document_id),)
            ).fetchone()
            if document is None or page > document["page_count"]:
                return None
            if connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'canonical_pages'"
            ).fetchone():
                canonical = connection.execute(
                    "SELECT text FROM canonical_pages WHERE document_id = ? AND page_number = ?",
                    (str(document_id), page),
                ).fetchone()
                if canonical is None:
                    raise ValueError("Canonical page missing from amended store.")
                text = canonical["text"]
                return {
                    "document_id": document_id, "filename": document["filename"], "page_number": page,
                    "chunk_index": None, "char_start": 0, "char_end": min(len(text), limit),
                    "text": text[:limit], "truncated": len(text) > limit,
                }
            chunks = connection.execute("""
                SELECT char_start, char_end, substr(text, 1, ? - char_start) AS text
                FROM chunks WHERE document_id = ? AND page_number = ? AND char_start < ?
                ORDER BY chunk_index
            """, (limit, str(document_id), page, limit))
            pieces = []
            end = 0
            truncated = False
            for chunk in chunks:
                if chunk["char_start"] > end:
                    break
                segment = chunk["text"][end - chunk["char_start"]:]
                pieces.append(segment)
                end += len(segment)
                if chunk["char_end"] > limit:
                    truncated = True
                    break
            if not truncated and end == limit:
                truncated = connection.execute("""
                    SELECT 1 FROM chunks WHERE document_id = ? AND page_number = ? AND char_end > ?
                    LIMIT 1
                """, (str(document_id), page, limit)).fetchone() is not None
            return {
                "document_id": document_id, "filename": document["filename"], "page_number": page,
                "chunk_index": None, "char_start": 0, "char_end": end,
                "text": "".join(pieces), "truncated": truncated,
            }

    def indexed_chunk(self, target: str, document_id: str, page: int, index: int) -> dict | None:
        with self.connect() as connection:
            row = connection.execute("""
                SELECT chunks.*, filename, sha256, chunk_size, chunk_overlap FROM chunks
                JOIN documents ON documents.id = chunks.document_id
                JOIN document_index ON document_index.document_id = chunks.document_id
                WHERE chunks.document_id = ? AND page_number = ? AND chunk_index = ?
                    AND indexing_status = 'indexed' AND index_target = ?
            """, (document_id, page, index, target)).fetchone()
            return dict(row) if row else None

    def delete(self, document_id: UUID) -> bool:
        source = self.uploads / f"{document_id}.pdf"
        staged = source.with_suffix(".deleting")
        moved = False
        try:
            with self.connect() as connection:
                connection.execute("BEGIN IMMEDIATE")
                deleted = connection.execute(
                    "DELETE FROM documents WHERE id = ?", (str(document_id),)
                )
                if not deleted.rowcount:
                    return False
                if source.exists():
                    source.replace(staged)
                    moved = True
        except Exception:
            if moved:
                staged.replace(source)
            raise
        if moved:
            staged.unlink()
        return True
