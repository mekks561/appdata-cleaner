# -*- coding: utf-8 -*-
"""AppData 磁盘清理助手 —— 本地服务入口（v1.2.0）

只做三件事：路由、安全校验、静态文件。业务在 core/ 里。
仅使用 Python 标准库；服务只绑定 127.0.0.1，且只允许操作扫描根目录内部。
默认删除动作 = 移入回收站，不物理删除。
"""

import json
import os
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

if sys.version_info < (3, 9):
    sys.stderr.write("需要 Python 3.9 或更高版本，当前为 %s\n" % sys.version.split()[0])
    sys.exit(1)

APP_NAME = "AppData 磁盘清理助手"
APP_VERSION = "2.8.0"
BUILD = "2026-12-23"

import cli  # noqa: E402  —— 1.6 命令行入口（顶层导入确保 PyInstaller 收进包）

try:
    from core import (  # noqa: E402
        actions,
        autoclean,  # noqa: E402
        config,
        dupfind,
        guide,
        history,
        quarantine,
        report,
        rulepkg,
        rules,
        ruleset,
        scan,
        snapshot,
    )
except Exception as _ruleset_ex:  # 2.6 内置规则集损坏 → fail-closed
    if type(_ruleset_ex).__name__ != "RulesetError":
        raise
    sys.stderr.write("内置规则集加载失败，已停止启动：%s\n" % _ruleset_ex)
    sys.exit(2)
from core import gui as gui_mod  # noqa: E402  —— 2.1 桌面窗口薄壳（延迟导入 webview）
from core import roots as roots_mod  # noqa: E402  —— 1.9 多根校验单点
from core.dupfind import DUP  # noqa: E402
from core.errors import classify_error  # noqa: E402
from core.fsutil import dir_usage, inside, safe_path, tree_size  # noqa: E402
from core.fsutil import key as fs_key  # noqa: E402
from core.store import STATE, TOKENS  # noqa: E402

APP_DIR = os.path.dirname(os.path.abspath(__file__))
# PyInstaller onefile：静态资源在解压目录（只读），config/logs/cache 必须放 exe 旁边（可写）
FROZEN = getattr(sys, "frozen", False)
RESOURCE_DIR = getattr(sys, "_MEIPASS", APP_DIR)
if FROZEN:
    APP_DIR = os.path.dirname(os.path.abspath(sys.executable))
STATIC_DIR = os.path.join(RESOURCE_DIR, "static")
LOG_DIR = os.path.join(APP_DIR, "logs")
DATA_DIR = os.path.join(APP_DIR, "cache")

# ---- 设置中心（1.3 R3）：启动读配置，端口/dest 默认值从 config.json 来 ----
CFG_PATH = config.config_path(APP_DIR)
CFG, CFG_WARNINGS = config.load(APP_DIR)
rules.apply_user_rules(CFG["rules"])

PORT = int(os.environ.get("APP_PORT") or CFG["port"])

USER_HOME = os.path.expanduser("~")
DEFAULT_ROOT = os.path.join(USER_HOME, "AppData")

MAX_BODY = 1024 * 1024
ALLOWED_HOSTS = {"127.0.0.1:%d" % PORT, "localhost:%d" % PORT, "127.0.0.1", "localhost"}
ALLOWED_ORIGINS = {"http://127.0.0.1:%d" % PORT, "http://localhost:%d" % PORT}

# 一键清理（R2）：清单由服务端从扫描树枚举，不信任客户端传来的任何列表
ONECLICK_MAX = 300
ONECLICK_CONFIRM = "一键清理"

# 扫描树的体积索引，展开时命中即 0 IO
_IDX = {"key": None, "map": {}}


def _tree_index():
    """展开用的体积索引：全深度旁文件优先，缺失/不匹配再回退扫描树。

    2.7 M5：扫描时把每个目录的体积（含超出 maxDepth 的层）写进
    `snapshot-<hash>.sizes.json`；这里用「批次时间一致」确认它就是本轮结果，
    对不上就退回原来的 index_tree（深层目录重新退回现场预算统计）。
    依旧按 scannedAt 缓存，同一批结果只解析一次。
    """
    res = STATE.result()
    if not res:
        return {}
    key = res.get("scannedAt")
    if _IDX["key"] != key:
        _IDX["key"] = key
        sizes = snapshot.load_sizes(DATA_DIR, res.get("root") or DEFAULT_ROOT, key)
        _IDX["map"] = sizes or scan.index_tree(res.get("tree"))
    return _IDX["map"]


def is_admin():
    try:
        import ctypes

        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _launch_scan(root, depth, hot, big, fresh):
    """在后台线程跑一次扫描（路由与启动预热共用）。调用方保证参数已校验。"""
    holder = {}

    def begin(ctx, r):
        holder["ctx"] = ctx
        STATE.begin(ctx, r)

    def finish(result, ex):
        ctx = holder.get("ctx")
        if ex is not None:
            STATE.fail(getattr(ctx, "phase", "扫描失败"))
        else:
            STATE.finish(result=result)

    def job():
        try:
            scan.run_scan(
                root,
                depth,
                hot,
                big,
                on_begin=begin,
                on_finish=finish,
                fresh=fresh,
                cache_dir=DATA_DIR,
            )
        except Exception:
            pass

    threading.Thread(target=job, daemon=True).start()


def write_log(mode, dest, results, freed, before, after, manifest_id="", quarantine_id=""):
    """人类可读日志（保留 1.0 格式）+ 结构化历史（R11）。"""
    header = "===== %s  v%s  mode=%s  freed=%d  free %d -> %d" % (
        time.strftime("%Y-%m-%d %H:%M:%S"),
        APP_VERSION,
        mode,
        freed,
        before,
        after,
    )
    lines = []
    if dest:
        lines.append("dest=%s" % dest)
    if manifest_id:
        lines.append("manifest=%s" % manifest_id)
    if quarantine_id:
        lines.append("quarantine=%s" % quarantine_id)
    for r in results:
        lines.append("[%s] %s  %s" % ("OK" if r["ok"] else "FAIL", r["p"], r["msg"]))
    history.append_text(LOG_DIR, header, lines)
    history.append(
        LOG_DIR,
        {
            "mode": mode,
            "dest": dest or "",
            "manifestId": manifest_id,
            "quarantineId": quarantine_id,
            "count": len(results),
            "ok": sum(1 for r in results if r["ok"]),
            "fail": sum(1 for r in results if not r["ok"]),
            "freed": freed,
            "freedBySize": sum(r.get("size") or 0 for r in results if r["ok"]),
            "version": APP_VERSION,
            "items": [{"p": r["p"], "ok": r["ok"], "msg": r["msg"]} for r in results],
        },
    )


# ---- 2.7 隔离区：执行后写索引（单点；失败不阻塞清理） ----


