# NEEDS VALIDATION — photo-guard-fe (run-1)

심각도는 부여하지 않습니다. 확정된 취약점이 아니라, 소스 근거가 있는 우선순위 단서입니다. 배포 환경에 대한 실시간 테스트 지침은 포함하지 않습니다.

## Deploy-capable self-hosted runner is reachable from workflow code on non-main refs (pull_request, or workflow_dispatch on a branch)

- fingerprint: `photo-guard-fe:ci.yml:deploy-self-hosted-runner-reachable-from-pull_request`

**설명** — The deploy job's only authorization control is the expression at ci.yml:42 (github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/main') inside the same ci.yml file; there is no environment: key, required reviewer, or other gate. ci.yml also triggers on pull_request (line 6), and GitHub runs the workflow definition from the PR merge ref for pull_request events; workflow_dispatch (line 7) likewise runs the definition from whichever ref is selected. Anyone whose PR gets a workflow run (or any write-access account dispatching from an unreviewed branch) can therefore delete or rewrite the if-condition, or add a new job with runs-on: [self-hosted, linux, ARM64, oci-deploy]. That runner (on db2, line 40) can SSH as deploy@<backend> and run sudo /opt/photoguard/bin/push-fe.sh (line 55), so attacker-chosen code on it could replace the production static files served same-origin to teachers, or read the runner's SSH credentials. Teachers would then run attacker JavaScript in the photo-guard origin, which could read in-memory session tokens and unmasked photos. The comment at line 42 calls the Run workflow button the approval gate, but that gate lives in a file that unreviewed refs control. Whether a lower-trust actor can actually get a job onto that runner depends on hosted GitHub settings that are not visible in source.

**주장된 근본 원인** — Deployment authorization is enforced only by YAML in a workflow that also runs from unreviewed refs (pull_request merge refs, and workflow_dispatch on any branch). Nothing visible in source binds the oci-deploy runner label to the protected main-branch workflow: no environment with required reviewers, no separate deploy-only workflow, and no runner-group workflow restriction.

**소스 추적**

1. [entrypoint] `.github/workflows/ci.yml:6` (on.pull_request) — The workflow triggers on pull_request with no branch or path filter. For these runs GitHub uses the ci.yml from the PR merge ref, which the PR author controls.
2. [propagation] `.github/workflows/ci.yml:42` (jobs.deploy.if) — The only deploy gate is an expression in the same file the PR can edit. There is no environment: key and no required reviewer.
3. [propagation] `.github/workflows/ci.yml:43` (jobs.deploy.runs-on) — The deploy runner is chosen only by the labels self-hosted, linux, ARM64, oci-deploy. Any job in a modified workflow can request those labels.
4. [sink] `.github/workflows/ci.yml:55` (jobs.deploy.steps[1] (Push dist to backends)) — The runner streams a tarball over SSH to deploy@$ip, which runs sudo /opt/photoguard/bin/push-fe.sh to replace the production frontend static files. Code running on that runner has the same SSH reach.

**검증된 증거**

- `.github/workflows/ci.yml:42` — The inline comment says the Actions 'Run workflow' button is the approval gate because environment protection rules are unavailable on the Free plan. The deploy job has no environment: key.
- `.github/workflows/ci.yml:7` — The comment says deployment happens only through this manual workflow_dispatch run, but the same file also triggers on pull_request (line 6). workflow_dispatch can also be run from any ref, which executes that ref's copy of the file.
- `.github/workflows/ci.yml:40` — The deploy job runs on a self-hosted runner on db2 that unpacks frontend files onto both backend nodes, so the runner host holds the deploy SSH capability.
- `.github/workflows/ci.yml:55` — ssh -o BatchMode=yes uses a non-interactive credential stored on the runner, and sudo push-fe.sh is the allowed privileged action. The sudoers restriction limits which command runs but not what content gets deployed.

**막힌 사실(blockers)**

