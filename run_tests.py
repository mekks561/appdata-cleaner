# -*- coding: utf-8 -*-
"""一键跑全部测试：规则层 + 接口安全 + 端到端流程 + 增量 + 历史撤销。

    python run_tests.py

会自动拉起本地服务（若已有一个实例在跑则复用），跑完关掉自己拉起的那个。
退出码 0 = 全绿。
"""

import json
import os
import subprocess
import sys
import time
import urllib.request

APP = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, APP)

from tests import (  # noqa: E402
    test_api,
    test_auto,
    test_cli,
    test_config,
    test_contract,
    test_diff,
    test_dup,
    test_ext,
    test_flow,
    test_gate,
    test_gui,
    test_guide,
    test_increment,
    test_m1,
    test_m3,
    test_parallel,
    test_quarantine,
    test_release_gate,
    test_report,
    test_roots,
    test_rulepkg,
    test_rules,
    test_ruleset,
    test_warn,
)
from tests.common import BASE  # noqa: E402


def alive():
    try:
        with urllib.request.urlopen(BASE + "/api/info", timeout=1.0) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception:
        return None


def main():
    info = alive()
    proc = None
    if info:
        print("复用已在运行的服务：v%s" % info.get("version"))
    else:
        env = dict(
            os.environ,
            APP_NO_BROWSER="1",
            APP_NO_GUI="1",
            APP_NO_WARMUP="1",
            APP_NO_AUTOCLEAN="1",
            PYTHONUTF8="1",
        )
        proc = subprocess.Popen(
            [sys.executable, "server.py"],
            cwd=APP,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.STDOUT,
        )
        for _ in range(60):
            time.sleep(0.25)
            info = alive()
            if info:
                break
        if not info:
            print("服务启动失败")
            proc.terminate()
            return 2
        print("已启动服务：v%s (pid %d)" % (info.get("version"), proc.pid))

    results = []
    try:
        results.append(test_rules.run())
        results.append(test_ruleset.run())  # 2.6 内置规则集数据化：校验/指纹/fail-closed
        results.append(test_rulepkg.run())  # 1.7 规则包：单元 + API，快照后恢复配置
        results.append(test_guide.run())  # 1.8 解锁引导：只读端点 + 零执行面断言
        results.append(test_config.run())
        results.append(test_api.run())
        results.append(test_contract.run())  # 2.x 契约：畸形输入不断连、错误可读
        results.append(test_flow.run())
        results.append(test_increment.run())
        results.append(test_m3.run())
        results.append(test_m1.run())
        results.append(test_auto.run())
        results.append(test_dup.run())
        results.append(test_warn.run())  # 只读写配置校验，不碰 testdata
        results.append(test_gate.run())  # 安全门禁矩阵 + 配置兼容（单元，独立临时目录）
        # 这几组放在最后：test_parallel 用独立临时目录；test_diff 与 test_ext
        # 会清掉 testdata 的快照并改动 testdata 内容；test_cli 在 run() 内才
        # 延迟 import server（加载期会应用用户自定义规则），不应影响前面的组。
        results.append(test_parallel.run())
        results.append(test_diff.run())
        results.append(test_ext.run())
        results.append(test_cli.run())  # 1.6 CLI：不启服务，注入 server 模块直调
        # 2.1 GUI 启动模式：纯函数 + 静态断言，不起服务不开窗口
        results.append(test_gui.run())
        # 2.5 预演报告：会触发一次扫描，放在最后避免结果树影响其他组
        results.append(test_report.run())
        # 1.9 多根：会触发一次扫描，放最后避免结果树影响其他组
        results.append(test_roots.run())
        # 2.7 隔离区：索引单元 + $I 解析 + 还原安全矩阵 + 接口闭环（会重建 testdata）
        results.append(test_quarantine.run())
        # 2.0 收口：门禁可靠性自检（不启服务、不调用完整门禁以免递归）
        results.append(test_release_gate.run())
    finally:
        if proc:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except Exception:
                proc.kill()

    ok = all(results)
    print("\n" + "=" * 46)
    print(
        " 结果：%s（%d/%d 组通过）" % ("全部通过" if ok else "存在失败", sum(results), len(results))
    )
    print("=" * 46)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
