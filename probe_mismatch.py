"""验证：stage 宽于图片时，气泡是否按 stage 铺开（复现"散到右侧"）。"""
import sys

from playwright.sync_api import sync_playwright

SID = sys.argv[1] if len(sys.argv) > 1 else "1ddbf31017ec403abf1d42a42e452270b4609e46"
BASE = "http://127.0.0.1:8908"

M = """() => {
  const img=document.querySelector('.drawing-figure img');
  const st=document.querySelector('.drawing-stage');
  const ir=img.getBoundingClientRect(), sr=st.getBoundingClientRect();
  const l=[...document.querySelectorAll('.bubble-callout')].map(el=>{
    const r=el.getBoundingClientRect();
    return +(((r.left+r.width/2)-ir.left)/ir.width).toFixed(3);
  });
  return {img:[Math.round(ir.width),Math.round(ir.height)], stage:[Math.round(sr.width),Math.round(sr.height)],
          nx:[Math.min(...l), Math.max(...l)], count:l.length};
}"""

with sync_playwright() as p:
    b = p.chromium.launch(channel="msedge", headless=True)
    ctx = b.new_context(viewport={"width": 1440, "height": 900})
    ctx.add_cookies([{"name": "db_sid", "value": SID, "domain": "127.0.0.1", "path": "/"}])
    pg = ctx.new_page()
    pg.goto(BASE + "/app?library=1", wait_until="load", timeout=60000)
    pg.wait_for_timeout(3500)
    pg.get_by_role("button", name="打开图纸").first.click()
    pg.wait_for_timeout(5000)
    pg.click("#view-ocr")
    pg.wait_for_timeout(2500)
    print("正常", pg.evaluate(M))

    # 让图片只有 stage 的 78% 宽（模拟"容器比图宽"的失配）
    pg.add_style_tag(content=".drawing-figure img{width:78% !important;}")
    pg.wait_for_timeout(800)
    pg.click("#zoom-out")          # 触发一次重排
    pg.wait_for_timeout(1500)
    print("图片变窄+重排", pg.evaluate(M))
    pg.screenshot(path="probe_mismatch.png")
    b.close()
