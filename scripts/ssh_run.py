"""Small SSH helper: runs a command on the VPS and prints stdout/stderr.

Usage:
    python scripts/ssh_run.py "command here"
    python scripts/ssh_run.py --sudo "command here"

Credentials come ONLY from environment variables (never hardcoded, never
printed):

    CLASRUM_SSH_HOST       (required)
    CLASRUM_SSH_USER       (required)
    CLASRUM_SSH_PASSWORD   (or CLASRUM_SSH_KEY_FILE for key auth)
    CLASRUM_SSH_PORT       (default 22)
    CLASRUM_SSH_KEY_FILE
    CLASRUM_SSH_SUDO_PASSWORD  (defaults to CLASRUM_SSH_PASSWORD; omit if NOPASSWD)
"""
import os
import sys

import paramiko

HOST = os.environ.get("CLASRUM_SSH_HOST", "").strip()
PORT = int(os.environ.get("CLASRUM_SSH_PORT", "22").strip() or "22")
USER = os.environ.get("CLASRUM_SSH_USER", "").strip()
PASSWORD = os.environ.get("CLASRUM_SSH_PASSWORD") or None
KEY_FILE = os.environ.get("CLASRUM_SSH_KEY_FILE") or None
SUDO_PASSWORD = os.environ.get("CLASRUM_SSH_SUDO_PASSWORD") or PASSWORD


def _require(name: str, value: str | None) -> str:
    if not value or not value.strip():
        print(f"error: required environment variable {name} is not set", file=sys.stderr)
        sys.exit(2)
    return value.strip()


def main() -> int:
    args = sys.argv[1:]
    use_sudo = False
    if args and args[0] == "--sudo":
        use_sudo = True
        args = args[1:]
    if len(args) == 1 and args[0].startswith("@"):
        with open(args[0][1:], "r", encoding="utf-8") as f:
            cmd = f.read()
    else:
        cmd = " ".join(args)

    if not PASSWORD and not KEY_FILE:
        print("error: set CLASRUM_SSH_PASSWORD or CLASRUM_SSH_KEY_FILE", file=sys.stderr)
        return 2

    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(
        _require("CLASRUM_SSH_HOST", HOST),
        port=PORT,
        username=_require("CLASRUM_SSH_USER", USER),
        password=PASSWORD,
        key_filename=KEY_FILE,
        timeout=30,
    )

    try:
        if use_sudo:
            full = f"sudo -S -p '' bash -c {quote(cmd)}"
        else:
            full = cmd
        stdin, stdout, stderr = client.exec_command(
            full, timeout=int(os.environ.get("SSH_TIMEOUT", "300"))
        )
        if use_sudo and SUDO_PASSWORD:
            stdin.write(SUDO_PASSWORD + "\n")
            stdin.flush()
        out = stdout.read().decode(errors="replace")
        err = stderr.read().decode(errors="replace")
        code = stdout.channel.recv_exit_status()
        sys.stdout.buffer.write(out.encode("utf-8", errors="replace"))
        sys.stdout.flush()
        if err.strip():
            sys.stderr.buffer.write(("\n[stderr]\n" + err).encode("utf-8", errors="replace"))
            sys.stderr.flush()
        return code
    finally:
        client.close()


def quote(s: str) -> str:
    return "'" + s.replace("'", "'\\''") + "'"


if __name__ == "__main__":
    raise SystemExit(main())
