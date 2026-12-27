# -*- coding: utf-8 -*-
"""2.6 内置规则集数据化：数据文件、加载校验、内容指纹与 fail-closed。

分层：
  单元 —— ruleset.parse/load_builtin 的 schema 与安全下限矩阵（不写盘、不起服务）；
  指纹 —— 内容相同指纹相同、内容变化指纹变化、自定义规则指纹可回滚；
  等价 —— 每条规则自我分类命中自身 id/level（数据搬家的静默漂移会被抓住）；
  静态 —— 加载器零删除/零网络/零写盘，server 入口对 RulesetError 拒绝启动。
"""

import json
import os
import re
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import report, rules, ruleset  # noqa: E402
from tests.common import Checker  # noqa: E402

# 内置保护必须覆盖的前缀（与 ruleset.REQUIRED_PROTECTED 同口径，独立列一份防自证）
REQUIRED = (
    "local/microsoft",
    "roaming/microsoft",
    "locallow/microsoft",
    "local/programs",
    "local/packages",
    "local/connecteddevicesplatform",
)

U = os.path.join(os.path.expanduser("~"), "AppData")
HASH_RE = re.compile(r"^sha256:[0-9a-f]{64}$")


def _entry(i, segs, level, note="测试说明", vendor=""):
    return {"id": "r%d" % i, "segments": segs, "level": level, "vendor": vendor, "note": note}


def _pkg(rules_):
    return {
        "format": ruleset.FORMAT,
        "version": 1,
        "id": "builtin",
        "updatedAt": "2026-12-23",
        "rules": rules_,
    }


def _good_rules():
    out = []
    for i, seg in enumerate(REQUIRED):
        out.append(_entry(i, seg.split("/"), "protected"))
    for i in range(ruleset.MIN_SOFT):
        out.append(_entry(100 + i, ["local", "fake%d" % i], "safe"))
    return out


def _raises(fn, *a, **kw):
    try:
        fn(*a, **kw)
    except ruleset.RulesetError:
        return True
    return False


# ---------------- 单元：数据文件与身份 ----------------


def test_builtin_data(c):
    rs = ruleset.load_builtin()
    c.ok("数据文件存在", os.path.isfile(ruleset.default_path()), ruleset.default_path())
    c.eq("规则集 format", ruleset.FORMAT, "appdata-cleaner-ruleset")
    c.eq("规则集 id", rs.id, "builtin")
    c.ok("规则集 version 为正整数", isinstance(rs.version, int) and rs.version >= 1, rs.version)
    c.ok("内容指纹格式", bool(HASH_RE.match(rs.hash)), rs.hash)
    c.ok("规则条数 ≥ 保护下限+可清理下限", len(rs.rules) >= 20, len(rs.rules))

    ids = [r.id for r in rs.rules]
    c.eq("规则 id 全局唯一", len(ids), len(set(ids)))
    c.ok("所有规则都有 id", all(ids), ids)
    c.ok("级别均在枚举内", all(r.level in ruleset.LEVELS for r in rs.rules), "level")
    c.ok(
        "规则条数不低于下限合计",
        len(rs.rules) >= ruleset.MIN_PROTECTED + ruleset.MIN_SOFT,
        len(rs.rules),
    )

    with open(ruleset.default_path(), encoding="utf-8") as f:
        raw = json.load(f)
    c.eq("数据文件 format", raw.get("format"), ruleset.FORMAT)
    c.eq("数据文件版本与加载一致", raw.get("version"), rs.version)
    c.ok("数据文件条数与加载一致", len(raw.get("rules") or []) == len(rs.rules))

    prot = [r for r in rs.rules if r.level == "protected"]
    soft = [r for r in rs.rules if r.level != "protected"]
    c.ok("保护规则不低于下限", len(prot) >= ruleset.MIN_PROTECTED, len(prot))
    c.ok("可清理规则不低于下限", len(soft) >= ruleset.MIN_SOFT, len(soft))
    for need in REQUIRED:
        c.ok(
            "保护前缀覆盖 %s" % need,
            any(r.key == need and r.level == "protected" for r in rs.rules),
        )


def test_data_driven_source(c):
    src = open(rules.__file__, encoding="utf-8").read()
    c.ok(
        "rules.py 不再内联规则字面量",
        '("local", "temp")' not in src and '("roaming", "tencent")' not in src,
    )
    c.ok("rules.py 不再定义 Rule 类", "class Rule(" not in src)
    c.ok("rules.py 从 ruleset 导入 Rule", "from .ruleset import Rule" in src)
    rs = ruleset.load_builtin()
    c.eq(
        "PROTECTED_RULES 来自数据文件",
        [r.id for r in rules.PROTECTED_RULES],
        [r.id for r in rs.rules if r.level == "protected"],
    )
    c.eq(
        "SOFT_RULES 来自数据文件",
        [r.id for r in rules.SOFT_RULES],
        [r.id for r in rs.rules if r.level != "protected"],
    )


