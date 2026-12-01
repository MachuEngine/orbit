"""전역 보안 헤더와 처리되지 않은 예외 응답 (ADR-0044 §3·§5). 값은 모두 합성이다."""

import logging
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import HTTPException
from fastapi.responses import JSONResponse
from pydantic import SecretStr

from orbit.api.app import create_app
from orbit.api.security import SECURITY_HEADERS, InternalErrorMiddleware
from orbit.core.config import Settings

DB = SecretStr("postgresql+psycopg://x:y@localhost:1/z")  # lifespan을 열지 않아 연결하지 않는다
SECRET_IN_MESSAGE = "synthetic-secret-in-exception-message"


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(Settings(database_url=DB, env="dev"))

    @app.get("/probe/boom")
    async def boom() -> None:
        raise RuntimeError(SECRET_IN_MESSAGE)

    @app.get("/probe/forbidden")
    async def forbidden() -> None:
        raise HTTPException(403, "csrf")

    @app.get("/probe/custom")
    async def custom() -> JSONResponse:
        return JSONResponse(
            {},
            headers={
                "X-Frame-Options": "SAMEORIGIN",
                "Content-Security-Policy": "default-src 'none'",
            },
        )

    transport = httpx.ASGITransport(app=app)  # 예외가 밖으로 새면 테스트가 실패한다
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


async def test_all_security_headers_are_present(client: httpx.AsyncClient) -> None:
    response = await client.get("/api/nope")
    assert response.status_code == 404
    for name, value in SECURITY_HEADERS.items():
        assert response.headers[name] == value


async def test_existing_route_headers_are_not_overwritten(client: httpx.AsyncClient) -> None:
    response = await client.get("/probe/custom")
    assert response.headers["x-frame-options"] == "SAMEORIGIN"
    assert response.headers["content-security-policy"] == "default-src 'none'"
    assert response.headers["x-content-type-options"] == "nosniff"  # 없던 헤더는 더한다


async def test_unhandled_exception_returns_500_without_body_or_message(
    client: httpx.AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    response = await client.get("/probe/boom?q=synthetic-query-secret")
    assert response.status_code == 500
    assert response.json() == {"detail": "internal_error"}
    assert response.headers["x-frame-options"] == "DENY"
    # 테스트 클라이언트(httpx)의 요청 로그는 서버 로그가 아니라서 뺀다
    log = "\n".join(r.getMessage() for r in caplog.records if r.name != "httpx")
    assert "kind=RuntimeError" in log and "path=/probe/boom" in log
    # 모든 로거(uvicorn.error 포함)의 메시지·exc_info에 예외 메시지가 없다
    for record in caplog.records:
        assert record.exc_info is None
        assert record.exc_text is None
    assert SECRET_IN_MESSAGE not in log and "synthetic-query-secret" not in log
    assert SECRET_IN_MESSAGE not in caplog.text


async def test_exception_after_response_started_is_logged_only(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def inner(scope: Any, receive: Any, send: Any) -> None:
        await send({"type": "http.response.start", "status": 200, "headers": []})
        raise RuntimeError(SECRET_IN_MESSAGE)

    sent: list[str] = []

    async def send(message: Any) -> None:
        sent.append(message["type"])

    async def receive() -> Any:
        return {"type": "http.request"}

    caplog.set_level(logging.DEBUG)
    await InternalErrorMiddleware(inner)(
        {"type": "http", "path": "/x", "headers": []}, receive, send
    )
    assert sent == ["http.response.start"]  # 두 번째 시작 없이 조용히 끝난다
    assert "started=True" in caplog.text and SECRET_IN_MESSAGE not in caplog.text


def test_run_limit_defaults() -> None:
    s = Settings(database_url=DB, env="dev")
    assert (s.run_max_per_hour, s.run_max_cost_usd_per_day, s.run_max_active) == (30, 1.0, 2)


async def test_http_exception_behavior_is_unchanged(client: httpx.AsyncClient) -> None:
    response = await client.get("/probe/forbidden")
    assert response.status_code == 403
    assert response.json() == {"detail": "csrf"}
