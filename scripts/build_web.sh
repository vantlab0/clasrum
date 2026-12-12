#!/usr/bin/env bash
# Build the Flutter web app for its production path on mingbai.vantlabltd.com.
#
# The app is served from https://mingbai.vantlabltd.com/clasrum/ — NOT from the
# domain root.  `flutter build web` defaults to <base href="/">, which makes the
# browser request manifest.json, flutter_bootstrap.js, main.dart.js, icons, etc.
# from the domain root (404).  Always pass --base-href /clasrum/ so every asset
# URL resolves under /clasrum/.
set -euo pipefail

BASE_HREF="${WEB_BASE_HREF:-/clasrum/}"
SUPABASE_URL="${SUPABASE_URL:-}"
SUPABASE_ANON_KEY="${SUPABASE_ANON_KEY:-}"
API_BASE_URL="${API_BASE_URL:-https://mingbai.vantlabltd.com}"

cd "$(dirname "$0")/../app"

args=(build web --release --no-wasm-dry-run --base-href "$BASE_HREF")
if [[ -n "$API_BASE_URL" ]]; then
  args+=(--dart-define="API_BASE_URL=$API_BASE_URL")
fi
args+=(--dart-define="SUPABASE_URL=$SUPABASE_URL")
args+=(--dart-define="SUPABASE_ANON_KEY=$SUPABASE_ANON_KEY")

flutter "${args[@]}"

echo "Built build/web with <base href=\"$BASE_HREF\">"
grep -o 'base href="[^"]*"' build/web/index.html | head -1
