import logging
import os

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

logger = logging.getLogger(__name__)

# 개발보안가이드 캡슐화-제거되지 않고 남은 디버그 코드: API 문서는 개발 환경에서만 노출
_debug = os.getenv("APP_DEBUG") == "1"
app = FastAPI(
    title="photo-guard",
    docs_url="/docs" if _debug else None,
    redoc_url=None,
    openapi_url="/openapi.json" if _debug else None,
)

_SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.update(_SECURITY_HEADERS)
    return response


# 개발보안가이드 에러처리-오류메시지 정보노출: 내부 오류는 로그에만 남기고 응답은 고정 문구
@app.exception_handler(Exception)
async def unhandled_error(request: Request, exc: Exception):
    logger.exception("unhandled error: %s %s", request.method, request.url.path)
    return JSONResponse(status_code=500, content={"detail": "internal error"})


@app.get("/api/health")
def health():
    return {"status": "ok"}
