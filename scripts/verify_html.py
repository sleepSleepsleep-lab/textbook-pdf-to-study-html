#!/usr/bin/env python3
"""独立验收本技能构建的离线 HTML 学习课件。

功能：
- 对照 manifest、build_report.json 与生成页面做独立静态审计；
- 在真实 Chromium 内核中检查五种视口、字号、抽屉、答案展开、无 JS 与单页复制。

不修改 PDF、不修改站点 HTML、不重新构建站点。报告、CSV 与截图不得写入站点目录。
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import os
import re
import shutil
import sys
import tempfile
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import unquote, urlsplit

TOOL_NAME = "textbook-pdf-to-study-html"
TOOL_VERSION = "0.1.0"

VIEWPORTS: tuple[tuple[str, int, int], ...] = (
    ("1440x900", 1440, 900),
    ("1024x768", 1024, 768),
    ("768x1024", 768, 1024),
    ("390x844", 390, 844),
    ("360x720", 360, 720),
)
SCREENSHOT_VIEWPORTS = frozenset({"1440x900", "390x844"})
MOBILE_WIDTHS = frozenset({390, 360})
NOJS_VIEWPORTS = frozenset({"1440x900", "390x844"})
NARROW_MAX_WIDTH = 1120
DEFAULT_FONT_SIZE = 17
FONT_KEY = "textbook-study-font-size"
FS_ANNOUNCER_MAX_HINTS = ("最大", "40")
FS_ANNOUNCER_MIN_HINTS = ("最小", "14")

NAV_TIMEOUT_MS = 30000
ACTION_TIMEOUT_MS = 10000
RUNTIME_MATH_WAIT_MS = 10000
DRAWER_ANIMATION_WAIT_MS = 350

_UNSAFE_TAGS = frozenset(
    """
    animate animatecolor animatemotion animatetransform applet area audio
    base basefont bgsound canvas command datalist discard embed feimage
    fencedframe fieldset foreignobject form frame frameset handler iframe
    input isindex keygen link listener map noembed noframes object optgroup
    option output param picture plaintext portal select set source template
    textarea track video xmp listing
    """.split()
)
# ``image`` is intentionally NOT unsafe: SVG illustrations may carry a local
# data:image href, which the href checks below allow.
_UNSAFE_ATTRS = frozenset(
    """
    srcset imagesrcset poster background ping lowsrc dynsrc longdesc manifest
    profile icon codebase archive classid data action formaction form
    http-equiv srcdoc allow allowfullscreen ismap contenteditable
    """.split()
)
_REQUIRED_CORE_IDS = ("main-content", "fs-up", "fs-down", "fs-reset", "fs-announcer")
_REQUIRED_UNIT_IDS = ("sidebar", "nav-toggle", "nav-close", "nav-backdrop")
_IMG_SRC_PREFIX_RE = re.compile(
    r"^data:image/(?:png|jpeg|webp|gif|svg\+xml);base64,", re.I
)
_CSS_URL_RE = re.compile(r"url\(\s*(['\"]?)(.*?)\1\s*\)", re.I | re.S)
_CSS_IMPORT_RE = re.compile(r"@import\b", re.I)
_CSS_UNSAFE_RES = (
    (re.compile(r"expression\s*\(", re.I), "expression()"),
    (re.compile(r"-moz-binding", re.I), "-moz-binding"),
    (re.compile(r"(?<![-\w])behavior\s*:", re.I), "behavior:"),
)
_ABS_PATH_RE = re.compile(
    r"(?i)(?:[A-Za-z]:[\\/]|file:///|"
    r"(?<![\w:])/(?:Program Files|Users|home|tmp|var|private|mnt|opt|Windows)/)"
    r"[^\r\n'\"<>|]*"
)
_BASE64_RE = re.compile(r"(?i)(base64,)[A-Za-z0-9+/=]+")
_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
_DRIVE_RE = re.compile(r"^[A-Za-z]:")


class ToolError(Exception):
    """无法开始或完成验证的环境/输入问题（退出码 2）。"""

    def __init__(self, message: str, code: int = 2) -> None:
        super().__init__(message)
        self.code = code


class BrowserUnavailable(Exception):
    """Playwright 不可导入或 Chromium 内核浏览器无法启动（退出码 2）。"""


def _clip(text: str, limit: int = 300) -> str:
    if len(text) <= limit:
        return text
    if limit <= 1:
        return text[:limit]
    return text[: limit - 1] + "…"


def _sanitize_text(value: Any, limit: int = 300) -> str:
    text = str(value)
    text = re.sub(r"\s+", " ", text).strip()
    text = _ABS_PATH_RE.sub("<path>", text)
    text = _BASE64_RE.sub(r"\1<redacted>", text)
    return _clip(text, limit)


def _display_path(path: Path, base: Path) -> str:
    try:
        return path.resolve().relative_to(base.resolve()).as_posix()
    except ValueError:
        try:
            return Path(os.path.relpath(path.resolve(), base.resolve())).as_posix()
        except ValueError:
            return path.name


def _is_within(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def _safe_rel(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise ToolError(f"{label} 必须是非空相对路径")
    if len(value) > 240 or "\x00" in value or "\\" in value:
        raise ToolError(f"{label} 含非法字符")
    if value.startswith("/") or _DRIVE_RE.match(value) or value.startswith("//"):
        raise ToolError(f"{label} 必须是相对路径")
    parts = value.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ToolError(f"{label} 含空段或点段")
    if ":" in value:
        raise ToolError(f"{label} 含冒号")
    return value


def _read_json_object(path: Path, label: str) -> dict[str, Any]:
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        raise ToolError(f"找不到{label}：{path}") from None
    except OSError as exc:
        raise ToolError(f"无法读取{label}：{exc}") from exc
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ToolError(f"{label}不是合法 JSON（第 {exc.lineno} 行）：{path}") from exc
    if not isinstance(data, dict):
        raise ToolError(f"{label}顶层必须是 JSON 对象：{path}")
    return data


@dataclass
class _Config:
    manifest_path: Path
    manifest_dir: Path
    manifest: dict[str, Any]
    report_path: Path
    report: dict[str, Any]
    index_file: str
    pages: list[dict[str, Any]]
    output_dir: Path
    mode: str
    language: str | None
    out_path: Path
    csv_path: Path
    screenshots_dir: Path
    static_only: bool
    skip_screenshots: bool
    explicit_browser: Path | None


def _load_config(args: argparse.Namespace) -> _Config:
    manifest_path = args.manifest.expanduser().resolve()
    if not manifest_path.is_file():
        raise ToolError(f"找不到 manifest 文件：{manifest_path}")
    manifest_dir = manifest_path.parent
    manifest = _read_json_object(manifest_path, "manifest 文件")
    report_path = manifest_dir / "build_report.json"
    report = _read_json_object(report_path, "构建报告")
    if report.get("tool") != TOOL_NAME:
        raise ToolError("build_report.json 不是本技能生成的构建报告")
    reported_manifest = report.get("manifest")
    if (
        not isinstance(reported_manifest, str)
        or not reported_manifest.strip()
        or Path(reported_manifest).name != manifest_path.name
    ):
        raise ToolError("build_report.json 记录的 manifest 与 --manifest 不一致，请重新构建或使用正确的报告")

    book = manifest.get("book")
    language: str | None = None
    if isinstance(book, dict) and isinstance(book.get("language"), str) and book["language"].strip():
        language = book["language"].strip()
    if language is None:
        raise ToolError("manifest 缺少非空的 book.language，无法审计 <html lang>")
    extra_html = report.get("extra_html", [])
    if extra_html is not None and not isinstance(extra_html, list):
        raise ToolError("build_report.json 的 extra_html 必须是数组")

    if args.output_dir is not None:
        output_dir = args.output_dir.expanduser().resolve()
    else:
        out_info = report.get("output_dir")
        output_value: Any = None
        if isinstance(out_info, dict):
            output_value = out_info.get("path")
        if not output_value:
            output_value = manifest.get("output_dir")
        if not isinstance(output_value, str) or not output_value.strip():
            raise ToolError("无法确定输出目录：构建报告与 manifest 都缺少 output_dir")
        candidate = Path(output_value).expanduser()
        output_dir = (candidate if candidate.is_absolute() else manifest_dir / candidate).resolve()
    if not output_dir.is_dir():
        raise ToolError(f"站点输出目录不存在或不是目录：{output_dir}")

    math = report.get("math")
    if not isinstance(math, dict):
        raise ToolError("build_report.json 缺少 math 信息")
    mode = math.get("mode")
    if mode not in ("prerender", "runtime"):
        raise ToolError("build_report.json 的 math.mode 必须是 prerender 或 runtime")
    math_pages = math.get("pages")
    if not isinstance(math_pages, list) or not math_pages:
        raise ToolError("build_report.json 的 math.pages 缺失或为空")

    index_info = report.get("index")
    if not isinstance(index_info, dict):
        raise ToolError("build_report.json 缺少 index 信息")
    index_file = _safe_rel(index_info.get("file"), "index.file")

    units = report.get("units")
    if not isinstance(units, list):
        raise ToolError("build_report.json 缺少 units 数组")
    unit_files: list[str] = []
    seen_units: set[str] = set()
    for idx, unit in enumerate(units, 1):
        if not isinstance(unit, dict):
            raise ToolError(f"build_report.json 的第 {idx} 个 unit 不是对象")
        file_name = _safe_rel(unit.get("file"), f"units[{idx - 1}].file")
        if file_name == index_file:
            raise ToolError("build_report.json 的 units 与索引页使用了同一文件")
        if file_name in seen_units:
            raise ToolError(f"build_report.json 的 units 含重复页面 {file_name}")
        seen_units.add(file_name)
        unit_files.append(file_name)

    pages_by_file: dict[str, dict[str, Any]] = {}
    for idx, item in enumerate(math_pages):
        if not isinstance(item, dict):
            raise ToolError(f"math.pages[{idx}] 不是对象")
        file_name = _safe_rel(item.get("file"), f"math.pages[{idx}].file")
        if not file_name.endswith(".html"):
            raise ToolError(f"math.pages 含非 HTML 页面：{file_name}")
        if file_name in pages_by_file:
            raise ToolError(f"math.pages 含重复页面：{file_name}")
        occurrences = item.get("occurrences")
        has_math = item.get("has_math")
        if not isinstance(occurrences, int) or isinstance(occurrences, bool) or occurrences < 0:
            raise ToolError(f"math.pages 的 occurrences 无效：{file_name}")
        if not isinstance(has_math, bool):
            raise ToolError(f"math.pages 的 has_math 无效：{file_name}")
        if has_math != (occurrences > 0):
            raise ToolError(f"math.pages 的 has_math 与 occurrences 不一致：{file_name}")
        pages_by_file[file_name] = {
            "file": file_name,
            "occurrences": occurrences,
            "has_math": has_math,
        }
    if set(pages_by_file) != set([index_file, *unit_files]):
        raise ToolError("math.pages 的页面清单与 build_report 的 index/units 不一致")
    if index_file not in pages_by_file:
        raise ToolError("math.pages 未包含索引页")
    if not index_file.endswith(".html"):
        raise ToolError("索引页不是 HTML 文件")
    for unit_file in unit_files:
        if not unit_file.endswith(".html"):
            raise ToolError(f"单元页面不是 HTML 文件：{unit_file}")

    # Preserve the report's page order but put the index first for deterministic evidence.
    ordered_files = [index_file] + [item["file"] for item in math_pages if item["file"] != index_file]
    pages: list[dict[str, Any]] = []
    for file_name in ordered_files:
        entry = pages_by_file[file_name]
        pages.append(
            {
                "file": file_name,
                "occurrences": entry["occurrences"],
                "has_math": entry["has_math"],
                "is_index": file_name == index_file,
            }
        )

    if args.out is not None:
        out_path = args.out.expanduser().resolve()
    else:
        out_path = (manifest_dir / "verify_report.json").resolve()
    if args.csv is not None:
        csv_path = args.csv.expanduser().resolve()
    else:
        csv_path = out_path.with_suffix(".csv")
    if args.screenshots is not None:
        screenshots_dir = args.screenshots.expanduser().resolve()
    else:
        screenshots_dir = (manifest_dir / "verify_evidence" / "screenshots").resolve()
    if out_path == csv_path:
        raise ToolError("--out 与 --csv 不能是同一个文件")
    for label, target in (("验证报告", out_path), ("验证 CSV", csv_path)):
        if target in (manifest_path, report_path):
            raise ToolError(f"{label}不能覆盖 manifest 或 build_report.json")
        if target.exists() and target.is_dir():
            raise ToolError(f"{label}目标是目录：{target}")
        if _is_within(target, output_dir):
            raise ToolError(f"{label}不得写入生成的站点目录；请用 --out/--csv 指定站点目录之外的位置")
    if static_only_mode(args):
        pass
    else:
        if screenshots_dir.exists() and not screenshots_dir.is_dir():
            raise ToolError(f"截图目标已存在且不是目录：{screenshots_dir}")
        if _is_within(screenshots_dir, output_dir):
            raise ToolError("截图目录不得位于生成的站点目录内；请用 --screenshots 指定其他位置")
    if args.browser is not None:
        explicit_browser = args.browser.expanduser().resolve()
        if not explicit_browser.is_file():
            raise ToolError(f"--browser 指定的可执行文件不存在：{explicit_browser}")
    else:
        explicit_browser = None

    return _Config(
        manifest_path=manifest_path,
        manifest_dir=manifest_dir,
        manifest=manifest,
        report_path=report_path,
        report=report,
        index_file=index_file,
        pages=pages,
        output_dir=output_dir,
        mode=mode,
        language=language,
        out_path=out_path,
        csv_path=csv_path,
        screenshots_dir=screenshots_dir,
        static_only=bool(args.static_only),
        skip_screenshots=bool(args.skip_screenshots),
        explicit_browser=explicit_browser,
    )


def static_only_mode(args: argparse.Namespace) -> bool:
    return bool(getattr(args, "static_only", False))


@dataclass
class _ParsedPage:
    rel: str
    raw_bytes: bytes
    parser: "_StaticParser"
    errors: list[str] = field(default_factory=list)


class _StaticParser(HTMLParser):
    """把页面解析成结构证据，但不保存正文、公式正文或 base64 图片内容。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.doctypes: list[str] = []
        self.tag_counts: Counter[str] = Counter()
        self.html_attrs: dict[str, str | None] = {}
        self.body_classes: list[list[str]] = []
        self.title_count = 0
        self._in_html_title = 0
        self._svg_depth = 0
        self._title_buffers: list[str] = []
        self.titles: list[str] = []
        self.metas: list[dict[str, str | None]] = []
        self.styles = 0
        self.scripts = 0
        self.script_srcs = 0
        self._style_depth = 0
        self._style_buffers: list[str] = []
        self.style_texts: list[str] = []
        self.style_attrs: list[str] = []
        self.ids: set[str] = set()
        self.id_occurrences: Counter[str] = Counter()
        self.id_issues: list[str] = []
        self.katex_elements = 0
        self.katex_errors = 0
        self.noscript_notes = 0
        self.details_total = 0
        self.details_sol = 0
        self.details_ext = 0
        self.images = 0
        self.images_bad_alt = 0
        self.images_bad_src = 0
        self.event_attrs = 0
        self.unsafe_attrs: Counter[str] = Counter()
        self.unsafe_tags: Counter[str] = Counter()
        self.script_src_attrs: list[str] = []
        self.anchors: list[dict[str, Any]] = []
        self.other_hrefs: list[tuple[str, str, str]] = []

    def handle_decl(self, decl: str) -> None:
        self.doctypes.append(re.sub(r"\s+", " ", decl).strip().lower())

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        self.tag_counts[tag] += 1
        attr_map = {name.lower(): value for name, value in attrs}
        if tag == "html" and not self.html_attrs:
            self.html_attrs = attr_map
        classes = (attr_map.get("class") or "").split()
        class_set = set(classes)

        if tag == "svg":
            self._svg_depth += 1
        if tag == "title" and self._svg_depth == 0:
            self.title_count += 1
            self._in_html_title += 1
            self._title_buffers.append("")
        if tag == "body":
            self.body_classes.append(classes)
        if tag == "meta":
            self.metas.append(attr_map)
        if tag == "script":
            self.scripts += 1
            if any(name == "src" for name, _value in attrs):
                self.script_srcs += 1
                self.script_src_attrs.append("/".join(sorted(name for name, _ in attrs if name == "src")))
        if tag == "style":
            self.styles += 1
            self._style_depth += 1
            self._style_buffers.append("")
            if any(name not in ("",) and name != "type" for name, _ in attrs):
                # Unknown style attributes are not sources by themselves; leave
                # strict attribute policing to the page-level audit.
                pass
        if "katex" in class_set:
            self.katex_elements += 1
        if "katex-error" in class_set:
            self.katex_errors += 1
        if "noscript-note" in class_set:
            self.noscript_notes += 1
        if tag == "details":
            self.details_total += 1
            if "sol" in class_set:
                self.details_sol += 1
            if "ext" in class_set:
                self.details_ext += 1

        id_value = attr_map.get("id")
        if "id" in attr_map:
            if id_value is None or not id_value.strip():
                self.id_issues.append("存在空 id")
            else:
                self.id_occurrences[id_value] += 1
                if id_value in self.ids:
                    self.id_issues.append("存在重复 id")
                self.ids.add(id_value)

        for name, value in attrs:
            name = name.lower()
            value_text = "" if value is None else value
            if name.startswith("on"):
                self.event_attrs += 1
            if name in _UNSAFE_ATTRS:
                self.unsafe_attrs[name] += 1
            if name == "style":
                self.style_attrs.append(value_text)
            if name in ("href", "xlink:href"):
                if tag != "a":
                    self.other_hrefs.append((tag, name, value_text))
            if name == "src":
                if tag == "script":
                    # Counted once through the attribute-presence check above.
                    pass
                elif tag == "img":
                    pass
                else:
                    self.unsafe_attrs["src@" + tag] += 1

        if tag in _UNSAFE_TAGS:
            self.unsafe_tags[tag] += 1

        if tag == "img":
            self.images += 1
            alt_value = attr_map.get("alt")
            if alt_value is None or not alt_value.strip():
                self.images_bad_alt += 1
            src_value = attr_map.get("src") or ""
            match = _IMG_SRC_PREFIX_RE.match(src_value)
            if not match or not src_value[match.end():].strip():
                self.images_bad_src += 1

        if tag == "a" and "href" in attr_map:
            self.anchors.append(
                {
                    "href": attr_map.get("href") or "",
                    "classes": classes,
                }
            )

    def handle_data(self, data: str) -> None:
        if self._in_html_title > 0 and self._title_buffers:
            self._title_buffers[-1] += data
        if self._style_depth > 0 and self._style_buffers:
            self._style_buffers[-1] += data

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag == "title" and self._in_html_title > 0:
            self._in_html_title -= 1
            if self._title_buffers:
                self.titles.append(self._title_buffers.pop().strip())
        if tag == "svg" and self._svg_depth > 0:
            self._svg_depth -= 1
        if tag == "style" and self._style_depth > 0:
            self._style_depth -= 1
            if self._style_buffers:
                self.style_texts.append(self._style_buffers.pop())


