"""Basic VPS provisioning for the Clasrum backend (no secrets in source).

Reads everything from the environment. See deploy_vps_full.py for the full
deployment. Secrets are never printed.
"""
from __future__ import annotations

import os
import sys

import paramiko

HOST = os.environ.get("CLASRUM_SSH_HOST", "").strip()
PORT = int(os.environ.get("CLASRUM_SSH_PORT", "22").strip() or "22")
USER = os.environ.get("CLASRUM_SSH_USER", "").strip()
PASSWORD = os.environ.get("CLASRUM_SSH_PASSWORD") or None
KEY_FILE = os.environ.get("CLASRUM_SSH_KEY_FILE") or None
SUDO_PASSWORD = os.environ.get("CLASRUM_SSH_SUDO_PASSWORD") or PASSWORD

DOMAIN = os.environ.get("CLASRUM_DOMAIN", "mingbai.vantlabltd.com").strip()


def _require(name: str, value: str | None) -> str:
    if not value or not value.strip():
        print(f"error: required environment variable {name} is not set", file=sys.stderr)
        sys.exit(2)
    return value.strip()


def ssh_connect() -> paramiko.SSHClient:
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
    return client


def run_cmd(client: paramiko.SSHClient, cmd: str, timeout: int = 120, use_sudo: bool = False):
    full_cmd = f"sudo -S {cmd}" if use_sudo else cmd
    stdin, stdout, stderr = client.exec_command(full_cmd, timeout=timeout, get_pty=True)
    if use_sudo and SUDO_PASSWORD:
        stdin.write(SUDO_PASSWORD + "\n")
        stdin.flush()
    out = stdout.read().decode(errors="replace")
    err = stderr.read().decode(errors="replace")
    return out, err


def main() -> None:
    print(f"Connecting to {USER or '<user>'}@{HOST or '<host>'}:{PORT}...")
    client = ssh_connect()
    print("Connected!")

    try:
        print("\n=== Step 1: System check ===")
        out, _ = run_cmd(client, "whoami && hostname && cat /etc/os-release | head -3")
        print(out.strip())

        print("\n=== Step 2: Configure passwordless sudo ===")
        # Password is piped via stdin, never embedded in the remote command line.
        stdin, stdout, stderr = client.exec_command(
            f"sudo -S bash -c 'echo \"{USER} ALL=(ALL) NOPASSWD:ALL\" > /etc/sudoers.d/{USER}'",
            timeout=30,
            get_pty=True,
        )
        if SUDO_PASSWORD:
            stdin.write(SUDO_PASSWORD + "\n")
            stdin.flush()
        stdout.read()
        stderr.read()
        print("(sudoers entry attempted)")

        print("\n=== Step 3: apt update ===")
        out, _ = run_cmd(client, "apt-get update -y", timeout=180, use_sudo=True)
        print(out.strip()[-300:] if out else "(empty)")

        print("\n=== Step 4: Install packages ===")
        out, _ = run_cmd(
            client,
            "apt-get install -y python3 python3-pip python3-venv git nginx curl",
            timeout=300,
            use_sudo=True,
        )
        print(out.strip()[-300:] if out else "(empty)")

        print("\n=== Step 5: Create deployment directory ===")
        out, _ = run_cmd(client, "mkdir -p /opt/clasrum && chown administrator:administrator /opt/clasrum", use_sudo=True)
        print(out.strip())

        print("\n=== Basic setup complete ===")
        print(f"Server: {USER}@{HOST}:{PORT}")
        print(f"Domain: {DOMAIN}")
        print("Deploy dir: /opt/clasrum")
    finally:
        client.close()


if __name__ == "__main__":
    main()
