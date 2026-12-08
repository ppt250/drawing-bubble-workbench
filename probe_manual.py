"""测手工标注：框选一块区域新增气泡，看新气泡和其他气泡的坐标。"""
import json
import sys

from playwright.sync_api import sync_playwright

SID = sys.argv[1] if len(sys.argv) > 1 else "1ddbf31017ec403abf1d42a42e452270b4609e46"
BASE = "http://127.0.0.1:8908"

MEASURE = """() => {
  const fig=document.querySelector('.drawing-figure'), stage=document.querySelector('.drawing-stage'),
        img=document.querySelector('.drawing-figure img');
  if(!fig||!stage||!img) return {err:'no canvas'};
  const ir=img.getBoundingClientRect();
  const list=[...document.querySelectorAll('.bubble-callout')].map(el=>{
    const r=el.getBoundingClientRect();
    return {n:el.dataset.bubbleNumber, nx:+(((r.left+r.width/2)-ir.left)/ir.width).toFixed(3),
            ny:+(((r.top+r.height/2)-ir.top)/ir.height).toFixed(3)};
  });
  return {count:list.length, img:[Math.round(ir.width),Math.round(ir.height)], list};
}"""

with sync_playwright() as p:
    b = p.chromium.launch(channel="msedge", headless=True)
    ctx = b.new_context(viewport={"width": 1440, "height": 900})
    ctx.add_cookies([{"name": "db_sid", "value": SID, "domain": "127.0.0.1", "path": "/"}])
    pg = ctx.new_page()
    errs = []
    pg.on("pageerror", lambda e: errs.append("pageerror:" + str(e)[:200]))
    pg.on("console", lambda m: errs.append("console:" + m.text[:200]) if m.type == "error" else None)

    pg.goto(BASE + "/app?library=1", wait_until="load", timeout=60000)
    pg.wait_for_timeout(3500)
    pg.get_by_role("button", name="打开图纸").first.click()
    pg.wait_for_timeout(5000)
    pg.click("#view-ocr")
    pg.wait_for_timeout(2500)
    before = pg.evaluate(MEASURE)
    print("初始 气泡数", before["count"], "img", before["img"])

    # 打开手工标注
    pg.click("#manual-annotation-toggle")
    pg.wait_for_timeout(800)
    print("手工标注模式", pg.evaluate("document.body.classList.contains('manual-annotation-active')"))

    # 在图纸中部框一块
    img = pg.locator(".drawing-figure img").bounding_box()
    x0 = img["x"] + img["width"] * 0.30
    y0 = img["y"] + img["height"] * 0.30
    pg.mouse.move(x0, y0)
    pg.mouse.down()
    pg.mouse.move(x0 + 120, y0 + 26, steps=10)
    pg.mouse.up()
    pg.wait_for_timeout(2500)

    modal = pg.evaluate("!document.getElementById('gdt-edit-modal').hidden")
    print("创建弹窗", modal)
    if modal:
        pg.fill("#edit-dimension-text", "33.3±0.03")
        pg.click("#modal-save-btn")
        pg.wait_for_timeout(2500)

    after = pg.evaluate(MEASURE)
    print("新增后 气泡数", after["count"], "img", after["img"])
    bm = {str(x["n"]): x for x in before["list"]}
    moved = [(round(abs(y["nx"] - bm[str(y["n"])]["nx"]), 3), y["n"], bm[str(y["n"])]["nx"], y["nx"])
             for y in after["list"] if str(y["n"]) in bm]
    moved.sort(reverse=True)
    print("位移最大 5:", moved[:5])
    newones = [y for y in after["list"] if str(y["n"]) not in bm]
    print("新增气泡", newones)
    out = [y for y in after["list"] if y["nx"] < -0.02 or y["nx"] > 1.02 or y["ny"] < -0.02 or y["ny"] > 1.02]
    print("出界", len(out), out[:5])
    pg.screenshot(path="probe_manual_add.png")
    print("错误", errs[:6])
    b.close()
