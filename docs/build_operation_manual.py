# -*- coding: utf-8 -*-
"""生成《自行车抽管软件操作说明书》Word 文件（V2.0.1.5.1225）。

内容与当前源码界面及 D:\\GiantTubeApp 运行环境严格对齐：
- 三大测量算法（A 型线法向 / B 纯垂直 X / C 中心线法向）与算法 A 基准型线
- 三种计算后端（本地 OCP / 本地 GPU / 云端 GPU）与安全降级机制
- 上传分析（单件 + 批量排队测量）
- 工艺参数优化（GA / 暴力枚举 / 自由组合含「仅扩口」）
- 普通抽 / TP 抽 / Taper 模具计算与 DXF + DWG（ACAD2013 适配中望 CAD）双套图纸导出
- 硬模成型 RFM（扩口 / 压扁 / 压弯 / 成型，3 面连续光滑实体与反切实体模具）
- 管理员用户管理与部署设置
"""
from __future__ import annotations

from pathlib import Path

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor
from PIL import Image

DOCS_DIR = Path(__file__).resolve().parent
OUT = DOCS_DIR / "自行车抽管软件操作说明书.docx"
DIAG_DIR = DOCS_DIR / "manual_assets" / "diagrams"
SHOT_DIR = DOCS_DIR / "manual_assets" / "shots"

APP = "自行车抽管软件"
VER = "2.0.1.5.1225"
DATE = "2026年12月"

NAVY = RGBColor(0x1F, 0x3A, 0x5F)
STEEL = RGBColor(0x4A, 0x55, 0x68)
DARK = RGBColor(0x22, 0x22, 0x22)
HEAD_BG = "1F3A5F"
ROW_BG = "F4F7FA"
PLACE_BG = "EEF2F6"
WARN_BG = "FFF6E5"
INFO_BG = "EBF4FF"


def set_run_font(run, name_cn="宋体", name_en="Times New Roman", size=10.5, bold=False, color=None):
    run.bold = bold
    run.font.size = Pt(size)
    if color:
        run.font.color.rgb = color
    run.font.name = name_en
    r = run._element.get_or_add_rPr()
    rFonts = r.get_or_add_rFonts()
    rFonts.set(qn("w:eastAsia"), name_cn)
    rFonts.set(qn("w:ascii"), name_en)
    rFonts.set(qn("w:hAnsi"), name_en)


def set_cell_shading(cell, hex_color):
    tcPr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:fill"), hex_color)
    shd.set(qn("w:val"), "clear")
    tcPr.append(shd)


def set_cell_border(cell, color="C5CDD6"):
    tcPr = cell._tc.get_or_add_tcPr()
    tcBorders = OxmlElement("w:tcBorders")
    for edge in ("top", "left", "bottom", "right"):
        el = OxmlElement(f"w:{edge}")
        el.set(qn("w:val"), "single")
        el.set(qn("w:sz"), "4")
        el.set(qn("w:color"), color)
        tcBorders.append(el)
    tcPr.append(tcBorders)


def set_cell_margins(cell, top=48, bottom=48, left=80, right=80):
    tcPr = cell._tc.get_or_add_tcPr()
    tcMar = OxmlElement("w:tcMar")
    for m, v in (("top", top), ("left", left), ("bottom", bottom), ("right", right)):
        el = OxmlElement(f"w:{m}")
        el.set(qn("w:w"), str(v))
        el.set(qn("w:type"), "dxa")
        tcMar.append(el)
    tcPr.append(tcMar)


def prevent_row_split(row):
    trPr = row._tr.get_or_add_trPr()
    trPr.append(OxmlElement("w:cantSplit"))


def set_repeat_header(row):
    trPr = row._tr.get_or_add_trPr()
    trPr.append(OxmlElement("w:tblHeader"))


def add_field(paragraph, instr_text, placeholder_text="", size=9, color=STEEL):
    run_begin = paragraph.add_run()
    f1 = OxmlElement("w:fldChar")
    f1.set(qn("w:fldCharType"), "begin")
    run_begin._r.append(f1)

    run_instr = paragraph.add_run()
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = f" {instr_text} "
    run_instr._r.append(instr)

    run_sep = paragraph.add_run()
    f2 = OxmlElement("w:fldChar")
    f2.set(qn("w:fldCharType"), "separate")
    run_sep._r.append(f2)

    run_val = paragraph.add_run(placeholder_text)
    set_run_font(run_val, size=size, color=color)

    run_end = paragraph.add_run()
    f3 = OxmlElement("w:fldChar")
    f3.set(qn("w:fldCharType"), "end")
    run_end._r.append(f3)


def setup_styles(doc):
    # 打开 Word 文档时自动提示/更新目录域与页码
    settings_el = doc.settings.element
    if settings_el.find(qn("w:updateFields")) is None:
        uf = OxmlElement("w:updateFields")
        uf.set(qn("w:val"), "true")
        settings_el.append(uf)

    styles = doc.styles
    normal = styles["Normal"]
    normal.font.name = "Times New Roman"
    normal.font.size = Pt(10.0)
    normal._element.rPr.rFonts.set(qn("w:eastAsia"), "宋体")
    pf = normal.paragraph_format
    pf.line_spacing = 1.25
    pf.space_after = Pt(5)
    pf.first_line_indent = Cm(0.74)

    for i, (sz, space_before, space_after) in enumerate(
        [(15.5, 14, 7), (13.0, 12, 5), (11.2, 9, 4)], start=1
    ):
        st = styles[f"Heading {i}"]
        st.font.color.rgb = NAVY
        st.font.bold = True
        st.font.size = Pt(sz)
        st.font.name = "Times New Roman"
        st._element.rPr.rFonts.set(qn("w:eastAsia"), "黑体")
        st.paragraph_format.first_line_indent = Cm(0)
        st.paragraph_format.space_before = Pt(space_before)
        st.paragraph_format.space_after = Pt(space_after)
        st.paragraph_format.line_spacing = 1.2
        st.paragraph_format.keep_with_next = True


def P(doc, text, *, indent=True, bold=False, size=10.0, center=False, color=None, space_after=5, keep_with_next=False):
    p = doc.add_paragraph()
    p.paragraph_format.first_line_indent = Cm(0.74) if indent else Cm(0)
    p.paragraph_format.space_after = Pt(space_after)
    p.paragraph_format.line_spacing = 1.25
    p.paragraph_format.keep_with_next = keep_with_next
    if center:
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = p.add_run(text)
    set_run_font(run, size=size, bold=bold, color=color or DARK)
    return p


def mixed(doc, parts, *, indent=True, space_after=4, size=10.0):
    p = doc.add_paragraph()
    p.paragraph_format.first_line_indent = Cm(0.74) if indent else Cm(0)
    p.paragraph_format.space_after = Pt(space_after)
    p.paragraph_format.line_spacing = 1.25
    for text, bold in parts:
        run = p.add_run(text)
        set_run_font(run, size=size, bold=bold, color=DARK)
    return p


def bullet(doc, text, bold_lead=None, size=9.8):
    p = doc.add_paragraph()
    p.paragraph_format.first_line_indent = Cm(0)
    p.paragraph_format.left_indent = Cm(0.68)
    p.paragraph_format.space_after = Pt(2.5)
    p.paragraph_format.line_spacing = 1.2
    dot = p.add_run("• ")
    set_run_font(dot, size=size, bold=True, color=NAVY)
    if bold_lead:
        r1 = p.add_run(bold_lead)
        set_run_font(r1, size=size, bold=True, color=DARK)
    r2 = p.add_run(text)
    set_run_font(r2, size=size, color=DARK)
    return p


def caption(doc, text, space_before=6, space_after=3, keep_with_next=False):
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.first_line_indent = Cm(0)
    p.paragraph_format.space_before = Pt(space_before)
    p.paragraph_format.space_after = Pt(space_after)
    p.paragraph_format.keep_with_next = keep_with_next
    run = p.add_run(text)
    set_run_font(run, name_cn="黑体", size=9.0, bold=True, color=STEEL)
    return p


