# NEEDS VALIDATION — photo-guard-be (run-1)

심각도는 부여하지 않습니다. 확정된 취약점이 아니라, 소스 근거가 있는 우선순위 단서입니다. 배포 환경을 대상으로 한 실시간 테스트 지침은 포함하지 않습니다.

## Test-env partner callbacks have no destination control, allowing gateway-originated POSTs to internal addresses with a reachability oracle

- fingerprint: `app/core/webhook.py:test-env-callback-no-destination-control`

**설명** — For partners with env=test, callback registration (cli create-partner/set-partner-urls) and send-time delivery accept http and any port and never check the resolved address: check_url resolves only for live, and resolve() applies _is_public only for live. A test partner whose operator-registered callback hostname is under its DNS control can repoint it after registration to loopback, VCN-internal or link-local addresses; at each completion the gateway resolves it, takes the first getaddrinfo result, and POSTs the signed multipart body (about 2.8 KB) to that address at the registered port/path. The partner then reads the outcome class from GET /api/v1/sessions/{id}: failed/CALLBACK_REJECTED (HTTP 4xx), delivery_unknown/CALLBACK_ERROR (other non-ACK HTTP responses such as 3xx/5xx or oversized), delivery_unknown/CALLBACK_UNREACHABLE (closed/filtered port or DNS failure, delivery_attempts=2 on connect failure). The test partner cannot change the stored URL itself (operator CLI only), cannot choose headers, method, or body, and never receives response bodies, so the primitive is a blind fixed-shape POST plus a status-class oracle. Design review R9 agreed that production test partners be gated behind a default-OFF flag with destinations narrowed to an internal receiver and re-checked at send time; no such setting or check exists in source. Live partners are correctly restricted (https:443, all addresses public, pinned IP). Whether test partners exist on a production deployment and which internal HTTP services are reachable are deployment facts not visible in source.

**주장된 근본 원인** — app/core/webhook.py applies destination restrictions only when env == 'live' (parse_url line 81 scheme/port, resolve line 96 public-address check, check_url line 126 registration-time resolution), and Settings (app/core/config.py) has no flag or allowlist that disables or narrows env=test callbacks in a production deployment; app/cli.py create_partner/set_partner_urls and app/core/auth.py require_partner accept test partners unconditionally.

**소스 추적**

