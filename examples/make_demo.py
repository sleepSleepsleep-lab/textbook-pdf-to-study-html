#!/usr/bin/env python3
"""Build the synthetic PDF and illustrations used by the bundled demo.

This script never reads or touches a real textbook PDF.  It creates a small
four-page synthetic PDF (text pages, an image-only page, and a blank page)
plus the two illustration files referenced by the demo unit JSON.

Usage:
    python make_demo.py

Dependencies: PyMuPDF (``fitz``).
"""

from __future__ import annotations

import sys
from pathlib import Path

try:
    import fitz
except Exception as exc:  # pragma: no cover - exercised only without fitz
    sys.stderr.write(f"需要 PyMuPDF（fitz）才能生成演示文件：{exc}\n")
    raise SystemExit(2)

DEMO_DIR = Path(__file__).resolve().parent / "demo"
ASSETS_DIR = DEMO_DIR / "units" / "assets"
PDF_PATH = DEMO_DIR / "synthetic-textbook.pdf"
SVG_PATH = ASSETS_DIR / "vector-grid.svg"
PNG_PATH = ASSETS_DIR / "matrix-transform.png"


SVG_TEXT = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 440 300" width="440" height="300" role="img" aria-labelledby="vg-title vg-desc">
  <title id="vg-title">平面向量的线性组合</title>
  <desc id="vg-desc">以 u 和 v 为邻边的平行四边形说明 x u + y v 的取值区域；虚线标出 u 加 v 的对角线。</desc>
  <defs>
    <pattern id="grid" width="24" height="24" patternUnits="userSpaceOnUse">
      <path d="M 24 0 H 0 V 24" fill="none" stroke="#e5e0d4" stroke-width="1"/>
    </pattern>
    <marker id="arrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
      <path d="M 0 0 L 10 5 L 0 10 z" fill="#315b8a"/>
    </marker>
  </defs>
  <rect x="0" y="0" width="440" height="300" rx="12" fill="#fbfaf6"/>
  <rect x="36" y="22" width="368" height="250" fill="url(#grid)" rx="4"/>
  <g stroke="#b8c0c9" stroke-width="1.4" fill="none">
    <line x1="36" y1="232" x2="406" y2="232" marker-end="url(#arrow)"/>
    <line x1="84" y1="274" x2="84" y2="22" marker-end="url(#arrow)"/>
  </g>
  <polygon points="84,232 250,184 346,172 180,220" fill="#d6e8f5" fill-opacity="0.78" stroke="#2d6c9f" stroke-width="2"/>
  <g fill="none" stroke-width="2.6">
    <line x1="84" y1="232" x2="250" y2="184" stroke="#b23a48" marker-end="url(#arrow)"/>
    <line x1="84" y1="232" x2="180" y2="220" stroke="#2e7d55" marker-end="url(#arrow)"/>
    <line x1="250" y1="184" x2="346" y2="172" stroke="#2e7d55" stroke-dasharray="6 5"/>
    <line x1="180" y1="220" x2="346" y2="172" stroke="#b23a48" stroke-dasharray="6 5"/>
  </g>
  <g font-family="'Noto Sans SC','Microsoft YaHei',sans-serif" font-size="17" fill="#263238">
    <text x="225" y="204" fill="#b23a48">u</text>
    <text x="152" y="245" fill="#2e7d55">v</text>
    <text x="300" y="183" fill="#b23a48">u + v</text>
    <text x="310" y="261" font-size="13" fill="#607d8b">x u + y v，0 ≤ x, y ≤ 1</text>
  </g>
