"""深度复刻审计：采集原站与现版同尺寸截图，供逐项比对。

原站 https://bubble.biqs.cn/app
现版 http://127.0.0.1:8908/app（e2e-data 沙箱）
"""
import sqlite3
import sys

from playwright.sync_api import sync_playwright

ORIGIN = "https://bubble.biqs.cn/app"
CURRENT = "http://127.0.0.1:8908/app"
VP = {"width": 1440, "height": 900}


def sid():
    conn = sqlite3.connect(
        r"C:\Users\demo\WorkBuddy\2026-11-09-12-33-22\bubble-replica\e2e-data\app.db"
    )
    row = conn.execute("select sid from sessions limit 1").fetchone()
    conn.close()
    return row[0] if row else ""


def main():
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)

        # --- 原站 ---
        ctx = browser.new_context(viewport=VP, device_scale_factor=1)
        page = ctx.new_page()
        page.goto(ORIGIN, wait_until="networkidle", timeout=90000)
        page.wait_for_timeout(3500)
        page.screenshot(path="craft_origin_view.png")
        page.screenshot(path="craft_origin_full.png", full_page=True)
        print("origin size:", page.evaluate("[document.documentElement.scrollWidth, document.documentElement.scrollHeight]"))
        print("origin title:", page.title())
        ctx.close()

        # --- 现版 ---
        ctx = browser.new_context(viewport=VP, device_scale_factor=1)
        page = ctx.new_page()
        page.goto(CURRENT, wait_until="domcontentloaded", timeout=90000)
        page.evaluate("(s) => localStorage.setItem('drawingBubbleSid', s)", sid())
        page.goto(CURRENT, wait_until="networkidle", timeout=90000)
        page.wait_for_timeout(3500)
        page.screenshot(path="craft_now_view.png")
        page.screenshot(path="craft_now_full.png", full_page=True)
        print("now size:", page.evaluate("[document.documentElement.scrollWidth, document.documentElement.scrollHeight]"))
        print("now title:", page.title())
        ctx.close()

        browser.close()


if __name__ == "__main__":
    sys.exit(main())
