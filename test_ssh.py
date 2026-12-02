"""Manual SSH smoke test. Credentials come ONLY from environment variables.

    CLASRUM_SSH_HOST       (required)
    CLASRUM_SSH_USER       (required)
    CLASRUM_SSH_PASSWORD   (or CLASRUM_SSH_KEY_FILE for key auth)
    CLASRUM_SSH_PORT       (default 22)
    CLASRUM_SSH_KEY_FILE

Never prints secrets.
"""
import os
import sys

import paramiko

HOST = os.environ.get("CLASRUM_SSH_HOST", "").strip()
PORT = int(os.environ.get("CLASRUM_SSH_PORT", "22").strip() or "22")
USER = os.environ.get("CLASRUM_SSH_USER", "").strip()
PASSWORD = os.environ.get("CLASRUM_SSH_PASSWORD") or None
KEY_FILE = os.environ.get("CLASRUM_SSH_KEY_FILE") or None


def main() -> int:
    if not HOST or not USER or (not PASSWORD and not KEY_FILE):
        print(
            "set CLASRUM_SSH_HOST, CLASRUM_SSH_USER and "
            "CLASRUM_SSH_PASSWORD or CLASRUM_SSH_KEY_FILE",
            file=sys.stderr,
        )
        return 2

    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    print(f"Connecting to {USER}@{HOST}:{PORT}...")
    client.connect(HOST, port=PORT, username=USER, password=PASSWORD, key_filename=KEY_FILE, timeout=15)
    print("Connected!")

    stdin, stdout, stderr = client.exec_command("echo HELLO_FROM_VPS && whoami && hostname")
    out = stdout.read().decode()
    err = stderr.read().decode()
    print(f"STDOUT: {out}")
    print(f"STDERR: {err}")

    client.close()
    print("Done.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
