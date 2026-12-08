# -*- coding: utf-8 -*-
"""手工框选专项验收：框必须盖住整串尺寸，而不是只压住其中两个字符。

用例 C：把 OCR 条目故意改成「只有中间两个字符」的碎片框，模拟线上真实情况
（OCR 把 120.00 ±0.10 拆成几段），框选整串后应当自动长回整串。
用例 D：一次框选多处尺寸，各自独立成框，不能粘成一整块。
"""
import json
import sqlite3
import sys

from PIL import Image
from playwright.sync_api import sync_playwright

PORT = 8909
URL = f"http://127.0.0.1:{PORT}/app"
DB = "fresh-data/app.db"
PASS, FAIL = [], []


def ok(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + ("  " + str(extra)[:240] if not cond else ""))


conn = sqlite3.connect(DB)
base = json.loads(conn.execute("select payload from jobs where job_id='ds-173141-805286'").fetchone()[0])
W = base["page_artifacts"][0]["width"]
H = base["page_artifacts"][0]["height"]
SID = conn.execute("select sid from sessions limit 1").fetchone()[0]

ITEMS = {it["text"]: it for it in base["ocr_items"]}
TEXT = "176±0.1"
FULL = ITEMS[TEXT]["bbox"]
fw, fh = FULL[2] - FULL[0], FULL[3] - FULL[1]
mid = (FULL[0] + FULL[2]) / 2
FRAG = [round(mid - fw * 0.16), FULL[1], round(mid + fw * 0.16), FULL[3]]

MULTI_TEXTS = ["2.3±0.1", "2.2±0.1"]


def make_job(jid, mutate):
    payload = json.loads(json.dumps(base))
    payload["job_id"] = jid
    payload["original_filename"] = jid
    payload["gdt_dimensions"] = []
    payload["gdt_candidates"] = []
    payload["page_artifacts"][0]["original_image_url"] = f"/uploads/{jid}.png"
    payload["page_artifacts"][0]["ocr_image_url"] = f"/uploads/{jid}.png"
    mutate(payload)
    return payload


def save(jid, payload):
    import shutil
    shutil.copyfile("fresh-data/uploads/ds-173141-805286.png", f"fresh-data/uploads/{jid}.png")
    conn.execute("delete from jobs where job_id=?", (jid,))
    conn.execute(
        "insert into jobs(job_id,payload,created_at,filename,user_id) values(?,?,?,?,?)",
        (jid, json.dumps(payload, ensure_ascii=False), "2026-11-13 13:10:00", jid + ".png", "fresh-user"),
    )
    conn.commit()


def frag_payload(p):
    for it in p["ocr_items"]:
        if it["text"] == TEXT:
            it["bbox"] = list(FRAG)


def multi_payload(p):
    keep = set(MULTI_TEXTS)
    p["ocr_items"] = [it for it in p["ocr_items"] if it["text"] in keep]


save("test-manual-c", make_job("test-manual-c", frag_payload))
save("test-manual-d", make_job("test-manual-d", multi_payload))


def green_blocks(path):
    im = Image.open(path).convert("RGB")
    px = im.load()
    boxes = []
    for y in range(im.height):
        for x in range(im.width):
            r, g, b = px[x, y]
            if g > 130 and g - r > 60 and g - b > 25 and r < 130:
                for bx in boxes:
                    if bx[0] - 8 <= x <= bx[2] + 8 and bx[1] - 8 <= y <= bx[3] + 8:
                        bx[0] = min(bx[0], x); bx[1] = min(bx[1], y)
                        bx[2] = max(bx[2], x); bx[3] = max(bx[3], y)
                        break
                else:
                    boxes.append([x, y, x, y])
    return sorted(boxes, key=lambda b: -((b[2] - b[0]) * (b[3] - b[1])))


def drag(page, rect_display, bounds3=None):
    x1 = page.eval_on_selector(
        ".drawing-figure img",
        "(img, r) => { const b = img.getBoundingClientRect(); return [b.x + r[0], b.y + r[1], b.x + r[2], b.y + r[3]]; }",
        rect_display,
    )
    page.locator("#manual-annotation-toggle").click()
    page.wait_for_timeout(400)
    page.mouse.move(x1[0], x1[1])
    page.mouse.down()
    page.mouse.move(x1[2], x1[3], steps=12)
    page.mouse.up()
    return x1


def batch_add(page, expect_rows):
    waited = 0
    while waited < 90:
        page.wait_for_timeout(2000)
        waited += 2
        rows = page.locator("#gdt-table-body tr").count()
        if rows >= expect_rows:
            break
        if page.locator("#manual-candidate-modal").is_visible():
            page.locator("#candidate-modal-add").click()
    if page.locator("#manual-candidate-modal").is_visible():
        page.locator("#candidate-modal-add").click()
    page.wait_for_timeout(1500)


