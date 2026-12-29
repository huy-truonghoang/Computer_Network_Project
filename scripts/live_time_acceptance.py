"""Isolated localhost acceptance: Uvicorn, real DeviceClient, real Chromium DOM.

No production data or enrollment is used; browser profile and keys are temporary.
Run on Windows with the baseline Python dependencies and Chrome installed.
"""
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from uuid import uuid4

import httpx
from websockets.sync.client import connect

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from agent.ogk_agent.network.device_client import DeviceClient, enroll
from agent.ogk_agent.service.console import forward_time_request, forward_tray_data
from agent.ogk_agent.tray.w4_report_sync import request_rows
from contracts.display_time import format_timestamp


def port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_for(fn, seconds=20):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            result = fn()
            if result:
                return result
        except (OSError, httpx.HTTPError):
            pass
        time.sleep(0.15)
    raise RuntimeError("Timed out waiting for local lab component")


def stop(p):
    if p is not None and p.poll() is None:
        p.terminate()
        try:
            p.wait(timeout=5)
        except subprocess.TimeoutExpired:
            p.kill(); p.wait(timeout=5)


def main():
    with tempfile.TemporaryDirectory(prefix="ogk-time-live-") as td:
        lab = Path(td)
        store = lab / "store"; store.mkdir()
        server_port, debug_port = port(), port()
        origin = f"http://127.0.0.1:{server_port}"
        env = {**os.environ, "PYTHONPATH": str(ROOT)+os.pathsep+str(ROOT/"server/ogk_server"),
               "OGK_REQUIRE_TLS":"0", "OGK_REQUIRE_HTTPS":"0", "COOKIE_SECURE":"0"}
        for key in ("SERVER_AES_GCM_KEY", "POLICY_HMAC_SECRET", "COMMAND_HMAC_MASTER_KEY", "DEVICE_JWT_SECRET"):
            env[key] = secrets.token_hex(32)
        server = browser = None
        with (lab/"server.log").open("w", encoding="utf8") as log:
            def start_server():
                proc = subprocess.Popen([sys.executable,"-B","-m","uvicorn","main:app","--host","127.0.0.1","--port",str(server_port),"--no-access-log"],cwd=store,env=env,stdout=log,stderr=log,creationflags=subprocess.CREATE_NO_WINDOW)
                wait_for(lambda:httpx.get(origin+"/health",timeout=1).status_code==200)
                return proc
            try:
                server=start_server()
                with httpx.Client(base_url=origin,timeout=5) as api:
                    account={"username":"timezone-lab", "password":secrets.token_urlsafe(24)}
                    def req(method,path,**kw):
                        r=api.request(method,path,**kw);r.raise_for_status();return r.json()
                    parent=req("POST","/parents",json=account)
                    session=req("POST","/auth/login",json=account)
                    headers={"X-CSRF-Token":session["csrf_token"]}
                    child=req("POST",f"/parents/{parent['id']}/children",headers=headers,json={"display_name":"Time Lab"})
                    child_path=f"/children/{child['id']}"
                    code=req("POST","/enrollment-codes",headers=headers,json={"child_id":child["id"]})
                    device_id,_=enroll(lab/"agent",origin,code["enrollment_code"],"Local Windows lab",secrets.token_hex(16))
                    dev=DeviceClient.load(lab/"agent",env["POLICY_HMAC_SECRET"].encode())
                    first=forward_time_request(dev,{"request_key":str(uuid4()),"minutes":15,"note":"timezone-live"})
                    assert first["ok"],first
                    second=forward_tray_data(dev,{"type":"unblock_mistake","request_key":str(uuid4()),"target":"mines.exe","note":"timezone-live"})
                    assert second["ok"],second
                    parent_rows=req("GET",child_path+"/requests")["items"]
                    device_data=forward_tray_data(dev,{"type":"get_requests"})["data"]
                    assert parent_rows==device_data["items"]
                    live_rows=request_rows(device_data["items"],device_data["timezone"])
                    for row in live_rows:
                        stamp=datetime.fromisoformat(row["created_at"].replace("Z","+00:00"))
                        assert abs((datetime.now(timezone.utc)-stamp).total_seconds())<30
                        print("LIVE local HTTP + Agent request:",row["request_type"],row["created_at"],row["display_created_at"],flush=True)
                    stop(server);server=None
                    offline=forward_tray_data(dev,{"type":"get_requests"})
                    assert not offline["ok"],offline
                    server=start_server()
                    recovered=forward_tray_data(dev,{"type":"get_requests"})
                    assert recovered["ok"] and recovered["data"]["items"]==parent_rows,recovered
                    print("REAL HTTP stop/restart: same DB and temporary Agent pairing reconnects, request data preserved",flush=True)
                    edge=Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe")
                    browser=subprocess.Popen([str(edge),"--headless=new","--disable-gpu","--no-first-run","--no-default-browser-check","--remote-debugging-address=127.0.0.1",f"--remote-debugging-port={debug_port}","--remote-allow-origins=*",f"--user-data-dir={lab/'browser'}",origin+"/family#requests"],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,creationflags=subprocess.CREATE_NO_WINDOW)
                    tabs=wait_for(lambda:httpx.get(f"http://127.0.0.1:{debug_port}/json/list",timeout=1).json())
                    page=next(t for t in tabs if t["type"]=="page" and "/family" in t["url"])
                    with connect(page["webSocketDebuggerUrl"],open_timeout=5) as ws:
                        seq=0
                        def cdp(method,params=None):
                            nonlocal seq
                            seq+=1; ident=seq
                            ws.send(json.dumps({"id":ident,"method":method,"params":params or {}}))
                            while True:
                                msg=json.loads(ws.recv(timeout=8))
                                if msg.get("id")==ident:
                                    if "error" in msg:raise RuntimeError(msg["error"])
                                    return msg["result"]
                        def js(expression):
                            result=cdp("Runtime.evaluate",{"expression":expression,"awaitPromise":True,"returnByValue":True})
                            if "exceptionDetails" in result:raise RuntimeError(result["exceptionDetails"].get("text"))
                            return result["result"].get("value")
                        js("document.readyState")
                        cdp("Emulation.setTimezoneOverride",{"timezoneId":"America/Los_Angeles"})
                        wait_for(lambda:js("typeof formatDateTime==='function' && !!document.getElementById('login')"))
                        js("(async()=>{document.getElementById('username').value="+json.dumps(account["username"])+";document.getElementById('password').value="+json.dumps(account["password"])+";await document.getElementById('login').onsubmit({preventDefault(){}});})()")
                        wait_for(lambda:js("typeof path==='string' && !!policy && !document.getElementById('controls').hidden"))
                        js("inbox(1)")
                        dom=js("document.getElementById('requests').innerText")
                        for row in live_rows:
                            # Both displays can differ in punctuation/padding; compare local civil time.
                            clock,date=row["display_created_at"].split()
                            assert clock in dom and date in dom,(clock,date,dom)
                        print("REAL CHROME DOM request timestamps match Tray formatter, browser TZ America/Los_Angeles",flush=True)
                        for ts,expected_time,expected_date in [("2026-12-28T16:13:05","23:13:05","28/12/2026"),("2026-12-28T17:00:00Z","00:00:00","29/12/2026"),("2026-12-28T23:13:05+07:00","23:13:05","28/12/2026")]:
                            rendered=js("formatDateTime("+json.dumps(ts)+")")
                            assert expected_time in rendered and expected_date in rendered,rendered
                        print("REAL CHROME legacy UTC, explicit offset, midnight PASS",flush=True)
                    stop(browser);browser=None
            finally:
                stop(browser);stop(server)


if __name__=="__main__":
    main()
