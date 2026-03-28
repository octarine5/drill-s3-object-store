"""Pre-signed URL generation and validation.

Pre-signed URLs allow time-limited access to objects without requiring
authentication on every request. The URL contains:
- The bucket/key path
- An expiration timestamp
- An HMAC signature proving the URL was issued by an authorized party

This is how S3 handles temporary public access to private objects.
"""

from __future__ import annotations

import hashlib
import hmac
import time
import urllib.parse
from dataclasses import dataclass
from typing import Optional


@dataclass
class PresignedURLConfig:
    """Configuration for pre-signed URL generation."""

    secret_key: str
    base_url: str = "http://localhost:8000"
    default_expiry_seconds: int = 3600  # 1 hour


class PresignedURLManager:
    """Generates and validates pre-signed URLs."""

    def __init__(self, config: PresignedURLConfig):
        self._config = config

    def generate_get_url(
        self,
        bucket: str,
        key: str,
        expires_in: Optional[int] = None,
    ) -> str:
        """Generate a pre-signed GET URL for an object."""
        expiry = expires_in or self._config.default_expiry_seconds
        expires_at = int(time.time()) + expiry

        path = f"/{bucket}/{key}"
        string_to_sign = f"GET\n{path}\n{expires_at}"
        signature = self._sign(string_to_sign)

        params = urllib.parse.urlencode(
            {
                "X-Expires": expires_at,
                "X-Signature": signature,
            }
        )

        return f"{self._config.base_url}{path}?{params}"

    def generate_put_url(
        self,
        bucket: str,
        key: str,
        content_type: str = "application/octet-stream",
        expires_in: Optional[int] = None,
    ) -> str:
        """Generate a pre-signed PUT URL for uploading an object."""
        expiry = expires_in or self._config.default_expiry_seconds
        expires_at = int(time.time()) + expiry

        path = f"/{bucket}/{key}"
        string_to_sign = f"PUT\n{path}\n{content_type}\n{expires_at}"
        signature = self._sign(string_to_sign)

        params = urllib.parse.urlencode(
            {
                "X-Expires": expires_at,
                "X-Signature": signature,
                "X-Content-Type": content_type,
            }
        )

        return f"{self._config.base_url}{path}?{params}"

    def validate_get_url(self, path: str, expires_at: int, signature: str) -> bool:
        """Validate a pre-signed GET URL."""
        if time.time() > expires_at:
            return False

        string_to_sign = f"GET\n{path}\n{expires_at}"
        expected_sig = self._sign(string_to_sign)
        return hmac.compare_digest(signature, expected_sig)

    def validate_put_url(
        self, path: str, content_type: str, expires_at: int, signature: str
    ) -> bool:
        """Validate a pre-signed PUT URL."""
        if time.time() > expires_at:
            return False

        string_to_sign = f"PUT\n{path}\n{content_type}\n{expires_at}"
        expected_sig = self._sign(string_to_sign)
        return hmac.compare_digest(signature, expected_sig)

    def _sign(self, string_to_sign: str) -> str:
        """Create HMAC-SHA256 signature."""
        return hmac.new(
            self._config.secret_key.encode(),
            string_to_sign.encode(),
            hashlib.sha256,
        ).hexdigest()