def _css_fragment_issues(page_ids: set[str], parser: _StaticParser) -> list[str]:
    issues: list[str] = []
    texts: list[tuple[str, str]] = [("内联样式块", text) for text in parser.style_texts]
    texts.extend(("style 属性", text) for text in parser.style_attrs)
    import_count = 0
    bad_urls: list[str] = []
    unsafe_hits: list[str] = []
    missing_fragments = 0
    external_urls = 0
    for _kind, text in texts:
        if _CSS_IMPORT_RE.search(text):
            import_count += 1
        for pattern, label in _CSS_UNSAFE_RES:
            if pattern.search(text):
                unsafe_hits.append(label)
        for match in _CSS_URL_RE.finditer(text):
            value = (match.group(2) or "").strip()
            lowered = value.lower()
            if not value:
                bad_urls.append("空 url()")
            elif lowered.startswith("data:"):
                continue
            elif value.startswith("#"):
                fragment = unquote(value[1:])
                if not fragment or fragment not in page_ids:
                    missing_fragments += 1
            else:
                if lowered.startswith(("http:", "https:", "//")):
                    external_urls += 1
                bad_urls.append(_sanitize_text(value, 80))
    if import_count:
        issues.append(f"CSS 出现 @import {import_count} 处")
    for label in sorted(set(unsafe_hits)):
        issues.append(f"CSS 出现禁止结构 {label}")
    if external_urls:
        issues.append(f"CSS 引用外部 URL {external_urls} 处")
    if bad_urls:
        first = "；".join(bad_urls[:2])
        more = f" 等 {len(bad_urls)} 处" if len(bad_urls) > 2 else ""
        issues.append(f"CSS url() 不是允许的 data: 或页内 #片段：{first}{more}")
    if missing_fragments:
        issues.append(f"CSS 局部 #片段引用未找到同页目标 {missing_fragments} 处")
    return issues


def _non_anchor_href_issues(parser: _StaticParser) -> list[str]:
    issues: list[str] = []
    unresolved = 0
    forbidden = 0
    for tag, _name, value in parser.other_hrefs:
        text = value.strip()
        if tag == "image" and text.lower().startswith("data:image/"):
            continue
        if text.startswith("#") and len(text) > 1:
            if unquote(text[1:]) not in parser.ids:
                unresolved += 1
            continue
        forbidden += 1
    if unresolved:
        issues.append(f"SVG/非 <a> 的局部 #href 引用未找到目标 {unresolved} 处")
    if forbidden:
        issues.append(f"非 <a> 标签出现非局部资源 href {forbidden} 处")
    return issues


def _local_static_errors(
    cfg: _Config,
    page: dict[str, Any],
    parser: _StaticParser,
    raw_bytes: bytes,
) -> list[str]:
    errors: list[str] = []
    rel = page["file"]
    mode = cfg.mode
    has_math = page["has_math"]
    occurrences = page["occurrences"]
    expected_has_math = "true" if has_math else "false"
    expected_body_class = "index-page" if page["is_index"] else "unit-page"
    expected_scripts = 1 + (3 if mode == "runtime" and has_math else 0)
    expected_initial_katex = occurrences if mode == "prerender" else 0
    expected_style_count = 3

    if raw_bytes.startswith(b"\xef\xbb\xbf"):
        errors.append("文件带 UTF-8 BOM")
    if b"\x00" in raw_bytes:
        errors.append("文件含 NUL 字节")
    if parser.doctypes != ["doctype html"]:
        errors.append("缺少唯一的标准 HTML doctype")
    for tag in ("html", "head", "body", "main", "h1"):
        count = parser.tag_counts.get(tag, 0)
        if count != 1:
            errors.append(f"<{tag}> 数量应为 1，实际 {count}")
    if parser.title_count != len(parser.titles) or len(parser.titles) != 1:
        errors.append("HTML <title> 数量异常")
    elif not parser.titles[0].strip():
        errors.append("HTML <title> 为空")
    if parser.html_attrs.get("lang") != cfg.language:
        errors.append("<html lang> 与 manifest.book.language 不一致")
    if parser.html_attrs.get("data-math-mode") != mode:
        errors.append("data-math-mode 与构建报告不一致")
    if parser.html_attrs.get("data-has-math") != expected_has_math:
        errors.append("data-has-math 与构建报告不一致")
    if parser.body_classes != [[expected_body_class]]:
        errors.append(f"<body> class 应为 {expected_body_class}")

    charset_ok = False
    viewport_ok = False
    for meta in parser.metas:
        if (meta.get("charset") or "").strip().lower() == "utf-8":
            charset_ok = True
        if (meta.get("name") or "").strip().lower() == "viewport":
            if (meta.get("content") or "").strip() == "width=device-width, initial-scale=1":
                viewport_ok = True
    if not charset_ok:
        errors.append("缺少 charset=utf-8 meta")
    if not viewport_ok:
        errors.append("缺少正确的 viewport meta")

    required_ids = list(_REQUIRED_CORE_IDS)
    if not page["is_index"]:
        required_ids.extend(_REQUIRED_UNIT_IDS)
    if parser.details_sol > 0:
        required_ids.append("expand-all")
    missing_ids = [ident for ident in required_ids if ident not in parser.ids]
    if missing_ids:
        errors.append("缺少必需元素 #" + "、#".join(missing_ids))
    if parser.id_issues:
        unique_issue_kinds = sorted(set(parser.id_issues))
        errors.append(f"ID 不合法：{'、'.join(unique_issue_kinds)}（共 {len(parser.id_issues)} 处）")
    skip_links = [
        anchor
        for anchor in parser.anchors
        if anchor["href"].strip() == "#main-content" and "skip-link" in anchor["classes"]
    ]
    if not skip_links:
        errors.append("缺少 class=skip-link 且 href=#main-content 的跳转正文链接")

    if parser.katex_errors:
        errors.append(f"初始 HTML 含 .katex-error {parser.katex_errors} 个")
    if parser.katex_elements != expected_initial_katex:
        errors.append(
            f"初始 .katex 数为 {parser.katex_elements}，应为 {expected_initial_katex}"
        )
    if parser.noscript_notes != 1:
        errors.append(f".noscript-note 数量为 {parser.noscript_notes}，应为 1")
    if parser.styles != expected_style_count:
        errors.append(f"<style> 块数量为 {parser.styles}，应为 {expected_style_count}")
    if parser.scripts != expected_scripts:
        errors.append(f"<script> 块数量为 {parser.scripts}，应为 {expected_scripts}")
    if parser.script_srcs:
        errors.append(f"存在带 src 的 <script> {parser.script_srcs} 个")
    if parser.unsafe_tags:
        summary = "、".join(f"{tag}×{count}" for tag, count in sorted(parser.unsafe_tags.items())[:6])
        errors.append(f"出现不允许的标签：{summary}")
    if parser.event_attrs:
        errors.append(f"出现 on* 事件属性 {parser.event_attrs} 个")
    if parser.unsafe_attrs:
        summary = "、".join(
            f"{name}×{count}" for name, count in sorted(parser.unsafe_attrs.items())[:6]
        )
        errors.append(f"出现禁用或非内联资源属性：{summary}")
    if parser.images_bad_alt:
        errors.append(f"{parser.images_bad_alt} 张 <img> 缺少非空 alt")
    if parser.images_bad_src:
        errors.append(f"{parser.images_bad_src} 张 <img> 的 src 不是 data:image/...;base64,")
    errors.extend(_css_fragment_issues(parser.ids, parser))
    errors.extend(_non_anchor_href_issues(parser))
    return errors


