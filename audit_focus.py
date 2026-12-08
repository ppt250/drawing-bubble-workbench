# -*- coding: utf-8 -*-
"""键盘焦点可见性 + 颜色对比度抽查。"""
import json

from playwright.sync_api import sync_playwright

SID = "b3f2ef296b8b43f691d8a868361dde0d323085c9"
URL = "http://127.0.0.1:8908/app"

JS = r"""
() => {
  const lum = c => {
    const [r, g, b] = c.map(v => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); });
    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
  };
  const parse = s => (s.match(/[\d.]+/g) || []).slice(0, 3).map(Number);
  const ratio = (fg, bg) => {
    const a = lum(parse(fg)), b = lum(parse(bg));
    return Math.round(((Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05)) * 100) / 100;
  };
  const bgOf = el => {
    let n = el;
    while (n && n !== document.documentElement) {
      const c = getComputedStyle(n).backgroundColor;
      if (c && !/rgba\(0, 0, 0, 0\)|transparent/.test(c)) return c;
      n = n.parentElement;
    }
    return getComputedStyle(document.body).backgroundColor;
  };
  const samples = [];
  const pick = [...document.querySelectorAll("#status, .status, .brand-copy p, .utility-toggle, #auth-login-btn, aside *, .side-panel *")]
    .filter(el => el.children.length === 0 && (el.textContent || "").trim().length > 1);
  for (const el of pick.slice(0, 14)) {
    const cs = getComputedStyle(el);
    const bg = bgOf(el);
    samples.push({t: el.textContent.trim().slice(0, 14), size: cs.fontSize,
                  fg: cs.color, bg: bg, ratio: ratio(cs.color, bg)});
  }
  return samples;
}
"""


def main():
    out = {"focus": [], "contrast": []}
    with sync_playwright() as p:
        b = p.chromium.launch(channel="msedge", headless=True)
        ctx = b.new_context(viewport={"width": 1440, "height": 900})
        ctx.add_cookies([{"name": "db_sid", "value": SID, "domain": "127.0.0.1", "path": "/"}])
        pg = ctx.new_page()
        pg.goto(URL, wait_until="load", timeout=60000)
        pg.wait_for_timeout(3000)

        out["contrast"] = pg.evaluate(JS)

        # Tab 遍历前 18 个可聚焦元素，记录是否有可见焦点环
        pg.evaluate("document.body.focus(); document.activeElement && document.activeElement.blur()")
        for i in range(18):
            pg.keyboard.press("Tab")
            out["focus"].append(pg.evaluate(r"""
            () => {
              const el = document.activeElement;
              if (!el) return null;
              const cs = getComputedStyle(el);
              const ring = cs.outlineStyle !== "none" && parseFloat(cs.outlineWidth) > 0;
              const shadow = cs.boxShadow && cs.boxShadow !== "none";
              return {tag: el.tagName.toLowerCase(), id: (el.id || "").slice(0, 28),
                      text: (el.innerText || el.getAttribute("aria-label") || "").trim().slice(0, 16),
                      outline: cs.outlineStyle + " " + cs.outlineWidth,
                      visible: !!(ring || shadow)};
            }
            """))
        b.close()
    print(json.dumps(out, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
