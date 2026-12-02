#!/usr/bin/env bash
# Build the Flutter web app for its production path on realtime.avelut.xyz.
#
# The app is served from https://realtime.avelut.xyz/clasrum/ — NOT from the
# domain root.  `flutter build web` defaults to <base href="/">, which makes the
# browser request manifest.json, flutter_bootstrap.js, main.dart.js, icons, etc.
# from the domain root (404).  Always pass --base-href /clasrum/ so every asset
# URL resolves under /clasrum/.
set -euo pipefail

BASE_HREF="${WEB_BASE_HREF:-/clasrum/}"
SUPABASE_URL="${SUPABASE_URL:-https://sazpockqjxeuthewdtku.supabase.co}"
SUPABASE_ANON_KEY="${SUPABASE_ANON_KEY:-sb_publishable_08eKb2lUGqluBUsG5Kb4Tg_cL9alEO-}"
API_BASE_URL="${API_BASE_URL:-}"

cd "$(dirname "$0")/../app"

args=(build web --release --base-href "$BASE_HREF")
if [[ -n "$API_BASE_URL" ]]; then
  args+=(--dart-define="API_BASE_URL=$API_BASE_URL")
fi
args+=(--dart-define="SUPABASE_URL=$SUPABASE_URL")
args+=(--dart-define="SUPABASE_ANON_KEY=$SUPABASE_ANON_KEY")

flutter "${args[@]}"

echo "Built build/web with <base href=\"$BASE_HREF\">"
grep -o 'base href="[^"]*"' build/web/index.html | head -1
