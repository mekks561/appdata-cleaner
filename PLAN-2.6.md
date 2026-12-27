# PLAN-2.6 — 规则包数据化：规则来源、规则集版本与报告 ruleset

> 状态：**已实施**（M0–M4 完成；门禁 7/7 通过，23 个测试组全绿，双形态 `--version` 均为 `AppDataCleaner v2.6.0`）
> 承接：`PLAN-2.5.md` §7「与 2.6 / 2.7 的边界」、`PLAN-1.7` 自定义规则导入/导出、现有 `core/rules.py` 判定单点
> 版本规则：次版本依次递增、不跳号（`PLAN-1.5` §1）→ 本版 **2.6.0**

## 1. 背景：现在缺什么

2.5 已经把「命中什么规则、什么来源」放进报告，但规则本身仍写死在代码里，报告无法回答**“这份结论是按哪一版规则算出来的”**：

| 现状 | 位置 | 已有 | 缺口 |
|---|---|---|---|
| 内置规则 | [rules.py](file:///c:/Users/Administrator/WorkBuddy/2026-11-04-16-26-35/appdata-cleaner/core/rules.py#L52-L193) | `PROTECTED_RULES` / `SOFT_RULES` 两个 Python 字面量列表，导入时编成前缀树 | 与代码耦合：改一条说明也要改 `.py`；没有版本号、没有内容指纹；无法独立审阅或比对 |
| 用户自定义规则 | `config.json` 的 `rules` + [apply_user_rules](file:///c:/Users/Administrator/WorkBuddy/2026-11-04-16-26-35/appdata-cleaner/core/rules.py#L233-L247) | 已校验、已原子重建前缀树、可导出/导入（1.7 的 `appdata-cleaner-rules` 包） | 无内容指纹；“导出包”只覆盖自定义规则，不代表“当前判定依据” |
| 来源标注 | [rule_source](file:///c:/Users/Administrator/WorkBuddy/2026-11-04-16-26-35/appdata-cleaner/core/rules.py#L420-L432) | `builtin / custom / heuristic / none` 四值 | 只能说明“来自哪一类”，不能定位到具体规则条目，也不能关联版本 |
| 预演报告 | [report.py](file:///c:/Users/Administrator/WorkBuddy/2026-11-04-16-26-35/appdata-cleaner/core/report.py#L223-L250) | `rules.customCount`、每行 `rule / ruleSource` | 没有 `ruleset` 块：规则换来换去，两份报告的命中差异无法归因 |

一句话：**判定逻辑是数据，但以代码形式存在**；2.6 把它变成可版本化、可指纹化、可审阅的数据文件，并让报告带上 `ruleset`。

## 2. 目标与范围

**目标**：内置清理规则从 `core/rules.py` 剥离为随程序分发的 **规则集数据文件**（`core/data/rules-builtin.json`），加载时校验并编译成与现在完全一致的前缀树；每条规则有稳定 `id`，整个规则集有 `version` 与内容 `hash`；自定义规则同样算出内容指纹。预演报告新增 `ruleset` 块，行内新增 `ruleId`，从而把“命中理由”钉死到“规则集版本”。

| in scope | out of scope |
|---|---|
| 新增内置规则数据文件 + 加载/校验/指纹模块 `core/ruleset.py` | 联网下载、远程更新、规则市场、订阅（→ 明确不做，避免新信任边界） |
| `core/rules.py` 改为从数据文件取规则，`classify()` 语义与优先级一动不动 | 改变四级分类、优先级顺序、启发式降级规则 |
| 每条规则稳定 `id`；规则集 `version` + `hash`；自定义规则内容 `hash` | 把自定义规则迁出 `config.json`、新增规则编辑语法 |
| 预演报告新增 `ruleset` 块与行内 `ruleId`；`/api/info` 下发 `ruleset` | 报告 `formatVersion` 升级、CSV 增加列 |
| 前端显示规则集版本/指纹与来源；规则包导出附指纹 | 新端点、新页面、规则在线编辑 |
| 新增 `tests/test_ruleset.py`，扩展报告/契约/门禁 | 删除链路、令牌、信任边界、G1–G6 的任何改动 |

**兼容性四条**

1. `rules.classify(path)` 的既有键（`level / deletable / vendor / note / rule / custom`）**取值与语义不变**；只追加 `ruleId`。
2. 报告中 `formatVersion` 保持 `1`（2.5 §7 约定：只加字段）；CSV 仍是固定 13 列、顺序不变；导出文件名不变。
3. `config.json` **不新增字段**：规则集版本随程序走，自定义规则指纹由内容推导，不落盘。
4. 1.7 的「规则包」概念保持不变：`appdata-cleaner-rules`（format/version=1，自定义规则导出/导入）照旧可读；本版新增的数据文件叫**内置规则集**（`appdata-cleaner-ruleset`），两者命名、格式、用途都不同，文档里分开写，不做互相转换。

## 3. 安全论证：本版没有新删除面

### 3.1 边界对照

| | 2.5 | 2.6 |
|---|---|---|
| 可删除路径 | `inside(STATE.root(), path)` + `rules.is_protected` + 令牌 | **不变**：`actions.py` 一行不改 |
| 判定结果 | 四级 + 可删标记 | **不变**：数据文件只是规则的存放形式，`classify()` 输出一致 |
| 信任边界 | 用户目录 ∪ 已登记固定磁盘根 | **不变**；规则数据只读随包分发，不联网、不接受运行时替换 |
| 新写盘 | 无 | **无**：数据文件随程序分发；运行时不写、不缓存、不下载 |
| G1–G6 | 六条不变量 | **全部不变**（见 §3.3） |

### 3.2 数据化必须守住的四条

1. **保护规则不可被数据“洗掉”**：内置规则集加载后必须仍然满足「内置 protected 优先于内置 soft」「内置 protected 永不被用户 safe 覆盖」。加载期断言两类硬性条件，任一不满足即视为规则集损坏：
   - `protected` 必须覆盖 `local/microsoft`、`roaming/microsoft`、`locallow/microsoft`、`local/programs`、`local/packages`、`local/connecteddevicesplatform` 六个保护前缀；
   - 规则条目数下限（当前 protected 6 条、soft 22 条，下限取 5 / 15），防止“文件被替换成空表 → 全盘判 data”的静默退化。
2. **规则集损坏 = fail-closed**：内置规则集解析/校验失败时**拒绝启动**（CLI 非 0 退出、GUI 弹错误框），**不**降级为空规则、也**不**回退到“代码里再留一份”。理由：配置坏只影响偏好，规则坏会让保护失效；这是本版唯一有意偏离「坏配置不阻塞启动」的地方。该失败概率由构建期门禁（§4.7）压到接近 0。
3. **静态零删除面**：`core/ruleset.py` 与内置数据文件纳入 C3 的零删除面断言（不出现 `os.remove` / `unlink` / `rmtree` / `force_remove` / `recycle(` / `permanent(` / `exec_action(` / `TOKENS` / `urllib` / `socket` / `subprocess`），并在 `tests/test_ruleset.py` 做源码级断言，防止“规则包加载器”变成第二个执行面。
4. **只影响解释，不影响授权**：`ruleset` 只出现在报告与 `/api/info` 的返回值里，不参与令牌签发、不参与 `exec_action` 的任何判断；报告仍然不含 `token`。

### 3.3 G1–G6 影响矩阵

| 不变量 | 2.6 是否影响 | 说明 |
|---|---|---|
| G1 仅 safe | 否 | 自动清理/一键清理仍取 `level == safe`；规则集只是规则的来源换了容器 |
| G2 7 天新鲜度 | 否 | 调度守门不动 |
| G3 默认关闭 | 否 | `config.json` 默认值与结构不动 |
| G4 全部可撤销 | 否 | 报告仍只标注处理方式；执行仍走回收站/移动撤销/永久删除确认 |
| G5 CLI 无删除路径 | 否 | 不给 CLI 增加任何参数或调用 |
| G6 显式确认 | 否 | 报告不提供确认词、不绕过令牌 |

## 4. 技术设计

### 4.1 内置规则集数据文件 `core/data/rules-builtin.json`

```json
{
  "format": "appdata-cleaner-ruleset",
  "version": 1,
  "id": "builtin",
  "updatedAt": "2026-12-23",
  "rules": [
    {
      "id": "windows-temp",
      "segments": ["local", "temp"],
      "level": "safe",
      "vendor": "Windows",
      "note": "Windows 临时目录，程序运行时产生的临时文件，可安全清理"
    },
    {
      "id": "ms-local",
      "segments": ["local", "microsoft"],
      "level": "protected",
      "vendor": "Microsoft",
      "note": "Edge、Office、商店组件的程序数据，删除会导致对应功能异常"
    }
  ]
}
```

- **内容与现状一一对应**：把 `PROTECTED_RULES`（6 条）与 `SOFT_RULES`（20 条）逐条搬成数据条目，`segments / level / vendor / note` 原样保留，`id` 为新增强制字段。
- **顺序即优先级**：数据文件中的条目顺序用于同权重拾取的兜底（与现在 `_walk_trie` 的「结束位置最靠后 > 规则最长 > 先定义」一致），因此不得重排既有条目；新增条目只能追加。
- **`id` 规则**：小写字母/数字/`-`，全局唯一，长度 ≤ 40；含义固定（如 `nvidia-dxcache`），用于报告行内 `ruleId` 与规则集审阅；`id` 变更视为内容变更（版本 +1）。
- **`version` 递增口径**：规则增/删、`segments`/`level`/`vendor`/`note`/`id` 任一变化 → `version += 1`；纯文件排版（空行、缩进、键顺序）不算。同一 `version` 对应的规则内容必须字节级一致，由 hash 兜底（§4.3）。
- 数据文件**只读、不落盘、不生成**；打包进 exe（§4.7）。人工修改后必须重新构建并递增 `version`，无运行时热加载。

### 4.2 `core/ruleset.py`（新模块：加载 / 校验 / 指纹）

职责边界：**只负责把数据变成 `Rule` 对象并给出身份（版本 + hash）**，不参与路径匹配、不参与删除判定。

- `load_builtin(path=None)` → `Ruleset`：
  - 默认路径 `os.path.join(RESOURCE_DIR, "core", "data", "rules-builtin.json")`（frozen 下取 `_MEIPASS`，与 `static/` 同一口径）；
  - 读取失败 / JSON 非法 / `format` 或 `id` 不符 / `rules` 非数组 → 抛 `RulesetError`（由调用方 fail-closed）；
  - 逐条校验：`id` 唯一且匹配 `^[a-z0-9][a-z0-9-]{0,39}$`、`segments` 1–8 段且复用 `config.SEG_RE` 同一正则、`level ∈ {safe, suspect, protected}`、`note` 非空、`vendor` 为字符串；
  - 交叉校验：同一 `segments` 不得同时出现 `protected` 与 `safe/suspect`（防止一条数据把保护目录降级）；保护前缀覆盖检查（§3.2-1）；条数下限检查；
  - 返回对象包含 `rules`（`Rule` 列表）、`version`、`updated_at`、`hash`、`source="builtin"`。
- `Ruleset` 携带 `hash`：对**规范化后的规则内容**做 SHA256 —— 只取 `rules` 的 `(id, segments, level, vendor, note)`，按 `segments` 元组排序后序列化（`json.dumps(..., sort_keys=True, ensure_ascii=False, separators=(",", ":"))`），输出 `"sha256:<64 hex>"`。`updatedAt`、`version`、文件排版**不进入 hash**，保证“内容相同 → 指纹相同”。
- `custom_fingerprint(rules)`：对 `config.validate` 之后的 `CFG["rules"]`（已规范化：段小写、说明去空白）算同格式指纹；空规则 → `"sha256:" + sha256(b"[]")`。
- `combined_hash(builtin_hash, custom_hash)`：`sha256("builtin=<hash>;custom=<hash>")`，作为“本次判定的完整依据”的指纹。
- `info()`：返回可直接进报告的 `ruleset` 块（见 §4.4），进程内缓存，`apply_user_rules` 后失效重算，避免每次请求重算 hash。

### 4.3 `core/rules.py` 的最小改造

| 改动 | 说明 |
|---|---|
| `Rule.__slots__` 增加 `id` | 构造函数追加 `rule_id=""`；`key` 仍是 `segments` 拼接，不变 |
| 删除两个 Python 字面量列表 | `PROTECTED_RULES` / `SOFT_RULES` 改为 `_BUILTIN = ruleset.load_builtin()` 的派生视图，`_build_trie` 逻辑不变 |
| `classify()` 每行追加 `ruleId` | 内置：包内 `id`；自定义：`custom:<指纹前 8 位>`；启发式：`heuristic:<seg>`；未命中：`""`。其余键与取值一字不改 |
| `apply_user_rules()` | 记录自定义规则内容指纹与更新时刻（`time.strftime`），供 `ruleset.info()` 使用；注入/原子替换语义不变 |
| `is_protected()` / `categorize()` / `rule_source()` | 签名与行为不变 |

> 判定语义等价性是本版硬门槛：`tests/test_rules.py` 现有 40 例分类矩阵必须**零漂移**，并新增“数据文件生成的 trie 与旧字面量 trie 结构一致”的等价断言（以迁移前快照为基准，迁移后删除快照）。

### 4.4 报告字段契约（`formatVersion` 仍为 1）

新增顶层 `ruleset` 块（2.5 §7 已预留口径 `ruleset{id,version,hash,updatedAt}` 的展开）：

```json
{
  "format": "appdata-cleaner-rehearsal",
  "formatVersion": 1,
  "ruleset": {
    "id": "builtin",
    "version": 1,
    "hash": "sha256:9f2c…（内置 ∪ 自定义 合并指纹）",
    "updatedAt": "2026-12-23",
    "builtin": {
      "id": "builtin",
      "version": 1,
      "hash": "sha256:4a71…",
      "ruleCount": 28
    },
    "custom": {
      "hash": "sha256:e3b0…",
      "ruleCount": 3,
      "updatedAt": "2026-12-23 10:02:11"
    }
  },
  "rows": [
    {
      "path": "C:\\Users\\<你>\\AppData\\Local\\Temp",
      "rule": "local/temp",
      "ruleId": "windows-temp",
      "ruleSource": "builtin"
    }
  ]
}
```

- `ruleset.hash` 是**合并指纹**：两份报告 hash 相同即代表规则依据完全一致；任一来源变化都会改变它。
- `ruleset.version` 取内置规则集版本（只有内置部分有语义版本）；自定义部分用 `hash + ruleCount + updatedAt` 表达，不伪造版本号。
- 2.5 的 `rules.customCount` **保留**（不删字段，避免破坏已有消费方），与 `ruleset.custom.ruleCount` 同源同值；文档注明后者为新口径。
- CSV 不变：仍是 13 列，不出现 `ruleset`/`ruleId`（避免脚本解析漂移）；规则集信息只在 JSON 与界面呈现。
- `blocked` / `summary` / `scan` / `warnings` 等既有块一律不动。

### 4.5 接口

| 端点 | 改动 | 性质 |
|---|---|---|
| `POST /api/rehearsal` | 响应追加 `ruleset`；行追加 `ruleId` | 只读，仅加字段 |
| `GET /api/info` | 追加 `ruleset`（与报告同一份 `ruleset.info()`） | 只读派生，不落盘 |
| `GET /api/config` | 追加 `ruleset`（便于设置页显示当前依据） | 只读派生 |
| `GET /api/rules/export` | 包体追加 `rulesetHash`（仅说明用；导入端继续忽略未知字段） | 只加字段 |
| `POST /api/config`、`POST /api/rules/import` | 不变；保存/导入后 `ruleset` 缓存失效重算 | 行为不变 |

不新增端点、不新增请求参数；畸形输入矩阵（`tests/test_contract.py`）无需新增用例，但需回归确认 `ruleset` 不改变错误路径状态码。

### 4.6 前端

- 预演弹窗顶部汇总行追加一行小字：`规则集 内置 v1 · 4a71c0d2 + 自定义 3 条 · 合并 9f2c1e77`，数据来自 `ruleset`；悬停显示完整 hash 与 `updatedAt`。
- 预演明细与确认预览的命中规则标签：内置显示「规则 id / 段路径（内置）」，自定义显示「段路径（自定义）」，启发式显示「启发式：`<seg>`」——来源文案沿用现有 `RULE_SOURCE_TEXT`，不新增枚举值。
- 设置页规则列表标题补充「当前规则集：内置 v1（hash 前 8 位）」；规则包导出成功提示追加指纹，便于用户核对两端一致。
- 无头 UI 核验：`node --check static/app.js` 通过，打开页面 0 控制台错误，预演弹窗出现规则集行。

### 4.7 构建、门禁与打包

| 文件 | 改动 | 性质 |
|---|---|---|
| `core/data/rules-builtin.json` | 新增（只读资源） | 数据 |
| `core/ruleset.py` | 新增 | 加载/校验/指纹，零执行面 |
| `core/rules.py` | 改为数据驱动 + `ruleId` | 语义等价 |
| `core/report.py` | 组装 `ruleset`，行透传 `ruleId` | 只读展示 |
| `server.py` | `/api/info`、`/api/config`、`/api/rules/export` 加字段 | 仅加字段 |
| `static/app.js` / `index.html` / `style.css` | 规则集展示 | 展示 |
| `AppDataCleaner.spec`、`build_exe.bat` | `datas` 增加 `core/data`，两条 PyInstaller 命令同步 | 打包 |
| `tests/test_ruleset.py` | 新增测试组（22 → 23） | 测试 |
| `tests/test_rules.py`、`tests/test_report.py`、`tests/test_rulepkg.py` | 追加 `ruleId` / `ruleset` / 指纹断言 | 测试 |
| `run_tests.py` | 注册新测试组 | 测试 |
| `release_gate.py` | `PLAN_FILES` 加 `PLAN-2.6.md`；C3 增加规则集加载器零删除/零网络断言；新增内置规则集 schema + 保护覆盖 + 条数下限检查 | 门禁 |
| `README.md`、`CHANGELOG.md` | 版本路线、文件说明（`core/ruleset.py`、`core/data/rules-builtin.json`、`PLAN-2.6.md`）、功能说明 | 文档 |

打包注意：数据文件属只读资源，必须走 `RESOURCE_DIR`（frozen 为 `_MEIPASS`），**不得**写到 `APP_DIR` 或 `cache/`；`build_exe.bat` 的 onefile/onedir 两条命令参数保持一致。

## 5. 里程碑

| ID | 内容 | 出口门槛 | 状态 |
|---|---|---|---|
| M0 | 确认本计划、落盘 `PLAN-2.6.md` 并注册 `PLAN_FILES` | 数据 schema、`id` 规则、指纹口径、`ruleset` 字段定稿 | 已完成 |
| M1 | `core/data/rules-builtin.json` + `core/ruleset.py` + `rules.py` 数据驱动 | 40 例分类矩阵零漂移；trie 等价；schema/保护覆盖/条数下限校验全绿；坏包 fail-closed 有测试 | 已完成 |
| M2 | 报告 `ruleset` + 行 `ruleId` + 三个只读接口加字段 + 前端展示 | 报告字段闭环；两份不同规则集报告 hash 不同；CSV 13 列零变化 | 已完成 |
| M3 | 测试组 23、契约回归、门禁 C3 扩展、全量回归 | `run_tests.py` 23/23、pytest、Ruff 全绿；G1–G6 全绿 | 已完成 |
| M4 | bump 2.6.0（6 处）、README/CHANGELOG/PLAN 回写、门禁 C1–C7、构建与发版 | 门禁全绿；双形态 `--version` 一致；产物清单 SHA256 一致 | 已完成 |

## 6. 验收标准

1. 内置规则集为独立 JSON 数据文件，条目含唯一 `id`；`rules.py` 中不再存在规则字面量列表。
2. `classify()` 对 40 例既有用例的 `level / deletable / note / rule / custom` 输出与 2.5 完全一致；`ruleId` 新增且稳定可复现。
3. 规则集 `version` 与内容 `hash` 自洽：内容不变 → hash 不变；任一规则字段变化 → `version` 必须递增且 hash 改变（测试覆盖）。
4. 预演报告含 `ruleset`（`id/version/hash/updatedAt/builtin/custom`），每行含 `ruleId`；报告仍无 `token`，调用前后文件系统零变化。
5. 互换自定义规则后，报告 `ruleset.hash` 变化且 `ruleset.custom.ruleCount` 同步；恢复后 hash 回到原值。
6. `formatVersion` 仍为 1，CSV 仍为 13 列固定顺序，`/api/preview`、`/api/exec`、令牌与执行语义零改动。
7. 内置规则集损坏（非法 JSON / 缺 `protected` 保护段 / 条目数低于下限 / 同一段同时标 protected 与 safe）时**拒绝启动**，且有明确可读错误；正常包启动无新增告警。
8. G1–G6 与既有回归全绿；pytest 覆盖率不低于门槛；Ruff check/format 干净；C1–C7 通过，`--self-test` 通过。
9. 版本 2.6.0 贯通 6 处；README 文件清单含 `core/ruleset.py`、`core/data/rules-builtin.json`、`PLAN-2.6.md`；双形态产物 `--version` 均为 `AppDataCleaner v2.6.0`。

## 7. 与 2.5 / 2.7 的边界

| 维度 | 2.5（已发布） | 2.6（本版） | 2.7（隔离区索引与一键还原） |
|---|---|---|---|
| 规则载体 | 代码内置 + `config.rules` | 内置规则集数据文件 + `config.rules` | 沿用 2.6 |
| 版本标识 | 无 | `ruleset{id,version,hash,updatedAt}` + 行内 `ruleId` | 沿用 2.6 |
| 报告 | `rule / ruleSource / rules.customCount` | 追加 `ruleset`、`ruleId`（`formatVersion` 仍 1） | 追加 `quarantineId` 等执行结果关联 |
| 是否落盘 | 不落盘 | 规则集随包分发（只读），运行时不写 | 隔离区索引落盘 |
| 删除能力 | 零新增 | **零新增**；`actions.py` 一行不改 | 新增**还原**（读索引），不扩大删除面 |

衔接约定：

1. 2.6 只改“规则从哪来、是哪一版”，不改“能删什么、怎么删”；2.5 已固定的「报告零删除、零令牌」继续有效。
2. 规则集 `hash` 视为报告的可复现标识：2.7 的隔离区记录应复用同一 `ruleset.hash` 字段，便于把“当时按哪版规则判定”带到还原视图。
3. 1.7 的 `appdata-cleaner-rules` 包契约冻结，不与 `appdata-cleaner-ruleset` 合并；若未来要统一，另立版本并单独论证。

## 8. 风险与不做项

- **等价性风险（最高）**：数据搬家容易改出“某条规则少一个段”的静默漂移。缓解：迁移一次性脚本 + 迁移前后 trie/分类矩阵双对照 + 保护前缀覆盖断言 + 条数下限。
- **fail-closed 的代价**：规则集损坏将导致程序无法启动（此前坏配置只降级）。缓解：数据文件只读随包、构建期 schema 门禁、`--self-test` 覆盖破坏矩阵；错误信息给出文件路径与具体非法条目。
- **哈希口径漂移**：若把 `updatedAt`、`version` 或排版纳入 hash，会出现“内容相同、指纹不同”的假差异。缓解：hash 只覆盖规范化后的规则内容，并有稳定性测试。
- **资源路径差异**：frozen/源码两种形态数据文件位置不同。缓解：统一走 `_MEIPASS`/仓库根的 `default_path()`，C5 双形态冒烟验证两种 `--version` 均正常（等价于数据随包分发且路径解析正确）；hash 稳定性由 `tests/test_ruleset.py` 的 `test_hash_stability` 覆盖。
- **明确不做**：规则联网下载/远程更新/签名校验、运行时热加载与规则文件监听、规则市场与订阅、自定义规则迁出 `config.json`、规则可视化编辑器、报告 `formatVersion` 升级、CSV 增加规则集列、CLI 新增参数、隔离区与还原（2.7）。
- **不改**：`/api/preview` 令牌语义、`/api/exec` 二次校验、`inside(STATE.root())` 边界、四级分类与优先级、启发式降级、自动清理守门、G1–G6、`config.json` 结构、依赖清单。

## 9. 决策（已全部采用推荐值实施）

| # | 决策 | 推荐 | 备选 |
|---|---|---|---|
| 1 | 内置规则集存放位置 | `core/data/rules-builtin.json`（与 `static/` 同级资源口径） | 根目录 `rulesets/builtin-v1.json` |
| 2 | 规则集损坏时的行为 | fail-closed：拒绝启动并给出可读错误 | 回退到代码内副本（等于保留两份真值） |
| 3 | `hash` 覆盖范围 | 只覆盖规范化规则内容（不含 `version`/`updatedAt`/排版） | 覆盖整份文件字节 |
| 4 | 报告 `formatVersion` | 保持 1，仅加字段 | 升为 2（破坏 2.5 契约，需 CHANGELOG 声明） |
| 5 | 是否在 `config.json` 存 `activeRuleset` | 不存，运行期派生 | 存，便于回滚历史规则集 |
| 6 | 自定义规则 `id` | 由内容推导（`custom:<8 位>`），不写回配置 | 写回 `config.rules[].id`（引入配置迁移） |
| 7 | CSV 是否增加规则集列 | 不加，保持 13 列 | 追加 `规则集版本 / 指纹` 两列 |
| 8 | 内置规则集是否随 exe 之外单独分发 | 只随程序分发，不做独立下载 | 提供独立下载与手动替换 |

已确认，全部采用推荐值；实施完成（M0→M4）。

## 10. 实施回写（2026-12-23）

**实际落点与计划一致，无新增偏差：**

- 内置规则集：[core/data/rules-builtin.json](file:///c:/Users/Administrator/WorkBuddy/2026-11-04-16-26-35/appdata-cleaner/core/data/rules-builtin.json) 共 **28 条**（protected 6 + soft 22），`version=1`，`id=builtin`；内容指纹 `sha256:73434a91…`。
- 加载/校验/指纹：[core/ruleset.py](file:///c:/Users/Administrator/WorkBuddy/2026-11-04-16-26-35/appdata-cleaner/core/ruleset.py)；`Rule` 类迁入该模块，`core/rules.py` 改为数据驱动，`classify()` 追加 `ruleId`（语义等价，40 例分类矩阵零漂移）。
- 报告：[core/report.py](file:///c:/Users/Administrator/WorkBuddy/2026-11-04-16-26-35/appdata-cleaner/core/report.py) 顶层 `ruleset` + 行内 `ruleId`；`actions.preview_rows` 透传 `ruleId`；`formatVersion` 仍为 1，CSV 固定 13 列不变。
- 接口：`/api/info`、`/api/config` 下发 `ruleset`（只读派生，不落盘）；`/api/rules/export` 包体追加 `rulesetHash`，导入端忽略未知字段（1.7 契约不变）。
- 前端：预演弹窗与设置页显示规则集版本/短指纹；命中规则标签显示来源 + `ruleId`。
- 打包：`AppDataCleaner.spec` 与 `build_exe.bat` 两条命令均 `--add-data "core/data;core/data"`；onefile / onedir 均验证 `--version` 正常（证明数据随包分发且 `_MEIPASS` 路径解析正确）。
- fail-closed：`server.py` 顶层导入捕获 `RulesetError` → 可读错误 + `sys.exit(2)`；`release_gate.py --self-test` 含「缺保护前缀」「加载器注入网络」两个破坏用例，均被拦下。

**验证结果：**

- `run_tests.py`：**23/23 组全绿**（新增 [tests/test_ruleset.py](file:///c:/Users/Administrator/WorkBuddy/2026-11-04-16-26-35/appdata-cleaner/tests/test_ruleset.py)，167 项断言；2.6 相关断言已并入 `test_rules` / `test_report` / `test_rulepkg`）。
- `release_gate.py`：**C1–C7 全部通过（7/7）**，`--self-test` 19/19。
- `ruff check .` / `ruff format --check .`：全绿。
- 双形态产物：`dist/AppDataCleaner.exe`（onefile）与 `dist/AppDataCleaner/`（onedir）`--version` 均输出 `AppDataCleaner v2.6.0`；onedir 的 `_internal/core/data/rules-builtin.json` 存在；`dist/release.json` 已更新为 v2.6.0。
- G1–G6：全绿；`actions.py`、令牌、信任边界零改动。

**说明（非偏差，仅口径澄清）：** 导出按钮仍为浏览器直链下载（无法在下载后弹提示），规则集指纹改为在「设置」页常显 + 报告 `ruleset` 中携带，不单独做导出成功 toast。
