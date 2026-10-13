"""업무 오류는 고정 코드와 사용자 문구만 응답한다 (상세설계 §12, 시큐어코딩가이드 에러처리-오류메시지 정보노출)."""


class AppError(Exception):
    status = 400
    code = "BAD_REQUEST"
    message = "요청을 처리할 수 없어요."
    # 종료된 세션 응답에만 실리는 제휴사 복귀 주소 (등록된 고정값에서 만든다)
    return_url: str | None = None

    def __init__(self, message: str | None = None):
        super().__init__(self.code)
        if message is not None:
            self.message = message


class NotFound(AppError):
    # 권한 없음과 존재하지 않음을 구분하지 않는다 (객체 존재 여부 노출 방지)
    status, code, message = 404, "NOT_FOUND", "찾을 수 없어요."


class Unauthenticated(AppError):
    status, code, message = 401, "UNAUTHENTICATED", "인증 정보를 확인해 주세요."


class Forbidden(AppError):
    status, code, message = 403, "FORBIDDEN", "요청을 처리할 수 없어요."


class UploadTimeout(AppError):
    status, code, message = 408, "UPLOAD_TIMEOUT", "업로드 시간이 초과됐어요. 다시 시도해 주세요."


class Conflict(AppError):
    status, code, message = 409, "CONFLICT", "요청을 처리할 수 없는 상태예요."


class SessionProcessing(AppError):
    status, code, message = 409, "SESSION_PROCESSING", "사진을 보내는 중이에요. 잠시 기다려 주세요."


class IdempotencyConflict(AppError):
    status, code, message = 409, "IDEMPOTENCY_CONFLICT", "같은 멱등키로 다른 요청이 있었거나 이미 끝난 요청이에요."


class SessionClosed(AppError):
    status, code, message = 410, "SESSION_CLOSED", "이 창은 끝났어요. 알림장으로 돌아가 주세요."

    def __init__(self, return_url: str):
        super().__init__()
        self.return_url = return_url


class SessionGone(AppError):
    # Redis 스냅샷 유실: 세션을 진행할 수 없고 원장 상태는 그대로 (외부API설계 §3)
    status, code, message = 410, "SESSION_GONE", "세션 정보를 찾을 수 없어요. 알림장에서 다시 시작해 주세요."


class TooLarge(AppError):
    status, code, message = 413, "TOO_LARGE", "파일이 너무 커요."


class InvalidImage(AppError):
    status, code, message = 422, "INVALID_IMAGE", "열 수 없는 사진이에요."


class ConsentRequired(AppError):
    # 어떤 아동이 미동의인지는 응답에 넣지 않는다
    status, code, message = 422, "CONSENT_REQUIRED", "동의가 확인되지 않은 아이가 있어요."


class InvalidExposure(AppError):
    status, code, message = 422, "INVALID_EXPOSURE", "보여줄 아이 목록을 확인해 주세요."


class ModeNotAllowed(AppError):
    status, code, message = 422, "MODE_NOT_ALLOWED", "이 세션에서 쓸 수 없는 사진 종류예요."


class RateLimited(AppError):
    status, code, message = 429, "RATE_LIMITED", "잠시 후 다시 시도해 주세요."


class Busy(AppError):
    status, code, message = 503, "BUSY", "잠시 후 다시 시도해 주세요."
