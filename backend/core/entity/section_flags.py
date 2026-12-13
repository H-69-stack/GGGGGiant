"""``sections_full`` 行的来源标记判定（实测 / straight_fill / 端部外推）。

直段预测量（straight probe）会在相邻实测截面之间插入若干 **straight_fill** 虚拟
截面：它们是按相邻实测截面混合插值出来的，``measurement_status`` 为
``"interpolated"``、``station_source`` 为 ``"straight_fill"``、``straight_fill``
为 ``True``。这类行只服务于几何连续量（放样 / 3D 截面 / 体积），不能当作实测
读数参与型线、壁厚、站点数等统计。

本模块只做纯判定，不依赖任何业务模块，供 ``api/entity.py``、
``core.entity.process_summary`` 以及后续 QA / 报告共用。

注意：不能只看 ``measurement_status == "interpolated"``——站位网格细化（PCHIP）
同样会产生带该状态的插值站位，那属于真实测量流程的一部分，必须按原有行为处理。
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

__all__ = [
    "is_fill_section",
    "is_extrapolated_section",
    "is_measured_section",
]


def is_fill_section(section: Any) -> bool:
    """是否为直段预测量插入的 ``straight_fill`` 虚拟截面。

    只认显式标记（``straight_fill is True`` 或 ``station_source ==
    "straight_fill"``），不单凭 ``measurement_status``：网格细化（PCHIP）产生的
    插值站位也带 ``"interpolated"``，但它们是真实测量流程的一部分。
    """
    if not isinstance(section, Mapping):
        return False
    if section.get("straight_fill") is True:
        return True
    return section.get("station_source") == "straight_fill"


def is_extrapolated_section(section: Any) -> bool:
    """是否为端部外推截面（``measurement_status == "extrapolated"``）。"""
    if not isinstance(section, Mapping):
        return False
    return section.get("measurement_status") == "extrapolated"


def is_measured_section(section: Any) -> bool:
    """是否为真实测量截面：既非 ``straight_fill`` 虚拟行，也非端部外推行。

    需要“只算实测”的新统计（如 ``giant_adapter.measured_stations``）用本函数；
    历史输出口径里端部外推行仍参与统计，保持原样（功能关闭时逐字节一致）。
    """
    if not isinstance(section, Mapping):
        return False
    return not is_fill_section(section) and not is_extrapolated_section(section)
