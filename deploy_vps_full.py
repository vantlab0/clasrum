"""Full deployment of the Clasrum backend to a VPS.

Security model
--------------
NO credentials are stored in this file. Everything sensitive is read from the
process environment (locally) or GitHub Actions Secrets (in CI):

Required SSH:
    CLASRUM_SSH_HOST            VPS hostname or IP
    CLASRUM_SSH_USER            SSH user (e.g. administrator)
    CLASRUM_SSH_PASSWORD        SSH password (omit to use key auth)
  optional SSH:
    CLASRUM_SSH_PORT            default 22
    CLASRUM_SSH_KEY_FILE        path to private key (preferred over password)
    CLASRUM_SSH_SUDO_PASSWORD   sudo password (defaults to SSH password; omit if NOPASSWD)

Required application secrets written to the remote .env (never logged):
    CLASRUM_JWT_SECRET          strong random string (>=32 chars). REQUIRED.
  optional application secrets (fall back to QWEN_API_KEY / honest empties):
    CLASRUM_QWEN_API_KEY
    CLASRUM_NOTES_API_KEY
    CLASRUM_BOARD_DIRECTOR_API_KEY
    CLASRUM_QWEN_REALTIME_URL
    CLASRUM_DOMAIN              public domain for nginx, e.g. mingbai.vantlabltd.com
    CLASRUM_DATABASE_URL        full DSN; defaults to a SQLite file on the VPS

A pre-created remote .env is preferred: set CLASRUM_REMOTE_ENV_PATH to point at
an existing file and this script will not overwrite it.
"""
from __future__ import annotations

import os
import sys
import time

import paramiko

# --------------------------------------------------------------------------
# configuration from environment ONLY — never hardcode secrets in this file.
# --------------------------------------------------------------------------

HOST = os.environ.get("CLASRUM_SSH_HOST", "").strip()
PORT = int(os.environ.get("CLASRUM_SSH_PORT", "22").strip() or "22")
USER = os.environ.get("CLASRUM_SSH_USER", "").strip()
PASSWORD = os.environ.get("CLASRUM_SSH_PASSWORD") or None
KEY_FILE = os.environ.get("CLASRUM_SSH_KEY_FILE") or None
SUDO_PASSWORD = os.environ.get("CLASRUM_SSH_SUDO_PASSWORD") or PASSWORD

DOMAIN = os.environ.get("CLASRUM_DOMAIN", "mingbai.vantlabltd.com").strip()
REMOTE_ENV_PATH = os.environ.get("CLASRUM_REMOTE_ENV_PATH", "").strip()

LOCAL_BACKEND = os.path.join(os.getcwd(), "backend")

REMOTE_DIR = "/opt/clasrum/backend"


def _require(name: str, value: str | None) -> str:
    if not value or not value.strip():
        print(f"error: required environment variable {name} is not set", file=sys.stderr)
        sys.exit(2)
    return value.strip()


def ssh_connect() -> paramiko.SSHClient:
    host = _require("CLASRUM_SSH_HOST", HOST)
    user = _require("CLASRUM_SSH_USER", USER)
    if not PASSWORD and not KEY_FILE:
        print(
            "error: set CLASRUM_SSH_PASSWORD or CLASRUM_SSH_KEY_FILE",
            file=sys.stderr,
        )
        sys.exit(2)
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(
        host,
        port=PORT,
        username=user,
        password=PASSWORD,
        key_filename=KEY_FILE,
        timeout=30,
    )
    return client


def run_sudo(client: paramiko.SSHClient, cmd: str, timeout: int = 120):
    """Run a command with sudo, feeding the sudo password via stdin (not argv)."""
    full_cmd = f"sudo -S bash -c '{cmd}'"
    stdin, stdout, stderr = client.exec_command(full_cmd, timeout=timeout, get_pty=True)
    if SUDO_PASSWORD:
        stdin.write(SUDO_PASSWORD + "\n")
        stdin.flush()
    out = stdout.read().decode(errors="replace")
    err = stderr.read().decode(errors="replace")
    return out, err


