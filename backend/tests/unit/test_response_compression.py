import gzip
import json

import pytest
from fastapi.middleware.cors import CORSMiddleware
from httpx import ASGITransport, AsyncClient
from starlette.middleware.gzip import GZipMiddleware

from app.contact.dependencies import get_contact_service
from app.main import app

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
    gzip_item = next(
        item for item in app.user_middleware if issubclass(item.cls, GZipMiddleware)
    )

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
