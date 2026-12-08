# -*- coding: utf-8 -*-
"""生成"气泡随容器等比缩放"对比图：同一图纸在 1440 / 1120 / 缩小 三档下的样子。"""
import json
import sys

from playwright.sync_api import sync_playwright

SID = sys.argv[1] if len(sys.argv) > 1 else "ea6ff15002fb4b70af9f6a2e784fc655ddae309a"
URL = "http://127.0.0.1:8908/app"
SHOTS = [("1440", 1440, 1080, None), ("1120", 1120, 980, None), ("缩小", 1440, 1080, 3)]

RECT = """
() => {
  const fig = document.querySelector(".drawing-figure");
  const img = fig.querySelector("img");
  const f = fig.getBoundingClientRect(), i = img.getBoundingClientRect();
  return { x: i.x - f.x, y: i.y - f.y, w: i.width, h: i.height, fw: f.width, fh: f.height };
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
    open_job(page)
    crops = {}
    for name, w, h, zoom_out in SHOTS:
        page.mouse.move(4, 4)
        page.set_viewport_size({"width": 1440, "height": 900})
        page.wait_for_timeout(900)
        page.set_viewport_size({"width": w, "height": h})
        page.wait_for_timeout(1500)
        if zoom_out:
            for _ in range(zoom_out):
                page.locator("#zoom-out").click()
                page.wait_for_timeout(500)
        page.mouse.move(4, 4)
        page.wait_for_timeout(700)
        crops[name] = page.evaluate(RECT)
        page.locator(".drawing-figure").first.screenshot(path=f"scale_{name}.png")
        print("shot", name, crops[name])
    browser.close()

with open("scale_crops.json", "w", encoding="utf-8") as fh:
    json.dump(crops, fh, ensure_ascii=False, indent=1)
