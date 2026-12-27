# -*- coding: utf-8 -*-
"""2.5 清理前预演报告：只读组装、CSV 契约、零删除/零令牌。

前半段是纯单元测试（不依赖服务）；后半段走真实端点，验证：
  · 报告字段完整、汇总自洽；
  · CSV 带 BOM、固定列序、防表格注入；
  · 报告不签发令牌、不删除文件；
  · 越界/受保护项只标记 blocked，不进入可清理合计。
"""

import json
import os
import time
import urllib.request

from core import report, rules, ruleset
from tests.common import BASE, ROOT, Checker, fresh_testdata, post, scan

U = os.path.join(os.path.expanduser("~"), "AppData")


def _result(epoch=None, incremental=False):
    return {
        "root": U,
        "scannedAt": "2026-12-04 19:30:00",
        "scannedAtEpoch": epoch if epoch is not None else int(time.time()) - 60,
        "incremental": {
            "used": bool(incremental),
            "approx": bool(incremental),
            "snapshotAt": "2026-12-04 18:00:00" if incremental else "",
        },
        "truncated": {
            "hot": {"shown": 2, "total": 3, "truncated": True},
            "big": {"shown": 1, "total": 1, "truncated": False},
        },
    }


def _items():
    return [
        {"path": os.path.join(U, "Local", "Temp"), "size": 100},
        {"path": os.path.join(U, "Local", "Microsoft"), "size": 50},
        {"path": os.path.join(U, "Roaming", "OtherApp"), "size": None},
        {"path": r"C:\Windows\System32", "size": 10},
    ]


def _by_path(rep):
    return {r["path"]: r for r in rep["rows"]}


# ---------------- 单元 ----------------


def test_build_units(c):
    rep = report.build_report(
        _result(), _items(), mode="recycle", root=U, app_version="2.5.0", scope="selection"
    )
    rows = _by_path(rep)
    temp = rows[os.path.join(U, "Local", "Temp")]
    ms = rows[os.path.join(U, "Local", "Microsoft")]
    outside = rows[r"C:\Windows\System32"]
    unknown = rows[os.path.join(U, "Roaming", "OtherApp")]

    c.eq("报告格式标识", rep["format"], report.FORMAT)
    c.eq("格式版本", rep["formatVersion"], 1)
    c.eq("报告行数", len(rep["rows"]), 4)

    # 2.6 ruleset：报告钉死到具体规则集版本与内容指纹
    rs = rep["ruleset"]
    c.eq("报告含 ruleset", sorted(rs), ["builtin", "custom", "hash", "id", "updatedAt", "version"])
    c.eq("ruleset id", rs["id"], "builtin")
    c.ok(
        "ruleset version 为正整数",
        isinstance(rs["version"], int) and rs["version"] >= 1,
        rs["version"],
    )
    c.ok("ruleset 合并指纹格式", str(rs["hash"]).startswith("sha256:"), rs["hash"])
    c.eq("内置规则集版本", rs["builtin"]["version"], rs["version"])
    c.eq("自定义条数（无自定义）", rs["custom"]["ruleCount"], 0)
    c.eq("ruleset 与当前生效一致", rs["hash"], ruleset.info()["hash"])
    c.eq("临时目录 ruleId", temp["ruleId"], "windows-temp")
    c.eq("受保护目录 ruleId", ms["ruleId"], "ms-local")
    c.eq("越界项 ruleId 为空", outside["ruleId"], "")

    c.eq(
        "安全缓存命中规则",
        (temp["level"], temp["rule"], temp["ruleSource"]),
        ("safe", "local/temp", "builtin"),
    )
    c.eq("安全缓存走回收站", (temp["action"], temp["trash"]), ("recycle", True))
    c.ok("受保护项 blocked", ms["blocked"] is True)
    c.eq("受保护项不执行", (ms["action"], ms["trash"]), ("skip", False))
    c.ok("受保护原因可读", "禁止删除" in ms["reason"], ms["reason"])
    c.ok("越界项 blocked", outside["blocked"] is True)
    c.ok("越界原因可读", "扫描目录" in outside["reason"], outside["reason"])
    c.eq("未知体积标记", (unknown["size"], unknown["sizeKnown"]), (None, False))

    s = rep["summary"]
    c.eq("候选数", s["count"], 4)
    c.eq("已知体积合计", s["totalBytes"], 160)
    c.eq("未知体积数量", s["sizeUnknownCount"], 1)
    c.eq("可清理项数", s["deletableCount"], 2)
    c.eq("可清理体积", s["deletableBytes"], 100)
    c.eq("受保护/越界数", s["blockedCount"], 2)
    c.eq("走回收站项数", (s["trashCount"], s["trashBytes"]), (1, 100))
    c.eq("四级汇总齐全", sorted(s["byLevel"]), ["data", "protected", "safe", "suspect"])

    c.eq("扫描侧截断披露", rep["scan"]["truncated"]["hot"]["truncated"], True)
    c.eq("报告未截断", rep["truncated"], {"shown": 4, "total": 4, "truncated": False})

    perm = report.build_report(_result(), _items(), mode="permanent", root=U)
    c.eq(
        "永久删除不走回收站",
        (perm["rows"][0]["action"], perm["rows"][0]["trash"]),
        ("permanent", False),
    )
    c.eq("永久删除合计为 0", perm["summary"]["trashCount"], 0)

    trunc = report.build_report(_result(), _items(), root=U, max_rows=2)
    c.eq("报告行数上限", (trunc["truncated"]["shown"], trunc["truncated"]["total"]), (2, 4))
    c.ok("截断有警告", any("上限" in w for w in trunc["warnings"]), trunc["warnings"])

    old = report.build_report(
        _result(epoch=int(time.time()) - 8 * 86400, incremental=True), _items(), root=U
    )
    c.ok("过期扫描有 stale 标记", old["scan"]["stale"] is True)
    c.ok("过期有警告", any("7 天" in w for w in old["warnings"]), old["warnings"])
    c.ok("增量有警告", any("增量" in w for w in old["warnings"]), old["warnings"])


