"""관리 CLI (외부API설계 §2·§3). migrate는 관리자(PG_ADMIN_URL), 운영 명령은 svc_cli 역할(PG_CLI_URL)로만 동작한다.

    python -m app.cli migrate
    python -m app.cli create-partner --name 키즈노트 --env live \\
        --callback https://partner.example/photoguard/result --return https://partner.example/photoguard/return
    python -m app.cli rotate-partner-key <partner_id>     # 새 키 발급 + 이전 키 24시간 중첩
    python -m app.cli revoke-partner-key <partner_id>     # 즉시 모두 폐기 (재발급은 rotate-partner-key)
    python -m app.cli rotate-webhook-secret <partner_id>
    python -m app.cli suspend-partner <partner_id>
    python -m app.cli purge-sessions                      # 보존기간(90일) 지난 세션 삭제. cron으로 매일 실행
    python -m app.cli drop-legacy-schemas --yes           # 일회성: v0 참조 앱 스키마·역할 제거 (partners가 비어 있을 때만)

발급 출력(api_key·webhook_secret)은 표준출력에 1회뿐이다(로그 아님). 운영자는 이 출력이 CI·작업 기록에 남지 않게 한다.
스크립트(smoke·demo)는 `create_partner(args, emit=False)`로 호출해 발급값을 출력하지 않고 반환값만 쓴다.
"""

import argparse
import ipaddress
import logging
import os
import re
import secrets
import sys
from datetime import timedelta
from functools import lru_cache
from pathlib import Path

from sqlalchemy import create_engine, delete, func, select, text
from sqlalchemy.orm import Session as DbSession

from app.core.config import get_settings, test_partners_allowed
from app.core.errors import InvalidImage
from app.core.security import partner_key_hash, seal_secret
from app.core.webhook import CallbackUrlError, check_url
from app.models import Base, Partner, Session

MIGRATIONS = Path(__file__).resolve().parent.parent / "migrations"
SECURITY_SQL = MIGRATIONS / "security.sql"
COLUMNS_SQL = MIGRATIONS / "2026-10-13_sessions_r7.sql"  # 기존 테이블 열 추가 (멱등)
DROP_LEGACY_SQL = MIGRATIONS / "2026-10-13_drop_reference_app.sql"
LEGACY_SCHEMAS = ("identity", "consent", "photo", "dist", "audit", "sec")
LEGACY_ROLES = ("svc_identity", "svc_consent", "svc_photo", "svc_distribution", "svc_verdict", "svc_notification")
KEY_OVERLAP = timedelta(hours=24)
_PARTNER_ID = re.compile(r"cp_[0-9a-f]{8}")

log = logging.getLogger("photoguard.cli")


def _engine(var: str):
    url = os.environ.get(var)
    if not url:
        sys.exit(f"{var} is required")
    return create_engine(url, hide_parameters=True)


def admin_engine():
    """마이그레이션 전용(테이블 소유자). 운영 명령에는 쓰지 않는다."""
    return _engine("PG_ADMIN_URL")


@lru_cache
def cli_engine():
    """운영 CLI 전용 역할 svc_cli: DDL 없음, partners 전체·sessions SELECT/DELETE만 (security.sql)."""
    return _engine("PG_CLI_URL")


def _session() -> DbSession:
    return DbSession(cli_engine())


def _partner_id(value: str) -> str:
    if _PARTNER_ID.fullmatch(value) is None:
        raise argparse.ArgumentTypeError("partner id must look like cp_<8hex>")
    return value


def _require_partner(db: DbSession, partner_id: str) -> Partner:
    partner = db.get(Partner, partner_id)
    if partner is None:
        sys.exit("partner not found")
    return partner


def _new_api_key(partner_id: str, env: str) -> str:
    return f"pk_{env}_{partner_id}_{secrets.token_urlsafe(32)}"


def _issue(**values: str) -> None:
    """발급값 1회 출력. 로그 체계(수집기·파일)에 남지 않도록 표준출력에만 쓴다 (시큐어코딩가이드 에러처리-중요정보 로그 노출)."""
    sys.stdout.write("".join(f"{k}={v}\n" for k, v in values.items()))
    sys.stdout.flush()


