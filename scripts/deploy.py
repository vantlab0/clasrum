"""Deploy the AI Personal Classroom backend and Flutter web app to the VPS.

Idempotent-ish: safe to re-run. Uploads snapshots of ./backend and ./app, sets up
a Python 3.12 virtualenv with uv, runs Alembic, installs a systemd service,
builds the Flutter web app for /clasrum/, and configures nginx for
mingbai.vantlabltd.com so the backend, Flutter classroom, and existing Node realtime
proxy can coexist.
"""
from __future__ import annotations

import io
import os
import secrets
import sys
import tarfile
import time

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

DOMAIN = "mingbai.vantlabltd.com"
REMOTE_ROOT = "/opt/clasrum"
REMOTE_BACKEND = REMOTE_ROOT + "/backend"
REMOTE_DATA = REMOTE_ROOT + "/data"
REMOTE_WEB = "/var/www/clasrum-classroom"
UPLOAD_TMP = "/tmp/clasrum-backend.tar.gz"
UPLOAD_WEB_TMP = "/tmp/clasrum-app.tar.gz"

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOCAL_BACKEND = os.path.join(REPO_ROOT, "backend")
LOCAL_APP = os.path.join(REPO_ROOT, "app")

EXCLUDES = {".venv", "__pycache__", ".pytest_cache", ".git", "node_modules", "data"}
WEB_EXCLUDES = {
    ".dart_tool",
    ".git",
    ".idea",
    ".vscode",
    "build",
    "android",
    "ios",
    "linux",
    "macos",
    "windows",
    "test",
}


def connect() -> paramiko.SSHClient:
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


def run(client, cmd: str, *, sudo: bool = False, timeout: int = 600, check: bool = True) -> str:
    if sudo:
        cmd = "sudo -S -p '' bash -lc " + shquote(cmd)
    stdin, stdout, stderr = client.exec_command(cmd, timeout=timeout)
    if sudo and SUDO_PASSWORD:
        stdin.write(SUDO_PASSWORD + "\n")
        stdin.flush()
    out = stdout.read().decode("utf-8", "replace")
    err = stderr.read().decode("utf-8", "replace")
    code = stdout.channel.recv_exit_status()
    if check and code != 0:
        raise RuntimeError(f"command failed ({code}): {cmd}\n--- stdout ---\n{out}\n--- stderr ---\n{err}")
    return out + (("\n[stderr]\n" + err) if err.strip() else "")


def shquote(s: str) -> str:
    return "'" + s.replace("'", "'\\''") + "'"


def make_tarball(local_dir: str, excludes: set[str], *, skip_suffixes: tuple[str, ...] = ()) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for root, dirs, files in os.walk(local_dir):
            dirs[:] = [d for d in dirs if d not in excludes]
            for name in files:
                if skip_suffixes and name.endswith(skip_suffixes):
                    continue
                path = os.path.join(root, name)
                arcname = os.path.relpath(path, local_dir).replace("\\", "/")
                tar.add(path, arcname=arcname)
    data = buf.getvalue()
    print(f"  tarball: {len(data) / 1024:.1f} KiB")
    return data


def read_remote(sftp: paramiko.SFTPClient, path: str) -> str | None:
    try:
        with sftp.file(path, "r") as f:
            return f.read().decode("utf-8", "replace")
    except IOError:
        return None


