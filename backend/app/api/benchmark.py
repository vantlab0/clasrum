"""Admin-only Grok benchmark endpoints (isolated from student billing/history)."""
from __future__ import annotations

import asyncio
import csv
import io
import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.benchmark.pricing import Pricing
from app.benchmark.service import GrokBenchmarkRunner, BenchmarkLimits
from app.config import get_settings
from app.core.deps import AdminUser, DbSession, resolve_student, require_admin
from app.db.benchmark_models import BenchmarkSession, BenchmarkTurn
from app.db.session import session_scope
from fastapi import Request

router = APIRouter(prefix="/benchmark/grok", tags=["benchmark"])

# Track running tasks in-process only (isolated). Not used for billing.
_RUNNING: dict[str, asyncio.Task[str]] = {}


class StartBenchmarkRequest(BaseModel):
    scenario: str = Field(default="scripted_1min", description="scripted_1min|scripted_10min|scripted_long")
    max_duration_seconds: int = Field(default=90, ge=10, le=1200)
    max_turns: int = Field(default=30, ge=1, le=120)
    max_estimated_cost_usd: float = Field(default=1.0, ge=0.01, le=5.0)
    input_text_usd_per_million: float | None = None
    input_audio_usd_per_million: float | None = None
    output_text_usd_per_million: float | None = None
    output_audio_usd_per_million: float | None = None
    cached_input_usd_per_million: float | None = None


def _pricing_from_req(req: StartBenchmarkRequest) -> Pricing:
    settings = get_settings()
    p = Pricing.from_settings(settings)
    for field in ("input_text_usd_per_million", "input_audio_usd_per_million", "output_text_usd_per_million", "output_audio_usd_per_million", "cached_input_usd_per_million"):
        val = getattr(req, field)
        if val is not None:
            setattr(p, field, float(val))
    return p


def _session_to_dict(row: BenchmarkSession) -> dict[str, Any]:
    return {
        "id": row.id,
        "status": row.status,
        "kind": row.kind,
        "model": row.model,
        "scenario": row.scenario,
        "created_by": row.created_by,
        "started_at": row.started_at.isoformat() if row.started_at else None,
        "ended_at": row.ended_at.isoformat() if row.ended_at else None,
        "duration_seconds": row.duration_seconds,
        "student_inputs": row.student_inputs,
        "ai_responses": row.ai_responses,
        "tool_calls": row.tool_calls,
        "total_input_tokens": row.total_input_tokens,
        "total_output_tokens": row.total_output_tokens,
        "total_tokens": row.total_tokens,
        "audio_input_tokens": row.audio_input_tokens,
        "audio_output_tokens": row.audio_output_tokens,
        "text_input_tokens": row.text_input_tokens,
        "text_output_tokens": row.text_output_tokens,
        "cached_input_tokens": row.cached_input_tokens,
        "estimated_cost_usd": row.estimated_cost_usd,
        "pricing_source": row.pricing_source,
        "config_snapshot": row.config_snapshot,
        "summary": row.summary,
        "error": row.error,
    }


def _turn_to_dict(t: BenchmarkTurn) -> dict[str, Any]:
    return {
        "id": t.id,
        "turn_index": t.turn_index,
        "kind": t.kind,
        "label": t.label,
        "response_id": t.response_id,
        "input_tokens": t.input_tokens,
        "output_tokens": t.output_tokens,
        "total_tokens": t.total_tokens,
        "audio_input_tokens": t.audio_input_tokens,
        "audio_output_tokens": t.audio_output_tokens,
        "text_input_tokens": t.text_input_tokens,
        "text_output_tokens": t.text_output_tokens,
        "cached_input_tokens": t.cached_input_tokens,
        "estimated_cost_usd": t.estimated_cost_usd,
        "elapsed_ms": t.elapsed_ms,
        "context": t.context,
        "usage_raw": t.usage_raw,
        "created_at": t.created_at.isoformat() if t.created_at else None,
    }


