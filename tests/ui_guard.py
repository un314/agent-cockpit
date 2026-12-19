"""Automated 4-viewport UI collision, overflow & error guard for Agent Cockpit."""

from __future__ import annotations

import argparse
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from playwright.sync_api import Page, sync_playwright

VIEWPORTS = [
    ("mobile", 390, 844),
    ("tablet", 768, 1024),
    ("laptop", 1280, 800),
    ("desktop", 1920, 1080),
]

VIEWS = ["overview", "tasks", "fleet", "memory"]

BROWSER_CANDIDATES = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
]

COLLISION_JS = r"""
(opts) => {
  const mode = (opts && opts.mode) || 'normal';
  const vw = window.innerWidth;
  const vh = window.innerHeight;

  function isStyleVisible(el) {
    if (!el || !el.isConnected) return false;
    if (el.closest('[hidden]')) return false;
    let cur = el;
    while (cur && cur.nodeType === 1) {
      const st = window.getComputedStyle(cur);
      if (st.display === 'none' || st.visibility === 'hidden' || Number(st.opacity) === 0) {
        return false;
      }
      cur = cur.parentElement;
    }
    return true;
  }

  function getClippedRect(el) {
    const rect = el.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return null;
    let left = Math.max(0, rect.left);
    let top = Math.max(0, rect.top);
    let right = Math.min(vw, rect.right);
    let bottom = Math.min(vh, rect.bottom);

    let p = el.parentElement;
    while (p && p.nodeType === 1) {
      const st = window.getComputedStyle(p);
      const ovX = st.overflowX;
      const ovY = st.overflowY;
      if (ovX === 'hidden' || ovX === 'auto' || ovX === 'scroll' || ovX === 'clip' ||
          ovY === 'hidden' || ovY === 'auto' || ovY === 'scroll' || ovY === 'clip') {
        const pr = p.getBoundingClientRect();
        left = Math.max(left, pr.left);
        top = Math.max(top, pr.top);
        right = Math.min(right, pr.right);
        bottom = Math.min(bottom, pr.bottom);
      }
      if (st.position === 'fixed') break;
      p = p.parentElement;
    }
    if (right - left <= 1 || bottom - top <= 1) return null;
    return { left, top, right, bottom, width: right - left, height: bottom - top };
  }

  function describeEl(el) {
    const id = el.id ? '#' + el.id : '';
    const cls = typeof el.className === 'string'
      ? '.' + el.className.trim().split(/\s+/).filter(Boolean).slice(0, 2).join('.')
      : '';
    const txt = (el.textContent || el.getAttribute('aria-label') || '').trim().replace(/\s+/g, ' ').slice(0, 24);
    return el.tagName.toLowerCase() + id + cls + (txt ? '(' + txt + ')' : '');
  }

  function getLayer(el) {
    if (el.closest('#toast-container')) return 90;
    if (el.closest('.modal')) return 70;
    if (el.closest('.task-drawer')) return 50;
    const dock = el.closest('.assistant-dock');
    if (dock && window.innerWidth <= 1219 && dock.classList.contains('is-open')) return 50;
    if (el.closest('.topbar') || el.closest('.mobile-tabs')) return 30;
    return 1;
  }

  const backdrop = document.getElementById('ui-backdrop');
  const backdropVisible = Boolean(backdrop && isStyleVisible(backdrop));
  const catalogModal = document.getElementById('pool-catalog-modal');
  const modalOpen = Boolean(catalogModal && isStyleVisible(catalogModal));

  const selector = 'button, a[href], input, select, textarea, [role="button"], [role="tab"], .status-pill, .brand';
  const rawNodes = Array.from(document.querySelectorAll(selector));

  const items = [];
  for (const el of rawNodes) {
    if (!isStyleVisible(el)) continue;
    const layer = getLayer(el);
    // 遮罩层开启时排除遮罩下方元素（layer < 45）
    if (backdropVisible && layer < 45) continue;
    if (modalOpen && layer < 70 && !el.closest('#toast-container')) continue;
    const rect = getClippedRect(el);
    if (!rect) continue;
    items.push({ el, rect, layer, desc: describeEl(el) });
  }

  const collisions = [];
  for (let i = 0; i < items.length; i++) {
    for (let j = i + 1; j < items.length; j++) {
      const a = items[i];
      const b = items[j];
      if (a.layer !== b.layer) continue;
      if (a.el.contains(b.el) || b.el.contains(a.el)) continue;
      const ix = Math.min(a.rect.right, b.rect.right) - Math.max(a.rect.left, b.rect.left);
      const iy = Math.min(a.rect.bottom, b.rect.bottom) - Math.max(a.rect.top, b.rect.top);
      if (ix > 1 && iy > 1 && (ix * iy) > 16) {
        collisions.push({
          type: 'same-layer',
          a: a.desc,
          b: b.desc,
          layer: a.layer,
          ix: Math.round(ix),
          iy: Math.round(iy),
          area: Math.round(ix * iy)
        });
      }
    }
  }

  // Toast 专项碰撞检测：
  // - 同层 Toast 彼此不重叠
  // - 不与顶栏 (.topbar)、导航栏 (.mobile-tabs)、固定栏 (.left-rail / .assistant-dock)、关闭按钮或当前活动浮层内交互按钮重叠
  const toasts = Array.from(document.querySelectorAll('#toast-container .toast')).filter(isStyleVisible);
  const topbarEl = document.querySelector('.topbar');
  const topbarRect = topbarEl && isStyleVisible(topbarEl) ? getClippedRect(topbarEl) : null;

  for (let i = 0; i < toasts.length; i++) {
    const t = toasts[i];
    const tr = getClippedRect(t);
    if (!tr) continue;
    for (let j = i + 1; j < toasts.length; j++) {
      const tr2 = getClippedRect(toasts[j]);
      if (!tr2) continue;
      const ix = Math.min(tr.right, tr2.right) - Math.max(tr.left, tr2.left);
      const iy = Math.min(tr.bottom, tr2.bottom) - Math.max(tr.top, tr2.top);
      if (ix > 1 && iy > 1 && (ix * iy) > 16) {
        collisions.push({
          type: 'toast-self',
          a: describeEl(t),
          b: describeEl(toasts[j]),
          layer: 90,
          ix: Math.round(ix),
          iy: Math.round(iy),
          area: Math.round(ix * iy)
        });
      }
    }
    if (topbarRect) {
      const ix = Math.min(tr.right, topbarRect.right) - Math.max(tr.left, topbarRect.left);
      const iy = Math.min(tr.bottom, topbarRect.bottom) - Math.max(tr.top, topbarRect.top);
      if (ix > 1 && iy > 1 && (ix * iy) > 16) {
        collisions.push({
          type: 'toast-topbar',
          a: describeEl(t),
          b: '.topbar',
          layer: 90,
          ix: Math.round(ix),
          iy: Math.round(iy),
          area: Math.round(ix * iy)
        });
      }
    }
    for (const target of items) {
      if (target.el.closest('#toast-container')) continue;
      if (!target.el.matches('button, a[href], input, select, textarea, [role="button"], [role="tab"]')) continue;
      const isCloseBtn = /关闭/.test(target.el.getAttribute('aria-label') || '') ||
        target.el.classList.contains('mobile-close-btn') ||
        /^btn-close/.test(target.el.id || '');
      const isChromeOrOverlayBtn =
        isCloseBtn ||
        target.layer >= 30 ||
        Boolean(target.el.closest('.left-rail')) ||
        Boolean(target.el.closest('.assistant-dock'));
      if (!isChromeOrOverlayBtn) continue;
      const ix = Math.min(tr.right, target.rect.right) - Math.max(tr.left, target.rect.left);
      const iy = Math.min(tr.bottom, target.rect.bottom) - Math.max(tr.top, target.rect.top);
      if (ix > 1 && iy > 1 && (ix * iy) > 16) {
        collisions.push({
          type: 'toast-interactive',
          a: describeEl(t),
          b: target.desc,
          layer: 90,
          ix: Math.round(ix),
          iy: Math.round(iy),
          area: Math.round(ix * iy)
        });
      }
    }
  }

  return {
    scrollWidth: document.documentElement.scrollWidth,
    innerWidth: window.innerWidth,
    overflowPx: document.documentElement.scrollWidth - window.innerWidth,
    toastCount: document.querySelectorAll('#toast-container .toast').length,
    checkedCount: items.length,
    collisions
  };
}
"""


