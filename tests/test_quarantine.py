# -*- coding: utf-8 -*-
"""2.7 隔离区索引与一键还原。

覆盖四层：
  1) 索引读写（只追加、坏行跳过、保留策略、明细上限）；
  2) `$I` 解析与匹配（文件/目录、v1/v2、截断/超长/坏名）；
  3) 还原（成功、冲突即拒绝、越界/根未登记/永久删除拒绝、幂等）；
  4) 接口闭环 + 源码级「唯一删除点」断言。
"""

import ast
import json
import os
import struct
import time

from core import quarantine
from tests.common import APP, ROOT, Checker, exec_, fresh_testdata, get, post, preview, scan

TMP = os.path.join(APP, "testdata_quarantine")
LOG = os.path.join(TMP, "logs")
RECYCLE = os.path.join(TMP, "$Recycle.Bin", "S-1-5-21-111")
SRC = os.path.join(TMP, "root")


def _clean(path):
    import shutil

    shutil.rmtree(path, ignore_errors=True)


def _fresh():
    _clean(TMP)
    os.makedirs(LOG, exist_ok=True)
    os.makedirs(RECYCLE, exist_ok=True)
    os.makedirs(SRC, exist_ok=True)
    return TMP


def _write_i(name, path, epoch, is_dir=False, size=0, ver=2):
    ft = int((epoch + 11644473600) * 10000000)
    raw = struct.pack("<QQQ", ver, size, ft)
    raw += struct.pack("<I", len(path) + 1) + path.encode("utf-16-le") + b"\x00\x00"
    if is_dir:
        d = os.path.dirname(path)
        raw += struct.pack("<I", len(d) + 1) + d.encode("utf-16-le") + b"\x00\x00"
    p = os.path.join(RECYCLE, name)
    with open(p, "wb") as f:
        f.write(raw)
    return p


def _make_r(name, is_dir=False, payload=b"x"):
    p = os.path.join(RECYCLE, name)
    if is_dir:
        os.makedirs(os.path.join(p, "child"), exist_ok=True)
        with open(os.path.join(p, "child", "f.bin"), "wb") as f:
            f.write(payload)
    else:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(payload)
    return p


# ---------------- 1) 索引 ----------------


def test_index(c):
    _fresh()
    now = int(time.time())
    qid = quarantine.record(
        LOG,
        "recycle",
        SRC,
        [
            {
                "p": os.path.join(SRC, "AppA"),
                "ok": True,
                "size": 12,
                "level": "safe",
                "ruleId": "windows-temp",
                "msg": "已移入回收站",
            },
            {"p": os.path.join(SRC, "AppB"), "ok": False, "size": 0, "msg": "被占用"},
        ],
        ruleset_hash="sha256:abc",
        app_version="2.7.0",
        source="exec",
        now=now,
    )
    c.ok("写入批次返回 ID", bool(quarantine.ID_RE.match(qid or "")), qid)
    files = [n for n in os.listdir(LOG) if quarantine.FILE_RE.match(n)]
    c.eq("按天落一个索引文件", len(files), 1)

    lst = quarantine.list_records(LOG)
    c.eq("列表 1 条", len(lst["items"]), 1)
    it = lst["items"][0]
    c.eq("总数 2", it["count"], 2)
    c.eq("成功 1 / 失败 1", (it["okCount"], it["failCount"]), (1, 1))
    c.eq("可还原", it["recoverable"], True)
    c.eq("规则集指纹透传", it["rulesetHash"], "sha256:abc")
    c.eq("状态可还原", it["status"], "available")

    # 坏行 / 非法记录：跳过且不影响其他行
    p = os.path.join(LOG, files[0])
    with open(p, "a", encoding="utf-8") as f:
        f.write("{不是 JSON\n")
        f.write(json.dumps({"format": quarantine.FORMAT, "version": 99, "id": "bad"}) + "\n")
        f.write(
            json.dumps(
                {
                    "format": quarantine.FORMAT,
                    "version": 1,
                    "id": "q-20200101-000000-zzzzzz",
                    "mode": "recycle",
                    "root": SRC,
                    "items": [],
                    "totals": {},
                }
            )
            + "\n"
        )
    c.eq("坏行被跳过", len(quarantine.list_records(LOG)["items"]), 1)

    det = quarantine.detail(LOG, qid, recycle_base=RECYCLE)
    c.eq("明细 2 项", len(det["items"]), 2)
    c.eq("失败项状态", det["items"][1]["status"], "failed")
    c.eq("缺失条目状态", det["items"][0]["status"], "missing")

    # 明细上限：超过 MAX_ITEMS 不给一键还原
    big = [
        {"p": os.path.join(SRC, "d%d" % i), "ok": True, "size": 1}
        for i in range(quarantine.MAX_ITEMS + 1)
    ]
    q2 = quarantine.record(LOG, "recycle", SRC, big, now=now)
    r2 = quarantine.list_records(LOG)["items"]
    m2 = [x for x in r2 if x["id"] == q2][0]
    c.eq("超限标记", m2["itemsTruncated"], True)
    c.eq("超限不可还原", m2["recoverable"], False)

    # 保留策略：过期日文件被删除
    old = os.path.join(LOG, "quarantine-20200101.jsonl")
    with open(old, "w", encoding="utf-8") as f:
        f.write("{}\n")
    quarantine.prune(LOG)
    c.eq("过期索引被清理", os.path.exists(old), False)
    c.eq("当天索引保留", os.path.exists(p), True)


