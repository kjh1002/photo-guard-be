"""데이터 모델 (외부API설계 §2·§3).

처리 원장에는 아동 이름·아동 id·사진이 없다. 아동 스냅샷은 세션 동안만 Redis에 있다.
"""

from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Integer, LargeBinary, String, UniqueConstraint, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

SESSION_STATES = ("created", "opened", "processing", "delivered", "delivery_unknown", "failed", "cancelled", "expired")
TERMINAL_STATES = frozenset(SESSION_STATES[3:])
RULES_VERSION = 1


class Base(DeclarativeBase):
    # INSERT 시 서버 기본값을 RETURNING으로 다시 읽지 않는다
    __mapper_args__ = {"eager_defaults": False}


def _now() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class Partner(Base):
    __tablename__ = "partners"
    __table_args__ = (
        CheckConstraint("env IN ('test', 'live')", name="ck_partners_env"),
        CheckConstraint("status IN ('active', 'suspended')", name="ck_partners_status"),
    )
    id: Mapped[str] = mapped_column(String(11), primary_key=True)  # cp_<8hex>
    name: Mapped[str] = mapped_column(String(64))
    env: Mapped[str] = mapped_column(String(4))
    status: Mapped[str] = mapped_column(String(16), default="active")
    # 인증키는 HMAC(PARTNER_PEPPER)만 저장. 교체 시 이전 키는 prev_key_expires_at까지 중첩 허용, 폐기 시 둘 다 NULL
    api_key_hash: Mapped[bytes | None] = mapped_column(LargeBinary(32))
    prev_api_key_hash: Mapped[bytes | None] = mapped_column(LargeBinary(32))
    prev_key_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # 웹훅 서명 비밀. SECRETS_KEY로 AES-GCM 암호화 저장, 전송 함수 안에서만 복호화 (외부API설계 §6)
    webhook_secret_enc: Mapped[bytes] = mapped_column(LargeBinary(128))
    callback_url: Mapped[str] = mapped_column(String(512))
    return_url: Mapped[str] = mapped_column(String(512))
    # 제휴사 서버 IP 허용목록 (쉼표로 구분한 CIDR). NULL/빈 값 = 제한 없음 (등록 직후 IP를 아직 모를 때)
    allowed_cidrs: Mapped[str | None] = mapped_column(String(512))
    created_at: Mapped[datetime] = _now()


class Session(Base):
    __tablename__ = "sessions"
    __table_args__ = (
        UniqueConstraint("partner_id", "idempotency_key", name="uq_sessions_idempotency"),
        CheckConstraint(
            "state IN ('created', 'opened', 'processing', 'delivered', 'delivery_unknown', 'failed', 'cancelled', 'expired')",
            name="ck_sessions_state",
        ),
    )
    id: Mapped[str] = mapped_column(String(18), primary_key=True)  # 공개 세션 ID s_<16hex>
    token_hash: Mapped[bytes] = mapped_column(LargeBinary(32), unique=True)  # 비밀 토큰 HMAC(SESSION_PEPPER)
    partner_id: Mapped[str] = mapped_column(ForeignKey("partners.id"))
    idempotency_key: Mapped[str | None] = mapped_column(String(64))
    request_hash: Mapped[bytes | None] = mapped_column(LargeBinary(32))  # 멱등키 재사용 시 본문 동일성 확인
    # 멱등키 재요청에 돌려줄 원래 생성 응답(토큰 포함) — SECRETS_KEY로 AES-GCM 암호화 (Redis·평문 없음)
    idem_response_enc: Mapped[bytes | None] = mapped_column(LargeBinary)
    state: Mapped[str] = mapped_column(String(20), default="created")
    attempt_id: Mapped[str | None] = mapped_column(String(16))  # processing 선점 소유자
    # 선점 시 기록. 지나도 processing이면 결과 기록이 안 된 것 → 다음 요청이 delivery_unknown으로 수렴
    processing_deadline: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    modes: Mapped[str] = mapped_column(String(32))  # 허용 모드, 쉼표 구분
    state_param: Mapped[str | None] = mapped_column(String(128))  # 제휴사 복귀용 opaque 값
    # 완료 시 기록 (아동 id·이름 없음)
    mode: Mapped[str | None] = mapped_column(String(16))
    exposed_count: Mapped[int | None] = mapped_column(Integer)
    full_review_confirmed: Mapped[bool | None] = mapped_column(Boolean)
    no_exposed_confirmed: Mapped[bool | None] = mapped_column(Boolean)
    rules_version: Mapped[int | None] = mapped_column(Integer)
    delivery_attempts: Mapped[int] = mapped_column(Integer, default=0)
    error_code: Mapped[str | None] = mapped_column(String(32))
    # 전송된 사진의 비가시 표식 토큰과 최종 크기 (출처 조회용, 외부API설계 §12)
    mark_token: Mapped[bytes | None] = mapped_column(LargeBinary(8), unique=True)
    image_fingerprint: Mapped[bytes | None] = mapped_column(LargeBinary(32))
    image_width: Mapped[int | None] = mapped_column(Integer)
    image_height: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = _now()
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    opened_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
