#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
审计工作流引擎 —— 把确定性工具的输出变成「项目内的报告 + 可跟踪的工单」

设计原则：
1. 工具只负责"发现"，不负责"定级"。机器发现一律标记为「待验证」，
   必须由人/agent 确认后才可升级为「已确认」。
2. 发现必须落地成项目内文件，否则下次没人记得。
3. 用稳定指纹去重：同一问题跨行漂移不重复报，修掉后能被识别为"已消失"。
4. 任一环节失败必须显式记录，不允许静默跳过（本项目群最大的历史问题就是空 catch）。

用法：
    python audit.py --project <项目路径> [--name 项目名] [--no-tickets]
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import date, datetime, timezone

TOOLCHAIN = os.path.expanduser(r"~\.audit-toolchain")
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))


def _resolve(env_key, *cands):
    """定位可执行文件：环境变量 → 候选（绝对路径或 PATH 中查找）→ None。

    本机走 ~/.audit-toolchain/venv，CI runner 走 pip 装进 PATH 的同名命令。
    两条路共用一套代码，否则 CI 里得维护一份分叉的脚本。
    """
    v = os.environ.get(env_key)
    if v and os.path.isfile(v):
        return v
    for c in cands:
        if not c:
            continue
        if os.path.isabs(c):
            if os.path.isfile(c):
                return c
        else:
            w = shutil.which(c)
            if w:
                return w
    return None


SEMGREP = _resolve("SEMGREP_BIN",
                   os.path.join(TOOLCHAIN, "venv", "Scripts", "semgrep.exe"), "semgrep")
PIP_AUDIT = _resolve("PIP_AUDIT_BIN",
                     os.path.join(TOOLCHAIN, "venv", "Scripts", "pip-audit.exe"), "pip-audit")
# 规则集随脚本走：CI 里 audit.py 和 rules/ 一起被提交进仓库，谁也不用找谁
_here_rules = os.path.join(SCRIPT_DIR, "rules")
RULES = os.environ.get("AUDIT_RULES") or (
    _here_rules if os.path.isdir(_here_rules) else os.path.join(TOOLCHAIN, "rules"))
SCANS = os.environ.get("AUDIT_SCANS") or os.path.join(TOOLCHAIN, "scans")
DEPS = os.path.join(TOOLCHAIN, "bin", "depscan")

# dep-scan（OWASP）与其离线漏洞库。库在 D 盘，见 README「VDB 镜像下载」。
DEPSCAN = _resolve("DEPSCAN_BIN",
                   os.path.join(TOOLCHAIN, "venv-depscan", "Scripts", "depscan.exe"), "depscan")
# 离线库只在装了它的机器上有。CI 里没有，也不能默认指 D 盘（Linux runner 上没这个盘）。
VDB_HOME = os.environ.get("VDB_HOME") or (r"D:\audit-vdb" if os.name == "nt" else "")

SEV_TO_PRI = {"ERROR": "P1", "WARNING": "P2", "INFO": "P3"}
PRI_ORDER = {"P1": 0, "P2": 1, "P3": 2}

# CVSS 严重度 → 引擎三档。unknown 归 WARNING 而不是 P3：
# 宁可多一张待验证工单，也不能把没分数的条目静默降级成提示。
CVSS_TO_SEV = {"critical": "ERROR", "high": "ERROR", "medium": "WARNING",
               "low": "INFO", "none": "INFO"}


def log(msg):
    print(msg, flush=True)


def run(cmd, cwd, timeout, label, env=None, ok_codes=None):
    """执行外部命令，失败不抛异常，返回 (ok, stdout, stderr)。

    ok_codes：把某些非 0 退出码也当作正常。pip-audit / npm audit 发现漏洞时
    返回 1，那是「有发现」不是「执行失败」，不能记成异常。
    """
    try:
        p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True,
                           timeout=timeout, encoding="utf-8", errors="replace",
                           env=env)
        ok = p.returncode == 0 or (ok_codes is not None and p.returncode in ok_codes)
        if not ok:
            log(f"  ! {label} 退出码 {p.returncode}")
        return ok, p.stdout, p.stderr
    except subprocess.TimeoutExpired:
        log(f"  ! {label} 超时({timeout}s)，结果不完整")
        return False, "", "timeout"
    except FileNotFoundError:
        log(f"  ! {label} 未找到可执行文件")
        return False, "", "not found"


def fingerprint(rule_id, path, snippet):
    """稳定指纹：规则 + 文件 + 归一化代码内容。行号变动不影响身份。"""
    norm = re.sub(r"\s+", " ", (snippet or "")).strip()
    raw = f"{rule_id}|{path}|{norm}".encode("utf-8")
    return hashlib.sha1(raw).hexdigest()[:12]


_SNIP_CACHE = {}


def norm_path(p):
    """把路径统一成 / 分隔的相对形式。

    指纹里含路径，而 Windows 产出 `web\\js\\page.js`、Linux 产出 `web/js/page.js`。
    不归一的话，本机建的基线推到 CI 上一次都匹配不上，两百多条存量全被判成「新增」，
    门禁第一次跑就红——这会直接导致门禁被关掉，比没有门禁更糟。
    """
    if not p:
        return p
    p = p.replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    return p


def file_snippet(project, relpath, start, end=None, max_lines=6):
    """从源文件读取命中处的代码（Semgrep CE 不再返回 extra.lines）。"""
    key = os.path.join(project, relpath)
    lines = _SNIP_CACHE.get(key)
    if lines is None:
        try:
            with open(key, encoding="utf-8", errors="replace") as fh:
                lines = fh.readlines()
        except OSError:
            lines = []
        _SNIP_CACHE[key] = lines
    if not lines:
        return ""
    lo = max(1, start) - 1
    hi = min(len(lines), (end or start) )
    if hi - lo > max_lines:
        hi = lo + max_lines
    return "".join(lines[lo:hi]).rstrip()


_SECRET_RULES = re.compile(r"secret|token|password|passwd|apikey|api-key|credential|bearer|private", re.I)
_SECRET_LIKE = re.compile(r"[A-Za-z0-9_\-]{16,}")


def mask_secret(snippet, rule):
    """把凭据类命中里的长串打码后再落盘。

    为什么必须做：工单和 baseline 是要进 git 的。不脱敏等于把凭据抄进仓库，
    而且这些文件会被下一轮扫描再扫到，形成「自己喂自己」的污染。
    """
    if not _SECRET_RULES.search(rule or "") or not snippet:
        return snippet
    return _SECRET_LIKE.sub(lambda m: m.group(0)[:4] + "…<已脱敏>", snippet)


