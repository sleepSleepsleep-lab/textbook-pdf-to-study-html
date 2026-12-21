# Manifest、单元与内容结构

所有文件都是严格字段白名单：**出现未知字段会构建失败**，拼写错误不会悄悄被忽略。本页依据构建器的 schema 与校验逻辑；工作流程见 [workflow.md](workflow.md)，公式、富 HTML 与图片规则见 [content-and-math.md](content-and-math.md)。字段类型、标记和长度规则不因文风改写而改变；作者文字的自然度校订见 [natural-writing.md](natural-writing.md)，规划笔记不能当作新字段塞进 JSON。

## 1. 文件组织

一个项目的典型结构：

```text
book/
  manifest.json
  units/
    u1-1.json
    u1-2a.json
    u1-2b.json
    u1-review.json
    assets/
      figure-1-1.svg
  site/                    # 构建输出：index.html + 各单元 HTML
  work/                    # PDF 抽检与提取结果（可选）
```

- `manifest.json` 与单元 JSON 都是 UTF-8 JSON；独立单元可以分批写。
- `units` 的元素可以是**相对 manifest 的 JSON 路径字符串**，也可以是直接内联的单元对象。一个项目里的路径与对象可以混用，但数组非空。
- manifest 中的 `output_dir` 相对 **manifest 所在目录**解析；命令行 `--output-dir` 若给相对路径，按**当前工作目录**解析。优先级与降级见 [build.md](build.md)。
- 单元 JSON 里的图片引用相对于**该单元 JSON 所在目录**解析；内联单元相对于 manifest 目录。图片必须在 JSON 目录或子目录内，不能越界。

## 2. Manifest 顶层

| 字段 | 必填 | 规则 |
| --- | --- | --- |
| `schema` | 是 | 必须为整数 `1`；布尔值、字符串 `"1"` 都会被拒绝 |
| `book` | 是 | 书籍元数据对象，见下表 |
| `output_dir` | 否 | 站点输出目录；省略时改用命令行 `--output-dir`；两处都没有会构建失败 |
| `units` | 是 | 非空数组；按数组顺序决定“上一页/下一页”的阅读顺序 |

未知顶层字段报错。

## 3. `book`

| 字段 | 必填 | 默认/类型 | 用途与内容限制 |
| --- | --- | --- | --- |
| `title` | 是 | 非空字符串 | 书名；纯文本（不解析 HTML/公式） |
| `short_title` | 否 | 默认 `title` | 顶栏、打开页面标题用的短名；纯文本 |
| `author` | 否 | 字符串 | 作者署名；纯文本 |
| `edition` | 否 | 字符串 | 版次；纯文本 |
| `language` | 否 | 默认 `zh-CN` | 语言标签，如 `zh-CN`、`en`，用于页面 `lang` |
| `usage_note` | 否 | 富 HTML+公式 | 总目录上的使用说明 |
| `source_note` | 是 | 富 HTML+公式 | 来源与权利说明；必须如实写来源，不能留空 |
| `notation` | 否 | 非空字符串数组 | 总目录上的记号说明；每项都是富 HTML+公式 |
| `macros` | 否 | 对象（字符串→TeX 字符串） | 传给 KaTeX 的自定义宏，如 `"\\R": "\\mathbb{R}"` |

注意：`title`、`short_title`、`author`、`edition` 这类元数据按纯文本加转义输出；`usage_note`、`source_note`、`notation` 才接受 HTML 与公式。不要用 HTML 伪造来源或授权声明。

## 4. 单元（unit）顶层

每个单元最终生成一个 HTML 文件；`id` 和 `file` 构成稳定标识。

