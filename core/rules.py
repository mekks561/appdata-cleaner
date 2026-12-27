# -*- coding: utf-8 -*-
"""路径规则库：判断一个路径是「安全缓存 / 疑似缓存 / 用户数据 / 系统保护」。

这是全项目唯一的判定入口。前端不再保存任何"哪些能删"的逻辑，
所有结论（level / deletable / note）都由这里给出。

2.6 起内置规则不再写在本文件里：规则数据在 `core/data/rules-builtin.json`，
由 `core/ruleset.py` 加载、校验并给出规则集版本与内容指纹；本文件保留
统一的前缀树匹配、四级分类、自定义规则优先级与 `classify()` 契约。

v1.1 的两处关键修正（数据化后语义不变）：
  1) 保护规则由「子串包含」改为「路径段精确匹配」。
     1.0 用 `"\\appdata\\local\\microsoft" in path`，会把 MicrosoftEdge、
     Microsoft VS Code 一起拦掉 —— 用户想清缓存却被告知"系统目录"。
  2) 缓存由「名字带 cache 就算安全」改为三级，且厂商根目录一律不给 safe。
     1.0 因 CACHE_HINTS 含 "\\nvidia"，把整个 Local\\NVIDIA（驱动包、NGX 模型）
     标成绿色"相对安全"，属于误导。
"""

import re

from . import ruleset as ruleset_mod
from .ruleset import Rule

LEVEL_SAFE = "safe"
LEVEL_SUSPECT = "suspect"
LEVEL_DATA = "data"
LEVEL_PROTECTED = "protected"

LEVEL_TEXT = {
    LEVEL_SAFE: "安全缓存",
    LEVEL_SUSPECT: "疑似缓存",
    LEVEL_DATA: "用户数据",
    LEVEL_PROTECTED: "系统/程序",
}

_DRIVE_RE = re.compile(r"^[a-z]:$")


# ---------------- 规则数据（2.6：来自内置规则集数据文件） ----------------

# 加载失败必须 fail-closed：静默降级为空表会让保护目录变成可删项。
_BUILTIN = ruleset_mod.load_builtin()

# 硬保护：只读展示，禁止删除。命中即 protected，任何更深的 safe 规则都不能覆盖。
PROTECTED_RULES = [r for r in _BUILTIN.rules if r.level == LEVEL_PROTECTED]
# 可清理规则：safe = 删了会由程序自动重建；suspect = 名字像缓存但需人工确认。
SOFT_RULES = [r for r in _BUILTIN.rules if r.level != LEVEL_PROTECTED]


# 目录名本身就是"临时/缓存"语义的段名（仅用于启发式降级判定，不等于安全）
SEG_TEMP = frozenset(
    (
        "temp",
        "tmp",
        "logs",
        "log",
        "crashpad",
        "crashdumps",
        "shadercache",
        "gpucache",
        "cache",
        "caches",
        "cache2",
    )
)


def _build_trie(rules_):
    """把规则编成前缀树：匹配从「某个路径段」开始逐段下钻，全是 dict 命中。

    1.1 用 _find 在每个候选规则上扫一遍路径，8.6 万个目录要跑 140 万次
    （实测占扫描总耗时约 18%）。树的深度就是规则长度，通常 2~3 层。
    """
    trie = {}
    for r in rules_:
        node = trie
        for seg in r.parts:
            node = node.setdefault(seg, {})
        node["$"] = r
    return trie


_SOFT_TRIE = _build_trie(SOFT_RULES)
_PROT_TRIE = _build_trie(PROTECTED_RULES)


# ---------------- 用户自定义规则（1.3 R3） ----------------
#
# 优先级语义（防呆是第一原则）：
#   1. 用户 protected > 一切 —— 用户说要保护的目录谁都不能删；
#   2. 内置 protected 永远不被用户 safe 覆盖 —— 不能用一条自定义规则
#      把 Microsoft\ 这类系统目录标成"安全缓存"；
#   3. 用户 safe/suspect > 内置 soft —— 用户对自己的目录有最终解释权。
_USER_PROT_TRIE = {}
_USER_SOFT_TRIE = {}
_USER_LOCK_HINT = "用户规则由 apply_user_rules() 原子替换，不要直接改这两个变量"


def _make_user_rule(item):
    parts = tuple(item["segments"])
    level = item["level"]
    note = item["note"]
    return Rule(
        parts,
        level,
        item.get("vendor") or "自定义",
        note,
        ruleset_mod.custom_rule_id(parts, level, note),
    )


def apply_user_rules(items):
    """注入用户自定义规则并重建前缀树（原子替换，扫描线程随时在查）。

    items 已经过 config.validate() 校验。返回注入条数。
    2.6：同时记录自定义规则内容指纹，供报告 ruleset 使用。
    """
    global _USER_PROT_TRIE, _USER_SOFT_TRIE
    prot, soft = [], []
    for it in items or []:
        r = _make_user_rule(it)
        (prot if r.level == LEVEL_PROTECTED else soft).append(r)
    new_prot = _build_trie(prot)
    new_soft = _build_trie(soft)
    _USER_PROT_TRIE = new_prot
    _USER_SOFT_TRIE = new_soft
    ruleset_mod.set_custom_rules(items)
    return len(prot) + len(soft)


