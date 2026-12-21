# 检查与提取 PDF

两个工具都只负责把一个 PDF 变成**可核对的素材**，不生成 manifest，也不验证提取内容是否忠实。它们不修改源 PDF；不要用它们破解或绕过访问控制。

共同前提：

- Python 3.10+ 并安装 PyMuPDF（`import fitz`）。导入失败时，错误提示会说明缺少 PyMuPDF，退出码为 2；工具是懒加载依赖的，`--help` 不导入 fitz。
- 页码都是**物理页**（从 1 起算），不是书上印的页码。印页与物理页的映射要你自己核对；`page_label` 来自 PDF 页标签，缺失或不可靠时不要当成印页。
- 在 Windows PowerShell 中运行可以设置 `$env:PYTHONUTF8='1'`，避免终端中文乱码。工具自身用 UTF-8 读写（CSV 特有 BOM 见文末）。
- 命令中的示例文件都是合成演示对象。真实教材请用你自己有权处理的文件路径。

## 1. 只读检查：`inspect_pdf.py`

```text
python scripts/inspect_pdf.py [-h] [--json JSON_PATH] [--csv CSV_PATH] pdf
```

| 参数 | 说明 |
| --- | --- |
| `pdf` | 源 PDF 路径；只读打开，不写回 |
| `--json PATH` | 把完整检查结果写成 UTF-8 JSON（无 BOM、LF） |
| `--csv PATH` | 把逐页概况写成 UTF-8-SIG CSV（有 BOM、LF） |

两个输出参数都可选，也可同时给。**都不给**时在终端打印摘要：元数据、页数、加密码/文本层可读状态、大纲、汇总，以及**前 50 页**的表格；超过 50 页会提示其余页用 JSON/CSV 查看。给了任一输出文件时，不再在终端打印完整摘要，只打印写入路径和少量统计（共多数页、元数据字段数、大纲条目数、警告数）。

### 1.1 报告结构

完整 JSON（传给 `--json` 的也是同一结构）顶层字段：

| 字段 | 含义 |
| --- | --- |
| `schema`、`tool`、`version`、`inspected_at_utc` | 报告格式、工具与 UTC 时间 |
| `file` | 源 PDF 的文件名（不是完整路径） |
| `page_count` | 页数 |
| `encrypted`、`needs_pass`、`text_readable` | PDF 是否加密、是否仍需密码、文本层是否无需密码即可读取（不保证存在文本层）；`needs_pass` 时 `text_readable` 为 false |
| `metadata` | PyMuPDF 的元数据字典，值为字符串（空值写 `""`）；读取失败时为空并加入 `warnings` |
| `outline`、`outline_total`、`outline_truncated`、`outline_error` | 书签大纲：最多取前 200 条，`outline_truncated` 标记是否还有更多；每条为 `{level,title,page}`，`title` 最多 300 字符，`page` 是 PDF API 给出的物理页号，可能是 null；读取失败时 `outline_error` 说明原因 |
| `warnings` | 不影响文件打开的警告，例如元数据或大纲读取失败、加密未解密 |
| `summary` | 汇总，见下 |
| `pages` | 所有物理页的概况数组；即使只给 `--csv` 时完整 JSON 不写盘，检查时仍会遍历所有页 |

`pages` 每条记录如下（加密需要密码时数值字段为 null，不是 0）：

| 字段 | 含义 |
| --- | --- |
| `physical_page` | 物理页号，从 1 开始 |
| `page_label` | PDF 的页标签；可能为 null |
| `width_pt`、`height_pt`、`rotation` | 页面尺寸（pt，保留两位）与旋转；不可读时为 null |
| `chars` | 文本层的非空白字符数；无文本层为 0；读取失败/加密为 null |
| `first_line` | 排序后文本的首个非空行，最多 160 字符；没有为 null 或空 |
| `image_count` | 页面上引用的图片数量 |
| `blank` | `chars == 0 且 image_count == 0`；只表示按此启发式像空白页 |
| `likely_scanned` | `chars == 0 且 image_count > 0`；可能没有文本层的扫描页 |
| `text_error` | 读取问题说明；无问题为 null |

