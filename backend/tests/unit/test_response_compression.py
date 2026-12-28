import gzip
import json

import pytest
from fastapi.middleware.cors import CORSMiddleware
from httpx import ASGITransport, AsyncClient
from starlette.middleware.gzip import GZipMiddleware

from app.contact.dependencies import get_contact_service
from app.main import _MeasureBeforeGZip, app

ALLOWED_ORIGIN = "http://localhost:5173"


def make_client():
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def read_raw(method, path, **kwargs):
    async with make_client() as client:
        async with client.stream(method, path, **kwargs) as response:
            raw = b"".join([chunk async for chunk in response.aiter_raw()])
            return response.status_code, response.headers, raw


class UnusedContactService:
    async def submit(self, *args, **kwargs):
        raise AssertionError("validation must reject the payload before calling the service")


@pytest.mark.asyncio
async def test_large_json_response_is_gzipped_and_decompressible():
    status, headers, raw = await read_raw(
        "GET", "/openapi.json", headers={"Accept-Encoding": "gzip"}
    )

    assert status == 200
    assert headers["content-encoding"] == "gzip"
    vary = {token.strip().lower() for token in headers.get("vary", "").split(",") if token.strip()}
    assert "accept-encoding" in vary

    payload = json.loads(gzip.decompress(raw))
    assert "/api/v1/contact" in payload["paths"]


@pytest.mark.asyncio
async def test_large_response_without_accept_encoding_is_not_compressed():
    async with make_client() as client:
        client.headers.pop("accept-encoding", None)
        response = await client.get("/openapi.json")

    assert response.status_code == 200
    assert "content-encoding" not in response.headers
    assert len(response.content) > 1000
    assert "/api/v1/contact" in response.json()["paths"]


@pytest.mark.asyncio
async def test_small_response_is_not_compressed_even_when_gzip_is_accepted():
    async with make_client() as client:
        response = await client.get("/health/live", headers={"Accept-Encoding": "gzip"})

    assert response.status_code == 200
    assert "content-encoding" not in response.headers
    assert len(response.content) < 1000
    assert response.json()["status"] == "ok"


@pytest.mark.asyncio
async def test_large_validation_error_is_compressed_and_keeps_security_headers():
    payload = {f"unexpected_{index:02d}": "x" for index in range(80)}
    app.dependency_overrides[get_contact_service] = UnusedContactService
    try:
        status, headers, raw = await read_raw(
            "POST",
            "/api/v1/contact",
            json=payload,
            headers={
                "Accept-Encoding": "gzip",
                "Origin": ALLOWED_ORIGIN,
                "X-Request-ID": "COMPRESS1234",
            },
        )
    finally:
        app.dependency_overrides.pop(get_contact_service, None)

    assert status == 422
    assert headers["content-encoding"] == "gzip"
    assert headers["x-request-id"] == "COMPRESS1234"
    assert headers["cache-control"] == "no-store"
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["x-frame-options"] == "DENY"
    assert headers["referrer-policy"] == "no-referrer"
    assert headers["permissions-policy"] == "geolocation=(), microphone=(), camera=()"
    assert headers["access-control-allow-origin"] == ALLOWED_ORIGIN
    vary = [token.strip().lower() for token in headers.get("vary", "").split(",") if token.strip()]
    assert "origin" in vary
    assert "accept-encoding" in vary

    body = json.loads(gzip.decompress(raw))
    assert body["detail"]["code"] == "validation_error"
    assert body["detail"]["reference"] == "COMPRESS1234"
    assert len(gzip.decompress(raw)) > 1000


@pytest.mark.asyncio
async def test_preflight_and_health_are_not_compressed_and_keep_headers():
    async with make_client() as client:
        preflight = await client.options(
            "/api/v1/contact",
            headers={
                "Origin": ALLOWED_ORIGIN,
                "Access-Control-Request-Method": "POST",
                "Accept-Encoding": "gzip",
            },
        )
        health = await client.get("/health/live", headers={"Accept-Encoding": "gzip"})

    assert preflight.status_code == 200
    assert preflight.headers["access-control-allow-origin"] == ALLOWED_ORIGIN
    assert "POST" in preflight.headers["access-control-allow-methods"]
    assert "content-encoding" not in preflight.headers
    assert len(preflight.headers["x-request-id"]) == 12
    assert preflight.headers["x-frame-options"] == "DENY"
    assert preflight.headers["x-content-type-options"] == "nosniff"

    assert health.status_code == 200
    assert "content-encoding" not in health.headers
    assert health.json()["status"] == "ok"


