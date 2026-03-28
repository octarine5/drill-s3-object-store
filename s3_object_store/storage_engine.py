"""Blob storage engine — manages raw bytes on disk.

In production, this would manage volumes across SSDs and HDDs on data nodes,
with erasure coding and replication. Here we simulate with local directories.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import time
import uuid
from pathlib import Path
from typing import Optional

from .models import ObjectMetadata, PartInfo, StorageClass


class StorageEngine:
    """Local filesystem blob storage engine with tiered storage simulation."""

    # Simulated tier directories
    TIER_DIRS = {
        StorageClass.STANDARD: "ssd_tier",
        StorageClass.INFREQUENT_ACCESS: "hdd_tier",
        StorageClass.ARCHIVE: "archive_tier",
    }

    def __init__(self, base_path: str):
        self._base_path = Path(base_path)
        # Create tier directories
        for tier_dir in self.TIER_DIRS.values():
            (self._base_path / tier_dir).mkdir(parents=True, exist_ok=True)
        # Temp directory for multipart parts
        (self._base_path / "tmp").mkdir(parents=True, exist_ok=True)

    def put_object(
        self,
        bucket: str,
        key: str,
        data: bytes,
        storage_class: StorageClass = StorageClass.STANDARD,
    ) -> tuple[str, str]:
        """Store a blob and return (etag, volume_path).

        The volume_path is the internal storage location — opaque to the user.
        This separation is key: the S3 key `/photos/cat.jpg` does NOT map to
        a filesystem path `/photos/cat.jpg`. Instead, it maps to something like
        `ssd_tier/a1/b2/a1b2c3d4e5f6.blob`.
        """
        etag = hashlib.md5(data).hexdigest()
        # Generate internal path using content hash for deduplication potential
        blob_id = uuid.uuid4().hex
        tier_dir = self.TIER_DIRS[storage_class]

        # Two-level directory sharding to avoid too many files in one dir
        shard1 = blob_id[:2]
        shard2 = blob_id[2:4]
        blob_dir = self._base_path / tier_dir / shard1 / shard2
        blob_dir.mkdir(parents=True, exist_ok=True)

        blob_path = blob_dir / f"{blob_id}.blob"
        blob_path.write_bytes(data)

        volume_path = str(blob_path.relative_to(self._base_path))
        return etag, volume_path

    def get_object(self, volume_path: str) -> Optional[bytes]:
        """Read a blob by its internal volume path."""
        full_path = self._base_path / volume_path
        if not full_path.exists():
            return None
        return full_path.read_bytes()

    def delete_object(self, volume_path: str) -> bool:
        """Delete a blob from disk."""
        full_path = self._base_path / volume_path
        if not full_path.exists():
            return False
        full_path.unlink()
        return True

    def move_to_tier(
        self, volume_path: str, target_class: StorageClass
    ) -> Optional[str]:
        """Move a blob to a different storage tier. Returns new volume_path."""
        full_path = self._base_path / volume_path
        if not full_path.exists():
            return None

        # Compute new path in target tier
        blob_name = full_path.name
        shard1 = blob_name[:2]
        shard2 = blob_name[2:4]
        target_dir = self.TIER_DIRS[target_class]
        new_dir = self._base_path / target_dir / shard1 / shard2
        new_dir.mkdir(parents=True, exist_ok=True)
        new_path = new_dir / blob_name

        shutil.move(str(full_path), str(new_path))
        return str(new_path.relative_to(self._base_path))

    def store_part(self, upload_id: str, part_number: int, data: bytes) -> tuple[str, str]:
        """Store a multipart upload part. Returns (etag, volume_path)."""
        etag = hashlib.md5(data).hexdigest()
        part_dir = self._base_path / "tmp" / upload_id
        part_dir.mkdir(parents=True, exist_ok=True)

        part_path = part_dir / f"part_{part_number:05d}"
        part_path.write_bytes(data)

        volume_path = str(part_path.relative_to(self._base_path))
        return etag, volume_path

    def assemble_parts(
        self,
        parts: dict[int, PartInfo],
        bucket: str,
        key: str,
        storage_class: StorageClass = StorageClass.STANDARD,
    ) -> tuple[str, str, int]:
        """Assemble multipart parts into a single object.

        Returns (etag, volume_path, total_size).
        """
        # Read parts in order
        md5 = hashlib.md5()
        all_data = bytearray()
        for part_num in sorted(parts.keys()):
            part = parts[part_num]
            part_data = self.get_object(part.volume_path)
            if part_data is None:
                raise ValueError(f"Part {part_num} not found at {part.volume_path}")
            all_data.extend(part_data)
            md5.update(part_data)

        # S3 multipart etag format: md5-partcount
        etag = f"{md5.hexdigest()}-{len(parts)}"
        total_size = len(all_data)

        # Store assembled object
        _, volume_path = self.put_object(bucket, key, bytes(all_data), storage_class)

        return etag, volume_path, total_size

    def cleanup_parts(self, upload_id: str) -> None:
        """Remove temp parts for a multipart upload."""
        part_dir = self._base_path / "tmp" / upload_id
        if part_dir.exists():
            shutil.rmtree(str(part_dir))

    def get_tier_usage(self) -> dict[str, dict[str, int]]:
        """Get storage usage per tier."""
        usage = {}
        for storage_class, tier_dir in self.TIER_DIRS.items():
            tier_path = self._base_path / tier_dir
            total_size = 0
            file_count = 0
            for f in tier_path.rglob("*.blob"):
                total_size += f.stat().st_size
                file_count += 1
            usage[storage_class.value] = {
                "total_bytes": total_size,
                "file_count": file_count,
            }
        return usage