| 字段 | 必填 | 规则 |
| --- | --- | --- |
| `id` | 是 | 不安全标识会被拒绝：以字母/数字/汉字开头，只含字母数字、下划线、点、连字符；全项目忽略大小写唯一 |
| `kind` | 是 | `section`、`merged`、`split`、`chapter-review` 之一 |
| `number` | 是 | 单元编号，如 `1.1`、`5.2（下）`、`复习 1`；全项目忽略大小写唯一；纯文本 |
| `title` | 是 | 单元标题；纯文本 |
| `file` | 否 | 默认 `<id>.html`；必须是安全的 `.html` 文件名，无空格、无路径；不能为 `index.html`；忽略大小写唯一 |
| `chapter` | 视 kind | 章节元数据对象；`chapter-review` **必须**有，其余可省略 |
| `sections` | 视 kind | 小节元数据数组；`section` 恰好 1 个，`split` 恰好 1 个，`merged` 至少 2 个；`chapter-review` 可选 |
| `printed_pages` | 视情况 | 本页的原书页码，字符串或正整数（如 `"3-5"`、`12`） |
| `pdf_pages` | 视情况 | 本页的 PDF 物理页码，格式同上 |
| `estimated_minutes` | 否 | 正整数，预计学习分钟数 |
| `subtitle` | 否 | 单元副标题；仅纯文本+公式（不接受 HTML 标签） |
| `goals` | 是 | 非空字符串数组；每条是学习目标，仅纯文本+公式 |
| `lead` | 否 | 编者导语；富 HTML+公式；拆分页的第 2 部分起建议写“承接回顾” |
| `blocks` | 是 | 非空数组，内容块见第 6 节 |
| `no_exercises` | 否 | 布尔值，默认 `false`；只在确认原小节没有习题时设 `true`，并禁止同时出现 `exercise` 块；`chapter-review` 单元里连这个字段都不能出现 |
| `part`、`parts` | 视 kind | 只有 `split` 可填且两者都必须填；正整数，`parts >= 2`，`1 <= part <= parts` |

单元级 `printed_pages` 与 `pdf_pages`：**`split` 两个都必填；其他 kind 要么都填，要么都省略**，不能只填一个。章节内的 `sections[]` 两个页码都必填。单元级页码表示这一页/这一部分覆盖的范围；`sections[]` 的页码表示完整小节的范围。

`number`、`title`、`id` 都要稳定：题目或答案一旦引用，不要在后续迭代随意改；否则原文/答案链接和旧片段会失效。

### 4.1 小节 `sections[]`

每个小节对象只允许四个字段：

| 字段 | 必填 | 规则 |
| --- | --- | --- |
| `number` | 是 | 小节号；去前导 `§` 后不能为空，单元内/跨覆盖检查时忽略大小写 |
| `title` | 是 | 小节标题；纯文本 |
| `printed_pages` | 是 | 原书页码范围，字符串或正整数 |
| `pdf_pages` | 是 | PDF 物理页码范围，字符串或正整数 |

`kind` 对应的数量限制见上。每一个未设 `no_exercises` 的教学小节都应安排学习页；同一节号只能由一个 `section`、一个 `merged` 或一组完整 `split` 负责。`chapter-review` 的 `sections` 只是“复习哪些节”的说明，不会重新占用覆盖。

### 4.2 章节 `chapter`

| 字段 | 必填 | 规则 |
| --- | --- | --- |
| `id` | 是 | 章节标识；同章所有单元必须相同 |
| `label` | 是 | 如“第 1 章”；同章一致 |
| `title` | 是 | 章标题；纯文本；同章一致 |
| `review_required` | 否 | 默认 `true`；同章一致。为 `true` 而 manifest 中无本章的 chapter-review 时构建失败 |

同一章的所有单元必须给出一致的 `id`、`label`、`title` 与 `review_required`。每章最多一个 `chapter-review`。没有 `chapter` 的单元会按首次出现归到无章组；这类组不能放 `chapter-review`。

索引按章的首次出现分组，组内保持 manifest 顺序。`chapter-review` 的四个必需角色见 6.2。

### 4.3 `split` 的整组约束

以下不是 UI 建议，而是构建直接检查的硬约束（不满足时失败）：

