"""Check configured API keys are accepted by their providers.

Reads keys from backend/.env (and process env). NEVER prints secret values;
only reports WORKING / NOT-WORKING / NOT-SET / NOT-TESTABLE + HTTP status.

    backend/.venv/bin/python scripts/test_api_keys.py
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV = ROOT / "backend" / ".env"


def load_env() -> dict[str, str]:
    vals: dict[str, str] = {}
    if ENV.exists():
        for raw in ENV.read_text(encoding="utf-8").splitlines():
            line = raw.strip().strip("\r")
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            vals[k.strip()] = v.strip().strip('"').strip("'")
    vals.update({k: v for k, v in os.environ.items() if k.isupper()})
    return vals


def http(url: str, headers: dict[str, str] | None = None, timeout: float = 20.0) -> tuple[int, str]:
    req = urllib.request.Request(url, headers=headers or {}, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")[:200]
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")[:200]
    except Exception as e:  # noqa: BLE001
        return -1, f"{type(e).__name__}: {e}"


def report(name: str, ok: bool, detail: str, secret: bool = True) -> None:
    print(f"[{'WORKING' if ok else 'NOT-WORKING'}] {name}  ({detail})")


def main() -> int:
    env = load_env()
    results: list[bool] = []

    supabase_url = env.get("SUPABASE_URL", "").rstrip("/")
    anon = env.get("SUPABASE_ANON_KEY") or env.get("SUPABASE_PUBLISHABLE_KEY", "")
    secret = env.get("SUPABASE_SECRET_KEY", "")

    # ---- Supabase (public key) -------------------------------------------
    if supabase_url and anon:
        code, _ = http(f"{supabase_url}/auth/v1/health", {"apikey": anon})
        ok = code == 200
        results.append(ok)
        report("Supabase URL + anon/publishable key", ok, f"GET /auth/v1/health -> {code}")
        # JWKS (used by backend ES256 verification; key itself is public)
        code, _ = http(f"{supabase_url}/auth/v1/.well-known/jwks.json")
        ok = code == 200
        results.append(ok)
        report("Supabase JWKS reachable", ok, f"GET .well-known/jwks.json -> {code}")
    else:
        print("[NOT-SET] Supabase URL/anon key")

    # ---- Supabase secret key (server-only admin) -------------------------
    if supabase_url and secret:
        code, _ = http(
            f"{supabase_url}/auth/v1/admin/users?page=1&per_page=1",
            {"apikey": secret, "Authorization": f"Bearer {secret}"},
        )
        ok = code == 200
        results.append(ok)
        report("Supabase SECRET key (admin; server-only)", ok, f"GET /auth/v1/admin/users -> {code}")
    else:
        print("[NOT-SET] Supabase secret key")

    # ---- Alibaba Qwen / DashScope compatible keys ------------------------
    def notes_base_http(key_name: str) -> str:
        base = env.get(key_name, "").strip()
        if not base:
            return ""
        base = base.replace("wss://", "https://").replace("ws://", "http://")
        # strip websocket/API suffixes to reach the model host
        for suffix in ("/api-ws/v1/realtime", "/api-ws/v1", "/compatible-mode/v1"):
            if base.endswith(suffix):
                base = base[: -len(suffix)]
        return base.rstrip("/")

    qwen_key = env.get("QWEN_API_KEY", "")
    notes_key = env.get("NOTES_API_KEY") or qwen_key
    director_key = env.get("BOARD_DIRECTOR_API_KEY") or notes_key

    # compatible-mode endpoint actually used by the app
    def models_endpoint(base_env: str) -> str:
        b = env.get(base_env, "").strip()
        if not b:
            host = notes_base_http("QWEN_REALTIME_URL")
            return f"{host}/compatible-mode/v1/models" if host else ""
        return b.rstrip("/") + "/models"

    targets = [
        ("QWEN_API_KEY", qwen_key, models_endpoint("NOTES_BASE_URL")),
        ("NOTES_API_KEY", notes_key, models_endpoint("NOTES_BASE_URL")),
        ("BOARD_DIRECTOR_API_KEY", director_key, models_endpoint("BOARD_DIRECTOR_BASE_URL")),
    ]
    for name, key, url in targets:
        if not key:
            print(f"[NOT-SET] {name}")
            continue
        if not url:
            print(f"[NOT-TESTABLE] {name} (no base URL configured)")
            continue
        code, body = http(url, {"Authorization": f"Bearer {key}"})
        ok = code == 200
        results.append(ok)
        report(f"{name} @ {url.split('://')[1].split('/')[0]}", ok, f"GET /models -> {code}")

    # Qwen realtime base (websocket host reachability + key at compatible host)
    rt = env.get("QWEN_REALTIME_URL", "").strip()
    if rt and qwen_key:
        host = notes_base_http("QWEN_REALTIME_URL")
        url = f"{host}/compatible-mode/v1/models" if host else ""
        code, _ = http(url, {"Authorization": f"Bearer {qwen_key}"}) if url else (-1, "")
        ok = code == 200
        results.append(ok)
        report("Qwen realtime base + QWEN_API_KEY", ok, f"GET {host}/compatible-mode/v1/models -> {code}")

    # ---- optional providers ----------------------------------------------
    if env.get("YOUTUBE_API_KEY"):
        code, _ = http(
            "https://www.googleapis.com/youtube/v3/videos?part=id&chart=mostPopular&maxResults=1&key="
            + env["YOUTUBE_API_KEY"]
        )
        ok = code == 200
        results.append(ok)
        report("YOUTUBE_API_KEY", ok, f"GET videos -> {code}")
    else:
        print("[NOT-SET] YOUTUBE_API_KEY")

    if env.get("PEXELS_API_KEY"):
        code, _ = http("https://api.pexels.com/v1/search?query=cat&per_page=1", {"Authorization": env["PEXELS_API_KEY"]})
        ok = code == 200
        results.append(ok)
        report("PEXELS_API_KEY", ok, f"GET search -> {code}")
    if env.get("UNSPLASH_ACCESS_KEY"):
        code, _ = http(
            "https://api.unsplash.com/search/photos?query=cat&per_page=1",
            {"Authorization": "Client-ID " + env["UNSPLASH_ACCESS_KEY"]},
        )
        ok = code == 200
        results.append(ok)
        report("UNSPLASH_ACCESS_KEY", ok, f"GET search -> {code}")

    print("-" * 60)
    print(f"checked={len(results)} working={sum(1 for r in results if r)} not-working={sum(1 for r in results if not r)}")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
