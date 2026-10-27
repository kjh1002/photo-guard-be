import base64
import binascii
import hashlib
import hmac
import os
import re
from functools import lru_cache

from pydantic import SecretStr, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic_settings.exceptions import SettingsError


class Settings(BaseSettings):
    """모든 비밀은 환경변수로만 주입한다. 기본값 없음 → 누락 시 기동 실패.
    (시큐어코딩가이드 보안기능-하드코드된 중요정보)"""

    # hide_input_in_errors: 검증 오류에 입력값(비밀·환경 사전)을 싣지 않는다 (시큐어코딩가이드 에러처리-오류메시지 정보노출)
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)

    database_url: SecretStr
    redis_url: SecretStr
    # API 키·세션 토큰·멱등키 해시의 HMAC 키 (시큐어코딩가이드 보안기능-솔트 없이 일방향 해시 함수 사용)
    partner_pepper: SecretStr
    session_pepper: SecretStr
    # 제휴사 웹훅 서명 비밀의 저장 암호화 키 (AES-256-GCM, base64 32바이트)
    secrets_key: SecretStr
    # 첫 항목이 교사 화면(프론트엔드) 주소 — 세션 생성 응답의 url을 여기서 만든다
    allowed_origins: list[str]
    app_debug: bool = False

    session_ttl_seconds: int = 900
    callback_deadline_seconds: int = 20
    session_retention_days: int = 90

    @field_validator("partner_pepper", "session_pepper")
    @classmethod
    def _pepper_length(cls, v: SecretStr) -> SecretStr:
        if len(v.get_secret_value()) < 32:
            raise ValueError("pepper must be at least 32 characters")
        return v

    @field_validator("secrets_key")
    @classmethod
    def _key_format(cls, v: SecretStr) -> SecretStr:
        try:
            key = base64.b64decode(v.get_secret_value(), validate=True)
        except binascii.Error as exc:
            raise ValueError("SECRETS_KEY must be base64") from exc
        if len(key) != 32:
            raise ValueError("SECRETS_KEY must decode to 32 bytes")
        return v

    def secrets_key_bytes(self) -> bytes:
        return base64.b64decode(self.secrets_key.get_secret_value())

    def invisible_key(self) -> bytes:
        """비가시 표식의 비트 배치 키. SECRETS_KEY에서 용도 문자열로 유도해 암호화 키 자체는 이미지 자식 프로세스에 주지 않는다.
        키를 바꾸면 그 전에 보낸 사진의 표식은 읽을 수 없으니 SECRETS_KEY 교체는 표식 조회 가능 기간(세션 보존 90일)과 함께 결정한다."""
        return hmac.new(self.secrets_key_bytes(), b"photoguard-invisible-v1", hashlib.sha256).digest()


def load_settings(**overrides) -> Settings:
    """기동·CLI의 설정 로드. 검증 실패는 필드 이름만 담은 고정 메시지로 종료한다 (traceback·입력값 없음)."""
    try:
        return Settings(**overrides)
    except ValidationError as exc:
        fields = sorted({str(e["loc"][0]) for e in exc.errors() if e.get("loc")})
        raise SystemExit("invalid settings: " + ", ".join(fields)) from None
    except SettingsError as exc:  # 환경값 파싱 실패(예: 목록이 JSON이 아님). 필드 이름만 남긴다
        match = re.search(r'field "([a-z_]+)"', str(exc))
        raise SystemExit("invalid settings: " + (match.group(1) if match else "?")) from None


@lru_cache
def get_settings() -> Settings:
    return load_settings()


def test_partners_allowed() -> bool:
    """`test` 제휴사(http·사설 IP 콜백 허용)는 로컬 개발·시험에서만. 운영 .env(Vault)에는 이 변수가 없다.
    등록(cli)과 전송(webhook) 양쪽이 같은 스위치를 본다 (보안점검 2026-10-27: 내부망 SSRF 오라클 차단)."""
    return os.environ.get("PG_ALLOW_TEST_PARTNERS") == "1"
