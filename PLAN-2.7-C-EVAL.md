# PLAN-2.7-C-EVAL — 在 2.7 引入 C 语言的可行性评估

> 状态：**评估结论，未改任何代码**（本文是唯一新增文件；2.6 的实施文件一律未动）
> 承接：`PLAN-2.6.md` §7「与 2.5 / 2.7 的边界」；`README.md`「扫描慢」条目；`core/scan.py` 的并行分片与增量复用
> 范围：只回答「值不值得、值在哪、怎么不踩坑」，不提交任何实现

---

## 1. 结论

### 1.1 一句话结论

**技术上完全可行，边界也很干净；但按实测数据，2.7 不应该把 C 引入扫描主路径。** 把「只读扫描」用 C 重写的收益上界是 **1.5–1.6 倍**（全量 8.2s → 5.0–5.5s），而且必须把「分类/聚合/排行」一并搬进 C 才拿得到；**只把枚举做成辅助程序，收益 ≈ 0（甚至为负）**，因为枚举层已经不是瓶颈 —— 实测 CPython 的 8 线程 `os.scandir` 枚举（4.70s）比系统自带的原生 `robocopy`（7.5s）还快。

| 问题 | 实测答案 |
|---|---|
| 真实瓶颈在哪 | 全量 8.2s ≈ 并行枚举 5.19s + **Python 侧串行聚合 3.0s**；枚举层已接近本机 I/O 极限，聚合层受 GIL 限制无法并行 |
| C 能拿回多少 | 最好 8.2s → 5.0–5.5s（1.5–1.6x）；只搬枚举 8.2s → 8.0s（0x） |
| 代价 | 新工具链、双实现漂移面、未签名 PE 的杀软风险、5 处门禁扩张、CI 加编译步骤；换来的日常体验提升 ≈ 每次全量省 3 秒（增量 1.2s 不变） |
| 建议 | 2.7 保持既定主题（隔离区索引与一键还原）；C 只做**可下线的 PoC + 决策门**，不接线；默认引擎的决定推迟到 2.8 |
| 若一定要做 | 只做只读、只输出「目录事实」的 DLL + `ctypes`；判定/规则/删除/授权全部留在 Python；纯 Python 引擎必须永久保留 |

### 1.2 建议的边界（比「只做只读扫描」更窄一档）

1. **C 只产出事实，不产出结论**：C 返回的就是「每个目录里有几个文件、多少字节、几个子目录、mtime」，以及（可选）本层扩展名聚合。`rules.classify()`、四级分类、`hot/big` 阈值、条目去重、树形整形、截断口径**全部留在 Python**。理由：2.6 刚把规则抽成可版本化、可指纹化的数据文件（`core/data/rules-builtin.json` + `core/ruleset.py`），任何把判定搬进 C 的做法都会立刻制造第二份真值。
2. **删除链路一行都不许碰**：`core/actions.py`（回收站 / 移动 / 永久删除 / 撤销）、令牌签发、`inside(STATE.root())` 越界判定、G1–G6 全部保持 Python。C 代码里出现 `DeleteFile` / `SetFileInformationByHandle` / 写权限的 `CreateFileW` 即视为违规（见 §7 门禁）。
3. **必须能在没有编译器的机器上跑完整测试与发版**：纯 Python 引擎是一等公民，C 只是加速器；DLL 缺失/加载失败/版本不匹配一律自动降级回 Python，并在结果里明示「本次是降级扫描」，绝不静默。

### 1.3 与 2.7 既定主题的冲突（需要拍板）

`PLAN-2.6.md` §7 已经把 **2.7 定义为「隔离区索引与一键还原」**，且该版要「新增还原（读索引），不扩大删除面」。C 引擎与隔离区都要动「扫描树 / 体积索引」这一层，塞进同一版会让 2.7 同时承担「新语言 + 新删除相邻能力」两类风险，违背本项目一贯的「一版一个主题」节奏。

建议的排期（默认项）：

- **2.7**：不做任何 C 接线；只落 §12 的 M0（PoC 与决策门），产出可复现的实测报告。2.7 主题仍是隔离区。
- **2.8**：若 M0 门槛通过，做 M1–M2（契约 + 双引擎 + 影子期）；默认仍 Python。
- **2.9 或不做**：影子期零差异且三机实测达标，才谈「默认走 C」。

---

## 2. 测量环境与方法（先看这两个陷阱，否则数字会骗人）

### 2.1 机器与数据集