@router.post("/sessions")
async def start_benchmark(req: StartBenchmarkRequest, admin: AdminUser) -> dict[str, Any]:
    settings = get_settings()
    pricing = _pricing_from_req(req)
    limits = BenchmarkLimits(
        max_duration_seconds=req.max_duration_seconds,
        max_turns=req.max_turns,
        max_estimated_cost_usd=req.max_estimated_cost_usd,
    )
    runner = GrokBenchmarkRunner(settings, limits=limits, pricing=pricing)

    async def _run() -> str:
        return await runner.run(created_by=admin.id, scenario=req.scenario)

    task = asyncio.create_task(_run())
    # We don't know session_id until row created; wait briefly.
    for _ in range(50):
        if runner.session_id:
            break
        await asyncio.sleep(0.1)
    if not runner.session_id:
        # task may have failed early
        if task.done():
            exc = task.exception()
            raise HTTPException(status_code=500, detail=f"Benchmark failed to start: {exc}")
        raise HTTPException(status_code=500, detail="Benchmark failed to start")
    _RUNNING[runner.session_id] = task

    def _cleanup(_t: asyncio.Task[Any]) -> None:
        _RUNNING.pop(runner.session_id or "", None)
    task.add_done_callback(_cleanup)
    return {"session_id": runner.session_id, "status": "running"}


@router.post("/sessions/{session_id}/stop")
async def stop_benchmark(session_id: str, admin: AdminUser) -> dict[str, Any]:
    task = _RUNNING.get(session_id)
    if task and not task.done():
        task.cancel()
    async with session_scope() as db:
        row = await db.get(BenchmarkSession, session_id)
        if not row:
            raise HTTPException(status_code=404, detail="Benchmark session not found")
        if row.status == "running":
            row.status = "stopped"
    return {"session_id": session_id, "status": "stopped"}


@router.get("/sessions")
async def list_benchmarks(admin: AdminUser, limit: int = Query(default=50, ge=1, le=200)) -> dict[str, Any]:
    async with session_scope() as db:
        rows = (await db.execute(select(BenchmarkSession).order_by(BenchmarkSession.created_at.desc()).limit(limit))).scalars().all()
    return {"items": [_session_to_dict(r) for r in rows]}


@router.get("/sessions/{session_id}")
async def get_benchmark(session_id: str, admin: AdminUser) -> dict[str, Any]:
    async with session_scope() as db:
        row = await db.get(BenchmarkSession, session_id)
        if not row:
            raise HTTPException(status_code=404, detail="Benchmark session not found")
        turns = (await db.execute(select(BenchmarkTurn).where(BenchmarkTurn.session_id == session_id).order_by(BenchmarkTurn.turn_index.asc(), BenchmarkTurn.created_at.asc()))).scalars().all()
    return {"session": _session_to_dict(row), "turns": [_turn_to_dict(t) for t in turns]}


@router.get("/sessions/{session_id}/export.json")
async def export_json(session_id: str, admin: AdminUser) -> dict[str, Any]:
    return await get_benchmark(session_id, admin)


@router.get("/sessions/{session_id}/export.csv")
async def export_csv(session_id: str, admin: AdminUser) -> StreamingResponse:
    data = await get_benchmark(session_id, admin)
    output = io.StringIO()
    fieldnames = ["turn_index","kind","label","response_id","input_tokens","output_tokens","total_tokens","audio_input_tokens","audio_output_tokens","text_input_tokens","text_output_tokens","cached_input_tokens","estimated_cost_usd","elapsed_ms"]
    writer = csv.DictWriter(output, fieldnames=fieldnames)
    writer.writeheader()
    for t in data["turns"]:
        writer.writerow({k: t.get(k) for k in fieldnames})
    output.seek(0)
    return StreamingResponse(iter([output.getvalue()]), media_type="text/csv", headers={"Content-Disposition": f"attachment; filename=benchmark_{session_id}.csv"})


