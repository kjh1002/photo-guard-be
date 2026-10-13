"""실제 compose 스택(nginx → 서비스 6개)으로 시연 시나리오를 확인한다 (기획서 2.7 시연 순서).

    PG_CLI_URL=... python scripts/smoke.py http://localhost:8080

교사·학급·동의문은 운영 CLI 함수로 만들고, 나머지는 모두 HTTP로 진행한다.
"""

import io
import json
import logging
import secrets
import sys
import uuid

import httpx
from PIL import Image
from sqlalchemy.orm import Session

from app.cli import cli_engine
from app.core.security import hash_password
from app.models import ClassTeacher, ConsentText, SchoolClass, User
from photoguard.marking import format_token

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8080"
log = logging.getLogger("smoke")


def check(cond, msg: str) -> None:
    """실패 시 비정상 종료 코드로 끝낸다 (assert는 -O 실행에서 제거되므로 검증에 쓰지 않는다)."""
    if not cond:
        log.error("SMOKE FAILED: %s", msg)
        sys.exit(1)


class Browser:
    """localhost는 브라우저에서 보안 컨텍스트라 __Host-/Secure 쿠키가 동작한다. httpx는 http에서 Secure 쿠키를
    보내지 않으므로 쿠키를 직접 들고 다닌다."""

    def __init__(self, client: httpx.Client):
        self.c = client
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
                check("Secure" in raw and "HttpOnly" in raw and "SameSite=strict" in raw, "session cookie flags")
                self.cookie = raw.split(";", 1)[0]
        return r

    def login(self, login_id, password):
        r = self.call("POST", "/api/identity/login", json={"login_id": login_id, "password": password})
        check(r.status_code == 200, f"login {r.status_code}")
        self.csrf = self.call("GET", "/api/identity/me").json()["csrf_token"]
        return self


def jpeg() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (800, 600), (120, 160, 200)).save(buf, "JPEG")
    return buf.getvalue()


def ok(r, code=200):
    check(r.status_code == code, f"{r.request.method} {r.url.path} → {r.status_code}, expected {code}")
    for h in ("x-content-type-options", "cache-control", "x-frame-options"):
        check(h in r.headers, f"missing header {h}")
    return r


def client(**kw) -> httpx.Client:
    return httpx.Client(base_url=BASE, timeout=30, **kw)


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

    with client(headers={"Origin": BASE}) as tc, client(headers={"Origin": BASE}) as gc, \
            client(headers={"Origin": BASE}) as g2c:
        scenario(Browser(tc).login(f"t-{suffix}", pw), Browser(gc), Browser(g2c), class_id, suffix, pw)
    with client() as anon, client(headers={"Origin": "https://evil.example"}) as evil:
        # 쿠키를 한 번도 받지 않은 새 클라이언트: 세션이 없으면 반드시 401 (R4 smoke 무쿠키 시험)
        check(anon.get("/api/identity/me").status_code == 401, "no-cookie /me must be 401")
        check(anon.get(f"/api/photo/classes/{uuid.uuid4()}/photos").status_code == 401, "no-cookie list must be 401")
        check(evil.post("/api/identity/login", json={}).status_code == 403, "foreign Origin must be 403")
    log.info("8. 외부 출처·비인증 요청 차단 OK")
    log.info("SMOKE PASSED")


