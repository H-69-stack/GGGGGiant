# -*- coding: utf-8 -*-
"""以 docs/自行车抽管软件操作说明书.docx 为唯一数据源，生成带真实页码目录与书签大纲的 A4 PDF。

流程：
1. 按文档流顺序解析 .docx 的封面、目录占位、Heading 1~3、正文、列表、图题/表题、内嵌图片、提示框与数据表；
2. 渲染打印级 HTML+CSS，第一遍通过本机 Edge Headless CDP Page.printToPDF 输出临时 PDF；
3. 使用 PyMuPDF (fitz) 精确提取每个 Heading 1~3 在正文中所在的真实页码；
4. 将真实页码回填到目录表中执行第二遍渲染，再用 PyMuPDF 写入多级 PDF 书签大纲；
5. 自动清理临时 Edge 配置文件与中间 HTML/PDF。
"""
from __future__ import annotations

import base64
import html
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import fitz  # PyMuPDF
import requests
import websocket
from docx import Document
from docx.oxml.ns import qn

DOCS_DIR = Path(__file__).resolve().parent
DOCX_PATH = DOCS_DIR / "自行车抽管软件操作说明书.docx"
PDF_PATH = DOCS_DIR / "自行车抽管软件操作说明书.pdf"
EDGE_EXE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
CDP_PORT = 9234

APP_HEADER_TITLE = "自行车抽管软件使用说明手册（V2.0.1.5.1225）"

NS_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
NS_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
NS_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


class CdpClient:
    def __init__(self, ws_url: str):
        self.ws = websocket.create_connection(ws_url, timeout=60)
        self._id = 0

    def call(self, method: str, params: dict | None = None) -> dict:
        self._id += 1
        cid = self._id
        payload = {"id": cid, "method": method}
        if params:
            payload["params"] = params
        self.ws.send(json_dumps(payload))
        while True:
            msg = json_loads(self.ws.recv())
            if msg.get("id") == cid:
                if "error" in msg:
                    raise RuntimeError(f"CDP {method} error: {msg['error']}")
                return msg.get("result", {})

    def close(self):
        try:
            self.ws.close()
        except Exception:
            pass


import json as _json


def json_dumps(obj: Any) -> str:
    return _json.dumps(obj, ensure_ascii=False)


def json_loads(s: str) -> Any:
    return _json.loads(s)


def _norm_text(s: str) -> str:
    return re.sub(r"\s+", "", s or "")


def _extract_runs_html(p_el) -> str:
    parts: List[str] = []
    for child in p_el:
        tag = child.tag
        if tag == f"{NS_W}r":
            rPr = child.find(f"{NS_W}rPr")
            bold = False
            color_hex = None
            if rPr is not None:
                b_el = rPr.find(f"{NS_W}b")
                if b_el is not None:
                    val = b_el.get(f"{NS_W}val")
                    bold = val not in ("0", "false", "False")
                c_el = rPr.find(f"{NS_W}color")
                if c_el is not None:
                    cv = c_el.get(f"{NS_W}val")
                    if cv and cv.lower() not in ("auto", "000000", "222222"):
                        color_hex = f"#{cv}"
            texts: List[str] = []
            for sub in child:
                if sub.tag == f"{NS_W}t":
                    texts.append(sub.text or "")
                elif sub.tag == f"{NS_W}br":
                    texts.append("\n")
            txt = "".join(texts)
            if not txt:
                continue
            esc = html.escape(txt).replace("\n", "<br/>")
            if color_hex:
                esc = f'<span style="color:{color_hex}">{esc}</span>'
            if bold:
                esc = f"<strong>{esc}</strong>"
            parts.append(esc)
    return "".join(parts)


def _extract_plain_text(p_el) -> str:
    out: List[str] = []
    for t in p_el.iter(f"{NS_W}t"):
        if t.text:
            out.append(t.text)
    return "".join(out)


