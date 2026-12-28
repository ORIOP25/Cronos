import json

import pytest
from httpx import ASGITransport, AsyncByteStream, AsyncClient

from app.middleware.request_body_limit import BodyReadResult, RequestBodyLimitMiddleware


class ChunkedBody(AsyncByteStream):
    def __init__(self, chunks):
        self.chunks = chunks

    async def __aiter__(self):
        for chunk in self.chunks:
            yield chunk


class ProbeApp:
    def __init__(self):
        self.calls = 0
        self.received = b""

    async def __call__(self, scope, receive, send):
        self.calls += 1
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            self.received += message.get("body", b"")
            if not message.get("more_body", False):
                break
        body = json.dumps({"size": len(self.received)}).encode()
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"application/json")],
            }
        )
        await send({"type": "http.response.body", "body": body})


def make_client(probe, *, default=100, overrides=None):
    app = RequestBodyLimitMiddleware(
        probe,
        default_max_bytes=default,
        path_limits=overrides,
    )
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


@pytest.mark.asyncio
async def test_content_length_rejection_happens_before_downstream():
    probe = ProbeApp()
    async with make_client(probe) as client:
        response = await client.post("/api/data", content=b"x" * 101)

    assert response.status_code == 413
    assert response.json()["detail"]["code"] == "request_body_too_large"
    assert response.json()["detail"]["message"] == "O pedido excede o limite permitido."
    assert response.headers["X-Request-ID"] == response.json()["detail"]["reference"]
    assert probe.calls == 0


@pytest.mark.asyncio
async def test_rejection_reuses_state_reference_before_header_and_logs_without_body(monkeypatch):
    probe = ProbeApp()
    events = []

    def capture(event, **context):
        events.append((event, context))

    monkeypatch.setattr("app.middleware.request_body_limit.logger.info", capture)
    middleware = RequestBodyLimitMiddleware(probe, default_max_bytes=10)
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/private",
        "query_string": b"secret=query",
        "headers": [(b"x-request-id", b"LOWERcase12")],
        "state": {"request_reference": "STATE12ABC34"},
    }
    sent = []

    async def send(message):
        sent.append(message)

    await middleware._reject(scope, send)

    body = sent[1]["body"]
    assert scope["state"]["request_reference"] == "STATE12ABC34"
    assert b"STATE12ABC34" in body
    assert b"secret" not in body
    assert events == [
        (
            "request_rejected",
            {
                "request_id": "STATE12ABC34",
                "code": "request_body_too_large",
                "status_code": 413,
                "method": "POST",
                "path": "/api/private",
            },
        )
    ]


@pytest.mark.asyncio
async def test_chunked_body_cannot_bypass_the_limit_with_a_small_content_length():
    probe = ProbeApp()
    stream = ChunkedBody([b"x" * 60, b"y" * 41])
    async with make_client(probe) as client:
        request = client.build_request("POST", "/api/data", content=stream)
        request.headers["content-length"] = "1"
        response = await client.send(request)

    assert response.status_code == 413
    assert probe.calls == 0


@pytest.mark.asyncio
async def test_exact_boundary_is_replayed_unchanged():
    probe = ProbeApp()
    async with make_client(probe) as client:
        response = await client.post("/api/data", content=b"x" * 100)

    assert response.status_code == 200
    assert response.json() == {"size": 100}
    assert probe.calls == 1
    assert probe.received == b"x" * 100


@pytest.mark.asyncio
async def test_path_override_applies_only_to_the_configured_route():
    probe = ProbeApp()
    async with make_client(
        probe,
        default=100,
        overrides={("POST", "/api/contact"): 16},
    ) as client:
        contact = await client.post("/api/contact", content=b"x" * 17)
        ordinary = await client.post("/api/data", content=b"x" * 17)

    assert contact.status_code == 413
    assert ordinary.status_code == 200
    assert ordinary.json() == {"size": 17}
    assert probe.calls == 1


@pytest.mark.asyncio
async def test_replay_uses_index_instead_of_mutating_with_pop(monkeypatch):
    class NoPopList(list):
        def pop(self, *args, **kwargs):
            raise AssertionError("The buffered body must not be shifted with pop(0).")

    probe = ProbeApp()
    middleware = RequestBodyLimitMiddleware(probe, default_max_bytes=100)
    messages = NoPopList(
        [
            {"type": "http.request", "body": b"ab", "more_body": True},
            {"type": "http.request", "body": b"cd", "more_body": False},
        ]
    )

    async def fake_read_body(_receive, _max_bytes):
        return BodyReadResult(messages)

    monkeypatch.setattr(middleware, "_read_body", fake_read_body)
    sent = []

    async def send(message):
        sent.append(message)

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    await middleware(
        {"type": "http", "method": "POST", "path": "/api/data", "headers": []}, receive, send
    )

    assert probe.received == b"abcd"
    assert len(messages) == 2


