#!/usr/bin/env python3
"""Build self-contained offline study HTML from a small JSON manifest.

The builder validates the manifest and unit files first, then renders HTML
in memory and only writes the site after the full build has passed its checks.
It never reads a PDF itself; PDF inspection is handled by inspect_pdf.py and
extract_pdf.py, and the extracted content is curated in the JSON files.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import csv
import html
import io
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote, unquote, unquote_to_bytes, urlsplit


TOOL_NAME = "textbook-pdf-to-study-html"
TOOL_VERSION = "0.1.0"
SCHEMA = 1
KATEX_VERSION = "0.16.11"

SKILL_DIR = Path(__file__).resolve().parent.parent
ASSETS_DIR = SKILL_DIR / "assets"
KATEX_DIR = ASSETS_DIR / "katex"
KATEX_CSS_PATH = KATEX_DIR / "katex.min.css"
KATEX_JS_PATH = KATEX_DIR / "katex.min.js"
KATEX_AUTORENDER_PATH = KATEX_DIR / "auto-render.min.js"
KATEX_LICENSE_PATH = KATEX_DIR / "LICENSE"
STUDY_CSS_PATH = ASSETS_DIR / "courseware.css"
STUDY_JS_PATH = ASSETS_DIR / "courseware.js"
RENDER_KATEX_JS_PATH = Path(__file__).resolve().parent / "render_katex.js"

ID_RE = re.compile(r"^[^\W_][\w.-]*$", re.UNICODE)
FILE_RE = re.compile(r"^[^\W_][\w.-]*\.html$", re.UNICODE)
UNIT_KINDS = ("section", "merged", "split", "chapter-review")
BLOCK_KINDS = (
    "part",
    "text",
    "source",
    "note",
    "definition",
    "theorem",
    "example",
    "proof",
    "warning",
    "summary",
    "check",
    "exercise",
    "quiz",
    "custom",
    "extension",
)
BOX_KINDS = frozenset(
    {
        "source",
        "definition",
        "theorem",
        "example",
        "note",
        "proof",
        "warning",
        "summary",
        "custom",
        "check",
        "exercise",
        "quiz",
    }
)
ORIGIN_BLOCKS = frozenset({"source", "definition", "theorem", "example", "proof"})
ITEM_BLOCK_KINDS = frozenset({"check", "exercise", "quiz"})
REVIEW_ROLES = ("knowledge-map", "pitfalls", "quiz", "checklist")
ITEM_TYPES = ("choice", "judge", "fill", "calc", "proof", "thinking")
ITEM_TYPE_LABELS = {
    "choice": "选择题",
    "judge": "判断题",
    "fill": "填空题",
    "calc": "计算题",
    "proof": "证明题",
    "thinking": "思考题",
}
ALLOWED_IMAGE_SUFFIXES = {".svg", ".png", ".jpg", ".jpeg", ".webp", ".gif"}
IMAGE_MIME = {
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}
ALLOWED_DATA_IMAGE_MIMES = {
    "image/svg+xml",
    "image/png",
    "image/jpeg",
    "image/webp",
    "image/gif",
}

# Tags that must never appear in authored rich HTML. Scripts, styles, forms,
# frames, embedded objects, media, and raw-text elements are all excluded so
# that the generated page stays self-contained and script-free outside our own
# fixed courseware code.
BANNED_CONTENT_TAGS = frozenset(
    """
    html head body script style link meta base
    iframe frame frameset noframes portal fencedframe
    object embed applet param bgsound
    form input button select option optgroup textarea fieldset datalist output keygen
    video audio source track picture canvas map area
    template noscript plaintext xmp listing noembed
    handler listener
    image feimage foreignobject
    animate animatemotion animatetransform animatecolor
    set discard
    command isindex
    """.split()
)
BANNED_CONTENT_TAGS = frozenset(tag.lower() for tag in BANNED_CONTENT_TAGS)

BANNED_CONTENT_ATTRS = frozenset(
    {
        "srcset",
        "imagesrcset",
        "poster",
        "background",
        "ping",
        "lowsrc",
        "dynsrc",
        "longdesc",
        "manifest",
        "profile",
        "icon",
        "codebase",
        "archive",
        "classid",
        "data",
        "action",
        "formaction",
        "form",
        "http-equiv",
        "srcdoc",
        "allow",
        "allowfullscreen",
        "ismap",
    }
)

CSS_URL_ATTRS = frozenset(
    {
        "style",
        "fill",
        "stroke",
        "filter",
        "clip-path",
        "mask",
        "marker",
        "marker-start",
        "marker-mid",
        "marker-end",
        "cursor",
        "color-profile",
    }
)

MATH_IGNORED_TAGS = frozenset(
    {
        "script",
        "style",
        "pre",
        "code",
        "textarea",
        "option",
        "noscript",
        "svg",
        "math",
        "title",
    }
)

URL_FUNC_RE = re.compile(
    r"url\s*\(\s*(?P<q>['\"]?)(?P<target>.*?)(?P=q)\s*\)",
    re.IGNORECASE | re.DOTALL,
)
RAW_URL_FUNC_RE = re.compile(r"url\s*\(\s*(['\"]?)(.*?)\1\s*\)", re.IGNORECASE | re.DOTALL)


class BuildError(Exception):
    """A validation, rendering, or output error safe to show to the author."""


def esc(value: object) -> str:
    """Escape text for HTML text nodes."""
    return html.escape(str(value), quote=False)


def attr(value: object) -> str:
    """Escape text for a double-quoted HTML attribute."""
    return html.escape(str(value), quote=True)


def file_href(filename: str) -> str:
    return quote(filename, safe="")


def write_utf8(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def read_text_file(path: Path, label: str) -> str:
    try:
        return path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        raise BuildError(f"找不到 {label}：{path}") from None
    except IsADirectoryError:
        raise BuildError(f"{label} 不是文件：{path}") from None
    except UnicodeDecodeError as exc:
        raise BuildError(f"{label} 不是 UTF-8 文本（{path}）：{exc}") from None
    except OSError as exc:
        raise BuildError(f"无法读取 {label}（{path}）：{exc}") from None


def read_json_file(path: Path, label: str) -> object:
    text = read_text_file(path, label)
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise BuildError(
            f"{label} 不是合法 JSON：{path}（第 {exc.lineno} 行第 {exc.colno} 列：{exc.msg}）"
        ) from None


def require_dict(value: object, where: str) -> dict:
    if not isinstance(value, dict):
        raise BuildError(f"{where} 必须是 JSON 对象")
    return value


def require_list(value: object, where: str) -> list:
    if not isinstance(value, list):
        raise BuildError(f"{where} 必须是 JSON 数组")
    return value


def required_text(obj: dict, key: str, where: str) -> str:
    if key not in obj:
        raise BuildError(f"{where} 缺少必填字段 {key!r}")
    value = obj[key]
    if not isinstance(value, str) or not value.strip():
        raise BuildError(f"{where}.{key} 必须是非空字符串")
    return value.strip()


def optional_text(obj: dict, key: str, where: str) -> str | None:
    if key not in obj or obj[key] is None:
        return None
    value = obj[key]
    if not isinstance(value, str) or not value.strip():
        raise BuildError(f"{where}.{key} 如果提供，必须是非空字符串；不要留空")
    return value.strip()


def optional_bool(obj: dict, key: str, where: str, default: bool = False) -> bool:
    if key not in obj:
        return default
    value = obj[key]
    if not isinstance(value, bool):
        raise BuildError(f"{where}.{key} 必须是 true 或 false")
    return value


def optional_positive_int(obj: dict, key: str, where: str) -> int | None:
    if key not in obj or obj[key] is None:
        return None
    value = obj[key]
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise BuildError(f"{where}.{key} 必须是正整数")
    return value


def read_pages(obj: dict, key: str, where: str) -> str | None:
    if key not in obj or obj[key] is None:
        return None
    value = obj[key]
    if isinstance(value, bool):
        raise BuildError(f"{where}.{key} 必须是非空字符串或正整数")
    if isinstance(value, int):
        if value < 1:
            raise BuildError(f"{where}.{key} 必须是正整数")
        return str(value)
    if not isinstance(value, str) or not value.strip():
        raise BuildError(f"{where}.{key} 必须是非空字符串或正整数")
    return value.strip()


def require_page_pair(obj: dict, where: str, *, required: bool = True) -> tuple[str | None, str | None]:
    printed = read_pages(obj, "printed_pages", where)
    pdf = read_pages(obj, "pdf_pages", where)
    if printed is None or pdf is None:
        if required:
            raise BuildError(
                f"{where} 必须同时填写 printed_pages 与 pdf_pages（原书页码和 PDF 页码都要有）"
            )
        if printed is None and pdf is None:
            return None, None
        raise BuildError(
            f"{where} 的 printed_pages 与 pdf_pages 要么都填写，要么都省略；不能只填一个"
        )
    return printed, pdf


def require_pages_any(obj: dict, where: str) -> tuple[str | None, str | None]:
    printed = read_pages(obj, "printed_pages", where)
    pdf = read_pages(obj, "pdf_pages", where)
    if printed is None and pdf is None:
        raise BuildError(f"{where} 至少需要 printed_pages 或 pdf_pages")
    return printed, pdf


def normalize_section_number(value: str) -> str:
    number = value.strip()
    while number.startswith("§"):
        number = number[1:].lstrip()
    return number.strip()


def unique_casefold(value: str, seen: set[str]) -> bool:
    folded = value.casefold()
    if folded in seen:
        return False
    seen.add(folded)
    return True


def page_pair_text(printed: str | None, pdf: str | None) -> str:
    parts: list[str] = []
    if printed:
        parts.append(f"原书 p.{printed}")
    if pdf:
        parts.append(f"PDF 第 {pdf} 页")
    return "；".join(parts) if parts else "未标注页码"


def compact_section_numbers(numbers: list[str]) -> str:
    """Compact 1.1, 1.2, 1.3 -> 1.1–1.3, leave irregular labels alone."""
    compacted: list[str] = []
    start_num: int | None = None
    prev_num: int | None = None
    prefix = ""

    def flush() -> None:
        nonlocal start_num, prev_num, prefix
        if start_num is None or prev_num is None:
            return
        if start_num == prev_num:
            compacted.append(f"{prefix}{start_num}")
        else:
            compacted.append(f"{prefix}{start_num}–{prev_num}")
        start_num = None
        prev_num = None
        prefix = ""

    for raw in numbers:
        match = re.fullmatch(r"(.*?)(\d+)", raw)
        if match:
            current_prefix = match.group(1)
            number = int(match.group(2))
            if start_num is not None and prefix == current_prefix and number == prev_num + 1:
                prev_num = number
            else:
                flush()
                prefix = current_prefix
                start_num = number
                prev_num = number
        else:
            flush()
            compacted.append(raw)
    flush()
    return "、".join(compacted)


def join_english_or_chinese(items: list[str], sep: str = "、") -> str:
    return sep.join(item for item in items if item)


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def new_warning_list() -> list[dict]:
    return []


def add_warning(warnings: list[dict], unit_id: str | None, code: str, message: str) -> None:
    warnings.append({"unit": unit_id, "code": code, "message": message})


def tool_version_string() -> str:
    return f"{TOOL_NAME} {TOOL_VERSION}"


# ---------------------------------------------------------------------------
# Manifest, unit, block, and item validation
# ---------------------------------------------------------------------------

ALLOWED_MANIFEST_KEYS = {"schema", "book", "output_dir", "units"}
ALLOWED_BOOK_KEYS = {
    "title",
    "short_title",
    "author",
    "edition",
    "language",
    "usage_note",
    "source_note",
    "notation",
    "macros",
}
ALLOWED_UNIT_KEYS = {
    "id",
    "kind",
    "number",
    "title",
    "file",
    "chapter",
    "sections",
    "printed_pages",
    "pdf_pages",
    "estimated_minutes",
    "subtitle",
    "goals",
    "lead",
    "blocks",
    "no_exercises",
    "part",
    "parts",
}
ALLOWED_CHAPTER_KEYS = {"id", "label", "title", "review_required"}
ALLOWED_SECTION_KEYS = {"number", "title", "printed_pages", "pdf_pages"}
ALLOWED_BLOCK_KEYS = {
    "kind",
    "title",
    "lead",
    "label",
    "printed_pages",
    "pdf_pages",
    "body",
    "items",
    "section",
    "role",
    "origin",
    "source",
}
ALLOWED_ITEM_KEYS = {
    "label",
    "type",
    "prompt",
    "options",
    "hint",
    "answer",
    "answer_source",
    "tag",
}

BODY_REQUIRED_KINDS = frozenset(
    {
        "text",
        "source",
        "note",
        "definition",
        "theorem",
        "example",
        "proof",
        "warning",
        "summary",
        "custom",
        "extension",
    }
)
EDITORIAL_ROLE_KINDS = frozenset({"note", "warning", "summary", "custom"})
TEXTBOOK_ONLY_ORIGIN_KINDS = frozenset({"source", "definition", "theorem"})
LANGUAGE_RE = re.compile(r"^[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8})*$")


def check_allowed_keys(obj: dict, allowed: set[str] | frozenset[str], where: str) -> None:
    unknown = sorted(key for key in obj if key not in allowed)
    if unknown:
        raise BuildError(
            f"{where} 包含未知字段：{', '.join(unknown)}。"
            f"允许的字段为：{', '.join(sorted(allowed))}。请检查拼写，不要留下无效字段"
        )


def validate_book(raw: object, where: str) -> dict:
    obj = require_dict(raw, where)
    check_allowed_keys(obj, ALLOWED_BOOK_KEYS, where)
    title = required_text(obj, "title", where)
    short_title = optional_text(obj, "short_title", where) or title
    author = optional_text(obj, "author", where)
    edition = optional_text(obj, "edition", where)
    language = optional_text(obj, "language", where) or "zh-CN"
    if not LANGUAGE_RE.fullmatch(language):
        raise BuildError(f"{where}.language 不是合理的语言标签，例如 zh-CN 或 en")
    usage_note = optional_text(obj, "usage_note", where)
    source_note = required_text(obj, "source_note", where)

    notation: list[str] = []
    if "notation" in obj and obj["notation"] is not None:
        notation_raw = require_list(obj["notation"], f"{where}.notation")
        for index, entry in enumerate(notation_raw):
            entry_where = f"{where}.notation[{index}]"
            if not isinstance(entry, str) or not entry.strip():
                raise BuildError(f"{entry_where} 必须是非空字符串")
            notation.append(entry.strip())

    macros: dict[str, str] = {}
    if "macros" in obj and obj["macros"] is not None:
        macro_obj = require_dict(obj["macros"], f"{where}.macros")
        for key, value in macro_obj.items():
            if not isinstance(key, str) or not key.strip():
                raise BuildError(f"{where}.macros 的键必须是非空字符串")
            if not key.startswith("\\") or len(key) < 2 or any(ch.isspace() for ch in key):
                raise BuildError(
                    f"{where}.macros 的键 {key!r} 必须是以单个反斜杠开头的宏名，"
                    "例如 '\\\\R'（JSON 中写 \"\\\\R\"）"
                )
            if not isinstance(value, str):
                raise BuildError(f"{where}.macros[{key!r}] 的值必须是字符串（TeX 宏内容）")
            macros[key] = value

    return {
        "title": title,
        "short_title": short_title,
        "author": author,
        "edition": edition,
        "language": language,
        "usage_note": usage_note,
        "source_note": source_note,
        "notation": notation,
        "macros": macros,
    }


def validate_chapter(raw: object, where: str) -> dict:
    obj = require_dict(raw, where)
    check_allowed_keys(obj, ALLOWED_CHAPTER_KEYS, where)
    return {
        "id": required_text(obj, "id", where),
        "label": required_text(obj, "label", where),
        "title": required_text(obj, "title", where),
        "review_required": optional_bool(obj, "review_required", where, True),
    }


def validate_sections(raw: object, where: str) -> list[dict]:
    items = require_list(raw, where)
    result: list[dict] = []
    seen_numbers: set[str] = set()
    for index, entry in enumerate(items):
        entry_where = f"{where}[{index}]"
        obj = require_dict(entry, entry_where)
        check_allowed_keys(obj, ALLOWED_SECTION_KEYS, entry_where)
        number = required_text(obj, "number", entry_where)
        normalized = normalize_section_number(number)
        if not normalized:
            raise BuildError(f"{entry_where}.number 去掉前导 § 后为空")
        if not unique_casefold(normalized, seen_numbers):
            raise BuildError(f"{where} 中节号 {number!r} 重复（忽略大小写）")
        title = required_text(obj, "title", entry_where)
        printed, pdf = require_page_pair(obj, entry_where, required=True)
        result.append(
            {
                "number": normalized,
                "title": title,
                "printed_pages": printed,
                "pdf_pages": pdf,
            }
        )
    return result


def _item_label_prefix(block_kind: str, unit_kind: str) -> str:
    if block_kind == "check":
        return "小检"
    if block_kind == "quiz":
        return "综合自测" if unit_kind == "chapter-review" else "自测"
    raise ValueError("label prefix is only defined for check and quiz blocks")


def validate_items(
    raw_items: object,
    block_kind: str,
    unit_kind: str,
    where: str,
    label_counters: dict[str, int],
) -> list[dict]:
    if block_kind not in ITEM_BLOCK_KINDS:
        raise ValueError("validate_items called for a non-item block kind")
    entries = require_list(raw_items, where)
    if not entries:
        raise BuildError(f"{where} 必须至少包含一道题")

    result: list[dict] = []
    prefix = _item_label_prefix(block_kind, unit_kind) if block_kind in ("check", "quiz") else None
    for index, entry in enumerate(entries):
        entry_where = f"{where}[{index}]"
        obj = require_dict(entry, entry_where)
        check_allowed_keys(obj, ALLOWED_ITEM_KEYS, entry_where)

        item_type = required_text(obj, "type", entry_where)
        if item_type not in ITEM_TYPES:
            raise BuildError(
                f"{entry_where}.type 必须是以下之一：{', '.join(ITEM_TYPES)}；当前为 {item_type!r}"
            )
        prompt = required_text(obj, "prompt", entry_where)
        answer = required_text(obj, "answer", entry_where)
        hint = optional_text(obj, "hint", entry_where)
        tag = optional_text(obj, "tag", entry_where)
        label = optional_text(obj, "label", entry_where)
        answer_source = optional_text(obj, "answer_source", entry_where)

        options: list[str] | None = None
        if item_type == "choice":
            if "options" not in obj:
                raise BuildError(f"{entry_where} 是选择题，必须提供 options")
            options_raw = require_list(obj["options"], f"{entry_where}.options")
            if not (2 <= len(options_raw) <= 26):
                raise BuildError(
                    f"{entry_where}.options 必须有 2–26 个选项（当前 {len(options_raw)} 个）"
                )
            options = []
            for option_index, option in enumerate(options_raw):
                if not isinstance(option, str) or not option.strip():
                    raise BuildError(
                        f"{entry_where}.options[{option_index}] 必须是非空字符串"
                    )
                options.append(option.strip())
        elif "options" in obj:
            raise BuildError(
                f"{entry_where} 是 {item_type} 题，不能填写 options；只有选择题可以设置选项"
            )

        if label is None:
            if block_kind == "exercise":
                raise BuildError(f"{entry_where} 是教材习题项，必须提供 label（原题编号）")
            # Count every check/quiz item, including explicitly labelled ones, so
            # automatic numbering advances predictably and does not restart in
            # each block. Explicit labels themselves are never replaced.
            assert prefix is not None
            label_counters[prefix] = label_counters.get(prefix, 0) + 1
            label = f"{prefix} {label_counters[prefix]}"
        elif block_kind in ("check", "quiz") and prefix is not None:
            label_counters[prefix] = label_counters.get(prefix, 0) + 1

        if answer_source is None:
            answer_source = "编者解析" if block_kind == "check" else "编者解答"

        result.append(
            {
                "label": label,
                "type": item_type,
                "prompt": prompt,
                "options": options,
                "hint": hint,
                "answer": answer,
                "answer_source": answer_source,
                "tag": tag,
            }
        )
    return result


def validate_block(
    raw: object,
    where: str,
    unit_kind: str,
    section_numbers: list[str],
    label_counters: dict[str, int],
) -> dict:
    obj = require_dict(raw, where)
    check_allowed_keys(obj, ALLOWED_BLOCK_KEYS, where)
    kind = required_text(obj, "kind", where)
    if kind not in BLOCK_KINDS:
        raise BuildError(
            f"{where}.kind 必须是以下之一：{', '.join(BLOCK_KINDS)}；当前为 {kind!r}"
        )
    title = required_text(obj, "title", where)

    if kind == "part" and unit_kind != "merged":
        raise BuildError(
            f"{where} 是 part 块，但 part 只能用于 kind=\"merged\" 的合并单元"
        )
    if kind not in BOX_KINDS and "label" in obj:
        raise BuildError(
            f"{where} 的 kind={kind} 不支持 label 字段（label 只用于卡片式内容块）"
        )
    label = optional_text(obj, "label", where) if kind in BOX_KINDS else None

    role = optional_text(obj, "role", where) if "role" in obj else None
    if role is not None:
        if unit_kind != "chapter-review":
            raise BuildError(
                f"{where}.role 只能用于章末复习单元；当前单元 kind 为 {unit_kind}"
            )
        if role not in REVIEW_ROLES:
            raise BuildError(
                f"{where}.role 必须是以下之一：{', '.join(REVIEW_ROLES)}；当前为 {role!r}"
            )
        if role == "quiz":
            if kind != "quiz":
                raise BuildError(f"{where} 的 role=\"quiz\" 必须使用 kind=\"quiz\"")
        elif kind not in EDITORIAL_ROLE_KINDS:
            raise BuildError(
                f"{where} 的 role={role!r} 应使用编者性卡片 kind，"
                f"可选：{', '.join(sorted(EDITORIAL_ROLE_KINDS))}；当前为 {kind!r}"
            )

    lead = optional_text(obj, "lead", where) if "lead" in obj else None

    body: str | None = None
    if "body" in obj:
        raw_body = obj["body"]
        if not isinstance(raw_body, str) or not raw_body.strip():
            raise BuildError(f"{where}.body 如果提供，必须是非空字符串（允许 HTML 与公式）")
        body = raw_body.strip()
    if kind in BODY_REQUIRED_KINDS and body is None:
        raise BuildError(f"{where} 的 kind={kind} 需要非空 body")

    printed = read_pages(obj, "printed_pages", where)
    pdf = read_pages(obj, "pdf_pages", where)
    origin: str | None = None
    source_field: str | None = None

    if kind in ORIGIN_BLOCKS:
        if "source" in obj:
            raise BuildError(f"{where}.source 字段只用于 extension 块")
        if "origin" in obj:
            if obj["origin"] is None:
                raise BuildError(
                    f"{where}.origin 不能为空；省略该字段表示 \"textbook\""
                )
            origin = required_text(obj, "origin", where)
        else:
            origin = "textbook"
        if origin not in ("textbook", "editor"):
            raise BuildError(f"{where}.origin 必须是 \"textbook\" 或 \"editor\"")
        if kind in TEXTBOOK_ONLY_ORIGIN_KINDS and origin != "textbook":
            raise BuildError(
                f"{where} 的 kind={kind} 只能用于原书内容；编者补写的定义、定理或原文请改用 note/custom/extension 等块"
            )
        if kind in ("definition", "theorem") and label is None:
            raise BuildError(f"{where} 的 kind={kind} 必须提供 label（如“定理 2.1”）")
        if origin == "editor" and (printed is not None or pdf is not None):
            raise BuildError(
                f"{where} 是编者例题/编者补证，不要填写 printed_pages/pdf_pages；"
                "原书页码只用于原书内容，可在正文里说明改编依据"
            )
        if origin == "textbook" and printed is None:
            raise BuildError(
                f"{where} 的原书 {kind} 必须提供 printed_pages（原书页码）"
            )
    elif kind == "extension":
        origin = required_text(obj, "origin", where)
        if origin not in ("textbook", "editor"):
            raise BuildError(f"{where}.origin 必须是 \"textbook\" 或 \"editor\"")
        source_field = required_text(obj, "source", where)
        if origin == "editor" and (printed is not None or pdf is not None):
            raise BuildError(
                f"{where} 是编者补充内容，不要填写 printed_pages/pdf_pages；"
                "来源性质请写进 source 字段"
            )
        if origin == "textbook" and printed is None:
            raise BuildError(
                f"{where} 的原书拓展内容必须提供 printed_pages（原书页码）"
            )
    else:
        if "origin" in obj:
            raise BuildError(
                f"{where}.origin 只用于原书/编者标记类块（source、definition、theorem、example、proof、extension）"
            )
        if "source" in obj:
            raise BuildError(f"{where}.source 字段只用于 extension 块")

    section: str | None = None
    if "section" in obj and obj["section"] is not None:
        raw_section = optional_text(obj, "section", where)
        if raw_section is None:
            raise BuildError(f"{where}.section 不能为空")
        section = normalize_section_number(raw_section)
        if section not in section_numbers:
            raise BuildError(
                f"{where}.section={raw_section!r} 不在本单元 sections 列表中："
                f"{', '.join(section_numbers) or '（空）'}"
            )
    if kind == "part" and section is None:
        raise BuildError(f"{where} 是 part 块，必须填写 section 以标明它对应哪个小节")

    items: list[dict] = []
    if kind in ITEM_BLOCK_KINDS:
        if "items" not in obj:
            raise BuildError(f"{where} 的 kind={kind} 必须提供非空 items 数组")
        items = validate_items(obj["items"], kind, unit_kind, f"{where}.items", label_counters)
    elif "items" in obj:
        raise BuildError(f"{where} 的 kind={kind} 不允许 items；items 只用于 check/exercise/quiz")

    return {
        "kind": kind,
        "title": title,
        "lead": lead,
        "label": label,
        "printed_pages": printed,
        "pdf_pages": pdf,
        "body": body,
        "items": items,
        "section": section,
        "role": role,
        "origin": origin,
        "source": source_field,
    }


def validate_unit(
    raw: object,
    where: str,
    source_label: str,
    base_dir: Path,
    seen_ids: set[str],
    seen_files: set[str],
    seen_numbers: set[str],
) -> dict:
    obj = require_dict(raw, where)
    check_allowed_keys(obj, ALLOWED_UNIT_KEYS, where)

    unit_id = required_text(obj, "id", where)
    if not ID_RE.fullmatch(unit_id):
        raise BuildError(
            f"{where}.id={unit_id!r} 不安全；请使用字母/数字/汉字开头，只含字母数字、下划线、点和连字符"
        )
    if unit_id.casefold() in seen_ids:
        raise BuildError(f"{where}.id={unit_id!r} 与其他单元重复（忽略大小写）")

    kind = required_text(obj, "kind", where)
    if kind not in UNIT_KINDS:
        raise BuildError(
            f"{where}.kind 必须是以下之一：{', '.join(UNIT_KINDS)}；当前为 {kind!r}"
        )

    number = required_text(obj, "number", where)
    if number.casefold() in seen_numbers:
        raise BuildError(f"{where}.number={number!r} 与其他单元重复（忽略大小写）")
    title = required_text(obj, "title", where)

    file_name = optional_text(obj, "file", where) or f"{unit_id}.html"
    if not FILE_RE.fullmatch(file_name):
        raise BuildError(
            f"{where}.file={file_name!r} 不安全；文件名必须以字母/数字/汉字开头，"
            "只含字母数字、下划线、点和连字符，并以 .html 结尾，不能包含空白或路径分隔符"
        )
    if file_name.casefold() == "index.html":
        raise BuildError(f"{where}.file={file_name!r} 与索引页 index.html 冲突，请换一个文件名")
    if file_name.casefold() in seen_files:
        raise BuildError(f"{where}.file={file_name!r} 与其他单元的输出文件重复（忽略大小写）")

    chapter: dict | None = None
    if "chapter" in obj and obj["chapter"] is not None:
        chapter = validate_chapter(obj["chapter"], f"{where}.chapter")
    if kind == "chapter-review" and chapter is None:
        raise BuildError(f"{where} 是 chapter-review 单元，必须填写 chapter（章信息）")

    sections: list[dict] = []
    if "sections" in obj and obj["sections"] is not None:
        sections = validate_sections(obj["sections"], f"{where}.sections")
    if kind == "section" and len(sections) != 1:
        raise BuildError(f"{where} 的 kind=\"section\" 必须恰好包含 1 个 section，当前 {len(sections)} 个")
    if kind == "merged" and len(sections) < 2:
        raise BuildError(f"{where} 的 kind=\"merged\" 必须包含至少 2 个 section，当前 {len(sections)} 个")
    if kind == "split" and len(sections) != 1:
        raise BuildError(f"{where} 的 kind=\"split\" 必须恰好包含 1 个 section，当前 {len(sections)} 个")

    if kind != "split" and ("part" in obj or "parts" in obj):
        raise BuildError(f"{where} 只有在 kind=\"split\" 时才能填写 part 和 parts")

    part: int | None = None
    parts: int | None = None
    if kind == "split":
        part = optional_positive_int(obj, "part", where)
        parts = optional_positive_int(obj, "parts", where)
        if parts is None or part is None:
            raise BuildError(f"{where} 的 kind=\"split\" 必须填写 part 和 parts（拆分总部分数与当前部分）")
        if parts < 2:
            raise BuildError(f"{where}.parts 必须至少为 2，当前为 {parts}")
        if part > parts:
            raise BuildError(f"{where}.part={part} 不能大于 parts={parts}")

    if kind == "chapter-review" and "no_exercises" in obj:
        raise BuildError(
            f"{where}.no_exercises 只用于 section/merged/split 学习页，不能用于章末复习单元"
        )
    no_exercises = optional_bool(obj, "no_exercises", where, False)

    if kind == "split":
        printed_pages, pdf_pages = require_page_pair(obj, where, required=True)
    else:
        printed_pages, pdf_pages = require_page_pair(obj, where, required=False)

    estimated_minutes = optional_positive_int(obj, "estimated_minutes", where)
    subtitle = optional_text(obj, "subtitle", where)
    lead = optional_text(obj, "lead", where)

    if "goals" not in obj:
        raise BuildError(f"{where} 缺少必填字段 'goals'")
    goals_raw = require_list(obj["goals"], f"{where}.goals")
    if not goals_raw:
        raise BuildError(f"{where}.goals 必须至少包含 1 条学习目标")
    goals: list[str] = []
    for index, goal in enumerate(goals_raw):
        if not isinstance(goal, str) or not goal.strip():
            raise BuildError(f"{where}.goals[{index}] 必须是非空字符串")
        goals.append(goal.strip())

    if "blocks" not in obj:
        raise BuildError(f"{where} 缺少必填字段 'blocks'")
    blocks_raw = require_list(obj["blocks"], f"{where}.blocks")
    if not blocks_raw:
        raise BuildError(f"{where}.blocks 不能为空，至少需要 1 个内容块")

    section_numbers = [section["number"] for section in sections]
    label_counters: dict[str, int] = {}
    blocks: list[dict] = []
    for index, block_raw in enumerate(blocks_raw):
        block_where = f"{where}.blocks[{index}]"
        block = validate_block(
            block_raw,
            block_where,
            kind,
            section_numbers,
            label_counters,
        )
        block["_id"] = f"b{index + 1}"
        block["_n"] = index + 1
        for item_index, item in enumerate(block["items"]):
            item["_id"] = f"{block['_id']}-q{item_index + 1}"
        blocks.append(block)

    exercise_blocks = [block for block in blocks if block["kind"] == "exercise"]
    if no_exercises and exercise_blocks:
        raise BuildError(
            f"{where} 设置了 no_exercises=true，但 blocks 中包含 exercise 块；两者不能同时成立"
        )

    if kind == "merged":
        part_blocks = [block for block in blocks if block["kind"] == "part"]
        part_sections = [block["section"] for block in part_blocks]
        if len(part_blocks) != len(sections) or part_sections != section_numbers:
            raise BuildError(
                f"{where} 的合并单元必须为每个 section 按顺序各提供一个 kind=\"part\" 块："
                f"期望节号顺序 {section_numbers}，实际 part 块节号顺序 {part_sections}"
            )

    if kind == "chapter-review":
        role_counts = Counter(block["role"] for block in blocks if block["role"])
        missing_roles = [role for role in REVIEW_ROLES if role_counts[role] == 0]
        if missing_roles:
            raise BuildError(
                f"{where} 的章末复习单元缺少必需角色：{', '.join(missing_roles)}；"
                f"必须具备 {', '.join(REVIEW_ROLES)}"
            )

    return {
        "id": unit_id,
        "kind": kind,
        "number": number,
        "title": title,
        "file": file_name,
        "chapter": chapter,
        "sections": sections,
        "printed_pages": printed_pages,
        "pdf_pages": pdf_pages,
        "estimated_minutes": estimated_minutes,
        "subtitle": subtitle,
        "goals": goals,
        "lead": lead,
        "blocks": blocks,
        "no_exercises": no_exercises,
        "part": part,
        "parts": parts,
        "_source": source_label,
        "_base_dir": base_dir,
        "_warnings": [],
    }


# ---------------------------------------------------------------------------
# Manifest loading, chapter grouping, split groups and content warnings
# ---------------------------------------------------------------------------


def _display_path(path: Path, base_dir: Path) -> str:
    try:
        return path.relative_to(base_dir).as_posix()
    except ValueError:
        return str(path)


def _unit_source(unit: dict) -> str:
    return str(unit.get("_source", unit.get("id", "?")))


def _unit_choices(unit: dict, blocks: list[dict] | None = None) -> int:
    selected = unit["blocks"] if blocks is None else blocks
    return sum(
        1
        for block in selected
        if block["kind"] == "quiz"
        for item in block["items"]
        if item["type"] == "choice"
    )


def _add_unit_warning(warnings: list[dict], unit: dict, code: str, message: str) -> None:
    add_warning(warnings, unit["id"], code, message)
    unit["_warnings"].append(code)


def _warn_quiz_choices(
    warnings: list[dict],
    unit: dict,
    chosen_count: int,
    *,
    label: str,
    review: bool = False,
    allow_upper: bool = True,
) -> None:
    where = f"{unit['id']}（{_unit_source(unit)}）"
    if chosen_count == 0:
        _add_unit_warning(
            warnings,
            unit,
            "QUIZ_NO_CHOICE",
            f"{where} 的{label}没有 type=choice 的选择题；"
            "每节自测建议含 2–4 道关键概念选择题（概念辨析、量词、逆命题/否命题、反例等，而非纯计算）",
        )
        return
    if chosen_count == 1:
        _add_unit_warning(
            warnings,
            unit,
            "QUIZ_FEW_CHOICES",
            f"{where} 的{label}只有 1 道选择题；建议配置 2–4 道关键概念选择题，并人工确认并非纯计算",
        )
        return
    if allow_upper and chosen_count > 4:
        _add_unit_warning(
            warnings,
            unit,
            "QUIZ_TOO_MANY_CHOICES",
            f"{where} 的{label}有 {chosen_count} 道选择题，超过建议的 2–4 道；"
            "请确认这些题足以覆盖关键概念且不是机械重复",
        )


def _merged_quiz_contexts(unit: dict) -> list[tuple[dict, str | None]]:
    """Return (block, section) for each block.

    A block explicitly tagged with a section keeps that attribution. Otherwise
    the latest preceding part block supplies the section. Blocks before the
    first part have no section context.
    """
    result: list[tuple[dict, str | None]] = []
    current: str | None = None
    for block in unit["blocks"]:
        if block["kind"] == "part":
            current = block["section"]
        result.append((block, block["section"] if block["section"] is not None else current))
    return result


def load_manifest(manifest_path: Path, cli_output_dir: str | None) -> dict:
    manifest_path = manifest_path.expanduser().resolve()
    raw = read_json_file(manifest_path, "manifest")
    top = require_dict(raw, f"manifest {manifest_path.name}")
    check_allowed_keys(top, ALLOWED_MANIFEST_KEYS, f"manifest {manifest_path.name}")

    if "schema" not in top:
        raise BuildError("manifest 缺少必填字段 'schema'（当前版本为 1）")
    schema = top["schema"]
    if isinstance(schema, bool) or not isinstance(schema, int) or schema != SCHEMA:
        raise BuildError(f"manifest.schema 必须是整数 {SCHEMA}，当前为 {schema!r}")
    if "book" not in top:
        raise BuildError("manifest 缺少必填字段 'book'")
    book = validate_book(top["book"], "manifest.book")

    manifest_dir = manifest_path.parent
    manifest_output_dir: str | None = None
    if "output_dir" in top and top["output_dir"] is not None:
        manifest_output_dir = optional_text(top, "output_dir", "manifest")
        if manifest_output_dir is None:
            raise BuildError("manifest.output_dir 不能为空")

    if cli_output_dir is not None:
        if not isinstance(cli_output_dir, str) or not cli_output_dir.strip():
            raise BuildError("--output-dir 不能为空字符串")
        out_path = Path(cli_output_dir).expanduser()
        if not out_path.is_absolute():
            out_path = Path.cwd() / out_path
        output_dir = out_path.resolve()
        output_dir_source = "命令行 --output-dir（相对路径按当前工作目录解析）"
    elif manifest_output_dir is not None:
        out_path = Path(manifest_output_dir).expanduser()
        if not out_path.is_absolute():
            out_path = manifest_dir / out_path
        output_dir = out_path.resolve()
        output_dir_source = "manifest.output_dir（相对路径按 manifest 所在目录解析）"
    else:
        raise BuildError(
            "未指定输出目录：请在 manifest 中填写 output_dir，或在命令行提供 --output-dir"
        )
    if output_dir.exists() and not output_dir.is_dir():
        raise BuildError(f"输出路径已存在但不是目录：{output_dir}")

    if "units" not in top:
        raise BuildError("manifest 缺少必填字段 'units'")
    units_cfg = require_list(top["units"], "manifest.units")
    if not units_cfg:
        raise BuildError("manifest.units 必须至少包含一个单元（文件路径或内联对象）")

    seen_ids: set[str] = set()
    seen_files: set[str] = set()
    seen_numbers: set[str] = set()
    units: list[dict] = []
    for index, entry in enumerate(units_cfg):
        if isinstance(entry, str):
            if not entry.strip():
                raise BuildError(f"manifest.units[{index}] 路径不能为空")
            unit_path = Path(entry).expanduser()
            if not unit_path.is_absolute():
                unit_path = manifest_dir / unit_path
            unit_path = unit_path.resolve()
            raw_unit = read_json_file(unit_path, f"单元文件 {entry}")
            source_label = _display_path(unit_path, manifest_dir)
            base_dir = unit_path.parent
        elif isinstance(entry, dict):
            raw_unit = entry
            source_label = f"{manifest_path.name} units[{index}]"
            base_dir = manifest_dir
        else:
            raise BuildError(
                f"manifest.units[{index}] 必须是相对/绝对 JSON 路径字符串，或内联 JSON 对象"
            )

        unit = validate_unit(
            raw_unit,
            source_label,
            source_label,
            base_dir,
            seen_ids,
            seen_files,
            seen_numbers,
        )
        units.append(unit)
        seen_ids.add(unit["id"].casefold())
        seen_files.add(unit["file"].casefold())
        seen_numbers.add(unit["number"].casefold())

    warnings: list[dict] = []
    return {
        "manifest_path": manifest_path,
        "manifest_dir": manifest_dir,
        "book": book,
        "units": units,
        "output_dir": output_dir,
        "output_dir_source": output_dir_source,
        "warnings": warnings,
    }


def build_chapter_groups(units: list[dict]) -> list[dict]:
    """Group units by chapter, preserving first-appearance order.

    Units without a chapter share one trailing-order group whose chapter is
    None. Within each group, units stay in manifest order.
    """
    groups: list[dict] = []
    chapter_map: dict[str, dict] = {}
    unassigned: dict | None = None
    for unit in units:
        chapter = unit["chapter"]
        if chapter is None:
            if unassigned is None:
                unassigned = {
                    "chapter": None,
                    "units": [],
                    "review_unit": None,
                    "review_missing_allowed": False,
                }
                groups.append(unassigned)
            group = unassigned
        else:
            chapter_id = chapter["id"]
            if chapter_id in chapter_map:
                group = chapter_map[chapter_id]
                existing = group["chapter"]
                for key in ("label", "title", "review_required"):
                    if chapter[key] != existing[key]:
                        raise BuildError(
                            f"章节 id={chapter_id!r} 的元数据不一致：单元 "
                            f"{unit['id']}（{_unit_source(unit)}）给出 {key}={chapter[key]!r}，"
                            f"但同一章此前为 {existing[key]!r}；同一章所有单元必须使用相同的 "
                            "label、title 与 review_required"
                        )
            else:
                group = {
                    "chapter": dict(chapter),
                    "units": [],
                    "review_unit": None,
                    "review_missing_allowed": False,
                }
                chapter_map[chapter_id] = group
                groups.append(group)
        group["units"].append(unit)
    return groups


def finalize_chapter_groups(
    groups: list[dict], allow_missing_review: bool, warnings: list[dict]
) -> None:
    for group in groups:
        chapter = group["chapter"]
        reviews = [unit for unit in group["units"] if unit["kind"] == "chapter-review"]
        if chapter is None:
            if reviews:
                raise BuildError(
                    "chapter-review 单元必须带 chapter，但未分章组中出现："
                    + "、".join(unit["id"] for unit in reviews)
                )
            continue
        if len(reviews) > 1:
            raise BuildError(
                f"章节 {chapter['label']} {chapter['title']}（id={chapter['id']!r}）"
                f"出现多个章末复习单元：{'、'.join(unit['id'] for unit in reviews)}；"
                "每章最多只能有一个 chapter-review 单元"
            )
        group["review_unit"] = reviews[0] if reviews else None
        if not reviews and chapter["review_required"]:
            if allow_missing_review:
                group["review_missing_allowed"] = True
                add_warning(
                    warnings,
                    None,
                    "CHAPTER_REVIEW_MISSING",
                    f"{chapter['label']} {chapter['title']}（id={chapter['id']!r}）"
                    "的 review_required=true，但未提供章末复习单元；"
                    "本次因 --allow-missing-review 临时放行。该章的综合复习与四角色内容未自动检查",
                )
            else:
                raise BuildError(
                    f"{chapter['label']} {chapter['title']}（id={chapter['id']!r}）的 "
                    "review_required=true，但 manifest 中没有 kind=\"chapter-review\" 的单元；"
                    "请补充章末复习页，或在确认不需要时把该章的 review_required 设为 false。"
                    "如果只是暂时缺失，可使用 --allow-missing-review，它会保留一条警告"
                )


def collect_review_section_warnings(groups: list[dict], warnings: list[dict]) -> None:
    for group in groups:
        chapter = group["chapter"]
        if chapter is None:
            continue
        covered: set[str] = set()
        for unit in group["units"]:
            if unit["kind"] == "chapter-review":
                continue
            for section in unit["sections"]:
                covered.add(section["number"])
        for unit in group["units"]:
            if unit["kind"] != "chapter-review":
                continue
            for section in unit["sections"]:
                if section["number"] not in covered:
                    _add_unit_warning(
                        warnings,
                        unit,
                        "REVIEW_SECTION_UNKNOWN",
                        f"章末复习单元 {unit['id']}（{_unit_source(unit)}）的 sections "
                        f"列出的覆盖节 §{section['number']} 未出现在本章任何非复习学习单元的 "
                        "sections 中；请检查节号，或从该复习页的 sections 中删除",
                    )


def validate_split_groups(units: list[dict]) -> list[dict]:
    by_key: dict[tuple[str | None, str], list[tuple[int, dict]]] = defaultdict(list)
    for index, unit in enumerate(units):
        if unit["kind"] != "split":
            continue
        chapter = unit["chapter"]
        chapter_id = chapter["id"] if chapter is not None else None
        section = unit["sections"][0]
        by_key[(chapter_id, section["number"])].append((index, unit))

    groups: list[dict] = []
    for key, entries in by_key.items():
        chapter_id, section_number = key
        first = entries[0][1]
        parts = first["parts"]
        assert parts is not None
        part_labels = "、".join(
            f"{unit['id']}（第 {unit['part']}/{unit['parts']} 部分）" for _, unit in entries
        )
        for _, unit in entries:
            if unit["parts"] != parts:
                raise BuildError(
                    f"同一个小节 §{section_number} 的拆分计划不一致：{part_labels}；"
                    "同节的各拆分页必须使用相同的 parts 总数"
                )
            their_section = unit["sections"][0]
            expected_section = first["sections"][0]
            for field in ("title", "printed_pages", "pdf_pages"):
                if their_section[field] != expected_section[field]:
                    raise BuildError(
                        f"同一个小节 §{section_number} 的各拆分页 sections[0].{field} 不一致："
                        f"单元 {unit['id']} 为 {their_section[field]!r}，"
                        f"单元 {first['id']} 为 {expected_section[field]!r}。"
                        "拆分页的 sections 条目应描述同一个完整小节（标题与整节页码保持一致）；"
                        "本部分自己的页码请写在单元级 printed_pages / pdf_pages"
                    )
            if unit["no_exercises"] != first["no_exercises"]:
                raise BuildError(
                    f"同一个小节 §{section_number} 的各拆分页 no_exercises 必须一致："
                    f"{part_labels}；该标志表示原小节是否有习题"
                )

        expected_parts = list(range(1, parts + 1))
        if len(entries) != parts:
            present = sorted(unit["part"] or 0 for _, unit in entries)
            missing = [number for number in expected_parts if number not in present]
            duplicates = sorted(
                {number for number in present if present.count(number) > 1}
            )
            detail: list[str] = []
            if missing:
                detail.append("缺少第 " + "、".join(str(number) for number in missing) + " 部分")
            if duplicates:
                detail.append("重复第 " + "、".join(str(number) for number in duplicates) + " 部分")
            if not detail:
                detail.append(f"实际 part 为 {present}")
            raise BuildError(
                f"小节 §{section_number} 的拆分不完整：parts={parts}，{part_labels}；"
                + "；".join(detail)
                + "。每一个 split 单元都必须补齐完整的 1..parts 拆分页"
            )

        indices = [index for index, _ in entries]
        actual_parts = [unit["part"] for _, unit in entries]
        if actual_parts != expected_parts or indices != list(
            range(indices[0], indices[0] + parts)
        ):
            raise BuildError(
                f"小节 §{section_number} 的拆分页未按顺序连续放在 manifest 中："
                f"实际为 {part_labels}。为了让“上一页/下一页”沿拆分顺序阅读，"
                f"请把第 1..{parts} 部分按顺序相邻排列"
            )
        groups.append(
            {
                "chapter_id": chapter_id,
                "section_number": section_number,
                "units": [unit for _, unit in entries],
            }
        )
    return groups


def validate_section_coverage(units: list[dict], split_groups: list[dict]) -> None:
    """Each real section may be taught by exactly one section/merged/split group.

    chapter-review units reference sections only to describe the review scope;
    they do not claim new coverage.  Repeated part units of the same split
    group intentionally share one section number and are collapsed to one
    owner by the split group key.
    """
    owners: dict[str, str] = {}

    def claim(number: str, description: str) -> None:
        key = number.casefold()
        if key in owners:
            raise BuildError(
                f"节号 §{number} 被重复覆盖：{owners[key]} 与 {description}。"
                "每个节只能由一个 section（单节页）、一个 merged 单元或一组 split "
                "单元讲解；chapter-review 的 sections 只描述复习范围，可以重复引用。"
                "如果这是同一节的不同难度/版本，请用不同的节号或把它们作为同一单元的 "
                "blocks 组织"
            )
        owners[key] = description

    for unit in units:
        if unit["kind"] in ("chapter-review", "split"):
            continue
        for section in unit["sections"]:
            claim(
                section["number"],
                f"单元 {unit['id']}（{_unit_source(unit)}，kind={unit['kind']}）"
                f"的 section {section['title']!r}",
            )

    for group in split_groups:
        parts = group["units"][0]["parts"]
        unit_list = "、".join(unit["id"] for unit in group["units"])
        claim(
            group["section_number"],
            f"拆分小节 §{group['section_number']}（{parts} 部分：{unit_list}）",
        )


def _require_exercise_warning(
    warnings: list[dict], unit: dict, has_exercise: bool, *, message: str
) -> None:
    if has_exercise or unit["no_exercises"]:
        return
    _add_unit_warning(
        warnings,
        unit,
        "NO_EXERCISE",
        f"{unit['id']}（{_unit_source(unit)}）{message}；若原书确有习题，请补全 exercise 块"
        "（含题干与答案/解析）。只有确认原书此处确实没有习题时，才可设置 "
        "no_exercises: true 来抑制此警告；报告中会记录该标志",
    )


def collect_unit_warnings(
    units: list[dict], split_groups: list[dict], warnings: list[dict]
) -> None:
    for unit in units:
        kind = unit["kind"]
        if kind == "split":
            # Handled per complete split group below so that an exercise set
            # appearing in any part counts for the whole section.
            continue
        blocks = unit["blocks"]
        has_check = any(block["kind"] == "check" for block in blocks)
        if kind in ("section", "merged") and not has_check:
            _add_unit_warning(
                warnings,
                unit,
                "NO_CHECK",
                f"{unit['id']}（{_unit_source(unit)}）没有 kind=\"check\" 的即时小检块；"
                "请在关键概念或易错点后提供可立即作答的检验",
            )

        if kind == "section":
            quizzes = [block for block in blocks if block["kind"] == "quiz"]
            if not quizzes:
                _add_unit_warning(
                    warnings,
                    unit,
                    "NO_QUIZ",
                    f"{unit['id']}（{_unit_source(unit)}）没有 kind=\"quiz\" 的节末自测块；"
                    "每节应有一组带答案与来源的自测",
                )
            else:
                _warn_quiz_choices(
                    warnings,
                    unit,
                    _unit_choices(unit),
                    label="节末自测",
                )
            _require_exercise_warning(
                warnings,
                unit,
                any(block["kind"] == "exercise" for block in blocks),
                message="没有 kind=\"exercise\" 的教材习题块",
            )
        elif kind == "merged":
            contexts = _merged_quiz_contexts(unit)
            for section in unit["sections"]:
                quizzes = [
                    block
                    for block, context_section in contexts
                    if block["kind"] == "quiz" and context_section == section["number"]
                ]
                if not quizzes:
                    _add_unit_warning(
                        warnings,
                        unit,
                        "MERGED_SECTION_WITHOUT_QUIZ",
                        f"合并单元 {unit['id']}（{_unit_source(unit)}）的 §{section['number']}"
                        f"《{section['title']}》没有自己的自测块；请在该 part 下（或显式指定 "
                        "section）提供该节自测，或确认是否应改为其他单元组织方式",
                    )
                    continue
                choice_count = sum(
                    1
                    for block in quizzes
                    for item in block["items"]
                    if item["type"] == "choice"
                )
                _warn_quiz_choices(
                    warnings,
                    unit,
                    choice_count,
                    label=f"§{section['number']}《{section['title']}》的自测",
                )
            _require_exercise_warning(
                warnings,
                unit,
                any(block["kind"] == "exercise" for block in blocks),
                message="没有 kind=\"exercise\" 的教材习题块",
            )
        elif kind == "chapter-review":
            _warn_quiz_choices(
                warnings,
                unit,
                _unit_choices(unit),
                label="本章综合自测",
                allow_upper=False,
            )

    for group in split_groups:
        group_units = group["units"]
        for unit in group_units:
            part = unit["part"]
            parts = unit["parts"]
            assert part is not None and parts is not None
            if not any(block["kind"] == "check" for block in unit["blocks"]):
                _add_unit_warning(
                    warnings,
                    unit,
                    "NO_CHECK",
                    f"拆分单元 {unit['id']}（第 {part}/{parts} 部分，{_unit_source(unit)}）"
                    "没有 kind=\"check\" 的即时小检块；请在适用处提供即时检验",
                )
            if part < parts and any(
                block["kind"] == "quiz" for block in unit["blocks"]
            ):
                _add_unit_warning(
                    warnings,
                    unit,
                    "SPLIT_NONFINAL_QUIZ",
                    f"拆分单元 {unit['id']}（第 {part}/{parts} 部分）包含自测块；"
                    "完整自测应放在最后一部分，以免被误认为该节的完整自测",
                )
            if part > 1 and unit["lead"] is None:
                _add_unit_warning(
                    warnings,
                    unit,
                    "SPLIT_LEAD_MISSING",
                    f"拆分单元 {unit['id']}（第 {part}/{parts} 部分）没有 lead（编者承接回顾）；"
                    "非首部分应在展开时先说明与上一部分的衔接，建议填写 lead",
                )

        final_unit = group_units[-1]
        final_part = final_unit["part"]
        final_parts = final_unit["parts"]
        assert final_part == final_parts
        quizzes = [block for block in final_unit["blocks"] if block["kind"] == "quiz"]
        if not quizzes:
            _add_unit_warning(
                warnings,
                final_unit,
                "NO_QUIZ",
                f"拆分小节 §{group['section_number']} 的最后一部分 {final_unit['id']}"
                f"（{final_part}/{final_parts}）没有自测块；请把该节的完整自测放在最后一部分",
            )
        else:
            _warn_quiz_choices(
                warnings,
                final_unit,
                sum(
                    1
                    for block in quizzes
                    for item in block["items"]
                    if item["type"] == "choice"
                ),
                label="最后一部分的自测",
            )

        any_exercise = any(
            block["kind"] == "exercise"
            for unit in group_units
            for block in unit["blocks"]
        )
        if not any_exercise:
            _require_exercise_warning(
                warnings,
                final_unit,
                False,
                message=(
                    f"所在拆分小节 §{group['section_number']} 的所有部分（"
                    + "、".join(unit["id"] for unit in group_units)
                    + "）都没有 kind=\"exercise\" 的教材习题块"
                ),
            )


def prepare_model(
    manifest_path: Path,
    cli_output_dir: str | None,
    *,
    allow_missing_review: bool,
    strict: bool,
) -> dict:
    model = load_manifest(manifest_path, cli_output_dir)
    units = model["units"]
    warnings: list[dict] = model["warnings"]
    groups = build_chapter_groups(units)
    model["chapter_groups"] = groups
    finalize_chapter_groups(groups, allow_missing_review, warnings)
    collect_review_section_warnings(groups, warnings)
    split_groups = validate_split_groups(units)
    model["split_groups"] = split_groups
    validate_section_coverage(units, split_groups)
    collect_unit_warnings(units, split_groups, warnings)
    if strict and warnings:
        lines = []
        for warning in warnings:
            unit_label = warning["unit"] or "全局/章节"
            lines.append(f"- [{warning['code']}] {unit_label}: {warning['message']}")
        raise BuildError(
            "--strict 将质量警告视为错误，因此未生成任何文件。警告如下：\n"
            + "\n".join(lines)
        )
    return model


# ---------------------------------------------------------------------------
# Rich HTML, LaTeX and image handling
# ---------------------------------------------------------------------------

MATH_MARKER_PREFIX = "\ue000TXM"
MATH_MARKER_SUFFIX = "\ue001"

VOID_HTML_TAGS = {
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link",
    "meta", "param", "source", "track", "wbr",
}

# Start tags that break out of SVG/MathML in an HTML parser.  Authored inline
# SVG/MathML is deliberately kept to pure foreign content, so these are refused
# while a svg/math ancestor is open.
HTML_BREAKOUT_TAGS = {
    "b", "big", "blockquote", "body", "br", "center", "code", "dd", "div",
    "dl", "dt", "em", "embed", "h1", "h2", "h3", "h4", "h5", "h6", "head",
    "hr", "i", "img", "li", "listing", "menu", "nobr", "ol", "p", "pre",
    "ruby", "s", "small", "span", "strong", "strike", "sub", "sup", "table",
    "tt", "u", "ul", "var", "wbr", "font",
}

ALLOWED_LINK_SCHEMES = {"http", "https", "mailto"}
ALLOWED_IMAGE_SUFFIXES = {".svg", ".png", ".jpg", ".jpeg", ".webp", ".gif"}
DATA_IMAGE_MIME_RE = r"image/(?:svg\+xml|png|jpeg|webp|gif)"
TAG_NAME_RE = re.compile(r"[a-z][a-z0-9_.:-]*\Z")
ATTR_NAME_RE = re.compile(r"[a-z][a-z0-9_.:-]*\Z")
WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")

CSS_COMMENT_RE = re.compile(r"/\*.*?\*/", re.S)
CSS_URL_FUNC_RE = re.compile(r"(?<![A-Za-z0-9_-])url\s*\(", re.I)
CSS_FORBIDDEN_RES = (
    (re.compile(r"@\s*import\b", re.I), "@import"),
    (re.compile(r"(?:^|[^A-Za-z0-9_-])expression\s*\(", re.I), "expression()"),
    (re.compile(r"(?:^|[^A-Za-z0-9_-])(?:-webkit-)?image-set\s*\(", re.I), "image-set()"),
    (re.compile(r"(?:^|[^A-Za-z0-9_-])(?:-webkit-)?cross-fade\s*\(", re.I), "cross-fade()"),
    (re.compile(r"(?:^|[^A-Za-z0-9_-])(?:-webkit-)?image\s*\(", re.I), "image()"),
    (re.compile(r"(?:^|[^A-Za-z0-9_-])(?:-webkit-)?src\s*\(", re.I), "src()"),
    (re.compile(r"(?:^|[^A-Za-z0-9_-])(?:-moz-)?element\s*\(", re.I), "element()"),
    (re.compile(r"javascript\s*:", re.I), "javascript:"),
    (re.compile(r"vbscript\s*:", re.I), "vbscript:"),
    (re.compile(r"behavior\s*:", re.I), "behavior:"),
    (re.compile(r"progid\s*:", re.I), "progid:"),
    (re.compile(r"-moz-binding", re.I), "-moz-binding"),
)


def _text_contains_control(text: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in text)


def _text_contains_whitespace_or_control(text: str) -> bool:
    return any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in text)


def _validate_tag_name(name: str, where: str) -> None:
    if not isinstance(name, str) or not TAG_NAME_RE.fullmatch(name):
        raise BuildError(f"{where} 含有无法识别的标签名 {name!r}；请使用常规 HTML/SVG 标签")


def _attr_local(name: str) -> str:
    """Local part of an HTML or Clark-notation XML attribute name."""
    if name.startswith("{"):
        return name.split("}", 1)[1]
    return name.rsplit(":", 1)[-1]


def _validate_attr_name(name: str, where: str) -> None:
    if not isinstance(name, str) or not ATTR_NAME_RE.fullmatch(name):
        raise BuildError(f"{where} 含有无法识别的属性名 {name!r}；请使用常规 HTML/SVG 属性")


def _validate_link_href(value: object, where: str, label: str) -> str:
    """Validate an ordinary <a href>: fragment, relative path, or http(s)/mailto."""
    if not isinstance(value, str) or value == "":
        raise BuildError(f"{where} 的 {label} 必须是非空字符串")
    if _text_contains_whitespace_or_control(value) or "\\" in value:
        raise BuildError(f"{where} 的 {label} 含有空白、控制字符或反斜杠：{value!r}")
    if value.startswith("//"):
        raise BuildError(f"{where} 的 {label} 不允许协议相对地址（//...）")
    scheme_match = re.match(r"^([A-Za-z][A-Za-z0-9+.-]*):", value)
    if scheme_match:
        scheme = scheme_match.group(1).lower()
        if scheme not in ALLOWED_LINK_SCHEMES:
            raise BuildError(
                f"{where} 的 {label} 使用了不允许的协议 {scheme!r}；"
                "链接只允许 http、https、mailto、相对路径或页内片段"
            )
        if not value[len(scheme_match.group(0)):]:
            raise BuildError(f"{where} 的 {label} 在协议 {scheme} 后没有内容")
        return value
    if value.startswith("/"):
        raise BuildError(f"{where} 的 {label} 不允许绝对路径（{value!r}）")
    try:
        decoded = unquote(value)
    except Exception:
        raise BuildError(f"{where} 的 {label} 无法按 URL 编码解码：{value!r}") from None
    if _text_contains_control(decoded) or "\\" in decoded:
        raise BuildError(f"{where} 的 {label} 解码后含有控制字符或反斜杠")
    if decoded.startswith("/") or WINDOWS_DRIVE_RE.match(decoded):
        raise BuildError(
            f"{where} 的 {label} 解码后是绝对路径或本地路径：{value!r}；只允许相对链接"
        )
    return value


def _validate_fragment_href(
    value: object, where: str, label: str, allow_top: bool = False
) -> str:
    if not isinstance(value, str) or value == "":
        raise BuildError(f"{where} 的 {label} 必须是非空字符串")
    if _text_contains_whitespace_or_control(value) or "\\" in value:
        raise BuildError(f"{where} 的 {label} 含有空白、控制字符或反斜杠：{value!r}")
    if not value.startswith("#"):
        raise BuildError(
            f"{where} 的 {label} 只允许本页片段（以 # 开头），不允许外部或相对资源：{value!r}"
        )
    if len(value) == 1:
        if not allow_top:
            raise BuildError(f"{where} 的 {label} 不能只有 #")
        return value
    return value


def _decode_image_data_url(value: str, where: str, label: str) -> dict:
    raw = value.strip()
    if not raw.lower().startswith("data:"):
        raise BuildError(f"{where} 的 {label} 不是 data:image 图片数据")
    if "\\" in raw or _text_contains_control(raw):
        raise BuildError(f"{where} 的 {label} 的 data URI 含有反斜杠或控制字符")
    header, sep, payload = raw[5:].partition(",")
    if not sep:
        raise BuildError(f"{where} 的 {label} 的 data URI 缺少逗号分隔的数据部分")
    parts = header.split(";")
    mime = parts[0].strip().lower()
    if not re.fullmatch(DATA_IMAGE_MIME_RE, mime):
        raise BuildError(
            f"{where} 的 {label} 的 data URI MIME 必须为 {DATA_IMAGE_MIME_RE}；实际为 {mime!r}"
        )
    params = parts[1:]
    is_base64 = False
    if params and params[-1].strip().lower() == "base64":
        is_base64 = True
        params = params[:-1]
    for param in params:
        if not param.strip().lower().startswith("charset="):
            raise BuildError(
                f"{where} 的 {label} 的 data URI 含有不支持的参数 {param!r}；"
                "只允许 base64 与 charset"
            )
    if is_base64:
        compact = re.sub(r"[ \t\r\n\f]+", "", payload)
        try:
            data = base64.b64decode(compact, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise BuildError(f"{where} 的 {label} 的 base64 图片数据无效：{exc}") from None
    else:
        try:
            data = unquote_to_bytes(payload)
        except Exception as exc:
            raise BuildError(f"{where} 的 {label} 的 data URI 百分号编码无效：{exc}") from None
    if not data:
        raise BuildError(f"{where} 的 {label} 的 data URI 未包含图片字节")
    _validate_image_bytes(data, mime, where, label)
    canonical = "data:" + mime + ";base64," + base64.b64encode(data).decode("ascii")
    return {"mime": mime, "bytes": len(data), "data_url": canonical}


def _validate_image_bytes(data: bytes, mime: str, where: str, label: str) -> None:
    if mime == "image/svg+xml":
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise BuildError(f"{where} 的 {label} 是 SVG，但不是有效的 UTF-8 文本：{exc}") from None
        _validate_svg_xml(text, where, label)
        return
    if mime == "image/png":
        if not data.startswith(b"\x89PNG\r\n\x1a\n"):
            raise BuildError(f"{where} 的 {label} 标为 PNG，但文件签名不符")
    elif mime == "image/jpeg":
        if not data.startswith(b"\xff\xd8\xff"):
            raise BuildError(f"{where} 的 {label} 标为 JPEG，但文件签名不符")
    elif mime == "image/gif":
        if not (data.startswith(b"GIF87a") or data.startswith(b"GIF89a")):
            raise BuildError(f"{where} 的 {label} 标为 GIF，但文件签名不符")
    elif mime == "image/webp":
        if not (len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"):
            raise BuildError(f"{where} 的 {label} 标为 WebP，但文件签名不符")
    else:
        raise BuildError(f"{where} 的 {label} 使用了不支持的图片 MIME：{mime!r}")


def _validate_svg_xml(svg_text: str, where: str, label: str) -> None:
    lower = svg_text.lower()
    for forbidden in ("<!doctype", "<!entity", "<?xml-stylesheet"):
        if forbidden in lower:
            raise BuildError(
                f"{where} 的 {label} 的 SVG 含有禁止的 {forbidden!r}；SVG 必须是自包含的纯 SVG XML"
            )
    try:
        root = ET.fromstring(svg_text)
    except (ET.ParseError, ValueError, RecursionError) as exc:
        raise BuildError(f"{where} 的 {label} 的 SVG 不是合法 XML：{exc}") from None
    root_local = _attr_local(root.tag).lower()
    if root_local != "svg":
        raise BuildError(f"{where} 的 {label} 的 SVG 根元素必须是 <svg>，实际为 {root.tag!r}")
    if root.tag.startswith("{"):
        root_ns = root.tag[1:].split("}", 1)[0]
        if root_ns != "http://www.w3.org/2000/svg":
            raise BuildError(f"{where} 的 {label} 的 SVG 使用了不允许的命名空间 {root_ns!r}")

    def walk(elem: ET.Element) -> None:
        if not isinstance(elem.tag, str):
            raise BuildError(f"{where} 的 {label} 的 SVG 含有无法识别的节点")
        local_tag = _attr_local(elem.tag).lower()
        if local_tag in BANNED_CONTENT_TAGS:
            raise BuildError(f"{where} 的 {label} 的 SVG 含有禁止的元素 <{local_tag}>")
        for raw_name, value in elem.attrib.items():
            local = _attr_local(raw_name).lower()
            if local.startswith("on") and len(local) > 2:
                raise BuildError(f"{where} 的 {label} 的 SVG 含有事件属性 {local!r}")
            if local in BANNED_CONTENT_ATTRS:
                raise BuildError(f"{where} 的 {label} 的 SVG 含有禁止的属性 {local!r}")
            if local in ("base", "src"):
                raise BuildError(f"{where} 的 {label} 的 SVG 不允许属性 {local!r}")
            if local == "href":
                _validate_fragment_href(value, where, f"{label} 的 SVG 属性 {raw_name}")
            elif local == "style" or local in CSS_URL_ATTRS:
                _validate_css_url_context(
                    value, where, f"{label} 的 SVG 属性 {raw_name}"
                )
        for child in elem:
            walk(child)

    walk(root)


def _strip_css_comments(text: str, where: str, label: str) -> str:
    cleaned = CSS_COMMENT_RE.sub("", text)
    if "/*" in cleaned or "*/" in cleaned:
        raise BuildError(f"{where} 的 {label} 含有未闭合或多余的 CSS 注释标记")
    return cleaned


def _validate_css_url_target(target: str, where: str, label: str) -> None:
    value = target.strip()
    if not value:
        raise BuildError(f"{where} 的 {label} 的 url() 不能为空")
    if "\\" in value or _text_contains_control(value):
        raise BuildError(f"{where} 的 {label} 的 url() 含有反斜杠或控制字符")
    if value.startswith("#"):
        if len(value) == 1 or any(ch.isspace() for ch in value):
            raise BuildError(f"{where} 的 {label} 的 url(#...) 片段为空或含空白")
        return
    if value.lower().startswith("data:"):
        _decode_image_data_url(value, where, f"{label} 的 url()")
        return
    raise BuildError(
        f"{where} 的 {label} 的 url() 只允许 #片段 或 data:image/... 图片；"
        f"禁止外部、相对或其它资源：{value[:120]!r}"
    )


def _validate_css_url_functions(cleaned: str, where: str, label: str) -> None:
    position = 0
    while True:
        match = CSS_URL_FUNC_RE.search(cleaned, position)
        if not match:
            return
        i = match.end()
        n = len(cleaned)
        while i < n and cleaned[i].isspace():
            i += 1
        if i >= n:
            raise BuildError(f"{where} 的 {label} 的 url() 未闭合")
        if cleaned[i] in ("'", '"'):
            quote_char = cleaned[i]
            close_quote = cleaned.find(quote_char, i + 1)
            if close_quote == -1:
                raise BuildError(f"{where} 的 {label} 的 url() 字符串未闭合")
            target = cleaned[i + 1:close_quote]
            i = close_quote + 1
            while i < n and cleaned[i].isspace():
                i += 1
            if i >= n or cleaned[i] != ")":
                raise BuildError(f"{where} 的 {label} 的 url(\"...\") 缺少右括号")
            position = i + 1
        else:
            close_paren = cleaned.find(")", i)
            if close_paren == -1:
                raise BuildError(f"{where} 的 {label} 的 url() 未闭合")
            target = cleaned[i:close_paren]
            if any(ch.isspace() or ch in "\"'" or ch == "(" for ch in target):
                raise BuildError(
                    f"{where} 的 {label} 的未加引号 url() 不能含空白、引号或左括号；"
                    "复杂 data URI 请使用 base64 或带引号的写法"
                )
            position = close_paren + 1
        _validate_css_url_target(target, where, label)


def _validate_css_url_context(value: object, where: str, label: str) -> None:
    """Validate a style attribute or SVG presentation attribute."""
    if value is None:
        return
    if not isinstance(value, str):
        raise BuildError(f"{where} 的 {label} 必须是字符串")
    for ch in value:
        code = ord(ch)
        if code == 127 or (code < 32 and ch not in "\t\n\r"):
            raise BuildError(f"{where} 的 {label} 含有控制字符")
    if "\\" in value:
        raise BuildError(f"{where} 的 {label} 不允许反斜杠转义")
    cleaned = _strip_css_comments(value, where, label)
    for pattern, description in CSS_FORBIDDEN_RES:
        if pattern.search(cleaned):
            raise BuildError(f"{where} 的 {label} 含有禁止的 CSS 结构：{description}")
    _validate_css_url_functions(cleaned, where, label)


def _resolve_image(src: object, base_dir: Path, where: str) -> dict:
    if not isinstance(src, str) or not src:
        raise BuildError(f"{where} 的 <img> 必须有非空的 src 属性")
    if "\\" in src or _text_contains_whitespace_or_control(src):
        raise BuildError(
            f"{where} 的 <img> 的 src 不能含空白、控制字符或反斜杠；"
            "文件名请使用相对路径（必要时用 %20）"
        )
    if src.lower().startswith("data:"):
        decoded = _decode_image_data_url(src, where, "<img src>")
        return {
            "data_url": decoded["data_url"],
            "record": {
                "mime": decoded["mime"],
                "bytes": decoded["bytes"],
                "origin": "data",
            },
        }
    if src.startswith("//") or src.startswith("/"):
        raise BuildError(f"{where} 的 <img> 只允许相对路径或 data:image 图片，不允许 {src!r}")
    try:
        parts = urlsplit(src)
    except ValueError as exc:
        raise BuildError(f"{where} 的 <img> 的 src 无法解析：{exc}") from None
    if parts.scheme or parts.netloc:
        raise BuildError(
            f"{where} 的 <img> 的 src 不允许协议或网络地址：{src!r}；图片必须来自本地相对路径或 data URI"
        )
    if parts.query or parts.fragment:
        raise BuildError(f"{where} 的 <img> 的 src 不允许查询串或片段：{src!r}")
    try:
        decoded_path = unquote(parts.path)
    except Exception as exc:
        raise BuildError(f"{where} 的 <img> 的 src 百分号编码无效：{exc}") from None
    if not decoded_path or decoded_path in (".", ".."):
        raise BuildError(f"{where} 的 <img> 的 src 没有有效文件名：{src!r}")
    if _text_contains_control(decoded_path) or "\\" in decoded_path:
        raise BuildError(f"{where} 的 <img> 的 src 解码后含有控制字符或反斜杠")
    if decoded_path.startswith("/") or WINDOWS_DRIVE_RE.match(decoded_path):
        raise BuildError(f"{where} 的 <img> 的 src 解码后是绝对路径：{src!r}")
    if any(ch in decoded_path for ch in "?#"):
        raise BuildError(f"{where} 的 <img> 的 src 解码后不允许包含 ? 或 #")
    try:
        base_root = base_dir.resolve()
        target = (base_dir / decoded_path).resolve()
    except (OSError, RuntimeError) as exc:
        raise BuildError(f"{where} 的 <img> 路径无法解析：{exc}") from None
    try:
        target.relative_to(base_root)
    except ValueError:
        raise BuildError(
            f"{where} 的 <img> 路径越出了该 JSON 所在目录：{src!r}"
        ) from None
    suffix = target.suffix.lower()
    if suffix not in ALLOWED_IMAGE_SUFFIXES:
        raise BuildError(
            f"{where} 的 <img> 后缀 {suffix!r} 不受支持；支持 "
            + "、".join(sorted(ALLOWED_IMAGE_SUFFIXES))
        )
    if not target.exists():
        raise BuildError(f"{where} 的 <img> 文件不存在：{src!r}（解析为 {target}）")
    if not target.is_file():
        raise BuildError(f"{where} 的 <img> 路径不是文件：{src!r}")
    try:
        data = target.read_bytes()
    except OSError as exc:
        raise BuildError(f"{where} 的 <img> 文件无法读取（{src!r}）：{exc}") from None
    mime = IMAGE_MIME[suffix]
    _validate_image_bytes(data, mime, where, f"图片 {src!r}")
    canonical = "data:" + mime + ";base64," + base64.b64encode(data).decode("ascii")
    relative_source = target.relative_to(base_root).as_posix()
    return {
        "data_url": canonical,
        "record": {
            "mime": mime,
            "bytes": len(data),
            "origin": "file",
            "source": relative_source,
        },
    }


def _validate_content_attrs(
    tag: str,
    attrs: list[tuple[str, str | None]],
    where: str,
    inside_foreign: bool,
) -> None:
    if tag in BANNED_CONTENT_TAGS:
        raise BuildError(f"{where} 不允许使用 HTML 标签 <{tag}>")
    if inside_foreign and tag in HTML_BREAKOUT_TAGS:
        raise BuildError(
            f"{where} 的内联 SVG/MathML 中不允许 HTML 元素 <{tag}>；"
            "请把 HTML 标签放在 <svg>/<math> 外，SVG/MathML 内只使用纯 SVG/MathML 元素"
        )
    seen: set[str] = set()
    for name, value in attrs:
        if not isinstance(name, str) or not name:
            raise BuildError(f"{where} 的 <{tag}> 含有无效属性名")
        _validate_attr_name(name, where)
        if name in seen:
            raise BuildError(f"{where} 的 <{tag}> 含有重复属性 {name!r}")
        seen.add(name)
        local = name.rsplit(":", 1)[-1]
        if local.startswith("on") and len(local) > 2:
            raise BuildError(f"{where} 的 <{tag}> 不允许事件属性 {name!r}")
        if local in BANNED_CONTENT_ATTRS:
            raise BuildError(f"{where} 的 <{tag}> 不允许属性 {name!r}")
        if local == "base":
            raise BuildError(f"{where} 的 <{tag}> 不允许属性 {name!r}")
        if local == "href":
            if name not in ("href", "xlink:href"):
                raise BuildError(f"{where} 的 <{tag}> 不允许带自定义前缀的 href 别名 {name!r}")
            if value is None:
                raise BuildError(f"{where} 的 <{tag}> 的 {name} 必须有值")
            if tag == "a":
                _validate_link_href(value, where, f"<{tag}> 的 {name}")
            else:
                _validate_fragment_href(value, where, f"<{tag}> 的 {name}")
        elif local == "src":
            if name != "src" or tag != "img":
                raise BuildError(
                    f"{where} 的 <{tag}> 不允许属性 {name!r}；只有 <img> 可以使用 src"
                )
        elif local == "style" or local in CSS_URL_ATTRS:
            _validate_css_url_context(value, where, f"<{tag}> 的 {name}")


def _parse_display_tag(raw: str, fallback: str) -> str:
    match = re.match(r"<\s*([^\s/>]+)", raw)
    return match.group(1) if match else fallback


def _render_img_tag(
    raw_attrs: list[tuple[str, str | None]],
    processor: "ContentProcessor",
    where: str,
    base_dir: Path,
) -> str:
    src_values = [value for name, value in raw_attrs if name == "src"]
    alt_values = [value for name, value in raw_attrs if name == "alt"]
    if len(src_values) != 1:
        raise BuildError(f"{where} 的 <img> 必须恰好有一个 src 属性")
    if len(alt_values) != 1:
        raise BuildError(f"{where} 的 <img> 必须恰好有一个 alt 属性")
    alt = alt_values[0]
    if not isinstance(alt, str) or not alt.strip():
        raise BuildError(f"{where} 的 <img> 必须有非空的 alt 文本")
    alt = alt.strip()
    resolved = _resolve_image(src_values[0], base_dir, where)
    record = dict(resolved["record"])
    record["alt"] = alt
    processor.add_image(record)

    rendered_parts = ["<img"]
    for name, value in raw_attrs:
        if name == "src":
            value = resolved["data_url"]
        elif name == "alt":
            value = alt
        if value is None:
            rendered_parts.append(f" {name}")
        else:
            rendered_parts.append(f' {name}="{attr(value)}"')
    rendered_parts.append(">")
    return "".join(rendered_parts)


class _RichHTMLParser(HTMLParser):
    def __init__(self, processor: "ContentProcessor", where: str, base_dir: Path):
        super().__init__(convert_charrefs=True)
        self.processor = processor
        self.where = where
        self.base_dir = base_dir
        self.out: list[str] = []
        self.stack: list[dict] = []
        self.ignored_depth = 0

    def _inside_foreign(self) -> bool:
        return any(entry["tag"] in ("svg", "math") for entry in self.stack)

    def _allows_self_closing(self, tag: str) -> bool:
        if tag in VOID_HTML_TAGS or tag in ("svg", "math"):
            return True
        for entry in reversed(self.stack):
            current = entry["tag"]
            if current in ("svg", "math"):
                return True
            if current in ("title", "desc", "annotation-xml"):
                return False
        return False

    def _prepare_tag(
        self, tag: str, attrs: list[tuple[str, str | None]], raw: str
    ) -> str:
        _validate_tag_name(tag, self.where)
        inside_foreign = self._inside_foreign()
        _validate_content_attrs(tag, attrs, self.where, inside_foreign)
        if tag == "img":
            return _render_img_tag(attrs, self.processor, self.where, self.base_dir)
        return raw

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        raw = self.get_starttag_text()
        if raw is None:
            raise BuildError(f"{self.where} 的标签 <{tag}> 无法读取原始形式")
        rendered = self._prepare_tag(tag, attrs, raw)
        self.out.append(rendered)
        if tag in VOID_HTML_TAGS:
            return
        ignored = tag in MATH_IGNORED_TAGS
        display_tag = _parse_display_tag(raw, tag)
        self.stack.append({"tag": tag, "display": display_tag, "ignored": ignored})
        if ignored:
            self.ignored_depth += 1

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        raw = self.get_starttag_text()
        if raw is None:
            raise BuildError(f"{self.where} 的自闭合标签 <{tag}/> 无法读取原始形式")
        rendered = self._prepare_tag(tag, attrs, raw)
        if not self._allows_self_closing(tag):
            raise BuildError(
                f"{self.where}：HTML 非空元素 <{tag}> 不能自闭合；"
                f"请改为 <{tag}>...</{tag}>（只有 void 元素、SVG/MathML 内的元素可自闭合）"
            )
        self.out.append(rendered)

    def handle_endtag(self, tag: str) -> None:
        if tag in VOID_HTML_TAGS:
            raise BuildError(f"{self.where} 不允许 HTML void 元素 <{tag}> 的结束标签 </{tag}>")
        if not self.stack:
            raise BuildError(f"{self.where} 出现多余的结束标签 </{tag}>")
        top = self.stack[-1]
        if top["tag"] != tag:
            raise BuildError(
                f"{self.where} 的结束标签 </{tag}> 与当前未闭合的 <{top['tag']}> 不匹配；"
                "标签必须按顺序显式闭合"
            )
        self.stack.pop()
        if top["ignored"]:
            self.ignored_depth -= 1
        self.out.append(f"</{top['display']}>")

    def handle_data(self, data: str) -> None:
        if self.ignored_depth > 0:
            self.out.append(esc(data))
        else:
            self.out.append(self.processor.scan_text(data, self.where))

    def handle_comment(self, data: str) -> None:
        # Comments never need to survive; dropping them avoids conditional
        # comment/comment-splitting tricks in authored content.
        return

    def handle_decl(self, decl: str) -> None:
        raise BuildError(f"{self.where} 不允许 <!...> 声明（包括 DOCTYPE）")

    def unknown_decl(self, data: str) -> None:
        raise BuildError(f"{self.where} 不允许无法识别的声明 <![...]>")

    def handle_pi(self, data: str) -> None:
        raise BuildError(f"{self.where} 不允许处理指令 <?...?>")


def _clip(text: object, limit: int = 200) -> str:
    value = str(text).strip().replace("\n", " ").replace("\r", " ")
    return value if len(value) <= limit else value[:limit] + "…"


class ContentProcessor:
    """Scans rich HTML for formulas/images and tracks per-page math."""

    def __init__(self, mode: str):
        if mode not in ("prerender", "runtime"):
            raise BuildError(f"内部错误：未知的公式模式 {mode!r}")
        self.mode = mode
        self.marker_salt = secrets.token_hex(8)
        self.marker_prefix = f"{MATH_MARKER_PREFIX}{self.marker_salt}:"
        self.marker_suffix = MATH_MARKER_SUFFIX
        self.formula_index: dict[tuple[str, bool], int] = {}
        self.formulas: list[dict] = []
        self.formula_sources: list[str] = []
        self.rendered_formulas: list[str] | None = None
        self.pages: dict[str, dict] = {}
        self.current_page: dict | None = None

    def begin_page(self, file_name: str) -> None:
        if file_name in self.pages:
            raise BuildError(f"内部错误：页面 {file_name} 被重复处理")
        if self.current_page is not None:
            raise BuildError("内部错误：上一个页面尚未结束")
        self.current_page = {
            "file": file_name,
            "occurrences": 0,
            "has_math": False,
            "formula_keys": set(),
            "images": [],
        }
        self.pages[file_name] = self.current_page

    def end_page(self) -> None:
        if self.current_page is None:
            raise BuildError("内部错误：没有正在处理的页面")
        self.current_page = None

    def add_image(self, record: dict) -> None:
        if self.current_page is None:
            raise BuildError("内部错误：在当前页面之外处理图片")
        self.current_page["images"].append(record)

    def _formula_end(self, text: str, start: int, delimiter: str) -> int:
        depth = 0
        i = start
        n = len(text)
        width = len(delimiter)
        while i < n:
            if depth <= 0 and text.startswith(delimiter, i):
                return i
            ch = text[i]
            if ch == "\\":
                i += 2
            else:
                if ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                i += 1
        return -1

    def _record_formula(self, tex: str, display: bool, where: str) -> str:
        if self.current_page is None:
            raise BuildError("内部错误：在当前页面之外扫描公式")
        key = (tex, display)
        idx = self.formula_index.get(key)
        if idx is None:
            idx = len(self.formulas)
            self.formula_index[key] = idx
            self.formulas.append({"tex": tex, "display": display})
            self.formula_sources.append(where)
        self.current_page["occurrences"] += 1
        self.current_page["has_math"] = True
        self.current_page["formula_keys"].add(idx)
        delimiter = "$$" if display else "$"
        if self.mode == "runtime":
            return delimiter + esc(tex) + delimiter
        return f"{self.marker_prefix}{idx}{self.marker_suffix}"

    def scan_text(self, text: str, where: str) -> str:
        if not text:
            return ""
        parts: list[str] = []
        buffer: list[str] = []

        def flush() -> None:
            if buffer:
                parts.append(esc("".join(buffer)))
                buffer.clear()

        i = 0
        n = len(text)
        while i < n:
            if text.startswith("\\$", i):
                flush()
                parts.append('<span class="tex-escape">$</span>')
                i += 2
                continue
            if text[i] != "$":
                buffer.append(text[i])
                i += 1
                continue
            if text.startswith("$$", i):
                display = True
                delimiter = "$$"
                start = i + 2
            else:
                display = False
                delimiter = "$"
                start = i + 1
            end = self._formula_end(text, start, delimiter)
            if end == -1:
                raise BuildError(
                    f"{where} 有未闭合的{'行间' if display else '行内'}公式定界符 {delimiter}；"
                    "公式必须在同一个文本节点内闭合，字面美元符号请写为 \\$"
                )
            tex = text[start:end]
            if not tex.strip():
                raise BuildError(
                    f"{where} 有空的公式 {delimiter}{delimiter}；请删除空定界符或写入 TeX"
                )
            flush()
            parts.append(self._record_formula(tex, display, where))
            i = end + len(delimiter)
        flush()
        return "".join(parts)

    def process_html(self, raw: str, where: str, base_dir: Path) -> str:
        parser = _RichHTMLParser(self, where, base_dir)
        try:
            parser.feed(raw)
            parser.close()
        except BuildError:
            raise
        except Exception as exc:
            raise BuildError(f"{where} 的 HTML 无法解析：{_clip(exc)}") from None
        if parser.stack:
            unclosed = "、".join(
                f"<{entry['tag']}>" for entry in parser.stack[-6:]
            )
            raise BuildError(f"{where} 有未显式闭合的标签：{unclosed}")
        if parser.ignored_depth != 0:
            raise BuildError(f"{where} 的公式忽略区未正确闭合")
        return "".join(parser.out)

    def replace_markers(self, text: str) -> str:
        if self.mode != "prerender":
            if self.marker_prefix in text:
                raise BuildError("内部错误：runtime 模式页面中出现了预渲染公式标记")
            return text
        if self.marker_prefix not in text:
            return text
        if self.rendered_formulas is None:
            raise BuildError("内部错误：公式尚未预渲染")
        pattern = re.compile(
            re.escape(self.marker_prefix) + r"(\d+)" + re.escape(self.marker_suffix)
        )

        def substitute(match: re.Match) -> str:
            idx = int(match.group(1))
            if idx >= len(self.rendered_formulas):
                raise BuildError("内部错误：页面出现了未知的公式标记")
            display = bool(self.formulas[idx]["display"])
            css_class = "math-display" if display else "math-inline"
            return f'<span class="{css_class}">{self.rendered_formulas[idx]}</span>'

        result = pattern.sub(substitute, text)
        if self.marker_prefix in result:
            raise BuildError("内部错误：公式标记未完全替换")
        return result

    def render_formulas(self, node_command: str, macros: dict) -> None:
        if self.mode != "prerender":
            self.rendered_formulas = []
            return
        if not self.formulas:
            self.rendered_formulas = []
            return
        payload = {
            "macros": macros,
            "formulas": [{"tex": item["tex"], "display": item["display"]} for item in self.formulas],
        }
        try:
            completed = subprocess.run(
                [node_command, str(RENDER_KATEX_JS_PATH)],
                input=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=600,
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise BuildError("公式预渲染超时（600 秒）；请减少公式数量或检查 Node.js") from None
        except OSError as exc:
            raise BuildError(f"无法运行 Node.js 预渲染公式：{exc}") from None
        stdout = completed.stdout.decode("utf-8", errors="replace")
        stderr = completed.stderr.decode("utf-8", errors="replace")
        if completed.returncode != 0:
            raise BuildError(
                f"公式预渲染进程退出码 {completed.returncode}：{_clip(stderr or stdout, 400)}"
            )
        try:
            result = json.loads(stdout)
        except json.JSONDecodeError as exc:
            raise BuildError(
                f"公式预渲染进程返回了非法 JSON：{exc}；{_clip(stdout, 200)}"
            ) from None
        if not isinstance(result, dict) or result.get("version") != KATEX_VERSION:
            raise BuildError(
                f"公式预渲染返回的 KaTeX 版本不符（期望 {KATEX_VERSION}）："
                f"{_clip(result.get('version') if isinstance(result, dict) else result)}"
            )
        rows = result.get("results")
        if not isinstance(rows, list) or len(rows) != len(self.formulas):
            raise BuildError("公式预渲染返回的结果数量与公式数量不一致")
        rendered: list[str] = []
        failures: list[str] = []
        for idx, row in enumerate(rows):
            if not isinstance(row, dict) or row.get("index") != idx or not isinstance(row.get("ok"), bool):
                raise BuildError(f"公式预渲染返回的结果格式无效（第 {idx} 项）")
            if not row["ok"]:
                failures.append(
                    f"#{idx + 1}（{self.formula_sources[idx]}）"
                    f"“{_clip(self.formulas[idx]['tex'], 80)}”：{_clip(row.get('error', '未知错误'))}"
                )
            else:
                html_value = row.get("html")
                if not isinstance(html_value, str) or not html_value:
                    raise BuildError(f"公式预渲染返回的第 {idx + 1} 项没有 HTML")
                rendered.append(html_value)
        if failures:
            shown = "；".join(failures[:5])
            extra = f"；另有 {len(failures) - 5} 个失败" if len(failures) > 5 else ""
            raise BuildError(f"有 {len(failures)} 个公式无法用 KaTeX 排版：{shown}{extra}")
        if len(rendered) != len(self.formulas):
            raise BuildError("内部错误：成功公式数量不符")
        self.rendered_formulas = rendered


PROBE_FORMULA = {"macros": {}, "formulas": [{"tex": "x^2", "display": False}]}


def _probe_node(node_command: str) -> dict:
    try:
        completed = subprocess.run(
            [node_command, str(RENDER_KATEX_JS_PATH)],
            input=json.dumps(PROBE_FORMULA).encode("utf-8"),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=60,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "探测超时（60 秒）"}
    except OSError as exc:
        return {"ok": False, "error": f"无法启动（{exc}）"}
    stdout = completed.stdout.decode("utf-8", errors="replace")
    stderr = completed.stderr.decode("utf-8", errors="replace")
    if completed.returncode != 0:
        return {
            "ok": False,
            "error": f"退出码 {completed.returncode}：{_clip(stderr or stdout, 180)}",
        }
    try:
        data = json.loads(stdout)
    except json.JSONDecodeError as exc:
        return {"ok": False, "error": f"返回非 JSON：{_clip(stdout, 180)}（{exc}）"}
    if not isinstance(data, dict) or data.get("version") != KATEX_VERSION:
        return {
            "ok": False,
            "error": f"KaTeX 版本不符（期望 {KATEX_VERSION}）：{_clip(stdout, 180)}",
        }
    rows = data.get("results")
    if (
        not isinstance(rows, list)
        or len(rows) != 1
        or not isinstance(rows[0], dict)
        or rows[0].get("ok") is not True
        or not isinstance(rows[0].get("html"), str)
        or not rows[0]["html"]
    ):
        return {"ok": False, "error": f"探测公式未成功排版：{_clip(stdout, 180)}"}
    return {"ok": True, "katex_version": KATEX_VERSION}


def _get_node_version(node_command: str) -> str | None:
    try:
        completed = subprocess.run(
            [node_command, "--version"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if completed.returncode != 0:
        return None
    version = completed.stdout.decode("utf-8", errors="replace").strip()
    return version[:80] if version else None


def detect_math_engine(
    runtime_math: bool = False,
    require_prerender: bool = False,
    node_override: str | None = None,
) -> dict:
    if node_override is not None and not node_override.strip():
        raise BuildError("--node 不能为空字符串；请提供 Node.js 可执行文件路径")
    if runtime_math and require_prerender:
        raise BuildError("--runtime-math 与 --require-prerender 不能同时使用")
    if runtime_math and node_override is not None:
        raise BuildError("--runtime-math 与 --node 不能同时使用")
    if runtime_math:
        return {
            "mode": "runtime",
            "reason": "命令行指定 --runtime-math，强制在浏览器运行时用内嵌 KaTeX 排版公式",
            "node": None,
            "node_version": None,
            "fallback": False,
            "forced": True,
        }
    env_node = os.environ.get("TEXTBOOK_NODE", "").strip()
    explicit = node_override.strip() if node_override is not None else (env_node or None)
    if explicit is not None:
        explicit_source = "--node" if node_override is not None else "环境变量 TEXTBOOK_NODE"
        probe = _probe_node(explicit)
        if not probe["ok"]:
            raise BuildError(
                f"{explicit_source} 指定的 Node.js 预渲染探测失败：{probe['error']}。"
                "请修正 --node/TEXTBOOK_NODE，或改用 --runtime-math 明确选择浏览器运行时渲染"
            )
        return {
            "mode": "prerender",
            "reason": f"使用{explicit_source}指定的 Node.js 在构建时预渲染公式",
            "node": explicit,
            "node_version": _get_node_version(explicit),
            "fallback": False,
            "forced": False,
        }
    node_path = shutil.which("node") or shutil.which("node.exe")
    if not node_path:
        if require_prerender:
            raise BuildError(
                "未找到 Node.js（PATH 中没有 node），无法满足 --require-prerender。"
                "请安装 Node.js，或用 --node 指定路径；不需要预渲染时可改用 --runtime-math"
            )
        return {
            "mode": "runtime",
            "reason": "PATH 中未找到 node 可执行文件，改为在浏览器运行时用内嵌 KaTeX 排版公式",
            "node": None,
            "node_version": None,
            "fallback": True,
            "forced": False,
        }
    probe = _probe_node(node_path)
    if not probe["ok"]:
        detail = f"PATH 中的 Node.js（{node_path}）预渲染探测失败：{probe['error']}"
        if require_prerender:
            raise BuildError(detail + "；无法满足 --require-prerender")
        return {
            "mode": "runtime",
            "reason": detail + "，改为在浏览器运行时用内嵌 KaTeX 排版公式",
            "node": None,
            "node_version": _get_node_version(node_path),
            "fallback": True,
            "forced": False,
        }
    return {
        "mode": "prerender",
        "reason": "使用 PATH 中的 Node.js 在构建时预渲染公式",
        "node": node_path,
        "node_version": _get_node_version(node_path),
        "fallback": False,
        "forced": False,
    }


# ---------------------------------------------------------------------------
# Page templates
# ---------------------------------------------------------------------------

_NOSCRIPT_CSS = """\
.bar-tools { display: none !important; }
.nav-backdrop { display: none !important; }
.progress { display: none !important; }
.nav-close { display: none !important; }
@media (max-width: 1120px) {
  .layout { display: block; }
  .sidebar {
    position: static; inset: auto; top: auto; left: auto; bottom: auto;
    width: auto; height: auto; max-height: none;
    transform: none; visibility: visible; overflow: visible; z-index: auto;
    margin: 0 0 18px; padding: 12px 14px;
    border: 1px solid var(--line); border-radius: var(--radius);
    background: var(--panel); box-shadow: none; transition: none;
  }
  .side-head { padding: 0 0 4px; }
  .brand { display: inline-flex; }
  .brand-name { display: block; max-width: min(60vw, 280px); }
}
"""

_INIT_MATH_TEMPLATE = """\
(function () {
  'use strict';
  var MACROS = @@MACROS@@;
  var IGNORED_TAGS = @@IGNORED_TAGS@@;
  var IGNORED_CLASSES = ['tex-escape'];
  function wrapElement(el, className) {
    if (!el || !el.parentNode) return;
    var wrapper = document.createElement('span');
    wrapper.className = className;
    el.parentNode.insertBefore(wrapper, el);
    wrapper.appendChild(el);
  }
  function initMath() {
    var root = document.getElementById('main-content');
    if (!root || typeof window.renderMathInElement !== 'function') return;
    var options = {
      delimiters: [
        { left: '$$', right: '$$', display: true },
        { left: '$', right: '$', display: false }
      ],
      macros: MACROS,
      throwOnError: false,
      strict: 'ignore',
      trust: false,
      ignoredTags: IGNORED_TAGS,
      ignoredClasses: IGNORED_CLASSES,
      errorColor: '#a51d2d'
    };
    try {
      window.renderMathInElement(root, options);
    } catch (err) {
      if (window.console && console.warn) console.warn('公式排版失败', err);
      return;
    }
    var displays = root.querySelectorAll('.katex-display');
    for (var i = 0; i < displays.length; i += 1) {
      if (!displays[i].closest('.math-display')) {
        wrapElement(displays[i], 'math-display');
      }
    }
    var inlines = root.querySelectorAll('.katex');
    for (var j = 0; j < inlines.length; j += 1) {
      if (!inlines[j].closest('.math-inline, .math-display, .katex-display')) {
        wrapElement(inlines[j], 'math-inline');
      }
    }
  }
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initMath);
  } else {
    initMath();
  }
}());
"""


def _init_math_script(book: dict) -> str:
    """Return the runtime KaTeX initializer for one book's macros."""
    return _INIT_MATH_TEMPLATE.replace(
        "@@MACROS@@", _json_for_script(book["macros"])
    ).replace(
        "@@IGNORED_TAGS@@", _json_for_script(sorted(MATH_IGNORED_TAGS))
    )


