# 构建站点

构建器只读取 manifest、单元 JSON 和技能自带资产，**不读取 PDF**。公式预渲染还会调用本机 Node.js 和随技能的 KaTeX。字段本身见 [manifest-schema.md](manifest-schema.md)，内容与图片规则见 [content-and-math.md](content-and-math.md)。

## 1. 命令与参数

```text
python scripts/build_courseware.py [-h] [--output-dir OUTPUT_DIR] [--node NODE]
                                   [--runtime-math] [--require-prerender] [--strict]
                                   [--allow-missing-review] manifest
```

| 参数 | 作用 |
| --- | --- |
| `manifest` | manifest JSON 的路径（必需，位置参数） |
| `--output-dir DIR` | 覆盖 manifest 的 `output_dir`；相对路径按**当前工作目录**解析 |
| `--node EXE` | 指定用于预渲染的 Node.js 可执行文件；也可用环境变量 `TEXTBOOK_NODE` |
| `--runtime-math` | 强制浏览器运行时公式，不运行 Node；不能与 `--node`、`--require-prerender` 同用 |
| `--require-prerender` | 缺少可用 Node/预渲染探测失败时失败，而不是降级到运行时 |
| `--strict` | 把构建模型的质量警告当作失败；失败时不写页面、报告或清单 |
| `--allow-missing-review` | 把 `review_required: true` 却没有章末复习单元的**错误**降为警告 |

帮助和参数语法错误由 argparse 返回 2；模型、输入、Node 探测、写入等 `BuildError` 返回 1；成功返回 0。终端上的成功输出大致如下（数值来自本次项目）：

```text
构建完成：6 个单元，7 个页面，共 2,551,818 字节。
公式模式：prerender；唯一公式 240 个，出现 469 次；质量警告 0 条。
输出目录：…/examples/demo/site
构建报告：…/examples/demo/build_report.json
清单：…/examples/demo/inventory.csv
```

`公式模式` 也可能是 `runtime`。失败时错误写到 stderr，以 `BuildError` 的文字说明哪个 JSON、字段或路径不合法。上面路径只是终端输出，报告文件本身会对路径做缩减（见第 5 节）。

## 2. 输出目录

- 解析优先级：命令行 `--output-dir` 高于 manifest 的 `output_dir`。两者都没有时构建失败。
- manifest 的 `output_dir` 相对 **manifest 所在目录**解析；命令行的相对路径按**当前工作目录**解析。
- 输出目录已存在但不是目录时失败；可以是还不存在的新目录，构建器会在检查通过后创建。
- 成功后站点只有 `index.html` 与单元 HTML（每单元一个 `file`）。**不复制 CSS、JS、KaTeX 或图片文件**：样式、脚本、KaTeX 资源、内联 SVG/图片的 data URI 全部写进每个页面。页面体积因此较大，但一个 HTML 文件自带样式、脚本、公式和图片；复制单份仍能显示（导航链接到其它页面时仍需整个站点）。
- `build_report.json` 和 `inventory.csv` 写在 **manifest 同目录**，不在输出目录里。它们每次构建覆盖；旧页面不会被删除。
- 写文件前构建器会先检查所有目标是否符号链接或非普通文件，拒绝这类目标。检查、渲染或 `--strict` 失败时不写入页面、报告和清单；若已经通过预检，后续磁盘写入本身出错（例如磁盘满、权限变化），不保证所有这些文件是事务性的，仍会报告失败，需检查残缺输出后重试。

```powershell
# 在技能根目录
python scripts/build_courseware.py examples/demo/manifest.json --strict
python scripts/build_courseware.py examples/demo/manifest.json --runtime-math --strict
python scripts/build_courseware.py examples/demo/manifest.json --require-prerender
python scripts/build_courseware.py examples/demo/manifest.json --output-dir ..\build\site
```

最后一条命令把站点放在当前工作目录之外的相邻目录（相对路径按当前工作目录解析）；如果输出目录在 manifest 目录之外，验证阶段通常需要再次给出 `--output-dir` 或直接使用站点路径。不要把 `--output-dir` 简写成相对当前目录的 `site`，除非你明确希望站点出现在当前工作目录；演示项目用 manifest 的 `output_dir` 即可。

## 3. 公式引擎选择

`--runtime-math`、`--node`/`TEXTBOOK_NODE`、`--require-prerender` 决定公式是构建时预渲染还是浏览器运行时排版：

1. **显式 `--runtime-math`**：强制 `runtime`，不探测或运行 Node。页面内嵌 KaTeX 与 auto-render，初始 HTML 没有 `.katex`；浏览器加载后排版。
2. **显式 `--node` 或 `TEXTBOOK_NODE`**：用指定 Node 探测（运行随技能 `scripts/render_katex.js`，验证内置 KaTeX 可排版、版本为 0.16.11）。探测成功即 `prerender`；探测失败直接构建失败，**不会自动降级**。若同时要求 `--runtime-math` 和 `--node`，命令行层面报错。
3. **未显式指定 Node**：在 PATH 中找 `node`/`node.exe` 并探测：
   - 成功：`prerender`；
   - PATH 中没有 Node，或 PATH 里的 Node 探测失败：若加 `--require-prerender` 则失败；否则改为 `runtime`，向 stderr 输出“提示：…；公式将降级为浏览器运行时渲染。”并在报告中记录 `fallback: true`。
