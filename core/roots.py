# -*- coding: utf-8 -*-
"""多根目录注册表（v1.9，v2.4 起支持跨盘根）：根路径校验单点。

边界：
  · home 内根 —— 沿用 1.9 规则（必须落在 user home 内）；
  · home 外根 —— v2.4 新增，仅限本机固定磁盘，并需通过系统目录、
    其它用户目录、盘符根等黑名单（见 PLAN-2.4 §3.2）。
本模块只做字符串规范化 + 盘型查询（GetDriveTypeW，只读）+ os.path.isdir
存在性检查，不递归、不写文件、不执行任何命令。

注册表是 UX 便利（下拉一键切换），不是新的安全闸门 —— /api/scan
仍放行任意 home 内路径，home 外则仅放行已登记根；旧客户端/CLI/测试不受影响。
"""

import os
import re

MAX_ROOTS = 8
MAX_PATH_LEN = 512
MAX_LABEL_LEN = 32

# GetDriveTypeW 返回值（只关心本版允许的固定磁盘）
DRIVE_FIXED = 3

# 系统保护目录段（小写精确匹配），避免把系统目录登记成扫描根
FORBIDDEN_SEGS = frozenset(
    (
        "windows",
        "program files",
        "program files (x86)",
        "programdata",
        "system volume information",
        "$recycle.bin",
        "system32",
        "syswow64",
        "boot",
        "perflogs",
        "recovery",
        "windowsapps",
    )
)

_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")


def default_root(home):
    """内置默认根，恒存在、不可删，不写进 config.roots。"""
    return os.path.join(home, "AppData")


def norm(path):
    """规范化绝对路径；非法输入返回 None。"""
    if not isinstance(path, str) or not path.strip() or len(path) > MAX_PATH_LEN:
        return None
    p = path.strip()
    if p.startswith("\\\\") or p.startswith("//"):
        return None  # UNC / 网络路径一律拒绝
    if ".." in p.replace("/", "\\").split("\\"):
        return None  # 不接受任何穿越段（规范化也挡不住语义歧义）
    try:
        return os.path.normpath(os.path.abspath(p))
    except Exception:
        return None


def clean_label(label, path):
    """label 纯文本：去控制字符、限长；缺省取目录名。"""
    if isinstance(label, str) and label.strip():
        s = _CONTROL_RE.sub("", label.strip())[:MAX_LABEL_LEN]
        if s:
            return s
    return os.path.basename(path) or path


def _is_nested(a, b):
    """a 与 b 相等或互为父子目录（大小写不敏感）。"""
    a, b = a.lower().rstrip("\\/"), b.lower().rstrip("\\/")
    return a == b or a.startswith(b + "\\") or b.startswith(a + "\\")


def _drive_type(path):
    """盘类型（Windows GetDriveTypeW，只读）；取不到返回 -1（fail-closed）。"""
    try:
        import ctypes

        drive = os.path.splitdrive(os.path.abspath(path))[0]
        if not drive:
            return -1
        return int(ctypes.windll.kernel32.GetDriveTypeW(drive + "\\"))
    except Exception:
        return -1


def _is_other_user_area(home_n, p):
    """p 是否落在当前用户 home 的同级区域（如 C:\\Users 下别的账号）。"""
    parent = os.path.dirname(home_n.rstrip("\\/"))
    if not parent or parent.lower().rstrip("\\/") == home_n.lower().rstrip("\\/"):
        return False
    return _inside(parent, p) and not _inside(home_n, p)


def validate_item(path, home, existing, label=None, drive_type=None):
    """校验一个待登记根。返回 (item dict, error)；成功时 error 为 None。

    existing: 已登记根（含内置默认根）的路径列表，用于重复/嵌套检查。
    drive_type: 仅测试注入用；缺省走真实 GetDriveTypeW。
    """
    p = norm(path)
    if p is None:
        return None, "路径必须是 %d 字符以内的绝对本地路径，且不含 .. 与 UNC" % MAX_PATH_LEN
    if not os.path.isabs(p):
        return None, "必须是绝对路径"
    drive, tail = os.path.splitdrive(p)
    if not drive or not tail.strip("\\/"):
        return None, "不能是盘符根目录"
    home_n = norm(home)
    if home_n is None:
        return None, "当前用户目录无效，无法校验扫描根"
    if p.lower().rstrip("\\/") == home_n.lower().rstrip("\\/"):
        return None, "不能把整个用户目录登记为扫描根"
    if not _inside(home_n, p):
        # v2.4：home 外的根只允许本机固定磁盘，且不得进入其它用户目录。
        dt = (drive_type or _drive_type)(p)
        if dt != DRIVE_FIXED:
            return None, "只能登记本机固定磁盘上的目录（不支持网络盘/可移动盘/光驱）"
        if _is_other_user_area(home_n, p):
            return None, "不能登记其它用户目录"
    segs = [s.lower() for s in p.replace("/", "\\").split("\\") if s]
    if any(s in FORBIDDEN_SEGS for s in segs):
        return None, "系统保护目录不能登记为扫描根"
    for key in ("WINDIR", "SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramData"):
        sysdir = os.environ.get(key)
        if sysdir and _inside(sysdir, p):
            return None, "系统保护目录不能登记为扫描根"
    if not os.path.isdir(p):
        return None, "目录不存在或不可访问"
    for old in existing or []:
        old_n = norm(old)
        if old_n and _is_nested(p, old_n):
            return None, "与已有扫描根重复或相互嵌套"
    return {"path": p, "label": clean_label(label, p)}, None


def _inside(root, path):
    """path 是否落在 root 内（含自身）；与 fsutil.inside 同语义，避免反向依赖。"""
    if not root or not path:
        return False
    r = root.lower().rstrip("\\/") + "\\"
    p = os.path.abspath(path).lower()
    return p == root.lower().rstrip("\\/") or (p + "\\").startswith(r)


def scan_allowed(path, home, registered):
    """扫描根放行判定（/api/scan 与 CLI 共用的唯一口径）。

    home 内任意路径（既有行为），或任一已登记根（含其子目录）。
    只做路径比较，零 IO、零执行。
    """
    p = norm(path)
    home_n = norm(home)
    if p is None or home_n is None:
        return False
    if _inside(home_n, p):
        return True
    for old in registered or []:
        rp = norm(old)
        if rp and _inside(rp, p):
            return True
    return False


def validate_list(raw, home):
    """校验整份根列表（config._validate_roots 调用点）。

    缺字段/None → 空表（合法，表示只有内置默认根）；
    逐条丢弃非法项并报告，与 rules 的降级语义一致。
    """
    if raw is None:
        return [], []
    if not isinstance(raw, list):
        return [], ["roots 必须是数组"]
    if len(raw) > MAX_ROOTS:
        return [], ["扫描根最多 %d 个" % MAX_ROOTS]
    out, errors, seen = [], [], [default_root(home)]
    for i, item in enumerate(raw):
        if not isinstance(item, dict):
            errors.append("roots[%d]：必须是对象" % i)
            continue
        r, err = validate_item(item.get("path"), home, seen, item.get("label"))
        if err:
            errors.append("roots[%d]：%s" % (i, err))
            continue
        seen.append(r["path"])
        out.append(r)
    return out, errors
