"""인가 판정의 단일 위치 (상세설계 §3).

모든 판정은 세션의 user_id에서 출발해 DB에서 매 요청 다시 계산한다. 요청 본문의 역할·학급·수령자 값은
판정에 사용하지 않는다 (시큐어코딩가이드 보안기능-보안기능 결정에 사용되는 부적절한 입력값).
권한이 없으면 존재 여부를 숨기기 위해 NotFound를 낸다.
"""

import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import transaction
from app.core.errors import NotFound, Unauthenticated
from app.core.security import security_event
from app.models import ClassTeacher, GuardianLink, SchoolClass, User


@dataclass(frozen=True)
class Principal:
    user_id: uuid.UUID
    role: str
    auth_version: int
    display_name: str
    # 읽기 전용 매핑: 요청 처리 중 권한 정보가 바뀌지 않게 한다 (시큐어코딩가이드 캡슐화)
    # 담임인 학급 → 출처 조회 권한 여부
    teacher_classes: Mapping[uuid.UUID, bool] = field(default_factory=lambda: MappingProxyType({}))
    # 확인된(verified) 보호자 관계: 아동 → (학급, 관계 ID)
    guardian_children: Mapping[uuid.UUID, tuple[uuid.UUID, uuid.UUID]] = field(
        default_factory=lambda: MappingProxyType({})
    )

    @property
    def class_ids(self) -> frozenset[uuid.UUID]:
        return frozenset(self.teacher_classes) | frozenset(c for c, _ in self.guardian_children.values())

    # ------------------------------------------------------------ 판정 (실패 시 NotFound)

    def require_teacher(self, class_id: uuid.UUID) -> None:
        if class_id not in self.teacher_classes:
            raise NotFound()

    def require_provenance(self, class_id: uuid.UUID) -> None:
        if not self.teacher_classes.get(class_id, False):
            raise NotFound()

    def require_member(self, class_id: uuid.UUID) -> None:
        """앨범 열람 자격: 담임 또는 그 학급 아동의 확인된 보호자 (동의 여부와 무관)."""
        if class_id not in self.class_ids:
            raise NotFound()

    def can_view(self, class_id: uuid.UUID, scope: str, exposed: Iterable[uuid.UUID]) -> bool:
        """사진 열람 자격의 단일 규칙 (상세설계 §3): group은 학급 구성원, individual은 담임 또는 노출 아동의
        확인된 보호자. recheck_recipient()가 같은 규칙을 잠금 아래 DB 기준으로 다시 적용한다."""
        if class_id in self.teacher_classes:
            return True
        mine = {c for c, (cid, _) in self.guardian_children.items() if cid == class_id}
        return bool(mine) if scope == "group" else bool(mine & set(exposed))

    def require_viewer(self, class_id: uuid.UUID, scope: str, exposed: Iterable[uuid.UUID]) -> None:
        if not self.can_view(class_id, scope, exposed):
            raise NotFound()

    def require_guardian_of(self, child_id: uuid.UUID) -> tuple[uuid.UUID, uuid.UUID]:
        """반환: (class_id, guardian_link_id)"""
        try:
            return self.guardian_children[child_id]
        except KeyError:
            raise NotFound() from None


def load_principal(user_id: str, auth_version: int) -> Principal:
    """세션의 user_id로 현재 권한을 계산한다. 계정 비활성·비밀번호 변경(auth_version 불일치) 시 거부."""
    try:
        uid = uuid.UUID(user_id)
    except ValueError:
        raise Unauthenticated() from None
    with transaction(user_id=str(uid)) as db:
        user = db.execute(
            select(User.id, User.role, User.status, User.auth_version, User.display_name).where(User.id == uid)
        ).one_or_none()
        if user is None or user.status != "active" or user.auth_version != auth_version:
            security_event("auth_version_rejected")  # 비밀번호 변경·비활성화 이후의 기존 세션
            raise Unauthenticated()
        teacher_classes: dict[uuid.UUID, bool] = {}
        guardian_children: dict[uuid.UUID, tuple[uuid.UUID, uuid.UUID]] = {}
        if user.role == "teacher":
            rows = db.execute(
                select(ClassTeacher.class_id, ClassTeacher.can_lookup_provenance)
                .join(SchoolClass, SchoolClass.id == ClassTeacher.class_id)
                .where(ClassTeacher.teacher_id == uid, SchoolClass.status == "active")
            )
            teacher_classes = {r.class_id: r.can_lookup_provenance for r in rows}
        else:
            # RLS own_read 정책으로 본인 관계만 보인다
            rows = db.execute(
                select(GuardianLink.child_id, GuardianLink.class_id, GuardianLink.id)
                .join(SchoolClass, SchoolClass.id == GuardianLink.class_id)
                .where(
                    GuardianLink.guardian_id == uid,
                    GuardianLink.status == "verified",
                    SchoolClass.status == "active",
                )
            )
            guardian_children = {r.child_id: (r.class_id, r.id) for r in rows}
    return Principal(
        uid, user.role, user.auth_version, user.display_name,
        MappingProxyType(teacher_classes), MappingProxyType(guardian_children),
    )


def _recheck_user(db: Session, principal: Principal, class_id: uuid.UUID) -> None:
    # 사용자 행을 FOR SHARE로 잠가 계정 비활성화·비밀번호 변경과 직렬화한다 (상세설계 §5)
    user = db.execute(
        select(User.status, User.auth_version).where(User.id == principal.user_id).with_for_update(read=True)
    ).one_or_none()
    if user is None or user.status != "active" or user.auth_version != principal.auth_version:
        raise NotFound()
    if db.execute(select(SchoolClass.status).where(SchoolClass.id == class_id)).scalar_one_or_none() != "active":
        raise NotFound()


def recheck_teacher(db: Session, principal: Principal, class_id: uuid.UUID) -> None:
    """lock_class() 직후 호출: 요청 시작 시점의 Principal이 아니라 현재 DB 기준으로 담임 자격을 확인한다 (R3-F1)."""
    _recheck_user(db, principal, class_id)
    assigned = db.execute(
        select(ClassTeacher.teacher_id).where(
            ClassTeacher.class_id == class_id, ClassTeacher.teacher_id == principal.user_id
        )
    ).first()
    if assigned is None:
        raise NotFound()


def recheck_recipient(
    db: Session, principal: Principal, class_id: uuid.UUID, scope: str = "group", exposed: Iterable[uuid.UUID] = ()
) -> None:
    """학급 잠금 아래에서 수령자의 현재 자격을 다시 확인한다 (배포 최종 승인·신고 등). Principal.can_view와 같은
    규칙: group은 담임 또는 학급의 확인된 보호자, individual은 담임 또는 노출 아동의 확인된 보호자."""
    _recheck_user(db, principal, class_id)
    is_teacher = db.execute(
        select(ClassTeacher.teacher_id).where(
            ClassTeacher.class_id == class_id, ClassTeacher.teacher_id == principal.user_id
        )
    ).first()
    if is_teacher:
        return
    verified = select(GuardianLink.id).where(
        GuardianLink.class_id == class_id,
        GuardianLink.guardian_id == principal.user_id,
        GuardianLink.status == "verified",
    )
    if scope != "group":
        verified = verified.where(GuardianLink.child_id.in_(list(exposed)))
    if db.execute(verified).first() is None:
        raise NotFound()
