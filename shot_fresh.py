# -*- coding: utf-8 -*-
"""打开最新识别结果截图，检查气泡编号顺序与框贴合度。

用法：python shot_fresh.py <sid> [port] [out.png]
"""
import sys

from playwright.sync_api import sync_playwright

SID = sys.argv[1]
PORT = sys.argv[2] if len(sys.argv) > 2 else "8911"
OUT = sys.argv[3] if len(sys.argv) > 3 else "C:/Users/demo/WorkBuddy/2026-11-09-12-33-22/bubble-replica/效果_最新识别.png"
URL = "http://127.0.0.1:%s/app" % PORT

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
    page.wait_for_timeout(5000)

    stat = page.evaluate(r"""
    () => {
      const bubbles = [...document.querySelectorAll(".bubble-callout")];
      const ir = document.querySelector(".drawing-figure img").getBoundingClientRect();
      const rows = bubbles.map((el) => {
        const r = el.getBoundingClientRect();
        return {n: Number(el.dataset.bubbleNumber), x: r.x + r.width / 2 - ir.x, y: r.y + r.height / 2 - ir.y};
      });
      const boxes = [...document.querySelectorAll(".dimension-highlight")].map((el) => {
        const r = el.getBoundingClientRect();
        return {w: Math.round(r.width), h: Math.round(r.height)};
      });
      // 编号是否基本沿"从上到下、从左到右"：统计相邻编号的逆序跳跃
      const sorted = [...rows].sort((a, b) => a.n - b.n);
      let backJumps = 0;
      for (let i = 1; i < sorted.length; i += 1) {
        if (sorted[i].y + 12 < sorted[i - 1].y) backJumps += 1;
      }
      return {
        zoom: document.querySelector("#zoom-label")?.textContent,
        bubbles: rows.length,
        boxes: boxes.length,
        boxMedian: boxes.length ? [boxes.map(b => b.w).sort((a,b)=>a-b)[Math.floor(boxes.length/2)],
                                  boxes.map(b => b.h).sort((a,b)=>a-b)[Math.floor(boxes.length/2)]] : null,
        backJumps,
        firstNums: sorted.slice(0, 12).map(r => r.n),
      };
    }
    """)
    page.screenshot(path=OUT)
    browser.close()

print(stat)