def _quarantine_items(results):
    items = []
    for r in results or ():
        if not isinstance(r, dict):
            continue
        p = r.get("p") or ""
        try:
            info = rules.classify(p) if p else {}
        except Exception:
            info = {}
        items.append(
            {
                "p": p,
                "ok": bool(r.get("ok")),
                "size": r.get("size") or 0,
                "level": info.get("level") or "",
                "ruleId": info.get("ruleId") or "",
                "msg": r.get("msg") or "",
            }
        )
    return items


def _record_quarantine(mode, source, root, results, manifest_id=""):
    """写一条隔离区批次记录。任何异常都吞掉（审计失败不影响清理结果）。"""
    try:
        return quarantine.record(
            LOG_DIR,
            mode,
            root,
            _quarantine_items(results),
            manifest_id=manifest_id,
            ruleset_hash=(ruleset.info() or {}).get("hash") or "",
            app_version=APP_VERSION,
            source=source,
        )
    except Exception:
        return ""


# ---- 一键清理 / 自动清理 共用服务端单点（V4-R1 不变量 1：仅 safe） ----


def collect_safe_items():
    """从扫描树枚举所有「安全缓存且可删」的目录。

    · 只认扫描树节点自带的 level/deletable（判定单点在 rules.py）；
    · 命中即停：父目录将整体清理，不再枚举其子目录（避免重复计入）；
    · s<=0 的空目录无清理价值，跳过；
    · 扫描树是上次扫描的快照，已不存在的路径直接跳过 ——
      否则「清理 → 再预览」还会把刚删完的目录又列出来。
    无扫描结果返回 None。
    """
    res = STATE.result()
    if not res:
        return None
    items = []

    def rec(node):
        if len(items) >= ONECLICK_MAX:
            return
        if not node or node.get("s", 0) <= 0:
            return
        p = node.get("p") or ""
        if not os.path.exists(safe_path(p)):
            return
        if node.get("level") == "safe" and node.get("deletable") is not False:
            items.append(node)
            return  # 整目录清掉，子项不再重复列出
        for k in node.get("kids") or ():
            rec(k)

    rec(res.get("tree"))
    items.sort(key=lambda x: -x["s"])
    return items


# ---- 2.5 预演报告：候选枚举（只读；体积优先取扫描快照） ----
REHEARSAL_SIZE_BUDGET_MS = 1500


def _rehearsal_scan_items(res):
    """整份预演：hot + big + 一键清理 safe 清单，按路径去重。"""
    seen = set()
    items = []

    def add(p, s):
        k = fs_key(p or "")
        if not k or k in seen:
            return
        seen.add(k)
        items.append({"path": p, "size": s})

    for h in res.get("hot") or ():
        add(h.get("p"), h.get("s"))
    for b in res.get("big") or ():
        add(b.get("p"), b.get("s"))
    for it in collect_safe_items() or ():
        add(it.get("p"), it.get("s"))
    return items


def _rehearsal_selection_items(paths):
    """选中态：体积优先查扫描树索引；未命中再按总预算补算，超时标未知。"""
    idx = _tree_index()
    deadline = time.time() + REHEARSAL_SIZE_BUDGET_MS / 1000.0
    seen = set()
    items = []
    for p in paths:
        k = fs_key(p)
        if not k or k in seen:
            continue
        seen.add(k)
        size = idx.get(k)
        if size is None and time.time() < deadline:
            try:
                size = tree_size(p, deadline)
            except Exception:
                size = None
        items.append({"path": p, "size": size})
    return items


def plan_oneclick():
    """一键清理的清单单点：从扫描树枚举 safe 项 + 二次复核 level。

    CLI 的 --dry-run 与真实执行共用这里，清单不可能漂移。
    返回 (items, error)；items 是扫描树节点（含 p/s/level）。
    """
    items = collect_safe_items()
    if items is None:
        return None, "还没有扫描结果"
    # 再核一遍 level：扫描树是旧的而规则可能已更新（比如刚删掉一条 safe 自定义规则）
    items = [it for it in items if rules.classify(it["p"])["level"] == "safe"]
    if not items:
        return None, "没有可清理的安全缓存项"
    return items, None


def run_oneclick(mode):
    """枚举 + 二次复核 level + 回收站执行 + 写历史。

    手动（oneclick，需确认词）、自动（auto-oneclick，守门见 autoclean.py）
    与 CLI（cli-oneclick）走同一份枚举与复核代码 —— 谁都不可能清得更多。
    返回 (result dict, error str)，二者互斥。
    """
    items, err = plan_oneclick()
    if err:
        return None, err
    paths = [it["p"] for it in items]

    root = STATE.root(DEFAULT_ROOT)
    result = actions.exec_action(paths, "recycle", None, root)
    result["mode"] = mode
    result["manifestId"] = ""
    result["undoable"] = False
    qid = _record_quarantine("recycle", mode, root, result.get("results"))
    result["quarantineId"] = qid

    write_log(
        mode,
        None,
        result["results"],
        result["freed"],
        result["freeBefore"],
        result["freeAfter"],
        quarantine_id=qid,
    )
    return result, None


def _auto_run_fn():
    """调度线程注入的执行动作：跑一次自动清理，返回 (freed, okCount)。

    执行失败（无扫描结果 / 无 safe 项）也写一条 auto-oneclick 历史，
    让设置页「上次自动清理」能披露失败原因，而不是记成「释放 0 项」。
    """
    result, err = run_oneclick(autoclean.RUN_MODE)
    if err:
        history.append(
            LOG_DIR,
            {
                "mode": autoclean.RUN_MODE,
                "error": err,
                "ok": 0,
                "fail": 0,
                "count": 0,
                "freed": 0,
                "freedBySize": 0,
                "version": APP_VERSION,
                "items": [],
            },
        )
        return 0, 0
    freed = result.get("freedBySize") or result.get("freed") or 0
    return freed, sum(1 for r in result["results"] if r["ok"])


def last_auto_run():
    """读历史，返回最近一次自动清理 {at, freed, count, fail, error} 或 None。"""
    for rec in history.read(LOG_DIR, 300):
        if rec.get("mode") == autoclean.RUN_MODE:
            return {
                "at": rec.get("epoch") or 0,
                "freed": rec.get("freedBySize") or rec.get("freed") or 0,
                "count": rec.get("ok") or 0,
                "fail": rec.get("fail") or 0,
                "error": rec.get("error") or "",
            }
    return None


def _scan_epoch():
    """当前扫描结果的 epoch（新鲜度守门用）。"""
    res = STATE.result()
    if not res:
        return None
    ep = res.get("scannedAtEpoch")
    if ep:
        return ep
    # 兼容旧快照：从字符串解析
    try:
        return time.mktime(time.strptime(res.get("scannedAt", ""), "%Y-%m-%d %H:%M:%S"))
    except (ValueError, TypeError):
        return None


SCHEDULER = None  # 自动清理调度线程实例（main 启动后赋值；测试环境为 None）


