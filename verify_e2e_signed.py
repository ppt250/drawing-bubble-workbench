# -*- coding: utf-8 -*-
"""端到端：历史图纸库打开一张「真实走 /uploads 签名」的图纸，图必须能显示。

这条链路是本轮改动里最容易踩坑的一处：
图片地址由后端签名、前端 <img> 直接加载（不带 X-Session-Id 头），
签名或静态出口任何一处出错，表现都是「画布空白」。
"""
import os
import sys

from playwright.sync_api import sync_playwright

SID = sys.argv[1] if len(sys.argv) > 1 else "3cf9f1eb79464086b9e4e20eec91ce349e353cb2"
PID = sys.argv[2] if len(sys.argv) > 2 else ""
BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(BASE, "mirror"))
os.environ.setdefault("DB_DATA_DIR", os.path.join(BASE, "mirror", "data"))

import server as srv  # noqa: E402

JID = "ds-e2e-signed"
PASS, FAIL = [], []


def ok(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  " + str(extra)[:220]))


def seed():
    """造一个属于本测试账号、带真实图片文件的任务。"""
    srv.dta.init_storage()
    u = srv.dta.identify("ui-audit", "界面审计")
    up = os.path.join(srv.dta.UPLOAD_DIR, JID + ".png")
    os.makedirs(srv.dta.UPLOAD_DIR, exist_ok=True)
    with open(os.path.join(srv.STATIC, "demo-drawing.png"), "rb") as fh:
        png = fh.read()
    with open(up, "wb") as fh:
        fh.write(png)
    url = srv.upload_url(JID)
    payload = {
        "job_id": JID, "status": "done", "progress": 100,
        "message": "端到端验收", "original_filename": "端到端_签名图纸.png",
        "summary": {"pages": 1, "ocr_items": 3, "dimensions": 3,
                    "tolerances": 1, "gdt_dimensions": 3, "gdt_candidates": 0},
        "excel_url": "/api/jobs/%s/excel" % JID,
        "page_artifacts": [{"page": 1, "original_image_url": url, "ocr_image_url": url,
                            "width": 1200, "height": 840}],
        "gdt_dimensions": [
            {"page": 1, "bubble_number": 1, "bbox": [300, 300, 360, 330], "text": "20",
             "nominal": "20", "upper": "0.1", "lower": "-0.1", "gage": "",
             "category": "linear", "annotation_type": "linear", "confidence": 0.9,
             "review_status": "needs_review", "source": "e2e"},
        ],
        "annotation_state": {}, "diagnostics": {},
    }
    with srv.JOBS_LOCK:
        srv.JOBS.save(JID, payload, user_id=u.get("dingtalk_userid") or "",
                      filename="端到端_签名图纸.png")
    return u, url


def main():
    u, url = seed()
    print("种子任务", JID, "签名地址", url)
    with sync_playwright() as p:
        b = p.chromium.launch(channel="msedge", headless=True)
        ctx = b.new_context(viewport={"width": 1536, "height": 900})
        ctx.add_cookies([{"name": "db_sid", "value": SID, "domain": "127.0.0.1", "path": "/"}])
        pg = ctx.new_page()
        errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)[:200]))
        pg.on("console", lambda m: errs.append("console:" + m.text[:160]) if m.type == "error" else None)
        pg.goto("http://127.0.0.1:%d/app?library=1" % int(PID or 8908), wait_until="load")
        pg.wait_for_timeout(4000)
        row = pg.locator("text=端到端_签名图纸").first
        ok("历史库能看到任务", row.count() > 0)
        btn = pg.locator("button:has-text('打开图纸')").first
        ok("有打开图纸按钮", btn.count() > 0)
        btn.click()
        pg.wait_for_timeout(4000)

        info = pg.evaluate(r"""
        () => {
          const img = document.querySelector(".drawing-stage img");
          if (!img) return {found: false};
          return {found: true, complete: img.complete, w: img.naturalWidth,
                  h: img.naturalHeight, src: img.getAttribute("src")};
        }
        """)
        ok("画布图片元素存在", info.get("found"), info)
        ok("图纸真的解码出来了（naturalWidth>0）", (info.get("w") or 0) > 0, info)
        ok("图片地址带签名票", "?t=" in str(info.get("src", "")), info.get("src"))
        bubbles = pg.locator(".bubble-callout").count()
        ok("气泡渲染出来了", bubbles >= 1, bubbles)
        ok("无控制台报错", not errs, errs[:3])
        pg.screenshot(path="e2e_signed_ok.png")
        b.close()

    print("\n=== %d passed, %d failed ===" % (len(PASS), len(FAIL)))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