`summary` 为：

- `pages_with_text`：成功读取且 `chars > 0` 的页数；
- `blank_pages`：成功读取且 `blank` 为 true 的页数；
- `likely_scanned_pages`：成功读取且 `likely_scanned` 为 true 的页数；
- `total_images`：成功读取页上的图片引用总数；
- `page_errors`：任一页带 `text_error` 的数量（包括需要密码的页）。

`--csv PATH` 的表头固定为：

```text
physical_page,page_label,width_pt,height_pt,rotation,chars,image_count,blank,likely_scanned,first_line,text_readable,text_error
```

CSV 的 `text_readable` 在这个表里按“该页文本提取是否成功”的 true/false 写：成功读出文本层时是 `true`（即使 `chars=0`），加密或提取失败时为 `false`；不是“是否含文字”的布尔值。不可用数值留空，不是 0。

### 1.2 怎么解释检查结果

- `likely_scanned_pages` 只是启发式，不是扫描鉴定：图片本身可能包含文字层，隐藏文本层也可能存在；空文本页也可能本来只有图。反过来，若 PDF 给整页扫描加了 OCR 文本层，它不会计入“疑似扫描”。必须结合页图和实际内容确认。
- `blank_pages` 只说明没有可提取字符且没有图片引用，不要把有图形的页当成空白，也不要把加密页（null）当成空白。
- 有书签不代表每个单元都有书签，也不代表书签标题与正文标题一致；书签超过 200 条时转向后要用原 PDF 或其它匹配方法继续核对。
- 没有书签时，读取目录页并建立印页→物理页映射；PDF 大纲和页标签只作辅助。
- 加密且 `needs_pass=true`：仍会写出报告并返回 0（输入本身可打开），但页面统计为 null、带警告，告诉你目前不能读。没有尝试猜密码。用于提取时见下一节。

## 2. 提取：`extract_pdf.py`

```text
python scripts/extract_pdf.py [-h] --out OUT [--pages PAGES] [--dpi DPI]
                              [--render-images] [--ocr] [--ocr-lang OCR_LANG] pdf
```

| 参数 | 说明 |
| --- | --- |
| `pdf` | 源 PDF 路径；只读 |
| `--out OUT` | **必需**；输出目录。已有普通文件可覆盖，但目录内不能有同名目录挡住目标 |
| `--pages PAGES` | 1-based 物理页选择，如 `1-3,5`、`7`；允许范围里的空格。去重后按升序处理；省略表示全部页面 |
| `--dpi DPI` | 渲染 PNG 和 OCR 临时位图的 DPI；整数 36–600，默认 150；超出范围由参数检查报错（退出 2） |
| `--render-images` | 对每个选中页写 `pages/pdf-NNNN.png`；渲染失败会记入问题并使退出码非 0 |
| `--ocr` | 对选中的、**没有文本层且有图片**的页运行 tesseract；不会对已有文本的页重复 OCR |
| `--ocr-lang LANG` | tesseract 语言参数，默认 `eng`；正则只允许字母、数字、下划线、加号、点和连字符，例如 `eng+chi_sim`。仅在开 `--ocr` 时校验 |

`--pages` 语法错误、页号越界、逆序范围、没有选中任何页、缺失参数、`--dpi` 越界等由参数或工具错误拒绝，不会写出部分提取结果。`--ocr-lang` 只有在 `--ocr` 打开时才做正则校验。

### 2.1 输出布局

```text
OUT/
  document.json
  pages/
    pdf-0001.txt      # 每个选中页都写，可能是空文件
    pdf-0001.json     # 每页的元数据与提取状态
    pdf-0001.png      # 仅 --render-images 且渲染成功
  ocr/
    pdf-0001.txt      # 仅 OCR 成功/运行完且有结果的页，即使识别为空也会写（有逐页说明）
```