def _extract_images_data_uris(doc: Document, p_el) -> List[str]:
    uris: List[str] = []
    for blip in p_el.iter(f"{NS_A}blip"):
        rid = blip.get(f"{NS_R}embed")
        if not rid or rid not in doc.part.related_parts:
            continue
        part = doc.part.related_parts[rid]
        blob = part.blob
        ctype = part.content_type or "image/png"
        b64 = base64.b64encode(blob).decode("ascii")
        uris.append(f"data:{ctype};base64,{b64}")
    return uris


def _is_page_break_para(p_el) -> bool:
    for br in p_el.iter(f"{NS_W}br"):
        if br.get(f"{NS_W}type") == "page":
            return True
    return False


def _para_style_id(p_el) -> str:
    pPr = p_el.find(f"{NS_W}pPr")
    if pPr is None:
        return ""
    ps = pPr.find(f"{NS_W}pStyle")
    return ps.get(f"{NS_W}val", "") if ps is not None else ""


def _para_align(p_el) -> str:
    pPr = p_el.find(f"{NS_W}pPr")
    if pPr is None:
        return "left"
    jc = pPr.find(f"{NS_W}jc")
    return jc.get(f"{NS_W}val", "left") if jc is not None else "left"


def _para_first_line_indent(p_el) -> int:
    pPr = p_el.find(f"{NS_W}pPr")
    if pPr is None:
        return 0
    ind = pPr.find(f"{NS_W}ind")
    if ind is None:
        return 0
    raw = ind.get(f"{NS_W}firstLine")
    try:
        return int(raw) if raw is not None else 0
    except ValueError:
        return 0


def _table_fill_color(cell_el) -> str:
    tcPr = cell_el.find(f"{NS_W}tcPr")
    if tcPr is None:
        return ""
    shd = tcPr.find(f"{NS_W}shd")
    if shd is None:
        return ""
    return (shd.get(f"{NS_W}fill") or "").upper()


def _table_col_percents(tbl_el) -> List[float]:
    tblGrid = tbl_el.find(f"{NS_W}tblGrid")
    widths: List[float] = []
    if tblGrid is not None:
        for gc in tblGrid.findall(f"{NS_W}gridCol"):
            w = gc.get(f"{NS_W}w")
            try:
                widths.append(float(w))
            except (TypeError, ValueError):
                widths.append(1.0)
    total = sum(widths)
    if not widths or total <= 0:
        return []
    return [w / total * 100.0 for w in widths]


def _render_table_html(tbl_el) -> Tuple[str, str]:
    """返回 (kind, html_str)，kind 为 'banner' | 'note' | 'table'。"""
    rows = tbl_el.findall(f"{NS_W}tr")
    if not rows:
        return "table", ""
    # 1x1 特殊框：深蓝横条或提示框
    if len(rows) == 1:
        cells = rows[0].findall(f"{NS_W}tc")
        if len(cells) == 1:
            fill = _table_fill_color(cells[0])
            p_html = "<br/>".join(
                _extract_runs_html(p) for p in cells[0].findall(f"{NS_W}p") if _extract_plain_text(p).strip()
            )
            if fill == "1F3A5F":
                return "banner", f'<div class="cover-banner">{p_html}</div>'
            cls = "note-box note-info" if fill == "EBF4FF" else "note-box note-warn"
            return "note", f'<div class="{cls}">{p_html}</div>'

    col_pcts = _table_col_percents(tbl_el)
    colgroup = ""
    if col_pcts:
        colgroup = "<colgroup>" + "".join(f'<col style="width:{pct:.2f}%"/>' for pct in col_pcts) + "</colgroup>"

    thead_html = ""
    tbody_rows: List[str] = []
    for ri, tr in enumerate(rows):
        cells = tr.findall(f"{NS_W}tc")
        tag = "th" if ri == 0 else "td"
        tds = []
        for tc in cells:
            ps = tc.findall(f"{NS_W}p")
            cell_inner = "<br/>".join(_extract_runs_html(p) for p in ps if _extract_plain_text(p).strip())
            tds.append(f"<{tag}>{cell_inner}</{tag}>")
        row_html = f"<tr>{''.join(tds)}</tr>"
        if ri == 0:
            thead_html = f"<thead>{row_html}</thead>"
        else:
            tbody_rows.append(row_html)

    return "table", f'<table class="data-table">{colgroup}{thead_html}<tbody>{"".join(tbody_rows)}</tbody></table>'


