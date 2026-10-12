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
    invite_pepper: SecretStr
    # 세션 조회 키·레이트리밋 키의 HMAC 키 (시큐어코딩가이드 보안기능-솔트 없이 일방향 해시 함수 사용)
    session_pepper: SecretStr
    # 저장소를 쓰는 서비스(photo·distribution)에만 주입된다
    storage_key: SecretStr | None = None
    storage_dir: str = "/data/objects"
    allowed_origins: list[str]
    app_debug: bool = False

    session_idle_seconds: int = 1800
    session_absolute_seconds: int = 12 * 3600
    token_retention_days: int = 90

    @field_validator("invite_pepper", "session_pepper")
    @classmethod
    def _pepper_length(cls, v: SecretStr) -> SecretStr:
        if len(v.get_secret_value()) < 32:
            raise ValueError("pepper must be at least 32 characters")
        return v

    def storage_key_bytes(self) -> bytes:
        """저장소를 쓰는 서비스만 호출한다. 누락·형식 오류는 기동 단계에서 실패시킨다."""
        if self.storage_key is None:
            raise ValueError("STORAGE_KEY is required for this service")
        try:
            key = base64.b64decode(self.storage_key.get_secret_value(), validate=True)
        except binascii.Error as exc:
            raise ValueError("STORAGE_KEY must be base64") from exc
        if len(key) != 32:
            raise ValueError("STORAGE_KEY must decode to 32 bytes")
        return key


@lru_cache
def get_settings() -> Settings:
    return Settings()
