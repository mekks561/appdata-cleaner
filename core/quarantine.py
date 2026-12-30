# -*- coding: utf-8 -*-
"""2.7 隔离区索引与还原（PLAN-2.7）。

职责边界
--------
· **索引**：每次执行清理后追加一条批次记录（`logs/quarantine-YYYYMMDD.jsonl`），
  还原用「事件行」表达，绝不原地改写历史行。
· **定位**：回收站的 `$I` 只用于匹配（原路径 + 时间窗 + 大小），
  **还原目的地只取索引里的原路径**，绝不使用 `$I` 里的字符串。
· **还原**：把 `$R` 搬回原路径；目标已存在同名项一律判冲突并拒绝，
  不覆盖、不改名、不静默跳过；唯一允许的删除是还原成功后的 `$I` 元数据。
· 本模块不判定级别、不签发/消费令牌、不调用删除或执行入口。
"""

import json
import os
import re
import secrets
import shutil
import struct
import time

from . import history
from . import roots as roots_mod
from .fsutil import dir_usage, inside, key, safe_path

FORMAT = "appdata-cleaner-quarantine"
EVENT_FORMAT = "appdata-cleaner-quarantine-event"
FORMAT_VERSION = 1

FILE_RE = re.compile(r"^quarantine-\d{8}\.jsonl$")
ID_RE = re.compile(r"^q-\d{8}-\d{6}-[0-9a-f]{6}$")
EVENT_ID_RE = re.compile(r"^qr-\d{8}-\d{6}-[0-9a-f]{6}$")
I_NAME_RE = re.compile(r"^\$I[0-9A-Za-z]{1,16}$")

MODES = ("recycle", "move", "permanent")
RESTORE_MODE = "quarantine-restore"  # history.trend 把它计为负贡献
MAX_ITEMS = 2000  # 单条明细上限（超出则不给一键还原）
MAX_BYTES = 20 * 1024 * 1024  # 单日索引文件上限
KEEP_DAYS = 30
KEEP_RECORDS = 2000
MAX_RESTORE = 200  # 单次还原请求最多条数
MATCH_WINDOW = 300  # $I 删除时间与记录时间的允许偏差（秒）
RECYCLE_PARSE_MAX = 4000  # 单次最多解析的 $I 数量
RECYCLE_BUDGET_MS = 300  # $I 解析总预算
PATH_MAX = 4096
MAX_DETAIL = 2000

MSG_CONFLICT = "目标已存在同名项，已拒绝（未覆盖）"


def new_id(now=None):
    ts = time.localtime(now)
    return "q-%s-%s" % (time.strftime("%Y%m%d-%H%M%S", ts), secrets.token_hex(3))


def new_event_id(now=None):
    ts = time.localtime(now)
    return "qr-%s-%s" % (time.strftime("%Y%m%d-%H%M%S", ts), secrets.token_hex(3))


def path_for(log_dir, now=None):
    return os.path.join(
        log_dir, "quarantine-%s.jsonl" % time.strftime("%Y%m%d", time.localtime(now))
    )


def _append(log_dir, rec):
    """追加一行；任何异常都不影响主流程（审计失败不阻塞清理）。"""
    try:
        os.makedirs(log_dir, exist_ok=True)
        p = path_for(log_dir, rec.get("epoch"))
        if os.path.exists(p) and os.path.getsize(p) > MAX_BYTES:
            return False
        line = json.dumps(rec, ensure_ascii=False, separators=(",", ":"))
        with open(p, "a", encoding="utf-8") as f:
            f.write(line + "\n")
        return True
    except Exception:
        return False


# ---------------- 写索引 ----------------


def _clean_items(items):
    out = []
    for it in items or ():
        if not isinstance(it, dict):
            continue
        p = it.get("p")
        if not isinstance(p, str) or not p or len(p) > PATH_MAX:
            continue
        try:
            size = int(it.get("size") or 0)
        except (TypeError, ValueError):
            size = 0
        out.append(
            {
                "p": p,
                "ok": bool(it.get("ok")),
                "size": max(0, size),
                "level": str(it.get("level") or "")[:16],
                "ruleId": str(it.get("ruleId") or "")[:64],
                "msg": str(it.get("msg") or "")[:200],
            }
        )
    return out