def run_cmd(client: paramiko.SSHClient, cmd: str, timeout: int = 120):
    stdin, stdout, stderr = client.exec_command(cmd, timeout=timeout, get_pty=True)
    out = stdout.read().decode(errors="replace")
    err = stderr.read().decode(errors="replace")
    return out, err


def sftp_put_dir(sftp, local_dir: str, remote_dir: str) -> None:
    """Recursively upload a directory via SFTP."""
    for item in os.listdir(local_dir):
        local_path = os.path.join(local_dir, item)
        remote_path = remote_dir.rstrip("/") + "/" + item
        if os.path.isfile(local_path):
            if item.endswith(".pyc") or "__pycache__" in local_path or item.endswith(".db"):
                continue
            if item == ".env":
                continue  # never ship local secrets
            sftp.put(local_path, remote_path)
        elif os.path.isdir(local_path):
            if item in {".venv", "__pycache__", ".git", "node_modules"}:
                continue
            try:
                sftp.mkdir(remote_path)
            except IOError:
                pass
            sftp_put_dir(sftp, local_path, remote_path)


def build_remote_env() -> str:
    """Render remote .env from environment variables. Secrets are never printed."""
    jwt_secret = _require("CLASRUM_JWT_SECRET", os.environ.get("CLASRUM_JWT_SECRET"))
    if len(jwt_secret) < 32:
        print("error: CLASRUM_JWT_SECRET must be at least 32 characters", file=sys.stderr)
        sys.exit(2)

    qwen_key = os.environ.get("CLASRUM_QWEN_API_KEY", "").strip()
    notes_key = os.environ.get("CLASRUM_NOTES_API_KEY", "").strip() or qwen_key
    director_key = os.environ.get("CLASRUM_BOARD_DIRECTOR_API_KEY", "").strip() or notes_key
    realtime_url = os.environ.get(
        "CLASRUM_QWEN_REALTIME_URL",
        "wss://dashscope-intl.aliyuncs.com/api-ws/v1/realtime",
    ).strip()
    database_url = os.environ.get(
        "CLASRUM_DATABASE_URL",
        f"sqlite+aiosqlite:///{REMOTE_DIR}/data/prod.db",
    ).strip()

    # Values are quoted; nothing here is echoed to stdout/stderr.
    lines = [
        'APP_NAME="Clasrum"',
        "ENVIRONMENT=production",
        "DEBUG=false",
        f"DATABASE_URL={database_url}",
        "DB_ECHO=false",
        f"JWT_SECRET={jwt_secret}",
        "JWT_EXPIRES_MINUTES=20160",
        f"CORS_ORIGINS=https://{DOMAIN}",
        f"QWEN_API_KEY={qwen_key}",
        f"QWEN_REALTIME_URL={realtime_url}",
        "QWEN_MODEL=qwen3.8-omni-flash-realtime",
        "QWEN_VOICE=Andre",
        "QWEN_INPUT_SAMPLE_RATE=16000",
        "QWEN_OUTPUT_SAMPLE_RATE=24000",
        "QWEN_TURN_DETECTION=semantic_vad_ec",
        "QWEN_VAD_SILENCE_MS=900",
        "NOTES_MODEL=qwen3.7-flash",
        "NOTES_BASE_URL=https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
        f"NOTES_API_KEY={notes_key}",
        "BOARD_DIRECTOR_MODEL=qwen3.7-flash",
        "BOARD_DIRECTOR_BASE_URL=https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
        "BOARD_DIRECTOR_TIMEOUT_SECONDS=90",
        f"BOARD_DIRECTOR_API_KEY={director_key}",
        "BOARD_SNAPSHOT_INTERVAL_EVENTS=40",
        "BOARD_SNAPSHOT_KEEP=5",
    ]
    return "\n".join(lines) + "\n"