4. `--runtime-math` 与 `--require-prerender` 冲突，直接失败。
5. 探测失败可能是 Node 无法执行、脚本/KaTeX 资产不可用、返回值不是预期 JSON、KaTeX 版本不符或探测超时等；错误会尽量包含原因。报告里的 `math.node` 只保留可执行文件名，不保存完整本机路径。

`prerender` 会在构建时排版**所有唯一公式**；任何一个公式无法由 KaTeX 排版都会使构建失败，并列出出错位置。`runtime` 不调用 Node，错误 TeX 可能在浏览器中显示为排版错误或被记录警告，因此**运行时模式必须用浏览器验收**，或再次以预渲染模式核对公式。两种模式都不会校对公式的数学含义。

## 4. 质量警告与严格模式

字段与结构错误始终失败。成功构建可能带质量警告；它们保存在报告的 `warnings` 数组（每条含 `unit`、`code`、`message`）和单元条目的 `warning_codes`、清单的 `warnings` 列。

- 默认：警告不阻止写入，报告 `warning_count` 大于 0。仍应逐条处理或说明。
- `--strict`：先进行全部模型检查；只要存在质量警告就失败，**不写文件**。成功时报告中的 `warnings` 应为空。
- `--allow-missing-review`：把缺失章末复习单元从直接错误降为警告 `CHAPTER_REVIEW_MISSING`。它**不等于通过严格验收**：与 `--strict` 同用仍会因该警告失败；不同用时报告里也会保留警告，验收报告会据此提醒。
- 常见警告的处理见 [manifest-schema.md](manifest-schema.md) 第 8 节。`no_exercises: true` 仅用于真实无习题的小节；用它压警告前要确认原书范围。
- `--strict` 只检查字段、覆盖和题组等结构/质量警告，不判断数学、来源或文字自然度；构建成功不等于去 AI 感校订通过。自然度审校应在最终构建前完成，改动 JSON 后再重建，规则见 [natural-writing.md](natural-writing.md)。

严格模式在构建早期执行，早于页面渲染和文件写入；因此 `--strict` 失败不会产生“部分更新”的页面或新报告（输出目录已有旧文件则保持原样，旧报告也可能已过期）。

## 5. 写入产物与格式

### 5.1 页面

页面由技能模板、内嵌资产和你的 JSON 内容生成，编码为 UTF-8（无 BOM），换行 LF。生成内容包括：

- 顶部品牌/总目录链接、单元页抽屉目录、字号控件、展开/收起全部答案、滚动进度条、上一/下一单元、页脚来源与许可详情；
- 内联样式、内联脚本、KaTeX（预渲染模式打包所用部分；运行时模式内嵌 KaTeX 库与 auto-render）；
- 块 id `b1`、`b2`…，题目的可展开“查看答案与解析”；
- 图片以 `data:` URI 内嵌，不产生外部请求；没有外链样式、脚本、字体或图片引用。

**不要手改生成 HTML。** 更新内容时修改 JSON 后重建；切换公式模式也会重建每页。构建器不会替你删除旧页面：把新 manifest 的单元改名或删掉后，原来的 `.html` 会留在输出目录，并被报告列入 `extra_html`；验证器不审查这些页面。请确认它们不是交付物后自行删除或归档。

### 5.2 `build_report.json`

UTF-8、无 BOM、LF、两空格缩进的 JSON。顶层字段：

| 字段 | 含义 |
| --- | --- |
| `schema`、`tool`、`version` | 报告格式与工具版本；当前 schema 为 1 |
| `built_at_utc` | UTC 构建时间 |
| `manifest` | manifest 的文件名（不保留路径） |
| `output_dir` | 对象 `{ "path": …, "source": … }`；`path` 在输出位于 manifest 目录内时为相对路径（POSIX 分隔），否则只留目录名；`source` 说明目录来自 manifest 还是命令行 |
| `settings` | `strict`、`allow_missing_review`、`runtime_math_requested`、`require_prerender`、`node_override_supplied`、`output_dir_source` |
| `book` | 书名、短名、作者、版次、语言及说明/记号/宏的数量等 |
| `math` | `mode`（`prerender`/`runtime`）、`reason`、`node`（文件名或 null）、`node_version`、`fallback`、`forced`、`katex_version`、`unique_formulas`、`occurrences`、`has_math_pages`、`pages`、`limits` |
| `chapters`、`unassigned_unit_ids` | 章分组（含 `review_required`、单元顺序）与没有章节归属的单元 |
| `units` | 每单元报告：`id/kind/number/title/file/chapter_id/source_file/sections/printed_pages/pdf_pages/estimated_minutes/part/parts/no_exercises/block_count/block_kinds/item_count/item_types/review_roles/math/images/html_bytes/warning_codes` |
| `images` | 图片总数、字节数、按 MIME / 来源的计数 |
| `index`、`math.pages` | 索引页与各页面的字节、公式、图片等统计 |
| `warnings`、`warning_count` | 质量警告数组与数量 |
| `extra_html` | 输出目录里存在但不是本次生成的 `.html` 相对路径（递归查找）；它们不在本次验证范围 |
| `checks` | `manifest.model` 加 7 项 HTML 静态审计（`html.*`），每项有 `name/ok/detail` |
| `limitations`、`manual_review` | 构建器能/不能证明什么，以及待人工确认的清单 |

