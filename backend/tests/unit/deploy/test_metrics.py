"""`/metrics`와 지표 라벨 (ADR-0046). 레지스트리가 전역이라 값 차이로 검증한다. 값은 합성이다."""

import asyncio
import re
from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi.responses import StreamingResponse
from prometheus_client import REGISTRY
from pydantic import SecretStr

from orbit.api.app import create_app
from orbit.core.config import Settings
from orbit.runflow.metrics import mark_run_ended, tool_label

DB = SecretStr("postgresql+psycopg://x:y@localhost:1/z")
RUN_ID = "0191a3c4-0000-7000-8000-000000000001"
WS_ID = "0191a3c4-0000-7000-8000-0000000000aa"


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(Settings(database_url=DB, env="dev"))

    @app.get("/probe/ok")
    async def ok() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/probe/slow-stream")
    async def slow_stream() -> StreamingResponse:
        async def body() -> AsyncIterator[bytes]:
            yield b"first"
            await asyncio.sleep(1.0)  # 응답이 시작된 뒤 오래 열려 있는 스트림(SSE 모사)
            yield b"last"

        return StreamingResponse(body())

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


def _requests(route: str, status_class: str, method: str = "GET") -> float:
    return (
        REGISTRY.get_sample_value(
            "orbit_http_requests_total",
            {"method": method, "route": route, "status_class": status_class},
        )
        or 0.0
    )


async def test_metrics_endpoint_lists_main_metrics(client: httpx.AsyncClient) -> None:
    response = await client.get("/metrics")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    for name in (
        "orbit_http_requests_total",
        "orbit_http_request_duration_seconds",
        "orbit_runs_total",
        "orbit_run_duration_seconds",
        "orbit_run_steps",
        "orbit_run_cost_usd_total",
        "orbit_run_tokens_total",
        "orbit_tool_calls_total",
        "orbit_tool_duration_seconds",
        "orbit_tool_duplicate_calls_total",
        "orbit_limit_rejections_total",
    ):
        assert f"# TYPE {name} " in response.text


async def test_http_labels_use_route_template_not_raw_path(client: httpx.AsyncClient) -> None:
    other = _requests("other", "4xx")
    raw = f"/api/runs/{RUN_ID}/leak-{WS_ID}"
    assert (await client.get(raw)).status_code == 404
    assert (await client.get("/no/such/file.js?q=secret-query")).status_code == 404
    assert _requests("other", "4xx") == other + 2
    text = (await client.get("/metrics")).text
    for forbidden in (RUN_ID, WS_ID, "secret-query", "leak", "file.js"):
        assert forbidden not in text
    # /metrics 자신은 HTTP 지표에 넣지 않는다
    assert 'route="/metrics"' not in text


async def test_known_route_counted_by_template(client: httpx.AsyncClient) -> None:
    before = _requests("/probe/ok", "2xx")
    assert (await client.get("/probe/ok")).status_code == 200
    assert _requests("/probe/ok", "2xx") == before + 1


async def test_latency_is_time_to_response_start_not_stream_end(
    client: httpx.AsyncClient,
) -> None:
    labels = {"route": "/probe/slow-stream"}
    before = REGISTRY.get_sample_value("orbit_http_request_duration_seconds_sum", labels) or 0.0
    async with client.stream("GET", "/probe/slow-stream") as response:
        assert response.status_code == 200
        async for _ in response.aiter_bytes():
            pass
    after = REGISTRY.get_sample_value("orbit_http_request_duration_seconds_sum", labels) or 0.0
    assert after - before < 0.5  # 스트림이 닫힐 때까지(1초 이상)가 아니라 시작까지다


async def test_exception_before_response_counts_as_5xx() -> None:
    app = create_app(Settings(database_url=DB, env="dev"))

    @app.get("/probe/boom")
    async def boom() -> None:
        raise RuntimeError("synthetic")

    before = _requests("/probe/boom", "5xx")
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        assert (await c.get("/probe/boom")).status_code == 500
    assert _requests("/probe/boom", "5xx") == before + 1


async def test_client_disconnect_before_response_is_not_5xx() -> None:
    app = create_app(Settings(database_url=DB, env="dev"))

    @app.get("/probe/cancel")
    async def cancel() -> None:
        raise asyncio.CancelledError

    before_5xx = _requests("/probe/cancel", "5xx")
    before = _requests("/probe/cancel", "cancelled")
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        with pytest.raises(asyncio.CancelledError):
            await c.get("/probe/cancel")
    assert _requests("/probe/cancel", "5xx") == before_5xx
    assert _requests("/probe/cancel", "cancelled") == before + 1


def test_unknown_tool_name_maps_to_fixed_label() -> None:
    assert tool_label("list_events", frozenset({"list_events"})) == "list_events"
    assert tool_label("model-made-name", frozenset({"list_events"})) == "other"


def test_run_end_is_reported_once() -> None:
    assert mark_run_ended("run-end-x") is True
    assert mark_run_ended("run-end-x") is False


async def test_no_id_like_label_values_after_activity(client: httpx.AsyncClient) -> None:
    from prometheus_client import generate_latest

    from orbit.runflow.metrics import KNOWN_TOOLS, RUNS, TOOL_CALLS

    await client.get("/probe/ok")  # 실제로 HTTP 지표를 기록한다
    TOOL_CALLS.labels(tool_label(RUN_ID, KNOWN_TOOLS), "ok").inc()  # ID 모양 이름은 other로 묶인다
    RUNS.labels("succeeded").inc()
    text = generate_latest().decode()
    assert 'orbit_http_requests_total{method="GET",route="/probe/ok"' in text
    assert 'orbit_tool_calls_total{outcome="ok",tool="other"}' in text
    assert not re.search(r'="[0-9a-f]{8}-[0-9a-f]{4}-', text)


async def test_unknown_http_method_maps_to_fixed_method_label(client: httpx.AsyncClient) -> None:
    before = _requests("/probe/ok", "4xx", "OTHER")
    await client.request("BREW", "/probe/ok")
    assert _requests("/probe/ok", "4xx", "OTHER") == before + 1