def main() -> None:
    print(f"Connecting to {USER or '<user>'}@{HOST or '<host>'}:{PORT}...")
    client = ssh_connect()
    print("Connected!")

    try:
        print("\n=== Step 1: Deploy directory ===")
        out, err = run_sudo(client, f"mkdir -p {REMOTE_DIR} && chown -R {USER}:{USER} /opt/clasrum")
        if out.strip():
            print(out.strip()[-200:])

        print("\n=== Step 2: Upload backend code ===")
        sftp = client.open_sftp()
        sftp_put_dir(sftp, LOCAL_BACKEND, REMOTE_DIR)
        sftp.close()
        print("Upload complete.")

        print("\n=== Step 3: Python venv + dependencies ===")
        out, err = run_cmd(
            client,
            f"cd {REMOTE_DIR} && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt",
            timeout=300,
        )
        print((out.strip()[-500:] if out else "(empty)"))

        print("\n=== Step 4: Write .env (secrets NOT logged) ===")
        if REMOTE_ENV_PATH:
            print(f"Using pre-existing remote env file {REMOTE_ENV_PATH}; not overwriting.")
        else:
            env_content = build_remote_env()
            sftp = client.open_sftp()
            with sftp.file(f"{REMOTE_DIR}/.env", "w") as f:
                f.write(env_content)
            sftp.chmod(f"{REMOTE_DIR}/.env", 0o600)
            sftp.close()
            print(".env written with mode 0600.")

        print("\n=== Step 5: Database migrations ===")
        out, err = run_cmd(client, f"cd {REMOTE_DIR} && .venv/bin/python -m alembic upgrade head", timeout=120)
        print((out.strip()[-500:] if out else "(empty)"))

        print("\n=== Step 6: systemd service ===")
        service_content = f"""[Unit]
Description=Clasrum Backend
After=network.target

[Service]
Type=simple
User={USER}
WorkingDirectory={REMOTE_DIR}
Environment=PYTHONUNBUFFERED=1
EnvironmentFile={REMOTE_ENV_PATH or REMOTE_DIR + '/.env'}
ExecStart={REMOTE_DIR}/.venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port 8000
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
"""
        sftp = client.open_sftp()
        with sftp.file("/tmp/clasrum.service", "w") as f:
            f.write(service_content)
        sftp.close()
        out, err = run_sudo(
            client,
            "cp /tmp/clasrum.service /etc/systemd/system/clasrum.service && "
            "systemctl daemon-reload && systemctl enable clasrum && systemctl start clasrum",
        )

        print("\n=== Step 7: nginx ===")
        nginx_content = f"""server {{
    listen 80;
    server_name {DOMAIN};
    client_max_body_size 64M;

    location = /clasrum {{ return 301 /clasrum/; }}
    location /clasrum/ {{
        alias /var/www/clasrum/;
        index index.html;
        try_files $uri $uri/ /clasrum/index.html;
        add_header Cache-Control "no-cache";
    }}

    location / {{
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_read_timeout 86400s;
        proxy_send_timeout 86400s;
    }}
}}
"""
        sftp = client.open_sftp()
        with sftp.file("/tmp/clasrum-nginx", "w") as f:
            f.write(nginx_content)
        sftp.close()
        run_sudo(
            client,
            "cp /tmp/clasrum-nginx /etc/nginx/sites-available/clasrum && "
            "ln -sf /etc/nginx/sites-available/clasrum /etc/nginx/sites-enabled/clasrum && "
            "nginx -t && systemctl restart nginx",
        )

        print("\n=== Step 8: Verify backend ===")
        time.sleep(3)
        out, err = run_cmd(client, "curl -s http://localhost:8000/healthz", timeout=30)
        print(f"Health check: {out.strip()[:200]}")

        print("\n=== DEPLOYMENT COMPLETE ===")
        print(f"Backend running at: https://{DOMAIN}")
    finally:
        client.close()


if __name__ == "__main__":
    main()
