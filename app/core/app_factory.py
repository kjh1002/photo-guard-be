"""서비스 앱 생성기 — 6개 서비스가 모두 이 함수로 만들어진다 (상세설계 §1 "기본 거부").

- 모든 라우트에 `_enforce` 의존성이 전역으로 붙는다. 공개 라우트는 명시한 허용 목록뿐이며,
  그 밖의 라우트는 세션이 없으면 401, 상태 변경 요청은 Origin·CSRF 검사를 통과해야 한다.
- 보안 헤더·본문 크기 제한·요청 로그·오류 응답 형식도 여기서 일괄 적용한다.
"""

import logging
import re
import time
import uuid

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.authz import Principal, load_principal
from app.core.config import get_settings
from app.core.db import current_service
from app.core.errors import AppError, TooLarge, Unauthenticated
from app.core.security import (
    UNSAFE_METHODS,
    check_csrf,
    check_origin,
    load_session,
    request_scope,
)

log = logging.getLogger("photoguard")
if not log.handlers:  # 앱 로그만 출력한다. Uvicorn access log는 끈다(쿼리스트링 기록, R3-F3)
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(_handler)
    log.setLevel(logging.INFO)
    log.propagate = False

# 실제 수신 바이트 상한. 본문 파싱은 인증·레이트리밋보다 먼저 일어나므로 작게 둔다 (R4-F2, 자원 고갈 방지)
MAX_BODY_BYTES = 16 * 1024
# photo 서비스의 multipart 업로드만: 파일 10MiB + multipart 부가 데이터 (상세설계 §10)
MAX_UPLOAD_BYTES = 11 * 1024 * 1024

# 불변 상수 (시큐어코딩가이드 캡슐화-public 메서드로부터 반환된 private 배열)
SECURITY_HEADERS = (
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"no-referrer"),
    (b"cache-control", b"no-store, private"),
    (b"content-security-policy", b"default-src 'none'; frame-ancestors 'none'"),
    (b"cross-origin-resource-policy", b"same-origin"),
)
_SECURITY_HEADER_NAMES = frozenset(name for name, _ in SECURITY_HEADERS)
# 422 응답에 돌려줄 수 있는 필드 위치: 고정 소문자 이름 또는 인덱스 (R4-F9 입력 에코 방지)
_SAFE_LOC = re.compile(r"[a-z_]{1,40}")


def _body_limit(service: str, scope) -> int:
    if service != "photo":
        return MAX_BODY_BYTES
    content_type = next((v for k, v in scope.get("headers", ()) if k == b"content-type"), b"")
    is_multipart = content_type.split(b";", 1)[0].strip().lower() == b"multipart/form-data"
    return MAX_UPLOAD_BYTES if is_multipart else MAX_BODY_BYTES


def _safe_field(error) -> str:
    """검증 오류의 위치 중 허용된 이름·인덱스만 남긴다. 클라이언트가 보낸 키 이름은 'field'로 바꾼다."""
    loc = error.get("loc", ()) if isinstance(error, dict) else ()
    if not isinstance(loc, (list, tuple)):
        loc = ()
    extra = error.get("type") == "extra_forbidden"
    parts = []
    for i, part in enumerate(loc):
        if extra and i == len(loc) - 1:
            parts.append("field")  # 허용되지 않은 키 = 클라이언트가 지은 이름
        elif isinstance(part, int) or (isinstance(part, str) and _SAFE_LOC.fullmatch(part)):
            parts.append(str(part))
        else:
            parts.append("field")
    return ".".join(parts)


class SecurityMiddleware:
    """최외곽 ASGI 미들웨어: 오류 응답을 포함한 모든 응답에 보안 헤더, 실제 수신 바이트 제한,
    경로 템플릿 기반 요청 로그(쿼리스트링·본문·쿠키 미기록)."""

    def __init__(self, app, service: str):
        self.app = app
        self.service = service

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        current_service.set(self.service)
        request_scope.set(scope)
        limit = _body_limit(self.service, scope)
        request_id = uuid.uuid4().hex[:16]
        started = time.monotonic()
        received = 0
        status_holder = {"status": 500, "started": False}

        async def limited_receive():
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    # 본문 파싱 중 일반 예외는 400으로 바뀌므로 HTTPException(413)으로 올린다 (R3)
                    raise StarletteHTTPException(status_code=413)
            return message

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                status_holder["status"] = message["status"]
                status_holder["started"] = True
                headers = [h for h in message.get("headers", []) if h[0].lower() not in _SECURITY_HEADER_NAMES]
                message["headers"] = [*headers, *SECURITY_HEADERS, (b"x-request-id", request_id.encode())]
            await send(message)

        try:
            await self.app(scope, limited_receive, send_with_headers)
        # 의도된 유일한 광역 예외 처리 (상세설계 §12, 검토 기록 합의): 모든 서비스 앱의 최외곽 경계.
        # 업무 예외는 각 핸들러가 구체 타입으로 처리하고, 여기까지 올라온 예외만 서버 기본 로그(예외 메시지·
        # 스택에 입력값이 섞일 수 있음) 대신 타입만 기록하고 고정 500 응답으로 바꾼다(응답이 이미 시작됐으면 추가로 보내지 않음).
        except Exception as exc:  # noqa: BLE001
            log.error("unhandled path=%s error=%s", getattr(scope.get("route"), "path", "-"), type(exc).__name__)
            if not status_holder["started"]:
                await _send_error(send_with_headers, AppError())
        finally:
            route = scope.get("route")
            log.info(
                "request id=%s method=%s path=%s status=%s ms=%d user=%s",
                request_id,
                scope.get("method"),
                self.service + getattr(route, "path", "-"),  # 경로 템플릿만 (실제 ID·토큰 미기록)
                status_holder["status"],
                (time.monotonic() - started) * 1000,
                getattr(scope.get("state", {}).get("principal"), "user_id", "-"),
            )


