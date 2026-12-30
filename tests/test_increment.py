# -*- coding: utf-8 -*-
"""增量扫描测试（R6）。需要服务已启动。

覆盖：全量/增量的偏差、快照落盘、冷目录复用、深层新增检出、
「最近写过就重扫」的保护（这是增量不出错的关键），以及 2.7 M5 的
全深度体积旁文件（深层体积沿用、旧快照回退、体积与耗时上限）。
"""

import json
import os
import shutil
import tempfile
import time

from core import scan, snapshot
from tests.common import APP, MB, ROOT, Checker, fresh_testdata, post
from tests.common import scan as scan_api

CACHE_DIR = os.path.join(APP, "cache")
DEEP = os.path.join(ROOT, "Local", "MicrosoftEdge", "User Data")


def _age(root, hours=2):
    """把测试目录里所有文件/目录的 mtime 改到过去，模拟「冷」数据。"""
    old = time.time() - hours * 3600
    for dp, _dn, fn in os.walk(root):
        for f in fn:
            try:
                os.utime(os.path.join(dp, f), (old, old))
            except OSError:
                pass
    for dp, _dn, _fn in os.walk(root, topdown=False):
        try:
            os.utime(dp, (old, old))
        except OSError:
            pass


def _mkfile(path, mb):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(b"0" * (mb * MB))