def test_ruleset_tracks_custom(c):
    """自定义规则变化 → 报告 ruleset 合并指纹变化；恢复后回滚。"""
    empty = report.build_report(_result(), _items(), root=U)["ruleset"]["hash"]
    try:
        rules.apply_user_rules(
            [{"segments": ["local", "mytool", "cache"], "level": "safe", "note": "x", "vendor": ""}]
        )
        rep = report.build_report(_result(), _items(), root=U)
        c.eq("自定义条数同步到报告", rep["ruleset"]["custom"]["ruleCount"], 1)
        c.ok("合并指纹随自定义变化", rep["ruleset"]["hash"] != empty, rep["ruleset"]["hash"])
    finally:
        rules.apply_user_rules([])
    c.eq(
        "恢复后指纹回滚", report.build_report(_result(), _items(), root=U)["ruleset"]["hash"], empty
    )


def test_csv_units(c):
    items = _items() + [
        {"path": os.path.join(U, "Local", "=cmd"), "size": 1},
        {"path": os.path.join(U, "Local", "a,b"), "size": 2},
    ]
    rep = report.build_report(_result(), items, root=U)
    csv = report.to_csv(rep)
    c.ok("CSV 带 UTF-8 BOM", csv.startswith("\ufeff"))
    lines = csv.lstrip("\ufeff").split("\r\n")
    c.eq("CSV 表头列数", len(lines[0].split(",")), 13)
    c.eq("CSV 行数 = 表头 + 明细", len(lines), len(rep["rows"]) + 1)
    c.ok("CSV 命中规则列存在", "命中规则" in lines[0], lines[0])
    c.ok("CSV 防表格注入", "'=cmd" in csv, "未找到 '=cmd")
    c.ok("CSV 逗号字段被引号包裹", '"' + os.path.join(U, "Local", "a,b") + '"' in csv)


def test_report_source_readonly(c):
    src = open(report.__file__, encoding="utf-8").read()
    for token in (
        "os.remove",
        "os.unlink",
        "shutil.rmtree",
        "force_remove",
        "exec_action",
        "TOKENS",
        "core.actions",
    ):
        c.ok("report.py 不含 %s（只读）" % token, token not in src)


# ---------------- API ----------------


