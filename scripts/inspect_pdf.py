#!/usr/bin/env python3
"""Inspect a PDF's metadata, outline and per-page text/image heuristics.

The PDF is opened read-only and is never modified.  PyMuPDF is imported
lazily so that ``--help`` and clear dependency errors work in any Python.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path


TOOL_NAME = "textbook-pdf-to-study-html"
TOOL_VERSION = "0.1.0"
MAX_OUTLINE_ENTRIES = 200
MAX_TITLE_CHARS = 300
MAX_FIRST_LINE_CHARS = 160


class ToolError(Exception):
    def __init__(self, message: str, exit_code: int = 1) -> None:
        super().__init__(message)
        self.exit_code = exit_code


def _fitz():
    try:
        import fitz  # type: ignore
    except Exception as exc:  # pragma: no cover - exercised via missing-deps test
        raise ToolError(
            "缺少 PyMuPDF（无法 import fitz）。请在已安装 PyMuPDF 的 Python 中运行；"
            f"例如 C:\\python3.10.11\\python.exe。原始错误：{type(exc).__name__}: {exc}",
            2,
        ) from None
    return fitz


def _utc_now() -> str:
    return (
        datetime.now(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def _clip(text: object, limit: int) -> str:
    value = "" if text is None else str(text)
    value = " ".join(value.split())
    if len(value) <= limit:
        return value
    return value[: limit - 1] + "…"


def _non_ws_chars(text: str) -> int:
    return sum(1 for ch in text if not ch.isspace())


def _first_line(text: str) -> str:
    for raw in text.splitlines():
        line = " ".join(raw.split())
        if line:
            return line[:MAX_FIRST_LINE_CHARS]
    return ""


def _open_pdf(path: Path):
    if not path.exists():
        raise ToolError(f"找不到 PDF 文件：{path.name}")
    if not path.is_file():
        raise ToolError(f"PDF 路径不是普通文件：{path.name}")
    fitz = _fitz()
    try:
        return fitz.open(str(path))
    except Exception as exc:
        raise ToolError(f"无法打开 PDF（{path.name}）：{type(exc).__name__}: {exc}") from None


def _metadata_dict(doc) -> tuple[dict, str | None]:
    try:
        raw = doc.metadata or {}
    except Exception as exc:
        return {}, f"无法读取 PDF 元数据：{type(exc).__name__}: {exc}"
    if not isinstance(raw, dict):
        return {}, "PDF 元数据不是字典"
    metadata: dict[str, str] = {}
    for key, value in raw.items():
        if value is None:
            metadata[str(key)] = ""
        else:
            metadata[str(key)] = str(value)
    return metadata, None


def _outline(doc) -> tuple[list[dict], int, bool, str | None]:
    try:
        raw_entries = doc.get_toc(simple=True)
    except Exception as exc:
        return [], 0, False, f"无法读取书签/大纲：{type(exc).__name__}: {exc}"
    if not isinstance(raw_entries, list):
        return [], 0, False, "书签/大纲不是列表"
    total = len(raw_entries)
    entries: list[dict] = []
    for item in raw_entries[:MAX_OUTLINE_ENTRIES]:
        if not isinstance(item, (list, tuple)) or len(item) < 3:
            continue
        level, title, page = item[0], item[1], item[2]
        try:
            level_value = int(level)
        except Exception:
            level_value = 0
        try:
            page_value = int(page)
        except Exception:
            page_value = None
        entries.append(
            {
                "level": level_value,
                "title": _clip(title, MAX_TITLE_CHARS),
                "page": page_value,
            }
        )
    return entries, total, total > MAX_OUTLINE_ENTRIES, None


def _inspect_page(page, index: int) -> dict:
    record: dict = {
        "physical_page": index + 1,
        "page_label": None,
        "width_pt": None,
        "height_pt": None,
        "rotation": None,
        "chars": None,
        "first_line": None,
        "image_count": None,
        "blank": None,
        "likely_scanned": None,
        "text_error": None,
    }
    try:
        record["page_label"] = page.get_label()
    except Exception as exc:
        record["text_error"] = f"无法读取页码标签：{type(exc).__name__}: {exc}"
    try:
        rect = page.rect
        record["width_pt"] = round(float(rect.width), 2)
        record["height_pt"] = round(float(rect.height), 2)
        record["rotation"] = int(page.rotation)
    except Exception as exc:
        record["text_error"] = f"无法读取页面尺寸：{type(exc).__name__}: {exc}"
    try:
        text = page.get_text("text", sort=True) or ""
    except Exception as exc:
        record["text_error"] = f"无法提取文本层：{type(exc).__name__}: {exc}"
        return record
    try:
        images = page.get_images(full=True)
        image_count = len(images)
    except Exception as exc:
        record["text_error"] = f"无法统计图片：{type(exc).__name__}: {exc}"
        return record
    chars = _non_ws_chars(text)
    record["chars"] = chars
    record["first_line"] = _first_line(text)
    record["image_count"] = image_count
    record["blank"] = chars == 0 and image_count == 0
    record["likely_scanned"] = chars == 0 and image_count > 0
    return record


def inspect_pdf(pdf_path: Path) -> dict:
    doc = _open_pdf(pdf_path)
    warnings: list[str] = []
    try:
        try:
            page_count = int(doc.page_count)
        except Exception as exc:
            raise ToolError(
                f"无法读取 PDF 页数（{pdf_path.name}）：{type(exc).__name__}: {exc}"
            ) from None
        encrypted = bool(getattr(doc, "is_encrypted", False))
        needs_pass = bool(getattr(doc, "needs_pass", False))
        text_readable = not needs_pass
        metadata, metadata_error = _metadata_dict(doc)
        if metadata_error:
            warnings.append(metadata_error)
        outline, outline_total, outline_truncated, outline_error = _outline(doc)
        if outline_error:
            warnings.append(outline_error)
        if needs_pass:
            warnings.append(
                "PDF 已加密且需要密码；未尝试破解，无法读取文本层、图片与页面几何。"
                "页面统计保持为 null（不等同于空白页）。"
            )
        pages: list[dict] = []
        for index in range(page_count):
            if needs_pass:
                record = {
                    "physical_page": index + 1,
                    "page_label": None,
                    "width_pt": None,
                    "height_pt": None,
                    "rotation": None,
                    "chars": None,
                    "first_line": None,
                    "image_count": None,
                    "blank": None,
                    "likely_scanned": None,
                    "text_error": "PDF 需要密码，未读取该页",
                }
                try:
                    page = doc.load_page(index)
                    record["page_label"] = page.get_label()
                except Exception:
                    pass
                pages.append(record)
                continue
            try:
                page = doc.load_page(index)
                pages.append(_inspect_page(page, index))
            except Exception as exc:
                pages.append(
                    {
                        "physical_page": index + 1,
                        "page_label": None,
                        "width_pt": None,
                        "height_pt": None,
                        "rotation": None,
                        "chars": None,
                        "first_line": None,
                        "image_count": None,
                        "blank": None,
                        "likely_scanned": None,
                        "text_error": f"无法读取页面：{type(exc).__name__}: {exc}",
                    }
                )
    finally:
        doc.close()

    readable_pages = [p for p in pages if p["chars"] is not None]
    summary = {
        "pages_with_text": sum(1 for p in readable_pages if (p["chars"] or 0) > 0),
        "blank_pages": sum(1 for p in readable_pages if p["blank"] is True),
        "likely_scanned_pages": sum(
            1 for p in readable_pages if p["likely_scanned"] is True
        ),
        "total_images": sum(int(p["image_count"] or 0) for p in readable_pages),
        "page_errors": sum(1 for p in pages if p["text_error"]),
    }
    return {
        "schema": 1,
        "tool": TOOL_NAME,
        "version": TOOL_VERSION,
        "inspected_at_utc": _utc_now(),
        "file": pdf_path.name,
        "page_count": page_count,
        "encrypted": encrypted,
        "needs_pass": needs_pass,
        "text_readable": text_readable,
        "metadata": metadata,
        "outline": outline,
        "outline_total": outline_total,
        "outline_truncated": outline_truncated,
        "outline_error": outline_error,
        "warnings": warnings,
        "summary": summary,
        "pages": pages,
    }


def _csv_bool(value: object) -> str:
    if value is None:
        return ""
    return "true" if value else "false"


def _inventory_csv(report: dict) -> str:
    header = [
        "physical_page",
        "page_label",
        "width_pt",
        "height_pt",
        "rotation",
        "chars",
        "image_count",
        "blank",
        "likely_scanned",
        "first_line",
        "text_readable",
        "text_error",
    ]
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(header)
    text_readable = report["text_readable"]
    for page in report["pages"]:
        writer.writerow(
            [
                page["physical_page"],
                "" if page["page_label"] is None else page["page_label"],
                "" if page["width_pt"] is None else page["width_pt"],
                "" if page["height_pt"] is None else page["height_pt"],
                "" if page["rotation"] is None else page["rotation"],
                "" if page["chars"] is None else page["chars"],
                "" if page["image_count"] is None else page["image_count"],
                _csv_bool(page["blank"]),
                _csv_bool(page["likely_scanned"]),
                page["first_line"] or "",
                _csv_bool(text_readable if page["chars"] is not None else False),
                page["text_error"] or "",
            ]
        )
    return buffer.getvalue()


def _print_summary(report: dict, out_stream) -> None:
    print(f"文件：{report['file']}", file=out_stream)
    print(
        f"页数：{report['page_count']}；加密：{_yes_no(report['encrypted'])}；"
        f"需要密码：{_yes_no(report['needs_pass'])}；"
        f"文本层可读：{_yes_no(report['text_readable'])}",
        file=out_stream,
    )
    metadata = report["metadata"]
    for key in ("title", "author", "subject", "creator", "producer", "format"):
        if metadata.get(key):
            print(f"{key}：{_clip(metadata[key], 200)}", file=out_stream)
    if report["outline_error"]:
        print(f"大纲：无法读取（{_clip(report['outline_error'], 160)}）", file=out_stream)
    else:
        suffix = "，已截断" if report["outline_truncated"] else ""
        print(
            f"大纲：{report['outline_total']} 项{suffix}",
            file=out_stream,
        )
    summary = report["summary"]
    print(
        f"汇总：有文本页 {summary['pages_with_text']}，空白页 {summary['blank_pages']}，"
        f"疑似扫描页 {summary['likely_scanned_pages']}，总图片数 {summary['total_images']}；"
        "逐页信息只显示前 50 页。",
        file=out_stream,
    )
    print(
        "物理页\t标签\t字符数\t图片\t尺寸(pt)\t标记\t首行",
        file=out_stream,
    )
    for page in report["pages"][:50]:
        flags: list[str] = []
        if page["blank"]:
            flags.append("空白")
        if page["likely_scanned"]:
            flags.append("疑似扫描")
        if page["text_error"]:
            flags.append("读取错误")
        size = (
            f"{page['width_pt']}x{page['height_pt']}"
            if page["width_pt"] is not None and page["height_pt"] is not None
            else "?"
        )
        chars = "?" if page["chars"] is None else str(page["chars"])
        images = "?" if page["image_count"] is None else str(page["image_count"])
        label = "?" if page["page_label"] is None else page["page_label"]
        first = page["first_line"] or ""
        print(
            f"{page['physical_page']}\t{label}\t{chars}\t{images}\t{size}\t"
            f"{','.join(flags) or '-'}\t{_clip(first, 50)}",
            file=out_stream,
        )
    if len(report["pages"]) > 50:
        print(f"……其余 {len(report['pages']) - 50} 页请用 --json 或 --csv 查看。", file=out_stream)
    for warning in report["warnings"]:
        print(f"注意：{warning}", file=out_stream)


def _yes_no(value: object) -> str:
    return "是" if value else "否"


def _write_text(path: Path, text: str, *, bom: bool) -> None:
    if path.exists() and not path.is_file():
        raise ToolError(f"输出路径已存在但不是普通文件：{path}")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        data = text.encode("utf-8")
        if bom:
            data = b"\xef\xbb\xbf" + data
        with open(path, "wb") as handle:
            handle.write(data)
    except OSError as exc:
        raise ToolError(f"无法写入输出文件：{exc}") from None


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="只读检查 PDF 的元数据、大纲与每页文本/图片概况（不修改 PDF）。"
    )
    parser.add_argument("pdf", type=Path, help="要检查的 PDF 文件")
    parser.add_argument("--json", dest="json_path", type=Path, help="将完整结果写入 JSON")
    parser.add_argument(
        "--csv", dest="csv_path", type=Path, help="将每页概况写入 UTF-8-SIG CSV"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    args = _build_parser().parse_args(argv)
    try:
        report = inspect_pdf(args.pdf)
        json_text = (
            json.dumps(report, ensure_ascii=False, indent=2) + "\n" if args.json_path else None
        )
        csv_text = _inventory_csv(report) if args.csv_path else None
        # Validate every requested target before writing either file.
        for target in (args.json_path, args.csv_path):
            if target is not None and target.exists() and not target.is_file():
                raise ToolError(f"输出路径已存在但不是普通文件：{target}")
        if args.json_path is not None:
            _write_text(args.json_path, json_text or "", bom=False)
        if args.csv_path is not None:
            _write_text(args.csv_path, csv_text or "", bom=True)
        if not args.json_path and not args.csv_path:
            _print_summary(report, sys.stdout)
        else:
            if args.json_path:
                print(f"已写入 JSON：{args.json_path}")
            if args.csv_path:
                print(f"已写入 CSV：{args.csv_path}")
            print(
                f"共 {report['page_count']} 页；元数据字段 {len(report['metadata'])} 个；"
                f"大纲 {report['outline_total']} 项；警告 {len(report['warnings'])} 条。"
            )
        return 0
    except ToolError as exc:
        print(f"检查失败：{exc}", file=sys.stderr)
        return exc.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
