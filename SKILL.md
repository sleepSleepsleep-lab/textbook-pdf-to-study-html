---
name: textbook-pdf-to-study-html
description: 将教材 PDF（含公式、定理、证明、图表与习题）整理成可离线打开的交互式学习 HTML：抽检并提取 PDF、规划学习单元与校订内容、内嵌 KaTeX 与图片、构建静态站点，并用真实浏览器验收版式、交互、无 JavaScript 降级与单页复制；在规划、撰写与校订中按可操作清单降低套话、机械排比、空泛评价、过度总结等模板化 AI 感，同时不伪造来源或牺牲数学准确性。
---

# 教材 PDF → 离线交互学习 HTML

把一份**有权使用的教材 PDF**（或已核对过的其他来源）整理成一组自足的 HTML 学习页：总目录、按节/合并节/拆分节的学习单元、可选章末复习页，加上公式、题解与内嵌图形。页面不依赖网络，样式、脚本、KaTeX 字体与图片全部内嵌。

本技能交付的是**有来源标记的学习资料**，不是教材翻印、自动解题器或 AI 检测器。数学正确性、图形几何含义与授权范围必须按 [人工复核](references/manual-review.md) 单独负责。

讲解、题干、答案、提示、图表说明与编者注还要经过一道**自然表达（降低 AI 感）**编辑流程：规划时定清读者任务和不能改的内容，撰写时先写数学骨架再用已有材料行文，校订时识别并消除套话、空泛评价、机械排比、过度总结等模板腔。规则、检查清单、正反例和减分返工办法见 [自然表达](references/natural-writing.md)。这不是自动检测或“人类作者”认证；未通过或未完成时不得写成已通过。

## 何时使用

- 要把数学/理工教材的一章或若干节做成可离线复习的图示课件。
- 需要区分原书内容（定义、定理、例题、证明）与编者补充，并给出可折叠题解。
- 需要公式在断网后可用：优先构建时预渲染，或在无 Node 时使用浏览器运行时 KaTeX。
- 需要对生成 HTML 跑自动验收，而不是只做静态检查。

不建议用于：没有授权而搬运全书、期望 OCR 完美识别整本扫描书、把自动检查当作数学审校或无障碍合规认证。

## 环境与资产

- Python **3.10+**。PDF 工具需要 PyMuPDF；浏览器验收需要 Playwright（含其 Chromium，或本机 Chrome/Edge）。
- 构建的公式预渲染需要 Node（实测 KaTeX 0.16.11）。没有 Node 时自动降级到运行时渲染；也可显式 `--runtime-math`。
- 技能自带：`assets/`（样式、交互脚本、KaTeX 与许可文本）、`scripts/`、`examples/demo/`（合成 PDF、6 个学习单元与预渲染生成物）和 `references/`。
- 不要修改 `assets/` 中的第三方 KaTeX 文件；许可全文会随每个生成页内嵌。

## 工作流