路径字段做了缩减：报告里的 `source_file` 是相对 manifest 目录的路径；若单元源在 manifest 目录之外，只保留文件名/末段。这样报告不会写你的本机绝对路径。报告不代表数学或来源正确，限制见 `limitations`。它也不替代浏览器验收。

### 5.3 `inventory.csv`

UTF-8 **带 BOM**（`utf-8-sig`）、LF；列固定为：

```text
unit_id,kind,number,title,file,chapter_id,sections,pages,minutes,part,parts,no_exercises,block_count,block_kinds,item_count,item_types,review_roles,has_math,occurrences,unique_formulas,image_count,image_bytes,html_bytes,warnings
```

- 每个单元一行，顺序与 manifest 一致；没有 chapter 的 `chapter_id` 为空。
- `sections` 是由节号与标题组成的文本；`pages` 显示 `printed / pdf` 对照；`minutes` 为空表示未填。
- 布尔值写 `true`/`false`；计数分布用 `kind:数量` 或多个以分号分隔；`warnings` 为警告代码分号分隔。
- 清单中的 `title` 等可能包含逗号或公式符号，按 CSV 引号规则转义；用电子表格打开时应使用 UTF-8。

## 6. 随附演示

演示源在 `examples/demo/`（合成内容，不是真实教材）。`examples/make_demo.py` 生成合成 PDF、manifest 与单元；可单独运行后重建：

```powershell
python examples/make_demo.py
python scripts/build_courseware.py examples/demo/manifest.json --strict
```

随附演示由 index 加 6 个单元页面组成（含单节、合并、拆分与章末复习形式），预渲染构建具有 **0 条质量警告**；当前合成数据构建的唯一公式和出现次数以构建报告为准。构建会生成 `examples/demo/site/index.html`、各单元的 `.html`、`examples/demo/build_report.json` 与 `inventory.csv`。演示的验收数字、实测限制与报告位置见 [verification.md](verification.md)，人工复核项见 [manual-review.md](manual-review.md)。

若你只是验证技能安装，先运行一次演示构建，再执行验证：

```powershell
python scripts/verify_html.py --manifest examples/demo/manifest.json --static-only
python scripts/verify_html.py --manifest examples/demo/manifest.json
```

完整浏览器验收需要 Playwright 与 Chromium 内核，耗时约数分钟。验证不重新构建，必须先用与 manifest 对应的 JSON 重新构建。

## 7. 常见失败

| 错误/现象 | 可能原因 |
| --- | --- |
| 未指定输出目录 | manifest 没填 `output_dir` 且命令行没 `--output-dir` |
| 输出路径已存在但不是目录 | 同名文件挡住了站点目录 |
| 未知字段 | 字段拼写错误或把笔记字段塞进 JSON；对照 schema 严格字段表 |
| 缺页码、编辑器内容带了 `printed_pages` | `origin` 或页码规则；参见 [manifest-schema.md](manifest-schema.md) 6.3 |
| 重复的节/单元号/文件名/拆分冲突 | 覆盖约束和大小写不敏感的标识冲突；按报错定位 |
| 缺少章末复习 | 补 `chapter-review` 或确认不需要后设置 `review_required: false`；临时放行只用 `--allow-missing-review` |
| `--strict` 失败但普通构建成功 | 用普通构建的 `warnings` 逐条整改；不要把去掉 `--strict` 当作问题已修复 |
| 找不到 Node 或 Node 探测失败 | 安装/指定可用 Node，或显式选择 `--runtime-math`；不建议用 `--require-prerender` 掩盖环境问题 |
| 预渲染模式公式失败 | Node/KaTeX 可用性和公式 TeX 二选一排查；错误会指出未排版出的公式 |
| 站点目录越积越多旧 HTML | 输出目录中未参与本次生成的页面只进入 `extra_html`、不会删除；手动核对并清理 |
| 输出目录不在 manifest 目录，验证找不到站点 | manifest 报告只保留该目录名；验证时给 `--output-dir` |
| 失败的构建留下旧报告，看似成功 | 构建失败不会更新报告；检查命令退出码和报告时间，再重建 |
