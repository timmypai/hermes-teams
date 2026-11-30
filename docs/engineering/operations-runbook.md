# Engineering operations runbook

## Validate this configuration product

From repository root with CPython3.14.9 and hash-verified PyYAML6.0.3 installed in an isolated environment:

```sh
python3 -m pip install --require-hashes --only-binary=:all: --no-deps -r tests/requirements-workflow.txt
timeout 600 python3 -m unittest discover -s tests -p test_workflow_safety.py -v
git diff --check
```

If pip is supplied separately, its standard --python option may target the local workspace venv. Do not install globally or inspect credential stores. Use official actionlint v1.7.7 release for the actual host architecture, validate archive against that release's published checksum before extraction/use, then:

```sh
actionlint -version
timeout 600 actionlint -color=false .github/workflows/ci.yml .github/workflows/release.yml .github/workflows/deploy.yml
```

Shellcheck integration is available only if that executable is installed; report whether actually exercised. actionlint and real PyYAML parsing are mandatory, not regex-only YAML claims. Missing tools are explicit limitations, not green results.

Unittest reads actual three workflows. Positive controls validate configuration and documentary responsibilities. Mutation controls serialize/parse isolated test-owned COPIES and reject floating refs, writable tokens, privileged untrusted events, arbitrary command/ref inputs, split mode locks, missing config, masked failures and missing bounded evidence. Actual extracted preflight shells run with a minimal nonsecret environment, no inherited credentials, fixed local data, ten-second subprocess bounds and no network/target commands. Expected exits64/78 plus absent mutation sentinel prove refusal and failure propagation only. They do not prove live credential/target isolation, merged-source provenance, version comparison or successful deployment.

Tests create disposable fixture directories ONLY under ../reports/n3-v2/fixtures and clean them after each case; per-case raw stdout/stderr/exit JSON remains under ../reports/n3-v2. This is a report directory, not a task ledger. Local command transcripts and manifest stay outside the repository. CI retains those reports (including test/lint logs and source receipt) for seven days via always-run artifact upload, without continue-on-error or masking the failed check. Do not publish private native reports or machine inventory as CI artifacts.

CI keeps its generated reports in the sibling `../reports/n3-v2` directory. Do not pass that relative path directly to upload-artifact: its glob grammar rejects raw `.` and `..` path segments even when the directory exists. The always-run `evidence` step checks the non-symlink directory and nonempty source receipt, resolves it with `realpath -e`, and writes the canonical absolute path to `GITHUB_OUTPUT`. The pinned upload action consumes `steps.evidence.outputs.path`, still with seven-day retention and `if-no-files-found: error`. Path resolution does not copy, fabricate or mask failed validation evidence. Missing evidence fails closed; no credential or permission changes are involved.

The upload regression rejects the old dotdot literal before filesystem normalization, executes the exact workflow resolver shell in a disposable checkout with real sibling evidence files, verifies canonical directory and byte-preserved failed-test/guard evidence, and rejects missing receipts and directory symlinks. These are local path/evidence checks, not an execution of the GitHub artifact service; actual exact-head hosted artifact upload remains a separate gate. New local repair handoffs/logs belong outside source in `../reports/n3-v3`; older handoffs/logs are preserved. Unchanged guard tests retain their suite-owned `n3-v2` output filenames.

## Native handoff

Canonical orchestrator uses explicit native planning and supported native tasks under the actual repository contract; the sole existing Dispatcher claims workers. Developer remains codex_app_server; Reviewer owns independent QA. Read owner-bound show before work; persist heartbeat, comments and terminal lifecycle callback. A returned tool request is not proof of a completed stage; read back exact task/run or remote target.

On immutable local candidate, use same-card request_review for the independent reviewer; do not create a duplicate reviewer lane. Genuine review defects use request_changes; external missing credentials/target/decisions use a precise supported block. Never complete the repository card merely to unlock a publication child before PR/exact-head/native acceptance. Qualified forge approval is a distinct gate. No configuration/status/identity changes are delegated to Actions.

Before remote publication follow release-policy.md finite budgets and policy/actor/trigger/free eligibility checks. Persist intent and readback exact PR/head/run/attempt. Accepted dispatch is not job success; paginated latest evidence and current SHA are required. Unknown outcomes stop replay until reconciled. Never impersonate another profile, copy tokens, lower protections, alter native core gates or reopen old exhausted tasks.

## Release and deploy: disabled until target binding

Current release and deploy manual workflows deliberately fail preflight. No live environment, service, transport, publisher or knownhealthy artifact is configured. Their names are not deployment evidence. Do not dispatch them to manufacture success; a skipped off-main job is not a passed guard. Resolve D-DEPLOY-01 once with source/artifact/registry/service/environment/transport/health/knownhealthy recovery together, then implement fixed reviewed commands under a separately approved slice. There is no current live deploy or rollback command to run.