</svg>
"""


def _make_png(path: Path) -> None:
    doc = fitz.open()
    page = doc.new_page(width=480, height=300)
    page.draw_rect(fitz.Rect(0, 0, 480, 300), color=None, fill=(0.984, 0.976, 0.949))
    for x in range(30, 460, 30):
        page.draw_line((x, 24), (x, 276), color=(0.89, 0.87, 0.82), width=0.5)
    for y in range(30, 290, 30):
        page.draw_line((24, y), (456, y), color=(0.89, 0.87, 0.82), width=0.5)
    origin = fitz.Point(120, 220)
    scale = 72.0

    def to_page(px: float, py: float) -> fitz.Point:
        return fitz.Point(origin.x + px * scale, origin.y - py * scale)

    page.draw_line(origin, to_page(3.6, 0), color=(0.60, 0.66, 0.71), width=1.2)
    page.draw_line(origin, to_page(0, 3.0), color=(0.60, 0.66, 0.71), width=1.2)
    unit_square = [to_page(0, 0), to_page(1, 0), to_page(1, 1), to_page(0, 1)]
    page.draw_polyline(unit_square + [unit_square[0]], color=(0.52, 0.55, 0.58), width=1.1, dashes="[5 4] 0")
    transformed = [
        to_page(0, 0),
        to_page(1.6, 0.6),
        to_page(2.2, 1.7),
        to_page(0.6, 1.1),
    ]
    shape = page.new_shape()
    shape.draw_polyline(transformed + [transformed[0]])
    shape.finish(color=(0.18, 0.43, 0.62), fill=(0.80, 0.90, 0.97), width=1.8, closePath=True)
    shape.commit()
    page.insert_text((42, 42), "A = [[1.6, 0.6], [0.6, 1.1]] 作用下的单位正方形", fontname="china-s", fontsize=13, color=(0.15, 0.19, 0.22))
    page.insert_text((42, 62), "虚线：原单位正方形；实线：像平行四边形", fontname="china-s", fontsize=10.5, color=(0.35, 0.40, 0.44))
    page.insert_text((origin.x - 4, origin.y - 12), "O", fontname="helv", fontsize=10, color=(0.25, 0.3, 0.35))
    page.insert_text((origin.x + 3 * scale - 3, origin.y + 18), "x", fontname="helv", fontsize=10, color=(0.25, 0.3, 0.35))
    page.insert_text((origin.x - 16, origin.y - 3 * scale + 10), "y", fontname="helv", fontsize=10, color=(0.25, 0.3, 0.35))
    pix = page.get_pixmap(matrix=fitz.Matrix(2, 2), alpha=False)
    path.write_bytes(pix.tobytes("png"))
    doc.close()


def _add_textbox(page, rect, text: str, *, size: float = 12.5, color=(0.12, 0.14, 0.16)) -> None:
    rc = page.insert_textbox(
        rect,
        text,
        fontname="china-s",
        fontsize=size,
        lineheight=1.55,
        color=color,
    )
    if rc < 0:
        raise RuntimeError(f"合成 PDF 文本溢出页面（{rc}）：{text[:24]!r}")


def _make_pdf(path: Path) -> None:
    doc = fitz.open()
    doc.set_metadata(
        {
            "title": "合成教材示例：向量与矩阵（非真实教材）",
            "author": "textbook-pdf-to-study-html 演示",
            "subject": "仅用于测试 PDF 检查与文字提取的合成样本",
            "keywords": "synthetic, demo, extraction",
            "creator": "make_demo.py",
            "producer": "PyMuPDF",
        }
    )
    page1 = doc.new_page(width=595, height=842)
    page1.draw_rect(fitz.Rect(52, 72, 543, 770), color=(0.72, 0.69, 0.62), width=0.8)
    _add_textbox(
        page1,
        fitz.Rect(78, 104, 518, 240),
        "线性代数入门（合成示例）\n向量、矩阵与特征值",
        size=24,
    )
    _add_textbox(
        page1,
        fitz.Rect(78, 264, 518, 520),
        "说明：本文件由 make_demo.py 自动生成，所有页面、文字与图形均为合成内容，"
        "不对应任何真实出版教材。它只用于演示 PDF 文字提取、页面清单与合成图片，"
        "不应作为数学学习或引用来源。\n\n"
        "本书共四页：两页正文、一页仅含图像的扫描页示例、一页空白页示例。",
        size=12.5,
    )
    _add_textbox(
        page1,
        fitz.Rect(78, 680, 518, 744),
        "演示版 · 仅供软件测试",
        size=11,
        color=(0.42, 0.42, 0.40),
    )

    page2 = doc.new_page(width=595, height=842)
    _add_textbox(
        page2,
        fitz.Rect(62, 68, 533, 104),
        "第 1 章　向量与线性组合",
        size=17,
    )
    _add_textbox(
        page2,
        fitz.Rect(62, 112, 533, 150),
        "1.1　平面向量与线性组合",
        size=14,
    )
    _add_textbox(
        page2,
        fitz.Rect(62, 164, 533, 480),
        "设 u = (u1, u2)，v = (v1, v2)，则它们的线性组合为 x u + y v。\n\n"
        "若 A 是 2×2 矩阵，A 的第 j 列记为 a_j，则\n"
        "    A x = x1 a1 + x2 a2，\n"
        "即矩阵与向量的乘积是列向量的线性组合。\n\n"
        "下图给出 u、v 与 u + v 的平行四边形法则。"
        "本页正文只用于测试提取，不是严谨的教材章节。",
        size=12.5,
    )
    page2.draw_polyline(
        [fitz.Point(92, 472), fitz.Point(250, 472), fitz.Point(250, 520)],
        color=(0.20, 0.45, 0.66),
        width=1.4,
    )
    _add_textbox(
        page2,
        fitz.Rect(62, 546, 533, 640),
        "公式示例：a^2 + b^2 = c^2；\nA = [[1, 2], [3, 4]]。\n"
        "注释：合成文字仅用于检查提取顺序与字符统计。",
        size=12.5,
    )

    # Render page 2 before adding a new page; insert the raster as an image-only page.
    pix = page2.get_pixmap(matrix=fitz.Matrix(2, 2), alpha=False)
    image_bytes = pix.tobytes("png")
    page3 = doc.new_page(width=595, height=842)
    page3.insert_image(page3.rect, stream=image_bytes)

    doc.new_page(width=595, height=842)
    doc.set_toc(
        [
            [1, "1.1 平面向量与线性组合", 2],
            [1, "仅含图像的扫描页示例", 3],
            [1, "空白页示例", 4],
        ]
    )
    doc.set_page_labels(
        [
            {"startpage": 0, "prefix": "", "style": "r", "firstpagenum": 1},
            {"startpage": 1, "prefix": "", "style": "D", "firstpagenum": 1},
        ]
    )
    doc.save(path, garbage=4, deflate=True)
    doc.close()


def main() -> int:
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    _make_png(PNG_PATH)
    SVG_PATH.write_text(SVG_TEXT, encoding="utf-8", newline="\n")
    _make_pdf(PDF_PATH)
    for item in (PDF_PATH, SVG_PATH, PNG_PATH):
        print(f"{item.relative_to(DEMO_DIR)}  {item.stat().st_size} bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
