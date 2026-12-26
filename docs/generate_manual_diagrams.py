# -*- coding: utf-8 -*-
"""生成《自行车抽管软件操作说明书》所需的高清中文流程图与架构示意图（300 DPI）。"""
from __future__ import annotations

from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch, Polygon, Circle, Rectangle
import numpy as np

# 中文字体配置（Windows 优先 Microsoft YaHei，回退 SimHei）
plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "DejaVu Sans"]
plt.rcParams["axes.unicode_minus"] = False

OUT_DIR = Path(__file__).resolve().parent / "manual_assets" / "diagrams"
OUT_DIR.mkdir(parents=True, exist_ok=True)

NAVY = "#1F3A5F"
BLUE = "#2B6CB0"
BLUE_LT = "#EBF4FF"
GREEN = "#2F855A"
GREEN_LT = "#E6F4EC"
AMBER = "#C05621"
AMBER_LT = "#FFF4E6"
STEEL = "#4A5568"
GRAY_BG = "#F7FAFC"
BORDER = "#CBD5E0"
TEXT = "#1A202C"
RED = "#C53030"
RED_LT = "#FFF5F5"


def _box(ax, x, y, w, h, title, body="", fc="#FFFFFF", ec=NAVY, lw=1.4,
         title_color=NAVY, title_size=10.5, body_size=8.3, radius=0.14, body_color=STEEL,
         title_y_ratio=None, align="center"):
    patch = FancyBboxPatch(
        (x, y), w, h,
        boxstyle=f"round,pad=0.02,rounding_size={radius}",
        facecolor=fc, edgecolor=ec, linewidth=lw, zorder=3,
    )
    ax.add_patch(patch)
    cx = x + w / 2 if align == "center" else x + 0.18
    ha = "center" if align == "center" else "left"
    if body:
        ty = y + h * (title_y_ratio if title_y_ratio is not None else 0.72)
        by = y + h * 0.33
        ax.text(cx, ty, title, ha=ha, va="center", fontsize=title_size,
                fontweight="bold", color=title_color, zorder=4)
        ax.text(cx, by, body, ha=ha, va="center", fontsize=body_size,
                color=body_color, linespacing=1.38, zorder=4)
    else:
        ax.text(cx, y + h / 2, title, ha=ha, va="center", fontsize=title_size,
                fontweight="bold", color=title_color, zorder=4)


def _arrow(ax, x1, y1, x2, y2, color=NAVY, lw=1.6, ls="-", rad=0.0, label="", lx=None, ly=None, lsize=7.8):
    arr = FancyArrowPatch(
        (x1, y1), (x2, y2),
        arrowstyle="-|>,head_length=6.5,head_width=3.8",
        color=color, linewidth=lw, linestyle=ls,
        connectionstyle=f"arc3,rad={rad}", zorder=2,
        mutation_scale=1.0,
    )
    ax.add_patch(arr)
    if label:
        tx = (x1 + x2) / 2 if lx is None else lx
        ty = (y1 + y2) / 2 if ly is None else ly
        ax.text(tx, ty, label, ha="center", va="center", fontsize=lsize,
                color=color, fontweight="bold",
                bbox=dict(boxstyle="round,pad=0.18", fc="white", ec="none", alpha=0.92), zorder=5)


