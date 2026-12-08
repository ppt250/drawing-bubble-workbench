"""对比两边可操作控件，找出「一边有一边没有」的功能入口。"""
import json
import re

o = json.load(open("craft_origin_controls.json", encoding="utf-8"))
n = json.load(open("craft_now_controls.json", encoding="utf-8"))


def key(c):
    # 用 id 或 文案/标题 归并，忽略纯坐标
    ident = c["id"] or c["text"] or c["title"] or c["aria"]
    ident = re.sub(r"[\s\u00b7·]+", "", ident or "")
    return ident.lower()


ok = {}
for c in o:
    ok.setdefault(key(c), c)
nk = {}
for c in n:
    nk.setdefault(key(c), c)

only_o = [(k, v) for k, v in ok.items() if k not in nk]
only_n = [(k, v) for k, v in nk.items() if k not in ok]
both = [k for k in ok if k in nk]

print(f"原站控件 {len(o)}（去重 {len(ok)}）  现版 {len(n)}（去重 {len(nk)}）  共有 {len(both)}\n")

print("=== 只有原站有 ===")
for k, v in sorted(only_o):
    print(f"  - {v['tag']:<7} {v['text'] or v['title'] or v['aria'] or k!r:<26} id={v['id']}")

print("\n=== 只有现版有 ===")
for k, v in sorted(only_n):
    print(f"  + {v['tag']:<7} {v['text'] or v['title'] or v['aria'] or k!r:<26} id={v['id']}")
