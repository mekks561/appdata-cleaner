# -*- coding: utf-8 -*-
"""发版门禁（2.0.0 收口）—— 唯一发版前置入口，非运行时代码。

    python release_gate.py                    # 完整门禁（默认，含全量回归 + 双形态产物）
    python release_gate.py --no-regression   # 跳过 C6 全量回归
    python release_gate.py --no-smoke        # 跳过 C5 双形态产物检查
    python release_gate.py --no-manifest     # 跳过 C7 发布清单检查（产物未构建时）
    python release_gate.py --self-test       # 门禁自检：构造被破坏的副本，验证能拦下
    python release_gate.py --json            # 结构化输出（报告仍写 logs/gate_report.json）

设计要点：
  * 所有静态检查都是 check_xxx(root) 纯函数（只读，不改被检文件），
    root 指向待检项目根目录；自检因此可以在临时骨架上验证「破坏必被拦下」。
  * 版本真值唯一来源 = server.py 的 APP_VERSION 字面量。
  * 本脚本自身零删除面：只读 + subprocess 调用既有测试/冒烟脚本，
    不 import core.actions、不碰回收站、不提供任何无人值守删除开关。
  * 纯标准库，不进 exe，不改运行时行为。
"""

import argparse
import ast
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile

APP = os.path.dirname(os.path.abspath(__file__))

APP_VERSION_RE = re.compile(r'^APP_VERSION\s*=\s*["\']([\d.]+)["\']', re.M)

# (相对路径, 正则, 显示名)。server.py 单独作为真值，不入此表。
VERSION_SOURCES = (
    ("static/index.html", re.compile(r">v([\d.]+)</button>"), "界面版本按钮"),
    ("启动工具.bat", re.compile(r"v([\d.]+)"), "启动工具.bat"),
    ("以管理员身份启动.bat", re.compile(r"v([\d.]+)"), "以管理员身份启动.bat"),
    ("README.md", re.compile(r"^# AppData 磁盘清理助手 v([\d.]+)", re.M), "README 标题"),
)

CHANGELOG_HEAD_RE = re.compile(r"^## ([\d.]+)\s*[—\-]", re.M)

# 删除面 token（不带括号，避免与本文件自身的常量字面量互相误伤）
DELETE_TOKENS = (
    "os.remove",
    "os.unlink",
    "shutil.rmtree",
    "force_remove",
    "permanent",
    "recycle",
    "exec_action",
)
CORE_DELETE_TOKENS = ("os.remove", "os.unlink", "shutil.rmtree")
GUIDE_FORBIDDEN = (
    ("subprocess", re.compile(r"subprocess")),
    ("os 命令/删除", re.compile(r"os\.(system|popen|remove|rename|rmdir)")),
    ("shutil", re.compile(r"shutil")),
    ("文件读写", re.compile(r"open\(")),
    ("磁盘探测", re.compile(r"os\.(stat|lstat|scandir|listdir|walk)")),
    ("eval/exec", re.compile(r"\b(eval|exec|__import__)\s*\(")),
    ("ctypes/winreg", re.compile(r"ctypes|winreg")),
)

# 2.1 GUI 窗口壳：比 guide 稍宽 —— 允许 ctypes 但只允许隐藏控制台的窗口 API。
GUI_FORBIDDEN = (
    ("subprocess", re.compile(r"subprocess")),
    ("os 命令/删除", re.compile(r"os\.(system|popen|remove|rename|rmdir)")),
    ("shutil", re.compile(r"shutil")),
    ("文件读写", re.compile(r"open\(")),
    ("磁盘探测", re.compile(r"os\.(stat|lstat|scandir|listdir|walk)")),
    ("eval/exec", re.compile(r"\b(eval|exec|__import__)\s*\(")),
    ("winreg", re.compile(r"winreg")),
    ("core.actions 导入", re.compile(r"^\s*(?:from\s+core\.actions|import\s+core\.actions)", re.M)),
)
GUI_CTYPES_ALLOWED = re.compile(
    r"ctypes\.windll\.(?:kernel32\.GetConsoleWindow|user32\.ShowWindow)"
)

# 2.5 预演报告：只读展示模块，禁止删除/执行/写盘/令牌
REPORT_FORBIDDEN = (
    ("删除 API", re.compile(r"os\.(remove|unlink|rmdir|rename)|shutil\.rmtree|force_remove")),
    ("执行/令牌", re.compile(r"exec_action|TOKENS|core\.actions")),
    ("写盘", re.compile(r"open\([^)]*['\"][wa]")),
)

# 2.6 规则集加载器：只读资源，禁止删除/执行/网络/写盘（不扩大信任边界）
RULESET_FORBIDDEN = (
    ("删除 API", re.compile(r"os\.(remove|unlink|rmdir|rename)|shutil\.rmtree|force_remove")),
    ("执行/令牌", re.compile(r"exec_action|TOKENS|core\.actions")),
    ("网络", re.compile(r"urllib|socket|http\.client|subprocess|requests")),
    ("写盘", re.compile(r"open\([^)]*['\"][wa]")),
)
RULESET_PATH = "core/data/rules-builtin.json"
RULESET_FORMAT = "appdata-cleaner-ruleset"
RULESET_REQUIRED_PROTECTED = (
    ("local", "microsoft"),
    ("roaming", "microsoft"),
    ("locallow", "microsoft"),
    ("local", "programs"),
    ("local", "packages"),
    ("local", "connecteddevicesplatform"),
)
RULESET_MIN_PROTECTED = 5
RULESET_MIN_SOFT = 15
RULESET_LEVELS = ("safe", "suspect", "protected")

