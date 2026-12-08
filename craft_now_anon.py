"""采集现版「匿名」首页，与原站保持同一登录/数据状态，才能公平对比。"""
import sys

from playwright.sync_api import sync_playwright

CURRENT = "http://127.0.0.1:8908/app"
VP = {"width": 1440, "height": 900}


def main():
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)
        ctx = browser.new_context(viewport=VP, device_scale_factor=1)
        page = ctx.new_page()
        page.goto(CURRENT, wait_until="networkidle", timeout=90000)
        page.wait_for_timeout(3500)
        page.screenshot(path="craft_now_anon_view.png")
        print("url:", page.url)
        print("title:", page.title())
        print(
            "关键块:",
            page.evaluate(
                """() => {
                  const q = (s) => document.querySelector(s);
                  const vis = (el) => !!el && el.offsetParent !== null;
                  return {
                    sample: vis(q('#idle-sample-button')),
                    login: vis(q('#auth-login-btn')),
                    loginText: q('#auth-login-btn')?.innerText?.trim() || null,
                    history: q('#idle-history-count')?.innerText?.trim() || null,
                    bodyBg: getComputedStyle(document.body).backgroundColor,
                  };
                }"""
            ),
        )
        browser.close()


if __name__ == "__main__":
    sys.exit(main())