# ---------------- 2) $I 解析与匹配 ----------------


def test_parse(c):
    _fresh()
    now = int(time.time())
    p = _write_i("$IAAAA1111", os.path.join(SRC, "AppA"), now, size=7)
    info = quarantine._parse_i_file(p)
    c.ok("解析出原路径", info and info["path"] == os.path.join(SRC, "AppA"), info)
    c.eq("解析出大小", info["size"], 7)
    c.ok("时间窗内（±2s）", abs(info["epoch"] - now) <= 2, info["epoch"])
    c.eq("非目录", info["is_dir"], False)

    d = _write_i("$IBBBB2222", os.path.join(SRC, "AppDir"), now, is_dir=True)
    c.eq("识别目录", quarantine._parse_i_file(d)["is_dir"], True)

    v1 = _write_i("$ICCCC3333", os.path.join(SRC, "Old"), now, ver=1)
    c.ok("v1 可解析", quarantine._parse_i_file(v1) is not None)

    bad = os.path.join(RECYCLE, "$IDDDD4444")
    with open(bad, "wb") as f:
        f.write(b"\x02\x00\x00\x00\x00\x00\x00\x00")
    c.eq("截断文件返回 None", quarantine._parse_i_file(bad), None)

    huge = os.path.join(RECYCLE, "$IEEEE5555")
    with open(huge, "wb") as f:
        f.write(struct.pack("<QQQI", 2, 0, 0, 99999))
    c.eq("超长路径返回 None", quarantine._parse_i_file(huge), None)

    entries = quarantine.scan_recycle_entries("C:", base=RECYCLE)
    c.eq("只认 $I 文件名", len(entries["entries"]), 3, len(entries["entries"]))
    c.eq("解析未被截断", entries["partial"], False)

    e, m = quarantine._match_entry(entries["entries"], os.path.join(SRC, "AppA"), now, 7)
    c.eq("唯一命中", m, "available")
    c.eq("命中的 $R", os.path.basename(e["r"]), "$RAAAA1111")
    e2, m2 = quarantine._match_entry(entries["entries"], os.path.join(SRC, "Nope"), now, 0)
    c.eq("未命中", m2, "missing")

    _write_i("$IFAMILY00", os.path.join(SRC, "Dup"), now, size=1)
    _write_i("$IFAMILY01", os.path.join(SRC, "Dup"), now, size=2)
    _e, m3 = quarantine._match_entry(
        quarantine.scan_recycle_entries("C:", base=RECYCLE)["entries"],
        os.path.join(SRC, "Dup"),
        now,
        0,
    )
    c.eq("多条命中判 ambiguous", m3, "ambiguous")


# ---------------- 3) 还原 ----------------


def _record_one(path, size, mode="recycle", now=None):
    return quarantine.record(
        LOG,
        mode,
        SRC,
        [{"p": path, "ok": True, "size": size, "level": "safe", "ruleId": "t"}],
        manifest_id="",
        now=now or int(time.time()),
    )


