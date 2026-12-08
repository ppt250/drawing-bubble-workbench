"""按「用户的真实操作顺序」逐步复现，每步都量一次气泡坐标。"""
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
    return {n: el.dataset.bubbleNumber,
      nx: +(((r.left + r.width/2) - ir.left) / ir.width).toFixed(4),
      ny: +(((r.top + r.height/2) - ir.top) / ir.height).toFixed(4)};
  });
  const nx = bubbles.map(b=>b.nx), ny = bubbles.map(b=>b.ny);
  return {count: bubbles.length,
    img: [Math.round(ir.width), Math.round(ir.height)],
    stage: [Math.round(sr.width), Math.round(sr.height)],
    zoom: getComputedStyle(fig).getPropertyValue('--zoom').trim(),
    label: (document.querySelector('#zoom-label')||{}).textContent,
    nx: nx.length? [Math.min(...nx).toFixed(3), Math.max(...nx).toFixed(3)] : null,
    ny: ny.length? [Math.min(...ny).toFixed(3), Math.max(...ny).toFixed(3)] : null,
    bubbles};
}"""


def show(tag, m, ref=None):
    if m.get("err"):
        print(f"[{tag}] {m['err']}")
        return
    extra = ""
    if ref and ref.get("bubbles"):
        r = {str(x["n"]): x for x in ref["bubbles"]}
        d = [abs(x["nx"] - r[str(x["n"])]["nx"]) for x in m["bubbles"] if str(x["n"]) in r]
        extra = f" 最大横向位移={max(d):.3f}" if d else ""
    print(f"[{tag}] 气泡={m['count']} zoom={m['zoom']} label={m['label']} img={m['img']} stage={m['stage']} nx={m['nx']} ny={m['ny']}{extra}")
    out = [b for b in m["bubbles"] if b["nx"] < -0.02 or b["nx"] > 1.02 or b["ny"] < -0.02 or b["ny"] > 1.02]
    if out:
        print("   出界", len(out), "个:", [[b["n"], b["nx"], b["ny"]] for b in out[:5]])


with sync_playwright() as p:
    b = p.chromium.launch(channel="msedge", headless=True)
    ctx = b.new_context(viewport={"width": 1180, "height": 720})
    ctx.add_cookies([{"name": "db_sid", "value": SID, "domain": "127.0.0.1", "path": "/"}])
    pg = ctx.new_page()
    errs = []
    pg.on("pageerror", lambda e: errs.append("pageerror:" + str(e)[:200]))
    pg.on("console", lambda m: errs.append("console:" + m.text[:200]) if m.type == "error" else None)

    pg.goto(BASE + "/app?library=1", wait_until="load", timeout=60000)
    pg.wait_for_timeout(3500)
    pg.get_by_role("button", name="打开图纸").first.click()  # 最新任务
    pg.wait_for_timeout(5000)
    pg.click("#view-ocr")
    pg.wait_for_timeout(3000)
    base = pg.evaluate(MEASURE)
    show("初始", base)

    # 1) 缩放：点一次 -> 约 89%
    for _ in range(1):
        pg.click("#zoom-out")
        pg.wait_for_timeout(900)
    z = pg.evaluate(MEASURE)
    show("缩小后", z, base)

    # 2) 拖一个气泡
    box = pg.locator(".bubble-callout").first.bounding_box()
    if box:
        pg.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        pg.mouse.down()
        pg.mouse.move(box["x"] + box["width"] / 2 + 60, box["y"] + box["height"] / 2 + 30, steps=8)
        pg.mouse.up()
        pg.wait_for_timeout(1200)
        show("拖一个气泡后", pg.evaluate(MEASURE), base)

    # 3) 编辑一条标注
    rows = pg.locator("#gdt-table-body tr")
    rows.nth(3).dblclick()
    pg.wait_for_timeout(1000)
    pg.fill("#edit-dimension-text", "77.7±0.02")
    pg.click("#modal-save-btn")
    pg.wait_for_timeout(2500)
    show("编辑后", pg.evaluate(MEASURE), base)
    pg.screenshot(path="probe_giant_after.png")

    # 4) 再缩放一次
    pg.click("#zoom-out")
    pg.wait_for_timeout(1500)
    show("再缩小", pg.evaluate(MEASURE), base)

    # 5) 回 100%
    for _ in range(4):
        pg.click("#zoom-in")
        pg.wait_for_timeout(500)
    pg.wait_for_timeout(1200)
    show("回放大", pg.evaluate(MEASURE), base)
    pg.screenshot(path="probe_giant_zoom.png")

    print("错误", errs[:6])
    b.close()
