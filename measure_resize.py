# -*- coding: utf-8 -*-
"""验证：容器宽度变化时气泡是否重排。"""
import json

from playwright.sync_api import sync_playwright

SID = "ea6ff15002fb4b70af9f6a2e784fc655ddae309a"
URL = "http://127.0.0.1:8908/app"

PROBE = r"""
() => {
  const img = document.querySelector(".drawing-figure img");
  const stage = document.querySelector(".drawing-stage");
  if (!img || !stage) return {error: "no stage"};
  const b1 = document.querySelector('.bubble-callout[data-bubble-number="1"]');
  const b6 = document.querySelector('.bubble-callout[data-bubble-number="6"]');
  const g = (el) => { const r = el.getBoundingClientRect(); return {cx: +(r.x + r.width/2).toFixed(1), cy: +(r.y + r.height/2).toFixed(1), w: +r.width.toFixed(1)}; };
  return {
    imgClient: [img.clientWidth, img.clientHeight],
    stageClient: [stage.clientWidth, stage.clientHeight],
    zoom: getComputedStyle(stage).getPropertyValue("--zoom").trim(),
    b1: b1 ? {styleLeft: +b1.style.left.replace("px",""), styleTop: +b1.style.top.replace("px",""), ...g(b1)} : null,
    b6: b6 ? {styleLeft: +b6.style.left.replace("px",""), styleTop: +b6.style.top.replace("px",""), ...g(b6)} : null,
  };
}
"""

with sync_playwright() as p:
    browser = p.chromium.launch(channel="msedge", headless=True)
    page = browser.new_context(viewport={"width": 1440, "height": 900}).new_page()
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

    before = page.evaluate(PROBE)
    page.set_viewport_size({"width": 1100, "height": 780})
    page.wait_for_timeout(1500)
    after = page.evaluate(PROBE)
    page.set_viewport_size({"width": 1440, "height": 900})
    page.wait_for_timeout(1500)
    restore = page.evaluate(PROBE)
    browser.close()

print(json.dumps({"before": before, "after_resize": after, "restored": restore}, ensure_ascii=False, indent=1))

# 判定：图像宽度变化比例 vs 气泡 1 位置变化比例
try:
    ir = before["imgClient"][0] / after["imgClient"][0]
    br = (before["b1"]["styleLeft"] + 28) / (after["b1"]["styleLeft"] + 28)
    print("\n图像宽度比 = %.3f ; 气泡1 left 比 = %.3f -> %s" % (ir, br, "OK 跟随" if abs(ir - br) < 0.08 else "错位 未跟随"))
except Exception as exc:
    print("判定失败", exc)
