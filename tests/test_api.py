"""Integration tests for the S3-compatible REST API."""

import tempfile

import pytest
from httpx import ASGITransport, AsyncClient

from s3_object_store.api import create_app


@pytest.fixture
def tmp_dir():
    with tempfile.TemporaryDirectory() as d:
        yield d


@pytest.fixture
def app(tmp_dir):
    return create_app(storage_base_path=tmp_dir, db_path=":memory:")


@pytest.fixture
async def client(app):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


# --- Bucket Tests ---


@pytest.mark.asyncio
async def test_create_bucket(client):
    resp = await client.put("/buckets/test-bucket")
    assert resp.status_code == 200


@pytest.mark.asyncio
async def test_create_duplicate_bucket(client):
    await client.put("/buckets/dupe")
    resp = await client.put("/buckets/dupe")
    assert resp.status_code == 409


@pytest.mark.asyncio
async def test_list_buckets(client):
    await client.put("/buckets/alpha")
    await client.put("/buckets/beta")
    resp = await client.get("/buckets")
    assert resp.status_code == 200
    assert "alpha" in resp.text
    assert "beta" in resp.text


@pytest.mark.asyncio
async def test_delete_bucket(client):
    await client.put("/buckets/del-me")
    resp = await client.delete("/buckets/del-me")
    assert resp.status_code == 204


@pytest.mark.asyncio
async def test_delete_nonempty_bucket(client):
    await client.put("/buckets/notempty")
    await client.put(
        "/notempty/file.txt",
        content=b"data",
        headers={"content-type": "text/plain"},
    )
    resp = await client.delete("/buckets/notempty")
    assert resp.status_code == 409


@pytest.mark.asyncio
async def test_head_bucket(client):
    await client.put("/buckets/headme")
    resp = await client.head("/buckets/headme")
    assert resp.status_code == 200

    resp = await client.head("/buckets/nonexistent")
    assert resp.status_code == 404


# --- Object Tests ---


@pytest.mark.asyncio
async def test_put_and_get_object(client):
    await client.put("/buckets/b")
    data = b"Hello, S3!"
    resp = await client.put(
        "/b/hello.txt", content=data, headers={"content-type": "text/plain"}
    )
    assert resp.status_code == 200
    assert "ETag" in resp.headers

    resp = await client.get("/b/hello.txt")
    assert resp.status_code == 200
    assert resp.content == data


@pytest.mark.asyncio
async def test_put_to_nonexistent_bucket(client):
    resp = await client.put("/nobucket/file.txt", content=b"data")
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_get_nonexistent_object(client):
    await client.put("/buckets/b")
    resp = await client.get("/b/nofile.txt")
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_delete_object(client):
    await client.put("/buckets/b")
    await client.put("/b/del.txt", content=b"bye")
    resp = await client.delete("/b/del.txt")
    assert resp.status_code == 204

    resp = await client.get("/b/del.txt")
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_head_object(client):
    await client.put("/buckets/b")
    await client.put(
        "/b/head.txt",
        content=b"x" * 100,
        headers={"content-type": "text/plain"},
    )
    resp = await client.head("/b/head.txt")
    assert resp.status_code == 200
    assert resp.headers["Content-Length"] == "100"
    assert resp.headers["Content-Type"] == "text/plain"


@pytest.mark.asyncio
async def test_nested_key_path(client):
    await client.put("/buckets/b")
    await client.put("/b/photos/2024/vacation/beach.jpg", content=b"jpeg-data")
    resp = await client.get("/b/photos/2024/vacation/beach.jpg")
    assert resp.status_code == 200
    assert resp.content == b"jpeg-data"


# --- LIST Tests ---


@pytest.mark.asyncio
async def test_list_objects(client):
    await client.put("/buckets/b")
    await client.put("/b/a.txt", content=b"a")
    await client.put("/b/b.txt", content=b"b")
    resp = await client.get("/b")
    assert resp.status_code == 200
    assert "a.txt" in resp.text
    assert "b.txt" in resp.text


@pytest.mark.asyncio
async def test_list_with_prefix(client):
    await client.put("/buckets/b")
    await client.put("/b/photos/cat.jpg", content=b"cat")
    await client.put("/b/photos/dog.jpg", content=b"dog")
    await client.put("/b/docs/readme.md", content=b"doc")

    resp = await client.get("/b", params={"prefix": "photos/"})
    assert resp.status_code == 200
    assert "cat.jpg" in resp.text
    assert "dog.jpg" in resp.text
    assert "readme.md" not in resp.text


@pytest.mark.asyncio
async def test_list_with_delimiter(client):
    await client.put("/buckets/b")
    await client.put("/b/photos/cat.jpg", content=b"cat")
    await client.put("/b/docs/readme.md", content=b"doc")
    await client.put("/b/root.txt", content=b"root")

    resp = await client.get("/b", params={"delimiter": "/"})
    assert resp.status_code == 200
    assert "root.txt" in resp.text
    assert "photos/" in resp.text
    assert "docs/" in resp.text


# --- Multipart Upload Tests ---


@pytest.mark.asyncio
async def test_multipart_upload(client):
    await client.put("/buckets/b")

    # Initiate
    resp = await client.post("/b/big.bin", params={"uploads": ""})
    assert resp.status_code == 200
    assert "UploadId" in resp.text

    # Extract upload_id from XML
    import xml.etree.ElementTree as ET

    root = ET.fromstring(resp.text)
    upload_id = root.find("UploadId").text

    # Upload parts via the API (PUT with uploadId and partNumber query params)
    resp1 = await client.put(
        "/b/big.bin",
        params={"uploadId": upload_id, "partNumber": "1"},
        content=b"part1-",
    )
    assert resp1.status_code == 200

    resp2 = await client.put(
        "/b/big.bin",
        params={"uploadId": upload_id, "partNumber": "2"},
        content=b"part2-",
    )

    # Complete
    resp = await client.post("/b/big.bin", params={"uploadId": upload_id})
    assert resp.status_code == 200

    # Verify assembled object
    resp = await client.get("/b/big.bin")
    assert resp.status_code == 200
    assert resp.content == b"part1-part2-"


# --- Observability Tests ---


@pytest.mark.asyncio
async def test_health(client):
    resp = await client.get("/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "healthy"


@pytest.mark.asyncio
async def test_metrics(client):
    # Generate some traffic
    await client.put("/buckets/b")
    await client.put("/b/f.txt", content=b"x" * 100)
    await client.get("/b/f.txt")

    resp = await client.get("/metrics")
    assert resp.status_code == 200
    data = resp.json()
    assert data["requests_total"] > 0
    assert data["bytes_in"] >= 100
    assert data["bytes_out"] >= 100


@pytest.mark.asyncio
async def test_admin_nodes(client):
    resp = await client.get("/admin/nodes")
    assert resp.status_code == 200
    nodes = resp.json()
    assert len(nodes) >= 1
    assert nodes[0]["node_id"] == "local-1"