def _anchor_link_issues(
    rel: str,
    parser: _StaticParser,
    all_pages: set[str],
    parsed: dict[str, _ParsedPage],
) -> tuple[list[str], int, int]:
    errors: list[str] = []
    external = 0
    anchors = 0
    page_ids = parser.ids
    for anchor in parser.anchors:
        href = anchor["href"].strip()
        anchors += 1
        if not href:
            errors.append("存在空 href 的 <a>")
            continue
        if any(ord(ch) < 32 for ch in href):
            errors.append("链接含控制字符")
            continue
        if href.startswith("//"):
            errors.append("链接使用协议相对 URL（//）")
            continue
        if "\\" in href:
            errors.append("本地链接含反斜杠")
            continue

        scheme_match = _SCHEME_RE.match(href)
        if scheme_match:
            scheme = scheme_match.group(0)[:-1].lower()
            if scheme in ("http", "https"):
                parts = urlsplit(href)
                if not parts.netloc:
                    errors.append("外链缺少主机名")
                else:
                    external += 1
                continue
            if scheme == "mailto":
                external += 1
                continue
            errors.append(f"链接使用了不允许的协议 {scheme}:")
            continue

        if href.startswith("#"):
            fragment = unquote(href[1:])
            if fragment and fragment not in page_ids:
                errors.append(f"页内片段未找到目标：{_sanitize_text(href, 80)}")
            continue

        parts = urlsplit(href)
        path_part = parts.path
        fragment = unquote(parts.fragment)
        if path_part == "":
            target_rel = rel
            target_ids = page_ids
        else:
            decoded_path = unquote(path_part)
            if decoded_path.startswith("/") or _DRIVE_RE.match(decoded_path):
                errors.append("本地链接使用了绝对路径")
                continue
            target_rel = _resolve_local_target(rel, decoded_path)
            if target_rel is None:
                errors.append(f"本地链接越出站点根目录：{_sanitize_text(decoded_path, 80)}")
                continue
            if target_rel not in all_pages:
                errors.append(f"本地链接未指向生成的报告页面：{_sanitize_text(target_rel, 100)}")
                continue
            target_page = parsed.get(target_rel)
            if target_page is None:
                errors.append(f"本地链接目标页面无法解析：{target_rel}")
                continue
            target_ids = target_page.parser.ids
        if fragment and fragment not in target_ids:
            errors.append(
                "链接片段未找到目标："
                + _sanitize_text(f"{target_rel}#{fragment}", 140)
            )
    return errors, external, anchors


def _resolve_local_target(page_rel: str, path_part: str) -> str | None:
    base_parts = list(PurePosixPath(page_rel).parent.parts)
    if base_parts == [""]:
        base_parts = []
    result: list[str] = []
    for segment in base_parts + path_part.split("/"):
        if segment in ("", "."):
            continue
        if segment == "..":
            if not result:
                return None
            result.pop()
        else:
            result.append(segment)
    if not result:
        return None
    return "/".join(result)


def _run_static(cfg: _Config) -> tuple[list[dict[str, Any]], list[dict[str, Any]], bool]:
    checks: list[dict[str, Any]] = []
    records: list[dict[str, Any]] = []
    parsed: dict[str, _ParsedPage] = {}
    all_pages = {page["file"] for page in cfg.pages}

    extra_count = len(cfg.report.get("extra_html") or [])
    global_detail = f"构建报告列出 {len(cfg.pages)} 个生成页面（索引 1、单元 {len(cfg.pages) - 1}）。"
    if extra_count:
        global_detail += f" 另有 {extra_count} 个额外 HTML 未纳入生成页清单，本工具不验证。"
    checks.append(
        _check_row(
            "static",
            "构建报告与验证清单",
            True,
            "",
            "",
            global_detail,
        )
    )

    for page in cfg.pages:
        rel = page["file"]
        path = cfg.output_dir / PurePosixPath(rel)
        record: dict[str, Any] = {
            "file": rel,
            "is_index": bool(page["is_index"]),
            "has_math": bool(page["has_math"]),
            "occurrences": int(page["occurrences"]),
            "bytes": None,
            "styles": None,
            "scripts": None,
            "katex": None,
            "expected_katex": page["occurrences"] if cfg.mode == "prerender" else 0,
            "images": None,
            "ids": None,
            "anchors": None,
            "external_links": None,
            "details": {"total": None, "sol": None, "ext": None},
            "error_count": 1,
            "errors": [],
        }
        if not path.is_file():
            record["errors"] = ["页面文件不存在"]
            records.append(record)
            parsed[rel] = None  # type: ignore[assignment]
            checks.append(
                _check_row(
                    "static",
                    "HTML 静态审计",
                    False,
                    rel,
                    "",
                    "页面文件不存在",
                )
            )
            continue
        try:
            raw = path.read_bytes()
        except OSError as exc:
            message = f"无法读取页面：{_sanitize_text(exc, 160)}"
            record["errors"] = [message]
            records.append(record)
            parsed[rel] = None  # type: ignore[assignment]
            checks.append(_check_row("static", "HTML 静态审计", False, rel, "", message))
            continue
        record["bytes"] = len(raw)
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            message = "页面不是合法 UTF-8"
            record["errors"] = [message]
            records.append(record)
            parsed[rel] = None  # type: ignore[assignment]
            checks.append(_check_row("static", "HTML 静态审计", False, rel, "", message))
            continue
        parser = _StaticParser()
        try:
            parser.feed(text)
            parser.close()
        except Exception as exc:
            message = f"HTML 解析失败：{_sanitize_text(exc, 160)}"
            record["errors"] = [message]
            records.append(record)
            parsed[rel] = None  # type: ignore[assignment]
            checks.append(_check_row("static", "HTML 静态审计", False, rel, "", message))
            continue
        parsed_page = _ParsedPage(rel=rel, raw_bytes=raw, parser=parser)
        parsed[rel] = parsed_page
        errors = _local_static_errors(cfg, page, parser, raw)
        parsed_page.errors = errors
        record.update(
            {
                "styles": parser.styles,
                "scripts": parser.scripts,
                "katex": parser.katex_elements,
                "images": parser.images,
                "ids": len(parser.ids),
                "anchors": len(parser.anchors),
                "details": {
                    "total": parser.details_total,
                    "sol": parser.details_sol,
                    "ext": parser.details_ext,
                },
            }
        )
        records.append(record)

    for rel, record in zip([page["file"] for page in cfg.pages], records):
        parsed_page = parsed.get(rel)
        if parsed_page is None:
            continue
        link_errors, external_links, anchor_count = _anchor_link_issues(
            rel, parsed_page.parser, all_pages, parsed
        )
        parsed_page.errors.extend(link_errors)
        record["external_links"] = external_links
        record["anchors"] = anchor_count
        record["error_count"] = len(parsed_page.errors)
        record["errors"] = list(parsed_page.errors[:20])

        page = next(item for item in cfg.pages if item["file"] == rel)
        expected_k = page["occurrences"] if cfg.mode == "prerender" else 0
        if parsed_page.errors:
            detail = "；".join(parsed_page.errors[:4])
            if len(parsed_page.errors) > 4:
                detail += f"；另有 {len(parsed_page.errors) - 4} 项"
        else:
            detail = (
                f"样式 {parsed_page.parser.styles}、脚本 {parsed_page.parser.scripts}、"
                f"初始 .katex {parsed_page.parser.katex_elements}/{expected_k}、"
                f"图片 {parsed_page.parser.images} 张、ID {len(parsed_page.parser.ids)} 个、"
                f"链接 {anchor_count} 个（外链 {external_links} 个）、"
                f"details.sol {parsed_page.parser.details_sol} 个。"
            )
        checks.append(
            _check_row(
                "static",
                "HTML 静态审计",
                not parsed_page.errors,
                rel,
                "",
                _sanitize_text(detail, 700),
            )
        )

    static_ok = all(row["ok"] for row in checks if row["stage"] == "static")
    return checks, records, static_ok


def _check_row(
    stage: str,
    check: str,
    ok: bool,
    page: str = "",
    viewport: str = "",
    detail: str = "",
) -> dict[str, Any]:
    return {
        "stage": stage,
        "check": check,
        "page": page,
        "viewport": viewport,
        "ok": bool(ok),
        "detail": _sanitize_text(detail, 700),
    }


_LAYOUT_JS = r"""
() => {
  function elementDesc(el) {
    var tag = el.tagName ? el.tagName.toLowerCase() : '?';
    var id = el.id ? '#' + el.id : '';
    var cls = '';
    if (el.classList && el.classList.length) {
      cls = '.' + Array.prototype.slice.call(el.classList, 0, 2).join('.');
    }
    return tag + id + cls;
  }
  function visibleInfo(id) {
    var el = document.getElementById(id);
    if (!el) return {exists: false, visible: false};
    var cs = getComputedStyle(el);
    var r = el.getBoundingClientRect();
    return {
      exists: true,
      visible: cs.display !== 'none' && cs.visibility !== 'hidden' &&
        r.width > 0 && r.height > 0 && el.getClientRects().length > 0
    };
  }
  var de = document.documentElement;
  var body = document.body;
  var imgs = Array.prototype.slice.call(document.images || []);
  var broken = 0;
  var noAlt = 0;
  imgs.forEach(function (img) {
    if (!img.complete || img.naturalWidth === 0) broken += 1;
    if (!(img.getAttribute('alt') || '').trim()) noAlt += 1;
  });
  var clientWidth = de.clientWidth;
  var scrollWidth = Math.max(de.scrollWidth || 0, body ? (body.scrollWidth || 0) : 0);
  var overflow = Math.max(0, scrollWidth - clientWidth);
  var offenders = [];
  if (overflow > 1 && body) {
    var all = body.querySelectorAll('*');
    for (var i = 0; i < all.length && offenders.length < 4; i += 1) {
      var el = all[i];
      var r = el.getBoundingClientRect();
      if (r.width > 0 && r.height > 0 && r.right > clientWidth + 1 && r.left < clientWidth) {
        offenders.push(elementDesc(el) + ' right=' + Math.round(r.right) + 'px');
      }
    }
  }
  return {
    mode: de.getAttribute('data-math-mode'),
    hasMath: de.getAttribute('data-has-math'),
    lang: de.getAttribute('lang'),
    katex: document.querySelectorAll('.katex').length,
    katexErrors: document.querySelectorAll('.katex-error').length,
    images: imgs.length,
    brokenImages: broken,
    missingAlt: noAlt,
    clientWidth: clientWidth,
    overflow: overflow,
    offenders: offenders,
    sidebar: visibleInfo('sidebar'),
    navToggle: visibleInfo('nav-toggle'),
    navBackdrop: visibleInfo('nav-backdrop')
  };
}
"""

_FONTS_READY_JS = r"""
() => (document.fonts && document.fonts.ready)
  ? document.fonts.ready.then(function () { return true; })
  : true
"""

_WAIT_ASSETS_JS = r"""
async () => {
  try {
    if (document.fonts && document.fonts.ready) await document.fonts.ready;
  } catch (e) {}
  var imgs = Array.prototype.slice.call(document.images || []);
  await Promise.all(imgs.map(function (img) {
    if (img.complete) return Promise.resolve();
    return new Promise(function (resolve) {
      var done = false;
      function finish() {
        if (!done) { done = true; resolve(); }
      }
      img.addEventListener('load', finish, {once: true});
      img.addEventListener('error', finish, {once: true});
      setTimeout(finish, 3000);
    });
  }));
  return true;
}
"""

_TOUCH_JS = r"""
(rootSelector) => {
  var root = rootSelector ? document.querySelector(rootSelector) : document;
  if (!root) return {checked: 0, violations: [], error: 'root not found'};
  var selector = 'button, summary, .brand, .toc-link, .toc-part-link, .unit-link, ' +
    '.pager a, .pager-index, .top-link, .license > summary';
  if (rootSelector) selector += ', a[href]';
  var nodes = root.querySelectorAll(selector);
  var checked = 0;
  var violations = [];
  function isVisible(el) {
    var cs = getComputedStyle(el);
    var r = el.getBoundingClientRect();
    return cs.display !== 'none' && cs.visibility !== 'hidden' &&
      r.width > 0 && r.height > 0 && el.getClientRects().length > 0;
  }
  function desc(el) {
    var tag = el.tagName.toLowerCase();
    if (el.id) return tag + '#' + el.id;
    var cls = (el.classList && el.classList.length)
      ? '.' + Array.prototype.slice.call(el.classList, 0, 2).join('.') : '';
    return tag + cls;
  }
  for (var i = 0; i < nodes.length; i += 1) {
    var el = nodes[i];
    if (!isVisible(el)) continue;
    checked += 1;
    var r = el.getBoundingClientRect();
    if (r.width < 43.5 || r.height < 43.5) {
      violations.push({
        desc: desc(el),
        width: Math.round(r.width * 10) / 10,
        height: Math.round(r.height * 10) / 10
      });
    }
  }
  return {checked: checked, violations: violations.slice(0, 8)};
}
"""

_FONT_STATE_JS = r"""
() => {
  var reset = document.getElementById('fs-reset');
  var up = document.getElementById('fs-up');
  var down = document.getElementById('fs-down');
  var announcer = document.getElementById('fs-announcer');
  var body = document.body;
  var de = document.documentElement;
  var stored = null;
  var storageOk = true;
  try {
    stored = localStorage.getItem('textbook-study-font-size');
  } catch (e) {
    storageOk = false;
  }
  var fontSize = body ? (parseFloat(getComputedStyle(body).fontSize) || 0) : 0;
  var scrollWidth = Math.max(de.scrollWidth || 0, body ? (body.scrollWidth || 0) : 0);
  return {
    bodyFontSize: Math.round(fontSize * 100) / 100,
    rootVar: getComputedStyle(de).getPropertyValue('--fs').trim(),
    dataFont: de.getAttribute('data-font-size'),
    valueText: reset ? (reset.textContent || '').trim() : '',
    resetDisabled: reset ? !!reset.disabled : null,
    upDisabled: up ? !!up.disabled : null,
    downDisabled: down ? !!down.disabled : null,
    stored: stored,
    storageOk: storageOk,
    announcer: announcer ? (announcer.textContent || '').trim() : '',
    overflow: Math.max(0, scrollWidth - (de.clientWidth || 0))
  };
}
"""