def migrate(_args) -> None:
    engine = admin_engine()
    with engine.begin() as conn:
        Base.metadata.create_all(conn)
        # 여러 문장으로 된 고정 SQL 파일(동적 SQL 없음)을 파라미터 없이 실행
        for sql in (COLUMNS_SQL, SECURITY_SQL):
            conn.connection.driver_connection.execute(sql.read_text(encoding="utf-8"))
    log.info("migrated")


def drop_legacy_schemas(args) -> None:
    """일회성 전환: v0 참조 앱의 스키마 6개·역할 6개를 제거한다 (migrate와 분리된 파괴 작업, R7 F10).

    대상 DB에 이미 제휴사가 등록돼 있으면 운영 중인 DB로 보고 중단한다. 지울 대상을 먼저 로그에 남긴다.
    지정 스키마 밖의 객체는 건드리지 않는다 (DROP OWNED 없음, R8 F10): 스키마 CASCADE → public·DB 권한 회수 → DROP ROLE,
    역할이 다른 객체를 아직 소유하면 NOTICE만 남기고 건너뛴다.
    """
    if not args.yes:
        sys.exit("destructive: re-run with --yes after taking a backup")
    engine = admin_engine()
    with engine.begin() as conn:
        if conn.execute(text("SELECT to_regclass('public.partners') IS NOT NULL")).scalar_one() and \
                conn.execute(text("SELECT count(*) FROM partners")).scalar_one():
            sys.exit("refusing: partners table is not empty (this database is in use)")
        schemas = conn.execute(text("SELECT nspname FROM pg_namespace WHERE nspname = ANY(:names)"),
                               {"names": list(LEGACY_SCHEMAS)}).scalars().all()
        roles = conn.execute(text("SELECT rolname FROM pg_roles WHERE rolname = ANY(:names)"),
                             {"names": list(LEGACY_ROLES)}).scalars().all()
        log.info("dropping schemas=%s roles=%s", sorted(schemas), sorted(roles))
        conn.connection.driver_connection.execute(DROP_LEGACY_SQL.read_text(encoding="utf-8"))  # 고정 SQL, 파라미터 없음
    log.info("legacy schemas dropped")


def _guard_test_env(env: str) -> None:
    """보안점검 2026-10-21 #4: `test` 제휴사는 사설 IP·http 콜백을 허용하므로 운영 DB에 생기면 내부망 SSRF 경로가 된다.
    로컬 compose·스모크·시험만 PG_ALLOW_TEST_PARTNERS=1 을 두고, 운영 .env(Vault)에는 없다."""
    if env == "test" and not test_partners_allowed():
        sys.exit("test partners are disabled here (set PG_ALLOW_TEST_PARTNERS=1 only in local/dev)")


def create_partner(args, emit: bool = True) -> tuple[str, str, str]:
    """제휴사 등록. (partner_id, api_key, webhook_secret)을 돌려주고, emit이면 1회 출력한다 (스크립트는 emit=False)."""
    if not 1 <= len(args.name) <= 64 or not args.name.isprintable():
        sys.exit("name must be 1-64 printable characters")
    _guard_test_env(args.env)
    try:
        check_url(args.return_url, args.env, resolve_host=False)
        check_url(args.callback, args.env, resolve_host=True)  # live: https·443·공인 주소만 (DNS까지 확인)
    except (CallbackUrlError, OSError) as exc:  # OSError: 해석 실패
        sys.exit(f"invalid url: {type(exc).__name__}")
    cidrs = _cidrs(getattr(args, "allow_ip", None) or [])
    partner_id = "cp_" + secrets.token_hex(4)
    api_key = _new_api_key(partner_id, args.env)
    webhook_secret = "whsec_" + secrets.token_urlsafe(32)
    with _session() as db, db.begin():
        db.add(Partner(
            id=partner_id, name=args.name, env=args.env, api_key_hash=partner_key_hash(api_key),
            webhook_secret_enc=seal_secret(webhook_secret), callback_url=args.callback, return_url=args.return_url,
            allowed_cidrs=cidrs,
        ))
    if emit:
        _issue(partner_id=partner_id, api_key=api_key, webhook_secret=webhook_secret)
    return partner_id, api_key, webhook_secret


