# FINDINGS DETAIL — photo-guard-be (run-1)

확정(confirmed)된 medium 이상 기록의 전체 소스 경로와 대상 중립적 로컬 재현입니다. low 기록(워터마크 이식)은 REPORT.md §4에 요약했습니다.

## [MEDIUM] One partner can use up the process-wide upload slots with stalled uploads and block other tenants' session completions

- fingerprint: `app/core/upload.py:UploadSlot:process-global-upload-slots-no-tenant-share`
- 신뢰도: high — The source path was re-read end to end, and the effect was reproduced independently in a bounded local check, including the deadline bound and recovery. Shipped nginx and Caddy configs stream bodies. Request buffering by Cloudflare or the load balancer in front of the OCI deployment cannot be seen in source and could only make the stall harder, not change the in-app root cause.

**설명** — POST /api/v1/session/complete takes one of only 4 process-global upload slots (UploadSlot) before it reads the multipart body. It keeps the slot while the body arrives, for up to the 30-second receive deadline, and then through normalization and webhook delivery. POST /api/v1/trace uses the same pool. The only per-principal bound is one slot per session (a Redis lock). A partner creates its own sessions and gets their tokens back, so one tenant (a test-environment key is enough) can keep 4 completes stalled on a node. While they are stalled, every other tenant's complete on that node gets 503 BUSY. The shipped nginx configs stream request bodies to the app (proxy_request_buffering off) and allow 4 concurrent complete connections per client IP, which equals the pool size. The API runs as one uvicorn process per node. Per-session (10 per lifetime) and per-partner (300 per 10 minutes) complete limits allow about 8 stalled requests a minute, which is enough to refill the pool every 30 seconds for as long as the attacker likes.

**근본 원인** — Upload concurrency is limited only by a single process-global threading.BoundedSemaphore(MAX_UPLOADS=4) (app/core/upload.py:27-28, taken at 73), with no per-tenant share or fairness. Complete takes it before the untrusted body is received (app/services/api.py:288 before receive_upload at 292) and keeps it for the whole receive deadline (app/core/upload.py:29,37) plus normalization and delivery. The per-session Redis lock limits each session, not each tenant, and a tenant can create and open many sessions (60 per minute, 200 active).

**의도된 동작(불변식)** — No single tenant should be able to hold more than a bounded share of the shared upload and normalize capacity. The process-wide slot should be taken only after the request body has been fully received, or bodies should be buffered and size-checked upstream. A per-partner concurrency cap below the global pool size should apply to both complete and trace.

### 소스 추적

1. [entrypoint] `app/services/api.py:270` (complete) — POST /api/v1/session/complete is authenticated only by an X-Session-Token. The partner that created the session gets that token back and can open the session itself.
2. [propagation] `app/services/api.py:272` (complete) — _complete_limits applies rate limits only: 10 attempts per session lifetime and 300 per partner per 10 minutes. There is no per-partner concurrency limit.
3. [propagation] `app/services/api.py:288` (complete) — async with UploadSlot(s.id) is entered before the request body is read.
4. [propagation] `app/core/upload.py:73` (UploadSlot.__aenter__) — Takes the process-global _upload_slots semaphore (4 slots, non-blocking) and raises Busy (503) if none is free. The per-session Redis lock is the only per-principal bound.
5. [propagation] `app/services/api.py:292` (complete) — receive_upload reads the untrusted multipart body while the slot is held.
6. [sink] `app/core/upload.py:37` (receive_upload) — The slot stays held for up to UPLOAD_DEADLINE_SECONDS=30 while the client trickles or stalls the body. Meanwhile other tenants' completes fail at upload.py:74 with 503 BUSY.

### 증거

