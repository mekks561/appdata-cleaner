# -*- coding: utf-8 -*-
"""内置规则集（2.6）：规则数据化后的加载、校验与内容指纹。

分工：
  · 本模块只把数据文件变成 `Rule` 对象并给出身份（id / version / hash）；
  · 路径匹配、四级分类、优先级与删除判定全部留在 rules.py，本模块不参与；
  · 零删除面、零网络、零写盘：只读随程序分发的 JSON，运行时不缓存到磁盘。

为什么 fail-closed：内置规则集损坏时若静默降级为空表，保护目录会变成
「用户数据」甚至可删项 —— 这是安全退化。因此解析失败一律抛 RulesetError，
由入口（server.py）拒绝启动，而不是继续跑。
"""

import hashlib
import json
import os
import re
import sys
import time

from .config import MAX_RULES, MAX_SEGMENTS, SEG_RE

FORMAT = "appdata-cleaner-ruleset"
FORMAT_VERSION = 1
BUILTIN_PATH = os.path.join("core", "data", "rules-builtin.json")

LEVELS = ("safe", "suspect", "protected")
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")

# 安全下限：防止数据文件被替换成空表/残缺表后静默退化
MIN_PROTECTED = 5
MIN_SOFT = 15
REQUIRED_PROTECTED = (
    ("local", "microsoft"),
    ("roaming", "microsoft"),
    ("locallow", "microsoft"),
    ("local", "programs"),
    ("local", "packages"),
    ("local", "connecteddevicesplatform"),
)


class RulesetError(ValueError):
    """内置规则集不可用（读取/格式/语义校验失败）。调用方必须 fail-closed。"""


class Rule(object):
    """一条规则：路径段序列 + 级别 + 厂商 + 说明 + 稳定 id。"""

    __slots__ = ("parts", "level", "vendor", "note", "id")

    def __init__(self, parts, level, vendor="", note="", rule_id=""):
        self.parts = tuple(p.lower() for p in parts)
        self.level = level
        self.vendor = vendor
        self.note = note
        self.id = rule_id

    @property
    def key(self):
        return "/".join(self.parts)

    def __repr__(self):
        return "Rule(%s, %s)" % (self.key, self.level)


class Ruleset(object):
    """一份已校验的规则集：条目 + 语义版本 + 内容指纹。"""

    __slots__ = ("id", "version", "updated_at", "hash", "rules", "path")

    def __init__(self, rule_id, version, updated_at, digest, rules, path):
        self.id = rule_id
        self.version = version
        self.updated_at = updated_at
        self.hash = digest
        self.rules = rules
        self.path = path


_BUILTIN = None
_CUSTOM = {
    "hash": None,  # 首次使用时按空表计算
    "count": 0,
    "updatedAt": "",
}


# ---------------- 路径与指纹 ----------------


def default_path():
    """数据文件位置：源码形态取仓库根，冻结形态取解压目录（只读资源）。"""
    base = getattr(sys, "_MEIPASS", None) or os.path.dirname(
        os.path.dirname(os.path.abspath(__file__))
    )
    return os.path.join(base, BUILTIN_PATH)


