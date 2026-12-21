# 从教材 PDF 到可交付课件

这份流程把“读懂教材”与“生成页面”分开：先得到可核对的原文，再规划读者任务、撰写并做自然度校订，最后构建、自动验收和人工复核。自然度校订不改变数学和来源，也不是自动验收的替代品。

## 1. 开始前

1. 确认你**有权处理**这份 PDF，并明确交付范围（个人复习、课堂讲义、不能公开分发等）。不要用本技能整本复制、公开传播受版权保护的教材。
2. 记下来源：书名、作者、版次、出版方、使用的 PDF 文件版本。页面会显示 `book.source_note` 与页脚的非官方声明，不能省略或写成“官方授权”。
3. 分清两种页码：
   - `pdf_pages`：PDF 的**物理页**，第 1 页就是文件第一页；`inspect_pdf.py` / `extract_pdf.py` 的页码都指它。
   - `printed_pages`：书上印出的页码（例如 “3-5”、“A-1”），没有可靠印页时可照实写 PDF 页范围，但不要两边填同一个假页码。
4. 准备 Python 3.10+、PyMuPDF；要预渲染公式还需 Node；要完整验收还需 Playwright 和 Chromium 内核。实际依赖见 [pdf-tools.md](pdf-tools.md) 和 [build.md](build.md)。

## 2. 抽检并提取 PDF

```powershell
python scripts/inspect_pdf.py path/to/book.pdf --json work/inspect.json --csv work/pages.csv
python scripts/extract_pdf.py path/to/book.pdf --out work/extracted --pages 1-24 --render-images
```

先看抽检结果再提取：

- `page_count`、是否有加密/需要密码、元数据和大纲异常。
- `likely_scanned_pages` 多不多。它们只有图片、没有文本层。文本层缺失不代表页面空白；`blank` 只说明没有文本也没有图片。
- 书签/目录与物理页的对应；没有大纲就根据目录页、页眉页脚建立映射。
- 是否含有需要 OCR 的页。无 tesseract 时提取会保留文本和图片但以退出码 2 报告未完成项；见 [pdf-tools.md](pdf-tools.md)。

提取后核对几页：标题、公式附近的字符、换行、图注与页脚是否完整。**把提取文本当作素材，不当作已经审校的正文。** 扫描 OCR 结果要逐页与页面图对照。

## 3. 规划单位与节

在写正文前，先产出一份单元计划（哪些单元、每节由谁讲、是否复习），再创建 JSON。不要边写边决定拆分，否则节覆盖与拆分连续性很容易返工。

| 单元 `kind` | 用途 | `sections` | 页面与 `part` 规则 |
| --- | --- | --- | --- |
| `section` | 单节一页的常规学习页 | 恰好 1 个 | 无 `part`/`parts`；单元级页码可省，但建议标注 |
| `merged` | 一节时间太短，或多节共享例题 | 至少 2 个 | 按 `sections` 顺序为每节各放一个 `kind:"part"` 块；无 `part`/`parts` |
| `split` | 一节内容太多，拆成连续多页 | 恰好 1 个 | 必须 `part` 从 1 到 `parts`，`parts >= 2`，且单元级 `printed_pages` 与 `pdf_pages` 必填；同一节的各拆分页必须使用相同 `parts`，把整节 `sections` 信息写得一致，并在 manifest 中相邻、按 1..N 连续排列 |
| `chapter-review` | 一章的章末综合复习 | 可选；若填则列出本章复习范围小节（只描述范围，不占用节覆盖） | 必须带 `chapter`；每章最多一个；不能出现 `no_exercises` 字段；必须有四个角色各至少一个：`knowledge-map`、`pitfalls`、`quiz`、`checklist` |

节划分与覆盖的硬规则：

- 一个单元内 `sections[].number` 不得重复；经过忽略大小写、去掉前导 `§` 后判断。`chapter-review` 的 `sections` 可以省略；填写时，其中列出的节应确实是本章某个非复习教学单元覆盖的节，否则会产生 `REVIEW_SECTION_UNKNOWN` 警告。
- **每个节只能由一个非复习单元（或一组完整 split）讲解。** 同一节被两个 `section`/`merged` 重复覆盖会直接构建失败；`chapter-review` 的 `sections` 只是复习范围，可以重复引用。
- 同一节的 split 单元不能插在别的单元之间，也不能缺第几部分；`sections` 中的 `title`、整节页码和 `no_exercises` 必须所有拆分页一致；每部分自己的页码范围写在**单元级** `printed_pages`/`pdf_pages`。
- 章信息（`chapter.id/label/title/review_required`）在同一章所有单元中必须一致；只有 `chapter-review` 可以带 `chapter` 的复习标志要求。没有章归属的单元可以存在，但 `chapter-review` 必须属于一章。
- 默认 `review_required` 为 `true`。若某章这样设置却没有章末复习单元，**构建失败**；只有明确确认暂不需要时用 `--allow-missing-review` 放行，它会留下警告。设置 `review_required: false` 才表示本来就不要求复习页。已提供复习页与 `review_required` 的值不冲突。
- 顺序：manifest 中单元顺序就是“上一页/下一页”的顺序；索引按章的首次出现分组，组内保持 manifest 顺序。为了让阅读顺序稳定，建议同一章的单元相邻，split 更是必须连续。更多字段见 [manifest-schema.md](manifest-schema.md)。

