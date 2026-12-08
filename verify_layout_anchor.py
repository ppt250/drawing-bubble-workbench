"""验证 v9：1) 正常情况位置不变 2) 容器比图宽时气泡仍贴着图片 3) 编辑后仍不漂"""
import json
import sys

from playwright.sync_api import sync_playwright

SID = sys.argv[1] if len(sys.argv) > 1 else "1ddbf31017ec403abf1d42a42e452270b4609e46"
BASE = "http://127.0.0.1:8908"

M = """() => {
  const img=document.querySelector('.drawing-figure img');
  const st=document.querySelector('.drawing-stage');
  if(!img||!st) return {err:'no canvas'};
  const ir=img.getBoundingClientRect(), sr=st.getBoundingClientRect();
  const l=[...document.querySelectorAll('.bubble-callout')].map(el=>{
    const r=el.getBoundingClientRect();
    return {nx:+(((r.left+r.width/2)-ir.left)/ir.width).toFixed(3),
            ny:+(((r.top+r.height/2)-ir.top)/ir.height).toFixed(3)};
  });
  const nx=l.map(b=>b.nx), ny=l.map(b=>b.ny);
  return {count:l.length,
          img:[Math.round(ir.width),Math.round(ir.height)],
          stage:[Math.round(sr.width),Math.round(sr.height)],
          nx:[Math.min(...nx),Math.max(...nx)], ny:[Math.min(...ny),Math.max(...ny)],
          out: l.filter(b=>b.nx<-0.02||b.nx>1.02||b.ny<-0.02||b.ny>1.02).length,
          list:l};
}"""


def p1(tag, m):
    if m.get("err"):
        print(tag, m["err"]); return
    print(f"{tag}: 气泡={m['count']} img={m['img']} stage={m['stage']} nx={m['nx']} ny={m['ny']} 出界={m['out']}")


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
    pg.get_by_role("button", name="打开图纸").nth(1).click()   # vt-big-0001（100 条）
    pg.wait_for_timeout(5000)
    pg.click("#view-ocr")
    pg.wait_for_timeout(2500)
    base = pg.evaluate(M)
    p1("[正常]", base)

    # 1) 缩放三档，位置应保持
    for i in range(3):
        pg.click("#zoom-out")
        pg.wait_for_timeout(900)
    z = pg.evaluate(M)
    p1("[缩到 3 档]", z)
    if base.get("list") and z.get("list"):
        d = max(abs(a["nx"] - c["nx"]) for a, c in zip(base["list"], z["list"]))
        print("   缩放后最大横向漂移 =", round(d, 4))

    # 2) 造失配：图片压到容器 78%
    pg.add_style_tag(content=".drawing-figure img{width:78% !important;}")
    pg.wait_for_timeout(600)
    pg.click("#zoom-in")
    pg.wait_for_timeout(1500)
    mm = pg.evaluate(M)
    p1("[图片比容器窄]", mm)
    pg.screenshot(path="v9_mismatch.png")

    # 3) 在失配状态下编辑一条，仍不应扩散
    pg.locator("#gdt-table-body tr").nth(4).dblclick()
    pg.wait_for_timeout(1000)
    pg.fill("#edit-dimension-text", "66.6±0.06")
    pg.click("#modal-save-btn")
    pg.wait_for_timeout(2500)
    mm2 = pg.evaluate(M)
    p1("[失配下编辑]", mm2)
    pg.screenshot(path="v9_mismatch_after_edit.png")

    print("错误", errs[:5])
    b.close()
