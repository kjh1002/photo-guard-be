"""업무 오류는 고정 코드와 사용자 문구만 응답한다 (상세설계 §12, 시큐어코딩가이드 에러처리-오류메시지 정보노출)."""


class AppError(Exception):
    status = 400
    code = "BAD_REQUEST"
    message = "요청을 처리할 수 없어요."

    def __init__(self, message: str | None = None):
        super().__init__(self.code)
        if message is not None:
            self.message = message


class NotFound(AppError):
    # 권한 없음과 존재하지 않음을 구분하지 않는다 (객체 존재 여부 노출 방지)
    status, code, message = 404, "NOT_FOUND", "찾을 수 없어요."


class Unauthenticated(AppError):
    status, code, message = 401, "UNAUTHENTICATED", "다시 로그인해 주세요."


class Forbidden(AppError):
    status, code, message = 403, "FORBIDDEN", "요청을 처리할 수 없어요."


class Conflict(AppError):
    status, code, message = 409, "CONFLICT", "다른 변경이 먼저 반영됐어요. 새로고침 후 다시 시도해 주세요."


class TooLarge(AppError):
    status, code, message = 413, "TOO_LARGE", "파일이 너무 커요."


class InvalidImage(AppError):
    status, code, message = 422, "INVALID_IMAGE", "열 수 없는 사진이에요."


class RateLimited(AppError):
    status, code, message = 429, "RATE_LIMITED", "잠시 후 다시 시도해 주세요."


class Busy(AppError):
    status, code, message = 503, "BUSY", "잠시 후 다시 시도해 주세요."
