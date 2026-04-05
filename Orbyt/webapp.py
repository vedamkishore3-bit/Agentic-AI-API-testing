"""
proj8/webapp.py  —  Web UI for proj8
Run:
    python webapp.py
    Open: http://localhost:<port from myproj/ports.json — key: Orbyt>
"""

import asyncio, json, os, subprocess, sys, threading, uuid
from datetime import datetime
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, StreamingResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

sys.stdout.reconfigure(encoding='utf-8')

AGENT_PY     = os.path.join(os.path.dirname(__file__), "agent.py")
CONFIG_PATH  = os.path.join(os.path.dirname(__file__), "config.json")
PYTHON       = sys.executable
APPS_DIR     = os.path.join(os.path.dirname(__file__), "applications")
os.makedirs(APPS_DIR, exist_ok=True)

# ── Load project config.json ──────────────────────────────────────────────────
_ORBYT_CFG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")
try:
    with open(_ORBYT_CFG_FILE) as _f:
        _ORBYT_CFG = json.load(_f)
except Exception:
    _ORBYT_CFG = {}

PROJECT_NAME     = _ORBYT_CFG.get("project", {}).get("name") or                    os.path.basename(os.path.dirname(os.path.abspath(__file__)))
PROJECT_SUBTITLE = _ORBYT_CFG.get("project", {}).get("subtitle", "API Test Runner")
PROJECT_TAG      = _ORBYT_CFG.get("branding", {}).get("tag", "DeepSeek + MCP")

app   = FastAPI(title="proj8 Web UI")
_runs: dict[str, dict] = {}


# ── Run management ────────────────────────────────────────────────────────────

def _stream_proc(run_id: str, proc):
    run = _runs[run_id]
    try:
        for raw in proc.stdout:
            run["lines"].append(raw.decode("utf-8", errors="replace"))
    finally:
        proc.wait()
        run["done"]      = True
        run["exit_code"] = proc.returncode