def _canonical(entries):
    """规范化规则内容：只保留参与判定的字段，按路径段排序后序列化。

    version / updatedAt / 文件排版都不进指纹 —— 内容相同必须指纹相同。
    """
    items = [
        {
            "id": e["id"],
            "segments": list(e["segments"]),
            "level": e["level"],
            "vendor": e["vendor"],
            "note": e["note"],
        }
        for e in entries
    ]
    items.sort(key=lambda e: (tuple(e["segments"]), e["id"]))
    return json.dumps(items, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def content_hash(entries):
    raw = _canonical(entries or [])
    return "sha256:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()


def combined_hash(builtin_hash, custom_hash):
    raw = "builtin=%s;custom=%s" % (builtin_hash or "", custom_hash or "")
    return "sha256:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()


def short_hash(digest):
    """报告/界面用的短指纹（前 8 位）。"""
    s = (digest or "").split("sha256:")[-1]
    return s[:8]


# ---------------- 自定义规则指纹 ----------------


def custom_rule_id(segments, level, note):
    """自定义规则没有配置文件 id，用内容派生稳定标识（不写回 config）。"""
    raw = json.dumps(
        {"segments": list(segments), "level": level, "note": note},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return "custom:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8]


def set_custom_rules(items, updated_at=None):
    """记录当前生效的自定义规则指纹（rules.apply_user_rules 调用）。"""
    entries = []
    for it in items or ():
        if not isinstance(it, dict):
            continue
        segs = [str(s).strip().lower() for s in (it.get("segments") or ())]
        level = it.get("level") or ""
        note = (it.get("note") or "").strip()
        entries.append(
            {
                "id": custom_rule_id(segs, level, note),
                "segments": segs,
                "level": level,
                "vendor": (it.get("vendor") or "").strip(),
                "note": note,
            }
        )
    _CUSTOM["hash"] = content_hash(entries)
    _CUSTOM["count"] = len(entries)
    _CUSTOM["updatedAt"] = updated_at or time.strftime("%Y-%m-%d %H:%M:%S")
    return len(entries)


# ---------------- 内置规则集加载 ----------------


def _fail(path, msg):
    raise RulesetError("内置规则集 %s：%s" % (path, msg))


def _validate_entry(path, i, raw):
    where = "第 %d 条" % (i + 1)
    if not isinstance(raw, dict):
        _fail(path, "%s必须是对象" % where)
    rid = raw.get("id")
    if not isinstance(rid, str) or not ID_RE.match(rid):
        _fail(path, "%s的 id 非法（小写字母/数字/短横线，≤40 字符）" % where)
    segs = raw.get("segments")
    if not isinstance(segs, list) or not segs:
        _fail(path, "%s的 segments 不能为空" % where)
    if len(segs) > MAX_SEGMENTS:
        _fail(path, "%s的 segments 最多 %d 段" % (where, MAX_SEGMENTS))
    clean = []
    for s in segs:
        if not isinstance(s, str):
            _fail(path, "%s的 segments 含非字符串" % where)
        seg = s.strip().lower()
        if seg != s or not seg or seg == ".." or not SEG_RE.match(seg):
            _fail(path, "%s的路径段 %r 非法" % (where, s))
        clean.append(seg)
    level = raw.get("level")
    if level not in LEVELS:
        _fail(path, "%s的 level 必须是 safe / suspect / protected" % where)
    note = raw.get("note")
    if not isinstance(note, str) or not note.strip():
        _fail(path, "%s的 note（说明）必填" % where)
    vendor = raw.get("vendor")
    if not isinstance(vendor, str):
        _fail(path, "%s的 vendor 必须是字符串" % where)
    return {
        "id": rid,
        "segments": clean,
        "level": level,
        "vendor": vendor.strip(),
        "note": note.strip(),
    }


def parse(raw, path="<memory>"):
    """校验整份规则集并返回 Ruleset。任何不一致都抛 RulesetError。"""
    if not isinstance(raw, dict):
        _fail(path, "必须是 JSON 对象")
    if raw.get("format") != FORMAT:
        _fail(path, "format 必须是 %r" % FORMAT)
    version = raw.get("version")
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        _fail(path, "version 必须是 ≥1 的整数")
    rid = raw.get("id")
    if not isinstance(rid, str) or not ID_RE.match(rid):
        _fail(path, "id 非法（小写字母/数字/短横线，≤40 字符）")
    updated_at = raw.get("updatedAt")
    if not isinstance(updated_at, str) or not updated_at.strip():
        _fail(path, "updatedAt 必填（规则集发布日期）")
    rules = raw.get("rules")
    if not isinstance(rules, list) or not rules:
        _fail(path, "rules 必须是非空数组")
    if len(rules) > MAX_RULES:
        _fail(path, "规则条数超过上限 %d" % MAX_RULES)

    entries = [_validate_entry(path, i, r) for i, r in enumerate(rules)]

    seen_id = set()
    seen_seg = {}
    for e in entries:
        if e["id"] in seen_id:
            _fail(path, "id 重复：%s" % e["id"])
        seen_id.add(e["id"])
        key = tuple(e["segments"])
        if key in seen_seg:
            _fail(path, "路径段重复：%s（同一段不能出现两条规则）" % "/".join(key))
        seen_seg[key] = e["level"]

    prot = [tuple(e["segments"]) for e in entries if e["level"] == "protected"]
    soft = [e for e in entries if e["level"] != "protected"]
    for need in REQUIRED_PROTECTED:
        if need not in prot:
            _fail(path, "缺少必需的保护规则：%s" % "/".join(need))
    if len(prot) < MIN_PROTECTED:
        _fail(path, "保护规则仅 %d 条，低于安全下限 %d" % (len(prot), MIN_PROTECTED))
    if len(soft) < MIN_SOFT:
        _fail(path, "可清理规则仅 %d 条，低于安全下限 %d" % (len(soft), MIN_SOFT))

    objs = [Rule(e["segments"], e["level"], e["vendor"], e["note"], e["id"]) for e in entries]
    return Ruleset(rid, version, updated_at.strip(), content_hash(entries), objs, path)


def load_builtin(path=None):
    """读取并校验内置规则集。path 省略时使用分发路径并缓存结果。"""
    global _BUILTIN
    explicit = path is not None
    if not explicit and _BUILTIN is not None:
        return _BUILTIN
    p = path or default_path()
    try:
        with open(p, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except OSError as ex:
        raise RulesetError("内置规则集无法读取：%s（%s）" % (p, ex))
    except ValueError as ex:
        raise RulesetError("内置规则集不是合法 JSON：%s（%s）" % (p, ex))
    rs = parse(raw, p)
    if not explicit:
        _BUILTIN = rs
    return rs


# ---------------- 对外身份 ----------------


def info():
    """报告 / 接口共用的 ruleset 块（只读、可缓存、不落盘）。"""
    rs = load_builtin()
    if _CUSTOM["hash"] is None:
        _CUSTOM["hash"] = content_hash([])
    return {
        "id": rs.id,
        "version": rs.version,
        "hash": combined_hash(rs.hash, _CUSTOM["hash"]),
        "updatedAt": rs.updated_at,
        "builtin": {
            "id": rs.id,
            "version": rs.version,
            "hash": rs.hash,
            "ruleCount": len(rs.rules),
        },
        "custom": {
            "hash": _CUSTOM["hash"],
            "ruleCount": _CUSTOM["count"],
            "updatedAt": _CUSTOM["updatedAt"],
        },
    }
