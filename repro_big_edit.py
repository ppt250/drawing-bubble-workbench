"""打开合成任务 -> 气泡视图 -> 编辑一条标注 -> 对比气泡坐标。"""
import json
import sys

from playwright.sync_api import sync_playwright

SID = sys.argv[1] if len(sys.argv) > 1 else "1ddbf31017ec403abf1d42a42e452270b4609e46"
BASE = "http://127.0.0.1:8908"

MEASURE = """() => {
  const fig = document.querySelector('.drawing-figure');
  const stage = document.querySelector('.drawing-stage');
  const img = document.querySelector('.drawing-figure img');
  if (!fig || !stage || !img) return {err: 'no canvas'};
  const ir = img.getBoundingClientRect();
  const sr = stage.getBoundingClientRect();
  const bubbles = [...document.querySelectorAll('.bubble-callout')].map(el => {
    const r = el.getBoundingClientRect();
    return {
      n: el.dataset.bubbleNumber,
      nx: +(((r.left + r.width / 2) - ir.left) / ir.width).toFixed(4),
      ny: +(((r.top + r.height / 2) - ir.top) / ir.height).toFixed(4),
      x: Math.round(r.left + r.width / 2),
      y: Math.round(r.top + r.height / 2),
    };
  });
  return {
    count: bubbles.length,
    img: [Math.round(ir.width), Math.round(ir.height)],
    natural: [img.naturalWidth, img.naturalHeight],
    stage: [Math.round(sr.width), Math.round(sr.height)],
    zoom: getComputedStyle(fig).getPropertyValue('--zoom').trim(),
    bubbles,
  };
}"""


def summarize(m):
    if m.get("err"):
        return {"err": m["err"]}
    out = [b for b in m["bubbles"] if b["nx"] < -0.02 or b["nx"] > 1.02 or b["ny"] < -0.02 or b["ny"] > 1.02]
    nx = [b["nx"] for b in m["bubbles"]] or [0]
    ny = [b["ny"] for b in m["bubbles"]] or [0]
    return {
        "count": m["count"], "img": m["img"], "natural": m["natural"], "stage": m["stage"], "zoom": m["zoom"],
        "outside": len(out), "nx": [round(min(nx), 3), round(max(nx), 3)], "ny": [round(min(ny), 3), round(max(ny), 3)],
        "sample_outside": [[b["n"], b["nx"], b["ny"]] for b in out[:5]],
    }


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
    open_btns = pg.get_by_role("button", name="打开图纸")
    print("库中可打开任务", open_btns.count())
    open_btns.first.click()
    pg.wait_for_timeout(5000)

    # 切到气泡视图
    called = False
    for sel in ["#view-ocr"]:
        if pg.locator(sel).count():
            pg.locator(sel).first.click()
            called = True
            break
    print("切气泡视图", called)
    pg.wait_for_timeout(3000)

    before = pg.evaluate(MEASURE)
    print("== 初始 ==", json.dumps(summarize(before), ensure_ascii=False))
    pg.screenshot(path="repro_big_before.png", full_page=False)

    rows = pg.locator("#gdt-table-body tr")
    print("表格行数", rows.count())
    if rows.count():
        rows.first.dblclick()
        pg.wait_for_timeout(1200)
        print("弹窗", pg.evaluate("!document.getElementById('gdt-edit-modal').hidden"))
        pg.fill("#edit-dimension-text", "88.8±0.05")
        pg.click("#modal-save-btn")
        pg.wait_for_timeout(3000)
        after = pg.evaluate(MEASURE)
        print("== 编辑后 ==", json.dumps(summarize(after), ensure_ascii=False))
        pg.screenshot(path="repro_big_after.png")
        if before.get("bubbles") and after.get("bubbles"):
            bm = {str(x["n"]): x for x in before["bubbles"]}
            moved = []
            for x in after["bubbles"]:
                y = bm.get(str(x["n"]))
                if y:
                    moved.append((round(abs(x["nx"] - y["nx"]), 3), b["n"]))
            moved.sort(reverse=True)
            print("归一化横向位移最大 6 个:", moved[:8])

    print("错误", errs[:8])
    b.close()
