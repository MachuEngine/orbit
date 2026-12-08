"""`GET /metrics`와 HTTP 지표 미들웨어 (ADR-0046). 본문·ID·원 경로는 지표에 넣지 않는다."""

import asyncio
import time

from fastapi import FastAPI, Response
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from starlette.types import ASGIApp, Message, Receive, Scope, Send

HTTP_REQUESTS = Counter(
    "orbit_http_requests_total", "HTTP 요청 수", ["method", "route", "status_class"]
)
HTTP_SECONDS = Histogram(
    "orbit_http_request_duration_seconds",
    "HTTP 응답 시작까지 걸린 시간",
    ["route"],
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30),
)
OTHER_ROUTE = "other"
OTHER_METHOD = "OTHER"
_KNOWN_METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"})


def _route_template(scope: Scope) -> str:
    """등록된 라우트 템플릿. 못 찾았거나 정적 catch-all이면 고정 값 하나다."""
    path = getattr(scope.get("route"), "path", None)
    if not isinstance(path, str) or path == "/{full_path:path}":
        return OTHER_ROUTE
    return path


class HttpMetricsMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("path") == "/metrics":
            await self.app(scope, receive, send)
            return
        started = time.perf_counter()
        recorded = False

        def record(code: int, status_class: str | None = None) -> None:
            # 응답 시작 시점에 한 번만 센다. SSE처럼 오래 열린 응답이 지연을 왜곡하지 않게 한다.
            nonlocal recorded
            if recorded:
                return
            recorded = True
            route = _route_template(scope)
            method = scope.get("method", "")
            HTTP_REQUESTS.labels(
                method if method in _KNOWN_METHODS else OTHER_METHOD,
                route,
                status_class or f"{code // 100}xx",
            ).inc()
            HTTP_SECONDS.labels(route).observe(time.perf_counter() - started)

        async def tracking_send(message: Message) -> None:
            if message["type"] == "http.response.start":
                record(int(message["status"]))
            await send(message)

        try:
            await self.app(scope, receive, tracking_send)
        except asyncio.CancelledError:
            record(0, "cancelled")  # 클라이언트가 끊었다. 서버 오류(5xx)로 세지 않는다
            raise
        except BaseException:
            record(500)  # 응답이 시작되기 전에 예외가 나면 500으로 센다
            raise
        record(500)  # 응답을 시작하지 않고 끝난 경우(연결 끊김 등)


def install_metrics(app: FastAPI) -> None:
    """SPA catch-all보다 먼저 부른다. 미들웨어는 가장 바깥에 둔다."""

    @app.get("/metrics", include_in_schema=False)
    async def metrics() -> Response:
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    app.add_middleware(HttpMetricsMiddleware)