def semgrep_scan(project, name):
    """跑自定义规则集 + 项目专属规则。返回 findings 列表。"""
    if not SEMGREP:
        # 不能静默返回空：空结果会被当成「没问题」，这是审计里最危险的假通过
        return [], ["semgrep 未找到（本机 venv 缺失且 PATH 无 semgrep），代码层未检查"]
    configs = []
    for base in ("_base-js.yml", "_base-py.yml"):
        p = os.path.join(RULES, base)
        if os.path.isfile(p):
            configs.append(p)
    if not configs:
        return [], ["规则集缺失：rules/ 下没有 _base-js.yml 或 _base-py.yml"]
    proj_rule = os.path.join(RULES, f"{name}.yml")
    if os.path.isfile(proj_rule):
        configs.append(proj_rule)
        log(f"  使用项目专属规则: {os.path.basename(proj_rule)}")

    out = os.path.join(SCANS, f"{name}-semgrep.json")
    os.makedirs(SCANS, exist_ok=True)
    cmd = [SEMGREP, "scan", "--metrics=off", "--no-git-ignore", "--json",
           "--output", out, "--quiet",
           # 排除引擎自己的产物：工单里带代码片段，被下一轮扫到会变成「自己喂自己」的
           # 假新增（实测 sample-repo 203→207 全是 .scratch/security/*.md 里的片段）。
           "--exclude", ".scratch", "--exclude", "docs/security",
           "--exclude", "*.md",
           # 编辑器/工具的自动备份目录：内容是已扫描文件的副本，全量重复计数
           "--exclude", ".aps-backup",
           # 审计工具自身的副本。它进仓库是为了 CI 能跑，不是项目代码；
           # 不排除的话每个仓库都会凭空多 5 条同样的发现（实测 216→221）。
           "--exclude", "tools/security-audit",
           # CI 产物目录
           "--exclude", "security-report"]
    for c in configs:
        cmd += ["--config", c]
    cmd.append(".")

    log(f"[1/3] Semgrep 扫描 {len(configs)} 个规则集…")
    ok, so, se = run(cmd, project, 600, "semgrep")
    if not os.path.isfile(out):
        return [], [f"semgrep 未产出 JSON: {se[-300:]}"]
    try:
        d = json.load(open(out, encoding="utf-8"))
    except Exception as e:
        return [], [f"semgrep JSON 解析失败: {e}"]

    findings, errs = [], [f"{x.get('type','?')}: {x.get('message','')[:120]}"
                          for x in d.get("errors", [])]
    for r in d.get("results", []):
        f = {
            "rule": r["check_id"].split(".")[-1],
            "rule_full": r["check_id"],
            "path": norm_path(r["path"]),
            "line": r["start"]["line"],
            "end_line": r["end"]["line"],
            "severity": r["extra"]["severity"],
            "message": r["extra"]["message"],
            # Semgrep CE 当前版本不返回代码内容（extra.lines 恒为 "requires login"），
            # 因此一律从源文件自取，否则工单里没有片段、指纹也会撞。
            "snippet": mask_secret(
                file_snippet(project, r["path"], r["start"]["line"], r["end"]["line"]),
                r["check_id"]),
            "source": "semgrep",
        }
        f["fingerprint"] = fingerprint(f["rule"], f["path"], f["snippet"])
        findings.append(f)
    log(f"  → {len(findings)} 处命中，{len(errs)} 个扫描错误")
    return findings, errs


def find_manifests(project):
    pats = ("requirements.txt", "requirements-*.txt", "pyproject.toml",
            "package-lock.json", "package.json", "poetry.lock", "Pipfile.lock")
    hits = []
    for root, dirs, files in os.walk(project):
        dirs[:] = [d for d in dirs if d not in ("node_modules", ".git", "venv", ".venv", "dist", "build")]
        depth = root[len(project):].count(os.sep)
        if depth > 3:
            continue
        for fn in files:
            if any(re.fullmatch(p.replace("*", ".*"), fn) for p in pats):
                hits.append(os.path.join(root, fn))
    return hits


# ---------------------------------------------------------------- 依赖清单解析
# 目标：把各种清单统一成 purl 列表，交给 dep-scan 查。
# 铁律：只有能确定到「具体版本」的包才进 purl。>= 之类的宽松约束无法在不安装
# 依赖的前提下解析出真实版本，必须显式记为「未解析」，绝不能猜一个版本去查——
# 猜一个版本查出来的漏洞是假的，比不查更糟。

_REQ_PIN = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._\-]*)\s*(?:\[[^\]]*\])?\s*===?\s*([0-9][^\s;#]*)")
_REQ_BOUND = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._\-]*)\s*(?:\[[^\]]*\])?\s*(?:>=|<=|~=|>|<|!=)")


def _norm_name(n):
    """PEP 503 归一化：Requests / requests / RE_quests 视为同一个包。"""
    return re.sub(r"[-_.]+", "-", n).lower()


def _add_comp(comps, eco, name, version, rel):
    if not name or not version:
        return
    version = version.strip().lstrip("=").strip()
    if not re.match(r"^\d", version):
        return
    # purl 规范要求 scoped npm 包把 @ 编码成 %40
    nm = ("%40" + name[1:]) if eco == "npm" and name.startswith("@") else name
    purl = f"pkg:{eco}/{nm}@{version}"
    if purl not in comps:
        comps[purl] = {"purl": purl, "eco": eco, "name": name,
                       "version": version, "manifest": rel}


def _parse_requirements(path):
    pins, loose = [], []
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            s = line.split(" #")[0].split("\t")[0].strip()
            if not s or s.startswith("#") or s.startswith("-"):
                continue
            m = _REQ_PIN.match(s)
            if m:
                pins.append((m.group(1), m.group(2)))
                continue
            m = _REQ_BOUND.match(s)
            if m:
                loose.append(m.group(1))
    return pins, loose


def _parse_package_lock(path):
    out = []
    d = json.load(open(path, encoding="utf-8"))
    if d.get("packages"):          # lockfileVersion 2 / 3
        for k, v in d["packages"].items():
            if not k:
                continue
            name = v.get("name") or k.split("node_modules/")[-1]
            if v.get("version"):
                out.append((name, v["version"]))
    elif d.get("dependencies"):    # lockfileVersion 1
        def walk(deps):
            for n, v in deps.items():
                if v.get("version"):
                    out.append((n, v["version"]))
                if v.get("dependencies"):
                    walk(v["dependencies"])
        walk(d["dependencies"])
    return out


def _parse_toml(path):
    try:
        import tomllib
    except ImportError:
        return [], ["当前 Python 无 tomllib，pyproject/poetry.lock 未解析"]
    try:
        with open(path, "rb") as fh:
            return tomllib.load(fh), []
    except Exception as e:
        return {}, [f"{os.path.basename(path)} 解析失败: {e}"]


