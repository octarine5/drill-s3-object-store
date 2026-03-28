# S3 Object Store — Debug Traces, Problems & Bug Fixes

## Summary

| # | Severity | Category | Status |
|---|----------|----------|--------|
| 1 | CRITICAL | Route Ordering | FIXED |
| 2 | HIGH | Test Transport API | FIXED |
| 3 | MEDIUM | Design Gap | DOCUMENTED |
| 4 | MEDIUM | Design Gap | DOCUMENTED |
| 5 | LOW | Design Gap | DOCUMENTED |
| 6 | LOW | Design Gap | DOCUMENTED |

---

## Bug #1: FastAPI Route Ordering — Catch-All Swallowing Fixed Routes

**Severity**: CRITICAL
**Phase**: Phase 2 (API Layer)
**Status**: FIXED

### Problem
Routes `/health`, `/metrics`, and `/admin/nodes` returned 404. The catch-all route `/{bucket}` and `/{bucket}/{key:path}` were registered first and matched `bucket="health"`, `bucket="metrics"`, etc.

### Root Cause
FastAPI (Starlette) matches routes by **registration order**. When `/{bucket}` is defined before `/health`, a request to `/health` matches `/{bucket}` with `bucket="health"` — and since no bucket named "health" exists, it returns a 404 from the S3 error handler.

### Fix
Moved all specific routes (`/health`, `/metrics`, `/admin/*`, `/buckets/*`) to register **before** the catch-all `/{bucket}` and `/{bucket}/{key:path}` routes.

```python
# BEFORE (broken):
@app.put("/{bucket}/{key:path}")    # catches everything
async def put_object(...): ...

@app.get("/health")                  # never reached
async def health_check(): ...

# AFTER (fixed):
@app.get("/health")                  # matched first
async def health_check(): ...

@app.put("/{bucket}/{key:path}")    # fallback catch-all
async def put_object(...): ...
```

### Lesson for Interview
This is a common pitfall in API design. Production S3 services solve this by:
1. Using distinct URL prefixes (`/api/v1/` vs `/s3/`)
2. Or using virtual-hosted-style URLs (`bucketname.s3.amazonaws.com/key`)
3. Or using a separate gateway that routes by request type

### Test Coverage
- `test_health` — verifies `/health` returns 200
- `test_metrics` — verifies `/metrics` returns metrics JSON
- `test_admin_nodes` — verifies `/admin/nodes` lists cluster nodes

---

## Bug #2: httpx ASGITransport Attribute Name

**Severity**: HIGH
**Phase**: Phase 3 (Multipart Upload Tests)
**Status**: FIXED

### Problem
Test `test_multipart_upload` failed with:
```
AttributeError: 'ASGITransport' object has no attribute '_app'. Did you mean: 'app'?
```

### Root Cause
The test tried to access internal app state via `client._transport._app` but httpx's `ASGITransport` uses `.app` (no underscore prefix). This was fragile anyway — reaching into transport internals.

### Fix
Replaced the internal state access with proper API calls. The PUT handler was updated to detect `uploadId` and `partNumber` query params and route to part upload logic:

```python
# BEFORE (fragile):
app_engine = client._transport._app.state.engine
app_engine.store_part(upload_id, 1, b"part1-")

# AFTER (proper API call):
resp = await client.put(
    "/b/big.bin",
    params={"uploadId": upload_id, "partNumber": "1"},
    content=b"part1-",
)
```

This also revealed that the PUT handler needed to support multipart part upload via query params, which was a missing feature.

### Lesson for Interview
- Tests should use the public API, not internal state
- The S3 PUT endpoint multiplexes between regular PUT and part upload via query params
- This is how real S3 works: `PUT /bucket/key?partNumber=1&uploadId=xyz`

---

## Design Problem #3: Namespace vs Storage Layer Confusion

**Severity**: MEDIUM
**Phase**: Design Review
**Status**: DOCUMENTED (addressed in implementation)

### Problem
Original design asked: "Is the S3 dir exactly the file dir?"

### Analysis
No. S3 uses a **flat namespace** where keys like `photos/2024/cat.jpg` are just strings — the `/` has no special meaning at the storage level. The metadata service maps `(bucket, key)` → `(node, volume, offset)`.

### How We Addressed It
The `StorageEngine` stores blobs at opaque paths like `ssd_tier/a1/b2/{uuid}.blob`. The `MetadataStore` maps the user-visible key to this internal path. Moving/renaming an object only updates the metadata pointer — no data movement.

```
User sees:    my-bucket/photos/cat.jpg
Stored at:    ssd_tier/a1/b2/7f3a9c2d...blob
Mapping:      metadata_store[(my-bucket, photos/cat.jpg)] → ssd_tier/a1/b2/7f3a9c2d...blob
```

---

## Design Problem #4: Missing Consistency Model

**Severity**: MEDIUM
**Phase**: Design Review
**Status**: DOCUMENTED

### Problem
Original design did not specify a consistency model.

