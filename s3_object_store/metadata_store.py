"""Metadata store — SQLite-backed distributed KV store simulation.

In production, this would be a distributed KV store (DynamoDB-like) with
Raft consensus for strong consistency. We use SQLite to demonstrate the
interface and query patterns.
"""

from __future__ import annotations

import sqlite3
import threading
from typing import Optional

from .models import (
    BucketACL,
    BucketMetadata,
    MultipartUpload,
    ObjectMetadata,
    PartInfo,
    StorageClass,
)


class MetadataStore:
    """Thread-safe SQLite metadata store simulating a distributed KV."""

    def __init__(self, db_path: str = ":memory:"):
        self._db_path = db_path
        self._local = threading.local()
        self._init_schema()

    def _get_conn(self) -> sqlite3.Connection:
        if not hasattr(self._local, "conn"):
            self._local.conn = sqlite3.connect(self._db_path)
            self._local.conn.row_factory = sqlite3.Row
            self._local.conn.execute("PRAGMA journal_mode=WAL")
            self._local.conn.execute("PRAGMA foreign_keys=ON")
        return self._local.conn

    def _init_schema(self):
        conn = self._get_conn()
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS buckets (
                name TEXT PRIMARY KEY,
                created_at REAL NOT NULL,
                acl TEXT NOT NULL DEFAULT 'private',
                owner TEXT NOT NULL DEFAULT 'default'
            );

            CREATE TABLE IF NOT EXISTS objects (
                bucket TEXT NOT NULL,
                key TEXT NOT NULL,
                size INTEGER NOT NULL,
                etag TEXT NOT NULL,
                content_type TEXT NOT NULL,
                storage_class TEXT NOT NULL DEFAULT 'STANDARD',
                created_at REAL NOT NULL,
                last_accessed REAL NOT NULL,
                last_modified REAL NOT NULL,
                version_id TEXT,
                node_id TEXT,
                volume_path TEXT,
                is_deleted INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (bucket, key),
                FOREIGN KEY (bucket) REFERENCES buckets(name)
            );

            CREATE INDEX IF NOT EXISTS idx_objects_prefix
                ON objects(bucket, key);

            CREATE INDEX IF NOT EXISTS idx_objects_storage_class
                ON objects(storage_class, last_accessed);

            CREATE TABLE IF NOT EXISTS multipart_uploads (
                upload_id TEXT PRIMARY KEY,
                bucket TEXT NOT NULL,
                key TEXT NOT NULL,
                content_type TEXT NOT NULL,
                created_at REAL NOT NULL,
                is_complete INTEGER NOT NULL DEFAULT 0,
                is_aborted INTEGER NOT NULL DEFAULT 0,
                FOREIGN KEY (bucket) REFERENCES buckets(name)
            );

            CREATE TABLE IF NOT EXISTS upload_parts (
                upload_id TEXT NOT NULL,
                part_number INTEGER NOT NULL,
                size INTEGER NOT NULL,
                etag TEXT NOT NULL,
                volume_path TEXT NOT NULL,
                PRIMARY KEY (upload_id, part_number),
                FOREIGN KEY (upload_id) REFERENCES multipart_uploads(upload_id)
            );
        """
        )
        conn.commit()

    # --- Bucket operations ---

    def create_bucket(self, bucket: BucketMetadata) -> None:
        conn = self._get_conn()
        conn.execute(
            "INSERT INTO buckets (name, created_at, acl, owner) VALUES (?, ?, ?, ?)",
            (bucket.name, bucket.created_at, bucket.acl.value, bucket.owner),
        )
        conn.commit()

    def get_bucket(self, name: str) -> Optional[BucketMetadata]:
        conn = self._get_conn()
        row = conn.execute(
            "SELECT * FROM buckets WHERE name = ?", (name,)
        ).fetchone()
        if not row:
            return None
        return BucketMetadata(
            name=row["name"],
            created_at=row["created_at"],
            acl=BucketACL(row["acl"]),
            owner=row["owner"],
        )

    def list_buckets(self) -> list[BucketMetadata]:
        conn = self._get_conn()
        rows = conn.execute("SELECT * FROM buckets ORDER BY name").fetchall()
        return [
            BucketMetadata(
                name=r["name"],
                created_at=r["created_at"],
                acl=BucketACL(r["acl"]),
                owner=r["owner"],
            )
            for r in rows
        ]

    def delete_bucket(self, name: str) -> bool:
        conn = self._get_conn()
        # Check if bucket has objects
        count = conn.execute(
            "SELECT COUNT(*) as cnt FROM objects WHERE bucket = ? AND is_deleted = 0",
            (name,),
        ).fetchone()["cnt"]
        if count > 0:
            return False
        conn.execute("DELETE FROM buckets WHERE name = ?", (name,))
        conn.commit()
        return True

    # --- Object operations ---

    def put_object(self, obj: ObjectMetadata) -> None:
        conn = self._get_conn()
        conn.execute(
            """INSERT OR REPLACE INTO objects
               (bucket, key, size, etag, content_type, storage_class,
                created_at, last_accessed, last_modified, version_id,
                node_id, volume_path, is_deleted)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                obj.bucket,
                obj.key,
                obj.size,
                obj.etag,
                obj.content_type,
                obj.storage_class.value,
                obj.created_at,
                obj.last_accessed,
                obj.last_modified,
                obj.version_id,
                obj.node_id,
                obj.volume_path,
                int(obj.is_deleted),
            ),
        )
        conn.commit()

    def get_object(self, bucket: str, key: str) -> Optional[ObjectMetadata]:
        conn = self._get_conn()
        row = conn.execute(
            "SELECT * FROM objects WHERE bucket = ? AND key = ? AND is_deleted = 0",
            (bucket, key),
        ).fetchone()
        if not row:
            return None
        return self._row_to_object(row)

    def delete_object(self, bucket: str, key: str) -> bool:
        conn = self._get_conn()
        cursor = conn.execute(
            "UPDATE objects SET is_deleted = 1 WHERE bucket = ? AND key = ? AND is_deleted = 0",
            (bucket, key),
        )
        conn.commit()
        return cursor.rowcount > 0

    def list_objects(
        self,
        bucket: str,
        prefix: str = "",
        delimiter: str = "",
        max_keys: int = 1000,
        start_after: str = "",
    ) -> tuple[list[ObjectMetadata], list[str]]:
        """List objects with prefix/delimiter support.

        Returns (objects, common_prefixes) — matching S3 LIST semantics.
        """
        conn = self._get_conn()
        query = """
            SELECT * FROM objects
            WHERE bucket = ? AND key LIKE ? AND key > ? AND is_deleted = 0
            ORDER BY key
            LIMIT ?
        """
        rows = conn.execute(
            query, (bucket, f"{prefix}%", start_after, max_keys)
        ).fetchall()

        objects = []
        common_prefixes = set()

        for row in rows:
            key = row["key"]
            if delimiter and prefix:
                # Find the next delimiter after the prefix
                rest = key[len(prefix) :]
                delim_pos = rest.find(delimiter)
                if delim_pos >= 0:
                    # This key is "inside a folder" — add to common prefixes
                    common_prefixes.add(prefix + rest[: delim_pos + 1])
                    continue
            elif delimiter:
                delim_pos = key.find(delimiter)
                if delim_pos >= 0:
                    common_prefixes.add(key[: delim_pos + 1])
                    continue

            objects.append(self._row_to_object(row))

        return objects, sorted(common_prefixes)

    def update_last_accessed(self, bucket: str, key: str, timestamp: float) -> None:
        conn = self._get_conn()
        conn.execute(
            "UPDATE objects SET last_accessed = ? WHERE bucket = ? AND key = ?",
            (timestamp, bucket, key),
        )
        conn.commit()

    def update_storage_class(
        self, bucket: str, key: str, storage_class: StorageClass, volume_path: str
    ) -> None:
        conn = self._get_conn()
        conn.execute(
            "UPDATE objects SET storage_class = ?, volume_path = ? WHERE bucket = ? AND key = ?",
            (storage_class.value, volume_path, bucket, key),
        )
        conn.commit()

    def get_objects_by_storage_class(
        self, storage_class: StorageClass, older_than: float, limit: int = 100
    ) -> list[ObjectMetadata]:
        conn = self._get_conn()
        rows = conn.execute(
            """SELECT * FROM objects
               WHERE storage_class = ? AND last_accessed < ? AND is_deleted = 0
               ORDER BY last_accessed
               LIMIT ?""",
            (storage_class.value, older_than, limit),
        ).fetchall()
        return [self._row_to_object(r) for r in rows]

    # --- Multipart upload operations ---

    def create_multipart_upload(self, upload: MultipartUpload) -> None:
        conn = self._get_conn()
        conn.execute(
            """INSERT INTO multipart_uploads
               (upload_id, bucket, key, content_type, created_at)
               VALUES (?, ?, ?, ?, ?)""",
            (
                upload.upload_id,
                upload.bucket,
                upload.key,
                upload.content_type,
                upload.created_at,
            ),
        )
        conn.commit()

    def get_multipart_upload(self, upload_id: str) -> Optional[MultipartUpload]:
        conn = self._get_conn()
        row = conn.execute(
            "SELECT * FROM multipart_uploads WHERE upload_id = ? AND is_complete = 0 AND is_aborted = 0",
            (upload_id,),
        ).fetchone()
        if not row:
            return None

        parts_rows = conn.execute(
            "SELECT * FROM upload_parts WHERE upload_id = ? ORDER BY part_number",
            (upload_id,),
        ).fetchall()

        parts = {
            r["part_number"]: PartInfo(
                part_number=r["part_number"],
                size=r["size"],
                etag=r["etag"],
                volume_path=r["volume_path"],
            )
            for r in parts_rows
        }

        return MultipartUpload(
            upload_id=row["upload_id"],
            bucket=row["bucket"],
            key=row["key"],
            content_type=row["content_type"],
            created_at=row["created_at"],
            parts=parts,
        )

    def put_upload_part(self, upload_id: str, part: PartInfo) -> None:
        conn = self._get_conn()
        conn.execute(
            """INSERT OR REPLACE INTO upload_parts
               (upload_id, part_number, size, etag, volume_path)
               VALUES (?, ?, ?, ?, ?)""",
            (upload_id, part.part_number, part.size, part.etag, part.volume_path),
        )
        conn.commit()

    def complete_multipart_upload(self, upload_id: str) -> None:
        conn = self._get_conn()
        conn.execute(
            "UPDATE multipart_uploads SET is_complete = 1 WHERE upload_id = ?",
            (upload_id,),
        )
        conn.commit()

    def abort_multipart_upload(self, upload_id: str) -> None:
        conn = self._get_conn()
        conn.execute(
            "UPDATE multipart_uploads SET is_aborted = 1 WHERE upload_id = ?",
            (upload_id,),
        )
        conn.commit()

    def list_multipart_uploads(self, bucket: str) -> list[MultipartUpload]:
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT * FROM multipart_uploads WHERE bucket = ? AND is_complete = 0 AND is_aborted = 0",
            (bucket,),
        ).fetchall()
        return [
            MultipartUpload(
                upload_id=r["upload_id"],
                bucket=r["bucket"],
                key=r["key"],
                content_type=r["content_type"],
                created_at=r["created_at"],
            )
            for r in rows
        ]

    # --- Helpers ---

    def _row_to_object(self, row: sqlite3.Row) -> ObjectMetadata:
        return ObjectMetadata(
            bucket=row["bucket"],
            key=row["key"],
            size=row["size"],
            etag=row["etag"],
            content_type=row["content_type"],
            storage_class=StorageClass(row["storage_class"]),
            created_at=row["created_at"],
            last_accessed=row["last_accessed"],
            last_modified=row["last_modified"],
            version_id=row["version_id"],
            node_id=row["node_id"],
            volume_path=row["volume_path"],
            is_deleted=bool(row["is_deleted"]),
        )
