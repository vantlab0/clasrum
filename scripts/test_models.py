"""Send a real question to (1) the text model, (2) MiniGPT via backend, and
(3) the realtime model, and report whether the AI actually responds.

Never prints secrets. Text model default qwen3.7-flash; realtime default
qwen-audio-3.1-realtime-flash.

    backend/.venv/bin/python scripts/test_models.py
"""
from __future__ import annotations

import asyncio
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV = ROOT / "backend" / ".env"
QUESTION = "Reply with one short sentence confirming you are working."


def load_env() -> dict[str, str]:
    vals: dict[str, str] = {}
    if ENV.exists():
        for raw in ENV.read_text(encoding="utf-8").splitlines():
            line = raw.strip().strip("\r")
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                vals[k.strip()] = v.strip().strip('"').strip("'")
    return vals


def http(method: str, url: str, headers: dict[str, str] | None = None,
         body: dict | None = None, timeout: float = 60.0) -> tuple[int, str]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        **(headers or {}), **({"Content-Type": "application/json"} if data else {}),
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except Exception as e:  # noqa: BLE001
        return -1, f"{type(e).__name__}: {e}"


def notes_base(env: dict[str, str]) -> str:
    return env.get("NOTES_BASE_URL", "").rstrip("/")


def test_text_model(env: dict[str, str]) -> bool:
    key = env.get("NOTES_API_KEY") or env.get("QWEN_API_KEY", "")
    model = env.get("NOTES_MODEL") or "qwen3.7-flash"
    print(f"--- text model: {model}")
    code, raw = http("POST", f"{notes_base(env)}/chat/completions",
                     {"Authorization": f"Bearer {key}"},
                     {"model": model, "temperature": 0.4,
                      "messages": [{"role": "user", "content": QUESTION}]})
    if code == 200:
        try:
            answer = json.loads(raw)["choices"][0]["message"]["content"].strip()
        except Exception:  # noqa: BLE001
            answer = raw[:200]
        print(f"[RESPONDED] {model}: {answer!r}")
        return True
    print(f"[NO RESPONSE] {model} HTTP {code}: {raw[:200]}")
    return False


def test_minigpt_backend(env: dict[str, str], api_base: str) -> bool:
    print("--- MiniGPT via backend (/conversations + /messages)")
    email = "model_probe@example.com"
    password = "Probe1pass"
    http("POST", f"{api_base}/auth/register",
         body={"email": email, "password": password, "display_name": "probe"})
    code, raw = http("POST", f"{api_base}/auth/login",
                     body={"email": email, "password": password})
    try:
        token = json.loads(raw)["access_token"]
    except Exception:  # noqa: BLE001
        print(f"[NO RESPONSE] backend auth failed HTTP {code}")
        return False
    auth = {"Authorization": f"Bearer {token}"}
    code, raw = http("POST", f"{api_base}/conversations", auth, {"conversation_mode": "general_chat"})
    try:
        cid = json.loads(raw)["id"]
    except Exception:  # noqa: BLE001
        print(f"[NO RESPONSE] create conversation HTTP {code}")
        return False
    code, raw = http("POST", f"{api_base}/conversations/{cid}/messages", auth,
                     {"content": QUESTION, "attachments": []})
    if code != 200:
        print(f"[NO RESPONSE] send message HTTP {code}: {raw[:200]}")
        return False
    try:
        content = json.loads(raw)["message"]["content"].strip()
    except Exception:  # noqa: BLE001
        content = raw[:200]
    honest_fallback = content.lower().startswith("i can't reach a language model") or "can't reach a language model" in content.lower()
    if honest_fallback:
        print(f"[NO RESPONSE] MiniGPT backend honest fallback (model call failed): {content!r}")
        return False
    print(f"[RESPONDED] MiniGPT: {content!r}")
    return True