def test_equivalence(c):
    """每条规则对自身路径必须命中自己：id/level/rule 三者一致。"""
    for r in ruleset.load_builtin().rules:
        path = os.path.join(U, *[p.capitalize() for p in r.parts])
        info = rules.classify(path)
        c.eq("规则 %s 自我命中 id" % r.id, info.get("ruleId"), r.id)
        c.eq("规则 %s 自我命中 level" % r.id, info["level"], r.level)
        c.eq("规则 %s 自我命中 rule 路径" % r.id, info["rule"], r.key)


# ---------------- 指纹 ----------------


def _write_temp(td, obj, name="rules.json"):
    p = os.path.join(td, name)
    with open(p, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)
    return p


def test_hash_stability(c):
    a = ruleset.load_builtin()
    b = ruleset.load_builtin()
    c.eq("重复加载指纹一致", a.hash, b.hash)

    with open(ruleset.default_path(), encoding="utf-8") as f:
        raw = json.load(f)
    with tempfile.TemporaryDirectory(prefix="adc-rs-") as td:
        reversed_pkg = dict(raw, rules=list(reversed(raw["rules"])))
        p1 = _write_temp(td, reversed_pkg, "rev.json")
        c.eq("条目顺序不影响指纹", ruleset.load_builtin(p1).hash, a.hash)

        touched = json.loads(json.dumps(raw))
        touched["updatedAt"] = "2030-01-01"
        p2 = _write_temp(td, touched, "date.json")
        c.eq("updatedAt 不进指纹", ruleset.load_builtin(p2).hash, a.hash)

        changed = json.loads(json.dumps(raw))
        changed["rules"][0]["note"] = changed["rules"][0]["note"] + "（改）"
        p3 = _write_temp(td, changed, "note.json")
        c.ok("说明变化 → 指纹变化", ruleset.load_builtin(p3).hash != a.hash)

        messy = json.loads(json.dumps(raw))
        messy["rules"][-1]["segments"] = messy["rules"][-1]["segments"] + ["x"]
        p4 = _write_temp(td, messy, "seg.json")
        c.ok("路径段变化 → 指纹变化", ruleset.load_builtin(p4).hash != a.hash)


def test_custom_fingerprint(c):
    base = ruleset.info()
    rules.apply_user_rules([])
    empty = ruleset.info()
    c.eq("无自定义时条数为 0", empty["custom"]["ruleCount"], 0)
    c.eq("自定义空表指纹稳定", empty["custom"]["hash"], ruleset.content_hash([]))
    c.eq(
        "合并指纹由内置+自定义推导",
        empty["hash"],
        ruleset.combined_hash(base["builtin"]["hash"], empty["custom"]["hash"]),
    )

    items = [
        {
            "segments": ["local", "mytool", "cache"],
            "level": "safe",
            "note": "自建缓存",
            "vendor": "",
        },
        {"segments": ["roaming", "legacy"], "level": "protected", "note": "别删", "vendor": ""},
    ]
    try:
        n = rules.apply_user_rules(items)
        c.eq("注入条数", n, 2)
        one = ruleset.info()
        c.eq("自定义条数", one["custom"]["ruleCount"], 2)
        c.ok("自定义指纹变化", one["custom"]["hash"] != empty["custom"]["hash"])
        c.ok("合并指纹变化", one["hash"] != empty["hash"])
        c.ok("自定义指纹格式", bool(HASH_RE.match(one["custom"]["hash"])), one["custom"]["hash"])

        info = rules.classify(os.path.join(U, "Local", "MyTool", "Cache"))
        c.eq("自定义规则命中来源", rules.rule_source(info), "custom")
        c.ok(
            "自定义规则带内容 id",
            str(info.get("ruleId", "")).startswith("custom:"),
            info.get("ruleId"),
        )
    finally:
        rules.apply_user_rules([])
    c.eq("恢复后自定义指纹回滚", ruleset.info()["custom"]["hash"], empty["custom"]["hash"])
    c.eq("恢复后合并指纹回滚", ruleset.info()["hash"], empty["hash"])


# ---------------- 校验矩阵 / fail-closed ----------------