def add_table(doc, headers, rows, col_widths=None, title=None, font_size=8.6):
    if title:
        caption(doc, title, space_before=7, space_after=3, keep_with_next=True)
    table = doc.add_table(rows=1 + len(rows), cols=len(headers))
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False
    usable = 16.0
    widths = [Cm(w) for w in col_widths] if col_widths else [Cm(usable / len(headers))] * len(headers)

    tbl = table._tbl
    tblPr = tbl.tblPr if tbl.tblPr is not None else OxmlElement("w:tblPr")
    tblW = OxmlElement("w:tblW")
    tblW.set(qn("w:w"), str(int(sum(w.cm for w in widths) * 567)))
    tblW.set(qn("w:type"), "dxa")
    tblPr.append(tblW)
    tblLayout = OxmlElement("w:tblLayout")
    tblLayout.set(qn("w:type"), "fixed")
    tblPr.append(tblLayout)

    # 写列宽网格
    tblGrid = tbl.tblGrid
    if tblGrid is None:
        tblGrid = OxmlElement("w:tblGrid")
        tbl.insert(1, tblGrid)
    else:
        for child in list(tblGrid):
            tblGrid.remove(child)
    for w in widths:
        gc = OxmlElement("w:gridCol")
        gc.set(qn("w:w"), str(int(w.cm * 567)))
        tblGrid.append(gc)

    for i, h in enumerate(headers):
        cell = table.rows[0].cells[i]
        cell.text = ""
        p = cell.paragraphs[0]
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.first_line_indent = Cm(0)
        p.paragraph_format.space_after = Pt(0)
        run = p.add_run(h)
        set_run_font(run, name_cn="黑体", size=font_size, bold=True, color=RGBColor(0xFF, 0xFF, 0xFF))
        set_cell_shading(cell, HEAD_BG)
        set_cell_border(cell, HEAD_BG)
        set_cell_margins(cell, 55, 55, 75, 75)
        cell.width = widths[i]
    prevent_row_split(table.rows[0])
    set_repeat_header(table.rows[0])

    for ri, row in enumerate(rows):
        for ci, val in enumerate(row):
            cell = table.rows[ri + 1].cells[ci]
            cell.text = ""
            p = cell.paragraphs[0]
            p.paragraph_format.first_line_indent = Cm(0)
            p.paragraph_format.space_after = Pt(0)
            p.paragraph_format.line_spacing = 1.18
            run = p.add_run(str(val))
            set_run_font(run, size=font_size, color=DARK)
            if ri % 2 == 1:
                set_cell_shading(cell, ROW_BG)
            set_cell_border(cell)
            set_cell_margins(cell, 45, 45, 75, 75)
            cell.width = widths[ci]
        prevent_row_split(table.rows[ri + 1])

    P(doc, "", indent=False, size=4, space_after=2)
    return table


def add_image(doc, path, title, max_width_cm=15.8, max_height_cm=10.6):
    p = Path(path)
    if not p.exists():
        note_box(doc, f"图片文件缺失：{p.name}", title="缺图提示")
        return
    with Image.open(p) as im:
        iw, ih = im.size
    ratio = ih / float(iw)
    w_cm = max_width_cm
    h_cm = w_cm * ratio
    if h_cm > max_height_cm:
        h_cm = max_height_cm
        w_cm = h_cm / ratio

    para = doc.add_paragraph()
    para.alignment = WD_ALIGN_PARAGRAPH.CENTER
    para.paragraph_format.first_line_indent = Cm(0)
    para.paragraph_format.space_before = Pt(5)
    para.paragraph_format.space_after = Pt(2)
    para.paragraph_format.keep_with_next = True
    run = para.add_run()
    run.add_picture(str(p), width=Cm(w_cm))
    caption(doc, title, space_before=1, space_after=6)


def note_box(doc, text, title="提示", kind="warn"):
    bg = WARN_BG if kind == "warn" else INFO_BG
    bc = "C9A227" if kind == "warn" else "2B6CB0"
    table = doc.add_table(rows=1, cols=1)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False
    cell = table.rows[0].cells[0]
    cell.width = Cm(16.0)
    cell.text = ""
    p = cell.paragraphs[0]
    p.paragraph_format.first_line_indent = Cm(0)
    p.paragraph_format.space_after = Pt(0)
    p.paragraph_format.line_spacing = 1.22
    r1 = p.add_run(title + "：")
    set_run_font(r1, name_cn="黑体", size=9.2, bold=True, color=NAVY)
    r2 = p.add_run(text)
    set_run_font(r2, size=9.2, color=DARK)
    set_cell_shading(cell, bg)
    set_cell_border(cell, bc)
    set_cell_margins(cell, 75, 75, 115, 115)
    prevent_row_split(table.rows[0])
    P(doc, "", indent=False, size=3, space_after=2)


def add_toc(doc):
    p = doc.add_paragraph()
    p.paragraph_format.first_line_indent = Cm(0)
    p.paragraph_format.line_spacing = 1.35
    add_field(p, 'TOC \\o "1-3" \\h \\z \\u', "（请使用 Word 更新域生成目录）", size=10.0, color=STEEL)


def configure_section(section):
    section.page_width = Cm(21.0)
    section.page_height = Cm(29.7)
    section.left_margin = Cm(2.5)
    section.right_margin = Cm(2.5)
    section.top_margin = Cm(2.2)
    section.bottom_margin = Cm(2.1)
    section.header_distance = Cm(1.1)
    section.footer_distance = Cm(1.1)
    section.different_first_page_header_footer = True

    header = section.header
    hp = header.paragraphs[0]
    hp.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    hp.paragraph_format.first_line_indent = Cm(0)
    run = hp.add_run(f"{APP}使用说明手册（V{VER}）")
    set_run_font(run, name_cn="黑体", size=8.5, color=STEEL)
    pBdr = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), "6")
    bottom.set(qn("w:space"), "3")
    bottom.set(qn("w:color"), "1F3A5F")
    pBdr.append(bottom)
    hp._p.get_or_add_pPr().append(pBdr)

    footer = section.footer
    fp = footer.paragraphs[0]
    fp.alignment = WD_ALIGN_PARAGRAPH.CENTER
    fp.paragraph_format.first_line_indent = Cm(0)
    r1 = fp.add_run("第 ")
    set_run_font(r1, size=8.5, color=STEEL)
    add_field(fp, "PAGE", "1", size=8.5, color=STEEL)
    r2 = fp.add_run(" 页 / 共 ")
    set_run_font(r2, size=8.5, color=STEEL)
    add_field(fp, "NUMPAGES", "1", size=8.5, color=STEEL)
    r3 = fp.add_run(" 页")
    set_run_font(r3, size=8.5, color=STEEL)
    pBdr2 = OxmlElement("w:pBdr")
    top = OxmlElement("w:top")
    top.set(qn("w:val"), "single")
    top.set(qn("w:sz"), "6")
    top.set(qn("w:space"), "3")
    top.set(qn("w:color"), "1F3A5F")
    pBdr2.append(top)
    fp._p.get_or_add_pPr().append(pBdr2)


def cover(doc):
    for _ in range(3):
        p = doc.add_paragraph()
        p.paragraph_format.space_after = Pt(0)
    # 顶部品牌细条
    bar = doc.add_table(rows=1, cols=1)
    bar.alignment = WD_TABLE_ALIGNMENT.CENTER
    bar.autofit = False
    c = bar.rows[0].cells[0]
    c.width = Cm(16.0)
    c.text = ""
    set_cell_shading(c, HEAD_BG)
    set_cell_border(c, HEAD_BG)
    set_cell_margins(c, 50, 50, 100, 100)
    bp = c.paragraphs[0]
    bp.alignment = WD_ALIGN_PARAGRAPH.CENTER
    bp.paragraph_format.first_line_indent = Cm(0)
    br = bp.add_run("软件交付文档  ·  标准客户版")
    set_run_font(br, name_cn="黑体", size=10.5, bold=True, color=RGBColor(0xFF, 0xFF, 0xFF))

    P(doc, "", indent=False, space_after=24)
    P(doc, f"{APP}", indent=False, center=True, size=30, bold=True, color=NAVY, space_after=10)
    P(doc, "使用说明手册", indent=False, center=True, size=24, bold=True, color=NAVY, space_after=8)
    P(doc, "Software User & Operation Manual", indent=False, center=True, size=12.5, color=STEEL, space_after=30)

    add_table(
        doc,
        ["项目", "说明"],
        [
            ["软件名称", APP],
            ["适用版本", f"V{VER}（原生 Windows 免 Docker 安装包）"],
            ["核心新增能力", "算法 A/B/C 与基准型线选择；本地 OCP / 本地 GPU / 云端 GPU 三引擎；批量排队测量；DXF + DWG 双套图纸一键导出（适配中望 CAD）；硬模成型 3 面光滑实体与压弯四线 C² 光滑约束"],
            ["适用对象", "一线操作员、工艺规划工程师、模具设计工程师、硬模成型工程师及系统管理员"],
            ["文档格式", "Word（.docx）可编辑版与 PDF 交付版（内容同步一致）"],
            ["编制日期", DATE],
        ],
        col_widths=[3.8, 12.2],
        font_size=9.5,
    )

    P(doc, "", indent=False, space_after=26)
    P(
        doc,
        "提示：首次使用请依次阅读第 1～4 章了解流程与算法/引擎选型，再按第 5 章对应角色章节逐步操作。\n"
        "若后续软件小版本更新引起按钮微调，请以实际界面提示为准。",
        indent=False,
        center=True,
        size=9.5,
        color=STEEL,
    )
    doc.add_page_break()