1. [entrypoint] `app/services/api.py:270` (POST /api/v1/session/complete) — Holder of the test partner's own session token (returned by POST /api/v1/sessions authenticated with a pk_test_ key) completes the session, which triggers delivery to the partner's registered callback_url.
2. [propagation] `app/services/api.py:302` (complete_session) — After normalization, runs _deliver_and_record in the threadpool.
3. [propagation] `app/services/api.py:327` (_deliver_and_record) — Calls webhook.deliver(partner.id, ...), which re-reads the partner row and uses its stored callback_url and env.
4. [propagation] `app/core/webhook.py:254` (deliver) — parse_url(partner.callback_url, 'test') accepts http and any port; only env == 'live' is restricted at line 81.
5. [propagation] `app/core/webhook.py:96` (resolve) — Public-address check runs only for env == 'live'; for test the first getaddrinfo result (controlled by whoever controls the hostname's DNS) becomes the pinned IP.
6. [sink] `app/core/webhook.py:189` (_PinnedConnection.connect) — TCP connect to the unchecked IP and POST of the signed multipart body; the result is mapped to partner-visible state/error_code at lines 293-300 and exposed by _status_view (app/services/api.py:149) via GET /api/v1/sessions/{id}.

**검증된 증거**

- `app/core/webhook.py:81` — Scheme/port restriction applies only to env == 'live'; test allows http and arbitrary ports.
- `app/core/webhook.py:96` — if env == 'live' and not all(_is_public(a) ...): no address check for test.
- `app/core/webhook.py:126` — check_url resolves the host only for live at registration; test hostnames are never resolved or checked.
- `app/core/config.py:11` — Settings contains no flag or destination allowlist for test partners.
- `app/services/api.py:149` — Partner status response exposes delivery_attempts and error_code, giving the reachability/status-class oracle.
- `docs/개발/리뷰로그.md:187` — Agreed control: production test partners restricted by a default-OFF flag (blocking existing test partners), with destinations narrowed to an internal receiver and re-checked at send time. Not implemented in source.
- `infra/oci/network.tf:150` — App NSG egress to 169.254.0.0/16 on all protocols (and 80/443 to 0.0.0.0/0 at line 137); infra/oci/compute.tf:42 disables legacy IMDS endpoints, so the IMDSv2 header requirement limits metadata impact.
- `agents/v-be-4/artifacts/check-1.txt:1` — Independent sandbox reproduction: check_url accepts http://localhost:8080 for test and rejects it for live; resolve('localhost', test) returns ::1; a test partner with a loopback callback caused a signed 2794-byte POST to /internal on a local listener; partner-visible status was failed/CALLBACK_REJECTED/1 for the open listener versus delivery_unknown/CALLBACK_UNREACHABLE/2 for a closed port.

**막힌 사실(blockers)**

- Whether env=test partners are provisioned on the production deployment (OCI or compose), and to whom test keys and callback hostnames are issued, is not source-visible; without an active production test partner there is no lower-trust attacker.
- Which internal HTTP services are reachable from the api container at an arbitrary port (container loopback, host-local services, other compose projects on the joinable be_edge network, VCN hosts) is a deployment fact; IMDSv2-only metadata and data-tier NSG ingress limited to 5432/6379 bound the known OCI impact.
- DNS does not resolve in the sandbox, so the post-registration DNS repoint was represented by IP-literal and /etc/hosts localhost callbacks rather than a rebinding resolver.

**해결 계획**

- 로컬: Observed in sandbox (agents/v-be-4/artifacts/check-1.txt, consistent with agents/h-be-webhook/artifacts/check-1.txt): a test partner with a loopback callback causes a signed POST to an internal listener, and partner status distinguishes open (failed/CALLBACK_REJECTED, attempts 1) from closed (delivery_unknown/CALLBACK_UNREACHABLE, attempts 2). Regression to add with the fix: with the production test-partner flag OFF, deliver() for an env=test partner returns failed/CALLBACK_BLOCKED with zero connections; with it ON, only the allowlisted receiver host/IP/port passes both check_url and the send-time resolve() check, and a hostname resolving to 127.0.0.1, 10.0.0.0/8 or 169.254.169.254 is blocked.
- 소유자 확인: Owner-observed, no probing: run SELECT env, status, count(*) FROM partners GROUP BY env, status on the production DB and list the callback_url hosts of any test partners; list listening TCP sockets in the api container network namespace, on each api host, and on be_edge network peers (compose mode); confirm are_legacy_imds_endpoints_disabled=true on the deployed api instances. If active test partners exist in production, implement the agreed default-OFF gate or suspend them.

## Self-hosted production deploy runner (db2) is protected only by an in-workflow `if:` that pull_request and branch-push workflow revisions can rewrite

- fingerprint: `ci-self-hosted-oci-deploy-runner-unscoped-to-deploy-gate`

**설명** — The deploy job runs on a persistent self-hosted runner on db2, the standby Postgres/Redis node. That runner holds a non-interactive SSH identity for ubuntu@ on every node, which reaches db1, backend1 and backend2 over the NSG rule allowing port 22 from db2. It also holds the standby instance principal, which may `use load-balancers` across the compartment. Source shows only one gate binding that authority to the release operation: the job-level expression `if: github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/main'` in .github/workflows/ci.yml. The same file triggers on unfiltered pull_request. For pull_request events, and for pushes by anyone with write access (who can edit the `on.push` branch filter in their own branch), GitHub evaluates the workflow file from the PR merge ref or the pushed commit. A modified revision can therefore declare a job with `runs-on: [self-hosted, linux, ARM64, oci-deploy]` and no `if:`. The repository declares no `environment:` with required reviewers; the in-file comment says environment protection is unavailable on the Free plan. Source shows no runner-group or selected-workflow restriction and no ephemeral-runner setup. If the runner accepts such a job, contributor-supplied commands run as the runner user on db2. From there they can use the deploy SSH identity to run `sudo` commands on every node, push any arm64 image through release.sh, which on the primary runs it with the production .env, and drain LB backends. This bypasses the main-branch, manual-dispatch gate. Whether a lower-trust actor can actually dispatch to the runner depends on hosted settings that are not in source.

**주장된 근본 원인** — Deploy authority is a persistent self-hosted runner that holds production SSH access with sudo on all nodes plus an instance principal with LB update rights. That authority is bound only to a runner label and to a branch/event `if:` written inside the same workflow file that lower-trust pull_request and branch-push events supply. It is not bound to a protected environment with required reviewers, a runner group restricted to the main-branch ci.yml workflow, or an ephemeral runner scoped to the workflow_dispatch job.

**소스 추적**

1. [entrypoint] `.github/workflows/ci.yml:6` (on.pull_request (and on.push at line 4)) — ci.yml runs for unfiltered pull_request events. For pull_request and push, GitHub uses the workflow definition from the PR merge ref or the pushed commit, so the author of that revision controls jobs, runs-on and if:.
2. [propagation] `.github/workflows/ci.yml:42` (jobs.deploy.if) — The only deploy gate is this expression inside the contributor-modifiable workflow file. A modified revision can drop it or add another job aimed at the same labels. No `environment:` is declared anywhere in .github/.
3. [propagation] `.github/workflows/ci.yml:43` (jobs.deploy.runs-on) — The runner is selected only by the labels [self-hosted, linux, ARM64, oci-deploy], which any job in any workflow revision can request unless hosted runner-group settings restrict it.
4. [propagation] `infra/oci/runner.tf:4` (runner_ssh NSG rules (lines 4-31) / runner_lb policy (lines 32-41)) — db2 (runner_ip) may open SSH to the app and data NSGs. The standby dynamic group may `use load-balancers` in the whole compartment.
5. [propagation] `infra/oci/scripts/deploy.sh:18` (connect() in DEPLOY_FROM_RUNNER mode) — The runner holds a non-interactive SSH identity for ubuntu@<node-ip> (BatchMode=yes) and uses it directly.
6. [sink] `infra/oci/scripts/deploy.sh:32` (push_fe -> connect <node> sudo sh -c '...'; also release.sh calls at lines 35 and 43) — The runner's node identity runs `sudo sh -c '<arbitrary script>'` and `sudo /opt/photoguard/release.sh` on nodes, so it relies on general passwordless sudo. Code running on the runner could therefore run root commands on db1, backend1 and backend2, or load any arm64 image through release.sh.

**검증된 증거**

- `.github/workflows/ci.yml:3` — Triggers are push (main), unfiltered pull_request and workflow_dispatch, all in the same file that defines the privileged self-hosted job.
- `.github/workflows/ci.yml:42` — The deploy gate is an in-file `if:`. The comment states that the 'Run workflow' button is the approval gate because environment protection rules are unavailable on the Free plan.
- `.github/workflows/ci.yml:43` — runs-on: [self-hosted, linux, ARM64, oci-deploy] selects the persistent db2 runner by labels only.
- `infra/oci/runner.tf:1` — States that the self-hosted runner is placed on db2 (standby) and runs release.sh on each node.
- `infra/oci/runner.tf:40` — The standby dynamic group is allowed to `use load-balancers` in the whole compartment, with no per-LB condition.
- `infra/oci/compute.tf:44` — Every node is provisioned with the same ssh_authorized_keys for the image's default ubuntu user, so the runner's deploy key must be that one key, or another key added outside source. On stock Ubuntu cloud images that default user normally has NOPASSWD sudo.
- `infra/oci/scripts/deploy.sh:32` — `connect "$1" sudo sh -c '...'` shows the runner's node identity has unrestricted sudo, not a sudoers entry limited to release.sh.
- `infra/oci/templates/release.sh:16` — On the primary, release.sh runs the supplied image with --network host and --env-file .env (the production secrets) to perform the migration. Any arm64 image that the runner sends is executed with production secrets.

**막힌 사실(blockers)**

- Repository visibility is not in source. If the repository is public, fork pull_request workflows can target repository-level self-hosted runners, gated only by the fork-PR approval policy.
- The repository/organization Actions setting for approving fork pull_request workflows is not observable from source.
- Runner registration scope is not in source: repository-level runner or org runner group, 'Allow public repositories', a 'Selected workflows' restriction, and whether the runner is ephemeral. The runner installation is not in the repository.
- The set of collaborators with write (push) access, and any branch or ruleset restrictions on non-main branches, are not observable. Any write collaborator could push a non-main branch or open a same-repo PR whose workflow targets the oci-deploy labels, bypassing the main-branch and manual-dispatch gate.
- The exact sudo scope of the ubuntu account on the nodes depends on the OCI Ubuntu image and host configuration. deploy.sh's `sudo sh -c` requires general passwordless sudo, and the default cloud-image user normally has it, but source does not prove it.

**해결 계획**

- 로컬: No meaningful local reproduction: the outcome depends on GitHub's runner dispatch and on hosted repository/organization settings, which the offline sandbox cannot emulate, so nothing was executed. Source review settles that no in-repository control other than the rewritable job-level `if:` binds the oci-deploy labels to the main-branch workflow_dispatch deploy job: no `environment:`, no other workflow, no pull_request_target, no runner provisioning code.
- 소유자 확인: Owner-observed only, non-destructive: (1) In Settings > Actions > Runners, record whether the oci-deploy runner is repository-level or in an org runner group, and that group's repository and workflow restrictions, e.g. 'Selected workflows' limited to .github/workflows/ci.yml@refs/heads/main, plus whether it is registered --ephemeral. (2) Record repository visibility and the Settings > Actions > General 'Fork pull request workflows' approval policy. (3) Record collaborators with write access and the branch protection/rulesets on main and on other branches. (4) As the owner, on a throwaway branch, push a workflow with a single job `runs-on: [self-hosted, linux, ARM64, oci-deploy]` whose only step is `echo marker; id; hostname`, with no checkout and no deploy. Observe whether db2 picks it up, then delete the branch. (5) On one node, run `sudo -l -U ubuntu` to record the sudo scope of the deploy identity.

## api is exposed on the externally joinable be_edge network, and uvicorn trusts forwarded headers from a static IP on that network (compose mode)

- fingerprint: `compose.be_edge-joinable-network-trusts-static-proxy-ip-for-forwarded-headers`

**설명** — In the legacy compose.yaml deployment, the api service joins the edge network (compose.yaml:42) and listens on 0.0.0.0:8000 (compose.yaml:44). edge is the fixed-name bridge be_edge, 172.30.250.0/24 (compose.yaml:92-95). compose.yaml:90-91 documents that other compose projects, such as the separately deployed partner demo-host that Caddy publishes on the demo hostname (deploy/Caddyfile:32-46), join be_edge as an external network. uvicorn's only forwarded-header trust anchor is the source address 172.30.250.10 (--proxy-headers --forwarded-allow-ips 172.30.250.10, compose.yaml:45), which compose assigns to nginx with ipv4_address (compose.yaml:64). nginx is not the only path to the api, because any be_edge co-tenant can connect to api:8000 directly. That bypasses nginx's limit_req zone=api (30r/s, burst 60) and limit_conn upload 4 (deploy/nginx.conf:61,64), the edge throttles meant to complement the app's per-process upload slots. In that direct case, uvicorn keeps the co-tenant's real peer address, so client_ip is not forged. The trust anchor is only an IP on a shared IPAM pool. A co-tenant that is attached with, or obtains, 172.30.250.10, for example while nginx is stopped or being recreated (Docker accepts a static ipv4_address request in a user-defined subnet when it is free), is treated as the trusted proxy. Its X-Forwarded-For then becomes request.client.host and client_ip() (app/core/security.py:107-110). That lets it rotate the per-IP 'auth' and 'session_auth' rate-limit buckets (app/core/auth.py:54,74) and satisfy a partner's allowed_cidrs check (app/core/auth.py:66) with a leaked key, without going through nginx. Bearer-key and session-token authentication are still required. A local check against the pinned uvicorn 0.54.0 ProxyHeadersMiddleware confirmed that the client is replaced with the last X-Forwarded-For entry only when the peer is 172.30.250.10 (agents/v-be-5/artifacts/check-1.txt). Docker address claiming and direct api reachability were not executed locally. A separate root cause, nginx real_ip trusting the whole be_edge subnet, is tracked as edge/compose-nginx-realip-trusts-be_edge-subnet and is not part of this record.

**주장된 근본 원인** — The api's network placement and proxy-trust anchor are tied to the shared, externally joinable be_edge network. The api is attached to be_edge and listens on all interfaces, so nginx is not an enforced chokepoint. uvicorn identifies its trusted proxy only by the static address 172.30.250.10 in a subnet whose addresses any co-tenant can request. The invariant in the code comment at app/core/security.py:108-109 ('service port exposed only on the internal network') and in the design review is that only nginx can reach the api and set client IP. That invariant needs a private nginx-to-api network that no other project can join, and this is missing.

**소스 추적**

1. [entrypoint] `compose.yaml:93` (networks.edge (name: be_edge, subnet 172.30.250.0/24)) — Fixed-name bridge network that compose.yaml:90-91 documents as joined by other compose projects (partner demo) through external: true. A container on it is the lower-trust caller.
2. [propagation] `compose.yaml:42` (services.api.networks: [default, edge]; command --host 0.0.0.0 --port 8000 (:44)) — api is attached to be_edge and listens on all interfaces, so any be_edge co-tenant can open TCP to api:8000 without passing through nginx's limit_req/limit_conn.
3. [propagation] `compose.yaml:45` (services.api.command --proxy-headers --forwarded-allow-ips 172.30.250.10) — uvicorn trusts X-Forwarded-For only by source IP 172.30.250.10. That address is pinned to nginx by ipv4_address (compose.yaml:64), but it sits in the shared be_edge IPAM pool, where a co-tenant can request it when it is free.
4. [propagation] `app/core/security.py:107` (client_ip()) — Returns request.client.host, which uvicorn's proxy-headers middleware sets to the X-Forwarded-For value for a peer at 172.30.250.10.
5. [sink] `app/core/auth.py:66` (require_partner: ip_allowed(client_ip(request), partner.allowed_cidrs); rate_limit keys at :54 and :74) — A forged client_ip from a peer holding 172.30.250.10 satisfies the partner CIDR allowlist and selects the per-IP auth/session_auth rate-limit bucket. Direct api access also skips the nginx edge throttles.

**검증된 증거**

- `compose.yaml:90` — Comment: be_edge has a fixed name so that other compose projects (partner demo, etc.) can join it as an external network; bridge networks are joinable without attachable.
- `deploy/Caddyfile:32` — The partner demo is a separate compose project that joins be_edge, and Caddy publishes it on the demo hostname (reverse_proxy demo-host:8000 at :46).
- `compose.yaml:44` — uvicorn binds 0.0.0.0:8000. Together with networks [default, edge] at :42, this makes api:8000 reachable from every be_edge container.
- `compose.yaml:64` — nginx ipv4_address 172.30.250.10, with the comment 'the only address the service trusts proxy headers from'. This is an IP-only trust anchor inside the shared subnet.
- `deploy/nginx.conf:61` — limit_req zone=api burst=60 and limit_conn upload 4 (:64) apply only to traffic that passes through nginx. Direct api:8000 connections skip them.
- `app/core/security.py:108` — Comment states the invariant that the service port is exposed only on the internal network and that only nginx's fixed-IP X-Forwarded-For is honored. be_edge is not an internal-only network.
- `agents/v-be-5/artifacts/check-1.txt:2` — Sandboxed check against pinned uvicorn 0.54.0 ProxyHeadersMiddleware(trusted_hosts=172.30.250.10): peer .10 with XFF 203.0.113.77 gives client 203.0.113.77; peer .20 keeps its own address; the last XFF entry is used.
- `docs/개발/review/r2_설계검토_codex.md:131` — Design review invariant: IP restriction is only meaningful if nginx normalizes trusted proxy headers and direct app access is blocked.

**막힌 사실(blockers)**

- Whether, in the live deployment, an untrusted or compromisable container (for example the internet-exposed partner demo-host or any other external compose project) is actually attached to be_edge. Source invites this but cannot prove it, and the attack requires code execution or request forgery inside a be_edge co-tenant.
- Which deployment mode is live. This exposure applies only to the legacy compose.yaml ingress. infra/oci/templates/api.compose.yaml uses a private, unnamed, non-external edge network.
- Direct api:8000 reachability from a second compose project, and whether a co-tenant can obtain 172.30.250.10 (for example while nginx is stopped or recreated), were not executed locally, because the approved sandbox has no Docker and no network. Only the uvicorn trust behaviour was reproduced (check-1).

**해결 계획**

- 로컬: On an isolated lab host with Docker and dummy secrets (not the audit sandbox), bring up compose.yaml without the prod profile and create a dummy partner with allowed_cidrs=198.51.100.0/24. In a second compose project, start a throwaway container with networks: {be_edge: {external: true}}. (a) From it, curl http://api:8000/api/v1/health and send more than 90 requests in one second to confirm direct reachability with no nginx 503/limit_req. (b) Run docker compose stop nginx, then start a second throwaway container with be_edge ipv4_address 172.30.250.10. From it, run curl -H 'Authorization: Bearer <dummy key>' -H 'X-Forwarded-For: 198.51.100.9' http://api:8000/api/v1/sessions/<dummy id>. Expect a result past the IP check (404/200, not the partner_ip_rejected 401) and distinct rl:auth:* keys when X-Forwarded-For rotates. Then remove the lab stack.
- 소유자 확인: Owner, read-only on the live host: run docker network inspect be_edge to list every attached container, its compose project and its IPv4 address, and decide whether any is outside the BE trust boundary (for example demo-host). Confirm whether compose.yaml (legacy) or the OCI template is the active ingress, and whether the api container is attached to be_edge. No requests should be sent to production.

## Compose nginx trusts X-Forwarded-For from the entire shared be_edge /24, so any co-attached container (or a host-loopback client relayed from the bridge gateway) can forge the client IP used by partner IP allowlists and per-IP auth rate limits

- fingerprint: `edge/compose-nginx-realip-trusts-be_edge-subnet`

**설명** — In the compose deployment, deploy/nginx.conf:36-37 sets set_real_ip_from 172.30.250.0/24 with real_ip_header X-Forwarded-For. That range is the whole fixed-name be_edge bridge network (compose.yaml:92-95), which compose.yaml:90 documents as joined by other compose projects. Caddy proxies the partner-demo hostname to demo-host:8000 (deploy/Caddyfile:46), and the docs describe demo-host as a separate repo/compose project (photo-guard-demo-host) run on the same VM by the same team as a fictional partner, not as a third-party company. Any process that controls a container attached to be_edge can connect to nginx:8080 and send X-Forwarded-For: <chosen IP>. nginx real_ip replaces $remote_addr with that value, and nginx.conf:57 forwards it as X-Forwarded-For to the api. uvicorn trusts the header because it arrives from nginx's fixed address 172.30.250.10 (compose.yaml:45, 64). client_ip() (app/core/security.py:106-109) then returns the forged address. That address decides ip_allowed() for the partner allowlist (app/core/auth.py:66), whose stated purpose is that a leaked key cannot be used outside the registered server, and it keys the auth (auth.py:54) and session_auth (auth.py:74) rate limits as well as the nginx limit_req/limit_conn zones. Exploiting the allowlist bypass still requires a valid partner API key; rotating the rate-limit key needs no credential. Direct connections from a be_edge peer to api:8000 are not spoofable, because uvicorn trusts only 172.30.250.10. A local check (agents/v-be-1/artifacts/check-1.txt) confirms the application half. With uvicorn ProxyHeadersMiddleware configured as in compose.yaml:45, a request from 172.30.250.10 carrying X-Forwarded-For 203.0.113.7 passed a dummy partner's 203.0.113.7/32 allowlist (404, session absent). The same header sent from 172.30.250.20 was rejected with 401. The nginx half (real_ip accepting the header from a non-Caddy be_edge peer) and the set of containers actually attached to be_edge were not observed. The comment at nginx.conf:34-35 says headers from outside Caddy are ignored. That is wrong for any be_edge peer. It may also be wrong for 127.0.0.1:8080 clients if Docker's userland proxy relays them from the gateway 172.30.250.1. The OCI deployment (CF-Connecting-IP trusted only from the LB subnet) does not share this pattern.

**주장된 근본 원인** — set_real_ip_from trusts the entire shared be_edge /24 (it was widened because Caddy has a dynamic address there) instead of a single fixed proxy address on a network that only the proxy and nginx can join. Trust in X-Forwarded-For is therefore granted to every container attached to an externally joinable network, and to the bridge gateway address.

**소스 추적**

1. [entrypoint] `compose.yaml:93` (networks.edge) — The edge network is given the fixed name be_edge with subnet 172.30.250.0/24 (line 95) and is documented at line 90 as joined by other compose projects via external: true. A container on it can open a TCP connection to nginx:8080 with arbitrary request headers.
2. [propagation] `deploy/nginx.conf:36` (http) — set_real_ip_from 172.30.250.0/24 with real_ip_header X-Forwarded-For (line 37) accepts X-Forwarded-For from any be_edge source address and uses it as $remote_addr.
3. [propagation] `deploy/nginx.conf:57` (server) — proxy_set_header X-Forwarded-For $remote_addr forwards the attacker-chosen address to the api.
4. [propagation] `compose.yaml:45` (services.api.command) — uvicorn --proxy-headers --forwarded-allow-ips 172.30.250.10 trusts the header from nginx (fixed IP at line 64) and sets request.client.host to the forwarded value.
5. [propagation] `app/core/security.py:109` (client_ip) — client_ip returns request.client.host.
6. [sink] `app/core/auth.py:66` (require_partner) — ip_allowed(client_ip(request), partner.allowed_cidrs) accepts the forged address. The same value keys the auth (line 54) and session_auth (line 74) rate limits.

**검증된 증거**

- `deploy/nginx.conf:36` — The trusted proxy range is the whole /24, not Caddy's address. The comment at lines 34-35 assumes only Caddy sends from that range and that other headers are ignored.
- `compose.yaml:90` — Comment states that other compose projects, such as the partner demo, join be_edge via networks: {be_edge: {external: true}}. Line 91 notes that bridge networks are joinable without the attachable option.
- `deploy/Caddyfile:46` — Caddy proxies to demo-host:8000, and line 32 describes demo-host as a separate compose project on be_edge. That project therefore shares the trusted subnet.
- `compose.yaml:60` — nginx publishes 127.0.0.1:8080. With Docker's userland proxy, those connections reach nginx from the be_edge gateway 172.30.250.1, which falls inside the trusted range. This depends on the daemon's userland-proxy setting, which the repository does not show.
- `compose.yaml:42` — api is also attached to edge, so be_edge peers can reach api:8000 directly. uvicorn trusts only 172.30.250.10, so that path uses the peer's real IP and allows no spoofing (confirmed locally in check-1).
- `app/core/auth.py:66` — The partner IP allowlist decision consumes client_ip(). The comment says a leaked key cannot be used outside the registered server.
- `agents/v-be-1/artifacts/check-1.txt:1` — Sandbox pytest wrapped api.app in uvicorn ProxyHeadersMiddleware(trusted_hosts=172.30.250.10) with a dummy partner allowlisted to 203.0.113.7/32. From peer 172.30.250.10 with XFF 203.0.113.7 the result was 404 (allowlist passed). From peer 172.30.250.20 with the same XFF it was 401. From 172.30.250.10 with XFF 198.51.100.9 it was 401.

**막힌 사실(blockers)**

- nginx 1.29 real_ip behaviour with this config (accepting X-Forwarded-For from a non-Caddy be_edge address) could not be executed: the approved sandbox has no nginx image and pulls are forbidden. Only the uvicorn/app half was reproduced locally (check-1).
- The containers actually attached to be_edge on the compose host (demo-host or any other project), and who can control them, are owner-observed facts outside the repository. Without a non-Caddy peer, only the host-loopback path remains.
- Whether the compose deployment with Caddy (prod profile) is live, rather than OCI, is not settled by source. The OCI path is not affected.
- Whether Docker's userland proxy is enabled, which would make 127.0.0.1:8080 clients arrive from 172.30.250.1, is a daemon setting not visible in the repository.

**해결 계획**

- 로컬: On an isolated machine with no external network, create a docker bridge network with subnet 172.30.250.0/24. Run the pinned nginx:1.29-alpine@sha256:5616878291a2eed594aee8db4dade5878cf7edcb475e59193904b198d9b830de at 172.30.250.10 with deploy/nginx.conf, and replace the api upstream with a stub container named api that echoes the X-Forwarded-For it receives. From a second container at 172.30.250.20, send GET http://172.30.250.10:8080/api/v1/health with X-Forwarded-For: 203.0.113.7 and confirm the stub sees 203.0.113.7. Optionally repeat via the published 127.0.0.1:8080 port to observe the gateway case. The api half is already reproduced in agents/v-be-1/artifacts/check-1.txt (allowlisted 203.0.113.7/32 accepted only when forwarded via 172.30.250.10).
- 소유자 확인: On the compose host, the owner runs the read-only command docker network inspect be_edge and records each attached container's name, IPv4 address and owning compose project. Any container other than caddy, nginx and api confirms the precondition. Also check docker info / daemon.json for the userland-proxy setting. Fix: assign Caddy a static ipv4_address on edge and set set_real_ip_from to that /32 only, or put Caddy and nginx on a dedicated internal network that no other project joins, and keep the api and nginx off the shared be_edge network.

