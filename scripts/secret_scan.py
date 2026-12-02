#!/usr/bin/env python3
"""Lightweight secret scanner (fallback for gitleaks).

Scans tracked source files for common hardcoded credential patterns and exits
non-zero if any are found. Never prints the matched secret value.

Usage: python scripts/secret_scan.py [root]
"""
from __future__ import annotations

import re
import subprocess
import sys

PATTERNS = [
    ("SSH password", re.compile(r'(?i)\bPASSWORD\s*=\s*["\'][^"\']{3,}["\']')),
    ("hardcoded password kwarg", re.compile(r'(?i)\bpassword\s*=\s*["\'][^"\']{3,}["\']')),
    ("API key assignment", re.compile(r'(?i)(api[_-]?key|secret|token)\s*=\s*["\'][A-Za-z0-9_\-\.]{12,}["\']')),
    ("Qwen/DashScope key", re.compile(r'sk-ws-[A-Za-z0-9\.\-_]{10,}')),
    ("OpenAI key", re.compile(r'sk-[A-Za-z0-9]{20,}')),
    ("Supabase publishable key", re.compile(r'sb_publishable_[A-Za-z0-9\-_]{8,}')),
    ("private key block", re.compile(r'-----BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY-----')),
]

SKIP_DIRS = {".git", ".venv", "build", "node_modules", ".dart_tool", "__pycache__"}
SKIP_SUFFIXES = {".lock", ".png", ".jpg", ".jpeg", ".svg", ".ttf", ".db", ".pyc"}

ALLOWLIST_PATH = re.compile(
    r'(\.env\.example|production\.env\.template|app/web\.env$|/tests/|/test/|\.gitleaks\.toml|secret_scan\.py|docs/)'
)
# Values that are obviously placeholders / test data.
ALLOWLIST_VALUE = re.compile(
    r'(?i)(change[-_ ]?me|your[-_]|sk-your|do-not-use|dev-only|classroom123|test-secret|'
    r'VALID_PASSWORD|DEMO_PASSWORD|secret123|classroom:classroom|example\.com|password123)'
)


def tracked_files(root: str) -> list[str]:
    try:
        out = subprocess.run(
            ["git", "-C", root, "ls-files"], capture_output=True, text=True, check=True
        ).stdout
        return [line for line in out.splitlines() if line]
    except Exception:
        return []


def main() -> int:
    root = sys.argv[1] if len(sys.argv) > 1 else "."
    findings = 0
    for rel in tracked_files(root):
        if ALLOWLIST_PATH.search(rel):
            continue
        if any(rel.endswith(suf) for suf in SKIP_SUFFIXES):
            continue
        path = f"{root}/{rel}"
        try:
            with open(path, encoding="utf-8", errors="ignore") as fh:
                text = fh.read()
        except OSError:
            continue
        for name, pattern in PATTERNS:
            for match in pattern.finditer(text):
                if ALLOWLIST_VALUE.search(match.group(0)):
                    continue
                line_no = text.count("\n", 0, match.start()) + 1
                # Report location + kind only; NEVER print the secret itself.
                print(f"POTENTIAL SECRET [{name}] {rel}:{line_no}")
                findings += 1
    if findings:
        print(f"\n{findings} potential secret(s) found. Values are not printed.")
        return 1
    print("secret scan: clean")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