def test_validation_matrix(c):
    good = _good_rules()
    c.ok("规范规则集通过", not _raises(ruleset.parse, _pkg(good)))
    c.ok(
        "规范规则集指纹稳定", ruleset.parse(_pkg(good)).hash == ruleset.parse(_pkg(list(good))).hash
    )

    cases = [
        ("非对象", []),
        ("缺 format", {"version": 1, "id": "builtin", "updatedAt": "x", "rules": good}),
        ("format 错", dict(_pkg(good), format="other")),
        ("version=0", dict(_pkg(good), version=0)),
        ("version 为布尔", dict(_pkg(good), version=True)),
        ("id 非法", dict(_pkg(good), id="Builtin!")),
        (
            "updatedAt 缺失",
            {"format": ruleset.FORMAT, "version": 1, "id": "builtin", "rules": good},
        ),
        ("rules 为空", _pkg([])),
        ("规则非对象", _pkg(["x"])),
        ("id 重复", _pkg(good + [_entry(0, ["local", "dup"], "safe")])),
        ("路径段重复", _pkg(good + [_entry(999, ["local", "fake0"], "suspect")])),
        (
            "id 非法字符",
            _pkg(good[:-1] + [_entry(1000, ["local", "ok"], "safe") | {"id": "Bad_ID"}]),
        ),
        ("level 非法", _pkg(good[:-1] + [_entry(1001, ["local", "ok"], "danger")])),
        ("note 为空", _pkg(good[:-1] + [_entry(1002, ["local", "ok"], "safe", note="  ")])),
        ("段含分隔符", _pkg(good[:-1] + [_entry(1003, ["local", "a/b"], "safe")])),
        ("段含 ..", _pkg(good[:-1] + [_entry(1004, ["local", ".."], "safe")])),
        ("段大写", _pkg(good[:-1] + [_entry(1005, ["Local", "x"], "safe")])),
    ]
    for label, raw in cases:
        c.ok("非法规则集被拒：%s" % label, _raises(ruleset.parse, raw))

    # 保护覆盖缺失：移除 local/microsoft
    missing = [e for e in good if e["segments"] != ["local", "microsoft"]]
    c.ok("缺必需保护前缀 → 拒绝", _raises(ruleset.parse, _pkg(missing)))

    # 条数下限：只剩 3 条保护
    few = [e for e in good if e["level"] == "protected"][:3] + [
        e for e in good if e["level"] != "protected"
    ]
    c.ok("保护条数低于下限 → 拒绝", _raises(ruleset.parse, _pkg(few)))

    # 可清理条数下限：只留 5 条
    few_soft = [e for e in good if e["level"] == "protected"] + [
        e for e in good if e["level"] != "protected"
    ][:5]
    c.ok("可清理条数低于下限 → 拒绝", _raises(ruleset.parse, _pkg(few_soft)))


def test_fail_closed(c):
    with tempfile.TemporaryDirectory(prefix="adc-rs-") as td:
        bad_json = os.path.join(td, "bad.json")
        with open(bad_json, "w", encoding="utf-8") as f:
            f.write("{not json")
        c.ok("坏 JSON → RulesetError", _raises(ruleset.load_builtin, bad_json))
        c.ok(
            "文件不存在 → RulesetError",
            _raises(ruleset.load_builtin, os.path.join(td, "nope.json")),
        )
        bad_schema = _write_temp(td, {"format": "x"}, "schema.json")
        c.ok("schema 不符 → RulesetError", _raises(ruleset.load_builtin, bad_schema))

    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(repo, "server.py"), encoding="utf-8") as f:
        src = f.read()
    c.ok("server 识别 RulesetError", "RulesetError" in src)
    c.ok("server 加载失败拒绝启动", "sys.exit(2)" in src and "内置规则集加载失败" in src)


def test_readonly_source(c):
    src = open(ruleset.__file__, encoding="utf-8").read()
    for token in (
        "os.remove",
        "os.unlink",
        "shutil.rmtree",
        "force_remove",
        "exec_action",
        "TOKENS",
        "core.actions",
        "urllib",
        "socket",
        "subprocess",
    ):
        c.ok("ruleset.py 不含 %s" % token, token not in src)
    c.ok("ruleset.py 不写盘", not re.search(r"open\([^)]*['\"][wa]", src))
    rep_src = open(report.__file__, encoding="utf-8").read()
    c.ok("报告带 ruleset 字段", '"ruleset"' in rep_src and "ruleset.info()" in rep_src)
    c.ok("报告行带 ruleId", '"ruleId"' in rep_src)


def run():
    c = Checker("内置规则集数据化（2.6）")
    test_builtin_data(c)
    test_data_driven_source(c)
    test_equivalence(c)
    test_hash_stability(c)
    test_custom_fingerprint(c)
    test_validation_matrix(c)
    test_fail_closed(c)
    test_readonly_source(c)
    return c.report()


if __name__ == "__main__":
    import sys

    sys.exit(0 if run() else 1)
