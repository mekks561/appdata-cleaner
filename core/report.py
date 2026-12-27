# -*- coding: utf-8 -*-
"""清理前预演报告（2.5）：只读组装 + CSV 序列化。

铁律：本模块是纯展示层。
  · 不读写扫描结果以外的文件，不删除/移动任何东西，不签发令牌；
  · 判定一律复用 rules.classify() 这个唯一入口；
  · 体积与候选由调用方（server）从扫描结果枚举后传入，本模块不自己扫盘。

报告只回答四个问题：命中什么规则、风险等级、多大、计划怎么处理（是否走回收站），
外加 2.6 的 `ruleset`：这份结论是按哪一版规则集、哪个内容指纹算出来的。
真正执行仍走 /api/preview 的一次性令牌 + /api/exec，报告不能替代确认。
"""

import os
import time

from . import rules, ruleset
from .fsutil import inside, key

FORMAT = "appdata-cleaner-rehearsal"
FORMAT_VERSION = 1

MODES = ("recycle", "move", "permanent")
MAX_SELECTION = 200  # 选中态最多条数（与清理确认预览同量级）
MAX_ROWS = 500  # 整份预演最多展示行数

STALE_SECONDS = 7 * 86400

_ACTION_TEXT = {
    "recycle": "移入回收站（可从回收站还原）",
    "move": "移动到目标文件夹（可撤销）",
    "permanent": "永久删除（不可恢复，需确认词）",
    "skip": "不执行（受保护或越界）",
}

_SOURCE_TEXT = {
    "builtin": "内置",
    "custom": "自定义",
    "heuristic": "启发式",
    "none": "未命中",
}

_CSV_HEAD = [
    "路径",
    "名称",
    "体积(字节)",
    "体积(可读)",
    "风险等级",
    "命中规则",
    "规则来源",
    "厂商",
    "是否可删",
    "处理方式",
    "是否走回收站",
    "说明",
    "阻断原因",
]


def _fmt_size(n):
    if n is None:
        return ""
    n = float(n)
    for unit, div in (("GB", 1024**3), ("MB", 1024**2), ("KB", 1024)):
        if n >= div:
            return "%.1f %s" % (n / div, unit)
    return "%d B" % int(n)


def _as_size(v):
    """只接受非负整数；其余（None/浮点/字符串/布尔）一律视为未知。"""
    if isinstance(v, bool) or not isinstance(v, int) or v < 0:
        return None
    return v


def _trunc_block(result, name):
    t = (result.get("truncated") or {}).get(name) or {}
    return {
        "shown": int(t.get("shown") or 0),
        "total": int(t.get("total") or 0),
        "truncated": bool(t.get("truncated")),
    }


def _scan_block(result, now):
    epoch = result.get("scannedAtEpoch")
    age = None
    stale = False
    if isinstance(epoch, int) and not isinstance(epoch, bool) and epoch > 0:
        age = max(0, int(now - epoch))
        stale = age > STALE_SECONDS
    inc = result.get("incremental") or {}
    return {
        "root": result.get("root") or "",
        "scannedAt": result.get("scannedAt") or "",
        "scannedAtEpoch": epoch if isinstance(epoch, int) else 0,
        "ageSeconds": age,
        "stale": stale,
        "incremental": {
            "used": bool(inc.get("used")),
            "approx": bool(inc.get("approx")),
            "snapshotAt": inc.get("snapshotAt") or "",
        },
        "truncated": {
            "hot": _trunc_block(result, "hot"),
            "big": _trunc_block(result, "big"),
        },
    }


def _row(item, mode, root):
    path = item.get("path") or ""
    size = _as_size(item.get("size"))
    info = rules.classify(path)
    outside = not inside(root, path)
    blocked = outside or info["level"] == rules.LEVEL_PROTECTED
    if outside:
        reason = "路径不在扫描目录内"
    elif info["level"] == rules.LEVEL_PROTECTED:
        reason = "系统/程序数据，禁止删除"
    else:
        reason = ""
    action = "skip" if blocked else mode
    return {
        "path": path,
        "name": item.get("name") or (os.path.basename(path.rstrip("\\/")) or path),
        "size": size,
        "sizeKnown": size is not None,
        "level": info["level"],
        "levelText": rules.LEVEL_TEXT.get(info["level"], "未知"),
        "rule": info.get("rule") or "",
        "ruleId": info.get("ruleId") or "",
        "ruleSource": rules.rule_source(info),
        "vendor": info.get("vendor") or "",
        "note": info.get("note") or "",
        "blocked": blocked,
        "reason": reason,
        "action": action,
        "actionText": _ACTION_TEXT.get(action, action),
        "trash": bool(mode == "recycle" and not blocked),
    }