def record(
    log_dir,
    mode,
    root,
    items,
    manifest_id="",
    ruleset_hash="",
    app_version="",
    source="",
    now=None,
):
    """追加一条批次记录，返回批次 ID；失败返回空串。"""
    now = time.time() if now is None else now
    if mode not in MODES:
        return ""
    all_items = _clean_items(items)
    if not all_items:
        return ""
    truncated = len(all_items) > MAX_ITEMS
    kept = all_items[:MAX_ITEMS]
    ok_items = [it for it in kept if it["ok"]]
    rec = {
        "format": FORMAT,
        "version": FORMAT_VERSION,
        "id": new_id(now),
        "createdAt": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
        "epoch": int(now),
        "appVersion": str(app_version or "")[:32],
        "mode": mode,
        "source": str(source or "")[:32],
        "root": str(root or "")[:PATH_MAX],
        "rulesetHash": str(ruleset_hash or "")[:80],
        "manifestId": str(manifest_id or ""),
        "recoverable": bool(mode in ("recycle", "move") and ok_items and not truncated),
        "itemsTruncated": truncated,
        "totals": {
            "count": len(all_items),
            "bytes": sum(it["size"] for it in ok_items),
            "okCount": len(ok_items),
            "failCount": len(all_items) - len(ok_items),
        },
        "items": kept,
    }
    if not _append(log_dir, rec):
        return ""
    prune(log_dir)
    return rec["id"]


# ---------------- 读索引 ----------------


def _day_files(log_dir, keep_days=KEEP_DAYS):
    try:
        names = [n for n in os.listdir(log_dir) if FILE_RE.match(n)]
    except OSError:
        return []
    cutoff = time.strftime("%Y%m%d", time.localtime(time.time() - max(1, keep_days) * 86400))
    names = [n for n in names if n[11:19] >= cutoff]
    names.sort(reverse=True)
    return [os.path.join(log_dir, n) for n in names]


