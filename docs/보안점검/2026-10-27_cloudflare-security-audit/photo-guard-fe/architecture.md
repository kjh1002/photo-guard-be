# Architecture — photo-guard-fe (run-1, source ref 2d565763501f, clean)

## 1. Product, principals, protected resources
Teacher-facing SPA of the photo-guard masking gateway (PG hosted-checkout model). The partner server creates a session at the BE and sends the teacher to `/#/s/st_<token>`. The SPA reads the token once from the fragment, strips it with `history.replaceState`, keeps it in memory, calls the same-origin BE `/api/v1/session*` with `X-Session-Token` and `credentials:'omit'`, runs MediaPipe face detection on-device, lets the teacher mask faces and select children, then uploads only the masked JPEG plus `mode`/`exposed_child_ids`, and finally navigates to the partner `return_url`.
- **Principals**: the teacher (token holder); the partner (controls `return_url`, class/child names, `state` via BE); arbitrary web origins (can link/frame/open the SPA); the BE (trusted API, same origin).
- **Protected**: session token (bearer for one session), child names/consent, original unmasked photo and face coordinates (must never leave the browser, CLAUDE.md:14), integrity of the exposure selection, the navigation target.

## 2. Comparable baseline
Payment hosted-checkout windows (token in URL fragment, return_url redirect after completion). These accept that the return URL is partner-registered and the fragment token is visible to the opening page's user.

## 3. Stack and limits
React 19.3, TypeScript 6.0.3, Vite 8.3.4, vitest 5.0.4, @mediapipe/tasks-vision 1.1.0 (WASM copied by postinstall `scripts/copy-wasm.mjs`), committed `public/models/blaze_face_short_range.tflite`. Served same-origin by BE nginx/Caddy (headers/CSP live in the BE repo, audited there). CI `.github/workflows/ci.yml`: npm ci, lint, test, gitleaks; deploy via workflow_dispatch on self-hosted runner → `ssh deploy@ip sudo /opt/photoguard/bin/push-fe.sh` (script not in repo).
Bounded execution: parent sandbox `C:/Users/Administrator/security-audit-skill/_sandbox/run-fe.sh <cmd>` (no network, read-only export copied to tmpfs `/work`, node_modules from parent-built image, mem/cpu/pids limits). `npx vitest run` passes 12/12; `npx vite build` / `npx tsc` available; no browser available (vitest node env; jsdom/happy-dom not installed).

## 4. Entry surfaces and paths
- URL fragment → src/token.ts:2-4 → src/main.tsx:6-15 (dev mock `#/dev*` gated by `import.meta.env.DEV`).
- API client src/api/client.ts:43-75 (JSON parse of `code/message/return_url`, FormData upload).
- Session flow src/pages/SessionPage.tsx (pickFile :142-155, goBack :24-26 `^https?://` → `location.assign`, auto-redirect :138, rendering :304,540,608).
- Editor web component src/editor/index.ts (load :107-131, export :184-190, shadow DOM, custom events), detect.ts (model/WASM load), mosaic.ts, geometry.ts, text.ts.
- Components src/components/* (EditorView.tsx event bridge, Notice.tsx, childLabel.ts, consentLabel.ts).
- Non-build pages: editor-demo.html, docs/prototype/photo-guard.html (innerHTML templating, hash→querySelector).

## 5. Trust boundaries and strongest control
- Fragment token → memory only; removed from URL; never stored.
- BE response strings → React text rendering (no dangerouslySetInnerHTML).
- Server `return_url` → `^https?://` check before `location.assign`.
- Unmasked photo → only masked canvas export is uploaded.
- Exposure selection → BE re-validates (`check_rules`), FE is advisory.
- Supply chain: package-lock + npm ci; model/WASM same origin.

## 6. Starting paths
src/, index.html, editor-demo.html, docs/prototype/, scripts/, public/, vite.config.ts, .github/workflows/ci.yml, package.json, package-lock.json.

## 7. Prior coverage
No prior ledger exists. Server-side checks and response headers are audited in photo-guard-be/run-1.

## 8. Companion selection
- CLIENT-SIDE.md: SPA with fragment-sourced bearer token, DOM rendering of partner-controlled strings, navigation to server-provided URL, blob URLs, web component events.
- SUPPLY-CHAIN-AND-RELEASE.md: CI workflow with self-hosted deploy, postinstall script, model fetch script.
- DATA-ISOLATION-AND-LIFECYCLE.md (Analytics, logs, traces, and diagnostics as alternate readers): privacy invariant that original photo/face data never leave the browser.
- Excluded: AI-AND-LLM (face detector output only drives local mask placement; no model-controlled authority), WEB-PROTOCOL-AND-AUTH (server-side sessions audited in BE run), CLOUD-AND-DEPLOYMENT (no infra in repo), MEMORY-SAFETY-AND-BINARY, DESKTOP-MOBILE-AND-LOCAL-IPC, PROTOCOLS-RPC-AND-MESSAGING, RESOURCE-EXHAUSTION-AND-AVAILABILITY (client-only self-impact).