def _cidrs(values: list[str]) -> str | None:
    """CLI 입력을 정규화한 쉼표 구분 CIDR로. 빈 목록이면 None(제한 없음). 잘못된 값은 중단."""
    try:
        nets = [ipaddress.ip_network(v, strict=False) for v in values]
    except ValueError as exc:
        sys.exit(f"invalid cidr: {exc}")
    joined = ",".join(str(n) for n in nets) or None
    if joined and len(joined) > 512:
        sys.exit("too many cidrs")
    return joined


def set_partner_urls(args) -> None:
    """콜백·복귀 주소 교체 (제휴사 도메인 변경). 등록 때와 같은 검사(live: https·443·공인 주소)."""
    _guard_test_env(args.env)
    try:
        check_url(args.return_url, args.env, resolve_host=False)
        check_url(args.callback, args.env, resolve_host=True)
    except (CallbackUrlError, OSError) as exc:
        sys.exit(f"invalid url: {type(exc).__name__}")
    with _session() as db, db.begin():
        partner = _require_partner(db, args.partner_id)
        if partner.env != args.env:
            sys.exit("env mismatch")
        partner.callback_url, partner.return_url = args.callback, args.return_url
    log.info("urls updated")


def set_partner_ips(args) -> None:
    """제휴사 서버 IP 허용목록 교체. 인자가 없으면 제한 해제."""
    with _session() as db, db.begin():
        _require_partner(db, args.partner_id).allowed_cidrs = _cidrs(args.cidrs)
    log.info("allowed cidrs updated")


def trace(args) -> None:
    """유출 의심 사진 파일에서 비가시 토큰을 읽어 세션을 찾는다 (운영자용, 전 제휴사 범위 또는 --partner)."""
    from app.core import jobs
    from photoguard.image import MAX_BYTES

    path = Path(args.file)
    if not path.is_file() or path.stat().st_size > MAX_BYTES:
        sys.exit("file missing or larger than 10MiB")
    data = path.read_bytes()
    mime = "image/png" if data.startswith(b"\x89PNG") else "image/jpeg"
    with _session() as db:
        q = select(Session.image_width, Session.image_height).where(Session.image_width.is_not(None))
        if args.partner_id:
            q = q.where(Session.partner_id == args.partner_id)
        q = q.group_by(Session.image_width, Session.image_height).order_by(func.max(Session.completed_at).desc()).limit(16)
        sizes = [(int(w), int(h)) for w, h in db.execute(q).all()]
    try:
        marks = jobs.extract_isolated(data, mime, sizes)
    except InvalidImage:
        sys.exit("not a readable JPEG/PNG")
    with _session() as db:
        q = select(Session).where(Session.mark_token.in_([m[2] for m in marks]))
        if args.partner_id:
            q = q.where(Session.partner_id == args.partner_id)
        found = db.execute(q.order_by(Session.completed_at.desc())).scalars().first()
        if found is not None:
            width, height, _token, agreement = next(m for m in marks if m[2] == found.mark_token)
            sys.stdout.write(f"session={found.id} partner={found.partner_id} state={found.state} mode={found.mode} "
                  f"completed_at={found.completed_at} read_at={width}x{height} confidence={agreement:.3f}\n")
            return
    sys.exit("no matching session")


def rotate_partner_key(args) -> str:
    """새 키 발급. 이전 키는 24시간 동안 함께 유효하다 (정상 교체 중첩)."""
    with _session() as db, db.begin():
        partner = _require_partner(db, args.partner_id)
        api_key = _new_api_key(partner.id, partner.env)
        partner.prev_api_key_hash = partner.api_key_hash
        partner.prev_key_expires_at = func.now() + KEY_OVERLAP
        partner.api_key_hash = partner_key_hash(api_key)
    _issue(api_key=api_key)
    return api_key


