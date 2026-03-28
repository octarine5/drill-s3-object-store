# S3 Object Store — System Design Evaluation (Senior Staff Level)

## 1. Problem Statement

Design a large-scale S3-compatible object store supporting:

| Dimension | Target |
|-----------|--------|
| Object count | 10M+ objects |
| Object sizes | 10MB avg (docs, images, videos up to GBs) |
| Total storage (short-term) | ~100 TB |
| Total storage (long-term) | ~3000 PB (3 EB) |
| Throughput | 100K requests/sec |
| Media types | Documents, images, videos |

---

## 2. Design Evaluation — Strengths

### 2.1 Correct Identification of Bottlenecks
- **Storage I/O** is correctly identified as the primary bottleneck
- **Network bandwidth** at 100K req/s × 10MB = ~1 TB/s aggregate — this requires massive parallelism
- SSD tier / HDD tier separation is a strong instinct (hot/cold storage)

### 2.2 File-Based Directory Structure (Good Decision)
- Choosing file-based directory tree over pure NoSQL for object layout is correct for this scale
- S3 uses a flat namespace with prefix-based partitioning — the "directory" is virtual
- Real S3 stores objects as blobs on disk with metadata in a separate index

### 2.3 Prefix-Based Routing
- Mapping prefixes to node clusters is how production systems work
- Consistent hashing on the object key prefix → node assignment

---

## 3. Design Evaluation — Gaps & Issues

### 3.1 CRITICAL: Conflating File System Directories with S3 Paths
**Problem**: "Is the S3 dir exactly the file dir?" — NO.
- S3 keys are **flat strings** (e.g., `bucket/photos/2024/cat.jpg`)
- The `/` is just a character — there are no real directories
- Internally, the storage engine stores blobs with an opaque internal path
- A **metadata index** maps `(bucket, key)` → `(node, disk, offset)`

**Fix**: Separate the namespace layer (what users see) from the storage layer (where bytes live).

### 3.2 CRITICAL: Missing Metadata Service Design
**Problem**: No clear metadata store architecture.
- Need a distributed metadata service that maps: `(bucket, key)` → `{node, volume, offset, size, etag, timestamps}`
- This is the **most critical component** — it must handle 100K lookups/sec
- Options: Distributed KV store (like DynamoDB), LSM-tree based (RocksDB), or custom B-tree

### 3.3 HIGH: URL Redirection vs Direct Routing
**Problem**: "Need to handle URL to file redirecting again"
- Pre-signed URLs should resolve to the **exact node** holding the data
- Two-phase: (1) metadata lookup → get node location, (2) redirect/proxy to data node
- Don't move files on rename — update metadata pointer only (soft link approach is correct)

### 3.4 HIGH: Missing Consistency Model
- What consistency guarantees? S3 is now **strong consistency** (since Dec 2020)
- Need read-after-write consistency for PUTs
- Need consistency for LIST operations after PUT/DELETE
- This impacts metadata replication strategy

### 3.5 HIGH: Missing Replication & Durability Strategy
- 3 PB scale requires erasure coding, not just replication (saves ~50% storage vs 3x replication)
- Reed-Solomon erasure coding (e.g., 6+3 scheme: 6 data + 3 parity chunks)
- Cross-rack and cross-AZ placement for durability

### 3.6 MEDIUM: Chunked Upload Design Incomplete
- "We can chunk it but give option to user at load time" — needs more detail
- Multipart upload protocol: InitiateMultipartUpload → UploadPart → CompleteMultipartUpload
- Parts uploaded in parallel, assembled on complete
- Need part tracking in metadata, garbage collection for abandoned uploads

### 3.7 MEDIUM: Missing Load Balancing & Request Routing
- How does a request reach the correct node?
- L7 load balancer → API gateway → metadata lookup → data node
- Need to handle hot partitions (popular objects)

### 3.8 LOW: No Mention of Caching
- CDN/edge cache for hot objects
- Metadata cache (in-memory) on API nodes
- Read-through cache on SSD for HDD-stored objects

---

## 4. Recommended Architecture (Staff-Level Answer)