def run():
    # 本组是唯一依赖「快照基线内容」的组：前序组或上一轮运行留下的旧快照
    # 会让「冷子树新增文件」误判为可复用。显式清基线，保证从零开始。
    snapshot.drop(CACHE_DIR, ROOT)
    fresh_testdata()
    c = Checker("增量扫描 (R6)")

    res1 = scan_api(fresh=True)
    c.ok("全量扫描有结果", res1["fileCount"] > 0, res1["fileCount"])
    c.eq("全量不产生复用", res1["incremental"]["reusedDirs"], 0)

    # 精确取本次根的快照：cache/ 里可能还有子根（roots_sandbox 等）的旧快照
    snap_path = snapshot.path_for(CACHE_DIR, ROOT)
    c.ok("快照已写入 cache/", os.path.isfile(snap_path), os.path.basename(snap_path))
    if os.path.isfile(snap_path):
        with open(snap_path, "r", encoding="utf-8") as f:
            snap = json.load(f)
        c.ok("快照带 maxDepth/createdAt", "maxDepth" in snap and "createdAt" in snap, list(snap))
        kids = snap["tree"].get("kids") or []
        c.ok(
            "快照子节点带 mtime/hm",
            bool(kids) and kids[0].get("m", 0) > 0 and kids[0].get("hm", 0) > 0,
            kids[0] if kids else "无子节点",
        )

    res2 = scan_api()
    dev = abs(res1["totalSize"] - res2["totalSize"])
    c.ok("增量与全量偏差为 0", dev == 0, dev)
    c.ok(
        "incremental 字段齐备",
        {"used", "reusedDirs", "reusedBytes", "approx"} <= set(res2["incremental"]),
        list(res2["incremental"]),
    )

    # —— 冷目录：复用且不产生偏差 ——
    _age(ROOT)
    res3 = scan_api(fresh=True)
    res4 = scan_api()
    c.ok("冷目录触发复用", res4["incremental"]["reusedDirs"] > 0, res4["incremental"]["reusedDirs"])
    c.ok(
        "冷复用偏差为 0",
        res3["totalSize"] == res4["totalSize"],
        (res3["totalSize"], res4["totalSize"]),
    )

    # —— 深层新增：最深一层的 mtime 变了，必须被检出 ——
    cache_dir = os.path.join(ROOT, "Local", "FakeApp", "Cache")
    _mkfile(os.path.join(cache_dir, "late.bin"), 2)
    res5 = scan_api()
    c.ok(
        "冷子树内新增文件被检出",
        res5["totalSize"] >= res4["totalSize"] + 2 * MB,
        (res4["totalSize"], res5["totalSize"]),
    )

    # —— hot/big 回放：复用子树的候选不能丢 ——
    hot_full = {h["p"] for h in res3["hot"]}
    hot_inc = {h["p"] for h in res5["hot"]}
    c.ok("复用后 hot 不变少", len(hot_inc) >= len(hot_full) - 1, (len(hot_full), len(hot_inc)))
    c.ok(
        "复用后新增目录进入 hot",
        os.path.join(ROOT, "Local", "NewLate") in hot_inc or len(hot_inc) >= len(hot_full),
        sorted(hot_inc - hot_full),
    )

    # —— fresh=1 强制全量 ——
    res6 = scan_api(fresh=True)
    c.eq("强制全量不复用", res6["incremental"]["reusedDirs"], 0)
    c.ok(
        "强制全量与增量总量一致",
        abs(res6["totalSize"] - res5["totalSize"]) < MB,
        (res5["totalSize"], res6["totalSize"]),
    )

    # ================= 2.7 M5：全深度体积索引（旁文件） =================
    sp = snapshot.sizes_path(CACHE_DIR, ROOT)
    info = (res6.get("snapshot") or {}).get("sizes") or {}
    c.ok("体积旁文件已写入", os.path.isfile(sp), os.path.basename(sp))
    if os.path.isfile(sp):
        c.ok(
            "旁文件 ≤10MB",
            os.path.getsize(sp) <= snapshot.SIZES_MAX_BYTES,
            os.path.getsize(sp),
        )
    c.ok("旁文件写入 ≤300ms", info.get("ms", 9999) <= snapshot.SIZES_SLOW_MS, info)
    with open(snap_path, "r", encoding="utf-8") as f:
        c.eq("主快照 version 未变（旧快照仍可读）", json.load(f).get("version"), 1)

    # 深层目录（depth = maxDepth+1）本来不在扫描树里，只能靠旁文件命中
    st, d = post("/api/list", {"path": DEEP})
    c.eq("深层目录展开成功", st, 200)
    row = [x for x in (d.get("items") or []) if x["n"] == "Cache"]
    c.ok("深层子目录被列出", bool(row), d.get("items"))
    c.ok("深层子目录体积正确", bool(row) and row[0]["s"] == 2 * MB, row)
    c.eq("深层展开全部命中索引", d.get("fromIndex"), d.get("returned"))
    c.ok("深层展开未超时", d.get("timedOut") is False, d)
    c.ok("深层展开 <100ms", (d.get("costMs") or 0) < 100, d.get("costMs"))

    # 增量：最深一层整棵复用、不再进目录，深层体积只能来自上次的旁文件
    # （改完 mtime 必须先重新全量一次当基线，否则 m 对不上、根本不会复用）
    _age(ROOT)
    scan_api(fresh=True)
    res7 = scan_api()
    c.ok("深层复用发生", res7["incremental"]["reusedDirs"] > 0, res7["incremental"]["reusedDirs"])
    st, d2 = post("/api/list", {"path": DEEP})
    row2 = [x for x in (d2.get("items") or []) if x["n"] == "Cache"]
    c.ok("复用后深层体积沿用正确", bool(row2) and row2[0]["s"] == 2 * MB, row2)
    c.eq("复用后深层仍全部命中索引", d2.get("fromIndex"), d2.get("returned"))

    # 回退路径：索引为空（旁文件缺失/损坏/批次不符时等价于此）仍能展开
    d3 = scan.list_dir(DEEP, size_index={})
    row3 = [x for x in d3["items"] if x["n"] == "Cache"]
    c.ok("无索引时退回现场统计", bool(row3) and row3[0]["s"] == 2 * MB, row3)
    c.eq("无索引时 fromIndex 为 0", d3["fromIndex"], 0)

    # 旁文件自身的读写/容错/裁剪（用临时目录，不碰 cache/ 里的真快照）
    tmp = tempfile.mkdtemp(prefix="snapq-")
    try:
        tree = {"p": ROOT, "s": 0, "f": 0, "kids": []}
        c.ok("旧格式快照可写", snapshot.save(tmp, ROOT, tree, [], [], 3, 0.1)[0] is True, "")
        c.eq("旧快照无旁文件 → 索引为空", snapshot.load_sizes(tmp, ROOT), {})
        c.ok("旧快照本身照常可读", bool(snapshot.load(tmp, ROOT)), "")
        sizes = {os.path.normcase(os.path.join(ROOT, "a")): 1}
        ok, n, _ms = snapshot.save_sizes(tmp, ROOT, sizes, "2026-01-01 00:00:00")
        c.ok("旁文件写入成功", ok and n > 0, (ok, n))
        c.eq("旁文件可读回", snapshot.load_sizes(tmp, ROOT, "2026-01-01 00:00:00"), sizes)
        c.eq("批次时间不符 → 空", snapshot.load_sizes(tmp, ROOT, "2026-01-01 00:00:01"), {})
        c.eq("空表不写", snapshot.save_sizes(tmp, ROOT, {}, "")[0], False)
        with open(snapshot.sizes_path(tmp, ROOT), "w", encoding="utf-8") as f:
            f.write("{坏")
        c.eq("坏旁文件 → 空且不抛异常", snapshot.load_sizes(tmp, ROOT), {})
        huge = {
            os.path.normcase(os.path.join(ROOT, "x" * 180 + "%06d" % i)): 1 for i in range(60000)
        }
        c.ok("超 10MB 不写", snapshot.save_sizes(tmp, ROOT, huge, "")[0] is False, "")
        snapshot.save_sizes(tmp, ROOT, sizes, "2026-01-01 00:00:00")
        snapshot.drop(tmp, ROOT)
        c.ok(
            "drop 同时清主快照与旁文件",
            not os.path.exists(snapshot.path_for(tmp, ROOT))
            and not os.path.exists(snapshot.sizes_path(tmp, ROOT)),
            "",
        )
        for i in range(snapshot.KEEP + 2):
            r = os.path.join(ROOT, "r%d" % i)
            snapshot.save(tmp, r, tree, [], [], 3, 0.1)
            snapshot.save_sizes(tmp, r, {os.path.normcase(r): i}, "2026-01-01 00:00:00")
        mains = [
            x for x in os.listdir(tmp) if x.endswith(".json") and not x.endswith(".sizes.json")
        ]
        sides = [x for x in os.listdir(tmp) if x.endswith(".sizes.json")]
        c.ok("主快照只保留 KEEP 份", len(mains) <= snapshot.KEEP, len(mains))
        c.ok("旁文件不超主快照数", len(sides) <= len(mains), (len(sides), len(mains)))
        c.ok(
            "没有孤立旁文件",
            all(
                os.path.isfile(os.path.join(tmp, x[: -len(".sizes.json")] + ".json")) for x in sides
            ),
            sides,
        )
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return c.report()


if __name__ == "__main__":
    raise SystemExit(0 if run() else 1)
