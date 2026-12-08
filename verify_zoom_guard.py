# -*- coding: utf-8 -*-
"""验证缩放兜底：绕过 setZoom 直接改 --zoom，气泡是否仍会跟着 stage 宽度重排。

这模拟线上真实故障：setZoom 里那次请求重排被跳过（拖拽中 / 切视图 / rAF 没执行），
旧实现只有 figure 被观察 → figure 宽度不变 → 永远不重排 → 气泡按 100% 宽度铺开，
飘到图纸右侧空白区（用户截图的样子）。
"""
import sys

from playwright.sync_api import sync_playwright

SID = sys.argv[1] if len(sys.argv) > 1 else "ea6ff15002fb4b70af9f6a2e784fc655ddae309a"
URL = "http://127.0.0.1:8908/app"
PASS, FAIL = [], []


def ok(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  " + str(extra)[:220]))


PROBE = r"""
() => {
  const figure = document.querySelector(".drawing-figure");
  const stage = figure?.querySelector(".drawing-stage");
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
    stageW: Math.round(stage.clientWidth), imgW: Math.round(ir.width),
    spanX: bubbles.length ? Math.round(maxX - minX) : 0,
    ratio: bubbles.length ? +(maxX - minX) / ir.width : 0,
    outside, count: bubbles.length,
    size: bubbles[0] ? Math.round(bubbles[0].getBoundingClientRect().width) : 0,
  };
}
"""


def open_job(page):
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


SET_ZOOM = """
(z) => {
  document.querySelectorAll(".drawing-figure, .drawing-stage").forEach((el) => {
    el.style.setProperty("--zoom", z);
  });
}
"""

with sync_playwright() as p:
    browser = p.chromium.launch(channel="msedge", headless=True)
    page = browser.new_context(viewport={"width": 1440, "height": 900}).new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)[:150]))
    open_job(page)

    base = page.evaluate(PROBE)
    print("基线:", base)
    ok("基线布局正常（跨度/图纸宽 ≈ 0.87）", 0.80 <= base["ratio"] <= 0.95, base)

    # 1. 绕过 setZoom 直接压到 60%：只有 stage 宽度变化，靠 ResizeObserver 兜底
    page.evaluate(SET_ZOOM, 0.6)
    page.wait_for_timeout(1800)
    s1 = page.evaluate(PROBE)
    print("直接改 CSS 到 0.6:", s1)
    ok("stage 宽度确实变小", s1["stageW"] < base["stageW"] * 0.75, (base["stageW"], s1["stageW"]))
    ok("气泡跟着重排（跨度同步缩小）", abs(s1["ratio"] - base["ratio"]) < 0.06, (base["ratio"], s1["ratio"]))
    ok("无气泡越界", s1["outside"] == 0, s1)
    ok("气泡尺寸同步缩小", s1["size"] < base["size"] * 0.85, (base["size"], s1["size"]))

    page.evaluate(SET_ZOOM, 1)
    page.wait_for_timeout(1500)

    # 2. 拖拽过程中改缩放：重排必须被挡住但不能丢，松手后要补做
    b1 = page.locator('.bubble-callout[data-bubble-number="1"]').first
    box = b1.bounding_box()
    if box:
        page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        page.mouse.down()
        page.mouse.move(box["x"] + box["width"] / 2 + 30, box["y"] + box["height"] / 2 + 20, steps=10)
        page.wait_for_timeout(300)
        page.evaluate(SET_ZOOM, 0.65)
        page.wait_for_timeout(900)
        page.mouse.up()
        page.wait_for_timeout(1800)
    s2 = page.evaluate(PROBE)
    print("拖拽中缩放后:", s2)
    ok("拖拽+缩放后跨度比例仍正常", abs(s2["ratio"] - base["ratio"]) < 0.08, (base["ratio"], s2["ratio"]))
    ok("拖拽+缩放后无越界", s2["outside"] == 0, s2)

    ok("无前端报错", not errors, errors)
    browser.close()

print("\n=== %d passed, %d failed ===" % (len(PASS), len(FAIL)))
if FAIL:
    print("FAILED:", FAIL)