def make_workflow_overview():
    fig, ax = plt.subplots(figsize=(11.8, 6.2), dpi=300)
    ax.set_xlim(0, 12)
    ax.set_ylim(0, 6.4)
    ax.axis("off")
    fig.patch.set_facecolor("white")

    # 顶部标题
    ax.text(6.0, 6.02, "自行车抽管软件全链路业务流程图（V2.0.1.5.1225）",
            ha="center", va="center", fontsize=14, fontweight="bold", color=NAVY)
    ax.text(6.0, 5.66, "从三维模型输入到抽管模具双套图纸（DXF + DWG）及硬模成型三维实体（STEP）的一体化交付",
            ha="center", va="center", fontsize=9.0, color=STEEL)

    # 阶段背景条
    ax.add_patch(FancyBboxPatch((0.25, 3.05), 11.5, 2.35, boxstyle="round,pad=0.02,rounding_size=0.15",
                                facecolor=GRAY_BG, edgecolor=BORDER, lw=1.0, ls="--", zorder=1))
    ax.text(0.45, 5.20, "上游：模型测量与工艺参数优化（工艺规划角色）", fontsize=8.8, fontweight="bold", color=STEEL)

    ax.add_patch(FancyBboxPatch((0.25, 0.35), 11.5, 2.35, boxstyle="round,pad=0.02,rounding_size=0.15",
                                facecolor=GRAY_BG, edgecolor=BORDER, lw=1.0, ls="--", zorder=1))
    ax.text(0.45, 2.50, "下游：模具设计出图 & 硬模成型建模（模具设计 / 硬模成型角色）", fontsize=8.8, fontweight="bold", color=STEEL)

    # 上游 5 个节点
    _box(ax, 0.45, 3.45, 1.85, 1.45, "1. 原始输入",
         "STEP / STP（优先）\nSTL 网格模型\n工程图纸（壁厚/总长）\n可选人工形线 XLSX",
         fc="#FFFFFF", ec=STEEL, title_color=NAVY)

    _box(ax, 2.65, 3.45, 2.35, 1.45, "2. 上传分析与批量测量",
         "单件分析 / 批量排队入库\n算法 A / B / C 三选一\n本地 OCP / 本地 GPU / 云端 GPU\n大径端直管段分离 & 报警复核",
         fc=BLUE_LT, ec=BLUE, title_color=BLUE, title_y_ratio=0.78, body_size=7.9)

    _box(ax, 5.35, 3.45, 1.55, 1.45, "管件分析库",
         "tube_analysis.db\n截面 · 周长 · 壁厚\n长度校验与关键截面\n形线确认结果",
         fc=AMBER_LT, ec=AMBER, title_color=AMBER, title_y_ratio=0.78, body_size=7.7)

    _box(ax, 7.25, 3.45, 2.35, 1.45, "3. 工艺参数优化",
         "GA 遗传算法 / 暴力枚举\n9 类预设 + 自由组合路线\n加工余量确认（默认 1.3）\n权重锁定联动 & 改参重算",
         fc=BLUE_LT, ec=BLUE, title_color=BLUE, title_y_ratio=0.78, body_size=7.9)

    _box(ax, 9.95, 3.45, 1.60, 1.45, "工艺设计库",
         "pp_design.db\n工艺路线 · All_data\n修改后目标壁厚曲线\n车种号 / 管件号",
         fc=AMBER_LT, ec=AMBER, title_color=AMBER, title_y_ratio=0.78, body_size=7.7)

    _arrow(ax, 2.30, 4.18, 2.65, 4.18)
    _arrow(ax, 5.00, 4.18, 5.35, 4.18)
    _arrow(ax, 6.90, 4.18, 7.25, 4.18)
    _arrow(ax, 9.60, 4.18, 9.95, 4.18)

    # 中间分发连接（从工艺设计库向下分发到两条下游支线）
    ax.plot([10.75, 10.75], [3.45, 2.90], color=AMBER, lw=1.8, zorder=2)
    ax.plot([3.20, 10.75], [2.90, 2.90], color=AMBER, lw=1.8, zorder=2)
    _arrow(ax, 3.20, 2.90, 3.20, 2.25, color=AMBER, lw=1.8)
    _arrow(ax, 8.75, 2.90, 8.75, 2.25, color=AMBER, lw=1.8)
    ax.text(6.0, 2.90, "共用同一份已保存的工艺设计记录", ha="center", va="center",
            fontsize=8.0, fontweight="bold", color=AMBER,
            bbox=dict(boxstyle="round,pad=0.22", fc="white", ec=AMBER, lw=0.8), zorder=5)

    # 下游左支：三大抽管模具设计
    _box(ax, 0.45, 0.65, 5.45, 1.55, "分支一：抽管模具参数计算与双套出图（普通抽 / TP抽 / Taper）",
         "工艺设计库直载（保留 DXF 备用入口）· 机台：DC0121/24/25/28、EC0120/21\n"
         "内置 ODA：一键导出 ZIP（根目录平铺 .dxf + .dwg [ACAD2013 适配中望 CAD]）\n"
         "同包附带 模具参数汇总.xlsx（TP 抽另含 line_points.csv 与 3D 套模）",
         fc=GREEN_LT, ec=GREEN, title_color=GREEN, title_y_ratio=0.77, body_size=7.6, align="center")

    # 下游右支：硬模成型 RFM
    _box(ax, 6.10, 0.65, 5.45, 1.55, "分支二：硬模成型三维建模（RFM：扩口 / 压扁 / 压弯 / 成型）",
         "统一对齐标准坐标系（小径端原点 O · 大径端 +X · xOy 对称）· 3 面光滑实体\n"
         "扩口（芯轴延伸）· 压扁（ΔP 与扁度 K）· 压弯（双链路 & 四线 C² 光滑约束）\n"
         "成型（源 STEP 外径型腔 + 芯轴）· 可开启「反切实体模具」导出 STEP",
         fc=BLUE_LT, ec=NAVY, title_color=NAVY, title_y_ratio=0.77, body_size=7.6, align="center")

    # 底部小注释
    ax.text(6.0, 0.16, "注：左侧普通抽/TP/Taper 亦支持直接上传标准 DXF 图纸作为备用输入；硬模成型「成型」工序支持直接上传/覆盖源 STEP 模型。",
            ha="center", va="center", fontsize=7.6, color=STEEL)

    fig.tight_layout(pad=0.25)
    out = OUT_DIR / "fig_workflow_overview.png"
    fig.savefig(out, dpi=300, facecolor="white")
    plt.close(fig)
    print("Wrote", out)