def parse_docx_blocks(docx_path: Path) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]]]:
    """解析 docx 为 cover_blocks, body_blocks, headings。"""
    doc = Document(str(docx_path))
    body_children = list(doc.element.body)

    # 先按分页符切成区段：0=封面，1=目录，2+=正文
    sections_raw: List[List[Any]] = [[]]
    for el in body_children:
        if el.tag == f"{NS_W}sectPr":
            continue
        if el.tag == f"{NS_W}p" and _is_page_break_para(el):
            sections_raw.append([])
            continue
        sections_raw[-1].append(el)

    cover_raw = sections_raw[0] if len(sections_raw) > 0 else []
    body_raw: List[Any] = []
    if len(sections_raw) >= 3:
        for seg in sections_raw[2:]:
            body_raw.extend(seg)
    elif len(sections_raw) == 2:
        body_raw = sections_raw[1]

    def _to_blocks(elements: List[Any], collect_headings: bool) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        blocks: List[Dict[str, Any]] = []
        headings: List[Dict[str, Any]] = []
        h_idx = 0
        for el in elements:
            if el.tag == f"{NS_W}p":
                imgs = _extract_images_data_uris(doc, el)
                plain = _extract_plain_text(el).strip()
                style_id = _para_style_id(el)
                if imgs:
                    blocks.append({"type": "image", "uris": imgs})
                    continue
                if not plain:
                    continue
                if collect_headings and style_id in ("Heading1", "Heading2", "Heading3", "1", "2", "3"):
                    level = int(style_id[-1])
                    h_idx += 1
                    hid = f"sec-{h_idx}"
                    headings.append({"id": hid, "level": level, "title": plain, "page": 0})
                    blocks.append({"type": f"h{level}", "id": hid, "text": plain})
                    continue

                align = _para_align(el)
                rhtml = _extract_runs_html(el)
                if plain.startswith("• "):
                    blocks.append({"type": "bullet", "html": rhtml[rhtml.find("•") + 1:].lstrip()})
                elif align == "center" and (plain.startswith("表") or plain.startswith("图")):
                    cls = "fig-caption" if plain.startswith("图") else "tbl-caption"
                    blocks.append({"type": cls, "text": plain})
                elif align == "center":
                    blocks.append({"type": "center", "html": rhtml})
                else:
                    indent = _para_first_line_indent(el) > 100
                    blocks.append({"type": "p", "html": rhtml, "indent": indent})
            elif el.tag == f"{NS_W}tbl":
                kind, thtml = _render_table_html(el)
                if thtml:
                    blocks.append({"type": kind, "html": thtml})
        return blocks, headings

    cover_blocks, _ = _to_blocks(cover_raw, collect_headings=False)
    body_blocks, headings = _to_blocks(body_raw, collect_headings=True)
    return cover_blocks, body_blocks, headings


