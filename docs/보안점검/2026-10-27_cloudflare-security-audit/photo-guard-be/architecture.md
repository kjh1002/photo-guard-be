# Architecture — photo-guard-be (run-1, source ref 3026e1127c0d, clean)

## 1. Product, principals, protected resources
B2B "photo masking gateway" modelled on PG hosted checkout (KISA 2026 secure-dev contest). A partner server (school notice-board app) creates a session; the teacher's browser opens the FE at `ALLOWED_ORIGINS[0]/#/s/st_…`, masks faces, chooses which children may be exposed; the BE normalizes the photo in a subprocess, embeds an invisible 64-bit mark, and POSTs a signed multipart webhook (photo + exposure list) to the partner's registered `callback_url`. Photos are never persisted.
- **Anonymous internet**: `GET /api/v1/health`; docs only when `APP_DEBUG` (app/core/app_factory.py:173-185).
- **Session-token holder (teacher browser)**: `X-Session-Token: st_<43>` → `GET /api/v1/session` (child names+consent; created→opened), `POST /session/complete`, `POST /session/cancel`. Scope: one session. Origin check on POST only (app/core/security.py:85-103).
- **Partner (tenant)**: `Authorization: Bearer pk_(test|live)_cp_xxxxxxxx_<43>` → `POST /sessions`, `GET /sessions/{id}`, `POST /trace`. Scope: own `partner_id` (app/core/auth.py:52-69). Optional IP allowlist (open when NULL).
- **Operator**: CLI with DB URLs (`PG_CLI_URL` svc_cli, `PG_ADMIN_URL` superuser) (app/cli.py).
- **CI/deploy**: `workflow_dispatch` on main → self-hosted runner on db2 → SSH + sudo release to all nodes (.github/workflows/ci.yml:39-57, infra/oci/scripts/deploy.sh).
- **Protected**: children's names & consent (Redis snapshot `sess:<id>`), photos in transit, session tokens, partner API keys (peppered HMAC), webhook secrets (AES-GCM), idempotent responses (AES-GCM, contain token), exposure-rule integrity (non-consenting child must not be delivered in group mode), mark→session trace ledger.

## 2. Comparable baseline
Payment-gateway hosted checkout (Toss/Stripe-style): bearer secret keys, idempotency keys, Standard-Webhooks-style HMAC signatures (`v1=HMAC(secret, ts.payload)`), return_url redirect with opaque `state`. These accept: bearer token in URL fragment for the hosted window, receiver-side replay checks, test-mode keys with relaxed rules.

## 3. Stack, deployment, offline limits
Python 3.12, FastAPI 0.143, SQLAlchemy 2.1/psycopg3, Redis 7, Pillow 13, numpy, cryptography, python-multipart 0.0.32; hash-locked `requirements.lock`; Docker image uid 10001. Deployments: (a) local/legacy `compose.yaml` (nginx `deploy/nginx.conf` → api; prod profile Caddy `deploy/Caddyfile`), (b) OCI Terraform `infra/oci/` (Cloudflare → OCI LB → `templates/nginx.conf` → api; primary/standby Postgres+Redis; Vault). Which mode is live is not settled by source.
Bounded execution available: parent-built sandbox (`C:/Users/Administrator/security-audit-skill/_sandbox/run-be-pod.sh <agent-id> NONE <cmd>`): Postgres+Redis+runner share one `--network none` namespace (loopback only), read-only clean `git archive` export with dummy random `.env`, read-only rootfs, cap-drop ALL, mem/cpu/pids/fsize/time limits. Baseline: 118/119 existing tests pass (`test_delivery.py::test_nothing_persists_after_complete` fails in sandbox). DNS does not resolve in sandbox. Existing `tests/conftest.py` fixtures (`create_partner`, `bearer`, `browser`, `open_session`, `complete`, `start_callback_server`, `jpeg`) are reusable by writing a new test file into the agent scratch dir and running pytest with `--rootdir /target -c /dev/null`-style invocation or `-p tests.conftest`.