def scenario(t: Browser, g: Browser, g2: Browser, class_id: str, suffix: str, pw: str) -> None:
    child = ok(t.call("POST", f"/api/identity/classes/{class_id}/children", json={"alias": "하늘"}), 201).json()["child_id"]
    code = ok(t.call("POST", f"/api/identity/classes/{class_id}/invites", json={"child_id": child}), 201).json()["code"]

    ok(g.call("POST", "/api/identity/register", json={"invite_code": code, "login_id": f"g-{suffix}", "password": pw,
                                                     "display_name": "하늘 엄마"}), 201)
    link = ok(t.call("GET", f"/api/identity/classes/{class_id}/guardian-links")).json()[0]["link_id"]
    ok(t.call("POST", f"/api/identity/guardian-links/{link}/decision", json={"decision": "verify"}))
    g.login(f"g-{suffix}", pw)
    text_id = ok(g.call("GET", "/api/consent/texts/current")).json()["text_id"]
    ok(g.call("PUT", f"/api/consent/children/{child}", json={"granted": True, "text_id": text_id}))
    log.info("1. 보호자 초대·확인·동의 OK")

    form = {"exposed_child_ids": json.dumps([child]), "full_review_confirmed": "true", "no_exposed_confirmed": "false"}
    up = ok(t.call("POST", f"/api/photo/classes/{class_id}/photos", data=form,
                   files={"file": ("x.jpg", jpeg(), "image/jpeg")}), 201).json()
    photo = up["photo_id"]
    log.info("2. 교사 검수·게시 OK")

    img = ok(g.call("GET", f"/api/distribution/photos/{photo}/image", params={"size": "full"}))
    check(img.headers["content-type"] == "image/jpeg" and "no-store" in img.headers["cache-control"], "image headers")
    log.info("3. 보호자 수령자별 사본 열람 OK (배포번호 삽입, no-store)")

    ok(g.call("PUT", f"/api/consent/children/{child}", json={"granted": False, "text_id": text_id}))
    check(g.call("GET", f"/api/distribution/photos/{photo}/image").status_code == 404, "withdrawn image must be 404")
    album = ok(g.call("GET", f"/api/distribution/classes/{class_id}/album")).json()
    check(album[0]["status"] == "blocked", "album must show blocked")
    notes = ok(t.call("GET", "/api/notification/notifications")).json()
    check(notes and notes[0]["kind"] == "consent_withdrawn", "teacher notification")
    log.info("4. 동의 철회 → 기존 경로 차단·앨범 '내려간 사진'·교사 알림 OK")

    rev = next(p for p in ok(t.call("GET", f"/api/photo/classes/{class_id}/photos")).json() if p["photo_id"] == photo)["revision"]
    form = {"exposed_child_ids": "[]", "full_review_confirmed": "true", "no_exposed_confirmed": "true",
            "expected_revision": str(rev)}
    ok(t.call("POST", f"/api/photo/photos/{photo}/versions", data=form, files={"file": ("x.jpg", jpeg(), "image/jpeg")}), 201)
    ok(g.call("GET", f"/api/distribution/photos/{photo}/image"))
    log.info("5. 교사 재검수·새 버전 게시 → 재배포 OK")

    lookup = t.call("POST", "/api/verdict/lookup", json={"class_id": class_id, "photo_id": photo,
                                                         "token": format_token(bytes(8)), "reason": "시연 확인"})
    check(ok(lookup).json()["result"] == "unknown", "unknown token lookup")
    log.info("6. 출처 조회(불일치 → 추측 없이 '확인할 수 없어요') OK")

    # 개별(individual) 사진: 동의가 철회된 아동이라도 그 가족에게만 가므로 게시된다. 다른 가족은 404
    child2 = ok(t.call("POST", f"/api/identity/classes/{class_id}/children", json={"alias": "바다"}), 201).json()["child_id"]
    code2 = ok(t.call("POST", f"/api/identity/classes/{class_id}/invites", json={"child_id": child2}), 201).json()["code"]
    ok(g2.call("POST", "/api/identity/register", json={"invite_code": code2, "login_id": f"g2-{suffix}", "password": pw,
                                                      "display_name": "바다 아빠"}), 201)
    link2 = next(x for x in ok(t.call("GET", f"/api/identity/classes/{class_id}/guardian-links")).json()
                 if x["child_id"] == child2)["link_id"]
    ok(t.call("POST", f"/api/identity/guardian-links/{link2}/decision", json={"decision": "verify"}))
    g2.login(f"g2-{suffix}", pw)
    form = {"exposed_child_ids": json.dumps([child]), "full_review_confirmed": "true", "no_exposed_confirmed": "false",
            "scope": "individual"}
    solo = ok(t.call("POST", f"/api/photo/classes/{class_id}/photos", data=form,
                     files={"file": ("x.jpg", jpeg(), "image/jpeg")}), 201).json()["photo_id"]
    ok(g.call("GET", f"/api/distribution/photos/{solo}/image"))
    check(g2.call("GET", f"/api/distribution/photos/{solo}/image").status_code == 404, "other family must get 404")
    check(all(a["photo_id"] != solo for a in ok(g2.call("GET", f"/api/distribution/classes/{class_id}/album")).json()),
          "other family must not see individual photo in album")
    log.info("7. 개별 사진: 대상 가족만 열람, 다른 가족 404 OK")


if __name__ == "__main__":
    logging.basicConfig(format="%(message)s", level=logging.INFO)
    main()