def revoke_partner_key(args) -> None:
    """유출 대응: 현재 키·이전 키 모두 즉시 무효. 세션 생성이 막히고 웹훅 비밀은 유지된다."""
    with _session() as db, db.begin():
        partner = _require_partner(db, args.partner_id)
        partner.api_key_hash = partner.prev_api_key_hash = partner.prev_key_expires_at = None
    log.info("revoked")


def rotate_webhook_secret(args) -> str:
    with _session() as db, db.begin():
        partner = _require_partner(db, args.partner_id)
        webhook_secret = "whsec_" + secrets.token_urlsafe(32)
        partner.webhook_secret_enc = seal_secret(webhook_secret)
    _issue(webhook_secret=webhook_secret)
    return webhook_secret


def suspend_partner(args) -> None:
    """정지: 세션 생성·완료·콜백 전송 모두 거부된다."""
    with _session() as db, db.begin():
        _require_partner(db, args.partner_id).status = "suspended"
    log.info("suspended")


def purge_sessions(_args) -> int:
    """보존기간이 지난 세션 행 삭제 (만료 시각 기준이므로 멈춘 processing 행도 함께 정리된다)."""
    retention = timedelta(days=get_settings().session_retention_days)
    with _session() as db, db.begin():
        count = db.execute(delete(Session).where(Session.expires_at < func.now() - retention)).rowcount
    log.info("purged sessions=%d", count)
    return count


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="app.cli")
    sub = parser.add_subparsers(required=True)
    sub.add_parser("migrate").set_defaults(fn=migrate)
    p = sub.add_parser("create-partner")
    p.add_argument("--name", required=True)
    p.add_argument("--env", required=True, choices=("test", "live"))
    p.add_argument("--callback", required=True)
    p.add_argument("--return", dest="return_url", required=True)
    p.add_argument("--allow-ip", action="append", metavar="CIDR", help="제휴사 서버 IP/CIDR (반복 가능). 생략하면 제한 없음")
    p.set_defaults(fn=create_partner)
    for name, fn in (("rotate-partner-key", rotate_partner_key), ("revoke-partner-key", revoke_partner_key),
                     ("rotate-webhook-secret", rotate_webhook_secret), ("suspend-partner", suspend_partner)):
        p = sub.add_parser(name)
        p.add_argument("partner_id", type=_partner_id)
        p.set_defaults(fn=fn)
    p = sub.add_parser("set-partner-urls", help="콜백·복귀 주소 교체 (제휴사 도메인 변경)")
    p.set_defaults(fn=set_partner_urls)
    p.add_argument("partner_id", type=_partner_id)
    p.add_argument("--env", required=True, choices=("test", "live"))
    p.add_argument("--callback", required=True)
    p.add_argument("--return", dest="return_url", required=True)
    p = sub.add_parser("set-partner-ips", help="제휴사 서버 IP 허용목록 교체 (인자 없음 = 제한 해제)")
    p.set_defaults(fn=set_partner_ips)
    p.add_argument("partner_id", type=_partner_id)
    p.add_argument("cidrs", nargs="*", metavar="CIDR")
    sub.add_parser("purge-sessions").set_defaults(fn=purge_sessions)
    p = sub.add_parser("trace", help="유출 의심 사진에서 비가시 토큰을 읽어 세션을 찾는다")
    p.set_defaults(fn=trace)
    p.add_argument("file")
    p.add_argument("--partner", dest="partner_id", type=_partner_id, default=None)
    p = sub.add_parser("drop-legacy-schemas")
    p.add_argument("--yes", action="store_true", help="백업을 확인했고 구 스키마·역할을 지운다")
    p.set_defaults(fn=drop_legacy_schemas)
    args = parser.parse_args(argv)
    logging.basicConfig(format="%(message)s", level=logging.INFO)
    args.fn(args)


if __name__ == "__main__":
    main()