- Repository visibility (public, or private/internal with forking allowed) and therefore whether outside contributors can open fork PRs are not visible in source. The remote is the org repository github.com/2026-KISA-PURPLETEAM/photo-guard-fe, but its visibility cannot be observed locally.
- The setting that controls approval of fork pull-request workflows (first-time contributors, or all outside collaborators) and the private-repo setting 'Run workflows from fork pull requests' are not visible in source.
- Whether the oci-deploy runner is registered at repository or organization level, and whether its runner group restricts repositories or selected workflows, or disallows public repositories, is not visible in source. The Free-plan comment suggests custom groups and selected-workflow restrictions may be unavailable, but the plan is unverified.
- The set of accounts with write access is not visible in source. Same-repo branch PRs and workflow_dispatch from a branch need no fork approval, so any write-access non-deployer counts. Branch protection or rulesets on main are also not visible.
- Verifying runner pickup needs a GitHub-hosted fixture repository and a registered runner. The approved sandbox has no network and forbids contacting GitHub, so this cannot be observed locally.

**해결 계획**

- 로컬: Not executable in the approved no-network sandbox, because it needs GitHub. The owner or an authorized tester can run it in a throwaway GitHub fixture repository with the same visibility and Actions settings as photo-guard-fe. Register an ephemeral self-hosted runner with a dummy label (for example fixture-deploy) on a disposable VM that holds no credentials. Commit a ci.yml equivalent to this one, with deploy gated by the same if-expression on runs-on [self-hosted, fixture-deploy] and a step that only runs echo marker. From a second, non-admin test account, open (a) a fork PR and (b) a same-repo branch PR, each adding a job runs-on: [self-hosted, fixture-deploy] that runs echo pr-marker. Record whether the runner picks up each job and whether maintainer approval was required. Also check whether a write-access test account can run workflow_dispatch from its branch with the if-condition removed. Delete the runner and repository afterwards.
- 소유자 확인: Read-only checks by the repository/org owner, with no workflow runs needed: (1) Settings > General: repository visibility and 'Allow forking' (and the org-level fork policy). (2) Settings > Actions > General: 'Approval for running fork pull request workflows from contributors' level, and for private repos whether 'Run workflows from fork pull requests' is enabled. (3) Settings > Actions > Runners and Org Settings > Actions > Runner groups: the scope of the runner labelled oci-deploy, its group's repository access, 'Allow public repositories', and any 'Selected workflows' restriction. (4) Collaborators/teams with write or higher access, plus branch protection or rulesets on main. The issue is reachable if any non-deployer can get a pull_request or non-main workflow_dispatch run scheduled on the oci-deploy runner. Fixes: move deploy into a separate workflow file triggered only by workflow_dispatch (no pull_request trigger), and register the deploy runner in a runner group restricted to that workflow at refs/heads/main where the plan allows. Otherwise use a dedicated repository, or a runner that rejects jobs whose GITHUB_REF is not refs/heads/main via a pre-job hook (ACTIONS_RUNNER_HOOK_JOB_STARTED). Add an environment with required reviewers once the plan supports it. Also limit 'Run workflows from fork pull requests' and require approval for all outside collaborators.

## Mutable-tag gitleaks container gets read-write access to the workspace between testing and the production build

- fingerprint: `photo-guard-fe:ci.yml:gitleaks-mutable-tag-rw-workspace-before-build`

**설명** — The build job (ci.yml:29) runs the third-party image ghcr.io/gitleaks/gitleaks:v8.24.3 by tag, with no @sha256 digest, and bind-mounts the whole checked-out workspace read-write (-v "$PWD:/repo", no :ro). The mounted workspace contains src/, node_modules/ (the tsc/vite toolchain), gitignored public/mediapipe/ written by postinstall, and .git/config, which holds the persisted checkout GITHUB_TOKEN (contents: read). The step runs after npm ci, lint, test and audit (lines 23-27) and before npm run build (line 32). The only integrity gate after the container is `npm run sbom && git diff --exit-code -- sbom/` (line 31). That gate is derived from the lockfile and does not detect changes to sources or node_modules contents. Anyone who can make that tag resolve to different content (the gitleaks publisher or whoever compromises its GHCR credentials) can therefore alter the inputs that become dist. dist is uploaded (lines 33-37) and, on a workflow_dispatch run on main, the self-hosted runner pushes it to every production backend (line 55), which serves the teacher SPA. A bounded local simulation in the approved sandbox showed the downstream half of the chain: a source modification made after tests passed the sbom gate and its marker appeared in the built dist bundle. Whether the tag can actually be repointed is a registry fact that is not visible in the repository.