def build_report(
    result,
    items,
    mode="recycle",
    root="",
    app_version="",
    scope="scan",
    max_rows=MAX_ROWS,
    generated_at=None,
    ruleset_info=None,
):
    """组装预演报告。result 为扫描结果（只读），items 为 [{path,size}]。

    不读盘、不写盘、不执行；重复调用结果一致（除非扫描结果/规则变化）。
    ruleset_info 由调用方传入同一份身份快照；缺省时现取当前生效规则集。
    """
    if mode not in MODES:
        mode = "recycle"
    now = time.time()
    generated = generated_at or time.strftime("%Y-%m-%d %H:%M:%S")

    seen = set()
    rows = []
    for it in items or ():
        p = it.get("path") or ""
        k = key(p)
        if not k or k in seen:
            continue
        seen.add(k)
        rows.append(_row(it, mode, root))

    # 体积降序、未知体积置后；同体积按路径升序，保证导出稳定
    rows.sort(key=lambda r: (-(r["size"] if r["size"] is not None else -1), r["path"].lower()))
    total_rows = len(rows)
    try:
        limit = max(1, int(max_rows))
    except (TypeError, ValueError):
        limit = MAX_ROWS
    shown = rows[:limit]

    by_level = {}
    for lv in (rules.LEVEL_SAFE, rules.LEVEL_SUSPECT, rules.LEVEL_DATA, rules.LEVEL_PROTECTED):
        by_level[lv] = {"count": 0, "bytes": 0}
    total_bytes = 0
    deletable_count = 0
    deletable_bytes = 0
    blocked_count = 0
    trash_count = 0
    trash_bytes = 0
    unknown = 0

    for r in shown:
        g = by_level[r["level"]]
        g["count"] += 1
        if r["size"] is not None:
            total_bytes += r["size"]
            g["bytes"] += r["size"]
        else:
            unknown += 1
        if r["blocked"]:
            blocked_count += 1
        else:
            deletable_count += 1
            if r["size"] is not None:
                deletable_bytes += r["size"]
        if r["trash"] and r["size"] is not None:
            trash_count += 1
            trash_bytes += r["size"]

    scan = _scan_block(result, now)
    warnings = []
    if scan["stale"]:
        warnings.append("扫描结果已超过 7 天，预演可能与磁盘现状不符，建议重新扫描")
    if scan["incremental"]["used"]:
        warnings.append("本次扫描为增量结果，部分体积为快照近似值")
    if unknown:
        warnings.append("%d 项体积未知，未计入合计" % unknown)
    if total_rows > len(shown):
        warnings.append("候选共 %d 项，超过上限，仅展示前 %d 项" % (total_rows, len(shown)))
    if not shown:
        warnings.append("未选择任何项目" if scope == "selection" else "当前扫描结果没有候选项目")

    return {
        "format": FORMAT,
        "formatVersion": FORMAT_VERSION,
        "appVersion": app_version,
        "generatedAt": generated,
        "mode": mode,
        "scope": scope,
        "ruleset": ruleset_info if isinstance(ruleset_info, dict) else ruleset.info(),
        "rules": {"customCount": rules.user_rule_count()},
        "scan": scan,
        "summary": {
            "count": len(shown),
            "totalBytes": total_bytes,
            "sizeUnknownCount": unknown,
            "deletableCount": deletable_count,
            "deletableBytes": deletable_bytes,
            "blockedCount": blocked_count,
            "trashCount": trash_count,
            "trashBytes": trash_bytes,
            "byLevel": by_level,
        },
        "rows": shown,
        "truncated": {
            "shown": len(shown),
            "total": total_rows,
            "truncated": total_rows > len(shown),
        },
        "warnings": warnings,
    }


def _cell(v):
    """CSV 单元格：防表格注入 + RFC 4180 转义。"""
    s = "" if v is None else str(v)
    if s[:1] in ("=", "+", "-", "@") or s.startswith(("\t", "\r")):
        s = "'" + s
    if any(ch in s for ch in (",", '"', "\r", "\n")):
        s = '"' + s.replace('"', '""') + '"'
    return s


def to_csv(report):
    """把报告行序列化成 CSV 文本（UTF-8 BOM，CRLF，13 列固定顺序）。"""
    lines = [",".join(_CSV_HEAD)]
    for r in report.get("rows") or ():
        lines.append(
            ",".join(
                _cell(v)
                for v in (
                    r.get("path"),
                    r.get("name"),
                    r.get("size"),
                    _fmt_size(r.get("size")),
                    r.get("levelText"),
                    r.get("rule"),
                    _SOURCE_TEXT.get(r.get("ruleSource"), r.get("ruleSource")),
                    r.get("vendor"),
                    "是" if not r.get("blocked") else "否",
                    r.get("actionText"),
                    "是" if r.get("trash") else "否",
                    r.get("note"),
                    r.get("reason"),
                )
            )
        )
    return "\ufeff" + "\r\n".join(lines)
