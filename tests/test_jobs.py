"""격리 작업 자식 프로세스의 환경 정리 시험 (상세설계 §10-5, R4 spawn 격리 지적)."""

import os

from app.core import jobs
from photoguard.image import NormalizedImage

SECRET_KEYS = ("STORAGE_KEY", "INVITE_PEPPER", "SESSION_PEPPER", "REDIS_URL", "PG_ADMIN_URL", "PG_CLI_URL")


def _env_probe() -> NormalizedImage:
    # 자식에서 실행: 남은 환경변수 이름만 돌려준다 (값은 보내지 않음)
    return NormalizedImage(b"keys:" + "\n".join(sorted(os.environ)).encode(), 1, 1, False)


def test_child_runs_without_secret_environment():
    assert "STORAGE_KEY" in os.environ  # conftest가 부모 환경에 설정
    result = jobs._run(_env_probe, ())
    keys = set(result.jpeg.removeprefix(b"keys:").decode().split("\n"))
    assert keys <= jobs._CHILD_ENV_KEEP | {""}
    assert not any(k in keys for k in SECRET_KEYS) and not any(k.startswith(("DATABASE_URL", "PG_")) for k in keys)
    assert "STORAGE_KEY" in os.environ and "PG_CLI_URL" in os.environ  # 부모 환경은 그대로
