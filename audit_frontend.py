# -*- coding: utf-8 -*-
"""前端全方面体检：可访问性、控制台错误、主题切换、响应式、传输体积。

用 Python 3.12（装了 playwright）+ 系统 Edge 运行。
"""
import json
import sys

from playwright.sync_api import sync_playwright

SID = sys.argv[1] if len(sys.argv) > 1 else "3cf9f1eb79464086b9e4e20eec91ce349e353cb2"
URL = "http://127.0.0.1:8908/app"
OUT = {}

JS_A11Y = r"""
() => {
  const isVisible = el => {
    const r = el.getBoundingClientRect();
    const cs = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && cs.visibility !== "hidden" && cs.display !== "none";
  };
  const name = el => (el.getAttribute("aria-label") || el.getAttribute("title") ||
    (el.innerText || "").trim() || el.value || "").trim();
  const interactive = [...document.querySelectorAll("button,a[href],input,select,textarea,[role=button],[role=menuitem],[tabindex]")];
  const noName = [];
  const noLabelInputs = [];
  let positiveTabindex = 0;
  for (const el of interactive) {
    if (!isVisible(el)) continue;
    if (el.matches("button,[role=button],[role=menuitem],a[href]")) {
      if (!name(el) && !el.querySelector("img[alt]:not([alt=''])")) {
        noName.push((el.id || el.className || el.tagName).toString().slice(0, 60));
      }
    }
    if (el.matches("input,select,textarea")) {
      const t = (el.type || "").toLowerCase();
      if (["hidden", "file", "checkbox", "radio"].includes(t)) continue;
      const labelled = el.labels && el.labels.length > 0;
      const aria = el.getAttribute("aria-label") || el.getAttribute("aria-labelledby");
      if (!labelled && !aria && !(el.placeholder || "").trim()) {
        noLabelInputs.push((el.id || el.name || el.type || "?").toString().slice(0, 50));
      }
    }
    const ti = parseInt(el.getAttribute("tabindex") || "0", 10);
    if (ti > 0) positiveTabindex++;
  }
  return {
    buttons: interactive.length,
    noName: noName.slice(0, 12),
    noNameCount: noName.length,
    noLabelInputs: noLabelInputs.slice(0, 12),
    noLabelInputsCount: noLabelInputs.length,
    positiveTabindex,
    domNodes: document.getElementsByTagName("*").length,
    lang: document.documentElement.lang,
    title: document.title,
    imgNoAlt: [...document.images].filter(i => !i.hasAttribute("alt") && isVisible(i)).length,
    h1: document.querySelectorAll("h1").length,
    landmarks: {
      header: document.querySelectorAll("header").length,
      nav: document.querySelectorAll("nav").length,
      main: document.querySelectorAll("main").length,
      footer: document.querySelectorAll("footer").length,
    },
    liveRegions: document.querySelectorAll("[aria-live]").length,
  };
}
"""


def main():
    logs, errs = [], []
    with sync_playwright() as p:
        b = p.chromium.launch(channel="msedge", headless=True)
        ctx = b.new_context(viewport={"width": 1536, "height": 864})
        ctx.add_cookies([{"name": "db_sid", "value": SID, "domain": "127.0.0.1", "path": "/"}])
        pg = ctx.new_page()
        pg.on("console", lambda m: logs.append([m.type, m.text[:300]]))
        pg.on("pageerror", lambda e: errs.append(str(e)[:300]))
        pg.goto(URL, wait_until="load", timeout=60000)
        pg.wait_for_timeout(3500)

        OUT["a11y"] = pg.evaluate(JS_A11Y)
        OUT["console"] = {"total": len(logs), "error": [x for x in logs if x[0] == "error"][:10],
                          "warning": [x for x in logs if x[0] == "warning"][:10]}
        OUT["pageerrors"] = errs[:10]

        # 传输体积（首屏资源，含是否压缩）
        OUT["transfer"] = pg.evaluate(r"""
        () => {
          const rs = performance.getEntriesByType("resource")
            .filter(r => r.name.startsWith(location.origin))
            .map(r => ({n: r.name.split("/").pop().slice(0, 44),
                        dec: Math.round(r.decodedBodySize / 1024),
                        siz: Math.round(r.transferSize / 1024)}));
          const nav = performance.getEntriesByType("navigation")[0] || {};
          return {resources: rs.length,
                  decodedKB: rs.reduce((a, r) => a + r.dec, 0),
                  transferKB: rs.reduce((a, r) => a + r.siz, 0),
                  top: rs.sort((a, b) => b.dec - a.dec).slice(0, 8)};
        }
        """)

        # 主题切换是否真的换了皮
        before = pg.evaluate("getComputedStyle(document.body).backgroundColor")
        cls_before = pg.evaluate("document.body.className")
        try:
            pg.click("#theme-toggle", timeout=6000)
        except Exception:
            pg.click("#theme-toggle", force=True, timeout=6000)
        pg.wait_for_timeout(700)
        after = pg.evaluate("getComputedStyle(document.body).backgroundColor")
        cls_after = pg.evaluate("document.body.className")
        OUT["gate"] = pg.evaluate("!!document.getElementById('db-dingtalk-gate')")
        OUT["theme"] = {"bg_before": before, "bg_after": after,
                        "class_before": cls_before[:80], "class_after": cls_after[:80],
                        "changed": before != after}

        # 键盘焦点可见性
        focus = pg.evaluate(r"""
        () => {
          const el = document.querySelector("#theme-toggle") || document.querySelector("button");
          el.focus();
          const cs = getComputedStyle(el);
          return {outline: cs.outlineStyle + " " + cs.outlineWidth,
                  boxShadow: cs.boxShadow.slice(0, 60)};
        }
        """)
        OUT["focus"] = focus

        # 响应式：小屏横向溢出
        small = {}
        for w, h in ((854, 600), (1280, 720), (390, 844)):
            pg.set_viewport_size({"width": w, "height": h})
            pg.wait_for_timeout(600)
            small["%dx%d" % (w, h)] = pg.evaluate(
                "({sw: document.documentElement.scrollWidth, cw: document.documentElement.clientWidth})")
        OUT["responsive"] = small
        b.close()

    print(json.dumps(OUT, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