| 项 | 值 |
|---|---|
| CPU / 内存 | i5-12490F（6C/12T）/ 32 GB DDR4-2133 |
| 磁盘 | NVMe SSD（系统盘 C:） |
| 系统 | Windows 11 专业版 10.0.26300 |
| 扫描根 | `C:\Users\Administrator\AppData`：**638,455 个文件 / 74.06 GB / 76.5k 个目录** |
| 安全软件 | **360 安全卫士在位（文件过滤驱动）**，Defender 实时保护为关闭 |
| 代码签名 | 无（安装包与 exe 均未签名，`installer/AppDataCleaner.iss` 已注明） |

### 2.2 陷阱一：本机 `python` 是 Microsoft Store(MSIX) 包，会把一切测慢 3.7 倍

用 Store 版 `python.exe` 跑同一份代码、同一棵树，得到的数字与产品运行时（PyInstaller 冻结版，内嵌 python.org 的 CPython）**不是一回事**：

| 指标 | Store Python 3.13 | 产品运行时（冻结 exe） | 差异原因 |
|---|---|---|---|
| 同一目录 `os.stat` | 395–516 µs/次 | 115–144 µs/次（python.org 3.10 实测） | MSIX 文件系统虚拟化 + 过滤驱动的每操作成本 |
| 全量扫描（4 worker） | 19.4–20.4 s | **8.2 s** | 同上 |
| 增量热扫描 | 3.2–3.3 s | **1.2 s** | 同上 |
| 统计到的文件数 | 683,481 | 638,455 | Store Python 看到 `AppData\local-packages` 这个 MSIX 别名（真实路径指回 `Local\Packages\PythonSoftwareFoundation…\LocalCache\local-packages`），**同一批文件被算两遍** |

**教训（对 C 评估直接有用）**：如果拿 Store Python 的数字去论证「Python 太慢所以要上 C」，会得出「原生快 3 倍」的错误结论 —— 那 3 倍是运行时安装方式造成的。本文所有结论以**产品运行时**（冻结 exe）与 **python.org 3.10** 的交叉测量为准；Store Python 的数字只作为「别这么测」的反例保留。

### 2.3 陷阱二：这台机器本身的「元数据操作」单价就很高（0.1–0.2 ms/次）

同一台机器、同一目录，连刷 500 次 `stat`：

| 进程 | 单价 |
|---|---|
| Store Python 3.13（MSIX） | 395–516 µs/次 |
| python.org 3.10 | 115–144 µs/次 |
| PowerShell（.NET，微软签名） | 111–167 µs/次 |
| `robocopy`（原生，按目录折算） | 172–176 µs/目录 |

健康机器的对应数字通常是 5–20 µs。这里 10 倍以上的差距说明本机有额外的每操作成本（过滤驱动/虚拟化层），**但注意：把 MSIX 因素（§2.2）排除后，python.org 的 Python（148 µs/目录）已经与微软签名的原生 `robocopy`（172 µs/目录）持平**。所以「原生 = 快、Python = 慢」「签名 = 优待、未签名 = 被拖慢」这两种直觉在本机实测里都**不成立**。这也意味着任何 C 代码在这里同样要付这笔每操作成本，换语言绕不过去。

### 2.4 复现方式

```powershell
# A. 产品运行时（冻结 exe）全量/增量，含并行度对比
$exe = "$env:TEMP\c-eval\frozen\AppDataCleaner.exe"
1,2,4,8 | % { $env:APP_SCAN_WORKERS = "$_"
  (& $exe --scan --root "$env:USERPROFILE\AppData" --fresh --json | ConvertFrom-Json).scan.elapsed }
(& $exe --scan --root "$env:USERPROFILE\AppData" --json | ConvertFrom-Json).scan.elapsed   # 增量

# B. 纯枚举（去掉 classify / 聚合，深度 2 分片）：用 python.org 安装版，别用 Store 版
& "$env:LOCALAPPDATA\Programs\Python\Python310\python.exe" bench_threads2.py "$env:USERPROFILE\AppData"

# C. 原生参照（同一棵树、只列举不复制）
robocopy "$env:USERPROFILE\AppData" NULL /L /S /NJH /NJS /NFL /NDL /MT:1 /R:0 /W:0
robocopy "$env:USERPROFILE\AppData" NULL /L /S /NJH /NJS /NFL /NDL /MT:8 /R:0 /W:0
where.exe /r "$env:USERPROFILE\AppData" *.log
attrib.exe /s /d "$env:USERPROFILE\AppData\*"
```

---

## 3. 实测数据

### 3.1 全量 / 增量（产品运行时，`--fresh` 与增量各一轮）

| 并行度 | 全量耗时 | 说明 |
|---|---|---|
| 1 worker | 15.6 s | 串行回退路径（`APP_SCAN_WORKERS=1`） |
| 2 workers | 9.4 s | |
| **4 workers（默认）** | **8.2 s** | README 记录的 6.55s 与本机同量级（数据量/负载差异） |
| 8 workers | 9.2 s | **反而更慢** —— 见 §3.5 的锁竞争 |
| 增量（热，4 workers） | **1.2 s** | 复用约 2,000 棵子树（≈70 GB）；快照约 1.1 MB |