- 同一节号（必要时带章上下文）的拆分组必须有相同的 `parts`，且恰好包含 `part = 1..parts` 各一个。
- 组内单元必须在 manifest 中**相邻且按 part 升序**排列。
- 组内每个单元 `sections[0]` 的 `title`、整节 `printed_pages`/`pdf_pages` 必须相同；`no_exercises` 也必须一致。
- 每部分的自己的页码范围放单元级 `printed_pages`/`pdf_pages`，不要拿单元级页码改写整节信息。
- `sections` 只描述整节；拆分出的各部分不能再各填一个不同的小节。
- 质量警告（不是直接失败）：每个拆分部分都建议有 `check`；非最后一部分含 `quiz` 会警告；第 2 部分起缺 `lead` 会警告；最后一部分缺 `quiz`、整组缺习题会警告（见第 8 节）。

## 5. 各 kind 的必填形状

| kind | `chapter` | `sections` | 页码 | 额外必填 |
| --- | --- | --- | --- | --- |
| `section` | 可选 | 恰好 1 | 单元页码可省；若填须成对 | `goals`、`blocks` |
| `merged` | 可选 | ≥2 | 单元页码可省；若填须成对 | 每个 section 按顺序各有一个 `kind:"part"` 块 |
| `split` | 可选 | 恰好 1 | 单元级两个都必填 | `part`、`parts` |
| `chapter-review` | 必须 | 0 个或多个（可选） | 可省；若填须成对 | 四个 role 各至少一个（有 `quiz` 块、至少一个编者卡片等） |

章末复习的四个必需角色：`knowledge-map`、`pitfalls`、`quiz`、`checklist`。角色只能出现在 `chapter-review` 单元。`role: "quiz"` 必须放在 `kind: "quiz"` 块；其余三个角色只能放在 `note`、`warning`、`summary`、`custom` 之一，这些块会被渲染成编者性卡片。所有块都仍要有标题。

## 6. 内容块 `blocks[]`

### 6.1 允许的键

每个块必须给 `kind`（见 6.2）与 `title`（非空字符串，纯文本）。其余键如下；未知键报错。

| 键 | 哪些块可用 | 规则 |
| --- | --- | --- |
| `lead` | 所有块 | 可选的块前导语；富 HTML+公式；如果提供必须非空 |
| `body` | 所有块 | 富 HTML+公式；提供时必须非空。`text`、`source`、`note`、`definition`、`theorem`、`example`、`proof`、`warning`、`summary`、`custom`、`extension` **必须**有；`check`/`exercise`/`quiz`/`part` 可选 |
| `label` | 仅 BOX_KINDS：`source,definition,theorem,example,note,proof,warning,summary,custom,check,exercise,quiz` | 卡片标签或原书编号；纯文本，如“定理 2.1”。`definition` 与 `theorem` 必须有；其他卡片可省 |
| `printed_pages` | 所有块 | 原书页码；字符串或正整数。来源类块有更严格规则，见 6.3 |
| `pdf_pages` | 所有块 | PDF 物理页码；字符串或正整数 |
| `items` | 仅 `check`、`exercise`、`quiz` | 必须是非空数组，元素见第 7 节；其他块带 `items` 直接失败 |
| `section` | 所有块 | 可选（`part` 必填）；去前导 `§` 后必须属于本单元 `sections` 的节号；用于把块显式归属某节 |
| `role` | 仅 `chapter-review` 单元中的块 | `knowledge-map`、`pitfalls`、`quiz`、`checklist`；约束见 5、6.2 |
| `origin` | 仅 `source,definition,theorem,example,proof,extension` | `textbook` 或 `editor`；前五种的默认是 `textbook`；`extension` 必须显式给。其他块不得出现此键 |
| `source` | 仅 `extension` | 必填；非空字符串，描述来源；其他块带 `source` 报错 |

块在页面中按顺序得到稳定 id：第一个块 `b1`，第二个 `b2`，……；题目为 `bX-qY`。这些 id 不需要写在 JSON 里，改块顺序会改变它们。不要手写或复用 HTML 中的生成 id。

### 6.2 块类型（`kind`）