def build():
    doc = Document()
    setup_styles(doc)
    configure_section(doc.sections[0])
    cover(doc)

    doc.add_heading("目录", level=1)
    add_toc(doc)
    doc.add_page_break()

    # ════════════════════════ 第 1 章 ════════════════════════
    doc.add_heading("1  软件简介与运行环境", level=1)
    P(
        doc,
        f"{APP}是一套面向自行车抽管工艺与模具开发的原生 Windows 桌面 Web 系统，打通了从管件三维模型测量、"
        "工艺参数优化，到抽管模具双套图纸（DXF + DWG）导出与硬模成型三维实体（STEP）生成的完整工作流。"
        "安装后在本机浏览器中即可使用，也支持局域网内多台办公电脑协同访问。",
    )

    doc.add_heading("1.1  用途与角色权限", level=2)
    P(doc, "软件按工作角色（workrole）控制可见菜单与操作权限，管理员可按岗位分配单一角色或全权限（ALL）：")
    add_table(
        doc,
        ["工作角色", "可见菜单模块", "典型日常任务"],
        [
            ["工艺规划", "上传分析（模型文件上传、批量排队测量）、工艺优化", "导入 STEP/STL 执行测量与质检，确认壁厚与图纸长度，优化工艺路线并保存工艺设计"],
            ["模具设计", "普通抽、TP抽、Taper（计算与查找数据）", "加载工艺设计或标准 DXF，计算各机台模具参数，一键导出 DXF + DWG 双套图纸及汇总表"],
            ["硬模成型", "硬模成型（加载数据、扩口、压扁、压弯、成型）", "生成 3 面连续光滑的芯轴、型腔、压扁/压弯模型及反切整体模坯 STEP"],
            ["ALL", "全部业务模块", "跨岗位工程师或项目负责人全流程作业与复核"],
            ["管理员（admin）", "在业务权限基础上增加「管理」菜单", "审批注册、解绑设备、更换授权码/许可证、查看局域网地址及维护 IP 白名单"],
        ],
        col_widths=[3.0, 5.4, 7.6],
        title="表1-1  工作角色与权限范围",
    )

    doc.add_heading("1.2  主要功能亮点（V2.0.1.5.1225）", level=2)
    bullet(doc, "上传分析支持单件深度交互测量与多文件批量排队测量；内置算法 A（型线法向）、算法 B（纯垂直 X）、算法 C（中心线法向），算法 A 支持自由切换基准型线。", "多算法精密测量：")
    bullet(doc, "支持本地 OCP (CPU)、本地 GPU (CUDA) 与云端 GPU 三种计算后端免重启即时切换；失败时仅安全回退至本地 OCP，保障生产不中断。", "三引擎弹性加速：")
    bullet(doc, "覆盖 9 类预设路线（GA 遗传算法 / 暴力枚举 / 仅扩口直接赋值）及自由组合路线，支持加工余量确认、目标权重锁定联动与改参重算。", "工艺参数优化：")
    bullet(doc, "普通抽（DC0121/24/25）、TP抽（DC0128）与 Taper（EC0120/21）已内置 ODA File Converter，点击「导出ZIP」一次同时输出同名 DXF 与 DWG（ACAD2013，适配中望 CAD 全系）及 Excel 汇总。", "DXF + DWG 双套出图：")
    bullet(doc, "扩口、压扁、压弯、成型四道工序统一对齐至标准 X 轴坐标系（小径端原点 O、大径端 +X、关于 xOy 对称），原生直出 3 面连续光滑实体，并支持反切实体模具导出。", "硬模成型 3 面实体：")

    doc.add_heading("1.3  运行环境要求", level=2)
    add_table(
        doc,
        ["组件", "最低要求 / 默认配置", "说明"],
        [
            ["操作系统", "Windows 10 / 11（64 位）", "原生安装包，无需安装 Docker、WSL 或 Anaconda"],
            ["处理器与内存", "4 核及以上 CPU，16 GB 及以上内存", "批量测量或复杂 STEP 计算建议 32 GB 内存"],
            ["本地 GPU（可选）", "NVIDIA 独立显卡（sm_75+）及 ≥ 560 驱动", "GTX 16 / RTX 20~50 系列可用；安装包已内置 CUDA 与 VC++ 运行库，无需另装 CUDA Toolkit 或 Visual Studio"],
            ["CAD 看图软件（客户侧）", "中望 CAD（推荐）/ AutoCAD 2013+", "导出的 DWG 固定为 ACAD2013（AC1027）版本，中望 CAD 全系可直接打开"],
            ["内置 DWG 转换引擎", "安装包自带 tools\\oda\\ODAFileConverter.exe", "客户零额外安装；亦支持自动探测本机 D:\\ODA、Program Files\\ODA 或 AutoCAD accoreconsole.exe"],
            ["浏览器", "Microsoft Edge / Google Chrome 最新版", "软件通过浏览器访问本机 5890 端口，建议 1440×900 及以上分辨率"],
        ],
        col_widths=[3.8, 5.4, 6.8],
        title="表1-2  软件运行环境与硬件建议",
    )

    add_image(doc, DIAG_DIR / "fig_workflow_overview.png", "图1-1  自行车抽管软件全链路业务流程图", max_width_cm=15.9, max_height_cm=9.5)

    # ════════════════════════ 第 2 章 ════════════════════════
    doc.add_heading("2  安装、激活、登录与工作台", level=1)

    doc.add_heading("2.1  安装、启动与停止", level=2)
    mixed(doc, [("步骤 1（安装）：", True), ("双击安装包 GiantTubeAppSetup_2.0.1.5.1225.exe，按向导完成安装（默认目录 C:\\Program Files\\GiantTubeApp，也可改选 D:\\GiantTubeApp 等独立盘符）。安装包已自带 Python 环境、本地 GPU 动态库及 ODA 转换引擎。", False)], indent=False)
    mixed(doc, [("步骤 2（启动）：", True), ("从桌面或开始菜单双击「启动软件」（GiantTubeApp.exe）。系统将自动拉起后台服务并打开默认浏览器访问 http://127.0.0.1:5890。", False)], indent=False)
    mixed(doc, [("步骤 3（停止与重启）：", True), ("需停止或更新程序时，双击安装目录下的「停止软件.bat」（或 stop.bat）。若端口 5890 已有旧实例运行，再次双击启动不会覆盖或重启后台服务。", False)], indent=False)
    note_box(doc, "请勿同时打开两个不同版本的安装目录实例；升级或替换配置文件后，务必先执行「停止软件.bat」再重新启动，以确保新代码与配置生效。", title="启停提示", kind="warn")

    doc.add_heading("2.2  首次激活", level=2)
    P(doc, "新安装的软件首次打开会进入「软件激活」页面。该页面自动显示根据本机硬件生成并锚定的「本机机器码」（重启或切换网络不会变化，更换主板或重装系统需重新签发）。")
    bullet(doc, "点击「复制机器码」，发送给软件供应商申请授权码（GT- 开头）或 license.dat 文件。", "1. 获取机器码：")
    bullet(doc, "将收到的完整授权码粘贴到输入框（勿漏前缀或夹带多余空格），点击「激活并进入软件」。", "2. 粘贴激活：")
    bullet(doc, "管理员后续如需续期或更换授权，可在登录后进入「管理 → 部署设置」重新粘贴授权码或上传 license.dat。", "3. 后续更新：")

    doc.add_heading("2.3  注册与登录", level=2)
    P(doc, "未拥有账号时，可在登录页点击「没有账号？注册新账号」，按提示填写数字账号、复杂密码（至少 8 位，含大小写字母、数字与特殊字符）、姓名及工作角色，提交后等待管理员审批通过。管理员代为注册的账号则直接生效。")
    add_image(doc, SHOT_DIR / "01_login.png", "图2-1  软件登录界面（显示版本号与注册入口）", max_width_cm=15.0, max_height_cm=9.4)
    note_box(doc, "普通用户账号默认与首次登录的浏览器绑定。更换电脑或换用其他浏览器时，请联系管理员在「用户管理」中点击「解绑设备」后再重新登录。管理员账号不受设备绑定限制。", title="设备绑定规则", kind="info")

    doc.add_heading("2.4  工作台与左侧导航菜单", level=2)
    P(doc, "登录成功后进入「首页（工作台）」，顶部展示欢迎信息与授权有效期，中间提供按角色筛选的快捷入口卡片，左侧为全局导航菜单。")
    add_image(doc, SHOT_DIR / "02_dashboard.png", "图2-2  软件工作台首页与左侧功能菜单", max_width_cm=15.4, max_height_cm=9.6)
    add_table(
        doc,
        ["菜单分组", "子菜单", "功能说明"],
        [
            ["首页", "首页", "工作台入口与许可有效期总览"],
            ["上传分析", "模块介绍 / 模型文件上传 / 批量排队测量", "单件 3D 测量与质检入库；多文件批量勾选算法排队测量"],
            ["工艺优化", "模块介绍 / 工艺参数优化", "从管件分析库加载记录，求解工艺路线并保存工艺设计"],
            ["普通抽", "模块介绍 / 普通抽计算 / 查找数据", "DC0121/24/25 模具参数计算、DXF+DWG 导出与历史查询"],
            ["TP抽", "模块介绍 / TP抽计算 / 查找数据", "DC0128 模具计算、3D 抽套模预览下载及 DXF+DWG 导出"],
            ["Taper", "模块介绍 / Taper计算 / 查找数据", "EC0120/21 锥度模具计算、DXF+DWG 导出与历史查询"],
            ["硬模成型", "模块介绍 / 加载数据 / 扩口 / 压扁 / 压弯 / 成型", "未加载工艺设计前，后四道工序呈灰色锁定；加载后生成 3 面光滑实体与反切模具"],
            ["管理（仅管理员）", "用户管理 / 注册用户 / 部署设置", "审批与设备解绑、代注册、机器码/授权码、局域网地址与 IP 白名单"],
            ["个人信息", "个人信息", "查看账户属性、工作角色、修改登录密码与退出登录"],
        ],
        col_widths=[3.2, 5.8, 7.0],
        title="表2-1  左侧导航菜单结构（V2.0.1.5.1225）",
    )

    doc.add_heading("2.5  个人信息", level=2)
    P(doc, "在「个人信息」页可核对当前账号、姓名、权限、工作角色、审批状态、浏览器绑定及有效期。展开「修改密码」填写旧密码与新密码并确认即可更新密码；作业结束后建议点击「退出登录」。")

    # ════════════════════════ 第 3 章 ════════════════════════
    doc.add_heading("3  操作前准备", level=1)
    P(doc, "正式开始测量与出图前，请结合当前作业需求备齐下列基础文件与信息：")
    add_table(
        doc,
        ["准备内容", "推荐格式", "数据来源", "用途"],
        [
            ["管件三维模型", ".stp / .step（优先）或 .stl", "设计部门导出", "测量中心线、周长与壁厚；硬模成型「成型」工序必须依赖原始 STEP"],
            ["管件工程图纸", "PDF / 纸质图", "设计部门", "核对壁厚分段 T1～T4、图纸总长 TL/TLM 及关键截面尺寸"],
            ["人工测量形线（可选）", ".xlsx", "现场或质检按软件模板整理", "当自动测量形线需人工替代时导入"],
            ["管件标准 DXF（可选）", ".dxf", "设计或工艺部门", "不经工艺设计库时的普通抽/TP/Taper 模具计算备用输入"],
            ["命名编号", "文本编号", "生产/工艺系统", "保存管件记录名称、车种号、管件号与设计名称"],
        ],
        col_widths=[3.6, 3.6, 3.6, 5.2],
        title="表3-1  操作前需准备的数据清单",
    )
    bullet(doc, "软件内部统一使用毫米（mm）作为几何与参数单位，不做英制/米制自动换算。上传前请确认 CAD 导出的模型单位为 mm。", "单位约定：")
    bullet(doc, "优先使用原始 STP/STEP 曲面模型，避免先转成低精度 STL 导致法向壁厚或成型曲面误差。若使用历史旧库记录且缺失原始内外轮廓，请重新上传原 STEP 分析并另存新设计。", "模型品质建议：")

    # ════════════════════════ 第 4 章 ════════════════════════
    doc.add_heading("4  测量算法与计算后端选型指南", level=1)
    P(doc, "新版软件将「如何切面测量（算法 A / B / C）」与「用什么算力切面（本地 OCP / 本地 GPU / 云端 GPU）」彻底解耦，工程师可在上传前自由组合搭配。")

    doc.add_heading("4.1  三种测量算法对比与选型", level=2)
    add_image(doc, DIAG_DIR / "fig_algorithms_abc.png", "图4-1  算法 A / B / C 切面方式对比示意图", max_width_cm=15.9, max_height_cm=8.8)
    add_table(
        doc,
        ["算法名称", "支持格式", "切面方式", "直管分离 / 端部外推", "适用场景与注意事项"],
        [
            ["算法 A：型线法向", "仅 STEP", "沿 xOy 外壁型线（下/上/自动较短）法向等距切面", "支持大径直管分离；纯实测不做端部外推", "需严格对齐 CAD 外壁型线站位时优先选用；可配合压弯链路二实现 1:1 站位对应"],
            ["算法 B：纯垂直 X（+X 向切片）", "STEP / STL", "沿固定 X 轴垂直切面（X=常数）", "不做直管分离；不做端部外推", "模型已摆正且两端面严格垂直 X 轴的对称/平直定位管件；端面不垂直将直接报错拦截"],
            ["算法 C：中心线法向", "STEP / STL", "沿截面形心连线（真中心线）法向切面", "支持大径直管分离；保留端部 C1/v1 外推", "通用默认推荐。兼容 STL 与弯曲复杂的 STEP 管件，可启用直线段预测量加速"],
        ],
        col_widths=[3.0, 1.9, 3.5, 3.4, 4.2],
        title="表4-1  三种测量算法特性对比",
    )

    doc.add_heading("4.2  算法 A 基准型线与大径端直管段分离", level=2)
    bullet(doc, "选择算法 A 后，界面显示「基准型线（算法 A）」三选一按钮：「自动较短」（默认，自动比较上下两条 xOy 外壁型线并取较短者作为站位基准）、「上型线 +Y」或「下型线 -Y」。当管件图纸明确以某一侧型线标注展开时，请手动指定对应侧。", "基准型线：")
    bullet(doc, "算法 A 与算法 C 均提供「智能识别并分离大径端直管段」复选框。勾选后系统自动识别大径端等截面直管段并在测量与后续下游成型（扩口/压扁/压弯）中记录扣减长度；算法 B 不做直管段切分。", "大径端直管段分离：")

    doc.add_heading("4.3  三种计算后端与安全降级机制", level=2)
    P(doc, "「计算后端」切换栏仅对 STP/STEP 生效，在「模型文件上传」中默认折叠为单行摘要条（点击「切换 / 详情」展开），在「批量排队测量」中直接展开显示。切换后免重启即时生效，且对算法 A/B/C 全部有效。")
    add_image(doc, DIAG_DIR / "fig_compute_backends.png", "图4-2  三种计算后端架构与安全降级机制", max_width_cm=15.8, max_height_cm=8.5)
    add_table(
        doc,
        ["计算后端", "就绪判断与环境要求", "异常回退策略", "适用建议"],
        [
            ["本地 OCP (CPU)", "软件内置多进程 OpenCASCADE，开箱即用", "作为最终兜底引擎", "无独立显卡、需离线作业或追求基准复核时使用"],
            ["本地 GPU (CUDA)", "需 NVIDIA sm_75+ 显卡及 ≥560 驱动；安装包已自带 5 份 DLL，免装 CUDA/VS", "初始化或单站异常时仅回退本地 OCP，绝不自动切换云端", "配备 RTX 3060 等独显的工作站首选，速度大幅提升且全程离线"],
            ["云端 GPU", "需连通配置好的远端 GPU 服务（v1.1.0，支持 A/B/C）", "离线或请求失败时仅回退本地 OCP", "本机无独显但位于企业内网/可访问云端 GPU 服务器时使用"],
        ],
        col_widths=[2.7, 4.9, 4.3, 4.1],
        title="表4-2  计算后端切换与回退策略",
    )

    # ════════════════════════ 第 5 章 ════════════════════════
    doc.add_heading("5  各功能模块操作说明", level=1)

    # ── 5.1 模型文件上传 ──
    doc.add_heading("5.1  上传分析：模型文件上传（单件精测）", level=2)
    P(doc, "入口：「上传分析 → 模型文件上传」。本页采用左侧参数/结果栏 + 右侧 4 步引导工作台（1 模型测量 → 2 壁厚与长度 → 3 关键截面 → 4 形线质检），适合新管件首次精测及历史记录人工复核。")
    add_image(doc, SHOT_DIR / "03_model_upload.png", "图5-1  模型文件上传页面（已展开左侧「计算后端」切换栏）", max_width_cm=15.9, max_height_cm=9.8)

    doc.add_heading("5.1.1  上传模型、选择算法与高级参数", level=3)
    mixed(doc, [("步骤 1：", True), ("在左侧顶部选择「上传文件」或「数据库加载」。新模型选「上传文件」，拖拽或点击选择 .stp / .step / .stl 文件。", False)], indent=False)
    mixed(doc, [("步骤 2：", True), ("选择测量算法（A 型线法向 / B 纯垂直 X / C 中心线法向）。若选 A 算法，按需要选择基准型线（自动较短 / 上型线 +Y / 下型线 -Y）；A/C 算法可按需勾选「智能识别并分离大径端直管段」。", False)], indent=False)
    mixed(doc, [("步骤 3：", True), ("展开「计算后端」切换栏，确认当前选用的引擎状态为「就绪」或「在线」，需要时可点击「刷新检测」。", False)], indent=False)
    mixed(doc, [("步骤 4：", True), ("如需微调采样精度，展开「高级测量参数」：", False)], indent=False)
    add_table(
        doc,
        ["参数", "说明", "默认值", "适用范围"],
        [
            ["采样间隔 (mm)", "沿路径取截面的步距（0.5～5 mm）", "1.0 mm", "A / B / C"],
            ["起点舍弃 (mm)", "从大周长端起舍弃的端部长度，留空自动识别", "自动识别", "主要配合算法 C 外推"],
            ["终点舍弃 (mm)", "从另一端起舍弃的端部长度，留空自动识别", "自动识别", "主要配合算法 C 外推"],
            ["直线段预测量（实验）", "仅 1 mm 步距生效：在判定站实测后对通过判据的等截面区间做恒定/线性填充并标注非实测，可显著减少切割数", "关闭", "高级调优实验项"],
        ],
        col_widths=[3.6, 7.2, 2.2, 3.0],
        title="表5-1  高级测量参数说明",
    )
    mixed(doc, [("步骤 5：", True), ("点击底部吸底按钮「开始测量」（或 3D 视口引导卡中的「开始测量」）。测量期间请保持页面打开，完成后自动进入结果视图并渲染 3D 模型、中心线、截面曲线和统计卡片。", False)], indent=False)

    doc.add_heading("5.1.2  3D 视图检查与异常报警复核", level=3)
    bullet(doc, "3D 预览顶部外置工具栏提供网格/中心线/截面(25 mm)显隐开关、透明度滑块、快捷视角预设、「放大视口」与「收起 3D」。", "视角操作：")
    bullet(doc, "若系统检测到异常截面或测量告警，左侧顶部会显示红色「异常报警」横幅并将结果标记为「需复核」。请展开截面表查看来源列（实测 / 外推 / 插值 / 填充 / 需复核），核实无误后再继续下游步骤。", "报警复核：")
    bullet(doc, "在「数据库加载」模式下支持按名称搜索、6 种排序、重命名与删除（不可撤销）。", "历史管理：")

    doc.add_heading("5.1.3  壁厚分段确认、长度校验与修正", level=3)
    mixed(doc, [("1. 壁厚分段与磨削余量：", True), ("按工程图纸选择壁厚段数（1～4 段），核对并填入各段壁厚 T1～T4 与对应长度 TL1～TL4、过渡段 TLM1～TLM3（图纸总长由系统自动求和）。保存时如填写了磨削余量，大于 0 的壁厚段会叠加余量、周长增加 2π×余量（内径不变）。", False)], indent=False)
    mixed(doc, [("2. 长度校验：", True), ("点击「确认壁厚并校验长度」，系统对比图纸总长与 STP 形线弧长并输出差异与状态（一致 / STP过长 / STP不足 / 待确认截短方向）。若两端直径差 ≤0.50 mm，请人工指定小径端位置。", False)], indent=False)
    mixed(doc, [("3. 按分配修正形线：", True), ("出现长度差异时填写「小径端修正」（正数补长、负数截短），系统按长度守恒自动计算「大径端修正」，点击「按分配修正形线」生成工艺用形线拷贝（不篡改原始 3D 截面几何）。", False)], indent=False)

    doc.add_heading("5.1.4  关键截面校验、形线质检与保存管件", level=3)
    bullet(doc, "长度校验通过后，填入图纸关键截面长度、宽度及可选预计位置，点击「查找可能位置」（容差 ±1 mm，长宽可对调），确认候选段后点击「保存校验记录」。", "关键截面校验：")
    bullet(doc, "系统检查外径是否沿轴向单调不增。若提示局部异常，可预览橙色建议平滑曲线并选择「应用建议平滑」或「保留原始数据」；也可点击「下载 XLSX 模板」按 centerline_mm 与 outer_circumference_mm 两列导入人工测量形线。", "形线质量检查：")
    bullet(doc, "单调性通过后逐段确认或取消候选直管段（其总和记为 L4），再点击「采用自动读取形线」或「采用人工测量形线」。", "确认 L4 与形线来源：")
    bullet(doc, "填写记录名称（建议与图号一致），点击「保存到数据库」，即可供工艺优化模块加载。", "保存管件：")

    # ── 5.2 批量排队测量 ──
    doc.add_heading("5.2  上传分析：批量排队测量", level=2)
    P(doc, "入口：「上传分析 → 批量排队测量」。用于一次导入多个 .stp / .step / .stl 管件，按件独立勾选 A/B/C 算法（同一管件可同时勾选多种算法进行对照测量），后台按并发路数排队自动入库并保留原始 STEP 文件。")
    add_image(doc, SHOT_DIR / "04_batch_upload.png", "图5-2  批量排队测量页面（支持多选算法与直管段分离）", max_width_cm=15.9, max_height_cm=9.8)
    mixed(doc, [("操作步骤：", True), ("① 确认顶部「计算后端」选择无误 → ② 拖拽或点击添加多个模型文件 → ③ 可用快捷栏「全选 A/B/C」「一键直管段分离」「A 算法参考线」批量设置，也可逐行微调 → ④ 点击「开始排队测量」→ ⑤ 在下方队列实时查看进度、状态标签与报警摘要，完成后直接进入工艺优化加载或点击查看/复核。", False)], indent=False)
    note_box(doc, "批量任务完成后，若某条记录标记「含报警需复核」，请务必回到「模型文件上传 → 数据库加载」查看报警详情并完成人工复核后再投入正式模具出图。", title="质检提醒", kind="warn")

    # ── 5.3 工艺参数优化 ──
    doc.add_heading("5.3  工艺优化：工艺参数优化", level=2)
    P(doc, "入口：「工艺优化 → 工艺参数优化」。从管件分析库加载记录，自动推荐或手动选定工艺路线，求解素材尺寸与各工步长度，确认后保存为工艺设计供模具设计与硬模成型共用。")
    add_image(doc, SHOT_DIR / "05_optimization.png", "图5-3  工艺参数优化页面（从数据库加载分析结果）", max_width_cm=15.9, max_height_cm=9.8)

    doc.add_heading("5.3.1  加载记录与选择工艺路线", level=3)
    mixed(doc, [("步骤 1：", True), ("在列表搜索并选中一条已分析的管件记录，点击「加载」。加载后系统自动显示形线长度、外径变化率与推荐路线。", False)], indent=False)
    mixed(doc, [("步骤 2：", True), ("在「GA 遗传算法」「暴力枚举」或「自由组合」中选定路线。常用路线见下表：", False)], indent=False)
    add_table(
        doc,
        ["工艺路线", "求解方式", "界面适用条件提示"],
        [
            ["Taper+TP抽+扩口", "GA 遗传算法", "形线长度 ≥ 300 mm（次选）"],
            ["普通抽+TP抽+Taper+扩口", "GA 遗传算法", "通用兜底方案"],
            ["仅TP抽 / 普通抽+TP抽", "暴力枚举", "形线 < 150 mm，变化率 < 30%"],
            ["仅扩口", "直接赋值", "形线 < 150 mm，变化率 < 30%（D0=D3，T0 取最大壁厚，L1=LL−L4）"],
            ["普通抽+扩口", "暴力枚举", "形线 < 150 mm，变化率 ≥ 30%"],
            ["TP抽+扩口", "暴力枚举", "150 mm ≤ 形线 < 300 mm"],
            ["普通抽+Taper+扩口", "暴力枚举", "形线长度 ≥ 300 mm（优先）"],
            ["普通抽+Taper", "暴力枚举", "特殊定制"],
        ],
        col_widths=[5.2, 3.0, 7.8],
        title="表5-2  工艺路线与求解方式",
    )

    doc.add_heading("5.3.2  优化参数、权重调节与运行", level=3)
    bullet(doc, "可独立设置外径 (D)、壁厚 (T)、长度 (L) 结果的小数位数（0～3 位）。", "参数精度控制：")
    bullet(doc, "默认 1.3，修改后须点击旁边的「确认」按钮才会生效并传给本次及后续的优化与重算。", "加工余量：")
    bullet(doc, "点击锁图标可锁定某子目标权重，拖动或输入其余项时未锁定项按比例联动并维持总和不变。", "优化目标权重：")
    bullet(doc, "GA 路线可调「因封口添加长度1」「因taper添加长度2」（默认 10 mm）；部分枚举路线可调「扩口段补偿长度3」（默认 0 mm）。", "素材长度控制：")
    P(doc, "点击「开始优化工艺参数」等待进度条走完。GA 可行阈值 0.74，暴力枚举 1.00；若未满足阈值，可查看警告提示或点击补充方案按钮重新尝试。")

    doc.add_heading("5.3.3  结果核对、改参重算与保存设计", level=3)
    bullet(doc, "可在方案下拉框切换候选方案，查看工艺优化度、截面积变化率（理想约 20%～50%）、延伸率及适应度曲线；如需微调，点击「编辑参数」修改允许项（如 D0/T0/D2）后点击「应用更改」即可秒级重算。", "改参重算：")
    bullet(doc, "在「普通抽预留壁厚数据修改表」可直接微调修改后壁厚，并按需开启「修改后壁厚截面积变化率验算」开关；下方「总参数表（All_data）」所有项均可编辑，保存时以此表最终值为准，并实时绘制「修改后壁厚曲线」。", "壁厚与总参数表：")
    bullet(doc, "填写车种号、管件号、设计名称，按需切换「是否将 Taper 段壁厚处理成过渡段」，点击「保存设计到工艺设计数据库」。", "保存工艺设计：")
    note_box(doc, "工艺优化模块本身只计算并保存参数到 pp_design.db，不直接输出 DXF/DWG 图纸。真正生成 DXF + DWG 双套模具图纸的操作位于第 5.4～5.6 节的三大模具设计模块。", title="图纸导出位置说明", kind="info")

    # ── 5.4 普通抽 ──
    doc.add_heading("5.4  模具设计：普通抽模具计算（DXF + DWG 双套出图）", level=2)
    P(doc, "入口：「普通抽 → 普通抽计算」。支持从工艺设计库直载（优先，过滤含「普通抽」的设计），亦保留上传标准 DXF 文件作为备用路径。")
    add_image(doc, SHOT_DIR / "06_normal_calc.png", "图5-4  普通抽模具参数计算界面", max_width_cm=15.9, max_height_cm=9.4)
    mixed(doc, [("操作步骤：", True), ("① 选择数据来源并加载管件 → ② 选择机台类型（DC0124 / DC0121 / DC0125）、按需开启「额外壁厚」（仅有效壁厚超过 2 段时可用，开启后增加成型模/成型芯轴/成型退料模）并勾选模具清单 → ③ 点击「计算」→ ④ 在各模具页签核对或微调参数 → ⑤ 点击「保存到模具数据库」或「导出ZIP」。", False)], indent=False)
    note_box(doc, "一键双套出图：点击「导出ZIP」后下载 mold_export.zip，ZIP 根目录全部平铺包含同名 .dxf 与 .dwg（固定 ACAD2013 / AC1027，适配中望 CAD 全系）以及「模具参数汇总.xlsx」。顶部消息栏会提示“已包含 X 份 DXF 与 X 份 DWG 图纸”；若目标机转换引擎异常，系统自动软降级为仅导出 DXF + Excel 并弹窗警告原因，不阻断出图。", title="DXF + DWG 双套导出说明", kind="info")
    P(doc, "历史记录可在「普通抽 → 查找数据」中按机台与模具类型查询并导出 CSV。")

    # ── 5.5 TP抽 ──
    doc.add_heading("5.5  模具设计：TP 抽模具计算（DXF + DWG + 3D 套模）", level=2)
    P(doc, "入口：「TP抽 → TP抽计算」。固定机台 DC0128，支持从工艺设计库（含「TP抽」）自动生成型线，或通过「DXF + STL」备用路径提取型线。")
    add_image(doc, SHOT_DIR / "07_tp_calc.png", "图5-5  TP 抽模具参数计算界面", max_width_cm=15.9, max_height_cm=9.4)
    bullet(doc, "核对 TP 抽起止站位、TP 段长度 T_L、大端直径与小端直径。若提示直径超出型线范围或段长不一致，应停下检查工艺设计记录。", "1. 型线核对：")
    bullet(doc, "设置干涉长度（默认 50 mm）并勾选模具清单（裁剪夹模1/2、抽管退料模、抽管芯轴、抽套模），点击「计算」。", "2. 模具计算：")
    bullet(doc, "在「3D套模预览」点击「生成套模」，可旋转检查外形并下载 TPDrawMold.step / .stl（注意：当前旋转体模体外径 95 mm，型腔任意位置直径须小于 95 mm）。", "3. 3D 抽套模：")
    bullet(doc, "点击「导出ZIP」下载 tp_mold_export.zip，根目录平铺包含同名 .dxf + .dwg（ACAD2013）+ 模具参数汇总.xlsx + line_points.csv。", "4. 双套出图：")

    # ── 5.6 Taper ──
    doc.add_heading("5.6  模具设计：Taper 模具计算（DXF + DWG 双套出图）", level=2)
    P(doc, "入口：「Taper → Taper计算」。支持 EC0120（Taper模两瓣、定位杆、夹模、后定位模、内定位模、拉杆模）和 EC0121（Taper模四瓣、定位杆、夹模）两类机台；当参数 TL > 480 mm 时界面会提示改选 EC0121。")
    add_image(doc, SHOT_DIR / "08_taper_calc.png", "图5-6  Taper 锥度模具参数计算界面", max_width_cm=15.9, max_height_cm=9.4)
    P(doc, "加载含「Taper」的工艺设计（或 DXF + STL 提取型线）后点击「计算」，核对各模具页签参数，点击「保存到模具数据库」或「导出ZIP」（下载 taper_mold_export.zip，根目录平铺同名 .dxf + .dwg [ACAD2013] + 模具参数汇总.xlsx）。")

    # ── 5.7 硬模成型 ──
    doc.add_heading("5.7  硬模成型（RFM：扩口 / 压扁 / 压弯 / 成型）", level=2)
    P(doc, "硬模成型模块下所有工序均统一对齐至标准 X 轴坐标系（小径端原点 O、大径端 +X、关于 xOy 面对称），并原生直出无分型线的 3 面连续光滑闭合实体（2 个端面 + 1 张完整侧壁）。进入四道工序前，须先在「加载数据」页面加载一份工艺设计（成型工序也支持直接上传/覆盖源 STEP）。")
    add_image(doc, SHOT_DIR / "09_rfm_load.png", "图5-7  硬模成型——从工艺设计数据库加载数据", max_width_cm=15.9, max_height_cm=9.4)

    doc.add_heading("5.7.1  扩口（Belling）", level=3)
    add_table(
        doc,
        ["参数", "说明与行为", "典型取值/默认值"],
        [
            ["扩口段长度 (mm)", "从大端算起的扩口成形长度", "默认取 L1（不超过中心线长）"],
            ["剔除大径端直管段", "开关；开启后扩口芯轴与型腔均自动剔除大端直管段并扣减对应长度", "建议按工艺开启"],
            ["小端延伸至与腔体等长", "开关；开启后芯轴小端按直圆柱自然平滑拉伸至与扩口腔体等长（不缩径，交界处约 4 mm 光滑圆角过渡）", "按需开启"],
            ["腔体后额外余量 / 芯轴延长余量 (mm)", "开启等长延伸时为腔体后额外余量，否则为芯轴延长余量（0～100 mm）", "默认 0 mm"],
            ["芯轴壁厚来源 / 壁厚 (mm)", "可选「沿用前序数据表」或「指定统一壁厚」（0.5～20 mm）", "默认沿用数据表"],
        ],
        col_widths=[4.4, 8.2, 3.4],
        title="表5-3  扩口工序核心参数",
    )
    P(doc, "点击「生成芯轴与型腔」后，可分别预览并下载 3 面精确回转扩口芯轴 STEP 与 3 面光滑回转扩口型腔 STEP。")

    doc.add_heading("5.7.2  压扁（Flattening）", level=3)
    add_table(
        doc,
        ["参数", "说明与行为", "范围 / 默认"],
        [
            ["剔除大径端直管段", "自动扣减识别到的大端直管段长度并更新有效总长", "开关"],
            ["压扁段长度 / 过渡段长度 / 整管长度 (mm)", "压扁段从大径端（+X 端）向小径端计算；整管长度留空则用有效测量长", "按图纸填写"],
            ["外径周长增量 ΔP (mm)", "全管所有站位统一增加 ΔP，压扁段、过渡段与圆管段共享增容后周长", "1.0～8.0 mm，默认 2.0"],
            ["最大截面自动锁定与扁度 K", "系统依据最大截面原始 ΔY/ΔZ 自动锁定长轴 A0 与压板方向；调整扁度 K 仅改变短轴 B（不要求保周长），可一键「恢复默认 K」", "步长 0.05"],
            ["截面数量（轴向）", "生成用轴向放样站位数", "50～500"],
        ],
        col_widths=[4.6, 8.0, 3.4],
        title="表5-4  压扁工序核心参数",
    )

    doc.add_heading("5.7.3  压弯（Bending）", level=3)
    add_table(
        doc,
        ["参数", "说明与行为"],
        [
            ["压弯基准链路", "链路一：中心线基准（默认，沿真中心线/拟合中心线扫掠）；链路二：型线基准（外壁相切贴靠，可选沿用算法 A 基准 / 下型线 -Y / 上型线 +Y，导出文件名附「_型线基准_上/下」便于对比）"],
            ["弯度调整 (%)", "整数 0%～120% 等弧长曲率缩放：0% 为水平直管（链路二基准侧外壁为水平直线），100% 为实测弯度，101%～120% 更弯曲；支持一键恢复 100%"],
            ["剔除大径端直管段", "开启后自动剔除大端直管段并扣减有效总长"],
            ["自动截断后段反弯", "开启「四线保凸/保凹光滑约束」时默认关闭截断以保留全长；若确需物理截去后段反弯折返可手动开启"],
            ["四线保凸/保凹光滑约束", "默认开启：联合约束上型线、下型线、中心线与 Y 向 0° 等斜度曲线全程光滑连续（消除拐点与大端下钩）；链路一自动同源继承扩口外径母线沿拟合中心线压弯"],
            ["先执行压扁工序", "开启后继承压扁段长度、过渡段、外径周长增量 ΔP、扁度 K 与锁定长轴/压板方向，输出压扁后再压弯的 3 面连续光滑实体"],
        ],
        col_widths=[4.2, 11.8],
        title="表5-5  压弯工序核心参数",
    )

    doc.add_heading("5.7.4  成型（Shaping）与反切实体模具", level=3)
    bullet(doc, "成型工序直接基于关联的原始 STEP 外壁与内腔同步生成「3 面连续外径型腔（无分型线）」和「3 面整面成型芯轴」。若当前工艺设计未关联原始 STEP 或源件为 STL，可在页面顶部直接上传/覆盖 .stp / .step 文件。", "成型（Shaping）：")
    bullet(doc, "扩口、压扁、压弯、成型四道工序底部均提供「生成反切实体模具」开关（默认关闭）。开启后可用外径腔体反切长方体模坯：支持「自动推荐外形尺寸」+ 单侧余量（默认 15 mm，范围 1～500 mm），也可关闭自动推荐手动指定 XYZ 尺寸（每侧至少留 1 mm）。预览支持「剖开查看内部」（仅影响显示，下载的 STEP 始终为完整模坯）。", "反切实体模具：")
    note_box(doc, "当前反切输出为带封闭型腔的整体模坯，尚未自动分模，不含定位销、紧固孔、排气或回弹补偿。每次修改参数后，必须点击「重新生成」再保存或下载 STEP。", title="范围说明", kind="warn")

    # ── 5.8 管理功能 ──
    doc.add_heading("5.8  管理功能（仅管理员）", level=2)
    P(doc, "仅 admin 账号登录后可见，包括：用户管理（审批待通过申请、拒绝、解绑设备、编辑角色/有效期、删除）、注册用户（管理员代注册直接通过）及部署设置。")
    add_image(doc, SHOT_DIR / "10_deployment.png", "图5-8  管理员「部署设置」页面（机器码、授权、内网地址与 IP 白名单）", max_width_cm=15.9, max_height_cm=9.8)
    bullet(doc, "本机机器码支持一键复制并显示稳定锚定状态；可在此粘贴 GT- 授权码或上传 license.dat 更新授权。", "授权管理：")
    bullet(doc, "展示当前端口（默认 5890，可在安装目录 .env 中修改 APP_PORT 后重启生效）、本机地址与局域网访问地址。", "内网访问：")
    bullet(doc, "支持开关 IP 白名单并维护允许访问的 CIDR 网段（多个网段用英文逗号分隔），修改后点击「保存网络配置」。", "安全控制：")

    # ════════════════════════ 第 6 章 ════════════════════════
    doc.add_heading("6  结果保存与导出清单", level=1)
    add_table(
        doc,
        ["模块与操作", "输出内容", "文件格式 / 存放位置", "用途"],
        [
            ["模型文件上传 → 保存到数据库", "截面曲线、壁厚分段、长度校验、关键截面与形线来源", "tube_analysis.db", "供工艺优化加载"],
            ["批量排队测量 → 自动入库", "多件/多算法测量记录（保留源 STEP）", "tube_analysis.db", "批量入库与对照复核"],
            ["工艺参数优化 → 保存设计", "工艺路线、All_data 总参数、修改后壁厚曲线", "pp_design.db", "模具计算与硬模成型共用"],
            ["普通抽 → 导出ZIP", "同名 DXF + DWG（ACAD2013）+ 模具参数汇总.xlsx", "mold_export.zip（根目录平铺）", "中望 CAD 看图与加工交接"],
            ["TP抽 → 导出ZIP", "同名 DXF + DWG（ACAD2013）+ 模具参数汇总.xlsx + line_points.csv", "tp_mold_export.zip（根目录平铺）", "模具图纸与型线坐标交付"],
            ["TP抽 → 下载 STEP / STL", "DC0128 抽套模 3D 旋转体模型", "TPDrawMold.step / .stl", "导入 CAD"],
            ["Taper → 导出ZIP", "同名 DXF + DWG（ACAD2013）+ 模具参数汇总.xlsx", "taper_mold_export.zip（根目录平铺）", "中望 CAD 看图与加工交接"],
            ["硬模成型各工序 → 下载 STEP", "芯轴 / 型腔 / 压扁 / 压弯 / 成型 / 反切模坯（3 面光滑实体）", ".step", "导入 CAD 进行后续结构设计"],
            ["各模具模块 → 查找数据", "已保存的历史模具参数明细表", "UTF-8 CSV", "存档与统计核对"],
        ],
        col_widths=[4.4, 5.2, 3.4, 3.0],
        title="表6-1  全系统可保存与导出结果汇总",
    )

    # ════════════════════════ 第 7 章 ════════════════════════
    doc.add_heading("7  常见问题排查", level=1)

    def qa(title, cause, handle):
        doc.add_heading(title, level=3)
        mixed(doc, [("可能原因：", True), (cause, False)], indent=False, space_after=1.5, size=9.6)
        mixed(doc, [("处理方法：", True), (handle, False)], indent=False, space_after=5.5, size=9.6)

    qa("7.1  双击启动后仍提示旧界面或新功能没生效",
       "后台端口 5890 仍有旧进程运行，重复启动会跳过重启。",
       "先运行安装目录中的「停止软件.bat」，确认无残留 pythonw.exe 后再重新启动，并在浏览器按 Ctrl+F5 强制刷新。")
    qa("7.2  打开软件一直停在激活页",
       "本机尚未授权、license.dat 过期，或更换主板/重装系统导致机器码变化。",
       "复制机器码联系供应商重新签发授权码；在激活页粘贴完整授权码（含 GT- 前缀）并点击激活。")
    qa("7.3  普通用户登录提示“已绑定其他浏览器”",
       "账号首次登录后已与原浏览器绑定。",
       "联系管理员进入「管理 → 用户管理」，找到该账号点击「解绑设备」，再在新浏览器重新登录。")
    qa("7.4  左侧看不到某些模块菜单",
       "当前账号工作角色未包含对应权限。",
       "在「个人信息」核对工作角色；需跨模块操作时请联系管理员将其调整为 ALL。")
    qa("7.5  算法 B 测量报错或拒绝执行",
       "算法 B 严格按固定 +X 轴垂直切面（X=常数），要求管件两端面垂直于 X 轴。",
       "若模型倾斜或弯曲且端面不垂直 X 轴，请改选算法 A（仅 STEP）或算法 C（STEP/STL 通用）。")
    qa("7.6  切换「本地 GPU」显示不可用",
       "电脑无 NVIDIA 独立显卡、显卡算力低于 sm_75，或驱动版本低于 560。",
       "升级 NVIDIA 官方驱动至 ≥560 后点击「刷新检测」；若无独显可直接切回「本地 OCP (CPU)」或配置「云端 GPU」。无需安装 CUDA Toolkit。")
    qa("7.7  「云端 GPU」显示离线",
       "网络无法访问远端 GPU 服务器、服务未启动，或 config.json 中地址/密钥不正确。",
       "测量会自动安全回退到本地 OCP (CPU)，不耽误日常使用；如需恢复云端加速请联系管理员检查 GPU 服务与插件配置。")
    qa("7.8  导出 ZIP 里没有 DWG 文件或弹窗提示降级",
       "转换器缺失、被防火墙/杀软拦截或转换超时。",
       "确认安装目录下存在 tools\\oda\\ODAFileConverter.exe；若在旧版机器使用，可重启服务再试或联系管理员确认 ODA 目录未被误删。软降级下 DXF 与 Excel 仍正常可用。")
    qa("7.9  客户用中望 CAD 打开 DWG 提示异常",
       "使用了过旧版 CAD 或文件下载不完整。",
       "本软件导出的 DWG 为 ACAD2013（AC1027）格式，中望 CAD 2014～2026 全系兼容。若打开失败，先确认 ZIP 解压完整，再用同包同名 .dxf 对照打开排查。")
    qa("7.10  批量排队测量提示“含报警需复核”",
       "部分管件存在缺测、畸形截面或端部外推异常。",
       "在「模型文件上传 → 数据库加载」打开该记录，查看红色报警原因与截面表「来源」列，必要时切换算法或调整采样参数重测。")
    qa("7.11  无法保存管件",
       "尚未完成形线质量检查中的形线来源确认，或记录名称为空。",
       "先完成长度校验与直管段确认，点击「采用自动读取形线」或「采用人工测量形线」，再填写名称保存。")
    qa("7.12  加工余量改了但优化结果没变化",
       "修改加工余量输入框后未点击「确认」按钮。",
       "点击加工余量旁的「确认」，看到“当前已确认：X”更新后再点击开始优化或重算。")
    qa("7.13  模具计算页面下拉框找不到刚保存的工艺设计",
       "各模具页面按工艺路线关键字过滤（如普通抽只列出含「普通抽」的记录）。",
       "返回工艺优化确认该设计已保存且路线包含对应工步；或改用 DXF 备用入口。")
    qa("7.14  TP 抽套模生成失败提示直径超限",
       "型腔局部直径超出当前固定套模外径模板上限（95 mm）。",
       "核对 T_D、D 与 T_L 数值及站位；更大规格管件需联系供应商定制外形模板。")
    qa("7.15  硬模成型「扩口 / 压扁 / 压弯 / 成型」菜单是灰色的",
       "尚未加载工艺设计会话。",
       "先进入「硬模成型 → 加载数据」点击某条记录的「加载」。成型工序亦可在其页面内直接上传源 STEP。")
    qa("7.16  压弯后段出现反弯或大端下钩提示",
       "实测中心线在后段存在反弯折返或局部曲率拐点。",
       "保持「四线保凸/保凹光滑约束」默认开启，并查看提示中的最大回折角与拟合修正量；必要时可手动开启「自动截断后段反弯」或对比链路二结果。")
    qa("7.17  修改硬模参数后下载的 STEP 仍是旧模型",
       "修改参数后未点击「重新生成」。",
       "看到黄色提示“参数已修改，请重新生成后再保存或下载”时，必须先重新生成再下载。")
    qa("7.18  局域网内其他电脑打不开软件地址",
       "Windows 防火墙拦住了 5890 端口，或管理员启用了 IP 白名单未放行对应网段。",
       "放行本机 TCP 5890 端口，并让管理员在「管理 → 部署设置」核对局域网访问地址及允许访问的 CIDR 网段。")

    # ════════════════════════ 附录 ════════════════════════
    doc.add_heading("附录 A  三类数据来源对照", level=1)
    add_table(
        doc,
        ["数据类别", "界面特征", "典型示例"],
        [
            ["用户输入数据", "输入框、下拉框、开关（须结合图纸或工艺决策）", "T1～T4、TL1、算法选择、基准型线、加工余量、扁度 K、弯度 %、机台类型"],
            ["软件自动读取数据", "从模型文件或上游数据库读取（只读展示）", "3D 中心线坐标、截面周长与壁厚、工艺设计 L1/D1/D2/D3/L4、机器码"],
            ["软件计算产出数据", "点击测量/优化/计算/生成后产出，支持核对微调", "推荐壁厚分段、All_data 总参数、DXF+DWG 双套图纸、3 面光滑实体 STEP"],
        ],
        col_widths=[3.4, 5.4, 7.2],
        title="表A-1  三类数据来源对照表",
    )

    doc.add_heading("附录 B  单件全流程作业核对清单", level=1)
    add_table(
        doc,
        ["序号", "核对项", "通过标准"],
        [
            ["1", "服务启动与授权有效", "首页正常显示许可有效期，且为最新版本 V2.0.1.5.1225"],
            ["2", "模型算法与引擎选型正确", "按格式/几何选定 A/B/C；确认本地 GPU 或 OCP 就绪"],
            ["3", "测量完成且无未处理报警", "3D 中心线连续、无红灯「需复核」或已完成人工确认"],
            ["4", "壁厚分段与图纸总长一致", "长度校验为一致 / 已截短 / 已补长，L4 已确认"],
            ["5", "形线来源已确认并保存管件", "已点选自动或人工形线，管件库可搜索到该记录"],
            ["6", "工艺参数优化已保存", "All_data 合理、加工余量已确认，工艺设计库可查"],
            ["7", "模具双套图纸已校验", "导出 ZIP 根目录同时包含同名 .dxf 与 .dwg；中望 CAD 打开正常"],
            ["8", "硬模实体已重新生成", "无“参数已修改请重新生成”提示，STEP 可在 CAD 正常打开"],
        ],
        col_widths=[1.6, 5.2, 9.2],
        title="表B-1  单件完整作业核对清单",
    )

    doc.add_heading("附录 C  常用名词与参数速查", level=1)
    add_table(
        doc,
        ["名词 / 代号", "含义说明"],
        [
            ["算法 A / B / C", "A：沿 xOy 外壁型线法向切面（仅 STEP）；B：沿固定 +X 轴垂直切面；C：沿截面形心连线（真中心线）法向切面"],
            ["ACAD2013（AC1027）", "软件导出 DWG 的默认文件版本，兼顾中望 CAD 2014～2026 及 AutoCAD 主流版本"],
            ["ODA File Converter", "内置于 tools\\oda\\ 的 DXF→DWG 批量转换工具，客户端免另行安装"],
            ["D0 / T0 / L0", "优化后的素材外径、素材壁厚、素材下料长度"],
            ["D1 / D2 / D3 / Dn", "扩口大径 / TP 抽小径（Taper 大径）/ 直线段直径 / 普通抽外径"],
            ["L1 / L2 / L3 / L4 / Ln", "扩口后保留长 / TP 抽长 / Taper 长 / 确认直管段长 / 普通抽长"],
            ["ΔP / K（压扁）", "ΔP：全管统一外径周长增量（默认 2.0 mm）；K：固定最大截面长轴后的扁度（仅调短轴）"],
            ["四线保凸/保凹光滑约束", "压弯时联合约束上/下型线、中心线与 Y 向 0° 等斜度曲线保持全程光滑连续，消除拐点与大端下钩"],
            ["反切实体模具", "用外径实心腔体与长方体模坯做布尔差集，生成带封闭型腔的整体模坯 STEP"],
        ],
        col_widths=[4.2, 11.8],
        title="表C-1  常用名词与参数速查表",
    )

    P(doc, "", indent=False, space_after=8)
    P(
        doc,
        f"—— 全文结束（{APP} V{VER} · {DATE}）——",
        indent=False,
        center=True,
        size=9.5,
        color=STEEL,
    )

    OUT.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(OUT))
    print(f"Wrote {OUT} ({OUT.stat().st_size / 1024:.1f} KB)")


if __name__ == "__main__":
    build()
