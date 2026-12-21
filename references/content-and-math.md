# 内容标记、公式与图形

本页说明“哪些字段能写 HTML、哪里能写公式、图片怎么引用、怎样防止生成页面引用外部资源”。字段与块类型见 [manifest-schema.md](manifest-schema.md)；如何让这些作者文字更自然、避免模板化 AI 腔，见 [natural-writing.md](natural-writing.md)。表达校订不能改变字段类型、标记、公式或来源含义。

## 1. 字段按接受的内容分三类

| 字段 | 可接受内容 | 说明 |
| --- | --- | --- |
| `book.usage_note`、`book.source_note`、`book.notation[]` | 富 HTML + 公式 | 出现在总目录的说明区 |
| `unit.lead`、`block.lead`、`block.body`、`item.prompt`、`item.answer`、`item.hint` | 富 HTML + 公式 | 正文和题解的主体；`body`/`prompt`/`answer` 等必填规则见 schema |
| `book.title`、`book.short_title`、`book.author`、`book.edition`、`chapter.label/title`、`unit.id/number/title/file`、`sections[].number/title`、`block.title/label/source`、`item.label/tag/answer_source` | 纯文本 | 加转义后显示；不要写 HTML 标签，公式也不会排版 |
| `unit.subtitle`、`unit.goals[]`、`item.options[]` | 纯文本 + 公式 | 可以写 `$...$`/`$$...$$`，但 HTML 标签会被当文字转义；选项不能用 HTML 加粗或换行 |
| `printed_pages`、`pdf_pages`、`estimated_minutes`、`part`、`parts`、`origin`、`role`、`kind`、`type`、布尔标志 | 控制值 | 不是正文，不能塞入标记 |

这里的“富 HTML”指使用**能由构建器校验并通过的 HTML、SVG/MathML 子集**，不是 Markdown。不要直接粘贴 Markdown 的 `**加粗**`、列表短横线或围栏代码，它们会按普通字符显示。

## 2. 富 HTML 的写法

- 把内容放进块级的 `body`、`lead`，或总目录说明字段。常用结构是 `<p>`、`<ul>`、`<ol>`、`<li>`、`<blockquote>`、`<table>`、`<figure>`、`<figcaption>`、`<strong>`、`<em>`、`<code>`、`<pre>`、`<div>`、`<span>`。
- **标签要显式闭合且正确嵌套**：`<p>...</p>`、`<strong>...</strong>`；不能指望浏览器补 `</p>` 或 `</li>`。普通非空 HTML 元素不要写成 `<div/>`。注释会被丢弃；不要写 `<!DOCTYPE ...>` 或处理指令。
- 属性名和标签名要用可识别的常规名称；不要重复属性。常用的 `id`、`class` 可以用于富 HTML 内部结构，但不要与生成的控件 id 冲突（例如 `main-content`、`sidebar`、`fs-up`、`b1`）；生成器会做全页 id 唯一性检查。
- **不要在内容里放 `<h1>`。** 每个页面由模板生成恰好一个 `<h1>`；作者的标题从 `<h2>` 开始。整体结构检查会拒绝多个 `<h1>`。
- 不要为正文中的 `details` 取与生成器相同的 `class="sol"`；题解由题组和 `items` 生成。作者自己写的普通 `<details><summary>...</summary>...</details>` 用来放备注可以，但它不受“展开全部答案”控制。
- 禁止的 HTML 标签（出现即构建失败）包括：

  - `html`、`head`、`body`、`meta`、`base`、`link`、`style`、`script`；
  - `iframe`、`frame`、`frameset`、`noframes`、`portal`、`fencedframe`、`object`、`embed`、`applet`、`param`、`bgsound`；
  - 表单控件：`form`、`input`、`button`、`select`、`option`、`optgroup`、`textarea`、`fieldset`、`datalist`、`output`、`keygen`；
  - 媒体/图像元素：`video`、`audio`、`source`、`track`、`picture`、`canvas`、`map`、`area`；
  - `template`、`noscript`、`plaintext`、`xmp`、`listing`、`noembed`；
  - SVG 的 `image`、`feImage`、`foreignObject`、动画 `animate*`、`set`、`discard`；事件/处理 `handler`、`listener`。

