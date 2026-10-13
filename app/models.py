"""데이터 모델 (상세설계 §7).

학급 소속 테이블은 모두 class_id를 갖고, 부모와 (id, class_id) 복합 FK로 연결해
서로 다른 학급의 객체를 조합하는 것을 DB 제약으로 막는다. (OWASP A01, 부적절한 인가)
"""

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

PURPOSE_CLASS_SHARE = "class_share"


class Base(DeclarativeBase):
    # INSERT 시 서버 기본값을 RETURNING으로 다시 읽지 않는다 → INSERT만 허용된 역할(감사 기록 등)도 쓰기 가능
    __mapper_args__ = {"eager_defaults": False}


def _pk() -> Mapped[uuid.UUID]:
    return mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)


def _now() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


# ---------------------------------------------------------------- identity


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("role IN ('teacher', 'guardian')", name="ck_users_role"),
        CheckConstraint("status IN ('active', 'disabled')", name="ck_users_status"),
        {"schema": "identity"},
    )
    id: Mapped[uuid.UUID] = _pk()
    role: Mapped[str] = mapped_column(String(16))
    login_id: Mapped[str] = mapped_column(String(64), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    display_name: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), default="active")
    auth_version: Mapped[int] = mapped_column(Integer, default=1)
    # FOR SHARE/UPDATE 잠금에는 UPDATE 권한이 필요하다. 서비스 역할에는 이 열의 UPDATE만 부여해
    # 잠금은 가능하되 실제 계정 데이터는 바꿀 수 없게 한다 (security.sql 참고)
    lock_seq: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = _now()


class SchoolClass(Base):
    __tablename__ = "classes"
    __table_args__ = (
        CheckConstraint("status IN ('active', 'closed')", name="ck_classes_status"),
        {"schema": "identity"},
    )
    id: Mapped[uuid.UUID] = _pk()
    name: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), default="active")
    share_days_default: Mapped[int] = mapped_column(Integer, default=180)
    lock_seq: Mapped[int] = mapped_column(Integer, default=0)  # User.lock_seq 주석 참고
    created_at: Mapped[datetime] = _now()


class ClassTeacher(Base):
    __tablename__ = "class_teachers"
    __table_args__ = {"schema": "identity"}
    class_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("identity.classes.id"), primary_key=True)
    teacher_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("identity.users.id"), primary_key=True)
    can_lookup_provenance: Mapped[bool] = mapped_column(Boolean, default=False)


class Child(Base):
    __tablename__ = "children"
    __table_args__ = (UniqueConstraint("id", "class_id"), {"schema": "identity"})
    id: Mapped[uuid.UUID] = _pk()
    class_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("identity.classes.id"))
    alias: Mapped[str] = mapped_column(String(32))
    created_at: Mapped[datetime] = _now()


class Invite(Base):
    __tablename__ = "invites"
    __table_args__ = (
        UniqueConstraint("id", "class_id", "child_id"),
        ForeignKeyConstraint(["child_id", "class_id"], ["identity.children.id", "identity.children.class_id"]),
        CheckConstraint("max_uses BETWEEN 1 AND 2", name="ck_invites_max_uses"),
        CheckConstraint("used_count >= 0 AND used_count <= max_uses", name="ck_invites_used"),
        {"schema": "identity"},
    )
    id: Mapped[uuid.UUID] = _pk()
    class_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    child_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    code_hash: Mapped[bytes] = mapped_column(LargeBinary, unique=True)
    max_uses: Mapped[int] = mapped_column(Integer)
    used_count: Mapped[int] = mapped_column(Integer, default=0)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("identity.users.id"))
    created_at: Mapped[datetime] = _now()


class GuardianLink(Base):
    __tablename__ = "guardian_links"
    __table_args__ = (
        UniqueConstraint("id", "class_id"),
        UniqueConstraint("id", "child_id", "class_id"),
        ForeignKeyConstraint(["child_id", "class_id"], ["identity.children.id", "identity.children.class_id"]),
        ForeignKeyConstraint(
            ["invite_id", "class_id", "child_id"],
            ["identity.invites.id", "identity.invites.class_id", "identity.invites.child_id"],
        ),
        CheckConstraint("status IN ('pending', 'verified', 'rejected', 'revoked')", name="ck_links_status"),
        # 재초대 허용: 종료된 관계(rejected/revoked)는 이력으로 남기고 활성 관계만 유일
        Index(
            "uq_links_active",
            "child_id",
            "guardian_id",
            unique=True,
            postgresql_where=text("status IN ('pending', 'verified')"),
        ),
        {"schema": "identity"},
    )
    id: Mapped[uuid.UUID] = _pk()
    class_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    child_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    guardian_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("identity.users.id"))
    invite_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    status: Mapped[str] = mapped_column(String(16), default="pending")
    decided_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("identity.users.id"))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _now()