# 2.7 隔离区：本版唯一的「还原写面」。删除只允许发生在两个函数里 ——
# `_unlink_recycle_meta`（删本次成功还原对应的 `$I` 元数据）与 `prune`（轮转自己的日志文件）。
QUARANTINE_PATH = "core/quarantine.py"
QUARANTINE_DELETE_FUNCS = ("_unlink_recycle_meta", "prune")
QUARANTINE_FORBIDDEN = (
    ("删除 API", re.compile(r"shutil\.rmtree")),
    ("执行/令牌", re.compile(r"exec_action|core\.actions|\bTOKENS\b")),
    ("删除入口", re.compile(r"\b(?:recycle|permanent)\s*\(")),
    ("网络", re.compile(r"urllib|socket|http\.client|subprocess|requests")),
)

GATE_FUNCS = (
    "test_g1_only_safe",
    "test_g2_freshness",
    "test_g3_default_off",
    "test_g4_recoverable",
    "test_g5_cli_no_delete",
    "test_g6_explicit_confirm",
)

PLAN_FILES = (
    "PLAN-2.5.md",
    "PLAN-2.6.md",
    "PLAN-2.7.md",
    "PLAN-2.7-C-EVAL.md",
    "PLAN-2.8.md",
)

# 2.8 外观主题：静态资源必须零外链、零 webfont，且四套主题块齐全
THEME_IDS = ("auto", "light", "dark", "hc")
STATIC_ASSETS = ("index.html", "style.css", "app.js")
EXTERNAL_REF_RE = re.compile(r"https?://|//[A-Za-z0-9.-]+\.[A-Za-z]{2,}/|@import|@font-face", re.I)
CSS_URL_RE = re.compile(r"url\(\s*['\"]?([^)'\"]*)")


# ---------------- 基础读取 ----------------


def _read(root, rel):
    with open(os.path.join(root, rel), "r", encoding="utf-8") as f:
        return f.read()


def _version(root):
    """版本真值：server.py 的 APP_VERSION 字面量。"""
    try:
        m = APP_VERSION_RE.search(_read(root, "server.py"))
    except OSError:
        return None
    return m.group(1) if m else None


# ---------------- C1 版本一致性 ----------------


def check_version_sources(root):
    ver = _version(root)
    if not ver:
        return False, ["server.py 未找到 APP_VERSION 字面量（版本真值缺失）"]
    bad = []
    for rel, pat, label in VERSION_SOURCES:
        try:
            src = _read(root, rel)
        except OSError:
            bad.append("%s 缺失文件：%s" % (label, rel))
            continue
        found = pat.findall(src)
        if not found:
            bad.append("%s 未找到版本字面量（%s）" % (label, rel))
            continue
        wrong = sorted(set(v for v in found if v != ver))
        if wrong:
            bad.append("%s 出现 %s，期望 %s（%s）" % (label, "/".join(wrong), ver, rel))
    try:
        heads = CHANGELOG_HEAD_RE.findall(_read(root, "CHANGELOG.md"))
    except OSError:
        heads = []
    if not heads:
        bad.append("CHANGELOG.md 缺少版本段")
    elif heads[0] != ver:
        bad.append("CHANGELOG.md 首段为 %s，期望 %s" % (heads[0], ver))
    return (not bad), (bad or ["6 处版本字面量 + CHANGELOG 首段统一为 %s" % ver])


# ---------------- C2 门禁矩阵在册 ----------------


def check_gate_suite(root):
    bad = []
    try:
        rt = _read(root, "run_tests.py")
    except OSError:
        return False, ["run_tests.py 缺失"]
    if "test_gate" not in rt or "test_gate.run()" not in rt:
        bad.append("run_tests.py 未注册/未调用 G1–G6 门禁组")
    try:
        tg = _read(root, "tests/test_gate.py")
    except OSError:
        tg = ""
    for fn in GATE_FUNCS:
        if ("def " + fn) not in tg:
            bad.append("test_gate.py 缺少 %s" % fn)
    # tests 目录里每个测试组都必须在 run_tests.py 里注册且真实调用，防止漏跑；
    # 只判名字子串会漏报（注释里提到也算「在册」），故同时要求 g.run() 出现。
    tdir = os.path.join(root, "tests")
    groups = []
    if os.path.isdir(tdir):
        groups = sorted(
            f[:-3] for f in os.listdir(tdir) if f.startswith("test_") and f.endswith(".py")
        )
        missing = [g for g in groups if (g not in rt) or ((g + ".run()") not in rt)]
        if missing:
            bad.append("以下测试组未在 run_tests.py 注册或未被调用：%s" % ", ".join(missing))
    else:
        bad.append("tests/ 目录缺失")
    return (not bad), (bad or ["G1–G6 在位；%d 个测试组全部注册并调用" % len(groups)])