| kind | 用途 | 必填内容 |
| --- | --- | --- |
| `part` | 合并单元的节分组标题 | 只允许 `merged`；`section` 必填且合并单元必须按 `sections` 顺序每节一个 |
| `text` | 普通讲解、推导与说明 | `body` |
| `source` | 原书原文摘录 | `body`；`origin` 只能是 `textbook`；`printed_pages` 必填 |
| `note` | 编者解读、补充说明 | `body` |
| `definition` | 原书定义卡片 | `body`、`label`、`origin: textbook`（默认，可省略）、`printed_pages` |
| `theorem` | 原书定理卡片 | 同 `definition` |
| `example` | 例题 | `body`；`origin` 默认 `textbook`；原书例题要 `printed_pages`，编者例题必须显式 `editor` 且不带任何页码 |
| `proof` | 证明 | `body`；规则同 `example`（原书证明必须有原书页码；编者补证标 `editor` 且无页码） |
| `warning` | 易错提醒 | `body` |
| `summary` | 小结、要点 | `body` |
| `check` | 即时小检题组 | 非空 `items`；可有 `body` 作为题组说明 |
| `exercise` | 教材习题题组 | 非空 `items`；每个 item 的 `label` 必填（原题编号）；可有 `body` |
| `quiz` | 节末/章末自测题组 | 非空 `items`；可有 `body` |
| `custom` | 其他编者补充卡片 | `body` |
| `extension` | 默认收起的拓展内容 | `body`、`origin`、`source`；不渲染为普通 box，而是折叠块 |

一些容易忽略的细节：

- `source`、`definition`、`theorem` 只能是原书内容；编者写的内容请改用 `note`/`summary`/`custom`/`extension` 等。`source` 块显示为“原文摘录”，`definition`/`theorem` 显示为卡片标签。
- `example` / `proof` 可以是 `textbook` 或 `editor`。只有这两种（外加上面的原文/定义/定理以及 extension）允许 `origin`。
- `part` 不是卡片，不能给 `label`、`role`、`origin`、`source` 或 `items`；它的标题就是分组标题。
- `extension` 会默认收起；它有 `source` 字段用于显示来源名称，`body` 才是展开后的内容。原书拓展必须有 `printed_pages`。
- `lead` 与 `body` 可以同时出现；两者都是富 HTML+公式。对题组块，`body` 出现在题目列表之前。
- 对 `merged`，如果块设置 `section`，它必须匹配该单元的小节之一；未设置时，警告统计会把块归到它前面最近的 `part` 所代表的小节。为了评审清晰，建议重要题组显式标 `section`。
- 在 `chapter-review` 中，角色 `quiz` 必须是 `kind:"quiz"`，其余角色必须是 `note`、`warning`、`summary` 或 `custom` 之一；只给角色而不给相应 kind 会失败。

### 6.3 `origin` 与页码的硬规则

`origin` 是“原书内容 / 编者内容”的唯一结构化标记；页脚与卡片标签会据此显示，但页脚不会替你改正来源错误。

| 块类型 | 省略 `origin` | 允许的 `origin` | 页码规则 |
| --- | --- | --- | --- |
| `source`、`definition`、`theorem` | `textbook` | 仅 `textbook` | 必须有 `printed_pages`；`pdf_pages` 可给可不给 |
| `example`、`proof` | `textbook` | `textbook` 或 `editor` | `textbook` 必须有 `printed_pages`；`editor` 禁止 `printed_pages` 与 `pdf_pages` |
| `extension` | 无默认，**必填** | `textbook` 或 `editor` | `textbook` 必须有 `printed_pages`；`editor` 禁止两种页码；`source` 必填 |
| 其他块 | 不适用 | 禁止出现 `origin` | 普通块可自由给 `printed_pages`/`pdf_pages` 作为展示信息，也可省略；不要给编者性 `note`/`custom` 等硬加“原书”页码 |

`origin: "editor"` 的例题/证明可供你在正文里说明“改编自某页”，但不允许用 `printed_pages`/`pdf_pages` 伪装成原书原样内容；请把改编依据写进正文的 `body`。原书块请只展示你确实核对过的短段落，不要批量复制整章。

## 7. 题目 `items[]`

`items` 只出现在 `check`、`exercise`、`quiz` 块；数组必须非空。每个题目对象都必须是下表字段，未知字段报错。

