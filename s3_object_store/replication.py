"""Replication and durability layer.

Provides:
1. Configurable replication factor (write to N replicas)
2. Quorum reads/writes for consistency
3. Simple XOR-based erasure coding demonstration
4. Failure detection and re-replication triggers

In production this would use Reed-Solomon erasure coding (e.g., 6+3 scheme)
and cross-rack/cross-AZ placement policies.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Optional

from .consistent_hash import ConsistentHashRing, StorageNode


@dataclass
class ReplicaInfo:
    """Tracks where replicas of an object are stored."""

    bucket: str
    key: str
    primary_node: str
    replica_nodes: list[str]
    etag: str
    parity_node: Optional[str] = None  # for erasure coding demo


@dataclass
class WriteResult:
    """Result of a replicated write operation."""

    success: bool
    nodes_written: list[str]
    nodes_failed: list[str]
    quorum_met: bool


class ReplicationManager:
    """Manages object replication across storage nodes."""

    def __init__(
        self,
        hash_ring: ConsistentHashRing,
        replication_factor: int = 3,
        write_quorum: int = 2,
        read_quorum: int = 1,
    ):
        self._ring = hash_ring
        self._replication_factor = replication_factor
        self._write_quorum = write_quorum
        self._read_quorum = read_quorum
        # In-memory replica registry (in prod: stored in metadata service)
        self._replicas: dict[str, ReplicaInfo] = {}

    def plan_write(self, bucket: str, key: str) -> list[StorageNode]:
        """Determine which nodes should receive replicas for a write.

        Returns ordered list: [primary, replica1, replica2, ...].
        """
        partition_key = self._ring.get_partition_key(bucket, key)
        return self._ring.get_replica_nodes(partition_key, self._replication_factor)

    def record_write(
        self,
        bucket: str,
        key: str,
        etag: str,
        nodes_written: list[str],
        nodes_failed: list[str],
    ) -> WriteResult:
        """Record the result of a replicated write.

        Checks if write quorum was met and stores replica info.
        """
        quorum_met = len(nodes_written) >= self._write_quorum
        replica_key = f"{bucket}/{key}"

        if quorum_met and nodes_written:
            self._replicas[replica_key] = ReplicaInfo(
                bucket=bucket,
                key=key,
                primary_node=nodes_written[0],
                replica_nodes=nodes_written[1:],
                etag=etag,
            )

        return WriteResult(
            success=quorum_met,
            nodes_written=nodes_written,
            nodes_failed=nodes_failed,
            quorum_met=quorum_met,
        )

    def plan_read(self, bucket: str, key: str) -> list[StorageNode]:
        """Determine which nodes to read from.

        For read quorum=1 (default), returns just the primary.
        For higher quorum, returns enough nodes to satisfy the quorum.
        """
        partition_key = self._ring.get_partition_key(bucket, key)
        return self._ring.get_replica_nodes(partition_key, self._read_quorum)

    def get_replica_info(self, bucket: str, key: str) -> Optional[ReplicaInfo]:
        """Get replica placement info for an object."""
        return self._replicas.get(f"{bucket}/{key}")

    def find_under_replicated(self) -> list[ReplicaInfo]:
        """Find objects that have fewer replicas than the replication factor.

        This is triggered when a node goes down — the system needs to
        re-replicate objects that were on that node.
        """
        under_replicated = []
        for replica_info in self._replicas.values():
            total = 1 + len(replica_info.replica_nodes)  # primary + replicas
            if total < self._replication_factor:
                under_replicated.append(replica_info)
        return under_replicated

    def handle_node_failure(self, failed_node_id: str) -> list[ReplicaInfo]:
        """Handle a node failure — find all objects that need re-replication.

        Returns list of objects that lost a replica on the failed node.
        """
        affected = []
        for replica_info in self._replicas.values():
            all_nodes = [replica_info.primary_node] + replica_info.replica_nodes
            if failed_node_id in all_nodes:
                # Remove failed node from replica list
                if replica_info.primary_node == failed_node_id:
                    if replica_info.replica_nodes:
                        replica_info.primary_node = replica_info.replica_nodes.pop(0)
                    else:
                        replica_info.primary_node = ""
                else:
                    replica_info.replica_nodes = [
                        n for n in replica_info.replica_nodes if n != failed_node_id
                    ]
                affected.append(replica_info)
        return affected


# --- Simple Erasure Coding Demo ---


class XORErasureCoder:
    """XOR-based parity for erasure coding demonstration.

    Real systems use Reed-Solomon (e.g., ISA-L library) for k+m coding.
    XOR parity is the simplest case: can recover from 1 chunk loss.
    """

    @staticmethod
    def compute_parity(chunks: list[bytes]) -> bytes:
        """Compute XOR parity across chunks.

        All chunks must be the same size (pad if needed).
        """
        if not chunks:
            raise ValueError("Need at least one chunk")

        max_len = max(len(c) for c in chunks)
        # Pad chunks to same length
        padded = [c.ljust(max_len, b"\x00") for c in chunks]

        parity = bytearray(max_len)
        for chunk in padded:
            for i in range(max_len):
                parity[i] ^= chunk[i]

        return bytes(parity)

    @staticmethod
    def recover_chunk(
        remaining_chunks: list[bytes], parity: bytes, missing_index: int
    ) -> bytes:
        """Recover a missing chunk using XOR parity and remaining chunks.

        XOR property: if A ^ B ^ C = P, then A = B ^ C ^ P
        """
        max_len = len(parity)
        padded = [c.ljust(max_len, b"\x00") for c in remaining_chunks]

        recovered = bytearray(parity)
        for chunk in padded:
            for i in range(max_len):
                recovered[i] ^= chunk[i]

        return bytes(recovered)

    @staticmethod
    def split_into_chunks(data: bytes, num_chunks: int) -> list[bytes]:
        """Split data into roughly equal chunks."""
        chunk_size = (len(data) + num_chunks - 1) // num_chunks
        return [data[i : i + chunk_size] for i in range(0, len(data), chunk_size)]