def start_run(single_test: Optional[str], app_folder: Optional[str] = None,
              agent_instructions: Optional[str] = None) -> str:
    run_id   = str(uuid.uuid4())[:8]
    cfg_path = os.path.join(APPS_DIR, app_folder, "config.json") if app_folder else None
    cmd      = [PYTHON, AGENT_PY]
    if single_test:
        cmd += ["--test", single_test]
    if cfg_path:
        cmd += ["--config", cfg_path]
    if agent_instructions:
        cmd += ["--instructions", agent_instructions]
    proc = subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        cwd=os.path.dirname(__file__),
    )
    _runs[run_id] = {
        "proc": proc, "lines": [], "done": False, "exit_code": None,
        "meta": {
            "single_test":        single_test,
            "agent_instructions": agent_instructions,
            "started":            datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
    }
    threading.Thread(target=_stream_proc, args=(run_id, proc), daemon=True).start()
    return run_id


# ── API — Run ─────────────────────────────────────────────────────────────────

@app.get("/api/info")
async def api_info():
    """Return basic webapp info including the project name from config.json."""
    return {
        "project_name":     PROJECT_NAME,
        "project_subtitle": PROJECT_SUBTITLE,
        "project_tag":      PROJECT_TAG,
    }


@app.post("/api/run")
async def api_run(req: Request):
    body   = await req.json()
    run_id = start_run(
        body.get("single_test")        or None,
        body.get("app_folder")         or None,
        body.get("agent_instructions") or None,
    )
    return {"run_id": run_id}


@app.get("/api/stream/{run_id}")
async def api_stream(run_id: str):
    if run_id not in _runs:
        return JSONResponse({"error": "Run not found"}, status_code=404)
    async def event_gen():
        run  = _runs[run_id]
        sent = 0
        while True:
            while sent < len(run["lines"]):
                data = run["lines"][sent].rstrip("\n").replace("\n", "\\n")
                yield f"data: {json.dumps(data)}\n\n"
                sent += 1
            if run["done"] and sent >= len(run["lines"]):
                yield f"data: {json.dumps('__DONE__')}\n\n"
                break
            await asyncio.sleep(0.15)
    return StreamingResponse(event_gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/api/stop/{run_id}")
async def api_stop(run_id: str):
    if run_id in _runs:
        _runs[run_id]["proc"].terminate()
        _runs[run_id]["done"] = True
    return {"stopped": run_id}


@app.get("/api/status/{run_id}")
async def api_status(run_id: str):
    if run_id not in _runs:
        return JSONResponse({"error": "not found"}, status_code=404)
    r = _runs[run_id]
    return {"done": r["done"], "exit_code": r["exit_code"], "meta": r["meta"]}


# ── API — Config ──────────────────────────────────────────────────────────────

@app.get("/api/applications")
async def api_applications():
    """List all application folders inside applications/."""
    apps = []
    if os.path.isdir(APPS_DIR):
        for name in sorted(os.listdir(APPS_DIR)):
            cfg_path = os.path.join(APPS_DIR, name, "config.json")
            if os.path.isdir(os.path.join(APPS_DIR, name)) and os.path.exists(cfg_path):
                # Read application_name from config
                try:
                    with open(cfg_path) as f:
                        c = json.load(f)
                    label = c.get("target_api", {}).get("application_name", name)
                except Exception:
                    label = name
                apps.append({"folder": name, "label": label,
                             "config_path": f"applications/{name}/config.json"})
    return apps


@app.get("/api/config")
async def api_config_get(app: str = None):
    """Return config summary for the left panel."""
    try:
        sys.path.insert(0, os.path.dirname(__file__))
        from config_loader import load as _load
        cfg_path = os.path.join(APPS_DIR, app, "config.json") if app else None
        cfg = _load(cfg_path) if cfg_path else _load()
        auth_label = cfg.auth.type
        if cfg.auth.type == "oauth2_password" and cfg.auth.username:
            auth_label = f"oauth2_password ({cfg.auth.username})"
        elif cfg.auth.type == "api_key" and cfg.auth.header_name:
            auth_label = f"api_key ({cfg.auth.header_name})"
        elif cfg.auth.type == "basic" and cfg.auth.username:
            auth_label = f"basic ({cfg.auth.username})"
        auth_suffix = " [auth tests OFF]" if not cfg.auth.run_auth_tests else " [auth tests ON]"
        return {
            "target":          cfg.target.base_url,
            "model":           cfg.ai.model,
            "app_name":        cfg.target.application_name,
            "auth":            auth_label + auth_suffix,
            "run_auth_tests":  cfg.auth.run_auth_tests,
            "swagger_url":     cfg.target.swagger_url or "",
        }
    except Exception as e:
        return {"target": "?", "auth": "?", "model": str(e)}


@app.get("/api/config/raw")
async def api_config_raw(app: str = None):
    """Return raw config.json for the selected application."""
    try:
        path = os.path.join(APPS_DIR, app, "config.json") if app else CONFIG_PATH
        with open(path, "r") as f:
            return JSONResponse({"content": f.read(), "app": app or ""})
    except Exception as e:
        return JSONResponse({"error": str(e)}, status_code=500)


@app.post("/api/config/raw")
async def api_config_raw_save(req: Request):
    """Save raw config.json for the selected application."""
    body    = await req.json()
    content = body.get("content", "")
    app     = body.get("app") or None
    try:
        json.loads(content)
        path = os.path.join(APPS_DIR, app, "config.json") if app else CONFIG_PATH
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)
        return {"saved": True}
    except json.JSONDecodeError as e:
        return JSONResponse({"error": f"Invalid JSON: {e}"}, status_code=400)
    except Exception as e:
        return JSONResponse({"error": str(e)}, status_code=500)


@app.patch("/api/config/target")
async def api_config_patch_target(req: Request):
    """Update target_api.base_url in the selected application config."""
    body    = await req.json()
    new_url = body.get("base_url", "").strip()
    app     = body.get("app") or None
    if not new_url:
        return JSONResponse({"error": "base_url cannot be empty"}, status_code=400)
    try:
        path = os.path.join(APPS_DIR, app, "config.json") if app else CONFIG_PATH
        with open(path, "r") as f:
            cfg = json.load(f)
        cfg.setdefault("target_api", {})["base_url"] = new_url
        with open(path, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
        return {"saved": True, "base_url": new_url}
    except Exception as e:
        return JSONResponse({"error": str(e)}, status_code=500)




# ── API — Global AI Provider ──────────────────────────────────────────────────

@app.get("/api/ai-provider")
async def api_ai_provider_get():
    """Return the global ai_provider block from Orbyt/config.json."""
    try:
        with open(CONFIG_PATH) as f:
            cfg = json.load(f)
        return {"content": json.dumps(cfg.get("ai_provider", {}), indent=2)}
    except Exception as e:
        return JSONResponse({"error": str(e)}, status_code=500)


@app.post("/api/ai-provider")
async def api_ai_provider_save(req: Request):
    """Save the global ai_provider block back into Orbyt/config.json."""
    body = await req.json()
    try:
        new_ai = json.loads(body.get("content", "{}"))
    except json.JSONDecodeError as e:
        return JSONResponse({"error": f"Invalid JSON: {e}"}, status_code=400)
    # Validate required fields
    missing = [f for f in ("base_url", "model", "api_key") if not new_ai.get(f)]
    if missing:
        return JSONResponse({"error": f"Missing required fields: {missing}"}, status_code=400)
    try:
        with open(CONFIG_PATH) as f:
            cfg = json.load(f)
        cfg["ai_provider"] = new_ai
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
        return {"saved": True}
    except Exception as e:
        return JSONResponse({"error": str(e)}, status_code=500)

# ── API — Reports ─────────────────────────────────────────────────────────────

@app.get("/api/reports")
async def api_reports(app: str = None):
    """List reports for the selected app."""
    if not app:
        return []
    rdir = Path(APPS_DIR) / app / "reports"
    rdir.mkdir(parents=True, exist_ok=True)
    files = sorted(rdir.glob("report_*.html"),
                   key=lambda f: f.stat().st_mtime, reverse=True)
    return [
        {"name":    f.name,
         "path":    f"/app-reports/{app}/{f.name}" if app else f"/reports/{f.name}",
         "created": datetime.fromtimestamp(f.stat().st_mtime).strftime("%Y-%m-%d %H:%M"),
         "app":     app or ""}
        for f in files[:30]
    ]


@app.delete("/api/reports/{filename}")
async def delete_report(filename: str, app: str = None):
    if ".." in filename or "/" in filename:
        return JSONResponse({"error": "invalid filename"}, status_code=400)
    if not app:
        return JSONResponse({"error": "app required"}, status_code=400)
    rdir = Path(APPS_DIR) / app / "reports"
    path = rdir / filename
    if not path.exists():
        return JSONResponse({"error": "not found"}, status_code=404)
    path.unlink()
    json_path = path.with_suffix(".json")
    if json_path.exists():
        json_path.unlink()
    return {"deleted": filename}


@app.delete("/api/reports")
async def delete_all_reports(app: str = None):
    if not app:
        return {"deleted": 0}
    rdir = Path(APPS_DIR) / app / "reports"
    deleted = 0
    for f in rdir.glob("report_*.html"):
        f.unlink(); deleted += 1
        json_path = f.with_suffix(".json")
        if json_path.exists():
            json_path.unlink()
    return {"deleted": deleted}


# Serve per-app report files: /app-reports/<appname>/<filename>
from fastapi.responses import FileResponse
@app.get("/app-reports/{app_name}/{filename}")
async def serve_app_report(app_name: str, filename: str):
    if ".." in app_name or ".." in filename:
        return JSONResponse({"error": "invalid path"}, status_code=400)
    path = Path(APPS_DIR) / app_name / "reports" / filename
    if not path.exists():
        return JSONResponse({"error": "not found"}, status_code=404)
    return FileResponse(str(path))


# ── Web UI ────────────────────────────────────────────────────────────────────

@app.get("/", response_class=HTMLResponse)
def index():
    html = UI_HTML.replace("__PROJECT_NAME__",     PROJECT_NAME) \
                  .replace("__PROJECT_SUBTITLE__", PROJECT_SUBTITLE) \
                  .replace("__PROJECT_TAG__",       PROJECT_TAG)
    return HTMLResponse(html)


UI_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8"/>
<meta name="viewport" content="width=device-width,initial-scale=1"/>
<title>__PROJECT_NAME__ — __PROJECT_SUBTITLE__</title>
<style>
*,*::before,*::after{box-sizing:border-box;margin:0;padding:0}
body{font-family:'Segoe UI',system-ui,sans-serif;background:#e5e7eb;color:#1e293b;min-height:100vh;display:flex;flex-direction:column}

/* ── Header ── */
header{background:linear-gradient(135deg,#990AE3,#791F82);border-bottom:none;padding:12px 24px;display:flex;align-items:center;justify-content:space-between;box-shadow:0 2px 16px rgba(153,10,227,.35);flex-shrink:0}
header h1{font-size:1.2rem;font-weight:700;color:#ffffff}
header h1 span{color:rgba(255,255,255,.85)}
.htag{font-size:.72rem;background:rgba(255,255,255,.18);color:#fff;border:1px solid rgba(255,255,255,.35);border-radius:999px;padding:3px 12px;font-weight:600}

/* ── Layout ── */
.layout{display:flex;flex:1;overflow:hidden;height:calc(100vh - 52px)}

/* ══ LEFT PANEL ══ */
.left{
  background:#eef0f3;
  border-right:1px solid #dee2e6;
  width:300px;
  min-width:300px;
  display:flex;
  flex-direction:column;
  overflow-y:auto;
  overflow-x:hidden;
}

/* Section blocks */
.lsec{
  padding:10px 12px;
  border-bottom:none;
}
.lsec:last-child{ border-bottom:none; flex:1; }

/* Section heading */
.lsec-title{
  font-size:.68rem;
  font-weight:700;
  color:#868e96;
  text-transform:uppercase;
  letter-spacing:.08em;
  margin-bottom:10px;
  display:flex;
  align-items:center;
  gap:6px;
}

/* Status row */
.status-badge{
  display:inline-flex;
  align-items:center;
  gap:7px;
  padding:6px 14px;
  border-radius:8px;
  font-size:.8rem;
  font-weight:600;
  width:100%;
  border:1px solid;
}
.s-idle   {background:#fff;color:#495057;border-color:#ced4da;}
.s-running{background:#e7f5ff;color:#1971c2;border-color:#a5d8ff;}
.s-done   {background:#ebfbee;color:#2f9e44;border-color:#b2f2bb;}
.s-error  {background:#fff5f5;color:#c92a2a;border-color:#ffc9c9;}
.dot{width:8px;height:8px;border-radius:50%;background:currentColor;flex-shrink:0;}
.dot.pulse{animation:pulse 1s infinite;}
@keyframes pulse{0%,100%{opacity:1}50%{opacity:.3}}

/* Form fields */
.lfield{ margin-bottom:10px; }
.lfield:last-child{ margin-bottom:0; }
.lfield-label{
  display:block;
  font-size:.72rem;
  font-weight:600;
  color:#495057;
  margin-bottom:5px;
}
.lfield-hint{
  font-size:.68rem;
  color:#adb5bd;
  margin-top:4px;
}

/* Text inputs */
.linput{
  width:100%;
  background:#fff;
  border:1px solid #ced4da;
  border-radius:6px;
  color:#212529;
  padding:8px 10px;
  font-size:.83rem;
  outline:none;
  transition:border-color .15s, box-shadow .15s;
  font-family:inherit;
}
.linput:focus{
  border-color:#4dabf7;
  box-shadow:0 0 0 3px rgba(77,171,247,.18);
}
.linput:disabled{
  background:#f8f9fa;
  color:#868e96;
  cursor:default;
  border-color:#e9ecef;
}
.linput::placeholder{ color:#ced4da; }

/* Inline edit row */
.edit-row{ display:flex; align-items:center; gap:6px; }
.edit-row .linput{ flex:1; min-width:0; }

/* Small buttons */
.btn-xs{
  padding:6px 10px;
  border-radius:6px;
  border:1px solid;
  font-size:.72rem;
  font-weight:600;
  cursor:pointer;
  white-space:nowrap;
  transition:all .15s;
  flex-shrink:0;
}
.btn-xs-blue{ background:#e7f5ff;color:#1971c2;border-color:#a5d8ff; }
.btn-xs-blue:hover{ background:#d0ebff; }
.btn-xs-green{ background:#fff;color:#2f9e44;border-color:#b2f2bb; }
.btn-xs-green:hover{ background:#ebfbee; }
.btn-xs-save{ background:#1971c2;color:#fff;border-color:#1971c2; }
.btn-xs-save:hover{ background:#1864ab; }
.btn-xs-save:disabled{ background:#a5d8ff;border-color:#a5d8ff;cursor:not-allowed; }
.btn-xs-cancel{ background:#fff;color:#868e96;border-color:#dee2e6; }
.btn-xs-cancel:hover{ background:#f1f3f5; }

/* Model chip */
.model-chip{
  display:inline-block;
  background:#fff;
  border:1px solid #dee2e6;
  border-radius:6px;
  padding:5px 10px;
  font-size:.75rem;
  color:#343a40;
  font-weight:500;
  width:100%;
  overflow:hidden;
  text-overflow:ellipsis;
  white-space:nowrap;
}

/* Run / Stop buttons */
.btn-run{
  width:100%;
  background:#1971c2;
  color:#fff;
  border:none;
  border-radius:8px;
  padding:11px 16px;
  font-size:.9rem;
  font-weight:700;
  cursor:pointer;
  display:flex;
  align-items:center;
  justify-content:center;
  gap:8px;
  box-shadow:0 2px 6px rgba(25,113,194,.25);
  transition:background .15s;
  letter-spacing:.01em;
}
.btn-run:hover{ background:#1864ab; box-shadow:0 3px 10px rgba(25,113,194,.35); }
.btn-run:disabled{ background:#a5d8ff;cursor:not-allowed;box-shadow:none; }
.btn-stop{
  width:100%;
  background:#fff5f5;
  color:#c92a2a;
  border:1px solid #ffc9c9;
  border-radius:8px;
  padding:9px 16px;
  font-size:.85rem;
  font-weight:600;
  cursor:pointer;
  display:none;
  align-items:center;
  justify-content:center;
  gap:6px;
  margin-top:7px;
  transition:background .15s;
}
.btn-stop:hover{ background:#fff0f0; }

/* Edit config button */
.btn-editcfg{
  width:100%;
  background:#fff;
  color:#2f9e44;
  border:1px solid #b2f2bb;
  border-radius:7px;
  padding:8px 12px;
  font-size:.78rem;
  font-weight:600;
  cursor:pointer;
  display:flex;
  align-items:center;
  justify-content:center;
  gap:6px;
  transition:all .15s;
  margin-top:10px;
}
.btn-editcfg:hover{ background:#ebfbee; }

/* Reports */
.rep-toolbar{
  display:flex;
  gap:6px;
  margin-bottom:9px;
}
.btn-rep{
  flex:1;
  padding:6px 8px;
  border-radius:6px;
  font-size:.72rem;
  font-weight:600;
  cursor:pointer;
  border:1px solid;
  transition:all .15s;
}
.btn-refresh{ background:#fff;color:#495057;border-color:#ced4da; }
.btn-refresh:hover{ background:#f8f9fa; }
.btn-delall{ background:#fff5f5;color:#c92a2a;border-color:#ffc9c9; }
.btn-delall:hover{ background:#fff0f0; }
.rep-list{
  display:flex;
  flex-direction:column;
  gap:5px;
  flex:1;
  overflow-y:auto;
  padding-right:2px;
  min-height:0;
}
.rep-list::-webkit-scrollbar{width:4px}
.rep-list::-webkit-scrollbar-track{background:#f1f3f5;border-radius:4px}
.rep-list::-webkit-scrollbar-thumb{background:#ced4da;border-radius:4px}
.rep-item{
  background:#fff;
  border:1px solid #dee2e6;
  border-radius:7px;
  padding:8px 10px;
  display:flex;
  align-items:center;
  gap:6px;
  transition:border-color .15s;
}
.rep-item:hover{ border-color:#a5d8ff; }
.rep-date{ font-size:.67rem;color:#adb5bd;flex-shrink:0;white-space:nowrap; }
.rep-name{ font-size:.72rem;color:#343a40;font-weight:500;flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap; }
.rep-open{ color:#1971c2;font-size:.72rem;font-weight:700;text-decoration:none;flex-shrink:0;padding:2px 6px;background:#e7f5ff;border-radius:4px; }
.rep-open:hover{ background:#d0ebff; }
.rep-del{ background:none;border:none;color:#ced4da;cursor:pointer;font-size:.85rem;flex-shrink:0;padding:2px 5px;border-radius:4px;line-height:1; }
.rep-del:hover{ color:#c92a2a;background:#fff5f5; }
.no-rep{ font-size:.75rem;color:#adb5bd;text-align:center;padding:14px 0; }

/* ── Right panel — LIGHT ── */
.right{display:flex;flex-direction:column;background:#f8fafc;overflow:hidden}
.right-body{display:flex;flex:1;overflow:hidden}
/* Terminal column */
.term-col{display:flex;flex-direction:column;flex:1;overflow:hidden}
.term-header{background:#fff;border-bottom:1px solid #e2e8f0;padding:10px 18px;display:flex;align-items:center;justify-content:space-between;flex-shrink:0;box-shadow:0 1px 3px rgba(0,0,0,.04)}
.term-title{font-size:.78rem;color:#64748b;font-weight:600}
.btn-clear{background:none;border:1px solid #e2e8f0;color:#94a3b8;border-radius:6px;padding:4px 10px;font-size:.72rem;cursor:pointer}
.btn-clear:hover{border-color:#94a3b8;color:#64748b}
#terminal{flex:1;overflow-y:auto;padding:16px 20px;font-family:'Fira Code','Cascadia Code','Consolas',monospace;font-size:.82rem;line-height:1.7;white-space:pre-wrap;word-break:break-all;background:#f8fafc;color:#334155}
.progress-wrap{padding:0 18px 8px;flex-shrink:0;display:none;background:#fff;border-bottom:1px solid #e2e8f0}
.progress-bar{height:3px;background:#e2e8f0;border-radius:2px;overflow:hidden}
.progress-fill{height:100%;background:linear-gradient(90deg,#3b82f6,#8b5cf6);width:0%;transition:width .3s;border-radius:2px}
/* Right sidebar: Reports + Results stacked */
.right-sidebar{
  display:flex;
  flex-direction:column;
  width:240px;
  min-width:240px;
  border-left:1px solid #e2e8f0;
  background:#f8fafc;
  overflow:hidden;
  flex-shrink:0;
}
.right-sidebar .panel-card{
  margin:8px 8px 4px;
  flex:1;
  min-height:0;
  overflow:hidden;
  display:flex;
  flex-direction:column;
}


/* Terminal line colors — light theme */
.l-dim  {color:#94a3b8}
.l-head {color:#0f172a;font-weight:700}
.l-sep  {color:#bfdbfe}
.l-step {color:#2563eb;font-weight:600}
.l-mcp  {color:#059669}
.l-auth {color:#d97706}
.l-tool {color:#7c3aed}
.l-res  {color:#64748b}
.l-pass {color:#16a34a;font-weight:700}
.l-fail {color:#dc2626;font-weight:700}
.l-warn {color:#d97706}
.l-done {color:#16a34a;font-weight:700}
.l-err  {color:#dc2626}
.l-ai   {color:#334155}

/* ── Config Editor Modal ── */
.modal-bg{display:none;position:fixed;inset:0;background:rgba(0,0,0,.4);backdrop-filter:blur(3px);z-index:100;align-items:center;justify-content:center}
.modal-bg.open{display:flex}
.modal-box{background:#fff;border-radius:14px;box-shadow:0 20px 60px rgba(0,0,0,.15);width:90%;max-width:720px;max-height:88vh;display:flex;flex-direction:column;overflow:hidden}
.modal-head{padding:16px 20px;border-bottom:1px solid #e5e7eb;display:flex;align-items:center;justify-content:space-between}
.modal-head h2{font-size:1rem;font-weight:700;color:#111827}
.modal-close{background:none;border:none;font-size:1.3rem;color:#9ca3af;cursor:pointer;line-height:1;padding:2px 6px;border-radius:4px}
.modal-close:hover{background:#f3f4f6;color:#374151}
.modal-body{flex:1;overflow:hidden;padding:16px 20px;display:flex;flex-direction:column;gap:10px}
.modal-body p{font-size:.78rem;color:#6b7280}
#cfg-editor{flex:1;min-height:340px;font-family:'Fira Code','Cascadia Code','Consolas',monospace;font-size:.83rem;border:1px solid #d1d5db;border-radius:8px;padding:12px;resize:none;outline:none;color:#1e293b;line-height:1.6;background:#fafafa}
#cfg-editor:focus{border-color:#3b82f6;box-shadow:0 0 0 3px rgba(59,130,246,.1)}
.modal-err{background:#fef2f2;border:1px solid #fca5a5;color:#dc2626;border-radius:6px;padding:8px 12px;font-size:.78rem;display:none}
.modal-foot{padding:12px 20px;border-top:1px solid #e5e7eb;display:flex;gap:8px;justify-content:flex-end}
.btn-modal-save{background:#3b82f6;color:#fff;border:none;border-radius:7px;padding:9px 20px;font-size:.85rem;font-weight:700;cursor:pointer}
.btn-modal-save:hover{background:#2563eb}
.btn-modal-cancel{background:#f3f4f6;color:#374151;border:1px solid #e5e7eb;border-radius:7px;padding:9px 16px;font-size:.85rem;font-weight:600;cursor:pointer}
.btn-modal-cancel:hover{background:#e5e7eb}
.save-ok{color:#16a34a;font-size:.78rem;font-weight:600;display:none;align-items:center;gap:4px}

/* ── Section Cards ── */
.panel-card{
  border-radius:10px;
  padding:14px 14px;
  margin:8px 10px;
  box-shadow:0 1px 4px rgba(0,0,0,.07);
}
/* Configuration card — light grey */
.card-config{
  background:#f4f5f7;
  border:1px solid #dde0e6;
}
/* Run Test card — light blue */
.card-run{
  background:#eff6ff;
  border:1px solid #bfdbfe;
}
/* Reports card — light green, fixed height so it never grows */
.card-reports{
  background:#f0fdf4;
  border:1px solid #bbf7d0;
  display:flex;
  flex-direction:column;
  flex:1;
  min-height:0;
  overflow:hidden;
}
.panel-card .lsec-title{
  margin-bottom:12px;
}
.card-config .lsec-title{ color:#4a5068; }
.card-run    .lsec-title{ color:#1d4ed8; }
.card-reports .lsec-title{ color:#15803d; }
</style>
</head>
<body>

<header>
  <h1>🧪 <span id="proj-name">__PROJECT_NAME__</span> — __PROJECT_SUBTITLE__</h1>
  <span class="htag">__PROJECT_TAG__</span>
</header>

<div class="layout">

  <!-- ══ LEFT PANEL ══ -->
  <div class="left">

    <!-- ── Status ── -->
    <div class="lsec">
      <div class="status-badge s-idle" id="status-badge">
        <div class="dot"></div>
        <span id="status-text">Idle</span>
      </div>
    </div>

    <!-- ── Configuration ── -->
    <div class="lsec">
    <div class="panel-card card-config">
      <div class="lsec-title">⚙️ Configuration</div>

      <!-- Application LOV -->
      <div class="lfield">
        <label class="lfield-label">Application</label>
        <select class="linput" id="app-select" onchange="onAppChange()"
                style="cursor:pointer;font-weight:600;color:#1e293b;background:#fff">
          <option value="">— select application —</option>
        </select>
      </div>

      <!-- Target URL — read-only with edit button -->
      <div class="lfield">
        <label class="lfield-label">Target URL</label>
        <div class="edit-row">
          <input class="linput" type="text" id="url-input" disabled placeholder="Select an application above"/>
          <button class="btn-xs btn-xs-blue" id="url-edit-btn" onclick="startEditUrl()" disabled title="Select an application first">✏️</button>
          <button class="btn-xs btn-xs-save" id="url-save-btn" style="display:none" onclick="saveUrl()">Save</button>
          <button class="btn-xs btn-xs-cancel" id="url-cancel-btn" style="display:none" onclick="cancelEditUrl()">✕</button>
        </div>
      </div>

      <!-- AI Model — read-only -->
      <div class="lfield">
        <label class="lfield-label">AI Model</label>
        <div class="model-chip" id="cfg-model">—</div>
      </div>

      <!-- Swagger URL — clickable link -->
      <div class="lfield" id="swagger-field" style="display:none">
        <label class="lfield-label">Swagger UI</label>
        <a id="swagger-link" href="#" target="_blank"
           style="display:inline-flex;align-items:center;gap:6px;
                  background:#f0fdf4;color:#16a34a;border:1px solid #bbf7d0;
                  border-radius:7px;padding:7px 12px;font-size:.78rem;
                  font-weight:600;text-decoration:none;transition:all .15s;
                  width:100%;box-sizing:border-box"
           onmouseover="this.style.background='#dcfce7'"
           onmouseout="this.style.background='#f0fdf4'">
          <span>📄</span>
          <span id="swagger-url-text" style="flex:1;overflow:hidden;
                text-overflow:ellipsis;white-space:nowrap">—</span>
          <span style="opacity:.6;font-size:.7rem">↗</span>
        </a>
      </div>

      <!-- Edit config — only active when app selected -->
      <button class="btn-editcfg" id="btn-editcfg" onclick="openConfigEditor()" disabled
              style="opacity:.45;cursor:not-allowed" title="Select an application first">
        📝 Edit config.json
      </button>
      <!-- Global AI provider — always active -->
      <button class="btn-editcfg" onclick="openAIProviderEditor()"
              style="margin-top:6px;background:#eff6ff;color:#1d4ed8;border-color:#bfdbfe"
              onmouseover="this.style.background='#dbeafe'" onmouseout="this.style.background='#eff6ff'">
        🤖 Global AI Provider
      </button>
    </div><!-- end card-config -->
    </div>

    <!-- ── Run ── -->
    <div class="lsec">
    <div class="panel-card card-run">
      <div class="lsec-title">▶ Run Test</div>

      <div class="lfield">
        <label class="lfield-label">Single Endpoint <span style="font-weight:400;color:#adb5bd;text-transform:none">(optional)</span></label>
        <input class="linput" type="text" id="single" placeholder="e.g. POST /api/phones"/>
        <div class="lfield-hint">Leave empty to run the full test suite</div>
      </div>

      <div class="lfield">
        <label class="lfield-label">Agent Instructions <span style="font-weight:400;color:#adb5bd;text-transform:none">(optional)</span></label>
        <textarea class="linput" id="agent-instructions" rows="4"
          placeholder="e.g. Only create Apple phones&#10;Use serial numbers in range SN-1000 to SN-1999&#10;Set price between 500 and 800&#10;Use model names starting with iPhone"
          style="resize:vertical;line-height:1.5;font-family:inherit;font-size:.8rem"></textarea>
        <div class="lfield-hint">Extra rules injected into every test run</div>
      </div>

      <button class="btn-run" id="btn-run" onclick="startRun()" disabled
              style="opacity:.55;cursor:not-allowed" title="Select an application first">▶&nbsp; Run Tests</button>
      <button class="btn-stop" id="btn-stop" onclick="stopRun()">⏹&nbsp; Stop</button>
    </div><!-- end card-run -->
    </div>

  </div>

  <!-- ══ RIGHT PANEL — light terminal ══ -->
  <div class="right">
    <div class="term-header">
      <span class="term-title" id="term-title">Ready — select an application and press ▶ Run Tests</span>
      <button class="btn-clear" onclick="clearTerm()">Clear</button>
    </div>
    <div class="progress-wrap" id="progress-wrap">
      <div class="progress-bar"><div class="progress-fill" id="progress-fill"></div></div>
    </div>
    <div class="right-body">
      <!-- Terminal column -->
      <div class="term-col">
        <div id="terminal"><span class="l-dim" id="term-placeholder">Output will appear here…</span></div>
      </div>
      <!-- Right sidebar: Reports + Test Results stacked -->
      <div class="right-sidebar">
        <!-- Reports card -->
        <div class="panel-card card-reports">
          <div class="lsec-title" style="color:#15803d">📋 Reports</div>
          <div class="rep-toolbar">
            <button class="btn-rep btn-refresh" onclick="loadReports()">↺ Refresh</button>
            <button class="btn-rep btn-delall" onclick="deleteAllReports()">🗑 Delete All</button>
          </div>
          <div class="rep-list" id="rep-list">
            <div class="no-rep">No reports yet</div>
          </div>
        </div>

      </div>
    </div>
  </div>

</div>

<!-- ══ Config Editor Modal ══ -->
<div class="modal-bg" id="cfg-modal" onclick="modalBgClick(event)">
  <div class="modal-box">
    <div class="modal-head">
      <h2>📝 Edit config.json</h2>
      <button class="modal-close" onclick="closeConfigEditor()">×</button>
    </div>
    <div class="modal-body">
      <p>Edit the JSON below. All changes are validated before saving. The file is updated immediately on Save.</p>
      <div class="modal-err" id="cfg-err"></div>
      <textarea id="cfg-editor" spellcheck="false"></textarea>
    </div>
    <div class="modal-foot">
      <span class="save-ok" id="save-ok">✅ Saved successfully</span>
      <button class="btn-modal-cancel" onclick="closeConfigEditor()">Cancel</button>
      <button class="btn-modal-save" onclick="saveConfigEditor()">💾 Save to config.json</button>
    </div>
  </div>
</div>

<!-- ══ Global AI Provider Modal ══ -->
<div class="modal-bg" id="ai-modal" onclick="if(event.target.id==='ai-modal')closeAIProviderEditor()">
  <div class="modal-box">
    <div class="modal-head">
      <h2>🤖 Global AI Provider</h2>
      <button class="modal-close" onclick="closeAIProviderEditor()">×</button>
    </div>
    <div class="modal-body">
      <p>This applies to <strong>all applications</strong> unless overridden in their own config.json.
         Edit the JSON fields below — <code>base_url</code>, <code>model</code>, and <code>api_key</code> are required.</p>
      <div class="modal-err" id="ai-err"></div>
      <textarea id="ai-editor" spellcheck="false"
        style="flex:1;min-height:260px;font-family:'Fira Code','Consolas',monospace;font-size:.83rem;border:1px solid #d1d5db;border-radius:8px;padding:12px;resize:none;outline:none;color:#1e293b;line-height:1.6;background:#fafafa;width:100%"></textarea>
    </div>
    <div class="modal-foot">
      <span class="save-ok" id="ai-save-ok">✅ Saved — all apps will use this provider</span>
      <button class="btn-modal-cancel" onclick="closeAIProviderEditor()">Cancel</button>
      <button class="btn-modal-save" onclick="saveAIProvider()">💾 Save Global Provider</button>
    </div>
  </div>
</div>

<script>
// ══════════════════════════════════════════════════════════
//  State
// ══════════════════════════════════════════════════════════
let currentRunId  = null;
let currentSource = null;
let passCount = 0, failCount = 0, skipCount = 0;
let _origUrl  = "";
// Tracks testId → last-seen status — prevents double-counting when the AI
// repeats RESULT lines in summaries or the final JSON block.
let _resultMap = new Map();
// Set to true once the FINAL TEST REPORT table starts streaming —
// at that point we rebuild the map from authoritative data only.
let _inFinalReport = false;
// Set to true once the "Total: N Passed: N Failed: N" line is seen —
// those counts override everything else.
let _finalCountsOverridden = false;

function _recomputeCounts() {
  if (_finalCountsOverridden) return;
  passCount = failCount = skipCount = 0;
  for (const s of _resultMap.values()) {
    if (s === 'PASS') passCount++;
    else if (s === 'FAIL') failCount++;
    else if (s === 'SKIP') skipCount++;
  }
}

// ══════════════════════════════════════════════════════════
//  Inline URL edit
// ══════════════════════════════════════════════════════════
function startEditUrl() {
  const inp = document.getElementById('url-input');
  _origUrl  = inp.value;
  inp.disabled = false;
  inp.focus();
  inp.select();
  document.getElementById('url-edit-btn').style.display   = 'none';
  document.getElementById('url-save-btn').style.display   = 'inline-flex';
  document.getElementById('url-cancel-btn').style.display = 'inline-flex';
}

function cancelEditUrl() {
  const inp    = document.getElementById('url-input');
  inp.value    = _origUrl;
  inp.disabled = true;
  document.getElementById('url-edit-btn').style.display   = 'inline-flex';
  document.getElementById('url-save-btn').style.display   = 'none';
  document.getElementById('url-cancel-btn').style.display = 'none';
}

async function saveUrl() {
  const inp = document.getElementById('url-input');
  const val = inp.value.trim();
  if (!val) { alert('URL cannot be empty'); return; }

  const saveBtn = document.getElementById('url-save-btn');
  saveBtn.disabled   = true;
  saveBtn.textContent = '…';

  const r = await fetch('/api/config/target', {
    method: 'PATCH',
    headers: {'Content-Type':'application/json'},
    body: JSON.stringify({base_url: val, app: _currentApp})
  });
  const data = await r.json();

  saveBtn.disabled   = false;
  saveBtn.textContent = '💾 Save';

  if (data.saved) {
    inp.disabled = true;
    document.getElementById('url-edit-btn').style.display   = 'inline-flex';
    document.getElementById('url-save-btn').style.display   = 'none';
    document.getElementById('url-cancel-btn').style.display = 'none';
    showToast('Base URL saved ✅');
    if (_currentApp) loadConfig(_currentApp);
  } else {
    alert('Error: ' + (data.error || 'Could not save'));
  }
}

// Allow Enter key to save
document.addEventListener('DOMContentLoaded', () => {
  document.getElementById('url-input').addEventListener('keydown', e => {
    if (e.key === 'Enter') saveUrl();
    if (e.key === 'Escape') cancelEditUrl();
  });
});

// ══════════════════════════════════════════════════════════
//  Config editor modal
// ══════════════════════════════════════════════════════════
async function openConfigEditor() {
  if (!_currentApp) { alert('Please select an application first.'); return; }
  const url  = `/api/config/raw?app=${encodeURIComponent(_currentApp)}`;
  const r    = await fetch(url);
  const data = await r.json();
  if (data.error) { alert('Could not load config: ' + data.error); return; }
  // Update modal title to show which app is being edited
  const appLabel = document.getElementById('app-select').selectedOptions[0]?.textContent || _currentApp;
  document.querySelector('#cfg-modal .modal-head h2').textContent = `📝 ${appLabel} — config.json`;
  document.getElementById('cfg-editor').value = data.content;
  document.getElementById('cfg-err').style.display  = 'none';
  document.getElementById('save-ok').style.display  = 'none';
  document.getElementById('cfg-modal').classList.add('open');
}

function closeConfigEditor() {
  document.getElementById('cfg-modal').classList.remove('open');
}

function modalBgClick(e) {
  if (e.target.id === 'cfg-modal') closeConfigEditor();
}

async function saveConfigEditor() {
  const content = document.getElementById('cfg-editor').value;
  const errEl   = document.getElementById('cfg-err');
  const okEl    = document.getElementById('save-ok');
  errEl.style.display = 'none';
  okEl.style.display  = 'none';

  // Client-side JSON validation
  try { JSON.parse(content); } catch(e) {
    errEl.textContent    = '❌ Invalid JSON: ' + e.message;
    errEl.style.display  = 'block';
    return;
  }

  const r    = await fetch('/api/config/raw', {
    method: 'POST',
    headers: {'Content-Type':'application/json'},
    body: JSON.stringify({content, app: _currentApp})
  });
  const data = await r.json();

  if (data.saved) {
    okEl.style.display = 'inline-flex';
    setTimeout(() => { okEl.style.display = 'none'; }, 3000);
    if (_currentApp) loadConfig(_currentApp);  // refresh URL + model display
  } else {
    errEl.textContent   = '❌ ' + (data.error || 'Save failed');
    errEl.style.display = 'block';
  }
}

// ══════════════════════════════════════════════════════════
//  Run management
// ══════════════════════════════════════════════════════════
async function startRun() {
  if (!_currentApp) {
    appendLine('⚠️  Please select an Application from the dropdown first.');
    return;
  }
  const single = document.getElementById('single').value.trim() || null;
  clearTerm();
  passCount = failCount = skipCount = 0;
  _resultMap = new Map();
  _inFinalReport = false;
  _finalCountsOverridden = false;
  setStatus('running', 'Running…');
  document.getElementById('btn-run').disabled = true;
  document.getElementById('btn-stop').style.display = 'block';
  // summary-bar removed
  document.getElementById('progress-wrap').style.display = 'block';
  animateProgress();

  const instructions = document.getElementById('agent-instructions').value.trim() || null;
  const r = await fetch('/api/run', {
    method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({
      single_test:        single,
      agent_instructions: instructions,
      app_folder:         _currentApp,
    })
  });
  const {run_id} = await r.json();
  currentRunId = run_id;
  document.getElementById('term-title').textContent =
    `Run ${run_id}${single ? ' → ' + single : ' (full suite)'}`;

  currentSource = new EventSource('/api/stream/' + run_id);
  currentSource.onmessage = e => {
    const line = JSON.parse(e.data);
    if (line === '__DONE__') { onRunDone(); return; }
    appendLine(line);
  };
  currentSource.onerror = () => onRunDone();
}

async function stopRun() {
  if (!currentRunId) return;
  await fetch('/api/stop/' + currentRunId, {method:'POST'});
  if (currentSource) currentSource.close();
  onRunDone(true);
}

function onRunDone(stopped=false) {
  if (currentSource) { currentSource.close(); currentSource = null; }
  document.getElementById('btn-run').disabled = false;
  document.getElementById('btn-stop').style.display = 'none';
  document.getElementById('progress-wrap').style.display = 'none';
  document.getElementById('progress-fill').style.width = '0%';
  if (stopped) {
    setStatus('error','Stopped');
    appendLine('\n⏹ Run stopped.');

    // Delay report loading (agent may still be writing file)
    setTimeout(loadReports, 1500);

    return;
  }
  // Use _resultMap counts — these are deduplicated by test ID so they
  // match what the agent actually recorded, not the raw stream line count.
  const total = passCount + failCount + skipCount;
  if (total > 0) {
    setStatus(
      failCount === 0 ? 'done' : 'error',
      failCount === 0
        ? `All ${passCount} passed ✅`
        : `${passCount} passed, ${failCount} failed ❌`
    );
    showSummary(passCount, failCount, skipCount);
  } else {
    setStatus('done', 'Completed');
  }
  loadReports();
}

// ══════════════════════════════════════════════════════════
//  Terminal
// ══════════════════════════════════════════════════════════
function appendLine(raw) {
  const term = document.getElementById('terminal');
  const span = document.createElement('span');
  span.className   = classify(raw);
  span.textContent = raw + '\n';
  term.appendChild(span);
  term.scrollTop = term.scrollHeight;

  // Count results by test ID — only count each unique ID once.
  // The AI may repeat RESULT lines in mid-run summaries and the final
  // JSON block, so naive line-counting gives inflated totals.
  // We keep a Map of testId → status and recompute counts from the map.
  const cleanRaw = raw.replace(/\*+RESULT\*+/gi, 'RESULT');

  // ── Source 1: pipe-format RESULT lines ───────────────────────────────
  const m = cleanRaw.match(/RESULT\s*\|\s*(T\d+)\s*\|\s*(PASS|FAIL|SKIP)/i);
  if (m) {
    const testId = m[1].toUpperCase();
    const status = m[2].toUpperCase();
    _resultMap.set(testId, status);   // last-seen status wins
    _recomputeCounts();
  }

  // ── Source 2: FINAL TEST REPORT table lines ───────────────────────────
  // Format:  ✅ T01    Description...   PASS
  //          ❌ T07    Description...   FAIL
  // These are authoritative — always emitted at end, always complete.
  // When we see the first one, clear the map and rebuild from scratch.
  const mFinal = cleanRaw.match(/[✅❌⚠️]\s+(T\d+)\s+.+?\s+(PASS|FAIL|SKIP)\s*$/i);
  if (mFinal) {
    if (!_inFinalReport) {
      // First final-report line — clear map and switch to authoritative mode
      _inFinalReport = true;
      _resultMap.clear();
    }
    _resultMap.set(mFinal[1].toUpperCase(), mFinal[2].toUpperCase());
    _recomputeCounts();
  }

  // ── Source 3: Total line from FINAL TEST REPORT ───────────────────────
  // Format:  Total: 28  Passed: 23  Failed: 5  Skipped: 0
  const mTotal = cleanRaw.match(/Total:\s*(\d+)\s+Passed:\s*(\d+)\s+Failed:\s*(\d+)\s+Skipped:\s*(\d+)/i);
  if (mTotal) {
    // Authoritative — override everything with the agent's own final tally
    passCount = parseInt(mTotal[2]);
    failCount = parseInt(mTotal[3]);
    skipCount = parseInt(mTotal[4]);
    _finalCountsOverridden = true;
  }
}

function classify(l) {
  if (/={8,}/.test(l))                                        return 'l-sep';
  if (/─{8,}/.test(l))                                       return 'l-sep';
  if (/\[END OF PLAN\]/i.test(l))                            return 'l-done';
  if (/proj8|Started|Target|Model|Mode|Auth/i.test(l) && l.includes(':')) return 'l-head';
  if (/^\[[\d\/]\]/.test(l.trim()))                           return 'l-step';
  if (/^\[MCP\]/.test(l.trim()))                              return 'l-mcp';
  if (/^\[Auth\]/.test(l.trim()))                             return 'l-auth';
  if (/^\[State\]/.test(l.trim()))                            return 'l-mcp';
  if (/^\s*>\s/.test(l))                                      return 'l-tool';
  if (/^\s*<\s/.test(l))                                      return 'l-res';
  if (/RESULT.*PASS/i.test(l))                                return 'l-pass';
  if (/RESULT.*FAIL/i.test(l))                                return 'l-fail';
  if (/RESULT.*SKIP/i.test(l))                                return 'l-warn';
  if (/AUTH TESTS SKIPPED/i.test(l))                          return 'l-warn';
  if (/Continue executing|Resume from/i.test(l))              return 'l-dim';
  if (/ERROR|Exception/i.test(l))                             return 'l-err';
  if (/WARNING|warn/i.test(l))                                return 'l-warn';
  if (/FINAL TEST REPORT|ALL PASSED/i.test(l))                return 'l-done';
  return 'l-ai';
}

function clearTerm() {
  document.getElementById('terminal').innerHTML = `<span class="l-dim">${_projName} output will appear here…</span>`;
  // summary-bar removed
}

// ══════════════════════════════════════════════════════════
//  Status / Progress / Summary
// ══════════════════════════════════════════════════════════
function setStatus(type, text) {
  const el = document.getElementById('status-badge');
  el.className = 'status-badge s-' + type;
  el.querySelector('.dot').className = 'dot' + (type==='running'?' pulse':'');
  document.getElementById('status-text').textContent = text;
}

let _pd=1, _pv=0;
function animateProgress() {
  if (document.getElementById('btn-run').disabled) {
    _pv += _pd * 1.5;
    if (_pv>=90||_pv<=0) _pd*=-1;
    document.getElementById('progress-fill').style.width = _pv + '%';
    setTimeout(animateProgress, 80);
  }
}

function showSummary(p,f,s) {
  const tot = p+f+s;
  const pct = tot ? Math.round(p/tot*100) : 0;
  // summary-bar removed — no-op
}

// ══════════════════════════════════════════════════════════
//  Reports
// ══════════════════════════════════════════════════════════
async function loadReports() {
  const appParam = _currentApp ? `?app=${encodeURIComponent(_currentApp)}` : '';
  const r    = await fetch(`/api/reports${appParam}`);
  const list = await r.json();
  const el   = document.getElementById('rep-list');
  if (!list.length) { el.innerHTML = '<div class="no-rep">No reports yet</div>'; return; }
  el.innerHTML = list.map(f => `
    <div class="rep-item">
      <span class="rep-date">${f.created}</span>
      <span class="rep-name" title="${f.name}">${f.name.replace('report_','').replace('.html','')}</span>
      <a class="rep-open" href="${f.path}" target="_blank">↗</a>
      <button class="rep-del" title="Delete" onclick="deleteReport('${f.name}')">✕</button>
    </div>`).join('');
}

async function deleteReport(filename) {
  if (!confirm('Delete ' + filename + '?')) return;
  const appParam = _currentApp ? `?app=${encodeURIComponent(_currentApp)}` : '';
  await fetch(`/api/reports/${encodeURIComponent(filename)}${appParam}`, {method:'DELETE'});
  loadReports();
}

async function deleteAllReports() {
  const n = document.querySelectorAll('.rep-item').length;
  if (!n) return;
  if (!confirm('Delete all ' + n + ' report(s)?')) return;
  const appParam = _currentApp ? `?app=${encodeURIComponent(_currentApp)}` : '';
  await fetch(`/api/reports${appParam}`, {method:'DELETE'});
  loadReports();
}

// ══════════════════════════════════════════════════════════
//  Config summary
// ══════════════════════════════════════════════════════════
// ══════════════════════════════════════════════════════════
//  Application selector & config
// ══════════════════════════════════════════════════════════
let _currentApp = null;

async function loadApplications() {
  try {
    const r    = await fetch('/api/applications');
    const list = await r.json();
    const sel  = document.getElementById('app-select');
    sel.innerHTML = '<option value="">— select application —</option>';

    if (list.length === 0) {
      // No applications folder or no subfolders found
      sel.innerHTML = '<option value="" disabled>No applications found</option>';
      const term = document.getElementById('terminal');
      term.innerHTML = `<span class="l-warn">⚠️  No applications found.\n\n`
        + `Create the folder structure:\n`
        + `  Orbyt/applications/phoneshop/config.json\n`
        + `  Orbyt/applications/postpaid/config.json\n\n`
        + `Each subfolder = one application with its own config.json\n`
        + `Then restart the webapp.</span>`;
      return;
    }

    list.forEach(a => {
      const opt = document.createElement('option');
      opt.value       = a.folder;
      opt.textContent = a.label;
      sel.appendChild(opt);
    });
    // Auto-select first app
    if (list.length > 0) {
      sel.value   = list[0].folder;
      _currentApp = list[0].folder;
      await loadConfig(list[0].folder);
      _enableAppButtons(true);
    }
  } catch(e) { console.error('loadApplications:', e); }
}

async function onAppChange() {
  const folder = document.getElementById('app-select').value;
  _currentApp  = folder || null;
  if (folder) {
    await loadConfig(folder);
    _enableAppButtons(true);
  } else {
    document.getElementById('url-input').value       = '';
    document.getElementById('cfg-model').textContent = '—';
    _enableAppButtons(false);
  }
  loadReports();   // show this app's reports
}

function _enableAppButtons(on) {
  // Edit URL button
  const editBtn = document.getElementById('url-edit-btn');
  editBtn.disabled = !on;
  // Edit config button
  const cfgBtn  = document.getElementById('btn-editcfg');
  cfgBtn.disabled = !on;
  cfgBtn.style.opacity = on ? '1' : '.45';
  cfgBtn.style.cursor  = on ? 'pointer' : 'not-allowed';
  cfgBtn.title = on ? '' : 'Select an application first';
  // Run button
  const runBtn = document.getElementById('btn-run');
  runBtn.disabled = !on;
  runBtn.style.opacity = on ? '1' : '.55';
  runBtn.style.cursor  = on ? 'pointer' : 'not-allowed';
  runBtn.title = on ? '' : 'Select an application first';
}

async function loadConfig(appFolder) {
  if (!appFolder) return;
  try {
    const r   = await fetch(`/api/config?app=${encodeURIComponent(appFolder)}`);
    const cfg = await r.json();
    document.getElementById('url-input').value      = cfg.target || '';
    document.getElementById('cfg-model').textContent = cfg.model  || '—';

    // Swagger URL
    const swaggerField = document.getElementById('swagger-field');
    const swaggerLink  = document.getElementById('swagger-link');
    const swaggerText  = document.getElementById('swagger-url-text');
    if (cfg.swagger_url) {
      swaggerLink.href       = cfg.swagger_url;
      swaggerText.textContent = cfg.swagger_url;
      swaggerField.style.display = 'block';
    } else {
      swaggerField.style.display = 'none';
    }
  } catch(e) {
    document.getElementById('url-input').value = 'Could not load config';
  }
}

let _projName = 'Orbyt';

async function loadProjectName() {
  try {
    const r    = await fetch('/api/info');
    const info = await r.json();
    _projName  = info.project_name || 'Orbyt';
    document.getElementById('proj-name').textContent = _projName;
    document.title = _projName + ' — API Test Runner';
    // Update placeholder text with real project name
    const ph = document.getElementById('term-placeholder');
    if (ph) ph.textContent = _projName + ' output will appear here…';
  } catch(e) {}
}

// ══════════════════════════════════════════════════════════
//  Toast
// ══════════════════════════════════════════════════════════
let _toastTimer;
function showToast(msg) {
  let t = document.getElementById('toast');
  if (!t) {
    t = document.createElement('div');
    t.id = 'toast';
    t.style.cssText = 'position:fixed;bottom:20px;right:20px;background:#16a34a;color:#fff;padding:10px 18px;border-radius:8px;font-size:.85rem;font-weight:600;box-shadow:0 4px 12px rgba(0,0,0,.15);z-index:999;transition:opacity .3s';
    document.body.appendChild(t);
  }
  t.textContent = msg;
  t.style.opacity = '1';
  clearTimeout(_toastTimer);
  _toastTimer = setTimeout(() => t.style.opacity = '0', 3000);
}

// ══════════════════════════════════════════════════════════
//  Global AI Provider modal
// ══════════════════════════════════════════════════════════
async function openAIProviderEditor() {
  const r    = await fetch('/api/ai-provider');
  const data = await r.json();
  if (data.error) { alert('Could not load: ' + data.error); return; }
  document.getElementById('ai-editor').value = data.content;
  document.getElementById('ai-err').style.display     = 'none';
  document.getElementById('ai-save-ok').style.display = 'none';
  document.getElementById('ai-modal').classList.add('open');
}

function closeAIProviderEditor() {
  document.getElementById('ai-modal').classList.remove('open');
}

async function saveAIProvider() {
  const content = document.getElementById('ai-editor').value;
  const errEl   = document.getElementById('ai-err');
  const okEl    = document.getElementById('ai-save-ok');
  errEl.style.display = 'none';
  okEl.style.display  = 'none';
  try { JSON.parse(content); } catch(e) {
    errEl.textContent = '❌ Invalid JSON: ' + e.message;
    errEl.style.display = 'block'; return;
  }
  const r    = await fetch('/api/ai-provider', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({content})
  });
  const data = await r.json();
  if (data.saved) {
    okEl.style.display = 'inline-flex';
    setTimeout(() => { okEl.style.display = 'none'; }, 4000);
    if (_currentApp) loadConfig(_currentApp);  // refresh model chip
  } else {
    errEl.textContent   = '❌ ' + (data.error || 'Save failed');
    errEl.style.display = 'block';
  }
}

// ══════════════════════════════════════════════════════════
//  Init
// ══════════════════════════════════════════════════════════
loadApplications();
loadReports();
loadProjectName();
</script>
</body>
</html>
"""

if __name__ == "__main__":
    import uvicorn
    import sys as _sys, pathlib as _pl
    _sys.path.insert(0, str(_pl.Path(__file__).parent.parent))
    try:
        from port_config import get_port as _get_port
        _port = _get_port("Orbyt", fallback=7860)
    except Exception:
        _port = 7860
    print("\n" + "=" * 52)
    print(f"  {PROJECT_NAME} — {PROJECT_SUBTITLE}")
    print(f"  Open: http://localhost:{_port}")
    print("=" * 52 + "\n")
    uvicorn.run(app, host="0.0.0.0", port=_port)