1. **确认范围和权利**：只处理获准使用的 PDF；记录出处、版本、原书页码与 PDF 物理页的差异。
2. **抽检与提取**：先运行 `inspect_pdf.py` 看页数、文本层、加密状态、书签和疑似扫描页；再用 `extract_pdf.py` 按物理页范围提取。扫描页 OCR 需单独安装 tesseract 并核对结果，本环境未做实盘 OCR 验证。详见 [PDF 工具](references/pdf-tools.md)。
3. **规划学习单元与读者任务**：决定哪些节单页、哪些节合并、哪些节拆成多页，以及哪些章需要章末复习；为每单元写一条可观察的“学完能做什么”及必须保留的术语、条件、来源边界（作为编写笔记，不新增 manifest 字段）。写 `manifest.json` 和单元 JSON；字段、来源与页码规则见 [Manifest 与单元结构](references/manifest-schema.md)，规划检查见 [自然表达](references/natural-writing.md)。
4. **写讲解与题目**：先写条件和答案的数学骨架，再用已有对象、推导或真实材料展开。每单元有学习目标、正文块与题目；用 `origin` 区分原书内容和编者补充，公式用 `$...$` / `$$...$$`，字面美元写 `\$`。不为了句式套“本题考查”“首先/最后”或收尾总结，也不补造课堂反应、数据、例子或来源。详规见 [内容、公式与图形](references/content-and-math.md)。
5. **自然度校订（降低 AI 感）**：在初稿、题解和来源标记完成并核验后、最终构建前，按 [自然表达](references/natural-writing.md) 做两遍阅读与对读。先确认候选是否有信息或文体功能，再做最小改写；不改数学、术语、限定、页码、出处、原书逐字引文和授权声明。按 10 分制软扣分：**无硬失败、复评 10 分**才通过；初评 7–9 分且无跨单元结构问题做局部返改；初评 ≤6 分、无功能模板跨 ≥3 单元、两轮局部返改仍不过或任何硬失败，转到规划/骨架整体返工，硬失败先回来源和数学复核。未通过时不得写成已通过，也不得只换同义词凑分。
6. **构建**：运行 `build_courseware.py --strict`。`--strict` 会把结构覆盖与题组等构建警告变成失败，失败时不写页面；它不判断数学、来源或文风是否自然。只有确实缺章末复习且知情时才用 `--allow-missing-review`（仍产生警告）。
7. **自动验收**：运行 `verify_html.py`。完整模式用 Playwright 在 5 个视口检查版式、字号、答案展开、侧栏抽屉、无 JS 与单页复制，每个页面在两种视口各留一张截图（演示共 14 张）；结果在 `verify_report.json`、`verify_report.csv`。检查项数量随页数变化；报告不含自然度评分，选项、判定与边界见 [验证与验收](references/verification.md)。
8. **人工复核再交付**：看关键截图、核对数学与图形、检查来源和版权表述，并按 [人工复核](references/manual-review.md) 第 5 节记录自然度复核的范围、初评/复评、观察项与未完成项。若改过任何 JSON 或脚本，重新构建并重跑与最终版本对应的验收。

## 命令速查

在技能根目录运行；把占位路径换成你的教材和清单。建议逐条检查退出码。

```powershell
# 1) 抽检 PDF（只读；输出 JSON 与逐页 CSV）
python scripts/inspect_pdf.py path/to/book.pdf --json work/inspect.json --csv work/pages.csv

# 2) 按 PDF 物理页范围提取文本；需要时渲染 PNG、尝试 OCR
python scripts/extract_pdf.py path/to/book.pdf --out work/extracted --pages 1-24 --render-images
python scripts/extract_pdf.py path/to/book.pdf --out work/extracted --pages 25-28 --ocr --ocr-lang chi_sim+eng

# 3) 构建站点；默认有 Node 就预渲染公式，无 Node 时降级并提示
python scripts/build_courseware.py path/to/manifest.json --strict

# 想要确定的运行时渲染（不依赖 Node）；不要同时传 --node 或 --require-prerender
python scripts/build_courseware.py path/to/manifest.json --runtime-math --strict

# 4) 完整验收：演示 7 页时 5 个视口、125 项检查、14 张截图；本机实测约 4–6 分钟
python scripts/verify_html.py --manifest path/to/manifest.json

# 只做快速静态验收（演示 8 项，不启动浏览器、不生成截图）
python scripts/verify_html.py --manifest path/to/manifest.json --static-only
```

