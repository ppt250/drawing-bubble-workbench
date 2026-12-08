"""确认水滴状样式的实际渲染：样式值、引线数量、气泡尺寸。"""
import sqlite3

from playwright.sync_api import sync_playwright

URL = "http://127.0.0.1:8909/app"
conn = sqlite3.connect("fresh-data/app.db")
SID = conn.execute("select sid from sessions limit 1").fetchone()[0]
conn.close()


def stat(page):
    return page.evaluate(
        """() => {
          const bs = [...document.querySelectorAll('.bubble-callout')];
          const w = bs.map(b => Math.round(b.getBoundingClientRect().width));
          w.sort((a,b)=>a-b);
          return {
            style: window._bubbleStyle ? window._bubbleStyle() : null,
            count: bs.length,
            leaders: document.querySelectorAll('.bubble-leader-svg').length,
            median: w.length ? w[Math.floor(w.length/2)] : 0,
            min: w[0] || 0, max: w[w.length-1] || 0,
          };
        }"""
    )


with sync_playwright() as p:
    b = p.chromium.launch(channel="msedge", headless=True)
    page = b.new_context(viewport={"width": 1440, "height": 900}).new_page()
    page.goto(URL, wait_until="domcontentloaded")
    page.evaluate("(s) => localStorage.setItem('drawingBubbleSid', s)", SID)
    page.goto(URL, wait_until="networkidle")
    page.wait_for_timeout(2500)
    page.locator("#idle-history-button").click()
    page.wait_for_timeout(1500)
    page.locator("button:has-text('打开图纸')").nth(4).click()
    page.wait_for_timeout(6000)
    print("初始:", stat(page))

    btn = page.locator("#bubble-style-teardrop")
    print("teardrop 按钮可见:", btn.is_visible())
    btn.click(force=True)
    page.wait_for_timeout(3000)
    print("点水滴后:", stat(page))
    page.screenshot(path="craft_now_teardrop2.png")

    page.locator("#bubble-style-circle").click(force=True)
    page.wait_for_timeout(3000)
    print("点圆形后:", stat(page))
    b.close()
