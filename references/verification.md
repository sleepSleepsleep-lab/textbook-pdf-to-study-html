# 自动验证与验收

`scripts/verify_html.py` 是一个**独立验收器**：它读取现有的 manifest、同目录的 `build_report.json` 和已经生成的站点 HTML，不重建站点、不读取 PDF、不改动站点。它结合两类检查：

1. **静态审计**：逐页解析生成的 HTML，核对结构、资源内嵌、ID、链接和公式初始状态；
2. **浏览器实测**：用 Playwright 驱动 Chromium 内核无头浏览器，在多个视口加载每个页面，检查布局、控件、无 JavaScript 降级和单页离线复制，并保存部分截图。

自动验证证明的是页面结构与已编写的交互在受测环境中可用，**不是数学、来源、图形几何、文字自然度或完整无障碍的认证**。它不读取作者文字判断“AI 感”，也不生成自然度评分；相关编辑流程见 [natural-writing.md](natural-writing.md)，人工复核见 [manual-review.md](manual-review.md)。

## 1. 命令

```text
python scripts/verify_html.py [-h] --manifest MANIFEST [--output-dir OUTPUT_DIR]
  [--out OUT] [--csv CSV] [--screenshots SCREENSHOTS]
  [--static-only] [--skip-screenshots] [--browser BROWSER] [--version]
```

| 参数 | 说明 |
| --- | --- |
| `--manifest` | **必需**；构建时使用的 manifest 路径。它所在目录必须有当前构建写出的 `build_report.json` |
| `--output-dir` | 站点目录；缺省时从 `build_report.json` 的 `output_dir.path` 读取，信任不到时再回退到 manifest 的 `output_dir`。相对路径按 **manifest 所在目录**解析；显式传值时按**当前工作目录**解析 |
| `--out` | 验证报告 JSON；默认 `verify_report.json`（manifest 同目录） |
| `--csv` | 检查明细 CSV；默认与 `--out` 同基名并替换扩展名为 `.csv` |
| `--screenshots` | 截图目录；默认 `verify_evidence/screenshots`（manifest 同目录） |
| `--static-only` | 只运行静态审计：不导入 Playwright、不启动浏览器、不生成截图，也不检查浏览器可用性 |
| `--skip-screenshots` | 照常运行浏览器检查，但不保存截图；结果不构成截图证据 |
| `--browser` | 显式指定 Chromium 内核浏览器的可执行文件；默认依次尝试 Playwright 自带 Chromium、Chrome、Edge |
| `--version` | 打印工具版本 |

通常直接运行默认命令即可：

```powershell
python scripts/verify_html.py --manifest path/to/manifest.json
```

**必须先用当前 JSON 构建站点，再验证。** 验证器不会发现“改了 JSON 但忘了重建”的新内容，也不会替你把旧报告更新到新站点。`build_report.json` 的工具标识、manifest 文件名、页面清单、公式模式必须与验证器读取的页面清单一致；它还会读取 manifest 的 `book.language` 与 HTML 的 `lang` 对照。不要把旧构建报告或别的项目的站点拿来做验证。

若站点在 manifest 目录之外，构建报告只保留站点目录名，验证器默认解析不到原位置；请用 `--output-dir` 指到真实站点。`--manifest`、`--output-dir`、验证输出文件都在同一目录结构下时最不容易混淆。

## 2. 输出文件、保护措施与保存格式

- 验证报告默认是 manifest 同目录的 `verify_report.json`；CSV 默认同目录的 `verify_report.csv`；截图默认在 manifest 同目录下的 `verify_evidence/screenshots/`。
- `--out`、`--csv`、`--screenshots` 的路径**不得位于站点目录内**；验证器拒绝写进生成站点。它们也不能是已有目录，`--out` 与 `--csv` 不能是同一个文件，报告/CSV 不能覆盖 manifest 或 `build_report.json`。使用 `--static-only` 时截图不会写出，因此不检查截图目录的站点内位置。
- 检查明细 CSV 是 UTF-8 **带 BOM**（`utf-8-sig`）、LF 换行；JSON 是 UTF-8 无 BOM、LF。终端显示中文前可设置 `$env:PYTHONUTF8='1'`。
- 报告、CSV 内会对错误详情做路径与 base64 脱敏并截断；`checks[].detail` 最长约 700 字符，终端只显示前 12 个失败项，完整失败数看 `summary` 和 JSON/CSV。
- 在默认路径下反复运行会覆盖同名报告与同名截图；旧运行留下、但本次没被引用的额外截图 **不会** 自动清理。不要把目录里的所有旧截图都当成本次证据。
- 运行只读取站点；即使验收失败，也不修改页面或重新构建。浏览器实测需要 Playwright 与 Chromium 兼容内核，5 个视口和全页遍历在演示项目上约需数分钟；更大的项目要预留更久的时间。