FINEPRINT = (
    "本页面是非官方学习资料，仅供学习与复习使用；原书内容、题目与图形的版权归原作者及出版方所有，"
    "引用仅用于学习。编者补充的解读、例题、答案与图示可能存在疏漏或错误，请以原书和任课教师为准。"
)

_KIND_UI = {
    "source": ("原文摘录", "tag tag-source", "原文"),
    "definition": ("定义", "tag tag-theorem", "定义"),
    "theorem": ("定理", "tag tag-theorem", "定理"),
    "example": ("例题", "tag tag-example", "原书例题"),
    "proof": ("证明", "tag tag-proof", "原书证明"),
    "note": ("解读", "tag tag-note", "编者解读"),
    "warning": ("提醒", "tag tag-warning", "注意"),
    "summary": ("小结", "tag tag-summary", "要点"),
    "check": ("小检", "tag tag-check", "即时小检"),
    "exercise": ("教材习题", "tag tag-exercise", "习题"),
    "quiz": ("小节自测", "tag tag-quiz", "自测"),
    "custom": ("补充", "tag tag-soft", "编者补充"),
}

_ROLE_UI = {
    "knowledge-map": ("知识地图", "tag tag-soft", "本章脉络"),
    "pitfalls": ("易错清单", "tag tag-warning", "易错提醒"),
    "quiz": ("综合自测", "tag tag-quiz", "章末自测题组"),
    "checklist": ("复习清单", "tag tag-summary", "复习核对"),
}