# ---------------- C3 静态安全面 ----------------


def _check_builtin_ruleset(root):
    """内置规则集数据文件的 schema + 安全下限校验（stdlib 只读）。"""
    bad = []
    try:
        raw = json.loads(_read(root, RULESET_PATH))
    except OSError:
        return ["内置规则集缺失：%s" % RULESET_PATH]
    except ValueError as ex:
        return ["内置规则集不是合法 JSON：%s" % ex]
    if not isinstance(raw, dict):
        return ["内置规则集必须是 JSON 对象"]
    if raw.get("format") != RULESET_FORMAT:
        bad.append("内置规则集 format 必须是 %s" % RULESET_FORMAT)
    ver = raw.get("version")
    if isinstance(ver, bool) or not isinstance(ver, int) or ver < 1:
        bad.append("内置规则集 version 必须是 ≥1 的整数")
    if not isinstance(raw.get("id"), str) or not raw["id"]:
        bad.append("内置规则集 id 缺失")
    rules = raw.get("rules")
    if not isinstance(rules, list) or not rules:
        return bad + ["内置规则集 rules 必须是非空数组"]
    ids, segs, prot_segs = set(), set(), set()
    prot, soft = 0, 0
    for i, e in enumerate(rules):
        where = "第 %d 条" % (i + 1)
        if not isinstance(e, dict):
            bad.append("内置规则集 %s 必须是对象" % where)
            continue
        if not isinstance(e.get("id"), str) or not e["id"]:
            bad.append("内置规则集 %s id 非法" % where)
        elif e["id"] in ids:
            bad.append("内置规则集 id 重复：%s" % e["id"])
        else:
            ids.add(e["id"])
        segs_e = e.get("segments")
        if not isinstance(segs_e, list) or not segs_e:
            bad.append("内置规则集 %s segments 为空" % where)
        else:
            key = tuple(str(s).lower() for s in segs_e)
            if key in segs:
                bad.append("内置规则集路径段重复：%s" % "/".join(key))
            segs.add(key)
        level = e.get("level")
        if level not in RULESET_LEVELS:
            bad.append("内置规则集 %s level 非法" % where)
        elif level == "protected":
            prot += 1
            prot_segs.add(tuple(str(s).lower() for s in segs_e) if isinstance(segs_e, list) else ())
        else:
            soft += 1
        if not isinstance(e.get("note"), str) or not e["note"].strip():
            bad.append("内置规则集 %s note 缺失" % where)
    if prot < RULESET_MIN_PROTECTED:
        bad.append("内置规则集保护规则 %d 条，低于下限 %d" % (prot, RULESET_MIN_PROTECTED))
    if soft < RULESET_MIN_SOFT:
        bad.append("内置规则集可清理规则 %d 条，低于下限 %d" % (soft, RULESET_MIN_SOFT))
    for need in RULESET_REQUIRED_PROTECTED:
        if need not in prot_segs:
            bad.append("内置规则集缺少必需保护规则：%s" % "/".join(need))
    return bad


def _check_quarantine(root):
    """隔离区模块的写面白名单：只允许「搬回文件 + 删对应 $I」，其余删除/执行/联网都算越界。"""
    try:
        src = _read(root, QUARANTINE_PATH)
    except OSError:
        return ["隔离区模块缺失：%s" % QUARANTINE_PATH]
    bad = []
    hit = [name for name, pat in QUARANTINE_FORBIDDEN if pat.search(src)]
    if hit:
        bad.append("隔离区模块越界：%s" % ", ".join(hit))
    try:
        tree = ast.parse(src)
    except SyntaxError as ex:
        return bad + ["隔离区模块无法解析：%s" % ex]
    for fn in [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)]:
        for node in ast.walk(fn):
            if not isinstance(node, ast.Call):
                continue
            name = getattr(node.func, "attr", "") or getattr(node.func, "id", "")
            if name in ("remove", "unlink", "rmdir", "rmtree") and fn.name not in (
                QUARANTINE_DELETE_FUNCS
            ):
                bad.append("隔离区模块在 %s() 里出现删除调用 %s" % (fn.name, name))
    return bad