- `app/core/upload.py:27` — MAX_UPLOADS = 4, and _upload_slots = threading.BoundedSemaphore(MAX_UPLOADS) on line 28 is process-global. Every tenant and the trace route share it.
- `app/core/upload.py:29` — UPLOAD_DEADLINE_SECONDS = 30.0 is the only bound on how long a slow body can keep a slot.
- `app/services/api.py:356` — Trace takes a slot from the same global pool through UploadSlot(f'trace-{partner.id}') before receive_upload.
- `deploy/nginx.conf:19` — proxy_request_buffering off: nginx forwards the slow body to the app as it arrives instead of buffering it. infra/oci/templates/nginx.conf:23 does the same. deploy/Caddyfile reverse_proxy has no buffering either.
- `deploy/nginx.conf:64` — limit_conn upload 4 per client IP on the complete path equals the pool size, so one IP can fill the pool. client_body_timeout 30s (line 16) limits only the gap between reads.
- `infra/oci/templates/api.compose.yaml:13` — uvicorn starts without --workers, so each node runs one process with 4 upload slots in total.

### 공격자 / 피해 주체

A malicious or compromised partner tenant A, using its own API key, wants to block tenant B's session completions on the shared gateway.

### 입력(payload)

- `4x POST /api/v1/session/complete with X-Session-Token values of 4 opened tenant-A sessions, Content-Type multipart/form-data, sending the form fields plus the first 500 bytes of a JPEG part and then nothing more`
- `1x POST /api/v1/session/complete for an opened tenant-B session with a complete, valid 640x480 JPEG multipart body`

### 재현 절차 (샌드박스, 더미 데이터)

1. In the approved no-network sandbox (run-be-pod.sh with local Postgres and Redis and dummy secrets), register two test-environment partners with cli.create_partner, both pointing at the local callback_server fixture. Open 4 sessions for A and 1 for B.
2. Set app.core.upload.UPLOAD_DEADLINE_SECONDS to 3.0 so the test runs in bounded time. Using httpx ASGITransport against the in-process app, start A's 4 completes with a body generator that yields the first chunk and then waits forever.
3. When _upload_slots._value reaches 0, send B's complete and record the response. Then wait for A's requests to end on their own and send B's complete for the same session again.

### 관찰 결과

With tenant A stalling 4 uploads, 0 slots were free. Tenant B's complete got 503 {'code': 'BUSY'}. A's stalled requests ended on their own after 3.1s with 408 UPLOAD_TIMEOUT (the deadline was patched to 3s), and the free slots went back to 4. Tenant B's retry of the same session then returned 200 delivered (agents/v-be-3/artifacts/check-1.txt).

### 조건

- [authentication_level] The attacker holds any active partner (tenant) API key, live or test environment. It creates and opens its own sessions and uses their session tokens.
- [network_routing] The attacker can keep 4 concurrent complete connections open to one API node through the edge. One client IP is enough under the shipped nginx limit_conn 4. Any request buffering added by Cloudflare or the OCI load balancer in front of the OCI deployment is not visible in source.
- [data_state] Other tenants' teachers complete sessions on the same node during the attack. Their completes get 503 BUSY, and the session returns to opened so they can retry.

### 심각도

- 가능성: medium — The attacker needs an authenticated partner key (any tenant, test keys included). After that, about 8 slow requests a minute stay within every shipped app rate limit and nginx limit.
- 영향: medium — Other tenants' session completions on the affected node are refused with 503 for as long as the attack continues. The impact is availability only: service recovers within the 30s deadline once the attack stops, sessions can be retried, and no data is exposed.
- 종합: **medium**

### 수정 방안

Add a per-partner concurrency cap smaller than the global pool, covering both complete (keyed by session.partner_id) and trace, for example a Redis counter or semaphore with a TTL. Take the process-global slot only after the body has been fully received under a short deadline. Alternatively, enable bounded in-memory request buffering at the edge so the app never holds a slot while bytes trickle in. Add a regression test: one partner holding N stalled uploads must not make another partner's complete return 503.

`app/services/api.py`

```python
    try:
        async with PartnerUploadSlot(s.partner_id, limit=PER_PARTNER_UPLOADS):  # Redis-backed, PER_PARTNER_UPLOADS < MAX_UPLOADS
            data, mime, fields = await receive_upload(request)  # receive before taking the global slot
            async with UploadSlot(s.id):
                snapshot = await run_in_threadpool(sessions.get_snapshot, s.id)
                ...
```

