# -*- coding: utf-8 -*-
"""新页面真浏览器检查：/home 工具箱、/cad 出图页渲染与交互是否正常。"""
import os
import sys

from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:8891"
OUT = os.path.dirname(os.path.abspath(__file__))
PASS, FAIL = [], []


def ok(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  " + str(extra)[:240]))


with sync_playwright() as p:
    br = p.chromium.launch(channel="msedge", headless=True)
    pg = br.new_page(viewport={"width": 1440, "height": 900})
    errs = []
    pg.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
    pg.on("pageerror", lambda e: errs.append(str(e)))

    pg.goto(BASE + "/home", wait_until="networkidle", timeout=30000)
    ok("工具箱页标题", "图纸工具箱" in pg.title(), pg.title())
    cards = pg.locator("a.card")
    ok("两个功能入口", cards.count() == 2, cards.count())
    # 无横向溢出
    ow = pg.evaluate("document.documentElement.scrollWidth")
    ok("工具箱页无横向溢出", ow <= 1441, ow)
    pg.screenshot(path=os.path.join(OUT, "home_v11.png"), full_page=True)

    pg.click("#entry-cad")
    pg.wait_for_load_state("networkidle", timeout=30000)
    ok("进入 /cad", pg.url.endswith("/cad"), pg.url)
    ok("出图页有上传控件", pg.locator("input[type=file]").count() >= 1,
       pg.locator("input[type=file]").count())
    body = pg.inner_text("body")
    ok("出图页文案含 DXF", "DXF" in body or "dxf" in body.lower())
    ow2 = pg.evaluate("document.documentElement.scrollWidth")
    ok("出图页无横向溢出", ow2 <= 1441, ow2)
    pg.screenshot(path=os.path.join(OUT, "cad_v11.png"), full_page=True)

    pg.goto(BASE + "/app", wait_until="domcontentloaded", timeout=30000)
    ok("气泡页仍可打开", "app.js" in pg.content() or pg.locator("canvas").count() > 0)

    # 小屏检查
    small = br.new_page(viewport={"width": 390, "height": 844})
    small.goto(BASE + "/home", wait_until="networkidle", timeout=30000)
    ow3 = small.evaluate("document.documentElement.scrollWidth")
    ok("手机宽度无横向溢出", ow3 <= 391, ow3)
    small.screenshot(path=os.path.join(OUT, "home_v11_mobile.png"), full_page=True)

    real = [e for e in errs if "401" not in e and "/api/jobs" not in e]
    ok("控制台无异常", not real, real[:3])
    br.close()

print("\n=== %d passed, %d failed ===" % (len(PASS), len(FAIL)))
sys.exit(1 if FAIL else 0)
