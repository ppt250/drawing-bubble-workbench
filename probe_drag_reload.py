"""测：拖动气泡 -> 刷新重开 -> 编辑，看拖拽位置是否被重置。"""
import json
import sys

from playwright.sync_api import sync_playwright

SID = sys.argv[1] if len(sys.argv) > 1 else "1ddbf31017ec403abf1d42a42e452270b4609e46"
BASE = "http://127.0.0.1:8908"

MEASURE = """() => {
  const img=document.querySelector('.drawing-figure img');
  if(!img) return {err:'no img'};
  const ir=img.getBoundingClientRect();
  const list=[...document.querySelectorAll('.bubble-callout')].map(el=>{
    const r=el.getBoundingClientRect();
    return {n:el.dataset.bubbleNumber, nx:+(((r.left+r.width/2)-ir.left)/ir.width).toFixed(3),
            ny:+(((r.top+r.height/2)-ir.top)/ir.height).toFixed(3)};
  });
  return {count:list.length, list};
}"""


def watch(pg, nums):
    m = pg.evaluate(MEASURE)
    d = {str(x["n"]): (x["nx"], x["ny"]) for x in m["list"]}
    return {n: d.get(str(n)) for n in nums}


def open_job(pg):
    pg.goto(BASE + "/app?library=1", wait_until="load", timeout=60000)
    pg.wait_for_timeout(3500)
    pg.get_by_role("button", name="打开图纸").first.click()
    pg.wait_for_timeout(5000)
    pg.click("#view-ocr")
    pg.wait_for_timeout(2500)


with sync_playwright() as p:
    b = p.chromium.launch(channel="msedge", headless=True)
    ctx = b.new_context(viewport={"width": 1440, "height": 900})
    ctx.add_cookies([{"name": "db_sid", "value": SID, "domain": "127.0.0.1", "path": "/"}])
    pg = ctx.new_page()
    errs = []
    pg.on("pageerror", lambda e: errs.append("pageerror:" + str(e)[:200]))
    pg.on("console", lambda m: errs.append("console:" + m.text[:200]) if m.type == "error" else None)

    open_job(pg)
    targets = ["1", "2", "3"]
    before = watch(pg, targets)
    print("拖前", before)

    # 拖 3 个气泡到明显不同位置
    for i, n in enumerate(targets):
        el = pg.locator(f'.bubble-callout[data-bubble-number="{n}"]')
        box = el.bounding_box()
        if not box:
            continue
        dx, dy = 40 + i * 15, 30 + i * 10
        pg.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        pg.mouse.down()
        pg.mouse.move(box["x"] + box["width"] / 2 + dx, box["y"] + box["height"] / 2 + dy, steps=8)
        pg.mouse.up()
        pg.wait_for_timeout(500)
    pg.wait_for_timeout(1500)
    dragged = watch(pg, targets)
    print("拖后", dragged)

    # 等自动保存完成
    pg.wait_for_timeout(2500)
    print("保存状态", pg.evaluate("(document.querySelector('#annotation-save-status')||{}).textContent"))

    # 刷新重开同一任务
    open_job(pg)
    after_reload = watch(pg, targets)
    print("刷新重开后", after_reload)

    # 编辑一条
    pg.locator("#gdt-table-body tr").nth(5).dblclick()
    pg.wait_for_timeout(1000)
    pg.fill("#edit-dimension-text", "55.5±0.05")
    pg.click("#modal-save-btn")
    pg.wait_for_timeout(2500)
    after_edit = watch(pg, targets)
    print("编辑后", after_edit)
    pg.screenshot(path="probe_drag_reload.png")
    print("错误", errs[:6])
    b.close()