def build_html(
    cover_blocks: List[Dict[str, Any]],
    body_blocks: List[Dict[str, Any]],
    headings: List[Dict[str, Any]],
    toc_pages: Optional[Dict[str, int]] = None,
) -> str:
    # 1. 封面区
    cover_parts: List[str] = ['<section class="cover-page">']
    for b in cover_blocks:
        t = b["type"]
        if t == "banner":
            cover_parts.append(b["html"])
        elif t == "table":
            cover_parts.append(f'<div class="cover-meta">{b["html"]}</div>')
        elif t == "center":
            txt = re.sub(r"<[^>]+>", "", b["html"]).strip()
            if "自行车抽管软件" == txt:
                cover_parts.append(f'<h1 class="cover-title">{b["html"]}</h1>')
            elif "使用说明手册" == txt:
                cover_parts.append(f'<div class="cover-subtitle">{b["html"]}</div>')
            elif "Software User" in txt:
                cover_parts.append(f'<div class="cover-en">{b["html"]}</div>')
            else:
                cover_parts.append(f'<p class="cover-tip">{b["html"]}</p>')
        elif t == "p":
            cover_parts.append(f'<p class="cover-tip">{b["html"]}</p>')
    cover_parts.append("</section>")

    # 2. 目录页（带点线引导符和精确页码；展示 H1/H2 及业务 H3，跳过 7.x Q&A 细目避免目录跨半页，7.x 仍保留在 PDF 书签大纲中）
    toc_parts: List[str] = [
        '<section class="toc-page">',
        '<h1 class="toc-title">目录</h1>',
        '<div class="toc-list">',
    ]
    in_faq = False
    for h in headings:
        lvl = h["level"]
        if lvl > 3:
            continue
        if lvl == 1:
            in_faq = h["title"].startswith("7 ") or "常见问题" in h["title"]
        if in_faq and lvl >= 3:
            continue
        pg = toc_pages.get(h["id"], "") if toc_pages else ""
        pg_str = str(pg) if pg else "—"
        toc_parts.append(
            f'<a class="toc-item toc-l{lvl}" href="#{h["id"]}">'
            f'<span class="toc-text">{html.escape(h["title"])}</span>'
            f'<span class="toc-dots"></span>'
            f'<span class="toc-page-num">{pg_str}</span>'
            f"</a>"
        )
    toc_parts.append("</div></section>")

    # 3. 正文（把连续的 bullet 包进 ul，并避免表题/图题孤立分页）
    body_parts: List[str] = ['<section class="content-body">']
    in_list = False
    i = 0
    while i < len(body_blocks):
        b = body_blocks[i]
        t = b["type"]

        if t != "bullet" and in_list:
            body_parts.append("</ul>")
            in_list = False

        if t == "bullet":
            if not in_list:
                body_parts.append('<ul class="bullet-list">')
                in_list = True
            # 去掉可能残留的 <strong> 开头点号
            cleaned = b["html"].replace("<strong></strong>", "")
            cleaned = re.sub(r"^<span[^>]*>\s*</span>", "", cleaned)
            body_parts.append(f"<li>{cleaned}</li>")
        elif t == "h1":
            # 第 1 章之后每遇一级大章节可自然衔接，防止过空；若标题前内容足够则保留紧凑间距
            cls = "sec-h1 first-h1" if b["id"] == "sec-1" else "sec-h1"
            body_parts.append(f'<h1 id="{b["id"]}" class="{cls}">{html.escape(b["text"])}</h1>')
        elif t == "h2":
            body_parts.append(f'<h2 id="{b["id"]}" class="sec-h2">{html.escape(b["text"])}</h2>')
        elif t == "h3":
            body_parts.append(f'<h3 id="{b["id"]}" class="sec-h3">{html.escape(b["text"])}</h3>')
        elif t == "tbl-caption":
            # 把表题和紧随其后的表格包在一起防跨页分离
            nxt = body_blocks[i + 1] if i + 1 < len(body_blocks) else None
            if nxt and nxt["type"] == "table":
                body_parts.append(
                    f'<div class="tbl-block"><div class="tbl-caption">{html.escape(b["text"])}</div>{nxt["html"]}</div>'
                )
                i += 2
                continue
            body_parts.append(f'<div class="tbl-caption">{html.escape(b["text"])}</div>')
        elif t == "image":
            nxt = body_blocks[i + 1] if i + 1 < len(body_blocks) else None
            img_tags = "".join(f'<img class="manual-img" src="{u}" alt=""/>' for u in b["uris"])
            if nxt and nxt["type"] == "fig-caption":
                body_parts.append(
                    f'<figure class="fig-block">{img_tags}<figcaption>{html.escape(nxt["text"])}</figcaption></figure>'
                )
                i += 2
                continue
            body_parts.append(f'<figure class="fig-block">{img_tags}</figure>')
        elif t == "fig-caption":
            body_parts.append(f'<div class="fig-caption">{html.escape(b["text"])}</div>')
        elif t == "table":
            body_parts.append(f'<div class="tbl-wrap">{b["html"]}</div>')
        elif t == "note":
            body_parts.append(b["html"])
        elif t == "center":
            body_parts.append(f'<p class="center-p">{b["html"]}</p>')
        elif t == "p":
            cls = "body-p indent" if b["indent"] else "body-p"
            body_parts.append(f'<p class="{cls}">{b["html"]}</p>')
        i += 1

    if in_list:
        body_parts.append("</ul>")
    body_parts.append("</section>")

    css = """
    @page {
      size: A4;
      margin: 18mm 16mm 18mm 16mm;
    }
    * { box-sizing: border-box; }
    html, body {
      margin: 0;
      padding: 0;
      color: #222222;
      font-family: "Microsoft YaHei", "SimSun", "Times New Roman", sans-serif;
      font-size: 9.6pt;
      line-height: 1.52;
      -webkit-print-color-adjust: exact;
      print-color-adjust: exact;
    }
    /* 封面 */
    .cover-page {
      page-break-after: always;
      display: flex;
      flex-direction: column;
      align-items: center;
      min-height: 256mm;
      padding-top: 22mm;
    }
    .cover-banner {
      width: 100%;
      background: #1F3A5F;
      color: #FFFFFF;
      text-align: center;
      font-size: 10.5pt;
      font-weight: 700;
      letter-spacing: 1.5px;
      padding: 10px 16px;
      border-radius: 3px;
      margin-bottom: 26mm;
    }
    .cover-title {
      font-size: 30pt;
      color: #1F3A5F;
      font-weight: 700;
      letter-spacing: 2px;
      margin: 0 0 8px 0;
    }
    .cover-subtitle {
      font-size: 22pt;
      color: #1F3A5F;
      font-weight: 700;
      letter-spacing: 3px;
      margin: 0 0 10px 0;
    }
    .cover-en {
      font-size: 12pt;
      color: #4A5568;
      letter-spacing: 0.8px;
      margin-bottom: 26mm;
    }
    .cover-meta {
      width: 100%;
      margin-bottom: 24mm;
    }
    .cover-meta .data-table td, .cover-meta .data-table th {
      font-size: 9.3pt;
      padding: 8px 11px;
    }
    .cover-tip {
      text-align: center;
      color: #4A5568;
      font-size: 9.0pt;
      line-height: 1.7;
      max-width: 92%;
      margin-top: auto;
      padding-bottom: 6mm;
    }

    /* 目录 */
    .toc-page {
      page-break-after: always;
    }
    .toc-title {
      font-size: 17pt;
      color: #1F3A5F;
      border-bottom: 2px solid #1F3A5F;
      padding-bottom: 6px;
      margin: 0 0 12px 0;
    }
    .toc-list {
      display: flex;
      flex-direction: column;
      gap: 2.2px;
    }
    .toc-item {
      display: flex;
      align-items: baseline;
      text-decoration: none;
      color: #222222;
      line-height: 1.42;
    }
    .toc-l1 {
      font-weight: 700;
      color: #1F3A5F;
      font-size: 9.8pt;
      margin-top: 6px;
    }
    .toc-l2 {
      padding-left: 16px;
      font-size: 9.0pt;
      color: #2D3748;
    }
    .toc-l3 {
      padding-left: 32px;
      font-size: 8.3pt;
      color: #4A5568;
    }
    .toc-text {
      flex: 0 1 auto;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
      max-width: 86%;
    }
    .toc-dots {
      flex: 1 1 auto;
      border-bottom: 1px dotted #94A3B8;
      margin: 0 6px;
      position: relative;
      top: -2px;
      min-width: 14px;
    }
    .toc-page-num {
      flex: 0 0 auto;
      font-variant-numeric: tabular-nums;
      min-width: 20px;
      text-align: right;
      font-size: 8.6pt;
      color: #1F3A5F;
      font-weight: 600;
    }

    /* 正文 */
    .sec-h1 {
      font-size: 14.5pt;
      color: #1F3A5F;
      font-weight: 700;
      border-bottom: 1.5px solid #1F3A5F;
      padding-bottom: 4px;
      margin: 18px 0 9px 0;
      break-after: avoid;
      page-break-after: avoid;
    }
    .sec-h1.first-h1 { margin-top: 0; }
    .sec-h2 {
      font-size: 11.8pt;
      color: #1F3A5F;
      font-weight: 700;
      margin: 13px 0 5px 0;
      break-after: avoid;
      page-break-after: avoid;
    }
    .sec-h3 {
      font-size: 10.2pt;
      color: #1F3A5F;
      font-weight: 700;
      margin: 9px 0 3px 0;
      break-after: avoid;
      page-break-after: avoid;
    }
    .body-p {
      margin: 0 0 5px 0;
      text-align: justify;
    }
    .body-p.indent { text-indent: 2em; }
    .center-p {
      text-align: center;
      color: #4A5568;
      margin: 12px 0 4px 0;
      font-size: 9pt;
    }
    .bullet-list {
      margin: 2px 0 6px 0;
      padding-left: 18px;
    }
    .bullet-list li {
      margin: 0 0 3px 0;
      line-height: 1.48;
      text-align: justify;
    }

    /* 图片与图题 */
    .fig-block {
      margin: 7px 0 10px 0;
      text-align: center;
      break-inside: avoid;
      page-break-inside: avoid;
    }
    .manual-img {
      max-width: 100%;
      max-height: 10.8cm;
      width: auto;
      height: auto;
      border: 1px solid #CBD5E0;
      border-radius: 3px;
      padding: 2px;
      background: #FFFFFF;
    }
    .fig-block figcaption, .fig-caption {
      font-size: 8.6pt;
      font-weight: 700;
      color: #4A5568;
      text-align: center;
      margin-top: 4px;
    }

    /* 表格 */
    .tbl-block {
      margin: 6px 0 9px 0;
    }
    .tbl-wrap {
      margin: 5px 0 8px 0;
    }
    .tbl-caption {
      font-size: 8.8pt;
      font-weight: 700;
      color: #4A5568;
      text-align: center;
      margin: 6px 0 3px 0;
      break-after: avoid;
      page-break-after: avoid;
    }
    .data-table {
      width: 100%;
      border-collapse: collapse;
      table-layout: fixed;
      font-size: 8.3pt;
      line-height: 1.40;
    }
    .data-table thead { display: table-header-group; }
    .data-table tr {
      break-inside: avoid;
      page-break-inside: avoid;
    }
    .data-table th {
      background: #1F3A5F;
      color: #FFFFFF;
      font-weight: 700;
      text-align: center;
      border: 0.75pt solid #1F3A5F;
      padding: 5px 6px;
      word-wrap: break-word;
    }
    .data-table td {
      border: 0.6pt solid #C5CDD6;
      padding: 4.5px 6px;
      vertical-align: middle;
      word-wrap: break-word;
      overflow-wrap: break-word;
    }
    .data-table tbody tr:nth-child(even) td {
      background: #F4F7FA;
    }

    /* 提示框 */
    .note-box {
      margin: 6px 0 8px 0;
      padding: 7px 11px;
      border-radius: 3px;
      font-size: 8.8pt;
      line-height: 1.48;
      break-inside: avoid;
      page-break-inside: avoid;
    }
    .note-warn {
      background: #FFF6E5;
      border: 1px solid #C9A227;
      border-left: 4px solid #C9A227;
    }
    .note-info {
      background: #EBF4FF;
      border: 1px solid #2B6CB0;
      border-left: 4px solid #2B6CB0;
    }
    """

    return (
        "<!DOCTYPE html><html lang='zh-CN'><head><meta charset='utf-8'/>"
        f"<title>{html.escape(APP_HEADER_TITLE)}</title>"
        f"<style>{css}</style></head><body>"
        + "".join(cover_parts)
        + "".join(toc_parts)
        + "".join(body_parts)
        + "</body></html>"
    )


