"""Consistent hash ring for partition-based routing.

In production, this distributes objects across a cluster of data nodes.
Each node owns a range of the hash ring. Virtual nodes ensure even distribution.

Key design decisions:
- Uses MD5 hash (fast, uniform distribution — cryptographic strength not needed here)
- Virtual nodes (vnodes) prevent hotspots when nodes join/leave
- Partition key = bucket + "/" + object_key (prefix-aware routing)
"""

from __future__ import annotations

import hashlib
import bisect
from dataclasses import dataclass, field
from typing import Optional


@dataclass
class StorageNode:
    """A storage node in the cluster."""

    node_id: str
    host: str
    port: int
    capacity_gb: int = 1000
    is_healthy: bool = True
    assigned_keys: int = 0


class ConsistentHashRing:
    """Consistent hash ring with virtual nodes for object routing."""

    def __init__(self, num_vnodes: int = 150):
        self._num_vnodes = num_vnodes
        self._ring: list[int] = []  # sorted hash positions
        self._ring_map: dict[int, str] = {}  # hash position → node_id
        self._nodes: dict[str, StorageNode] = {}

    def add_node(self, node: StorageNode) -> list[tuple[str, str]]:
        """Add a node to the ring. Returns list of (key_hash, old_node) that need rebalancing."""
        self._nodes[node.node_id] = node
        rebalance_hints = []

        for i in range(self._num_vnodes):
            vnode_key = f"{node.node_id}:vnode{i}"
            h = self._hash(vnode_key)

            # Check if any existing keys would be reassigned
            if self._ring:
                pos = bisect.bisect_right(self._ring, h)
                if pos < len(self._ring):
                    old_node = self._ring_map[self._ring[pos]]
                    if old_node != node.node_id:
                        rebalance_hints.append((str(h), old_node))

            self._ring_map[h] = node.node_id
            bisect.insort(self._ring, h)

        return rebalance_hints

    def remove_node(self, node_id: str) -> list[int]:
        """Remove a node from the ring. Returns hash positions that were removed."""
        if node_id not in self._nodes:
            return []

        removed_positions = []
        for i in range(self._num_vnodes):
            vnode_key = f"{node_id}:vnode{i}"
            h = self._hash(vnode_key)
            if h in self._ring_map:
                del self._ring_map[h]
                self._ring.remove(h)
                removed_positions.append(h)

        del self._nodes[node_id]
        return removed_positions

    def get_node(self, key: str) -> Optional[StorageNode]:
        """Get the primary node for a given object key."""
        if not self._ring:
            return None

        h = self._hash(key)
        pos = bisect.bisect_right(self._ring, h)
        if pos >= len(self._ring):
            pos = 0  # wrap around

        node_id = self._ring_map[self._ring[pos]]
        node = self._nodes[node_id]

        # Skip unhealthy nodes
        if not node.is_healthy:
            return self._get_next_healthy_node(pos)

        return node

    def get_replica_nodes(self, key: str, count: int = 3) -> list[StorageNode]:
        """Get N distinct nodes for replication (primary + replicas)."""
        if not self._ring or count > len(self._nodes):
            return list(self._nodes.values())[:count]

        h = self._hash(key)
        pos = bisect.bisect_right(self._ring, h)

        nodes_seen = set()
        result = []
        checked = 0

        while len(result) < count and checked < len(self._ring):
            idx = (pos + checked) % len(self._ring)
            node_id = self._ring_map[self._ring[idx]]
            if node_id not in nodes_seen and self._nodes[node_id].is_healthy:
                nodes_seen.add(node_id)
                result.append(self._nodes[node_id])
            checked += 1

        return result

    def get_partition_key(self, bucket: str, key: str) -> str:
        """Derive the partition key from bucket and object key.

        This is what gets hashed to determine placement.
        In production, you might use just the bucket or a key prefix
        to keep related objects co-located.
        """
        return f"{bucket}/{key}"

    def get_node_count(self) -> int:
        return len(self._nodes)

    def get_ring_size(self) -> int:
        return len(self._ring)

    def get_all_nodes(self) -> list[StorageNode]:
        return list(self._nodes.values())

    def _get_next_healthy_node(self, start_pos: int) -> Optional[StorageNode]:
        for i in range(1, len(self._ring)):
            pos = (start_pos + i) % len(self._ring)
            node_id = self._ring_map[self._ring[pos]]
            if self._nodes[node_id].is_healthy:
                return self._nodes[node_id]
        return None

    @staticmethod
    def _hash(key: str) -> int:
        """Hash a key to a position on the ring (0 to 2^32-1)."""
        digest = hashlib.md5(key.encode()).hexdigest()
        return int(digest[:8], 16)
