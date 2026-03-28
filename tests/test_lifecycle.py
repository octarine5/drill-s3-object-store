"""Tests for storage lifecycle management."""

import tempfile
import time

import pytest

from s3_object_store.lifecycle import LifecycleManager, LifecycleRule
from s3_object_store.metadata_store import MetadataStore
from s3_object_store.models import BucketMetadata, ObjectMetadata, StorageClass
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


class TestLifecycle:
    def test_transition_standard_to_ia(self, meta, engine):
        """Objects not accessed for 30+ days should move to IA."""
        meta.create_bucket(BucketMetadata(name="b"))

        # Store object with old access time
        etag, volume_path = engine.put_object("b", "old.txt", b"old data")
        old_time = time.time() - (31 * 86400)  # 31 days ago
        obj = ObjectMetadata(
            bucket="b",
            key="old.txt",
            size=8,
            etag=etag,
            content_type="text/plain",
            storage_class=StorageClass.STANDARD,
            last_accessed=old_time,
            volume_path=volume_path,
        )
        meta.put_object(obj)

        lifecycle = LifecycleManager(meta, engine)
        result = lifecycle.run_transitions()

        assert result.objects_transitioned == 1
        assert result.bytes_moved == 8

        # Verify object moved
        updated = meta.get_object("b", "old.txt")
        assert updated.storage_class == StorageClass.INFREQUENT_ACCESS
        assert "hdd_tier" in updated.volume_path

    def test_no_transition_for_recent_objects(self, meta, engine):
        """Recently accessed objects should NOT transition."""
        meta.create_bucket(BucketMetadata(name="b"))

        etag, volume_path = engine.put_object("b", "new.txt", b"new data")
        obj = ObjectMetadata(
            bucket="b",
            key="new.txt",
            size=8,
            etag=etag,
            content_type="text/plain",
            volume_path=volume_path,
        )
        meta.put_object(obj)

        lifecycle = LifecycleManager(meta, engine)
        result = lifecycle.run_transitions()

        assert result.objects_transitioned == 0

    def test_custom_rule(self, meta, engine):
        """Custom lifecycle rules should work."""
        meta.create_bucket(BucketMetadata(name="b"))

        etag, volume_path = engine.put_object("b", "logs/app.log", b"log data")
        old_time = time.time() - (8 * 86400)  # 8 days ago
        obj = ObjectMetadata(
            bucket="b",
            key="logs/app.log",
            size=8,
            etag=etag,
            content_type="text/plain",
            storage_class=StorageClass.STANDARD,
            last_accessed=old_time,
            volume_path=volume_path,
        )
        meta.put_object(obj)

        rules = [
            LifecycleRule(
                name="logs-to-archive",
                from_class=StorageClass.STANDARD,
                to_class=StorageClass.ARCHIVE,
                days_since_access=7,
                prefix="logs/",
            )
        ]
        lifecycle = LifecycleManager(meta, engine, rules=rules)
        result = lifecycle.run_transitions()

        assert result.objects_transitioned == 1
        updated = meta.get_object("b", "logs/app.log")
        assert updated.storage_class == StorageClass.ARCHIVE
