"""采集现版标注结果页（气泡视图），与原站示例结果页同尺寸对比。"""
import sqlite3
import sys

from playwright.sync_api import sync_playwright

PORT = 8909
URL = f"http://127.0.0.1:{PORT}/app"
DB = "fresh-data/app.db"
JOB = "ds-173141-805286"
VP = {"width": 1440, "height": 900}

conn = sqlite3.connect(DB)
SID = conn.execute("select sid from sessions limit 1").fetchone()[0]
conn.close()


def main():
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)
        page = browser.new_context(viewport=VP, device_scale_factor=1).new_page()
        page.goto(URL, wait_until="domcontentloaded", timeout=90000)
        page.evaluate("(s) => localStorage.setItem('drawingBubbleSid', s)", SID)
        page.goto(URL, wait_until="networkidle", timeout=90000)
        page.wait_for_timeout(2500)
        page.locator("#idle-history-button").click()
        page.wait_for_timeout(1500)
        # 直接点第一张历史卡片的「打开图纸」
        page.locator("button:has-text('打开图纸')").nth(4).click()  # 第 5 条 = ds-173141-805286（75 项真实识别）
        page.wait_for_timeout(6000)
        page.screenshot(path="craft_now_result.png")
        # 切回默认的水滴状气泡，与原站同款
        page.locator("#bubble-style-teardrop").click()
        page.wait_for_timeout(2500)
        page.screenshot(path="craft_now_result_teardrop.png")
        page.screenshot(path="craft_now_result_full.png", full_page=True)
        print(
            "状态:",
            page.evaluate(
                """() => ({
                  bubbles: document.querySelectorAll('.bubble-callout').length,
                  rows: document.querySelectorAll('#gdt-table-body tr').length,
                  zoom: document.querySelector('#zoom-label')?.textContent,
                  total: document.body.innerText.match(/总计[:：]\\s*(\\d+)/)?.[1] || null,
                })"""
            ),
        )
        browser.close()


if __name__ == "__main__":
    sys.exit(main())
