# textbook-pdf-to-study-html

一个 Agent Skill，用于把**你有权使用的教材 PDF**整理成可离线打开的学习 HTML 页面。它覆盖 PDF 抽检与提取、学习单元规划、带来源标记的内容撰写、公式预渲染、交互式题解、构建校验和浏览器实测，也包含用于减少模板化“AI 感”的自然度校订流程。

完整技能说明和操作步骤见 [SKILL.md](SKILL.md)。本仓库只处理教材中获授权的部分；它不是教材翻印工具，也不能替代数学、来源和授权的人工复核。

![合成演示首页](examples/demo/verify_evidence/screenshots/01-index--1440x900.png)

## 主要能力

- **PDF 抽检与提取**：检查页数、文本层、加密状态、书签与疑似扫描页；按物理页提取文本、渲染 PNG，OCR 为可选能力。
- **学习内容规划**：拆分、合并或续编学习单元，区分原书内容与编者补充，并保留原书页码、PDF 页和答案来源。
- **离线交互页面**：内嵌样式、脚本、KaTeX 字体与图片；支持答案折叠/展开、字号调节、窄屏目录和单页复制。
- **公式与图示**：构建时有 Node 则预渲染公式，无 Node 时回退到浏览器运行时 KaTeX；SVG 图示结构、坐标与几何含义仍需人工复核。
- **自动验收**：`verify_html.py` 在受测环境中检查静态结构、版式、交互、无 JavaScript 降级和离线复制；完整模式需要 Playwright 与 Chromium 内核。
- **自然度校订**：在规划、撰写和校订阶段识别套话、空泛评价、机械排比、重复总结等模式；按硬门槛和 10 分制软扣分处理，不把分数当作 AI 检测结果。规则见 [natural-writing.md](references/natural-writing.md)。
- **可核查的限制**：自动检查不判断数学正确性、OCR 准确度、题目质量、图形几何、来源真实性或授权范围；这些需要按 [manual-review.md](references/manual-review.md) 复核。

## 目录结构

```text
textbook-pdf-to-study-html/
├── SKILL.md
├── README.md
├── LICENSE
├── references/              # 流程、字段、公式、PDF 工具、构建、验证与人工复核
├── scripts/                 # 构建、验证与 PDF 处理
├── assets/                  # 页面样式、交互脚本、KaTeX 与许可文本
└── examples/
    ├── make_demo.py         # 生成合成演示 PDF、图示与素材
    └── demo/                # 合成演示内容、生成页面与验收证据
```

参考文档入口：

| 文档 | 内容 |
| --- | --- |
| [SKILL.md](SKILL.md) | 技能定位、工作流、命令速查和硬性约束 |
| [workflow.md](references/workflow.md) | 从抽检 PDF 到交付的完整步骤 |
| [manifest-schema.md](references/manifest-schema.md) | manifest、单元、内容块和题目的字段规则 |
| [content-and-math.md](references/content-and-math.md) | 原书/编者标记、富文本、公式和图片 |
| [natural-writing.md](references/natural-writing.md) | 降低 AI 感的时机、检查清单、正反例和减分规则 |
| [pdf-tools.md](references/pdf-tools.md) | PDF 抽检、提取、OCR 与依赖降级 |
| [build.md](references/build.md) | 构建参数、公式模式、报告与失败处理 |
| [verification.md](references/verification.md) | 自动验收命令、覆盖范围与演示实测状态 |
| [manual-review.md](references/manual-review.md) | 数学、图形、可访问性、来源与自然度的人工复核 |

## 环境要求

- **Python 3.10+**
- **Node.js**：用于构建时预渲染公式；没有 Node 时会自动回退到运行时渲染。也可用 `--runtime-math` 显式选择。
- **PyMuPDF**：运行 `inspect_pdf.py` 和 `extract_pdf.py` 时需要。
- **Playwright + Chromium 内核**：运行完整浏览器验收时需要；也可以显式指定本机 Chromium 兼容浏览器。
- **tesseract（可选）**：只有 `extract_pdf.py --ocr` 需要。真实 OCR 质量及扫描教材版面未在本仓库验收，使用前应逐页核对。

