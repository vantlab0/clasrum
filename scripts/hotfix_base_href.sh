#!/usr/bin/env bash
# Hotfix an already-deployed Flutter web build whose <base href> points at the
# domain root. Run this on the VPS if you cannot immediately rebuild/redeploy.
#
# Symptom: https://mingbai.vantlabltd.com/clasrum/ loads, but the browser requests
# manifest.json, flutter_bootstrap.js, main.dart.js, icons/... from the domain
# root and gets 404, leaving a blank page.
#
# Usage (on the VPS):
#   sudo WEB_ROOT=/var/www/clasrum-classroom ./hotfix_base_href.sh
set -euo pipefail

if [[ -n "${WEB_ROOT:-}" ]]; then
  WEB_ROOT_CANDIDATES=("$WEB_ROOT")
else
  # Common web roots; auto-detect. (míngbai uses /opt/clasrum/app/build/web.)
  WEB_ROOT_CANDIDATES=(/var/www/clasrum-classroom /opt/clasrum/app/build/web /var/www/html)
fi

INDEX=""
for d in "${WEB_ROOT_CANDIDATES[@]}"; do
  if [[ -f "$d/index.html" ]]; then INDEX="$d/index.html"; break; fi
done

if [[ -z "$INDEX" ]]; then
  echo "ERROR: index.html not found in: ${WEB_ROOT_CANDIDATES[*]}. Set WEB_ROOT to the directory that serves /clasrum/." >&2
  exit 1
fi

echo "Before: $(grep -o 'base href="[^"]*"' "$INDEX" | head -1 || true)"
sed -i -E 's#<base[[:space:]]+href="[^"]*"#<base href="/clasrum/"#' "$INDEX"
echo "After:  $(grep -o 'base href="[^"]*"' "$INDEX" | head -1)"

echo "Verify these return 200 under /clasrum/:"
for f in manifest.json flutter_bootstrap.js main.dart.js favicon.png; do
  printf '  %-24s ' "$f"
  grep -q "$f" "$INDEX" && echo "referenced" || echo "(not referenced by index.html)"
done