- 禁止以 `on` 开头的事件属性（如 `onclick`、`onerror`）。也禁止 `srcset`、`imagesrcset`、`poster`、`background`、`ping`、`lowsrc`、`dynsrc`、`longdesc`、`manifest`、`profile`、`icon`、`codebase`、`archive`、`classid`、`data`、`action`、`formaction`、`form`、`http-equiv`、`srcdoc`、`allow`、`allowfullscreen`、`ismap` 等属性。
- `href` 只允许出现在链接上；非 `<a>` 的 `href` 只能是本页锚点。`src` 只允许用于 `<img>`。**不能**通过作者 HTML 引入外部脚本、样式、图片、字体、媒体或 iframe。
- 这不是一个面向任意外部网页的通用净化器。只应粘贴**你自己编写或已经核对**的 HTML；不要把未经审阅的来源整段搬进来。

### 2.1 链接

`<a href="...">` 允许：

- 外部 `https://...`、`http://...` 或 `mailto:...` 链接；
- 指向本页或其它生成页面的相对 HTML 链接，例如 `href="index.html"`、`href="u1-2b-matrix.html"`；
- 本页片段，例如 `href="#anchor"`。

不允许协议相对地址（`//...`）、本地绝对路径、反斜杠、空白或控制字符，也不允许 `javascript:` 等其它协议；本地链接不能带查询参数。构建器会检查相对链接确实指向本次生成的页面，并检查片段是否存在。链接只是普通超链接，页面打开时不会预取目标。

## 3. 公式

### 3.1 定界符与字面美元

- 行内公式：`$...$`；行间公式：`$$...$$`。
- **只有美元符号是定界符。** 不支持 `\( ... \)` 或 `\[ ... \]` 作为外部定界符（它们只能作为 TeX 内容的一部分）。
- 公式必须在**同一个文本节点内**闭合，不能跨 HTML 标签：`<strong>$x</strong>$` 不合格，`<strong>$x$</strong>` 合格。
- 空公式（如 `$$ $$`、`$ $`）和未闭合定界符会直接构建失败。
- 不在公式中却要显示美元符号时，写 `\$`。在 JSON 字符串里反斜杠还要再转义一次，所以实际 JSON 写 `\\$`。例如 JSON 中的 `"价格是 \\$12，且 $x>0$。"`，页面最终显示“价格是 $12，且”加上排版的 `x>0`。
- 字面美元与公式不要混在一起猜：`$x$ 与 \$5` 可以；不要在公式里用普通 `$` 结束/开始而让计数错位。
- 行间公式建议作为块级内容单独写（例如在 `<div>` 内或段落之间），不要嵌在 `<p>`、`<span>` 或表格单元格内制造不合法的块嵌套。临时的多行 TeX 可以用 `\begin{aligned}...\end{aligned}` 或 `\begin{pmatrix}...\end{pmatrix}`，但请确保括号和 `\\` 在 JSON 中正确转义。
- 公式不会在属性、标题、标签、`source`、`tag` 中扫描；这些字段按纯文本处理。需要在标题里显示数学式时，用文字描述或把公式放在紧随其后的正文中。

### 3.2 公式扫描会忽略的区域

扫描器不会解析下列区域的 `$`：`script`、`style`、`pre`、`code`、`textarea`、`option`、`noscript`、`svg`、`math`、`title`。因此：

- 在 `<pre>` 或 `<code>` 中放一段带 `$x$` 的源代码/TeX 示例，会原样显示，不会被排版。
- 作者不能写入 `script`/`style` 等禁止标签；但 `<pre>`、`<code>` 和 SVG 的 `<title>` 可用。**SVG 里的数学式不会由页面 KaTeX 排版**；若要在图旁显示公式，请把公式放在图外的正文里。
- 不要在 `<code>` 里写你要排版的公式然后期望它变成数学式。

