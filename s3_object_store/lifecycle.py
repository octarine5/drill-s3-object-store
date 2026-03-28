"""Storage lifecycle management — automatic tiering between SSD/HDD/Archive.

Lifecycle policies define rules for when objects should transition between
storage classes based on access patterns. This simulates AWS S3 Lifecycle
configurations.

Design:
- Background worker periodically scans objects
- Applies transition rules based on last_accessed timestamp
- Moves data between tiers via the storage engine
- Updates metadata to reflect new storage class
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Optional

from .metadata_store import MetadataStore
from .models import StorageClass
from .storage_engine import StorageEngine


@dataclass
class LifecycleRule:
    """A lifecycle transition rule."""

    name: str
    from_class: StorageClass
    to_class: StorageClass
    days_since_access: int  # transition after N days without access
    prefix: str = ""  # optional key prefix filter


@dataclass
class LifecycleTransitionResult:
    """Result of running lifecycle transitions."""

    objects_scanned: int = 0
    objects_transitioned: int = 0
    bytes_moved: int = 0
    errors: list[str] = None

    def __post_init__(self):
        if self.errors is None:
            self.errors = []


class LifecycleManager:
    """Manages storage lifecycle policies and transitions."""

    DEFAULT_RULES = [
        LifecycleRule(
            name="standard-to-ia",
            from_class=StorageClass.STANDARD,
            to_class=StorageClass.INFREQUENT_ACCESS,
            days_since_access=30,
        ),
        LifecycleRule(
            name="ia-to-archive",
            from_class=StorageClass.INFREQUENT_ACCESS,
            to_class=StorageClass.ARCHIVE,
            days_since_access=90,
        ),
    ]

    def __init__(
        self,
        metadata_store: MetadataStore,
        storage_engine: StorageEngine,
        rules: Optional[list[LifecycleRule]] = None,
    ):
        self._meta = metadata_store
        self._engine = storage_engine
        self._rules = rules or self.DEFAULT_RULES

    def run_transitions(self, batch_size: int = 100) -> LifecycleTransitionResult:
        """Run one cycle of lifecycle transitions.

        In production, this runs as a background daemon on each node.
        """
        result = LifecycleTransitionResult()
        now = time.time()

        for rule in self._rules:
            cutoff = now - (rule.days_since_access * 86400)
            candidates = self._meta.get_objects_by_storage_class(
                rule.from_class, older_than=cutoff, limit=batch_size
            )

            result.objects_scanned += len(candidates)

            for obj in candidates:
                # Apply prefix filter
                if rule.prefix and not obj.key.startswith(rule.prefix):
                    continue

                if not obj.volume_path:
                    continue

                # Move the actual data
                new_path = self._engine.move_to_tier(obj.volume_path, rule.to_class)
                if new_path is None:
                    result.errors.append(
                        f"Failed to move {obj.bucket}/{obj.key}: blob not found"
                    )
                    continue

                # Update metadata
                self._meta.update_storage_class(
                    obj.bucket, obj.key, rule.to_class, new_path
                )

                result.objects_transitioned += 1
                result.bytes_moved += obj.size

        return result

    def get_rules(self) -> list[LifecycleRule]:
        return self._rules.copy()

    def add_rule(self, rule: LifecycleRule) -> None:
        self._rules.append(rule)

    def remove_rule(self, name: str) -> bool:
        before = len(self._rules)
        self._rules = [r for r in self._rules if r.name != name]
        return len(self._rules) < before