def _load(log_dir, keep_days=KEEP_DAYS, max_records=KEEP_RECORDS):
    """返回 (creates, events)；creates 按时间倒序。坏行一律跳过。"""
    creates, events = [], []
    for p in _day_files(log_dir, keep_days):
        try:
            with open(p, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        d = json.loads(line)
                    except Exception:
                        continue
                    if not isinstance(d, dict) or d.get("version") != FORMAT_VERSION:
                        continue
                    if d.get("format") == FORMAT:
                        if _valid_create(d):
                            creates.append(d)
                    elif d.get("format") == EVENT_FORMAT:
                        if _valid_event(d):
                            events.append(d)
        except OSError:
            continue
    creates.sort(key=lambda x: x.get("epoch") or 0, reverse=True)
    return creates[:max_records], events


def _valid_create(d):
    if not isinstance(d.get("id"), str) or not ID_RE.match(d["id"]):
        return False
    if d.get("mode") not in MODES:
        return False
    if not isinstance(d.get("root"), str) or len(d["root"]) > PATH_MAX:
        return False
    if not isinstance(d.get("items"), list) or len(d["items"]) > MAX_ITEMS:
        return False
    if not isinstance(d.get("totals"), dict):
        return False
    for it in d["items"]:
        if not isinstance(it, dict):
            return False
        if not isinstance(it.get("p"), str) or not it["p"] or len(it["p"]) > PATH_MAX:
            return False
        if not isinstance(it.get("ok"), bool):
            return False
    return True


def _valid_event(d):
    if not isinstance(d.get("id"), str) or not EVENT_ID_RE.match(d["id"]):
        return False
    if not isinstance(d.get("quarantineId"), str) or not ID_RE.match(d["quarantineId"]):
        return False
    if not isinstance(d.get("results"), list):
        return False
    for r in d["results"]:
        if not isinstance(r, dict) or not isinstance(r.get("p"), str):
            return False
    return True


def _events_for(events, qid):
    out = [e for e in events if e.get("quarantineId") == qid]
    out.sort(key=lambda x: x.get("epoch") or 0)
    return out


def _restored_map(evs):
    done, failed = {}, {}
    for e in evs:
        for r in e.get("results") or ():
            k = key(r.get("p") or "")
            if r.get("ok"):
                done[k] = r
            else:
                failed[k] = str(r.get("msg") or "")
    return done, failed


def _summary(rec, evs):
    items = rec.get("items") or []
    ok_items = [it for it in items if it.get("ok")]
    done, _failed = _restored_map(evs)
    restored = sum(1 for it in ok_items if key(it["p"]) in done)
    if rec.get("mode") == "permanent":
        status = "permanent"
    elif not ok_items:
        status = "empty"
    elif restored >= len(ok_items):
        status = "restored"
    elif restored:
        status = "partial"
    elif rec.get("recoverable") and not rec.get("itemsTruncated"):
        status = "available"
    else:
        status = "unavailable"
    return {
        "id": rec.get("id"),
        "createdAt": rec.get("createdAt") or "",
        "epoch": rec.get("epoch") or 0,
        "mode": rec.get("mode"),
        "source": rec.get("source") or "",
        "root": rec.get("root") or "",
        "rulesetHash": rec.get("rulesetHash") or "",
        "manifestId": rec.get("manifestId") or "",
        "recoverable": bool(rec.get("recoverable")),
        "itemsTruncated": bool(rec.get("itemsTruncated")),
        "count": int((rec.get("totals") or {}).get("count") or 0),
        "bytes": int((rec.get("totals") or {}).get("bytes") or 0),
        "okCount": int((rec.get("totals") or {}).get("okCount") or 0),
        "failCount": int((rec.get("totals") or {}).get("failCount") or 0),
        "restoredCount": restored,
        "remainingCount": max(0, len(ok_items) - restored),
        "status": status,
    }


def list_records(log_dir, limit=50):
    limit = max(1, min(200, int(limit or 50)))
    creates, events = _load(log_dir)
    items = [_summary(r, _events_for(events, r["id"])) for r in creates[:limit]]
    return {"items": items, "total": len(creates), "truncated": len(creates) > len(items)}


# ---------------- 回收站条目 ----------------

_FILETIME_EPOCH = 116444736000000000


def _drive_of(path):
    try:
        return os.path.splitdrive(os.path.abspath(path))[0]
    except Exception:
        return ""


def _sid_dirs(drive):
    root = os.path.join(drive + os.sep, "$Recycle.Bin")
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return []
    out = []
    for n in names:
        p = os.path.join(root, n)
        if os.path.isdir(p):
            out.append(p)
    return out


def _parse_i_file(path):
    """解析 `$I` 元数据。只取「原路径 / 大小 / 删除时间 / 是否目录」。"""
    try:
        with open(path, "rb") as f:
            raw = f.read(8192)
    except OSError:
        return None
    if len(raw) < 28:
        return None
    try:
        ver, size, ft = struct.unpack_from("<QQQ", raw, 0)
        n = struct.unpack_from("<I", raw, 24)[0]
    except struct.error:
        return None
    if ver not in (1, 2) or n <= 0 or n > PATH_MAX:
        return None
    off = 28
    if off + n * 2 > len(raw):
        return None
    try:
        name = raw[off : off + n * 2].decode("utf-16-le", "strict").rstrip("\x00")
    except UnicodeDecodeError:
        return None
    if not name:
        return None
    off += n * 2
    is_dir = False
    if ver == 2 and off + 4 <= len(raw):
        try:
            m = struct.unpack_from("<I", raw, off)[0]
        except struct.error:
            m = 0
        is_dir = bool(m) and 0 < m <= PATH_MAX and off + 4 + m * 2 <= len(raw)
    try:
        epoch = int(ft // 10000000 - _FILETIME_EPOCH // 10000000) if ft else 0
    except Exception:
        epoch = 0
    return {"path": name, "size": int(size), "epoch": epoch, "is_dir": is_dir}


def scan_recycle_entries(drive, base=None, budget_ms=RECYCLE_BUDGET_MS, now=None):
    """扫描回收站元数据。base 用于测试注入「假回收站」（SID 目录）。"""
    now = time.time() if now is None else now
    deadline = now + max(1, int(budget_ms)) / 1000.0
    dirs = [base] if base else _sid_dirs(drive)
    entries, partial, ok = [], False, False
    for d in dirs:
        try:
            with os.scandir(safe_path(d)) as it:
                for e in it:
                    if not I_NAME_RE.match(e.name):
                        continue
                    if len(entries) >= RECYCLE_PARSE_MAX or time.time() > deadline:
                        partial = True
                        break
                    try:
                        if not e.is_file(follow_symlinks=False):
                            continue
                    except OSError:
                        continue
                    info = _parse_i_file(e.path)
                    if not info:
                        continue
                    entries.append(dict(info, i=e.path, r=os.path.join(d, "$R" + e.name[2:])))
            ok = True
        except OSError:
            continue
        if partial:
            break
    return {"ok": ok, "entries": entries, "partial": partial}


def _match_entry(entries, p, epoch, size):
    k = key(p)
    cands = [e for e in entries if key(e.get("path") or "") == k]
    if not cands:
        return None, "missing"
    if epoch:
        near = [e for e in cands if e.get("epoch") and abs(e["epoch"] - epoch) <= MATCH_WINDOW]
        if near:
            cands = near
    if len(cands) > 1 and size:
        same = [e for e in cands if not e.get("is_dir") and e.get("size") == size]
        if len(same) == 1:
            return same[0], "available"
    if len(cands) == 1:
        return cands[0], "available"
    return None, "ambiguous"


def _unlink_recycle_meta(path):
    """唯一允许的删除：回收站 `$I` 元数据。调用方已保证与本次 `$R` 同名。"""
    name = os.path.basename(path)
    grand = os.path.basename(os.path.dirname(os.path.dirname(path))).lower()
    if not I_NAME_RE.match(name) or grand != "$recycle.bin":
        raise OSError("拒绝删除非回收站元数据：%s" % path)
    os.remove(path)


# ---------------- 明细 / 状态 ----------------


def _find(log_dir, qid):
    creates, events = _load(log_dir)
    for r in creates:
        if r.get("id") == qid:
            return r, _events_for(events, qid)
    return None, []


def detail(log_dir, qid, recycle_base=None):
    if not isinstance(qid, str) or not ID_RE.match(qid):
        return None
    rec, evs = _find(log_dir, qid)
    if not rec:
        return None
    done, failed = _restored_map(evs)
    items = rec.get("items") or []
    entries, partial = [], False
    if rec.get("mode") == "recycle":
        res = scan_recycle_entries(_drive_of(rec.get("root") or ""), base=recycle_base)
        entries, partial = res["entries"], res["partial"]
    out = []
    for it in items:
        p = it["p"]
        st, reason, target = "unavailable", "", ""
        if not it.get("ok"):
            st, reason = "failed", it.get("msg") or "当时执行失败"
        elif rec.get("mode") == "permanent":
            st, reason = "permanent", "永久删除，不可还原"
        elif key(p) in done:
            st, target = "restored", done[key(p)].get("target") or p
        elif rec.get("itemsTruncated"):
            st, reason = "truncated", "该批次明细不完整，无法一键还原"
        elif rec.get("mode") == "recycle":
            e, m = _match_entry(entries, p, it.get("epoch") or rec.get("epoch"), it.get("size"))
            if m == "available" and e:
                if os.path.exists(safe_path(p)):
                    st, reason = "occupied", MSG_CONFLICT
                else:
                    st, reason = "available", ""
            elif m == "ambiguous":
                st, reason = "ambiguous", "存在多个同名回收站条目，请到回收站手动还原"
            else:
                st, reason = "missing", "回收站里已找不到该项（可能已被清空或手动还原）"
        elif rec.get("mode") == "move":
            if not rec.get("manifestId"):
                st, reason = "missing", "缺少撤销清单"
            elif os.path.exists(safe_path(p)):
                st, reason = "occupied", MSG_CONFLICT
            else:
                st, reason = "available", ""
        if key(p) in failed and st not in ("restored",):
            reason = failed[key(p)] or reason
        out.append(
            {
                "p": p,
                "size": int(it.get("size") or 0),
                "level": it.get("level") or "",
                "ruleId": it.get("ruleId") or "",
                "status": st,
                "reason": reason,
                "target": target,
            }
        )
    view = _summary(rec, evs)
    view["items"] = out[:MAX_DETAIL]
    view["partialCheck"] = partial
    return view


# ---------------- 还原 ----------------


def _manifest_map(data):
    out = {}
    for it in (data or {}).get("items") or ():
        frm, to = it.get("from") or "", it.get("to") or ""
        if frm and to:
            out[key(frm)] = {"from": frm, "to": to, "size": it.get("size") or 0}
    return out


def _move_item(src, dest):
    """把 src 搬到 dest：目标已存在一律冲突，不覆盖、不改名。"""
    if os.path.exists(safe_path(dest)):
        return False, MSG_CONFLICT
    parent = os.path.dirname(dest)
    if parent:
        os.makedirs(safe_path(parent), exist_ok=True)
    shutil.move(safe_path(src), safe_path(dest))
    if not os.path.exists(safe_path(dest)):
        return False, "搬回后目标路径仍不存在"
    return True, ""


def restore(
    log_dir,
    qid,
    items=None,
    user_home=None,
    registered=None,
    recycle_base=None,
    now=None,
):
    """还原一个批次（items=None 表示整批）。返回 dict；`code` 用于 HTTP 映射。"""
    now = time.time() if now is None else now
    if not isinstance(qid, str) or not ID_RE.match(qid):
        return {"ok": False, "code": 400, "error": "批次 ID 非法"}
    rec, evs = _find(log_dir, qid)
    if not rec:
        return {"ok": False, "code": 404, "error": "隔离区记录不存在或已被清理"}
    if rec.get("mode") == "permanent":
        return {"ok": False, "code": 400, "error": "永久删除无法还原"}
    rec_root = rec.get("root") or ""
    if not rec_root or not os.path.isabs(rec_root):
        return {"ok": False, "code": 400, "error": "记录根目录非法，已拒绝还原"}
    if not user_home or not roots_mod.scan_allowed(rec_root, user_home, registered or []):
        return {"ok": False, "code": 400, "error": "记录根目录已不在允许范围内，已拒绝还原"}

    ok_items = [it for it in (rec.get("items") or []) if it.get("ok")]
    by_key = {key(it["p"]): it for it in ok_items}
    if items is None:
        if rec.get("itemsTruncated"):
            return {"ok": False, "code": 400, "error": "该批次明细不完整，无法一键还原"}
        chosen = ok_items
    else:
        if not isinstance(items, list) or not items:
            return {"ok": False, "code": 400, "error": "items 必须是路径数组或省略"}
        if len(items) > MAX_RESTORE:
            return {"ok": False, "code": 400, "error": "单次最多还原 %d 项" % MAX_RESTORE}
        bad = [p for p in items if not isinstance(p, str) or not p or len(p) > PATH_MAX]
        if bad:
            return {"ok": False, "code": 400, "error": "items 必须是非空字符串数组"}
        unknown = [p for p in items if key(p) not in by_key]
        if unknown:
            return {
                "ok": False,
                "code": 400,
                "error": "包含不在该批次内的路径",
                "details": unknown[:20],
            }
        seen, chosen = set(), []
        for p in items:
            k = key(p)
            if k not in seen:
                seen.add(k)
                chosen.append(by_key[k])

    done, _failed = _restored_map(evs)
    entries = []
    if rec.get("mode") == "recycle":
        res = scan_recycle_entries(_drive_of(rec_root), base=recycle_base)
        if not res["ok"]:
            return {"ok": False, "code": 400, "error": "无法读取回收站（可能无权限）"}
        entries = res["entries"]
    manifest = {}
    if rec.get("mode") == "move":
        data = history.load_manifest(log_dir, rec.get("manifestId") or "")
        if not data:
            return {"ok": False, "code": 400, "error": "撤销清单不存在或格式非法"}
        manifest = _manifest_map(data)

    free_root = rec_root if os.path.isdir(safe_path(rec_root)) else _drive_of(rec_root) + os.sep
    before = dir_usage(free_root)["free"]
    results, restored_bytes, newly = [], 0, 0

    for it in chosen:
        p = it["p"]
        size = int(it.get("size") or 0)
        if key(p) in done:
            results.append(
                {
                    "p": p,
                    "ok": True,
                    "size": 0,
                    "target": done[key(p)].get("target") or p,
                    "msg": "该项此前已还原",
                }
            )
            continue
        if not inside(rec_root, p):
            results.append(
                {"p": p, "ok": False, "size": 0, "msg": "原路径不在记录根目录内，已拒绝"}
            )
            continue
        if os.path.exists(safe_path(p)):
            results.append({"p": p, "ok": False, "size": 0, "msg": MSG_CONFLICT})
            continue
        try:
            if rec.get("mode") == "recycle":
                e, m = _match_entry(entries, p, it.get("epoch") or rec.get("epoch"), it.get("size"))
                if not e:
                    msg = (
                        "存在多个同名回收站条目，请到回收站手动还原"
                        if m == "ambiguous"
                        else "回收站里已找不到该项（可能已被清空或手动还原）"
                    )
                    results.append({"p": p, "ok": False, "size": 0, "msg": msg})
                    continue
                src, meta = e["r"], e["i"]
            else:
                mi = manifest.get(key(p))
                if not mi:
                    results.append({"p": p, "ok": False, "size": 0, "msg": "撤销清单里没有该项"})
                    continue
                src, meta = mi["to"], ""
            if not os.path.exists(safe_path(src)):
                results.append(
                    {"p": p, "ok": False, "size": 0, "msg": "备份已不存在（可能已被删除）"}
                )
                continue
            ok, msg = _move_item(src, p)
            if not ok:
                results.append({"p": p, "ok": False, "size": 0, "msg": msg})
                continue
            note = ""
            if meta:
                try:
                    _unlink_recycle_meta(meta)
                except OSError:
                    note = "（回收站元数据未清理，不影响文件）"
            restored_bytes += size
            newly += 1
            results.append(
                {"p": p, "ok": True, "size": size, "target": p, "msg": "已还原到原路径" + note}
            )
        except Exception as ex:
            results.append({"p": p, "ok": False, "size": 0, "msg": "还原失败：%s" % ex})
        time.sleep(0.03)

    after = dir_usage(free_root)["free"]
    ev = {
        "format": EVENT_FORMAT,
        "version": FORMAT_VERSION,
        "id": new_event_id(now),
        "quarantineId": qid,
        "at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
        "epoch": int(now),
        "mode": RESTORE_MODE,
        "results": results,
        "okCount": sum(1 for r in results if r["ok"]),
        "failCount": sum(1 for r in results if not r["ok"]),
        "bytes": restored_bytes,
    }
    if results:
        _append(log_dir, ev)
        prune(log_dir)

    return {
        "ok": True,
        "id": qid,
        "results": results,
        "restoredCount": newly,
        "okCount": ev["okCount"],
        "failCount": ev["failCount"],
        "restoredBytes": restored_bytes,
        "freeBefore": before,
        "freeAfter": after,
        "remaining": max(
            0, len(ok_items) - sum(1 for it in ok_items if key(it["p"]) in done) - newly
        ),
        "eventId": ev["id"] if results else "",
    }


# ---------------- 保留策略 ----------------


def prune(log_dir, keep_days=KEEP_DAYS, keep_records=KEEP_RECORDS):
    """删除过期日文件；总记录数超过上限时从最旧的文件开始删。"""
    try:
        names = sorted([n for n in os.listdir(log_dir) if FILE_RE.match(n)], reverse=True)
    except OSError:
        return
    cutoff = time.strftime("%Y%m%d", time.localtime(time.time() - max(1, keep_days) * 86400))
    kept = 0
    for name in names:
        p = os.path.join(log_dir, name)
        day = name[11:19]
        if day < cutoff or kept >= keep_records:
            try:
                os.remove(p)
            except OSError:
                pass
            continue
        n = 0
        try:
            with open(p, "r", encoding="utf-8") as f:
                for line in f:
                    if ('"format":"%s"' % FORMAT) in line:
                        n += 1
        except OSError:
            n = 0
        kept += n