- `document.json` 始终在成功打开 PDF 并完成提取流程后写出（即使有页面错误或 OCR 未完成），记录本次选择、总体状态、问题、警告、OCR 汇总和所有选中页。
- 逐页 `.txt` 是原生文本层的文本（不包含 OCR）；页面没有文本层时为空文件。OCR 结果另写到 `ocr/`，不会覆盖原生 `.txt`。要在后续内容中使用 OCR 文本，需要自己选择并核对。
- OCR 的临时渲染位图放在系统临时目录并在结束后删除，不会留在输出目录；`--render-images` 生成的 PNG 与之独立。
- 已有输出目录不会被清空。只覆盖本次选中的文件名；之前运行留下的其他页 `.txt/.json/.png` 和 `ocr/` 文件不会删除。用 `document.json` 的 `selection` 判断本次到底处理了哪些页。

### 2.2 `document.json`

顶层字段：

| 字段 | 含义 |
| --- | --- |
| `schema`、`tool`、`version`、`extracted_at_utc` | 格式与时间 |
| `file`、`page_count`、`encrypted` | 源 PDF 文件名（无完整路径）、总页数、是否加密 |
| `selection` | `requested`（`"all"` 或原 `--pages` 字符串）、`pages`（实际选中的物理页数组）、`count` |
| `dpi`、`render_images` | 本次参数 |
| `status` | `ok`（无 issues）或 `partial`（有 issues，包含 OCR 未完成/失败、页面读取/渲染问题）；即使所有 OCR 都失败，也仍可能与其它情况一起写为 `partial`，看具体 `issues` 与 `ocr.status` |
| `issues`、`warnings` | `issues` 会令退出码为 2；`warnings` 只是元数据/大纲读取等非阻断问题 |
| `ocr` | 汇总对象；字段随状态变化，见 2.4 |
| `metadata`、`outline`、`outline_total`、`outline_truncated`、`outline_error` | 与检查工具类似，最多取 200 条大纲；可读性看 `warnings`/`outline_error` |
| `pages` | 选中页的记录数组，顺序按物理页升序 |

每页记录字段：

```text
physical_page, page_label, width_pt, height_pt, rotation, chars, image_count,
blank, likely_scanned, text_source, text_file, rendered, image_file, render_dpi,
ocr, error
```

- `text_source`：`text_layer`（有文本）、`none`（无文本层字符）、`unavailable`（读取失败）。
- `text_file`：指向 `pages/pdf-NNNN.txt`（即便为空或读取失败也写路径）；`image_file`/`render_dpi` 仅在本次渲染成功时有值，`rendered` 是布尔值。
- `error`：本页读取或渲染问题的合并文字；正常为 null。有 `error` 会被列入 `issues` 并使退出码为 2。
- `ocr`：未请求时是 `{"requested": false, "status": "not_requested"}`；请求时包含 `requested`、`status`、`lang`，按需有 `chars`、`first_line`、`message`、`text_file`。逐页 `status` 可能为：
  - `skipped_has_text`（有文本，未 OCR）；
  - `skipped_no_image`（无图，未 OCR）；
  - `skipped_page_error`（页读取出错或错误地无法处理）；
  - `unavailable`（是候选页但本机没有 tesseract）；
  - `ok`（已运行并识别出文字）；
  - `empty`（已运行但未识别出文字）；
  - `error`（启动/运行 tesseract 或写入 OCR 文本失败）。
- `--ocr` 请求时状态 `unavailable`、`partial` 或 `error` 会出现在汇总和 `issues` 中，并让退出码为 2；`empty` 本身不是运行失败，但 OCR 质量仍需人工确认。

### 2.3 OCR 候选与汇总

只在**同时满足**以下条件时 OCR 该页：请求了 `--ocr`；该页原生文本 `chars == 0`；页面 `image_count > 0`；页面可正常渲染读取。对已有文本的扫描页（例如带隐藏 OCR 层）不会用 tesseract 重做。

