"""S3-compatible REST API layer.

Implements the core S3 API operations:
- Bucket CRUD
- Object GET/PUT/DELETE/HEAD
- LIST with prefix/delimiter
- Multipart upload (initiate, upload part, complete, abort)
- Pre-signed URL generation
- Health and metrics endpoints

Error responses follow S3 XML format for compatibility.
"""

from __future__ import annotations

import time
import uuid
from typing import Optional
from xml.etree.ElementTree import Element, SubElement, tostring

from fastapi import FastAPI, Request, Response, Query
from .consistent_hash import ConsistentHashRing, StorageNode
from .lifecycle import LifecycleManager
from .metadata_store import MetadataStore
from .models import (
    BucketMetadata,
    MultipartUpload,
    ObjectMetadata,
    PartInfo,
    StorageClass,
)
from .presigned_url import PresignedURLConfig, PresignedURLManager
from .replication import ReplicationManager
from .storage_engine import StorageEngine


def create_app(
    storage_base_path: str = "/tmp/s3_object_store",
    db_path: str = ":memory:",
    secret_key: str = "dev-secret-key",
) -> FastAPI:
    """Create and configure the FastAPI application with all components."""

    app = FastAPI(title="S3 Object Store", version="0.1.0")

    # Initialize components
    engine = StorageEngine(storage_base_path)
    meta = MetadataStore(db_path)
    hash_ring = ConsistentHashRing(num_vnodes=150)
    replication = ReplicationManager(hash_ring, replication_factor=3)
    presigned = PresignedURLManager(
        PresignedURLConfig(secret_key=secret_key, base_url="http://localhost:8000")
    )
    lifecycle = LifecycleManager(meta, engine)

    # Add a default local node
    local_node = StorageNode(node_id="local-1", host="localhost", port=8000)
    hash_ring.add_node(local_node)

    # Store components on app for access in tests
    app.state.engine = engine
    app.state.meta = meta
    app.state.hash_ring = hash_ring
    app.state.replication = replication
    app.state.presigned = presigned
    app.state.lifecycle = lifecycle

    # --- Metrics tracking ---
    app.state.metrics = {
        "requests_total": 0,
        "requests_by_method": {},
        "errors_total": 0,
        "bytes_in": 0,
        "bytes_out": 0,
        "latency_samples": [],
    }

    @app.middleware("http")
    async def metrics_middleware(request: Request, call_next):
        start = time.time()
        app.state.metrics["requests_total"] += 1
        method = request.method
        app.state.metrics["requests_by_method"][method] = (
            app.state.metrics["requests_by_method"].get(method, 0) + 1
        )

        response = await call_next(request)

        latency = time.time() - start
        app.state.metrics["latency_samples"].append(latency)
        if len(app.state.metrics["latency_samples"]) > 1000:
            app.state.metrics["latency_samples"] = app.state.metrics[
                "latency_samples"
            ][-1000:]

        if response.status_code >= 400:
            app.state.metrics["errors_total"] += 1

        return response

    # --- S3 Error XML helper ---

    def s3_error(code: str, message: str, status: int) -> Response:
        root = Element("Error")
        SubElement(root, "Code").text = code
        SubElement(root, "Message").text = message
        return Response(
            content=tostring(root, encoding="unicode"),
            media_type="application/xml",
            status_code=status,
        )

    # =====================================================================
    # IMPORTANT: Register specific routes BEFORE catch-all /{bucket} routes.
    # FastAPI matches by registration order, so /health must come before
    # /{bucket} or it would match bucket="health".
    # =====================================================================

    # --- Observability (must be first) ---

    @app.get("/health")
    async def health_check():
        return {
            "status": "healthy",
            "nodes": hash_ring.get_node_count(),
            "ring_size": hash_ring.get_ring_size(),
        }

    @app.get("/metrics")
    async def get_metrics():
        samples = app.state.metrics["latency_samples"]
        avg_latency = sum(samples) / len(samples) if samples else 0
        p99_latency = sorted(samples)[int(len(samples) * 0.99)] if samples else 0

        return {
            "requests_total": app.state.metrics["requests_total"],
            "requests_by_method": app.state.metrics["requests_by_method"],
            "errors_total": app.state.metrics["errors_total"],
            "bytes_in": app.state.metrics["bytes_in"],
            "bytes_out": app.state.metrics["bytes_out"],
            "avg_latency_ms": round(avg_latency * 1000, 2),
            "p99_latency_ms": round(p99_latency * 1000, 2),
            "storage_usage": engine.get_tier_usage(),
        }

    @app.get("/admin/nodes")
    async def list_nodes():
        nodes = hash_ring.get_all_nodes()
        return [
            {
                "node_id": n.node_id,
                "host": n.host,
                "port": n.port,
                "is_healthy": n.is_healthy,
                "capacity_gb": n.capacity_gb,
            }
            for n in nodes
        ]

    @app.get("/admin/presign/{bucket}/{key:path}")
    async def generate_presigned_url(
        bucket: str,
        key: str,
        method: str = Query("GET"),
        expires_in: int = Query(3600),
    ):
        if method.upper() == "GET":
            url = presigned.generate_get_url(bucket, key, expires_in)
        elif method.upper() == "PUT":
            url = presigned.generate_put_url(bucket, key, expires_in=expires_in)
        else:
            return s3_error("InvalidRequest", "Method must be GET or PUT", 400)
        return {"url": url, "expires_in": expires_in}

    @app.post("/admin/lifecycle/run")
    async def run_lifecycle():
        result = lifecycle.run_transitions()
        return {
            "objects_scanned": result.objects_scanned,
            "objects_transitioned": result.objects_transitioned,
            "bytes_moved": result.bytes_moved,
            "errors": result.errors,
        }

    # --- Bucket Operations ---

    @app.put("/buckets/{bucket_name}")
    async def create_bucket(bucket_name: str):
        if meta.get_bucket(bucket_name):
            return s3_error(
                "BucketAlreadyExists",
                f"Bucket '{bucket_name}' already exists",
                409,
            )
        bucket = BucketMetadata(name=bucket_name)
        meta.create_bucket(bucket)
        return Response(status_code=200)

    @app.get("/buckets")
    async def list_buckets():
        buckets = meta.list_buckets()
        root = Element("ListAllMyBucketsResult")
        buckets_el = SubElement(root, "Buckets")
        for b in buckets:
            bucket_el = SubElement(buckets_el, "Bucket")
            SubElement(bucket_el, "Name").text = b.name
            SubElement(bucket_el, "CreationDate").text = str(b.created_at)
        return Response(
            content=tostring(root, encoding="unicode"),
            media_type="application/xml",
        )

    @app.delete("/buckets/{bucket_name}")
    async def delete_bucket(bucket_name: str):
        if not meta.get_bucket(bucket_name):
            return s3_error("NoSuchBucket", f"Bucket '{bucket_name}' not found", 404)
        if not meta.delete_bucket(bucket_name):
            return s3_error("BucketNotEmpty", "Bucket is not empty", 409)
        return Response(status_code=204)

    @app.head("/buckets/{bucket_name}")
    async def head_bucket(bucket_name: str):
        if not meta.get_bucket(bucket_name):
            return Response(status_code=404)
        return Response(status_code=200)

    # --- Object Operations (catch-all routes — must be last) ---

    @app.put("/{bucket}/{key:path}")
    async def put_object(bucket: str, key: str, request: Request):
        if not meta.get_bucket(bucket):
            return s3_error("NoSuchBucket", f"Bucket '{bucket}' not found", 404)

        # Check pre-signed URL if signature present
        sig = request.query_params.get("X-Signature")
        if sig:
            expires = int(request.query_params.get("X-Expires", 0))
            ct = request.query_params.get("X-Content-Type", "application/octet-stream")
            path = f"/{bucket}/{key}"
            if not presigned.validate_put_url(path, ct, expires, sig):
                return s3_error("AccessDenied", "Invalid or expired signature", 403)

        # Check if this is a multipart part upload
        upload_id = request.query_params.get("uploadId")
        part_number = request.query_params.get("partNumber")
        if upload_id and part_number:
            upload = meta.get_multipart_upload(upload_id)
            if not upload:
                return s3_error("NoSuchUpload", f"Upload '{upload_id}' not found", 404)
            data = await request.body()
            etag, volume_path = engine.store_part(upload_id, int(part_number), data)
            part = PartInfo(
                part_number=int(part_number),
                size=len(data),
                etag=etag,
                volume_path=volume_path,
            )
            meta.put_upload_part(upload_id, part)
            return Response(status_code=200, headers={"ETag": f'"{etag}"'})

        data = await request.body()
        content_type = request.headers.get("content-type", "application/octet-stream")

        # Store blob
        etag, volume_path = engine.put_object(bucket, key, data)

        # Store metadata
        obj = ObjectMetadata(
            bucket=bucket,
            key=key,
            size=len(data),
            etag=etag,
            content_type=content_type,
            volume_path=volume_path,
            node_id="local-1",
        )
        meta.put_object(obj)

        app.state.metrics["bytes_in"] += len(data)

        return Response(
            status_code=200,
            headers={"ETag": f'"{etag}"'},
        )

    @app.get("/{bucket}/{key:path}")
    async def get_object(bucket: str, key: str, request: Request):
        # Check pre-signed URL if signature present
        sig = request.query_params.get("X-Signature")
        if sig:
            expires = int(request.query_params.get("X-Expires", 0))
            path = f"/{bucket}/{key}"
            if not presigned.validate_get_url(path, expires, sig):
                return s3_error("AccessDenied", "Invalid or expired signature", 403)

        obj = meta.get_object(bucket, key)
        if not obj:
            return s3_error("NoSuchKey", f"Object '{key}' not found", 404)

        data = engine.get_object(obj.volume_path)
        if data is None:
            return s3_error("InternalError", "Blob data missing from storage", 500)

        # Update access time for lifecycle tracking
        meta.update_last_accessed(bucket, key, time.time())

        app.state.metrics["bytes_out"] += len(data)

        return Response(
            content=data,
            media_type=obj.content_type,
            headers={
                "ETag": f'"{obj.etag}"',
                "Content-Length": str(obj.size),
                "Last-Modified": str(obj.last_modified),
                "x-amz-storage-class": obj.storage_class.value,
            },
        )

    @app.delete("/{bucket}/{key:path}")
    async def delete_object(bucket: str, key: str, request: Request):
        # Check if this is a multipart abort
        upload_id = request.query_params.get("uploadId")
        if upload_id:
            meta.abort_multipart_upload(upload_id)
            engine.cleanup_parts(upload_id)
            return Response(status_code=204)

        obj = meta.get_object(bucket, key)
        if not obj:
            return s3_error("NoSuchKey", f"Object '{key}' not found", 404)

        if obj.volume_path:
            engine.delete_object(obj.volume_path)
        meta.delete_object(bucket, key)
        return Response(status_code=204)

    @app.head("/{bucket}/{key:path}")
    async def head_object(bucket: str, key: str):
        obj = meta.get_object(bucket, key)
        if not obj:
            return Response(status_code=404)
        return Response(
            status_code=200,
            headers={
                "ETag": f'"{obj.etag}"',
                "Content-Length": str(obj.size),
                "Content-Type": obj.content_type,
                "Last-Modified": str(obj.last_modified),
                "x-amz-storage-class": obj.storage_class.value,
            },
        )

    # --- LIST Objects ---

    @app.get("/{bucket}")
    async def list_objects(
        bucket: str,
        prefix: str = Query("", alias="prefix"),
        delimiter: str = Query("", alias="delimiter"),
        max_keys: int = Query(1000, alias="max-keys"),
        start_after: str = Query("", alias="start-after"),
    ):
        if not meta.get_bucket(bucket):
            return s3_error("NoSuchBucket", f"Bucket '{bucket}' not found", 404)

        objects, common_prefixes = meta.list_objects(
            bucket, prefix, delimiter, max_keys, start_after
        )

        root = Element("ListBucketResult")
        SubElement(root, "Name").text = bucket
        SubElement(root, "Prefix").text = prefix
        SubElement(root, "Delimiter").text = delimiter
        SubElement(root, "MaxKeys").text = str(max_keys)
        SubElement(root, "KeyCount").text = str(len(objects))
        SubElement(root, "IsTruncated").text = "false"

        for obj in objects:
            contents = SubElement(root, "Contents")
            SubElement(contents, "Key").text = obj.key
            SubElement(contents, "Size").text = str(obj.size)
            SubElement(contents, "ETag").text = f'"{obj.etag}"'
            SubElement(contents, "StorageClass").text = obj.storage_class.value
            SubElement(contents, "LastModified").text = str(obj.last_modified)

        for cp in common_prefixes:
            cp_el = SubElement(root, "CommonPrefixes")
            SubElement(cp_el, "Prefix").text = cp

        return Response(
            content=tostring(root, encoding="unicode"),
            media_type="application/xml",
        )

    # --- Multipart Upload ---

    @app.post("/{bucket}/{key:path}")
    async def initiate_or_complete_multipart(
        bucket: str,
        key: str,
        request: Request,
        uploads: Optional[str] = Query(None),
        upload_id: Optional[str] = Query(None, alias="uploadId"),
    ):
        if uploads is not None:
            if not meta.get_bucket(bucket):
                return s3_error("NoSuchBucket", f"Bucket '{bucket}' not found", 404)

            uid = uuid.uuid4().hex
            content_type = request.headers.get(
                "content-type", "application/octet-stream"
            )
            upload = MultipartUpload(
                upload_id=uid, bucket=bucket, key=key, content_type=content_type
            )
            meta.create_multipart_upload(upload)

            root = Element("InitiateMultipartUploadResult")
            SubElement(root, "Bucket").text = bucket
            SubElement(root, "Key").text = key
            SubElement(root, "UploadId").text = uid
            return Response(
                content=tostring(root, encoding="unicode"),
                media_type="application/xml",
            )

        elif upload_id:
            upload = meta.get_multipart_upload(upload_id)
            if not upload:
                return s3_error(
                    "NoSuchUpload", f"Upload '{upload_id}' not found", 404
                )

            etag, volume_path, total_size = engine.assemble_parts(
                upload.parts, bucket, key
            )

            obj = ObjectMetadata(
                bucket=bucket,
                key=key,
                size=total_size,
                etag=etag,
                content_type=upload.content_type,
                volume_path=volume_path,
                node_id="local-1",
            )
            meta.put_object(obj)
            meta.complete_multipart_upload(upload_id)
            engine.cleanup_parts(upload_id)

            root = Element("CompleteMultipartUploadResult")
            SubElement(root, "Bucket").text = bucket
            SubElement(root, "Key").text = key
            SubElement(root, "ETag").text = etag
            return Response(
                content=tostring(root, encoding="unicode"),
                media_type="application/xml",
            )

        return s3_error("InvalidRequest", "Missing uploads or uploadId parameter", 400)

    return app


# --- Entry point ---
app = create_app()
