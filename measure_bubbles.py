# -*- coding: utf-8 -*-
"""量取气泡位置与图像/舞台尺寸，定位缩放错位。"""
import json
import sys

from playwright.sync_api import sync_playwright

SID = sys.argv[1] if len(sys.argv) > 1 else ""
URL = "http://127.0.0.1:8908/app"
OUT = "C:/Users/demo/WorkBuddy/2026-11-09-12-33-22/bubble-replica/气泡测量.json"

PROBE = r"""
() => {
  const img = document.querySelector(".drawing-figure img");
  const stage = document.querySelector(".drawing-stage");
  const fig = document.querySelector(".drawing-figure");
  if (!img || !stage) return {error: "no stage"};
  const r = (el) => { const b = el.getBoundingClientRect(); return {x: +b.x.toFixed(1), y: +b.y.toFixed(1), w: +b.width.toFixed(1), h: +b.height.toFixed(1)}; };
  const bubbles = [...document.querySelectorAll(".bubble-callout")].map((el) => {
    const b = el.getBoundingClientRect();
    return {
      n: el.dataset.bubbleNumber,
      left: parseFloat(el.style.left),
      top: parseFloat(el.style.top),
      wCss: parseFloat(el.style.width),
      cx: +(b.x + b.width / 2).toFixed(1),
      cy: +(b.y + b.height / 2).toFixed(1),
      wRect: +b.width.toFixed(1),
    };
  });
  const dims = (typeof currentGdtDimensions !== "undefined" ? currentGdtDimensions : []).map((h) => ({
    n: h.bubble_number, bbox: h.bbox, page: h.page,
  }));
  return {
    imgClient: [img.clientWidth, img.clientHeight],
    imgNatural: [img.naturalWidth, img.naturalHeight],
    stageClient: [stage.clientWidth, stage.clientHeight],
    stageScroll: [stage.scrollWidth, stage.scrollHeight],
    imgRect: r(img), stageRect: r(stage), figRect: r(fig),
    zoomVar: getComputedStyle(stage).getPropertyValue("--zoom").trim(),
    zoomLabel: document.querySelector("#zoom-label")?.textContent,
    bubbleCount: bubbles.length,
    bubbles: bubbles.slice(0, 12),
    dims: dims.slice(0, 12),
  };
}
"""


def main():
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)
        ctx = browser.new_context(viewport={"width": 1440, "height": 900})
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
        page.wait_for_timeout(4000)

        results = {"fit": page.evaluate(PROBE)}

        # 缩小 2 档
        for _ in range(2):
            page.locator("#zoom-out").click()
            page.wait_for_timeout(600)
        results["zoom_out_2"] = page.evaluate(PROBE)

        # 放大 4 档
        for _ in range(4):
            page.locator("#zoom-in").click()
            page.wait_for_timeout(600)
        results["zoom_in_4"] = page.evaluate(PROBE)

        browser.close()

    with open(OUT, "w", encoding="utf-8") as fh:
        json.dump(results, fh, ensure_ascii=False, indent=1)

    for key, data in results.items():
        if not data or data.get("error"):
            print(key, "ERROR", data)
            continue
        print("==", key, "zoomVar=", data["zoomVar"], "label=", data["zoomLabel"])
        print("   imgClient", data["imgClient"], "natural", data["imgNatural"], "stageClient", data["stageClient"])
        print("   imgRect", data["imgRect"])
        print("   stageRect", data["stageRect"], "figRect", data["figRect"])
        print("   bubbles", data["bubbleCount"])
        for b in data["bubbles"][:6]:
            print("     n=%s left=%s top=%s size=%s rectC=(%s,%s)" % (b["n"], b["left"], b["top"], b["wCss"], b["cx"], b["cy"]))
        for d in data["dims"][:4]:
            print("     dim", d["n"], d["bbox"])


if __name__ == "__main__":
    main()
