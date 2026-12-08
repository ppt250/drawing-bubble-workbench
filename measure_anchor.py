# -*- coding: utf-8 -*-
"""气泡缩放的"锚定精度"测量：容器变窄后，每个气泡相对图纸的位置是否稳定。

关注三件事：
1. 相对位置漂移（百分比）—— 漂移大说明重排把气泡甩到了别处，看起来"散乱"
2. 气泡到其锚定尺寸框中心的距离 —— 缩放后应保持同等比例，而不是越缩越远
3. 气泡尺寸跟图纸尺寸的比例 —— 缩放后气泡是否显得"变大/挤成团"
"""
import json
import sys

from playwright.sync_api import sync_playwright

SID = sys.argv[1] if len(sys.argv) > 1 else "ea6ff15002fb4b70af9f6a2e784fc655ddae309a"
URL = "http://127.0.0.1:8908/app"

PROBE = r"""
() => {
  const img = document.querySelector(".drawing-figure img");
  const stage = document.querySelector(".drawing-stage");
  if (!img || !stage) return {error: "no stage"};
  const ir = img.getBoundingClientRect();
  const items = [];
  for (const el of document.querySelectorAll(".bubble-callout")) {
    const r = el.getBoundingClientRect();
    const cx = r.x + r.width / 2 - ir.x;
    const cy = r.y + r.height / 2 - ir.y;
    items.push({
      n: el.dataset.bubbleNumber,
      px: +(cx / ir.width * 100).toFixed(3),   // 相对图纸宽的百分比
      py: +(cy / ir.height * 100).toFixed(3),
      size: +r.width.toFixed(1),
      cx: +cx.toFixed(1),
      cy: +cy.toFixed(1),
    });
  }
  return {
    img: [Math.round(ir.width), Math.round(ir.height)],
    zoom: document.querySelector("#zoom-label")?.textContent?.trim() || "",
    items,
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


def compare(a, b, label):
    am = {i["n"]: i for i in a["items"]}
    bm = {i["n"]: i for i in b["items"]}
    common = sorted(set(am) & set(bm), key=lambda s: int(s))
    drifts = []
    for n in common:
        dx = bm[n]["px"] - am[n]["px"]
        dy = bm[n]["py"] - am[n]["py"]
        drifts.append((abs(dx) + abs(dy), n, round(dx, 2), round(dy, 2)))
    drifts.sort(reverse=True)
    total = len(drifts)
    moved = [d for d in drifts if d[0] > 0.8]
    print("\n=== %s ===" % label)
    print("图纸宽度 %s -> %s  (比 %.3f)" % (a["img"][0], b["img"][0], b["img"][0] / a["img"][0]))
    print("气泡尺寸 %s -> %s  (比 %.3f)" % (a["items"][0]["size"] if a["items"] else 0,
                                            b["items"][0]["size"] if b["items"] else 0,
                                            (b["items"][0]["size"] / a["items"][0]["size"]) if a["items"] else 0))
    print("气泡数 %d / %d，共同 %d" % (len(a["items"]), len(b["items"]), total))
    print("相对位置漂移 >0.8%% 的气泡：%d 个" % len(moved))
    print("漂移最大的 8 个 (总漂移%, 编号, dx%, dy%):")
    for d in drifts[:8]:
        print("   %5.2f  #%-3s  dx=%+6.2f  dy=%+6.2f" % d)
    return drifts, moved


with sync_playwright() as p:
    browser = p.chromium.launch(channel="msedge", headless=True)
    page = browser.new_context(viewport={"width": 1440, "height": 900}).new_page()
    open_job(page)
    base = page.evaluate(PROBE)
    page.locator(".drawing-figure").first.screenshot(path="锚定_1440.png")

    page.set_viewport_size({"width": 1120, "height": 800})
    page.wait_for_timeout(2200)
    narrow = page.evaluate(PROBE)
    page.locator(".drawing-figure").first.screenshot(path="锚定_1120.png")

    page.set_viewport_size({"width": 1440, "height": 900})
    page.wait_for_timeout(1800)

    # 缩放按钮路径（zoomLevel）
    for _ in range(3):
        page.locator("#zoom-out").click()
        page.wait_for_timeout(500)
    zout = page.evaluate(PROBE)
    page.locator(".drawing-figure").first.screenshot(path="锚定_缩小.png")

    browser.close()

d1, m1 = compare(base, narrow, "容器变窄 1440 -> 1120")
d2, m2 = compare(base, zout, "缩放按钮 100% -> 缩小")

print("\n=== JSON 摘要 ===")
print(json.dumps({
    "base_img": base["img"], "narrow_img": narrow["img"], "zoom_label": base["zoom"],
    "narrow_items": len(narrow["items"]), "zoom_items": len(zout["items"]),
    "drift_gt_08_narrow": len(m1), "drift_gt_08_zoom": len(m2),
}, ensure_ascii=False))