```
┌─────────────────────────────────────────────────────────┐
│                    Client Layer                          │
│  SDK / CLI / Console → Pre-signed URLs / REST API       │
└──────────────┬──────────────────────────────────────────┘
               │
┌──────────────▼──────────────────────────────────────────┐
│              API Gateway / Load Balancer                  │
│  L7 routing, rate limiting, auth, TLS termination        │
└──────────────┬──────────────────────────────────────────┘
               │
┌──────────────▼──────────────────────────────────────────┐
│              Request Router                               │
│  Parses bucket/key → consistent hash → target node       │
│  Handles: GET, PUT, DELETE, LIST, multipart              │
└─────┬────────────────┬──────────────────────────────────┘
      │                │
┌─────▼─────┐   ┌──────▼─────────────────────────────────┐
│ Metadata   │   │          Data Node Cluster              │
│ Service    │   │                                         │
│            │   │  ┌─────────┐ ┌─────────┐ ┌─────────┐  │
│ Distributed│   │  │ Node 1  │ │ Node 2  │ │ Node N  │  │
│ KV Store   │◄──│  │ SSD+HDD │ │ SSD+HDD │ │ SSD+HDD │  │
│ (bucket,   │   │  │ volumes │ │ volumes │ │ volumes │  │
│  key) →    │   │  └─────────┘ └─────────┘ └─────────┘  │
│  location  │   │                                         │
└────────────┘   │  Erasure coding across nodes            │
                 │  Replication factor: configurable        │
                 └─────────────────────────────────────────┘
                           │
               ┌───────────▼───────────────┐
               │   Storage Tier Manager     │
               │   Hot (SSD) ↔ Cold (HDD)  │
               │   Lifecycle policies       │
               └───────────────────────────┘
```

### Key Design Decisions

1. **Namespace**: Flat key space, prefix-based partitioning
2. **Metadata**: Distributed KV store (Raft consensus for consistency)
3. **Storage**: Erasure-coded chunks on data nodes
4. **Tiering**: SSD for hot data, HDD for cold, automatic lifecycle
5. **Routing**: Consistent hashing with virtual nodes for rebalancing
6. **Uploads**: Multipart with parallel part uploads
7. **Consistency**: Strong read-after-write via metadata quorum reads

---

## 5. Capacity Planning

### Storage
- 100 TB short-term with 1.5x erasure coding overhead = 150 TB raw
- 3 EB long-term = need massive HDD farm
- At 18 TB per HDD: ~170,000 HDDs for long-term at 1.5x overhead

### Throughput
- 100K req/s at 10MB avg = 1 TB/s aggregate bandwidth
- At 25 Gbps per node NIC: ~320 nodes minimum for bandwidth alone
- Factor in SSD IOPS: ~500K IOPS per NVMe SSD, need ~200 SSDs for random reads

### Metadata
- 10M objects × 1 KB metadata = 10 GB — fits in memory
- 100K metadata lookups/sec — single node can handle this with in-memory index
- Replicate 3x for availability

---

## 6. Interview Scoring Notes

| Area | Score | Notes |
|------|-------|-------|
| Problem decomposition | 7/10 | Good instinct on bottlenecks, missed some layers |
| Scale estimation | 6/10 | Numbers present but capacity math incomplete |
| Architecture | 6/10 | Core idea sound, missing metadata service detail |
| Trade-off analysis | 7/10 | Good NoSQL vs file-tree analysis, need more rigor |
| Consistency/durability | 4/10 | Not addressed — critical gap for staff level |
| API design | 5/10 | Mentioned URLs but no clear API contract |
| Operational concerns | 4/10 | Missing monitoring, failure modes, rebalancing |

**Overall: 5.5/10 — Needs improvement for staff level. Strong intuition, weak on completeness.**

### To reach 8+/10:
1. Always start with API contract and access patterns
2. Explicitly state consistency model
3. Draw the metadata service as a first-class component
4. Show capacity math (back-of-envelope) during the interview
5. Discuss failure modes: node failure, disk failure, network partition
6. Mention operational concerns: rebalancing, compaction, monitoring
