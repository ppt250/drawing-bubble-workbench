# -*- coding: utf-8 -*-
"""复现「手工框选后，气泡/高亮框只盖住文字的一部分」。

做法：知道某个尺寸文字在 artifact 坐标里的真实框（从任务数据里取），
在页面上按这个框拖一个选区，然后读回新生成的高亮框，和拖出来的框对比。
"""
import json
import sqlite3
import sys

from playwright.sync_api import sync_playwright

PORT = 8909
URL = f"http://127.0.0.1:{PORT}/app"
DB = "fresh-data/app.db"
JOB = "ds-173141-805286"

conn = sqlite3.connect(DB)
payload = json.loads(conn.execute("select payload from jobs where job_id=?", (JOB,)).fetchone()[0])
art = payload["page_artifacts"][0]
W, H = art["width"], art["height"]

# 挑几个横向长文本，看框的宽高比是否合理
targets = []
for it in payload["ocr_items"]:
    b = it["bbox"]
    w, h = b[2] - b[0], b[3] - b[1]
    if len(it["text"]) >= 4 and w > 0 and h > 0 and w / h > 1.2:
        targets.append((it["text"], b, round(w / h, 2)))
targets.sort(key=lambda t: -len(t[0]))
print("候选长文本（text, bbox, 宽高比）：")
for t in targets[:8]:
    print("   ", t)

TEXT, BBOX, _ = targets[0]

STATE = r"""
() => {
  const figs = [...document.querySelectorAll(".drawing-figure")];
  const f = figs[0];
  const img = f?.querySelector("img");
  const ir = img?.getBoundingClientRect();
  const bubbles = [...document.querySelectorAll(".bubble-callout")].map(el => {
    const r = el.getBoundingClientRect();
    return { n: el.dataset.bubbleNumber, x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height) };
  });
  const hl = [...document.querySelectorAll(".dimension-highlight")].map(el => {
    const r = el.getBoundingClientRect();
    return { x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height) };
  });
  const rows = [...document.querySelectorAll("#gdt-table-body tr")].map(tr => tr.innerText.replace(/\s+/g, " ").trim());
  return { img: ir ? { x: ir.x, y: ir.y, w: ir.width, h: ir.height } : null, bubbles, hl, rows };
}
"""

SID = conn.execute("select sid from sessions limit 1").fetchone()[0]

with sync_playwright() as p:
    browser = p.chromium.launch(channel="msedge", headless=True)
    page = browser.new_context(viewport={"width": 1600, "height": 1000}).new_page()
    errs = []
    page.on("pageerror", lambda e: errs.append(str(e)[:300]))
    page.on("console", lambda m: errs.append("console:" + m.text[:200]) if m.type == "error" else None)

    page.goto(URL, wait_until="domcontentloaded")
    page.evaluate("(sid) => localStorage.setItem('drawingBubbleSid', sid)", SID)
    page.goto(URL, wait_until="domcontentloaded")
    page.wait_for_timeout(2500)
    page.locator("#idle-history-button").click()
    page.wait_for_timeout(1600)
    btn = page.get_by_role("button", name="打开图纸", exact=True).first
    if btn.count():
        btn.click()
    page.wait_for_timeout(5000)

    st = page.evaluate(STATE)
    print("\n图纸显示尺寸：", st["img"], " 气泡数：", len(st["bubbles"]), " 高亮框：", len(st["hl"]))
    if not st["img"]:
        print("ERROR 图纸未加载")
        sys.exit(1)

    ir = st["img"]
    sx = ir["w"] / W
    sy = ir["h"] / H
    # artifact 坐标 → 屏幕坐标
    bx1 = ir["x"] + BBOX[0] * sx
    by1 = ir["y"] + BBOX[1] * sy
    bx2 = ir["x"] + BBOX[2] * sx
    by2 = ir["y"] + BBOX[3] * sy
    pad = 6
    sx1, sy1, sx2, sy2 = bx1 - pad, by1 - pad, bx2 + pad, by2 + pad
    print(f"目标文字 {TEXT!r}  artifact 框 {BBOX}")
    print(f"拖拽选区（屏幕）: ({sx1:.0f},{sy1:.0f}) → ({sx2:.0f},{sy2:.0f})  宽高 {sx2-sx1:.0f}x{sy2-sy1:.0f}")

    before_rows = len(st["rows"])
    # 进入手工标注模式
    page.locator("#manual-annotation-toggle").click()
    page.wait_for_timeout(600)
    page.mouse.move(sx1, sy1)
    page.mouse.down()
    page.mouse.move(sx2, sy2, steps=12)
    page.mouse.up()
    page.wait_for_timeout(2500)

    # 若弹了候选列表，直接确认
    if page.locator("#manual-candidate-modal").is_visible():
        print("出现候选列表，条目：", page.locator("#manual-candidate-list label").count())
        page.locator("#manual-candidate-add").click()
        page.wait_for_timeout(1500)

    st2 = page.evaluate(STATE)
    print("\n新表格行数：", len(st2["rows"]), "（之前", before_rows, "）")
    print("最后 3 行：")
    for r in st2["rows"][-3:]:
        print("   ", r)

    # 找出落在拖拽选区附近的高亮框（新加的那个）
    best = None
    for h in st2["hl"]:
        if h["x"] > sx1 - 40 and h["x"] < sx2 + 40 and h["y"] > sy1 - 40 and h["y"] < sy2 + 40:
            best = h
    print("\n选区附近的绿框：", best)
    if best:
        sel_w = sx2 - sx1
        sel_h = sy2 - sy1
        print(f"选区 {sel_w:.0f}x{sel_h:.0f}  →  绿框 {best['w']}x{best['h']}  宽比 {best['w']/sel_w:.2f}  高比 {best['h']/sel_h:.2f}")
        print(f"选区左 {sx1:.0f} 绿框左 {best['x']}  偏差 {best['x']-sx1:+.0f}px")
        print(f"选区上 {sy1:.0f} 绿框上 {best['y']}  偏差 {best['y']-sy1:+.0f}px")

    page.locator(".drawing-figure").first.screenshot(path="repro_manual.png")
    print("\n截图 repro_manual.png")
    if errs:
        print("页面报错：", errs[:5])
    browser.close()