def test_gzip_middleware_is_registered_outermost_with_expected_settings():
    gzip_items = [
        (index, item)
        for index, item in enumerate(app.user_middleware)
        if issubclass(item.cls, GZipMiddleware)
    ]
    assert len(gzip_items) == 1
    gzip_index, gzip_item = gzip_items[0]
    assert gzip_index == 0
    assert gzip_item.kwargs == {"minimum_size": 1000, "compresslevel": 6}

    labels = []
    for item in app.user_middleware:
        if issubclass(item.cls, GZipMiddleware):
            labels.append("gzip")
        elif item.cls is CORSMiddleware:
            labels.append("cors")
        else:
            dispatch = item.kwargs.get("dispatch")
            labels.append(getattr(dispatch, "__name__", item.cls.__name__))

    for inner in (
        "security_headers",
        "request_context",
        "cors",
        "RequestBodyLimitMiddleware",
        "FailClosedSlowAPIMiddleware",
    ):
        assert labels.index("gzip") < labels.index(inner)


@pytest.mark.asyncio
async def test_already_compressed_response_is_not_recompressed_and_keeps_vary():
    body = gzip.compress(json.dumps({"data": "x" * 3000}).encode())
    gzip_item = next(item for item in app.user_middleware if issubclass(item.cls, GZipMiddleware))

    async def inner(scope, receive, send):
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-encoding", b"gzip"),
                    (b"vary", b"Origin"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})

    wrapped = gzip_item.cls(inner, **gzip_item.kwargs)
    sent = []

    async def send(message):
        sent.append(message)

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    scope = {
        "type": "http",
        "method": "GET",
        "path": "/",
        "query_string": b"",
        "headers": [(b"accept-encoding", b"gzip")],
        "scheme": "http",
        "server": ("test", 80),
    }
    await wrapped(scope, receive, send)

    headers = {key.decode().lower(): value.decode() for key, value in sent[0]["headers"]}
    assert headers["content-encoding"] == "gzip"
    assert headers["vary"] == "Origin"
    assert b"".join(message.get("body", b"") for message in sent[1:]) == body


def _http_scope(*, method="GET"):
    return {
        "type": "http",
        "method": method,
        "path": "/",
        "query_string": b"",
        "headers": [(b"accept-encoding", b"gzip")],
        "scheme": "http",
        "server": ("test", 80),
    }


async def _empty_receive():
    return {"type": "http.request", "body": b"", "more_body": False}


def _registered_gzip():
    gzip_item = next(item for item in app.user_middleware if issubclass(item.cls, GZipMiddleware))
    return gzip_item.cls, gzip_item.kwargs


@pytest.mark.asyncio
@pytest.mark.parametrize("more_body", [False, True])
async def test_measure_before_gzip_forwards_single_large_body_without_copying(more_body):
    body = b"x" * 4000
    sent = []
    originals = []

    async def send(message):
        sent.append(message)

    async def inner(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        message = {"type": "http.response.body", "body": body, "more_body": more_body}
        originals.append(message)
        await send(message)
        if more_body:
            final = {"type": "http.response.body", "body": b"", "more_body": False}
            originals.append(final)
            await send(final)

    await _MeasureBeforeGZip(inner, minimum_size=1000)(_http_scope(), _empty_receive, send)

    assert sent[0]["type"] == "http.response.start"
    assert sent[1] is originals[0]
    assert sent[1]["body"] is body
    if more_body:
        assert len(sent) == 3
        assert sent[2] is originals[1]
    else:
        assert len(sent) == 2


@pytest.mark.asyncio
async def test_registered_gzip_with_large_streaming_chunk_and_final_empty_message():
    body = b"streamed-chunk-" * 300
    sent = []

    async def send(message):
        sent.append(message)

    async def inner(scope, receive, send):
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"application/octet-stream")],
            }
        )
        await send({"type": "http.response.body", "body": body, "more_body": True})
        await send({"type": "http.response.body", "body": b"", "more_body": False})

    gzip_cls, gzip_kwargs = _registered_gzip()
    await gzip_cls(inner, **gzip_kwargs)(_http_scope(), _empty_receive, send)

    headers = {key.decode().lower(): value.decode() for key, value in sent[0]["headers"]}
    assert headers["content-encoding"] == "gzip"
    raw = b"".join(message.get("body", b"") for message in sent[1:])
    assert gzip.decompress(raw) == body
    assert sent[-1].get("more_body", False) is False