def check_static_security(root):
    bad = []
    targets = (
        ("cli.py", DELETE_TOKENS, "CLI 无第二套删除路径（G5）"),
        ("core/autoclean.py", CORE_DELETE_TOKENS, "调度模块零删除调用（G1）"),
    )
    for rel, tokens, label in targets:
        try:
            src = _read(root, rel)
        except OSError:
            bad.append("%s 缺失：%s" % (label, rel))
            continue
        hit = [t for t in tokens if t in src]
        if hit:
            bad.append("%s 命中禁用 token：%s" % (label, ", ".join(hit)))
    try:
        rep = _read(root, "core/report.py")
    except OSError:
        bad.append("core/report.py 缺失")
    else:
        hit = [name for name, pat in REPORT_FORBIDDEN if pat.search(rep)]
        if hit:
            bad.append("预演报告零删除面被破坏：%s" % ", ".join(hit))
    try:
        rs = _read(root, "core/ruleset.py")
    except OSError:
        bad.append("core/ruleset.py 缺失")
    else:
        hit = [name for name, pat in RULESET_FORBIDDEN if pat.search(rs)]
        if hit:
            bad.append("规则集加载器零删除/零网络面被破坏：%s" % ", ".join(hit))
    bad.extend(_check_builtin_ruleset(root))
    try:
        g = _read(root, "core/guide.py")
    except OSError:
        bad.append("core/guide.py 缺失")
    else:
        hit = [name for name, pat in GUIDE_FORBIDDEN if pat.search(g)]
        if hit:
            bad.append("引导模块零执行面被破坏：%s" % ", ".join(hit))
    try:
        gui = _read(root, "core/gui.py")
    except OSError:
        bad.append("core/gui.py 缺失")
    else:
        hit = [name for name, pat in GUI_FORBIDDEN if pat.search(gui)]
        if hit:
            bad.append("GUI 壳零删除面被破坏：%s" % ", ".join(hit))
        # ctypes 只允许「隐藏控制台」的窗口 API，其余调用即违规
        ctype_uses = re.findall(r"ctypes\.[A-Za-z0-9_.]+", gui)
        bad_ctypes = [u for u in ctype_uses if not GUI_CTYPES_ALLOWED.search(u)]
        if bad_ctypes:
            bad.append("GUI 壳 ctypes 越界：%s" % ", ".join(sorted(set(bad_ctypes))))
    bad.extend(_check_quarantine(root))
    return (
        not bad,
        (
            bad
            or [
                "cli/autoclean/report/guide/gui/ruleset/quarantine 静态安全面干净；"
                "内置规则集 schema + 保护覆盖 + 条数下限通过"
            ]
        ),
    )


# ---------------- C8 静态资源零外链（2.8） ----------------


def check_static_assets(root):
    """界面资源必须完全自包含：零外部地址、零 @import、零 webfont。

    这是「离线本地运行」在资源层的可执行断言；配合 server.py 的 CSP 头，
    把「不联网」从口头约定变成机器可验证的事实。
    """
    bad = []
    sdir = os.path.join(root, "static")
    if not os.path.isdir(sdir):
        return False, ["static/ 目录缺失"]
    present = [n for n in STATIC_ASSETS if os.path.isfile(os.path.join(sdir, n))]
    for n in ("index.html", "style.css"):
        if n not in present:
            bad.append("static/%s 缺失（界面资源不完整）" % n)
    if not present:
        return False, bad or ["static/ 下没有任何界面资源"]

    for n in present:
        text = _read(root, "static/" + n)
        for m in EXTERNAL_REF_RE.finditer(text):
            line = text[: m.start()].count("\n") + 1
            bad.append("static/%s:%d 出现外部引用（%s）" % (n, line, m.group(0)))
        for m in CSS_URL_RE.finditer(text):
            v = m.group(1).strip()
            if v and not v.startswith("data:"):
                line = text[: m.start()].count("\n") + 1
                bad.append("static/%s:%d url() 指向外部/本地资源（%s）" % (n, line, v))

    try:
        css = _read(root, "static/style.css")
    except OSError:
        css = ""
    for t in THEME_IDS:
        if ('data-theme="%s"' % t) not in css:
            bad.append('style.css 缺少主题块 data-theme="%s"' % t)

    try:
        cfg = _read(root, "core/config.py")
    except OSError:
        bad.append("core/config.py 缺失，无法核对 theme 枚举")
    else:
        m = re.search(r'"theme"\s*:\s*"([A-Za-z]+)"', cfg)
        if not m:
            bad.append("core/config.py DEFAULTS 缺 theme 默认值")
        elif m.group(1) not in THEME_IDS:
            bad.append("core/config.py theme 默认值 %r 不在白名单内" % m.group(1))
        wl = re.search(r"THEMES\s*=\s*\(([^)]*)\)", cfg)
        if not wl:
            bad.append("core/config.py 缺 THEMES 白名单常量")
        else:
            got = tuple(re.findall(r'"([a-z]+)"', wl.group(1)))
            if got != THEME_IDS:
                bad.append("core/config.py THEMES=%r，期望 %r" % (got, THEME_IDS))
    return (
        not bad,
        (
            bad
            or [
                "界面资源零外链 / 零 @import / 零 webfont；%d 套主题块齐全（%s）"
                % (len(THEME_IDS), " / ".join(THEME_IDS))
            ]
        ),
    )


# ---------------- C4 文档同步 ----------------