async def _send_error(send, err: AppError) -> None:
    response = JSONResponse({"code": "INTERNAL", "message": err.message}, status_code=500)
    await send({"type": "http.response.start", "status": response.status_code, "headers": response.raw_headers})
    await send({"type": "http.response.body", "body": response.body})


def public(endpoint):
    """인증 없이 호출 가능한 엔드포인트 표시. 이 표시가 없는 라우트는 모두 세션이 필요하다."""
    endpoint.__photoguard_public__ = True
    return endpoint


def is_public(route) -> bool:
    return getattr(getattr(route, "endpoint", None), "__photoguard_public__", False) is True


def current_principal(request: Request) -> Principal:
    principal = getattr(request.state, "principal", None)
    if principal is None:  # 공개 라우트에서 잘못 사용한 경우에도 거부
        raise Unauthenticated()
    return principal


def create_app(name: str, routers: list[APIRouter]) -> FastAPI:
    debug = get_settings().app_debug

    # 동기 Redis·DB 호출을 하므로 일반 def → FastAPI가 스레드풀에서 실행 (이벤트 루프 차단 방지, R3-F7)
    def _enforce(request: Request) -> None:
        unsafe = request.method in UNSAFE_METHODS
        if is_public(request.scope.get("route")):
            if unsafe:
                check_origin(request)  # 로그인 CSRF 방지 (세션 없는 상태 변경 요청)
            return
        session = load_session(request)
        if session is None:
            raise Unauthenticated()
        if unsafe:
            check_origin(request)
            check_csrf(request, session)
        principal = load_principal(session.user_id, session.auth_version)
        request.state.principal = principal
        request.state.session = session

    app = FastAPI(
        title=f"photo-guard {name}",
        docs_url=f"/api/{name}/docs" if debug else None,
        redoc_url=None,
        openapi_url=f"/api/{name}/openapi.json" if debug else None,
        dependencies=[Depends(_enforce)],
    )

    @app.get(f"/api/{name}/health")
    @public
    def health() -> dict[str, str]:
        return {"status": "ok"}

    for router in routers:
        app.include_router(router, prefix=f"/api/{name}")

    @app.exception_handler(AppError)
    async def _app_error(request: Request, exc: AppError):
        return JSONResponse({"code": exc.code, "message": exc.message}, status_code=exc.status)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError):
        # 입력값을 되돌려주지 않고 필드 위치만 반환한다 (상세설계 §12)
        # 클라이언트가 지은 키 이름은 되돌려주지 않는다 — 직접 만든 RequestValidationError 포함 (R3·R4-F9 입력 에코)
        fields = [_safe_field(e) for e in exc.errors()]
        return JSONResponse({"code": "INVALID_INPUT", "message": "입력값을 확인해 주세요.", "fields": fields}, status_code=422)

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException):
        if exc.status_code == 413:
            err = TooLarge()
            return JSONResponse({"code": err.code, "message": err.message}, status_code=413)
        code = {404: "NOT_FOUND", 405: "METHOD_NOT_ALLOWED"}.get(exc.status_code, "BAD_REQUEST")
        return JSONResponse({"code": code, "message": "요청을 처리할 수 없어요."}, status_code=exc.status_code)

    @app.exception_handler(Exception)
    async def _internal_error(request: Request, exc: Exception):
        # 응답에는 내부 정보를 넣지 않는다. 기록은 SecurityMiddleware가 예외 타입만 남긴다.
        return JSONResponse({"code": "INTERNAL", "message": "요청을 처리할 수 없어요."}, status_code=500)

    return SecurityMiddleware(app, name)  # type: ignore[return-value]