### 3.2 纯枚举与并行伸缩（python.org 3.10，去掉分类与聚合，深度 2 分片）

| 线程 | 耗时 | 相对单线程 |
|---|---|---|
| 1 | 11.30 s | 1.00x |
| 2 | 7.30 s | 1.55x |
| 4 | 5.19 s | 2.18x |
| 8 | **4.70 s** | 2.40x |
| 16 | 4.93 s | 2.29x |

结论：枚举本身是可以并行到 2.4 倍的，**4 worker 的 5.19s 就是当前全量扫描 8.2s 里的「枚举地板」**。

### 3.3 原生参照（同一棵树，只枚举不复制）

| 工具 | 耗时 | 备注 |
|---|---|---|
| `robocopy /L /S /MT:1` | 12.0–12.3 s | 单线程原生枚举（63.6 万文件 / 69.8k 目录） |
| `robocopy /L /S /MT:8` | 7.5 s | 多线程原生枚举 |
| `where.exe /r` | 24.2 s | 原生但实现朴素 |
| `attrib.exe /s /d` | 115.3 s | 同上，且带输出开销 |
| **CPython `os.scandir` 8 线程（本报告实测）** | **4.70 s** | 只数条数、不做聚合 |

**这是本次评估最关键的一张表**：原生工具之间差 10 倍（7.5s ~ 115s），而 CPython 的多线程枚举**比最好的原生工具还快**。所以「用 C 就快」在这个工作负载上不成立 —— 快慢取决于「每目录开一次」的固定成本被摊薄得多好，而不是语言。

### 3.4 元数据操作单价（python.org 3.10）

| 操作 | 单价 |
|---|---|
| 同一目录 `os.stat` × 1000 | 144 µs/次 |
| 不同目录各 `stat` 一次 | 115.5 µs/次 |
| 不同目录各枚举一次（平均 5.8 条/目录） | 117.5–123.0 µs/目录 |

推算：76.5k 目录 × ~120 µs ≈ 9.2s（单线程），与 11.30s 的单线程枚举基本吻合 —— **耗时是「按目录」付的，不是「按文件」付的**。这条推论决定了优化方向：减少/合并目录级元数据调用才有意义；把每文件循环写成 C 没有意义。

### 3.5 8.2s 的分解

| 组成 | 实测 | 占比 |
|---|---|---|
| 并行枚举（4 线程） | 5.19 s | 63% |
| Python 侧聚合（GIL 串行） | ≈ 3.0 s | 37% |
| 其中 `rules.classify()`（70,841 次 × 6.89 µs） | 0.49 s | 6% |
| 其余：节点 dict/树构建、扩展名聚合、hot/big、`fsutil.key()`、全局锁 | ≈ 2.5 s | 31% |

`8 workers` 反而慢（9.2s）：每个目录都要抢一次 `ScanCtx.lock`（`add_progress` / `add_ext` / `add_big`），线程一多就变成锁排队。**这是纯 Python 就能拿回的收益，不需要 C。**

### 3.6 展开路径（`list_dir` / `tree_size`）

| 场景 | 实测 |
|---|---|
| 无索引时 `tree_size(dir, deadline=1.5s)` | `Local` 1.51 s，只覆盖 **4.40 / 36.37 GB（12%）**；`Roaming` 2.45 s，覆盖 2.38 / 36.46 GB（7%）—— deadline 只在目录之间检查，所以会超时 |
| 有全深度索引时 | 0 次 IO，直接命中 |

`list_dir` 的 `size_index` 只覆盖深度 ≤ `max_depth` 的节点，更深目录退回 `tree_size` → 表现就是 README 里那条「展开后子目录显示「—」」。**但 `walk()` 递归时本来就算过每个目录的体积**，只是超出 `max_depth` 的节点被丢弃了。把全深度体积留在内存/快照里（约 76k 条，十几 MB），这个体验问题就消失了 —— 同样是纯 Python 可解。

### 3.7 去重扫描（python.org 3.10，30s 预算）

| 指标 | 值 |
|---|---|
| 总耗时 | 15.8 s（完整，`partial=false`） |
| 候选文件 | 619（>10MB，跳过 protected 子树） |
| 分组 / 哈希量 | 30 组 / 3,674 MB |
| 粗算 | 枚举 ≈ 11 s + 哈希 ≈ 4.8 s（≈765 MB/s，`hashlib` 已是 C/OpenSSL 实现） |

去重同样是「枚举受限」。C 化候选枚举能拿到与扫描同级的 1.5x；**但把 MD5 也搬进 C 没有意义**（`hashlib` 本来就是 C，且接近单核 MD5 上限）。

