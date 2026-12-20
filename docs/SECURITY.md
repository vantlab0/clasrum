# Security — credential handling and incident response

## Hard rules

- **No secrets in source control.** No SSH passwords, API keys, JWT secrets,
  service keys, or private keys are committed. This applies to code, scripts,
  CI workflows, env templates, docs and commit messages.
- **Credentials come from environment variables or CI secrets.**
  - Deployment scripts read `CLASRUM_SSH_*`, `CLASRUM_JWT_SECRET`,
    `CLASRUM_QWEN_API_KEY`, `CLASRUM_NOTES_API_KEY`, `CLASRUM_BOARD_DIRECTOR_API_KEY`,
    `CLASRUM_SUPABASE_*`, … — never literals.
  - Backend reads `JWT_SECRET`, `QWEN_API_KEY`, `NOTES_API_KEY`,
    `BOARD_DIRECTOR_API_KEY`, `SUPABASE_*`, `DATABASE_URL` from the environment
    (`backend/.env`, never committed; `.env.example` / `production.env.template`
    are value-free templates).
  - GitHub Actions reads `secrets.*`. Flutter receives publishable/anon values
    via `--dart-define`, injected from CI secrets, never committed.
- **Secrets are never logged.** Deploy scripts redact output and never echo
  passwords; remote `.env` files are written with `0600`.
- **Production JWT secret** must be a strong random value (≥32 chars) from the
  environment; the backend refuses to start in production with the dev default.
  Generate with `python -c "import secrets; print(secrets.token_urlsafe(48))"`.
- **Production API origin** defaults to `https://realtime.avelut.xyz`; local
  development overrides with `--dart-define=API_BASE_URL=...`.

## Secret scanning

- GitHub Action `secret-scanning.yml` runs **gitleaks** on push/PR against full
  history with `.gitleaks.toml`.
- `pre-commit` hook (`.pre-commit-config.yaml`): `pre-commit install`.
- Offline fallback `scripts/secret_scan.py` (no value printing, non-zero exit).

## Exposed-credential incident (this audit)

The previous revision committed credentials. **Rotate everything below
immediately; do not reuse them.** Values are intentionally NOT reproduced here.

1. **SSH password** for the deploy user on the VPS → rotate VPS user password,
   switch deploy to SSH key auth (`CLASRUM_SSH_KEY_FILE`), remove password login.
2. **Sudo password** (same VPS account) → rotate; use a dedicated deploy user
   with a narrowly scoped `NOPASSWD` sudoers entry.
3. **Qwen/DashScope API key(s)** used for DRAW/SVG + notes → revoke in the
   provider console and reissue; store only as `QWEN_FLASH_API_KEY` /
   `QWEN_API_KEY` / `NOTES_API_KEY` secrets.
4. **xAI Grok Live Voice API key** → revoke in the xAI console and reissue;
   store only as the server-side `GROK_LIVE_API_KEY`.
5. **Supabase publishable key** → publishable keys are not secrets, but
   re-issue to be safe and inject via CI secrets; never commit. Service-role
   keys must never reach the client; rotate if any service-role key was
   committed.
6. **JWT secret** (`JWT_SECRET`) → set a fresh strong value; this invalidates
   all previously issued tokens. The weak placeholders in committed templates
   were never production values; still rotate.

## Cleaning Git history (owner coordination required)

Secrets remain in **historical commits** in this repository. Removing secrets
from the current tree does **not** remove them from history, and anyone who has
cloned the repo still has them. **Rotation is the real fix** (above).

Before rewriting history, **coordinate with the repository owner and every
contributor**, because rewriting shared `main` requires a force-push and
re-cloning by all, and breaks open PRs. Do **not** rewrite history unilaterally.

Recommended, after rotation, with the owner's approval, on a fresh mirror:

```bash
# 1. Back up. 2. Rotate all exposed secrets first. 3. Filter history.
git clone --mirror git@github.com:vantlab0/clasrum.git clasrum-clean
cd clasrum-clean
git filter-repo --replace-text <(printf 'OLD_SECRET_VALUE==REDACTED\n')  # per leaked value
# then force-push the cleaned mirror (owner action):
#   git push --force-with-lease origin 'refs/heads/*'
```

Alternatively enable GitHub **secret scanning + push protection** so future
pushes containing secrets are blocked at the server side. We have not rewritten
history here because it is destructive and requires owner coordination; it is
listed as an outstanding manual step in the delivery report.
