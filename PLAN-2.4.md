# PLAN-2.4 — 跨盘扫描根（自定义根出用户目录）

> 状态：**已发布 v2.4.0**（2026-11-29）；版本 2.4.0 已贯通并通过门禁，tag/Release 与 3 个资产已完成下载回环校验
> 承接：`PLAN-1.9.md` §3 决策 1「跨盘根待用户确认」、`PLAN-2.0.md` §6、`PLAN-2.2.md` §2、`PLAN-2.3.md` §6
> 版本规则：次版本依次递增、不跳号（`PLAN-1.5.md` §1）→ 本版 **2.4.0**

## 1. 背景：仓库里还没做完的部分

2.0 收口后各版都把同一批条目记为「明确不做 / 留候选」。逐条盘点与处置：

| 未完成项 | 来源 | 处置 |
|---|---|---|
| **跨盘根（用户目录之外的自定义扫描根）** | 1.9 列「待用户确认」；2.0/2.2/2.3 反复顺延，注明**需单独论证** | **本版做**：本文件即那份单独论证 |
| 按根分自动清理策略 | 1.9 / 2.0 / 2.3 冻结 | 不做（见 §7） |
| 多根并行扫描 | 1.9 / 2.0 / 2.3 冻结 | 不做（见 §7） |
| 窗口图标 / 窗口尺寸记忆 | 2.1 / 2.3 明确不做 | 不做（见 §7） |
| 扫描性能优化 | 2.0 起口径改为「≤7s / 同机同比不回退」，已收口 | 不立项 |
| 代码签名 | 2.2 / 2.3：无证书 | 不做（见 §7） |
| Nuitka 重评 | 2.2 实测否决，前置条件为签名 + 白名单 | 不重开 |

因此 2.4 只取**跨盘根**这一项：它是多根能力真正落地的最后一块，也是仓库里唯一被明确标注「需要单独安全论证」的功能。

## 2. 目标与范围

**目标**：允许把本机**固定磁盘**上的常用目录（如 `D:\Downloads`）登记为扫描根，一键切换扫描；
同时保持既有删除面、四级分类、自动清理与 G1–G6 安全不变量**一字不改**。

| in scope | out of scope |
|---|---|
| `core/roots.py`：跨盘根校验（固定磁盘、系统目录/其它用户目录黑名单） | 网络盘 / 可移动盘 / 光驱 / RAM 盘（一律拒绝） |
| `/api/scan`：`home 内任意路径` **或** `已登记根（含其子目录）` 放行 | 放宽为「任意本地绝对路径」 |
| CLI `--root`：同一放行规则，退出码语义不变 | 无人值守 `--auto`、多根并行 |
| UI：根管理文案、跨盘标识、磁盘标签按当前根盘符显示 | 按根分自动清理、多根同时扫描 |
| `tests/test_roots.py` 扩展（不新增测试组） | 新增依赖 / 新端点 / 新配置字段 |

**兼容性三条**

1. **home 内路径行为不变**：`/api/scan` 传未登记的 `USER_HOME` 内路径仍 200（旧客户端、CLI、既有回归不受影响）。
2. **home 外未登记路径仍拒绝**：`/api/scan` 403、CLI 退出码 `3`，与 2.3 一致。
3. **配置只加不改**：`roots` 字段结构不变（`path` / `label`），`/api/roots` 仅新增派生字段 `outsideHome`（供 UI 标注，不落盘）。

## 3. 安全论证（信任边界变更）

### 3.1 变更边界

| | 2.3 及之前 | 2.4 |
|---|---|---|
| 可扫描根 | 必须 `inside(USER_HOME, root)` | `inside(USER_HOME, root)` **或** 命中已登记根（含其子目录） |
| 可登记根 | 必须位于 `USER_HOME` 内 | home 内规则不变；home 外追加 §3.2 五道闸 |
| 可删除路径 | `inside(STATE.root(), path)` | **不变**（删除仍只发生在本次扫描根内） |