_UNIT_KIND_LABELS = {
    "section": "单节学习",
    "merged": "合并学习",
    "split": "拆分学习",
    "chapter-review": "章末复习",
}


def _json_for_script(value: object) -> str:
    text = json.dumps(value, ensure_ascii=False)
    return (
        text.replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def _assert_inline_safe(text: str, forbidden: str, label: str) -> None:
    if forbidden.lower() in text.lower():
        raise BuildError(f"资源 {label} 含有 {forbidden!r}，不能内嵌到 HTML")


def load_page_assets() -> dict:
    katex_css = read_text_file(KATEX_CSS_PATH, "KaTeX 样式")
    katex_js = read_text_file(KATEX_JS_PATH, "KaTeX 脚本")
    auto_render_js = read_text_file(KATEX_AUTORENDER_PATH, "KaTeX auto-render 脚本")
    study_css = read_text_file(STUDY_CSS_PATH, "课件样式")
    study_js = read_text_file(STUDY_JS_PATH, "课件脚本")
    license_text = read_text_file(KATEX_LICENSE_PATH, "KaTeX 许可")
    for text, label in ((katex_css, "KaTeX 样式"), (study_css, "课件样式")):
        _assert_inline_safe(text, "</style", label)
    for text, label in (
        (katex_js, "KaTeX 脚本"),
        (auto_render_js, "KaTeX auto-render 脚本"),
        (study_js, "课件脚本"),
    ):
        _assert_inline_safe(text, "</script", label)
    if re.search(r"@import\b", katex_css, re.I) or re.search(r"@import\b", study_css, re.I):
        raise BuildError("内嵌样式含有 @import，不能保证离线自包含")
    return {
        "katex_css": katex_css,
        "katex_js": katex_js,
        "auto_render_js": auto_render_js,
        "study_css": study_css,
        "study_js": study_js,
        "license": license_text,
    }


def _brand_mark(book: dict) -> str:
    source = book["short_title"].strip() or book["title"].strip()
    return source[:1]


def _topbar(book: dict, is_unit: bool, has_solutions: bool) -> str:
    parts = [
        '<header class="topbar">',
        '<div class="topbar-inner">',
        '<a class="brand" href="index.html" aria-label="返回学习目录">',
        f'<span class="brand-mark" aria-hidden="true">{esc(_brand_mark(book))}</span>',
        f'<span class="brand-name">{esc(book["short_title"])}</span>',
        "</a>",
        '<div class="bar-tools">',
    ]
    if is_unit:
        parts.append(
            '<button id="nav-toggle" class="btn btn-icon nav-toggle" type="button" '
            'aria-controls="sidebar" aria-expanded="false" aria-label="打开本页目录" '
            'title="打开本页目录">目录</button>'
        )
    parts.extend(
        [
            '<div class="fs-tools" role="group" aria-label="正文字号">',
            '<button id="fs-down" class="btn btn-icon" type="button" '
            'aria-label="减小正文字号" title="减小正文字号（快捷键 -）">−</button>',
            '<button id="fs-reset" class="btn fs-value" type="button" '
            'aria-label="当前正文字号 17 像素；点击恢复默认字号 17 像素" '
            'title="当前 17px（范围 14–40px）；点击恢复默认 17px（快捷键 0）">17</button>',
            '<button id="fs-up" class="btn btn-icon" type="button" '
            'aria-label="增大正文字号" title="增大正文字号（快捷键 + 或 =）">＋</button>',
            "</div>",
        ]
    )
    if has_solutions:
        parts.append(
            '<button id="expand-all" class="btn btn-expand" type="button" aria-pressed="false" '
            'aria-controls="main-content" aria-label="展开全部答案" title="展开全部答案">'
            '<span class="lbl-open">展开全部答案</span>'
            '<span class="lbl-collapse">收起全部答案</span></button>'
        )
    parts.extend(
        [
            "</div>",
            "</div>",
            '<div class="progress" aria-hidden="true"><div class="progress-fill" id="progress-fill"></div></div>',
            "</header>",
            '<span class="sr-only" id="fs-announcer" role="status" aria-live="polite" aria-atomic="true"></span>',
        ]
    )
    return "".join(parts)


def _noscript_note(mode: str, has_math: bool, is_index: bool) -> str:
    if is_index:
        if not has_math:
            text = (
                "JavaScript 已停用：本页不含公式，正文、目录与来源说明仍可直接阅读；"
                "字号调节暂不可用。"
            )
        elif mode == "prerender":
            text = "JavaScript 已停用：本页公式已预渲染，可正常阅读；字号调节暂不可用。"
        else:
            text = (
                "JavaScript 已停用：本页公式尚未排版，会显示 TeX 源文本；"
                "启用内嵌脚本后由 KaTeX 渲染。字号调节暂不可用。"
            )
    elif not has_math:
        text = (
            "JavaScript 已停用：本页不含公式，正文可直接阅读；字号调节与“展开全部答案”按钮"
            "暂不可用，题解与拓展内容仍可点击各自的标题展开。"
        )
    elif mode == "prerender":
        text = (
            "JavaScript 已停用：本页公式已预渲染，可直接阅读；窄屏时目录列在正文上方；"
            "字号调节与“展开全部答案”暂不可用，题解与拓展内容仍可点击各自的标题展开。"
        )
    else:
        text = (
            "JavaScript 已停用：本页公式尚未排版，会显示 TeX 源文本；启用内嵌脚本后由 "
            "KaTeX 渲染。题解与拓展内容仍可点击各自的标题展开，字号调节与“展开全部答案”"
            "暂不可用。"
        )
    return f'<noscript><p class="noscript-note">{text}</p></noscript>'


def _license_details(assets: dict) -> str:
    license_html = esc(assets["license"])
    return (
        '<details class="license"><summary>许可与来源</summary>'
        f"<p>本学习页面由 {esc(TOOL_NAME)} {esc(TOOL_VERSION)} 生成；公式排版使用内嵌的 "
        f"KaTeX {esc(KATEX_VERSION)}。其许可全文如下：</p>"
        f"<pre>{license_html}</pre></details>"
    )


def _item_answer_origin_class(answer_source: str) -> str:
    if answer_source.startswith("原书"):
        return "origin-book"
    if answer_source.startswith("编者"):
        return "origin-editor"
    return ""


def _block_ui(block: dict) -> tuple[str, str, str]:
    """Return (box_label_or_default, tag_class, tag_text)."""
    kind = block["kind"]
    role = block["role"]
    if role is not None:
        role_text, role_class, default_label = _ROLE_UI[role]
        return (block["label"] or default_label), role_class, role_text
    default_label, tag_class, tag_text = _KIND_UI[kind]
    origin = block["origin"]
    if kind == "example":
        tag_text = "原书例题" if origin == "textbook" else "编者例题"
    elif kind == "proof":
        tag_text = "原书证明" if origin == "textbook" else "编者补证"
    elif kind == "source":
        tag_text = "原文"
        tag_class = "tag tag-source"
    elif kind in ("definition", "theorem"):
        tag_text = "定义" if kind == "definition" else "定理"
    return (block["label"] or default_label), tag_class, tag_text


def _block_page_ref(block: dict) -> str | None:
    if block["printed_pages"] is None and block["pdf_pages"] is None:
        return None
    return page_pair_text(block["printed_pages"], block["pdf_pages"])


def _render_item(item: dict, block: dict) -> str:
    item_id = item["_id"]
    label_id = f"{item_id}-label"
    parts = [
        f'<article class="qa-item" id="{attr(item_id)}" data-type="{attr(item["type"])}" '
        f'aria-labelledby="{attr(label_id)}">',
        '<div class="qa-head">',
        f'<span class="qa-label" id="{attr(label_id)}">{esc(item["label"])}</span>',
        f'<span class="tag tag-type">{esc(ITEM_TYPE_LABELS[item["type"]])}</span>',
    ]
    if item["tag"]:
        parts.append(f'<span class="tag tag-soft">{esc(item["tag"])}</span>')
    parts.extend(
        [
            "</div>",
            f'<div class="qprompt">{item["_html"]["prompt"]}</div>',
        ]
    )
    if item["_html"]["options"] is not None:
        parts.append('<ol class="options">')
        for option_index, option_html in enumerate(item["_html"]["options"]):
            letter = chr(ord("A") + option_index)
            parts.append(
                f'<li><span class="opt-letter">{letter}</span>'
                f'<span class="opt-text">{option_html}</span></li>'
            )
        parts.append("</ol>")
    if item["_html"]["hint"] is not None:
        parts.append(
            f'<div class="qhint"><span class="box-label">提示</span> '
            f'{item["_html"]["hint"]}</div>'
        )
    origin_class = _item_answer_origin_class(item["answer_source"])
    origin_label_class = "origin-label" + (" " + origin_class if origin_class else "")
    parts.extend(
        [
            '<details class="sol">',
            "<summary>查看答案与解析</summary>",
            '<div class="solution">',
            f'<p class="ans-origin"><span class="{attr(origin_label_class)}">答案来源</span>'
            f'<span>{esc(item["answer_source"])}</span></p>',
            item["_html"]["answer"],
            "</div>",
            "</details>",
            "</article>",
        ]
    )
    return "".join(parts)


def _render_block(block: dict) -> str:
    kind = block["kind"]
    block_id = block["_id"]
    title_id = f"{block_id}-title"
    attributes = [
        f'class="blk kind-{attr(kind)}"',
        f'id="{attr(block_id)}"',
        f'data-kind="{attr(kind)}"',
        f'aria-labelledby="{attr(title_id)}"',
    ]
    if block["origin"] is not None:
        attributes.append(f'data-origin="{attr(block["origin"])}"')
    if block["role"] is not None:
        attributes.append(f'data-role="{attr(block["role"])}"')
    if block["section"] is not None:
        attributes.append(f'data-section="{attr(block["section"])}"')
    head = [
        f'<section {" ".join(attributes)}>',
        '<div class="blk-head">',
        f'<span class="bn">{block["_n"]:02d}</span>',
    ]
    if kind == "part":
        if block["section"] is not None:
            head.append(f'<span class="tag tag-soft">§{esc(block["section"])}</span>')
    head.append(f'<h2 class="blk-title" id="{attr(title_id)}">{esc(block["title"])}</h2>')
    page_ref = _block_page_ref(block)
    if page_ref and kind in ("part", "text", "extension"):
        head.append(f'<span class="page-ref">{esc(page_ref)}</span>')
    head.append("</div>")
    parts = head
    html_lead = block["_html"]["lead"]
    html_body = block["_html"]["body"]

    if kind in BOX_KINDS:
        box_label, tag_class, tag_text = _block_ui(block)
        parts.append('<div class="box">')
        parts.append('<div class="box-head">')
        parts.append(f'<span class="box-label">{esc(box_label)}</span>')
        parts.append(f'<span class="{attr(tag_class)}">{esc(tag_text)}</span>')
        if page_ref:
            parts.append(f'<span class="box-page">{esc(page_ref)}</span>')
        parts.append("</div>")
        if html_lead is not None:
            parts.append(f'<div class="blk-lead">{html_lead}</div>')
        if html_body is not None:
            parts.append(f'<div class="box-body">{html_body}</div>')
        if block["items"]:
            parts.append('<div class="qlist">')
            for item in block["items"]:
                parts.append(_render_item(item, block))
            parts.append("</div>")
        parts.append("</div>")
    elif kind == "extension":
        origin_tag = "原书拓展" if block["origin"] == "textbook" else "教材外 · 编者补充"
        parts.append('<details class="ext">')
        parts.append(
            '<summary>'
            f'<span class="tag tag-extension">{esc(origin_tag)}</span>'
            f'<span class="ext-meta">来源：{esc(block["source"])}</span>'
            "</summary>"
        )
        parts.append('<div class="ext-body">')
        if html_lead is not None:
            parts.append(f'<div class="blk-lead">{html_lead}</div>')
        if html_body is not None:
            parts.append(html_body)
        parts.append("</div>")
        parts.append("</details>")
    elif kind == "part":
        if html_lead is not None:
            parts.append(f'<div class="blk-lead">{html_lead}</div>')
        if html_body is not None:
            parts.append(f'<div class="part-body">{html_body}</div>')
    else:  # text
        if html_lead is not None:
            parts.append(f'<div class="blk-lead">{html_lead}</div>')
        if html_body is not None:
            parts.append(f'<div class="blk-body">{html_body}</div>')
    parts.append("</section>")
    return "".join(parts)


def _toc(unit: dict) -> str:
    parts = ['<ul class="toc">']
    for block in unit["blocks"]:
        href = "#" + block["_id"]
        if block["kind"] == "part":
            parts.append(
                f'<li class="toc-part"><a class="toc-part-link" href="{attr(href)}">'
                '<span class="toc-part-kicker">部分</span>'
                f'{esc(block["title"])}</a></li>'
            )
        else:
            parts.append(
                f'<li><a class="toc-link" href="{attr(href)}">'
                f'<span class="toc-num">{block["_n"]:02d}</span>'
                f'<span class="toc-text">{esc(block["title"])}</span></a></li>'
            )
    parts.append("</ul>")
    return "".join(parts)


def _unit_kind_chip(unit: dict) -> str:
    kind = unit["kind"]
    label = _UNIT_KIND_LABELS[kind]
    if kind == "split":
        label += f" · 第 {unit['part']}/{unit['parts']} 部分"
    return label


def _sidebar(unit: dict) -> str:
    parts = [
        '<aside class="sidebar" id="sidebar" aria-label="本页目录">',
        '<div class="side-head"><span class="side-kicker">本节目录</span>'
        '<button id="nav-close" class="btn btn-icon nav-close" type="button" '
        'aria-label="关闭目录">关闭</button></div>',
        '<nav class="side-nav" aria-label="本页内容">',
        _toc(unit),
        "</nav>",
        '<div class="side-meta">',
    ]
    chapter = unit["chapter"]
    if chapter is not None:
        parts.append(
            f'<p>{esc(chapter["label"])} · {esc(chapter["title"])}</p>'
        )
    parts.append(f'<p>单元编号：{esc(unit["number"])}</p>')
    parts.append('<p><a href="index.html">返回学习总目录</a></p>')
    parts.append("</div></aside>")
    return "".join(parts)


def _unit_coverage(unit: dict) -> str:
    if not unit["sections"]:
        return ""
    label = "复习范围小节" if unit["kind"] == "chapter-review" else "覆盖小节"
    parts = [f'<ul class="coverage" aria-label="{attr(label)}">']
    split_note = (
        f'<span class="cov-split">拆分第 {unit["part"]}/{unit["parts"]} 部分</span>'
        if unit["kind"] == "split"
        else ""
    )
    for section in unit["sections"]:
        page_text = page_pair_text(section["printed_pages"], section["pdf_pages"])
        parts.append(
            "<li>"
            f'<span class="cov-no">§{esc(section["number"])}</span>'
            f'<span class="cov-title">{esc(section["title"])}</span>'
            f'<span class="cov-pages">{esc(page_text)}</span>'
            f"{split_note}</li>"
        )
    parts.append("</ul>")
    return "".join(parts)


def _unit_chips(unit: dict) -> str:
    chips = [
        f'<li class="chip chip-kind">{esc(_unit_kind_chip(unit))}</li>',
        f'<li class="chip">编号 {esc(unit["number"])}</li>',
    ]
    if unit["estimated_minutes"] is not None:
        chips.append(f'<li class="chip">预计 {unit["estimated_minutes"]} 分钟</li>')
    if unit["printed_pages"] is not None or unit["pdf_pages"] is not None:
        page_text = page_pair_text(unit["printed_pages"], unit["pdf_pages"])
        chips.append(f'<li class="chip">页码：{esc(page_text)}</li>')
    if unit["no_exercises"]:
        chips.append('<li class="chip">原书未设习题</li>')
    return '<ul class="chips" aria-label="单元信息">' + "".join(chips) + "</ul>"


def _unit_legend() -> str:
    return (
        '<ul class="legend" aria-label="内容标记说明">'
        '<li><span class="swatch swatch-source" aria-hidden="true"></span>原书内容</li>'
        '<li><span class="swatch swatch-note" aria-hidden="true"></span>编者解读与补充</li>'
        '<li><span class="swatch swatch-check" aria-hidden="true"></span>即时小检与自测</li>'
        '<li><span class="swatch swatch-ext" aria-hidden="true"></span>拓展内容（默认收起）</li>'
        "</ul>"
    )


def _unit_footer(unit: dict, units: list[dict], position: int, page: dict) -> str:
    parts = ['<footer class="unit-footer">']
    parts.append('<nav class="pager" aria-label="单元翻页">')
    if position > 0:
        prev = units[position - 1]
        parts.append(
            f'<a class="pager-link pager-prev" href="{attr(file_href(prev["file"]))}" rel="prev">'
            '<span class="pager-kicker">上一单元</span>'
            f'<span class="pager-title">{esc(prev["title"])}</span></a>'
        )
    else:
        parts.append('<span class="pager-placeholder" aria-hidden="true"></span>')
    parts.append('<a class="pager-index" href="index.html">总目录</a>')
    if position + 1 < len(units):
        nxt = units[position + 1]
        parts.append(
            f'<a class="pager-link pager-next" href="{attr(file_href(nxt["file"]))}" rel="next">'
            '<span class="pager-kicker">下一单元</span>'
            f'<span class="pager-title">{esc(nxt["title"])}</span></a>'
        )
    else:
        parts.append('<span class="pager-placeholder" aria-hidden="true"></span>')
    parts.append("</nav>")
    parts.append('<div class="page-info">')
    if unit["printed_pages"] is not None or unit["pdf_pages"] is not None:
        position_text = page_pair_text(unit["printed_pages"], unit["pdf_pages"])
        parts.append(f"<p>本页位置：{esc(position_text)}。</p>")
    else:
        parts.append("<p>本页位置：原书与 PDF 页码范围未标注。</p>")
    if unit["sections"]:
        section_label = "复习范围页对照" if unit["kind"] == "chapter-review" else "所讲小节页对照"
        lines = []
        for section in unit["sections"]:
            page_text = page_pair_text(section["printed_pages"], section["pdf_pages"])
            lines.append(
                f'§{esc(section["number"])} {esc(section["title"])} — {esc(page_text)}'
            )
        parts.append(
            f"<p>{section_label}：<br>" + "<br>".join(lines) + "</p>"
        )
    else:
        parts.append("<p>所讲小节页对照：未列出具体小节。</p>")
    if page["has_math"]:
        if page["_mode"] == "prerender":
            parts.append(
                "<p>公式已预渲染为 KaTeX HTML，停用 JavaScript 也可阅读。</p>"
            )
        else:
            parts.append(
                "<p>公式由内嵌 KaTeX 在浏览器加载时排版；停用 JavaScript 会显示 TeX 源文本。</p>"
            )
    else:
        parts.append("<p>本页不含公式。</p>")
    image_count = len(page["images"])
    image_text = f"内嵌图片 {image_count} 张" if image_count else "无图片"
    parts.append(
        "<p>页面样式、脚本、字体与图片均已内嵌，无需网络即可阅读；"
        f"{image_text}。</p>"
    )
    parts.append("</div>")
    parts.append(f'<p class="fineprint">{esc(FINEPRINT)}</p>')
    parts.append('<a class="top-link" href="#top">返回本页顶部</a>')
    parts.append(_license_details(_ASSETS_CACHE))
    parts.append("</footer>")
    return "".join(parts)


_ASSETS_CACHE: dict = {}


def _render_unit_page(
    unit: dict,
    units: list[dict],
    position: int,
    book: dict,
    engine: dict,
    page: dict,
) -> tuple[str, str]:
    unit_id = unit["id"]
    unit_html = unit["_html"]
    has_solutions = any(block["items"] for block in unit["blocks"])
    chapter = unit["chapter"]
    if chapter is not None:
        kicker = f'{chapter["label"]} · {chapter["title"]}'
    else:
        kicker = book["short_title"]
    parts = [
        '<div class="layout">',
        _sidebar(unit),
        '<main class="main" id="main-content" tabindex="-1">',
        _noscript_note(engine["mode"], page["has_math"], False),
        '<header class="hero" id="top">',
        f'<p class="kicker">{esc(kicker)}</p>',
        f"<h1>{esc(unit['title'])}</h1>",
    ]
    if unit_html["subtitle"] is not None:
        parts.append(f'<p class="subtitle">{unit_html["subtitle"]}</p>')
    parts.append(_unit_coverage(unit))
    parts.append(_unit_chips(unit))
    parts.append(
        '<section class="goals" aria-labelledby="unit-goals-title">'
        '<h2 class="goals-title" id="unit-goals-title">学习目标</h2><ol>'
    )
    for goal_html in unit_html["goals"]:
        parts.append(f"<li>{goal_html}</li>")
    parts.append("</ol></section>")
    parts.append(_unit_legend())
    parts.append("</header>")
    if unit_html["lead"] is not None:
        lead_label = (
            "承接回顾"
            if unit["kind"] == "split" and unit["part"] is not None and unit["part"] > 1
            else "编者导语"
        )
        parts.append(
            f'<aside class="box unit-lead" aria-label="{attr(lead_label)}">'
            '<div class="box-head">'
            f'<span class="box-label">{esc(lead_label)}</span>'
            '<span class="tag tag-note">编者</span></div>'
            f'<div class="box-body">{unit_html["lead"]}</div></aside>'
        )
    parts.append('<div class="blocks">')
    for block in unit["blocks"]:
        parts.append(_render_block(block))
    parts.append("</div>")
    parts.append(_unit_footer(unit, units, position, page))
    parts.append("</main></div>")
    body_html = (
        '<a class="skip-link" href="#main-content">跳到正文</a>'
        + _topbar(book, True, has_solutions)
        + '<div id="nav-backdrop" class="nav-backdrop" aria-hidden="true"></div>'
        + "".join(parts)
    )
    title = f"{unit['title']} · {book['short_title']}"
    return title, body_html


def _unit_meta_text(unit: dict) -> str:
    parts: list[str] = []
    if unit["sections"]:
        numbers = [section["number"] for section in unit["sections"]]
        prefix = "复习范围 §" if unit["kind"] == "chapter-review" else "覆盖 §"
        parts.append(prefix + compact_section_numbers(numbers))
    if unit["printed_pages"] is not None or unit["pdf_pages"] is not None:
        parts.append(page_pair_text(unit["printed_pages"], unit["pdf_pages"]))
    if unit["estimated_minutes"] is not None:
        parts.append(f"预计 {unit['estimated_minutes']} 分钟")
    if unit["no_exercises"]:
        parts.append("原书未设习题")
    item_count = sum(len(block["items"]) for block in unit["blocks"])
    if item_count:
        parts.append(f"{item_count} 道题")
    return " · ".join(parts)


def _render_index_page(
    model: dict,
    engine: dict,
    page: dict,
    has_math_total: int,
) -> tuple[str, str]:
    book = model["book"]
    book_html = book["_html"]
    parts = [
        '<a class="skip-link" href="#main-content">跳到正文</a>',
        _topbar(book, False, False),
        '<main class="index-main" id="main-content" tabindex="-1">',
        _noscript_note(engine["mode"], page["has_math"], True),
        '<header class="hero index-hero" id="top">',
        '<p class="kicker">离线学习课件</p>',
        f"<h1>{esc(book['title'])}</h1>",
    ]
    byline = " · ".join(
        value for value in (book["author"], book["edition"]) if value
    )
    if byline:
        parts.append(f'<p class="subtitle">{esc(byline)}</p>')
    chapter_count = sum(
        1 for group in model["chapter_groups"] if group["chapter"] is not None
    )
    chip_items = [
        f'<li class="chip chip-kind">共 {len(model["units"])} 个学习单元</li>'
    ]
    if chapter_count:
        chip_items.append(f'<li class="chip">{chapter_count} 个章节</li>')
    if has_math_total:
        mode_label = "预渲染" if engine["mode"] == "prerender" else "浏览器渲染"
        chip_items.append(f'<li class="chip">公式 {has_math_total} 处 · {mode_label}</li>')
    else:
        chip_items.append('<li class="chip">不含公式</li>')
    parts.append(
        '<ul class="chips" aria-label="课件信息">' + "".join(chip_items) + "</ul>"
    )
    parts.append("</header>")
    parts.extend(
        [
            '<section class="panel" aria-labelledby="usage-title">',
            '<h2 class="panel-title" id="usage-title">使用说明</h2>',
            "<ul>",
            "<li>本课件把学习单元、题解、拓展内容与总目录放在同一套离线页面中。"
            "无需联网即可阅读与做题；点击带下划线的章节目录或单元行进入学习页。</li>",
            "<li>顶部的 − / 17 / + 可把正文字号调到 14–40px，默认 17px，并记住所选字号；"
            "键盘 <code>+</code>（或 <code>=</code>）、<code>-</code> 调节，"
            "<code>0</code> 恢复默认。</li>",
            "<li>窄屏（宽度不超过 1120px）时，本页目录会收起为顶部的“目录”按钮；打开后可点"
            "目录项跳转，按 Esc、点“关闭”或点遮罩退出。</li>",
            "<li>题解默认收起。逐题点击“查看答案与解析”，或用顶部的“展开全部答案”同时展开"
            "或收起全部题解；打印时题解会自动临时展开。建议先独立作答，再核对解析。</li>",
            "<li>拓展内容默认收起，不受“展开全部答案”影响，需逐项打开。</li>",
            "<li>停用 JavaScript 时，页面仍可阅读；题解与拓展可作为原生折叠项逐项打开。"
            "已预渲染或本不含公式的页面可直接阅读，运行时排版的公式会显示为 TeX 源文本；"
            "字号调节与“展开全部答案”不可用。</li>",
            "</ul>",
            "</section>",
        ]
    )
    if book_html["usage_note"] is not None:
        parts.extend(
            [
                '<section class="panel" aria-labelledby="usage-note-title">',
                '<h2 class="panel-title" id="usage-note-title">编写者说明</h2>',
                book_html["usage_note"],
                "</section>",
            ]
        )
    parts.extend(
        [
            '<section class="panel" aria-labelledby="source-title">',
            '<h2 class="panel-title" id="source-title">内容与来源</h2>',
            book_html["source_note"],
            "</section>",
        ]
    )
    if book_html["notation"]:
        parts.extend(
            [
                '<section class="panel" aria-labelledby="notation-title">',
                '<h2 class="panel-title" id="notation-title">记号与约定</h2>',
                "<ul>",
            ]
        )
        for entry_html in book_html["notation"]:
            parts.append(f"<li>{entry_html}</li>")
        parts.extend(["</ul>", "</section>"])
    parts.extend(
        [
            '<section class="chapters" aria-labelledby="chapters-title">',
            '<h2 class="panel-title" id="chapters-title">学习单元</h2>',
            '<div class="chapter-cards">',
        ]
    )
    for chapter_index, group in enumerate(model["chapter_groups"], start=1):
        card_id = f"chapter-card-{chapter_index}-title"
        chapter = group["chapter"]
        if chapter is None:
            label = "未归章"
            title = "其他学习单元"
        else:
            label = chapter["label"]
            title = chapter["title"]
        parts.extend(
            [
                '<section class="chapter-card" '
                f'aria-labelledby="{attr(card_id)}">',
                '<div class="chapter-head">',
                f'<p class="chapter-label">{esc(label)}</p>',
                f'<h3 class="chapter-title" id="{attr(card_id)}">{esc(title)}</h3>',
                "</div>",
                '<ul class="unit-list">',
            ]
        )
        for unit in group["units"]:
            badge = ""
            if unit["kind"] == "split":
                badge = f'<span class="unit-badge split">拆分 {unit["part"]}/{unit["parts"]}</span>'
            elif unit["kind"] == "merged":
                badge = '<span class="unit-badge merged">合并</span>'
            elif unit["kind"] == "chapter-review":
                badge = '<span class="unit-badge review">章末复习</span>'
            meta_text = _unit_meta_text(unit)
            parts.append('<li class="unit-row">')
            parts.append(
                f'<a class="unit-link" href="{attr(file_href(unit["file"]))}">'
                f'<span class="unit-no">{esc(unit["number"])}</span>'
                f'<span class="unit-title">{esc(unit["title"])}</span>'
                f"{badge}</a>"
            )
            if meta_text:
                parts.append(f'<p class="unit-meta">{esc(meta_text)}</p>')
            parts.append("</li>")
        parts.extend(["</ul>", "</section>"])
    parts.extend(["</div>", "</section>"])
    parts.extend(
        [
            '<footer class="index-footer">',
            f'<p class="fineprint">{esc(FINEPRINT)}</p>',
            '<a class="top-link" href="#top">返回本页顶部</a>',
            _license_details(_ASSETS_CACHE),
            "</footer>",
            "</main>",
        ]
    )
    return book["title"], "".join(parts)


def process_model_content(model: dict, processor: ContentProcessor) -> None:
    book = model["book"]
    manifest_dir = model["manifest_dir"]
    processor.begin_page("index.html")
    book_html = {
        "usage_note": (
            processor.process_html(
                book["usage_note"], "manifest book.usage_note", manifest_dir
            )
            if book["usage_note"] is not None
            else None
        ),
        "source_note": processor.process_html(
            book["source_note"], "manifest book.source_note", manifest_dir
        ),
        "notation": [
            processor.process_html(
                entry, f"manifest book.notation[{index}]", manifest_dir
            )
            for index, entry in enumerate(book["notation"])
        ],
    }
    book["_html"] = book_html
    processor.end_page()

    for unit in model["units"]:
        source = unit["_source"]
        unit_ref = f"单元 {unit['id']}（{source}）"
        base_dir = unit["_base_dir"]
        processor.begin_page(unit["file"])
        unit_html = {
            "subtitle": (
                processor.scan_text(unit["subtitle"], f"{unit_ref}.subtitle")
                if unit["subtitle"] is not None
                else None
            ),
            "goals": [
                processor.scan_text(goal, f"{unit_ref}.goals[{index}]")
                for index, goal in enumerate(unit["goals"])
            ],
            "lead": (
                processor.process_html(unit["lead"], f"{unit_ref}.lead", base_dir)
                if unit["lead"] is not None
                else None
            ),
        }
        unit["_html"] = unit_html
        for block in unit["blocks"]:
            block_ref = f"{unit_ref}.blocks[{block['_n'] - 1}]"
            block_html = {
                "lead": (
                    processor.process_html(block["lead"], f"{block_ref}.lead", base_dir)
                    if block["lead"] is not None
                    else None
                ),
                "body": (
                    processor.process_html(block["body"], f"{block_ref}.body", base_dir)
                    if block["body"] is not None
                    else None
                ),
            }
            block["_html"] = block_html
            for item_index, item in enumerate(block["items"]):
                item_ref = f"{block_ref}.items[{item_index}]"
                item_html = {
                    "prompt": processor.process_html(
                        item["prompt"], f"{item_ref}.prompt", base_dir
                    ),
                    "answer": processor.process_html(
                        item["answer"], f"{item_ref}.answer", base_dir
                    ),
                    "hint": (
                        processor.process_html(
                            item["hint"], f"{item_ref}.hint", base_dir
                        )
                        if item["hint"] is not None
                        else None
                    ),
                    "options": (
                        [
                            processor.scan_text(
                                option, f"{item_ref}.options[{option_index}]"
                            )
                            for option_index, option in enumerate(item["options"])
                        ]
                        if item["options"] is not None
                        else None
                    ),
                }
                item["_html"] = item_html
        processor.end_page()


def _assemble_document(
    *,
    book: dict,
    title: str,
    body_html: str,
    body_class: str,
    engine: dict,
    has_math: bool,
    assets: dict,
) -> str:
    if engine["mode"] == "prerender":
        mode_scripts = ""
    elif has_math:
        init_script = _init_math_script(book)
        mode_scripts = (
            f"\n<script>\n{assets['katex_js']}\n</script>"
            f"\n<script>\n{assets['auto_render_js']}\n</script>"
            f"\n<script>\n{init_script}\n</script>"
        )
    else:
        mode_scripts = ""
    scripts = (
        f"<script>\n{assets['study_js']}\n</script>{mode_scripts}"
    )
    return (
        "<!DOCTYPE html>\n"
        f'<html lang="{attr(book["language"])}" data-math-mode="{attr(engine["mode"])}" '
        f'data-has-math="{"true" if has_math else "false"}">\n'
        "<head>\n"
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        '<meta name="color-scheme" content="light">\n'
        f'<meta name="generator" content="{attr(TOOL_NAME + " " + TOOL_VERSION)}">\n'
        f"<title>{esc(title)}</title>\n"
        f"<style>\n{assets['katex_css']}\n</style>\n"
        f"<style>\n{assets['study_css']}\n</style>\n"
        f"<noscript><style>\n{_NOSCRIPT_CSS}</style></noscript>\n"
        "</head>\n"
        f'<body class="{attr(body_class)}">\n'
        f"{body_html}\n"
        f"{scripts}\n"
        "</body>\n"
        "</html>\n"
    )


def render_pages(
    model: dict,
    engine: dict,
    processor: ContentProcessor,
    assets: dict,
) -> dict[str, str]:
    global _ASSETS_CACHE
    _ASSETS_CACHE = assets
    pages: dict[str, str] = {}
    index_page = processor.pages["index.html"]
    index_page["_mode"] = engine["mode"]
    has_math_total = sum(page["occurrences"] for page in processor.pages.values())
    title, index_body = _render_index_page(
        model, engine, index_page, has_math_total
    )
    pages["index.html"] = _assemble_document(
        book=model["book"],
        title=title,
        body_html=index_body,
        body_class="index-page",
        engine=engine,
        has_math=index_page["has_math"],
        assets=assets,
    )
    units = model["units"]
    for position, unit in enumerate(units):
        page = processor.pages[unit["file"]]
        page["_mode"] = engine["mode"]
        title, body_html = _render_unit_page(
            unit, units, position, model["book"], engine, page
        )
        pages[unit["file"]] = _assemble_document(
            book=model["book"],
            title=title,
            body_html=body_html,
            body_class="unit-page",
            engine=engine,
            has_math=page["has_math"],
            assets=assets,
        )
    for file_name, html_text in pages.items():
        pages[file_name] = processor.replace_markers(html_text)
    _ASSETS_CACHE = {}
    return pages


# ---------------------------------------------------------------------------
# Final static checks
# ---------------------------------------------------------------------------

_FINAL_UNSAFE_TAGS = frozenset(
    {
        "applet",
        "animate",
        "animatecolor",
        "animatemotion",
        "animatetransform",
        "audio",
        "base",
        "bgsound",
        "command",
        "discard",
        "embed",
        "feimage",
        "form",
        "frame",
        "frameset",
        "handler",
        "iframe",
        "input",
        "isindex",
        "keygen",
        "link",
        "listener",
        "object",
        "optgroup",
        "option",
        "picture",
        "portal",
        "select",
        "set",
        "source",
        "textarea",
        "track",
        "video",
    }
)
_FINAL_IMAGE_RE = re.compile(r"^data:image/(png|jpeg|webp|gif|svg\+xml);base64,")
_FINAL_FONT_DATA_RE = re.compile(
    r"^data:font/(?:woff2|woff|truetype|opentype);base64,[A-Za-z0-9+/]+={0,2}$",
    re.I,
)
_FINAL_ID_WS_RE = re.compile(r"\s")


def _iter_css_url_targets(cleaned: str, where: str, label: str) -> list[str]:
    """Parse and return every url() target in already comment-stripped CSS."""
    targets: list[str] = []
    position = 0
    n = len(cleaned)
    while True:
        match = CSS_URL_FUNC_RE.search(cleaned, position)
        if not match:
            return targets
        i = match.end()
        while i < n and cleaned[i].isspace():
            i += 1
        if i >= n:
            raise BuildError(f"{where} 的 {label} 的 url() 未闭合")
        if cleaned[i] in ("'", '"'):
            quote_char = cleaned[i]
            close_quote = cleaned.find(quote_char, i + 1)
            if close_quote == -1:
                raise BuildError(f"{where} 的 {label} 的 url() 字符串未闭合")
            target = cleaned[i + 1:close_quote]
            i = close_quote + 1
            while i < n and cleaned[i].isspace():
                i += 1
            if i >= n or cleaned[i] != ")":
                raise BuildError(f"{where} 的 {label} 的 url(\"...\") 缺少右括号")
            position = i + 1
        else:
            close_paren = cleaned.find(")", i)
            if close_paren == -1:
                raise BuildError(f"{where} 的 {label} 的 url() 未闭合")
            target = cleaned[i:close_paren]
            if any(ch.isspace() or ch in "\"'" or ch == "(" for ch in target):
                raise BuildError(
                    f"{where} 的 {label} 的未加引号 url() 含有不安全字符"
                )
            position = close_paren + 1
        targets.append(target)


def _check_css_value(
    value: str,
    where: str,
    label: str,
    *,
    allow_font_data: bool,
) -> list[str]:
    """Validate one CSS value and return its local #fragment references."""
    if not isinstance(value, str):
        raise BuildError(f"{where} 的 {label} 必须是字符串")
    cleaned = _strip_css_comments(value, where, label)
    if allow_font_data:
        # Fixed trusted stylesheets may legitimately contain scroll-behavior:
        # (which the author-facing heuristic must not confuse with IE behavior).
        # Their exact text is already pinned to the shipped assets; still refuse
        # @import and validate every url() target below.
        if re.search(r"@\s*import\b", cleaned, re.I):
            raise BuildError(f"{where} 的 {label} 含有禁止的 @import")
    else:
        for pattern, description in CSS_FORBIDDEN_RES:
            if pattern.search(cleaned):
                raise BuildError(
                    f"{where} 的 {label} 含有禁止的 CSS 结构：{description}"
                )
    fragments: list[str] = []
    for raw_target in _iter_css_url_targets(cleaned, where, label):
        target = raw_target.strip()
        lower = target.lower()
        if target.startswith("#"):
            fragment = target[1:]
            if not fragment or any(ch.isspace() for ch in fragment):
                raise BuildError(f"{where} 的 {label} 含有空的 url(#...) 片段")
            fragments.append(fragment)
        elif lower.startswith("data:image/"):
            info = _decode_image_data_url(target, where, f"{label} 的 url()")
            if info["data_url"] != target:
                raise BuildError(
                    f"{where} 的 {label} 含有非规范的 data:image URL"
                )
        elif allow_font_data and _FINAL_FONT_DATA_RE.fullmatch(target):
            continue
        else:
            raise BuildError(
                f"{where} 的 {label} 的 url() 只允许 #片段、规范 data:image "
                "或受信任的 KaTeX data:font 字体"
            )
    return fragments


def _valid_id(value: object) -> bool:
    return (
        isinstance(value, str)
        and bool(value)
        and _FINAL_ID_WS_RE.search(value) is None
    )


def _fragment_resolves(fragment: str, ids: set[str]) -> bool:
    if fragment in ids:
        return True
    try:
        return unquote(fragment) in ids
    except Exception:
        return False


class _HTMLPageAudit(HTMLParser):
    """Collect enough facts to audit a complete generated HTML page."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.errors: list[str] = []
        self.tag_counts: Counter[str] = Counter()
        self.decls: list[str] = []
        self.ids: list[str] = []
        self.links: list[tuple[str, str, str | None, set[str]]] = []
        self.images: list[dict] = []
        self.styles: list[str] = []
        self.scripts: list[str] = []
        self.css_values: list[tuple[str, str]] = []
        self.metas: list[tuple[dict, bool]] = []
        self.html_attrs: dict | None = None
        self.body_classes: list[str] = []
        self.head_titles: list[str] = []
        self.head_title: str | None = None
        self.katex_count = 0
        self.katex_error_count = 0
        self.noscript_note_count = 0
        self._capture_kind: str | None = None
        self._capture_data: list[str] = []
        self._in_head = False
        self._title_active = False
        self._title_parts: list[str] = []
        self._saw_shell = False

    def _err(self, message: str) -> None:
        self.errors.append(message)

    def handle_decl(self, decl: str) -> None:
        self.decls.append(decl)

    def handle_pi(self, data: str) -> None:
        self._err("出现处理指令，生成的静态页面不应包含 <?...?>")

    def handle_unknown_decl(self, data: str) -> None:
        self._err("出现无法识别的 SGML 声明")

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        self.tag_counts[tag] += 1

        if tag in _FINAL_UNSAFE_TAGS:
            self._err(f"包含不允许的标签 <{tag}>")

        if tag == "html":
            self.html_attrs = dict(attrs)

        if tag == "head":
            self._in_head = True
        elif tag == "body":
            body_class = dict(attrs).get("class")
            if isinstance(body_class, str):
                self.body_classes = body_class.split()

        # Validate attributes before handling element-specific state.
        seen: set[str] = set()
        classes: set[str] = set()
        attr_map: dict[str, str | None] = {}
        for name, value in attrs:
            attr_map[name] = value
            if name in seen:
                self._err(f"<{tag}> 含有重复属性 {name!r}")
            seen.add(name)
            local = name.rsplit(":", 1)[-1]
            if local.startswith("on") and len(local) > 2:
                self._err(f"<{tag}> 含有事件属性 {name!r}")
            if local in BANNED_CONTENT_ATTRS:
                self._err(f"<{tag}> 含有禁止属性 {name!r}")
            if local == "base":
                self._err(f"<{tag}> 含有禁止属性 {name!r}")
            if local == "src":
                if name != "src" or tag != "img":
                    self._err(f"<{tag}> 不允许 {name!r}（只有 <img> 可用 src）")
            if local == "href":
                if name not in ("href", "xlink:href"):
                    self._err(f"<{tag}> 的 href 别名 {name!r} 不受支持")
                classes_here = set(
                    (dict(attrs).get("class") or "").split()
                )
                self.links.append((tag, name, value, classes_here))
            if local in CSS_URL_ATTRS:
                if not isinstance(value, str):
                    self._err(f"<{tag}> 的 {name} 必须是带值的 CSS 属性")
                else:
                    self.css_values.append((f"<{tag}> 的 {name}", value))

        attr_classes = attr_map.get("class")
        if isinstance(attr_classes, str):
            classes = set(attr_classes.split())
        if "katex" in classes:
            self.katex_count += 1
        if "katex-error" in classes:
            self.katex_error_count += 1
        if "noscript-note" in classes:
            self.noscript_note_count += 1

        if tag == "meta":
            if not self._in_head:
                self._err("<meta> 只能出现在 <head> 中")
            self.metas.append((dict(attrs), self._in_head))

        if tag == "a" and "skip-link" in classes:
            pass  # counted from self.links after parsing

        if tag == "img":
            src = attr_map.get("src")
            alt = attr_map.get("alt")
            if not isinstance(src, str) or not src:
                self._err("<img> 缺少非空 src")
            if not isinstance(alt, str) or not alt.strip():
                self._err("<img> 缺少非空 alt")
            self.images.append({"src": src, "alt": alt, "attrs": dict(attrs)})

        if tag in ("style", "script"):
            if attrs:
                self._err(f"<{tag}> 不应带属性")
            if self._capture_kind is not None:
                self._err(f"<{tag}> 开始前上一个内联元素尚未闭合")
            self._capture_kind = tag
            self._capture_data = []

        if tag == "title" and self._in_head:
            if attrs:
                self._err("<head> 的 <title> 不应带属性")
            if self._title_active:
                self._err("出现嵌套的 <title>")
            self._title_active = True
            self._title_parts = []

        if tag == "span" and attr_map.get("id") is not None:
            pass

        # IDs are collected last so their errors are not hidden by class logic.
        if "id" in attr_map:
            value = attr_map.get("id")
            if not _valid_id(value):
                self._err(f"<{tag}> 的 id 必须是非空且不含空白的字符串")
            else:
                self.ids.append(value)

    def handle_startendtag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if self._capture_kind is not None and tag == self._capture_kind:
            content = "".join(self._capture_data)
            if tag == "style":
                self.styles.append(content)
            else:
                self.scripts.append(content)
            self._capture_kind = None
            self._capture_data = []
        if tag == "title" and self._title_active:
            self.head_title = "".join(self._title_parts)
            self.head_titles.append(self.head_title)
            self._title_active = False
            self._title_parts = []
        if tag == "head":
            if self._title_active:
                self._err("<title> 在 </head> 前没有闭合")
            self._in_head = False

    def handle_data(self, data: str) -> None:
        if self._capture_kind is not None:
            self._capture_data.append(data)
        elif self._title_active:
            self._title_parts.append(data)

    def finish(self) -> None:
        if self._capture_kind is not None:
            self._err(f"<{self._capture_kind}> 在文档末尾仍未闭合")
        if self._title_active:
            self._err("<title> 在文档末尾仍未闭合")
        if self._saw_shell:
            self._err("内部检查状态异常")


class _FinalAudit:
    """Return values of the final static verification."""

    def __init__(self, checks: list[dict], stats: dict):
        self.checks = checks
        self.stats = stats


def _audit_pages(
    pages: dict[str, str],
    model: dict,
    engine: dict,
    processor: ContentProcessor,
    assets: dict,
) -> _FinalAudit:
    """Verify the generated HTML; raise BuildError if anything fails."""
    errors: list[str] = []
    book = model["book"]
    units = model["units"]
    unit_by_file = {unit["file"]: unit for unit in units}

    expected_files: list[str] = ["index.html"] + [unit["file"] for unit in units]
    if set(pages) != set(expected_files):
        missing = sorted(set(expected_files) - set(pages))
        extra = sorted(set(pages) - set(expected_files))
        if missing:
            errors.append("缺少页面：" + "、".join(missing))
        if extra:
            errors.append("出现未声明页面：" + "、".join(extra))
    if set(processor.pages) != set(expected_files):
        errors.append("公式处理器的页面集合与 manifest 页面集合不一致")

    audits: dict[str, _HTMLPageAudit] = {}
    for file_name, html_text in pages.items():
        parser = _HTMLPageAudit()
        try:
            parser.feed(html_text)
            parser.close()
            if parser._capture_kind is not None:
                parser._err(f"<{parser._capture_kind}> 未闭合")
            if parser._title_active:
                parser._err("<title> 未闭合")
        except Exception as exc:  # HTMLParser may reject malformed markup
            parser._err(f"HTML 无法解析：{type(exc).__name__}")
        audits[file_name] = parser
        for message in parser.errors:
            errors.append(f"{file_name}: {message}")

    id_sets: dict[str, set[str]] = {}
    for file_name, parser in audits.items():
        counts = Counter(parser.ids)
        for ident, count in sorted(counts.items()):
            if count > 1:
                errors.append(f"{file_name}: id 重复 {ident!r}（{count} 次）")
        id_sets[file_name] = set(parser.ids)

    expected_style_values = [
        assets["katex_css"].strip(),
        assets["study_css"].strip(),
        _NOSCRIPT_CSS.strip(),
    ]
    expected_script_values = [assets["study_js"].strip()]
    if engine["mode"] == "runtime":
        # Added per page below when the page actually contains formulas.
        pass

    css_ref_cache: dict[tuple[str, bool], list[str]] = {}

    def css_refs(value: str, label: str, *, allow_font: bool) -> list[str]:
        key = (value, allow_font)
        if key in css_ref_cache:
            return css_ref_cache[key]
        try:
            refs = _check_css_value(
                value, label, label, allow_font_data=allow_font
            )
        except BuildError as exc:
            raise
        css_ref_cache[key] = refs
        return refs

    def check_css(value: str, label: str, *, allow_font: bool) -> list[str] | None:
        try:
            return css_refs(value, label, allow_font=allow_font)
        except BuildError as exc:
            errors.append(str(exc))
            return None

    total_ids = 0
    total_links = 0
    total_fragment_links = 0
    total_external_links = 0
    total_images = 0
    total_styles = 0
    total_scripts = 0
    total_css_urls = 0
    total_katex = 0

    for file_name in expected_files:
        if file_name not in pages:
            continue
        parser = audits.get(file_name)
        page_meta = processor.pages.get(file_name)
        if parser is None or page_meta is None:
            errors.append(f"{file_name}: 缺少解析或公式统计上下文")
            continue
        html_text = pages[file_name]
        if not html_text.startswith("<!DOCTYPE html>\n"):
            errors.append(f"{file_name}: 文档必须以 <!DOCTYPE html> 开头")
        if "\ufeff" in html_text[:3] or "\r" in html_text:
            errors.append(f"{file_name}: HTML 应使用 UTF-8 无 BOM 的 LF 文本")
        decls = [" ".join(item.split()).lower() for item in parser.decls]
        if decls != ["doctype html"]:
            errors.append(f"{file_name}: 必须且只能有一个 HTML5 doctype")
        if MATH_MARKER_PREFIX in html_text:
            errors.append(f"{file_name}: 残留公式占位符")

        if parser.head_title is None:
            errors.append(f"{file_name}: 缺少 <title>")

        if parser.tag_counts.get("html", 0) != 1:
            errors.append(f"{file_name}: 必须有一个 <html> 根元素")
        if parser.tag_counts.get("head", 0) != 1:
            errors.append(f"{file_name}: 必须有一个 <head>")
        if parser.tag_counts.get("body", 0) != 1:
            errors.append(f"{file_name}: 必须有一个 <body>")
        if parser.tag_counts.get("main", 0) != 1:
            errors.append(f"{file_name}: 必须有一个 <main>")
        if parser.tag_counts.get("h1", 0) != 1:
            errors.append(f"{file_name}: 必须恰好有一个 <h1>")
        if parser.katex_error_count:
            errors.append(f"{file_name}: 出现 .katex-error")

        html_attrs = parser.html_attrs or {}
        if html_attrs.get("lang") != book["language"]:
            errors.append(f"{file_name}: <html lang> 与 manifest 不一致")
        if html_attrs.get("data-math-mode") != engine["mode"]:
            errors.append(f"{file_name}: data-math-mode 不一致")

        is_index = file_name == "index.html"
        unit = None if is_index else unit_by_file.get(file_name)
        has_math = bool(page_meta["has_math"])
        expected_has_math = "true" if has_math else "false"
        if html_attrs.get("data-has-math") != expected_has_math:
            errors.append(f"{file_name}: data-has-math 不一致")
        expected_body_class = "index-page" if is_index else "unit-page"
        if parser.body_classes != [expected_body_class]:
            errors.append(f"{file_name}: <body> class 应为 {expected_body_class}")
        if unit is None and not is_index:
            errors.append(f"{file_name}: 找不到对应的单元元数据")

        if is_index:
            expected_title = book["title"]
        elif unit is not None:
            expected_title = f"{unit['title']} · {book['short_title']}"
        else:
            expected_title = ""
        if parser.head_titles != [expected_title]:
            errors.append(f"{file_name}: <title> 与预期不一致")

        # Metadata is generated by the assembler; require the exact set.
        seen_meta: Counter[str] = Counter()
        for attrs, in_head in parser.metas:
            if not in_head:
                errors.append(f"{file_name}: <meta> 必须位于 <head>")
            if set(attrs) == {"charset"}:
                value = attrs.get("charset")
                if not isinstance(value, str) or value.lower() != "utf-8":
                    errors.append(f"{file_name}: charset 必须为 utf-8")
                else:
                    seen_meta["charset"] += 1
            elif set(attrs) == {"name", "content"}:
                name = attrs.get("name")
                content = attrs.get("content")
                if name in ("viewport", "color-scheme", "generator"):
                    seen_meta[str(name)] += 1
                    if name == "viewport" and content != "width=device-width, initial-scale=1":
                        errors.append(f"{file_name}: viewport meta 不一致")
                    if name == "color-scheme" and content != "light":
                        errors.append(f"{file_name}: color-scheme meta 不一致")
                    if name == "generator" and content != f"{TOOL_NAME} {TOOL_VERSION}":
                        errors.append(f"{file_name}: generator meta 不一致")
                else:
                    errors.append(f"{file_name}: 出现非预期 <meta name>")
            else:
                errors.append(f"{file_name}: 出现非预期 <meta> 属性集合")
        for meta_key in ("charset", "viewport", "color-scheme", "generator"):
            if seen_meta[meta_key] != 1:
                errors.append(f"{file_name}: 缺少或重复 {meta_key} <meta>")

        # Scripts and styles must be exactly the trusted inline assets.
        actual_styles = [item.strip() for item in parser.styles]
        if actual_styles != expected_style_values:
            errors.append(f"{file_name}: <style> 内容或顺序不是受信任的内联样式")
        expected_scripts = [assets["study_js"].strip()]
        if engine["mode"] == "runtime" and has_math:
            init_script = _init_math_script(book)
            expected_scripts.extend(
                [
                    assets["katex_js"].strip(),
                    assets["auto_render_js"].strip(),
                    init_script.strip(),
                ]
            )
        actual_scripts = [item.strip() for item in parser.scripts]
        if actual_scripts != expected_scripts:
            errors.append(f"{file_name}: <script> 内容或数量不是受信任的内联脚本")
        total_styles += len(parser.styles)
        total_scripts += len(parser.scripts)

        # Collect all inline CSS url() fragments and check them against IDs.
        style_fragment_refs: list[str] = []
        for style_text in parser.styles:
            refs = check_css(style_text, "受信任内联样式", allow_font=True)
            if refs is None:
                continue
            style_fragment_refs.extend(refs)
            total_css_urls += len(refs)
        attr_fragment_refs: list[str] = []
        for label, value in parser.css_values:
            refs = check_css(value, label, allow_font=False)
            if refs is None:
                continue
            attr_fragment_refs.extend(refs)
            total_css_urls += len(refs)
        for fragment in style_fragment_refs + attr_fragment_refs:
            if not _fragment_resolves(fragment, id_sets[file_name]):
                errors.append(
                    f"{file_name}: CSS url(#{fragment}) 指向不存在的 id"
                )

        # Images: exactly the canonical data image syntax and non-empty alt.
        if len(parser.images) != len(page_meta["images"]):
            errors.append(
                f"{file_name}: <img> 数量与处理记录不一致"
            )
        for image in parser.images:
            src = image["src"]
            if not isinstance(src, str) or not _FINAL_IMAGE_RE.match(src):
                errors.append(f"{file_name}: <img> src 不是规范的内嵌 data:image")
                continue
            try:
                info = _decode_image_data_url(src, f"{file_name} 的 <img>", "src")
            except BuildError as exc:
                errors.append(str(exc))
                continue
            if info["data_url"] != src:
                errors.append(f"{file_name}: <img> src 不是规范的 data:image URL")
        total_images += len(parser.images)

        # Internal links, fragment targets and external link restrictions.
        href_seen: list[tuple[str, str, str, set[str]]] = []
        for tag, attr_name, href, classes_here in parser.links:
            if href is None:
                errors.append(f"{file_name}: <{tag}> 的 {attr_name} 没有值")
                continue
            if not isinstance(href, str):
                errors.append(f"{file_name}: <{tag}> 的 {attr_name} 不是字符串")
                continue
            if href != href.strip() or any(
                ord(ch) < 32 or ord(ch) == 127 for ch in href
            ) or "\\" in href:
                errors.append(f"{file_name}: <{tag}> 的链接含控制符、空白或反斜杠")
                continue
            href_seen.append((tag, attr_name, href, classes_here))
            total_links += 1
            if href.startswith("#"):
                total_fragment_links += 1
                fragment = href[1:]
                if fragment and not _fragment_resolves(fragment, id_sets[file_name]):
                    errors.append(
                        f"{file_name}: 链接 {href!r} 指向不存在的 id"
                    )
                continue
            if tag != "a":
                errors.append(
                    f"{file_name}: 非锚点 <{tag}> 的 href 只能指向 #片段"
                )
                continue
            split = urlsplit(href)
            if split.scheme:
                scheme = split.scheme.lower()
                if scheme in ("http", "https"):
                    if not split.netloc:
                        errors.append(f"{file_name}: 外部链接缺少主机名")
                    else:
                        total_external_links += 1
                    continue
                if scheme == "mailto":
                    if not split.path.strip():
                        errors.append(f"{file_name}: mailto 链接缺少地址")
                    else:
                        total_external_links += 1
                    continue
                errors.append(
                    f"{file_name}: 锚点链接协议不受允许：{scheme}"
                )
                continue
            if split.netloc:
                errors.append(f"{file_name}: 不允许网络路径链接")
                continue
            if split.query:
                errors.append(f"{file_name}: 本地链接不允许查询参数")
                continue
            if not split.path:
                errors.append(f"{file_name}: 锚点链接缺少目标文件")
                continue
            try:
                decoded = unquote(split.path)
            except Exception:
                decoded = ""
            if (
                not decoded
                or decoded.startswith("/")
                or decoded.startswith("\\")
                or ":" in decoded
                or "\\" in decoded
                or not all(
                    part not in ("", ".", "..")
                    for part in decoded.split("/")
                )
            ):
                errors.append(f"{file_name}: 本地链接路径不安全或不是生成页面：{split.path!r}")
                continue
            if decoded not in pages:
                errors.append(
                    f"{file_name}: 本地链接 {split.path!r} 不指向本次生成的页面"
                )
                continue
            if split.fragment and not _fragment_resolves(
                split.fragment, id_sets.get(decoded, set())
            ):
                errors.append(
                    f"{file_name}: 跨页链接 {href!r} 的片段不存在"
                )

        skip_links = [
            href
            for tag, _attr, href, classes_here in href_seen
            if tag == "a" and "skip-link" in classes_here
        ]
        if skip_links != ["#main-content"]:
            errors.append(f"{file_name}: 跳转正文链接应恰好为 #main-content")

        # Instrumentation / no-script note.
        if parser.noscript_note_count != 1:
            errors.append(f"{file_name}: 无脚本提示应恰好出现一次")
        if parser.katex_count and engine["mode"] == "runtime":
            errors.append(f"{file_name}: 运行时模式不应预渲染 .katex")
        if engine["mode"] == "prerender":
            if parser.katex_count != page_meta["occurrences"]:
                errors.append(
                    f"{file_name}: 预渲染 .katex 数量与公式出现次数不一致"
                )
        elif parser.katex_count != 0:
            errors.append(f"{file_name}: 运行时模式页面初始不应包含 .katex")
        total_katex += parser.katex_count

        # Required structure / deterministic UI IDs.
        required_ids = {
            "top",
            "main-content",
            "fs-announcer",
            "fs-down",
            "fs-reset",
            "fs-up",
            "progress-fill",
        }
        if is_index:
            required_ids.update(
                {"usage-title", "source-title", "chapters-title"}
            )
            if book["_html"].get("usage_note") is not None:
                required_ids.add("usage-note-title")
            if book["_html"].get("notation"):
                required_ids.add("notation-title")
        else:
            required_ids.update(
                {
                    "sidebar",
                    "nav-toggle",
                    "nav-close",
                    "nav-backdrop",
                    "unit-goals-title",
                }
            )
        for ident in sorted(required_ids):
            if ident not in id_sets[file_name]:
                errors.append(f"{file_name}: 缺少必要元素 id={ident!r}")
        has_solutions = bool(
            not is_index and unit is not None and any(
                block["items"] for block in unit["blocks"]
            )
        )
        if has_solutions and "expand-all" not in id_sets[file_name]:
            errors.append(f"{file_name}: 有题解但缺少 expand-all 按钮")
        if not has_solutions and "expand-all" in id_sets[file_name]:
            errors.append(f"{file_name}: 无题解却出现 expand-all 按钮")

        total_ids += len(parser.ids)

    if errors:
        unique_errors = list(dict.fromkeys(errors))
        shown = "\n".join(f"- {item}" for item in unique_errors[:35])
        extra = (
            f"\n- 另有 {len(unique_errors) - 35} 项问题"
            if len(unique_errors) > 35
            else ""
        )
        raise BuildError(
            "最终静态检查失败，未写入任何 HTML、报告或清单：\n" + shown + extra
        )

    checks = [
        {
            "name": "html.document",
            "ok": True,
            "detail": f"{len(pages)} 个页面可解析，doctype、标题、语言与根属性一致。",
        },
        {
            "name": "html.ids_and_links",
            "ok": True,
            "detail": (
                f"{total_ids} 个 id 唯一；{total_links} 个 href 通过检查"
                f"（页面内片段 {total_fragment_links}，外部 {total_external_links}）。"
            ),
        },
        {
            "name": "html.images",
            "ok": True,
            "detail": f"{total_images} 个 <img> 均为规范 data:image，且 alt 非空。",
        },
        {
            "name": "html.inline_assets",
            "ok": True,
            "detail": (
                f"{total_styles} 个内联样式块与 {total_scripts} 个内联脚本"
                "均为受信任的固定资产，不含外部或非预期资源。"
            ),
        },
        {
            "name": "html.css_urls",
            "ok": True,
            "detail": (
                f"{total_css_urls} 个 CSS 局部 #片段引用均已解析；"
                "内嵌 data:image 与 KaTeX data:font 字体 URL 通过白名单。"
            ),
        },
        {
            "name": "html.math",
            "ok": True,
            "detail": (
                f"{engine['mode']} 模式：共 {total_katex} 个 .katex 元素；"
                "预渲染数量与公式出现次数一致，运行时页面未提前生成 .katex。"
            ),
        },
        {
            "name": "html.structure",
            "ok": True,
            "detail": "跳转正文、单 h1、必要 UI 控件、答案展开按钮条件和无脚本提示均通过。",
        },
    ]
    stats = {
        "pages": len(pages),
        "ids": total_ids,
        "hrefs": total_links,
        "fragment_links": total_fragment_links,
        "external_links": total_external_links,
        "images": total_images,
        "style_elements": total_styles,
        "script_elements": total_scripts,
        "css_url_targets": total_css_urls,
        "katex_elements": total_katex,
    }
    return _FinalAudit(checks=checks, stats=stats)


# ---------------------------------------------------------------------------
# Build report, inventory and atomic-on-validation output writing
# ---------------------------------------------------------------------------

_INVENTORY_HEADER = [
    "unit_id",
    "kind",
    "number",
    "title",
    "file",
    "chapter_id",
    "sections",
    "pages",
    "minutes",
    "part",
    "parts",
    "no_exercises",
    "block_count",
    "block_kinds",
    "item_count",
    "item_types",
    "review_roles",
    "has_math",
    "occurrences",
    "unique_formulas",
    "image_count",
    "image_bytes",
    "html_bytes",
    "warnings",
]


def _safe_report_path(value: object) -> str | None:
    """Keep report metadata relative (or at worst a bare basename)."""
    if value is None:
        return None
    text = str(value).replace("\\", "/")
    if not text:
        return ""
    if text.startswith("/") or WINDOWS_DRIVE_RE.match(text):
        name = text.rstrip("/").rsplit("/", 1)[-1]
        return name or "."
    return text


def _output_dir_label(output_dir: Path, manifest_dir: Path) -> str:
    try:
        return output_dir.relative_to(manifest_dir).as_posix() or "."
    except ValueError:
        return output_dir.name or "."


def _ordered_counts(values: list[str], order: tuple[str, ...]) -> dict[str, int]:
    counts = Counter(values)
    result: dict[str, int] = {}
    for key in order:
        if counts.get(key):
            result[key] = counts[key]
    for key in sorted(counts):
        if key not in result:
            result[key] = counts[key]
    return result


def _fmt_counts(counts: dict[str, int]) -> str:
    return "; ".join(f"{key}:{value}" for key, value in counts.items())


def _pages_pair_text_meta(obj: dict) -> str:
    printed = obj.get("printed_pages")
    pdf = obj.get("pdf_pages")
    if printed and pdf:
        return f"{printed} / {pdf}"
    return str(printed or pdf or "")


def _section_text_for_csv(unit: dict) -> str:
    return "; ".join(
        f"{section['number']} {section['title']}" for section in unit["sections"]
    )


def _image_meta(record: dict) -> dict:
    meta = {
        "alt": record.get("alt", ""),
        "mime": record.get("mime"),
        "bytes": record.get("bytes"),
        "origin": record.get("origin"),
    }
    if "source" in record:
        meta["source"] = _safe_report_path(record.get("source"))
    return meta


def _pages_math_summary(page_data: dict) -> dict:
    return {
        "occurrences": page_data["occurrences"],
        "unique_formulas": len(page_data["formula_keys"]),
        "has_math": bool(page_data["has_math"]),
    }


def _collect_extra_html(output_dir: Path, generated_files: list[str]) -> list[str]:
    if not output_dir.exists() or not output_dir.is_dir():
        return []
    generated_casefold = {name.casefold() for name in generated_files}
    extras: list[str] = []
    for dirpath, dirnames, filenames in os.walk(output_dir, followlinks=False):
        for filename in filenames:
            if not filename.lower().endswith(".html"):
                continue
            rel = (
                Path(dirpath, filename)
                .relative_to(output_dir)
                .as_posix()
            )
            if rel.casefold() not in generated_casefold:
                extras.append(rel)
    return sorted(extras)


def _math_limits(mode: str) -> list[str]:
    if mode == "prerender":
        return [
            "公式由 KaTeX 在构建时预渲染；页面运行时不加载 KaTeX 脚本，"
            "但换行、字号缩放和窄屏表现仍需浏览器实测。",
            "预渲染通过只证明 TeX 可被 KaTeX 排版，不证明公式、答案或推导在数学上正确。",
        ]
    return [
        "公式在运行时由内嵌 KaTeX 和自动渲染脚本排版，初始 HTML 中没有 .katex 结果。",
        "禁用 JavaScript 时只有 TeX 源文本；字号按钮和“展开全部答案”也不可用。",
        "运行时公式模式必须用真实浏览器验证公式、宏、no-JS 降级和离线自足，不能只依赖静态构建检查。",
    ]


def _build_report_and_inventory(
    model: dict,
    engine: dict,
    processor: ContentProcessor,
    pages: dict[str, str],
    audit: _FinalAudit,
    *,
    output_dir: Path,
    extra_html: list[str],
    settings: dict,
) -> tuple[dict, str]:
    book = model["book"]
    units = model["units"]
    warnings = list(model["warnings"])
    built_at = (
        datetime.now(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )
    all_math_unique = len(processor.formulas)
    total_occurrences = sum(
        page_data["occurrences"] for page_data in processor.pages.values()
    )

    page_math = {}
    for file_name in ["index.html"] + [unit["file"] for unit in units]:
        page_math[file_name] = _pages_math_summary(processor.pages[file_name])

    index_data = processor.pages["index.html"]
    index_html = pages["index.html"]
    index_report = {
        "file": "index.html",
        "title": book["title"],
        "bytes": len(index_html.encode("utf-8")),
        "has_math": bool(index_data["has_math"]),
        "occurrences": index_data["occurrences"],
        "unique_formulas": len(index_data["formula_keys"]),
        "images": [_image_meta(record) for record in index_data["images"]],
    }

    unit_reports: list[dict] = []
    inventory_rows: list[list[str]] = []
    all_images: list[dict] = []
    image_total_bytes = 0
    for record in index_data["images"]:
        all_images.append(_image_meta(record))
        image_total_bytes += int(record.get("bytes") or 0)

    for unit in units:
        page_data = processor.pages[unit["file"]]
        html_bytes = len(pages[unit["file"]].encode("utf-8"))
        images = [_image_meta(record) for record in page_data["images"]]
        all_images.extend(images)
        image_total_bytes += sum(
            int(record.get("bytes") or 0) for record in page_data["images"]
        )
        block_kinds = _ordered_counts(
            [block["kind"] for block in unit["blocks"]], BLOCK_KINDS
        )
        all_items = [
            item for block in unit["blocks"] for item in block["items"]
        ]
        item_types = _ordered_counts(
            [item["type"] for item in all_items], ITEM_TYPES
        )
        roles = _ordered_counts(
            [block["role"] for block in unit["blocks"] if block["role"]],
            REVIEW_ROLES,
        )
        warning_codes = list(
            dict.fromkeys(
                warning["code"]
                for warning in warnings
                if warning.get("unit") == unit["id"]
            )
        )
        math_summary = _pages_math_summary(page_data)
        image_bytes = sum(
            int(record.get("bytes") or 0) for record in page_data["images"]
        )
        unit_report = {
            "id": unit["id"],
            "kind": unit["kind"],
            "number": unit["number"],
            "title": unit["title"],
            "file": unit["file"],
            "chapter_id": unit["chapter"]["id"] if unit["chapter"] else None,
            "source_file": _safe_report_path(unit.get("_source")),
            "sections": [
                {
                    "number": section["number"],
                    "title": section["title"],
                    "printed_pages": section.get("printed_pages"),
                    "pdf_pages": section.get("pdf_pages"),
                }
                for section in unit["sections"]
            ],
            "printed_pages": unit.get("printed_pages"),
            "pdf_pages": unit.get("pdf_pages"),
            "estimated_minutes": unit.get("estimated_minutes"),
            "part": unit.get("part"),
            "parts": unit.get("parts"),
            "no_exercises": bool(unit["no_exercises"]),
            "block_count": len(unit["blocks"]),
            "block_kinds": block_kinds,
            "item_count": len(all_items),
            "item_types": item_types,
            "review_roles": list(roles),
            "math": math_summary,
            "images": images,
            "html_bytes": html_bytes,
            "warning_codes": warning_codes,
        }
        unit_reports.append(unit_report)
        inventory_rows.append(
            [
                unit["id"],
                unit["kind"],
                unit["number"],
                unit["title"],
                unit["file"],
                unit["chapter"]["id"] if unit["chapter"] else "",
                _section_text_for_csv(unit),
                _pages_pair_text_meta(unit),
                "" if unit.get("estimated_minutes") is None else str(unit["estimated_minutes"]),
                "" if unit.get("part") is None else str(unit["part"]),
                "" if unit.get("parts") is None else str(unit["parts"]),
                "true" if unit["no_exercises"] else "false",
                str(len(unit["blocks"])),
                _fmt_counts(block_kinds),
                str(len(all_items)),
                _fmt_counts(item_types),
                "; ".join(review_role for review_role in REVIEW_ROLES if review_role in roles),
                "true" if math_summary["has_math"] else "false",
                str(math_summary["occurrences"]),
                str(math_summary["unique_formulas"]),
                str(len(images)),
                str(image_bytes),
                str(html_bytes),
                "; ".join(warning_codes),
            ]
        )

    chapters: list[dict] = []
    unassigned_unit_ids: list[str] = []
    for group in model["chapter_groups"]:
        chapter = group["chapter"]
        if chapter is None:
            unassigned_unit_ids.extend(unit["id"] for unit in group["units"])
        else:
            chapters.append(
                {
                    "id": chapter["id"],
                    "label": chapter["label"],
                    "title": chapter["title"],
                    "review_required": bool(chapter["review_required"]),
                    "unit_ids": [unit["id"] for unit in group["units"]],
                }
            )

    mime_counts: dict[str, int] = {}
    origin_counts: dict[str, int] = {}
    for image in all_images:
        mime = str(image.get("mime") or "unknown")
        origin = str(image.get("origin") or "unknown")
        mime_counts[mime] = mime_counts.get(mime, 0) + 1
        origin_counts[origin] = origin_counts.get(origin, 0) + 1

    node_name = Path(engine["node"]).name if engine.get("node") else None
    math_limit_list = _math_limits(engine["mode"])
    report = {
        "schema": 1,
        "tool": TOOL_NAME,
        "version": TOOL_VERSION,
        "built_at_utc": built_at,
        "manifest": model["manifest_path"].name,
        "output_dir": {
            "path": _output_dir_label(output_dir, model["manifest_dir"]),
            "source": model["output_dir_source"],
        },
        "settings": settings,
        "book": {
            "title": book["title"],
            "short_title": book["short_title"],
            "author": book.get("author"),
            "edition": book.get("edition"),
            "language": book["language"],
            "has_usage_note": book["_html"].get("usage_note") is not None,
            "has_source_note": book["_html"].get("source_note") is not None,
            "notation_count": len(book["_html"].get("notation") or []),
            "macro_count": len(book["macros"]),
        },
        "math": {
            "mode": engine["mode"],
            "reason": engine["reason"],
            "node": node_name,
            "node_version": engine.get("node_version"),
            "fallback": bool(engine.get("fallback")),
            "forced": bool(engine.get("forced")),
            "katex_version": KATEX_VERSION,
            "unique_formulas": all_math_unique,
            "occurrences": total_occurrences,
            "has_math_pages": sum(
                1 for item in page_math.values() if item["has_math"]
            ),
            "pages": [
                {"file": file_name, **page_math[file_name]}
                for file_name in ["index.html"] + [unit["file"] for unit in units]
            ],
            "limits": math_limit_list,
        },
        "chapters": chapters,
        "unassigned_unit_ids": unassigned_unit_ids,
        "units": unit_reports,
        "images": {
            "count": len(all_images),
            "bytes": image_total_bytes,
            "by_mime": mime_counts,
            "by_origin": origin_counts,
        },
        "index": index_report,
        "warnings": warnings,
        "warning_count": len(warnings),
        "extra_html": extra_html,
        "checks": [
            {
                "name": "manifest.model",
                "ok": True,
                "detail": (
                    f"manifest 与 {len(units)} 个学习单元通过结构和范围校验；"
                    f"质量警告 {len(warnings)} 条。"
                ),
            }
        ]
        + audit.checks,
        "limitations": [
            "构建报告只记录静态构建检查。它不包含浏览器交互、字号持久化、抽屉、"
            "视口溢出、触控目标或 no-JS 行为的实测结果；这些必须用 verify_html.py 验证。",
            "原书/编者来源、答案、页码映射、角色标签与图形几何由输入 JSON 编写，"
            "构建器不判断其是否真实、正确、完整或已获授权。",
            "构建器不读取源 PDF；inspect_pdf.py / extract_pdf.py 的扫描与 OCR 结果需要单独核对。",
            "构建器已把本地图片内嵌为 data URL，但不对 SVG/PNG 的数学含义或印刷质量负责。",
        ],
        "manual_review": [
            "核对原书摘录、题目、图片的使用许可，以及 usage_note、source_note 对来源的说明是否如实。",
            "逐题核对答案、解析和答案来源；尤其检查自动标签与自编例题/解答的归属。",
            "核对 printed_pages / pdf_pages 与真实书页、PDF 物理页的对应关系，以及 section 覆盖范围。",
            "核对图形、矢量示意图和矩阵算例的几何与数学正确性。",
            "在目标浏览器中运行 verify_html.py，验收所有视口、交互、no-JS 与离线单页复制。",
        ],
    }
    if engine["mode"] == "runtime":
        report["manual_review"].append(
            "运行时公式模式需在浏览器中确认所有公式渲染成功、无 .katex-error，"
            "并查看 no-JS 模式下是否只显示 TeX 源文本。"
        )

    csv_buffer = io.StringIO(newline="")
    writer = csv.writer(csv_buffer, lineterminator="\n")
    writer.writerow(_INVENTORY_HEADER)
    writer.writerows(inventory_rows)
    inventory_text = csv_buffer.getvalue()
    return report, inventory_text


def _preflight_write_targets(
    generated_targets: list[tuple[str, Path]],
) -> None:
    for label, target in generated_targets:
        if target.is_symlink():
            raise BuildError(f"拒绝写入符号链接目标：{label}")
        if target.exists() and not target.is_file():
            raise BuildError(f"输出目标已存在但不是普通文件：{label}")


def build_site(
    manifest_path: Path | str,
    *,
    output_dir: str | None = None,
    node: str | None = None,
    runtime_math: bool = False,
    require_prerender: bool = False,
    strict: bool = False,
    allow_missing_review: bool = False,
) -> dict:
    """Build one manifest.  Nothing is written unless all checks pass."""
    manifest_path = Path(manifest_path)
    model = prepare_model(
        manifest_path,
        None if output_dir is None else str(output_dir),
        allow_missing_review=allow_missing_review,
        strict=strict,
    )
    engine = detect_math_engine(
        runtime_math=runtime_math,
        require_prerender=require_prerender,
        node_override=node,
    )
    processor = ContentProcessor(engine["mode"])
    process_model_content(model, processor)
    if engine["mode"] == "prerender":
        processor.render_formulas(engine["node"], model["book"]["macros"])
    assets = load_page_assets()
    pages = render_pages(model, engine, processor, assets)
    audit = _audit_pages(pages, model, engine, processor, assets)

    output_path = model["output_dir"]
    generated_files = ["index.html"] + [unit["file"] for unit in model["units"]]
    extra_html = _collect_extra_html(output_path, generated_files)
    settings = {
        "strict": bool(strict),
        "allow_missing_review": bool(allow_missing_review),
        "runtime_math_requested": bool(runtime_math),
        "require_prerender": bool(require_prerender),
        "node_override_supplied": node is not None,
        "output_dir_source": model["output_dir_source"],
    }
    report, inventory_text = _build_report_and_inventory(
        model,
        engine,
        processor,
        pages,
        audit,
        output_dir=output_path,
        extra_html=extra_html,
        settings=settings,
    )
    report_text = (
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=False)
        + "\n"
    )
    report_path = model["manifest_dir"] / "build_report.json"
    inventory_path = model["manifest_dir"] / "inventory.csv"

    # Serialize and preflight every path before creating or modifying anything.
    page_bytes = {
        name: html_text.encode("utf-8") for name, html_text in pages.items()
    }
    report_bytes = report_text.encode("utf-8")
    inventory_bytes = b"\xef\xbb\xbf" + inventory_text.encode("utf-8")
    _preflight_write_targets(
        [(name, output_path / name) for name in generated_files]
        + [
            ("build_report.json", report_path),
            ("inventory.csv", inventory_path),
        ]
    )

    try:
        output_path.mkdir(parents=True, exist_ok=True)
        for file_name in generated_files:
            with open(output_path / file_name, "wb") as handle:
                handle.write(page_bytes[file_name])
        with open(report_path, "wb") as handle:
            handle.write(report_bytes)
        with open(inventory_path, "wb") as handle:
            handle.write(inventory_bytes)
    except OSError as exc:
        raise BuildError(f"写入构建产物失败：{exc}") from None

    return {
        "model": model,
        "engine": engine,
        "processor": processor,
        "pages": pages,
        "report": report,
        "report_path": report_path,
        "inventory_path": inventory_path,
        "output_dir": output_path,
        "total_bytes": sum(len(value) for value in page_bytes.values()),
        "warning_count": len(model["warnings"]),
    }


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="从 manifest 与单元 JSON 构建离线学习 HTML 课件（不读取 PDF）。"
    )
    parser.add_argument("manifest", type=Path, help="manifest.json 的路径")
    parser.add_argument(
        "--output-dir",
        default=None,
        help="覆盖 manifest.output_dir；相对路径按当前工作目录解析。",
    )
    parser.add_argument(
        "--node",
        default=None,
        help="指定 Node.js 可执行文件；与 --runtime-math 不能同时使用。",
    )
    parser.add_argument(
        "--runtime-math",
        action="store_true",
        help="强制在浏览器运行时排版公式，不运行 Node.js 预渲染。",
    )
    parser.add_argument(
        "--require-prerender",
        action="store_true",
        help="缺少可用 Node.js 时失败，而不是降级为运行时公式。",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="把质量问题警告当作错误；验证失败时不写任何文件。",
    )
    parser.add_argument(
        "--allow-missing-review",
        action="store_true",
        help="允许 require_review 的章节未提供章末复习单元。",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    args = _build_arg_parser().parse_args(argv)
    try:
        summary = build_site(
            args.manifest,
            output_dir=args.output_dir,
            node=args.node,
            runtime_math=args.runtime_math,
            require_prerender=args.require_prerender,
            strict=args.strict,
            allow_missing_review=args.allow_missing_review,
        )
    except BuildError as exc:
        print(f"构建失败：{exc}", file=sys.stderr)
        return 1

    engine = summary["engine"]
    if engine.get("fallback"):
        print(
            f"提示：{engine['reason']}；公式将降级为浏览器运行时渲染。",
            file=sys.stderr,
        )
    report = summary["report"]
    print(
        f"构建完成：{len(report['units'])} 个单元，{len(summary['pages'])} 个页面，"
        f"共 {summary['total_bytes']:,} 字节。"
    )
    print(
        f"公式模式：{engine['mode']}；唯一公式 {report['math']['unique_formulas']} 个，"
        f"出现 {report['math']['occurrences']} 次；质量警告 {summary['warning_count']} 条。"
    )
    print(f"输出目录：{summary['output_dir']}")
    print(f"构建报告：{summary['report_path']}")
    print(f"清单：{summary['inventory_path']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