def user_rule_count():
    """当前生效的自定义规则条数（用于 /api/info 与测试）。"""

    def count(trie):
        n = 0
        stack = [trie]
        while stack:
            node = stack.pop()
            for k, v in node.items():
                if k == "$":
                    n += 1
                else:
                    stack.append(v)
        return n

    return count(_USER_PROT_TRIE) + count(_USER_SOFT_TRIE)


# ---------------- 基础工具 ----------------


def path_parts(path):
    """拆成小写路径段，去掉盘符与长路径前缀。"""
    if not path:
        return []
    p = path.replace("/", "\\")
    if p.startswith("\\\\?\\"):
        p = p[4:]
    out = []
    for seg in p.split("\\"):
        seg = seg.strip().lower()
        if not seg or _DRIVE_RE.match(seg):
            continue
        out.append(seg)
    return out


def _walk_trie(trie, parts):
    """返回最具体的一条命中规则：结束位置最靠后 > 规则最长。

    只在「首段相同」的位置起跳，等价于原来 _find 的全偏移扫描，
    但每次比较都是 dict 查找而不是切片建元组。
    """
    best = None
    best_key = None
    n = len(parts)
    for i in range(n):
        node = trie.get(parts[i])
        if not node:
            continue
        j = i
        while True:
            hit = node.get("$")
            if hit is not None:
                key = (j + 1, j + 1 - i)
                if best_key is None or key > best_key:
                    best, best_key = hit, key
            j += 1
            if j >= n:
                break
            node = node.get(parts[j])
            if not node:
                break
    return best


def _find(parts, rule_parts):
    """保留的兼容实现：规则必须逐段完全相等地出现在路径中。"""
    n = len(rule_parts)
    if n == 0 or len(parts) < n:
        return -1
    for i in range(len(parts) - n + 1):
        if tuple(parts[i : i + n]) == rule_parts:
            return i
    return -1


def is_protected(path):
    """保护判定：段级精确匹配。命中即不可删除。"""
    return _walk_trie(_PROT_TRIE, path_parts(path)) is not None


def _pick_soft(parts):
    """在软规则里选最具体的一条：匹配结束位置最靠后 > 规则最长 > 先定义。"""
    return _walk_trie(_SOFT_TRIE, parts)


def classify(path):
    """返回 {level, deletable, vendor, note, rule, ruleId, custom}。

    level: safe / suspect / data / protected
    custom: True 表示由用户自定义规则命中（UI 要显示来源标记）
    ruleId: 命中规则的稳定标识（内置=数据文件 id，自定义=custom:xxxxxxxx，
            启发式=heuristic:<段名>，未命中=""）
    """
    parts = path_parts(path)

    # 1) 用户 protected 最高优先
    hit = _walk_trie(_USER_PROT_TRIE, parts)
    if hit is not None:
        return {
            "level": LEVEL_PROTECTED,
            "deletable": False,
            "vendor": hit.vendor,
            "note": hit.note + "（自定义规则）",
            "rule": hit.key,
            "ruleId": hit.id,
            "custom": True,
        }

    # 2) 内置 protected —— 用户 safe 不能覆盖这里
    hit = _walk_trie(_PROT_TRIE, parts)
    if hit is not None:
        return {
            "level": LEVEL_PROTECTED,
            "deletable": False,
            "vendor": hit.vendor,
            "note": hit.note,
            "rule": hit.key,
            "ruleId": hit.id,
            "custom": False,
        }

    # 3) 用户 safe/suspect 覆盖内置 soft
    hit = _walk_trie(_USER_SOFT_TRIE, parts)
    if hit is not None:
        return {
            "level": hit.level,
            "deletable": True,
            "vendor": hit.vendor,
            "note": hit.note + "（自定义规则）",
            "rule": hit.key,
            "ruleId": hit.id,
            "custom": True,
        }

    # 4) 内置 soft 规则
    hit = _walk_trie(_SOFT_TRIE, parts)
    if hit is not None:
        return {
            "level": hit.level,
            "deletable": True,
            "vendor": hit.vendor,
            "note": hit.note,
            "rule": hit.key,
            "ruleId": hit.id,
            "custom": False,
        }

    # 启发式降级：名字像缓存，但不在已知清单内 —— 只给「疑似」，绝不给「安全」
    for seg in parts:
        if seg in SEG_TEMP or "cache" in seg:
            return {
                "level": LEVEL_SUSPECT,
                "deletable": True,
                "vendor": "",
                "note": "目录名像缓存，但不在已知安全清单内，删除前请确认所属程序",
                "rule": "heuristic:" + seg,
                "ruleId": "heuristic:" + seg,
                "custom": False,
            }

    return {
        "level": LEVEL_DATA,
        "deletable": True,
        "vendor": "",
        "note": "",
        "rule": "",
        "ruleId": "",
        "custom": False,
    }


def categorize(path):
    """兼容旧调用：只返回 level 字符串。"""
    return classify(path)["level"]


def rule_source(info):
    """把 classify() 结果归成规则来源：builtin / custom / heuristic / none。

    预演报告与清理确认预览共用这一个口径，避免两处各写一套判断。
    """
    if info.get("custom"):
        return "custom"
    rule = info.get("rule") or ""
    if not rule:
        return "none"
    if rule.startswith("heuristic:"):
        return "heuristic"
    return "builtin"


def level_text(level):
    return LEVEL_TEXT.get(level, "未知")
