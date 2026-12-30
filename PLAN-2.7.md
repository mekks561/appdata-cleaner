# PLAN-2.7 — 隔离区索引与一键还原（把「删得回」补完整）

> 状态：**已实施（M0–M6 完成；10 条决策全部采用推荐值；门禁 7/7、自检 19/19、24 个测试组全绿）**
> 补充约束（用户确认）：**还原时目标位置已存在同名项一律视为冲突，拒绝该项并逐项报告，不覆盖、不静默跳过**（§4.4/§4.5 已按此口径）
> 承接：`PLAN-2.5.md` §7「2.7 追加 `quarantineId` 等执行结果关联」、`PLAN-2.6.md` §7「2.7 隔离区索引落盘、新增还原（读索引），不扩大删除面」、`PLAN-2.7-C-EVAL.md` §6/§16「先做两件不需要新语言的事」
> 版本规则：次版本依次递增、不跳号（`PLAN-1.5` §1）→ 本版 **2.7.0**

## 1. 背景：现在缺什么

2.5 只把「计划怎么处理」写进了预演报告（`action / actionText / trash` 全是**预估**），2.6 只换了规则来源。**执行之后**发生了什么，系统没有一条可回查、可执行的记录：

| 能力 | 位置 | 已有 | 缺口 |
|---|---|---|---|
| 回收站删除 | [actions.recycle](file:///c:/Users/Administrator/WorkBuddy/2026-11-04-16-26-35/appdata-cleaner/core/actions.py#L47-L69) | `SHFileOperationW` + `FOF_ALLOWUNDO`，非 0 码时以「路径是否真的消失」为准 | 只返回成功/失败，**没有句柄**：清完就不知道哪一批、哪一项进了回收站 |
| 执行结果 | [actions.exec_action](file:///c:/Users/Administrator/WorkBuddy/2026-11-04-16-26-35/appdata-cleaner/core/actions.py#L290-L368) | 逐项 `p / ok / size / level / msg / target` | 结果只在内存里返回一次；不落盘、无批次 ID、无「怎么还原」信息 |
| 移动撤销 | [actions.undo_move](file:///c:/Users/Administrator/WorkBuddy/2026-11-04-16-26-35/appdata-cleaner/core/actions.py#L176-L251) + [history.new_manifest](file:///c:/Users/Administrator/WorkBuddy/2026-11-04-16-26-35/appdata-cleaner/core/history.py#L149-L168) | **仅 move 模式**有 manifest 可整批撤销；保留 40 份轮转 | 回收站模式（默认模式、一键清理、自动清理、去重清理）**完全不可撤销** |
| 历史 | [history.append](file:///c:/Users/Administrator/WorkBuddy/2026-11-04-16-26-35/appdata-cleaner/core/history.py#L28-L43) | `mode / count / ok / fail / freed / items[{p,ok,msg}]` | 明细只留 80 条（`ITEM_KEEP`）；无批次关联、无还原状态、无规则集指纹 |
| 前端撤销 | [app.js](file:///c:/Users/Administrator/WorkBuddy/2026-11-04-16-26-35/appdata-cleaner/static/app.js#L799-L813) | 结果页「撤销本次移动」按钮（只对 move 出现） | 回收站清理后只能「打开回收站」手动逐项还原，或整站清空 |
| 预演报告 | [report.py](file:///c:/Users/Administrator/WorkBuddy/2026-11-04-16-26-35/appdata-cleaner/core/report.py#L145-L255) | `action/trash` 是**计划口径** | 执行结果与报告之间没有 ID 可对齐 |

一句话：**东西确实还在回收站里，但工具自己不知道「刚才删了什么、还能不能一键拿回来」。** 2.7 引入「隔离区索引」这一层：把每次执行的结果落成可回查的批次记录，并给默认的回收站删除补上**一键还原**（move 模式复用既有 manifest 撤销，permanent 只留审计、不给还原）。

## 2. 目标与范围

**目标**：每次执行清理（回收站 / 移动 / 永久删除）都在服务端单点写一条**隔离区记录**（批次 ID、时间、方式、根、规则集指纹、逐项路径/体积/级别/规则 id、成败）；界面新增「隔离区」页签，可按批次整批还原或逐项还原；还原全部走服务端重校验，**不使用、不签发、不修改任何一次性令牌**。

| in scope | out of scope |
|---|---|
| 新增 `core/quarantine.py`：索引读写（只追加事件）、$I/$R 解析、匹配、还原引擎 | 自建「隔离文件夹」替代回收站（等于改删除链路语义） |
| `server.py` 三个执行点后写索引（`/api/exec`、`run_oneclick`、`/api/dup/clean`） | 修改 `actions.py` 的任何删除/移动/撤销实现 |
| 新增只读/还原端点：列表、明细、还原；`/api/exec` 响应追加 `quarantineId` | 令牌语义、`/api/preview`、`/api/exec` 二次校验的任何改动 |
| 历史 JSONL 追加 `quarantineId`；趋势图把还原记为负贡献 | 报告 `formatVersion`/CSV 列数、rehearsal 报告 schema 改动 |
| 前端「隔离区」页签 + 历史页关联 + 还原状态披露 | CLI 新增还原命令或任何新参数（G5 不变） |
| 两项纯 Python 优化（分片本地聚合降锁、全深度体积索引）作为**独立里程碑评估并入** | 引入 C/C++ 引擎（结论见 `PLAN-2.7-C-EVAL.md`，本版不接线） |
| 新增 `tests/test_quarantine.py`（测试组 23 → 24），扩展 flow/parallel/ext/api/contract | 隔离区加密/签名、跨用户或跨机还原、定时/自动还原 |

**兼容性四条**

1. `/api/exec` 请求体、令牌签发与消费、`/api/preview` 返回值**一字不改**；`/api/exec` 响应只**追加** `quarantineId`（失败时为空串）。
2. 预演报告 `formatVersion` 仍为 1、CSV 仍 13 列；**rehearsal 报告不新增 `quarantineId`**（执行前本就没有记录，理由见 §7）。
3. `config.json` **不新增字段**：索引保留天数、单条明细上限等一律用模块常量，不进配置、不新增页面开关。
4. 既有「移动撤销清单（R9）」保持原样可读可撤销；2.7 只是把同一份 manifest 也纳入隔离区视图，不做格式迁移、不双写两份真值。

## 3. 安全论证：本版不扩大删除面，只新增「还原写面」

### 3.1 边界对照

| | 2.6 | 2.7 |
|---|---|---|
| 可删除路径 | `inside(STATE.root(), path)` + `rules.is_protected` + 令牌 | **不变**（`actions.py` 零改动） |
| 删除方式 | 回收站 / 移动 / 永久删除（需确认词） | **不变** |
| 还原目标 | 仅 move 模式的 manifest（`from/to`） | 回收站 + move 两种；目标**只来自服务端生成的隔离区索引**，不来自客户端、不来自 $I 里的字符串 |
| 新读面 | 无 | `$Recycle.Bin\<SID>\$I*`（仅本机回收站元数据，只读、有预算） |
| 新写面 | 无 | ①把 `$R*` 移回原路径（同一盘、rename）；②删除对应的 `$I*` 元数据；③`logs/quarantine-*.jsonl` 追加 |
| 信任边界 | 用户目录 ∪ 已登记固定磁盘根 | **语义不变**：还原目标必须同时满足「在记录 root 内」「root 仍在允许范围内」，越界一律拒绝 |
| G1–G6 | 六条不变量 | **全部不变**（见 §3.3） |

### 3.2 必须守住的五条

1. **目标真值只认索引，不认回收站**：`$I` 里的原路径**只用于匹配**，绝不作为还原目的地。目的地固定取索引记录里的 `p`（写入时已过 `inside(root)` + `is_protected` 校验），并再校验一次 `inside(record.root, p)` 与 `roots_mod.scan_allowed(record.root, …)`。这样即使有人伪造 `$I` 或改索引文件，也还原不到根目录之外。
2. **索引是不可信输入**：`id` 严格匹配 `^q-\d{8}-\d{6}-[0-9a-f]{6}$`；文件名只允许 `quarantine-YYYYMMDD.jsonl`（对齐 `history` 的 manifest 校验口径）；逐字段校验类型/长度（路径 ≤ 4096、单条 ≤ 2000 项、文件 ≤ 20 MB）；坏行**跳过并计数**，绝不让一条坏记录把整页打崩。
3. **删除调用白名单**：`core/quarantine.py` 里**唯一**允许的删除是「删掉本次成功还原所对应的 `$I` 元数据」，函数名固定为 `_unlink_recycle_meta(path)`，路径必须同时满足「在 `$Recycle.Bin` 下」「basename 形如 `$I…`」「与本次 `$R…` 同名」。除此之外不得出现 `recycle(` / `permanent(` / `exec_action(` / `shutil.rmtree` / 对用户路径的 `os.remove`。由 `release_gate.py` C3 与 `tests/test_quarantine.py` 双向断言。
4. **不产生授权、不消费令牌**：还原端点不读 `TOKENS`、不签发令牌、不校验令牌；`/api/exec` 仍是一次性令牌 + 清单一致性的唯一入口。还原的「显式确认」由前端二次确认弹窗承担（列出批次、项数、体积、目标路径），服务端只认批次 ID + 服务端重算的清单。
5. **还原是「搬回来」，不是「再删一次」**：`shutil.move($R, 原路径)`；目标已存在同名项时**一律视为冲突，拒绝该项并逐项报告**（不覆盖、不改名、不静默跳过）。回收站条目缺失/已被清空/手动还原过 → 明确状态 `missing/expired`，不给误导性按钮。

### 3.3 G1–G6 影响矩阵

| 不变量 | 2.7 是否影响 | 说明 |
|---|---|---|
| G1 仅 safe | 否 | 自动/一键清单仍是 `level == safe`；索引只是执行后的记录 |
| G2 7 天新鲜度 | 否 | 调度守门不动；自动清理产生的批次同样可还原，不改其触发条件 |
| G3 默认关闭 | 否 | `config.json` 与默认值不动 |
| G4 全部可撤销 | 否（**表述更完整**） | 回收站/移动两类由「可去回收站手动还原」升级为「一键还原」；永久删除仍是显式例外（G6 确认词），索引标 `recoverable=false`，不给还原入口 |
| G5 CLI 无删除路径 | 否 | CLI 不新增参数、不新增还原命令；CLI 触发的一键清理仍经 `run_oneclick`，因此同样写入索引 |
| G6 显式确认 | 否 | 还原不是删除动作；令牌、确认词、二次校验全不动 |

### 3.4 「必须动」的四处（理由 + 影响面 + 回退）

| 改动点 | 为什么必须动 | 影响面 | 回退 |
|---|---|---|---|
| `server.py`：三个执行点后调用 `quarantine.record()`；`write_log` 追加 `quarantineId`；新增 3 个端点 | 索引必须由服务端单点写，否则客户端可伪造「删了什么」 | 仅追加字段与新端点；`/api/exec` 校验顺序、令牌、错误码不变 | 删调用 + 端点即回到 2.6 行为，索引文件可留可删 |
| `core/history.py`：`trend()` 把新 `mode="quarantine-restore"` 计入负贡献 | 否则还原会让「累计释放」虚高（现有 `undo` 已是负数口径） | 只影响趋势统计展示，不涉及执行 | 单行分支，回退即忽略该 mode |
| `release_gate.py`：C3 增加隔离区模块白/黑名单；`PLAN_FILES` 加 `PLAN-2.7.md`、`PLAN-2.7-C-EVAL.md`；C4 文件清单加 `core/quarantine.py` | 还原必然要删 `$I`，必须把写面钉死在白名单，否则「零删除面」形同虚设 | 门禁更严（不放宽任何现有检查） | 删除新断言 |
| `core/scan.py` + `core/snapshot.py`（§4.7 两项优化） | 与删除/令牌/信任边界无关，但会改扫描内部并发与快照 | 输出等价性由 `test_parallel` 兜底；新增 sidecar 文件缺失即退回现状 | 每项独立提交，可单独 revert |

**明确不改**：`core/actions.py`（一行不改）、`core/store.py` 的 `TOKENS`、`core/fsutil.py` 的 `inside/key/tree_size`、`core/rules.py`、`core/ruleset.py`、`core/data/rules-builtin.json`、`core/report.py`、`config.json` 结构、`cli.py` 参数面、四级分类与优先级、依赖清单。

## 4. 技术设计

### 4.1 `core/quarantine.py`（新模块）

职责：**索引（写/读/裁剪）+ 回收站条目定位 + 还原编排**。不判定级别、不签发令牌、不调用任何删除/移动执行入口（move 模式只调用既有 `actions.undo_move`）。

| 对外函数 | 职责 |
|---|---|
| `new_id(now=None)` | 生成 `q-YYYYMMDD-HHMMSS-<6hex>`（`secrets.token_hex(3)`，与 manifest 同口径） |
| `record(mode, root, results, manifest_id="", ruleset_hash="", log_dir=…)` | 由执行结果组装并**追加**一条记录；任何异常吞掉并返回 `""`（与 `history.append` 一致，审计失败不阻塞清理） |
| `list_records(log_dir, limit=50)` | 读最近 N 条（跨天文件、倒序），坏行跳过；合并还原事件算出每批状态 |
| `detail(log_dir, qid)` | 单批明细 + 每项状态（见 §4.4 状态机） |
| `restore(log_dir, qid, items=None, root=…, roots=None, user_home=…)` | 还原（`items=None` = 整批）；逐项独立成败，返回 `results/totals` |
| `_parse_i_file(path)` / `scan_recycle_entries(drive, base=None)` | 解析 `$I`；`base` 参数专供测试注入假回收站 |
| `_unlink_recycle_meta(path)` | 唯一删除白名单（§3.2-3） |
| `prune(log_dir, keep_days=30, keep_records=2000)` | 启动时与每次写入后调用；同时清理过期事件 |

### 4.2 索引格式（只追加，事件式）

文件：`logs/quarantine-YYYYMMDD.jsonl`（与 `logs/clean-*.jsonl` 同目录、同编码、同样「坏行跳过」）。**不改写历史行**，还原用事件行表达，避免并发重写与半截文件。

生成记录（一行）：

```json
{
  "format": "appdata-cleaner-quarantine",
  "version": 1,
  "id": "q-20261227-213045-4f2a9c",
  "createdAt": "2026-12-27 21:30:45",
  "epoch": 1798000000,
  "appVersion": "2.7.0",
  "mode": "recycle",
  "root": "C:\\Users\\<你>\\AppData",
  "rulesetHash": "sha256:9f2c…",
  "manifestId": "",
  "recoverable": true,
  "itemsTruncated": false,
  "totals": {"count": 3, "bytes": 12345, "okCount": 3, "failCount": 0},
  "items": [
    {"p": "C:\\Users\\<你>\\AppData\\Local\\Temp", "size": 12345,
     "level": "safe", "ruleId": "windows-temp", "ok": true}
  ]
}
```

还原事件（一行）：

```json
{
  "format": "appdata-cleaner-quarantine-event",
  "version": 1,
  "id": "qr-20261227-214000-91be2d",
  "quarantineId": "q-20261227-213045-4f2a9c",
  "at": "2026-12-27 21:40:00",
  "epoch": 1798000800,
  "mode": "quarantine-restore",
  "results": [{"p": "…\\Local\\Temp", "ok": true, "size": 12345,
               "target": "…\\Local\\Temp", "msg": "已还原到原路径"}],
  "okCount": 1, "failCount": 0, "bytes": 12345
}
```

- `mode` 沿用既有四值 `recycle / move / permanent`，另加执行来源 `oneclick / auto-oneclick / cli-oneclick / dup`（放进 `source` 字段，**不新增 mode**，避免历史页文案枚举漂移）。
- `recoverable=false` 的三种情况：`mode=permanent`；`itemsTruncated=true`（超过 2000 项，明细不全，不给「整批还原」以免误以为全还原）；写入时 `okCount=0`。
- 上限：单条 ≤ 2000 项、单文件 ≤ 20 MB、总计 ≤ 2000 条 / 30 天；超限淘汰最旧批次与事件，界面显示「更早记录已清理」。
- 记录内含绝对路径（与历史、manifest 同级），**只在本地、不联网**，README 提示妥善保管。

### 4.3 回收站条目定位（`$I` / `$R`）

- 位置：`<盘符>:\$Recycle.Bin\<用户SID>\`（按记录 `root` 的盘符定位；跨盘根就按各自盘符读）。
- `$I` 二进制布局（Win10/11，version=2）：`uint64 version` + `uint64 原大小` + `uint64 删除时间(FILETIME)` + `uint32 路径长度` + `UTF-16LE 原路径`（目录再跟一段 `uint32 + UTF-16LE`）。
- 只读、有预算：单次最多解析 4000 个 `$I`、总预算 300 ms；超预算返回 `partial` 并只匹配已解析部分，**不静默**（界面标「未全部核对」）。
- 安全：文件名必须匹配 `^\$I[0-9A-Za-z]{1,16}$`；长度字段 > 4096 或解码失败 → 跳过；`$R` 由同名替换 `$I`→`$R` 得到，不做目录遍历拼接。
- 匹配：`fsutil.key($I原路径) == fsutil.key(记录 p)` 且 `|删除时间 − 记录 epoch| ≤ 300 s`；多条命中时优先「大小相符」，仍不唯一 → 状态 `ambiguous`（不给一键还原，只给「打开回收站」引导）。
- 已知降级：回收站被关闭（`FOF_ALLOWUNDO` 实际直删）、被清空、用户已手动还原 → `missing/expired`，文案直说「回收站里已找不到该项，无法还原」。

### 4.4 还原状态机（每项）

| 状态 | 判定顺序 | 界面 |
|---|---|---|
| `permanent` | 记录 mode = permanent | 灰字「永久删除，不可还原」 |
| `restored` | 已有成功还原事件 | 「已还原到 …」+ 时间 |
| `available` | `$R` 存在且匹配唯一 | 显示「还原」按钮 |
| `missing` | 匹配不到 `$R` | 「回收站条目不存在（可能已被清空/手动还原）」 |
| `expired` | `$R` 存在但原路径已被占用 | 「目标已存在同名项，还原会拒绝该项（不覆盖）」 |
| `ambiguous` | 多条 `$I` 命中 | 「存在多个同名回收站条目，请到回收站手动还原」 |
| `truncated` | `itemsTruncated=true` | 仅整批「打开回收站」引导，无逐项按钮 |

批次状态 = 全部 `restored` → 「已还原」；部分 → 「部分还原（剩 N 项）」；否则按 `recoverable` 显示「可还原 / 不可还原」。

### 4.5 还原执行（两种模式）

| 模式 | 实现 | 单项还原 | 整批还原 |
|---|---|---|---|
| `recycle`（默认、一键、自动、去重） | 定位 `$R` → `inside(record.root, p)` + `roots_mod.scan_allowed` 复核 → **目标已存在即判冲突并拒绝**（不覆盖、不改名）→ 父目录 `makedirs` → `shutil.move` → 验证存在 → 删 `$I` | 支持 | 支持 |
| `move` | 直接调既有 [undo_move](file:///c:/Users/Administrator/WorkBuddy/2026-11-04-16-26-35/appdata-cleaner/core/actions.py#L176-L251)（manifest 语义不变） | 不支持（manifest 是整批契约） | 支持 |
| `permanent` | 拒绝（400，可读原因） | — | — |

- 逐项独立成败、`time.sleep(0.03)` 节流（与既有撤销一致），返回 `restoredCount / failCount / restoredBytes / freeBefore / freeAfter / remaining`。
- 还原**不改扫描树**（扫描结果仍是旧快照），成功后提示「已还原，重新扫描可刷新体积」，不伪造体积。
- `history` 追加 `mode="quarantine-restore"`，`freedBySize = restoredBytes`，`trend()` 计为负贡献。

### 4.6 接口与前端

| 端点 | 方法 | 改动 | 性质 |
|---|---|---|---|
| `/api/quarantine` | GET | 摘要列表（`limit` 1–200，默认 50） | 只读 |
| `/api/quarantine/detail` | GET | `id` 必填、正则校验；返回明细与每项状态 | 只读 |
| `/api/quarantine/restore` | POST | `{id, items?}`；`items` 缺省=整批；≤ 200 项/次 | 新增写面（仅还原） |
| `/api/exec` | POST | 响应追加 `quarantineId` | 只加字段 |
| `/api/history` | GET | 每条追加 `quarantineId` | 只加字段 |

- 全部走既有 `_guard(need_origin=True)`；不改 `ALLOWED_HOSTS/ORIGINS`。
- 前端新增侧栏「隔离区」页签：批次表（时间 / 方式 / 项数 / 体积 / 规则集短指纹 / 状态 / 操作），明细弹窗逐项状态 + 「还原」+ 「整批还原」，失败项显示中文原因；空态文案「还没有清理记录」。历史页在 move 撤销之外，为回收站批次显示「到隔离区还原」跳转。
- 结果页在清理成功后追加「本次已写入隔离区：q-…（可一键还原）」；若 `quarantineId` 为空则明确提示「本次未写索引，请直接从回收站还原」。
- 无头核验：`node --check static/app.js` 通过、页面 0 控制台错误、还原按钮显隐与状态一致。

### 4.7 两项纯 Python 优化（独立里程碑，可单独回退）

#### A. 分片本地聚合，去掉「每目录抢一次全局锁」

现状：[ScanCtx](file:///c:/Users/Administrator/WorkBuddy/2026-11-04-16-26-35/appdata-cleaner/core/scan.py#L75-L169) 的 `add_ext / add_hot / add_big / note_error / note_reuse` 全部在同一把 `lock` 上；`8 workers` 因此比 `4 workers` 更慢（C-EVAL §3.5 实测 9.2s vs 8.2s）。

设计：

- 新增轻量 `ShardAgg`（纯本地字典/列表/集合）；`walk()` 增加 `agg` 参数，depth==1 提交的每个任务各自持有一个 `ShardAgg`，任务内**零加锁**。
- 子任务结束在 `one()` 里（主线程）一次性 `merge(agg)` 进 `ScanCtx`：`files/bytes` 累加、`errors` 合并并裁到 `ERROR_KEEP`、`hot/big` 合并后再按 `HOT_KEEP/BIG_KEEP` 裁剪、`ext` 按 ext/owner 累加、`reused_*` 合并。
- **保留** `add_progress` 的锁：它已按 8192 文件批量提交，成本极低，且是进度条的唯一活口（否则大分片期间进度会长时间不动）。
- 语义不变：hot/big 的阈值、`HOT_FLOOR/BIG_FLOOR`、`dominated` 去重、扩展名归属、`total_hot/total_big` 计数、截断口径一律不动。

出口门槛：

1. `tests/test_parallel.py` 的 1/4/8 worker 与串行**全等**（含 `tree/hot/big/truncated/errorCount/ext`），并新增「同配置重复两次结果一致」。
2. 冻结 exe、同一棵树、每档 3 次中位数：全量 4w **≤ 7.0 s**（基线 8.2 s）；**8w 不再慢于 4w**。
3. 测量口径按 `PLAN-2.7-C-EVAL.md` §2.2：必须用产品运行时或 python.org，**不得用 Store(MSIX) Python** 出结论。
4. 只有同时达标才考虑把 `DEFAULT_WORKERS` 从 4 调高（≥10% 且三次稳定）；否则**保持 4**，仅保留「锁不再随线程数恶化」的收益。

#### B. 全深度体积索引，消掉展开时的「—」

现状：`walk()` 递归时本来算过**每个目录**的体积，但只有深度 ≤ `max_depth` 的节点被保留；[index_tree](file:///c:/Users/Administrator/WorkBuddy/2026-11-04-16-26-35/appdata-cleaner/core/scan.py#L646-L662) 因此只覆盖浅层，[list_dir](file:///c:/Users/Administrator/WorkBuddy/2026-11-04-16-26-35/appdata-cleaner/core/scan.py#L665-L754) 对更深目录退回 `tree_size` 预算统计 → 超时即 `s=None`，前端显示 `—`（README「常见问题」已记为已知问题）。

设计：

- `ShardAgg` 增加 `sizes: {规范化路径: 字节}`，`walk()` 每个目录节点都记一条（含超出 `max_depth` 的部分），分片结束时合并进 `ScanCtx.sizes`。
- 落盘为**快照旁文件** `snapshot-<hash>.sizes.json`（紧凑 `[[相对路径, s], …]`、按 key 排序、原子 `os.replace`），与主快照同生命周期（`_prune/drop` 一并清理）；**主快照 `version` 不变**，旧快照照常可读。路径存**相对根**的形式：真机十余万个目录，逐条带绝对路径会多出 2.9 MB（11.7 MB vs 8.8 MB），直接把 10 MB 上限撑爆。
- 旁文件记录 `at`（批次时间）与主快照的 `scannedAt` 对齐；对不上即视为不可信，服务端回退旧口径（宁可退回「—」，也不给错数字）。
- 增量：`ctx.sizes` 与上次 sidecar 合并（`prev_sizes` 复制后覆盖本轮实扫项），被复用子树的深层体积直接沿用，不额外 IO。
- 服务端 `_tree_index()` 改为「全深度 sizes 优先，缺失回退 `index_tree`」，依旧按 `scannedAt` 缓存；sidecar 缺失/损坏/超 10 MB → 静默回退现状，并在 `/api/list` 的 `fromIndex` 上自然体现（不新增误导性字段）。
- 预算：约 76k 条、内存十几 MB（C-EVAL §3.6 已核算）；增量路径不增加磁盘遍历。

出口门槛：

1. 扫描后展开 `Local`、`Roaming` 的 3–4 层子目录：`fromIndex == returned`、`timedOut=false`、`costMs < 100`；对照 2.6 基线（`Local` 覆盖率 12%、`Roaming` 7%）。
2. `test_increment` 新增：旧格式快照（无 sidecar）→ 回退现状且不报错；新格式增量 → 深层体积沿用正确。
3. 快照 sidecar ≤ 10 MB、写入耗时 ≤ 300 ms（超限则不写 sidecar，保持现状）。
4. 首次升级后需一次全量重扫才能完全消除 `—`；增量沿用旧快照期间仍可能个别显示 `—`，README 如实写明。

## 5. 里程碑

| ID | 内容 | 出口门槛 | 状态 |
|---|---|---|---|
| M0 | 确认本计划、落盘 `PLAN-2.7.md`、`PLAN_FILES` 注册（含 `PLAN-2.7-C-EVAL.md`）、§9 决策定稿 | 索引 schema、$I 匹配口径、还原目标校验、状态机、两项优化的评估门槛定稿 | **完成** |
| M1 | 可行性探针 + `core/quarantine.py`（索引/事件/裁剪/$I 解析/匹配）+ 单元测试 | 合成 `$I/$R` 夹具矩阵（文件/目录/v1/v2/Unicode/截断/超长/坏名）全绿；索引坏行跳过、ID/字段校验、白名单唯一删除点均有断言 | **完成**（单元 65 项） |
| M2 | 三个执行点接入 + 还原引擎（recycle 单项/整批、move 整批、permanent 拒绝）+ 3 个端点 + 历史/趋势口径 | 端到端：清理→索引→一键还原→文件回位→再还原幂等；伪造索引/越界/保护路径全部拒绝；令牌未使用、未签发（断言 `TOKENS` 不变） | **完成**（接口闭环 81 项，含真实回收站还原） |
| M3 | 前端「隔离区」页签 + 历史关联 + 结果页提示 | 还原按钮显隐与状态一致；0 控制台错误；空态/失败态文案可读；`node --check` 通过 | **完成**（`node --check` 通过；浏览器核验：页签选中、表格渲染 57 个批次、控制台 0 条 error） |
| M4 | 优化 A（分片本地聚合降锁）+ 实测 | §4.7-A 四条门槛；不达标则只合并不改默认 worker，或整项回退 | **已实施，门槛部分达成**（见 §5.1：等价性通过；4w 改善 4.4%；8w 仍慢于 4w，按门槛保留默认 4） |
| M5 | 优化 B（全深度体积索引 + 快照 sidecar） | §4.7-B 四条门槛；旧快照兼容与回退路径有测试 | **完成**（见 §5.2：深层展开 270/270 命中、0 超时、≤2 ms；旁文件 8.81 MB / 9 ms；回退路径有测试） |
| M6 | 回归、门禁、版本 2.7.0（6 处）、README/CHANGELOG/PLAN 回写、双形态构建与发版 | 测试组 24/24、pytest/Ruff 全绿；门禁 C1–C7、`--self-test` 通过；双形态 `--version` 一致 | **完成**（见 §5.3：24/24、Ruff 干净、门禁 7/7、自检 19/19、双形态 v2.7.0、安装包 13.49 MB；未打 tag / 未发 Release） |

> 排期原则：M1–M3 是主题，先做；M4/M5 不阻塞主题，可独立回退或推后到 2.8（见 §9-决策 9）。

### 5.1 M4 实测记录（优化 A：分片本地聚合降锁）

**环境**：冻结 onefile exe（PyInstaller 6.22.3 + CPython 3.13.14，非 Store 运行时），真实扫描根 `%USERPROFILE%\AppData`，`max-depth=4`、`--fresh`；共约 **72.6 万文件 / 84.1 GB**。每个 worker 档连跑 3 次取中位数（同一会话内先测改造前、再测改造后，协议一致）。

| worker | 改造前（中位数） | 改造后（中位数） | 变化 |
|---|---|---|---|
| 1w | 13.45 s | 13.56 s | +0.8%（持平） |
| 4w | 8.64 s | **8.26 s** | **−4.4%** |
| 8w | 9.53 s | 9.51 s | −0.2% |

**结论与门槛判定**

1. **等价性（通过）**：全量回归 24/24；`test_parallel` 34 项覆盖 1/4/8/16 worker 与串行的 `tree/hot/big/errors/ext` 全等，且重复运行结果一致。
2. **4w 绝对门槛 ≤7.0 s（不可直接比）**：C-EVAL 基线树是 70.1 GB / 55.9 万文件，本次树 84.1 GB / 72.6 万文件（多 30%）。按每文件耗时折算约从 14.7 µs 降到 11.4 µs；绝对秒数不可与旧树直接比。
3. **8w 不慢于 4w（未达成）**：改造后 8w 仍比 4w 慢约 15%。锁已从「每目录一次」降到「每分片一次」、进度也改为分片攒批，剩余差距来自磁盘/杀软争用与 GIL，不是本版这把锁。按 §4.7-A 门槛**保留默认 `DEFAULT_WORKERS=4`**，不调参、不宣称 8w 收益。
4. **决策**：改动保留（结构更直接、4w 有 4.4% 收益、锁不再随线程数放大）；若要真正吃满 8 线程，需要 I/O 队列或异步方案，属 2.8 议题，本版不做。

### 5.2 M5 实测记录（优化 B：全深度体积索引 + 快照旁文件）

**环境**：源码运行（CPython 3.13.14，`python server.py`，`APP_SCAN_WORKERS` 默认 4），真实扫描根 `%USERPROFILE%\AppData`，`maxDepth=4`、强制全量；本轮树 **72.7 万文件 / 79.6 GB**（与 §5.1 的 84.1 GB 不同轮，不做绝对秒数对比）。

| 指标 | 实测 | 门槛 |
|---|---|---|
| 旁文件条目数 | 81,094 个目录 | — |
| 旁文件体积 | **8.81 MB**（相对路径；绝对路径为 11.67 MB，会超限） | ≤10 MB |
| 旁文件写入耗时 | **9 ms**（另一次 14 ms） | ≤300 ms |
| 深度 4 目录展开（子目录在深度 5） | 10 个样本 / **270 个目录子项，`fromIndex` 命中 270（100%）**、`timedOut=0`、最大 `costMs=2` | `fromIndex==returned`、未超时、<100 ms |
| 同批样本按 2.6 口径（`index_tree`，只看扫描树深度 ≤4） | 命中 **0（0%）** | 对照基线 |

**结论与门槛判定**

1. **深层展开（通过）**：`Local` 5 个、`Roaming` 2 个样本共 270 个目录子项全部命中索引，无一项超时，单次展开最慢 2 ms；同批子项在 2.6 的扫描树索引里命中率为 0，`—` 的根因（只索引到 `max_depth`）已消除。
2. **快照体积与耗时（通过）**：8.81 MB / 9 ms，均在门槛内。**关键修正**：初版存绝对路径，真机 11.67 MB 直接超 10 MB 上限 → 改为相对根存储（根自身记空串），体积降到 8.81 MB 才落地；此偏差已回写 §4.7-B。
3. **旧快照兼容与回退（通过，有测试）**：主快照 `version` 仍为 1；无旁文件、坏旁文件、`at` 批次不符、超 10 MB 四种情况都返回空索引，`/api/list` 退回「扫描树索引 + 现场预算统计」，页面不报错。测试见 `tests/test_increment.py` 的 12 项断言（含 `_prune` 不留孤立旁文件、`drop` 一并清理）。
4. **升级后的第一轮**：旧快照没有旁文件时，被复用子树的深层目录仍可能显示 `—`，一次全量重扫后彻底消失（README 已如实写明）。

### 5.3 M6 回归与产物记录

**验证**

| 项 | 结果 |
|---|---|
| `python run_tests.py` | **24/24 组全绿**（新增 `test_quarantine` 81 项、`test_increment` 42 项含 12 项 M5 断言） |
| `python release_gate.py` | **C1–C7 7/7 通过**（C6 内部再跑一遍全量回归同为 24/24） |
| `python release_gate.py --self-test` | **19/19 通过**（新增「隔离区模块注入删除 API」破坏用例） |
| `python -m ruff check .` / `format --check .` | 通过 / 54 个文件已格式化 |
| `node --check static/app.js` | 通过 |
| 双形态 `--version` | 源码、onefile、onedir 均为 `AppDataCleaner v2.7.0` |
| 冻结 exe 冒烟 | `/api/info`=2.7.0、`/api/quarantine`=200、testdata 扫描后旁文件落盘、深层展开 `fromIndex=returned=1`、`timedOut=false`、`costMs=0` |

**产物**（`dist/`，`dist/release.json` 已按 SHA256 逐项记录）

| 产物 | 大小 | SHA256 |
|---|---|---|
| `AppDataCleaner.exe`（onefile 便携） | 14,183,969 B | `9a0052322038b6c9…1061c6` |
| `AppDataCleaner-Setup-2.7.0.exe`（Inno Setup，安装 onedir） | 13,490,695 B | `e84b176bdb1e3cce…f959d9` |
| `AppDataCleaner/`（onedir 安装载荷） | 195 个文件 / 27,226,363 B | 随安装包分发 |

**未做（按用户要求）**：不打 git tag、不建 GitHub Release；`AppDataCleaner-Setup-2.6.0.exe` 在 2.6 那轮同样未单独构建（沿用 2.5.0 安装包基线），本轮已补齐 2.7.0 安装包。



## 6. 验收标准

1. 每次执行清理（回收站/移动/永久删除，含一键、自动、CLI、去重）都产生一条隔离区记录，含批次 ID、时间、方式、来源、根、`rulesetHash`、逐项路径/体积/级别/规则 id/成败；`quarantineId` 出现在 `/api/exec` 响应与历史记录中。
2. 回收站批次可整批或逐项还原；还原后文件回到原路径、体积一致、回收站里对应条目消失；重复点击幂等（第二次返回「已还原」而不是报错）。
3. 移动批次可整批还原，行为与 2.6 的「撤销本次移动」逐项结果一致；永久删除批次**没有**还原入口，索引仅作审计。
4. **冲突即拒绝**：还原时目标位置已存在同名项（文件或目录），该项返回失败原因「目标已存在同名项，已拒绝（未覆盖）」，其余项照常还原；全过程不覆盖、不改名、不静默跳过，且结果逐项可读。
5. 还原目标只来自索引：把索引行改成 `C:\Windows\System32`、`..\..\`、其他用户目录，全部被拒绝并给出可读原因；越界/保护/根未登记三类都有用例。
6. 还原**不消费、不签发令牌**：还原前后 `/api/preview` 签发的令牌仍可正常执行一次；`/api/exec` 的令牌校验与清单一致性逻辑零改动。
7. 索引健壮性：坏行、截断行、超大文件、非法 ID、超 2000 项、跨天文件混合，都不影响列表与还原可用性；保留 30 天/2000 条，淘汰可披露。
8. 趋势图把还原计入负贡献，历史页能看到 `quarantine-restore`，累计释放量不虚高。
9. 报告契约不变：`formatVersion=1`、CSV 13 列、rehearsal 无 `quarantineId`；`/api/preview` 返回值不新增字段。
10. 优化 A 达标（或已回退）：1/4/8 worker 与串行全等；全量 4w ≤ 7.0 s 且 8w 不慢于 4w（冻结 exe、同机 3 次中位数）。
11. 优化 B 达标（或已回退）：深层展开 0 次 `tree_size` 超时、`fromIndex == returned`；旧快照回退可用；sidecar 有体积/耗时上限。
12. G1–G6 全绿；`actions.py`、`store.py`、`fsutil.inside/key`、`rules*`、`report.py` 零改动（`git diff --stat` 可核）。
13. 版本 2.7.0 贯通 6 处；README 功能编号连续、文件清单含 `core/quarantine.py` 与 `PLAN-2.7.md`；门禁 C1–C7 与 `--self-test` 通过。

## 7. 与 2.5 / 2.6 的边界

| 维度 | 2.5 | 2.6 | 2.7（本版） |
|---|---|---|---|
| 报告 | `rule / ruleSource / rules.customCount` | 追加 `ruleset`、行内 `ruleId` | **不改**（执行前没有隔离区记录） |
| 执行结果关联 | 无 | 无 | `/api/exec` 与历史追加 `quarantineId` |
| 落盘 | 不落盘 | 规则集随包只读 | 隔离区索引落盘（`logs/quarantine-*.jsonl`） |
| 删除能力 | 零新增 | 零新增（`actions.py` 不动） | 零新增（`actions.py` 仍不动） |
| 还原能力 | 仅 move（R9 manifest） | 同 2.5 | 回收站 + move 均可一键还原；不扩大删除面 |
| 规则依据 | 无版本 | `ruleset.hash` | 索引记录携带同一 `ruleset.hash`（落实 2.6 §7 衔接约定 2） |

衔接约定：

1. `quarantineId` 只加在执行结果与历史，**不进** rehearsal 报告：报告是「执行前的只读预演」，把执行后才产生的 ID 塞进去会制造空值歧义（`null` 到底是没执行还是索引失败）。2.6 §7 写的是「追加 `quarantineId` 等执行结果关联」，本计划把它落到执行侧，口径更准，且不破坏 2.5 的 `formatVersion=1`。
2. 2.6 的 `ruleset.hash` 原样复用，不新造第二套指纹；规则集升级后旧批次仍保留当时的指纹，便于回溯「按哪版规则删的」。
3. 2.5 的「报告零删除、零令牌」继续有效；2.7 的还原端点也不签发令牌，避免出现第二个授权面。

## 8. 风险与不做项

- **`$I` 格式漂移（最高）**：微软未承诺该二进制布局。缓解：M1 先做探针 + 合成夹具；解析失败一律降级为「打开回收站手动还原」，并在界面明说原因；不因为拿不到条目就阻断清理或伪造成功。
- **压缩/加密/云盘占位目录**：还原后可能触发同步或占位符重建。缓解：只把 `$R` 搬回，不做任何内容处理；失败逐项报告。
- **索引被篡改**：索引是本地可写文件。缓解：目标只取索引且二次校验 `inside` + 根白名单；`$I` 只用于匹配；坏行跳过；不执行索引里的任何命令/路径拼接。
- **删 `$I` 引入写面**：这是本版唯一新增删除调用。缓解：白名单函数 + 路径三重校验 + 门禁与测试双断言；失败只影响「回收站里留个空壳」，不影响还原成功。
- **优化 A 的并发等价性**：分片本地聚合最容易改出「hot/big 少几条、ext 少一截」。缓解：`test_parallel` 全等 + 重复运行一致 + 只合并「锁」不改阈值/去重/归属；不达标整项回退。
- **优化 B 的内存与快照膨胀**：约 76k 条索引。缓解：sidecar 独立文件、10 MB / 300 ms 上限、超限不写并回退现状；主快照格式不变，避免连累增量复用。
- **两件事挤一版**：主题（隔离区）+ 扫描内部改造。缓解：M4/M5 排在 M3 之后、互不共享文件（除 `server.py` 的 `_tree_index`）、各自可 revert；任一不达标不阻塞 2.7 发版。
- **明确不做**：C/C++ 引擎（见 §10）、自建隔离文件夹替代回收站、修改删除链路、CLI 还原命令与新参数、隔离区加密/签名/云同步、跨用户或跨机还原、定时/自动还原、报告 `formatVersion` 升级与 CSV 加列、`config.json` 新字段、新依赖。
- **不改**：`actions.py`、`store.py`、`fsutil.inside/key/tree_size`、`rules/ruleset`、`report.py`、四级分类与优先级、令牌与二次校验、自动清理守门、G1–G6、`config.json` 结构。

## 9. 待确认决策（默认按推荐项实施）

| # | 决策 | 推荐 | 备选 |
|---|---|---|---|
| 1 | 隔离区载体 | 沿用系统回收站/移动目标做实际存储，2.7 只加「索引 + 还原」 | 自建 `AppDataCleaner\quarantine\` 目录（等于改删除链路语义） |
| 2 | 回收站还原实现 | 直接解析 `$I/$R`（纯 Python、可测），失败降级为「打开回收站」 | Shell COM `InvokeVerb("还原")`（ctypes/IDispatch 复杂、难测） |
| 3 | 还原是否用令牌 | 不用、不签发；服务端重校验 + 前端二次确认 | 复用一次性令牌（会把授权面从删除扩散到还原） |
| 4 | 整批还原是否需要确认词 | 不需要确认词，仅二次确认弹窗列出批次与路径 | 需要输入「还原」（多一步，违背「一键」） |
| 5 | move 模式是否支持单项还原 | 不支持（manifest 是整批契约），整批还原 | 支持单项（需拆分 manifest，新增写盘与失败语义） |
| 6 | 索引存储形态 | 只追加 JSONL + 还原事件行（不原地改写） | 单 JSON 覆盖写（并发与半截文件风险） |
| 7 | 索引保留 | 30 天 / 2000 条 / 单文件 20 MB，超限淘汰并披露 | 永久保留（无界增长） |
| 8 | 索引写入失败时 | 不影响清理结果，返回空 `quarantineId` 并明确提示从回收站还原 | 清理整体失败（把审计当成执行前提） |
| 9 | 两项扫描优化是否进 2.7 | 进，但排在主题之后、以实测为门，可单独回退；不达标推 2.8 | 只评估不实施（计划里给结论与门槛） |
| 10 | 是否把 `PLAN-2.7-C-EVAL.md` 纳入 `PLAN_FILES` | 纳入（落实其 §14-决策 7，纯文档，不影响运行时） | 暂不纳入 |
| 11（补充约束） | 还原目标已存在同名项 | **判冲突、拒绝该项、逐项报告**；不覆盖、不改名、不静默跳过 | 自动改名 `.restored`（旧 R9 口径） |

## 10. 与 C 语言的关系（不引入）

按 `PLAN-2.7-C-EVAL.md` 的结论：本版**不接任何 C/C++ 引擎**，不做 PoC 编译，也不新增工具链与 CI 编译步骤。只采纳其 §16 的建议 —— 先把「全深度体积索引」（§4.7-B）与「分片本地聚合降锁」（§4.7-A）这两件纯 Python 的事做掉，用实测数据决定 2.8 是否还值得谈 C。判定/规则/删除/授权全部继续留在 Python，`core/ruleset.py` 与 `core/actions.py` 不在本版动任何一行。

## 11. 发版载体（2026-12-30）

- tag `v2.7.0` → 提交 `fe553b5`（main，2026-12-30）；CI `52688599071` **success**。
- Release `https://github.com/mekks561/appdata-cleaner/releases/tag/v2.7.0`（非 draft、非 prerelease）。
- Release 资产 **3 个**，上传回环校验通过（API digest、本地文件与 `release.json` 三方 SHA256 一致）：

| 资产 | 大小（字节） | SHA256 |
|---|---|---|
| `AppDataCleaner.exe` | 14,183,969 | `9a0052322038b6c9afb53d0e258d4332ba964f1489398a098296584b831061c6` |
| `AppDataCleaner-Setup-2.7.0.exe` | 13,490,695 | `e84b176bdb1e3cce6891a3e4aed0bedd01475636b75de9c8a66781b16ff959d9` |
| `release.json` | 422 | `d630bd7db858a1ab8145ae18722fddb499626180fb8311381ea938066d9c9edf` |

**发布过程中修掉的两个存量缺陷**（都属「发给用户的代码没变、工程链路坏了」，产物无需重建）：

1. **CI 覆盖率跌破门槛**：`qa/test_groups.py` 只注册了 22 个组，`test_report` 与 `test_quarantine` 漏注册 → CI 实际没跑这两组，总覆盖率 70% < `fail-under=75`。修复见 `e7e0d04`（补齐两组并按 `run_tests.py` 顺序排列，同时给 `test_group_order_matches_run_tests` 加**反向校验**，之后覆盖率 79%、quarantine 77%、report 96%）。该漏注册在 2.6.0 就已存在（其 CI 也是红的）。
2. **CI 构建漏打包 `core/data`**：2.6 把内置规则剥离成数据文件后，`gate.yml` 的 PyInstaller 步骤没同步 `--add-data "core/data;core/data"`，CI 产出的冻结 exe 启动即 `RulesetError` 退出 2，C5「双形态 `--version`」必然失败。修复见 `fe553b5`（与 `build_exe.bat` 对齐）。

因此 tag 在 release 创建后随这两笔修复**前移**（`e8ff6ac` → `fe553b5`，发布数分钟内、零下载）：运行时代码在两个提交间**完全一致**（只动 `qa/test_groups.py` 与 `.github/workflows/gate.yml`），本地构建的三个资产仍是同一份运行时代码的产物，SHA256 不变。本节回写只改文档，随后的文档提交不改变任何行为。

