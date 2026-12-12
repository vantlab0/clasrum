#!/usr/bin/env python3
"""Registration lockdown: close signups and purge all accounts but the keeper.

Runs (via systemd timer `registration-lockdown.timer`, 1h after enabling):
  1. Backs up the production DB (+ LangGraph checkpoint DB) next to the originals.
  2. Sets REGISTRATION_DISABLED=true in backend/.env and restarts clasrum.service
     (backend refuses NEW local registrations and Supabase first-login provisioning;
     existing accounts still log in).
  3. Deletes every user except KEEPER_EMAIL (FK cascades remove their lessons,
     board events, transcripts, etc.; LangGraph checkpoint threads for their
     lessons are removed too).
  4. Verifies the keeper is the only remaining user and the service is healthy.

Usage:
  registration_lockdown.py             # act now (the systemd timer delays it)
  registration_lockdown.py --dry-run   # report what would happen, change nothing
  registration_lockdown.py --wait-seconds 3600   # sleep first, then act

Cancel a scheduled run:  systemctl stop registration-lockdown.timer
Re-open registration:     remove REGISTRATION_DISABLED from backend/.env, restart.
"""
from __future__ import annotations

import argparse
import shutil
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

KEEPER_EMAIL = "davidowei984@gmail.com"
ENV_PATH = Path("/opt/clasrum/backend/.env")
DB_PATH = Path("/opt/clasrum/backend/data/prod.db")
CHECKPOINT_DB = Path("/opt/clasrum/backend/data/prod-checkpoints.db")
SERVICE = "clasrum.service"
LOG_PATH = Path("/var/log/registration-lockdown.log")


def log(message: str) -> None:
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    line = f"[{stamp}] {message}"
    print(line, flush=True)
    try:
        with LOG_PATH.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except Exception:
        pass


def backup_db(path: Path) -> Path | None:
    if not path.exists():
        log(f"backup skipped (missing): {path}")
        return None
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    dest = path.with_name(f"{path.name}.bak-pre-lockdown-{stamp}")
    src = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        dst = sqlite3.connect(str(dest))
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    log(f"backup written: {dest}")
    return dest


def set_registration_disabled() -> None:
    """Set REGISTRATION_DISABLED=true in backend.env, preserving inode/owner."""
    lines = ENV_PATH.read_text(encoding="utf-8").splitlines()
    found = False
    out: list[str] = []
    for line in lines:
        if line.startswith("REGISTRATION_DISABLED="):
            out.append("REGISTRATION_DISABLED=true")
            found = True
        else:
            out.append(line)
    if not found:
        out.append("REGISTRATION_DISABLED=true")
    content = "\n".join(out) + "\n"
    with ENV_PATH.open("r+", encoding="utf-8") as fh:
        fh.seek(0)
        fh.write(content)
        fh.truncate()


def restart_service() -> bool:
    log(f"restarting {SERVICE} ...")
    result = subprocess.run(
        ["systemctl", "restart", SERVICE],
        capture_output=True, text=True, timeout=120,
    )
    if result.returncode != 0:
        log(f"FAILED to restart {SERVICE}: rc={result.returncode} {result.stderr.strip()[:300]}")
        return False
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen("http://127.0.0.1:8000/healthz", timeout=5) as resp:
                if resp.status == 200:
                    log("service healthy after restart")
                    return True
        except Exception:
            time.sleep(2)
    log("service did NOT become healthy within 60s after restart")
    return False


def delete_users_except_keeper(dry_run: bool) -> int:
    """Delete every user except the keeper. Returns deletable count."""
    conn = sqlite3.connect(str(DB_PATH))
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        rows = conn.execute("SELECT id, email FROM users").fetchall()
        keeper = [r for r in rows if (r[1] or "").strip().lower() == KEEPER_EMAIL]
        if not keeper:
            log(f"ABORT: keeper {KEEPER_EMAIL} not found in users; nothing deleted")
            return -1
        keeper_id = keeper[0][0]
        deletable = [r for r in rows if r[0] != keeper_id]
        log(f"users total={len(rows)} keeper={KEEPER_EMAIL} deletable={len(deletable)}")
        for uid, email in deletable:
            lessons = conn.execute(
                "SELECT COUNT(*) FROM lessons WHERE student_id=?", (uid,)
            ).fetchone()[0]
            log(f"  {'[dry-run] would delete' if dry_run else 'deleting'} user {email} (id={uid}, lessons={lessons})")
        if dry_run:
            return len(deletable)
        lesson_ids = [
            r[0]
            for uid, _ in deletable
            for r in conn.execute("SELECT id FROM lessons WHERE student_id=?", (uid,)).fetchall()
        ]
        for uid, _email in deletable:
            conn.execute("DELETE FROM users WHERE id=?", (uid,))
        conn.commit()
        remaining = conn.execute("SELECT email FROM users").fetchall()
        log(f"deleted {len(deletable)} user(s); remaining: {[r[0] for r in remaining]}")
        if [r[0] for r in remaining] != [rows[[x[0] for x in rows].index(keeper_id)][1]]:
            log("WARNING: remaining users are not exactly the keeper")
        # LangGraph checkpoint threads for deleted lessons (no FK to lessons).
        if lesson_ids and CHECKPOINT_DB.exists():
            _purge_checkpoint_threads(lesson_ids)
        return len(deletable)
    finally:
        conn.close()


def _purge_checkpoint_threads(lesson_ids: list[str]) -> None:
    conn = sqlite3.connect(str(CHECKPOINT_DB))
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        tables = [
            r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        ]
        placeholders = ",".join("?" for _ in lesson_ids)
        for table in tables:
            cols = [r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()]
            if "thread_id" in cols:
                cur = conn.execute(
                    f"DELETE FROM {table} WHERE thread_id IN ({placeholders})", lesson_ids
                )
                if cur.rowcount:
                    log(f"checkpoint cleanup: {table} removed {cur.rowcount} row(s)")
        conn.commit()
    finally:
        conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="report only, change nothing")
    parser.add_argument("--wait-seconds", type=int, default=0, help="sleep this long before acting")
    args = parser.parse_args()

    if args.wait_seconds > 0:
        log(f"waiting {args.wait_seconds}s before lockdown ...")
        time.sleep(args.wait_seconds)

    # Safety: keeper must exist before we touch anything.
    probe = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    try:
        keeper = probe.execute(
            "SELECT COUNT(*) FROM users WHERE lower(email)=?", (KEEPER_EMAIL,)
        ).fetchone()[0]
    finally:
        probe.close()
    if not keeper:
        log(f"ABORT: keeper {KEEPER_EMAIL} not in database; refusing to lock/delete")
        return 1

    if args.dry_run:
        log("[dry-run] would: backup DBs, set REGISTRATION_DISABLED=true, restart service, delete:")
        delete_users_except_keeper(dry_run=True)
        log("[dry-run] done (no changes made)")
        return 0

    backup_db(DB_PATH)
    backup_db(CHECKPOINT_DB)

    set_registration_disabled()
    log("REGISTRATION_DISABLED=true written to backend/.env")
    if not restart_service():
        log("ABORT: service not healthy after lock; users NOT deleted")
        return 1

    deleted = delete_users_except_keeper(dry_run=False)
    if deleted < 0:
        return 1
    log(f"lockdown complete: registration closed, {deleted} user(s) deleted, keeper retained")
    return 0


if __name__ == "__main__":
    sys.exit(main())