def _parse_pyproject(path):
    d, errs = _parse_toml(path)
    if not isinstance(d, dict):
        return [], [], errs
    pins, loose = [], []
    for spec in d.get("project", {}).get("dependencies", []) or []:
        m = _REQ_PIN.match(spec)
        if m:
            pins.append((m.group(1), m.group(2)))
        elif (m := _REQ_BOUND.match(spec)):
            loose.append(m.group(1))
    for name, val in (d.get("tool", {}).get("poetry", {}).get("dependencies", {}) or {}).items():
        if name.lower() == "python":
            continue
        ver = val if isinstance(val, str) else (val or {}).get("version", "")
        ver = str(ver).strip()
        if ver.startswith("=="):
            pins.append((name, ver[2:]))
        elif re.match(r"^\d[\w.\-]*$", ver):
            pins.append((name, ver))
        else:
            loose.append(name)
    return pins, loose, errs


def _parse_poetry_lock(path):
    d, errs = _parse_toml(path)
    if not isinstance(d, dict):
        return [], errs
    return [(p.get("name"), p.get("version")) for p in d.get("package", []) or []], errs


def _parse_pipfile_lock(path):
    d = json.load(open(path, encoding="utf-8"))
    out = []
    for sec in ("default", "develop"):
        for name, v in (d.get(sec) or {}).items():
            ver = str(v.get("version", "")).lstrip("=").strip()
            if re.match(r"^\d", ver):
                out.append((name, ver))
    return out


def _parse_package_json(path):
    """只有 package.json 没有 lock 文件时，版本无法确定，只能记成宽松约束。"""
    d = json.load(open(path, encoding="utf-8"))
    names = list((d.get("dependencies") or {}).keys())
    names += list((d.get("devDependencies") or {}).keys())
    return names


def parse_components(project, manifests):
    """清单 → purl 组件表。返回 (components, loose, errs)。"""
    comps, loose, errs = {}, [], []
    locked_dirs = {os.path.dirname(m) for m in manifests
                   if os.path.basename(m) == "package-lock.json"}
    for m in manifests:
        rel = os.path.relpath(m, project)
        base = os.path.basename(m)
        try:
            if re.fullmatch(r"requirements.*\.txt", base):
                pins, ls = _parse_requirements(m)
                for n, v in pins:
                    _add_comp(comps, "pypi", n, v, rel)
                loose += [(rel, n) for n in ls]
            elif base == "package-lock.json":
                for n, v in _parse_package_lock(m):
                    _add_comp(comps, "npm", n, v, rel)
            elif base == "pyproject.toml":
                pins, ls, e = _parse_pyproject(m)
                errs += e
                for n, v in pins:
                    _add_comp(comps, "pypi", n, v, rel)
                loose += [(rel, n) for n in ls]
            elif base == "poetry.lock":
                for n, v in _parse_poetry_lock(m)[0]:
                    _add_comp(comps, "pypi", n, v, rel)
            elif base == "Pipfile.lock":
                for n, v in _parse_pipfile_lock(m):
                    _add_comp(comps, "pypi", n, v, rel)
            elif base == "package.json":
                # 同目录有 lock 文件时，package.json 里的 ^ ~ 范围已经被锁文件解析过，
                # 再记一遍就成了虚报的「未解析」。
                if os.path.dirname(m) not in locked_dirs:
                    loose += [(rel, n) for n in _parse_package_json(m)]
        except Exception as e:
            errs.append(f"{rel} 解析失败: {e}")
    return list(comps.values()), loose, errs


# ---------------------------------------------------------------- dep-scan 通道

def vdb_status():
    """读 vdb.meta，判断库是否在位、多少天前构建。缺库时返回 (None, None)。"""
    meta = os.path.join(VDB_HOME, "vdb.meta")
    if not (os.path.isfile(meta) and os.path.isfile(os.path.join(VDB_HOME, "data.vdb6"))):
        return None, None
    try:
        d = json.load(open(meta, encoding="utf-8"))
        created = datetime.fromisoformat(d["created_utc"].replace("Z", "+00:00"))
        age = (datetime.now(created.tzinfo) - created).days
        return age, d
    except Exception:
        return None, None