## 3. 静态审计

静态阶段共 `1 + P` 项检查（`P` 是站点页数，包含索引页）：一项总览“构建报告与验证清单”，以及每个页面一项“HTML 静态审计”。它不会把报告中有但在磁盘上缺失的页面当作通过：缺失或不可读页面会得到失败记录并在浏览器阶段开始前停止。

每个页面核对（核心范围）：

- 是合法 UTF-8、无 BOM、无 NUL，有一个标准 doctype、一个 `<html>`/`<head>`/`<body>`/`<main>`/`<h1>`，标题非空；`lang` 与 `book.language` 一致，`data-math-mode`/`data-has-math` 与构建报告一致；有 `charset` 和 viewport meta。
- 样式/脚本块数量符合公式模式：通常 3 个内联样式块；预渲染页面有一个脚本块，runtime 且页面有公式时多出内核与自动渲染脚本；没有带 `src` 的外部脚本。初始 `.katex` 数须等于构建报告的公式出现次数（runtime 应为 0），不能有 `.katex-error`。
- 存在无脚本提示、跳转正文链接、必需的页面控件与抽屉 id（单元页还包括目录相关 id）；禁用标签/事件属性/不安全资源属性数量为零；每个 `<img>` 有非空 `alt`，`src` 是允许的图片 data URI。
- CSS `@import`、危险表达式/外部 URL、空或无效的 `url()`；局部 `#片段` 必须能在当前 HTML 的 id 中找到。每次构建生成的随机/作者 id 和标准 UI id 一样受唯一性检查。
- `<a>` 的站内/跨页链接指向**本次生成的页面**，片段在当前或目标页的 id 中存在；不允许外部脚本/样式/iframe 等资源。外部 `http(s)`/`mailto` 链接作为链接存在不算资源请求，会被计数。
- `static_pages` 会给出每页的字节数、样式/脚本/初始 `.katex` 数、图片数、id 数、链接数、答案 `details.sol` 数、错误数与前 20 条错误。它不重新运行构建期的 HTML 质量检查，也不核对正文语义。

## 4. 浏览器实测范围

完整模式在 5 个视口运行，视口名为：

```text
1440x900, 1024x768, 768x1024, 390x844, 360x720
```

默认启动 Playwright 的 Chromium 内核无头模式：依次尝试 Playwright 自带 Chromium、系统 Chrome、系统 Edge，取第一个可启动的。若传 `--browser`，则只用该可执行文件。报告的 `browser` 会记录所用通道；成功运行时包含 `ran: true`、`engine`、`channel`、`version`、`headless: true`。

对**每个页面、每个视口**执行“加载与响应式布局”检查：滚动溢出、公式排版期望（预渲染页面 `.katex` 数应与出现次数一致，runtime 页面必须有预期渲染结果且不应有 `.katex-error`）、图片加载、内联资源、无 console 错误、无额外外部资源请求，以及在移动视口对可见控件的触控尺寸抽查。其他交互按如下范围抽样：

| 检查 | 覆盖范围 |
| --- | --- |
| 字号控制与持久化 | **只在索引页**，每个视口一次；检查 14–40px、按钮与 `+`/`-`/`=`/`_`/`0` 快捷键、重置、上下限禁用与提示、localStorage 跨刷新持久化与越界值钳制 |
| 答案展开与收起 | 每个**单元页**、每个视口；没有答案时确认按钮不可见，有答案时确认展开/收起作用于所有 `details.sol`，不改动其它 `details`，同步 ARIA/文字状态 |
| 侧栏抽屉 | 每个**单元页**在窄视口（宽度 ≤1120 的 1024、768、390、360）各一次；打开/关闭、目录链接与焦点基本状态 |
| 抽屉遮罩与焦点围栏 | 每个单元页仅在 `390x844` 额外一次；背景遮罩、关闭按钮、焦点限制与复原等 |
| 无 JavaScript 降级 | 每个页面在 `1440x900` 和 `390x844` 各一次；脚本禁用时正文、提示、目录与摘要仍可读，控件隐藏或静态显示，原生 `details` 仍可展开，公式以当前模式可读（预渲染为已排版结果，runtime 为 TeX 源） |
| 单页离线复制 | 只三个组合：索引页 `1440x900`、第一个单元页 `390x844` 和 `1440x900`；把单个 HTML 复制到独立临时目录后在浏览器打开，检查页面自足（无外部请求）、内联样式/脚本/公式/图片、布局与字号控件 |