- 完整模式正常通过的检查项数是 `18P - 1`、截图数是 `2P`（P 为页面数）；`--static-only` 只有 `1 + P` 项。`125`、`14`、`8` 都是随附演示 P=7 的实测数字，不是固定门槛。
- `build_courseware.py` 默认读取 manifest 的 `output_dir`（相对 manifest 目录）。临时覆盖时传 `--output-dir`；相对值按**当前工作目录**解析，别在技能根下误写成 `--output-dir site`。
- 站点输出目录只需要 `index.html` 和各单元 HTML；CSS、JS、字体、图片已内嵌，不再复制 `assets/`。
- `verify_html.py --manifest` 要求 manifest 同目录有刚生成的 `build_report.json`。若站点不在 manifest 目录内，通常需再传 `--output-dir` 指向站点。验证输出（`--out`、`--csv`、`--screenshots`）不能写进站点目录。
- 若报缺 Playwright/浏览器，构建与静态验收仍可做，但 `verify_html.py` 以退出码 2 结束且 `browser_verified=false`；不能把它当作完整验收。

## 随附合成演示

```powershell
python examples/make_demo.py
python scripts/build_courseware.py examples/demo/manifest.json --strict
python scripts/verify_html.py --manifest examples/demo/manifest.json
```

演示的 PDF 是由脚本生成的合成文件，内容与页码都是虚构的，只用于工具自测。当前演示有 6 个单元、7 页，包含合并、拆分、章末复习、PNG/SVG 图片、题解与公式。构建与验证的实测结果及未覆盖项记录在 [验证与验收](references/verification.md) 的“随附演示的实测状态”。

## 硬性约束

- **不改源 PDF**；PDF 工具只读。生成的 HTML 与报告也应保持用户可检查的凭据：报告中不放本机绝对路径、教材正文、答案或 base64。
- **不伪称来源**：原书定义、定理必须带原书页码与标签；编者例题/补证/拓展不能带原书页码；`source` 与 `origin` 只在允许的块类型上使用。页脚会自动声明为非官方学习资料。
- **自然表达不是伪造或检测通关**：去 AI 感只改变表达，不改变事实、数学、归属和可核验性。不得编造经历、课堂观察、数据、引文或来源，不得把编者内容说成原书/老师/真人经验，不得删除必要限定、伪装作者身份、故意加错别字或承诺通过 AI 检测。发现这类硬失败，先回来源、规划或数学复核，再重做自然度校订；不能靠文风分数抵消。自动验收和 `--strict` 都不判断自然度，未完成时要如实说明。
- **不隐去警告**：`--strict` 失败不是“构建坏了”，通常表示缺小检/自测/习题、选择题数量异常、拆分页不完整或章末复习缺失。补内容或知情后用 `--allow-missing-review`，并在交付说明里写明。
- **验证范围有限**：自动检查不判断数学正确性、题目质量、图形几何、OCR 准确度、授权或完整 WCAG；只覆盖 Playwright 的 Chromium 无头模式及部分触控与单页复制场景。详见 [验证与验收](references/verification.md) 和 [人工复核](references/manual-review.md)。

## 参考文件

| 文件 | 用途 |
| --- | --- |
| [references/workflow.md](references/workflow.md) | 从抽检到交付的逐步流程、单元划分策略与常见错误 |
| [references/manifest-schema.md](references/manifest-schema.md) | manifest、单元、章节、内容块与题目的完整字段和校验规则 |
| [references/content-and-math.md](references/content-and-math.md) | 原书/编者标记、富文本、链接与图片、公式与宏的限制 |
| [references/natural-writing.md](references/natural-writing.md) | 降低 AI 感的执行时机、九类信号、检查清单、改写前后例、10 分减分判定与返工/交付处理 |
| [references/pdf-tools.md](references/pdf-tools.md) | PDF 抽检/提取工具、输出结构、OCR 与依赖降级 |
| [references/build.md](references/build.md) | 构建命令行、公式模式、输出文件、报告与失败处理 |
| [references/verification.md](references/verification.md) | 验证命令行、检查项计数、退出码、报告字段与已验证范围 |
| [references/manual-review.md](references/manual-review.md) | 数学、图形、可访问性、版权、自然度的人工复核清单与证据说明 |
