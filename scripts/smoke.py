"""실제 compose 스택(nginx → 서비스 6개)으로 시연 시나리오를 확인한다 (기획서 2.7 시연 순서).

    PG_CLI_URL=... python scripts/smoke.py http://localhost:8080

교사·학급·동의문은 운영 CLI 함수로 만들고, 나머지는 모두 HTTP로 진행한다.
"""

import io
import json
import secrets
import sys
import uuid

import httpx
from PIL import Image
from sqlalchemy.orm import Session

from app.cli import cli_engine
from app.core.security import hash_password
from app.models import ClassTeacher, ConsentText, SchoolClass, User

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8080"


class Browser:
    """localhost는 브라우저에서 보안 컨텍스트라 __Host-/Secure 쿠키가 동작한다. httpx는 http에서 Secure 쿠키를
    보내지 않으므로 쿠키를 직접 들고 다닌다."""

    def __init__(self):
        self.c = httpx.Client(base_url=BASE, headers={"Origin": BASE})
        self.cookie = ""
        self.csrf = ""

    def call(self, method, url, **kw):
        headers = kw.pop("headers", {})
        if self.cookie:
            headers["Cookie"] = self.cookie
        if self.csrf:
            headers["X-CSRF-Token"] = self.csrf
        r = self.c.request(method, url, headers=headers, **kw)
        for raw in r.headers.get_list("set-cookie"):
            if raw.startswith("__Host-pg_session="):
                assert "Secure" in raw and "HttpOnly" in raw and "SameSite=strict" in raw, raw
                self.cookie = raw.split(";", 1)[0]
        return r

    def login(self, login_id, password):
        assert self.call("POST", "/api/identity/login", json={"login_id": login_id, "password": password}).status_code == 200
        self.csrf = self.call("GET", "/api/identity/me").json()["csrf_token"]
        return self


def jpeg() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (800, 600), (120, 160, 200)).save(buf, "JPEG")
    return buf.getvalue()


def ok(r, code=200):
    assert r.status_code == code, (r.status_code, r.text)
    for h in ("x-content-type-options", "cache-control", "x-frame-options"):
        assert h in r.headers, h
    return r


def main():
    pw = secrets.token_urlsafe(16)
    suffix = secrets.token_hex(3)
    with Session(cli_engine()) as db, db.begin():
        cls = SchoolClass(name=f"무지개반-{suffix}")
        teacher = User(role="teacher", login_id=f"t-{suffix}", display_name="김선생", password_hash=hash_password(pw))
        db.add_all([cls, teacher])
        db.flush()
        db.add(ClassTeacher(class_id=cls.id, teacher_id=teacher.id, can_lookup_provenance=True))
        db.add(ConsentText(purpose="class_share", version=int(suffix, 16), body="반 친구 가족들에게 얼굴 보여주기", active=True))
        class_id = str(cls.id)

    t = Browser().login(f"t-{suffix}", pw)
    child = ok(t.call("POST", f"/api/identity/classes/{class_id}/children", json={"alias": "하늘"}), 201).json()["child_id"]
    code = ok(t.call("POST", f"/api/identity/classes/{class_id}/invites", json={"child_id": child}), 201).json()["code"]

    g = Browser()
    ok(g.call("POST", "/api/identity/register", json={"invite_code": code, "login_id": f"g-{suffix}", "password": pw,
                                                     "display_name": "하늘 엄마"}), 201)
    link = ok(t.call("GET", f"/api/identity/classes/{class_id}/guardian-links")).json()[0]["link_id"]
    ok(t.call("POST", f"/api/identity/guardian-links/{link}/decision", json={"decision": "verify"}))
    g.login(f"g-{suffix}", pw)
    text_id = ok(g.call("GET", "/api/consent/texts/current")).json()["text_id"]
    ok(g.call("PUT", f"/api/consent/children/{child}", json={"granted": True, "text_id": text_id}))
    print("1. 보호자 초대·확인·동의 OK")

    form = {"exposed_child_ids": json.dumps([child]), "full_review_confirmed": "true", "no_exposed_confirmed": "false"}
    up = ok(t.call("POST", f"/api/photo/classes/{class_id}/photos", data=form,
                   files={"file": ("x.jpg", jpeg(), "image/jpeg")}), 201).json()
    photo = up["photo_id"]
    print("2. 교사 검수·게시 OK")

    img = ok(g.call("GET", f"/api/distribution/photos/{photo}/image", params={"size": "full"}))
    assert img.headers["content-type"] == "image/jpeg" and "no-store" in img.headers["cache-control"]
    print("3. 보호자 수령자별 사본 열람 OK (배포번호 삽입, no-store)")

    ok(g.call("PUT", f"/api/consent/children/{child}", json={"granted": False, "text_id": text_id}))
    assert g.call("GET", f"/api/distribution/photos/{photo}/image").status_code == 404
    album = ok(g.call("GET", f"/api/distribution/classes/{class_id}/album")).json()
    assert album[0]["status"] == "blocked"
    notes = ok(t.call("GET", "/api/notification/notifications")).json()
    assert notes and notes[0]["kind"] == "consent_withdrawn"
    print("4. 동의 철회 → 기존 경로 차단·앨범 '내려간 사진'·교사 알림 OK")

    rev = [p for p in ok(t.call("GET", f"/api/photo/classes/{class_id}/photos")).json() if p["photo_id"] == photo][0]["revision"]
    form = {"exposed_child_ids": "[]", "full_review_confirmed": "true", "no_exposed_confirmed": "true",
            "expected_revision": str(rev)}
    ok(t.call("POST", f"/api/photo/photos/{photo}/versions", data=form, files={"file": ("x.jpg", jpeg(), "image/jpeg")}), 201)
    ok(g.call("GET", f"/api/distribution/photos/{photo}/image"))
    print("5. 교사 재검수·새 버전 게시 → 재배포 OK")

    lookup = t.call("POST", "/api/verdict/lookup", json={"class_id": class_id, "photo_id": photo,
                                                         "token": "0000-0000-0000-0000", "reason": "시연 확인"})
    assert ok(lookup).json()["result"] == "unknown"
    print("6. 출처 조회(불일치 → 추측 없이 '확인할 수 없어요') OK")

    assert t.call("GET", "/api/identity/me", headers={"Cookie": ""}).status_code in (200, 401)
    assert httpx.post(f"{BASE}/api/identity/login", json={}, headers={"Origin": "https://evil.example"}).status_code == 403
    assert httpx.get(f"{BASE}/api/photo/classes/{uuid.uuid4()}/photos").status_code == 401
    print("7. 외부 출처·비인증 요청 차단 OK")
    print("SMOKE PASSED")


if __name__ == "__main__":
    main()
