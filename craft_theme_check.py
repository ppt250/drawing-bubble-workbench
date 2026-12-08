"""验证右上角主题切换按钮是否真的生效（浅色覆盖层是否把它钉死）。"""
import sqlite3

from playwright.sync_api import sync_playwright

URL = "http://127.0.0.1:8908/app"
conn = sqlite3.connect("e2e-data/app.db")
SID = conn.execute("select sid from sessions limit 1").fetchone()[0]
conn.close()

PROBE = "() => ({ bg: getComputedStyle(document.body).backgroundColor, cls: document.body.className })"

with sync_playwright() as p:
    b = p.chromium.launch(channel="msedge", headless=True)
    page = b.new_context(viewport={"width": 1440, "height": 900}).new_page()
    page.goto(URL, wait_until="domcontentloaded")
    page.evaluate("(s) => localStorage.setItem('drawingBubbleSid', s)", SID)
    page.goto(URL, wait_until="networkidle")
    page.wait_for_timeout(2500)
    print("初始    :", page.evaluate(PROBE))
    page.locator("#theme-toggle").click()
    page.wait_for_timeout(1200)
    print("点一次  :", page.evaluate(PROBE))
    page.locator("#theme-toggle").click()
    page.wait_for_timeout(1200)
    print("再点一次:", page.evaluate(PROBE))
    b.close()