with sync_playwright() as p:
    browser = p.chromium.launch(channel="msedge", headless=True)
    page = browser.new_context(viewport={"width": 1600, "height": 1000}).new_page()
    errs = []
    page.on("pageerror", lambda e: errs.append(str(e)[:200]))
    page.goto(URL, wait_until="domcontentloaded")
    page.evaluate("(sid) => localStorage.setItem('drawingBubbleSid', sid)", SID)
    page.goto(URL, wait_until="domcontentloaded")
    page.wait_for_timeout(2500)

    # ---------------- 用例 C：碎片框应长回整串
    page.locator("#idle-history-button").click()
    page.wait_for_timeout(1500)
    page.locator("xpath=//*[normalize-space(text())='test-manual-c']/following::button[normalize-space()='打开图纸'][1]").click()
    page.wait_for_timeout(5000)
    box = page.locator(".drawing-figure img").first.bounding_box()
    sx, sy = box["width"] / W, box["height"] / H
    pad = 6
    rect = [FULL[0] * sx - pad, FULL[1] * sy - pad, FULL[2] * sx + pad, FULL[3] * sy + pad]
    print(f"碎片框 {FRAG}（宽 {FRAG[2]-FRAG[0]}）  完整文字框 {FULL}（宽 {fw}）")
    drag(page, rect)
    batch_add(page, 1)
    rows = page.evaluate("() => [...document.querySelectorAll('#gdt-table-body tr')].map(t=>t.innerText.replace(/\\s+/g,' ').trim())")
    ok("C 生成了 1 条标注", len(rows) == 1, rows)
    shot = "manual_case_c.png"
    page.locator(".drawing-figure").first.screenshot(path=shot)
    blocks = green_blocks(shot)
    fb = page.locator(".drawing-figure").first.bounding_box()
    if not blocks:
        ok("C 画出了高亮框", False, "未找到绿框")
    else:
        bw = blocks[0][2] - blocks[0][0]
        # 期望值取「墨迹真实跨度」而不是 OCR 框：OCR 框常带几像素留白，
        # 而这里要验的是「框有没有盖住整串字」，所以按像素墨迹算。
        im = Image.open("fresh-data/uploads/ds-173141-805286.png").convert("RGB")
        cols = []
        for x in range(FULL[0] - 6, FULL[2] + 6):
            ink = any(
                sum(im.getpixel((x, y))[:3][i] * w for i, w in enumerate((0.299, 0.587, 0.114))) < 165
                for y in range(FULL[1], FULL[3])
            )
            if ink:
                cols.append(x)
        ink_w = (max(cols) - min(cols) + 1) * sx if cols else fw * sx
        sel_w = rect[2] - rect[0]
        print(f"绿框宽 {bw}px  墨迹跨度 {ink_w:.0f}px  OCR框宽 {fw*sx:.0f}px  框选宽 {sel_w:.0f}px")
        ok("C 高亮框覆盖整串尺寸（≥墨迹跨度 92%）", bw >= ink_w * 0.92, f"{bw} vs {ink_w:.0f}")
        ok("C 高亮框没有胀到整个选区（≤墨迹跨度 130%）", bw <= ink_w * 1.3, f"{bw} vs {ink_w:.0f}")
        ok("C 高亮框不超过框选范围", bw <= sel_w + 3, f"{bw} vs {sel_w:.0f}")
        ok("C 高亮框不越出选区左边", blocks[0][0] >= rect[0] - 4, (blocks[0][0], rect[0]))

    # ---------------- 用例 D：多处尺寸各自成框
    page.goto(URL, wait_until="domcontentloaded")
    page.wait_for_timeout(2500)
    page.locator("#idle-history-button").click()
    page.wait_for_timeout(1200)
    page.locator("xpath=//*[normalize-space(text())='test-manual-d']/following::button[normalize-space()='打开图纸'][1]").click()
    page.wait_for_timeout(5000)
    box = page.locator(".drawing-figure img").first.bounding_box()
    sx, sy = box["width"] / W, box["height"] / H
    rects = [ITEMS[t]["bbox"] for t in MULTI_TEXTS]
    x1 = min(r[0] for r in rects) - 8
    y1 = min(r[1] for r in rects) - 8
    x2 = max(r[2] for r in rects) + 8
    y2 = max(r[3] for r in rects) + 8
    drag(page, [x1 * sx, y1 * sy, x2 * sx, y2 * sy])
    batch_add(page, 2)
    rows = page.evaluate("() => [...document.querySelectorAll('#gdt-table-body tr')].map(t=>t.innerText.replace(/\\s+/g,' ').trim())")
    ok("D 两处尺寸各自生成一条标注", len(rows) == 2, rows)
    shot = "manual_case_d.png"
    page.locator(".drawing-figure").first.screenshot(path=shot)
    blocks = green_blocks(shot)
    print("D 绿框数量:", len(blocks), [(b[2] - b[0], b[3] - b[1]) for b in blocks[:4]])
    ok("D 没有被粘成一整块", len(blocks) >= 1 and all((b[2] - b[0]) < (x2 - x1) * sx for b in blocks[:2]), blocks[:2])
    ok("无前端报错", not errs, errs)
    browser.close()

print("\n=== %d passed, %d failed ===" % (len(PASS), len(FAIL)))
if FAIL:
    print("FAILED:", FAIL)
    sys.exit(1)
