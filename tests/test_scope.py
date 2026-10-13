"""사진 범위(scope) 시험: 단체(group) vs 개별(individual) (상세설계 §3·§4·§5).

개별 사진은 노출 아동 1명, 학급 공개 동의 불요, 그 아동의 확인된 보호자·담임에게만 배포된다.
공격 시나리오: 같은 반 타 아동 보호자의 열람·신고, 재게시로 대상 아동 바꾸기, 잠금 대기 중 관계 해제.
"""

import time

from sqlalchemy import text

from tests.conftest import admin_engine
from tests.locks import class_locked, in_thread, wait_for_lock_waiter
from tests.test_photo import add_child, count, guardian_of, republish, upload

_REVOKE_LINKS = text("UPDATE identity.guardian_links SET status = 'revoked', decided_at = now() WHERE child_id = :c")


def _img(client, photo_id):
    return client.get(f"/api/distribution/photos/{photo_id}/image")


def _album(client, class_id) -> dict:
    return {a["photo_id"]: a for a in client.get(f"/api/distribution/classes/{class_id}/album").json()}


def _individual(t, class_id, child, **kw):
    r = upload(t, class_id, [child], scope="individual", **kw)
    assert r.status_code == 201, r.text
    return r.json()["photo_id"]


def test_individual_requires_exactly_one_exposed_child(api, world):
    t = api().login(world["teacher_a"])
    a, b = add_child(t, world["class_a"], "가"), add_child(t, world["class_a"], "나")
    assert upload(t, world["class_a"], [a, b], scope="individual").status_code == 422
    assert upload(t, world["class_a"], [], scope="individual").status_code == 422
    assert upload(t, world["class_a"], [a], scope="individual", no_exposed_confirmed="true").status_code == 422
    assert upload(t, world["class_a"], [a], scope="family").status_code == 422
    assert count("SELECT count(*) FROM photo.photos") == 0


def test_individual_publishes_without_consent_and_targets_only_own_guardian(api, world):
    t, class_id = api().login(world["teacher_a"]), world["class_a"]
    a = add_child(t, class_id, "가", consent=False)
    b = add_child(t, class_id, "나")
    ga, gb = guardian_of(api, t, class_id, a), guardian_of(api, t, class_id, b)
    with admin_engine.begin() as conn:  # 관계 확인으로 켜진 동의를 다시 끈다: 개별 사진은 동의 없이 게시된다
        conn.execute(text("UPDATE consent.child_consent_state SET effective = false WHERE child_id = :c"), {"c": a})
    assert upload(t, class_id, [a]).status_code == 409  # 단체 사진은 여전히 동의 필요
    photo = _individual(t, class_id, a)
    group = upload(t, class_id, [b]).json()["photo_id"]

    # 대상 보호자: 앨범·이미지·자기 아동 목록
    assert _album(ga, class_id)[photo] == {**_album(ga, class_id)[photo], "scope": "individual", "status": "active"}
    assert _img(ga, photo).status_code == 200
    assert ga.get(f"/api/photo/children/{a}/photos").json()[0]["scope"] == "individual"
    # 같은 반 타 아동의 확인된 보호자: 앨범에 없음, 이미지·신고 404 (단체 사진은 보인다)
    assert set(_album(gb, class_id)) == {group}
    assert _img(gb, photo).status_code == 404
    assert gb.post(f"/api/photo/photos/{photo}/reports", json={"kind": "looks_wrong"}).status_code == 404
    assert count("SELECT count(*) FROM dist.tokens WHERE approved_at IS NOT NULL") == 1
    # 담임: 목록에 scope, 이미지 200
    listed = {r["photo_id"]: r["scope"] for r in t.get(f"/api/photo/classes/{class_id}/photos").json()}
    assert listed == {photo: "individual", group: "group"}
    assert _img(t, photo).status_code == 200
    assert _album(t, class_id)[photo]["scope"] == "individual"
    # 대상 보호자는 신고할 수 있다
    assert ga.post(f"/api/photo/photos/{photo}/reports", json={"kind": "not_my_child", "child_id": a}).status_code == 201


def test_consent_withdrawal_leaves_individual_photo_active(api, world):
    t, class_id = api().login(world["teacher_a"]), world["class_a"]
    a = add_child(t, class_id, "가")
    ga = guardian_of(api, t, class_id, a)
    group, individual = upload(t, class_id, [a]).json()["photo_id"], _individual(t, class_id, a)
    text_id = ga.get("/api/consent/texts/current").json()["text_id"]
    assert ga.put(f"/api/consent/children/{a}", json={"granted": False, "text_id": text_id}).status_code == 200
    status = {r["photo_id"]: r["status"] for r in t.get(f"/api/photo/classes/{class_id}/photos").json()}
    assert status == {group: "blocked", individual: "active"}
    assert _img(ga, group).status_code == 404
    assert _img(ga, individual).status_code == 200
    assert _album(ga, class_id)[individual]["status"] == "active"
    assert count("SELECT count(*) FROM audit.notifications WHERE kind = 'consent_withdrawn'") == 1


def test_individual_republish_keeps_same_child_and_scope(api, world):
    t, class_id = api().login(world["teacher_a"]), world["class_a"]
    a, b = add_child(t, class_id, "가"), add_child(t, class_id, "나")
    photo = _individual(t, class_id, a)
    assert republish(t, photo, 1, [b]).status_code == 422
    assert republish(t, photo, 1, [a, b]).status_code == 422
    assert republish(t, photo, 1, []).status_code == 422
    assert republish(t, photo, 1, [a], scope="individual").status_code == 422  # 재게시 요청의 scope 필드는 거부
    assert count("SELECT count(*) FROM photo.photo_versions") == 1
    r = republish(t, photo, 1, [a])
    assert r.status_code == 201 and r.json()["version_no"] == 2
    assert count("SELECT scope FROM photo.photos") == "individual"


def test_link_revoked_while_waiting_for_class_lock_refuses_individual_image(api, world):
    """개별 사진 배포 ④가 학급 잠금을 기다리는 동안 대상 보호자 관계 해제가 커밋되면 승인하지 않는다 (I1)."""
    t, class_id = api().login(world["teacher_a"]), world["class_a"]
    a = add_child(t, class_id, "가")
    ga = guardian_of(api, t, class_id, a)
    photo = _individual(t, class_id, a)
    with class_locked(class_id) as conn:
        result = in_thread(lambda: _img(ga, photo))
        wait_for_lock_waiter("svc_distribution")
        conn.execute(_REVOKE_LINKS, {"c": a})
        time.sleep(0.2)
    r = result()
    assert r.status_code == 404 and b"\xff\xd8" not in r.content
    assert count("SELECT count(*) FROM dist.tokens") == 1
    assert count("SELECT count(*) FROM dist.tokens WHERE approved_at IS NOT NULL") == 0
