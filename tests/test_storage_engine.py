"""Tests for the core storage engine and metadata store."""

import os
import tempfile

import pytest

from s3_object_store.metadata_store import MetadataStore
from s3_object_store.models import (
    BucketMetadata,
    MultipartUpload,
    ObjectMetadata,
    PartInfo,
    StorageClass,
)
from s3_object_store.storage_engine import StorageEngine


@pytest.fixture
def tmp_dir():
    with tempfile.TemporaryDirectory() as d:
        yield d


@pytest.fixture
def engine(tmp_dir):
    return StorageEngine(tmp_dir)


@pytest.fixture
def meta():
    return MetadataStore(":memory:")


# --- StorageEngine Tests ---


class TestStorageEngine:
    def test_put_and_get(self, engine):
        data = b"Hello, S3 Object Store!"
        etag, volume_path = engine.put_object("test-bucket", "test.txt", data)

        assert etag is not None
        assert volume_path is not None

        retrieved = engine.get_object(volume_path)
        assert retrieved == data

    def test_put_generates_md5_etag(self, engine):
        import hashlib

        data = b"test data"
        etag, _ = engine.put_object("bucket", "key", data)
        expected = hashlib.md5(data).hexdigest()
        assert etag == expected

    def test_get_nonexistent(self, engine):
        result = engine.get_object("nonexistent/path.blob")
        assert result is None

    def test_delete(self, engine):
        data = b"delete me"
        _, volume_path = engine.put_object("bucket", "key", data)
        assert engine.delete_object(volume_path) is True
        assert engine.get_object(volume_path) is None

    def test_delete_nonexistent(self, engine):
        assert engine.delete_object("nonexistent.blob") is False

    def test_storage_tiers(self, engine):
        data = b"tiered data"
        _, path_std = engine.put_object("b", "k", data, StorageClass.STANDARD)
        _, path_ia = engine.put_object("b", "k2", data, StorageClass.INFREQUENT_ACCESS)
        _, path_ar = engine.put_object("b", "k3", data, StorageClass.ARCHIVE)

        assert "ssd_tier" in path_std
        assert "hdd_tier" in path_ia
        assert "archive_tier" in path_ar

    def test_move_to_tier(self, engine):
        data = b"move me"
        _, volume_path = engine.put_object("b", "k", data, StorageClass.STANDARD)
        assert "ssd_tier" in volume_path

        new_path = engine.move_to_tier(volume_path, StorageClass.ARCHIVE)
        assert new_path is not None
        assert "archive_tier" in new_path
        assert engine.get_object(new_path) == data
        assert engine.get_object(volume_path) is None  # old path gone

    def test_store_and_assemble_parts(self, engine):
        upload_id = "test-upload-123"
        part1_data = b"part1-data-"
        part2_data = b"part2-data-"

        etag1, path1 = engine.store_part(upload_id, 1, part1_data)
        etag2, path2 = engine.store_part(upload_id, 2, part2_data)

        parts = {
            1: PartInfo(part_number=1, size=len(part1_data), etag=etag1, volume_path=path1),
            2: PartInfo(part_number=2, size=len(part2_data), etag=etag2, volume_path=path2),
        }

        etag, volume_path, total_size = engine.assemble_parts(parts, "bucket", "key")
        assert total_size == len(part1_data) + len(part2_data)
        assert "-2" in etag  # multipart etag format

        assembled = engine.get_object(volume_path)
        assert assembled == part1_data + part2_data

    def test_cleanup_parts(self, engine):
        upload_id = "cleanup-test"
        engine.store_part(upload_id, 1, b"data")
        engine.cleanup_parts(upload_id)
        # Part directory should be gone
        assert not (engine._base_path / "tmp" / upload_id).exists()

    def test_tier_usage(self, engine):
        engine.put_object("b", "k1", b"x" * 100, StorageClass.STANDARD)
        engine.put_object("b", "k2", b"y" * 200, StorageClass.STANDARD)
        engine.put_object("b", "k3", b"z" * 50, StorageClass.ARCHIVE)

        usage = engine.get_tier_usage()
        assert usage["STANDARD"]["file_count"] == 2
        assert usage["STANDARD"]["total_bytes"] == 300
        assert usage["ARCHIVE"]["file_count"] == 1
        assert usage["ARCHIVE"]["total_bytes"] == 50