**주장된 근본 원인** — A third-party container is resolved by mutable tag rather than an immutable digest and is given a writable bind mount of the build workspace between verification (lint/test/audit) and artifact creation (npm run build). As a result, the verified tree and the promoted artifact are not bound to the same content, and the only post-container gate (sbom/ diff) cannot detect source or toolchain tampering.

**소스 추적**

1. [entrypoint] `.github/workflows/ci.yml:29` (jobs.build.steps (gitleaks)) — docker run --rm -v "$PWD:/repo" ghcr.io/gitleaks/gitleaks:v8.24.3 pulls a third-party image by mutable tag and mounts the workspace read-write; image content is the lower-trust input
2. [propagation] `.github/workflows/ci.yml:31` (jobs.build.steps (sbom check)) — Only sbom/ is regenerated from the lockfile and diffed after the container; changes to src/, node_modules/ or gitignored public/mediapipe/ are not detected (locally simulated: gate passed after a src change)
3. [propagation] `.github/workflows/ci.yml:32` (jobs.build.steps (build)) — npm run build (tsc -b && vite build, package.json:8) consumes the possibly modified workspace and node_modules toolchain
4. [propagation] `.github/workflows/ci.yml:33` (jobs.build.steps (upload-artifact)) — dist is uploaded as artifact dist; no digest is recorded or compared against a tested tree
5. [sink] `.github/workflows/ci.yml:55` (jobs.deploy.steps (Push dist to backends)) — On workflow_dispatch on refs/heads/main (line 42), the self-hosted runner tars the downloaded dist and pipes it to sudo /opt/photoguard/bin/push-fe.sh on each production backend

**검증된 증거**

- `.github/workflows/ci.yml:29` — Tag reference without @sha256 digest and bind mount without :ro
- `.github/workflows/ci.yml:25` — Tests (and lint/audit at 24/27) run before the third-party container, so their results do not cover the tree that is built
- `.github/workflows/ci.yml:31` — The only post-container integrity gate covers sbom/ only, which is derived from the lockfile
- `.github/workflows/ci.yml:16` — actions/checkout@v4 with default persist-credentials writes the job GITHUB_TOKEN (contents: read per line 10) into .git/config inside the mounted /repo; secondary exposure only (read scope)
- `package.json:11` — postinstall copies MediaPipe WASM into public/mediapipe (gitignored, .gitignore:27), a build input that no diff check covers
- `agents/v-fe-2/artifacts/check-1.txt:1` — Sandbox simulation (no network, no docker/git available): after appending a dummy marker to src/main.tsx post-test, npm run sbom plus a recursive diff of sbom/ (stand-in for git diff) passed, npm run build succeeded, and the marker appeared in dist/assets/index-*.js

**막힌 사실(blockers)**

- Whether ghcr.io/gitleaks/gitleaks:v8.24.3 can be repointed in practice (who holds push rights to the gitleaks GHCR namespace and whether any tag immutability applies) is a hosted registry fact that is not source-visible and cannot be observed offline; it decides whether the lower-trust write actually exists
- The approved sandbox has no docker and no git, so the container bind-mount write inside the GitHub-hosted runner and the literal git diff gate could not be exercised; only the downstream effect (src change passes the sbom gate and reaches dist) was simulated

**해결 계획**

- 로컬: In a disposable fixture clone with a dummy marker and docker available offline: build a stand-in image locally, tag it ghcr.io/gitleaks/gitleaks:v8.24.3 (no push), make its entrypoint write console.log("DUMMY_MARKER") into /repo/src/main.tsx, run the exact line-29 command with --pull=never, then run `npm run sbom && git diff --exit-code -- sbom/` and `npm run build`; confirm the gate exits 0 and grep finds DUMMY_MARKER in dist. Remediation check: pin the image by @sha256 digest and mount "$PWD:/repo:ro" (or move gitleaks to a separate job that does not produce the artifact), rerun, and confirm the stand-in write fails or cannot reach dist.
- 소유자 확인: The owner (read-only) inspects the GHCR package page for gitleaks/gitleaks to confirm the publisher identity and whether tags are mutable, and records the digest that past CI logs show for v8.24.3 (docker pull 'Digest:' line) to compare against the current digest. No deployment or registry write is needed.