一个很短的规划表可以写成：

| id | kind | 章节 | 覆盖节 | 备注 |
| --- | --- | --- | --- | --- |
| `u1-1` | section | 第 1 章 | 1.1 | 单节 |
| `u1-2a`、`u1-2b` | split（part 1/2、2/2） | 第 1 章 | 1.2 | 两个单元相邻，整节 pages 一致 |
| `u1-review` | chapter-review | 第 1 章 | 1.1、1.2 | 四个 role 齐全 |
| `u2-1` | merged | 第 2 章 | 2.1、2.2 | 两个 `part` 块按节序 |

### 3.1 写正文前先记下读者任务与边界

这一步是编写笔记，不新增 manifest/单元字段。每个单元先写清：

```text
读者任务：学完本单元，能……
必须保留：关键术语/符号、成立条件、限定、页码与来源归属、用户指定用语
解释主线：从哪个已有对象或问题进入，需要说清哪一步
口吻：默认“清楚、克制的数学讲义”；用户另有要求时照记
```

- “读者任务”要能从本页内容核对，不能写成“提升数学素养”“全面掌握”；必须保留项另列，避免为了句子好听删掉条件。
- 解释主线只用本单元素材、推导或已核对来源。不要先想一个“现实场景/名人故事”再塞进题目；没有来源的细节不能为了导语补写。
- 不要把这三个笔记字段塞进 JSON。单元内容仍使用 [manifest-schema.md](manifest-schema.md) 的字段；具体规划问题见 [natural-writing.md](natural-writing.md) 第 3.1 节。

## 4. 写 manifest 与单元内容

先读 [manifest-schema.md](manifest-schema.md) 的字段表与最小示例，再读 [content-and-math.md](content-and-math.md) 的标记、HTML、图片与公式规则。

写作时建议：

1. **manifest 先定框架**：`schema: 1`、`book`、`output_dir`、`units` 列表。每个单元可在独立 JSON 中，便于分批写；也可内联为对象。相对路径一律相对当前 JSON 文件所在目录解析。
2. **每单元先写框架再写块**：先 `id/kind/number/title/file/chapter/sections/goals/blocks`，再填 `subtitle`、`lead`、页码与分钟数。`goals` 和 `blocks` 都必须非空。
3. **保留来源链**：原书的定义、定理、例题、证明在 `origin` 省略时会按原书处理，但**必须给 `printed_pages`**，定义/定理还要 `label`；编者写的例题、证明、拓展必须标 `"origin": "editor"`，且不能填原书页码。原文摘录、定义、定理不能标成编者内容。
4. **题组**：`check`（即时小检）、`exercise`（教材习题）、`quiz`（节末/章末自测）都要非空 `items`。`exercise` 每道题都必须给原题 `label`；`check`/`quiz` 的 `label` 可自动编号（如“小检 1”“自测 2”，章末自测前缀为“综合自测”），显式 label 会占用该前缀的计数。
5. **每题完整**：`prompt`、`answer` 必填；选择题给 2–26 个非空 `options`（实际正文通常是 4 个），其他题型不能给 options；`hint`、`tag`、`answer_source` 可选。`answer_source` 省略时：`check` 为“编者解析”，其余为“编者解答”；答案来源若来自原书，要以“原书”开头才会用原书样式。
6. **答案不是凑数**：写完整步骤与结果，计算题要能复算，证明题要补齐关键推理，判断题不能只写“对/错”。这是控制器的检查范围之外，必须人工复核。
7. 连续多处同主题想合在一起时，优先用一个 block 的位置集中呈现；不要为了绕过 schema 把整章 HTML 塞进一个 `body`。每个块的标题与内容都应可被目录/样式识别。

### 4.1 初稿后的自然度校订

初稿、题干、答案、提示、图表说明和编者注齐全并核对来源与数学之后，进入 [natural-writing.md](natural-writing.md) 的校订。建议顺序：

1. **先核对硬内容。** 答案与题干对应，条件与来源标记正确，公式与图形没有被文字编辑影响；未确认的数学或来源问题先记下，不拿文风改写掩盖。
2. **第一遍冷读标记。** 只标位置、类别（S1–S9）和候选，不边读边改。重点看空泛起手、空泛评价、机械排比、无效对比/格言、套语与重复总结、假亲切、格式喧宾夺主和术语漂移。
3. **第二遍确认后最小改写。** 先问候选删掉是否损失信息、是否承担真实逻辑或格式功能、是否属于原书逐字引文、所需细节是否已有出处；没有出处就保留诚实概括或退回作者提出问题。只删空话、合并重复或改成具体陈述，不添加新细节，不改限定、术语或来源。
4. **对读与复评。** 改了公式、条件、答案、例子或来源内容就重做数学/来源复核；逐项对读未丢失否定、范围、可能性、步骤和归属。按 10 分规则复评：无硬失败且 10 分才通过；1–3 分扣分做局部返改；初评 6 分以下、跨三个以上单元的无功能模板、两轮局部仍不过或硬失败则整体返工（硬失败先回上游）。
5. **全书合并后再查。** 确认同一开场、收尾、过渡、段落骨架或标注套话没有在三个以上单元无功能重复；固定系统标签和必要体例不算。通过后重新构建，再跑和最终文件对应的自动验收。任何后续文字修改都要重做受影响范围的校订，不能沿用旧结论。