def wait_for_cdp(port: int, timeout: float = 15.0) -> str:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            r = requests.get(f"http://127.0.0.1:{port}/json/list", timeout=2)
            if r.status_code == 200:
                tabs = [t for t in r.json() if t.get("type") == "page"]
                if tabs:
                    return tabs[0]["webSocketDebuggerUrl"]
        except Exception:
            pass
        time.sleep(0.25)
    raise RuntimeError("Timed out waiting for Edge CDP")


def print_html_to_pdf(html_path: Path, out_pdf: Path, cdp: CdpClient) -> None:
    url = html_path.resolve().as_uri()
    cdp.call("Page.navigate", {"url": url})
    time.sleep(1.8)
    header_tpl = (
        '<div style="width:100%;font-size:7.5px;color:#64748B;'
        'font-family:Microsoft YaHei,SimSun,sans-serif;'
        'text-align:right;padding:0 16mm 2px 16mm;'
        'border-bottom:0.5pt solid #1F3A5F;margin:0 16mm;">'
        f'{APP_HEADER_TITLE}</div>'
    )
    footer_tpl = (
        '<div style="width:100%;font-size:7.5px;color:#64748B;'
        'font-family:Microsoft YaHei,SimSun,sans-serif;'
        'text-align:center;padding:2px 16mm 0 16mm;'
        'border-top:0.5pt solid #1F3A5F;margin:0 16mm;">'
        '第 <span class="pageNumber"></span> 页 / 共 <span class="totalPages"></span> 页</div>'
    )
    res = cdp.call("Page.printToPDF", {
        "printBackground": True,
        "displayHeaderFooter": True,
        "headerTemplate": header_tpl,
        "footerTemplate": footer_tpl,
        "paperWidth": 8.2677,
        "paperHeight": 11.6929,
        "marginTop": 0.72,
        "marginBottom": 0.70,
        "marginLeft": 0.62,
        "marginRight": 0.62,
        "preferCSSPageSize": False,
    })
    out_pdf.write_bytes(base64.b64decode(res["data"]))