### 3.3 预渲染与运行时渲染

- **预渲染（prerender）**：构建时由 Node 调用随技能携带的 KaTeX 0.16.11，把每个唯一公式排成 HTML 后写入页面。相同 `tex` 且同为行内/行间的公式复用结果。页面运行时不再加载 KaTeX 脚本；停用 JavaScript 也显示排版好的公式。
- **运行时（runtime）**：页面保留 `$...$`/`$$...$$` 源文本，内嵌 KaTeX 与 auto-render；浏览器加载后扫描正文并排版。停用 JavaScript 时公式显示为 TeX 源文本。用户手动写 `\$` 在页面加载后显示为普通美元；不要把真正的公式迁就成文本。
- 预渲染会检查 KaTeX 版本并校验每个公式；无法排版、版本不符或 Node 探测失败等会按构建错误或探测提示处理（模式选择见 [build.md](build.md)）。运行时模式的初始 HTML 没有预渲染公式，**必须完成真实浏览器验收**，不能只做静态检查。
- 两种模式都不能证明公式的数学含义正确；它们只证明定界与排版是否成功。

### 3.4 自定义宏

在 manifest 中定义一次，全书页面可用：

```json
"book": {
  "macros": {
    "\\R": "\\mathbb{R}",
    "\\N": "\\mathbb{N}"
  }
}
```

正文写 `$\R^n$`。规则：

- 键必须以反斜杠开头、没有空白，是命令名；JSON 中写双反斜杠。
- 值是 TeX 字符串，会交给 KaTeX。不要覆盖 `\frac`、`\sum`、`\text` 等标准命令，除非你明确知道全部影响。
- 宏只替换公式里的命令；普通文本里的 `\R` 不会自动替换。
- 如果使用运行时渲染，宏表也会内嵌到页面脚本，并在页面加载时传给 auto-render。

## 4. 图片

### 4.1 本地文件引用

使用作者 HTML 的 `<img>` 时必须：

- 恰好一个 `src` 和**非空 `alt`**；
- `src` 是指向 JSON 目录内图片文件的相对路径，不能是绝对路径、协议 URL、查询串或片段，不能带反斜杠。文件名有空格就做 URL 编码（`%20`）；
- 文件扩展名是 `.svg`、`.png`、`.jpg`、`.jpeg`、`.webp` 或 `.gif`，且文件必须存在、是普通文件；
- 图片不越出 JSON 所在目录（`..` 越界会被拒绝）。

```json
"body": "<figure><img src=\"assets/vector-grid.svg\" alt=\"以 u、v 为邻边的平行四边形，标出 u+v 对角线\"><figcaption>图 1-1：线性组合的几何意义（合成示例）</figcaption></figure>"
```

- `.svg` 必须是合法 XML、带 SVG 命名空间；拒绝 DOCTYPE、实体声明、XML stylesheet、脚本、事件属性、外部资源、危险元素，样式引用也受下文的 CSS URL 限制。SVG 内的安全性不能替代图的几何正确性。
- 位图会校验文件签名（防止把别的文件改后缀）；不要放无法在浏览器中解码的图。
- 构建时图片会被转为 `data:` 图片并内嵌到每个引用它的页面。**站点目录不会复制 `assets/`**，单页复制后图片仍可用。
- 图像尽量给出清晰的 `alt`；图注用 `<figcaption>`。装饰性重复内容可以在正文旁说明，但 `<img>` 的 `alt` 仍必须存在。

也可以直接使用 `data:image/svg+xml`、`data:image/png`、`data:image/jpeg`、`data:image/webp`、`data:image/gif` 形式的图片数据（base64 或百分号编码均可，参数只允许 base64/charset）。但优先使用 `assets/` 下的文件：便于复用、复核与降低正文体积。不要引用网络图片或 `data:text/html`。

### 4.2 SVG 图示

