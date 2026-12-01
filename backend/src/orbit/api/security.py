"""전역 보안 헤더와 처리되지 않은 예외 응답 (ADR-0044 §3·§5).

- 헤더는 순수 ASGI 미들웨어로 붙인다(SSE 스트림을 버퍼링하지 않는다). 경로가 이미 정한 헤더는
  덮어쓰지 않는다.
- CSP는 프론트 빌드를 확인해 기본 정책 그대로 쓴다. 빌드 `index.html`에는 인라인 스크립트·스타일이
  없고(모듈 스크립트와 외부 CSS 링크뿐), CSS에 `data:` URL이 없으며, 글꼴·JS·CSS는 모두 같은 출처
  `/assets`다.
"""

import logging

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

logger = logging.getLogger(__name__)

SECURITY_HEADERS: dict[str, str] = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Strict-Transport-Security": "max-age=31536000",
    "Content-Security-Policy": (
        "default-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'none';"
        " form-action 'self'"
    ),
}


class SecurityHeadersMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in SECURITY_HEADERS.items():
                    headers.setdefault(name, value)
            await send(message)

        await self.app(scope, receive, send_with_headers)


class InternalErrorMiddleware:
    """처리되지 않은 예외를 잡아 500을 직접 보내고 다시 던지지 않는다 (ADR-0044 §3).

    Starlette `ServerErrorMiddleware`는 핸들러 응답 뒤 예외를 다시 던져 서버가 traceback(메시지에
    사용자 입력이 섞일 수 있다)을 남긴다. 그보다 안쪽에서 먼저 잡아 막는다.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = False

        async def tracking_send(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, receive, tracking_send)
        except Exception as exc:  # noqa: BLE001
            # 예외 종류와 경로만 남긴다(메시지·쿼리·스택은 본문·주소가 섞일 수 있어 남기지 않는다).
            logger.error(
                "처리되지 않은 예외: kind=%s path=%s started=%s",
                type(exc).__name__,
                scope.get("path", ""),
                started,
            )
            if started:
                return  # 이미 응답이 시작돼 500을 보낼 수 없다
            await JSONResponse(
                {"detail": "internal_error"}, status_code=500, headers=dict(SECURITY_HEADERS)
            )(scope, receive, send)


def install_security(app: FastAPI) -> None:
    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(InternalErrorMiddleware)  # 마지막에 추가 = 사용자 미들웨어 중 가장 바깥