def _draw_tube_schematic(ax, mode: str):
    """在子图内绘制管件剖面与切平面示意。"""
    ax.set_xlim(-0.2, 6.0)
    ax.set_ylim(-1.7, 1.95)
    ax.axis("off")

    x = np.linspace(0.4, 5.4, 120)
    # 一根略有弯曲、左侧大径（扩口端）、右侧小径的示意管
    y_center = 0.25 * np.sin((x - 0.4) * 0.55) + 0.08 * (x - 0.4) - 0.15
    r = 0.66 - 0.065 * (x - 0.4) + 0.12 * np.exp(-((x - 0.4) / 0.7) ** 2)
    y_top = y_center + r
    y_bot = y_center - r

    # 管壁填充
    poly_x = np.concatenate([x, x[::-1]])
    poly_y = np.concatenate([y_top, y_bot[::-1]])
    ax.fill(poly_x, poly_y, facecolor="#DCE6F1", edgecolor=NAVY, lw=1.6, zorder=2)

    # 中心线
    ax.plot(x, y_center, color=BLUE, lw=1.3, ls="--", zorder=3, label="中心线")
    # 标示大径端/小径端
    ax.text(0.42, y_top[0] + 0.22, "大径端", fontsize=7.2, color=STEEL, ha="center")
    ax.text(5.38, y_top[-1] + 0.22, "小径端", fontsize=7.2, color=STEEL, ha="center")

    # 坐标轴小提示（置于左上角空白区，避免与底部文字重叠）
    ax.annotate("", xy=(0.82, 1.38), xytext=(0.22, 1.38),
                arrowprops=dict(arrowstyle="-|>", color=STEEL, lw=1.0))
    ax.text(0.86, 1.38, "+X", fontsize=6.6, color=STEEL, va="center")
    ax.annotate("", xy=(0.22, 1.85), xytext=(0.22, 1.38),
                arrowprops=dict(arrowstyle="-|>", color=STEEL, lw=1.0))
    ax.text(0.22, 1.90, "+Y", fontsize=6.6, color=STEEL, ha="center")

    if mode == "A":
        # 高亮下型线作为基准型线
        ax.plot(x, y_bot, color=AMBER, lw=2.6, zorder=4)
        ax.text(2.9, -1.42, "基准型线（默认自动选较短，可选上 +Y / 下 -Y）",
                fontsize=7.1, color=AMBER, ha="center", fontweight="bold")
        # 垂直于下型线切向的切面
        for idx in [14, 34, 54, 74, 94, 110]:
            dx = x[min(idx + 2, len(x) - 1)] - x[max(idx - 2, 0)]
            dy = y_bot[min(idx + 2, len(y_bot) - 1)] - y_bot[max(idx - 2, 0)]
            n = np.hypot(dx, dy)
            nx, ny = -dy / n, dx / n
            p0 = (x[idx] - nx * 0.16, y_bot[idx] - ny * 0.16)
            p1 = (x[idx] + nx * (2 * r[idx] + 0.22), y_bot[idx] + ny * (2 * r[idx] + 0.22))
            ax.plot([p0[0], p1[0]], [p0[1], p1[1]], color=RED, lw=1.5, zorder=5)
            # 直角符号提示
            ax.scatter([x[idx]], [y_bot[idx]], s=12, color=AMBER, zorder=6)
        ax.text(3.15, 1.56, "沿 xOy 外壁型线法向切面", fontsize=8.0, color=RED, ha="center", fontweight="bold")
        # 大径直管分离示意
        ax.plot([1.35, 1.35], [-1.02, 1.05], color=GREEN, lw=1.2, ls=":")
        ax.text(0.88, -1.06, "可分离直管", fontsize=6.5, color=GREEN, ha="center")

    elif mode == "B":
        # 固定垂直于 X 轴切面
        for x0 in [0.95, 1.75, 2.55, 3.35, 4.15, 4.95]:
            ax.plot([x0, x0], [-1.02, 1.02], color=RED, lw=1.5, zorder=5)
        ax.text(3.15, 1.56, "沿固定 +X 轴纯垂直切面（X=const）", fontsize=8.0, color=RED, ha="center", fontweight="bold")
        ax.text(2.9, -1.42, "要求端面垂直 X 轴，否则报错；无直管切分与端部外推",
                fontsize=7.0, color=STEEL, ha="center", fontweight="bold")

    else:  # mode == "C"
        # 垂直于中心线的切面
        for idx in [14, 34, 54, 74, 94, 110]:
            dx = x[min(idx + 2, len(x) - 1)] - x[max(idx - 2, 0)]
            dy = y_center[min(idx + 2, len(y_center) - 1)] - y_center[max(idx - 2, 0)]
            n = np.hypot(dx, dy)
            nx, ny = -dy / n, dx / n
            half = r[idx] + 0.25
            ax.plot([x[idx] - nx * half, x[idx] + nx * half],
                    [y_center[idx] - ny * half, y_center[idx] + ny * half],
                    color=RED, lw=1.5, zorder=5)
            ax.scatter([x[idx]], [y_center[idx]], s=11, color=BLUE, zorder=6)
        # 端部外推橙色提示
        ax.plot(x[:9], y_center[:9], color=AMBER, lw=2.8, zorder=7)
        ax.plot(x[-9:], y_center[-9:], color=AMBER, lw=2.8, zorder=7)
        ax.text(0.68, -1.06, "C1/v1外推", fontsize=6.5, color=AMBER, ha="center", fontweight="bold")
        ax.text(5.12, -1.06, "C1/v1外推", fontsize=6.5, color=AMBER, ha="center", fontweight="bold")
        ax.text(3.15, 1.56, "沿管件真中心线法向切面", fontsize=8.0, color=RED, ha="center", fontweight="bold")
        ax.text(2.9, -1.42, "支持 STEP / STL，保留端部外推与大径直管分离",
                fontsize=7.1, color=BLUE, ha="center", fontweight="bold")


