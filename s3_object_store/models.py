"""Data models for S3 object store metadata."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


class StorageClass(str, Enum):
    STANDARD = "STANDARD"
    INFREQUENT_ACCESS = "INFREQUENT_ACCESS"
    ARCHIVE = "ARCHIVE"


class BucketACL(str, Enum):
    PRIVATE = "private"
    PUBLIC_READ = "public-read"
    PUBLIC_READ_WRITE = "public-read-write"


@dataclass
class ObjectMetadata:
    """Metadata for a stored object — represents a row in the metadata KV store."""

    bucket: str
    key: str
    size: int
    etag: str
    content_type: str
    storage_class: StorageClass = StorageClass.STANDARD
    created_at: float = field(default_factory=time.time)
    last_accessed: float = field(default_factory=time.time)
    last_modified: float = field(default_factory=time.time)
    version_id: Optional[str] = None
    # Internal storage location — not exposed to users
    node_id: Optional[str] = None
    volume_path: Optional[str] = None
    is_deleted: bool = False

    def to_dict(self) -> dict:
        return {
            "bucket": self.bucket,
            "key": self.key,
            "size": self.size,
            "etag": self.etag,
            "content_type": self.content_type,
            "storage_class": self.storage_class.value,
            "created_at": self.created_at,
            "last_accessed": self.last_accessed,
            "last_modified": self.last_modified,
            "version_id": self.version_id,
        }


@dataclass
class BucketMetadata:
    """Metadata for a bucket."""

    name: str
    created_at: float = field(default_factory=time.time)
    acl: BucketACL = BucketACL.PRIVATE
    owner: str = "default"


@dataclass
class MultipartUpload:
    """Tracks an in-progress multipart upload."""

    upload_id: str
    bucket: str
    key: str
    content_type: str
    created_at: float = field(default_factory=time.time)
    parts: dict[int, PartInfo] = field(default_factory=dict)
    is_complete: bool = False
    is_aborted: bool = False


@dataclass
class PartInfo:
    """Info about a single uploaded part."""

    part_number: int
    size: int
    etag: str
    volume_path: str