`document.ocr`：

| `status` | 触发条件 | 退出码影响 |
| --- | --- | --- |
| `not_requested` | 未给 `--ocr` | 无 |
| `not_needed` | 请求了但没有任何候选页（所选页都有文本或没有图片） | 无（其它 issues 除外） |
| `unavailable` | 有候选页，但没有找到 `tesseract`；保留原生提取结果 | 加上 issue，退出码 2 |
| `ok` | 跑了 OCR，候选页都成功运行，没有 OCR error 页（空结果写 empty 但仍算已运行） | 无（其它 issues 除外） |
| `partial` | 至少一个候选页运行成功且写成 OCR 文件，另一些候选页 OCR 失败 | 加上 issue，退出码 2 |
| `error` | 有错误页，且没有任何候选页成功写成 OCR 文件 | 加上 issue，退出码 2 |

`candidate_pages` 是实际触发 OCR 条件的页号数组，`processed_pages` 是成功写出 `ocr/pdf-NNNN.txt` 的页号数组（即使识别为空）；页面记录里有各页细节。若没安装 tesseract，先把本机 tesseract 及语言包装好；不要以为 `--ocr` 没报“成功”就代表扫描页已经被识别。

### 2.4 退出码与非完全成功

- `0`：没有 issues。文本和选中页文件正常；OCR 未请求或 `not_needed` 也在这一档。
- `1`：工具错误（`ToolError` 默认值）：例如 PDF 不存在或不能打开、需要打开密码、源输入/输出路径为目录、参数以外的 IO 错误、写入失败等。加密需要密码的 PDF 在执行提取前就拒绝，不写提取产物。不会尝试破解。
- `2`：命令行参数错误，或**提取流程已经写出/保留了已有文件但有 issues**（页面文本、PNG、OCR 未完成或失败），或者缺少 PyMuPDF。出错时仍应检查磁盘上的文件，不能因传回了文件就当作完整成功。
- 缺失 PyMuPDF 是环境错误，退出 2；若源文件根本打不开，错误会在工具初始化阶段给出，此时不会写 `document.json`。
- 元数据或大纲读取失败一般只是 `warnings`，不自动把退出码变为 2；`outline_error` 需另行查看。

建议在 PowerShell 检查 `$LASTEXITCODE`，再决定是否读取提取结果；中文错误信息用 UTF-8 环境。

```powershell
python scripts/inspect_pdf.py examples/demo/synthetic-textbook.pdf --json work/inspect.json --csv work/pages.csv
python scripts/extract_pdf.py examples/demo/synthetic-textbook.pdf --out work/extracted --pages 1-3 --render-images --ocr --ocr-lang eng+chi_sim
```

## 3. 从 PDF 到可用内容的检查清单

- [ ] 先 inspect：页数、加密状态、文本层页/疑似扫描页、目录/书签是否存在和对应是否合理。
- [ ] 用 extract 小批抽取几页，核对文本层、公式附近、页脚、图注与印页/物理页映射；不要默认全部对。
- [ ] 扫描页逐页查看原图；OCR 文本只作草稿，数学符号、上下标、公式、定理条件和题目编号必须人工对照。
- [ ] 需要图像重绘时，以提取的页图/原书页为参照，图形正确性按 [manual-review.md](manual-review.md) 单独核对。
- [ ] 不把整本提取的文本或页图直接嵌入对外发布的站点；核对授权、提取比例和隐私。

**已实测边界**：本技能交付时，检查和提取在合成 PDF 上测过文本层、图片、加密、损坏文件、缺失 PyMuPDF、缺/截断大纲、多页选择、PNG 渲染，以及 OCR 不可用和模拟 tesseract 成功/失败/部分失败的处理路径。当前环境没有真实 tesseract，**真实 OCR 的语言包、识别质量、扫描教材版面、公式识别等未实测**；实际使用时应先在几页上验证。PDF 提取本身也从未证明数学正确或文本无误。