### 3.8 启动与产物

| 形态 | 启动（`--version` 中位） | 产物大小 |
|---|---|---|
| onefile `dist\AppDataCleaner.exe` | 1,290 ms | 14.15 MB |
| onedir `dist\AppDataCleaner\AppDataCleaner.exe` | 335 ms | 5.88 MB + `_internal`（dist 合计 91.6 MB） |
| 原生进程启动基线 | ~10 ms | 一个 C 辅助进程的启动开销可忽略 |

用户感知的「开箱时间」≈ 启动 + 后台增量预热 ≈ onedir 335 ms + 1.2 s。

---

## 4. 瓶颈判定

1. **瓶颈是「每目录一次枚举」的固定成本**，约 115–123 µs/目录、76.5k 个目录。实测证据：单线程枚举 11.30s ÷ 76.5k ≈ 148 µs/目录，而每条目只有 ~5 µs（`os.scandir` 单目录测 5.2–6.1 µs/条目）。
2. **枚举层已经没有多少油水**：4 线程枚举 5.19s ≈ 全量扫描 8.2s 的 63%；8 线程枚举 4.70s 已优于 `robocopy /MT:8`（7.5s）。
3. **真正的剩余开销在 Python 聚合层**：≈3.0s，GIL 串行，且 `8 workers` 时因全局锁**变成负收益**。
4. **日常路径（增量）1.2s 已经够快**，其中约 0.23s 是「最深一层每目录一次额外 `os.stat` 复核」（`core/scan.py` 的 mtime 复核逻辑，约 2,000 次 × 115 µs）。
5. 结论：**「换语言」解决不了 1 和 2；能解决 3，但同样的 3 用 Python 改锁与分片也能拿回大半。**

---

## 5. C 的收益上界（三档情景）

| 情景 | 做法 | 预期全量耗时 | 相对 8.2s | 可行性/代价 |
|---|---|---|---|---|
| A 只搬枚举 | C 子进程/DLL 只做遍历，Python 保留全部聚合 | 8.0–9.5 s | 0.9–1.0x | 收益 ≈ 0；还多一次 IPC（0.9 MB 结果，`json` 解析 ~11 ms）与降级分支 |
| B 搬枚举 + 聚合（保守） | C 输出「目录事实」，Python 只做树形 + 分类 + 排行 | 6.0–6.5 s | 1.3–1.4x | 需要一次 `walk()` 重构（IO 与语义分离），无 C 也能先做 |
| C 全搬（激进） | C 输出成品树 + hot/big 候选，Python 只贴标签 | **5.0–5.5 s** | **1.5–1.6x** | 排行/阈值/扩展名归属语义进 C → 漂移面最大，2.6 的规则数据化会被迫在两侧同步 |

参照点：本机 8 线程纯枚举地板是 4.70s，所以 **5.0s 附近就是这台机器的物理上限**；任何「C 之后 2–3 倍」的预期都不成立。

---

## 6. 模块取舍

| 模块 | 用 C？ | 理由（按实测） |
|---|---|---|
| `core/scan.py` 的递归枚举（`walk` 的 IO 部分） | **不建议** | 已接近本机极限（4 线程 5.19s vs 8 线程 4.70s）；只搬这层收益 ≈ 0 |
| `core/scan.py` 的聚合/排行/树形（`add_ext` / `add_hot` / `absorb`） | 可选（情景 B/C） | 这里才是 3.0s 的所在；但先把锁与分片修好，Python 也能拿回大半 |
| `core/fsutil.tree_size`（展开时限时统计） | **不建议** | 根因是「没有全深度索引」，不是统计慢；建索引即可 0 IO |
| 新增「全深度体积索引」 | 不必用 C | `walk()` 已经算过，只是没留；内存十几 MB |
| `core/dupfind.collect`（候选枚举） | 可选 | 与扫描同级收益（1.5x），但去重是低频操作 |
| `core/dupfind` 的 MD5 / 首尾指纹 | **不要** | `hashlib` 已是 C，实测 ≈765 MB/s，重写没有空间 |
| `core/rules.py` / `ruleset` 判定 | **绝对不要** | 唯一判定入口 + 2.6 的规则数据化/指纹；搬进 C 等于第二份真值 |
| `core/actions.py` 删除链路 | **绝对不要** | 回收站/移动/撤销/永久删除/令牌；C 一碰就破坏 G4 与「零删除面」门禁 |
| `server.py` / HTTP / 令牌 / 越界判定 | **绝对不要** | 安全边界与错误语义都在这里 |
| `config` / `history` / `report` / `store` / `snapshot` | **不要** | 均为 KB 级 IO 与字符串拼装，实测 `json.dumps(结果)` 仅 11 ms / 0.9 MB |
| `core/gui.py` 窗口壳 | **不要** | 已有「零删除面 + ctypes 白名单」约束，改动零收益 |

