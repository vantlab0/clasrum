#!/usr/bin/env bash
# Push the APK-relevant values from a local .env into GitHub Actions secrets.
#
#   scripts/sync_github_secrets.sh            # uses ./.env
#   ENV_FILE=other.env scripts/sync_github_secrets.sh
#
# Requires an authenticated `gh` CLI (gh auth login) with admin/write access to
# the repository secrets. Values are sent over stdin and never printed.
# GROK_LIVE_API_KEY is intentionally NOT synced: the tutor key is backend-only
# and must never be embedded in the Flutter APK.
set -euo pipefail

cd "$(dirname "$0")/.."
ENV_FILE="${ENV_FILE:-.env}"

if [ ! -f "$ENV_FILE" ]; then
  echo "error: $ENV_FILE not found" >&2
  exit 1
fi
if ! command -v gh >/dev/null 2>&1; then
  echo "error: the GitHub CLI (gh) is required" >&2
  exit 1
fi

read_value() {
  sed -n "s/^$1=//p" "$ENV_FILE" | head -1
}

keys=(
  ANDROID_KEYSTORE_BASE64
  ANDROID_KEYSTORE_PASSWORD
  ANDROID_KEY_ALIAS
  ANDROID_KEY_PASSWORD
  CLASRUM_API_BASE_URL
  CLASRUM_SUPABASE_URL
  CLASRUM_SUPABASE_ANON_KEY
)

for key in "${keys[@]}"; do
  value="$(read_value "$key")"
  if [ -z "$value" ]; then
    echo "skip $key (empty in $ENV_FILE)"
    continue
  fi
  printf '%s' "$value" | gh secret set "$key"
  echo "set $key"
done

echo "done: Android Release can use these secrets."
