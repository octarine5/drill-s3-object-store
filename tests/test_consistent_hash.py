"""Tests for consistent hash ring and replication."""

import pytest

from s3_object_store.consistent_hash import ConsistentHashRing, StorageNode
from s3_object_store.replication import ReplicationManager, XORErasureCoder


class TestConsistentHashRing:
    def test_empty_ring(self):
        ring = ConsistentHashRing()
        assert ring.get_node("any-key") is None

    def test_single_node(self):
        ring = ConsistentHashRing()
        node = StorageNode(node_id="n1", host="host1", port=8000)
        ring.add_node(node)
        assert ring.get_node("any-key").node_id == "n1"

    def test_multiple_nodes_distribution(self):
        ring = ConsistentHashRing(num_vnodes=150)
        for i in range(5):
            ring.add_node(StorageNode(node_id=f"n{i}", host=f"host{i}", port=8000))

        # Distribute 1000 keys and check balance
        counts = {}
        for i in range(1000):
            node = ring.get_node(f"bucket/key-{i}")
            counts[node.node_id] = counts.get(node.node_id, 0) + 1

        # Each node should get roughly 200 keys (20% ± 10%)
        for node_id, count in counts.items():
            assert 100 < count < 350, f"Node {node_id} got {count} keys — unbalanced"

    def test_node_removal(self):
        ring = ConsistentHashRing(num_vnodes=50)
        ring.add_node(StorageNode(node_id="n1", host="h1", port=8000))
        ring.add_node(StorageNode(node_id="n2", host="h2", port=8000))

        # Record assignments before removal
        before = {}
        for i in range(100):
            key = f"bucket/key-{i}"
            before[key] = ring.get_node(key).node_id

        ring.remove_node("n2")

        # All keys should now go to n1
        for i in range(100):
            key = f"bucket/key-{i}"
            assert ring.get_node(key).node_id == "n1"

    def test_minimal_redistribution(self):
        """Adding a node should only move keys that hash to its range."""
        ring = ConsistentHashRing(num_vnodes=50)
        for i in range(3):
            ring.add_node(StorageNode(node_id=f"n{i}", host=f"h{i}", port=8000))

        before = {}
        for i in range(500):
            key = f"bucket/key-{i}"
            before[key] = ring.get_node(key).node_id

        # Add a 4th node
        ring.add_node(StorageNode(node_id="n3", host="h3", port=8000))

        moved = 0
        for i in range(500):
            key = f"bucket/key-{i}"
            after = ring.get_node(key).node_id
            if before[key] != after:
                moved += 1

        # Ideally ~25% of keys move. Allow up to 40%.
        assert moved < 200, f"{moved} keys moved — too much redistribution"

    def test_unhealthy_node_skipped(self):
        ring = ConsistentHashRing(num_vnodes=50)
        n1 = StorageNode(node_id="n1", host="h1", port=8000)
        n2 = StorageNode(node_id="n2", host="h2", port=8000)
        ring.add_node(n1)
        ring.add_node(n2)

        # Make n1 unhealthy
        n1.is_healthy = False

        # All keys should route to n2
        for i in range(100):
            node = ring.get_node(f"bucket/key-{i}")
            assert node.node_id == "n2"

    def test_replica_nodes(self):
        ring = ConsistentHashRing(num_vnodes=50)
        for i in range(5):
            ring.add_node(StorageNode(node_id=f"n{i}", host=f"h{i}", port=8000))

        replicas = ring.get_replica_nodes("bucket/key", count=3)
        assert len(replicas) == 3
        # All should be distinct
        ids = [r.node_id for r in replicas]
        assert len(set(ids)) == 3


class TestReplicationManager:
    def setup_method(self):
        self.ring = ConsistentHashRing(num_vnodes=50)
        for i in range(5):
            self.ring.add_node(
                StorageNode(node_id=f"n{i}", host=f"h{i}", port=8000)
            )
        self.repl = ReplicationManager(self.ring, replication_factor=3)

    def test_plan_write(self):
        nodes = self.repl.plan_write("bucket", "key")
        assert len(nodes) == 3

    def test_record_write_quorum_met(self):
        result = self.repl.record_write(
            "bucket", "key", "etag123", ["n0", "n1", "n2"], []
        )
        assert result.success is True
        assert result.quorum_met is True

    def test_record_write_quorum_not_met(self):
        result = self.repl.record_write(
            "bucket", "key", "etag123", ["n0"], ["n1", "n2"]
        )
        assert result.success is False
        assert result.quorum_met is False

    def test_handle_node_failure(self):
        self.repl.record_write("b", "k1", "e1", ["n0", "n1", "n2"], [])
        self.repl.record_write("b", "k2", "e2", ["n0", "n3", "n4"], [])

        affected = self.repl.handle_node_failure("n0")
        assert len(affected) == 2

    def test_find_under_replicated(self):
        self.repl.record_write("b", "k", "e", ["n0", "n1", "n2"], [])
        self.repl.handle_node_failure("n1")

        under = self.repl.find_under_replicated()
        assert len(under) == 1


class TestXORErasureCoder:
    def test_parity_and_recovery(self):
        chunks = [b"aaaa", b"bbbb", b"cccc"]
        parity = XORErasureCoder.compute_parity(chunks)

        # Lose chunk 1
        remaining = [chunks[0], chunks[2]]
        recovered = XORErasureCoder.recover_chunk(remaining, parity, 1)
        assert recovered == chunks[1]

    def test_split_into_chunks(self):
        data = b"Hello, World! This is erasure coding."
        chunks = XORErasureCoder.split_into_chunks(data, 4)
        assert len(chunks) == 4
        assert b"".join(chunks) == data

    def test_full_cycle(self):
        """Split → compute parity → lose a chunk → recover."""
        data = b"This is important data that must survive disk failure!"
        chunks = XORErasureCoder.split_into_chunks(data, 3)
        parity = XORErasureCoder.compute_parity(chunks)

        # Simulate losing chunk index 2
        remaining = [chunks[0], chunks[1]]
        recovered = XORErasureCoder.recover_chunk(remaining, parity, 2)
        assert recovered[: len(chunks[2])] == chunks[2]
