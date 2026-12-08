# -*- coding: utf-8 -*-
"""气泡跟随缩放专项验收：越界、容器变化、缩放、拖拽回弹、刷新持久化。"""
import sys

from playwright.sync_api import sync_playwright

SID = sys.argv[1] if len(sys.argv) > 1 else "ea6ff15002fb4b70af9f6a2e784fc655ddae309a"
URL = "http://127.0.0.1:8908/app"
PASS, FAIL = [], []


def ok(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + ("  " + str(extra)[:200] if not cond else ""))


STAT = r"""
() => {
  const img = document.querySelector(".drawing-figure img");
  const ir = img.getBoundingClientRect();
  let outside = 0, minX = 1e9, maxX = -1e9, minY = 1e9, maxY = -1e9;
  const bubbles = [...document.querySelectorAll(".bubble-callout")];
  for (const el of bubbles) {
    const b = el.getBoundingClientRect();
    const cx = b.x + b.width / 2, cy = b.y + b.height / 2;
    if (!(cx >= ir.x - 1 && cx <= ir.x + ir.width + 1 && cy >= ir.y - 1 && cy <= ir.y + ir.height + 1)) outside += 1;
    minX = Math.min(minX, cx - ir.x); maxX = Math.max(maxX, cx - ir.x);
    minY = Math.min(minY, cy - ir.y); maxY = Math.max(maxY, cy - ir.y);
  }
  const b1 = document.querySelector('.bubble-callout[data-bubble-number="1"]');
  let b1rel = null;
  if (b1 && ir.width > 0) {
    const r = b1.getBoundingClientRect();
    b1rel = [
      +(((r.x + r.width / 2) - ir.x) / ir.width * 100).toFixed(2),
      +(((r.y + r.height / 2) - ir.y) / ir.height * 100).toFixed(2),
    ];
  }
  return {
    zoom: document.querySelector("#zoom-label")?.textContent,
    total: bubbles.length,
    outside,
    b1rel,
    rel: [Math.round(minX), Math.round(maxX), Math.round(minY), Math.round(maxY)],
    img: [Math.round(ir.width), Math.round(ir.height)],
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
    page.wait_for_timeout(4500)


with sync_playwright() as p:
    browser = p.chromium.launch(channel="msedge", headless=True)
    page = browser.new_context(viewport={"width": 1440, "height": 900}).new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)[:200]))
    open_job(page)

    s = page.evaluate(STAT)
    ok("默认视图气泡数正确", s["total"] == 82, s)
    ok("默认视图无越界气泡", s["outside"] == 0, s)

    page.set_viewport_size({"width": 1120, "height": 780})
    page.wait_for_timeout(1800)
    s2 = page.evaluate(STAT)
    ok("容器变窄后无越界气泡", s2["outside"] == 0, s2)
    ok("容器变窄后气缩小", s2["img"][0] < s["img"][0], (s["img"], s2["img"]))
    ratio_img = s2["img"][0] / s["img"][0]
    ratio_bub = s2["size"] / s["size"]
    ok("气泡尺寸随容器变小（不放大）", 0.55 <= ratio_bub <= 1.0, (round(ratio_img, 3), round(ratio_bub, 3)))
    ok("气泡尺寸保持在可读区间 26-60px", 26 <= s2["size"] <= 60, s2["size"])

    page.set_viewport_size({"width": 1440, "height": 900})
    page.wait_for_timeout(1500)

    for _ in range(4):
        page.locator("#zoom-out").click()
        page.wait_for_timeout(450)
    s3 = page.evaluate(STAT)
    ok("缩小到极限仍无越界气泡", s3["outside"] == 0, s3)

    for _ in range(7):
        page.locator("#zoom-in").click()
        page.wait_for_timeout(450)
    s4 = page.evaluate(STAT)
    ok("放大后仍无越界气泡", s4["outside"] == 0, s4)

    # 拖拽：把 1 号气泡拖到画布右下角（页面之外），松手应回弹到页面内
    page.locator("#zoom-out").click()
    page.wait_for_timeout(600)
    b1 = page.locator('.bubble-callout[data-bubble-number="1"]').first
    box = b1.bounding_box()
    fig = page.locator(".drawing-figure").first.bounding_box()
    if box and fig:
        page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        page.mouse.down()
        page.mouse.move(fig["x"] + fig["width"] - 6, fig["y"] + fig["height"] - 6, steps=18)
        page.mouse.up()
        page.wait_for_timeout(900)
    s5 = page.evaluate(STAT)
    ok("拖出页面后自动回弹在页面内", s5["outside"] == 0, s5)

    # 手工拖过的气泡，缩放后仍应钉在原处（百分比不变）——最容易踩的组合场景
    page.set_viewport_size({"width": 1120, "height": 800})
    page.wait_for_timeout(1800)
    s5b = page.evaluate(STAT)
    if s5["b1rel"] and s5b["b1rel"]:
        dx = abs(s5b["b1rel"][0] - s5["b1rel"][0])
        dy = abs(s5b["b1rel"][1] - s5["b1rel"][1])
        ok("拖拽过的气泡缩放后位置不漂移", dx < 1.0 and dy < 1.0,
           {"before": s5["b1rel"], "after": s5b["b1rel"]})
    else:
        ok("拖拽过的气泡缩放后位置不漂移", False, "b1 未取到")
    ok("拖拽+缩放后仍无越界气泡", s5b["outside"] == 0, s5b)
    page.set_viewport_size({"width": 1440, "height": 900})
    page.wait_for_timeout(1500)

    # 刷新后位置保持
    page.wait_for_timeout(2500)
    open_job(page)
    s6 = page.evaluate(STAT)
    ok("刷新后仍无越界气泡", s6["outside"] == 0, s6)
    ok("刷新后气泡数不变", s6["total"] == 82, s6)
    ok("无前端报错", not errors, errors)

    browser.close()

print("\n=== %d passed, %d failed ===" % (len(PASS), len(FAIL)))
if FAIL:
    print("FAILED:", FAIL)