## 5. 增量构建

不要等整本书写完才第一次构建。每完成 1–3 个单元就检查：

```powershell
python scripts/build_courseware.py path/to/manifest.json --strict
```

- 有 Node 时默认预渲染；没有 Node 时默认降级到 runtime 并提示。只在明确想固定模式时加 `--runtime-math` 或 `--node`；预渲染不可用时加 `--require-prerender` 会直接失败。
- `--strict` 把质量警告当作失败；失败时**不写入页面、报告或清单**。先在 error 中按单元文件与字段修正。
- 若失败来自你明确接受的情况（例如原书本节无习题），正确处理是加上 `no_exercises: true`，而不是去掉 `--strict`。缺章末复习只有在你知情时才用 `--allow-missing-review`；它与 `--strict` 同用仍会因警告失败。
- 构建成功后，页面在 manifest 的 `output_dir` 下（或命令行指定的目录）；报告和清单在 manifest 同目录。不要把这些路径混在一起。
- `--strict` 只处理结构和质量警告，不检查数学、来源或自然度；构建退出 0 不是自然度通过。

## 6. 验收与复核

```powershell
# 快速结构检查
python scripts/verify_html.py --manifest path/to/manifest.json --static-only

# 完整验收（本机演示实测约 4–6 分钟，生成截图）
python scripts/verify_html.py --manifest path/to/manifest.json
```

验收前确认：当前 manifest 与单元已经重新构建，manifest 同目录的 `build_report.json` 对应的是当前站点；不要拿旧报告去验证新文件。具体字段、退出码、选项与覆盖范围见 [verification.md](verification.md)，随后做 [manual-review.md](manual-review.md) 的数学、视觉与自然度复核。自动验收不给出自然度评分，也不核对“是否减少 AI 感”。

## 7. 更新与找回旧版本

- 修改任意单元或 manifest 后（包括自然度校订造成的文字修改），重新构建并重新运行验收。**不要手改生成的 HTML**，下一次构建会覆盖。
- 改了 `id`、`file` 或 `units` 列表后，旧页面不会自动删除，它们会被构建报告记为 `extra_html`；验证器不会审查这些多余 HTML。确认无用后手动删除，或把旧页面改名后自行归档。
- 如果站点与 manifest 不在同一目录，构建报告只保存输出目录的相对名称或目录名；验证时用 `--output-dir` 明确指定。
- 不要把教材原文、完整答案、报告或错误对象的绝对本地路径复制到对外文档里。分享时优先给生成的站点目录；若要公开，先处理版权与隐私。

## 8. 常见问题定位

| 现象 | 优先检查 |
| --- | --- |
| 构建报“未知字段” | 对照 [manifest-schema.md](manifest-schema.md)；schema 是严格白名单，别把笔记字段写进 JSON |
| 构建报页码要求/冲突 | 原书块必须有 `printed_pages`；unit `printed_pages` 与 `pdf_pages` 要么都有要么都没有（split 必须有）；editor 块不能带页码 |
| 构建报节覆盖重复 | 两个教学单元（split 组之外）用了同一节号；只能保留一个 owner |
| 构建报章末复习缺失 | 给该章加复习单元，或明确设 `review_required: false`；临时缺才用 `--allow-missing-review` |
| 构建警告导致 strict 失败 | 补 `check`/`quiz`/`exercise`；确认无习题时设 `no_exercises: true`；split 每部分都配齐并避免非末部分留 quiz |
| 没有 Node 时公式不显示 | 构建会降级 runtime；验收需在浏览器中运行脚本。若脚本被禁用，runtime 页面会显示 TeX 源，预渲染页面则能直接阅读 |
| 部分页面变了但验收看似通过 | 验证器只按 `build_report.json` 的页面清单审查并读取现有站点；重新构建并清掉旧页面，必要时重新验收 |
| 浏览器验收 missing Playwright | 安装 Playwright 及 Chromium；没有浏览器时只可把 `--static-only` 的结果当作结构检查 |
| 讲解空泛、每段都说“至关重要/让我们一起”、结构像模板 | 按 [natural-writing.md](natural-writing.md) 的硬门槛和 S1–S9 做两遍校订，先回规划/来源补实内容，不靠同义词替换 |
| 自然度复评不到 10 分或无法完成 | 按扣分级别局部返改或整体返工；保留未完成项，不在交付里写“已通过去 AI 感”；自动验收结果照常保留 |