说明：

- 自动检查的触控目标只抽查**可见控件**（按钮、`summary`、品牌、目录/分页/顶部/单元/许可入口等）以及打开的抽屉，不检查正文里的行内链接或不可见控件。它是 44×44 像素抽查，不是完整触控可用性测试。
- 字号交互主要在索引页检查；单元页在单页复制与布局中另会经过部分字号检查，但这不等于每个页面的所有字号快捷键路径都独立实测。
- 侧栏抽屉只在窄视口检查；不测试宽屏下不存在/不需要的抽屉打开行为。
- 无障碍相关自动检查包括 `lang`/标题、ARIA 状态与标签、焦点恢复与焦点围栏、键盘快捷键和可见控件触控尺寸；不等同于完整 WCAG 审核，也不包含真实读屏、屏幕放大、色觉或多语言朗读测试。
- 单页复制不等同于把整个站点目录放到另一台机器、离线服务器或真实手机上测试；跨页导航在该检查里不作整站分发证明。

### 4.1 检查项数量不是固定 125

设 P 是构建报告的页面数（索引页 + 单元页，P ≥ 2）。正常成功路径下：

- 静态阶段：`1 + P` 项；
- 浏览器阶段（完整模式）：每页 5 个布局项 + 索引页 5 个字号项 + 每个单元页 5 个展开项 + 每个单元页在 4 个窄视口的抽屉项 + 每个单元页的 1 个 `390` 抽屉额外项 + 每页 2 个无 JS 项 + 3 个单页复制项 = `17P - 2` 项；
- 合计 `18P - 1` 项。

因此本次演示 P=7 时是 **静态 8 + 浏览器 117 = 125 项**。检查失败、截图失败或异常路径还会追加错误记录；不同页数的项目不能拿“125 项”当固定验收门槛。`--static-only` 只有 `1 + P` 项；浏览器不可用会在静态项之外追加一条“浏览器可用性”失败。

## 5. 截图

- 只在 `1440x900` 和 `390x844` 两个视口保存截图；每个页面每个视口一张，所以正常完整模式应有 `2P` 张（演示 14 张）。截图是页面视口截图，不是整页长图；每次运行对应的是布局检查时的初始页面状态。
- 默认保存到 manifest 同目录的 `verify_evidence/screenshots/`。文件名形如 `01-index--1440x900.png`、`02-u1-1-vectors--1440x900.png`：两位页面序号（索引页通常为 `01`，之后按构建报告页面顺序）、页面文件名的 ASCII slug、视口尺寸。中文等非 ASCII 字符在 slug 中会转为分隔符，极端情况下使用 `page`。以验证报告的 `screenshots[]` 清单为准，不要靠目录里所有文件推断。
- 报告的 `screenshots[]` 每项是 `{ "page": 相对页面路径, "viewport": 视口名, "path": 相对 manifest 目录的截图路径 }`。默认路径会是 `verify_evidence/screenshots/...`；它们不在站点目录内。页面序号固定从索引页 `01` 开始，其余按构建报告 `math.pages` 的顺序编号。
- 截图保存失败会生成一条失败的“截图”检查，报告仍会写出；截图数量不足时 `limitations` 会标出缺口。检查通过但截图被 `--skip-screenshots` 跳过时，报告没有截图且 limitations 明确说明。
- 截图用于复核视觉版式和公式/图形外观，**不用于证明**公式、图形或推理的数学正确性；需要按 [manual-review.md](manual-review.md) 查看实际内容。

## 6. 报告与 CSV

### 6.1 `verify_report.json`

顶层字段：