_SET_STORAGE_JS = r"""
(value) => {
  try {
    if (value === null) localStorage.removeItem('textbook-study-font-size');
    else localStorage.setItem('textbook-study-font-size', String(value));
    return true;
  } catch (e) {
    return false;
  }
}
"""

_BLUR_JS = r"""
() => {
  try {
    if (document.activeElement && document.activeElement.blur) document.activeElement.blur();
  } catch (e) {}
  return true;
}
"""

_EXPAND_STATE_JS = r"""
() => {
  var button = document.getElementById('expand-all');
  var main = document.getElementById('main-content');
  var items = Array.prototype.slice.call(document.querySelectorAll('details'));
  function isVisible(el) {
    var cs = getComputedStyle(el);
    var r = el.getBoundingClientRect();
    return cs.display !== 'none' && cs.visibility !== 'hidden' &&
      r.width > 0 && r.height > 0 && el.getClientRects().length > 0;
  }
  return {
    buttonExists: !!button,
    buttonVisible: button ? isVisible(button) : false,
    buttonHiddenProp: button ? !!button.hidden : null,
    pressed: button ? button.getAttribute('aria-pressed') : null,
    ariaLabel: button ? button.getAttribute('aria-label') : null,
    title: button ? button.getAttribute('title') : null,
    visibleLabel: button ? ((button.innerText || '').trim()) : '',
    details: items.map(function (d) {
      return {
        sol: d.classList.contains('sol'),
        ext: d.classList.contains('ext'),
        open: !!d.open
      };
    })
  };
}
"""

_DRAWER_STATE_JS = r"""
() => {
  var body = document.body;
  var sidebar = document.getElementById('sidebar');
  var toggle = document.getElementById('nav-toggle');
  var backdrop = document.getElementById('nav-backdrop');
  var active = document.activeElement;
  function visible(el) {
    if (!el) return false;
    var cs = getComputedStyle(el);
    var r = el.getBoundingClientRect();
    return cs.display !== 'none' && cs.visibility !== 'hidden' &&
      r.width > 0 && r.height > 0 && el.getClientRects().length > 0;
  }
  var rect = sidebar ? sidebar.getBoundingClientRect() : null;
  return {
    bodyOpen: !!(body && body.classList.contains('nav-open')),
    toggleExpanded: toggle ? toggle.getAttribute('aria-expanded') : null,
    sidebarExists: !!sidebar,
    sidebarVisible: visible(sidebar),
    backdropVisible: visible(backdrop),
    sidebarRole: sidebar ? sidebar.getAttribute('role') : null,
    sidebarAriaModal: sidebar ? sidebar.getAttribute('aria-modal') : null,
    activeId: active && active.id ? active.id : '',
    activeTag: active && active.tagName ? active.tagName.toLowerCase() : '',
    activeInSidebar: !!(active && sidebar && sidebar.contains(active)),
    sidebarRect: rect ? {
      left: rect.left, right: rect.right, top: rect.top, bottom: rect.bottom,
      width: rect.width, height: rect.height
    } : null,
    viewportWidth: window.innerWidth,
    viewportHeight: window.innerHeight
  };
}
"""

_NOJS_STATE_JS = r"""
() => {
  var de = document.documentElement;
  var body = document.body;
  function visible(el) {
    if (!el) return false;
    var cs = getComputedStyle(el);
    var r = el.getBoundingClientRect();
    return cs.display !== 'none' && cs.visibility !== 'hidden' &&
      r.width > 0 && r.height > 0 && el.getClientRects().length > 0;
  }
  var main = document.getElementById('main-content');
  var sidebar = document.getElementById('sidebar');
  var note = document.querySelector('.noscript-note');
  var imgs = Array.prototype.slice.call(document.images || []);
  var broken = 0;
  var noAlt = 0;
  imgs.forEach(function (img) {
    if (!img.complete || img.naturalWidth === 0) broken += 1;
    if (!(img.getAttribute('alt') || '').trim()) noAlt += 1;
  });
  var clientWidth = de.clientWidth;
  var scrollWidth = Math.max(de.scrollWidth || 0, body ? (body.scrollWidth || 0) : 0);
  var rect = sidebar ? sidebar.getBoundingClientRect() : null;
  var tocLinks = sidebar ? sidebar.querySelectorAll('.toc a[href]') : [];
  var visibleToc = 0;
  for (var i = 0; i < tocLinks.length; i += 1) {
    if (visible(tocLinks[i])) visibleToc += 1;
  }
  return {
    mode: de.getAttribute('data-math-mode'),
    hasMath: de.getAttribute('data-has-math'),
    lang: de.getAttribute('lang'),
    katex: document.querySelectorAll('.katex').length,
    katexErrors: document.querySelectorAll('.katex-error').length,
    images: imgs.length,
    brokenImages: broken,
    missingAlt: noAlt,
    clientWidth: clientWidth,
    overflow: Math.max(0, scrollWidth - clientWidth),
    mainVisible: visible(main),
    mainTextHasDollar: main ? ((main.innerText || '').indexOf('$') >= 0) : false,
    noteVisible: visible(note),
    barToolsVisible: visible(document.querySelector('.bar-tools')),
    progressVisible: visible(document.querySelector('.progress')),
    expandVisible: visible(document.getElementById('expand-all')),
    navToggleVisible: visible(document.getElementById('nav-toggle')),
    navCloseVisible: visible(document.getElementById('nav-close')),
    navBackdropVisible: visible(document.getElementById('nav-backdrop')),
    sidebarExists: !!sidebar,
    sidebarVisible: visible(sidebar),
    sidebarPosition: sidebar ? getComputedStyle(sidebar).position : null,
    sideRect: rect ? {
      left: rect.left, right: rect.right, top: rect.top, bottom: rect.bottom,
      width: rect.width, height: rect.height
    } : null,
    visibleTocLinks: visibleToc
  };
}
"""

_COPY_STYLE_JS = r"""
() => {
  var bar = document.querySelector('.topbar');
  var de = document.documentElement;
  return {
    topbarPosition: bar ? getComputedStyle(bar).position : null,
    topbarDisplay: bar ? getComputedStyle(bar).display : null,
    rootVar: getComputedStyle(de).getPropertyValue('--fs').trim()
  };
}
"""


def _is_external_url(url: str) -> bool:
    return url.startswith("http://") or url.startswith("https://") or url.startswith("//")


def _url_summary(url: str) -> str:
    try:
        parts = urlsplit(url)
        if parts.scheme in ("http", "https"):
            return _sanitize_text(f"{parts.scheme}://{parts.netloc}{parts.path}", 160)
        if parts.scheme == "file":
            return "file:" + (PurePosixPath(unquote(parts.path)).name or "document")
        name = PurePosixPath(unquote(parts.path)).name
        return _sanitize_text((parts.scheme + ":" if parts.scheme else "") + name, 100)
    except Exception:
        return "<url>"


class _PageSession:
    """一个 Playwright Page 及严格的本地/外部请求事件记录。"""

    def __init__(self, context: Any, url: str) -> None:
        self.context = context
        self.url = url
        self.document_url = url.split("#", 1)[0]
        self.page = context.new_page()
        self.console_errors = 0
        self.page_errors = 0
        self.external_requests: list[str] = []
        self.unexpected_requests: list[str] = []
        self.failed_requests: list[str] = []
        self.page.on("console", self._on_console)
        self.page.on("pageerror", self._on_pageerror)
        self.page.on("request", self._on_request)
        self.page.on("requestfailed", self._on_request_failed)

    def _on_console(self, message: Any) -> None:
        try:
            if message.type == "error":
                self.console_errors += 1
        except Exception:
            pass

    def _on_pageerror(self, _error: Any) -> None:
        self.page_errors += 1

    def _on_request(self, request: Any) -> None:
        try:
            url = request.url
            if url.startswith(("data:", "blob:", "about:")):
                return
            if request.resource_type == "document" and url.split("#", 1)[0] == self.document_url:
                return
            if _is_external_url(url):
                self.external_requests.append(_url_summary(url))
            else:
                self.unexpected_requests.append(_url_summary(url))
        except Exception:
            pass

    def _on_request_failed(self, request: Any) -> None:
        try:
            url = request.url
            if url.startswith(("data:", "blob:", "about:")):
                return
            if request.resource_type == "document" and url.split("#", 1)[0] == self.document_url:
                return
            if _is_external_url(url):
                return
            self.failed_requests.append(_url_summary(url))
        except Exception:
            pass

    def reset(self) -> None:
        self.console_errors = 0
        self.page_errors = 0
        self.external_requests = []
        self.unexpected_requests = []
        self.failed_requests = []

    def event_issues(self) -> list[str]:
        issues: list[str] = []
        if self.console_errors:
            issues.append(f"console.error {self.console_errors} 条")
        if self.page_errors:
            issues.append(f"未捕获 JS 异常 {self.page_errors} 个")
        if self.external_requests:
            first = "、".join(self.external_requests[:2])
            more = f" 等 {len(self.external_requests)} 个" if len(self.external_requests) > 2 else ""
            issues.append(f"外部 HTTP(S) 请求：{first}{more}")
        if self.unexpected_requests:
            first = "、".join(self.unexpected_requests[:2])
            issues.append(f"额外本地资源请求 {len(self.unexpected_requests)} 个：{first}")
        if self.failed_requests:
            first = "、".join(self.failed_requests[:2])
            issues.append(f"本地资源加载失败 {len(self.failed_requests)} 个：{first}")
        return issues

    def _settle(self, mode: str, occurrences: int) -> None:
        self.page.evaluate(_WAIT_ASSETS_JS)
        if mode == "runtime" and occurrences > 0:
            try:
                self.page.wait_for_function(
                    "(n) => document.querySelectorAll('.katex').length >= n",
                    arg=occurrences,
                    timeout=RUNTIME_MATH_WAIT_MS,
                )
            except Exception:
                # The layout check reports an insufficient .katex count.
                pass
            self.page.evaluate(_FONTS_READY_JS)
        self.page.wait_for_timeout(120)

    def navigate(
        self,
        mode: str,
        occurrences: int,
        *,
        reload: bool = False,
        reset: bool = True,
    ) -> None:
        if reset:
            self.reset()
        if reload:
            self.page.reload(wait_until="load", timeout=NAV_TIMEOUT_MS)
        else:
            self.page.goto(self.url, wait_until="load", timeout=NAV_TIMEOUT_MS)
        self._settle(mode, occurrences)

    def navigate_nojs(self) -> None:
        self.reset()
        self.page.goto(self.url, wait_until="load", timeout=NAV_TIMEOUT_MS)
        self.page.wait_for_timeout(220)

    def close(self) -> None:
        try:
            self.page.close()
        except Exception:
            pass


def _make_context(
    browser: Any,
    width: int,
    height: int,
    *,
    java_script_enabled: bool = True,
) -> Any:
    mobile = width <= 480
    context = browser.new_context(
        viewport={"width": width, "height": height},
        is_mobile=mobile,
        has_touch=mobile,
        java_script_enabled=java_script_enabled,
        device_scale_factor=1,
        locale="zh-CN",
        color_scheme="light",
    )
    try:
        context.set_default_timeout(ACTION_TIMEOUT_MS)
        context.set_default_navigation_timeout(NAV_TIMEOUT_MS)
        # Any external HTTP(S) dependency must fail loudly rather than mask the
        # offline requirement.  Local file/data/blob resources stay untouched.
        context.route(
            re.compile(r"^https?://"),
            lambda route: route.abort(),
        )
    except Exception:
        try:
            context.close()
        except Exception:
            pass
        raise
    return context


def _launch_browser(playwright: Any, explicit_browser: Path | None) -> tuple[Any, dict[str, Any]]:
    attempts: list[tuple[str, dict[str, Any]]] = []
    if explicit_browser is not None:
        attempts.append(
            (
                "explicit",
                {"headless": True, "executable_path": str(explicit_browser)},
            )
        )
    else:
        attempts.append(("bundled", {"headless": True}))
        attempts.append(("chrome", {"headless": True, "channel": "chrome"}))
        attempts.append(("msedge", {"headless": True, "channel": "msedge"}))
    errors: list[str] = []
    for channel, kwargs in attempts:
        browser = None
        try:
            browser = playwright.chromium.launch(**kwargs)
            version = str(browser.version)
            return browser, {
                "ran": True,
                "engine": "chromium",
                "channel": channel,
                "version": _sanitize_text(version, 80),
                "headless": True,
            }
        except Exception as exc:
            errors.append(_sanitize_text(exc, 160))
            if browser is not None:
                try:
                    browser.close()
                except Exception:
                    pass
    if explicit_browser is not None:
        message = "无法用 --browser 启动 Chromium 内核浏览器"
    else:
        message = "无法启动 Chromium 内核浏览器（已尝试 Playwright 自带 Chromium、Chrome、Edge）"
    if errors:
        message += "；" + "；".join(errors[:2])
    raise BrowserUnavailable(_clip(message, 500))


