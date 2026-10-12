"""identity-service: 교사·보호자 인증, 세션, 초대코드, 학급·아동, 보호자↔아동 관계 확인 (기획서 2.4).

보안 근거: 상세설계 §3(권한), §5(잠금), §7(관계 전이), §9(세션·초대).
"""

import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from app.core.app_factory import create_app, current_principal, public
from app.core.authz import Principal, recheck_teacher
from app.core.config import get_settings
from app.core.consent_state import recompute_child_consent
from app.core.db import lock_class, transaction
from app.core.errors import AppError, Conflict, NotFound, Unauthenticated
from app.core.security import (
    client_ip,
    create_session,
    destroy_session,
    hash_password,
    keyed_hash,
    load_session,
    password_policy_ok,
    rate_limit,
    security_event,
    verify_password,
)
from app.models import (
    PURPOSE_CLASS_SHARE,
    AccessLog,
    Child,
    ChildConsentState,
    GuardianConsent,
    GuardianLink,
    Invite,
    SchoolClass,
    User,
)

router = APIRouter()
Auth = Annotated[Principal, Depends(current_principal)]

# 혼동 문자(0/O, 1/I/L 등) 제외 32진. 10자 ≈ 50비트
_INVITE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"
_INVITE_LEN = 10
_LoginId = Annotated[str, Field(min_length=4, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")]
_InviteCode = Annotated[str, Field(min_length=_INVITE_LEN, max_length=_INVITE_LEN + 2)]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LoginIn(Strict):
    login_id: _LoginId
    password: str = Field(min_length=1, max_length=128)


class RegisterIn(Strict):
    invite_code: _InviteCode
    login_id: _LoginId
    password: str = Field(min_length=10, max_length=128)
    display_name: str = Field(min_length=1, max_length=32)


class RedeemIn(Strict):
    invite_code: _InviteCode


class ChildIn(Strict):
    alias: str = Field(min_length=1, max_length=32)


class InviteIn(Strict):
    child_id: uuid.UUID
    max_uses: int = Field(default=2, ge=1, le=2)
    ttl_hours: int = Field(default=72, ge=1, le=72)


class DecisionIn(Strict):
    decision: Literal["verify", "reject", "revoke"]


class PasswordChangeIn(Strict):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=10, max_length=128)


class WeakPassword(AppError):
    status, code, message = 422, "WEAK_PASSWORD", (
        "비밀번호는 10자 이상, 서로 다른 문자 4개 이상이고 숫자로만 이뤄지거나 아이디를 포함하면 안 돼요."
    )


class WrongPassword(AppError):
    status, code, message = 400, "WRONG_PASSWORD", "현재 비밀번호를 확인해 주세요."


class InvalidInvite(AppError):
    # 만료·소진·폐기·존재하지 않음을 구분하지 않는다
    status, code, message = 400, "INVALID_INVITE", "초대 코드를 확인해 주세요."


class LoginIdTaken(AppError):
    status, code, message = 409, "LOGIN_ID_TAKEN", "이미 사용 중인 아이디예요."


# ---------------------------------------------------------------- 공통


def _invite_hash(code: str) -> bytes:
    normalized = code.replace("-", "").strip().upper()
    return keyed_hash("invite", normalized, get_settings().invite_pepper.get_secret_value())


def _now() -> datetime:
    return datetime.now(UTC)


def _audit(db, actor: uuid.UUID, action: str, class_id: uuid.UUID | None, target: uuid.UUID | None) -> None:
    db.add(AccessLog(actor_id=actor, action=action, class_id=class_id, target_id=target))


def _consume_invite(db, code: str, guardian_id: uuid.UUID, new_user: User | None = None) -> GuardianLink:
    """초대 확인·차감 → (가입이면) 사용자 생성 → pending 관계 생성. 호출자의 트랜잭션 안에서 실행되며
    실패 시 전체 롤백된다 (R2-6). 사용자 INSERT를 초대 확인 뒤에 두어, 유효한 초대 없이는
    아이디 중복 여부를 알 수 없게 한다 (R3-F5 계정 열거 방지)."""
    code_hash = _invite_hash(code)
    invite = db.execute(select(Invite.id, Invite.class_id, Invite.child_id).where(Invite.code_hash == code_hash)).one_or_none()
    if invite is None:
        raise InvalidInvite()
    lock_class(db, invite.class_id)
    if db.execute(select(SchoolClass.status).where(SchoolClass.id == invite.class_id)).scalar_one() != "active":
        raise InvalidInvite()
    active_link = db.execute(
        select(GuardianLink.id).where(
            GuardianLink.child_id == invite.child_id,
            GuardianLink.guardian_id == guardian_id,
            GuardianLink.status.in_(("pending", "verified")),
        )
    ).first()
    if active_link is not None:
        raise Conflict("이미 연결 요청이 있어요.")  # 차감하지 않는다
    # 조건부 원자 차감 — 마지막 1회를 두 요청이 동시에 쓰지 못한다
    consumed = db.execute(
        update(Invite)
        .where(
            Invite.id == invite.id,
            Invite.used_count < Invite.max_uses,
            Invite.expires_at > _now(),
            Invite.revoked_at.is_(None),
        )
        .values(used_count=Invite.used_count + 1)
        .returning(Invite.id)
    ).first()
    if consumed is None:
        raise InvalidInvite()
    if new_user is not None:
        db.add(new_user)
        db.flush()
    link = GuardianLink(
        class_id=invite.class_id, child_id=invite.child_id, guardian_id=guardian_id, invite_id=invite.id, status="pending"
    )
    db.add(link)
    db.flush()
    return link


# ---------------------------------------------------------------- 인증


@router.post("/login")
@public
def login(body: LoginIn, request: Request, response: Response) -> dict[str, bool]:
    rate_limit("login-ip", client_ip(request), 20, 900)
    rate_limit("login-id", body.login_id.lower(), 5, 900)
    with transaction() as db:
        user = db.execute(
            select(User.id, User.password_hash, User.status, User.auth_version).where(User.login_id == body.login_id)
        ).one_or_none()
    # 없는 계정도 같은 비용의 검증을 수행하고 같은 오류를 낸다
    ok = verify_password(user.password_hash if user else None, body.password)
    if not ok or user is None or user.status != "active":
        # 로그인 ID 원문 대신 키 있는 해시 일부만 기록 (반복 시도 추적용)
        subject = keyed_hash("log", body.login_id.lower(), get_settings().session_pepper.get_secret_value())
        security_event("login_failed", subject=subject.hex()[:16])
        raise Unauthenticated("아이디 또는 비밀번호를 확인해 주세요.")
    with transaction() as db:
        # 검증 사이에 비밀번호 변경·비활성화가 있었다면 이전 인증 결과로 세션을 만들지 않는다 (R2-5)
        current = db.execute(select(User.auth_version, User.status).where(User.id == user.id)).one()
    if current.auth_version != user.auth_version or current.status != "active":
        raise Unauthenticated("아이디 또는 비밀번호를 확인해 주세요.")
    destroy_session(response, load_session(request))  # 세션 고정 방지: 기존 세션 폐기 후 새로 발급
    create_session(response, str(user.id), user.auth_version)
    return {"ok": True}


@router.post("/logout")
def logout(request: Request, response: Response, _: Auth) -> dict[str, bool]:
    destroy_session(response, request.state.session)
    return {"ok": True}


@router.post("/password")
def change_password(body: PasswordChangeIn, request: Request, response: Response, p: Auth) -> dict[str, bool]:
    """비밀번호 변경 (OWASP A07): 현재 비밀번호 확인 → 해시·auth_version+1을 한 트랜잭션으로 갱신 →
    모든 기존 세션 무효화 후 현재 기기에 새 세션 발급 (상세설계 §9)."""
    rate_limit("password", str(p.user_id), 5, 900)
    with transaction(p) as db:
        # 사용자 행을 잠가 동시 변경·비활성화와 직렬화한다
        user = db.execute(
            select(User.login_id, User.password_hash, User.status, User.auth_version)
            .where(User.id == p.user_id)
            .with_for_update()
        ).one_or_none()
        if user is None or user.status != "active" or user.auth_version != p.auth_version:
            raise Unauthenticated()
        if not verify_password(user.password_hash, body.current_password):
            security_event("password_change_failed")
            raise WrongPassword()
        if not password_policy_ok(body.new_password, user.login_id):
            raise WeakPassword()
        new_version = user.auth_version + 1
        db.execute(
            update(User)
            .where(User.id == p.user_id)
            .values(password_hash=hash_password(body.new_password), auth_version=new_version)
        )
    destroy_session(response, request.state.session)  # 세션 고정 방지: 새 세션 ID 발급
    create_session(response, str(p.user_id), new_version)
    return {"ok": True}


@router.get("/me")
def me(request: Request, p: Auth) -> dict:
    with transaction(p) as db:
        classes = {
            r.id: r.name
            for r in db.execute(select(SchoolClass.id, SchoolClass.name).where(SchoolClass.id.in_(p.class_ids)))
        }
        children = db.execute(
            select(Child.id, Child.alias, Child.class_id).where(Child.id.in_(p.guardian_children))
        ).all()
    return {
        "user_id": str(p.user_id),
        "role": p.role,
        "display_name": p.display_name,
        "csrf_token": request.state.session.csrf,
        "teacher_classes": [
            {"class_id": str(c), "name": classes.get(c), "can_lookup_provenance": v} for c, v in p.teacher_classes.items()
        ],
        "children": [{"child_id": str(c.id), "alias": c.alias, "class_id": str(c.class_id)} for c in children],
    }


@router.post("/register", status_code=201)
@public
def register(body: RegisterIn, request: Request, response: Response) -> dict[str, bool]:
    rate_limit("invite-ip", client_ip(request), 10, 900)
    if not password_policy_ok(body.password, body.login_id):
        raise WeakPassword()
    user_id = uuid.uuid4()
    password_hash = hash_password(body.password)
    new_user = User(id=user_id, role="guardian", login_id=body.login_id, display_name=body.display_name,
                    password_hash=password_hash)
    try:
        with transaction(user_id=str(user_id)) as db:
            _consume_invite(db, body.invite_code, user_id, new_user)
    except IntegrityError as exc:
        # 아이디 유일 제약 위반만 중복으로 안내하고, 그 밖의 무결성 오류는 그대로 올린다 (R3 부적절한 예외처리)
        if getattr(getattr(exc.orig, "diag", None), "constraint_name", None) == "users_login_id_key":
            raise LoginIdTaken() from None
        raise
    create_session(response, str(user_id), 1)
    return {"ok": True}


@router.post("/invites/redeem", status_code=201)
def redeem(body: RedeemIn, request: Request, p: Auth) -> dict[str, bool]:
    rate_limit("invite-ip", client_ip(request), 10, 900)
    if p.role != "guardian":
        raise NotFound()
    with transaction(p) as db:
        _consume_invite(db, body.invite_code, p.user_id)
    return {"ok": True}


@router.get("/my-children")
def my_children(p: Auth) -> list[dict]:
    """보호자 본인의 관계 상태. 확인 전(pending 등)에는 아동 별칭을 보여주지 않는다 (R2 권한표)."""
    with transaction(p) as db:
        links = db.execute(
            select(GuardianLink.id, GuardianLink.child_id, GuardianLink.status, GuardianLink.created_at)
            .where(GuardianLink.guardian_id == p.user_id)
            .order_by(GuardianLink.created_at)
        ).all()
        aliases = dict(db.execute(select(Child.id, Child.alias).where(Child.id.in_(p.guardian_children))).all())
    return [
        {
            "link_id": str(link.id),
            "status": link.status,
            "child_id": str(link.child_id) if link.status == "verified" else None,
            "child_alias": aliases.get(link.child_id) if link.status == "verified" else None,
        }
        for link in links
    ]


# ---------------------------------------------------------------- 담임: 아동·초대·관계


@router.get("/classes/{class_id}/children")
def list_children(class_id: uuid.UUID, p: Auth) -> list[dict]:
    p.require_teacher(class_id)
    with transaction(p) as db:
        rows = db.execute(select(Child.id, Child.alias).where(Child.class_id == class_id).order_by(Child.created_at)).all()
    return [{"child_id": str(r.id), "alias": r.alias} for r in rows]


@router.post("/classes/{class_id}/children", status_code=201)
def add_child(class_id: uuid.UUID, body: ChildIn, p: Auth) -> dict[str, str]:
    p.require_teacher(class_id)
    with transaction(p) as db:
        lock_class(db, class_id)
        recheck_teacher(db, p, class_id)
        child = Child(class_id=class_id, alias=body.alias)
        db.add(child)
        db.flush()
        db.add(ChildConsentState(child_id=child.id, class_id=class_id, purpose=PURPOSE_CLASS_SHARE, version=1, effective=False))
    return {"child_id": str(child.id)}


@router.post("/classes/{class_id}/invites", status_code=201)
def create_invite(class_id: uuid.UUID, body: InviteIn, p: Auth) -> dict[str, str]:
    p.require_teacher(class_id)
    code = "".join(secrets.choice(_INVITE_ALPHABET) for _ in range(_INVITE_LEN))
    expires_at = _now() + timedelta(hours=body.ttl_hours)
    with transaction(p) as db:
        lock_class(db, class_id)
        recheck_teacher(db, p, class_id)
        if db.execute(select(Child.id).where(Child.id == body.child_id, Child.class_id == class_id)).first() is None:
            raise NotFound()
        invite = Invite(class_id=class_id, child_id=body.child_id, code_hash=_invite_hash(code),
                        max_uses=body.max_uses, expires_at=expires_at, created_by=p.user_id)
        db.add(invite)
        db.flush()
    # 원문 코드는 이 응답에서만 제공되고 서버에는 HMAC만 남는다
    return {"invite_id": str(invite.id), "code": code, "expires_at": expires_at.isoformat()}


@router.post("/invites/{invite_id}/revoke")
def revoke_invite(invite_id: uuid.UUID, p: Auth) -> dict[str, bool]:
    with transaction(p) as db:
        class_id = db.execute(select(Invite.class_id).where(Invite.id == invite_id)).scalar_one_or_none()
        if class_id is None:
            raise NotFound()
        p.require_teacher(class_id)
        lock_class(db, class_id)
        recheck_teacher(db, p, class_id)
        db.execute(update(Invite).where(Invite.id == invite_id, Invite.revoked_at.is_(None)).values(revoked_at=_now()))
    return {"ok": True}


@router.get("/classes/{class_id}/guardian-links")
def list_links(class_id: uuid.UUID, p: Auth, status: Literal["pending", "verified", "rejected", "revoked"] = "pending") -> list[dict]:
    p.require_teacher(class_id)
    with transaction(p) as db:
        rows = db.execute(
            select(GuardianLink.id, GuardianLink.child_id, Child.alias, User.display_name, GuardianLink.status,
                   GuardianLink.created_at)
            .join(Child, (Child.id == GuardianLink.child_id) & (Child.class_id == GuardianLink.class_id))
            .join(User, User.id == GuardianLink.guardian_id)
            .where(GuardianLink.class_id == class_id, GuardianLink.status == status)
            .order_by(GuardianLink.created_at)
        ).all()
    return [
        {"link_id": str(r.id), "child_id": str(r.child_id), "child_alias": r.alias, "guardian_name": r.display_name,
         "status": r.status, "created_at": r.created_at.isoformat()}
        for r in rows
    ]


_TRANSITIONS = {("pending", "verify"): "verified", ("pending", "reject"): "rejected", ("verified", "revoke"): "revoked"}


@router.post("/guardian-links/{link_id}/decision")
def decide_link(link_id: uuid.UUID, body: DecisionIn, p: Auth) -> dict[str, str]:
    with transaction(p) as db:
        class_id = db.execute(select(GuardianLink.class_id).where(GuardianLink.id == link_id)).scalar_one_or_none()
        if class_id is None:
            raise NotFound()
        p.require_teacher(class_id)
        lock_class(db, class_id)
        recheck_teacher(db, p, class_id)
        link = db.execute(select(GuardianLink).where(GuardianLink.id == link_id)).scalar_one()
        new_status = _TRANSITIONS.get((link.status, body.decision))
        if new_status is None:
            raise Conflict()
        link.status, link.decided_by, link.decided_at = new_status, p.user_id, _now()
        db.flush()
        if new_status in ("verified", "revoked"):
            if new_status == "revoked":
                # 해제된 보호자의 동의는 효력을 잃는다 (R2 관계 해제 후 동의)
                db.execute(
                    GuardianConsent.__table__.delete().where(GuardianConsent.guardian_link_id == link.id)
                )
            # 유효 동의 구성원이 바뀌었으므로 아동 동의 버전을 올린다 → 기존 노출 사진은 재검수 필요
            recompute_child_consent(
                db, class_id=class_id, child_id=link.child_id, actor_id=p.user_id,
                kind="link_verified" if new_status == "verified" else "link_ended", guardian_link_id=link.id,
            )
        _audit(db, p.user_id, f"link_{new_status}", class_id, link.id)
    return {"status": new_status}


app = create_app("identity", [router])