def depscan_check(project, name, components):
    """把组件表交给 dep-scan，返回 (findings, errs)。

    为什么走 --bom 而不是让 dep-scan 自己扫源码：自动生成 SBOM 依赖 cdxgen(Node)，
    本机没有；我们自己的清单解析器已经给出了 purl，直接喂 BOM 更可控、更快（约 2 秒）。
    """
    if not components:
        return [], []
    if not DEPSCAN:
        return [], ["dep-scan 未启用（本机未装；CI 不装 4.9 GB 离线库），"
                    "依赖层仅用 pip-audit / npm audit"]
    age, _ = vdb_status()
    if age is None:
        where = f"（{VDB_HOME}）" if VDB_HOME else "（未设置 VDB_HOME）"
        return [], [f"dep-scan 离线漏洞库缺失{where}，依赖层仅用 pip-audit / npm audit"]

    os.makedirs(SCANS, exist_ok=True)
    bom_path = os.path.join(SCANS, f"{name}-bom.json")
    outdir = os.path.join(SCANS, f"{name}-depscan")
    os.makedirs(outdir, exist_ok=True)
    # 清掉上一轮的产物：dep-scan 会把结果写成「输入 BOM 的文件名」，
    # 如果上一轮的 json 还在，失败时会被误当成这一次的结果读进来。
    for old in os.listdir(outdir):
        if old.endswith(".json"):
            try:
                os.remove(os.path.join(outdir, old))
            except OSError:
                pass
    bom = {
        "bomFormat": "CycloneDX", "specVersion": "1.5", "version": 1,
        "metadata": {
            "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "tools": {"components": []},
            "component": {"type": "application", "bom-ref": "root",
                          "name": name, "version": "0.0.0"},
        },
        "components": [{"type": "library", "name": c["name"],
                        "version": c["version"], "purl": c["purl"]}
                       for c in components],
    }
    json.dump(bom, open(bom_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)

    env = os.environ.copy()
    env["VDB_HOME"] = VDB_HOME
    # 把过期阈值抬到极高：dep-scan 默认库超 48 小时就自动重下（几小时且无进度承诺），
    # 在自动化流程里这是致命的挂起风险。库新鲜度改由本引擎自己检查并写进报告。
    env["VDB_AGE_HOURS"] = "1000000"

    log(f"  dep-scan: {len(components)} 个组件（库构建于 {age} 天前）")
    cmd = [DEPSCAN, "--no-banner", "--no-suggest", "--vdb-scope", "app",
           "--vdb-time", "10y", "-i", project, "--bom", bom_path, "-o", outdir]
    ok, so, se = run(cmd, project, 600, "dep-scan", env=env)

    res = os.path.join(outdir, os.path.basename(bom_path))
    if not os.path.isfile(res):
        cands = [os.path.join(outdir, f) for f in os.listdir(outdir) if f.endswith(".json")]
        if cands:
            res = max(cands, key=os.path.getmtime)
        else:
            # 零命中时 dep-scan 只写 depscan.txt，不写 JSON。这是正常结果，不是失败。
            noise = ""
            txt = os.path.join(outdir, "depscan.txt")
            if os.path.isfile(txt):
                noise = open(txt, encoding="utf-8", errors="replace").read()
            if "No vulnerabilities found" in (noise + (so or "")):
                log(f"    → {len(components)} 个组件已查，0 条命中")
                return [], []
            return [], [f"dep-scan 未产出结果: {(se or so)[-200:]}"]
    try:
        d = json.load(open(res, encoding="utf-8"))
    except Exception as e:
        return [], [f"dep-scan 结果解析失败: {e}"]

    by_purl = {c["purl"]: c for c in components}
    findings = []
    for v in d.get("vulnerabilities", []) or []:
        cve = v.get("id")
        ratings = v.get("ratings") or [{}]
        rating = max(ratings, key=lambda r: r.get("score") or 0)
        sev_word = str(rating.get("severity") or "unknown").lower()
        score = rating.get("score")
        rec = v.get("recommendation") or ""
        m = re.search(r"version\s+([0-9][\w.\-+]*)", rec)
        fix = m.group(1).rstrip(".") if m else ""
        desc = (v.get("description") or "").split("\n")[0][:160]
        for aff in v.get("affects", []) or []:
            ref = aff.get("ref") or ""
            c = by_purl.get(ref)
            if not c:
                continue
            f = {
                # 一个包一张工单：升级一次就能解决该包的全部 CVE，
                # 按 CVE 建单会导致「升一个包关 4 张单」的重复劳动。
                "rule": f"dep.{c['eco']}.{c['name']}",
                "rule_full": f"dep.{c['eco']}.{c['name']}.{cve}",
                "cve": cve,
                "path": norm_path(c["manifest"]),
                "line": 0, "end_line": 0,
                "severity": CVSS_TO_SEV.get(sev_word, "WARNING"),
                "message": (f"{c['name']}=={c['version']} 存在 {cve}"
                            f"（CVSS {score if score is not None else '?'} {sev_word}）"
                            + (f"，修复版本 {fix}" if fix else "，无官方修复建议")
                            + f"。{desc}"),
                "snippet": f"{c['name']}=={c['version']}",
                "source": "dep-scan",
                "cvss": score, "cvss_sev": sev_word, "fix": fix,
                "pkg": c["name"], "ver": c["version"],
            }
            # 指纹必须带 CVE：否则同一包的多条 CVE 会撞成一条，基线去重就废了
            f["fingerprint"] = fingerprint(f"{f['rule']}.{cve}", f["path"], f["snippet"])
            findings.append(f)
    log(f"    → {len(components)} 个组件已查，{len(findings)} 条命中")
    return findings, []


# ---------------------------------------------------------------- 交叉校验

def _canon(vid, aliases):
    """把 GHSA/PYSEC/CVE 归一成 CVE 作为身份，否则两边的同一漏洞会被记两次。"""
    for i in [vid] + list(aliases or []):
        if isinstance(i, str) and re.match(r"^CVE-\d{4}-\d+$", i):
            return i
    return vid


def merge_dep_findings(findings):
    """同一 (CVE, 包, 版本) 只留一条，并记录它被哪些工具发现。

    「只被一方发现」是最有价值的信息：两个库的数据源不同，分歧处往往是真的
    漏报或误报，必须单独列出来让人看，而不是静默合并成一条。
    """
    merged, order = {}, []
    for f in findings:
        key = (f.get("cve") or f["rule"], _norm_name(f.get("pkg") or ""), f.get("ver") or "")
        if key not in merged:
            f["found_by"] = [f["source"]]
            merged[key] = f
            order.append(key)
            continue
        cur = merged[key]
        if f["source"] not in cur["found_by"]:
            cur["found_by"].append(f["source"])
        # dep-scan 带 CVSS 与修复版本，信息量更大，冲突时以它为准
        if f["source"] == "dep-scan" and cur["source"] != "dep-scan":
            f["found_by"] = cur["found_by"]
            merged[key] = f
    return [merged[k] for k in order]


def dependency_scan(project, name):
    """依赖漏洞扫描：清单 → purl → pip-audit / npm audit / dep-scan 三路交叉。

    没有依赖清单时明确记为「未检查」—— 这不等于「通过」。
    """
    manifests = find_manifests(project)
    if not manifests:
        note = os.path.join(project, "docs", "security", "dependencies.md")
        if os.path.isfile(note):
            log("[2/3] 依赖扫描跳过：无包管理器清单，依赖面为手工登记 → 未经工具核查")
            return [], ["无包管理器清单，依赖面为手工登记（docs/security/dependencies.md），"
                        "未经工具核查"], {"manual": "docs/security/dependencies.md"}
        log("[2/3] 依赖扫描跳过：项目内无依赖清单 → 记为「未检查」，不记为通过")
        return [], ["无依赖清单，依赖层未检查（不等于无漏洞）"], {}

    rel = [os.path.relpath(m, project) for m in manifests]
    log(f"[2/3] 发现依赖清单：{', '.join(rel)}")

    components, loose, errs = parse_components(project, manifests)
    stats = {"manifests": rel, "components": len(components),
             "loose": len(loose), "loose_names": sorted({n for _, n in loose})[:12]}
    log(f"  解析出 {len(components)} 个确定版本组件"
        + (f"，{len(loose)} 条宽松约束未解析" if loose else ""))

    pyaudit = PIP_AUDIT
    py_files = [m for m in manifests
                if re.search(r"requirements.*\.txt$|pyproject\.toml$", os.path.basename(m))]
    if py_files and not pyaudit:
        errs.append("pip-audit 未安装，Python 依赖未检查（不等于无漏洞）")
        log("  ! pip-audit 未找到，Python 依赖未检查")
    findings = []
    resolved = {}   # pip-audit 解析出的全部依赖（含传递依赖）→ 供给 dep-scan 补 CVSS

    if py_files and pyaudit:
        for m in py_files:
            log(f"  pip-audit: {os.path.relpath(m, project)}")
            out = os.path.join(SCANS, f"{name}-pipaudit-{os.path.basename(m)}.json")
            ok, so, se = run([pyaudit, "-r", os.path.basename(m), "--format", "json",
                              "--progress-spinner", "off"],
                             os.path.dirname(m), 300, "pip-audit", ok_codes=(1,))
            try:
                data = json.loads(so) if so.strip().startswith("{") else json.load(open(out, encoding="utf-8"))
            except Exception:
                if os.path.isfile(out):
                    try:
                        data = json.load(open(out, encoding="utf-8"))
                    except Exception as e:
                        errs.append(f"pip-audit 结果无法解析({os.path.basename(m)}): {e}")
                        continue
                else:
                    errs.append(f"pip-audit 无输出({os.path.basename(m)}): {se[-150:]}")
                    continue
            for dep in data.get("dependencies", []):
                if dep.get("name") and dep.get("version"):
                    resolved[_norm_name(dep["name"])] = dep["version"]
                for v in dep.get("vulns", []):
                    fixed = v.get("fix_versions") or []
                    canon = _canon(v.get("id", "?"), v.get("aliases"))
                    f = {
                        "rule": f"dep.pypi.{dep.get('name')}",
                        "rule_full": f"dep.pypi.{dep.get('name')}.{canon}",
                        "cve": canon,
                        "path": norm_path(os.path.relpath(m, project)),
                        "line": 0, "end_line": 0,
                        # 有官方修复版本 = 可直接升级解决；无修复版本 = 只能缓解
                        "severity": "WARNING" if fixed else "ERROR",
                        "message": f"{dep.get('name')}=={dep.get('version')} 存在 {canon}"
                                   + (f"，修复版本 {','.join(fixed[:3])}" if fixed else "，暂无官方修复版本")
                                   + f"。{(v.get('description') or '')[:120]}",
                        "snippet": f"{dep.get('name')}=={dep.get('version')}",
                        "source": "pip-audit",
                        "fix": fixed[0] if fixed else "",
                        "pkg": dep.get("name"), "ver": dep.get("version"),
                    }
                    f["fingerprint"] = fingerprint(f"{f['rule']}.{canon}", f["path"], f["snippet"])
                    findings.append(f)
            log(f"    → {len(data.get('dependencies',[]))} 个依赖已核")

    node_files = [m for m in manifests if os.path.basename(m) == "package-lock.json"]
    if node_files and shutil.which("npm"):
        for m in node_files:
            log(f"  npm audit: {os.path.relpath(m, project)}")
            ok, so, se = run(["npm", "audit", "--json", "--omit=dev"],
                             os.path.dirname(m), 300, "npm audit", ok_codes=(1,))
            try:
                data = json.loads(so)
            except Exception:
                errs.append(f"npm audit 结果无法解析({os.path.basename(m)})")
                continue
            for pkg, v in (data.get("vulnerabilities") or {}).items():
                if v.get("severity") in ("critical", "high", "moderate"):
                    f = {
                        "rule": f"dep.npm.{pkg}",
                        "rule_full": f"dep.npm.{pkg}",
                        "cve": pkg,
                        "path": norm_path(os.path.relpath(m, project)),
                        "line": 0, "end_line": 0,
                        "severity": "ERROR" if v["severity"] in ("critical", "high") else "WARNING",
                        "message": f"{pkg} {v.get('range')} 存在 {v['severity']} 级漏洞（{v.get('via')}）",
                        "snippet": f"{pkg}@{v.get('range')}",
                        "source": "npm audit",
                        "pkg": pkg, "ver": str(v.get("range") or ""),
                    }
                    f["fingerprint"] = fingerprint(f"{f['rule']}.{pkg}", f["path"], f["snippet"])
                    findings.append(f)

    # 把 pip-audit 解析出的传递依赖也交给 dep-scan：清单里只写了 requests，
    # 但真正跑起来还有 urllib3/idna/certifi。不补这一层，dep-scan 就只看得到
    # 直接依赖，两侧覆盖面对不齐，交叉校验也就没有意义。
    if resolved:
        have = {_norm_name(c["name"]) for c in components}
        added = 0
        for nm, ver in resolved.items():
            if nm in have:
                continue
            components.append({"purl": f"pkg:pypi/{nm}@{ver}", "eco": "pypi",
                               "name": nm, "version": ver, "manifest": rel[0]})
            have.add(nm)
            added += 1
        if added:
            log(f"  补入 pip-audit 解析出的传递依赖 {added} 个")

    # pip-audit 会把 `>=` 这种宽松约束解析成具体版本，所以「未解析」的数量要扣掉它解析出来的。
    still = sorted({n for _, n in loose if _norm_name(n) not in resolved})
    stats["loose"] = len(still)
    stats["loose_names"] = still[:12]
    if loose:
        log(f"  宽松约束 {len(loose)} 条，其中 {len(loose)-len(still)} 条已由 pip-audit 解析覆盖，"
            f"剩 {len(still)} 条未覆盖")

    dep_f, dep_e = depscan_check(project, name, components)
    errs += dep_e
    findings += dep_f

    findings = merge_dep_findings(findings)
    stats["components"] = len(components)
    # 各工具命中数按「合并后还有多少条」算，不用原始条数——原始条数会被
    # 同一个 CVE 的 GHSA/PYSEC 别名重复计数，看出 43 这种虚高的数。
    for src in ("pip-audit", "dep-scan", "npm audit"):
        stats[src] = sum(1 for f in findings if src in (f.get("found_by") or []))
    both = sum(1 for f in findings if len(set(f.get("found_by") or [])) > 1)
    stats["merged"] = len(findings)
    stats["both"] = both
    stats["only"] = [f"{f['pkg']}=={f['ver']} {f.get('cve','')}（仅 {'/'.join(f['found_by'])}）"
                     for f in findings if len(set(f.get("found_by") or [])) == 1]
    v_age, v_meta = vdb_status()
    stats["vdb_age"] = v_age
    stats["vdb_meta"] = v_meta or {}

    if not findings:
        if not components:
            # 0 个组件说「全部组件版本均已确定」会被读成「查过了、没问题」，
            # 实际是「压根没有第三方组件」。这两种结论不能混为一谈。
            log("  → 清单内无第三方组件（0 个），依赖层无漏洞面")
        else:
            caveat = (f"（注意：{stats['loose']} 条宽松约束未解析，不在本次结论内）"
                      if stats.get("loose") else "（全部组件版本均已确定）")
            log(f"  → 未发现已知漏洞{caveat}")
    else:
        log(f"  → {len(findings)} 个依赖问题（其中 {both} 条被两路以上同时确认）")
    return findings, errs, stats


def load_baseline(path):
    if os.path.isfile(path):
        try:
            d = json.load(open(path, encoding="utf-8"))
            return {f["fingerprint"]: f for f in d.get("findings", [])}, d.get("date")
        except Exception:
            pass
    return {}, None


def severity_zh(s):
    return {"ERROR": "高", "WARNING": "中", "INFO": "低"}.get(s, s)


def list_open_tickets(project):
    """读取项目内所有未关闭的安全工单，供报告汇总。"""
    tdir = os.path.join(project, ".scratch", "security")
    out = []
    if not os.path.isdir(tdir):
        return out
    for fn in sorted(os.listdir(tdir)):
        if not fn.endswith(".md"):
            continue
        try:
            txt = open(os.path.join(tdir, fn), encoding="utf-8").read(1500)
        except Exception:
            continue
        def g(k, d=""):
            m = re.search(rf"^{k}:\s*(\S+)", txt, re.M)
            return m.group(1) if m else d
        if g("status") in ("closed", "dropped"):
            continue
        out.append({"id": fn.split("-")[0] + "-" + fn.split("-")[1],
                    "pri": g("priority", "?"), "rule": g("rule", "?"),
                    "occ": g("occurrences", "1"), "ver": g("verification", "待验证")})
    return out


def render_report(name, project, findings, errs, base, base_date, tickets, today, dep_stats=None):
    dep_stats = dep_stats or {}
    by_pri = {}
    for f in findings:
        by_pri.setdefault(SEV_TO_PRI.get(f["severity"], "P3"), []).append(f)

    total = len(findings)
    new_cnt = sum(1 for f in findings if f["fingerprint"] not in base)
    fixed_cnt = sum(1 for k in base if k not in {f["fingerprint"] for f in findings})

    L = []
    A = L.append
    A(f"# 安全审计报告 · {name}")
    A("")
    A(f"- 审计日期：{today}")
    A(f"- 目标：`{project}`")
    A(f"- 引擎：Semgrep CE（自定义规则集）+ pip-audit / npm audit / dep-scan（依赖层，如适用）")
    A(f"- 基线：{base_date or '首次建立'}")
    A("")
    A("## 结论摘要")
    A("")
    A(f"| 指标 | 数值 |")
    A(f"|---|---|")
    A(f"| 发现总数 | {total} |")
    A(f"| 其中新增（较基线） | {new_cnt} |")
    A(f"| 其中已消失（可能已修复） | {fixed_cnt} |")
    A(f"| P1 / P2 / P3 | {len(by_pri.get('P1',[]))} / {len(by_pri.get('P2',[]))} / {len(by_pri.get('P3',[]))} |")
    A(f"| 本次新建工单 | {len(tickets)} |")
    A("")
    A("> **定级口径**：机器发现一律为「待验证」。本报告不声称任何条目是「已确认漏洞」，")
    A("> 必须按每条给出的确认动作复现后才可升级。这是硬规则。")
    A("")

    if errs:
        A("## 扫描异常（必须知道）")
        A("")
        for e in errs:
            A(f"- {e}")
        A("")

    if dep_stats:
        A("## 依赖层交叉校验")
        A("")
        A("| 项 | 数值 |")
        A("|---|---|")
        A(f"| 依赖清单 | {', '.join(dep_stats.get('manifests') or []) or '无'} |")
        A(f"| 解析出确定版本的组件 | {dep_stats.get('components', 0)} |")
        A(f"| 宽松约束（未解析，不在结论内） | {dep_stats.get('loose', 0)} |")
        A(f"| pip-audit 命中 | {dep_stats.get('pip-audit', 0)} |")
        A(f"| dep-scan 命中 | {dep_stats.get('dep-scan', 0)} |")
        A(f"| npm audit 命中 | {dep_stats.get('npm audit', 0)} |")
        A(f"| 去重后 | {dep_stats.get('merged', 0)} |")
        A(f"| 两路以上共同确认 | {dep_stats.get('both', 0)} |")
        A("")
        only = dep_stats.get("only") or []
        if only:
            A(f"**只有一路报出的（{len(only)} 条，最值得人工看一眼）**")
            A("")
            for s in only[:15]:
                A(f"- {s}")
            if len(only) > 15:
                A(f"- …另 {len(only)-15} 条")
            A("")
        if dep_stats.get("loose"):
            A(f"> 有 {dep_stats['loose']} 条依赖是 `>=` 之类的宽松约束（如 "
              f"{', '.join(dep_stats.get('loose_names') or [])}），"
              "pip-audit 也解析不出真实版本，**因此不在这份结论里**。"
              "要覆盖它们得先装依赖或加锁文件。")
            A("")
        age = dep_stats.get("vdb_age")
        vm = dep_stats.get("vdb_meta") or {}
        if vm:
            A(f"> 漏洞库：{vm.get('cve_data_count', 0):,} 条 CVE，覆盖 "
              f"{vm.get('start_year', '?')} 年起，构建于 {age} 天前"
              f"（`{VDB_HOME}`）。早于该年份的漏洞不在此库内。")
            A("")
        if age is not None and age > 14:
            A(f"> 漏洞库已 {age} 天未更新。建议重下（见 ~/.audit-toolchain/README.md"
              "「VDB 镜像下载」，约 1 分钟）。")
            A("")
        A(f"> 两侧结论不一致不代表某一方错：pip-audit 走 PyPI/OSV，dep-scan 走 NVD/GHSA/OSV 全库，"
          "收录时间与版本区间判定都会有差异。")
        A("")

    if tickets:
        A("## 本次新建工单")
        A("")
        for t in tickets:
            A(f"- `{t['id']}` — {t['title']}（{t['path']}）")
        A("")

    open_t = list_open_tickets(project)
    if open_t:
        A(f"## 当前未关闭工单（{len(open_t)} 张）")
        A("")
        A("| 工单 | 优先级 | 规则 | 处数 | 确认状态 |")
        A("|---|---|---|---|---|")
        for t in open_t:
            A(f"| `{t['id']}` | {t['pri']} | `{t['rule']}` | {t['occ']} | {t['ver']} |")
        A("")
        A("> 这些工单在关闭前，本报告的对应发现视为**未处理完毕**。")
        A("")

    for pri in ("P1", "P2", "P3"):
        items = sorted(by_pri.get(pri, []), key=lambda x: (x["path"], x["line"]))
        if not items:
            continue
        A(f"## {pri}（{len(items)} 条 / {len({i['rule'] for i in items})} 类规则）")
        A("")
        A("| 状态 | 规则 | 处数 | 首个位置 | 说明 |")
        A("|---|---|---|---|---|")
        seen = {}
        order = []
        for f in items:
            if f["rule"] not in seen:
                seen[f["rule"]] = []
                order.append(f["rule"])
            seen[f["rule"]].append(f)
        for rule in order:
            grp = seen[rule]
            head = grp[0]
            st = "🆕 新增" if any(x["fingerprint"] not in base for x in grp) else "沿用"
            msg = head["message"].split("\n")[0][:80].replace("|", "\\|")
            loc = (f"`{head['path']}:{head['line']}`" if head["line"]
                   else f"`{head['path']}`")
            if len(grp) > 1:
                loc += f" ≈另 {len(grp)-1} 处"
            A(f"| {st} | `{rule}` | {len(grp)} | {loc} | {msg} |")
        A("")
        ticket_map = {t["title"].split("（")[0]: t["id"] for t in tickets}
        if pri != "P3" and ticket_map:
            A("对应工单：")
            A("")
            for rule in order:
                if rule in ticket_map:
                    A(f"- `{rule}` → `{ticket_map[rule]}`")
            A("")
        if pri == "P3":
            A("P3 为提示级，只做汇总不建工单。")
            A("")

    A("## 复现方式")
    A("")
    A("```bash")
    # 报告会跟着仓库走、被推到 GitHub 上读，所以命令不能写本机绝对路径。
    # 优先用仓库内那份副本（CI 与本地都用它），没有再退回本机工具链路径。
    repo_script = "tools/security-audit/audit.py"
    if os.path.isfile(os.path.join(project, repo_script)):
        cmd_path = repo_script
    else:
        cmd_path = os.path.join(TOOLCHAIN, "audit.py")
    A(f'python {cmd_path} --project "{project}" --name {name}')
    A("```")
    A("")
    A(f"本次原始输出：`{os.path.join(SCANS, name)}-semgrep.json`")
    A("")
    return "\n".join(L)


def _ver_key(v):
    """把 1.26.17 / 2.0.0rc1 之类排成可比较的元组，用于取「最高修复版本」。"""
    parts = re.split(r"[.\-+]", str(v))
    out = []
    for p in parts:
        m = re.match(r"^(\d+)", p)
        out.append(int(m.group(1)) if m else 0)
    return tuple(out)


def dep_ticket_body(tid, rule, g, items, today):
    """依赖漏洞工单。与代码工单的差别：没有行号，重点是版本与升级路径。"""
    rows = []
    for i in items:
        cvss = i.get("cvss")
        sev = i.get("cvss_sev") or ""
        fix = i.get("fix") or "无官方修复建议"
        src = "/".join(dict.fromkeys(i.get("found_by") or [i["source"]]))
        rows.append(f"| `{i['path']}` | {i.get('pkg','?')} | {i.get('ver','?')} | "
                    f"{i.get('cve','—')} | {cvss if cvss is not None else '—'} {sev} | "
                    f"{fix} | {src} |")
    table = "\n".join(rows)
    fixes = sorted({i.get("fix") for i in items if i.get("fix")}, key=_ver_key)
    # 只保留最高那个版本：升到它就能同时覆盖其余各条，列一串反而让人不知道该升到哪
    plan = (f"升级到 **{fixes[-1]}**（可同时覆盖其余 {len(fixes)-1} 个修复版本）"
            if fixes else "无官方修复版本，只能缓解或替换依赖")

    return f"""---
id: {tid}
status: open
priority: {g['pri']}
severity: {severity_zh(g['sev'])}
source: {g['src']}
rule: {rule}
occurrences: {len(items)}
opened: {today}
verification: 待验证
---

# {tid} {rule}（{len(items)} 条 CVE）

## 现象

{g['msg']}

## 涉及漏洞

| 清单 | 包 | 版本 | CVE | CVSS | 修复版本 | 发现方 |
|---|---|---|---|---|---|---|
{table}

## 为什么标 {g['pri']}

定级依据是 CVSS 严重度（critical/high → P1，medium → P2，low → P3），
**不是**已验证的实际影响。CVSS 假设的是通用攻击场景，你的项目可能根本用不到出问题的那个函数。

## 确认动作（必须做，做完才能改 verification）

1. 这个包是**运行时依赖**还是仅开发/构建依赖？仅开发依赖通常可降级处理
2. 出问题的那部分功能，项目里**实际调用了吗**？
3. 能升到修复版本吗？看是否有 breaking change、现有代码是否用了被改的接口
4. 升不了的话，能否通过配置/参数规避触发路径？

- 若 2 为「有调用」且 3 可行 → 改 `verification: 已确认`，进入修复
- 若 2 为「未调用」或 3 不可行且 4 可规避 → 写清理由后关单或降级

## 修复方向

{plan}

## 关闭判据

- [ ] 已判定运行时是否调用、能否升级
- [ ] 如成立：已升级并回归测试，重跑审计后本规则命中数归零
- [ ] 如不成立：已写明不成立的理由（未调用 / 已规避）
"""


def make_tickets(name, findings, base, project, today):
    """按「规则」聚合成工单：一个规则一张工单，内含全部位置。

    为什么聚合：同类问题（如 23 处空 catch）散成 23 张工单等于制造噪音，
    没人会去逐张关闭。一个规则一张单，修一次全覆盖，才是可操作的粒度。
    只为 P1/P2 建单；P3 在报告里汇总。
    """
    tdir = os.path.join(project, ".scratch", "security")
    os.makedirs(tdir, exist_ok=True)

    existing = {}
    for fn in os.listdir(tdir):
        if not fn.endswith(".md"):
            continue
        head = open(os.path.join(tdir, fn), encoding="utf-8").read(2000)
        m = re.search(r"^rule:\s*(\S+)", head, re.M)
        s = re.search(r"^status:\s*(\S+)", head, re.M)
        if m:
            existing[m.group(1)] = (fn, (s.group(1) if s else "open"))

    nums = [int(m.group(1)) for fn in os.listdir(tdir)
            if (m := re.match(r"S-(\d+)", fn))]
    nxt = max(nums) + 1 if nums else 1

    # 按规则聚合
    groups = {}
    for f in findings:
        pri = SEV_TO_PRI.get(f["severity"], "P3")
        if pri == "P3":
            continue
        g = groups.setdefault(f["rule"], {"pri": pri, "sev": f["severity"],
                                          "msg": f["message"], "items": [],
                                          "src": "/".join(f.get("found_by") or [f["source"]])})
        g["items"].append(f)
        if PRI_ORDER[pri] < PRI_ORDER[g["pri"]]:
            g["pri"] = pri

    # 注意：这里刻意不用 baseline 判断「存量」。
    # 存量问题在关闭之前同样需要工单跟踪；去重只依据「该规则是否已有工单文件」。
    made = []
    for rule, g in sorted(groups.items(), key=lambda x: PRI_ORDER[x[1]["pri"]]):
        if rule in existing:
            continue
        tid = f"S-{nxt:03d}"
        nxt += 1
        fn = f"{tid}-{rule}.md"
        path = os.path.join(tdir, fn)
        items = sorted(g["items"], key=lambda x: (x["path"], x["line"]))
        locs = "\n".join(f"| `{i['path']}:{i['line']}` | {i['snippet'][:70].replace('|','\\|') or '—'} |"
                         for i in items)
        body = f"""---
id: {tid}
status: open
priority: {g['pri']}
severity: {severity_zh(g['sev'])}
source: {g['src']}
rule: {rule}
occurrences: {len(items)}
opened: {today}
verification: 待验证
---

# {tid} {rule}（{len(items)} 处）

## 现象

{g['msg']}

## 全部位置

| 位置 | 代码片段 |
|---|---|
{locs}

## 为什么标 {g['pri']}

规则级别严重度为「{severity_zh(g['sev'])}」。定级依据是规则声明的静态严重度，
**不是**已验证的实际影响。

## 确认动作（必须做，做完才能改 verification）

逐条判断输入来源是否可控（用户输入 / 云端数据 / 仅常量）：

- 若**任一**位置来源可控 → 改 `verification: 已确认`，进入修复
- 若**全部**位置不可控或已做转义 → 改 `verification: 不成立`，写一句理由后关单

## 修复方向

（待确认后填写。不要在没有复现的情况下先写修法。）

## 关闭判据

- [ ] 每条位置都已判定并记录结论
- [ ] 如成立：已修复，重跑审计后本规则命中数归零
- [ ] 如不成立：已写明不成立的理由
"""
        # 依赖类工单不能用「代码位置 + 输入是否可控」那套模板：
        # 依赖漏洞的确认动作是「这个包在运行时是否真被调用、能否升级」。
        if rule.startswith("dep."):
            body = dep_ticket_body(tid, rule, g, items, today)
        open(path, "w", encoding="utf-8").write(body)
        made.append({"id": tid, "title": f"{rule}（{len(items)} 处）",
                     "path": f".scratch/security/{fn}"})

    return made


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", required=True)
    ap.add_argument("--name")
    ap.add_argument("--no-tickets", action="store_true")
    ap.add_argument("--rules", help="规则目录（默认脚本同级 rules/，其次工具链 rules/）")
    ap.add_argument("--work", help="中间产物目录（semgrep/depscan 原始输出）")
    ap.add_argument("--report-dir", help="报告输出目录（默认 <项目>/docs/security）")
    ap.add_argument("--baseline-dir",
                    help="基线的读写目录（默认 <项目>/docs/security，CI 里用来读仓库那份）")
    ap.add_argument("--ci", action="store_true",
                    help="CI 模式：不建工单、不写基线、默认 P1 命中即失败")
    ap.add_argument("--fail-on", choices=["none", "P1", "P2"], default=None,
                    help="命中该级别及以上时退出码为 1（默认：CI 模式 P1，本地 none）")
    a = ap.parse_args()

    global RULES, SCANS
    if a.rules:
        RULES = os.path.abspath(a.rules)
    if a.work:
        SCANS = os.path.abspath(a.work)
    fail_on = a.fail_on or ("P1" if a.ci else "none")
    no_tickets = a.no_tickets or a.ci

    project = os.path.abspath(a.project)
    name = a.name or os.path.basename(project.rstrip("\\/"))
    today = date.today().isoformat()

    log(f"=== 审计工作流：{name} ===")
    log(f"目标: {project}")
    if not os.path.isdir(project):
        log("错误：项目目录不存在")
        return 2
    if not os.path.isdir(os.path.join(project, ".git")):
        log("提示：非 git 仓库，仍继续（但基线对比会不准）")

    findings, errs = semgrep_scan(project, name)
    dep_f, dep_e, dep_stats = dependency_scan(project, name)
    findings += dep_f
    errs += dep_e

    log("[3/3] 基线对比与产物生成…")
    sdir = os.path.abspath(a.report_dir) if a.report_dir else os.path.join(project, "docs", "security")
    os.makedirs(sdir, exist_ok=True)
    # 基线始终在项目里（它是提交进 git、供人评审的对象），报告可以放到别的目录。
    # CI 就是靠这一点读到仓库里那份基线，才能算出「本次新增」。
    bdir = os.path.abspath(a.baseline_dir) if a.baseline_dir else os.path.join(project, "docs", "security")
    bpath = os.path.join(bdir, "baseline.json")
    base, base_date = load_baseline(bpath)

    tickets = [] if no_tickets else make_tickets(name, findings, base, project, today)

    rpath = os.path.join(sdir, f"audit-{today}.md")
    open(rpath, "w", encoding="utf-8").write(
        render_report(name, project, findings, errs, base, base_date, tickets, today, dep_stats))

    if a.ci:
        # CI 不写基线：基线是要提交进仓库的评审对象，不能让流水线自作主张改掉。
        # 对比仍然发生（读的是仓库里那份），所以「新增」在 CI 里依然可见。
        log("  基线未改动（CI 模式）")
    else:
        os.makedirs(bdir, exist_ok=True)
        json.dump({"date": today, "project": name, "findings": findings},
                  open(bpath, "w", encoding="utf-8"), ensure_ascii=False, indent=1)

    new_cnt = sum(1 for f in findings if f["fingerprint"] not in base)
    fixed = len([k for k in base if k not in {f["fingerprint"] for f in findings}])
    p1 = sum(1 for f in findings if SEV_TO_PRI.get(f["severity"], "P3") == "P1")
    p2 = sum(1 for f in findings if SEV_TO_PRI.get(f["severity"], "P3") == "P2")
    # 门禁只看「新增」：存量问题已经在基线里、有待验证工单在跟，
    # 拿它挡 PR 等于把整个仓库永久标红，第一次有人推代码门禁就会被关掉。
    new_p1 = [f for f in findings
              if f["fingerprint"] not in base and SEV_TO_PRI.get(f["severity"], "P3") == "P1"]
    new_p2 = [f for f in findings
              if f["fingerprint"] not in base and SEV_TO_PRI.get(f["severity"], "P3") == "P2"]
    log("")
    log("=== 完成 ===")
    log(f"  发现 {len(findings)}（新增 {new_cnt}，消失 {fixed}）｜P1 {p1} / P2 {p2}"
        f"（其中新增 P1 {len(new_p1)} / P2 {len(new_p2)}）")
    log(f"  工单 {len(tickets)} 张")
    log(f"  报告 {rpath}")
    if errs:
        log(f"  异常 {len(errs)} 条（见报告「扫描异常」段）")

    if fail_on == "P1" and new_p1:
        log(f"  退出码 1：本次新增 {len(new_p1)} 条 P1")
        for f in new_p1[:5]:
            log(f"    - {f['path']}:{f['line']} {f['rule']}")
        return 1
    if fail_on == "P2" and (new_p1 or new_p2):
        log(f"  退出码 1：本次新增 P1 {len(new_p1)} / P2 {len(new_p2)}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
