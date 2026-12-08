# -*- coding: utf-8 -*-
"""对比两条手工标注路径生成的框：
A = 命中已有 OCR 条目（用 OCR 框）
B = 区域重新识别（走 /region-ocr）
用截图里的绿色描边像素量出「实际画出来的框」，和用户拖出的选区对比。
"""
import json
import sqlite3
import sys

from PIL import Image
from playwright.sync_api import sync_playwright

PORT = 8909
URL = f"http://127.0.0.1:{PORT}/app"
DB = "fresh-data/app.db"

conn = sqlite3.connect(DB)
base = json.loads(conn.execute("select payload from jobs where job_id='ds-173141-805286'").fetchone()[0])
W = base["page_artifacts"][0]["width"]
H = base["page_artifacts"][0]["height"]
SID = conn.execute("select sid from sessions limit 1").fetchone()[0]

TARGETS = {it["text"]: it["bbox"] for it in base["ocr_items"]}
TEXT = "176±0.1"
BBOX = TARGETS[TEXT]


def green_boxes(path, scale):
    """在截图里找绿色描边（21,181,99 附近）的连通块外框。"""
    im = Image.open(path).convert("RGB")
    px = im.load()
    pts = []
    for y in range(im.height):
        for x in range(im.width):
            r, g, b = px[x, y]
            if g > 130 and g - r > 60 and g - b > 25 and r < 130:
                pts.append((x, y))
    if not pts:
        return None, 0

    # 简单的网格聚类，分开多个框
    boxes = []
    for x, y in pts:
        for bx in boxes:
            if bx[0] - 6 <= x <= bx[2] + 6 and bx[1] - 6 <= y <= bx[3] + 6:
                bx[0] = min(bx[0], x); bx[1] = min(bx[1], y)
                bx[2] = max(bx[2], x); bx[3] = max(bx[3], y)
                break
        else:
            boxes.append([x, y, x, y])
    boxes.sort(key=lambda b: -(b[2] - b[0]) * (b[3] - b[1]))
    return boxes[0], len(boxes)


def run(job_hint, label):
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)
        page = browser.new_context(viewport={"width": 1600, "height": 1000}).new_page()
        page.goto(URL, wait_until="domcontentloaded")
        page.evaluate("(sid) => localStorage.setItem('drawingBubbleSid', sid)", SID)
        page.goto(URL, wait_until="domcontentloaded")
        page.wait_for_timeout(2500)
        page.locator("#idle-history-button").click()
        page.wait_for_timeout(1500)
        # 按任务号找到卡片，再点它后面的「打开图纸」
        row = page.locator(
            f"xpath=//*[normalize-space(text())='{job_hint}']/following::button[normalize-space()='打开图纸'][1]"
        )
        row.click()
        page.wait_for_timeout(5000)

        box = page.locator(".drawing-figure img").first.bounding_box()
        sx, sy = box["width"] / W, box["height"] / H
        x1 = box["x"] + BBOX[0] * sx - 8
        y1 = box["y"] + BBOX[1] * sy - 8
        x2 = box["x"] + BBOX[2] * sx + 8
        y2 = box["y"] + BBOX[3] * sy + 8

        page.locator("#manual-annotation-toggle").click()
        page.wait_for_timeout(500)
        page.mouse.move(x1, y1)
        page.mouse.down()
        page.mouse.move(x2, y2, steps=12)
        page.mouse.up()

        # 最多等 120 秒，直到表格行数变化或出现绿框
        waited = 0
        while waited < 120:
            page.wait_for_timeout(2000)
            waited += 2
            stat = page.evaluate(
                "() => ({rows: document.querySelectorAll('#gdt-table-body tr').length,"
                " busy: document.body.classList.contains('manual-selecting'),"
                " modal: !document.querySelector('#manual-candidate-modal')?.hidden})"
            )
            if stat["rows"] > 0 or stat["modal"]:
                break
        if page.locator("#manual-candidate-modal").is_visible():
            print("  候选列表条数:", page.locator("#manual-candidate-list label").count())
            page.locator("#manual-candidate-add").click()
            page.wait_for_timeout(1500)
        page.wait_for_timeout(1500)

        rows = page.evaluate(
            "() => [...document.querySelectorAll('#gdt-table-body tr')].map(t => t.innerText.replace(/\\s+/g,' ').trim())"
        )
        print(f"  等待 {waited}s  表格行数 {len(rows)}")
        for r in rows[:3]:
            print("   行:", r)

        shot = f"repro_{label}.png"
        page.locator(".drawing-figure").first.screenshot(path=shot)
        # 选区在截图里的相对坐标
        fb = page.locator(".drawing-figure").first.bounding_box()
        rel = (x1 - fb["x"], y1 - fb["y"], x2 - fb["x"], y2 - fb["y"])
        browser.close()

    dpr = 1.0
    sel_w = rel[2] - rel[0]
    sel_h = rel[3] - rel[1]
    print(f"  选区(截图坐标) left={rel[0]:.0f} top={rel[1]:.0f} w={sel_w:.0f} h={sel_h:.0f}")
    gb, n = green_boxes(shot, dpr)
    if not gb:
        print("  截图里没找到绿色框")
        return
    gw, gh = gb[2] - gb[0], gb[3] - gb[1]
    print(f"  绿框(截图坐标) left={gb[0]} top={gb[1]} w={gw} h={gh}  共 {n} 个绿块")
    print(f"  → 宽比 {gw/sel_w:.2f}  高比 {gh/sel_h:.2f}  左偏 {gb[0]-rel[0]:+.0f}px  上偏 {gb[1]-rel[1]:+.0f}px")


print("=== A：命中已有 OCR 条目 ===")
run("test-manual-a", "pathA")
print("\n=== B：区域重新识别 ===")
run("test-manual-b", "pathB")