def _slugify_page_name(file_name: str) -> str:
    stem = PurePosixPath(file_name).stem
    cleaned = "".join(
        ch.lower() if ch.isascii() and (ch.isalnum() or ch in "-_") else "-"
        for ch in stem
    )
    cleaned = re.sub(r"-+", "-", cleaned).strip("-_")
    return (cleaned[:60] or "page")


def _touch_issues(touch: Any) -> list[str]:
    if not isinstance(touch, dict):
        return ["触控目标检查未返回结果"]
    if touch.get("error"):
        return ["触控目标检查失败：" + _sanitize_text(touch["error"], 180)]
    issues: list[str] = []
    checked = touch.get("checked")
    if not isinstance(checked, int) or checked <= 0:
        issues.append("未发现可见的移动端触控目标")
    violations = touch.get("violations") or []
    if violations:
        parts: list[str] = []
        for item in violations[:4]:
            if not isinstance(item, dict):
                continue
            parts.append(
                f"{_sanitize_text(item.get('desc', '?'), 60)} "
                f"{item.get('width', '?')}×{item.get('height', '?')}px"
            )
        more = f" 等 {len(violations)} 个" if len(violations) > 4 else ""
        issues.append("触控目标小于 44×44：" + "、".join(parts) + more)
    return issues


def _layout_issues(
    metrics: Any,
    page_info: dict[str, Any],
    cfg: _Config,
    width: int,
    event_issues: list[str],
    touch: Any = None,
) -> list[str]:
    issues: list[str] = []
    if not isinstance(metrics, dict):
        return ["无法读取页面布局指标"]
    occurrences = int(page_info["occurrences"])
    rel = page_info["file"]

    if metrics.get("mode") != cfg.mode:
        issues.append("data-math-mode 与构建报告不一致")
    if metrics.get("hasMath") != ("true" if page_info["has_math"] else "false"):
        issues.append("data-has-math 与构建报告不一致")
    if metrics.get("lang") != cfg.language:
        issues.append("<html lang> 与 manifest 不一致")
    if (metrics.get("katex") or 0) != occurrences:
        issues.append(f".katex 数量为 {metrics.get('katex', '?')}，应为 {occurrences}")
    if (metrics.get("katexErrors") or 0) != 0:
        issues.append(f".katex-error 数量为 {metrics.get('katexErrors')}")
    if (metrics.get("brokenImages") or 0) != 0:
        issues.append(f"有 {metrics.get('brokenImages')} 张图片未成功解码")
    if (metrics.get("missingAlt") or 0) != 0:
        issues.append(f"有 {metrics.get('missingAlt')} 张图片缺少非空 alt")
    overflow = float(metrics.get("overflow") or 0)
    if overflow > 1:
        offenders = metrics.get("offenders") or []
        suffix = ""
        if offenders:
            suffix = "（" + "，".join(_sanitize_text(item, 70) for item in offenders[:3]) + "）"
        issues.append(f"横向溢出 {round(overflow)}px{suffix}")

    if not page_info["is_index"]:
        sidebar_visible = bool((metrics.get("sidebar") or {}).get("visible"))
        toggle_visible = bool((metrics.get("navToggle") or {}).get("visible"))
        backdrop_visible = bool((metrics.get("navBackdrop") or {}).get("visible"))
        if width > NARROW_MAX_WIDTH:
            if not sidebar_visible:
                issues.append("宽屏下侧栏不可见")
            if toggle_visible:
                issues.append("宽屏下 #nav-toggle 仍可见")
        else:
            if sidebar_visible:
                issues.append("窄屏初始状态侧栏仍可见")
            if not toggle_visible:
                issues.append("窄屏下 #nav-toggle 不可见")
        if backdrop_visible:
            issues.append("初始状态遮罩可见")

    issues.extend(event_issues)
    if touch is not None:
        issues.extend(_touch_issues(touch))
    return issues


def _capture_screenshot(
    session: _PageSession,
    cfg: _Config,
    page_info: dict[str, Any],
    ordinal: int,
    label: str,
    checks: list[dict[str, Any]],
    screenshots: list[dict[str, Any]],
) -> None:
    if cfg.skip_screenshots:
        return
    rel = page_info["file"]
    try:
        cfg.screenshots_dir.mkdir(parents=True, exist_ok=True)
        file_name = f"{ordinal:02d}-{_slugify_page_name(rel)}--{label}.png"
        target = cfg.screenshots_dir / file_name
        session.page.screenshot(path=str(target), full_page=False, type="png")
        if not target.is_file() or target.stat().st_size <= 0:
            raise OSError("截图文件为空")
        screenshots.append(
            {
                "page": rel,
                "viewport": label,
                "path": _display_path(target, cfg.manifest_dir),
            }
        )
    except Exception as exc:
        checks.append(
            _check_row(
                "browser",
                "截图",
                False,
                rel,
                label,
                "截图失败：" + _sanitize_text(exc, 240),
            )
        )


def _run_layout_one(
    context: Any,
    cfg: _Config,
    page_info: dict[str, Any],
    ordinal: int,
    label: str,
    width: int,
    height: int,
    checks: list[dict[str, Any]],
    screenshots: list[dict[str, Any]],
) -> None:
    rel = page_info["file"]
    url = (cfg.output_dir / PurePosixPath(rel)).resolve().as_uri()
    session: _PageSession | None = None
    try:
        session = _PageSession(context, url)
        session.navigate(cfg.mode, int(page_info["occurrences"]))
        metrics = session.page.evaluate(_LAYOUT_JS)
        touch: Any = None
        if width in MOBILE_WIDTHS:
            try:
                touch = session.page.evaluate(_TOUCH_JS, None)
            except Exception as exc:
                touch = {"error": _sanitize_text(exc, 180)}
        issues = _layout_issues(metrics, page_info, cfg, width, session.event_issues(), touch)
        if issues:
            detail = "；".join(issues[:4])
            if len(issues) > 4:
                detail += f"；另有 {len(issues) - 4} 项"
        else:
            katex = metrics.get("katex")
            images = metrics.get("images")
            detail = (
                f"无横向溢出；.katex {katex}/{page_info['occurrences']}；"
                f"图片 {images} 张完好；无 console 错误、外部或额外资源请求。"
            )
            if isinstance(touch, dict) and not touch.get("error"):
                detail += f" 移动端触控目标 {touch.get('checked', 0)} 个均不小于 44×44。"
        checks.append(
            _check_row("browser", "加载与响应式布局", not issues, rel, label, detail)
        )
        if label in SCREENSHOT_VIEWPORTS:
            _capture_screenshot(session, cfg, page_info, ordinal, label, checks, screenshots)
    except Exception as exc:
        checks.append(
            _check_row(
                "browser",
                "加载与响应式布局",
                False,
                rel,
                label,
                "页面加载或布局检查中断：" + _sanitize_text(exc, 300),
            )
        )
    finally:
        if session is not None:
            session.close()


def _font_state_issues(
    state: Any,
    expected: int,
    label: str,
    *,
    check_storage: bool = True,
) -> list[str]:
    if not isinstance(state, dict):
        return [f"{label}：无法读取字号状态"]
    issues: list[str] = []

    def add(message: str) -> None:
        issues.append(f"{label}：{message}")

    try:
        actual_font = float(state.get("bodyFontSize"))
    except (TypeError, ValueError):
        actual_font = -1.0
    if abs(actual_font - expected) > 0.5:
        add(f"正文计算字号为 {state.get('bodyFontSize', '?')}px，应为 {expected}px")
    if state.get("rootVar") != f"{expected}px":
        add(f"--fs 为 {state.get('rootVar', '?')!r}，应为 {expected}px")
    if state.get("dataFont") != str(expected):
        add(f"data-font-size 为 {state.get('dataFont', '?')!r}，应为 {expected}")
    if state.get("valueText") != str(expected):
        add(f"字号显示值为 {state.get('valueText', '?')!r}，应为 {expected}")
    if state.get("resetDisabled") is not (expected == DEFAULT_FONT_SIZE):
        add(f"重置按钮 disabled 为 {state.get('resetDisabled')}，与字号 {expected} 不符")
    if state.get("upDisabled") is not (expected >= 40):
        add(f"增大按钮 disabled 为 {state.get('upDisabled')}，与字号 {expected} 不符")
    if state.get("downDisabled") is not (expected <= 14):
        add(f"减小按钮 disabled 为 {state.get('downDisabled')}，与字号 {expected} 不符")
    if check_storage:
        if not state.get("storageOk"):
            add("localStorage 不可用")
        elif state.get("stored") != str(expected):
            add(f"localStorage 值为 {state.get('stored', '?')!r}，应为 {expected}")
    return issues


def _announcer_issues(state: Any, hints: tuple[str, ...], label: str) -> list[str]:
    if not isinstance(state, dict):
        return [f"{label}：无法读取字号提示"]
    text = str(state.get("announcer") or "")
    if any(hint in text for hint in hints):
        return []
    return [f"{label}：字号边界提示未包含 {'/'.join(hints)}"]


def _drawer_issues(
    state: Any,
    opened: bool,
    *,
    check_focus: bool = True,
    require_toggle_focus: bool = False,
) -> list[str]:
    if not isinstance(state, dict):
        return ["无法读取侧栏状态"]
    issues: list[str] = []
    if not state.get("sidebarExists"):
        issues.append("页面缺少 #sidebar")
    if bool(state.get("bodyOpen")) != opened:
        issues.append(f"body.nav-open 状态应为 {str(opened).lower()}")
    want_toggle = "true" if opened else "false"
    if state.get("toggleExpanded") != want_toggle:
        issues.append(f"#nav-toggle aria-expanded 应为 {want_toggle}")
    if bool(state.get("sidebarVisible")) != opened:
        issues.append(f"侧栏可见状态应为 {str(opened).lower()}")
    if bool(state.get("backdropVisible")) != opened:
        issues.append(f"遮罩可见状态应为 {str(opened).lower()}")
    want_role = "dialog" if opened else None
    if state.get("sidebarRole") != want_role:
        issues.append(f"侧栏 role 应为 {want_role!r}")
    want_modal = "true" if opened else None
    if state.get("sidebarAriaModal") != want_modal:
        issues.append(f"侧栏 aria-modal 应为 {want_modal!r}")
    if opened and check_focus:
        if state.get("activeId") != "nav-close":
            issues.append(f"打开后焦点应在 #nav-close，实际为 #{state.get('activeId')}")
        if not state.get("activeInSidebar"):
            issues.append("打开后焦点不在 #sidebar 内")
    if require_toggle_focus and state.get("activeId") != "nav-toggle":
        issues.append(f"关闭后焦点应回到 #nav-toggle，实际为 #{state.get('activeId')}")
    if opened:
        rect = state.get("sidebarRect")
        if not isinstance(rect, dict):
            issues.append("无法读取侧栏边界")
        else:
            width = float(rect.get("width") or 0)
            height = float(rect.get("height") or 0)
            if width <= 0 or height <= 0:
                issues.append("打开后侧栏尺寸无效")
            try:
                vw = float(state.get("viewportWidth") or 0)
                vh = float(state.get("viewportHeight") or 0)
                left = float(rect.get("left") or 0)
                right = float(rect.get("right") or 0)
                top = float(rect.get("top") or 0)
                bottom = float(rect.get("bottom") or 0)
            except (TypeError, ValueError):
                vw = vh = left = right = top = bottom = 0.0
            if vw <= 0 or vh <= 0:
                issues.append("无法读取视口尺寸")
            elif left < -1 or right > vw + 1 or top < -1 or bottom > vh + 1:
                issues.append(
                    f"打开后侧栏越出视口（左 {round(left)}、右 {round(right)}、"
                    f"上 {round(top)}、下 {round(bottom)}）"
                )
    return issues


def _expand_state_issues(state: Any, opened: bool) -> list[str]:
    if not isinstance(state, dict):
        return ["无法读取答案展开状态"]
    issues: list[str] = []
    if not state.get("buttonVisible"):
        issues.append("展开全部答案按钮不可见")
    details = state.get("details") or []
    sols = [item for item in details if isinstance(item, dict) and item.get("sol")]
    if not sols:
        issues.append("未找到 details.sol")
    elif any(bool(item.get("open")) != opened for item in sols):
        issues.append(
            f"details.sol 未全部{'展开' if opened else '收起'}"
        )
    want_pressed = "true" if opened else "false"
    if state.get("pressed") != want_pressed:
        issues.append(f"展开按钮 aria-pressed 应为 {want_pressed}")
    want_label = "收起全部答案" if opened else "展开全部答案"
    if state.get("ariaLabel") != want_label:
        issues.append(f"展开按钮 aria-label 应为“{want_label}”")
    if state.get("title") != want_label:
        issues.append(f"展开按钮 title 应为“{want_label}”")
    if state.get("visibleLabel") != want_label:
        issues.append(f"展开按钮可见文字应为“{want_label}”")
    return issues


def _non_sol_open_states(state: Any) -> list[bool]:
    if not isinstance(state, dict):
        return []
    return [
        bool(item.get("open"))
        for item in (state.get("details") or [])
        if isinstance(item, dict) and not item.get("sol")
    ]