# ---------------------------------------------------------------- consent


class ConsentText(Base):
    __tablename__ = "consent_texts"
    __table_args__ = (UniqueConstraint("purpose", "version"), {"schema": "consent"})
    id: Mapped[uuid.UUID] = _pk()
    purpose: Mapped[str] = mapped_column(String(32))
    version: Mapped[int] = mapped_column(Integer)
    body: Mapped[str] = mapped_column(Text)
    active: Mapped[bool] = mapped_column(Boolean, default=False)


class GuardianConsent(Base):
    __tablename__ = "guardian_consents"
    __table_args__ = (
        # 동의의 관계·아동·학급이 서로 일치해야 한다 (R3-F6)
        ForeignKeyConstraint(
            ["guardian_link_id", "child_id", "class_id"],
            ["identity.guardian_links.id", "identity.guardian_links.child_id", "identity.guardian_links.class_id"],
        ),
        {"schema": "consent"},
    )
    guardian_link_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    purpose: Mapped[str] = mapped_column(String(32), primary_key=True)
    class_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    child_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    granted: Mapped[bool] = mapped_column(Boolean)
    text_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("consent.consent_texts.id"))
    updated_at: Mapped[datetime] = _now()


class ChildConsentState(Base):
    """아동 단위 유효 동의와 버전. 유효 동의에 영향을 주는 모든 변경마다 version+1 (상세설계 §4)."""

    __tablename__ = "child_consent_state"
    __table_args__ = (
        ForeignKeyConstraint(["child_id", "class_id"], ["identity.children.id", "identity.children.class_id"]),
        {"schema": "consent"},
    )
    child_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    purpose: Mapped[str] = mapped_column(String(32), primary_key=True)
    class_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    version: Mapped[int] = mapped_column(Integer, default=1)
    effective: Mapped[bool] = mapped_column(Boolean, default=False)


class ConsentEvent(Base):
    __tablename__ = "consent_events"
    __table_args__ = (
        ForeignKeyConstraint(["child_id", "class_id"], ["identity.children.id", "identity.children.class_id"]),
        {"schema": "consent"},
    )
    id: Mapped[uuid.UUID] = _pk()
    class_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    child_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    purpose: Mapped[str] = mapped_column(String(32))
    actor_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("identity.users.id"))
    guardian_link_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    kind: Mapped[str] = mapped_column(String(32))  # grant / withdraw / link_verified / link_ended
    text_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("consent.consent_texts.id"))
    before_effective: Mapped[bool] = mapped_column(Boolean)
    after_effective: Mapped[bool] = mapped_column(Boolean)
    child_version: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = _now()


# ---------------------------------------------------------------- photo


class StoredObject(Base):
    __tablename__ = "objects"
    __table_args__ = (
        UniqueConstraint("id", "class_id"),
        CheckConstraint("state IN ('pending', 'active', 'deleting')", name="ck_objects_state"),
        {"schema": "photo"},
    )
    id: Mapped[uuid.UUID] = _pk()
    class_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("identity.classes.id"))
    state: Mapped[str] = mapped_column(String(16), default="pending")
    created_at: Mapped[datetime] = _now()


class Photo(Base):
    __tablename__ = "photos"
    __table_args__ = (
        UniqueConstraint("id", "class_id"),
        CheckConstraint("status IN ('active', 'blocked', 'deleting')", name="ck_photos_status"),
        CheckConstraint("purpose = 'class_share'", name="ck_photos_purpose"),  # PURPOSE_CLASS_SHARE와 같은 고정 문자열
        # group: 학급 전체 공개(동의 기반). individual: 한 가족용 — 노출 아동 1명, 그 아동의 보호자·담임에게만 배포
        CheckConstraint("scope IN ('group', 'individual')", name="ck_photos_scope"),
        # 현재 버전은 반드시 같은 사진·같은 학급의 버전 (R3-F6). 버전 삭제 시 current_version_id만 NULL
        ForeignKeyConstraint(
            ["current_version_id", "id", "class_id"],
            ["photo.photo_versions.id", "photo.photo_versions.photo_id", "photo.photo_versions.class_id"],
            name="fk_photos_current_version",
            use_alter=True,
            ondelete="SET NULL (current_version_id)",
        ),
        {"schema": "photo"},
    )
    id: Mapped[uuid.UUID] = _pk()
    class_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("identity.classes.id"))
    purpose: Mapped[str] = mapped_column(String(32), default=PURPOSE_CLASS_SHARE)
    scope: Mapped[str] = mapped_column(String(16), default="group", server_default="group")
    status: Mapped[str] = mapped_column(String(16), default="active")
    blocked_reason: Mapped[str | None] = mapped_column(String(16))
    revision: Mapped[int] = mapped_column(Integer, default=1)
    current_version_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    share_ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("identity.users.id"))
    created_at: Mapped[datetime] = _now()


