#!/bin/zsh
# Run an ExtendScript file inside the running After Effects (macOS) and print its result.
#
# usage:  ae_run.sh <script.jsx> [timeout_seconds]
#         AE_ARGS='{"comp":"My Comp"}' ae_run.sh check_comp.jsx      # pass arguments (read with ARGS() in the script)
#         AE_APP="Adobe After Effects 2025" ae_run.sh ...             # force a specific AE version
#
# What it does:
#   1. prepends lib.jsx (RUN wrapper, keyframe/shape/text helpers) so scripts never need #include paths
#   2. escapes every non-ASCII character as \uXXXX (ExtendScript mis-reads UTF-8 files without a BOM)
#   3. runs it with AppleScript DoScriptFile and prints ~/.ae-bridge/out.txt (DoScriptFile returns nothing)
setopt NULL_GLOB
SCRIPT="$1"; TO="${2:-120}"
[ -f "$SCRIPT" ] || { echo "usage: ae_run.sh <script.jsx> [timeout]"; exit 1; }
DIR="$HOME/.ae-bridge"; mkdir -p "$DIR"
LIB="$(cd "$(dirname "$0")" && pwd)/lib.jsx"

APP="${AE_APP:-}"
if [ -z "$APP" ]; then
  for d in "/Applications/Adobe After Effects 20"*; do
    n="$(basename "$d")"
    [ -d "$d/$n.app" ] && APP="$n"      # newest installed version wins (glob is sorted)
  done
fi
[ -z "$APP" ] && { echo "After Effects not found in /Applications (set AE_APP)"; exit 1; }

ARGS_JSON="${AE_ARGS:-}"; [ -z "$ARGS_JSON" ] && ARGS_JSON='{}'
printf '%s' "$ARGS_JSON" > "$DIR/args.json"
python3 - "$LIB" "$SCRIPT" "$DIR/run.jsx" <<'EOF'
import re, sys
lib = open(sys.argv[1], encoding="utf-8").read()
src = open(sys.argv[2], encoding="utf-8").read()
src = re.sub(r'^\s*#include\s+"[^"]*lib\.jsx"\s*$', "", src, flags=re.M)
out = lib + "\n" + src
open(sys.argv[3], "w", encoding="ascii").write("".join(c if ord(c) < 128 else "\\u%04x" % ord(c) for c in out))
EOF

rm -f "$DIR/out.txt"
osascript -e "with timeout of $TO seconds" -e "tell application \"$APP\" to DoScriptFile \"$DIR/run.jsx\"" -e "end timeout" 2>&1 | grep -v '^0$'
if [ -f "$DIR/out.txt" ]; then tr '\r' '\n' < "$DIR/out.txt"; echo; else echo "(no output: the script failed before RUN() or AE is busy/showing a dialog)"; fi
