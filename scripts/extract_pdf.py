#!/usr/bin/env python3
"""Extract selected PDF pages to text, JSON, optional PNG and optional OCR text.

Only the selected output directory is written; the source PDF is opened
read-only.  OCR is attempted only for selected pages that have no text layer
but do contain images.  If OCR was requested and cannot be completed, the
extraction files are still written and the process exits with status 2.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path


TOOL_NAME = "textbook-pdf-to-study-html"
TOOL_VERSION = "0.1.0"
MAX_OUTLINE_ENTRIES = 200
MAX_TITLE_CHARS = 300
MAX_FIRST_LINE_CHARS = 160
MIN_DPI = 36
MAX_DPI = 600
OCR_TIMEOUT_SECONDS = 300
OCR_LANG_RE = re.compile(r"^[A-Za-z0-9_+.-]+$")


class ToolError(Exception):
    def __init__(self, message: str, exit_code: int = 1) -> None:
        super().__init__(message)
        self.exit_code = exit_code


class OcrError(Exception):
    pass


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


def _normalize_text(text: str) -> str:
    value = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    value = value.replace("\x0c", "\n")
    if value.strip():
        return value.rstrip() + "\n"
    return ""


def _parse_pages(spec: str | None, page_count: int) -> list[int]:
    if page_count <= 0:
        if spec is None:
            return []
        raise ToolError("PDF 没有页面，无法按 --pages 选择")
    if spec is None:
        return list(range(1, page_count + 1))
    selected: set[int] = set()
    parts = spec.split(",")
    if not parts or any(not part.strip() for part in parts):
        raise ToolError("--pages 格式无效；应为类似 1-3,5 的物理页范围")
    for raw in parts:
        part = raw.strip()
        match = re.fullmatch(r"(\d+)\s*-\s*(\d+)", part)
        if match:
            start, end = int(match.group(1)), int(match.group(2))
            if start > end:
                raise ToolError(f"--pages 范围起点大于终点：{part}")
            if start < 1 or end > page_count:
                raise ToolError(
                    f"--pages 范围 {part} 超出 PDF 物理页 1-{page_count}"
                )
            selected.update(range(start, end + 1))
            continue
        if re.fullmatch(r"\d+", part):
            number = int(part)
            if number < 1 or number > page_count:
                raise ToolError(
                    f"--pages 页码 {number} 超出 PDF 物理页 1-{page_count}"
                )
            selected.add(number)
            continue
        raise ToolError(f"--pages 无法解析：{part!r}；示例：1-3,5")
    if not selected:
        raise ToolError("--pages 没有选中任何页面")
    return sorted(selected)


def _open_pdf(path: Path):
    if not path.exists():
        raise ToolError(f"找不到 PDF 文件：{path.name}")
    if not path.is_file():
        raise ToolError(f"PDF 路径不是普通文件：{path.name}")
    fitz = _fitz()
    try:
        doc = fitz.open(str(path))
    except Exception as exc:
        raise ToolError(f"无法打开 PDF（{path.name}）：{type(exc).__name__}: {exc}") from None
    if bool(getattr(doc, "needs_pass", False)):
        doc.close()
        raise ToolError(
            f"PDF（{path.name}）已加密且需要密码；本工具不破解密码，不能提取。"
            "请先使用已获授权的工具提供无密码副本。"
        )
    return doc


def _metadata_dict(doc) -> tuple[dict, str | None]:
    try:
        raw = doc.metadata or {}
    except Exception as exc:
        return {}, f"无法读取 PDF 元数据：{type(exc).__name__}: {exc}"
    if not isinstance(raw, dict):
        return {}, "PDF 元数据不是字典"
    return {str(key): "" if value is None else str(value) for key, value in raw.items()}, None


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
        try:
            level = int(item[0])
        except Exception:
            level = 0
        try:
            page = int(item[2])
        except Exception:
            page = None
        entries.append(
            {
                "level": level,
                "title": _clip(item[1], MAX_TITLE_CHARS),
                "page": page,
            }
        )
    return entries, total, total > MAX_OUTLINE_ENTRIES, None


def _find_tesseract() -> str | None:
    return shutil.which("tesseract")


def _run_tesseract(tesseract_cmd: str, image_path: Path, lang: str) -> str:
    """Return recognized text or raise OcrError.  Kept separate for test stubs."""
    try:
        completed = subprocess.run(
            [tesseract_cmd, str(image_path), "stdout", "-l", lang],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=OCR_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise OcrError(f"tesseract 超时（{OCR_TIMEOUT_SECONDS} 秒）") from None
    except OSError as exc:
        raise OcrError(f"无法启动 tesseract：{exc}") from None
    stdout = completed.stdout.decode("utf-8", errors="replace")
    stderr = completed.stderr.decode("utf-8", errors="replace")
    if completed.returncode != 0:
        detail = _clip(stderr or stdout, 240) or "没有错误输出"
        raise OcrError(f"tesseract 退出码 {completed.returncode}：{detail}")
    return stdout


def _render_png(page, dpi: int) -> bytes:
    pixmap = page.get_pixmap(dpi=dpi, alpha=False)
    return pixmap.tobytes("png")


def _preflight_targets(targets: list[Path]) -> None:
    for target in targets:
        if target.exists() and not target.is_file():
            raise ToolError(f"输出目标已存在但不是普通文件：{target.name}")


def _write_bytes(path: Path, data: bytes) -> None:
    try:
        with open(path, "wb") as handle:
            handle.write(data)
    except OSError as exc:
        raise ToolError(f"无法写入 {path.name}：{exc}") from None


def _write_text_file(path: Path, text: str) -> None:
    _write_bytes(path, text.encode("utf-8"))


def _json_bytes(data: dict) -> bytes:
    return (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def _page_base_record(physical_page: int) -> dict:
    return {
        "physical_page": physical_page,
        "page_label": None,
        "width_pt": None,
        "height_pt": None,
        "rotation": None,
        "chars": None,
        "image_count": None,
        "blank": None,
        "likely_scanned": None,
        "text_source": "unavailable",
        "text_file": f"pages/pdf-{physical_page:04d}.txt",
        "rendered": False,
        "image_file": None,
        "render_dpi": None,
        "ocr": {"requested": False, "status": "not_requested"},
        "error": None,
    }


def _extract_page_record(
    page,
    physical_page: int,
) -> tuple[dict, str]:
    """Return the native page record and its text.  Continue with error notes."""
    record = _page_base_record(physical_page)
    errors: list[str] = []
    try:
        record["page_label"] = page.get_label()
    except Exception as exc:
        errors.append(f"无法读取页码标签：{type(exc).__name__}: {exc}")
    try:
        rect = page.rect
        record["width_pt"] = round(float(rect.width), 2)
        record["height_pt"] = round(float(rect.height), 2)
        record["rotation"] = int(page.rotation)
    except Exception as exc:
        errors.append(f"无法读取页面尺寸：{type(exc).__name__}: {exc}")
    try:
        raw_text = page.get_text("text", sort=True) or ""
        text = _normalize_text(raw_text)
        record["chars"] = _non_ws_chars(raw_text)
        record["text_source"] = "text_layer" if record["chars"] > 0 else "none"
    except Exception as exc:
        text = ""
        record["text_source"] = "unavailable"
        errors.append(f"无法提取文本层：{type(exc).__name__}: {exc}")
    try:
        images = page.get_images(full=True)
        record["image_count"] = len(images)
    except Exception as exc:
        errors.append(f"无法统计图片：{type(exc).__name__}: {exc}")
    if record["chars"] is not None and record["image_count"] is not None:
        record["blank"] = record["chars"] == 0 and record["image_count"] == 0
        record["likely_scanned"] = record["chars"] == 0 and record["image_count"] > 0
    record["error"] = "；".join(errors) if errors else None
    return record, text


def extract_pdf(
    pdf_path: Path,
    out_dir: Path,
    *,
    pages_spec: str | None = None,
    dpi: int = 150,
    render_images: bool = False,
    ocr: bool = False,
    ocr_lang: str = "eng",
) -> dict:
    doc = _open_pdf(pdf_path)
    warnings: list[str] = []
    issues: list[str] = []
    try:
        try:
            page_count = int(doc.page_count)
        except Exception as exc:
            raise ToolError(
                f"无法读取 PDF 页数（{pdf_path.name}）：{type(exc).__name__}: {exc}"
            ) from None
        selected = _parse_pages(pages_spec, page_count)
        metadata, metadata_error = _metadata_dict(doc)
        if metadata_error:
            warnings.append(metadata_error)
        outline, outline_total, outline_truncated, outline_error = _outline(doc)
        if outline_error:
            warnings.append(outline_error)

        out_dir = Path(out_dir)
        if out_dir.exists() and not out_dir.is_dir():
            raise ToolError(f"输出目录路径已存在但不是目录：{out_dir.name}")
        pages_dir = out_dir / "pages"
        if pages_dir.exists() and not pages_dir.is_dir():
            raise ToolError("输出目录下的 pages 已存在但不是目录")
        ocr_dir = out_dir / "ocr"
        if ocr_dir.exists() and not ocr_dir.is_dir():
            raise ToolError("输出目录下的 ocr 已存在但不是目录")

        targets: list[Path] = [out_dir / "document.json"]
        for number in selected:
            targets.extend(
                [
                    pages_dir / f"pdf-{number:04d}.txt",
                    pages_dir / f"pdf-{number:04d}.json",
                ]
            )
            if render_images:
                targets.append(pages_dir / f"pdf-{number:04d}.png")
        _preflight_targets(targets)

        tesseract_path = _find_tesseract() if ocr else None
        tesseract_available = tesseract_path is not None
        page_records: list[dict] = []
        candidate_pages: list[int] = []
        processed_pages: list[int] = []

        if selected:
            try:
                out_dir.mkdir(parents=True, exist_ok=True)
                pages_dir.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise ToolError(f"无法创建输出目录：{exc}") from None

        with tempfile.TemporaryDirectory(prefix="textbook-ocr-") as temp_name:
            temp_dir = Path(temp_name)
            for number in selected:
                page = None
                try:
                    page = doc.load_page(number - 1)
                    record, text = _extract_page_record(page, number)
                except Exception as exc:
                    record = _page_base_record(number)
                    record["error"] = f"无法读取页面：{type(exc).__name__}: {exc}"
                    text = ""
                if record["error"]:
                    issues.append(f"第 {number} 页：{record['error']}")

                page_txt = pages_dir / f"pdf-{number:04d}.txt"
                _write_text_file(page_txt, text)
                if render_images:
                    if page is not None:
                        image_path = pages_dir / f"pdf-{number:04d}.png"
                        try:
                            _write_bytes(image_path, _render_png(page, dpi))
                            record["rendered"] = True
                            record["image_file"] = f"pages/pdf-{number:04d}.png"
                            record["render_dpi"] = dpi
                        except Exception as exc:
                            record["rendered"] = False
                            message = f"无法渲染 PNG（dpi={dpi}）：{type(exc).__name__}: {exc}"
                            issues.append(f"第 {number} 页：{message}")
                            record["error"] = (
                                f"{record['error']}；{message}"
                                if record["error"]
                                else message
                            )
                    else:
                        record["rendered"] = False

                if ocr:
                    ocr_record: dict = {
                        "requested": True,
                        "status": "skipped_page_error",
                        "lang": ocr_lang,
                    }
                    if record["chars"] is not None and record["image_count"] is not None:
                        if record["chars"] > 0:
                            ocr_record["status"] = "skipped_has_text"
                        elif record["image_count"] == 0:
                            ocr_record["status"] = "skipped_no_image"
                        elif page is None:
                            ocr_record["status"] = "skipped_page_error"
                        else:
                            candidate_pages.append(number)
                            if not tesseract_available:
                                ocr_record["status"] = "unavailable"
                                ocr_record["message"] = (
                                    "未找到 tesseract 可执行文件，未执行 OCR"
                                )
                            else:
                                temp_png = temp_dir / f"ocr-{number:04d}.png"
                                try:
                                    _write_bytes(temp_png, _render_png(page, dpi))
                                    recognized = _run_tesseract(
                                        tesseract_path or "", temp_png, ocr_lang
                                    )
                                    recognized = _normalize_text(recognized)
                                    ocr_record["chars"] = _non_ws_chars(recognized)
                                    ocr_record["first_line"] = _first_line(recognized)
                                    if ocr_record["chars"] > 0:
                                        ocr_record["status"] = "ok"
                                    else:
                                        ocr_record["status"] = "empty"
                                        ocr_record["message"] = "tesseract 已运行，但未识别出文字"
                                    try:
                                        ocr_dir.mkdir(parents=True, exist_ok=True)
                                        ocr_text_path = ocr_dir / f"pdf-{number:04d}.txt"
                                        _write_text_file(ocr_text_path, recognized)
                                        ocr_record["text_file"] = (
                                            f"ocr/pdf-{number:04d}.txt"
                                        )
                                        processed_pages.append(number)
                                    except OSError as exc:
                                        ocr_record["status"] = "error"
                                        ocr_record["message"] = (
                                            f"OCR 已完成但无法写入 ocr 文本：{exc}"
                                        )
                                except OcrError as exc:
                                    ocr_record["status"] = "error"
                                    ocr_record["message"] = str(exc)
                                except OSError as exc:
                                    ocr_record["status"] = "error"
                                    ocr_record["message"] = f"OCR 临时文件错误：{exc}"
                    elif record["error"]:
                        ocr_record["status"] = "skipped_page_error"
                    else:
                        ocr_record["status"] = "skipped_page_error"
                    record["ocr"] = ocr_record

                page_json_path = pages_dir / f"pdf-{number:04d}.json"
                _write_bytes(page_json_path, _json_bytes(record))
                page_records.append(record)

        if not ocr:
            ocr_summary = {
                "requested": False,
                "status": "not_requested",
                "lang": None,
                "message": None,
                "candidate_pages": [],
                "processed_pages": [],
            }
        elif not candidate_pages:
            ocr_summary = {
                "requested": True,
                "status": "not_needed",
                "lang": ocr_lang,
                "message": "所选页面都有文本层或没有可 OCR 的图片，未运行 OCR。",
                "candidate_pages": [],
                "processed_pages": [],
            }
        elif not tesseract_available:
            message = (
                "未找到 tesseract（OCR 不可用）；无文本层页面已保留，"
                "可安装 tesseract 后重跑 --ocr。"
            )
            ocr_summary = {
                "requested": True,
                "status": "unavailable",
                "lang": ocr_lang,
                "message": message,
                "candidate_pages": candidate_pages,
                "processed_pages": [],
            }
            issues.append(message)
        else:
            error_pages = [
                record["physical_page"]
                for record in page_records
                if record["ocr"].get("status") == "error"
            ]
            if not error_pages:
                status = "ok"
                message = None
            elif processed_pages:
                status = "partial"
                message = (
                    f"部分候选页 OCR 失败：第 {', '.join(map(str, error_pages))} 页；"
                    "其余 OCR 结果已保留。"
                )
                issues.append(message)
            else:
                status = "error"
                message = (
                    f"所有候选页 OCR 均失败：第 {', '.join(map(str, error_pages))} 页；"
                    "请查看各页 JSON 的 ocr.message。"
                )
                issues.append(message)
            ocr_summary = {
                "requested": True,
                "status": status,
                "lang": ocr_lang,
                "message": message,
                "candidate_pages": candidate_pages,
                "processed_pages": processed_pages,
                "engine": "tesseract",
            }

        status = "ok" if not issues else "partial"
        document = {
            "schema": 1,
            "tool": TOOL_NAME,
            "version": TOOL_VERSION,
            "extracted_at_utc": _utc_now(),
            "file": pdf_path.name,
            "page_count": page_count,
            "encrypted": bool(getattr(doc, "is_encrypted", False)),
            "selection": {
                "requested": "all" if pages_spec is None else pages_spec,
                "pages": selected,
                "count": len(selected),
            },
            "dpi": dpi,
            "render_images": bool(render_images),
            "status": status,
            "issues": issues,
            "warnings": warnings,
            "ocr": ocr_summary,
            "metadata": metadata,
            "outline": outline,
            "outline_total": outline_total,
            "outline_truncated": outline_truncated,
            "outline_error": outline_error,
            "pages": page_records,
        }
        # Save the extraction overview even when OCR or rendering was incomplete.
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise ToolError(f"无法创建输出目录：{exc}") from None
        _write_bytes(out_dir / "document.json", _json_bytes(document))
        return {
            "document": document,
            "out_dir": out_dir,
            "exit_code": 0 if not issues else 2,
        }
    finally:
        doc.close()


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "将 PDF 的指定物理页提取为文本/JSON，可选渲染 PNG 与 OCR（不修改源 PDF）。"
        )
    )
    parser.add_argument("pdf", type=Path, help="源 PDF 文件")
    parser.add_argument("--out", type=Path, required=True, help="输出目录")
    parser.add_argument(
        "--pages",
        default=None,
        help="物理页号范围（1-based），如 1-3,5；省略表示所有页",
    )
    parser.add_argument(
        "--dpi", type=int, default=150, help=f"PNG/OCR 渲染 DPI（{MIN_DPI}-{MAX_DPI}，默认 150）"
    )
    parser.add_argument(
        "--render-images",
        action="store_true",
        help="把每个所选页面渲染为 pages/pdf-NNNN.png",
    )
    parser.add_argument(
        "--ocr",
        action="store_true",
        help="对无文本层但有图片的所选页运行 tesseract（需要已安装 tesseract）",
    )
    parser.add_argument(
        "--ocr-lang",
        default="eng",
        help="tesseract 语言参数，默认 eng；可写 eng+chi_sim",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    parser = _build_parser()
    args = parser.parse_args(argv)
    if not (MIN_DPI <= args.dpi <= MAX_DPI):
        parser.error(f"--dpi 必须在 {MIN_DPI}-{MAX_DPI} 之间")
    if args.ocr and not OCR_LANG_RE.fullmatch(args.ocr_lang):
        parser.error("--ocr-lang 只允许字母、数字、下划线、加号、点和连字符")
    try:
        result = extract_pdf(
            args.pdf,
            args.out,
            pages_spec=args.pages,
            dpi=args.dpi,
            render_images=args.render_images,
            ocr=args.ocr,
            ocr_lang=args.ocr_lang,
        )
        document = result["document"]
        out_dir = result["out_dir"]
        if result["exit_code"] == 0:
            print(
                f"提取完成：{document['selection']['count']}/{document['page_count']} 页，"
                f"输出 {out_dir / 'document.json'}。"
            )
            print(
                f"OCR：{document['ocr']['status']}；"
                f"候选扫描页 {len(document['ocr']['candidate_pages'])} 页；"
                f"渲染图片：{'是' if args.render_images else '否'}。"
            )
            for warning in document["warnings"]:
                print(f"提示：{warning}", file=sys.stderr)
            return 0
        print(
            f"提取部分完成：{document['selection']['count']} 页已写入 {out_dir}，"
            f"但存在未完成项；OCR 状态为 {document['ocr']['status']}。",
            file=sys.stderr,
        )
        for issue in document["issues"]:
            print(f"- {issue}", file=sys.stderr)
        return 2
    except ToolError as exc:
        print(f"提取失败：{exc}", file=sys.stderr)
        return exc.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