def auto_status():
    """汇总自动清理状态（UI 披露 + 测试断言用）。"""
    ac = dict(CFG.get("autoClean") or config.DEFAULTS["autoClean"])
    last = last_auto_run()
    scan_epoch = _scan_epoch()
    due, reason = autoclean.is_due(CFG, last["at"] if last else None, scan_epoch)
    # 下次计划时刻：今日/本周计划时刻（已过则明天同时刻，粗略披露即可）
    lt = time.localtime()
    target = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, ac["hour"], 0, 0, 0, 0, -1))
    if lt.tm_hour >= ac["hour"]:
        target += 86400
    sched_err = SCHEDULER.last_error if SCHEDULER else None
    return {
        "enabled": ac.get("enabled", False),
        "interval": ac.get("interval"),
        "hour": ac.get("hour"),
        "lastRun": last,
        "nextRun": int(target) if ac.get("enabled") else None,
        "due": due,
        "reason": reason,
        "scanAge": (int(time.time() - scan_epoch) if scan_epoch else None),
        "fresh": scan_epoch is not None and time.time() - scan_epoch <= autoclean.FRESH_SECONDS,
        "healthy": sched_err is None,
        "lastError": sched_err,
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "AppDataCleaner/" + APP_VERSION
    sys_version = ""
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    # ---------- 响应 ----------
    def _send(self, code, raw, ctype, headers=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        # 2.8 零网络边界由浏览器强制：页面只能加载本机同源资源，
        # 任何误写的外部地址都会被拦下（不是「我们承诺不发请求」而是「发不出去」）。
        # style-src 保留 'unsafe-inline'：现有界面有大量内联 style 属性。
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; font-src 'self'; connect-src 'self'; "
            "base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
        )
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(raw)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, obj, code=200):
        self._send(
            code,
            json.dumps(obj, ensure_ascii=False).encode("utf-8"),
            "application/json; charset=utf-8",
        )

    def _file(self, path, ctype):
        try:
            with open(path, "rb") as f:
                raw = f.read()
        except OSError:
            return self._json({"error": "not found"}, 404)
        self._send(200, raw, ctype)

    # ---------- 安全 ----------
    def _host_ok(self):
        host = (self.headers.get("Host") or "").lower()
        return not host or host in ALLOWED_HOSTS

    def _origin_ok(self):
        """挡住跨站请求：浏览器跨域 POST 一定带 Origin，别站页面伪造直接 403。"""
        origin = (self.headers.get("Origin") or "").rstrip("/")
        if origin:
            return origin in ALLOWED_ORIGINS
        ref = self.headers.get("Referer") or ""
        if ref:
            base = "/".join(ref.split("/")[:3])
            return base in ALLOWED_ORIGINS
        return True

    def _guard(self, need_origin=False):
        if not self._host_ok():
            self._json({"error": "Host 不被允许"}, 403)
            return False
        if need_origin and not self._origin_ok():
            self._json({"error": "来源不被允许（请通过本机页面操作）"}, 403)
            return False
        return True

    # ---------- GET ----------
    def do_GET(self):
        if not self._guard():
            return
        u = urlparse(self.path)
        if u.path in ("/", "/index.html"):
            return self._file(os.path.join(STATIC_DIR, "index.html"), "text/html; charset=utf-8")
        if u.path == "/style.css":
            return self._file(os.path.join(STATIC_DIR, "style.css"), "text/css; charset=utf-8")
        if u.path == "/app.js":
            return self._file(os.path.join(STATIC_DIR, "app.js"), "text/javascript; charset=utf-8")
        if u.path == "/api/info":
            root = STATE.root(DEFAULT_ROOT)
            return self._json(
                {
                    "app": APP_NAME,
                    "version": APP_VERSION,
                    "build": BUILD,
                    "python": sys.version.split()[0],
                    "os": "%s %s"
                    % (
                        os.name,
                        sys.getwindowsversion().major if hasattr(sys, "getwindowsversion") else "",
                    ),
                    "root": root,
                    "defaultRoot": DEFAULT_ROOT,
                    "userHome": USER_HOME,
                    "disk": dir_usage(root),
                    "admin": is_admin(),
                    "port": PORT,
                    "logDir": LOG_DIR,
                    "dataDir": DATA_DIR,
                    "levels": rules.LEVEL_TEXT,
                    "dest": CFG["dest"],
                    # V4-R5：空间预警阈值由配置单点下发，前端不另设默认值
                    "warnGB": CFG.get("warnGB", config.DEFAULTS["warnGB"]),
                    # 2.8 外观主题：前端据此在 boot 阶段定下 data-theme
                    "theme": CFG.get("theme", config.DEFAULTS["theme"]),
                    "configPath": CFG_PATH,
                    "customRules": rules.user_rule_count(),
                    "ruleset": ruleset.info(),
                    "configWarnings": CFG_WARNINGS,
                    "takeover": "--takeover" in sys.argv[1:],
                }
            )
        if u.path == "/api/scan/status":
            return self._json(STATE.status())
        if u.path == "/api/result":
            res = STATE.result()
            if not res:
                return self._json({"error": "还没有扫描结果"}, 404)
            out = dict(res)
            out["seq"] = STATE.seq()
            return self._json(out)
        if u.path == "/api/diff":
            res = STATE.result()
            if not res:
                return self._json({"error": "还没有扫描结果"}, 404)
            return self._json(res.get("diff") or {"hasBaseline": False})
        if u.path == "/api/ext":
            res = STATE.result()
            if not res:
                return self._json({"error": "还没有扫描结果"}, 404)
            return self._json(
                res.get("ext") or {"types": 0, "items": [], "approx": False, "partial": False}
            )
        if u.path == "/api/history":
            q = parse_qs(u.query or "")
            try:
                limit = int((q.get("limit") or ["50"])[0])
            except ValueError:
                limit = 50
            return self._json({"items": history.read(LOG_DIR, limit), "logDir": LOG_DIR})
        if u.path == "/api/auto/status":
            return self._json(auto_status())
        if u.path == "/api/trend":
            q = parse_qs(u.query or "")
            try:
                days = int((q.get("days") or ["30"])[0])
            except ValueError:
                days = 30
            data = history.trend(LOG_DIR, days)
            return self._json(
                {
                    "days": data,
                    "totalFreed": sum(d["freed"] for d in data),
                    "totalOps": sum(d["ops"] for d in data),
                }
            )
        if u.path == "/api/trash/size":
            return self._json(actions.recycle_bin_size())
        if u.path == "/api/quarantine":
            q = parse_qs(u.query or "")
            try:
                limit = int((q.get("limit") or ["50"])[0])
            except ValueError:
                limit = 50
            return self._json(quarantine.list_records(LOG_DIR, limit))
        if u.path == "/api/quarantine/detail":
            q = parse_qs(u.query or "")
            qid = (q.get("id") or [""])[0]
            if not quarantine.ID_RE.match(qid or ""):
                return self._json({"error": "批次 ID 非法"}, 400)
            d = quarantine.detail(LOG_DIR, qid)
            if not d:
                return self._json({"error": "隔离区记录不存在或已被清理"}, 404)
            return self._json(d)
        if u.path == "/api/dup/status":
            return self._json(DUP.status())
        if u.path == "/api/dup/result":
            res = DUP.result()
            if not res:
                return self._json({"error": "还没有重复文件扫描结果"}, 404)
            out = dict(res)
            out["seq"] = DUP.seq()
            return self._json(out)
        if u.path == "/api/config":
            return self._json(
                {
                    "config": CFG,
                    "path": CFG_PATH,
                    "customRules": rules.user_rule_count(),
                    "ruleset": ruleset.info(),
                }
            )
        if u.path == "/api/roots":
            return self._get_roots()
        if u.path == "/api/rules/export":
            return self._get_rules_export()
        return self._json({"error": "not found"}, 404)

    # ---------- POST ----------
    def do_POST(self):
        # 未预料的异常统一收敛成 JSON 500：客户端不应只看到连接被重置
        try:
            return self._do_post()
        except Exception as ex:
            try:
                self._json({"error": "服务端内部错误", "detail": type(ex).__name__}, 500)
            except Exception:
                pass

    def _do_post(self):
        if not self._guard(need_origin=True):
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length > MAX_BODY:
            # 先把超量请求体读掉（最多两倍上限），否则客户端只会看到连接被重置
            remain = min(length, MAX_BODY * 2)
            while remain > 0:
                chunk = self.rfile.read(min(65536, remain))
                if not chunk:
                    break
                remain -= len(chunk)
            self.close_connection = True
            return self._json({"error": "请求体过大（上限 1 MB）"}, 413)
        body = {}
        if length:
            try:
                body = json.loads(self.rfile.read(length).decode("utf-8"))
            except Exception:
                body = {}
        if not isinstance(body, dict):
            # 合法 JSON 但不是对象（数组/字符串/null）：按空对象处理，
            # 让各端点走自己的「缺字段」校验分支，而不是在 .get() 上崩掉
            body = {}

        u = urlparse(self.path)
        if u.path == "/api/scan":
            return self._post_scan(body)
        if u.path == "/api/list":
            return self._post_list(body)
        if u.path == "/api/preview":
            return self._post_preview(body)
        if u.path == "/api/rehearsal":
            return self._post_rehearsal(body)
        if u.path == "/api/quarantine/restore":
            return self._post_quarantine_restore(body)
        if u.path == "/api/exec":
            return self._post_exec(body)
        if u.path == "/api/undo":
            return self._post_undo(body)
        if u.path == "/api/trash/empty":
            return self._post_trash_empty(body)
        if u.path == "/api/config":
            return self._post_config(body)
        if u.path == "/api/rules/import":
            return self._post_rules_import(body)
        if u.path == "/api/oneclick/preview":
            return self._post_oneclick_preview()
        if u.path == "/api/oneclick":
            return self._post_oneclick(body)
        if u.path == "/api/auto/check":
            return self._post_auto_check()
        if u.path == "/api/restart-admin":
            return self._post_restart_admin()
        if u.path == "/api/unlock-guide":
            return self._post_unlock_guide(body)
        if u.path == "/api/roots/add":
            return self._post_roots_add(body)
        if u.path == "/api/roots/remove":
            return self._post_roots_remove(body)
        if u.path == "/api/dup/scan":
            return self._post_dup_scan(body)
        if u.path == "/api/dup/clean":
            return self._post_dup_clean(body)
        if u.path == "/api/openrecyclebin":
            try:
                os.system("explorer.exe shell:RecycleBinFolder")
                return self._json({"ok": True})
            except Exception as ex:
                return self._json({"error": str(ex)}, 500)
        if u.path == "/api/open":
            return self._post_open(body)
        return self._json({"error": "not found"}, 404)

    # ---------- 路由实现 ----------
    def _post_unlock_guide(self, body):
        """解锁引导（v1.8）：只下发说明与官方链接，零 IO、零执行（PLAN-1.8 §4）。"""
        st, out = guide.build_guide(body.get("path"))
        return self._json(out, st)

    # ---------- 多根目录（1.9；2.4 起支持跨盘根）----------
    def _roots_list(self):
        """视图：内置默认根恒排第一，用户登记根随后。"""
        items = [
            {
                "path": DEFAULT_ROOT,
                "label": "AppData（默认）",
                "default": True,
                "outsideHome": False,
            }
        ]
        for r in CFG.get("roots") or []:
            items.append(
                {
                    "path": r["path"],
                    "label": r.get("label") or os.path.basename(r["path"]),
                    "default": False,
                    "outsideHome": not inside(USER_HOME, r["path"]),
                }
            )
        return items

    def _get_roots(self):
        return self._json(
            {
                "roots": self._roots_list(),
                "defaultRoot": DEFAULT_ROOT,
                "userHome": USER_HOME,
                "max": roots_mod.MAX_ROOTS,
                "current": STATE.root(DEFAULT_ROOT),
            }
        )

    def _save_roots(self, new_list):
        """根列表落盘单点：validate → config.save(.bak) → 更新内存。"""
        global CFG, CFG_WARNINGS
        cfg, errs, warns = config.validate(dict(CFG, roots=new_list))
        if errs:
            return self._json({"error": "扫描根未保存", "details": errs}, 400)
        err = config.save(APP_DIR, cfg)
        if err:
            return self._json({"error": err}, 500)
        CFG, CFG_WARNINGS = cfg, warns
        return self._json({"ok": True, "roots": self._roots_list(), "warnings": warns})

    def _post_roots_add(self, body):
        cur = list(CFG.get("roots") or [])
        if len(cur) >= roots_mod.MAX_ROOTS:
            return self._json({"error": "扫描根最多 %d 个" % roots_mod.MAX_ROOTS}, 400)
        existing = [x["path"] for x in self._roots_list()]
        item, err = roots_mod.validate_item(
            body.get("path"), USER_HOME, existing, body.get("label")
        )
        if err:
            return self._json({"error": err}, 400)
        cur.append(item)
        return self._save_roots(cur)

    def _post_roots_remove(self, body):
        target = roots_mod.norm(body.get("path"))
        if target is None:
            return self._json({"error": "path 非法"}, 400)
        if target.lower() == roots_mod.norm(DEFAULT_ROOT).lower():
            return self._json({"error": "内置默认根不能删除"}, 400)
        cur = list(CFG.get("roots") or [])
        kept = [r for r in cur if (roots_mod.norm(r["path"]) or "").lower() != target.lower()]
        if len(kept) == len(cur):
            return self._json({"error": "该扫描根不存在"}, 400)
        return self._save_roots(kept)

    @staticmethod
    def _int_field(body, name, default, lo, hi):
        """读整数参数：缺省取默认；类型/范围非法返回错误文案（不抛异常）。"""
        raw = body.get(name)
        if raw is None or raw == "":
            return default, None
        if isinstance(raw, bool) or not isinstance(raw, (int, str)):
            return None, "%s 必须是整数" % name
        try:
            v = int(raw)
        except (TypeError, ValueError):
            return None, "%s 必须是整数" % name
        if v < lo or v > hi:
            return None, "%s 必须在 %d-%d 之间" % (name, lo, hi)
        return v, None

    @staticmethod
    def _num_field(body, name, default, lo, hi):
        """读浮点参数：缺省取默认；类型/范围非法返回错误文案（不抛异常）。"""
        raw = body.get(name)
        if raw is None or raw == "":
            return default, None
        if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
            return None, "%s 必须是数字" % name
        try:
            v = float(raw)
        except (TypeError, ValueError):
            return None, "%s 必须是数字" % name
        if v < lo or v > hi:
            return None, "%s 必须在 %s-%s 之间" % (name, lo, hi)
        return v, None

    def _post_scan(self, body):
        if STATE.running():
            return self._json({"error": "扫描进行中，请稍候"}, 409)
        raw_root = body.get("root")
        if raw_root not in (None, "") and not isinstance(raw_root, str):
            return self._json({"error": "root 必须是字符串路径"}, 400)
        root = os.path.abspath(raw_root or DEFAULT_ROOT)
        if not roots_mod.scan_allowed(root, USER_HOME, [r["path"] for r in CFG.get("roots") or []]):
            return self._json({"error": "只允许扫描当前用户目录或已登记的常用根目录下的路径"}, 403)
        if not os.path.isdir(root):
            return self._json({"error": "目录不存在"}, 400)

        depth, err_depth = self._int_field(body, "maxDepth", 3, 1, 6)
        hot, err_hot = self._num_field(body, "hotMB", 50.0, 0.001, 102400.0)
        big, err_big = self._num_field(body, "bigMB", 100.0, 0.001, 102400.0)
        err = err_depth or err_hot or err_big
        if err:
            return self._json({"error": err}, 400)
        fresh = bool(body.get("fresh"))
        _launch_scan(root, depth, hot, big, fresh)
        return self._json({"ok": True, "version": APP_VERSION, "root": root, "fresh": fresh})

    def _post_list(self, body):
        p = body.get("path") or ""
        if not isinstance(p, str):
            return self._json({"error": "path 必须是字符串"}, 400)
        root = STATE.root(DEFAULT_ROOT)
        if not inside(root, p) or not os.path.isdir(safe_path(p)):
            return self._json({"error": "路径无效或越界"}, 400)
        try:
            data = scan.list_dir(p, size_index=_tree_index())
        except PermissionError as ex:
            return self._json({"error": str(ex)}, 403)
        return self._json(data)

    def _post_preview(self, body):
        root = STATE.root(DEFAULT_ROOT)
        paths = body.get("paths") or []
        if not isinstance(paths, list):
            return self._json({"error": "paths 必须是数组"}, 400)
        rows, total = actions.preview_rows(paths, root)
        token = TOKENS.issue(paths, total)
        return self._json(
            {
                "rows": rows,
                "total": total,
                "token": token,
                "free": dir_usage(root)["free"],
                "blockedCount": sum(1 for r in rows if r["blocked"]),
            }
        )

    def _post_rehearsal(self, body):
        """清理前预演报告（只读）：不签发令牌、不调用任何删除/移动动作。"""
        raw_paths = body.get("paths")
        if raw_paths is not None:
            if not isinstance(raw_paths, list):
                return self._json({"error": "paths 必须是数组"}, 400)
            if len(raw_paths) > report.MAX_SELECTION:
                return self._json({"error": "paths 最多 %d 条" % report.MAX_SELECTION}, 400)
            bad = [p for p in raw_paths if not isinstance(p, str) or not p.strip() or len(p) > 4096]
            if bad:
                return self._json({"error": "paths 必须是非空字符串数组（单条 ≤ 4096 字符）"}, 400)

        raw_mode = body.get("mode")
        mode = "recycle" if raw_mode in (None, "") else raw_mode
        if not isinstance(mode, str) or mode not in report.MODES:
            return self._json({"error": "mode 只支持 recycle / move / permanent"}, 400)
        raw_fmt = body.get("format")
        fmt = "json" if raw_fmt in (None, "") else raw_fmt
        if not isinstance(fmt, str) or fmt not in ("json", "csv"):
            return self._json({"error": "format 只支持 json / csv"}, 400)

        res = STATE.result()
        if not res:
            return self._json({"error": "还没有扫描结果"}, 404)

        root = STATE.root(DEFAULT_ROOT)
        if raw_paths is None:
            items = _rehearsal_scan_items(res)
            scope = "scan"
            max_rows = report.MAX_ROWS
        else:
            items = _rehearsal_selection_items(raw_paths) if raw_paths else []
            scope = "selection"
            max_rows = report.MAX_SELECTION

        rep = report.build_report(
            res,
            items,
            mode=mode,
            root=root,
            app_version=APP_VERSION,
            scope=scope,
            max_rows=max_rows,
            ruleset_info=ruleset.info(),
        )
        if fmt == "csv":
            raw = report.to_csv(rep).encode("utf-8")
            name = "appdata-rehearsal-%s.csv" % time.strftime("%Y%m%d-%H%M")
            return self._send(
                200,
                raw,
                "text/csv; charset=utf-8",
                {"Content-Disposition": 'attachment; filename="%s"' % name},
            )
        return self._json(rep)

    def _post_quarantine_restore(self, body):
        """一键还原（2.7）：不签发/不消费令牌；目标只取索引，冲突即拒绝。"""
        qid = body.get("id") or ""
        if not isinstance(qid, str) or not quarantine.ID_RE.match(qid):
            return self._json({"error": "批次 ID 非法"}, 400)
        items = body.get("items")
        if items is not None and not isinstance(items, list):
            return self._json({"error": "items 必须是路径数组"}, 400)
        res = quarantine.restore(
            LOG_DIR,
            qid,
            items=items,
            user_home=USER_HOME,
            registered=[r["path"] for r in CFG.get("roots") or []],
        )
        code = res.pop("code", 200)
        if not res.get("ok"):
            return self._json(res, code)
        history.append(
            LOG_DIR,
            {
                "mode": quarantine.RESTORE_MODE,
                "quarantineId": qid,
                "eventId": res.get("eventId") or "",
                "count": len(res.get("results") or []),
                "ok": res.get("okCount") or 0,
                "fail": res.get("failCount") or 0,
                "freed": 0,
                "freedBySize": res.get("restoredBytes") or 0,
                "version": APP_VERSION,
                "items": [
                    {"p": r.get("p"), "ok": r.get("ok"), "msg": r.get("msg")}
                    for r in res.get("results") or []
                ],
            },
        )
        return self._json(res)

    def _post_exec(self, body):
        mode = body.get("mode") or "recycle"
        if mode not in ("recycle", "move", "permanent"):
            return self._json({"error": "未知的处理方式"}, 400)
        token = body.get("token") or ""
        rec = TOKENS.consume(token)
        if not rec:
            return self._json({"error": "确认已失效（10 分钟内有效），请重新预览"}, 400)
        paths = body.get("paths") or []
        if sorted(paths) != rec["paths"]:
            return self._json({"error": "待清理清单已变更，请重新预览确认"}, 400)
        if mode == "permanent" and body.get("confirmText") != "永久删除":
            return self._json({"error": "永久删除需要输入确认词「永久删除」"}, 400)

        root = STATE.root(DEFAULT_ROOT)
        result = actions.exec_action(paths, mode, body.get("dest"), root)

        manifest_id = ""
        if mode == "move" and result["moved"]:
            manifest_id = history.new_manifest(
                LOG_DIR, result["moved"], root, {"dest": body.get("dest") or ""}
            )
            history.prune_manifests(LOG_DIR)
        result["manifestId"] = manifest_id
        result["undoable"] = bool(manifest_id)
        qid = _record_quarantine(mode, "exec", root, result.get("results"), manifest_id)
        result["quarantineId"] = qid

        write_log(
            mode,
            body.get("dest"),
            result["results"],
            result["freed"],
            result["freeBefore"],
            result["freeAfter"],
            manifest_id,
            qid,
        )
        return self._json(result)

    def _post_undo(self, body):
        mid = body.get("manifestId") or ""
        root = STATE.root(DEFAULT_ROOT)
        result = actions.undo_move(LOG_DIR, mid, root)
        if not result.get("ok"):
            return self._json(result, 400)
        history.append(
            LOG_DIR,
            {
                "mode": "undo",
                "manifestId": mid,
                "count": len(result["results"]),
                "ok": result["okCount"],
                "fail": result["failCount"],
                "freed": 0,
                "freedBySize": result["restoredBytes"],
                "version": APP_VERSION,
                "items": [{"p": r["p"], "ok": r["ok"], "msg": r["msg"]} for r in result["results"]],
            },
        )
        return self._json(result)

    def _post_trash_empty(self, body):
        if body.get("confirmText") != "清空回收站":
            return self._json({"error": "请先输入确认词「清空回收站」"}, 400)
        drive_root = os.environ.get("SystemDrive", "C:") + "\\"
        before = dir_usage(drive_root)["free"]
        ok, msg = actions.empty_recycle_bin()
        after = dir_usage(drive_root)["free"]
        if ok:
            history.append(
                LOG_DIR,
                {
                    "mode": "trash-empty",
                    "count": 1,
                    "ok": 1,
                    "fail": 0,
                    "freed": max(0, after - before),
                    "freedBySize": 0,
                    "version": APP_VERSION,
                    "items": [{"p": "回收站", "ok": True, "msg": msg}],
                },
            )
        return self._json(
            {
                "ok": ok,
                "msg": msg,
                "freeBefore": before,
                "freeAfter": after,
                "freed": max(0, after - before),
            },
            200 if ok else 400,
        )

    def _post_config(self, body):
        """保存设置（R3）。逐字段校验，不通过就整体拒绝，绝不写半份配置。

        1.9 兼容：旧客户端不带 roots 字段时沿用当前值，避免清空根注册表。
        """
        global CFG, CFG_WARNINGS
        if isinstance(body, dict) and "roots" not in body:
            body = dict(body, roots=list(CFG.get("roots") or []))
        cfg, errors, warnings = config.validate(body)
        if errors:
            return self._json({"error": "配置未保存，存在非法字段", "details": errors}, 400)
        err = config.save(APP_DIR, cfg)
        if err:
            return self._json({"error": err}, 500)
        # 自定义规则立即生效（前缀树原子重建）
        try:
            n = rules.apply_user_rules(cfg["rules"])
        except Exception as ex:
            return self._json({"error": "自定义规则应用失败：%s" % ex}, 500)
        restart_hint = ""
        if cfg["port"] != PORT:
            restart_hint = "端口修改需重启服务后生效"
        CFG = cfg
        CFG_WARNINGS = warnings
        return self._json(
            {
                "ok": True,
                "config": CFG,
                "customRules": n,
                "warnings": warnings,
                "restartHint": restart_hint,
            }
        )

    # ---- 规则包导入/导出（1.7 R1）----
    def _get_rules_export(self):
        """导出当前自定义规则为规则包（浏览器直接下载 JSON 文件）。"""
        pkg = rulepkg.build_package(
            CFG.get("rules") or [],
            APP_VERSION,
            time.strftime("%Y-%m-%dT%H:%M:%S"),
            ruleset.info()["hash"],
        )
        raw = json.dumps(pkg, ensure_ascii=False, indent=2).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header(
            "Content-Disposition",
            'attachment; filename="%s"' % time.strftime("appdata-cleaner-rules-%Y%m%d.json"),
        )
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        try:
            self.wfile.write(raw)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _post_rules_import(self, body):
        """导入规则包：整体替换自定义规则（见 PLAN-1.7 §3 决策 1）。

        顺序保证安全：包校验（含逐条 _validate_rules）→ config.save（自动
        .bak 备份）→ 前缀树原子重建。整包格式错时什么都不动。
        """
        global CFG, CFG_WARNINGS
        valid, errors, warnings = rulepkg.validate_package(body)
        if errors:
            return self._json({"error": "规则包导入失败", "details": errors}, 400)
        cfg = dict(CFG)
        cfg["rules"] = valid
        cfg, save_errors, cfg_warnings = config.validate(cfg)
        if save_errors:
            # 理论上不可达（rules 已单点校验过），防御性兜底：绝不让坏配置落盘
            return self._json({"error": "规则包导入失败", "details": save_errors}, 400)
        err = config.save(APP_DIR, cfg)
        if err:
            return self._json({"error": err}, 500)
        try:
            n = rules.apply_user_rules(cfg["rules"])
        except Exception as ex:
            return self._json({"error": "自定义规则应用失败：%s" % ex}, 500)
        CFG = cfg
        CFG_WARNINGS = cfg_warnings
        dropped = len(body.get("rules") or []) - len(valid)
        return self._json(
            {
                "ok": True,
                "applied": len(valid),
                "dropped": max(0, dropped),
                "warnings": warnings,
                "customRules": n,
            }
        )

    # ---- 一键清理（R2）+ 自动清理（V4-R1）共用单点 ----
    def _collect_safe_items(self):
        return collect_safe_items()

    def _post_oneclick_preview(self):
        items = collect_safe_items()
        if items is None:
            return self._json({"error": "还没有扫描结果"}, 404)
        if not items:
            return self._json(
                {
                    "items": [],
                    "total": 0,
                    "count": 0,
                    "partial": False,
                    "msg": "当前扫描结果里没有「安全缓存」级目录",
                }
            )
        return self._json(
            {
                "items": [
                    {
                        "p": it["p"],
                        "n": it["n"],
                        "s": it["s"],
                        "note": it.get("note") or "",
                        "f": it.get("f"),
                    }
                    for it in items
                ],
                "total": sum(it["s"] for it in items),
                "count": len(items),
                "partial": len(items) >= ONECLICK_MAX,
                "free": dir_usage(STATE.root(DEFAULT_ROOT))["free"],
            }
        )

    def _post_oneclick(self, body):
        # 双保险：确认词 + 服务端重新枚举（忽略客户端可能传来的任何清单）
        if (body.get("confirmText") or "").strip() != ONECLICK_CONFIRM:
            return self._json({"error": "请输入确认词「%s」" % ONECLICK_CONFIRM}, 400)
        result, err = run_oneclick("oneclick")
        if err:
            return self._json({"error": err}, 400 if "没有" in err else 404)
        return self._json(result)

    def _post_auto_check(self):
        """手动触发一次自动清理守门检查（调度线程每 5 分钟也走同一入口）。

        守门不通过时返回 {"ran": false, "reason": ...}；通过则执行并返回
        释放量与项数。与后台调度共用 maybe_run + _auto_run_fn ——
        手动触发与后台执行不可能有第二套行为（1.5 单点收口）。
        """
        r = autoclean.maybe_run(
            CFG, lambda: (last_auto_run() or {}).get("at"), _scan_epoch, _auto_run_fn
        )
        # 执行失败（无扫描结果 / 无 safe 项）时，_auto_run_fn 已把原因写进
        # auto-oneclick 历史；这里读回给调用方，测试与 UI 都能直接看到。
        if r.get("ran") and not r.get("freed") and not r.get("count"):
            r["error"] = (last_auto_run() or {}).get("error") or ""
        return self._json(r)

    def _post_open(self, body):
        p = body.get("path") or ""
        root = STATE.root(DEFAULT_ROOT)
        if not inside(root, p):
            return self._json({"error": "路径越界"}, 403)
        try:
            if os.path.isdir(safe_path(p)):
                os.startfile(safe_path(p))
            else:
                os.system('explorer /select,"%s"' % p.replace("/", "\\"))
            return self._json({"ok": True})
        except Exception as ex:
            return self._json({"error": str(ex)}, 500)

    def _post_restart_admin(self):
        """以管理员身份重启服务。

        流程：本进程拉起一个带 --takeover 的提权子进程（触发 UAC），
        子进程循环等待端口释放后接管；本进程轮询到子进程就绪后退出。
        用户在 UAC 点「否」时子进程不启动，本进程保持原样继续服务。
        """
        if is_admin():
            return self._json({"ok": False, "error": "当前已是管理员权限，无需重启"}, 400)
        if FROZEN:
            target, args = sys.executable, '"--takeover"'
        else:
            target, args = sys.executable, '"%s","--takeover"' % os.path.abspath(__file__)
        ps = (
            "Start-Process -FilePath \"%s\" -ArgumentList '%s' "
            '-WorkingDirectory "%s" -Verb RunAs' % (target, args, APP_DIR)
        )
        try:
            subprocess.Popen(
                ["powershell", "-NoProfile", "-Command", ps],
                close_fds=True,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception as ex:
            return self._json({"error": "无法启动提权进程：%s" % ex}, 500)

        def _wait_and_exit():
            deadline = time.time() + 60
            while time.time() < deadline:
                try:
                    with urllib.request.urlopen(
                        "http://127.0.0.1:%d/api/info" % PORT, timeout=1.5
                    ) as r:
                        if json.loads(r.read().decode("utf-8")).get("takeover"):
                            time.sleep(0.4)
                            os._exit(0)
                except Exception:
                    pass
                time.sleep(0.6)

        threading.Thread(target=_wait_and_exit, daemon=True).start()
        return self._json(
            {
                "ok": True,
                "message": "请在弹出的 UAC 窗口点「是」。确认后服务将以管理员身份自动重启，"
                "本页面会自动恢复；点「否」则保持现状。",
            }
        )

    # ---------- 重复文件检测（R1） ----------

    def _post_dup_scan(self, body):
        if DUP.status()["running"]:
            return self._json({"error": "重复文件扫描进行中，请稍候"}, 409)
        dup_cfg = CFG.get("dup") or {}
        try:
            raw_min = body.get("minSizeMB")
            min_mb = float(raw_min if raw_min is not None else dup_cfg.get("minSizeMB", 10))
        except (TypeError, ValueError):
            min_mb = 10.0
        min_mb = min(1440.0, max(0.01, min_mb))
        try:
            budget = float(dup_cfg.get("hashBudgetSec", 30) or 30)
        except (TypeError, ValueError):
            budget = 30.0
        root = STATE.root(DEFAULT_ROOT)
        min_bytes = int(min_mb * dupfind.MB)

        cached = DUP.result()
        if (
            cached
            and not body.get("fresh")
            and cached.get("root") == root
            and cached.get("minSize") == min_bytes
        ):
            return self._json({"ok": True, "cached": True})

        DUP.begin()

        def job():
            try:
                DUP.finish(
                    dupfind.find_duplicates(
                        root, min_size=min_bytes, budget_sec=budget, on_phase=DUP.phase
                    )
                )
            except Exception as ex:
                DUP.fail(str(ex))

        threading.Thread(target=job, daemon=True).start()
        return self._json(
            {"ok": True, "cached": False, "minSizeMB": min_mb, "budgetSec": budget, "root": root}
        )

    def _post_dup_clean(self, body):
        res = DUP.result()
        if not res:
            return self._json({"error": "还没有重复文件扫描结果"}, 400)
        by_hash = {g["hash"]: g for g in res.get("groups") or []}
        hashes = body.get("groupHashes") or []
        if not hashes:
            return self._json({"error": "请选择要清理的重复组"}, 400)
        policy = body.get("keepPolicy") or "newest"
        if policy not in ("newest", "oldest", "manual"):
            return self._json({"error": "未知的保留策略"}, 400)
        manual_keep = set(body.get("keepPaths") or [])

        targets = []
        for h in hashes:
            g = by_hash.get(h)
            if not g:
                continue
            copies = g.get("copies") or []
            if policy == "manual":
                keep = manual_keep & {c["p"] for c in copies}
            elif policy == "oldest":
                keep = {min(copies, key=lambda c: c["m"])["p"]} if copies else set()
            else:
                keep = {max(copies, key=lambda c: c["m"])["p"]} if copies else set()
            if not keep and copies:
                keep = {copies[0]["p"]}
            for c in copies:
                if c["p"] in keep:
                    continue
                targets.append((c["p"], g["size"]))
        if not targets:
            return self._json({"error": "没有需要清理的项（每组都至少保留一份）"}, 400)

        root = STATE.root(DEFAULT_ROOT)
        before = dir_usage(root)["free"]
        results = []
        for p, size in targets:
            if not inside(root, p):
                results.append({"p": p, "ok": False, "msg": "路径不在扫描目录内，已拒绝"})
                continue
            if rules.is_protected(p):
                results.append({"p": p, "ok": False, "msg": "系统/程序数据目录，已禁止删除"})
                continue
            if not os.path.exists(safe_path(p)):
                results.append({"p": p, "ok": False, "msg": "路径已不存在"})
                continue
            try:
                actions.recycle([p])
                results.append({"p": p, "ok": True, "msg": "已移入回收站", "size": size})
            except OSError as ex:
                results.append({"p": p, "ok": False, "msg": classify_error(ex, p)})

        after = dir_usage(root)["free"]
        freed = max(0, after - before)
        write_log("dup", "", results, freed, before, after)
        qid = _record_quarantine("recycle", "dup", root, results)
        return self._json(
            {
                "results": results,
                "okCount": sum(1 for r in results if r["ok"]),
                "failCount": sum(1 for r in results if not r["ok"]),
                "freed": freed,
                "freeBefore": before,
                "freeAfter": after,
                "undoable": False,
                "quarantineId": qid,
                "recycleHint": "已移入回收站，可从系统回收站还原",
            }
        )


def _port_busy():
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/api/info" % PORT, timeout=1.2) as r:
            data = json.loads(r.read().decode("utf-8"))
            return data.get("version", "?")
    except Exception:
        return None


def _shield_console():
    """控制台编码兜底：非中文区域下 print 中文不再抛 UnicodeEncodeError。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def _interface_mode(argv, env):
    """启动界面模式分派（纯函数，便于测试）。

    优先级：--web > APP_NO_GUI > 默认 GUI。
    --version 与 CLI 动作在调用本函数之前已分流，不经过这里。
    """
    if "--web" in argv:
        return "web"
    if env.get("APP_NO_GUI"):
        return "headless"
    return "gui"


def _open_interface(mode, url):
    """按模式打开界面。GUI 失败自动降级浏览器；headless 什么都不做。"""
    if mode == "gui":
        try:
            gui_mod.run(url, "%s v%s" % (APP_NAME, APP_VERSION))
            return
        except Exception as e:  # noqa: BLE001  —— 无 WebView2 时退回网页
            print(" 桌面窗口启动失败（%s），退回浏览器模式。" % e)
            mode = "web"
    if mode == "web" and not os.environ.get("APP_NO_BROWSER"):
        try:
            webbrowser.open(url)
        except Exception:
            pass


def main():
    _shield_console()
    os.makedirs(STATIC_DIR, exist_ok=True)
    os.makedirs(LOG_DIR, exist_ok=True)
    os.makedirs(DATA_DIR, exist_ok=True)

    url = "http://127.0.0.1:%d/" % PORT
    print("=" * 60)
    print(" %s  v%s  (build %s)" % (APP_NAME, APP_VERSION, BUILD))
    print(" 地址: %s" % url)

    mode = _interface_mode(sys.argv[1:], os.environ)
    takeover = "--takeover" in sys.argv[1:]
    srv = None
    if takeover:
        # 顶替模式：等旧实例退出释放端口（最多 30 秒）
        deadline = time.time() + 30
        while time.time() < deadline:
            try:
                srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
                break
            except OSError:
                time.sleep(0.7)
        if srv is None:
            print(" 接管失败：等待 %d 秒后端口 %d 仍被占用。" % (30, PORT))
            return
    else:
        try:
            srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
        except OSError:
            ver = _port_busy()
            print("-" * 60)
            if ver:
                print(" 已有实例在运行（v%s），直接打开界面即可。" % ver)
            else:
                print(" 端口 %d 被其他程序占用，无法启动。" % PORT)
                print(" 可先关闭占用该端口的程序，或改用其他端口。")
            print("=" * 60)
            if ver:
                # 已有本项目实例：GUI 模式开窗口指向它，web 模式开浏览器
                _open_interface(mode, url)
            return

    print(" 扫描根目录: %s" % DEFAULT_ROOT)
    print(" 数据目录  : %s" % DATA_DIR)
    print(" 日志目录  : %s" % LOG_DIR)
    print(
        " 当前权限  : %s"
        % (
            "管理员"
            if is_admin()
            else "普通用户（部分目录会提示拒绝访问，可用『以管理员身份启动.bat』）"
        )
    )
    print(" Python    : %s" % sys.version.split()[0])
    print(" 默认删除方式: 移入回收站（可从回收站还原）")
    if mode == "gui":
        print(" 界面模式  : 桌面窗口（关闭窗口即停止服务；--web 可改用浏览器）")
    print(" 关闭本窗口即停止服务")
    print("=" * 60)
    if not os.environ.get("APP_NO_WARMUP"):

        def _warmup():
            time.sleep(0.5)
            if STATE.running() or STATE.result():
                return
            if not os.path.isdir(DEFAULT_ROOT):
                return
            _launch_scan(DEFAULT_ROOT, 3, 50, 100, False)
            print(" 已在后台预热扫描（增量），完成后打开页面即有数据")

        threading.Thread(target=_warmup, daemon=True).start()

    # V4-R1 定时自动清理：线程常驻、实时读 CFG —— 设置页开关立即生效，
    # 未开启时 is_due 返回 disabled 不会执行任何删除。
    # 测试环境 APP_NO_AUTOCLEAN=1 关掉（测试用 /api/auto/check 手动触发）。
    if not os.environ.get("APP_NO_AUTOCLEAN"):
        sched = autoclean.Scheduler(
            lambda: CFG,
            lambda: (last_auto_run() or {}).get("at"),
            _scan_epoch,
            _auto_run_fn,
            on_done=lambda r: print(
                " 自动清理完成：释放 %.1f MB（%d 项）"
                % (r.get("freed", 0) / 1048576.0, r.get("count", 0))
            ),
        )
        sched.start()
        global SCHEDULER
        SCHEDULER = sched
        if CFG["autoClean"]["enabled"]:
            print(
                " 定时自动清理已启用（%s，每天 %02d 点）：每 %d 分钟检查一次"
                % (
                    CFG["autoClean"]["interval"],
                    CFG["autoClean"]["hour"],
                    autoclean.CHECK_INTERVAL // 60,
                )
            )

    if mode == "gui":
        # 桌面窗口模式：服务跑在后台线程，主线程交给窗口消息循环；
        # 窗口关闭 → webview.start() 返回 → shutdown，无残留监听。
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            _open_interface("gui", url)
        finally:
            srv.shutdown()
            srv.server_close()
        return

    _open_interface(mode, url)

    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")


if __name__ == "__main__":
    # 1.6 CLI：命中动作 flag 走命令行分支，不启 HTTP 服务、不开浏览器、不启调度线程。
    # 其余情况（空参数 / --takeover）与 1.5.0 的启动路径完全一致。
    if cli.is_cli_invocation(sys.argv[1:]):
        sys.exit(cli.run_cli(sys.argv[1:], sys.modules[__name__]))
    main()
