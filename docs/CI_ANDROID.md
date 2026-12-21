# Android CI, artifacts and automated repair

Android APKs are built **only on GitHub-hosted runners**. Nothing in this
repository builds an APK on the VPS or a local development machine.

## Workflows

| workflow | file | purpose |
|---|---|---|
| Android Release | `.github/workflows/android-release.yml` | analyze, test, build the signed release APK, upload the artifact |
| Android Build Repair | `.github/workflows/android-repair.yml` | diagnose a failed release run, ask a coding agent for a fix, validate, then push/PR |
| Flutter Checks & Web | `.github/workflows/flutter.yml` | PR validation + the web bundle (no APK) |
| Backend CI | `.github/workflows/backend.yml` | backend lint, migrations, pytest |
| Secret scanning | `.github/workflows/secret-scanning.yml` | gitleaks |

## Android Release

Triggers:

* push to `main` that touches `app/**` or the workflow itself,
* **Actions → Android Release → Run workflow** (`workflow_dispatch`) with
  optional `api_base_url`, `version_name`, `version_code`.

Steps: checkout → Java 17 (Temurin) → Flutter (stable channel, cached) →
`flutter pub get` → `flutter analyze lib --no-fatal-infos --no-fatal-warnings` →
`flutter test` → version computation → signing configuration → `flutter build
apk --release` with `API_BASE_URL`/Supabase dart-defines → artifact upload →
summary.

APK path inside the run: `app/build/app/outputs/flutter-apk/app-release.apk`.
Artifact name: `clasrum-apk-<versionName>-<versionCode>-<commit sha>`.
Retention: 14 days.

### Required signing secrets

Add under **Settings → Secrets and variables → Actions**:

| secret | value |
|---|---|
| `ANDROID_KEYSTORE_BASE64` | base64 of the release keystore (`base64 -w0 upload-keystore.jks`) |
| `ANDROID_KEYSTORE_PASSWORD` | keystore password |
| `ANDROID_KEY_ALIAS` | key alias |
| `ANDROID_KEY_PASSWORD` | key password |

Without all four, the workflow fails on purpose with an annotation and a
summary. It never uploads a debug-signed APK as a release. Locally the Gradle
configuration keeps debug signing so `flutter run --release` still works.

### Syncing from a local `.env`

For temporary testing you can keep the values in the gitignored `./.env`
(`ANDROID_*`, `CLASRUM_API_BASE_URL`, `CLASRUM_SUPABASE_URL`,
`CLASRUM_SUPABASE_ANON_KEY`) and push them to GitHub with:

```bash
gh auth login
scripts/sync_github_secrets.sh
```

The script sends values over stdin and never prints them. `GROK_LIVE_API_KEY`
is deliberately excluded: the tutor key is backend-only and must never be
bundled into the APK.

Optional app-build secrets: `CLASRUM_API_BASE_URL`, `CLASRUM_SUPABASE_URL`,
`CLASRUM_SUPABASE_ANON_KEY` (secrets override the file values).

Public client configuration lives in `app/ci.env` (API base URL, Supabase URL,
and the anon/publishable key). Those values are designed to ship inside every
client, unlike signing keys, provider API keys or service-role keys, which must
never be committed.

### Downloading an APK

1. Open the repository on GitHub → **Actions** → **Android Release**.
2. Pick a green run.
3. Download the APK from **Artifacts** at the bottom of the run page (the
   `clasrum-apk-…` artifact), or from the run summary.
4. Unzip the artifact; it contains `app-release.apk`.

The summary of every run also lists the status, commit SHA, version and APK
location.

## Android Build Repair

Trigger: `workflow_run` completion of **Android Release** with
`conclusion == failure` on `main`.

The job is deliberately bounded and evidence-driven:

1. **Collect logs** – `gh run view <id> --log-failed` (falls back to full log),
   with credential patterns redacted.
2. **Guards** – skips when the failed commit is no longer in `main`, when two
   `[automated-repair]` commits are already in recent history, when release
   signing secrets are missing, or when no agent is configured. In those cases
   it files/comments a GitHub issue and stops; it never reruns the build blindly.
3. **Diagnose** – extracts the failing lines into `failure-evidence.md` and a
   stable failure fingerprint.
4. **Repair** – installs the official `@opencode/cli` and runs
   `opencode run --standalone --auto --archived --model <model> "<prompt>"`.
   The prompt contains the failure evidence and hard rules (no CI edits, no
   test deletion, no secrets, no unrelated changes).
5. **Validate** – the agent's diff is rejected if it touches `.github/` or
   deletes tests. Then `flutter pub get`, `flutter analyze`, `flutter test` run
   again (and backend `pytest` when backend files changed). An unvalidated fix
   is never pushed.
6. **Publish** – commits as `github-actions[bot]` with an
   `[automated-repair]` marker and pushes to `main`; if that push is rejected
   (branch protection), it pushes a `repair/android-<run>` branch and opens a
   pull request instead. Branch protection is never bypassed. Set
   `REPAIR_DIRECT_PUSH=false` to always use the PR path.
7. Pushing to `main` triggers a new Android Release run; the loop repeats at
   most twice before a blocking issue is filed.

### Enabling the repair agent

Repository **variables**:

| variable | example | purpose |
|---|---|---|
| `REPAIR_MODEL` | `anthropic/claude-sonnet-5-5` | model passed to `opencode run --model` |
| `REPAIR_PROVIDER_ENV` | `ANTHROPIC_API_KEY` | env var name the provider expects |
| `REPAIR_DIRECT_PUSH` | `false` | optional; set `false` to always open a pull request instead of pushing to `main` |

Repository **secret**:

| secret | purpose |
|---|---|
| `REPAIR_PROVIDER_API_KEY` | API key for the configured provider |

`GITHUB_TOKEN` supplies `contents: write`, `pull-requests: write`,
`issues: write` and `actions: read`; no personal access token is required.

The repair agent is **not enabled** in this repository until those values are
provided. The workflow is prepared and will report the missing configuration in
an issue instead of guessing.

### Loop protection

* At most two `[automated-repair]` commits in the last 20 commits.
* Concurrency group per failed SHA.
* A failed validation stops the run; nothing is pushed.
* Signing-secret failures are reported, never "fixed" by an agent.

## Monitoring

* **Actions** tab → each workflow shows status, logs, summary and artifacts.
* Failed Android Release runs are linked from the repair workflow and from
  filed issues.
* Every repair run uploads `repair-diagnostics-<run id>` with `failed.log`,
  `failure-evidence.md`, `agent.log`, repair notes and validation reports.
* Notifications follow your GitHub notification settings for failed workflows
  and created issues.

## Limitations

* The Android Release workflow has not been executed from this development
  environment: it needs GitHub-hosted infrastructure and the signing secrets.
  Do not assume the APK is verified until a green GitHub run exists.
* The repair agent requires a provider API key and a model; it has not been
  executed here. It is a real `opencode run` integration, not a rerun loop.
* Grok API integration is intentionally separate from this Android automation.