优先把图存成独立 `.svg`，用 `<img>` 引用，而不是把大段 SVG 内联到 `body`。绘图时：

- 在根 `<svg>` 上设置 `viewBox`，并可给出合理的 `width`/`height`；页面会让图随容器缩放，`viewBox` 缺失时容易出现裁切或无法缩放。
- 用 `<title>` 和 `<desc>` 提供图的名称与解释，并在 `<img>` 提供 `alt`。不要只依赖颜色来传达关键信息；用线型、标记或直接标注补充。
- 点、线、曲线的坐标是图的一部分，必须由你按语义**手工核算**。自动校验只检查 SVG 结构和资源安全，不验证坐标是否画出了正确的几何体。
- 箭头、标记与渐变如果引用 `url(#id)`，`id` 必须在该 SVG 内部存在；不要引用其它文件或外部 URL。避免 `<foreignObject>`、`<image>`、动画与脚本；这些都会被拒绝或不适合离线学习页。
- 图中文字不要覆盖坐标轴、箭头或其他标签。自动检查启发式地发现部分边距/碰撞风险时，仍需查看截图并结合实际坐标修正。

## 5. 内联样式、CSS 与 SVG 属性

`style` 属性与 SVG 的 `style`、`fill`、`stroke`、`filter`、`clip-path`、`mask`、`marker*`、`cursor`、`color-profile` 等会经过 CSS URL 检查：

- 不能含反斜杠转义或不安全控制字符；会先移除注释再做检查。
- 禁止 `@import`、`expression()`、`image-set()`、`cross-fade()`、`image()`、`src()`、`element()`、`-moz-binding` 等结构，以及 `javascript:`、`vbscript:`、`behavior:` 等协议。
- `url(...)` 只允许本 SVG/文档内的 `#片段` 或 `data:image/...` 图片。不能引用外部或相对文件，也不能用空 URL。
- 不能写 `<style>` 标签或引入外部样式表；课件样式由技能资产内嵌。

推荐只给图示做少量内联样式（填色、描边、虚线、布局）。不要用 CSS 做整个页面的重排；页面字号的交互由内置样式统一控制，响应式断点与打印样式由技能资产负责。

## 6. 原书引用与内容标注

- **原书块**（`source`、`definition`、`theorem`，以及未标 `editor` 的 `example`/`proof`、标 `textbook` 的 `extension`）必须带 `printed_pages`。`definition`/`theorem` 还要有 `label`；页面上会显示“原书例题/原书证明/原文”等标签。
- **编者内容**：编者例题/补证/拓展必须显式 `origin: "editor"`，且不能写 `printed_pages` 或 `pdf_pages`；在正文中说明改编依据、页码线索或独立推导来源即可。普通 `note`/`warning`/`summary`/`custom` 不需要 `origin`，页面已经用“编者解读/编者补充”的视觉标记区分。
- **答案来源**：`answer_source` 省略时默认“编者解析”（小检）或“编者解答”（其他题组）；如果解答直接来自原书且你已核对，写明以“原书”开头，例如“原书答案与解析”。不要给编者的解答贴上“原书答案”。
- **篇幅**：只摘录必要的短段、关键定义/定理与例题，并标注来源。不要通过结构化写作把整章逐字搬进 HTML。引用比例应符合你获得的授权、所在机构的规则与适用法律。
- **图**：若图是从原书扫描或重绘，在 `figcaption` 或附近说明来源；重绘不同于原书效果时也要说明。页脚会自动说明这是非官方学习资料，但不会修正你的来源声明。
- **准确性**：原书也可能有印刷错误，PDF 文本提取更可能错。怀疑错误时，保留原文并在编者注中说明你的理解和依据，不要悄悄改写成“原书定理”。

## 7. 自然表达与字段级处理

自然表达只作用于作者自己写下的文字，并服从字段类型与来源规则。完整流程、S1–S9、清单和正反例见 [natural-writing.md](natural-writing.md)；这里只说明各类字段落笔时的落点。