---

## 7. 分发与「零运行时依赖」

现状约束（必须同时满足）：便携**单文件** exe、**onedir** 安装载荷、源码直跑（无构建步骤也能跑测试）、运行时零第三方依赖（`core` 只用标准库；`webview/pythonnet` 仅 GUI 壳延迟导入）。

三种接线方式的对比：

| 方式 | 单文件分发 | 零依赖 | 一致性/可测性 | 杀软风险 | 结论 |
|---|---|---|---|---|---|
| **DLL + `ctypes`** | ✅ 走 PyInstaller `binaries` 进 `_MEIPASS`（几十 KB，解包耗时 <1 ms） | ✅ MSVC `/MT` 静态链接 UCRT，只依赖 `kernel32/ntdll` | ✅ 进程内、无 IPC，异常可用返回值表达 | 中（解包出未签名 DLL，但不执行） | **若做，选它** |
| 独立 `.exe` 子进程 | ✅ 同样进 `_MEIPASS` | ✅ | ⚠ 需协议 + 超时 + 僵尸进程处理；结果要 0.9 MB 级 JSON/TSV | **高**（「解包到 %TEMP% 再执行」是典型释放器特征） | 仅开发/调试用 |
| CPython C 扩展 `.pyd` | ✅ | ✅ | ⚠ 与解释器 ABI 绑定（3.9/3.12/3.13 各一份），源码直跑与 CI 都要先编译 | 中 | 否决（破坏「无编译器也能跑测试」） |

实施要点（若 2.8 落地）：