安装 Python 侧依赖：

```powershell
python -m pip install PyMuPDF playwright
python -m playwright install chromium
```

## 安装

将本仓库克隆到 Agent 的 skills 目录，并保持目录名为 `textbook-pdf-to-study-html`。例如在 DeepSeek Harness 使用的配置下，目标位置为 `~/.dsh/skills/textbook-pdf-to-study-html`。

```powershell
git clone https://github.com/sleepSleepsleep-lab/textbook-pdf-to-study-html.git "$HOME\.dsh\skills\textbook-pdf-to-study-html"
```

当前仓库已公开，可直接克隆；如果之后改为私有，克隆前需要当前 GitHub 账号有访问权限。克隆后，Agent 读取目录中的 [SKILL.md](SKILL.md) 即可使用。

## 快速开始

以下命令在仓库根目录执行。先用随附的合成演示检查环境：

```powershell
python examples/make_demo.py
python scripts/build_courseware.py examples/demo/manifest.json --strict
python scripts/verify_html.py --manifest examples/demo/manifest.json
```

只做快速结构检查时可用 `--static-only`，它不会启动浏览器，也不生成截图：

```powershell
python scripts/verify_html.py --manifest examples/demo/manifest.json --static-only
```

处理自己的教材前，先读 [workflow.md](references/workflow.md)。典型命令顺序是：

```powershell
python scripts/inspect_pdf.py path/to/book.pdf --json work/inspect.json --csv work/pages.csv
python scripts/extract_pdf.py path/to/book.pdf --out work/extracted --pages 1-24
python scripts/build_courseware.py path/to/manifest.json --strict
python scripts/verify_html.py --manifest path/to/manifest.json
```

## 合成演示

演示 PDF、单元内容和图示都是脚本生成的虚构素材，不对应任何真实出版教材；生成页面可直接在本地浏览器中离线阅读。现已有一个完整合成演示，包含 6 个学习单元、7 个页面，覆盖合并、拆分、章末复习、PNG/SVG 图示和题解。

最近一次实测（当前仓库内容）：

- 严格构建：退出 `0`；7 页；`prerender` 模式；240 个唯一公式、469 次出现；0 条质量警告。
- 完整验收：退出 `0`；5 个视口；**125 项检查全部通过**（静态 8/8，浏览器 117/117）；14 张截图；`browser_verified=true`。
- 报告位于 [build_report.json](examples/demo/build_report.json)、[verify_report.json](examples/demo/verify_report.json) 和 [verify_report.csv](examples/demo/verify_report.csv)。

125 项和 14 张截图是当前 7 页演示的实测数字，不是固定门槛；页数变化时检查数也变化。完整验收在本机多次运行约需 4–6 分钟。合成演示只用于工具自测，不能证明真实教材的数学、OCR 或授权没有问题。

## 已验证环境与边界

- 已验证环境：Windows、Python 3.10.11、Node.js v22.23.2、Playwright 自带 Headless Chromium 127.0.6533.17。
- 用户已在真实手机上完成一轮人工测试，并反馈未发现问题。由于未记录手机型号、操作系统、浏览器版本、操作步骤和截图，这项结果不计入自动验收，也不能作为可复现的仓库测试证据。
- 未覆盖：真实扫描教材 OCR、Firefox、Safari/WebKit、真实屏幕阅读器，以及所有尺寸和题量的教材。
- 自动验收只证明受测环境下的结构、交互与离线行为；数学、来源、图形几何、授权和自然表达仍须人工复核。

## 许可证

除另有说明外，本仓库内容按 [MIT License](LICENSE) 授权。`assets/katex/` 中的 KaTeX 0.16.11 及其许可文本仍遵循其自身许可，见 [assets/katex/LICENSE](assets/katex/LICENSE)。