def make_algorithms_abc():
    fig = plt.figure(figsize=(11.8, 4.95), dpi=300)
    fig.patch.set_facecolor("white")

    fig.text(0.5, 0.945, "三种测量算法切面方式对比示意图",
             ha="center", va="center", fontsize=14, fontweight="bold", color=NAVY)
    fig.text(0.5, 0.885, "请按模型格式、管件弯曲特征及端部几何条件选择合适算法（红色线代表测量切平面）",
             ha="center", va="center", fontsize=8.8, color=STEEL)

    specs = [
        ("A", "算法 A：型线法向", "仅支持 STEP", BLUE,
         "• 沿 xOy 外壁型线法向等距切面\n• 默认自动取较短型线，可切上/下型线\n• 纯实测无端部外推，支持分离大径直管段\n• 优先走 GPU 批量切面（回退本地 OCP）"),
        ("B", "算法 B：纯垂直 X（+X 向切片）", "STEP / STL", AMBER,
         "• 沿固定 X 轴垂直切面（X=常数）\n• 要求两端面垂直于 X 轴，否则报错\n• 不做直管段分离，不做端部外推\n• 适合已摆正的平直/对称定位管件"),
        ("C", "算法 C：中心线法向", "STEP / STL", GREEN,
         "• 沿管件截面形心连线（中心线）法向切面\n• 保留端部 C1/v1 外推与完整长度坐标\n• 支持大径端直管段分离与直线段预测量\n• 优先走 GPU 批量切面（通用默认推荐）"),
    ]

    for i, (mode, title, fmt_badge, color, desc) in enumerate(specs):
        left = 0.025 + i * 0.324
        width = 0.302
        # 卡片背景（用低 zorder 并让剖面子图透明且高 zorder 确保可见）
        card = FancyBboxPatch((left, 0.05), width, 0.78,
                              boxstyle="round,pad=0.005,rounding_size=0.018",
                              transform=fig.transFigure, facecolor="#FFFFFF",
                              edgecolor=BORDER, linewidth=1.2, zorder=0)
        fig.patches.append(card)
        # 顶部彩条
        bar = FancyBboxPatch((left, 0.755), width, 0.075,
                             boxstyle="round,pad=0.002,rounding_size=0.012",
                             transform=fig.transFigure, facecolor=color,
                             edgecolor=color, linewidth=0.5, zorder=1)
        fig.patches.append(bar)
        fig.text(left + 0.014, 0.793, title, ha="left", va="center",
                 fontsize=9.8, fontweight="bold", color="white", zorder=5)
        fig.text(left + width - 0.014, 0.793, fmt_badge, ha="right", va="center",
                 fontsize=7.2, fontweight="bold", color=color, zorder=5,
                 bbox=dict(boxstyle="round,pad=0.2", fc="white", ec="none"))

        # 剖面子图（置顶显示，背景透明不遮挡卡片边框）
        ax = fig.add_axes([left + 0.008, 0.32, width - 0.016, 0.42], facecolor="none")
        ax.set_zorder(10)
        ax.patch.set_alpha(0.0)
        _draw_tube_schematic(ax, mode)

        # 说明文本区
        fig.text(left + 0.016, 0.285, desc, ha="left", va="top",
                 fontsize=7.9, color=TEXT, linespacing=1.62, zorder=5)

    out = OUT_DIR / "fig_algorithms_abc.png"
    fig.savefig(out, dpi=300, facecolor="white")
    plt.close(fig)
    print("Wrote", out)