def test_restore_recycle(c):
    _fresh()
    now = int(time.time())
    target = os.path.join(SRC, "AppA")
    _write_i("$IREST0001", target, now, is_dir=True)
    rpath = _make_r("$RREST0001", is_dir=True, payload=b"payload")
    qid = _record_one(target, 7, now=now)

    d = quarantine.detail(LOG, qid, recycle_base=RECYCLE)
    c.eq("还原前可还原", d["items"][0]["status"], "available")

    r = quarantine.restore(LOG, qid, user_home=TMP, registered=[], recycle_base=RECYCLE)
    c.eq("整批还原成功", (r["ok"], r["restoredCount"], r["failCount"]), (True, 1, 0), r)
    c.ok("文件已回到原路径", os.path.isfile(os.path.join(target, "child", "f.bin")))
    c.ok("$R 已消失", not os.path.exists(rpath))
    c.ok("$I 已清理", not os.path.exists(os.path.join(RECYCLE, "$IREST0001")))

    d2 = quarantine.detail(LOG, qid, recycle_base=RECYCLE)
    c.eq("状态变为已还原", d2["items"][0]["status"], "restored")

    r2 = quarantine.restore(LOG, qid, user_home=TMP, registered=[], recycle_base=RECYCLE)
    c.eq("重复还原幂等（不报错）", r2["ok"], True)
    c.eq("重复还原不再计数", r2["restoredCount"], 0)
    c.eq("重复还原结果可读", r2["results"][0]["msg"], "该项此前已还原")


def test_conflict(c):
    """用户补充约束：目标已存在同名项 → 拒绝该项、逐项报告、不覆盖不改名。"""
    _fresh()
    now = int(time.time())
    target = os.path.join(SRC, "AppA")
    os.makedirs(target, exist_ok=True)
    with open(os.path.join(target, "mine.txt"), "wb") as f:
        f.write(b"keep")
    _write_i("$ICONF0001", target, now, is_dir=True)
    rpath = _make_r("$RCONF0001", is_dir=True, payload=b"old")
    qid = _record_one(target, 3, now=now)

    d = quarantine.detail(LOG, qid, recycle_base=RECYCLE)
    c.eq("冲突在明细里可见", d["items"][0]["status"], "occupied")
    c.eq("冲突原因统一", d["items"][0]["reason"], quarantine.MSG_CONFLICT)

    r = quarantine.restore(LOG, qid, user_home=TMP, registered=[], recycle_base=RECYCLE)
    c.eq("冲突项被拒绝", r["failCount"], 1)
    c.eq("拒绝原因可读", r["results"][0]["msg"], quarantine.MSG_CONFLICT)
    c.ok("目标原有内容未被覆盖", os.path.isfile(os.path.join(target, "mine.txt")))
    c.ok("$R 原样保留", os.path.exists(rpath))
    c.ok("$I 原样保留", os.path.exists(os.path.join(RECYCLE, "$ICONF0001")))
    c.eq("未改名旁路", os.path.exists(target + ".restored"), False)


def test_safety(c):
    _fresh()
    now = int(time.time())
    # 越界：索引里写根外路径
    out = "C:\\Windows\\System32\\drivers\\etc\\hosts"
    qid = _record_one(out, 1, now=now)
    r = quarantine.restore(LOG, qid, user_home=TMP, registered=[], recycle_base=RECYCLE)
    c.eq("越界项被拒绝", (r["failCount"], r["results"][0]["ok"]), (1, False))
    c.ok("越界原因可读", "不在记录根目录内" in r["results"][0]["msg"], r["results"][0]["msg"])

    # 根不在允许范围
    outside = os.path.join(TMP, "..", "elsewhere")
    _clean(os.path.join(TMP, "..", "elsewhere"))
    os.makedirs(outside, exist_ok=True)
    qid2 = quarantine.record(
        LOG, "recycle", outside, [{"p": os.path.join(outside, "x"), "ok": True, "size": 1}], now=now
    )
    r2 = quarantine.restore(LOG, qid2, user_home=SRC, registered=[], recycle_base=RECYCLE)
    c.eq("根未登记拒绝", r2["code"], 400)
    c.ok("根未登记原因可读", "允许范围" in r2["error"], r2["error"])

    # 永久删除不可还原
    qid3 = _record_one(os.path.join(SRC, "Perm"), 1, mode="permanent", now=now)
    r3 = quarantine.restore(LOG, qid3, user_home=TMP, registered=[], recycle_base=RECYCLE)
    c.eq("永久删除拒绝还原", r3["code"], 400)

    # 非法 / 未知 ID
    c.eq("非法 ID 400", quarantine.restore(LOG, "../x", user_home=TMP)["code"], 400)
    c.eq(
        "未知 ID 404",
        quarantine.restore(LOG, "q-20200101-000000-abcdef", user_home=TMP)["code"],
        404,
    )

    # move 模式缺少 manifest
    qid4 = quarantine.record(
        LOG, "move", SRC, [{"p": os.path.join(SRC, "M"), "ok": True, "size": 1}], now=now
    )
    r4 = quarantine.restore(LOG, qid4, user_home=TMP, registered=[], recycle_base=RECYCLE)
    c.eq("缺 manifest 拒绝", r4["code"], 400)

    # 回收站条目不存在
    qid5 = _record_one(os.path.join(SRC, "Gone"), 1, now=now)
    r5 = quarantine.restore(LOG, qid5, user_home=TMP, registered=[], recycle_base=RECYCLE)
    c.eq("条目缺失逐项失败", (r5["failCount"], r5["okCount"]), (1, 0))
    c.ok("缺失原因可读", "找不到" in r5["results"][0]["msg"], r5["results"][0]["msg"])