def locate_heading_pages(pdf_path: Path, headings: List[Dict[str, Any]]) -> Dict[str, int]:
    """在第一遍渲染的 PDF 中跳过封面与目录页，按顺序精确匹配各 Heading 所在的真实页码。"""
    doc = fitz.open(str(pdf_path))
    pages_norm = [_norm_text(doc[i].get_text("text")) for i in range(len(doc))]
    doc.close()

    # 找到正文起始页：必须含有第 1 章正文独有语句，绝不误命中目录页
    body_start = 2
    for idx in range(1, min(len(pages_norm), 8)):
        if "是一套面向自行车抽管工艺" in pages_norm[idx]:
            body_start = idx
            break

    result: Dict[str, int] = {}
    cursor = body_start
    for h in headings:
        key = _norm_text(h["title"])
        found_page = None
        for p_idx in range(cursor, len(pages_norm)):
            if key in pages_norm[p_idx]:
                found_page = p_idx + 1  # 1-indexed
                cursor = p_idx
                break
        if found_page is None:
            for p_idx in range(body_start, len(pages_norm)):
                if key in pages_norm[p_idx]:
                    found_page = p_idx + 1
                    break
        if found_page is not None:
            result[h["id"]] = found_page
            h["page"] = found_page
    return result


def write_bookmarks(src_pdf: Path, dst_pdf: Path, headings: List[Dict[str, Any]]) -> int:
    doc = fitz.open(str(src_pdf))
    toc = []
    prev_lvl = 0
    for h in headings:
        if h.get("page", 0) <= 0:
            continue
        lvl = max(1, int(h["level"]))
        # PyMuPDF 要求 TOC 层级不能跳级（如从 H1 直接到 H3）
        if prev_lvl == 0:
            lvl = 1
        elif lvl > prev_lvl + 1:
            lvl = prev_lvl + 1
        toc.append([lvl, h["title"], h["page"]])
        prev_lvl = lvl
    if toc:
        doc.set_toc(toc)
    doc.set_metadata({
        "title": "自行车抽管软件使用说明手册（V2.0.1.5.1225）",
        "author": "自行车抽管软件项目组",
        "subject": "操作说明书（标准客户交付版）",
    })
    doc.save(str(dst_pdf), garbage=3, deflate=True)
    doc.close()
    return len(toc)