def check_docs(root):
    bad = []
    ver = _version(root)
    try:
        rd = _read(root, "README.md")
    except OSError:
        return False, ["README.md 缺失"]

    # 1) 版本路线里「（本版）」只能指向当前版本；杜绝 1.7「本版」这类残留
    for m in re.finditer(r"^> 版本路线：.*$", rd, re.M):
        line = m.group(0)
        if "（本版）" in line and ver and ver not in line:
            bad.append("版本路线仍把旧版本标为「本版」（未出现当前版本 %s）" % ver)
        if ver and ("2.0.0" not in line):
            bad.append("版本路线未提及 2.0.0 收口版")

    # 2) 禁止写死断言数 / 组数（历史上「16 组 607 项」「15 组」反复过期）
    stale = re.findall(r"\d+\s*组\s*\d+\s*项|一键测试（\d+\s*组）|run_tests\.py.*（\d+\s*组）", rd)
    if stale:
        bad.append("README 存在写死的组数口径（应改为描述性写法）：%s" % "; ".join(stale[:3]))

    # 3) 「使用」小节的功能列表编号必须连续（历史上 10→9→10 错乱）
    seg = rd.split("## 使用")
    seg = seg[1].split("## 命令行模式")[0] if len(seg) > 1 else ""
    nums = [int(x) for x in re.findall(r"^(\d+)\. ", seg, re.M)]
    if nums and nums != list(range(1, len(nums) + 1)):
        bad.append("功能列表编号不连续：%s" % nums)

    # 4) PLAN 系列齐全
    missing = [p for p in PLAN_FILES if not os.path.isfile(os.path.join(root, p))]
    if missing:
        bad.append("缺 PLAN 文档：%s" % ", ".join(missing))

    # 5) 文件说明里关键模块不得漏列
    for token in (
        "core/roots.py",
        "core/guide.py",
        "core/rulepkg.py",
        "core/ruleset.py",
        "core/data/rules-builtin.json",
        "core/quarantine.py",
        "release_gate.py",
        "PLAN-2.6.md",
        "PLAN-2.7.md",
        "PLAN-2.8.md",
    ):
        if token not in rd:
            bad.append("文件说明缺 %s" % token)

    return (not bad), (bad or ["README 口径、功能编号、PLAN/文件清单齐全"])


# ---------------- C5 双形态产物 ----------------