def _raw(path, body):
    req = urllib.request.Request(
        BASE + path,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.status, dict(r.headers), r.read()


def test_api(c):
    fresh_testdata()
    scan()
    cache = os.path.join(ROOT, "Local", "FakeApp", "Cache")
    ms = os.path.join(ROOT, "Local", "Microsoft")

    st, rep = post("/api/rehearsal", {})
    c.eq("整份预演 200", st, 200)
    c.eq("整份预演格式", rep.get("format"), report.FORMAT)
    c.eq("整份预演范围", rep.get("scope"), "scan")
    c.ok("整份预演有候选", isinstance(rep.get("rows"), list) and len(rep["rows"]) > 0)
    c.ok("报告不含 token", "token" not in rep)
    c.ok("汇总与行数一致", rep["summary"]["count"] == len(rep["rows"]))
    c.eq("预演 ruleset 与当前生效一致", rep.get("ruleset", {}).get("hash"), ruleset.info()["hash"])
    c.eq("预演行均带 ruleId", all("ruleId" in r for r in rep.get("rows", [])), True)

    st, rep2 = post(
        "/api/rehearsal",
        {"paths": [cache, ms, r"C:\Windows\System32"], "mode": "recycle"},
    )
    c.eq("选中态预演 200", st, 200)
    c.eq("选中态范围", rep2.get("scope"), "selection")
    rows = _by_path(rep2)
    c.eq("选中态行数（去重后）", len(rep2["rows"]), 3)
    c.eq("缓存项命中启发式", (rows[cache]["ruleSource"], rows[cache]["trash"]), ("heuristic", True))
    c.ok("受保护项 blocked", rows[ms]["blocked"] is True)
    c.ok("越界项 blocked", rows[r"C:\Windows\System32"]["blocked"] is True)

    st, rep3 = post("/api/rehearsal", {"paths": [cache], "mode": "permanent"})
    c.eq(
        "永久删除口径", (rep3["rows"][0]["action"], rep3["rows"][0]["trash"]), ("permanent", False)
    )

    st, headers, raw = _raw("/api/rehearsal", {"paths": [cache], "format": "csv"})
    c.eq("CSV 200", st, 200)
    c.ok("CSV Content-Type", "text/csv" in headers.get("Content-Type", ""), headers)
    c.ok("CSV 附件下载头", "attachment" in headers.get("Content-Disposition", ""), headers)
    c.ok("CSV 带 BOM", raw.startswith(b"\xef\xbb\xbf"))
    text = raw.decode("utf-8-sig")
    c.eq("CSV 明细 1 行", len(text.split("\r\n")), 2)

    c.eq("paths 非数组 400", post("/api/rehearsal", {"paths": "x"})[0], 400)
    c.eq("mode 非法 400", post("/api/rehearsal", {"mode": 123})[0], 400)
    c.eq("format 非法 400", post("/api/rehearsal", {"format": "xml"})[0], 400)
    c.eq(
        "paths 超限 400",
        post("/api/rehearsal", {"paths": [cache] * (report.MAX_SELECTION + 1)})[0],
        400,
    )

    c.ok("报告后缓存目录仍在", os.path.isdir(cache))
    c.ok("报告后受保护目录仍在", os.path.isdir(ms))
    c.eq("报告不能替代令牌", post("/api/exec", {"token": "", "paths": [cache]})[0], 400)

    # 规则来源辅助函数与 classify 口径一致
    info = rules.classify(cache)
    c.eq("rule_source 启发式", rules.rule_source(info), "heuristic")
    c.eq(
        "rule_source 内置",
        rules.rule_source(rules.classify(os.path.join(U, "Local", "Temp"))),
        "builtin",
    )
    c.eq("rule_source 空规则", rules.rule_source({"rule": "", "custom": False}), "none")

    with urllib.request.urlopen(BASE + "/api/info", timeout=10) as r:
        info = json.loads(r.read().decode("utf-8"))
    c.ok("/api/info 带 ruleset", isinstance(info.get("ruleset"), dict), info.get("ruleset"))


def run():
    c = Checker("清理前预演报告（只读 / CSV / 零令牌）")
    rules.apply_user_rules([])  # 基线：确保自定义规则计数为 0
    test_build_units(c)
    test_ruleset_tracks_custom(c)
    test_csv_units(c)
    test_report_source_readonly(c)
    test_api(c)
    return c.report()
