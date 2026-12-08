"""在原站点击「使用示例图纸体验」，采集其标注结果页，用于比对气泡画法。"""
import sys

from playwright.sync_api import sync_playwright

ORIGIN = "https://bubble.biqs.cn/app"
VP = {"width": 1440, "height": 900}


def main():
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)
        page = browser.new_context(viewport=VP, device_scale_factor=1).new_page()
        page.goto(ORIGIN, wait_until="networkidle", timeout=90000)
        page.wait_for_timeout(3000)

        # 找到示例按钮
        btn = page.get_by_text("使用示例图纸体验", exact=False).first
        print("button count:", page.get_by_text("使用示例图纸体验", exact=False).count())
        btn.click()
        print("clicked, waiting for result ...")

        # 等「总计: N 项」里的 N > 0，说明识别与编号已完成
        import re
        done = False
        for i in range(72):
            page.wait_for_timeout(5000)
            txt = page.evaluate("document.body.innerText")
            m = re.search(r"总计[:：]\s*(\d+)\s*项", txt)
            n = int(m.group(1)) if m else 0
            prog = re.search(r"(\d+)%", txt)
            if i % 3 == 0:
                print(f"  {i*5:>3}s 标注={n} 进度={prog.group(1) if prog else '-'}%")
            if n > 0:
                print("  done, 标注数 =", n)
                done = True
                break
        if not done:
            print("  !! 超时，识别未完成")

        page.wait_for_timeout(4000)
        page.screenshot(path="craft_origin_result.png")
        page.screenshot(path="craft_origin_result_full.png", full_page=True)
        print("final url:", page.url)
        print("html head:", page.evaluate("document.body.innerText.slice(0,200).replace(/\\n/g,' | ')"))
        browser.close()


if __name__ == "__main__":
    sys.exit(main())
