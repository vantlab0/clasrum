#!/bin/zsh
# First-time setup / connection check: can Claude drive After Effects on this Mac?
# No plugin or MCP server is needed: Claude writes ExtendScript and macOS runs it inside the open AE.
# usage: ae_connect.sh        (run with After Effects open; prints what is OK and exactly what to switch on)
setopt NULL_GLOB
S="$(cd "$(dirname "$0")" && pwd)"
FAIL=0
ok()   { echo "OK    $1"; }
bad()  { echo "FIX   $1"; FAIL=1; }
note() { echo "NOTE  $1"; }

# 1. platform
[ "$(uname)" = "Darwin" ] || { bad "macOS only: the bridge uses AppleScript (on Windows use AfterFX.exe -r script.jsx instead)"; exit 1; }

# 2. After Effects installed
APP="${AE_APP:-}"
if [ -z "$APP" ]; then
  for d in "/Applications/Adobe After Effects 20"*; do n="$(basename "$d")"; [ -d "$d/$n.app" ] && APP="$n"; done
fi
if [ -z "$APP" ]; then bad "After Effects not found in /Applications (install it, or set AE_APP=\"Adobe After Effects 20xx\")"; exit 1; fi
ok "found $APP"

# 3. AE preference: scripts may write files (the bridge reads results from a file)
PREFS=""
for d in "$HOME/Library/Preferences/Adobe/After Effects/"[0-9]*; do
  f="$d/Adobe After Effects $(basename "$d") Prefs.txt"; [ -f "$f" ] && PREFS="$f"
done
if [ -n "$PREFS" ]; then
  v=$(tr '\r' '\n' < "$PREFS" | grep 'Pref_SCRIPTING_FILE_NETWORK_SECURITY' | sed -E 's/.*= *"?([0-9]+)"?.*/\1/')
  if [ "$v" = "1" ] || [ "$v" = "01" ]; then ok "AE setting 'Allow Scripts to Write Files and Access Network' is on"
  else bad "In After Effects: Settings (Preferences) > Scripting & Expressions > tick 'Allow Scripts to Write Files and Access Network'"; fi
else
  note "AE prefs file not found (AE never launched?). Make sure 'Allow Scripts to Write Files and Access Network' is ticked in Settings > Scripting & Expressions"
fi

# 4. AE running
running=$(osascript -e "application \"$APP\" is running" 2>/dev/null)
if [ "$running" != "true" ]; then
  bad "After Effects is not running: open it (any project) and run this check again"
else
  ok "After Effects is running"
  # 5. live test: macOS asks once to let this app control After Effects (Automation permission)
  note "running a test script in AE (if macOS asks to allow control of After Effects, click OK)"
  T="$HOME/.ae-bridge/connect_test.jsx"; mkdir -p "$HOME/.ae-bridge"
  cat > "$T" <<'EOF'
RUN(function () {
  var n = 0; for (var k = 1; k <= app.project.numItems; k++) if (app.project.item(k) instanceof CompItem) n++;
  return "AE " + app.version + " | project: " + (app.project.file ? File.decode(app.project.file.name) : "untitled") + " | comps: " + n;
});
EOF
  out=$("$S/ae_run.sh" "$T" 60 2>&1)
  if echo "$out" | grep -q "^AE "; then ok "live test: $(echo "$out" | grep '^AE ')"
  elif echo "$out" | grep -qi -- "-1743\|not authorized\|not allowed"; then
    bad "macOS blocked the control: System Settings > Privacy & Security > Automation > enable 'Adobe After Effects' under the app running Claude (Terminal / iTerm / Claude / VS Code), then run again"
  elif echo "$out" | grep -q "no output"; then
    bad "AE ran nothing or couldn't write the result: tick 'Allow Scripts to Write Files and Access Network', close any open dialog in AE, and run again"
  else bad "unexpected result: $out"; fi
fi

# 6. tools for previews and frame checks
command -v ffmpeg >/dev/null && command -v ffprobe >/dev/null && ok "ffmpeg found" || bad "ffmpeg missing: brew install ffmpeg (needed to read renders)"
VENV="$HOME/.ae-bridge/venv"
if [ -x "$VENV/bin/python" ] && "$VENV/bin/python" -c "import numpy, PIL" 2>/dev/null; then ok "python venv with numpy + pillow: $VENV/bin/python"
elif python3 -c "import numpy, PIL" 2>/dev/null; then ok "python3 + numpy + pillow"
elif command -v python3 >/dev/null; then
  bad "python packages for frame checks missing. Create a private venv (no system changes): python3 -m venv $VENV && $VENV/bin/pip install numpy pillow"
else bad "python3 missing (xcode-select --install), then: python3 -m venv $VENV && $VENV/bin/pip install numpy pillow"; fi

echo
[ $FAIL = 0 ] && echo "READY: Claude can build in After Effects." || echo "Fix the FIX lines above, then run again."
exit $FAIL