Future bound procedure under [release policy](release-policy.md#d-deploy-01-deliberately-unbound-live-stage): recheck exact approved source/digest/platform/config, authorization and actual current digest; acquire the shared same-environment deploy/rollback lock; reject stale expected-current or superseded requests; promote the identical immutable digest; read back the actual version and execute the separately approved target verification. Production requires explicit authorization and protected environment policy. A job success or running container alone is not service acceptance.

On verification failure retain the failed candidate status and recover once to the approved compatible knownhealthy digest/config, then verify actual recovery. If recovery also fails, stop, preserve actual remaining state and ask the canonical manager for a native Incident. No data wipe, down -v, live database restore or improvised transport. Report rollback success separately from the original failed deployment.

Those are this repository's release requirements, not permission to ship the kit or any onboarded project. For an onboarded repo using `devflow/templates/`, deployment is manual-only: authorize its repo, protected environment, operation and full `expected_sha`; confirm the independent environment approval for that run and inspect `deployment.json` for the running container's revision, image ID and health. Product ACs run at the same SHA in isolated CI, not on the deployed service. Use the matching run's redacted diagnostics for failure analysis; the kit does not provide a direct host debugging path. If these mechanics cannot meet the target repo's mandatory policy, stop rather than substituting the template.

## DevFlow kit on Oracle

`deploy-devflow-kit.yml` is **only** for the versioned DevFlow kit and its seven profile bindings. It is not an application release, image upgrade, or consumer-repo deployment. Keep the application `release.yml` and `deploy.yml` unbound. The first dispatch installs the reviewed and CI-tested **merge commit that contains this binding and PR #55**, not the old PR head or the earlier pre-binding `main`.

1. **Provision the bridge separately.** Register a fresh, single-job ARM64 GitHub runner for this repo with label `devflow-kit-deploy`. Run it in an isolated disposable guest/container on Oracle under a dedicated unprivileged identity; destroy the guest/workspace after each job. Mount only the broker socket as a host capability. Neither this identity nor the consumer runner may read Hermes data, the rootless Docker socket, broker files, staging trees or credentials. Do not attach the label to a shared or persistent runner.
2. **Bind the host broker.** Install reviewed `host/kit-broker.py` and `host/kit-rollout.py` in a root-owned non-writable helper directory. The broker requires the OS `python3-jwt` and `python3-cryptography` packages. Use `host/render-kit-broker-units.sh` with an empty output directory, the actual non-root Docker owner account, a distinct transport group for the runner, the helper directory, a root-owned systemd `EnvironmentFile`, and the parent of the verified Hermes data mount. Review/verify the rendered socket and service before enabling them. The runner receives `/run/devflow-kit-broker.sock`, not `sudo`, a VM key, or Docker privileges.
3. **Enter the site binding in the broker environment file.** Set `KIT_REPOSITORY`, `KIT_REPOSITORY_ID`, `KIT_REPOSITORY_OWNER_ID`, `KIT_DEFAULT_BRANCH`, `KIT_ENVIRONMENT` and `KIT_OIDC_AUDIENCE` to the actual immutable GitHub binding. For the host set `KIT_CONTAINER`, `KIT_DATA_PATH`, `KIT_DOCKER_HOST`, `KIT_CONTAINER_USER`, `KIT_HERMES_PY`, and `KIT_HEALTH_URL`. Confirm the one private read-write `/opt/data` bind and the actual loopback dashboard `/api/health` that returns JSON `ok: true`. Do not use the redirecting `/health` route. Keep specific site inventory outside the repository. The host and the runner must not share a workspace.
4. **Configure the protected environment.** Restrict it to the default branch, require a named independent user reviewer, prevent self-review and disable administrative bypass. Set repository variable `DEVFLOW_KIT_DEPLOY_ENVIRONMENT` to that environment; set `DEVFLOW_KIT_BROKER_SOCKET` and `DEVFLOW_KIT_OIDC_AUDIENCE` for the deployment job. Use GitHub's immutable subject format. Store no Oracle key or Hermes identity secret in GitHub. Keep the live site configuration and the two independently authenticated GitHub credential directories in the protected Hermes data tree, never in the workflow or artifact. Confirm all seven providers and either explicit models or `model: auto` retaining valid saved primaries.
5. **Authorize the maintenance window and dispatch once.** Confirm no concurrent writer to the Hermes data, stop the existing DevFlow runner-request watcher path and service for the window, verify controller health and free space for the complete staged copy, and record the live CLI SHA-256. Run `deploy-devflow-kit.yml` on the default branch with `expected_sha` (reviewed merge commit, current tip) and `expected_current_cli_sha256` (observed on Oracle). A separate environment reviewer approves that run. The broker validates the signed run identity, rejects stale/replayed requests and holds the host lock across the rollout.
6. **Use the receipt, not the dispatch status.** Download `devflow-kit-deployment-<sha>-<run_id>` and compare source, prior and installed CLI hashes, same controller/image, run/attempt and recovery snapshot digest. Read back the controller and roles; only after reconciliation restore the watcher. If the workflow is interrupted or the receipt is absent, inspect broker state and the live version before another dispatch. Do not remove a pending journal: reconcile the old directory identity, health and recovery first. The previous filesystem tree is retained locally for controlled recovery, never sent to GitHub.

This procedure does not change consumer repo templates already in use or provide credentials. No runner, environment, broker, snapshot or on-target deployment is created simply by merging the files.

## Status reporting

For each stage record requirement version, real task/run, exact source and workflow revision, command/exit, immutable artifacts and independent verdict. Until exercised: hosted CI/native acceptance, forge approval, merge, built ARM64 artifact, release, deployment, actual rollback, voice, isolated restore and elapsed24h soak are NOT_RUN/UNVERIFIED. Retain original54 case dispositions; do not relabel removed mechanisms PASS. Stop when the authorized goal is achieved; route genuinely new work through the manager, not a new scheduler.