## 4. Entry surfaces and key paths
- Partner routes app/services/api.py:154-228,352-373; browser routes :251-306,376-383; route guard app/core/app_factory.py:144-193; body cap middleware :36-135.
- Upload: app/core/upload.py:34-94 → jobs.py spawn child (RLIMIT_AS 1GiB, 10s, MAX_JOBS=2 shared by complete+trace) → photoguard/image.py (MIME/magic, 25MP, single frame, exif_transpose, re-encode, metadata strip) and photoguard/invisible.py.
- Exposure rules api.py:104-135 against Redis snapshot; state machine app/core/sessions.py:32-68 (conditional UPDATEs, attempt_id, processing deadline).
- Idempotency api.py:162-218 (replay returns original token).
- Webhook app/core/webhook.py:72-300 (parse_url, resolve, public-IP check live only, pinned connection, HMAC sign, 2 attempts, partner re-read).
- Return URL app/core/sessions.py:125-132.
- Trace api.py:352-373, sessions.py:74-95.
- CLI app/cli.py; migrations/security.sql grants; deploy/db-init.sh roles.
- Partner SDK sdk/python/photoguard_partner.py, docs/examples/receiver_example.py, scripts/demo_host.py.

## 5. Trust boundaries and strongest control
- Internet→partner API: peppered HMAC key + env/status + optional CIDR allowlist + per-IP rate limit.
- Internet→browser API: 256-bit session token in header; Origin/Referer exact match on POST; no CORS middleware.
- Tenant A→tenant B: app-level `WHERE partner_id` (no RLS).
- Browser→exposure decision: server-side `check_rules` vs Redis snapshot.
- Untrusted image→decoder: subprocess isolation + Pillow limits.
- Partner callback URL→internal network: live https:443 + public-IP + pinning; test env unrestricted.
- Edge→client IP: nginx real_ip (compose: 172.30.250.0/24 XFF; OCI: CF-Connecting-IP from LB subnet), uvicorn forwarded-allow-ips 172.30.250.10. `be_edge` network joinable by other projects.
- Runner/CI→production: workflow_dispatch on main, self-hosted runner on db2 with SSH to all nodes.

## 6. Starting paths
app/, photoguard/, migrations/, deploy/, infra/oci/, .github/workflows/, sdk/python/, docs/examples/, scripts/, compose.yaml, Dockerfile.

## 7. Prior coverage
No prior ledger exists. FE repo is audited in a parallel run (photo-guard-fe/run-1); browser-side behaviour is out of scope here except where BE config (headers/CSP/Caddy/nginx) controls it.

## 8. Companion selection
- WEB-PROTOCOL-AND-AUTH.md: API keys, session tokens, Origin-based CSRF, forwarded-header trust in nginx/Caddy.
- CLIENT-SIDE.md (Clickjacking only): BE configs set frame/CSP headers for the FE origin.
- DATA-ISOLATION-AND-LIFECYCLE.md: multi-tenant sessions table, Redis snapshot copies, retention purge, trace oracle.
- RESOURCE-EXHAUSTION-AND-AVAILABILITY.md: image decoding, shared MAX_JOBS/upload slots, Redis noeviction.
- PROTOCOLS-RPC-AND-MESSAGING.md: outbound webhook delivery, signatures, replay, idempotency.
- CLOUD-AND-DEPLOYMENT.md: OCI IAM/dynamic groups, NSGs, metadata reachability, secrets, trusted proxy.
- SUPPLY-CHAIN-AND-RELEASE.md: CI workflows, self-hosted runner, deps pinning, release.sh.
- Excluded: AI-AND-LLM (no model participates in trust decisions; MediaPipe is FE-only face detection), MEMORY-SAFETY-AND-BINARY (pure Python; native decoding is in pinned Pillow, not target code), DESKTOP-MOBILE-AND-LOCAL-IPC (no native app/IPC).