def _run_font_check(
    context: Any,
    cfg: _Config,
    page_info: dict[str, Any],
    label: str,
    checks: list[dict[str, Any]],
) -> None:
    issues: list[str] = []
    session: _PageSession | None = None
    occurrences = int(page_info["occurrences"])
    try:
        url = (cfg.output_dir / PurePosixPath(page_info["file"])).resolve().as_uri()
        session = _PageSession(context, url)
        session.navigate(cfg.mode, occurrences)
        session.reset()

        def state() -> Any:
            return session.page.evaluate(_FONT_STATE_JS)

        def expect(expected: int, case: str) -> Any:
            current = state()
            issues.extend(_font_state_issues(current, expected, case))
            return current

        def set_storage(value: str | None) -> None:
            if not session.page.evaluate(_SET_STORAGE_JS, value):
                issues.append("无法写入 localStorage 测试值")

        def reload() -> None:
            session.navigate(cfg.mode, occurrences, reload=True, reset=False)

        def click(selector: str) -> None:
            session.page.locator(selector).click()
            session.page.wait_for_timeout(40)

        def press(key: str) -> None:
            session.page.evaluate(_BLUR_JS)
            session.page.keyboard.press(key)
            session.page.wait_for_timeout(40)

        set_storage(None)
        reload()
        expect(DEFAULT_FONT_SIZE, "清除存储并刷新")

        click("#fs-up")
        expect(18, "点击增大")

        press("Equal")
        expect(19, "键盘 =")
        press("Shift+Equal")
        expect(20, "键盘 +")

        for _ in range(20):
            session.page.locator("#fs-up").click()
        state40 = expect(40, "点击增大到 40 上限")
        overflow40 = float(state40.get("overflow") or 0)
        if overflow40 > 1:
            issues.append(f"40px 字号时横向溢出 {round(overflow40)}px")

        press("Equal")
        state40_again = expect(40, "40 上限时再按 =")
        issues.extend(_announcer_issues(state40_again, FS_ANNOUNCER_MAX_HINTS, "增大上限提示"))

        press("Digit0")
        expect(DEFAULT_FONT_SIZE, "键盘 0 重置")

        for value in (16, 15, 14):
            press("Minus")
            expect(value, f"键盘 - 到 {value}")
        state14_again = expect(14, "14 下限时再按 -")
        issues.extend(_announcer_issues(state14_again, FS_ANNOUNCER_MIN_HINTS, "减小下限提示"))

        press("Digit0")
        expect(DEFAULT_FONT_SIZE, "14 下限后键盘 0 重置")

        press("Shift+Minus")
        expect(16, "键盘 _")
        press("Digit0")
        expect(DEFAULT_FONT_SIZE, "键盘 _ 后重置")

        click("#fs-up")
        expect(18, "重置后点击增大")
        click("#fs-reset")
        expect(DEFAULT_FONT_SIZE, "点击重置按钮")

        set_storage("21")
        reload()
        expect(21, "存储值为 21 时刷新")
        click("#fs-down")
        click("#fs-down")
        expect(19, "从 21 点击减小两次")
        reload()
        expect(19, "存储值为 19 时刷新")

        set_storage("999")
        reload()
        expect(40, "存储值 999 时刷新")
        set_storage(None)
        reload()
        expect(DEFAULT_FONT_SIZE, "清除存储后刷新")
    except Exception as exc:
        issues.append("字号检查中断：" + _sanitize_text(exc, 300))
    finally:
        if session is not None:
            try:
                session.page.evaluate(_SET_STORAGE_JS, None)
            except Exception:
                pass
            try:
                issues.extend(session.event_issues())
            except Exception:
                pass
            session.close()
    ok = not issues
    if ok:
        detail = (
            "字号 14–40、按钮/快捷键/重置、上下限提示与 disabled 状态、"
            "localStorage 持久化及越界钳制均通过。"
        )
    else:
        detail = "；".join(issues[:4])
        if len(issues) > 4:
            detail += f"；另有 {len(issues) - 4} 项"
    checks.append(
        _check_row("browser", "字号控制与持久化", ok, page_info["file"], label, detail)
    )


def _run_expand_check(
    context: Any,
    cfg: _Config,
    page_info: dict[str, Any],
    label: str,
    checks: list[dict[str, Any]],
) -> None:
    issues: list[str] = []
    session: _PageSession | None = None
    rel = page_info["file"]
    record = page_info.get("record") or {}
    static_sol = int(((record.get("details") or {}).get("sol")) or 0)
    try:
        url = (cfg.output_dir / PurePosixPath(rel)).resolve().as_uri()
        session = _PageSession(context, url)
        session.navigate(cfg.mode, int(page_info["occurrences"]))
        session.reset()
        initial = session.page.evaluate(_EXPAND_STATE_JS)
        if static_sol == 0:
            if isinstance(initial, dict) and initial.get("buttonVisible"):
                issues.append("页面没有 details.sol 时展开全部按钮仍可见")
        else:
            issues.extend(_expand_state_issues(initial, False))
            others_before = _non_sol_open_states(initial)
            if isinstance(initial, dict) and initial.get("buttonVisible"):
                session.page.locator("#expand-all").click()
                session.page.wait_for_timeout(80)
                opened = session.page.evaluate(_EXPAND_STATE_JS)
                issues.extend(_expand_state_issues(opened, True))
                if _non_sol_open_states(opened) != others_before:
                    issues.append("展开全部改变了非 details.sol 的展开状态")
                session.page.locator("#expand-all").click()
                session.page.wait_for_timeout(80)
                closed = session.page.evaluate(_EXPAND_STATE_JS)
                issues.extend(_expand_state_issues(closed, False))
                if _non_sol_open_states(closed) != others_before:
                    issues.append("收起全部改变了非 details.sol 的展开状态")
            else:
                issues.append("有 details.sol 时展开全部按钮不可见，未执行点击")
    except Exception as exc:
        issues.append("答案展开检查中断：" + _sanitize_text(exc, 300))
    finally:
        if session is not None:
            try:
                issues.extend(session.event_issues())
            except Exception:
                pass
            session.close()
    ok = not issues
    if ok:
        if static_sol == 0:
            detail = "页面没有 details.sol；不存在可见的“展开全部答案”按钮。"
        else:
            detail = (
                f"details.sol {static_sol} 个；展开/收起均作用于全部答案，"
                "aria-pressed/aria-label/title/可见文字同步，非答案 details 状态不变。"
            )
    else:
        detail = "；".join(issues[:4])
        if len(issues) > 4:
            detail += f"；另有 {len(issues) - 4} 项"
    checks.append(
        _check_row("browser", "答案展开与收起", ok, rel, label, detail)
    )


def _run_drawer_check(
    context: Any,
    cfg: _Config,
    page_info: dict[str, Any],
    label: str,
    width: int,
    height: int,
    checks: list[dict[str, Any]],
) -> None:
    issues: list[str] = []
    session: _PageSession | None = None
    rel = page_info["file"]
    try:
        url = (cfg.output_dir / PurePosixPath(rel)).resolve().as_uri()
        session = _PageSession(context, url)
        session.navigate(cfg.mode, int(page_info["occurrences"]))
        session.reset()
        state0 = session.page.evaluate(_DRAWER_STATE_JS)
        issues.extend(_drawer_issues(state0, False, check_focus=False))
        initial_open = bool(isinstance(state0, dict) and state0.get("bodyOpen"))
        if not initial_open:
            session.page.locator("#nav-toggle").click()
            session.page.wait_for_timeout(350)
            opened = session.page.evaluate(_DRAWER_STATE_JS)
            issues.extend(_drawer_issues(opened, True))
            if width in MOBILE_WIDTHS:
                try:
                    touch = session.page.evaluate(_TOUCH_JS, "#sidebar")
                except Exception as exc:
                    touch = {"error": _sanitize_text(exc, 180)}
                issues.extend(_touch_issues(touch))
            session.page.keyboard.press("Escape")
            session.page.wait_for_timeout(350)
            closed = session.page.evaluate(_DRAWER_STATE_JS)
            issues.extend(
                _drawer_issues(closed, False, require_toggle_focus=True)
            )
        else:
            issues.append("初始状态 body 不应带 nav-open")
    except Exception as exc:
        issues.append("侧栏抽屉检查中断：" + _sanitize_text(exc, 300))
    finally:
        if session is not None:
            try:
                issues.extend(session.event_issues())
            except Exception:
                pass
            session.close()
    ok = not issues
    if ok:
        detail = (
            "打开后 body/nav-open、toggle aria-expanded、dialog/aria-modal、"
            "焦点 #nav-close、遮罩、侧栏在视口内；Escape 关闭并恢复焦点。"
        )
        if width in MOBILE_WIDTHS:
            detail += " 抽屉内触控目标均不小于 44×44。"
    else:
        detail = "；".join(issues[:4])
        if len(issues) > 4:
            detail += f"；另有 {len(issues) - 4} 项"
    checks.append(_check_row("browser", "侧栏抽屉", ok, rel, label, detail))


def _run_drawer_extra_check(
    context: Any,
    cfg: _Config,
    page_info: dict[str, Any],
    label: str,
    width: int,
    height: int,
    checks: list[dict[str, Any]],
) -> None:
    issues: list[str] = []
    session: _PageSession | None = None
    rel = page_info["file"]
    try:
        url = (cfg.output_dir / PurePosixPath(rel)).resolve().as_uri()
        session = _PageSession(context, url)
        session.navigate(cfg.mode, int(page_info["occurrences"]))
        session.reset()

        session.page.locator("#nav-toggle").click()
        session.page.wait_for_timeout(350)
        opened1 = session.page.evaluate(_DRAWER_STATE_JS)
        issues.extend(_drawer_issues(opened1, True))
        if isinstance(opened1, dict) and opened1.get("bodyOpen"):
            session.page.mouse.click(width - 6, 160)
            session.page.wait_for_timeout(350)
            closed1 = session.page.evaluate(_DRAWER_STATE_JS)
            issues.extend(
                _drawer_issues(closed1, False, require_toggle_focus=True)
            )
        else:
            issues.append("点击 #nav-toggle 未打开抽屉，未执行遮罩关闭测试")

        session.page.locator("#nav-toggle").click()
        session.page.wait_for_timeout(350)
        opened2 = session.page.evaluate(_DRAWER_STATE_JS)
        issues.extend(_drawer_issues(opened2, True))
        if (
            isinstance(opened2, dict)
            and opened2.get("bodyOpen")
            and opened2.get("activeId") == "nav-close"
        ):
            session.page.keyboard.press("Shift+Tab")
            session.page.wait_for_timeout(80)
            back = session.page.evaluate(_DRAWER_STATE_JS)
            if not (isinstance(back, dict) and back.get("activeInSidebar")):
                issues.append("打开抽屉后 Shift+Tab 使焦点离开侧栏")
            session.page.keyboard.press("Tab")
            session.page.wait_for_timeout(80)
            forward = session.page.evaluate(_DRAWER_STATE_JS)
            if not (isinstance(forward, dict) and forward.get("activeInSidebar")):
                issues.append("打开抽屉后 Tab 使焦点离开侧栏")
            if not (isinstance(forward, dict) and forward.get("activeId") == "nav-close"):
                issues.append("Tab 未从侧栏末项回绕到首项 #nav-close")
            session.page.locator("#nav-close").click()
            session.page.wait_for_timeout(350)
            closed2 = session.page.evaluate(_DRAWER_STATE_JS)
            issues.extend(
                _drawer_issues(closed2, False, require_toggle_focus=True)
            )
        else:
            issues.append("抽屉未打开或焦点未在 #nav-close，未执行焦点围栏测试")
    except Exception as exc:
        issues.append("侧栏扩展交互检查中断：" + _sanitize_text(exc, 300))
    finally:
        if session is not None:
            try:
                issues.extend(session.event_issues())
            except Exception:
                pass
            session.close()
    ok = not issues
    if ok:
        detail = (
            "点击遮罩关闭并恢复焦点；Shift+Tab/Tab 焦点保持在侧栏内并循环；"
            "点击 #nav-close 关闭并恢复焦点。"
        )
    else:
        detail = "；".join(issues[:4])
        if len(issues) > 4:
            detail += f"；另有 {len(issues) - 4} 项"
    checks.append(
        _check_row(
            "browser", "抽屉遮罩与焦点围栏", ok, rel, label, detail
        )
    )


def _run_viewport_checks(
    browser: Any,
    cfg: _Config,
    page_infos: list[dict[str, Any]],
    label: str,
    width: int,
    height: int,
    checks: list[dict[str, Any]],
    screenshots: list[dict[str, Any]],
) -> None:
    context = _make_context(browser, width, height, java_script_enabled=True)
    try:
        for ordinal, page_info in enumerate(page_infos, 1):
            _run_layout_one(
                context,
                cfg,
                page_info,
                ordinal,
                label,
                width,
                height,
                checks,
                screenshots,
            )
        index_info = next(item for item in page_infos if item["is_index"])
        _run_font_check(context, cfg, index_info, label, checks)
        for page_info in page_infos:
            if page_info["is_index"]:
                continue
            _run_expand_check(context, cfg, page_info, label, checks)
            if width <= NARROW_MAX_WIDTH:
                _run_drawer_check(
                    context, cfg, page_info, label, width, height, checks
                )
                if width == 390:
                    _run_drawer_extra_check(
                        context, cfg, page_info, label, width, height, checks
                    )
    finally:
        try:
            context.close()
        except Exception:
            pass


