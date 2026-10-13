"""consent-service 시험 (상세설계 §3·§4·§5). 공격 시나리오 이름: 타 아동, 교차 학급, 권한 없는 역할, 응답 필드 누출."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.models import (
    PURPOSE_CLASS_SHARE,
    AccessLog,
    ChildConsentState,
    ConsentText,
    GuardianLink,
    Notification,
    Photo,
    PhotoVersion,
    StoredObject,
    User,
    VersionChild,
)
from tests.conftest import PASSWORD, admin_engine, new_login_id
from tests.locks import class_locked, in_thread, wait_for_lock_waiter

C = "/api/consent"

# 계정 상태 강제용 고정 SQL (바인딩만 사용)
_ACCOUNT_CHANGES = {
    "disabled": text("UPDATE identity.users SET status = 'disabled', auth_version = auth_version + 1 WHERE id = :u"),
    "password_changed": text("UPDATE identity.users SET auth_version = auth_version + 1 WHERE id = :u"),
}


def _scalar(stmt):
    with Session(admin_engine) as db:
        return db.execute(stmt).scalar_one()


def _consent_logs() -> int:
    return _scalar(select(func.count()).select_from(AccessLog).where(AccessLog.action == "consent_change"))


def _child(t, class_id, alias):
    child = t.post(f"/api/identity/classes/{class_id}/children", json={"alias": alias}).json()["child_id"]
    code = t.post(f"/api/identity/classes/{class_id}/invites", json={"child_id": child, "max_uses": 2}).json()["code"]
    return child, code


def _guardian(api, t, class_id, code, verify=True, name="보호자"):
    """초대 → 가입 → (담임 확인). identity 엔드포인트를 그대로 사용한다."""
    login_id = new_login_id()
    g = api()
    r = g.post("/api/identity/register", json={"invite_code": code, "login_id": login_id, "password": PASSWORD,
                                               "display_name": name})
    assert r.status_code == 201, r.text
    g.login(login_id)
    if verify:
        link = next(link for link in t.get(f"/api/identity/classes/{class_id}/guardian-links").json()
                    if link["guardian_name"] == name)
        assert t.post(f"/api/identity/guardian-links/{link['link_id']}/decision",
                      json={"decision": "verify"}).status_code == 200
    return g


def _text_id(client):
    return client.get(f"{C}/texts/current").json()["text_id"]


def _put(g, child, granted, text_id=None):
    return g.put(f"{C}/children/{child}", json={"granted": granted, "text_id": text_id or _text_id(g)})


def _photo(class_id, child, teacher_login="teacher-a"):
    """photo-service와 독립적으로 현재 버전이 아동을 노출하는 활성 사진을 만든다 (스냅샷 = 현재 동의 버전)."""
    cid, chid = uuid.UUID(class_id), uuid.UUID(child)
    with Session(admin_engine) as db, db.begin():
        teacher = db.execute(select(User.id).where(User.login_id == teacher_login)).scalar_one()
        version = db.execute(select(ChildConsentState.version).where(
            ChildConsentState.child_id == chid, ChildConsentState.purpose == PURPOSE_CLASS_SHARE)).scalar_one()
        obj = StoredObject(class_id=cid, state="active")
        photo = Photo(class_id=cid, share_ends_at=datetime.now(UTC) + timedelta(days=30), created_by=teacher)
        db.add_all([obj, photo])
        db.flush()
        ver = PhotoVersion(photo_id=photo.id, class_id=cid, version_no=1, object_id=obj.id, width=10, height=10,
                           reviewer_id=teacher, full_review_confirmed=True, no_exposed_confirmed=False,
                           input_metadata_found=False)
        db.add(ver)
        db.flush()
        db.add(VersionChild(version_id=ver.id, class_id=cid, child_id=chid, consent_version=version))
        photo.current_version_id = ver.id
        return photo.id, version


def _photo_row(photo_id):
    with Session(admin_engine) as db:
        return db.execute(select(Photo.status, Photo.blocked_reason, Photo.revision).where(Photo.id == photo_id)).one()


def test_current_text(api, world):
    t = api().login(world["teacher_a"])
    r = t.get(f"{C}/texts/current").json()
    assert set(r) == {"text_id", "version", "body"} and r["version"] == 1


def test_guardian_of_other_child_same_class_gets_404(api, world):
    t = api().login(world["teacher_a"])
    a, code_a = _child(t, world["class_a"], "가")
    b, code_b = _child(t, world["class_a"], "나")
    ga = _guardian(api, t, world["class_a"], code_a, name="가보호자")
    _guardian(api, t, world["class_a"], code_b, name="나보호자")
    assert ga.get(f"{C}/children/{a}").status_code == 200
    assert ga.get(f"{C}/children/{b}").status_code == 404
    assert _put(ga, b, False).status_code == 404
    assert ga.get(f"{C}/classes/{world['class_a']}").status_code == 404  # 학급 현황은 담임 전용


def test_cross_class_teacher_gets_404(api, world):
    t = api().login(world["teacher_a"])
    a, _ = _child(t, world["class_a"], "가")
    other = api().login(world["teacher_b"])
    assert other.get(f"{C}/children/{a}").status_code == 404
    assert other.get(f"{C}/classes/{world['class_a']}").status_code == 404
    assert t.get(f"{C}/children/{a}").status_code == 200


def test_pending_and_revoked_guardian_get_404(api, world):
    t = api().login(world["teacher_a"])
    a, code = _child(t, world["class_a"], "가")
    pending = _guardian(api, t, world["class_a"], code, verify=False, name="대기")
    text_id = _text_id(pending)  # 동의문 자체는 로그인 사용자 누구나 조회 가능
    assert pending.get(f"{C}/children/{a}").status_code == 404
    assert _put(pending, a, True, text_id).status_code == 404

    revoked = _guardian(api, t, world["class_a"], code, name="해제")
    assert _put(revoked, a, True).status_code == 200
    link = t.get(f"/api/identity/classes/{world['class_a']}/guardian-links", params={"status": "verified"}).json()[0]
    t.post(f"/api/identity/guardian-links/{link['link_id']}/decision", json={"decision": "revoke"})
    assert revoked.get(f"{C}/children/{a}").status_code == 404
    assert _put(revoked, a, False, text_id).status_code == 404


def test_teacher_cannot_change_consent(api, world):
    t = api().login(world["teacher_a"])
    a, _ = _child(t, world["class_a"], "가")
    assert _put(t, a, True).status_code == 404


def test_inactive_or_unknown_text_rejected(api, world):
    t = api().login(world["teacher_a"])
    a, code = _child(t, world["class_a"], "가")
    g = _guardian(api, t, world["class_a"], code)
    with Session(admin_engine) as db, db.begin():
        old = ConsentText(purpose="class_share", version=0, body="옛 동의문", active=False)
        db.add(old)
        db.flush()
        old_id = str(old.id)
    assert _put(g, a, True, old_id).status_code == 409
    assert _put(g, a, True, str(uuid.uuid4())).status_code == 409
    assert g.put(f"{C}/children/{a}", json={"granted": "yes", "text_id": _text_id(g)}).status_code == 422
    assert g.put(f"{C}/children/{a}", json={"granted": True, "text_id": _text_id(g), "x": 1}).status_code == 422
    assert g.get(f"{C}/children/{a}").json()["my_grant"] is None


def test_two_guardians_withdrawal_wins(api, world):
    t = api().login(world["teacher_a"])
    a, code = _child(t, world["class_a"], "가")
    g1 = _guardian(api, t, world["class_a"], code, name="엄마")
    g2 = _guardian(api, t, world["class_a"], code, name="아빠")
    assert _put(g1, a, True).json()["effective"] is False  # 한 명 미응답
    assert _put(g2, a, True).json()["effective"] is True   # 전원 동의
    assert _put(g1, a, False).json()["effective"] is False  # 철회 우선
    status = {c["child_id"]: c for c in t.get(f"{C}/classes/{world['class_a']}").json()}
    assert status[a]["effective"] is False and set(status[a]) == {"child_id", "alias", "effective", "version", "answered"}


def test_withdrawal_blocks_photo_and_notifies_teachers(api, world):
    t = api().login(world["teacher_a"])
    a, code = _child(t, world["class_a"], "가")
    b, code_b = _child(t, world["class_a"], "나")
    g = _guardian(api, t, world["class_a"], code)
    gb = _guardian(api, t, world["class_a"], code_b, name="나보호자")
    _put(g, a, True)
    _put(gb, b, True)
    photo_a, snapshot = _photo(world["class_a"], a)
    photo_b, _ = _photo(world["class_a"], b)
    rev = _photo_row(photo_a).revision

    r = _put(g, a, False)
    assert r.status_code == 200 and r.json()["effective"] is False
    row = _photo_row(photo_a)
    assert (row.status, row.blocked_reason, row.revision) == ("blocked", "consent", rev + 1)
    assert _photo_row(photo_b).status == "active"  # 다른 아동 사진은 영향 없음
    with Session(admin_engine) as db:
        notes = db.execute(select(Notification.kind, Notification.photo_id, Notification.child_id)).all()
    assert [(n.kind, n.photo_id, str(n.child_id)) for n in notes] == [("consent_withdrawn", photo_a, a)]
    assert _consent_logs() == 3

    # 재동의는 차단된 사진을 되살리지 않고, 아동 동의 버전은 사진 스냅샷과 달라진다 (I2)
    regrant = _put(g, a, True).json()
    assert regrant["effective"] is True and regrant["version"] != snapshot
    assert _photo_row(photo_a).status == "blocked"


def test_link_verify_blocks_photo_and_regrant_does_not_revive(api, world):
    """보호자 관계 확인도 아동 동의 버전을 바꾸므로 노출 사진을 즉시 차단하고, 이후 동의해도 되살아나지 않는다."""
    t = api().login(world["teacher_a"])
    a, code = _child(t, world["class_a"], "가")
    g1 = _guardian(api, t, world["class_a"], code, name="엄마")
    _put(g1, a, True)
    photo, _ = _photo(world["class_a"], a)
    g2 = _guardian(api, t, world["class_a"], code, name="아빠")  # 새 보호자 확인 → 미응답이라 유효 동의 false
    assert _photo_row(photo).status == "blocked"
    assert _put(g2, a, True).json()["effective"] is True
    assert _photo_row(photo).status == "blocked"
    with Session(admin_engine) as db:
        assert db.execute(select(Notification.kind)).scalars().all() == ["consent_withdrawn"]


def test_repeated_same_value_is_noop(api, world):
    t = api().login(world["teacher_a"])
    a, code = _child(t, world["class_a"], "가")
    g = _guardian(api, t, world["class_a"], code)
    v1 = _put(g, a, True).json()["version"]
    photo, _ = _photo(world["class_a"], a)
    assert _put(g, a, True).json()["version"] == v1
    assert _photo_row(photo).status == "active"


def test_guardian_response_hides_other_guardian_and_history_order(api, world):
    t = api().login(world["teacher_a"])
    a, code = _child(t, world["class_a"], "가")
    g1 = _guardian(api, t, world["class_a"], code, name="엄마")
    g2 = _guardian(api, t, world["class_a"], code, name="아빠비밀이름")
    _put(g1, a, True)
    _put(g2, a, True)
    _put(g2, a, False)
    r = g1.get(f"{C}/children/{a}")
    body = r.json()
    assert body["my_grant"]["granted"] is True and body["effective"] is False
    hist = body["history"]
    # 최신순: withdraw(other) → grant(other) → grant(me) → link_verified ×2(담임)
    assert [(h["kind"], h["actor"]) for h in hist[:3]] == [("withdraw", "other"), ("grant", "other"), ("grant", "me")]
    assert [h["version"] for h in hist] == sorted((h["version"] for h in hist), reverse=True)
    assert all(set(h) == {"kind", "after_effective", "version", "created_at", "actor"} for h in hist)
    # 타 보호자 식별 정보(이름·사용자 ID·관계 ID) 누출 없음
    g2_id = _scalar(select(User.id).where(User.display_name == "아빠비밀이름"))
    g2_link = _scalar(select(GuardianLink.id).where(GuardianLink.guardian_id == g2_id))
    assert "아빠비밀이름" not in r.text and str(g2_id) not in r.text and str(g2_link) not in r.text
    # 담임은 관계 ID로 대조할 수 있다
    th = t.get(f"{C}/children/{a}").json()
    assert th["my_grant"] is None and th["history"][0]["guardian_link_id"] == str(g2_link)


@pytest.mark.parametrize("change", sorted(_ACCOUNT_CHANGES))
def test_account_change_while_waiting_for_class_lock_refuses_consent_change(api, world, change):
    """요청 인증 후 계정 비활성화·비밀번호 변경이 커밋되면 동의를 바꾸지 않는다 (R4-F3).
    다른 연결이 학급 잠금을 쥔 동안 요청이 lock_class에서 기다리게 하고, 그 사이 계정 변경을 커밋한다."""
    t = api().login(world["teacher_a"])
    a, code = _child(t, world["class_a"], "가")
    g = _guardian(api, t, world["class_a"], code)
    text_id = _text_id(g)
    me = uuid.UUID(g.get("/api/identity/me").json()["user_id"])
    logs = _consent_logs()
    with class_locked(world["class_a"]) as conn:
        result = in_thread(lambda: _put(g, a, True, text_id))
        wait_for_lock_waiter("svc_consent")
        conn.execute(_ACCOUNT_CHANGES[change], {"u": me})
    assert result().status_code == 404
    assert _consent_logs() == logs
    assert t.get(f"{C}/children/{a}").json()["history"][0]["kind"] != "grant"
