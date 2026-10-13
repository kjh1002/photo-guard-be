"""API 앱 생성기 (외부API설계 §7 "기본 거부").

- 인증은 라우트가 선언한 의존성(`require_partner` 또는 `require_session`)으로만 이뤄진다. 기동 시 모든 라우트가
  둘 중 정확히 하나를 갖는지 확인하고, 아니면 기동을 거부한다 (`/health`만 `@public`).
- 보안 헤더·실제 수신 바이트 제한(JSON 16KiB, 완료 경로만 11MiB)·경로 템플릿 요청 로그·고정 오류 응답을 여기서 일괄 적용한다.
"""

import logging
import re
import time
import uuid

from fastapi import APIRouter, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.config import get_settings
from app.core.errors import AppError, TooLarge
from app.core.security import request_scope

log = logging.getLogger("photoguard")
if not log.handlers:  # 앱 로그만 출력한다. Uvicorn access log는 끈다(쿼리스트링 기록)
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(_handler)
    log.setLevel(logging.INFO)
    log.propagate = False

API_PREFIX = "/api/v1"
# 실제 수신 바이트 상한. 본문 파싱은 인증보다 먼저 일어나므로 작게 둔다 (자원 고갈 방지)
MAX_BODY_BYTES = 16 * 1024
# 완료 경로의 multipart만: 파일 10MiB + multipart 부가 데이터 (외부API설계 §5)
MAX_UPLOAD_BYTES = 11 * 1024 * 1024
UPLOAD_PATH = f"{API_PREFIX}/session/complete"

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
# 422 응답에 돌려줄 수 있는 필드 위치: 고정 소문자 이름 또는 인덱스 (입력 에코 방지)
_SAFE_LOC = re.compile(r"[a-z_]{1,40}")


def _body_limit(scope) -> int:
    if scope.get("path") != UPLOAD_PATH:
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
    경로 템플릿 기반 요청 로그(쿼리스트링·본문·헤더 미기록)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request_scope.set(scope)
        limit = _body_limit(scope)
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
                    # 본문 파싱 중 일반 예외는 400으로 바뀌므로 HTTPException(413)으로 올린다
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
        # 의도된 유일한 광역 예외 처리 (상세설계 §12): 앱의 최외곽 경계. 업무 예외는 각 핸들러가 구체 타입으로
        # 처리하고, 여기까지 올라온 예외만 타입만 기록하고 고정 500 응답으로 바꾼다(응답이 이미 시작됐으면 추가로 보내지 않음).
        except Exception as exc:  # noqa: BLE001
            log.error("unhandled path=%s error=%s", getattr(scope.get("route"), "path", "-"), type(exc).__name__)
            if not status_holder["started"]:
                await _send_error(send_with_headers, AppError())
        finally:
            log.info(
                "request id=%s method=%s path=%s status=%s ms=%d",
                request_id,
                scope.get("method"),
                getattr(scope.get("route"), "path", "-"),  # 경로 템플릿만 (실제 ID·토큰 미기록)
                status_holder["status"],
                (time.monotonic() - started) * 1000,
            )


async def _send_error(send, err: AppError) -> None:
    response = JSONResponse({"code": "INTERNAL", "message": err.message}, status_code=500)
    await send({"type": "http.response.start", "status": response.status_code, "headers": response.raw_headers})
    await send({"type": "http.response.body", "body": response.body})


def public(endpoint):
    """인증 없이 호출 가능한 엔드포인트 표시 (health 전용)."""
    endpoint.__photoguard_public__ = True
    return endpoint


def auth_dependency(fn):
    """인증 의존성 표시. 공개 라우트가 아닌 모든 라우트는 이 표시가 있는 의존성을 정확히 하나 가져야 한다."""
    fn.__photoguard_auth__ = True
    return fn


def auth_count(route) -> int:
    return sum(getattr(dep.call, "__photoguard_auth__", False) is True for dep in route.dependant.dependencies)


def _assert_guarded(app: FastAPI) -> None:
    """기본 거부: 인증 의존성이 없거나 둘 이상인 라우트가 있으면 기동하지 않는다 (OWASP API2)."""
    for route in app.routes:
        dependant = getattr(route, "dependant", None)
        if dependant is None or getattr(route.endpoint, "__photoguard_public__", False):
            continue
        if auth_count(route) != 1:
            raise RuntimeError(f"route without exactly one auth dependency: {route.path}")


def create_app(name: str, routers: list[APIRouter]) -> FastAPI:
    debug = get_settings().app_debug
    app = FastAPI(
        title=f"photo-guard {name}",
        docs_url=f"{API_PREFIX}/docs" if debug else None,
        redoc_url=None,
        openapi_url=f"{API_PREFIX}/openapi.json" if debug else None,
    )

    @app.get(f"{API_PREFIX}/health")
    @public
    def health() -> dict[str, str]:
        return {"status": "ok"}

    for router in routers:  # 즉시 등록(지연 include 아님) → 아래 기동 검사와 시험이 평탄한 라우트 목록을 본다
        for route in router.routes:
            app.add_api_route(API_PREFIX + route.path, route.endpoint, methods=route.methods,
                              dependencies=route.dependencies, status_code=route.status_code)
    _assert_guarded(app)

    @app.exception_handler(AppError)
    async def _app_error(request: Request, exc: AppError):
        body = {"code": exc.code, "message": exc.message}
        if exc.return_url is not None:
            body["return_url"] = exc.return_url
        return JSONResponse(body, status_code=exc.status)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError):
        # 입력값을 되돌려주지 않고 필드 위치만 반환한다 (상세설계 §12). 클라이언트가 지은 키 이름도 되돌려주지 않는다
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

    return SecurityMiddleware(app)  # type: ignore[return-value]
