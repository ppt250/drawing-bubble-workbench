# -*- coding: utf-8 -*-
"""诊断：ResizeObserver 是否挂上、重排是否执行。"""
import json

from playwright.sync_api import sync_playwright

SID = "ea6ff15002fb4b70af9f6a2e784fc655ddae309a"
URL = "http://127.0.0.1:8908/app"

with sync_playwright() as p:
    browser = p.chromium.launch(channel="msedge", headless=True)
    page = browser.new_context(viewport={"width": 1440, "height": 900}).new_page()
    logs = []
    page.on("console", lambda m: logs.append("%s: %s" % (m.type, m.text[:200])))
    page.on("pageerror", lambda e: logs.append("PAGEERROR: %s" % str(e)[:300]))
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

    info = page.evaluate(r"""
    () => {
      const fig = document.querySelector(".drawing-figure");
      return {
        hasRO: typeof ResizeObserver !== "undefined",
        observed: fig?.dataset.bubbleObserved,
        figW: fig?.dataset.bubbleFigureWidth,
        clientW: fig?.clientWidth,
        currentView: (typeof currentView !== "undefined" ? currentView : "?"),
        bubbles: document.querySelectorAll(".bubble-callout").length,
        observerNull: (typeof bubbleResizeObserver === "undefined" ? "TDZ/undefined" : String(bubbleResizeObserver)),
      };
    }
    """)
    before = page.evaluate("() => document.querySelector('.bubble-callout[data-bubble-number=\"1\"]').style.left")

    page.set_viewport_size({"width": 1100, "height": 780})
    page.wait_for_timeout(2000)
    after = page.evaluate(r"""
    () => {
      const fig = document.querySelector(".drawing-figure");
      const img = fig.querySelector("img");
      const b1 = document.querySelector('.bubble-callout[data-bubble-number="1"]');
      return {imgW: img.clientWidth, figW: fig.clientWidth, figDatasetW: fig.dataset.bubbleFigureWidth, b1left: b1?.style.left};
    }
    """)
    browser.close()

print(json.dumps({"info": info, "beforeLeft": before, "after": after, "logs": logs[:20]}, ensure_ascii=False, indent=1))
