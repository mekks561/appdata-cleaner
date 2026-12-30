# PLAN-2.8 · UI 皮肤 / 主题方案（已实施）

> 目标：把 `static/style.css` 里散落的颜色、圆角、间距抽成语义化 CSS 变量，内置 4 套主题（跟随系统 / 浅色 / 深色 / 高对比），运行时零刷新切换，选择落到 `config.json`。
> 硬前提：离线本地运行 · 零运行时依赖 · 单文件/onedir 分发 · 主题必须随包分发，不从 CDN 拉样式。
> 状态：**已按推荐值实施，随 2.8.0 交付**（未打 tag、未发 Release）

---

## 0. 实施记录（2.8.0）

| 项 | 落地结果 |
|---|---|
| token 化 | `static/style.css` 17,445 → 27,939 字节；`:root` 外 67 处硬编码色值全部归位到语义 token；圆角 8 种 → 4 档（`--r-xs/sm/md/lg/pill`）；补齐此前被引用 4 次却未定义的 `--line` |
| 主题 | 四套：`auto`（`@media (prefers-color-scheme: dark)`，首帧即正确）/ `light`（锁定 `color-scheme`）/ `dark` / `hc`（纯黑白、2px 边框、关模糊、标签双通道） |
| 配置 | `config.json` 顶层 `"theme"`；`core/config.py` 增 `THEMES` 白名单 + `_validate_theme`，非法值**警告 + 回退 auto**（不阻断保存）；`/api/info` 下发 |
| 前端 | 设置页「外观」四张 `.radio` 卡片（点选即生效）+ 顶栏独立 `◐` 按钮（循环切换并落盘）；快捷切换回传**整份配置**，避免 `/api/config` 整份覆盖语义清空其它字段 |
| 图表 | `renderChart()` 去掉颜色表，改 `.fill.safe/suspect/data/protected`；趋势 SVG 的 fill/stroke 改 `.trend-*` 类；跳转高亮改 `tr.row-flash` |
| CSP | `server.py::_send` 统一加 `default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'` |
| 门禁 | 新增 **C8 静态资源零外链**（外部 URL / `@import` / `@font-face` / 非 `data:` 的 `url()` + 四套主题块 + `config.THEMES` 收敛），自检新增破坏⑥c（引外链）、⑥d（缺主题块）；`PLAN_FILES` 收录 `PLAN-2.8.md` |
| 测试 | `test_config.py` 增主题校验/兼容/回读用例（79/79）；`test_warn.py` 增 `/api/info` 与 `/api/config` 的 theme 一致性（51/51） |
| 验证 | 全量回归 24/24 组通过；门禁 C1–C8 全绿（8/8）；门禁自检 22/22；onefile + onedir 双形态 `--version` 均为 `AppDataCleaner v2.8.0`，包内 `_internal/static/style.css` 含 hc 主题块；浏览器实测「深色 / 高对比」切换生效；`dist\AppDataCleaner-Setup-2.8.0.exe` 已用本机 Inno Setup 6.7.3（用户级安装于 `%LOCALAPPDATA%\Programs\Inno Setup 6`）打出，并完成静默安装 / 卸载路径验证 |

**与方案的偏差**：① `--r-*` 归并让极少数圆角有 1–2px 变化（如 14→pill、9/10→8），方案 §13 已允许，且浅色下无结构性差异；② 新增了一个只含 `color-scheme` 的 `:root[data-theme="light"]` 块——显式选浅色时必须能压过系统的深色媒体查询，同时让 C8 能核对四套主题块齐全。

---

## 1. 结论速览