async def _admin_from_request(request: Request, db: DbSession, token: str | None = Query(default=None)) -> Any:
    # Accept Authorization bearer or ?token= for dashboard navigation.
    auth = request.headers.get("authorization") or ""
    raw = token
    if not raw and auth.lower().startswith("bearer "):
        raw = auth.split(" ", 1)[1].strip()
    student = await resolve_student(db, raw)
    return await require_admin(student)


@router.get("/dashboard", response_class=HTMLResponse)
async def dashboard(admin: Any = Depends(_admin_from_request)) -> str:
    # Admin-only UI.
    return DASHBOARD_HTML


DASHBOARD_HTML = r"""<!doctype html>
<html><head><meta charset="utf-8"/><meta name="viewport" content="width=device-width,initial-scale=1"/>
<title>MingBai Grok Benchmark</title>
<style>
body{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;margin:0;background:#faf7f7;color:#2b1f20}
.wrap{max-width:1200px;margin:0 auto;padding:24px}
.card{background:#fff;border:1px solid #eadfdf;border-radius:14px;padding:16px;margin-bottom:16px;box-shadow:0 2px 10px rgba(0,0,0,.03)}
h1{margin:0 0 6px;font-size:24px;color:#b42332} h2{margin:0 0 12px;font-size:16px}
.row{display:flex;gap:12px;flex-wrap:wrap}.row>*{flex:1;min-width:180px}
label{display:block;font-size:12px;color:#6b5e5f;margin-bottom:4px}
input,select{width:100%;padding:10px;border:1px solid #dccfcf;border-radius:10px;box-sizing:border-box}
button{background:#b42332;color:#fff;border:none;padding:10px 14px;border-radius:10px;cursor:pointer;font-weight:600}
button.secondary{background:#fff;color:#b42332;border:1px solid #d8b8bc}
.muted{color:#6b5e5f;font-size:13px}.stat{padding:12px;border-radius:10px;background:#fff8f8;border:1px solid #f0dddd}
.stat .v{font-size:22px;font-weight:700;color:#b42332}.stat .k{font-size:12px;color:#6b5e5f}
table{width:100%;border-collapse:collapse;font-size:12px} th,td{padding:8px;border-bottom:1px solid #eee;text-align:left;vertical-align:top}
pre{white-space:pre-wrap;word-break:break-word;background:#faf7f7;padding:10px;border-radius:8px;max-height:220px;overflow:auto}
.pill{display:inline-block;padding:2px 8px;border-radius:999px;background:#f8eeee;font-size:12px}
</style></head>
<body><div class="wrap">
  <div class="card"><h1>MingBai Grok Voice Benchmark</h1>
    <div class="muted">Admin-only. Uses the real production Grok Live session flow/config/tools. No student billing, no student credits, no real lesson history.</div>
  </div>
  <div class="card"><h2>Auth / Controls</h2>
    <div class="row">
      <div><label>Admin Bearer Token</label><input id="token" type="password" placeholder="Paste admin JWT"/></div>
      <div><label>Scenario</label><select id="scenario"><option value="scripted_1min">1-min scripted (text input)</option><option value="scripted_10min">10-min context accumulation (text input)</option><option value="scripted_long">Long scripted (text input)</option><option value="audio_synthetic_1min">1-min synthetic audio input (PCM16, not real student)</option></select></div>
      <div><label>Max duration (s)</label><input id="maxDur" type="number" value="90"/></div>
      <div><label>Max turns</label><input id="maxTurns" type="number" value="30"/></div>
      <div><label>Max est. cost USD</label><input id="maxCost" type="number" step="0.01" value="1.00"/></div>
    </div>
    <div style="margin-top:10px" class="row">
      <div><label>Input audio USD / 1M tokens (optional)</label><input id="inAudio" type="number" step="0.0001" placeholder="from x.ai pricing"/></div>
      <div><label>Output audio USD / 1M tokens</label><input id="outAudio" type="number" step="0.0001"/></div>
      <div><label>Input text USD / 1M tokens</label><input id="inText" type="number" step="0.0001"/></div>
      <div><label>Output text USD / 1M tokens</label><input id="outText" type="number" step="0.0001"/></div>
      <div><label>Cached input USD / 1M tokens</label><input id="cached" type="number" step="0.0001"/></div>
    </div>
    <div style="margin-top:12px;display:flex;gap:8px;flex-wrap:wrap">
      <button onclick="startRun()">Start Benchmark</button>
      <button class="secondary" onclick="refresh()">Refresh</button>
      <button class="secondary" onclick="stopRun()">Stop Current</button>
      <span id="status" class="muted"></span>
    </div>
  </div>
  <div class="card"><h2>Current Session</h2>
    <div class="row" id="stats"></div>
    <div id="meta" class="muted" style="margin-top:10px"></div>
  </div>
  <div class="card"><h2>Per-Response / Event Breakdown</h2>
    <div style="overflow:auto"><table><thead><tr><th>#</th><th>Kind</th><th>Label</th><th>In tok</th><th>Out tok</th><th>Audio in/out</th><th>Text in/out</th><th>Cached</th><th>Est. USD</th><th>Context</th></tr></thead><tbody id="turns"></tbody></table></div>
  </div>
  <div class="card"><h2>Previous Sessions</h2>
    <div style="overflow:auto"><table><thead><tr><th>ID</th><th>Status</th><th>Scenario</th><th>Duration</th><th>Responses</th><th>Tool calls</th><th>Total tokens</th><th>Est. USD</th><th></th></tr></thead><tbody id="sessions"></tbody></table></div>
  </div>
  <div class="card"><h2>Raw JSON</h2><pre id="raw">No data</pre></div>
</div>
<script>
let currentId = null, poll=null;
const urlToken=new URLSearchParams(location.search).get('token')||'';
const token=()=>document.getElementById('token').value.trim() || sessionStorage.getItem('bm_token') || urlToken || '';
function saveToken(){ sessionStorage.setItem('bm_token', document.getElementById('token').value.trim()); }
document.getElementById('token').value = sessionStorage.getItem('bm_token') || urlToken || '';
async function api(path, opts={}){
  saveToken();
  const r = await fetch(path,{...opts,headers:{'Content-Type':'application/json','Authorization':'Bearer '+token(),...(opts.headers||{})}});
  const t = await r.text(); let j; try{j=JSON.parse(t)}catch{j={raw:t}}
  if(!r.ok) throw new Error(j.detail || t || r.status);
  return j;
}
function num(id){ const v=document.getElementById(id).value; return v===''?null:Number(v); }
async function startRun(){
  try{
    document.getElementById('status').textContent='Starting...';
    const body={scenario:document.getElementById('scenario').value,max_duration_seconds:Number(document.getElementById('maxDur').value||90),max_turns:Number(document.getElementById('maxTurns').value||30),max_estimated_cost_usd:Number(document.getElementById('maxCost').value||1)};
    for(const [k,id] of [['input_audio_usd_per_million','inAudio'],['output_audio_usd_per_million','outAudio'],['input_text_usd_per_million','inText'],['output_text_usd_per_million','outText'],['cached_input_usd_per_million','cached']]){ const v=num(id); if(v!==null) body[k]=v; }
    const j = await api('/api/v1/benchmark/grok/sessions',{method:'POST',body:JSON.stringify(body)});
    currentId=j.session_id; document.getElementById('status').textContent='Running '+currentId;
    if(poll) clearInterval(poll); poll=setInterval(refresh, 3000); refresh();
  }catch(e){ document.getElementById('status').textContent='Error: '+e.message; }
}
async function stopRun(){ if(!currentId) return; await api('/api/v1/benchmark/grok/sessions/'+currentId+'/stop',{method:'POST'}); refresh(); }
async function refresh(){
  try{
    const list = await api('/api/v1/benchmark/grok/sessions');
    const tbody=document.getElementById('sessions'); tbody.innerHTML='';
    for(const s of (list.items||[])){
      const tr=document.createElement('tr');
      tr.innerHTML=`<td style="font-family:monospace">${s.id.slice(0,8)}</td><td><span class="pill">${s.status}</span></td><td>${s.scenario}</td><td>${(s.duration_seconds||0).toFixed(1)}s</td><td>${s.ai_responses}</td><td>${s.tool_calls}</td><td>${s.total_tokens}</td><td>$${(s.estimated_cost_usd||0).toFixed(6)}</td><td><button class="secondary" onclick="loadSession('${s.id}')">View</button></td>`;
      tbody.appendChild(tr);
    }
    if(!currentId && list.items && list.items[0]) currentId=list.items[0].id;
    if(currentId) await loadSession(currentId, false);
  }catch(e){ document.getElementById('status').textContent='Error: '+e.message; }
}
async function loadSession(id, set=true){ if(set) currentId=id; const j=await api('/api/v1/benchmark/grok/sessions/'+id); render(j); if(j.session && j.session.status!=='running' && poll){ clearInterval(poll); poll=null; document.getElementById('status').textContent='Done: '+j.session.status; } }
function stat(k,v){ return `<div class="stat"><div class="v">${v}</div><div class="k">${k}</div></div>`; }
function render(j){
  const s=j.session||{}; const turns=j.turns||[];
  const perMin = s.duration_seconds>0 ? (s.estimated_cost_usd/(s.duration_seconds/60)) : 0;
  const perResp = s.ai_responses>0 ? (s.estimated_cost_usd/s.ai_responses) : 0;
  document.getElementById('stats').innerHTML = [
    stat('Model', s.model||'-'), stat('Duration', ((s.duration_seconds||0).toFixed(1))+'s'), stat('AI responses', s.ai_responses||0), stat('Tool calls', s.tool_calls||0),
    stat('Input tokens', s.total_input_tokens||0), stat('Output tokens', s.total_output_tokens||0), stat('Total tokens', s.total_tokens||0), stat('Est. cost USD', '$'+(s.estimated_cost_usd||0).toFixed(6)),
    stat('Cost / response', '$'+perResp.toFixed(6)), stat('Cost / minute', '$'+perMin.toFixed(6)), stat('Audio in/out', (s.audio_input_tokens||0)+' / '+(s.audio_output_tokens||0)), stat('Cached in', s.cached_input_tokens||0)
  ].join('');
  document.getElementById('meta').innerHTML = `Session <code>${s.id||''}</code> <span class="pill">${s.status||''}</span> scenario=${s.scenario||''} | pricing source: ${(s.config_snapshot&&s.config_snapshot.pricing&&s.config_snapshot.pricing.source_url)||s.pricing_source||'n/a'} <br><small>${(s.summary&&s.summary.notes||[]).join(' ')}</small> <br><a href="/api/v1/benchmark/grok/sessions/${s.id}/export.json" target="_blank">Export JSON</a> | <a href="/api/v1/benchmark/grok/sessions/${s.id}/export.csv" target="_blank">Export CSV</a>`;
  const tb=document.getElementById('turns'); tb.innerHTML='';
  for(const t of turns){
    const ctx = t.context||{};
    tb.innerHTML += `<tr><td>${t.turn_index}</td><td>${t.kind}</td><td>${t.label||''}</td><td>${t.input_tokens}</td><td>${t.output_tokens}</td><td>${t.audio_input_tokens}/${t.audio_output_tokens}</td><td>${t.text_input_tokens}/${t.text_output_tokens}</td><td>${t.cached_input_tokens}</td><td>$${(t.estimated_cost_usd||0).toFixed(6)}</td><td><details><summary>${ctx.conversation_turn?('turn '+ctx.conversation_turn): (t.response_id||'')}</summary><pre>${JSON.stringify({context:ctx,usage_raw:t.usage_raw},null,2)}</pre></details></td></tr>`;
  }
  document.getElementById('raw').textContent = JSON.stringify(j.session?.config_snapshot||{}, null, 2);
}
refresh();
</script></body></html>"""
