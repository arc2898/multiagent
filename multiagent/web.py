"""Local web dashboard: live quota monitor + model / thinking / dispatcher / colours / shell / mode controls + activity feed.

Security: binds to 127.0.0.1 only; every request needs the random token printed by /web; the Host header must be
the loopback address (blocks DNS-rebinding); POSTs must be JSON with a matching Origin. It can switch settings and
cancel a run, but it cannot approve tool actions, toggle auto-approve or submit tasks - those stay in the terminal.
"""
from __future__ import annotations

import json
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from .choices import EFFORT_LABELS, MODES
from .render import group_rows, with_labels
from .themes import SCHEMES, THEMES, css_variables


def build_state(s) -> dict:
    snap = s.manager.snapshot()
    st = s.settings
    plan = s.router.last_plan
    return {
        "settings": {"pinned": st.pinned, "effort": st.effort, "shell": st.shell, "mode": st.mode,
                     "auto_approve": st.auto_approve, "speak": st.speak, "auto_switch": st.auto_switch,
                     "dispatch": st.dispatch, "rewrite": st.rewrite, "theme": st.theme},
        "options": {"models": s.model_specs(), "efforts": [[k, v] for k, v in EFFORT_LABELS.items()],
                    "shells": list(s.shells), "modes": list(MODES), "themes": list(THEMES)},
        "status": [[k, v] for k, v in s.status_rows()],
        "last_plan": plan.summary() if plan and plan.model else None,
        "busy": s.busy,
        "workdir": s.workdir,
        "groups": group_rows(snap),
        "slots": with_labels(snap),
        "events": [{"t": t, "kind": k, "text": x} for t, k, x in list(s.manager.events)[-80:]],
        "chat": [{"t": t, "kind": k, "text": x[:3000], "via": v} for t, k, x, v in list(s.log)[-60:]],
        "changes": [{"file": r, "add": a, "del": d} for r, a, d, _ in s.tools.changes()],
        "plan": s.plan,
    }


def _flag(body: dict, name: str):
    """A true / false setting from the page; anything else is refused (the string "false" is not False)."""
    if not isinstance(body[name], bool):
        raise ValueError(f"{name} must be true or false")
    return body[name]


def apply_settings(s, body: dict) -> str | None:
    """Returns an error string or None. Every setting goes through the same Session methods the commands and the
    Settings page use, so the checks, the remembered choice and the wording are the same here."""
    try:
        if "pinned" in body:
            s.set_model(None if body["pinned"] in (None, "") else str(body["pinned"]))
        if "effort" in body:
            s.set_effort(body["effort"])
        if "shell" in body:
            s.set_shell(str(body["shell"]))
        if "mode" in body:
            s.set_mode(str(body["mode"]))
        if "auto_switch" in body:
            s.set_auto_switch(_flag(body, "auto_switch"))
        if "dispatch" in body:
            s.set_dispatch(_flag(body, "dispatch"))
        if "rewrite" in body:
            s.set_rewrite(_flag(body, "rewrite"))
        if "theme" in body:
            s.set_theme(body["theme"])
    except ValueError as e:
        return str(e)
    if body.get("cancel"):
        s.agent.cancel()
    if body.get("revive"):
        s.manager.revive(str(body["revive"]))
    return None


def make_handler(s, token: str, port_ref: list):
    class H(BaseHTTPRequestHandler):
        server_version = "multiagent"

        def log_message(self, *a):          # keep the terminal clean
            pass

        def _ok_host(self) -> bool:
            host = (self.headers.get("Host") or "").lower()
            return host in (f"127.0.0.1:{port_ref[0]}", f"localhost:{port_ref[0]}")

        def _authed(self) -> bool:
            q = parse_qs(urlparse(self.path).query)
            got = self.headers.get("X-Token") or (q.get("t") or [""])[0]
            return secrets.compare_digest(got.encode(), token.encode())

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self' 'unsafe-inline'; connect-src 'self'")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, obj) -> None:
            self._send(code, json.dumps(obj).encode(), "application/json")

        def do_GET(self):
            if not self._ok_host():
                return self._send(403, b"bad host", "text/plain")
            if not self._authed():
                return self._send(401, b"missing or wrong token - use the link printed by /web", "text/plain")
            path = urlparse(self.path).path
            if path == "/":
                return self._send(200, page_for(s).encode(), "text/html; charset=utf-8")
            if path == "/api/state":
                return self._json(200, build_state(s))
            self._send(404, b"not found", "text/plain")

        def do_POST(self):
            if not self._ok_host():
                return self._send(403, b"bad host", "text/plain")
            if not self._authed():
                return self._send(401, b"unauthorized", "text/plain")
            origin = self.headers.get("Origin")
            if origin and origin not in (f"http://127.0.0.1:{port_ref[0]}", f"http://localhost:{port_ref[0]}"):
                return self._send(403, b"bad origin", "text/plain")
            if "application/json" not in (self.headers.get("Content-Type") or ""):
                return self._send(415, b"json only", "text/plain")
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(min(n, 10_000)) or b"{}")
                assert isinstance(body, dict)
            except Exception:
                return self._json(400, {"error": "bad json"})
            if urlparse(self.path).path != "/api/set":
                return self._send(404, b"not found", "text/plain")
            err = apply_settings(s, body)
            if err:
                return self._json(400, {"error": err})
            self._json(200, build_state(s))
    return H