- PyInstaller：`Analysis(binaries=[("native/appdata_scan.dll", "native")])`；运行时用 `RESOURCE_DIR`（frozen 为 `_MEIPASS`）拼路径，与 `static/`、`core/data/` 同一口径。
- Inno Setup：onedir 载荷已 `recursesubdirs`，`native\` 自动带上，无需改 `.iss`。
- **不要 UPX**（`AppDataCleaner.spec` 目前 `upx=True`）：压缩过的 C 二进制是多家引擎的高危特征；至少对 `native\*` 设 `upx_exclude`。
- 加载失败/被拦截/协议版本不符 → 记录一次 `scanEngine=python(fallback:<reason>)` 并切回 Python，界面与日志都要能看到。

---

## 8. 构建链选型

| 维度 | MSVC（VS 2022 Build Tools，x64） | MinGW-w64（gcc static） |
|---|---|---|
| 本机可得性 | ❌ 当前机器没有（本次评估因此未能编译 PoC，见 §13） | ❌ 也没有 |
| CI 可得性 | ✅ `windows-latest` 预装（`gate.yml` 现已在 `windows-latest` 上跑） | ❌ 需额外下载安装（约 100 MB，且引入外网依赖） |
| 零依赖静态链接 | ✅ `/MT`（静态 UCRT），产物 15–40 KB | ✅ `-static`，产物通常 60–150 KB |
| 与 CPython 工具链一致 | ✅ 与官方 Python 的构建器同源（本机 CPython 即 MSC v.1944） | ⚠ 不同 CRT 实现 |
| 调试/符号 | ✅ PDB + 完整 UM 调试 | ⚠ Windows 侧调试体验较弱 |
| 杀软印象 | 中性偏正面（大量正规软件用它） | ⚠ 国内部分引擎对 MinGW 产物更敏感（经验性，需实测） |

**推荐 MSVC**：`cl /O2 /MT /utf-8 /W4 /GS /guard:cf /DYNAMICBASE /NXCOMPAT`，x64 only（与 `ArchitecturesAllowed=x64compatible` 一致），构建脚本 `native/build.bat` 里显式 `call vcvars64.bat`；CI 增加一步编译（约 10–20 s），不上网下载工具链。MinGW 只作为「贡献者没有 VS」时的备选，并且**只允许产出同一套 C 源码**，不维护两份实现。

打包/发版影响清单：

| 文件 | 改动 |
|---|---|
| `AppDataCleaner.spec`、`build_exe.bat` | `binaries` 增加 DLL；onefile/onedir 两条命令同步；`upx_exclude` |
| `tools/release_manifest.py` | onedir 形态下 DLL 不在 `dist/` 顶层 → 需决定是否纳入清单（否则清单只覆盖 exe/安装包） |
| `release_gate.py` | C1 版本真值 +1 处（DLL 的 `--version`/资源版本）；C3 增加 C 源码禁用 API 与产物导入表检查；C5 双形态各加载一次；C7 清单 |
| `.github/workflows/gate.yml` | 新增「编译 native」步骤，并把环境变量传给 pytest |
| `qa/test_groups.py`、`run_tests.py` | 新增「C/Python 扫描一致性」组（第 24 组） |

---

## 9. 无代码签名前提下，杀软误报风险评估

现状：安装包与 exe 都不签名（`installer/AppDataCleaner.iss` 明说会触发 SmartScreen）。引入 C 会**新增三个风险点**（另附一条归因澄清）：

1. **「解包后执行」特征**：onefile 会把 DLL/exe 释放到 `%TEMP%\_MEIxxxx`。释放出来的是数据文件（DLL）还好，释放出来的是**可执行文件并被执行**时，就是教科书级的释放器模式。→ 这也是 §7 推荐 DLL 而非子进程的首要原因。
2. **行为画像**：工具会「递归枚举整个用户目录 + 读取大量文件头」。这是勒索软件侦察与索引类恶意的常见前置行为。再叠加「新出现的未签名 PE」，360/火绒这类以行为拦截为主的引擎命中概率不低。
3. **本机对「快慢」的归因已澄清，风险回到行为拦截而非性能**：最初用 Store 版 `python.exe` 测到「每次元数据操作 395 µs、每目录 ~470 µs」，看起来像「未签名进程被过滤器拖慢」；换成 python.org 的同一份代码后降到 115–144 µs，与微软签名的 `robocopy`（172 µs/目录）持平。**结论是：那 3 倍差距来自 MSIX 虚拟化，不是签名信誉。** 因此杀软风险的重点不是「被拖慢」，而是「被**行为**拦截」——新出现的未签名 PE + 递归枚举用户目录 + 读文件头，正是勒索/索引类恶意的常见画像。
4. **打包器叠加**：现有 spec 开启了 UPX；如果再叠 UPX + 未签名 + 枚举行为，等于把三个高危特征捆在一起。

缓解措施（缺一不可）：

- 不用子进程（DLL + `ctypes`）；不给 `native\*` 做 UPX。
- 写版本资源（CompanyName/ProductName/FileVersion/OriginalFilename），保持**同一份二进制尽量少重编**（降低「新样本」判定频率）。
- 任何加载/执行失败都必须降级到 Python，并在 UI 与日志里留痕；不能让「被拦截」表现为「扫描坏了」。
- 发版前在 **360 / 火绒 / Defender** 三套环境做一次「安装 → 首次扫描 → 展开 → 清理」全流程实测，并把结果写进 CHANGELOG 的「已知问题」。
- 若最终要长期做下去，代码签名（含 EV）是唯一根治手段，预算应提前评估；本评估不假设有它。

---

## 10. 维护成本

| 项 | 量级 / 说明 |
|---|---|
| 新增代码 | C ≈ 900–1,300 行（枚举 + 聚合 + 输出 + `--version`/`--selftest`）；Python 胶水 ≈ 120 行；测试 ≈ 300–400 行；构建脚本 ≈ 40 行 |
| 双实现漂移面（情景 C） | 「什么算一个文件 / 一个目录 / 后缀怎么取 / 何时跳过 reparse」要在两侧各写一遍 → 每次扫描语义变更都要改两处 |
| 双实现漂移面（情景 B） | 只共享「目录事实」定义，语义全在 Python → 漂移面可控，这也是本文推荐 B 而非 C 的原因 |
| 门禁 | C1/C3/C5/C7 四处扩展 + 新增 1 个测试组；`run_tests.py` 与 `qa/test_groups.py` 同步 |
| CI | 多一步编译（10–20 s），并把「DLL 必须存在」写成断言，避免 C 路径长期不被执行而腐化 |
| 可复现构建 | MSVC 版本变化会改变产物哈希 → C7 只能校验「本次构建自洽」，文档需说明「不同机构建哈希不同」 |
| 可调试性 / bus factor | C 崩溃是 access violation，没有 Python 栈；需要 PDB 归档、`--selftest`、以及「回退开关」才能安全运维 |
| 版本真值 | 现在 6 处（`server.py` + 文档/脚本），DLL 会变成第 7 处 |

结论：维护成本不算离谱，但**相对于它能换回的 3 秒（全量）**，性价比明显偏低；只有在「另外两条业务理由」成立时才值得做：① 未来要做**全深度索引 + 秒开**这类必须重扫整树的能力；② 要把扫描做成可被其它进程复用的常驻服务。

---

## 11. C 版与 Python 版结果一致性怎么验证

沿用项目已有的「并行 vs 串行」等价性套路（[test_parallel.py](file:///c:/Users/Administrator/WorkBuddy/2026-11-04-16-26-35/appdata-cleaner/tests/test_parallel.py) 的 `_shape()`），扩成 C/Python 双引擎对照：

```python
def _shape(res):
    return {
        "totalSize": res["totalSize"],
        "fileCount": res["fileCount"],
        "tree": _node_shape(res["tree"]),
        "hot": sorted((h["p"], h["s"]) for h in res["hot"]),
        "big": sorted((b["p"], b["s"]) for b in res["big"]),
        "errorCount": res["errorCount"],
        "truncated": res["truncated"],
    }