| 字段 | 含义 |
| --- | --- |
| `schema`、`tool`、`version`、`verified_at_utc` | 报告格式、工具、UTC 时间 |
| `manifest`、`output_dir` | manifest 文件名、站点相对/显示路径；不保存本机完整路径 |
| `build_report` | 固定为读取的 `build_report.json` |
| `mode` | `browser` 或 `static-only` |
| `math_mode` | 构建报告的公式模式：`prerender` 或 `runtime` |
| `static_only`、`skip_screenshots`、`screenshots_requested` | 本次选项与是否请求截图 |
| `browser_verified` | **仅当**非静态模式、静态检查通过、浏览器实际运行、浏览器检查全部通过时为 true |
| `static_ok`、`browser_ok` | 静态与浏览器阶段是否通过；因 `--static-only` 或静态失败而跳过浏览器时为 null，浏览器不可用或执行失败时为 false |
| `browser` | 成功时记录 `ran/engine/channel/version/headless`；静态模式为 `ran:false, reason:"static-only"`；静态失败跳过为 `reason:"static-checks-failed"`；不可用/启动失败通常为 `ran:false, error:"…"` |
| `viewports` | 浏览器阶段实际进入过的视口名；未跑浏览器时为空数组 |
| `screenshots` | 本次成功保存的截图清单，见第 5 节 |
| `static_pages` | 每页静态审计统计与错误列表（前 20 条） |
| `checks` | **全部**检查项的行数组，每行 `{stage, check, page, viewport, ok, detail}`；`ok` 为布尔值；`stage` 为 `static` 或 `browser` |
| `summary` | `{checks, failed, static_checks, static_failed, browser_checks, browser_failed}` |
| `limitations` | 本次实际适用的限制说明列表，包括未做浏览器、浏览器类型限制、非完整 WCAG、触控/单页复制抽样、截图缺口、`extra_html`、构建警告等 |
| `build_warning_count` | 构建报告中的质量警告数量；验证器不重算、不重新构建 |
| `extra_html_not_verified` | 构建报告列出的额外 HTML（未纳入本次验证） |

`browser_ok` 与 `browser_verified` 的差别很重要：

- 只运行 `--static-only` 并通过：`static_ok=true`、`browser_ok=null`、`browser_verified=false`、退出码 0，但这不是完整验收。
- Playwright/Chromium 不可用但静态通过：`browser_ok=false`、`browser_verified=false`、`browser.ran=false`、`summary` 多一条失败，退出码 2。报告会写出，不能把“有报告”当成通过。
- 静态失败时浏览器会被跳过：`browser.reason="static-checks-failed"`、`browser_ok=null`、`browser_verified=false`、退出码 1。
- 预渲染或运行时公式模式不改变“通过”的定义：完整模式必须静态与浏览器实测都通过。

### 6.2 检查明细 CSV

CSV 是**所有** `checks` 行的平面表，列为：

```text
stage,check,page,viewport,ok,detail
```

- `ok` 写 `true`/`false`；`stage` 为静态或浏览器；没有关联页面或视口的项对应字段为空字符串。
- 与 JSON 一样，详情中的路径和 base64 会被脱敏并截断；终端只显示前 12 个失败项，CSV/JSON 可定位全部失败项。

### 6.3 如何阅读失败

1. 看 `summary.failed` 以及 `checks` 中 `ok=false` 的行；失败行的 `detail` 会指出未通过的页面/视口与具体原因。
2. 失败来自静态阶段时先修内容或重新构建：例如缺少内联样式块、初始公式数量不符、外链、图片缺少 `alt`、ID 重复、链接不存在等。不要通过删除安全限制来绕过。
3. 浏览器布局失败常见于窄屏出现横向溢出、公式数量或图片未加载、console/资源错误、触控目标不足、控件状态或 ARIA 未同步。修改 CSS/内容后需要重新构建并重新验收，不要直接改生成 HTML。
4. 站点与报告不一致时先重建；页面缺失或构建报告不匹配是输入问题，不是可以忽略的“环境问题”。
5. 浏览器不可用时只能把 `--static-only` 结果当作结构检查；安装 Playwright 与 Chromium 后重跑，或明确记录本次未完成浏览器验收。

## 7. 退出码

| 退出码 | 情况 |
| --- | --- |
| 0 | 失败数为 0：`--static-only` 下静态通过；完整模式下静态、浏览器检查均通过且 `browser_verified=true` |
| 1 | 静态检查失败（完整模式会跳过浏览器），或浏览器实测运行后存在未通过项；也包括静态失败后浏览器被跳过 |
| 2 | 命令行/输入/输出路径等配置错误，或浏览器环境不可用（例如无法导入 Playwright、找不到/无法启动 Chromium 内核浏览器，且静态检查已通过） |

补充：