关键点：**放宽的是「能扫哪里」，不是「能删哪里」**。执行端仍以 `STATE.root()` 为唯一边界，保护分级、二次确认令牌、回收站、批量逐项校验全部照旧。

### 3.2 home 外根的入闸条件（全部满足才放行）

1. **本机固定磁盘**：`GetDriveTypeW` 必须为 `DRIVE_FIXED(3)`；网络盘（4）、可移动盘（2）、光驱（5）、RAM 盘（6）一律拒绝——避免慢扫描、拔盘中断与不可信共享。
2. **非盘符根**：`D:\` 这类整盘根拒绝。
3. **系统保护段黑名单**（沿用 `FORBIDDEN_SEGS`）：`windows` / `program files` / `program files (x86)` / `programdata` / `system32` / `syswow64` / `$recycle.bin` / `system volume information` / `recovery` / `perflogs` / `boot` / `windowsapps`。
4. **不进入其它用户目录**：落在 `dirname(USER_HOME)`（通常是 `C:\Users`）之下、但不在当前用户 home 内的路径拒绝（如 `C:\Users\Public`、`C:\Users\Other`）。
5. **环境变量二次拦截**：`WINDIR` / `SystemRoot` / `ProgramFiles` / `ProgramFiles(x86)` / `ProgramData` 命中的路径拒绝（与 home 内规则一致）。

另外沿用既有约束：绝对本地路径、不含 `..`、非 UNC、长度 ≤512、必须真实存在、与已有根不重复不嵌套、最多 8 个。

### 3.3 威胁模型与结论

| 风险 | 评估 |
|---|---|
| 误删系统/程序目录 | 扫描根不能登记为系统保护目录；删除仍走 `classify()` 与 `STATE.root()` 双重边界 → 不扩大 |
| 读取/清理他人用户数据 | `dirname(home)` 下非本人目录明确拒绝；其它用户目录本身也不在系统保护段内，故单独加闸 |
| 扫描不可信共享 / 慢盘 | 只允许固定磁盘，网络/可移动盘在 `isdir` 之前就按盘型拒绝 |
| 拔盘导致数据半途消失 | 固定磁盘不受影响；可移动盘本版直接不支持 |
| 快照/缓存串根 | `core/snapshot.py` 的 `root_key()` 以 `normcase(abspath(root))` 的 SHA1 分片，D 盘与 C 盘天然隔离 |
| 权限不足 | 与 home 内一致：读/删失败逐项记录，不整体报成功；提权仍走界面「以管理员身份重启」 |
| G1–G6 | 分类、7 天新鲜度、默认关闭、可撤销、CLI 零删除、`--yes` 显式确认全部不动 → 不破坏 |

**结论**：信任边界从「用户目录内」扩展为「用户目录内 ∪ 显式登记的本机固定磁盘目录」，扩展部分由用户显式登记，且受五道闸与删除端双重边界约束；运行时零新增删除/执行能力。

## 4. 技术设计

### 4.1 `core/roots.py`

- 新增 `DRIVE_FIXED = 3` 与 `_drive_type(path)`：`ctypes.windll.kernel32.GetDriveTypeW`，取不到返回 `-1`（**fail-closed**）。
- `validate_item(path, home, existing, label=None, drive_type=None)`：
  - `drive_type` 仅用于测试注入，默认走真实 `_drive_type`；
  - home 内路径走原逻辑不变；
  - home 外路径依次执行 §3.2 五道闸；
  - 错误文案直说原因（「只能登记本机固定磁盘上的目录」「不能登记其它用户目录」）。
- 新增纯函数 `scan_allowed(path, home, registered)`：
  - `inside(home, path)` → `True`（**保持旧行为**）；
  - `inside(任一登记根, path)` → `True`；
  - 否则 `False`。
  - 只做路径比较，零 IO、零执行；`/api/scan` 与 CLI 共用这一个判定点。
- `validate_list` 签名不变，天然复用新规则。

### 4.2 `server.py`

- `_post_scan`：`inside(USER_HOME, root)` 改为 `roots_mod.scan_allowed(root, USER_HOME, [r["path"] for r in CFG.get("roots") or []])`；403 文案改为「只允许扫描当前用户目录或已登记的常用根目录下的路径」。其余校验顺序（`isdir` → 参数 → 启动扫描）不变。
- `_roots_list`：每项派生 `outsideHome`（`not inside(USER_HOME, path)`），不写 config；`/api/roots` 响应结构向后兼容（只增字段）。

### 4.3 `cli.py`

- `--root` 放行条件与 `_post_scan` 同源：`app.roots_mod.scan_allowed(root, app.USER_HOME, app.CFG 的 roots)`。
- 帮助文案由「必须位于当前用户目录内」改为「当前用户目录内，或已登记的常用根」。
- 退出码不变：未登记 home 外路径仍 `3`；G5「CLI 零删除 API」不受影响。

### 4.4 前端

- 根管理弹窗说明：改为「当前用户目录内，或本机固定磁盘上的目录（如 `D:\Downloads`）；网络盘/可移动盘不支持」。
- 根列表：`outsideHome` 为真时显示「跨盘」标签。
- 磁盘信息条：`renderNet()` 不再写死「C 盘」，按 `state.root` 的盘符显示（如「D 盘」）；无盘符时退回「磁盘」。
- 扫描框旁的边界提示同步更新。

### 4.5 测试（扩展现有 `tests/test_roots.py`，不新增组）

- 单元：注入 `drive_type` 覆盖固定盘放行、网络盘/可移动盘拒绝、盘符根、系统段、`dirname(home)` 下其它用户目录、不存在、重复/嵌套。
- `scan_allowed` 纯函数矩阵：home 内、登记根自身、登记根子目录、未登记 home 外、`..` 与 UNC。
- API 闭环（有第二块固定盘时）：`/api/roots/add` 登记 `D:\` 下临时目录 → `/api/scan` 200 → 清理登记与临时目录；未登记 home 外路径 403；home 内未登记路径 200（兼容）。
- 收尾恢复 `CFG["roots"]` 与删除临时目录，保持组可重复运行。

## 5. 里程碑

| ID | 内容 | 出口门槛 | 状态 |
|---|---|---|---|
| M0 | 盘点遗留项、落盘本文档并注册 `PLAN_FILES` | 范围/安全论证定稿 | 完成 |
| M1 | `core/roots.py` 跨盘校验 + `scan_allowed`；`/api/scan` 与 CLI 接入 | 单测矩阵通过；home 内行为零变化 | 完成 |
| M2 | UI 文案、跨盘标识、磁盘盘符标签；`/api/roots` 派生字段 | 无头 UI 核验 0 控制台错误 | 完成 |
| M3 | 扩展 `tests/test_roots.py`；真机 D 盘闭环 | 回归全绿、G1–G6 全绿 | 完成 |
| M4 | bump 2.4.0（6 处）、CHANGELOG/README/PLAN 回写、门禁 C1–C7、构建与清单 | 门禁全绿；产物版本一致 | 完成 |

## 6. 验收标准

1. `D:\Downloads` 这类**固定磁盘**目录可登记并扫描成功；`\\server\share`、可移动盘、`D:\`、`C:\Windows`、`C:\Users\Public`、不存在目录全部 400 拒绝且文案可读。
2. `/api/scan` 对已登记跨盘根（含其子目录）返回 200；对未登记 home 外路径仍 403；对 home 内未登记路径仍 200。
3. CLI `--root D:\...`（已登记）可扫描；未登记 home 外仍退出码 `3`；`--dry-run` / 无 `--yes` 仍零删除。
4. 删除端、分级、自动清理零改动；G1–G6 与既有回归全绿；Ruff check/format 干净。
5. 版本 2.4.0 贯通 6 处；README 的「跨盘根暂不支持」口径更新为「固定磁盘可登记，网络/可移动盘不支持」。
6. 门禁 C1–C7 全绿（C5/C7 需重建产物）；`--self-test` 通过。

## 7. 风险与不做项

- **信任边界是本次唯一实质变更**：以「显式登记 + 固定磁盘 + 五道闸 + 删除端 `STATE.root()`」约束，不提供「任意路径随便扫」。
- **平台依赖**：`GetDriveTypeW` 取不到即拒绝（fail-closed）；项目本就仅支持 Windows。
- **CI 可能没有第二块固定盘**：单元测试用注入盘型覆盖；D 盘 API 闭环在本机执行，CI 无第二盘时该段显式跳过并打印提示，不伪造通过。
- **明确不做**：按根分自动清理策略、多根并行扫描、窗口图标/尺寸记忆、代码签名、Nuitka 重评、更新检查（1.6 已取消）、多语言。
- **不做永久删除、无人值守 `--auto`、配置写入等新能力**。

## 8. 偏差记录（实施回写）

| # | 规划口径 | 实际落地 | 原因 / 处置 |
|---|---|---|---|
| 1 | §4.1 `core/roots.py` 只做字符串 + `isdir` | 新增 `GetDriveTypeW` 只读盘型查询（失败即拒绝） | 固定磁盘判定无法用纯字符串完成；只读 API，`fail-closed` 不引入删除/执行面 |
| 2 | §4.3 CLI 注入方只需 `inside` | `cli.run_cli` 改为读取 `app.roots_mod` 与 `app.CFG["roots"]` | 与 `/api/scan` 共用同一放行口径；`tests/test_gate.py` 的假 App 同步补齐这两个属性 |
| 3 | §4.5 跨盘 API 用例直接 add | 先清空根表、并在两次扫描之间等 `running` 结束 | 前序「8 个上限」用例会把根表占满；后台扫描未收尾会让下一次 `/api/scan` 返回 409 |
| 4 | 未列 UI 磁盘标签 | 修复 `renderNet()` 写死「C 盘」 | 跨盘根会让占用条错标盘符；改为按 `state.root` 盘符显示，属本版必要收尾 |
| 5 | §6.6 C5/C7 需重建产物 | 本地构建 onefile + onedir + Inno Setup 安装包，清单 2 个产物 | exe 14,132,057 字节；`AppDataCleaner-Setup-2.4.0.exe` 13,435,585 字节 |
| 6 | `PLAN-1.9.md` §3.1 写「跨盘待确认」 | 历史文件保持原文，不追改 | 以免改写已发布计划的论证；2.4 的结论以本文件、README、CHANGELOG 为准 |

### 8.1 验收实测（2026-11-29，本机）

- Ruff check + format 全绿（48 个文件）。
- `run_tests.py` **21/21 组**；`tests/test_roots.py` **69/69**（新增跨盘矩阵），D 盘真机闭环实际执行（未跳过）。
- `pytest` **22 用例**全绿；覆盖率 **77%**（门槛 75%），`core/roots.py` 90%。
- `release_gate.py` **C1–C7 7/7**；`--self-test` **17/17**。
- 无头服务 `/api/info` 返回 `version=2.4.0`、`build=2026-11-29`；`node --check static/app.js` 通过。
- 双形态 `--version` 均为 `AppDataCleaner v2.4.0`；`dist/release.json` 为 v2.4.0 / 2 个产物。

### 8.2 发版载体（2026-11-29）

- tag `v2.4.0` → 提交 `ecaceae`（main，2026-11-29）；CI `46240941725` **success**。
- Release `https://github.com/mekks561/appdata-cleaner/releases/tag/v2.4.0`（非 draft、非 prerelease）。
- Release 资产 **3 个**，均已完成下载回环校验（大小与 SHA256 与本地一致）：

| 资产 | 大小（字节） | SHA256 |
|---|---|---|
| `AppDataCleaner.exe` | 14,132,057 | `23dd58c0a16fa2105577b8a68c01f1b65f15edf76af481ddcf398f57a8d5901e` |
| `AppDataCleaner-Setup-2.4.0.exe` | 13,435,585 | `b4f163dac4e8e27ceb390466c3709ce1fed72c67f2dee879aa55239e536fa7c9` |
| `release.json` | 422 | `190faf04b2bd6d9af6990d797b71b9659a4796c506248aed5a0237b4d478789c` |