### Analysis
AWS S3 provides **strong read-after-write consistency** (since Dec 2020). This means:
- After a successful PUT, a GET immediately returns the new object
- After a DELETE, a GET immediately returns 404
- LIST operations immediately reflect PUTs and DELETEs

### How We Addressed It
Our SQLite-backed metadata store provides strong consistency by default (single-writer, WAL mode). In production:
- Metadata writes go through Raft consensus (3-node quorum)
- Reads use quorum reads or leader-only reads
- This is why the metadata service is the **most critical component**

### What to Say in Interview
"We guarantee strong read-after-write consistency through quorum writes to the metadata service. After a successful PUT response, any subsequent GET will return the new data because the metadata update was committed to a majority of metadata nodes."

---

## Design Problem #5: URL Redirection Architecture

**Severity**: LOW
**Phase**: Design Review
**Status**: DOCUMENTED

### Problem
Original notes mentioned "need to handle URL to file redirecting" without clear architecture.

### How It Works
Two-phase object access:
1. **Metadata lookup**: Client request → API gateway → metadata service → get `(node_id, volume_path)`
2. **Data fetch**: API gateway → proxy to data node → stream bytes back

Pre-signed URLs embed the routing info in the signature, so the gateway can route directly without an extra metadata lookup on common paths.

For object moves/renames: only the metadata pointer updates. No data movement. The pre-signed URL remains valid because it references the logical key, not the physical location.

---

## Design Problem #6: Capacity Math Incomplete

**Severity**: LOW
**Phase**: Design Review
**Status**: DOCUMENTED

### Problem
Original design stated numbers (100 TB, 3000 PB, 100K req/s) but didn't show the capacity math.

### Back-of-Envelope (What to Show in Interview)

**Storage**:
- 10M objects × 10 MB avg = 100 TB logical
- With 1.5x erasure coding (6+3 RS) = 150 TB raw
- At 18 TB per HDD: ~9 HDDs minimum (trivial for short-term)
- Long-term 3 EB = 3,000,000 TB → ~170K HDDs at 1.5x overhead

**Throughput**:
- 100K req/s × 10 MB = 1 TB/s aggregate bandwidth
- Single 25 Gbps NIC = ~3 GB/s → need ~330 nodes for bandwidth
- NVMe SSD: ~500K IOPS, ~3 GB/s sequential → need ~330 SSDs

**Metadata**:
- 10M objects × ~1 KB metadata = ~10 GB → fits in RAM on a single node
- 100K lookups/s → trivially handled by in-memory index
- Replicate 3x for availability

**Key Insight**: At this scale, the bottleneck is **network bandwidth**, not disk I/O or metadata lookups. The system is fundamentally a bandwidth distribution problem.

---

## Test Results

```
65 passed in 0.59s

Tests by module:
- test_storage_engine.py    — 22 tests (storage engine + metadata store)
- test_api.py               — 19 tests (REST API integration)
- test_consistent_hash.py   — 15 tests (hash ring + replication + erasure coding)
- test_presigned_url.py     —  7 tests (URL signing/validation)
- test_lifecycle.py          —  3 tests (storage tiering)
```

---

## Architecture Trace — Request Flow

### PUT Object Flow
```
Client → PUT /bucket/key (body: bytes)
  → API Gateway (metrics middleware: track request)
    → Route: /{bucket}/{key:path}
      → Check bucket exists (MetadataStore.get_bucket)
      → Check pre-signed URL if present
      → StorageEngine.put_object(bucket, key, data)
        → Generate blob_id (UUID)
        → Compute etag (MD5)
        → Shard: blob_id[:2]/blob_id[2:4]/
        → Write to: ssd_tier/{shard1}/{shard2}/{blob_id}.blob
        → Return (etag, volume_path)
      → MetadataStore.put_object(ObjectMetadata)
        → INSERT OR REPLACE into objects table
      → Return 200 + ETag header
```

### GET Object Flow
```
Client → GET /bucket/key
  → API Gateway
    → Route: /{bucket}/{key:path}
      → MetadataStore.get_object(bucket, key)
        → SELECT from objects WHERE bucket=? AND key=? AND is_deleted=0
        → Return ObjectMetadata (includes volume_path)
      → StorageEngine.get_object(volume_path)
        → Read bytes from ssd_tier/{shard}/{blob_id}.blob
      → MetadataStore.update_last_accessed(bucket, key, now)
      → Return bytes + Content-Type + ETag + storage class headers
```

### Multipart Upload Flow
```
1. POST /bucket/key?uploads         → Create upload, return upload_id
2. PUT /bucket/key?uploadId=X&partNumber=1  → Store part 1
3. PUT /bucket/key?uploadId=X&partNumber=2  → Store part 2
4. POST /bucket/key?uploadId=X      → Assemble parts → final object
```

### Consistent Hash Routing Flow
```
Request for bucket/key
  → partition_key = "bucket/key"
  → hash = MD5(partition_key)[:8] → 32-bit int
  → bisect into sorted ring → find clockwise node
  → if unhealthy: walk ring clockwise to next healthy
  → for replication: walk ring for N distinct node_ids
```