- **学习目标 `goals`、副标题 `subtitle`**：目标写可观察的动作，如能判断、能写出、能完成；不写“深刻理解”“全面提升素养”。`subtitle` 点出本页主题或视角，不写口号；两者仍只能使用纯文本+公式，不塞 HTML 标签。
- **使用说明、来源说明、记号 `usage_note`/`source_note`/`notation`**：给读者真正需要的范围、来源、操作或记号信息；不为显得自然添加故事、权威口气或未获授权的版本声明。来源和非官方性质只说实际事实。
- **单元导语 `lead`、正文 `body`、块 `lead`**：直接从实际概念、问题、条件或前一页的结论进入；不用“让我们一起走进”“本文将深入探讨”。解释每一步为什么成立，只引用手上有的例子或推导；不加无来源的课堂观察、学生反应或应用效果。列表只用于真实步骤与并列项。
- **题干 `prompt`、选项 `options`**：题干给条件、对象和要求，不塞无关“科技背景”、空泛重要性或鼓动语；选项保持同一术语和同一限定。改写题干不得改变条件、选项数量、题型约束或题目要求。
- **答案、解析、提示 `answer`/`hint`**：先给可复算的步骤和结论，再给必要说明；不用“本题考查”“解题的关键在于”起手，不为套路强分“第一步、第二步、第三步”。必要的分类或操作顺序可以保留。提示不是空泛鼓励，也不复制完整答案。
- **题组标签、块标题与注 `title`/`label`/`source`/`tag`**：用可直接定位内容的名称；“难区别详解”“终极方法”这类宣传词不提供信息。`source` 与标签按来源规则填写，不为读起来顺口改写归属。
- **图解文字 `alt`、`figcaption` 与 SVG `title`/`desc`**：说明图中实际对象和关系，不写“图 1”“示意图”这类无信息说明，也不写图上看不出的结论或来源。改写后仍必须与图的坐标、标记、图注和正文一致；几何核对见 [manual-review.md](manual-review.md)。
- **编者补充、提示、注释**：页面已有“编者”视觉标记，不必每句再写“编者按”；直接说明补了哪个条件、修了哪一步或为何给此提示，不自我表扬。若文字实际来自原书，必须按来源标为原书；编者改写不得借文风之便套上原书标签。

一条通用判断：如果为了“自然”必须新增一个事实、故事、数字、学生反应、出处或数学步骤，停止改写并回来源/规划；如果为了“去 AI 感”要改公式源码、术语、否定、限定、选项或来源字段，也停止。字段仍以 [manifest-schema.md](manifest-schema.md) 为准，本页不新增字段。

## 8. 最重要的自检

- [ ] JSON 字符串中的反斜杠已正确转义；宏与公式没有因为 JSON 转义而丢失。
- [ ] `$` 在当前文本节点内成对；字面美元用了 `\$`（JSON 中 `\\$`）；没有跨标签公式。
- [ ] 富 HTML 标签显式闭合；没有 `<h1>`、没有禁止标签/属性/事件。
- [ ] 所有图片都有非空 `alt`、相对路径存在、扩展名正确、不越界；SVG 有 `viewBox` 与 `<title>`/`<desc>`（至少作图复核）。
- [ ] 原书与编者内容标记准确；原书块有正确原书页码，编者块没有原书页码；答案来源不冒充原书。
- [ ] 作者文字已按 [natural-writing.md](natural-writing.md) 做自然度校订；没有靠新增细节、编造课堂反应、删掉条件/限定、改公式或改来源标记来“降低 AI 感”。
- [ ] 题干、解析、提示和图注读起来自然；没有无关背景、固定“本题考查”开头、凑数排比、空泛评价或重复总结；改写后数学内容与来源复核仍通过。
- [ ] 内容不是以“HTML 能显示”为由塞入一整个无法审阅的大块；重要步骤有可核对的推导。
- [ ] 数学与图示的最终正确性按 [manual-review.md](manual-review.md) 逐项复核。