def main() -> int:
    print(f"==> Connecting to {USER}@{HOST}:{PORT}")
    client = connect()
    print("    connected")

    try:
        print("==> Preparing directories")
        run(client, f"mkdir -p {REMOTE_BACKEND} {REMOTE_DATA} && chown -R {USER}:{USER} {REMOTE_ROOT}", sudo=True)

        print("==> Uploading backend snapshot")
        payload = make_tarball(LOCAL_BACKEND, EXCLUDES, skip_suffixes=(".pyc", ".db", ".db-wal", ".db-shm"))
        sftp = client.open_sftp()
        with sftp.file(UPLOAD_TMP, "w") as f:
            f.write(payload)
        run(client, f"tar -xzf {UPLOAD_TMP} -C {REMOTE_BACKEND} && rm -f {UPLOAD_TMP}")
        print("    extracted")

        print("==> Installing Python 3.12 (uv) + dependencies")
        out = run(client, "test -x ~/.local/bin/uv && echo OK || echo MISSING")
        if "MISSING" in out:
            run(client, "curl -LsSf https://astral.sh/uv/install.sh | sh", timeout=600)
        run(client, "~/.local/bin/uv python install 3.12", timeout=900)
        current = run(
            client,
            f"test -x {REMOTE_BACKEND}/.venv/bin/python "
            f"&& {REMOTE_BACKEND}/.venv/bin/python -V || echo none",
        ).strip().splitlines()[-1]
        if "3.12" not in current:
            run(client, f"cd {REMOTE_BACKEND} && rm -rf .venv && ~/.local/bin/uv venv --python 3.12 .venv", timeout=300)
        run(
            client,
            f"cd {REMOTE_BACKEND} && ~/.local/bin/uv pip install --python .venv/bin/python -r requirements.txt",
            timeout=1800,
        )
        print("    dependencies installed")

        print("==> Writing production .env")
        existing_env = read_remote(sftp, REMOTE_BACKEND + "/.env")
        jwt_secret = None
        if existing_env:
            for line in existing_env.splitlines():
                if line.startswith("JWT_SECRET="):
                    jwt_secret = line.split("=", 1)[1].strip()
        # JWT secret: environment first, then preserve remote, else generate strong.
        jwt_secret = (os.environ.get("CLASRUM_JWT_SECRET") or "").strip() or jwt_secret or secrets.token_hex(32)
        # No secrets are hardcoded; everything sensitive comes from the environment.
        qwen_api_key = os.environ.get("CLASRUM_QWEN_API_KEY", "").strip()
        notes_api_key = os.environ.get("CLASRUM_NOTES_API_KEY", "").strip() or qwen_api_key
        qwen_flash_base_url = os.environ.get(
            "CLASRUM_QWEN_FLASH_BASE_URL",
            "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
        ).strip()
        notes_base_url = os.environ.get(
            "CLASRUM_NOTES_BASE_URL",
            qwen_flash_base_url,
        ).strip()
        qwen_realtime_api_key = os.environ.get("CLASRUM_QWEN_REALTIME_API_KEY", "").strip() or qwen_api_key
        qwen_realtime_base_url = os.environ.get("CLASRUM_QWEN_REALTIME_BASE_URL", "").strip()
        qwen_realtime_model = os.environ.get("CLASRUM_QWEN_REALTIME_MODEL", "qwen-audio-3.1-realtime-flash").strip()
        qwen_realtime_voice = os.environ.get("CLASRUM_QWEN_REALTIME_VOICE", "Eric_v3.1").strip()
        qwen_realtime_turn_detection = os.environ.get("CLASRUM_QWEN_REALTIME_TURN_DETECTION", "smart_turn_v2").strip()
        grok_live_api_key = os.environ.get("CLASRUM_GROK_LIVE_API_KEY", "").strip()
        grok_live_model = os.environ.get(
            "CLASRUM_GROK_LIVE_MODEL", "grok-voice-latest"
        ).strip()
        grok_live_voice = os.environ.get("CLASRUM_GROK_LIVE_VOICE", "Zagan").strip()
        supabase_url = os.environ.get("CLASRUM_SUPABASE_URL", "").strip()
        env_content = f"""# Managed by scripts/deploy.py — production settings
APP_NAME=míngbai
ENVIRONMENT=production
DEBUG=false
API_PREFIX=/api/v1

DATABASE_URL=sqlite+aiosqlite:///{REMOTE_DATA}/prod.db
DB_ECHO=false

JWT_SECRET={jwt_secret}
JWT_EXPIRES_MINUTES=20160
CORS_ORIGINS=["*"]

SUPABASE_URL={supabase_url}
SUPABASE_JWT_AUDIENCE=authenticated

# --- Qwen 3.7 Flash: SVG illustration authoring only -------------------
QWEN_API_KEY={qwen_api_key}
QWEN_FLASH_MODEL=qwen3.7-flash
QWEN_FLASH_BASE_URL={qwen_flash_base_url}
QWEN_FLASH_API_KEY={qwen_api_key}
QWEN_FLASH_TIMEOUT_SECONDS=120
QWEN_FLASH_MAX_RETRIES=2
QWEN_FLASH_MAX_CONCURRENCY=4

# --- Qwen Audio 3.1 Realtime: speech-to-speech tutor -------------------
QWEN_REALTIME_API_KEY={qwen_realtime_api_key}
QWEN_REALTIME_BASE_URL={qwen_realtime_base_url}
QWEN_REALTIME_MODEL={qwen_realtime_model}
QWEN_REALTIME_VOICE={qwen_realtime_voice}
QWEN_REALTIME_TURN_DETECTION={qwen_realtime_turn_detection}
QWEN_REALTIME_INPUT_SAMPLE_RATE=16000
QWEN_REALTIME_OUTPUT_SAMPLE_RATE=24000
QWEN_REALTIME_CONNECT_TIMEOUT_SECONDS=25
QWEN_REALTIME_HANDSHAKE_TIMEOUT_SECONDS=20
QWEN_REALTIME_MAX_RECONNECT_ATTEMPTS=3

# --- Grok Live Voice: legacy fallback ----------------------------------
GROK_LIVE_API_KEY={grok_live_api_key}
GROK_LIVE_BASE_URL=wss://api.x.ai/v1/realtime
GROK_LIVE_MODEL={grok_live_model}
GROK_LIVE_VOICE={grok_live_voice}
GROK_LIVE_REASONING_EFFORT=high
GROK_LIVE_INPUT_SAMPLE_RATE=16000
GROK_LIVE_OUTPUT_SAMPLE_RATE=24000
GROK_LIVE_VAD_SILENCE_MS=800
GROK_LIVE_VAD_THRESHOLD=0.5
GROK_LIVE_MAX_RECONNECT_ATTEMPTS=3
GROK_LIVE_RESUMPTION=true

# --- DRAW --------------------------------------------------------------
DRAWING_MAX_CONCURRENCY=2
DRAWING_TIMEOUT_SECONDS=120
DRAWING_MAX_CORRECTION_ATTEMPTS=1
DRAWING_CACHE_SIZE=64

NOTES_MODEL=qwen3.7-flash
NOTES_BASE_URL={notes_base_url}
NOTES_API_KEY={notes_api_key}

BOARD_SNAPSHOT_INTERVAL_EVENTS=40
BOARD_SNAPSHOT_KEEP=5
"""
        with sftp.file(REMOTE_BACKEND + "/.env", "w") as f:
            f.write(env_content)
        run(client, f"chmod 600 {REMOTE_BACKEND}/.env")

        print("==> Running database migrations")
        out = run(client, f"cd {REMOTE_BACKEND} && .venv/bin/python -m alembic upgrade head", timeout=300)
        print("    " + out.strip().splitlines()[-1] if out.strip() else "    done")

        print("==> Building and deploying Flutter web (/clasrum/)")
        run(client, f"mkdir -p {REMOTE_WEB} /opt/clasrum/app-src", sudo=True)
        run(client, "chown -R {user}:{user} /opt/clasrum/app-src".format(user=USER), sudo=True)
        web_payload = make_tarball(LOCAL_APP, WEB_EXCLUDES)
        with sftp.file(UPLOAD_WEB_TMP, "w") as f:
            f.write(web_payload)
        run(client, f"rm -rf /opt/clasrum/app-src/* && tar -xzf {UPLOAD_WEB_TMP} -C /opt/clasrum/app-src && rm -f {UPLOAD_WEB_TMP}")
        flutter_bin = run(
            client,
            "test -x /snap/bin/flutter && echo /snap/bin/flutter "
            "|| (command -v flutter >/dev/null 2>&1 && command -v flutter) "
            "|| echo MISSING",
            check=False,
        ).strip().splitlines()[-1]
        if flutter_bin == "MISSING":
            raise RuntimeError("Flutter is not installed on the VPS; cannot build web app")
        run(client, f"cd /opt/clasrum/app-src && {flutter_bin} pub get", timeout=900)
        supabase_url = os.environ.get("CLASRUM_SUPABASE_URL", "").strip()
        supabase_anon_key = os.environ.get("CLASRUM_SUPABASE_ANON_KEY", "").strip()
        run(
            client,
            f"cd /opt/clasrum/app-src && {flutter_bin} build web --release --base-href /clasrum/ "
            f"--dart-define=SUPABASE_URL={supabase_url} "
            f"--dart-define=SUPABASE_ANON_KEY={supabase_anon_key}",
            timeout=1800,
        )
        run(
            client,
            f"test -f /opt/clasrum/app-src/build/web/index.html && "
            f"rm -rf {REMOTE_WEB}/* && cp -r /opt/clasrum/app-src/build/web/* {REMOTE_WEB}/ && "
            f"chown -R www-data:www-data {REMOTE_WEB}",
            sudo=True,
            timeout=300,
        )
        print("    web deployed")

        print("==> Installing systemd service")
        unit = """[Unit]
Description=míngbai backend (FastAPI)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=administrator
Group=administrator
WorkingDirectory=/opt/clasrum/backend
Environment=PYTHONUNBUFFERED=1
EnvironmentFile=/opt/clasrum/backend/.env
ExecStart=/opt/clasrum/backend/.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --proxy-headers --forwarded-allow-ips=127.0.0.1
Restart=always
RestartSec=3
TimeoutStartSec=120
LimitNOFILE=65535

[Install]
WantedBy=multi-user.target
"""
        with sftp.file("/tmp/clasrum.service", "w") as f:
            f.write(unit)
        run(
            client,
            "cp /tmp/clasrum.service /etc/systemd/system/clasrum.service "
            "&& rm -f /tmp/clasrum.service "
            "&& systemctl daemon-reload && systemctl enable --now clasrum "
            "&& systemctl restart clasrum",
            sudo=True,
            timeout=180,
        )
        print("    service started")

        print("==> Configuring nginx (path-scoped; /clasrum/ static, /permit2/ proxy, existing proxy kept at /)")
        nginx = f"""# Managed by Clasrum deploy script.
# The hosting panel maps mingbai.vantlabltd.com -> this VM's port 10000, so nginx
# listens there and splits traffic: /api, /healthz and docs go to the FastAPI
# backend, /clasrum/ serves the Flutter web app, /permit2/ proxies to the
# Permit2 app, everything else (the LiveTeacher websocket proxy) stays on Node.
server {{
    listen 80;
    listen 10000;
    server_name {DOMAIN};

    # Let's Encrypt checks
    location ^~ /.well-known/acme-challenge/ {{
        default_type "text/plain";
        root /var/www/html;
    }}

    # --- AI Personal Classroom backend --------------------------------
    location /api/ {{
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 86400s;
        proxy_send_timeout 86400s;
        proxy_buffering off;
    }}

    location = /healthz {{
        proxy_pass http://127.0.0.1:8000/healthz;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto $scheme;
    }}

    location = /openapi.json {{
        proxy_pass http://127.0.0.1:8000/openapi.json;
        proxy_set_header Host $host;
    }}

    location /docs {{
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
    }}

    location /redoc {{
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
    }}

    # --- AI Personal Classroom web (Flutter, /clasrum/) -----------------
    # Keep the old path as a redirect so existing bookmarks keep working.
    location = /classroom {{
        return 301 /clasrum/;
    }}

    location /classroom/ {{
        rewrite ^/classroom/(.*)$ /clasrum/$1 permanent;
    }}

    location = /clasrum {{
        return 301 /clasrum/;
    }}

    location /clasrum/ {{
        alias {REMOTE_WEB}/;
        index index.html;
        try_files $uri $uri/ /clasrum/index.html;
        add_header Cache-Control "no-cache";
    }}

    # --- Permit2 Realtime app (/permit2/) --------------------------------
    location = /permit2 {{
        return 301 /permit2/;
    }}

    location /permit2/ {{
        proxy_pass http://127.0.0.1:3020/;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 86400s;
        proxy_send_timeout 86400s;
    }}

    # --- existing Avelut realtime proxy (LiveTeacher) ------------------
    location / {{
        proxy_pass http://127.0.0.1:10001;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "Upgrade";
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 86400s;
        proxy_send_timeout 86400s;
    }}
}}
"""
        backup = run(
            client,
            "test -f /etc/nginx/sites-available/realtime "
            "&& cp /etc/nginx/sites-available/realtime /etc/nginx/sites-available/realtime.bak.$(date +%s) "
            "&& echo backed-up || echo no-original",
            sudo=True,
        )
        print("    backup: " + backup.strip().splitlines()[-1])
        with sftp.file("/tmp/clasrum-nginx.conf", "w") as f:
            f.write(nginx)
        run(
            client,
            "cp /tmp/clasrum-nginx.conf /etc/nginx/sites-available/realtime "
            "&& rm -f /tmp/clasrum-nginx.conf "
            "&& ln -sf /etc/nginx/sites-available/realtime /etc/nginx/sites-enabled/realtime "
            "&& nginx -t && systemctl reload nginx",
            sudo=True,
            timeout=120,
        )
        print("    nginx reloaded")

        print("==> Verifying")
        time.sleep(3)
        local_health = run(client, "curl -sS -m 10 http://127.0.0.1:8000/healthz", check=False)
        proxy_health = run(client, "curl -sS -m 10 -H 'Host: mingbai.vantlabltd.com' http://127.0.0.1/healthz", check=False)
        classroom_head = run(
            client,
            "curl -sS -m 10 -o /dev/null -w '%{http_code}' -H 'Host: mingbai.vantlabltd.com' http://127.0.0.1/clasrum/",
            check=False,
        ).strip()
        classroom_bootstrap = run(
            client,
            "curl -sS -m 10 -o /dev/null -w '%{http_code}' -H 'Host: mingbai.vantlabltd.com' http://127.0.0.1/clasrum/flutter_bootstrap.js",
            check=False,
        ).strip()
        classroom_base_href = run(
            client,
            "curl -sS -m 10 -H 'Host: mingbai.vantlabltd.com' http://127.0.0.1/clasrum/ | grep -o 'base href=\"[^\"]*\"' | head -1",
            check=False,
        ).strip()
        status = run(client, "systemctl is-active clasrum", check=False).strip()
        print(f"    service: {status}")
        print(f"    direct:  {local_health.strip()[:200]}")
        print(f"    via nginx: {proxy_health.strip()[:200]}")
        print(f"    clasrum /: {classroom_head}")
        print(f"    clasrum flutter_bootstrap.js: {classroom_bootstrap}")
        print(f"    clasrum base href: {classroom_base_href}")

        print("\n==> Done")
        print(f"    REST base:  https://{DOMAIN}/api/v1")
        print(f"    Health:     https://{DOMAIN}/healthz")
        print(f"    Docs:       https://{DOMAIN}/docs")
        print(f"    Classroom:  https://{DOMAIN}/clasrum/")
        sftp.close()
        return 0
    finally:
        client.close()


if __name__ == "__main__":
    raise SystemExit(main())