def make_compute_backends():
    fig, ax = plt.subplots(figsize=(11.5, 4.9), dpi=300)
    ax.set_xlim(0, 11.6)
    ax.set_ylim(0, 5.1)
    ax.axis("off")
    fig.patch.set_facecolor("white")

    ax.text(5.8, 4.72, "三种计算后端架构与安全降级机制（仅对 STP 生效）",
            ha="center", va="center", fontsize=14, fontweight="bold", color=NAVY)
    ax.text(5.8, 4.35, "在「模型文件上传」与「批量排队测量」顶部的「计算后端」栏中自由切换，免重启即时生效",
            ha="center", va="center", fontsize=8.8, color=STEEL)

    # 顶部前端切换条
    _box(ax, 2.35, 3.45, 6.9, 0.62, "前端「计算后端」选择（算法 A / B / C 均可独立搭配以下任一引擎）",
         "", fc=NAVY, ec=NAVY, title_color="white", title_size=9.8, radius=0.10)

    # 三大引擎卡片（留出足够间隙放置“不自动切换”标注）
    _box(ax, 0.35, 1.50, 3.15, 1.55, "① 本地 OCP (CPU)",
         "适用：所有 Windows 电脑（默认兜底）\n环境要求：无需显卡，无需联网\n特点：软件自带多进程 OpenCASCADE\n精准稳定，是异常回退的最终保障",
         fc=GREEN_LT, ec=GREEN, title_color=GREEN, title_y_ratio=0.79, body_size=8.0)

    _box(ax, 4.15, 1.50, 3.15, 1.55, "② 本地 GPU (CUDA)",
         "适用：配备 NVIDIA 独显的工作站\n环境要求：sm_75+（GTX 16 / RTX 20~50）\n驱动 ≥ 560；免装 CUDA / VS / VC++\n内置 5 份 DLL，离线高速切面",
         fc=BLUE_LT, ec=BLUE, title_color=BLUE, title_y_ratio=0.79, body_size=8.0)

    _box(ax, 8.10, 1.50, 3.15, 1.55, "③ 云端 GPU (HTTP v1.1.0)",
         "适用：本机无独显但可连通 GPU 服务器\n环境要求：内网/公网连通云端服务\n支持：算法 A / B / C 远端批量切面\n配置位置：gpu_tube_plugin/config.json",
         fc=AMBER_LT, ec=AMBER, title_color=AMBER, title_y_ratio=0.79, body_size=8.0)

    # 从切换条到三张卡
    _arrow(ax, 3.9, 3.45, 1.92, 3.05, color=GREEN, lw=1.6)
    _arrow(ax, 5.8, 3.45, 5.72, 3.05, color=BLUE, lw=1.6)
    _arrow(ax, 7.7, 3.45, 9.68, 3.05, color=AMBER, lw=1.6)

    # 回退虚线箭头（明确仅回退本地 OCP，不自动切云端）
    _arrow(ax, 5.72, 1.50, 2.35, 1.50, color=RED, lw=1.45, ls="--", rad=-0.20,
           label="失败仅回退本地 OCP（不自动切云端）", lx=4.05, ly=0.92, lsize=7.6)
    _arrow(ax, 9.68, 1.50, 1.85, 1.50, color=RED, lw=1.45, ls="--", rad=-0.26,
           label="离线 / 异常仅回退本地 OCP", lx=6.30, ly=0.33, lsize=7.6)

    # 禁止直切云端标注
    ax.plot([7.32, 8.08], [2.25, 2.25], color=RED, lw=1.3, ls=":", zorder=4)
    ax.text(7.70, 2.48, "× 不自动切换", ha="center", va="center", fontsize=6.8, color=RED, fontweight="bold",
            bbox=dict(boxstyle="round,pad=0.14", fc="white", ec="none"), zorder=5)

    fig.tight_layout(pad=0.25)
    out = OUT_DIR / "fig_compute_backends.png"
    fig.savefig(out, dpi=300, facecolor="white")
    plt.close(fig)
    print("Wrote", out)


if __name__ == "__main__":
    make_workflow_overview()
    make_algorithms_abc()
    make_compute_backends()
    print("ALL DIAGRAMS DONE")