| 决策点 | 建议 | 一句话理由 |
|---|---|---|
| 是否引入 UI 框架 | **不引入**；只借开源**色板数据**（Catppuccin / Radix / Nord 之类，MIT） | 现有手写样式已 216 条规则、自成体系，框架要么覆写裸标签要么要求换类名，兼容成本远大于省下的工作 |
| token 载体 | **仍用 `static/style.css` 单文件**，不新建 `theme.css` | `server.py` 静态路由是 3 条硬白名单，新增文件要同步改路由/**打包清单/双形态验证**；本地 `Cache-Control: no-store`，拆文件零收益 |
| 内置主题 | `auto`（默认，跟随系统）+ `light` + `dark` + `hc`（高对比） | `light` 必须与现网 1:1 等价，作为「升级零视觉回归」的基线；`hc` 是低视力 / 投影 / 远程桌面的刚需 |
| 切换入口 | 主入口＝设置页「外观」小节；副入口＝顶栏**新增**独立图标按钮 | 顶栏现有 `.ver` 按钮被 `release_gate` C1 正则 `>v([\d.]+)</button>` 锁定，不能往里塞图标/文案（详见 §6.4） |
| 配置落点 | `config.json` 顶层 `"theme": "auto"` | 与 `warnGB` 同级，走现成的 `validate → save(.bak) → 内存热更`链路 |
| 离线 / 零网络 / CSP | 主题**不改变**任何零网络断言；顺带提议新增一条静态资源零外链门禁 + 一个 CSP 响应头 | 现在根本没有 CSP，而 `index.html` 只有一个外链 `<script src="app.js">`、无内联脚本/内联事件，`script-src 'self'` 今天就能上线 |
| 版号 | **2.8.0**（单开次版本） | 改动面横跨静态资源、配置 schema、门禁回归、6 处版本源，是一次完整发版；跟车反而要跑两遍门禁 |

---

## 2. 现状体检（实测数字，非估算）

| 指标 | 实测值 | 含义 |
|---|---|---|
| `static/style.css` | 17,445 字节 / 281 行 / 216 条规则块 | 单表，无构建步骤，直接可编辑 |
| 已有变量 | `:root` 里 16 个（`--bg --card --border --text --muted --accent --accent-soft --danger/-soft --warn/-soft --ok/-soft --sys/-soft --purple`） | 变量化已经开了一半，缺的是**覆盖度** |
| `var(--x)` 使用 | 129 处 | 现有变量名已被大量引用，**不要重命名**，只新增 |
| `:root` 外硬编码十六进制色 | **67 处 / 32 个不同色值** | 深色主题必须逐个归位，这是本方案的主要工作量 |
| `background:#fff` | 6 处（`.ver` `.btn` `.field input` `.filterbar .q` `.chip` `.modal`） | 深色下最刺眼的白块 |
| `rgba()` | 3 处（`.actionbar` 底、`.mask` 遮罩、`.modal` 阴影） | 需要单独 token |
| `border-radius` 取值 | 8 种（2/4/6/8/9/10/12/14px） | 收敛成 4 档 + pill |
| `padding` 取值 | 15 种（1–56px） | 收敛成 6 档即可，不必全量替换 |
| 内联 `style="…"` | `index.html` **164 处** / `app.js` **69 处** | 全部迁移工作量巨大，本方案**不迁**，只处理其中带颜色的那部分 |
| `app.js` 内硬编码色 | 15 处（图表 4 色、趋势 SVG 4 色、聚焦描边 1 色） | 图表配色需要「由 CSS 决定」，否则切主题后要重绘 |
| **已知缺陷** | `var(--line)` 被使用了 **4 次**（`style.css` 第 242/261/263/271 行）但 `:root` 里**从未定义** | 这 4 处分隔线当前退化为 `currentColor`；深色主题下会变成亮白线，必须顺手补 `--line` |

结论：不是「有没有变量」的问题，而是「32 个色值 + 3 个半透明底 + 8 种圆角没有语义化」。

---

## 3. 候选框架 / 色板对比

体积为社区公开的 min 后量级（**约**值，vendor 时必须重新实测并锁哈希，见 §8.2）。

| 候选 | 体积（min） | 许可 | 与现有手写样式的兼容成本 | 结论 |
|---|---|---|---|---|
| **纯 CSS 变量 + 自研主题** | 0 KB 新增依赖 | 不适用 | **低**：换 67 处色值 / 8 种圆角，变量名沿用现有 16 个 | ✅ **推荐基线** |
| **Catppuccin / Radix Colors / Nord（只取色板）** | ≈ 0 KB（只复制色值，作为 CSS 字面量） | MIT | **低**：同上，但配色自带明暗两套 + 对比度审查，省掉「深色调不准」的返工 | ✅ **推荐配色来源** |
| Open Props（token 体系） | 单子树 ≈ 30 KB，全量 ≈ 100 KB+ | MIT | **中**：token 命名（`--gray-1…--gray-12`）与现有 `--bg/--accent` 冲突，要写一层映射；纯 CSS 无 JS | ⚠️ 备选：等 token 数量真的撑不住再 vendor 子集 |
| Pico.css v2 | ≈ 80 KB（gzip ≈ 13 KB） | MIT | **高**：classless 框架直接给 `button/input/table` 上样式，与现有 216 条规则打架，需大面积 `reset` 覆盖 | ❌ 不采用 |
| Water.css | ≈ 10 KB | MIT | **高**：同上，且样式更"素"，压不住现有卡片/表格体系 | ❌ 不采用 |
| DaisyUI | 数十 KB 起，**需 Node/Tailwind 构建链** | MIT | **高**：破坏「零构建、单页静态」的前提 | ❌ 不采用 |
| Bootstrap 5.3（自带 `data-bs-theme="dark"`） | ≈ 230 KB（gzip ≈ 30 KB） | MIT | **很高**：类名体系不同，等于重写 UI，还会顶掉现有快捷键与表格布局 | ❌ 不采用 |
| Bulma 1.0 | ≈ 210 KB | MIT | **很高**：主题走 Sass 变量 → 需要构建链 | ❌ 不采用 |
| Shoelace / Web Components | ≈ 100 KB+ **JS 运行时** | MIT | **很高**：违反「零运行时依赖」红线 | ❌ 不采用 |

**取舍**：这个工具的界面只有 3 个静态文件、216 条规则，手写体系已经是「自研框架」了。引入框架只会在上面叠一层要 reset 的东西；真正稀缺的是**一套经过对比度验证的色值**，而色板是纯数据、零依赖、可离线内嵌——所以是「借色，不借框架」。

---

## 4. token 设计

### 4.1 三层结构（只在 `style.css` 顶部新增，不重命名既有变量）

```
第 1 层 原始色阶（可选，只在需要色板时出现）  --blue-600 / --slate-50 …（不直接被规则引用）
第 2 层 语义 token（规则只用这一层）          --bg --card --border --text --muted --accent …
第 3 层 形状 / 间距 / 字号                      --r-sm/md/lg/pill --sp-1…6 --ctl-h --fs-xs/sm/md
```

### 4.2 需要新增的语义 token（现有 16 个保持不变）

| token | 用途 | 替换的现状 |
|---|---|---|
| `--line` | 表格/列表细分割线 | **补定义**（当前 4 处引用未定义） |
| `--bg-elevated` | 输入框、按钮、表头等「抬起的白底」 | `.btn` `.ver` `.field input` `.chip` `.modal` 等 6 处 `#fff` |
| `--surface-hover` / `--surface-alt` | 行 hover、斑马纹 | `#fafbfd` `#f8fafc` `#fbfcfe` `#fafbfc` `#f7f8fa` `#f3f5f9` |
| `--accent-hover` / `--accent-border` | 主按钮 hover、chip/radio 描边 | `#1d4ed8` `#c7d2fe` |
| `--danger-hover` | 危险按钮 hover | `#b91c1c` |
| `--warn-border` / `--warn-text` · `--danger-border` / `--danger-text` · `--info-border` / `--info-text` | 提示条三件套（底 / 边 / 字） | `#fde68a #92400e #78350f #fecaca #991b1b #c7d2fe #1e3a8a #1e40af #fef3c7` |
| `--overlay` | 遮罩 | `.mask` 的 `rgba(15,23,42,.42)` |
| `--shadow-1` / `--shadow-2` | 卡片 / 弹窗阴影 | `.modal` 的 `rgba(15,23,42,.22)` |
| `--actionbar-bg` | 底部操作条半透明底 | `rgba(255,255,255,.96)` |
| `--toast-bg` / `--toast-text` | 提示条（深色主题要反相） | `.toast` 的 `#111827` / `#fff` |
| `--logo-from` / `--logo-to` | 左上角 logo 渐变 | `.logo` 的 `linear-gradient(135deg,#2563eb,#7c3aed)` |
| `--bar-track` / `--bar-safe` / `--bar-suspect` / `--bar-data` / `--bar-muted` | 占比条与图例 | `#eef1f5 #22c55e #f59e0b #2563eb #9ca3af` |
| `--focus-ring` | 键盘焦点环 | 输入框 `box-shadow:0 0 0 3px var(--accent-soft)` 现成，另补 `:focus-visible` |
| `--r-sm/md/lg/pill` | 圆角 6/8/12/999 | 8 种取值收 4 档 |

### 4.3 形状 / 间距

- 圆角：6 / 8 / 12 / pill（现有 2/4/9/10/14 就近归并）。
- 间距：`--sp-1..6` = 4 / 6 / 8 / 12 / 16 / 24px。**只替换结构性间距**（卡片内边距、区块间距），不逐条替换 164 处内联 `padding`。
- 控件高度 `--ctl-h: 34px`（`.btn` `.field input` `.txt` 已经都是 34px，抽一个即可）。
- 字号沿用现网 11/11.5/12/12.5/13/14/17/22px，收敛到 `--fs-xs/sm/md/lg` 四档，**正文 14px 不动**。

---

## 5. 内置主题（4 套）

| id | 名称 | 关键取值 | 必须做对的地方 |
|---|---|---|---|
| `auto` | 跟随系统（**默认**） | 不写死，用 `@media (prefers-color-scheme: dark)` 把 `light`/`dark` 两套值挂上去 | 零 JS 就能在首帧正确，**不闪白**；`<html data-theme="auto">` 由 HTML 静态写死 |
| `light` | 浅色（等价现网） | 就是现在的 16 个变量 + 新增 token 的浅色值 | 验收标准：与 2.7.0 逐像素一致（截图基线比对），否则视为回归 |
| `dark` | 深色 | 底 `#16181d` 级、卡片略亮一档、正文 `#e6e8ee` 级、边框比底色亮而不是暗 | ① 6 处 `#fff` 全部换成 `--bg-elevated`；② 状态色软底（`--*-soft`）要重新配，不能直接沿用浅色的 `#f0fdf4`；③ 进度条轨道 `--bar-track` 必须比卡片暗 |
| `hc` | 高对比 | 纯黑底 `#000` / 纯白字 `#fff`、主色提到 `#4d9eff` 级、边框 1px→2px、**禁用** `backdrop-filter` 与半透明、去掉轻微阴影 | 只靠颜色区分状态不合格：标签需同时带边框，链接加下划线；`.actionbar` 去 `blur` |

实现要点：

1. 每套主题显式写 `color-scheme: light` / `dark`，否则 `select`、滚动条、复选框在深色下仍是白底黑字（本工具 `.field select` 用得很多，不写会很突兀）。
2. `accent-color` 跟主题走，让原生 checkbox / radio 上色。
3. 主题块之间只允许「换值」，不允许「换结构」——一旦某套主题需要改布局，说明 token 没抽干净。
4. `auto` 的重复成本：它需要把 `dark` 的值在 `@media` 块里再写一遍（CSS 无法共享声明块），约 +30 行，接受。

---

## 6. 切换入口与配置落点

### 6.1 主入口：设置页「外观」小节

- 位置：`index.html` 的 `#setWrap`（设置标签页）里，「基础设置」之上新增一节 `<h3>外观</h3>`。
- 控件：4 个 `.radio` 卡片（沿用现成的 `.radio / .radio.on` 样式，无需新 CSS）：跟随系统 / 浅色 / 深色 / 高对比，各带一行说明（比如高对比标注「低视力 / 投影 / 远程桌面」）。
- 生效：**点选即生效**（只切 `<html data-theme>`，零刷新），随「保存设置」一起 POST 落盘；「放弃修改」回滚到 `state.config.theme`。

### 6.2 副入口：顶栏独立按钮

- `.ver` 按钮右侧新增一个 28px 图标按钮（`title="切换外观"`），点击按 `auto → light → dark → hc` 循环，**立即生效并立即落盘**，`toast()` 报当前主题名。
- ⚠️ 不要改动 `.ver` 按钮的内部文本：`release_gate.py` 的 C1 用 `>v([\d.]+)</button>` 校验版本号，塞图标会直接把门禁打红（详见 §6.4）。

### 6.3 配置落点与校验

```jsonc
// config.json（新增 1 个顶层键，其余不动）
{
  "theme": "auto",        // auto | light | dark | hc
  "port": 8765,
  "dest": "D:\\AppDataBackup",
  ...
}
```

- `core/config.py`：`DEFAULTS` 增加 `"theme": "auto"`；新增 `_validate_theme`，取值白名单，**非法值降级为警告 + 回落 `auto`**（配色错不该阻断整份设置保存，与 `roots` 坏根降级同一口径）。
- 老 `config.json` 无此键 → 走 `DEFAULTS`，**无需迁移脚本**；下次保存自动写出。
- `server.py /api/info` 回显 `theme`：前端在 boot 阶段拿一次就把 `<html data-theme>` 定下来，不必再发第二个请求。

### 6.4 两个必须先知道的坑（实测）

1. **`POST /api/config` 是「整份覆盖」语义**：`_post_config` 只对 `roots` 做了「缺失则沿用当前值」的兼容，其它键缺失一律回落 `DEFAULTS`。所以**顶栏快捷切换绝不能只发 `{"theme":"dark"}`**——那会把 `port/dest/dup/autoClean/warnGB/rules` 全部重置成默认值。
   - 方案：前端快捷切换时用 `state.config` 拼**整份配置**再 POST（0 服务端语义变化）；服务端**可选**再加一行 `theme` 的缺失沿用，作为防御。
2. **`.ver` 按钮文本被门禁正则锁定**：`VERSION_SOURCES` 里 `static/index.html` 的匹配式是 `>v([\d.]+)</button>`。外观按钮必须是独立元素。

### 6.5 防闪烁（FOUC）

- `index.html` 的 `<html>` 直接写 `data-theme="auto"`，配合 §5 的 `@media` 块 → **默认路径零 JS、零闪**。
- 显式选了 `dark/hc` 的用户可能看到一帧浅色。**阶段一接受**（本地 WebView 启动到 JS 执行是毫秒级）；若验收判定不可接受，再加 `static/theme-boot.js`（7 行，`<head>` 内同步加载，读 `localStorage` 覆盖 `data-theme`）——注意这会**新增 1 个静态文件 + 1 条路由**，成本见 §8.1。

---

## 7. 对「离线 / 零网络」断言与 CSP 的影响

### 7.1 影响结论：**零影响，且可加固**

- 主题全部在 `style.css` 内，**不新增任何文件 / 请求 / 字体**，故：
  - 打包体积增量 ≈ 2–4 KB（相对 onedir 数十 MB 可忽略）；
  - `AppDataCleaner.spec` 的 `datas = [('static','static')]` 已经是整目录打包，无需改；
  - 现有零网络门禁（`RULESET_FORBIDDEN` 含 `urllib|socket|http.client|subprocess|requests` 等）只扫 `core/*.py`，本方案不动这些模块。
- **明确不做**：不引 webfont（会带 100 KB+ 与字体许可问题），继续用系统字体栈 `"Microsoft YaHei UI", "Segoe UI", system-ui …`。

### 7.2 现状：**目前没有任何 CSP**

`server.py` 只在 `_send()`（第 459–471 行）发了 `Cache-Control: no-store` 和 `X-Content-Type-Options: nosniff`，没有 `Content-Security-Policy`。

### 7.3 建议（可选，但强烈推荐）：补一条 CSP

前置条件已满足：`index.html` 只有一个 `<script src="app.js">`（第 605 行），**无内联 `<script>`、无 `onclick=` 之类内联事件**；样式只有 1 个 `<link>`。唯一妥协是 164 处内联 `style="…"` 需要 `style-src 'unsafe-inline'`（本方案**不迁移**内联样式，见 §12）。

建议在 `_send()` 统一加：

```
Content-Security-Policy:
  default-src 'none';
  script-src 'self';
  style-src 'self' 'unsafe-inline';
  img-src 'self' data:;
  font-src 'self';
  connect-src 'self';
  base-uri 'none';
  form-action 'none';
  frame-ancestors 'none'
```

收益：把「我们承诺不发外部请求」从**口头约定**升级为**浏览器强制**——以后谁在 CSS/JS 里手滑写了 `https://…`，页面会直接拦截而不是静默联网。这比门禁扫描更硬。

风险：`frame-ancestors`/`form-action` 需在 WebView2 下实测（`core/gui.py` 走 WebView2，按 Chromium 语义应正常工作）；若报错，去掉这两项即可，其余保持。

### 7.4 建议新增的门禁检查（`release_gate.py` C3 子项）

| 检查 | 断言 |
|---|---|
| 静态资源零外链 | `static/*.{html,css,js}` 中不得出现 `https?://`、`@import`、`url(` 后接非 `data:` 协议 |
| 主题枚举收敛 | `config.DEFAULTS["theme"]` ∈ `{auto,light,dark,hc}`，且 CSS 里四套主题块都存在 |
| 无 webfont | `style.css` 中不得出现 `@font-face` |

---

## 8. 分发与版本源

### 8.1 如果坚持「不新增静态文件」（推荐）

`server.py` 的 `do_GET` 是**硬白名单**，只有 `/`、`/index.html`、`/style.css`、`/app.js` 四条路由。新增任何文件都要同步改路由 + 打包验证 + 可能的清单哈希。所以：

- 主题块**并入 `style.css`**（预估 281 行 → ≈ 360–400 行，仍在单文件可读范围）；
- `AppDataCleaner.spec`、`dist/release.json`、`tools/release_manifest.py` **全部不用动**。

### 8.2 若将来真需要 vendor 第三方 CSS

- 锁版本 + 目录内留 `vendor/<name>/LICENSE` + 在 `release_gate` 里核对 SHA256 白名单；
- 拒绝任何 `npm install` 运行时依赖，只允许「一次性构建期 vendor 产物」。

### 8.3 版号改动点（6 处，C1 会校验一致性）

| 位置 | 匹配式 |
|---|---|
| `server.py` `APP_VERSION` | 真值来源 |
| `static/index.html` | `>v([\d.]+)</button>` |
| `启动工具.bat` | `v([\d.]+)` |
| `以管理员身份启动.bat` | `v([\d.]+)` |
| `README.md` 标题 | `^# AppData 磁盘清理助手 v([\d.]+)` |
| `CHANGELOG.md` 首个 `## x.y.z —` | `CHANGELOG_HEAD_RE` |

连带：`release_gate` C4（README「使用」小节编号连续、文件说明齐全）、C5（源码 + exe 双形态 `--version`）、C7（`dist/` 清单逐个 SHA256）；`README` 的「版本路线」行必须仍然包含 `2.0.0` 字样。

---

## 9. 验收

| 层 | 内容 |
|---|---|
| 自动 | 现有全量回归 `run_tests.py` 保持绿灯；新增 4 条配置校验用例（合法 4 值 / 非法值降级警告 / 老配置无 theme 加载 / 保存后 `.bak` 生成）；新增 §7.4 的静态零外链检查 |
| 门禁 | `release_gate.py` C1–C7 全绿（重点 C3 静态安全面、C5 双形态、C7 清单哈希） |
| 人工 | 4 主题 × 4 标签页（文件 / 历史 / 隔离区 / 设置）× 3 状态（空态 / 有数据 / 弹窗打开）截图对比；深色下逐个检查 §2 表格里的 6 处白底与 3 处半透明；`hc` 下检查进度条、标签、表格分隔线是否仍可辨 |
| 回归红线 | `light` 与 2.7.0 像素级一致；`auto` 在系统深色下首帧即为深色（不闪白） |

---

## 10. 版号建议：单开 2.8.0

**建议 2.8.0，不要跟车 2.7.x。** 理由：

1. 这是**用户可见的新能力**（多主题 + 设置项 + 新配置键），按既有节奏（功能进次版本号）就该是 2.8.0。
2. 改动横跨静态样式、配置 schema、`/api/info` 契约、门禁与文档：6 处版本源 + C1–C7 + 双形态 + 清单哈希都要重跑一次。跟车意味着这些要在 2.7.1 和 2.8.0 各跑一遍，**总成本更高**。
3. 视觉层改动最容易「看着不对」——独立版号才有一份干净的、可回滚的发版记录，出问题时能整版回退，而不是在补丁版里夹带样式变更。

**什么情况下才降级为「跟随小版本」**：只有在 2.7 线正在紧急收口、主题又愿意先以「默认隐藏、仅配置驱动」的形态交付时才成立。但隐藏开关省不下任何工作量（CSS/config/门禁一样要改），所以不建议。

---

## 11. 工作项拆分（不含工期）

| # | 工作项 | 产出 |
|---|---|---|
| W1 | token 化 `style.css` | 补 `--line`，67 处十六进制归位，圆角/间距收敛；**`light` 与现网像素一致** |
| W2 | 写 `dark` / `hc` 两套值 | 含 `color-scheme` / `accent-color` / `hc` 去 blur |
| W3 | `auto` 媒体查询块 | `<html data-theme="auto">` + `@media (prefers-color-scheme: dark)` |
| W4 | 配置链路 | `DEFAULTS` / `_validate_theme` / `/api/info` 回显 / `state.config.theme` |
| W5 | 前端接线 | 设置页「外观」小节 + 顶栏独立图标按钮 + `applyTheme()` + 整份配置 POST + `toast` 反馈 |
| W6 | 图表配色去 JS 化 | `app.js` 第 603/857–866 行的硬编码色改为 CSS 类（`.trend-line{stroke:var(--accent)}` 等），聚焦描边同理 |
| W7 | 门禁与文档 | §7.4 三条检查 + README「文件说明/使用」+ CHANGELOG + 6 处版本源 + 可选 CSP 头 |

顺序：**W1 → W2/W3 → W4 → W5 → W6 → W7**。W1 完成即可发预览；W4/W5 之前主题只靠手改 `:root` 验证。

---

## 12. 不做清单（明确排除，避免范围蔓延）

1. 不引入任何 UI 框架 / CSS 重置库 / Web Components。
2. 不从 CDN 加载任何东西（字体、图标、样式）。
3. 不迁移 164 + 69 处内联 `style="…"`（成本高、收益低；只处理其中带颜色的十几处）。
4. 不重命名现有 16 个变量（已被 129 处引用 + `app.js` 内联引用）。
5. 不做用户自定义色板 / 主题编辑器 / 主题导入导出。
6. 不改动报告（`core/report.py` 输出 JSON/CSV/Markdown，无 HTML 样式，与主题无关）。
7. 不为主题单独拆 `theme.css` 或新增静态路由（见 §8.1）。

---

## 13. 风险与回滚

| 风险 | 触发场景 | 处置 |
|---|---|---|
| 深色下出现「白块 / 白线」 | 漏改某处 `#fff` 或 `var(--line)` | §2 的实测清单就是检查表；`hc` 主题会把这类问题放大，先上 `hc` 再过一遍 |
| 状态语义色在深色下对比度不足 | `--warn-soft` / `--ok-soft` 直接沿用浅色值 | 三件套 token（底/边/字）成套替换，不单独换底色 |
| 快捷切换把设置清空 | 只 POST `{"theme": …}` | §6.4：前端发整份配置；服务端补缺失回退 |
| `light` 与旧版有色差 | 圆角从 8 种收成 4 档时取了不同值 | 圆角归并以「现有最常用值」为准（8/12 保留，2/4→6，9/10→8，14→12）；截图基线比对 |
| CSP 导致页面功能异常 | `frame-ancestors`/`form-action` 在 WebView2 下行为差异 | CSP 作为**独立可回滚项**合入（一个 header 字符串），异常就整条去掉，不影响主题功能 |
| 回滚 | 主题全面翻车 | 代码回滚即可：所有主题只影响 `:root` 变量值与 `data-theme` 属性，**无数据迁移、无配置强依赖**（老配置无 `theme` 键仍可运行） |