- 配置/输入错误通常在开始验证前抛出，**不写**验证报告或 CSV。
- 浏览器不可用发生在静态检查通过之后时，仍写出报告与 CSV，失败行会记录“浏览器可用性”，退出码 2。
- 静态已失败且浏览器阶段被跳过时，退出码按 1 计，不会因为“没有浏览器”再报环境问题；要看具体静态失败。
- argparse 的参数错误退出 2。`KeyboardInterrupt` 不是通过；其最终 shell 行为由调用环境决定。
- 在完整模式退出 0 之后，仍应查看 `limitations`、`build_warning_count` 与 `extra_html_not_verified`；必要时同时要求构建使用 `--strict`。

## 8. 随附演示的实测状态

以下结果以“当前合成演示内容 + 本技能当前脚本”交付时记录为准；演示内容由 `examples/make_demo.py` 合成，并不是真实教材。

| 场景 | 实测结果 |
| --- | --- |
| 预渲染演示：`examples/make_demo.py` → `build_courseware.py examples/demo/manifest.json --strict` | 6 个单元、7 页；`prerender` 模式；240 个唯一公式、469 次出现；0 条质量警告；构建退出 0 |
| 预渲染演示完整验收：`verify_html.py --manifest examples/demo/manifest.json` | **125 项、0 项失败**；静态 8/8，浏览器 117/117；`browser_verified=true`；5 个视口；14 张截图；退出 0。本机跨次完整运行约 4–6 分钟（约 226–326 秒） |
| 同内容的临时 runtime 构建完整验收 | 在临时副本中以 `--runtime-math --strict` 构建，再以完整模式验收：6 个单元 7 页、约 3.98 MB；构建退出 0，0 警告；**125 项、0 项失败**、`browser_verified=true`、14 张截图、退出 0（约 326 秒）。该临时构建不是随附演示站点 |
| `--static-only`（同内容的 runtime 临时构建） | **8/8 通过**，退出 0；报告标明 `static_only=true`、`mode="static-only"`、`browser_ok=null`、`browser_verified=false`；没有启动浏览器，没有截图 |
| 无 Playwright 环境（演示预渲染站点） | 报告/CSV 仍写出；静态 8/8 通过；另有 1 项“浏览器可用性”失败，合计 9 项中 1 项失败；退出 **2**；`browser_verified=false`、`browser_ok=false`、无截图；`limitations` 明确说明环境不可用 |
| 用户手动进行的真实手机测试（演示站点） | 用户反馈已完成一轮测试且未发现问题；未记录手机型号、操作系统、浏览器版本、测试步骤与截图。这不属于自动验收，也不是本仓库可复现的测试证据 |
| 部分配置/输入错误 | 缺失/错误输入、把 `--out`/`--csv`/`--screenshots` 指进站点、`--browser` 路径不存在等代表性场景实测退出 2，且不生成验证报告 |

**未实测或不能从上述结果推定的事项**：

- 没有实测 `--skip-screenshots` 的完整流程；其“不保存截图”的行为来自实现，不能把未保留截图的结果当作已保留截图证据。
- 没有用有效的显式 `--browser` 指定浏览器跑完整流程；默认启动路径中实际用到了 Playwright 自带的 Chromium。Firefox、Safari/WebKit 和真实屏幕阅读器均未覆盖；自动浏览器验收也没有在真实手机上运行（用户手动手机测试的单独反馈见上表）。
- 没有覆盖所有项目规模、所有 manifest 结构、所有失败分支（例如静态失败后跳过浏览器的流程、所有浏览器交互失败形态）与真实第三方页面；这些行为以源码逻辑为准。演示只有 7 页，不能证明任意页数、公式量、极端题组或极窄设备下的表现。
- 自动验收不判断数学正确性、题目与答案质量、OCR 准确性、图形几何关系、来源真实性、授权是否充分，也不评价文字是否自然、是否带模板化 AI 腔；这些必须按 [natural-writing.md](natural-writing.md) 与 [manual-review.md](manual-review.md) 复核。浏览器截图只做外观复核依据。
- 本技能交付时没有真实 tesseract，OCR 仅用模拟命令/失败路径测试；真实扫描教材 OCR 未完成验收。真实教材 PDF、受版权保护内容和真实用户 PDF 均未用于本交付的测试。

**结论**：随附预渲染演示具备完整验收记录（需要 Playwright + Chromium 内核）；runtime 模式在临时构建中具备完整验收记录；`--static-only` 和无浏览器环境属于明确的降级状态，不能称为完整验收。其他项目请按本页重跑，不要只凭演示或 125 这个数字推断自己的项目已验收。
