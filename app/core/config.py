import base64
import binascii
from functools import lru_cache

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """모든 비밀은 환경변수로만 주입한다. 기본값 없음 → 누락 시 기동 실패.
    (시큐어코딩가이드 보안기능-하드코드된 중요정보)"""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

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


@lru_cache
def get_settings() -> Settings:
    return Settings()
