# S3 Object Store — Implementation Plan

## Overview

Build a working S3-compatible object store in Python that demonstrates the core concepts
from the system design. This is a **teaching implementation** — not production-ready,
but architecturally correct and demonstrative of staff-level understanding.

---

## Phase 1: Core Data Model & Storage Engine
**Goal**: Flat-file blob storage with metadata index

- [ ] Define object metadata schema (bucket, key, size, etag, content_type, timestamps)
- [ ] Implement local blob storage engine (write blob to disk, return location)
- [ ] Implement metadata store (SQLite for simplicity, represents the distributed KV)
- [ ] Implement basic PUT and GET operations
- [ ] Unit tests for storage engine

## Phase 2: API Layer (S3-Compatible REST)
**Goal**: HTTP API matching S3 semantics

- [ ] FastAPI-based REST server
- [ ] PUT object endpoint (`PUT /{bucket}/{key}`)
- [ ] GET object endpoint (`GET /{bucket}/{key}`)
- [ ] DELETE object endpoint (`DELETE /{bucket}/{key}`)
- [ ] LIST objects endpoint (`GET /{bucket}?prefix=&delimiter=`)
- [ ] HEAD object endpoint
- [ ] Bucket CRUD operations
- [ ] Error handling matching S3 error XML format

## Phase 3: Multipart Upload
**Goal**: Large file upload support with chunking

- [ ] Initiate multipart upload (returns upload_id)
- [ ] Upload part (stores part blob, tracks in metadata)
- [ ] Complete multipart upload (assembles parts, creates final object)
- [ ] Abort multipart upload (cleanup)
- [ ] List parts for an upload

## Phase 4: Storage Tiering & Lifecycle
**Goal**: SSD/HDD tier simulation with automatic migration

- [ ] Define storage classes (STANDARD, INFREQUENT_ACCESS, ARCHIVE)
- [ ] Implement tier-based storage directories (simulating SSD vs HDD)
- [ ] Access tracking (last accessed timestamp)
- [ ] Lifecycle policy engine (move objects between tiers based on rules)
- [ ] Background worker for lifecycle transitions

## Phase 5: Consistent Hashing & Partitioning
**Goal**: Distribute objects across multiple storage nodes

- [ ] Implement consistent hash ring with virtual nodes
- [ ] Partition key derivation from bucket/key
- [ ] Node registry and health tracking
- [ ] Request routing based on partition
- [ ] Rebalancing simulation when nodes join/leave

## Phase 6: Replication & Durability
**Goal**: Data durability through replication

- [ ] Configurable replication factor
- [ ] Write to N replicas on PUT
- [ ] Read from any replica on GET (with consistency check)
- [ ] Simple erasure coding demonstration (XOR-based parity)
- [ ] Failure detection and re-replication trigger

## Phase 7: Pre-signed URLs & Auth
**Goal**: Access control and URL signing

- [ ] HMAC-based pre-signed URL generation
- [ ] URL expiration validation
- [ ] Basic bucket-level ACL (public-read, private, etc.)

## Phase 8: Observability & Operations
**Goal**: Monitoring and operational tooling

- [ ] Prometheus-compatible metrics endpoint
- [ ] Request latency, throughput, error rate tracking
- [ ] Storage utilization per node/tier
- [ ] Health check endpoint
- [ ] Admin API for rebalancing triggers

---

## Tech Stack

| Component | Choice | Rationale |
|-----------|--------|-----------|
| Language | Python 3.11+ | Rapid iteration, clear for interviews |
| API Framework | FastAPI | Async, high-performance, auto-docs |
| Metadata Store | SQLite (local) | Simulates distributed KV, zero setup |
| Blob Storage | Local filesystem | Direct file I/O, simulates disk volumes |
| Hashing | hashlib + consistent hashing | Standard algorithms |
| Testing | pytest | Standard Python testing |
| Serialization | JSON / XML (S3 compat) | S3 API compatibility |