def find_browser_executable() -> str | None:
    for path in BROWSER_CANDIDATES:
        if Path(path).is_file():
            return path
    return None


def wait_server_ready(url: str, timeout_sec: float = 10.0) -> bool:
    health_url = url.rstrip("/") + "/api/health"
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(health_url, timeout=1.5) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            pass
        time.sleep(0.2)
    return False


def pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def switch_to_view(page: Page, view_name: str, width: int) -> None:
    if width <= 1219:
        btn = page.locator(f'.mobile-tab[data-view="{view_name}"]')
    else:
        btn = page.locator(f'.left-rail .nav-item[data-view="{view_name}"]')
    btn.click()
    page.wait_for_selector(f"#view-{view_name}:not([hidden])", timeout=5000)
    page.wait_for_timeout(180)


def run_guard(url: str) -> int:
    browser_exe = find_browser_executable()
    if not browser_exe:
        print("[FAIL] 未找到本机 Edge 或 Chrome 可执行文件。")
        return 2

    results: list[dict[str, Any]] = []
    overall_ok = True

    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=browser_exe, headless=True)
        try:
            for vp_name, width, height in VIEWPORTS:
                page_errors: list[str] = []
                console_errors: list[str] = []
                http_errors: list[str] = []

                context = browser.new_context(viewport={"width": width, "height": height})
                page = context.new_page()

                def on_pageerror(err: Any) -> None:
                    page_errors.append(str(err))

                def on_console(msg: Any) -> None:
                    if msg.type == "error":
                        txt = msg.text or ""
                        if "favicon" in txt.lower():
                            return
                        console_errors.append(txt)

                def on_response(resp: Any) -> None:
                    req_url = resp.url or ""
                    if "/favicon" in req_url or "/api/events/stream" in req_url:
                        return
                    if resp.status >= 400:
                        http_errors.append(f"{resp.status} {req_url}")

                page.on("pageerror", on_pageerror)
                page.on("console", on_console)
                page.on("response", on_response)

                page.goto(url, wait_until="domcontentloaded", timeout=15000)
                page.wait_for_selector("#view-overview", timeout=10000)
                # 等待首屏快照渲染完成
                page.wait_for_timeout(600)

                steps: list[dict[str, Any]] = []

                # 1. 遍历 4 个视图
                for view_name in VIEWS:
                    switch_to_view(page, view_name, width)
                    probe = page.evaluate(COLLISION_JS, {"mode": "view"})
                    step_ok = probe["overflowPx"] <= 1 and len(probe["collisions"]) == 0
                    steps.append({
                        "step": f"view:{view_name}",
                        "ok": step_ok,
                        "detail": probe,
                    })
                    if not step_ok:
                        overall_ok = False

                # 2. 主动触发 3 条 Toast 并验证数量 <= 2 且不与顶栏/按钮碰撞
                switch_to_view(page, "overview", width)
                page.evaluate(
                    """() => {
                      if (window.CockpitUI && typeof window.CockpitUI.showToast === 'function') {
                        window.CockpitUI.showToast('巡检通知 1：已同步任务账本', 'success');
                        window.CockpitUI.showToast('巡检通知 2：算力池检查正常', 'info');
                        window.CockpitUI.showToast('巡检通知 3：保留最新两条提示', 'success');
                      }
                    }"""
                )
                page.wait_for_timeout(120)
                toast_probe = page.evaluate(COLLISION_JS, {"mode": "toast"})
                toast_ok = (
                    1 <= toast_probe["toastCount"] <= 2
                    and toast_probe["overflowPx"] <= 1
                    and len(toast_probe["collisions"]) == 0
                )
                steps.append({
                    "step": "toast:queue<=2",
                    "ok": toast_ok,
                    "detail": toast_probe,
                })
                if not toast_ok:
                    overall_ok = False

                # 清除 Toast，准备测试弹窗
                page.evaluate(
                    """() => {
                      const c = document.getElementById('toast-container');
                      if (c) c.innerHTML = '';
                    }"""
                )

                # 3. 切到 fleet 并打开「接入平台 / 自定义」弹窗 #pool-catalog-modal
                switch_to_view(page, "fleet", width)
                page.locator("#btn-open-catalog").click()
                page.wait_for_selector("#pool-catalog-modal:not([hidden])", timeout=5000)
                page.wait_for_timeout(450)
                modal_probe = page.evaluate(COLLISION_JS, {"mode": "modal"})
                modal_ok = modal_probe["overflowPx"] <= 1 and len(modal_probe["collisions"]) == 0
                steps.append({
                    "step": "modal:#pool-catalog-modal",
                    "ok": modal_ok,
                    "detail": modal_probe,
                })
                if not modal_ok:
                    overall_ok = False

                # 关闭弹窗
                page.locator("#btn-close-catalog-modal").click()
                page.wait_for_selector("#pool-catalog-modal[hidden]", state="attached", timeout=5000)

                err_ok = (len(page_errors) == 0 and len(console_errors) == 0 and len(http_errors) == 0)
                if not err_ok:
                    overall_ok = False

                results.append({
                    "viewport": f"{vp_name} ({width}x{height})",
                    "ok": all(s["ok"] for s in steps) and err_ok,
                    "steps": steps,
                    "page_errors": page_errors,
                    "console_errors": console_errors,
                    "http_errors": http_errors,
                })
                context.close()
        finally:
            browser.close()

    # 打印结构化报告
    print("=" * 72)
    print(f"Agent Cockpit UI Guard 报告 | 目标: {url} | 浏览器: {Path(browser_exe).name}")
    print("=" * 72)
    for res in results:
        status_str = "PASS" if res["ok"] else "FAIL"
        print(f"\n[{status_str}] {res['viewport']}")
        for s in res["steps"]:
            d = s["detail"]
            s_status = "PASS" if s["ok"] else "FAIL"
            extra = ""
            if s["step"].startswith("toast"):
                extra = f" | toasts={d['toastCount']}"
            print(
                f"  - [{s_status}] {s['step']:<28} "
                f"scroll={d['scrollWidth']}/{d['innerWidth']} (overflow={d['overflowPx']}px) "
                f"| collisions={len(d['collisions'])}{extra}"
            )
            for col in d["collisions"]:
                print(
                    f"      ! 碰撞[{col['type']} z={col['layer']}]: "
                    f"{col['a']} <-> {col['b']} ({col['ix']}x{col['iy']}={col['area']}px^2)"
                )
        if res["page_errors"]:
            print(f"  - [FAIL] pageerror ({len(res['page_errors'])}): {res['page_errors']}")
        if res["console_errors"]:
            print(f"  - [FAIL] console.error ({len(res['console_errors'])}): {res['console_errors']}")
        if res["http_errors"]:
            print(f"  - [FAIL] http>=400 ({len(res['http_errors'])}): {res['http_errors']}")
        if not res["page_errors"] and not res["console_errors"] and not res["http_errors"]:
            print("  - [PASS] runtime-errors: pageerror=0 console.error=0 http>=400=0")

    print("\n" + "=" * 72)
    print(f"总结: {'100% PASS (4/4 分辨率通过)' if overall_ok else 'FAIL (存在溢出/碰撞/报错)'}")
    print("=" * 72)
    return 0 if overall_ok else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Agent Cockpit 4-viewport UI Guard")
    parser.add_argument("--url", default="http://127.0.0.1:18790", help="Target Cockpit URL")
    parser.add_argument("--spawn", action="store_true", help="Spawn temporary Cockpit server for testing")
    args = parser.parse_args()

    proc: subprocess.Popen[str] | None = None
    target_url = args.url

    try:
        if args.spawn:
            repo_root = Path(__file__).resolve().parent.parent
            port = pick_free_port()
            target_url = f"http://127.0.0.1:{port}"
            proc = subprocess.Popen(
                [sys.executable, "-m", "server.app", "--host", "127.0.0.1", "--port", str(port)],
                cwd=str(repo_root),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                text=True,
            )
            if not wait_server_ready(target_url, timeout_sec=12.0):
                print(f"[FAIL] 临时服务启动超时: {target_url}")
                return 2
        else:
            if not wait_server_ready(target_url, timeout_sec=3.0):
                print(f"[FAIL] 目标服务不可达: {target_url}（可使用 --spawn 自动拉起临时服务）")
                return 2

        return run_guard(target_url)
    finally:
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()


if __name__ == "__main__":
    raise SystemExit(main())