def test_source_guard(c):
    src = open(os.path.join(APP, "core", "quarantine.py"), encoding="utf-8").read()
    for token in (
        "shutil.rmtree",
        "exec_action",
        "permanent(",
        "recycle(",
        "urllib",
        "socket",
        "subprocess",
    ):
        c.ok("隔离区模块不含 %s" % token, token not in src)
    tree = ast.parse(src)
    allowed = {"_unlink_recycle_meta", "prune"}
    bad = []
    for fn in [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)]:
        for node in ast.walk(fn):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if node.func.attr == "remove" and getattr(node.func.value, "id", "") == "os":
                    if fn.name not in allowed:
                        bad.append(fn.name)
    c.eq("os.remove 只在白名单函数内", sorted(set(bad)), [])


# ---------------- 4) 接口闭环 ----------------


def test_api(c):
    st, body = get("/api/quarantine?limit=5")
    c.eq("隔离区列表 200", st, 200)
    c.ok("列表含 items", isinstance(body.get("items"), list), body)

    st, body = get("/api/quarantine/detail?id=../etc")
    c.eq("非法 ID 400", st, 400)
    st, body = get("/api/quarantine/detail?id=q-20200101-000000-abcdef")
    c.eq("未知 ID 404", st, 404)

    st, body = post("/api/quarantine/restore", {"id": "bad"})
    c.eq("还原非法 ID 400", st, 400)
    st, body = post("/api/quarantine/restore", {"id": "q-20200101-000000-abcdef"})
    c.eq("还原未知 ID 404", st, 404)
    st, body = post("/api/quarantine/restore", raw=b"[]")
    c.eq("非对象 body 不崩", st, 400)

    # 真删 → 索引 → 还原 闭环（回收站不可用时容忍为「逐项失败」）
    fresh_testdata()
    scan()
    victim = os.path.join(ROOT, "Roaming", "OtherApp")
    other = os.path.join(ROOT, "Local", "FakeApp", "Data")
    pv = preview([victim])
    st, r = exec_(pv["token"], [victim])
    c.eq("清理成功", (st, r["okCount"]), (200, 1), r)
    qid = r.get("quarantineId") or ""
    c.ok("执行结果带 quarantineId", bool(quarantine.ID_RE.match(qid)), qid)
    c.ok("清理后路径消失", not os.path.exists(victim))

    st, det = get("/api/quarantine/detail?id=" + qid)
    c.eq("明细 200", st, 200)
    c.ok("明细带状态", det.get("items") and det["items"][0].get("status"), det)

    # 还原期间不能消费删除令牌：先给另一个目录签一张，还原后再用它执行
    pv2 = preview([other])
    st, rr = post("/api/quarantine/restore", {"id": qid})
    c.eq("还原端点 200", st, 200, rr)
    if rr.get("restoredCount") == 1:
        c.ok("文件已回到原路径", os.path.exists(victim))
        st, det2 = get("/api/quarantine/detail?id=" + qid)
        c.eq("明细状态已还原", det2["items"][0]["status"], "restored")
    else:
        # 回收站被清空/禁用时，必须是「逐项可读失败」而不是静默成功
        c.eq("条目不可用时逐项失败", rr.get("failCount"), 1, rr)
        c.ok("失败原因可读", "回收站" in rr["results"][0]["msg"], rr["results"][0]["msg"])
    st, r3 = exec_(pv2["token"], [other])
    c.eq("还原未消费删除令牌", (st, r3["okCount"]), (200, 1), r3)
    if os.path.exists(victim):
        exec_(preview([victim])["token"], [victim])


def run():
    c = Checker("隔离区索引与一键还原（2.7）")
    test_index(c)
    test_parse(c)
    test_restore_recycle(c)
    test_conflict(c)
    test_safety(c)
    test_source_guard(c)
    test_api(c)
    _clean(TMP)
    return c.report()


if __name__ == "__main__":
    import sys

    sys.exit(0 if run() else 1)
