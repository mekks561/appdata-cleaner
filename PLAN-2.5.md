# PLAN-2.5 — 清理前预演 + 可解释报告

> 状态：**已实施并发布 v2.5.0**（M0–M4 完成；门禁 7/7、自检 17/17、回归 22/22）
> 承接：`PLAN-2.0.md` 收口后的「只读分析」口径、`PLAN-2.4.md` §7「不做项」、现有 `/api/preview` 确认流
> 版本规则：次版本依次递增、不跳号（`PLAN-1.5.md` §1）→ 本版 **2.5.0**

## 1. 背景：现在缺什么

仓库已经有两块相关能力，但都不是「可解释的清理前预演」：

| 现有能力 | 位置 | 已有 | 缺口 |
|---|---|---|---|
| 清理确认预览 | `/api/preview` → [actions.py](file:///c:/Users/Administrator/WorkBuddy/2026-11-04-16-26-35/appdata-cleaner/core/actions.py#L371-L419) | 逐项体积、四级分类、可删标记、阻断原因、一次性令牌 | **不显示命中规则**；与“执行授权”绑定（调用即签发令牌）；只能对选中项预览 |
| 扫描结果导出 | 前端 [app.js](file:///c:/Users/Administrator/WorkBuddy/2026-11-04-16-26-35/appdata-cleaner/static/app.js#L888-L917) | 当前可见行导出 CSV（路径/名称/体积/文件数/级别/说明/修改时间） | 无命中规则、无处理方式、无“是否走回收站”、无扫描上下文；只导出当前筛选表 |
| 一键清理预览 | `/api/oneclick/preview` → [server.py](file:///c:/Users/Administrator/WorkBuddy/2026-11-04-16-26-35/appdata-cleaner/server.py#L929-L960) | 列出 safe 级目录与合计 | 只有 safe 级、无规则与来源、不可导出、不是“整份预演” |

同时，判定单点 `rules.classify()` 已经返回 `level / deletable / vendor / note / rule / custom`，
数据是齐的，只是没有一条“只读、可重复、可导出”的展示链路把它们串起来。

## 2. 目标与范围

**目标**：在真正清理之前，给出一份**只读预演报告**：每个候选项带
**命中规则、风险等级、体积、计划处理方式（是否走回收站）**，并可把整份预演导出为 **CSV / JSON**。
报告可重复生成、不签发令牌、不删除任何文件、不新增信任边界。

| in scope | out of scope |
|---|---|
| 新增 `core/report.py`：报告组装与 CSV 序列化（纯展示逻辑） | 任何新的删除 / 移动 / 清空回收站能力 |
| 新增只读端点 `/api/rehearsal`（JSON / CSV 两种输出） | 规则包数据化、版本化、远程更新（→ 2.6） |
| 预演报告弹窗：汇总、明细表、导出 CSV/JSON | 隔离区索引、一键还原（→ 2.7） |
| 清理确认预览补充显示命中规则（仅加字段） | 报告历史持久化、定时导出、CLI 导出 |
| 新增 `tests/test_report.py`，扩展契约与回归 | 新配置字段、新依赖、新权限 |

**兼容性三条**

1. `/api/preview`、`/api/exec`、令牌与一次性确认语义**一字不改**；只在 `preview_rows` 返回值里追加字段。
2. 现有扫描结果、快照、导出 CSV、CLI 输出字段不变；报告是新增面，不替换任何旧面。
3. 不新增 `config.json` 字段；报告参数全部随请求传入，不落盘。

## 3. 安全论证：本版没有新删除面

### 3.1 边界对照

| | 2.4 及之前 | 2.5 |
|---|---|---|
| 可删除路径 | `inside(STATE.root(), path)` + `rules.is_protected` + 令牌 | **不变** |
| 报告能否触发删除 | — | **不能**：报告端点不调用 `actions.*`、不签发/消费令牌 |
| 信任边界 | 用户目录 ∪ 已登记固定磁盘根 | **不变**：报告只读当前扫描结果与当前根 |
| 新写盘 | — | **无**：报告不落盘；导出文件由用户在前端触发浏览器下载 |
| G1–G6 | 六条不变量 | **全部不变**（见 §3.3） |

### 3.2 只读约束的落地方式

1. **端点是纯读取**：`/api/rehearsal` 只读 `STATE.result()`、复用 `_tree_index()` 缓存、
   调用 `rules.classify()`（纯字符串匹配）；token 与 `STATE` 的写入口一概不碰。
2. **静态门禁**：`core/report.py` 源码不得出现
   `os.remove` / `os.unlink` / `shutil.rmtree` / `force_remove` / `permanent(` / `recycle(` /
   `exec_action(` / `TOKENS`；在 `tests/test_report.py` 做源码级断言，并同步纳入发版门禁 C3。
3. **路径边界**：选中态里任何不在 `STATE.root()` 内的路径都会写成 `blocked=true`，
   原因「路径不在扫描目录内」，不进入可清理合计 —— 与 `preview_rows` 同口径。
4. **不产生授权**：报告响应**不含 `token` 字段**；即使客户端拿着报告也不能执行。
   执行仍然只认 `/api/preview` 签发的一次性令牌。
5. **资源上限**：选中态最多 200 条路径；整份预演最多 500 行；缺失体积的补算总预算 1.5 s；
   超限一律显式披露（`truncated` / `sizeUnknownCount`），不静默截断。

### 3.3 G1–G6 影响矩阵

| 不变量 | 2.5 是否影响 | 说明 |
|---|---|---|
| G1 仅 safe | 否 | 报告可展示 suspect/data/protected，但只是展示；自动清理/一键清理仍只取 safe |
| G2 7 天新鲜度 | 否 | 调度守门不动；报告只把“扫描超过 7 天”写成 `stale=true` 与警告 |
| G3 默认关闭 | 否 | 配置默认值不动 |
| G4 全部可撤销 | 否 | 报告只标注处理方式；执行仍走既有回收站/移动撤销/永久删除确认 |
| G5 CLI 无删除路径 | 否 | 本版不给 CLI 增加任何参数或删除调用 |
| G6 显式确认 | 否 | 报告不提供确认词、不绕过令牌 |

## 4. 技术设计

### 4.1 `core/report.py`（新模块，纯展示）

- `FORMAT = "appdata-cleaner-rehearsal"`、`FORMAT_VERSION = 1`。
- `build_report(result, items, mode, root, app_version, generated_at=None)`：
  - `result`：`STATE.result()` 的扫描结果（只读）；
  - `items`：`[{path, size}]` 或扫描树节点，由调用方枚举（report 模块不自己扫盘）；
  - 对每个 item 调用 `rules.classify(path)` 得到**当前生效规则**下的
    `level / deletable / vendor / note / rule / custom`；
  - 生成行、汇总、扫描上下文、警告；不读写文件、不排序以外的副作用。
- `to_csv(report)`：按固定列序输出，返回带 UTF-8 BOM 的文本。
- CSV 注入防护：单元格以 `= + - @ \t \r` 开头时前置 `'`（路径以盘符开头不受影响，
  但文件名可能命中）；含逗号/引号/换行时按 RFC 4180 加引号转义。
- `ruleSource` 映射：`custom=true` → `custom`；`rule` 以 `heuristic:` 开头 → `heuristic`；
  `rule` 为空 → `none`；其余 → `builtin`。

### 4.2 候选枚举与体积口径

| 范围 | 触发 | 候选来源 | 体积 |
|---|---|---|---|
| `selection`（仅选中） | 请求带非空 `paths` | 去重后按原顺序，最多 200 条 | 先查 `_tree_index()`；未命中再 `tree_size` 补算，1.5 s 总预算 |
| `scan`（整份预演） | 省略 `paths` 或传 `null` | 当前扫描的 `hot` + `big` + `collect_safe_items()`，按路径去重，最多 500 行 | 全部取扫描快照体积，零额外 IO |
| 空选中 | `paths: []` | 空列表 | 返回 0 行 + 警告「未选择任何项目」 |

- 体积未知时 `size=null`、`sizeKnown=false`，不计入任何合计，只在 `sizeUnknownCount` 与警告里披露。
- 排序：按体积降序、同体积按路径升序；扫描范围截断时 `truncated.total` 给出总数。
- 扫描为增量结果时：`scan.incremental.used=true` → 报告警告「部分体积为快照近似值」。
- 扫描超过 7 天：`scan.stale=true` → 警告「建议重新扫描后再核对」；**不阻止生成报告**。

### 4.3 API：`POST /api/rehearsal`（只读）

请求体：

```json
{
  "paths": ["C:\\Users\\...\\Local\\Temp"],
  "mode": "recycle",
  "format": "json"
}
```

- `paths`：可选，`null`/缺省 = 整份扫描；必须是字符串数组，单条 ≤ 4096 字符，最多 200 条。
- `mode`：`recycle`（默认）| `move` | `permanent`，仅决定报告里“计划处理方式”的展示口径，
  **不改变执行端**；执行端仍以清理确认弹窗里的模式为准。
- `format`：`json`（默认）| `csv`；CSV 响应带 BOM 与
  `Content-Disposition: attachment; filename="appdata-rehearsal-<时间戳>.csv"`（ASCII 文件名）。
- 无扫描结果 → 404 `{"error":"还没有扫描结果"}`；类型/枚举非法 → 400，可读错误。
- 走既有 `_guard(need_origin=True)`，跨站请求仍被拒。

> 与 `/api/preview` 的分工：`/api/preview` 是**执行授权前**的确认单（绑定令牌）；
> `/api/rehearsal` 是**只读说明与导出**，可反复调用，二者共用 `rules.classify()` 与根边界。

### 4.4 JSON 字段契约（`formatVersion=1`）

```json
{
  "format": "appdata-cleaner-rehearsal",
  "formatVersion": 1,
  "appVersion": "2.5.0",
  "generatedAt": "2026-12-04 20:00:00",
  "mode": "recycle",
  "scope": "selection",
  "rules": {"customCount": 3},
  "scan": {
    "root": "C:\\Users\\<你>\\AppData",
    "scannedAt": "2026-12-04 19:30:00",
    "scannedAtEpoch": 1790000000,
    "ageSeconds": 1800,
    "stale": false,
    "incremental": {"used": false, "approx": false, "snapshotAt": ""},
    "truncated": {"hot": {"shown": 400, "total": 520, "truncated": true},
                  "big":  {"shown": 300, "total": 300, "truncated": false}}
  },
  "summary": {
    "count": 12,
    "totalBytes": 123456789,
    "sizeUnknownCount": 0,
    "deletableCount": 10,
    "deletableBytes": 120000000,
    "blockedCount": 2,
    "trashCount": 10,
    "trashBytes": 120000000,
    "byLevel": {
      "safe":      {"count": 6, "bytes": 90000000},
      "suspect":   {"count": 3, "bytes": 20000000},
      "data":      {"count": 1, "bytes": 10000000},
      "protected": {"count": 2, "bytes": 3456789}
    }
  },
  "rows": [
    {
      "path": "C:\\Users\\<你>\\AppData\\Local\\Temp",
      "name": "Temp",
      "size": 90000000,
      "sizeKnown": true,
      "level": "safe",
      "levelText": "安全缓存",
      "rule": "local/temp",
      "ruleSource": "builtin",
      "vendor": "Windows",
      "note": "Windows 临时目录……",
      "blocked": false,
      "reason": "",
      "action": "recycle",
      "actionText": "移入回收站",
      "trash": true
    }
  ],
  "truncated": {"shown": 12, "total": 12, "truncated": false},
  "warnings": []
}
```

处理方式映射：

| mode | 可清理行 | `trash` | `actionText` | 受保护/越界行 |
|---|---|---|---|---|
| `recycle`（默认） | 走回收站 | `true` | 移入回收站（可从回收站还原） | `action=skip`、`trash=false` |
| `move` | 移到目标文件夹 | `false` | 移动到目标文件夹（可撤销） | 同上 |
| `permanent` | 永久删除 | `false` | 永久删除（不可恢复，需确认词） | 同上 |

- `blocked=true` 的行：`action="skip"`、`trash=false`，`reason` 写明「系统/程序数据，禁止删除」
  或「路径不在扫描目录内」；`byLevel` 与合计照实计入，但从 `deletable*`/`trash*` 中排除。
- `levelText` 直接取 `rules.LEVEL_TEXT`（四级即界面的“风险等级”，本版**不新增**数值风险分）。
- `rule=""` 时 `ruleSource="none"`，前端显示「未命中规则（用户数据）」。

### 4.5 CSV 契约

固定 13 列，顺序不可变：

```
路径, 名称, 体积(字节), 体积(可读), 风险等级, 命中规则, 规则来源,
厂商, 是否可删, 处理方式, 是否走回收站, 说明, 阻断原因
```

- 编码 UTF-8 + BOM（Excel 双击不乱码），行分隔 `\r\n`。
- 只含表格行，不含元信息；扫描根、时间、汇总、警告在 JSON 与界面里给出（避免破坏脚本解析）。
- 导出文件名：`appdata-rehearsal-YYYYMMDD-HHmm.csv` / `.json`。

### 4.6 前端

- 列表工具栏新增「预演报告」按钮（扫描完成后可用）；有选中项时默认只预演选中，没有则整份扫描，
  弹窗内可切换「仅选中 / 整份扫描」并显示当前范围。
- 新弹窗 `maskRehearsal`：
  - 顶部汇总：候选数、合计体积、可清理体积、受保护数、按当前模式将走回收站的数量；
  - 范围与模式选择：`仅选中/整份扫描`、`回收站/移动/永久删除`（切换后重新请求，仅改变展示口径）；
  - 明细表列：路径、体积、风险等级、命中规则（自定义加标记）、处理方式、说明；
    `blocked` 行标红并在行尾显示阻断原因；
  - 按钮：`导出 CSV`、`导出 JSON`、`关闭`；显式提示「预演只读，不会删除任何文件；
    执行请使用『预览并清理』」；弹窗内**不提供执行按钮**。
- 导出实现：以同一份参数再次 `POST /api/rehearsal`（`format=csv|json`），
  前端用 `Blob` 下载；保证与界面展示同源同参数。
- 清理确认弹窗：每行说明下方追加「命中规则：`local/temp`（内置）」，数据来自
  `preview_rows` 追加字段；模式变化时的「是否走回收站」由前端按 `currentMode()` 标注。
- 无头 UI 核验：`node --check static/app.js` 通过，打开页面 0 控制台错误。

### 4.7 既有代码的最小改动

| 文件 | 改动 | 性质 |
|---|---|---|
| `core/report.py` | 新增 | 纯展示 |
| `server.py` | 新增 `_post_rehearsal` 路由；`get` 无新增 | 只读端点 |
| `core/actions.py` | `preview_rows` 每行追加 `rule / ruleSource / vendor` | 返回值加字段，判定与执行不变 |
| `static/app.js` / `index.html` / `style.css` | 新弹窗、导出、确认弹窗规则行 | 展示 |
| `tests/test_report.py` | 新增测试组 | 测试 |
| `tests/test_contract.py` | `/api/rehearsal` 纳入畸形输入矩阵 | 测试 |
| `run_tests.py` | 注册新测试组（21 → 22） | 测试 |
| `release_gate.py` | `PLAN_FILES` 加 `PLAN-2.5.md`；C3 增加 `core/report.py` 零删除面断言 | 门禁 |

## 5. 里程碑

| ID | 内容 | 出口门槛 | 状态 |
|---|---|---|---|
| M0 | 确认本计划、落盘并注册 `PLAN_FILES` | 范围与字段契约定稿 | 已完成 |
| M1 | `core/report.py` + 单元测试（打平、汇总、CSV、静态只读断言） | 单元矩阵全绿 | 已完成 |
| M2 | `/api/rehearsal` + 前端弹窗/导出 + 确认弹窗规则行 | 接口闭环；无头 UI 0 控制台错误 | 已完成 |
| M3 | 扩展契约测试、零删除/零令牌验证、注册测试组、全量回归 | 22/22 组、pytest、Ruff 全绿；G1–G6 全绿 | 已完成 |
| M4 | bump 2.5.0（6 处）、README/CHANGELOG/PLAN 回写、门禁 C1–C7、构建与发版 | 门禁全绿；产物与版本一致 | 已完成 |

## 6. 验收标准

1. 报告中每一行都带 `level/levelText`、`rule/ruleSource`、`size`、`action/actionText`、`trash`；
   `blocked` 行带可读 `reason`。
2. 汇总自洽：`count = rows.length`；`totalBytes` = 已知体积之和；
   `deletableBytes`/`trashBytes` 不含 `blocked` 与体积未知行；`byLevel` 四项齐全。
3. 同一请求重复调用结果稳定；报告响应无 `token`，调用前后既有令牌仍可正常执行；
   调用前后文件系统零变化。
4. CSV 与 JSON 行数/内容一致，CSV 带 BOM、13 列固定顺序、Excel 打开中文正常、
   以 `=` 开头的名称已被防注入处理。
5. 越界路径与 protected 项在报告中 `blocked=true` 且不计入可清理合计；
   删除端、分级、自动清理、CLI 行为零改动。
6. 增量/过期/截断/体积未知四种情况都有显式警告，不静默。
7. G1–G6 与既有回归全绿；pytest 覆盖率不低于门槛；Ruff check/format 干净。
8. 版本 2.5.0 贯通 6 处；README 功能编号连续、文件清单含 `core/report.py` 与 `PLAN-2.5.md`；
   门禁 C1–C7 通过，`--self-test` 通过，双形态 `--version` 一致。

## 7. 与 2.6 / 2.7 的边界

| 维度 | 2.5（本版） | 2.6（规则包数据化、可版本化更新） | 2.7（隔离区索引与一键还原） |
|---|---|---|---|
| 规则来源 | 代码内置规则 + `config.rules` 用户规则，运行时 `classify()` | 规则变为可版本化的数据包，支持导入/更新与版本标识 | 沿用 2.6 规则来源 |
| 报告字段 | `rule` + `ruleSource`；`rules.customCount` | 计划追加 `ruleset{id,version,hash,updatedAt}` 等**新增字段** | 计划追加 `quarantineId` 等实际结果关联 |
| 是否落盘 | 报告不落盘；导出由用户触发 | 规则包落盘、可更新 | 隔离区索引落盘 |
| 删除/还原能力 | **零新增**：只预估 `action/trash` | **零新增删除能力**，只换规则来源 | 新增**还原**能力（读取索引），不扩大删除面 |
| 与执行的关系 | 报告是执行前的只读说明，不能替代令牌 | 报告按当前规则版本解释命中原因 | 报告是执行前；还原针对执行后的索引记录 |

衔接约定：

1. 2.5 的 `formatVersion=1` 视为稳定契约，后续只做**加字段**；确需破坏性调整时 2.6 升 `formatVersion` 并在 CHANGELOG 说明。
2. 2.5 **不**预留空的规则包/隔离区字段，避免出现“看起来支持、实际为空”的误导；2.6/2.7 按需新增。
3. 2.6 改的是“规则从哪来、是哪个版本”，2.7 改的是“清理后去哪、怎么还原”；
   两者都不得放宽 2.5 已固定的“报告零删除、零令牌”边界。
4. 现有“移动撤销清单”（R9）保持原样；2.7 的隔离区索引是更完整的回收站/隔离区视图，不与 2.5 报告混用。

## 8. 风险与不做项

- **报告与执行的口径差**：报告基于扫描快照，执行前 `/api/preview` 仍会重新校验存在性与体积；
  报告明确标注 `scan.stale`、`incremental.approx`，不宣称实时精确。
- **导出含绝对路径**：属于用户主动导出到本机的文件，不上传、不联网；README 提示妥善保管。
- **CSV 注入**：按 §4.1 对 `= + - @` 开头单元格做前置单引号处理，并有测试覆盖。
- **大结果集**：整份预演最多 500 行、选中最多 200 条、补算 1.5 s 预算；超限披露而非静默。
- **明确不做**：报告持久化/历史、定时导出、CLI 导出参数、规则包数据化与版本更新（2.6）、
  隔离区索引与一键还原（2.7）、按类型一键删除、任何新的删除/提权/绕过令牌能力。
- **不改**：`/api/preview` 的令牌语义、`/api/exec` 的二次校验、`inside(STATE.root())` 边界、
  四级分类、自动清理守门、G1–G6、配置结构与依赖。

## 9. 待确认决策（默认按推荐项实施）

| # | 决策 | 推荐 | 备选 |
|---|---|---|---|
| 1 | 报告入口默认范围 | 有选中 → 仅选中；否则整份扫描 | 永远整份扫描 |
| 2 | CSV 是否带元信息 | 纯 13 列表格，元信息只放 JSON/界面 | 前置 `#` 注释行 |
| 3 | 确认弹窗是否同步显示命中规则 | 是（`preview_rows` 加字段，零行为变化） | 只在预演弹窗显示 |
| 4 | 整份预演行数上限 | 500 行并披露总数 | 1000 行 |
| 5 | 是否提供 CLI 导出 | 本版不做，保持 G5 与 CLI 契约不变 | 增加 `--dry-run --format` |

确认后从 M0 开始；未确认前不改任何代码。

## 10. 实施回写（M0–M4）

- **代码**：新增 `core/report.py`（报告组装 + CSV 序列化）、`server.py` 只读端点 `POST /api/rehearsal`、`core/actions.py` 预览行追加 `rule/ruleSource/vendor`、`core/rules.py` 的 `rule_source()` 单点；前端新增「预演报告」弹窗、CSV/JSON 导出与确认预览规则标签。
- **安全**：`release_gate.py` C3 增加 `core/report.py` 零删除面断言（删除 API / 令牌 / 写盘）；`tests/test_report.py` 另有源码级只读断言。报告不含 `token`，调用前后文件零变化。
- **测试**：新增 `tests/test_report.py`，测试组 21 → 22；`python run_tests.py` 22/22 通过；pytest 全绿，总覆盖率 77%（`core/report.py` 74%）。
- **验收**：`python release_gate.py` 7/7 通过；`--self-test` 17/17；源码与双形态 exe `--version` 均为 `AppDataCleaner v2.5.0`。无头浏览器核验：页面 0 控制台错误，预演弹窗表头包含命中规则/风险等级/回收站，导出 JSON 成功。
- **产物**：`dist/AppDataCleaner.exe`、`dist/AppDataCleaner-Setup-2.5.0.exe`，`dist/release.json` 版本与 SHA256 逐项一致。
- **偏差**：无功能性偏差；`/api/rehearsal` 采用“先校验参数、再读扫描结果”的顺序，保证无扫描时畸形输入仍稳定返回 400。

### 11. 发版载体（2026-12-04）

- tag `v2.5.0` → 提交 `a58a769`（main，2026-12-04）；CI `47285195858` **success**。
- Release `https://github.com/mekks561/appdata-cleaner/releases/tag/v2.5.0`（非 draft、非 prerelease）。
- Release 资产 **3 个**，上传回环校验通过（API digest、本地文件与 `release.json` 三方 SHA256 一致）：

| 资产 | 大小（字节） | SHA256 |
|---|---|---|
| `AppDataCleaner.exe` | 14,144,620 | `60718327915f7ba887ebcb4f36170a1859b155ff82f180079d892d00b972b516` |
| `AppDataCleaner-Setup-2.5.0.exe` | 13,449,702 | `1a4d0d06a17c00f2b7412ab6a63cea976f3dbf435e82f42f1d95f348dbd02cb9` |
| `release.json` | 422 | `c27453bac298cf374ffc68aa69f1b79fd4890ab07494b84659427cfd6fdb5129` |
