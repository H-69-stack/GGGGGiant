# -*- coding: utf-8 -*-
"""使用本机 Microsoft Edge Headless CDP 从运行中的 GiantTubeApp 截取高清界面截图。"""
from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

import requests
import websocket

BASE_URL = "http://127.0.0.1:5890"
EDGE_EXE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
CDP_PORT = 9233
OUT_DIR = Path(__file__).resolve().parent / "manual_assets" / "shots"
OUT_DIR.mkdir(parents=True, exist_ok=True)


class CdpClient:
    def __init__(self, ws_url: str):
        self.ws = websocket.create_connection(ws_url, timeout=20)
        self._id = 0

    def call(self, method: str, params: dict | None = None) -> dict:
        self._id += 1
        cid = self._id
        payload = {"id": cid, "method": method}
        if params:
            payload["params"] = params
        self.ws.send(json.dumps(payload))
        while True:
            raw = self.ws.recv()
            msg = json.loads(raw)
            if msg.get("id") == cid:
                if "error" in msg:
                    raise RuntimeError(f"CDP {method} error: {msg['error']}")
                return msg.get("result", {})

    def eval_js(self, expr: str):
        res = self.call("Runtime.evaluate", {"expression": expr, "returnByValue": True, "awaitPromise": True})
        return res.get("result", {}).get("value")

    def screenshot(self, path: Path):
        res = self.call("Page.captureScreenshot", {"format": "png", "fromSurface": True})
        data = base64.b64decode(res["data"])
        path.write_bytes(data)
        print(f"SHOT {path.name} ({len(data)/1024:.1f} KB)")

    def close(self):
        try:
            self.ws.close()
        except Exception:
            pass


def wait_for_cdp(port: int, timeout: float = 15.0) -> str:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            r = requests.get(f"http://127.0.0.1:{port}/json/list", timeout=2)
            if r.status_code == 200:
                tabs = [t for t in r.json() if t.get("type") == "page"]
                if tabs:
                    return tabs[0]["webSocketDebuggerUrl"]
        except Exception:
            pass
        time.sleep(0.3)
    raise RuntimeError("Timed out waiting for Edge CDP")


def wait_ready(cdp: CdpClient, expected_path: str | None = None, wait_sec: float = 1.6):
    deadline = time.time() + 12.0
    while time.time() < deadline:
        state = cdp.eval_js("document.readyState")
        loc = cdp.eval_js("window.location.pathname")
        if state == "complete" and (expected_path is None or loc == expected_path):
            break
        time.sleep(0.25)
    time.sleep(wait_sec)


def capture_all():
    if not Path(EDGE_EXE).is_file():
        raise FileNotFoundError(f"Edge not found: {EDGE_EXE}")

    tmp_profile = tempfile.mkdtemp(prefix="gtapp_manual_edge_")
    proc = subprocess.Popen(
        [
            EDGE_EXE,
            "--headless=new",
            "--disable-gpu",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-extensions",
            "--window-size=1440,900",
            "--force-device-scale-factor=1.5",
            f"--remote-debugging-port={CDP_PORT}",
            f"--user-data-dir={tmp_profile}",
            "about:blank",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    cdp = None
    try:
        ws_url = wait_for_cdp(CDP_PORT)
        cdp = CdpClient(ws_url)
        cdp.call("Page.enable")
        cdp.call("Runtime.enable")
        cdp.call("Emulation.setDeviceMetricsOverride", {
            "width": 1440,
            "height": 900,
            "deviceScaleFactor": 1.5,
            "mobile": False,
        })

        # 1. 未登录态登录页
        cdp.call("Page.navigate", {"url": f"{BASE_URL}/login"})
        wait_ready(cdp, "/login", 1.8)
        cdp.screenshot(OUT_DIR / "01_login.png")

        # 2. 通过页面真实表单登录 admin
        login_js = """
        (() => {
          const inputs = Array.from(document.querySelectorAll('input'));
          const setVal = (el, val) => {
            const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
            setter.call(el, val);
            el.dispatchEvent(new Event('input', { bubbles: true }));
            el.dispatchEvent(new Event('change', { bubbles: true }));
          };
          const userInput = inputs.find(i => i.type === 'text' || i.type === 'number' || !i.type);
          const pwdInput = inputs.find(i => i.type === 'password');
          if (!userInput || !pwdInput) return 'NO_INPUTS';
          setVal(userInput, 'admin');
          setVal(pwdInput, 'Admin@2027');
          const btn = Array.from(document.querySelectorAll('button')).find(b => b.innerText.includes('登录'));
          if (!btn) return 'NO_BTN';
          btn.click();
          return 'CLICKED';
        })()
        """
        res = cdp.eval_js(login_js)
        print("Login action:", res)
        wait_ready(cdp, "/", 2.4)
        cur_path = cdp.eval_js("window.location.pathname")
        print("After login path:", cur_path)
        if cur_path != "/":
            raise RuntimeError(f"Login did not navigate to dashboard, current={cur_path}")
        cdp.screenshot(OUT_DIR / "02_dashboard.png")

        # 3. 上传分析 - 模型文件上传（展开「计算后端」折叠条）
        cdp.call("Page.navigate", {"url": f"{BASE_URL}/upload/model"})
        wait_ready(cdp, "/upload/model", 2.4)
        cdp.eval_js("""
        (() => {
          const row = document.querySelector('.gpu-summary-row');
          if (row) row.click();
          return !!row;
        })()
        """)
        time.sleep(1.5)
        cdp.screenshot(OUT_DIR / "03_model_upload.png")

        # 4. 上传分析 - 批量排队测量
        pages = [
            ("/upload/batch", "04_batch_upload.png", 2.2),
            ("/pp/optimization", "05_optimization.png", 2.2),
            ("/normal/calculate", "06_normal_calc.png", 2.0),
            ("/tp/calculate", "07_tp_calc.png", 2.0),
            ("/taper/calculate", "08_taper_calc.png", 2.0),
            ("/rfm/load-data", "09_rfm_load.png", 2.0),
            ("/admin/deployment", "10_deployment.png", 2.2),
        ]
        for path, fname, wait_s in pages:
            cdp.call("Page.navigate", {"url": f"{BASE_URL}{path}"})
            wait_ready(cdp, path, wait_s)
            loc = cdp.eval_js("window.location.pathname")
            if loc != path:
                print(f"WARN: requested {path}, landed on {loc}")
            cdp.screenshot(OUT_DIR / fname)

    finally:
        if cdp is not None:
            cdp.close()
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        shutil.rmtree(tmp_profile, ignore_errors=True)
    print("ALL SHOTS DONE")


if __name__ == "__main__":
    capture_all()