```

七层验证（缺一层都不算验证过）：

1. **协议层**：C 只输出 `path \t bytes \t files \t subdirs \t mtime`（UTF-8、反斜杠、无浮点、无本地化）。Python 侧校验：路径必须落在扫描根内、计数非负、`bytes` 为整数；不合法整批丢弃并降级。
2. **单元等价**：在 `tests/test_cscan.py` 里跑同一棵树，断言上表 7 个字段**逐字相等**（不做容差；`scannedAt`/`elapsed`/`disk.free` 这类必然不同的元信息按既有惯例排除）。
3. **边界矩阵**（每条一个 fixture）：junction / symlink / 其它 reparse point；>260 字符长路径；Unicode 与 emoji 名；后缀口径（`.gitignore`、`a.`、`a.b.c`、无后缀）；8.3 短名；硬链接；稀疏/压缩文件；云占位（`FILE_ATTRIBUTE_OFFLINE|RECALL_ON_DATA_ACCESS`）；拒绝访问目录；被占用文件（winerror 32/33）；扫描过程中被改写；单目录 >6.4 万项；空目录；0 字节文件。
4. **属性/模糊**：随机生成 200 棵合成树（名字/深度/大小/后缀随机，含大小写仅异的同名目录），逐字段比对；不一致就打印第一处差异的完整路径与两侧三元组。
5. **真实机对照**：只在**冻结的副本**上比（`testdata` 或复制一份静态子树），活动目录只用于「计时」，不用于「比对」——否则 FS 变化会把差分淹没。参照本次实测：同一棵树在不同时刻结论相差 5.5 GB（临时大文件写入/消失），必须靠冻结副本排除。
6. **排序与截断**：`hot/big` 的 top-N 在同分时按路径升序（与 Python 一致），`truncated.total/shown` 必须一致；`errorCount` 只比数量，`errors[]` 按 `(kind, path)` 多重集比较（不保证顺序）。
7. **影子期**：连续两个版本「双跑、只采信 Python」，不一致时自动记录 `scan-diff.json`（含两侧三元组与路径），并且**自动降级**。影子期零差异 + 三台机器（含一台无 360 的干净机）达标，才允许谈默认切换。

---

## 12. 里程碑与决策门（建议）

| ID | 内容 | 出口门槛 | 建议版本 |
|---|---|---|---|
| M0 | 在临时目录编译两版 C：①朴素同步枚举 ②`FindFirstFileExW` + 大缓冲 + 多线程；在 3 台机器（本机 / 无 360 干净机 / 低配机）跑 §3 全套对照 | 若「全量扫描」拿不到 ≥1.3x，或 AV 有拦截 → **终止，不进入 2.8** | 2.7（不接线） |
| M1 | 定「目录事实」协议 + `tests/test_cscan.py` 边界矩阵 + 冻结夹具（先只跑 Python 侧基线） | 边界矩阵全绿；无 C 也能跑 | 2.8 |
| M2 | DLL + `ctypes` + `APP_SCAN_ENGINE` 开关（默认 `py`）+ 自动降级 + 门禁四处扩展 + 影子模式 | 影子期两版零差异；`run_tests.py` 全绿；AV 三环境实测通过 | 2.8 |
| M3 | 默认切 `c`（仅当 M2 全绿且实测 ≥1.3x） | 双形态、双引擎、`--self-test`、清单 SHA256 一致 | 2.9 或不做 |

**与 2.6 的关系**：2.6 正在把规则改成数据文件 + 指纹；C 评估刻意不碰 `core/rules.py`、`core/ruleset.py`、`core/data/`、`server.py`、`report.py`，避免与在途改动抢文件。若 2.6 之后 `classify()` 的调用点有变化，本文 §3.5 的 0.49s 需要重测（量级不会变）。

---

## 13. 明确不做 / 已知限制

- **不做**：C 参与删除、C 参与判定、C 联网、C 写盘、C 直接读 `config.json`、C 侧实现增量复用策略（那属于语义，必须留 Python）。
- **不做**：把扫描改成常驻服务/守护进程（会引入新的进程与生命周期面，属于另一个量级的工程）。
- **本评估的限制（务必知悉）**：
  1. **本机没有任何 C 工具链**（无 MSVC / MinGW / clang），且外网被限速（PyPI 下载 101.9 MB 的 `ziglang` 工具链在评估时间内只能到 46.9 MB）→ **PoC 源码已就绪但未编译**，§5 的上界由「同机原生参照 + 纯枚举地板」推得，不是 C 程序实测。**M0 必须在有工具链的机器上重跑，才能作为承诺数字。**
  2. 所有数字来自**一台**装了 360 的工作站；3.7 倍的放大来自 Store(MSIX) 安装方式（§2.2），本机很高的每操作单价另见 §2.3。跨机对比前请先按 §2.4 复现一次。
  3. 增量路径的 0.23s「额外 stat」是按 2,000 次 × 115 µs 估算，未单独做开关对照实验。

---

## 14. 待确认决策

| # | 决策 | 推荐 | 备选 |
|---|---|---|---|
| 1 | 2.7 是否引入 C | **不引入**，只做 M0 PoC 与门禁 | 2.7 直接接只读引擎（会与隔离区主题抢改动） |
| 2 | 若做，形态 | **DLL + `ctypes`** | 独立 exe 子进程（AV 风险更高）/ `.pyd`（ABI 绑定） |
| 3 | C 的职责边界 | **只输出目录事实**（情景 B） | 输出成品树（情景 C，收益 +0.2x，漂移面显著变大） |
| 4 | 默认引擎 | 影子期默认 `py`，显式开关切 `c` | 直接默认 `c`（不推荐） |
| 5 | 构建链 | **MSVC `/MT` x64** | MinGW 静态 |
| 6 | 是否先做「零语言切换」优化 | **先做**：①全深度体积索引 ②分片本地聚合降锁竞争 | 直接上 C（收益相近但成本高一个量级） |
| 7 | 是否纳入 `PLAN_FILES`（`release_gate.py` C4） | 需要（否则门禁不知道这份文档存在） | 暂不纳入（需同时改 `release_gate.py`，与 2.6 抢文件） |

---

## 15. 附录：原始数据与可复现脚本

评估用脚本都在临时目录（**未进仓库**）：`%TEMP%\c-eval\`

| 脚本 | 作用 |
|---|---|
| `measure_scan.py` | `run_scan` 在不同 `APP_SCAN_WORKERS` 下的全量耗时 |
| `measure_incremental.py` | 全量 + 快照写入 + 增量热扫描 + 快照体积 |
| `native_enum.py` | `FindFirstFileW` / `FindFirstFileExW(+Basic,+LargeFetch)` / `os.scandir` 三档枚举对照 |
| `bench_threads2.py` | 纯枚举、深度 2 分片的并行伸缩曲线 |
| `bench_meta.py` | 单次目录 `stat` / 枚举的单价 |
| `bench_synthetic.py` | 合成树（1,500 目录 × 6 文件）上 Python 与原生工具的每目录成本 |
| `profile_scan.py` / `profile_incremental.py` | `cProfile` 归因（注意：在 Store Python 下跑，占比不可移植） |
| `compare_oracle.py` | **C/Python 逐目录对照原型**（读 C 的 TSV，与 Python 侧逐路径比 `bytes/files/subdirs`） |
| `poc_scan.c` | PoC 源码：`FindFirstFileExW` + `FIND_FIRST_EX_LARGE_FETCH`、跳过 reparse、按目录输出 TSV + 汇总行；`cl /O2 /MT /utf-8 poc_scan.c` 或 `gcc -O2 -static` 即可构建（本机未编译） |

关键原始数字（便于交叉核对）：

```
产品运行时 全量: 1w 15.6s / 2w 9.4s / 4w 8.2s / 8w 9.2s    增量: 1.2s
纯枚举(3.10):    1t 11.30s / 2t 7.30s / 4t 5.19s / 8t 4.70s / 16t 4.93s
原生参照:        robocopy MT:1 12.0–12.3s / MT:8 7.5s / where 24.2s / attrib 115.3s
元数据单价(3.10): stat(同路径) 144µs / stat(不同目录) 115.5µs / 枚举 117.5–123µs per dir
Store Python:    同项 395–516µs（3.4–3.7x 放大），文件数多算 44,750（MSIX 别名）
classify:        70,841 次 / 0.488s / 6.89µs per call
tree_size:       Local 1.51s → 4.40/36.37GB（12%）；Roaming 2.45s → 2.38/36.46GB（7%）
去重:            15.8s / 619 候选 / 30 组 / 3,674MB 哈希
启动:            onefile 1,290ms / onedir 335ms
```

---

## 16. 一句话给下次评审

**先做那两件不需要新语言的事（全深度索引、降锁竞争），把 8.2s 压到 6s 出头；如果那时还嫌慢，再拿 M0 的编译实测来讨论 C —— 而不是现在用「Python 慢」这个前提去立项，因为实测下来它在这个负载上并不慢。**