def _nojs_issues(
    state: Any,
    page_info: dict[str, Any],
    cfg: _Config,
    width: int,
) -> list[str]:
    if not isinstance(state, dict):
        return ["无法读取无 JavaScript 页面状态"]
    issues: list[str] = []
    occurrences = int(page_info["occurrences"])
    if state.get("mode") != cfg.mode:
        issues.append("data-math-mode 与构建报告不一致")
    if state.get("hasMath") != ("true" if page_info["has_math"] else "false"):
        issues.append("data-has-math 与构建报告不一致")
    if state.get("lang") != cfg.language:
        issues.append("<html lang> 与 manifest 不一致")
    expected_katex = occurrences if cfg.mode == "prerender" else 0
    if (state.get("katex") or 0) != expected_katex:
        issues.append(
            f"无 JS 时 .katex 数量为 {state.get('katex', '?')}，应为 {expected_katex}"
        )
    if (state.get("katexErrors") or 0) != 0:
        issues.append(f"无 JS 时 .katex-error 数量为 {state.get('katexErrors')}")
    if (state.get("brokenImages") or 0) != 0:
        issues.append(f"无 JS 时有 {state.get('brokenImages')} 张图片未成功解码")
    if (state.get("missingAlt") or 0) != 0:
        issues.append(f"无 JS 时有 {state.get('missingAlt')} 张图片缺少非空 alt")
    overflow = float(state.get("overflow") or 0)
    if overflow > 1:
        issues.append(f"无 JS 时横向溢出 {round(overflow)}px")
    if not state.get("mainVisible"):
        issues.append("无 JS 时主内容不可见")
    if not state.get("noteVisible"):
        issues.append("无 JS 时 .noscript-note 不可见")
    hidden_checks = (
        ("barToolsVisible", ".bar-tools 工具条"),
        ("progressVisible", ".progress"),
        ("expandVisible", "#expand-all"),
        ("navToggleVisible", "#nav-toggle"),
        ("navCloseVisible", "#nav-close"),
        ("navBackdropVisible", "#nav-backdrop"),
    )
    for key, name in hidden_checks:
        if state.get(key):
            issues.append(f"无 JS 时 {name} 仍可见")
    if not page_info["is_index"]:
        if not state.get("sidebarExists"):
            issues.append("无 JS 时缺少 #sidebar")
        elif not state.get("sidebarVisible"):
            issues.append("无 JS 时 #sidebar 不可见")
        if (state.get("visibleTocLinks") or 0) <= 0:
            issues.append("无 JS 时看不到侧栏目录链接")
        if width <= 1120:
            if state.get("sidebarPosition") != "static":
                issues.append(
                    f"无 JS 窄屏时 #sidebar 的 position 应为 static，实际为 {state.get('sidebarPosition')!r}"
                )
            rect = state.get("sideRect")
            if not isinstance(rect, dict) or float(rect.get("width") or 0) <= 0:
                issues.append("无 JS 窄屏时无法读取侧栏尺寸")
            else:
                left = float(rect.get("left") or 0)
                right = float(rect.get("right") or 0)
                vw = float(state.get("clientWidth") or 0)
                if vw <= 0 or left < -1 or right > vw + 1:
                    issues.append(
                        f"无 JS 窄屏时侧栏越出页面宽度（左 {round(left)}，右 {round(right)}）"
                    )
    if cfg.mode == "runtime" and page_info["has_math"] and occurrences > 0:
        if not state.get("mainTextHasDollar"):
            issues.append("无 JS 时正文未显示可见的 $ 公式源")
    return issues


def _native_toggle_issues(
    page: Any,
    selector: str,
    label: str,
) -> tuple[list[str], str]:
    issues: list[str] = []
    try:
        locator = page.locator(selector)
        count = locator.count()
        if count == 0:
            return issues, f"{label} 0 个"
        detail = locator.first
        before = bool(detail.evaluate("(el) => !!el.open"))
        summary = detail.locator("summary").first
        if summary.count() == 0:
            return [f"无 JS 时首个 {label} 缺少 summary，无法原生切换"], f"{label} 缺少 summary"
        summary.click()
        page.wait_for_timeout(60)
        after = bool(detail.evaluate("(el) => !!el.open"))
        if after == before:
            issues.append(f"无 JS 时点击首个 {label} 的 summary 未切换 open 状态")
        summary.click()
        page.wait_for_timeout(60)
        restored = bool(detail.evaluate("(el) => !!el.open"))
        if restored != before:
            issues.append(f"无 JS 时二次点击首个 {label} 的 summary 未恢复 open 状态")
        state_text = "已打开并关闭" if before else "已展开并收起"
        return issues, f"{label} {count} 个（首个{state_text}）"
    except Exception as exc:
        return [label + " 原生切换检查中断：" + _sanitize_text(exc, 220)], f"{label} 未完成"


def _run_nojs_one(
    context: Any,
    cfg: _Config,
    page_info: dict[str, Any],
    label: str,
    width: int,
    height: int,
    checks: list[dict[str, Any]],
) -> None:
    issues: list[str] = []
    notes: list[str] = []
    session: _PageSession | None = None
    rel = page_info["file"]
    try:
        url = (cfg.output_dir / PurePosixPath(rel)).resolve().as_uri()
        session = _PageSession(context, url)
        session.navigate_nojs()
        state = session.page.evaluate(_NOJS_STATE_JS)
        issues.extend(_nojs_issues(state, page_info, cfg, width))
        for selector, name in (
            ("details.sol", "details.sol"),
            ("details.ext", "details.ext"),
        ):
            found, summary_text = _native_toggle_issues(
                session.page, selector, name
            )
            issues.extend(found)
            notes.append(summary_text)
        issues.extend(session.event_issues())
    except Exception as exc:
        issues.append("无 JavaScript 检查中断：" + _sanitize_text(exc, 300))
    finally:
        if session is not None:
            session.close()
    ok = not issues
    if ok:
        detail = (
            "无 JS 时工具/进度/遮罩/关闭按钮隐藏，主内容与 noscript 提示可见，"
            f"目录可用、布局无溢出、公式/图可供阅读（{'；'.join(notes)}）。"
        )
        if not page_info["is_index"]:
            detail += (
                " 侧栏静态显示，"
                + ("position:static。" if width <= 1120 else "窄屏切换不依赖 JS。")
            )
    else:
        detail = "；".join(issues[:4])
        if len(issues) > 4:
            detail += f"；另有 {len(issues) - 4} 项"
    checks.append(
        _check_row("browser", "无 JavaScript 降级", ok, rel, label, detail)
    )


def _run_nojs_checks(
    browser: Any,
    cfg: _Config,
    page_infos: list[dict[str, Any]],
    checks: list[dict[str, Any]],
) -> None:
    for label, width, height in VIEWPORTS:
        if label not in NOJS_VIEWPORTS:
            continue
        context = None
        try:
            context = _make_context(
                browser, width, height, java_script_enabled=False
            )
            for page_info in page_infos:
                _run_nojs_one(
                    context,
                    cfg,
                    page_info,
                    label,
                    width,
                    height,
                    checks,
                )
        except Exception as exc:
            checks.append(
                _check_row(
                    "browser",
                    "无 JavaScript 降级",
                    False,
                    "",
                    label,
                    "无 JS 视口执行中断：" + _sanitize_text(exc, 260),
                )
            )
        finally:
            if context is not None:
                try:
                    context.close()
                except Exception:
                    pass


def _run_copy_one(
    browser: Any,
    cfg: _Config,
    page_info: dict[str, Any],
    label: str,
    width: int,
    height: int,
    checks: list[dict[str, Any]],
) -> None:
    issues: list[str] = []
    session: _PageSession | None = None
    context: Any = None
    temp_dir: Path | None = None
    rel = page_info["file"]
    try:
        temp_dir = Path(tempfile.mkdtemp(prefix="textbook-study-copy-"))
        source = cfg.output_dir / PurePosixPath(rel)
        copied = temp_dir / PurePosixPath(rel).name
        shutil.copyfile(source, copied)
        context = _make_context(browser, width, height, java_script_enabled=True)
        session = _PageSession(context, copied.resolve().as_uri())
        session.navigate(cfg.mode, int(page_info["occurrences"]))
        metrics = session.page.evaluate(_LAYOUT_JS)
        style = session.page.evaluate(_COPY_STYLE_JS)
        before = session.page.evaluate(_FONT_STATE_JS)
        issues.extend(_font_state_issues(before, 17, "复制页初始"))
        session.page.locator("#fs-up").click()
        session.page.wait_for_timeout(50)
        issues.extend(
            _font_state_issues(
                session.page.evaluate(_FONT_STATE_JS), 18, "复制页增大"
            )
        )
        session.page.locator("#fs-reset").click()
        session.page.wait_for_timeout(50)
        issues.extend(
            _font_state_issues(
                session.page.evaluate(_FONT_STATE_JS), 17, "复制页重置"
            )
        )
        issues.extend(
            _layout_issues(
                metrics,
                page_info,
                cfg,
                width,
                session.event_issues(),
                None,
            )
        )
        if style.get("topbarPosition") != "sticky":
            issues.append(
                f"复制页 .topbar position 应为 sticky，实际为 {style.get('topbarPosition')!r}"
            )
        if style.get("topbarDisplay") == "none":
            issues.append("复制页 .topbar 未显示")
        if not style.get("rootVar"):
            issues.append("复制页未加载内联 CSS 自定义属性")
    except Exception as exc:
        issues.append("单页复制检查中断：" + _sanitize_text(exc, 300))
    finally:
        if session is not None:
            try:
                issues.extend(session.event_issues())
            except Exception:
                pass
            session.close()
        if context is not None:
            try:
                context.close()
            except Exception:
                pass
        if temp_dir is not None:
            shutil.rmtree(temp_dir, ignore_errors=True)
    ok = not issues
    if ok:
        detail = (
            "仅复制此 HTML 到独立临时目录后：内联 CSS（sticky 顶栏、--fs）、"
            "字号 JS（17→18→17）、公式、图片与响应式布局仍正常；"
            "无外部请求、额外本地资源请求或 console 错误。"
        )
    else:
        detail = "；".join(issues[:4])
        if len(issues) > 4:
            detail += f"；另有 {len(issues) - 4} 项"
    checks.append(
        _check_row("browser", "单页离线复制", ok, rel, label, detail)
    )


def _run_copy_checks(
    browser: Any,
    cfg: _Config,
    page_infos: list[dict[str, Any]],
    checks: list[dict[str, Any]],
) -> None:
    index_info = next(item for item in page_infos if item["is_index"])
    plan: list[tuple[dict[str, Any], str, int, int]] = [
        (index_info, "1440x900", 1440, 900)
    ]
    unit_info = next((item for item in page_infos if not item["is_index"]), None)
    if unit_info is not None:
        plan.append((unit_info, "390x844", 390, 844))
        plan.append((unit_info, "1440x900", 1440, 900))
    for page_info, label, width, height in plan:
        _run_copy_one(browser, cfg, page_info, label, width, height, checks)


def _run_browser_suite(
    cfg: _Config,
    page_infos: list[dict[str, Any]],
) -> dict[str, Any]:
    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:
        raise BrowserUnavailable(
            "无法导入 Playwright：" + _sanitize_text(exc, 240)
        ) from exc

    checks: list[dict[str, Any]] = []
    screenshots: list[dict[str, Any]] = []
    viewports: list[str] = []
    info: dict[str, Any] | None = None
    try:
        with sync_playwright() as playwright:
            browser, info = _launch_browser(playwright, cfg.explicit_browser)
            try:
                for label, width, height in VIEWPORTS:
                    viewports.append(label)
                    try:
                        _run_viewport_checks(
                            browser,
                            cfg,
                            page_infos,
                            label,
                            width,
                            height,
                            checks,
                            screenshots,
                        )
                    except Exception as exc:
                        checks.append(
                            _check_row(
                                "browser",
                                "视口检查执行",
                                False,
                                "",
                                label,
                                "视口检查中断：" + _sanitize_text(exc, 280),
                            )
                        )
                try:
                    _run_nojs_checks(browser, cfg, page_infos, checks)
                except Exception as exc:
                    checks.append(
                        _check_row(
                            "browser",
                            "无 JavaScript 降级",
                            False,
                            "",
                            "",
                            "无 JS 检查执行中断：" + _sanitize_text(exc, 280),
                        )
                    )
                try:
                    _run_copy_checks(browser, cfg, page_infos, checks)
                except Exception as exc:
                    checks.append(
                        _check_row(
                            "browser",
                            "单页离线复制",
                            False,
                            "",
                            "",
                            "复制检查执行中断：" + _sanitize_text(exc, 280),
                        )
                    )
                return {
                    "checks": checks,
                    "screenshots": screenshots,
                    "browser": info,
                    "viewports": viewports,
                }
            finally:
                try:
                    browser.close()
                except Exception:
                    pass
    except BrowserUnavailable:
        raise
    except Exception as exc:
        if info is None:
            raise BrowserUnavailable(
                "Playwright/Chromium 启动过程失败：" + _sanitize_text(exc, 300)
            ) from exc
        checks.append(
            _check_row(
                "browser",
                "浏览器实测执行",
                False,
                "",
                "",
                "浏览器测试执行中断：" + _sanitize_text(exc, 300),
            )
        )
        return {
            "checks": checks,
            "screenshots": screenshots,
            "browser": info,
            "viewports": viewports,
        }


