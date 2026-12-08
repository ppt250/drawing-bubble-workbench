# -*- coding: utf-8 -*-
"""跨设备复现：不同窗口尺寸 / 系统缩放（DPR）下，气泡是否按图纸实际宽度布局。

判定指标：气泡分布跨度 / 图纸实际显示宽度
  ≈ 1.0  正常
  ≈ 1/zoom 说明气泡按"未缩放"的宽度算的 —— 也就是用户截图里气泡飘到右侧空白区的样子
"""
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
  if (!bubbles.length) return {error: "no bubble", zoom: document.querySelector("#zoom-label")?.textContent};
  let minX = 1e9, maxX = -1e9, minY = 1e9, maxY = -1e9, outside = 0;
  for (const el of bubbles) {
    const b = el.getBoundingClientRect();
    const cx = b.x + b.width / 2, cy = b.y + b.height / 2;
    if (!(cx >= ir.x - 1 && cx <= ir.x + ir.width + 1 && cy >= ir.y - 1 && cy <= ir.y + ir.height + 1)) outside++;
    minX = Math.min(minX, cx); maxX = Math.max(maxX, cx);
    minY = Math.min(minY, cy); maxY = Math.max(maxY, cy);
  }
  return {
    zoom: document.querySelector("#zoom-label")?.textContent?.trim(),
    dpr: window.devicePixelRatio,
    inner: [window.innerWidth, window.innerHeight],
    figureW: Math.round(figure.clientWidth),
    stageW: Math.round(stage.clientWidth),
    imgW: Math.round(ir.width), imgH: Math.round(ir.height),
    imgClientW: img.clientWidth,
    spanX: Math.round(maxX - minX), spanY: Math.round(maxY - minY),
    outside,
    count: bubbles.length,
    bubbleSize: Math.round(bubbles[0].getBoundingClientRect().width),
  };
}
"""

CASES = [
    ("1920x1080 dpr1.0", 1920, 1080, 1.0),
    ("1536x864  dpr1.25", 1536, 864, 1.25),
    ("1366x768  dpr1.5", 1366, 768, 1.5),
    ("1280x720  dpr1.0", 1280, 720, 1.0),
    ("854x600  dpr2.0", 854, 600, 2.0),
]


def run(p, label, w, h, dpr):
    browser = p.chromium.launch(channel="msedge", headless=True)
    ctx = browser.new_context(viewport={"width": w, "height": h}, device_scale_factor=dpr)
    page = ctx.new_page()
    errs = []
    page.on("pageerror", lambda e: errs.append(str(e)[:150]))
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
    s = page.evaluate(PROBE)
    ratio = round(s["spanX"] / s["imgW"], 2) if s.get("imgW") else None
    extra = round(1 / float(s["zoom"].rstrip("%")) * 100, 2) if s.get("zoom") else None
    print("%-18s zoom=%-5s dpr=%.2f figure=%-4s stage=%-4s img=%-4s 跨度=%-4s 比值=%-5s 1/zoom=%-5s 越界=%-3s 尺寸=%s %s" % (
        label, s.get("zoom"), s.get("dpr", dpr), s.get("figureW"), s.get("stageW"), s.get("imgW"),
        s.get("spanX"), ratio, extra, s.get("outside"), s.get("bubbleSize"),
        ("ERR " + str(errs)) if errs else ""))
    if s.get("error"):
        print("   ", s)
    page.locator(".drawing-figure").first.screenshot(path=f"cross_{label.split()[0]}.png")
    browser.close()
    return s


with sync_playwright() as p:
    for c in CASES:
        run(p, *c)