# --- MetadataStore Tests ---


class TestMetadataStore:
    def test_create_and_get_bucket(self, meta):
        bucket = BucketMetadata(name="my-bucket")
        meta.create_bucket(bucket)
        retrieved = meta.get_bucket("my-bucket")
        assert retrieved is not None
        assert retrieved.name == "my-bucket"

    def test_get_nonexistent_bucket(self, meta):
        assert meta.get_bucket("nope") is None

    def test_list_buckets(self, meta):
        meta.create_bucket(BucketMetadata(name="alpha"))
        meta.create_bucket(BucketMetadata(name="beta"))
        buckets = meta.list_buckets()
        assert [b.name for b in buckets] == ["alpha", "beta"]

    def test_delete_empty_bucket(self, meta):
        meta.create_bucket(BucketMetadata(name="empty"))
        assert meta.delete_bucket("empty") is True
        assert meta.get_bucket("empty") is None

    def test_delete_nonempty_bucket(self, meta):
        meta.create_bucket(BucketMetadata(name="full"))
        obj = ObjectMetadata(
            bucket="full", key="test.txt", size=10, etag="abc", content_type="text/plain"
        )
        meta.put_object(obj)
        assert meta.delete_bucket("full") is False

    def test_put_and_get_object(self, meta):
        meta.create_bucket(BucketMetadata(name="b"))
        obj = ObjectMetadata(
            bucket="b", key="dir/file.txt", size=1024, etag="abc123",
            content_type="text/plain", volume_path="/ssd/a1/b2/blob.blob"
        )
        meta.put_object(obj)
        retrieved = meta.get_object("b", "dir/file.txt")
        assert retrieved is not None
        assert retrieved.size == 1024
        assert retrieved.etag == "abc123"

    def test_delete_object(self, meta):
        meta.create_bucket(BucketMetadata(name="b"))
        obj = ObjectMetadata(
            bucket="b", key="del.txt", size=10, etag="x", content_type="text/plain"
        )
        meta.put_object(obj)
        assert meta.delete_object("b", "del.txt") is True
        assert meta.get_object("b", "del.txt") is None

    def test_list_objects_with_prefix(self, meta):
        meta.create_bucket(BucketMetadata(name="b"))
        for key in ["photos/cat.jpg", "photos/dog.jpg", "docs/readme.md"]:
            meta.put_object(
                ObjectMetadata(bucket="b", key=key, size=10, etag="x", content_type="app/octet")
            )

        objects, prefixes = meta.list_objects("b", prefix="photos/")
        assert len(objects) == 2
        assert all(o.key.startswith("photos/") for o in objects)

    def test_list_objects_with_delimiter(self, meta):
        meta.create_bucket(BucketMetadata(name="b"))
        for key in ["photos/cat.jpg", "photos/dog.jpg", "docs/readme.md", "root.txt"]:
            meta.put_object(
                ObjectMetadata(bucket="b", key=key, size=10, etag="x", content_type="app/octet")
            )

        objects, prefixes = meta.list_objects("b", prefix="", delimiter="/")
        assert len(objects) == 1  # root.txt
        assert objects[0].key == "root.txt"
        assert "docs/" in prefixes
        assert "photos/" in prefixes

    def test_multipart_upload_lifecycle(self, meta):
        meta.create_bucket(BucketMetadata(name="b"))
        upload = MultipartUpload(
            upload_id="up-123", bucket="b", key="big.bin", content_type="app/octet"
        )
        meta.create_multipart_upload(upload)

        retrieved = meta.get_multipart_upload("up-123")
        assert retrieved is not None
        assert retrieved.key == "big.bin"

        part = PartInfo(part_number=1, size=1000, etag="p1", volume_path="/tmp/p1")
        meta.put_upload_part("up-123", part)

        retrieved = meta.get_multipart_upload("up-123")
        assert 1 in retrieved.parts

        meta.complete_multipart_upload("up-123")
        assert meta.get_multipart_upload("up-123") is None  # completed = not active

    def test_abort_multipart_upload(self, meta):
        meta.create_bucket(BucketMetadata(name="b"))
        upload = MultipartUpload(
            upload_id="up-456", bucket="b", key="abort.bin", content_type="app/octet"
        )
        meta.create_multipart_upload(upload)
        meta.abort_multipart_upload("up-456")
        assert meta.get_multipart_upload("up-456") is None
