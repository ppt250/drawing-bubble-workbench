# -*- coding: utf-8 -*-
"""复现用户截图：打开任务后点「高度自适应」，气泡是否按缩放后的图纸宽度重排。"""
import sys

from playwright.sync_api import sync_playwright

SID = sys.argv[1] if len(sys.argv) > 1 else "ea6ff15002fb4b70af9f6a2e784fc655ddae309a"
URL = "http://127.0.0.1:8908/app"

PROBE = r"""
() => {
  const figure = document.querySelector(".drawing-figure");
  const stage = document.querySelector(".drawing-stage");
  const img = figure?.querySelector("img");
  if (!figure || !stage || !img) return {error: "no figure"};
  const ir = img.getBoundingClientRect();
  const bubbles = [...document.querySelectorAll(".bubble-callout")];
  let minX = 1e9, maxX = -1e9, outside = 0;
  for (const el of bubbles) {
    const b = el.getBoundingClientRect();
    const cx = b.x + b.width / 2, cy = b.y + b.height / 2;
    if (!(cx >= ir.x - 1 && cx <= ir.x + ir.width + 1 && cy >= ir.y - 1 && cy <= ir.y + ir.height + 1)) outside++;
    minX = Math.min(minX, cx); maxX = Math.max(maxX, cx);
  }
  return {
    zoom: document.querySelector("#zoom-label")?.textContent?.trim(),
    figureW: Math.round(figure.clientWidth), stageW: Math.round(stage.clientWidth),
    imgW: Math.round(ir.width), spanX: bubbles.length ? Math.round(maxX - minX) : 0,
    outside, count: bubbles.length,
    layoutW: figure.dataset.bubbleLayoutWidth,
  };
}
"""

with sync_playwright() as p:
    browser = p.chromium.launch(channel="msedge", headless=True)
    for w, h, dpr in [(1366, 768, 1.5), (1536, 864, 1.25), (1600, 900, 1.0)]:
        ctx = browser.new_context(viewport={"width": w, "height": h}, device_scale_factor=dpr)
        page = ctx.new_page()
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
        before = page.evaluate(PROBE)
        page.locator("#fit-canvas").click()
        page.wait_for_timeout(5000)
        after = page.evaluate(PROBE)
        r1 = round(after["spanX"] / after["imgW"], 2) if after.get("imgW") else 0
        print("\n[%dx%d dpr%.2f]" % (w, h, dpr))
        print("  点适应前: zoom=%s figure=%s stage=%s img=%s 跨度=%s 越界=%s" % (
            before.get("zoom"), before.get("figureW"), before.get("stageW"), before.get("imgW"),
            before.get("spanX"), before.get("outside")))
        print("  点适应后: zoom=%s figure=%s stage=%s img=%s 跨度=%s 越界=%s 比例=%.2f (应≈0.87)" % (
            after.get("zoom"), after.get("figureW"), after.get("stageW"), after.get("imgW"),
            after.get("spanX"), after.get("outside"), r1))
        page.locator(".drawing-figure").first.screenshot(path=f"fit_{w}.png")
        ctx.close()
    browser.close()