async def test_realtime_model(env: dict[str, str]) -> bool:
    key = (env.get("QWEN_REALTIME_API_KEY") or env.get("QWEN_API_KEY", "")).strip()
    base = (env.get("QWEN_REALTIME_URL") or env.get("QWEN_REALTIME_BASE_URL", "")).strip()
    model = env.get("QWEN_REALTIME_MODEL") or env.get("QWEN_MODEL") or "qwen-audio-3.1-realtime-flash"
    print(f"--- realtime model: {model}")
    try:
        import websockets
    except ImportError:
        print("[NOT-TESTABLE] `websockets` package unavailable")
        return False
    url = f"{base}?model={model}"
    headers = {"Authorization": f"Bearer {key}", "X-DashScope-DataInspection": "disable"}
    answer = ""
    try:
        async with websockets.connect(url, additional_headers=headers, open_timeout=25) as ws:
            await ws.send(json.dumps({"type": "session.update", "session": {
                "instructions": "You are a helpful assistant.",
                "modalities": ["audio", "text"], "voice": env.get("QWEN_REALTIME_VOICE") or env.get("QWEN_VOICE") or "David_v3.1",
                "input_audio_format": "pcm", "output_audio_format": "pcm",
                "turn_detection": {"type": env.get("QWEN_REALTIME_TURN_DETECTION") or "smart_turn_v2"}, "tools": [],
            }}))
            loop = asyncio.get_event_loop()
            updated = False
            # handshake
            end = loop.time() + 15
            while loop.time() < end and not updated:
                try:
                    ev = json.loads(await asyncio.wait_for(ws.recv(), timeout=end - loop.time()))
                except asyncio.TimeoutError:
                    break
                except Exception as e:  # noqa: BLE001
                    print(f"[NO RESPONSE] realtime handshake closed: {e}")
                    return False
                if ev.get("type") == "session.updated":
                    updated = True
                elif ev.get("code"):
                    print(f"[NO RESPONSE] realtime error event: {ev.get('code')} {ev.get('message','')}")
                    return False
            if not updated:
                print("[NO RESPONSE] realtime: session.updated not received")
                return False
            await ws.send(json.dumps({"type": "conversation.item.create", "item": {
                "type": "message", "role": "user",
                "content": [{"type": "input_text", "text": QUESTION}]}}))
            await ws.send(json.dumps({"type": "response.create", "response": {"modalities": ["text"]}}))
            end = loop.time() + 30
            while loop.time() < end:
                try:
                    ev = json.loads(await asyncio.wait_for(ws.recv(), timeout=end - loop.time()))
                except asyncio.TimeoutError:
                    break
                except Exception as e:  # noqa: BLE001
                    print(f"[NO RESPONSE] realtime closed: {e}")
                    break
                t = ev.get("type", "")
                if ev.get("code"):
                    print(f"[NO RESPONSE] realtime error event: {ev.get('code')} {ev.get('message','')}")
                    return False
                if t in ("response.text.done",) or t.endswith("text.done"):
                    answer = ev.get("text", answer)
                if t == "response.audio_transcript.done":
                    answer = ev.get("transcript", answer)
                if t == "response.done":
                    break
    except Exception as e:  # noqa: BLE001
        print(f"[NO RESPONSE] realtime connect/send failed: {e}")
        return False
    if answer.strip():
        print(f"[RESPONDED] realtime {model}: {answer.strip()!r}")
        return True
    print(f"[NO RESPONSE] realtime {model}: no answer received")
    return False


def main() -> int:
    env = load_env()
    api_base = env.get("PUBLIC_API_BASE_URL", "").rstrip("/") or "http://127.0.0.1:8000/api/v1"
    results = [
        test_text_model(env),
        test_minigpt_backend(env, api_base),
        asyncio.run(test_realtime_model(env)),
    ]
    print("-" * 60)
    print(f"responded={sum(1 for r in results if r)} not_responding={sum(1 for r in results if not r)}")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