def start_dashboard(s) -> str:
    """Start the dashboard once per session; asking again repeats the same line. (The running server is remembered on
    the session itself: a table keyed by id(session) hands a *new* session a dead server's address once Python reuses
    the id.)"""
    if getattr(s, "web_server", None) is not None and getattr(s, "web_line", None):
        return s.web_line
    token = secrets.token_urlsafe(18)
    port_ref = [0]
    want = int(s.cfg.web.get("port", 8765))
    handler = make_handler(s, token, port_ref)
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", want), handler)
    except OSError:
        srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port_ref[0] = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True, name="multiagent-web").start()
    s.web_server = srv
    s.web_line = f"dashboard: http://127.0.0.1:{port_ref[0]}/?t={token}"
    return s.web_line


PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>multiagent</title>
<style id="scheme">:root{/*SCHEME*/}</style>
<style>
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.45 system-ui,-apple-system,Segoe UI,Roboto,sans-serif}
header{position:sticky;top:0;z-index:5;background:var(--panel);border-bottom:1px solid var(--border);padding:10px 16px;display:flex;flex-wrap:wrap;gap:10px;align-items:center}
header h1{font-size:15px;margin:0 8px 0 0;letter-spacing:.3px}
label{color:var(--dim);font-size:12px;display:flex;gap:6px;align-items:center}
select,button{background:var(--surface);color:var(--fg);border:1px solid var(--border);border-radius:8px;padding:5px 9px;font:inherit}
button{cursor:pointer} button:hover{border-color:var(--accent)}
button.danger{border-color:var(--bad);color:var(--bad)}
.state{margin-left:auto;font-size:12px;color:var(--dim)}
.dot{display:inline-block;width:8px;height:8px;border-radius:50%;background:var(--dim);margin-right:6px}
.busy .dot{background:var(--accent);animation:p 1s infinite}.off .dot{background:var(--bad)}
@keyframes p{50%{opacity:.25}}
main{display:grid;grid-template-columns:minmax(0,3fr) minmax(0,2fr);gap:14px;padding:14px 16px;max-width:1500px;margin:0 auto}
@media (max-width:980px){main{grid-template-columns:1fr}}
section{background:var(--panel);border:1px solid var(--border);border-radius:12px;padding:12px 14px;min-width:0}
h2{font-size:12px;text-transform:uppercase;letter-spacing:.08em;color:var(--dim);margin:0 0 8px}
table{width:100%;border-collapse:collapse}th{font-size:11px;color:var(--dim);text-align:left;font-weight:600;padding:4px 6px}
td{padding:6px 5px;border-top:1px solid var(--border);white-space:nowrap}
td:first-child{white-space:normal;overflow-wrap:anywhere;min-width:140px}
tr.row{cursor:pointer}tr.row:hover{background:var(--surface)}tr.pin td:first-child{color:var(--accent);font-weight:600}
.bar{position:relative;width:80px;height:16px;border-radius:5px;background:var(--surface);overflow:hidden;display:inline-block;vertical-align:middle}
.fill{height:100%;opacity:.5}.bar span{position:absolute;inset:0;font-size:10.5px;text-align:center;line-height:16px}
.ok{color:var(--ok)}.warn{color:var(--warn)}.bad{color:var(--bad)}.dim{color:var(--dim)}
.feed{max-height:340px;overflow:auto;font:12px/1.5 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
.feed div{padding:1px 0;white-space:pre-wrap;word-break:break-word}
.k-assistant{color:var(--fg)}.k-tool,.k-result,.k-call,.k-thought{color:var(--dim)}.k-error,.k-key{color:var(--bad)}
.k-limit,.k-wait{color:var(--warn)}.k-model,.k-btw,.k-route,.k-dispatch,.k-models{color:var(--accent)}.k-user{color:var(--accent);font-weight:600}.k-system{color:var(--accent)}
.status{display:grid;grid-template-columns:max-content 1fr;gap:2px 12px;font-size:13px}
.status b{color:var(--dim);font-weight:600}
details summary{cursor:pointer;color:var(--dim);font-size:12px;margin:8px 0 4px}
.plan{white-space:pre-wrap;font-size:13px;max-height:300px;overflow:auto}
.empty{color:var(--dim);font-size:13px}
</style></head><body>
<header>
  <h1>multiagent</h1>
  <label>mode <select id="mode"></select></label>
  <label>model <select id="model"></select></label>
  <label>thinking <select id="effort"></select></label>
  <label>shell <select id="shell"></select></label>
  <label>dispatcher <input type="checkbox" id="disp"></label>
  <label>briefs <input type="checkbox" id="brief"></label>
  <label>auto-switch <input type="checkbox" id="autosw"></label>
  <label>colours <select id="theme"></select></label>
  <button id="cancel" class="danger">Cancel run</button>
  <div class="state" id="state"><span class="dot"></span><span id="stext">connecting…</span></div>
</header>
<main>
  <div style="display:grid;gap:14px;align-content:start;min-width:0">
    <section><h2>Status</h2><div class="status" id="status"></div></section>
    <section><h2>Quota <span class="dim" style="text-transform:none;letter-spacing:0">· click a row to use only that model</span></h2>
      <div style="overflow:auto"><table id="quota"></table></div>
      <details><summary>Every key on every model</summary><div style="overflow:auto"><table id="slots"></table></div></details>
    </section>
    <section><h2>Conversation</h2><div class="feed" id="chat"></div></section>
  </div>
  <div style="display:grid;gap:14px;align-content:start;min-width:0">
    <section><h2>Router events</h2><div class="feed" id="events"></div></section>
    <section><h2>Changes</h2><div id="changes"></div></section>
    <section><h2>Plan</h2><div class="plan" id="plan"></div></section>
  </div>
</main>
<script>
const SCHEME_CSS=/*SCHEMES*/{};
const T=new URLSearchParams(location.search).get('t');
const $=id=>document.getElementById(id);
async function api(body){
  const r=await fetch(body?'/api/set':'/api/state',{method:body?'POST':'GET',headers:{'X-Token':T,...(body?{'Content-Type':'application/json'}:{})},body:body?JSON.stringify(body):undefined});
  if(!r.ok)throw new Error(r.status);return r.json();
}
function el(tag,cls,text){const e=document.createElement(tag);if(cls)e.className=cls;if(text!==undefined)e.textContent=text;return e}
const compact=n=>n>=1e6?(n/1e6).toFixed(1).replace('.0','')+'M':n>=1e3?(n/1e3).toFixed(1).replace('.0','')+'k':String(n);
function bar(used,cap){
  const b=el('div','bar');
  if(!cap){b.appendChild(el('span','dim',used?compact(used):'–'));return b}
  const f=Math.min(1,used/cap),fill=el('div','fill');fill.style.width=(f*100)+'%';
  fill.style.background=f<.6?'var(--ok)':f<.9?'var(--warn)':'var(--bad)';
  b.appendChild(fill);b.appendChild(el('span','',compact(used)+'/'+compact(cap)));return b;
}
function setSelect(id,opts,val){            // opts: 'value' or ['value','label']
  const s=$(id);if(document.activeElement===s)return;
  const list=opts.map(o=>Array.isArray(o)?o:[o,o]);
  const key=JSON.stringify(list);if(s.dataset.k!==key){s.textContent='';list.forEach(([v,l])=>{const x=el('option','',l);x.value=v;s.appendChild(x)});s.dataset.k=key}
  s.value=val;
}
function setScheme(name){
  const css=SCHEME_CSS[name];if(!css||document.documentElement.dataset.scheme===name)return;
  $('scheme').textContent=':root{'+css+'}';document.documentElement.dataset.scheme=name;
}
function head(t,cols){t.textContent='';const tr=el('tr');cols.forEach(c=>tr.appendChild(el('th','',c)));t.appendChild(tr)}
function cell(tr,node){const td=el('td');if(typeof node==='string')td.textContent=node;else td.appendChild(node);tr.appendChild(td)}
function feed(id,items,fmt){
  const f=$(id),stick=f.scrollTop+f.clientHeight>=f.scrollHeight-30;f.textContent='';
  if(!items.length){f.appendChild(el('div','empty','nothing yet'))}
  items.forEach(i=>f.appendChild(el('div','k-'+i.kind,fmt(i))));
  if(stick)f.scrollTop=f.scrollHeight;
}
const hhmm=t=>new Date(t*1000).toLocaleTimeString([], {hour12:false});
const mark={user:'❯ ',assistant:'▸ ',tool:'  ⚙ ',route:'  → '};
function render(s){
  const st=s.settings,o=s.options;
  setScheme(st.theme);
  setSelect('mode',o.modes,st.mode);setSelect('model',['auto',...o.models],st.pinned||'auto');
  setSelect('effort',o.efforts,st.effort||'off');setSelect('shell',o.shells,st.shell);setSelect('theme',o.themes,st.theme);
  $('autosw').checked=!!st.auto_switch;$('disp').checked=!!st.dispatch;$('brief').checked=!!st.rewrite;
  $('state').className='state '+(s.busy?'busy':'');$('stext').textContent=(s.busy?'working':'idle')+' · '+s.workdir;
  const stat=$('status');stat.textContent='';
  s.status.forEach(([k,v])=>{stat.appendChild(el('b','',k));stat.appendChild(el('span','',v))});
  const q=$('quota');head(q,['model','keys','RPM','RPD','TPM','state']);
  s.groups.forEach(g=>{
    const name=g.provider+'/'+g.model,tr=el('tr','row'+(name===st.pinned?' pin':''));
    tr.onclick=()=>act({pinned:name===st.pinned?'auto':name});
    cell(tr,(name===st.pinned?'▶ ':'')+name);cell(tr,String(g.usable));
    cell(tr,bar(g.rpm_used,g.rpm));cell(tr,bar(g.rpd_used,g.rpd));cell(tr,bar(g.tpm_used,g.tpm));
    const sp=el('span',g.tone,g.label);
    cell(tr,sp);q.appendChild(tr);
  });
  const sl=$('slots');head(sl,['model','key','RPM','RPD','TPM','state']);
  s.slots.forEach(x=>{const tr=el('tr');cell(tr,x.provider+'/'+x.model);cell(tr,x.key);
    cell(tr,bar(x.rpm_used,x.rpm));cell(tr,bar(x.rpd_used,x.rpd));cell(tr,bar(x.tpm_used,x.tpm));
    cell(tr,el('span',x.tone,x.label));sl.appendChild(tr)});
  feed('events',s.events,e=>hhmm(e.t)+'  '+e.text);
  feed('chat',s.chat.filter(c=>c.kind!=='result'),c=>(mark[c.kind]||'')+c.text);
  const ch=$('changes');ch.textContent='';
  if(!s.changes.length)ch.appendChild(el('div','empty','No file changes yet.'));
  s.changes.forEach(c=>{const d=el('div');d.appendChild(el('span','',c.file+'  '));d.appendChild(el('span','ok','+'+c.add+' '));d.appendChild(el('span','bad','-'+c.del));ch.appendChild(d)});
  $('plan').textContent=s.plan||'No plan yet. In the terminal: /plan <task>';
}
async function act(b){try{render(await api(b))}catch(e){$('stext').textContent='error '+e.message}}
['mode','model','effort','shell','theme'].forEach(k=>$(k).onchange=e=>act({[k==='model'?'pinned':k]:e.target.value}));
$('autosw').onchange=e=>act({auto_switch:e.target.checked});
$('disp').onchange=e=>act({dispatch:e.target.checked});
$('brief').onchange=e=>act({rewrite:e.target.checked});
$('cancel').onclick=()=>act({cancel:true});
async function tick(){try{render(await api())}catch(e){$('state').className='state off';$('stext').textContent='disconnected - is multiagent still running?'}setTimeout(tick,1000)}
tick();
</script></body></html>
"""


def page_for(s) -> str:
    """The page with the colour scheme in place from the first paint (the script switches it when you change it)."""
    css = {name: css_variables(name) for name in THEMES}
    return (PAGE.replace("/*SCHEME*/", css[s.settings.theme])
            .replace("/*SCHEMES*/{}", json.dumps(css)))
# Updated 2026-10-28