def check_dual_smoke(root):
    ver = _version(root)
    if not ver:
        return False, ["版本真值缺失，跳过双形态"]
    want = "AppDataCleaner v" + ver
    bad = []
    try:
        r = subprocess.run(
            [sys.executable, "server.py", "--version"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=60,
        )
        out = (r.stdout or "") + (r.stderr or "")
        if r.returncode != 0 or want not in out:
            bad.append("源码形态 --version 异常：exit=%d out=%r" % (r.returncode, out[:120]))
    except Exception as e:
        bad.append("源码形态 --version 调用失败：%s" % e)

    exe = os.path.join(root, "dist", "AppDataCleaner.exe")
    if not os.path.isfile(exe):
        bad.append("exe 形态缺失：dist/AppDataCleaner.exe 未构建（先跑 PyInstaller）")
    else:
        try:
            r = subprocess.run(
                [exe, "--version"], cwd=root, capture_output=True, text=True, timeout=90
            )
            out = (r.stdout or "") + (r.stderr or "")
            if r.returncode != 0 or want not in out:
                bad.append("exe 形态 --version 异常：exit=%d out=%r" % (r.returncode, out[:120]))
        except Exception as e:
            bad.append("exe 形态 --version 调用失败：%s" % e)
    return (not bad), (bad or ["源码 + exe 双形态 --version 均为 %s（零删除）" % want])


# ---------------- C7 发布清单 ----------------


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def check_manifest(root):
    """dist/release.json 必须存在、版本一致、含主产物、逐项 SHA256 一致。"""
    rel = os.path.join("dist", "release.json")
    path = os.path.join(root, rel)
    if not os.path.isfile(path):
        return False, ["发布清单缺失：dist/release.json（先跑 tools/release_manifest.py）"]
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        return False, ["发布清单无法解析：%s: %s" % (type(e).__name__, e)]

    bad = []
    ver = _version(root)
    if not ver:
        bad.append("版本真值缺失，无法核对清单版本")
    elif data.get("version") != ver:
        bad.append("清单版本为 %r，期望 %s" % (data.get("version"), ver))

    files = data.get("files")
    if not isinstance(files, list) or not files:
        bad.append("files 段为空或类型错误")
        files = []
    names = [x.get("name") for x in files if isinstance(x, dict)]
    if "AppDataCleaner.exe" not in names:
        bad.append("清单未包含主产物 AppDataCleaner.exe")

    for item in files:
        if not isinstance(item, dict):
            bad.append("清单条目类型非法：%r" % (item,))
            continue
        name = item.get("name") or ""
        fp = os.path.join(root, "dist", name)
        if not os.path.isfile(fp):
            bad.append("清单列出的产物不存在：dist/%s" % name)
            continue
        if os.path.getsize(fp) != item.get("size"):
            bad.append("dist/%s 大小与清单不符" % name)
        if _sha256(fp) != item.get("sha256"):
            bad.append("dist/%s SHA256 与清单不符" % name)

    return (not bad), (bad or ["发版清单 v%s 与 %d 个产物逐项一致" % (ver, len(files))])


# ---------------- C6 全量回归 ----------------


def check_regression(root):
    try:
        r = subprocess.run(
            [sys.executable, "run_tests.py"], cwd=root, capture_output=True, text=True, timeout=1200
        )
    except Exception as e:
        return False, ["全量回归调用失败：%s" % e]
    tail = (r.stdout or "").strip().splitlines()[-4:]
    return (r.returncode == 0), (
        ["全量回归通过：%s" % " | ".join(tail)]
        if r.returncode == 0
        else ["全量回归失败 exit=%d：%s" % (r.returncode, " | ".join(tail))]
    )


# ---------------- 门禁自检 ----------------


def _skeleton(root):
    """构造一份「理想仓库」最小骨架，用于验证检查器本身。"""
    ver = "2.0.0"
    files = {
        "server.py": 'APP_VERSION = "%s"\n' % ver,
        "static/index.html": '<button class="ver">v%s</button>\n' % ver,
        # C8 基线：四套主题块齐全、零外链、零 webfont
        "static/style.css": (
            ":root{--bg:#f6f7f9}\n"
            ':root[data-theme="auto"]{--bg:#f6f7f9}\n'
            ':root[data-theme="light"]{--bg:#ffffff}\n'
            ':root[data-theme="dark"]{--bg:#16181d}\n'
            ':root[data-theme="hc"]{--bg:#000000}\n'
        ),
        "core/config.py": 'DEFAULTS = {"theme": "auto"}\n'
        'THEMES = ("auto", "light", "dark", "hc")\n',
        "启动工具.bat": "title AppData Disk Cleaner v%s\n" % ver,
        "以管理员身份启动.bat": "title AppData Disk Cleaner v%s (Administrator)\n" % ver,
        "README.md": (
            "# AppData 磁盘清理助手 v%s\n\n"
            "> 版本路线：1.5 → 1.9 已发布 → **2.0.0 稳定收口版（本版）**。\n\n"
            "## 使用\n\n1. 扫描\n2. 预览\n3. 执行\n\n"
            "## 命令行模式\n\n--version\n\n"
            "## 测试\n\npython run_tests.py\n\n"
            "core/roots.py core/guide.py core/rulepkg.py core/ruleset.py "
            "core/data/rules-builtin.json core/quarantine.py "
            "release_gate.py PLAN-2.6.md PLAN-2.7.md PLAN-2.8.md\n" % ver
        ),
        "CHANGELOG.md": "# 更新记录\n\n## %s — 2026-11-12（收口）\n\n- x\n" % ver,
        "run_tests.py": "from tests import test_gate, test_release_gate\n"
        "test_gate.run()\ntest_release_gate.run()\n",
        "tests/test_gate.py": "".join("def %s(c):\n    pass\n" % f for f in GATE_FUNCS),
        "tests/test_release_gate.py": "def run():\n    return True\n",
        "cli.py": "# thin cli, no deletion\n",
        "core/autoclean.py": "# scheduler, no deletion\n",
        "core/report.py": "# read-only rehearsal report\n",
        "core/ruleset.py": "# ruleset loader — 只读资源，零删除 / 零网络 / 零写盘\n",
        "core/guide.py": "# static guidance only\n",
        "core/quarantine.py": "# quarantine index — 唯一删除点是回收站元数据\n",
        "core/gui.py": "# window shell, no deletion\n",
    }
    for p in PLAN_FILES:
        files[p] = "# plan\n"
    # C3 基线：内置规则集数据文件必须满足 schema + 保护覆盖 + 条数下限
    prot = (
        ("local", "microsoft"),
        ("roaming", "microsoft"),
        ("locallow", "microsoft"),
        ("local", "programs"),
        ("local", "packages"),
        ("local", "connecteddevicesplatform"),
    )
    rules_data = [
        {
            "id": "p%d" % i,
            "segments": list(s),
            "level": "protected",
            "vendor": "",
            "note": "骨架保护",
        }
        for i, s in enumerate(prot)
    ]
    rules_data += [
        {
            "id": "s%d" % i,
            "segments": ["local", "sk%d" % i],
            "level": "safe",
            "vendor": "",
            "note": "骨架可清理",
        }
        for i in range(RULESET_MIN_SOFT)
    ]
    files["core/data/rules-builtin.json"] = json.dumps(
        {
            "format": RULESET_FORMAT,
            "version": 1,
            "id": "builtin",
            "updatedAt": "2026-12-23",
            "rules": rules_data,
        },
        ensure_ascii=False,
    )
    for rel, content in files.items():
        path = os.path.join(root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)
    # C7 基线：主产物 + 自洽的发布清单
    dist = os.path.join(root, "dist")
    os.makedirs(dist, exist_ok=True)
    exe = os.path.join(dist, "AppDataCleaner.exe")
    with open(exe, "wb") as f:
        f.write(b"skeleton-exe")
    manifest = {
        "version": ver,
        "generatedAt": "2026-11-12T00:00:00",
        "files": [
            {"name": "AppDataCleaner.exe", "size": os.path.getsize(exe), "sha256": _sha256(exe)}
        ],
    }
    with open(os.path.join(dist, "release.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)


def _write(root, rel, text):
    with open(os.path.join(root, rel), "w", encoding="utf-8") as f:
        f.write(text)


def self_test():
    """5+ 类破坏场景必须被拦下；同时门禁脚本自身零删除面。"""
    checks = [
        ("C1 版本一致性", check_version_sources),
        ("C2 门禁矩阵在册", check_gate_suite),
        ("C3 静态安全面", check_static_security),
        ("C4 文档同步", check_docs),
        ("C8 静态资源零外链", check_static_assets),
        ("C7 发布清单", check_manifest),
    ]
    results = []
    # 门禁脚本自身零删除面：用 AST 查真实调用节点，避免「禁用 token 常量」
    # 这类字符串字面量自指误伤（源码里出现不等于发生了调用）。
    own = _read(APP, "release_gate.py")
    tree = ast.parse(own)
    banned = {
        "remove",
        "unlink",
        "rmtree",
        "force_remove",
        "permanent",
        "recycle",
        "exec_action",
        "system",
        "popen",
    }
    own_bad = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        f = node.func
        name = (
            f.value.id + "." + f.attr
            if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name)
            else f.attr
            if isinstance(f, ast.Attribute)
            else f.id
            if isinstance(f, ast.Name)
            else ""
        )
        if name.split(".")[-1] in banned:
            own_bad.append(name)
    own_bad = sorted(set(own_bad))
    results.append(
        ("自检：门禁脚本自身零删除面", not own_bad, own_bad or ["AST 未发现任何删除/命令执行调用"])
    )

    with tempfile.TemporaryDirectory(prefix="adc-gate-") as td:
        repo = os.path.join(td, "repo")
        os.makedirs(repo)
        _skeleton(repo)

        # 基线：理想仓库四项全绿
        for name, fn in checks:
            ok, detail = fn(repo)
            results.append(("自检基线：" + name, ok, detail))

        # 破坏 1：界面版本号不一致
        orig = _read(repo, "static/index.html")
        _write(repo, "static/index.html", orig.replace("v2.0.0", "v9.9.9"))
        ok, _ = check_version_sources(repo)
        results.append(("破坏①界面版本不一致被拦下", not ok, ["期望 FAIL"]))
        _write(repo, "static/index.html", orig)

        # 破坏 2：CHANGELOG 缺当前版本段
        orig = _read(repo, "CHANGELOG.md")
        _write(repo, "CHANGELOG.md", "# 更新记录\n\n## 1.0.0 — 2020\n\n- old\n")
        ok, _ = check_version_sources(repo)
        results.append(("破坏②CHANGELOG 段过期被拦下", not ok, ["期望 FAIL"]))
        _write(repo, "CHANGELOG.md", orig)

        # 破坏 3：门禁组被从回归里摘掉
        orig = _read(repo, "run_tests.py")
        _write(repo, "run_tests.py", orig.replace("test_gate.run()\n", ""))
        ok, _ = check_gate_suite(repo)
        results.append(("破坏③门禁组被摘除被拦下", not ok, ["期望 FAIL"]))
        _write(repo, "run_tests.py", orig)

        # 破坏 4：CLI 被注入删除 API
        orig = _read(repo, "cli.py")
        _write(repo, "cli.py", orig + "\nos.remove('x')\n")
        ok, _ = check_static_security(repo)
        results.append(("破坏④CLI 注入删除 API 被拦下", not ok, ["期望 FAIL"]))
        _write(repo, "cli.py", orig)

        # 破坏 5：README 写死过期组数
        orig = _read(repo, "README.md")
        _write(repo, "README.md", orig + "\n自动跑 16 组 607 项。\n")
        ok, _ = check_docs(repo)
        results.append(("破坏⑤README 过期组数被拦下", not ok, ["期望 FAIL"]))
        _write(repo, "README.md", orig)

        # 破坏 6：功能列表编号错乱
        _write(repo, "README.md", orig.replace("2. 预览", "4. 预览"))
        ok, _ = check_docs(repo)
        results.append(("破坏⑥功能编号错乱被拦下", not ok, ["期望 FAIL"]))
        _write(repo, "README.md", orig)

        # 破坏 6a：内置规则集缺少必需保护前缀 → C3 拒绝（防止静默退化）
        rs_orig = _read(repo, RULESET_PATH)
        data = json.loads(rs_orig)
        data["rules"] = [r for r in data["rules"] if r.get("segments") != ["local", "microsoft"]]
        _write(repo, RULESET_PATH, json.dumps(data, ensure_ascii=False))
        ok, _ = check_static_security(repo)
        results.append(("破坏⑥a规则集缺保护前缀被拦下", not ok, ["期望 FAIL"]))
        _write(repo, RULESET_PATH, rs_orig)

        # 破坏 6b：规则集加载器被注入网络/删除 → C3 拒绝
        rpy_orig = _read(repo, "core/ruleset.py")
        _write(repo, "core/ruleset.py", rpy_orig + "\nimport urllib.request\n")
        ok, _ = check_static_security(repo)
        results.append(("破坏⑥b规则集加载器注入网络被拦下", not ok, ["期望 FAIL"]))
        _write(repo, "core/ruleset.py", rpy_orig)

        # 破坏 6c：界面资源引入外部样式 → C8 拒绝（离线边界被破坏）
        css_orig = _read(repo, "static/style.css")
        _write(repo, "static/style.css", css_orig + "@import url(https://cdn.example/x.css);\n")
        ok, _ = check_static_assets(repo)
        results.append(("破坏⑥c静态资源引入外链被拦下", not ok, ["期望 FAIL"]))
        _write(repo, "static/style.css", css_orig)

        # 破坏 6d：主题块缺失 → C8 拒绝（配置/样式漂移）
        broken_css = css_orig.replace('[data-theme="hc"]', '[data-theme="hcX"]')
        _write(repo, "static/style.css", broken_css)
        ok, _ = check_static_assets(repo)
        results.append(("破坏⑥d主题块缺失被拦下", not ok, ["期望 FAIL"]))
        _write(repo, "static/style.css", css_orig)

        # 破坏 7：PLAN 文档缺失
        p = os.path.join(repo, "PLAN-2.5.md")
        os.rename(p, p + ".bak")
        ok, _ = check_docs(repo)
        results.append(("破坏⑦PLAN 缺失被拦下", not ok, ["期望 FAIL"]))
        os.rename(p + ".bak", p)

        # 破坏 8–11：发布清单（C7）
        mf = os.path.join(repo, "dist", "release.json")
        good_manifest = _read(repo, "dist/release.json")

        os.rename(mf, mf + ".bak")
        ok, _ = check_manifest(repo)
        results.append(("破坏⑧发布清单缺失被拦下", not ok, ["期望 FAIL"]))
        os.rename(mf + ".bak", mf)

        _write(repo, "dist/release.json", good_manifest.replace('"2.0.0"', '"0.0.0"', 1))
        ok, _ = check_manifest(repo)
        results.append(("破坏⑨清单版本不符被拦下", not ok, ["期望 FAIL"]))
        _write(repo, "dist/release.json", good_manifest)

        _write(repo, "dist/release.json", good_manifest.replace('"sha256": "', '"sha256": "dead'))
        ok, _ = check_manifest(repo)
        results.append(("破坏⑩产物哈希不符被拦下", not ok, ["期望 FAIL"]))
        _write(repo, "dist/release.json", good_manifest)

        _write(repo, "dist/release.json", '{"version": "2.0.0", "files": []}')
        ok, _ = check_manifest(repo)
        results.append(("破坏⑪主产物缺失被拦下", not ok, ["期望 FAIL"]))
        _write(repo, "dist/release.json", good_manifest)

    ok_all = all(ok for _, ok, _ in results)
    for name, ok, detail in results:
        print(
            "  [%s] %s%s"
            % (
                "OK" if ok else "FAIL",
                name,
                "" if ok else " → " + "; ".join(str(d) for d in detail),
            )
        )
    print(
        "\n门禁自检：%s（%d/%d）"
        % ("全部通过" if ok_all else "存在失败", sum(1 for _, ok, _ in results if ok), len(results))
    )
    return 0 if ok_all else 1


# ---------------- 入口 ----------------


def main():
    ap = argparse.ArgumentParser(description="AppData Cleaner 发版门禁")
    ap.add_argument("--no-regression", action="store_true", help="跳过 C6 全量回归")
    ap.add_argument("--no-smoke", action="store_true", help="跳过 C5 双形态产物检查")
    ap.add_argument(
        "--no-manifest", action="store_true", help="跳过 C7 发布清单检查（产物未构建时）"
    )
    ap.add_argument("--self-test", action="store_true", help="门禁自检（构造破坏副本）")
    ap.add_argument("--json", action="store_true", help="结构化输出报告")
    args = ap.parse_args()

    if args.self_test:
        return self_test()

    checks = [
        ("C1 版本一致性", check_version_sources),
        ("C2 门禁矩阵在册", check_gate_suite),
        ("C3 静态安全面", check_static_security),
        ("C4 文档同步", check_docs),
        ("C8 静态资源零外链", check_static_assets),
    ]
    if not args.no_smoke:
        checks.append(("C5 双形态产物", check_dual_smoke))
    if not args.no_manifest:
        checks.append(("C7 发布清单", check_manifest))
    if not args.no_regression:
        checks.append(("C6 全量回归", check_regression))

    report = {"version": _version(APP), "checks": []}
    for name, fn in checks:
        try:
            ok, detail = fn(APP)
        except Exception as e:  # 检查器自身异常也算阻断
            ok, detail = False, ["检查器异常：%s: %s" % (type(e).__name__, e)]
        report["checks"].append({"name": name, "ok": ok, "detail": detail})
        print("  [%s] %s" % ("OK" if ok else "FAIL", name))
        for line in detail:
            print("        " + str(line))

    report["ok"] = all(x["ok"] for x in report["checks"])
    log_dir = os.path.join(APP, "logs")
    if os.path.isdir(log_dir):
        with open(os.path.join(log_dir, "gate_report.json"), "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
    print(
        "\n发版门禁：%s（%d/%d 项）"
        % (
            "全部通过，允许发版" if report["ok"] else "存在阻断项，禁止发版",
            sum(1 for x in report["checks"] if x["ok"]),
            len(report["checks"]),
        )
    )
    if args.json:
        print(json.dumps(report, ensure_ascii=False))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    # 非中文区域的 Windows 控制台（如 CI 上的 cp1252）直接打印中文会 UnicodeEncodeError
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