def export_pdf() -> None:
    if not DOCX_PATH.is_file():
        raise FileNotFoundError(f"DOCX not found: {DOCX_PATH}")
    if not Path(EDGE_EXE).is_file():
        raise FileNotFoundError(f"Edge not found: {EDGE_EXE}")

    cover_blocks, body_blocks, headings = parse_docx_blocks(DOCX_PATH)
    print(f"Parsed DOCX: cover={len(cover_blocks)}, body={len(body_blocks)}, headings={len(headings)}")

    tmp_dir = Path(tempfile.mkdtemp(prefix="gtapp_manual_pdf_"))
    tmp_profile = tempfile.mkdtemp(prefix="gtapp_manual_edge_pdf_")
    proc = subprocess.Popen(
        [
            EDGE_EXE,
            "--headless=new",
            "--disable-gpu",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-extensions",
            f"--remote-debugging-port={CDP_PORT}",
            f"--user-data-dir={tmp_profile}",
            "about:blank",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    cdp = None
    try:
        ws_url = wait_for_cdp(CDP_PORT)
        cdp = CdpClient(ws_url)
        cdp.call("Page.enable")

        # 第一遍：生成用于测量真实页码的 PDF
        html1 = tmp_dir / "pass1.html"
        pdf1 = tmp_dir / "pass1.pdf"
        html1.write_text(build_html(cover_blocks, body_blocks, headings, toc_pages=None), encoding="utf-8")
        print_html_to_pdf(html1, pdf1, cdp)

        toc_pages = locate_heading_pages(pdf1, headings)
        missing = [h["title"] for h in headings if h["id"] not in toc_pages]
        print(f"Pass 1 located {len(toc_pages)}/{len(headings)} headings; missing={missing}")

        # 第二遍：回填精确页码
        html2 = tmp_dir / "pass2.html"
        pdf2 = tmp_dir / "pass2.pdf"
        html2.write_text(build_html(cover_blocks, body_blocks, headings, toc_pages=toc_pages), encoding="utf-8")
        print_html_to_pdf(html2, pdf2, cdp)

        # 复核第二遍页码是否有偏移（目录页数不变则应 100% 一致）
        toc_pages_2 = locate_heading_pages(pdf2, headings)
        drift = {k: (toc_pages.get(k), toc_pages_2.get(k)) for k in toc_pages if toc_pages.get(k) != toc_pages_2.get(k)}
        if drift:
            print(f"TOC page drift detected ({len(drift)} items), doing pass 3...")
            html3 = tmp_dir / "pass3.html"
            pdf3 = tmp_dir / "pass3.pdf"
            html3.write_text(build_html(cover_blocks, body_blocks, headings, toc_pages=toc_pages_2), encoding="utf-8")
            print_html_to_pdf(html3, pdf3, cdp)
            final_src = pdf3
        else:
            final_src = pdf2

        bm_count = write_bookmarks(final_src, PDF_PATH, headings)
        pdf_doc = fitz.open(str(PDF_PATH))
        pages = len(pdf_doc)
        pdf_doc.close()
        print(f"Wrote {PDF_PATH} ({PDF_PATH.stat().st_size / 1024:.1f} KB, {pages} pages, {bm_count} bookmarks)")
    finally:
        if cdp is not None:
            cdp.close()
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        shutil.rmtree(tmp_dir, ignore_errors=True)
        shutil.rmtree(tmp_profile, ignore_errors=True)


if __name__ == "__main__":
    export_pdf()