class PhotoVersion(Base):
    __tablename__ = "photo_versions"
    __table_args__ = (
        UniqueConstraint("id", "class_id"),
        UniqueConstraint("id", "photo_id", "class_id"),
        UniqueConstraint("photo_id", "version_no"),
        ForeignKeyConstraint(["photo_id", "class_id"], ["photo.photos.id", "photo.photos.class_id"]),
        ForeignKeyConstraint(["object_id", "class_id"], ["photo.objects.id", "photo.objects.class_id"]),
        CheckConstraint("status IN ('active', 'superseded')", name="ck_versions_status"),
        CheckConstraint("full_review_confirmed", name="ck_versions_reviewed"),
        {"schema": "photo"},
    )
    id: Mapped[uuid.UUID] = _pk()
    photo_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    class_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    version_no: Mapped[int] = mapped_column(Integer)
    object_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    width: Mapped[int] = mapped_column(Integer)
    height: Mapped[int] = mapped_column(Integer)
    reviewer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("identity.users.id"))
    reviewed_at: Mapped[datetime] = _now()
    full_review_confirmed: Mapped[bool] = mapped_column(Boolean)
    no_exposed_confirmed: Mapped[bool] = mapped_column(Boolean)
    input_metadata_found: Mapped[bool] = mapped_column(Boolean)
    status: Mapped[str] = mapped_column(String(16), default="active")


class VersionChild(Base):
    """게시 시점의 노출 아동별 동의 버전 스냅샷 (상세설계 §5 I2)."""

    __tablename__ = "version_children"
    __table_args__ = (
        ForeignKeyConstraint(["version_id", "class_id"], ["photo.photo_versions.id", "photo.photo_versions.class_id"]),
        ForeignKeyConstraint(["child_id", "class_id"], ["identity.children.id", "identity.children.class_id"]),
        {"schema": "photo"},
    )
    version_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    child_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    class_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    consent_version: Mapped[int] = mapped_column(Integer)


class Report(Base):
    __tablename__ = "reports"
    __table_args__ = (
        ForeignKeyConstraint(["photo_id", "class_id"], ["photo.photos.id", "photo.photos.class_id"]),
        CheckConstraint("kind IN ('looks_wrong', 'not_my_child')", name="ck_reports_kind"),
        ForeignKeyConstraint(["child_id", "class_id"], ["identity.children.id", "identity.children.class_id"]),
        {"schema": "photo"},
    )
    id: Mapped[uuid.UUID] = _pk()
    photo_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    class_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    reporter_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("identity.users.id"))
    kind: Mapped[str] = mapped_column(String(16))
    child_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    created_at: Mapped[datetime] = _now()


# ---------------------------------------------------------------- distribution


class DistToken(Base):
    __tablename__ = "tokens"
    __table_args__ = (
        CheckConstraint("octet_length(token) = 8", name="ck_tokens_len"),
        # 토큰의 사진·버전·학급이 서로 일치해야 한다 (R3-F6)
        ForeignKeyConstraint(
            ["version_id", "photo_id", "class_id"],
            ["photo.photo_versions.id", "photo.photo_versions.photo_id", "photo.photo_versions.class_id"],
        ),
        {"schema": "dist"},
    )
    id: Mapped[uuid.UUID] = _pk()
    token: Mapped[bytes] = mapped_column(LargeBinary, unique=True)
    class_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    photo_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    version_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    recipient_user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("identity.users.id"))
    purpose: Mapped[str] = mapped_column(String(32))
    issued_at: Mapped[datetime] = _now()
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


# ---------------------------------------------------------------- audit


class Notification(Base):
    __tablename__ = "notifications"
    __table_args__ = {"schema": "audit"}
    id: Mapped[uuid.UUID] = _pk()
    class_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("identity.classes.id"))
    recipient_user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("identity.users.id"))
    kind: Mapped[str] = mapped_column(String(32))  # consent_withdrawn / photo_reported
    photo_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    child_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    created_at: Mapped[datetime] = _now()
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AccessLog(Base):
    __tablename__ = "access_logs"
    __table_args__ = {"schema": "audit"}
    id: Mapped[uuid.UUID] = _pk()
    actor_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    action: Mapped[str] = mapped_column(String(32))
    class_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    target_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    reason: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = _now()
