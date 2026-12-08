"""下载原站与现版的导出 Excel，用于结构对比。

用法: python craft_export_cmp.py origin|now
"""
import json
import re
import sqlite3
import sys

from playwright.sync_api import sync_playwright

ORIGIN = "https://bubble.biqs.cn/app"
NOW = "http://127.0.0.1:8909/app"
VP = {"width": 1440, "height": 900}


def capture_origin(page):
    page.goto(ORIGIN, wait_until="networkidle", timeout=90000)
    page.wait_for_timeout(3000)
    page.get_by_text("使用示例图纸体验", exact=False).first.click()
    for i in range(72):
        page.wait_for_timeout(5000)
        txt = page.evaluate("document.body.innerText")
        m = re.search(r"总计[:：]\s*(\d+)\s*项", txt)
        if m and int(m.group(1)) > 0:
            print("识别完成:", m.group(1), flush=True)
            break
        if i % 4 == 0:
            print(f"  {i*5}s 等待中", flush=True)
    page.wait_for_timeout(3000)


def capture_now(page):
    conn = sqlite3.connect("fresh-data/app.db")
    sid = conn.execute("select sid from sessions limit 1").fetchone()[0]
    conn.close()
    page.goto(NOW, wait_until="domcontentloaded")
    page.evaluate("(s) => localStorage.setItem('drawingBubbleSid', s)", sid)
    page.goto(NOW, wait_until="networkidle")
    page.wait_for_timeout(2500)
    page.locator("#idle-history-button").click()
    page.wait_for_timeout(1500)
    page.locator("button:has-text('打开图纸')").nth(4).click()
    page.wait_for_timeout(6000)


def main(mode):
    out = f"export_{mode}.xlsx"
    got = {}

    with sync_playwright() as p:
        b = p.chromium.launch(channel="msedge", headless=True)
        ctx = b.new_context(viewport=VP, accept_downloads=True)
        page = ctx.new_page()

        def on_download(d):
            print("捕获下载:", d.suggested_filename, flush=True)
            d.save_as(out)
            got["file"] = out

        page.on("download", on_download)
        (capture_origin if mode == "origin" else capture_now)(page)

        btn = page.locator("#annotation-export-excel")
        print("导出按钮可见:", btn.is_visible(), flush=True)
        btn.click()
        page.wait_for_timeout(1500)

        modal = page.locator("#export-template-modal")
        if modal.count() and modal.is_visible():
            page.screenshot(path=f"export_modal_{mode}.png")
            opts = page.evaluate(
                """() => [...document.querySelectorAll('#export-template-form label')]
                     .map(l => (l.innerText || '').replace(/\\s+/g, ' ').trim())"""
            )
            print("可选模板:", opts, flush=True)
            page.locator("#export-template-confirm").click()

        for _ in range(60):
            if got.get("file"):
                break
            page.wait_for_timeout(1000)
        print("结果:", got.get("file", "未捕获到下载"), flush=True)
        b.close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "now"))