@pytest.mark.asyncio
async def test_measure_before_gzip_coalesces_small_chunks_into_one_body_message():
    sent = []

    async def send(message):
        sent.append(message)

    async def inner(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ab", "more_body": True})
        await send({"type": "http.response.body", "body": b"cd", "more_body": True})
        await send({"type": "http.response.body", "body": b"", "more_body": False})

    await _MeasureBeforeGZip(inner, minimum_size=1000)(_http_scope(), _empty_receive, send)

    assert [message["type"] for message in sent] == [
        "http.response.start",
        "http.response.body",
    ]
    assert sent[1] == {"type": "http.response.body", "body": b"abcd", "more_body": False}


@pytest.mark.asyncio
async def test_measure_before_gzip_coalesces_until_threshold_then_passes_later_chunks():
    chunks = [b"A" * 300, b"B" * 300, b"C" * 500, b"D" * 200]
    sent = []
    originals = []

    async def send(message):
        sent.append(message)

    async def inner(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        for chunk in chunks:
            message = {"type": "http.response.body", "body": chunk, "more_body": True}
            originals.append(message)
            await send(message)
        final = {"type": "http.response.body", "body": b"", "more_body": False}
        originals.append(final)
        await send(final)

    await _MeasureBeforeGZip(inner, minimum_size=1000)(_http_scope(), _empty_receive, send)

    assert [message["type"] for message in sent] == [
        "http.response.start",
        "http.response.body",
        "http.response.body",
        "http.response.body",
    ]
    assert sent[1]["body"] == b"".join(chunks[:3])
    assert sent[1]["more_body"] is True
    assert sent[2] is originals[3]
    assert sent[3] is originals[4]

    gzip_sent = []

    async def gzip_send(message):
        gzip_sent.append(message)

    async def gzip_inner(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        for chunk in chunks:
            await send({"type": "http.response.body", "body": chunk, "more_body": True})
        await send({"type": "http.response.body", "body": b"", "more_body": False})

    gzip_cls, gzip_kwargs = _registered_gzip()
    await gzip_cls(gzip_inner, **gzip_kwargs)(_http_scope(), _empty_receive, gzip_send)

    headers = {key.decode().lower(): value.decode() for key, value in gzip_sent[0]["headers"]}
    assert headers["content-encoding"] == "gzip"
    raw = b"".join(message.get("body", b"") for message in gzip_sent[1:])
    assert gzip.decompress(raw) == b"".join(chunks)


@pytest.mark.asyncio
@pytest.mark.parametrize(("size", "compressed"), [(999, False), (1000, True)])
async def test_gzip_minimum_size_boundary_through_registered_middleware(size, compressed):
    body = b"z" * size
    sent = []

    async def send(message):
        sent.append(message)

    async def inner(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": body, "more_body": False})

    gzip_cls, gzip_kwargs = _registered_gzip()
    await gzip_cls(inner, **gzip_kwargs)(_http_scope(), _empty_receive, send)

    headers = {key.decode().lower(): value.decode() for key, value in sent[0]["headers"]}
    raw = b"".join(message.get("body", b"") for message in sent[1:])
    if compressed:
        assert headers["content-encoding"] == "gzip"
        assert gzip.decompress(raw) == body
    else:
        assert "content-encoding" not in headers
        assert raw == body


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "status"),
    [("GET", 204), ("GET", 304), ("HEAD", 200)],
)
async def test_gzip_leaves_empty_bodies_and_no_content_statuses_uncompressed(method, status):
    sent = []

    async def send(message):
        sent.append(message)

    async def inner(scope, receive, send):
        await send({"type": "http.response.start", "status": status, "headers": []})
        await send({"type": "http.response.body", "body": b"", "more_body": False})

    gzip_cls, gzip_kwargs = _registered_gzip()
    await gzip_cls(inner, **gzip_kwargs)(_http_scope(method=method), _empty_receive, send)

    headers = {key.decode().lower(): value.decode() for key, value in sent[0]["headers"]}
    assert sent[0]["status"] == status
    assert "content-encoding" not in headers
    assert b"".join(message.get("body", b"") for message in sent[1:]) == b""


@pytest.mark.asyncio
async def test_measure_before_gzip_forwards_body_without_start_unchanged():
    body = b"x" * 4000
    sent = []
    original = {"type": "http.response.body", "body": body, "more_body": False}

    async def send(message):
        sent.append(message)

    async def inner(scope, receive, send):
        await send(original)

    await _MeasureBeforeGZip(inner, minimum_size=1000)(_http_scope(), _empty_receive, send)

    assert len(sent) == 1
    assert sent[0] is original
    assert sent[0]["body"] is body


@pytest.mark.asyncio
async def test_measure_before_gzip_releases_buffered_prefix_on_non_body_message():
    sent = []
    trailers = {
        "type": "http.response.trailers",
        "trailers": [(b"x-test", b"1")],
        "more_trailers": False,
    }

    async def send(message):
        sent.append(message)

    async def inner(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ab", "more_body": True})
        await send(trailers)
        await send({"type": "http.response.body", "body": b"cd", "more_body": False})

    await _MeasureBeforeGZip(inner, minimum_size=1000)(_http_scope(), _empty_receive, send)

    assert sent[0]["type"] == "http.response.start"
    assert sent[1] is trailers
    assert sent[2]["body"] == b"cd"
    assert all(message.get("body") != b"ab" for message in sent[1:])