| 字段 | 必填 | 规则 |
| --- | --- | --- |
| `type` | 是 | `choice`、`judge`、`fill`、`calc`、`proof`、`thinking` 之一，对应选择题/判断题/填空题/计算题/证明题/思考题 |
| `prompt` | 是 | 题干；非空富 HTML+公式 |
| `answer` | 是 | 答案与解析；非空富 HTML+公式；会放在可展开的“查看答案与解析”中 |
| `options` | 仅 `choice` | 必填，2–26 个非空字符串；只有选择题可以带。每项按纯文本+公式解析，不能用 HTML 标签 |
| `label` | `exercise` 必填；其他可选 | 原题编号或其他题号；纯文本。`check`/`quiz` 未给时由计数器生成“小检 N”“自测 N”（章末自测为“综合自测 N”）；显式编号也计入计数推进 |
| `hint` | 否 | 提示；富 HTML+公式 |
| `tag` | 否 | 题目标签（如“概念”“计算”）；纯文本 |
| `answer_source` | 否 | 答案来源；纯文本。省略时，`check` 默认“编者解析”，其余默认“编者解答”；内容以“原书”开头时页面使用原书样式 |

补充：

- 选择题的选项在解答中按 A、B、C…… 自动编号；不要在 `options` 文本里自己加 `A.`，否则会重复。
- `hint` 在题干后、答案前显示；不要用提示替代完整解答。
- `answer` 必须是非空 HTML；可以包含公式、分步列表、表格。证明题的 `type: "proof"` 不会替你验证推理。
- 一个题组里可以混合题型；`exercise` 的每道题都要有原书编号。对原书题目，若答案也是原书提供，用 `answer_source` 以“原书”开头注明；如果是你写的解答，使用默认值或“编者”开头。

## 8. 质量警告与 `--strict`

默认构建收集“质量警告”，仍可成功；`--strict` 会把任何警告当作失败，并在错误信息中列出。警告代码用于定位，修复后重新构建即可。主要警告（不是穷举所有内部诊断）：

| 代码 | 触发条件（大意） | 处理 |
| --- | --- | --- |
| `NO_CHECK` | `section`/`merged` 单元，或某个 `split` 部分没有 `check` 块 | 在关键概念后加即时小检 |
| `NO_QUIZ` | `section` 没有 `quiz`，或 `split` 最后一部分没有 `quiz` | 在节末/最后一部分加自测题组 |
| `MERGED_SECTION_WITHOUT_QUIZ` | `merged` 的某个 `section` 没有归属到它的 `quiz` | 在该 `part` 下或给 `quiz` 显式写 `section`，补题组 |
| `QUIZ_NO_CHOICE` / `QUIZ_FEW_CHOICES` / `QUIZ_TOO_MANY_CHOICES` | 某组自测的选择题数量为 0、1、或超过 4（章末复习不做“过多”上限警告） | 建议 2–4 道概念辨析型选择题；数量不是绝对对错 |
| `NO_EXERCISE` | `section`/`merged` 没有 `exercise`；或 `split` 全组都没有，且未设 `no_exercises` | 如果原书确有习题，补 `exercise`；确认没有才设 `no_exercises: true` |
| `SPLIT_LEAD_MISSING` | `split` 的第 2 部分起没有 `lead` | 写承接回顾，说明上一部分学了什么 |
| `SPLIT_NONFINAL_QUIZ` | 非最后的 `split` 部分含 `quiz` | 把完整自测移到最后一部分 |
| `REVIEW_SECTION_UNKNOWN` | `chapter-review` 的 `sections` 列出了本章非复习教学单元未覆盖的节 | 检查节号或删去该复习范围引用 |
| `CHAPTER_REVIEW_MISSING` | 章的 `review_required` 为 `true` 却没有复习单元，且用了 `--allow-missing-review` | 补复习页；该警告表示自动验收不能确认章末综合复习 |

未知字段、角色缺失、拆分不完整、页码搭配错误等属于**直接构建错误**，不会只作为警告列出；按构建器给出的字段路径修复。

