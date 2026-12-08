# -*- coding: utf-8 -*-
"""在 71% 缩放下截图，检查气泡是否都在图纸内。"""
import sys

from playwright.sync_api import sync_playwright

SID = "ea6ff15002fb4b70af9f6a2e784fc655ddae309a"
URL = "http://127.0.0.1:8908/app"
OUT = sys.argv[1] if len(sys.argv) > 1 else "C:/Users/demo/WorkBuddy/2026-11-09-12-33-22/bubble-replica/效果_缩放71.png"
ZOOM_STEPS = int(sys.argv[2]) if len(sys.argv) > 2 else -3

with sync_playwright() as p:
    browser = p.chromium.launch(channel="msedge", headless=True)
    page = browser.new_context(viewport={"width": 1440, "height": 900}, device_scale_factor=2).new_page()
    page.goto(URL, wait_until="domcontentloaded")
    page.evaluate("(sid) => localStorage.setItem('drawingBubbleSid', sid)", SID)
    page.goto(URL, wait_until="domcontentloaded")
    page.wait_for_timeout(2500)
    page.locator("#idle-history-button").click()
    page.wait_for_timeout(1800)
    btn = page.get_by_role("button", name="打开图纸", exact=True).first
    if btn.count():
        btn.click()
    page.wait_for_timeout(4000)
    for _ in range(abs(ZOOM_STEPS)):
        page.locator("#zoom-out" if ZOOM_STEPS < 0 else "#zoom-in").click()
        page.wait_for_timeout(500)
    page.wait_for_timeout(800)

    stat = page.evaluate(r"""
    () => {
      const img = document.querySelector(".drawing-figure img");
      const ir = img.getBoundingClientRect();
      const xs = [];
      let outside = 0;
      for (const el of document.querySelectorAll(".bubble-callout")) {
        const b = el.getBoundingClientRect();
        const cx = b.x + b.width / 2, cy = b.y + b.height / 2;
        const inside = cx >= ir.x - 1 && cx <= ir.x + ir.width + 1 && cy >= ir.y - 1 && cy <= ir.y + ir.height + 1;
        if (!inside) outside += 1;
        xs.push(Math.round(cx - ir.x));
      }
      return {
        zoom: document.querySelector("#zoom-label")?.textContent,
        imgRect: [Math.round(ir.x), Math.round(ir.y), Math.round(ir.width), Math.round(ir.height)],
        total: xs.length, outside,
        maxRelX: Math.max(...xs), minRelX: Math.min(...xs),
      };
    }
    """)
    page.screenshot(path=OUT)
    browser.close()

print(stat)
