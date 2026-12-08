"""复现：编辑标注后气泡散到图纸右侧空白区。"""
import json
import sys

from playwright.sync_api import sync_playwright

SID = sys.argv[1] if len(sys.argv) > 1 else "1ddbf31017ec403abf1d42a42e452270b4609e46"
URL = "http://127.0.0.1:8908/app?demo=1"

MEASURE = """() => {
  const fig = document.querySelector('.drawing-figure');
  const stage = document.querySelector('.drawing-stage');
  const img = document.querySelector('.drawing-figure img');
  if (!fig || !stage || !img) return {err: 'no canvas'};
  const ir = img.getBoundingClientRect();
  const sr = stage.getBoundingClientRect();
  const fr = fig.getBoundingClientRect();
  const bubbles = [...document.querySelectorAll('.bubble-callout')].map(el => {
    const r = el.getBoundingClientRect();
    const cx = r.left + r.width / 2 - ir.left;
    const cy = r.top + r.height / 2 - ir.top;
    return {
      n: el.dataset.bubbleNumber,
      nx: +(cx / ir.width).toFixed(4),
      ny: +(cy / ir.height).toFixed(4),
      x: Math.round(r.left + r.width / 2),
      y: Math.round(r.top + r.height / 2),
    };
  });
  return {
    count: bubbles.length,
    img: [Math.round(ir.width), Math.round(ir.height), Math.round(ir.left), Math.round(ir.top)],
    stage: [Math.round(sr.width), Math.round(sr.height)],
    fig: [Math.round(fr.width), Math.round(fr.height)],
    zoom: getComputedStyle(fig).getPropertyValue('--zoom').trim(),
    bubbles,
  };
}"""


def summarize(m):
    if m.get("err"):
        return {"err": m["err"]}
    out = [b for b in m["bubbles"] if b["nx"] < -0.02 or b["nx"] > 1.02 or b["ny"] < -0.02 or b["ny"] > 1.02]
    return {
        "count": m["count"],
        "img": m["img"],
        "stage": m["stage"],
        "fig": m["fig"],
        "zoom": m["zoom"],
        "outside": len(out),
        "maxNx": max((b["nx"] for b in m["bubbles"]), default=None),
        "minNx": min((b["nx"] for b in m["bubbles"]), default=None),
        "maxNy": max((b["ny"] for b in m["bubbles"]), default=None),
        "sample_outside": [[b["n"], b["nx"], b["ny"]] for b in out[:6]],
    }


with sync_playwright() as p:
    b = p.chromium.launch(channel="msedge", headless=True)
    ctx = b.new_context(viewport={"width": 1440, "height": 900})
    ctx.add_cookies([{"name": "db_sid", "value": SID, "domain": "127.0.0.1", "path": "/"}])
    ctx.add_init_script("window.__audit = true;")
    pg = ctx.new_page()
    errs = []
    pg.on("pageerror", lambda e: errs.append("pageerror:" + str(e)[:160]))
    pg.on("console", lambda m: errs.append("console:" + m.text[:160]) if m.type == "error" else None)

    pg.goto(URL, wait_until="load", timeout=60000)
    pg.wait_for_timeout(6000)
    before = pg.evaluate(MEASURE)
    print("== 初始 ==", json.dumps(summarize(before), ensure_ascii=False))
    pg.screenshot(path="repro_edit_before.png")

    # 双击第一行打开编辑弹窗
    rows = pg.locator("#gdt-table-body tr")
    print("表格行数", rows.count())
    rows.first.dblclick()
    pg.wait_for_timeout(1200)
    visible = pg.evaluate("!document.getElementById('gdt-edit-modal').hidden")
    print("弹窗打开", visible)
    old = pg.input_value("#edit-dimension-text")
    print("原尺寸文本", repr(old))
    pg.fill("#edit-dimension-text", "99.5±0.1")
    pg.wait_for_timeout(200)
    pg.click("#modal-save-btn")
    pg.wait_for_timeout(2500)
    after = pg.evaluate(MEASURE)
    print("== 编辑后 ==", json.dumps(summarize(after), ensure_ascii=False))
    pg.screenshot(path="repro_edit_after.png")

    # 逐气泡对比位移
    if before.get("bubbles") and after.get("bubbles"):
        bm = {str(x["n"]): x for x in before["bubbles"]}
        moved = []
        for x in after["bubbles"]:
            y = bm.get(str(x["n"]))
            if not y:
                continue
            moved.append((abs(x["x"] - y["x"]), abs(x["y"] - y["y"]), x["n"], y["nx"], x["nx"]))
        moved.sort(reverse=True)
        print("位移最大 8 个 (dx,dy,编号,归一化前,归一化后):")
        for m in moved[:8]:
            print("   ", m)

    # 再触发一次容器变化（窗口缩放），看是否自愈
    pg.set_viewport_size({"width": 1280, "height": 860})
    pg.wait_for_timeout(1500)
    resized = pg.evaluate(MEASURE)
    print("== 改窗口后 ==", json.dumps(summarize(resized), ensure_ascii=False))
    pg.screenshot(path="repro_edit_resized.png")

    print("错误", errs[:6])
    b.close()
