"""Tests for pre-signed URL generation and validation."""

import time

import pytest

from s3_object_store.presigned_url import PresignedURLConfig, PresignedURLManager


@pytest.fixture
def manager():
    config = PresignedURLConfig(
        secret_key="test-secret-key",
        base_url="http://localhost:8000",
    )
    return PresignedURLManager(config)


class TestPresignedURL:
    def test_generate_get_url(self, manager):
        url = manager.generate_get_url("my-bucket", "photos/cat.jpg")
        assert "my-bucket/photos/cat.jpg" in url
        assert "X-Expires" in url
        assert "X-Signature" in url

    def test_generate_put_url(self, manager):
        url = manager.generate_put_url("bucket", "file.bin", "application/octet-stream")
        assert "bucket/file.bin" in url
        assert "X-Content-Type" in url

    def test_validate_get_url_valid(self, manager):
        path = "/bucket/key.txt"
        expires_at = int(time.time()) + 3600
        sig = manager._sign(f"GET\n{path}\n{expires_at}")
        assert manager.validate_get_url(path, expires_at, sig) is True

    def test_validate_get_url_expired(self, manager):
        path = "/bucket/key.txt"
        expires_at = int(time.time()) - 1  # expired
        sig = manager._sign(f"GET\n{path}\n{expires_at}")
        assert manager.validate_get_url(path, expires_at, sig) is False

    def test_validate_get_url_wrong_sig(self, manager):
        path = "/bucket/key.txt"
        expires_at = int(time.time()) + 3600
        assert manager.validate_get_url(path, expires_at, "wrong-sig") is False

    def test_validate_put_url_valid(self, manager):
        path = "/bucket/file.bin"
        ct = "image/png"
        expires_at = int(time.time()) + 3600
        sig = manager._sign(f"PUT\n{path}\n{ct}\n{expires_at}")
        assert manager.validate_put_url(path, ct, expires_at, sig) is True

    def test_validate_put_url_wrong_content_type(self, manager):
        path = "/bucket/file.bin"
        expires_at = int(time.time()) + 3600
        sig = manager._sign(f"PUT\n{path}\nimage/png\n{expires_at}")
        # Validate with different content type
        assert manager.validate_put_url(path, "text/plain", expires_at, sig) is False