class DetailedProbeApp:
    def __init__(self):
        self.bodies = []
        self.more_body = []
        self.extra_messages = []

    async def __call__(self, scope, receive, send):
        while True:
            message = await receive()
            self.bodies.append(message.get("body", b""))
            more_body = message.get("more_body", False)
            self.more_body.append(more_body)
            if not more_body:
                break
        self.extra_messages = [await receive(), await receive()]
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})


@pytest.mark.asyncio
async def test_chunked_body_is_replayed_in_order_and_stays_empty_after_end():
    app = DetailedProbeApp()
    middleware = RequestBodyLimitMiddleware(app, default_max_bytes=100)
    chunks = iter(
        [
            {"type": "http.request", "body": b"one", "more_body": True},
            {"type": "http.request", "body": b"two", "more_body": True},
            {"type": "http.request", "body": b"thr", "more_body": False},
        ]
    )
    sent = []

    async def receive():
        return next(chunks)

    async def send(message):
        sent.append(message)

    await middleware(
        {"type": "http", "method": "POST", "path": "/api/data", "headers": []}, receive, send
    )

    assert app.bodies == [b"one", b"two", b"thr"]
    assert app.more_body == [True, True, False]
    assert app.extra_messages == [
        {"type": "http.request", "body": b"", "more_body": False},
        {"type": "http.request", "body": b"", "more_body": False},
    ]


@pytest.mark.asyncio
async def test_empty_body_is_replayed_as_one_final_message():
    app = DetailedProbeApp()
    middleware = RequestBodyLimitMiddleware(app, default_max_bytes=100)
    chunks = iter([{"type": "http.request", "body": b"", "more_body": False}])
    sent = []

    async def receive():
        return next(chunks)

    async def send(message):
        sent.append(message)

    await middleware(
        {"type": "http", "method": "POST", "path": "/api/data", "headers": []}, receive, send
    )

    assert app.bodies == [b""]
    assert app.more_body == [False]
    assert app.extra_messages == [
        {"type": "http.request", "body": b"", "more_body": False},
        {"type": "http.request", "body": b"", "more_body": False},
    ]


def test_availability_proposal_routes_allow_eight_mib():
    from app.main import app

    middleware = next(
        item for item in app.user_middleware if item.cls is RequestBodyLimitMiddleware
    )
    limits = middleware.kwargs["path_limits"]
    eight_mib = 8 * 1024 * 1024

    assert limits[("POST", "/api/v1/imports/availability-proposals/validate")] == eight_mib
    assert limits[("POST", "/api/v1/imports/availability-proposals/commit")] == eight_mib


class ReleasingBodyProbe:
    def __init__(self, messages):
        self.messages = messages
        self.snapshots = []
        self.received = []

    async def __call__(self, scope, receive, send):
        for _ in range(2):
            message = await receive()
            self.received.append(message)
            self.snapshots.append(list(self.messages))
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})


@pytest.mark.asyncio
async def test_consumed_slots_release_body_bytes_while_list_length_stays(monkeypatch):
    class NoPopList(list):
        def pop(self, *args, **kwargs):
            raise AssertionError("The buffered body must not be shifted with pop(0).")

        def __delitem__(self, key):
            raise AssertionError("The buffered body must not be deleted.")

    first = {"type": "http.request", "body": b"ab", "more_body": True}
    second = {"type": "http.request", "body": b"cd", "more_body": False}
    messages = NoPopList([first, second])
    probe = ReleasingBodyProbe(messages)
    middleware = RequestBodyLimitMiddleware(probe, default_max_bytes=100)
    placeholder = {"type": "http.request", "body": b"", "more_body": False}

    async def fake_read_body(_receive, _max_bytes):
        return BodyReadResult(messages)

    monkeypatch.setattr(middleware, "_read_body", fake_read_body)
    sent = []

    async def send(message):
        sent.append(message)

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    await middleware(
        {"type": "http", "method": "POST", "path": "/api/data", "headers": []}, receive, send
    )

    first_snapshot, second_snapshot = probe.snapshots
    assert first_snapshot[0] == placeholder
    assert first_snapshot[0] is not first
    assert first_snapshot[1] is second
    assert second_snapshot[0] == placeholder
    assert second_snapshot[1] == placeholder
    assert second_snapshot[1] is not second
    assert len(messages) == 2
    assert messages == [placeholder, placeholder]
    assert probe.received[0] is first
    assert probe.received[0]["body"] == b"ab"
    assert probe.received[0]["more_body"] is True
    assert probe.received[1] is second
    assert probe.received[1]["body"] == b"cd"
    assert probe.received[1]["more_body"] is False


@pytest.mark.asyncio
async def test_disconnect_skips_downstream_and_sends_no_response():
    calls = 0

    async def downstream(scope, receive, send):
        nonlocal calls
        calls += 1

    middleware = RequestBodyLimitMiddleware(downstream, default_max_bytes=100)
    sent = []

    async def send(message):
        sent.append(message)

    async def receive():
        return {"type": "http.disconnect"}

    await middleware(
        {"type": "http", "method": "POST", "path": "/api/data", "headers": []}, receive, send
    )

    assert calls == 0
    assert sent == []