`no_exercises: true` 只抑制“缺习题”警告；它不能掩盖 `exercise` 块与标志互相矛盾的问题，也不能用于 `chapter-review`。缺章末复习单元默认是**错误**而非警告；`--allow-missing-review` 才把它降为警告。`--strict` 会把这一警告（如果同时使用）和其他所有警告都当作失败。

## 9. 一个可通过 `--strict` 的最小示例

以下只演示字段结构，**不是完整教材**。把 manifest 与单元放在同一目录下的相对位置即可；`no_exercises: true` 表示确认本示例节“原书未设习题”。实际写书时用完整题组与章节复习。

`manifest.json`：

```json
{
  "schema": 1,
  "book": {
    "title": "线性代数入门（合成示例）",
    "short_title": "线性代数示例",
    "author": "合成作者",
    "edition": "教学示例版",
    "language": "zh-CN",
    "usage_note": "<p>仅用于演示技能的数据结构。</p>",
    "source_note": "<p>本示例为合成内容，不对应任何真实教材。</p>",
    "notation": ["$\\R$ 表示实数集。"],
    "macros": { "\\R": "\\mathbb{R}" }
  },
  "output_dir": "site",
  "units": ["units/u1-1.json"]
}
```

`units/u1-1.json`（不含 `chapter`；如需章末复习，给章节加 `chapter` 并在 manifest 中补 `chapter-review`）：

```json
{
  "id": "u1-1",
  "kind": "section",
  "number": "1.1",
  "title": "向量与线性组合",
  "file": "u1-1.html",
  "sections": [
    {
      "number": "1.1",
      "title": "向量与线性组合",
      "printed_pages": "3-5",
      "pdf_pages": "4-6"
    }
  ],
  "printed_pages": "3-5",
  "pdf_pages": "4-6",
  "estimated_minutes": 25,
  "subtitle": "从坐标到线性组合",
  "goals": ["能解释 $\\R^2$ 中两个向量的线性组合。", "能判断一个向量能否由给定向量组表示。"],
  "lead": "<p>先回顾平面向量，再进入矩阵语言。</p>",
  "no_exercises": true,
  "blocks": [
    {
      "kind": "text",
      "title": "引入",
      "body": "<p>给定向量 $u$ 与 $v$，形如 $a u + b v$ 的向量称为它们的线性组合。</p>"
    },
    {
      "kind": "check",
      "title": "即时小检",
      "items": [
        {
          "type": "choice",
          "prompt": "下列哪一项一定是 $u$ 与 $v$ 的线性组合？",
          "options": ["$u + v$", "只取 $u$ 的长度"],
          "answer": "A。取 $a=1, b=1$ 即得 $u+v$。"
        },
        {
          "type": "fill",
          "prompt": "若 $a=0, b=1$，则 $a u + b v = $ ____。",
          "answer": "$v$。"
        }
      ]
    },
    {
      "kind": "quiz",
      "title": "节末自测",
      "items": [
        {
          "type": "choice",
          "prompt": "若 $w = 2u - v$，则 $w$ 是 $u, v$ 的线性组合吗？",
          "options": ["是", "否"],
          "answer": "A。系数分别为 $2$ 与 $-1$。"
        },
        {
          "type": "choice",
          "prompt": "关于线性组合的系数，下列说法正确的是哪一项？",
          "options": ["只能取正整数", "可取任意实数"],
          "answer": "B。实数域上的线性组合允许任意实系数。"
        },
        {
          "type": "judge",
          "prompt": "线性组合的系数必须都是正数。",
          "answer": "错误。系数可以是任意实数。"
        }
      ]
    }
  ]
}
```

字段说明：

- `no_exercises` 在这里只是为了让最小示例不触发缺习题警告；实际不要为了消除警告而虚报它。示例若改设 `false`，应补 `exercise` 题组。
- `file` 可省略，默认会是 `u1-1.html`；显式写出便于核对链接。
- `check`/`quiz` 没给 `label`，构建会生成“小检 1/2”和“自测 1/2”。
- 如果加入 `chapter`，再按第 4.2 节在 manifest 中补章末复习；否则默认的 `review_required: true` 会因缺少复习页而阻止构建。
