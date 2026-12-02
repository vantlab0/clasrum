"""Upload one local file to the VPS over SFTP.

Usage: python scripts/upload_one.py <local> <remote>

Credentials come ONLY from environment variables:

    CLASRUM_SSH_HOST       (required)
    CLASRUM_SSH_USER       (required)
    CLASRUM_SSH_PASSWORD   (or CLASRUM_SSH_KEY_FILE for key auth)
    CLASRUM_SSH_PORT       (default 22)
    CLASRUM_SSH_KEY_FILE
"""
import os
import sys

import paramiko

HOST = os.environ.get("CLASRUM_SSH_HOST", "").strip()
PORT = int(os.environ.get("CLASRUM_SSH_PORT", "22").strip() or "22")
USER = os.environ.get("CLASRUM_SSH_USER", "").strip()
PASSWORD = os.environ.get("CLASRUM_SSH_PASSWORD") or None
KEY_FILE = os.environ.get("CLASRUM_SSH_KEY_FILE") or None


def _require(name: str, value: str | None) -> str:
    if not value or not value.strip():
        print(f"error: required environment variable {name} is not set", file=sys.stderr)
        sys.exit(2)
    return value.strip()


def main() -> None:
    if not PASSWORD and not KEY_FILE:
        print("error: set CLASRUM_SSH_PASSWORD or CLASRUM_SSH_KEY_FILE", file=sys.stderr)
        sys.exit(2)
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
        sftp = client.open_sftp()
        sftp.put(sys.argv[1], sys.argv[2])
        print(f"uploaded {sys.argv[1]} -> {sys.argv[2]}")
    finally:
        client.close()


if __name__ == "__main__":
    main()