def _now_utc() -> str:
    return (
        datetime.now(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def _csv_text(checks: list[dict[str, Any]]) -> str:
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(["stage", "check", "page", "viewport", "ok", "detail"])
    for check in checks:
        writer.writerow(
            [
                check["stage"],
                check["check"],
                check["page"],
                check["viewport"],
                "true" if check["ok"] else "false",
                check["detail"],
            ]
        )
    return buffer.getvalue()


def _atomic_write_text(
    path: Path,
    text: str,
    *,
    encoding: str = "utf-8",
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        prefix=".verify-", suffix=".tmp", dir=str(path.parent)
    )
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding=encoding, newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
    except BaseException:
        try:
            temp_path.unlink()
        except OSError:
            pass
        raise


def _write_outputs(
    cfg: _Config,
    report: dict[str, Any],
    checks: list[dict[str, Any]],
) -> None:
    try:
        json_text = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        csv_text = _csv_text(checks)
        _atomic_write_text(cfg.out_path, json_text, encoding="utf-8")
        _atomic_write_text(cfg.csv_path, csv_text, encoding="utf-8-sig")
    except (OSError, TypeError, ValueError) as exc:
        raise ToolError(
            "无法写入验证报告或 CSV：" + _sanitize_text(exc, 260)
        ) from exc


def _extra_html_for_report(report: dict[str, Any]) -> list[str]:
    raw = report.get("extra_html")
    if not isinstance(raw, list):
        return []
    return [
        _sanitize_text(item, 160)
        for item in raw
        if isinstance(item, str) and item.strip()
    ]


def _build_limitations(
    cfg: _Config,
    browser: dict[str, Any],
    static_ok: bool,
    screenshots: list[dict[str, Any]],
    extra_count: int,
    warning_count: int,
) -> list[str]:
    limitations: list[str] = [
        "自动检查验证的是生成 HTML 的结构、交互与离线行为，不判断教材正文、题库、OCR 识别、图形几何关系或授权/使用权的正确性；仍需人工复核。",
    ]
    if cfg.static_only:
        limitations.append(
            "本次使用 --static-only：未启动浏览器，因此未验证实际布局、触控目标、字号/抽屉/展开交互、无 JavaScript 行为与截图，browser_verified=false。"
        )
    elif not static_ok:
        limitations.append(
            "静态审计已失败，浏览器实测被跳过（browser_ok=null），未验证实际渲染、交互、降级与截图。"
        )
    elif browser.get("ran"):
        limitations.append(
            "浏览器实测仅在 Playwright 驱动的 Chromium 内核无头模式下完成；未覆盖 Firefox、Safari、真实手机或真实屏幕阅读器。"
        )
        limitations.append(
            "可访问性自动检查覆盖 lang/title、ARIA 状态、焦点恢复与焦点围栏、键盘快捷键和可见控件触控尺寸，不等同于完整 WCAG/读屏测试。"
        )
        limitations.append(
            "触控目标抽查页面可见控件（按钮、summary、品牌、目录/分页/顶部/单元/许可入口等）及打开的抽屉，不检查正文行内链接或其他不可见控件。"
        )
        limitations.append(
            "单页离线复制只抽查索引页和一个单元页，并且只复制单个 HTML 文件；不等同于所有页面或整个站点目录的分发测试。"
        )
        if cfg.skip_screenshots:
            limitations.append("本次使用 --skip-screenshots，没有保留截图证据。")
        else:
            expected = len(cfg.pages) * len(SCREENSHOT_VIEWPORTS)
            if len(screenshots) < expected:
                limitations.append(
                    f"本次应生成 {expected} 张截图，实际成功 {len(screenshots)} 张；缺口见 checks 中失败的“截图”项。"
                )
    else:
        reason = browser.get("reason")
        if reason == "static-checks-failed":
            limitations.append("静态审计未通过，浏览器实测未运行。")
        else:
            limitations.append(
                "浏览器环境不可用或启动失败，未完成浏览器实测；仅静态审计通过不构成完整验收。"
            )
    if extra_count:
        limitations.append(
            f"构建报告 extra_html 列出的 {extra_count} 个额外 HTML 不在本工具的自动验证范围内。"
        )
    if warning_count:
        limitations.append(
            f"build_report.json 含 {warning_count} 条构建警告；验证器读取现有站点，不重新构建，也不把这些构建警告计入 browser_verified。"
        )
    return limitations


def _build_report(
    cfg: _Config,
    checks: list[dict[str, Any]],
    static_records: list[dict[str, Any]],
    browser: dict[str, Any],
    browser_ok: bool | None,
    screenshots: list[dict[str, Any]],
    viewports: list[str],
) -> dict[str, Any]:
    static_checks = [item for item in checks if item["stage"] == "static"]
    browser_checks = [item for item in checks if item["stage"] == "browser"]
    static_ok = all(item["ok"] for item in static_checks)
    browser_all_ok = bool(browser_checks) and all(item["ok"] for item in browser_checks)
    if browser_ok is None:
        browser_ok = None
    else:
        browser_ok = bool(browser_ok) and browser_all_ok
    browser_verified = bool(
        (not cfg.static_only)
        and static_ok
        and browser.get("ran") is True
        and browser_ok is True
    )
    static_failed = sum(1 for item in static_checks if not item["ok"])
    browser_failed = sum(1 for item in browser_checks if not item["ok"])
    extra = _extra_html_for_report(cfg.report)
    warning_raw = cfg.report.get("warnings")
    warning_count = len(warning_raw) if isinstance(warning_raw, list) else 0
    screenshots_requested = (not cfg.static_only) and (not cfg.skip_screenshots)
    return {
        "schema": 1,
        "tool": TOOL_NAME,
        "version": TOOL_VERSION,
        "verified_at_utc": _now_utc(),
        "manifest": cfg.manifest_path.name,
        "build_report": "build_report.json",
        "output_dir": _display_path(cfg.output_dir, cfg.manifest_dir),
        "mode": "static-only" if cfg.static_only else "browser",
        "math_mode": cfg.mode,
        "static_only": bool(cfg.static_only),
        "skip_screenshots": bool(cfg.skip_screenshots),
        "screenshots_requested": screenshots_requested,
        "browser_verified": browser_verified,
        "static_ok": static_ok,
        "browser_ok": browser_ok,
        "browser": browser,
        "viewports": list(viewports),
        "screenshots": screenshots,
        "static_pages": static_records,
        "checks": checks,
        "summary": {
            "checks": len(checks),
            "failed": sum(1 for item in checks if not item["ok"]),
            "static_checks": len(static_checks),
            "static_failed": static_failed,
            "browser_checks": len(browser_checks),
            "browser_failed": browser_failed,
        },
        "limitations": _build_limitations(
            cfg,
            browser,
            static_ok,
            screenshots,
            len(extra),
            warning_count,
        ),
        "build_warning_count": warning_count,
        "extra_html_not_verified": extra,
    }


def _print_result(
    cfg: _Config,
    report: dict[str, Any],
    exit_code: int,
    *,
    browser_unavailable: bool,
) -> None:
    failed = [item for item in report["checks"] if not item["ok"]]
    if failed:
        print(f"未通过检查 {len(failed)} 项：", file=sys.stderr)
        for item in failed[:12]:
            where = " / ".join(
                value for value in (item["page"], item["viewport"]) if value
            )
            header = f"[{item['stage']}] {item['check']}"
            if where:
                header += f" ({where})"
            print(
                f"  - {header}：{_sanitize_text(item['detail'], 360)}",
                file=sys.stderr,
            )
        if len(failed) > 12:
            print(f"  … 其余 {len(failed) - 12} 项见报告。", file=sys.stderr)
    if browser_unavailable:
        print(
            "浏览器环境不可用，未完成浏览器验收（退出码 2）。"
            "请安装 Playwright 与 Chromium/Chrome/Edge 后重跑，或先使用 --static-only。",
            file=sys.stderr,
        )
    summary = report["summary"]
    print(
        f"检查项 {summary['checks']}，未通过 {summary['failed']}；"
        f"静态 {summary['static_checks']}（未通过 {summary['static_failed']}），"
        f"浏览器 {summary['browser_checks']}（未通过 {summary['browser_failed']}）。"
    )
    if report["static_only"]:
        if report["static_ok"]:
            print("静态检查通过；未运行浏览器检查（browser_verified=false）。")
        else:
            print("静态检查未通过（browser_verified=false）。")
    elif report["browser_verified"]:
        print("验证通过：静态检查与浏览器实测均通过（browser_verified=true）。")
    elif browser_unavailable:
        print("未完成浏览器验收：静态检查"
              + ("通过" if report["static_ok"] else "未通过")
              + "，但浏览器无法运行（browser_verified=false）。")
    elif not report["static_ok"]:
        print("验证未通过：静态检查失败，浏览器实测被跳过（browser_verified=false）。")
    elif report["browser"].get("ran"):
        print("验证未通过：浏览器实测存在未通过项（browser_verified=false）。")
    else:
        print("验证未通过：浏览器实测未完成（browser_verified=false）。")
    if report["viewports"]:
        print("浏览器视口：" + "、".join(report["viewports"]))
    print(f"验证报告：{cfg.out_path}")
    print(f"验证 CSV：{cfg.csv_path}")
    if report["screenshots"]:
        print(f"验收截图 {len(report['screenshots'])} 张：{cfg.screenshots_dir}")
    elif report["static_only"]:
        pass
    elif cfg.skip_screenshots:
        print("截图：已按 --skip-screenshots 跳过。")
    else:
        print("截图：本次未生成。")


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def _arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="verify_html.py",
        description=(
            "独立验收 textbook-pdf-to-study-html 生成的离线学习 HTML："
            "静态审计 + Chromium 五视口/交互/无 JS/复制测试。"
        ),
        epilog=(
            "退出码：0=全部要求的检查通过；1=静态或浏览器检查未通过；"
            "2=参数/输入错误，或浏览器环境不可用。"
            "静态通过但 --static-only 时退出码为 0，browser_verified 为 false。"
        ),
        formatter_class=argparse.RawTextHelpFormatter,
    )
    parser.add_argument(
        "--manifest",
        required=True,
        type=Path,
        help="构建 manifest 路径（同目录需有 build_report.json）",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="生成站点目录；缺省读取 build_report.json 的 output_dir",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="验证报告 JSON；缺省为 manifest 同目录的 verify_report.json",
    )
    parser.add_argument(
        "--csv",
        type=Path,
        default=None,
        help="检查逗号分隔报告；缺省与 --out 同名的 .csv",
    )
    parser.add_argument(
        "--screenshots",
        type=Path,
        default=None,
        help="截图目录；缺省为 manifest 同目录的 verify_evidence/screenshots",
    )
    parser.add_argument(
        "--static-only",
        action="store_true",
        help="只做静态审计，不导入 Playwright、不运行浏览器",
    )
    parser.add_argument(
        "--skip-screenshots",
        action="store_true",
        help="运行浏览器检查但不保存截图",
    )
    parser.add_argument(
        "--browser",
        type=Path,
        default=None,
        help="显式指定 Chromium 内核浏览器的可执行文件",
    )
    parser.add_argument(
        "--version",
        action="version",
        version="%(prog)s " + TOOL_VERSION,
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    _configure_stdio()
    args = _arg_parser().parse_args(argv)
    try:
        cfg = _load_config(args)
        checks, static_records, static_ok = _run_static(cfg)
        record_by_file = {
            record["file"]: record
            for record in static_records
            if isinstance(record, dict) and "file" in record
        }
        page_infos = [
            {**page, "record": record_by_file.get(page["file"])}
            for page in cfg.pages
        ]
        browser: dict[str, Any] = {"ran": False, "reason": "static-only"}
        browser_ok: bool | None = None
        browser_unavailable = False
        screenshots: list[dict[str, Any]] = []
        viewports: list[str] = []

        if not cfg.static_only:
            if not static_ok:
                browser = {"ran": False, "reason": "static-checks-failed"}
            else:
                try:
                    result = _run_browser_suite(cfg, page_infos)
                    result_checks = result.get("checks") or []
                    checks.extend(result_checks)
                    screenshots = result.get("screenshots") or []
                    viewports = result.get("viewports") or []
                    browser = result.get("browser") or {"ran": False}
                    browser_rows = [
                        item for item in result_checks if item.get("stage") == "browser"
                    ]
                    browser_ok = bool(browser_rows) and all(
                        item["ok"] for item in browser_rows
                    )
                    if browser.get("ran") is True and not browser_rows:
                        browser_ok = False
                except BrowserUnavailable as exc:
                    error = _sanitize_text(exc, 400)
                    browser_unavailable = True
                    checks.append(
                        _check_row(
                            "browser",
                            "浏览器可用性",
                            False,
                            "",
                            "",
                            "Playwright/Chromium 不可用，未完成浏览器验收：" + error,
                        )
                    )
                    browser = {"ran": False, "error": error}
                    browser_ok = False
                except Exception as exc:
                    error = _sanitize_text(exc, 400)
                    checks.append(
                        _check_row(
                            "browser",
                            "浏览器实测执行",
                            False,
                            "",
                            "",
                            "浏览器阶段出现未预期异常：" + error,
                        )
                    )
                    browser = {"ran": False, "error": error}
                    browser_ok = False

        report = _build_report(
            cfg,
            checks,
            static_records,
            browser,
            browser_ok,
            screenshots,
            viewports,
        )
        _write_outputs(cfg, report, checks)
        if cfg.static_only:
            exit_code = 0 if report["static_ok"] else 1
        elif not report["static_ok"]:
            exit_code = 1
        elif browser_unavailable:
            exit_code = 2
        elif report["browser_verified"]:
            exit_code = 0
        else:
            exit_code = 1
        _print_result(
            cfg,
            report,
            exit_code,
            browser_unavailable=browser_unavailable,
        )
        return exit_code
    except ToolError as exc:
        print(f"验证未执行或未能写入结果：{exc}", file=sys.stderr)
        return exc.code
    except KeyboardInterrupt:
        print("验证被中断。", file=sys.stderr)
        return 130
    except Exception as exc:
        print(
            "验证异常终止：" + type(exc).__name__ + ": " + _sanitize_text(exc, 300),
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
