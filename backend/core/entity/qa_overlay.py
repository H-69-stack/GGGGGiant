"""把工艺页 QA 修正后的形线覆盖到硬模成型（5 类模型）的输入上。

背景
----
工艺规划（PP）页的 QA 会把「实测周长」修正成「确认后的形线」：平滑异常段、
确认直线段、按图纸总长做端部截短/外推，并把结果写进 ``tube_analysis`` 的
``analysis_payload``（键 ``qa`` / ``wall_thickness_data`` / ``stp_sections_full``）。

硬模成型一侧原来只读 ``entity_out/_cache/<件号>_measured*.json`` 里的**原始实测**
截面，因此同一个件号在工艺页看到的形线与硬模成型出来的模具口径并不一致。
本模块补上这条链路：按件号取最近的 QA 记录，按 QA 的有效形线重算各站位的
周长与几何，产出 ``giant_adapter.export_models`` 可以直接消费的 analysis dict。

几何口径（刻意保持不变的部分）
------------------------------
* 端部截短/外推复用 ``profile_qa.length_correction`` 的同一套站位重映射（线性外推）。
* 截面轮廓**保形**：只按「QA 周长 / 原周长」等比缩放，不重新拟合椭圆、不改轴比。
* 压扁的椭圆轴长仍由 ``giant_adapter.perimeter_matched_axes`` 按周长反解，
  因此这里不写死 x_length/y_length。
* 壁厚默认沿用实测值；只有 QA 明确给出逐站壁厚时才覆盖。

导入约定：本模块顶层只 import 标准库，numpy / 数据库 / profile_qa 全部延迟导入
（``contracts`` 模块同款约定，避免拖慢 Web 进程启动）。
"""

from __future__ import annotations

import copy
import os
from typing import Any, Callable, Iterable, Optional

__all__ = [
    "ENV_FLAG",
    "enabled",
    "apply",
    "apply_to_cache",
    "find_qa_payload",
    "qa_bundle_of",
]

ENV_FLAG = "GTAPP_ENTITY_QA_OVERLAY"

# 周长相对变化小于该阈值就当作噪声，不缩放轮廓（避免无意义的重采样抖动）。
_PERIMETER_NOISE = 1e-4
# QA 形线重建后允许的站位最大数量（防止异常 payload 把内存打爆）。
_MAX_OVERLAY_STATIONS = 20000


def enabled() -> bool:
    """QA 覆盖层默认开启；``GTAPP_ENTITY_QA_OVERLAY=0/false/off`` 可关闭。"""
    raw = str(os.environ.get(ENV_FLAG, "") or "").strip().lower()
    return raw not in ("0", "false", "off", "no", "disable", "disabled")


def _emit(log: Optional[Callable[[str], None]], message: str) -> None:
    if callable(log):
        try:
            log(message)
        except Exception:  # 日志失败不能影响几何导出
            pass


# ---------------------------------------------------------------------------
# 取 QA 记录
# ---------------------------------------------------------------------------


def qa_bundle_of(payload: Any) -> Optional[dict]:
    """从 PP 的 ``sess['results']`` 里取出可用的 QA bundle。

    ``results['qa']`` 只有在用户走过 QA 流程后才有；里面还需要至少包含一条
    非空形线（``final_profile`` / ``working_profile`` / ``raw_profile``），
    否则 ``working_to_wall_thickness_records`` 会退化成原样返回，覆盖没有意义。
    """
    if not isinstance(payload, dict):
        return None
    bundle = payload.get("qa")
    if not isinstance(bundle, dict):
        # 兼容直接存了 bundle 的场景
        bundle = payload if "profile_choice" in payload or "final_profile" in payload else None
    if not isinstance(bundle, dict):
        return None
    for key in ("final_profile", "working_profile", "corrected_profile", "raw_profile"):
        profile = bundle.get(key)
        if isinstance(profile, dict) and profile.get("s_mm") and profile.get("outer_circumference_mm"):
            return bundle
    return None


def _candidates(part: str, db_path: Optional[str]) -> list[dict]:
    from core.pp import thickness_db

    try:
        rows = thickness_db.find_tubes_by_display_name(part, db_path) if db_path else (
            thickness_db.find_tubes_by_display_name(part)
        )
    except Exception:
        return []
    return [row for row in (rows or []) if int(row.get("id") or 0) > 0]


def find_qa_payload(
    part: str,
    *,
    db_path: Optional[str] = None,
    log: Optional[Callable[[str], None]] = None,
) -> tuple[Optional[dict], dict]:
    """按件号找最近一条带 QA 形线的 ``tube_analysis`` 记录。

    返回 ``(payload, meta)``。``payload`` 是保存的 ``sess['results']`` 原件；
    ``meta`` 至少含 ``tube_id`` / ``display_name`` / ``created_at``，
    找不到时 ``payload`` 为 ``None``、``meta['reason']`` 说明原因。
    """
    from core.pp import thickness_db

    part = str(part or "").strip()
    if not part:
        return None, {"reason": "缺少件号"}
    rows = _candidates(part, db_path)
    if not rows:
        return None, {"reason": f"数据库里没有件号 {part} 的记录"}
    tried: list[int] = []
    for row in rows:
        tube_id = int(row.get("id") or 0)
        tried.append(tube_id)
        try:
            record = thickness_db.get_full_analysis(tube_id, db_path) if db_path else (
                thickness_db.get_full_analysis(tube_id)
            )
        except Exception as exc:  # 老版本 payload 反序列化失败：跳过继续找
            _emit(log, f"[{part}] QA 记录 {tube_id} 读取失败：{type(exc).__name__}: {exc}")
            continue
        payload = (record or {}).get("results")
        if qa_bundle_of(payload) is None:
            continue
        meta = {
            "tube_id": tube_id,
            "display_name": record.get("display_name") or part,
            "created_at": record.get("created_at"),
            "centerline_length": record.get("centerline_length"),
            "file_name": record.get("file_name"),
        }
        return payload, meta
    return None, {"reason": f"件号 {part} 的 {len(tried)} 条记录都没有 QA 形线"}


# ---------------------------------------------------------------------------
# 覆盖
# ---------------------------------------------------------------------------


def _raw_sections(analysis: dict) -> list[dict]:
    """优先用 QA 之前备份的原始站位（``stp_sections_full``），否则用当前站位。"""
    for key in ("stp_sections_full", "sections_full"):
        sections = analysis.get(key)
        if isinstance(sections, list) and len(sections) >= 2:
            return sections
    return []


def _length_correction_args(bundle: dict) -> Optional[dict]:
    from core.pp.profile_qa.length_correction import correction_args_from_validation

    try:
        return correction_args_from_validation(bundle.get("length_validation"))
    except Exception:
        return None


def _overlay_rows(bundle: dict, rows: list[dict]) -> list[dict]:
    from core.pp.profile_qa.pipeline import working_to_wall_thickness_records

    try:
        return working_to_wall_thickness_records(bundle, rows) or []
    except Exception:
        return []


def _polyline_length(points: Iterable[Any]) -> float:
    pts = [(float(p[0]), float(p[1])) for p in points if p is not None and len(p) >= 2]
    if len(pts) < 3:
        return 0.0
    total = 0.0
    for index in range(len(pts)):
        x0, y0 = pts[index]
        x1, y1 = pts[(index + 1) % len(pts)]
        total += ((x1 - x0) ** 2 + (y1 - y0) ** 2) ** 0.5
    return total


def _scale_ring(points, factor: float) -> Optional[list]:
    if not points:
        return None
    if abs(factor - 1.0) <= 1e-9:
        return None
    out = []
    for point in points:
        if point is None or len(point) < 2:
            out.append(point)
            continue
        out.append([float(point[0]) * factor, float(point[1]) * factor])
    return out


def _scale_world(points, center, factor: float) -> Optional[list]:
    if not points:
        return None
    if abs(factor - 1.0) <= 1e-9:
        return None
    cx, cy, cz = (float(v) for v in (list(center) + [0.0, 0.0, 0.0])[:3])
    out = []
    for point in points:
        if point is None or len(point) < 3:
            out.append(point)
            continue
        out.append([
            cx + (float(point[0]) - cx) * factor,
            cy + (float(point[1]) - cy) * factor,
            cz + (float(point[2]) - cz) * factor,
        ])
    return out


def _apply_sections(
    sections: list[dict],
    args: Optional[dict],
) -> list[dict]:
    """按 QA 的长度修正重映射站位（线性截短/外推，与 PP 同一套实现）。

    只做浅拷贝：后续覆盖都是「整键重新绑定」，不会就地修改缓存里的 list，
    因此与 ``_read_cache`` 返回的对象共享轮廓数组是安全的（省掉一次上百万 float 的深拷贝）。
    """
    if not args:
        return [dict(s) for s in sections]
    from core.pp.profile_qa.length_correction import apply_split_length_correction_to_sections

    try:
        return apply_split_length_correction_to_sections(sections, **args)
    except Exception:
        return [dict(s) for s in sections]


def _station_perimeters(rows: list[dict]) -> tuple[list[float], list[float]]:
    pairs = []
    for row in rows:
        try:
            s = float(row.get("中心线长度(mm)"))
            per = float(row.get("外径周长(mm)"))
        except (TypeError, ValueError):
            continue
        if s is None or per is None:
            continue
        if not (per > 0):
            continue
        pairs.append((s, per))
    pairs.sort(key=lambda item: item[0])
    return [p[0] for p in pairs], [p[1] for p in pairs]


def _rescale_sections(sections: list[dict], qa_s: list[float], qa_per: list[float]) -> dict:
    """把每站的周长/轮廓缩放到 QA 形线上（保形缩放，不动轴比）。"""
    import numpy as np

    scaled = 0
    max_rel = 0.0
    for section in sections:
        try:
            s = float(section.get("cumulative_length"))
        except (TypeError, ValueError):
            continue
        target = float(np.interp(s, qa_s, qa_per))
        current = float(section.get("perimeter") or 0.0)
        if not (target > 0) or not (current > 0):
            continue
        factor = target / current
        rel = abs(factor - 1.0)
        if rel <= _PERIMETER_NOISE:
            continue
        max_rel = max(max_rel, rel)

        outer = section.get("outer_2d")
        inner = section.get("inner_2d")
        position = section.get("position") or [0.0, 0.0, 0.0]

        new_outer = _scale_ring(outer, factor)
        if new_outer is not None:
            section["outer_2d"] = new_outer
        new_outline = _scale_world(section.get("outline_3d"), position, factor)
        if new_outline is not None:
            section["outline_3d"] = new_outline

        # 内轮廓按「周长差保持不变」缩放：壁厚绝对值不被等比放大。
        inner_current = float(section.get("inner_perimeter") or 0.0)
        inner_target = target - (current - inner_current)
        if inner and inner_current > 0 and inner_target > 0:
            inner_factor = inner_target / inner_current
            new_inner = _scale_ring(inner, inner_factor)
            if new_inner is not None:
                section["inner_2d"] = new_inner
            new_inner_outline = _scale_world(section.get("inner_outline_3d"), position, inner_factor)
            if new_inner_outline is not None:
                section["inner_outline_3d"] = new_inner_outline
            section["inner_perimeter"] = round(inner_target, 6)

        section["perimeter"] = float(target)
        section["equivalent_diameter"] = round(target / np.pi, 6)
        # 记录来源，便于报告里区分「实测」与「QA 修正」
        section["perimeter_source"] = "qa_overlay"
        scaled += 1
    return {"scaled_stations": scaled, "max_relative_change": round(max_rel, 6)}


def _wall_rows_of(payload: dict, overlay: list[dict]) -> list[dict]:
    """壁厚来源：优先 QA 确认后的 ``wall_thickness_data``，否则用形线 overlay 行。

    ``wall_thickness_data`` 是工艺页 QA 里唯一的逐站壁厚载体（``to_wall_thickness_overlay``
    只改周长、刻意不动壁厚），因此 QA 确认过壁厚时必须以它为准。
    """
    for key in ("wall_thickness_data", "centerline_perimeter_data"):
        rows = payload.get(key)
        if isinstance(rows, list) and len(rows) >= 2:
            if any(row.get("壁厚(mm)") not in (None, "") for row in rows if isinstance(row, dict)):
                return rows
    return overlay


def _overlay_wall_thickness(sections: list[dict], rows: list[dict]) -> int:
    """QA 行里有逐站壁厚时才覆盖（默认沿用实测壁厚）。"""
    import numpy as np

    pairs = []
    for row in rows:
        try:
            s = float(row.get("中心线长度(mm)"))
            t = row.get("壁厚(mm)")
        except (TypeError, ValueError):
            continue
        if t in (None, ""):
            continue
        try:
            t = float(t)
        except (TypeError, ValueError):
            continue
        if not (t > 0):
            continue
        pairs.append((s, t))
    if len(pairs) < 2:
        return 0
    pairs.sort(key=lambda item: item[0])
    s_arr = np.array([p[0] for p in pairs], float)
    t_arr = np.array([p[1] for p in pairs], float)
    changed = 0
    for section in sections:
        try:
            s = float(section.get("cumulative_length"))
        except (TypeError, ValueError):
            continue
        value = float(np.interp(s, s_arr, t_arr))
        if value <= 0:
            continue
        current = section.get("wall_thickness")
        try:
            current = float(current) if current is not None else None
        except (TypeError, ValueError):
            current = None
        if current is not None and abs(current - value) <= 1e-6:
            continue
        section["wall_thickness"] = round(value, 6)
        changed += 1
    return changed


def apply(
    part: str,
    analysis: dict,
    *,
    db_path: Optional[str] = None,
    log: Optional[Callable[[str], None]] = None,
    payload: Optional[dict] = None,
    force: bool = False,
) -> tuple[dict, dict]:
    """把件号的 QA 形线覆盖到 ``analysis`` 上，返回 ``(analysis, info)``。

    参数
    ----
    part
        件号（= ``tube_analysis.display_name``）。
    analysis
        裸 analysis dict（``giant_adapter._analysis_dict`` 的输出）。
    payload
        直接给一份 PP ``results``（测试用；缺省按件号查库）。
    force
        True 时即使环境变量关闭也执行。

    返回的 ``info`` 会写进 ``analysis['analysis_quality']['qa_overlay']``，
    供 report / 日志展示；``info['applied']`` 为 False 时 ``analysis`` 原样返回。
    """
    empty = {"applied": False}
    if not isinstance(analysis, dict):
        return analysis, {**empty, "reason": "analysis 不是 dict"}
    if not force and not enabled():
        return analysis, {**empty, "reason": f"{ENV_FLAG} 已关闭"}

    if payload is None:
        payload, meta = find_qa_payload(part, db_path=db_path, log=log)
    else:
        meta = {"tube_id": None, "display_name": part, "created_at": None}
    if payload is None:
        reason = (meta or {}).get("reason") or "没有可用的 QA 形线"
        _emit(log, f"[{part}] 硬模成型未套用 QA：{reason}")
        return analysis, {**empty, "reason": reason, **{k: v for k, v in (meta or {}).items() if k != "reason"}}

    bundle = qa_bundle_of(payload)
    if bundle is None:
        return analysis, {**empty, "reason": "QA 结构里没有非空形线", **meta}

    base_sections = _raw_sections(analysis)
    if len(base_sections) < 2:
        return analysis, {**empty, "reason": "analysis 缺少可用站位", **meta}

    # --- 1) QA 有效形线 → 逐站周长
    from core.pp.profile_qa.key_section import xy_from_section_row

    rows = []
    for section in base_sections:
        entry = {
            "中心线长度(mm)": section.get("cumulative_length", 0),
            "外径周长(mm)": section.get("perimeter", 0),
            "壁厚(mm)": section.get("wall_thickness"),
        }
        size = xy_from_section_row(section)
        if size:
            entry["x_length"] = round(float(size[0]), 4)
            entry["y_length"] = round(float(size[1]), 4)
        rows.append(entry)
    overlay = _overlay_rows(bundle, rows)
    qa_s, qa_per = _station_perimeters(overlay)
    if len(qa_s) < 2:
        return analysis, {**empty, "reason": "QA 形线无法转成站位周长", **meta}

    # --- 2) 长度修正（截短/外推）+ 周长缩放
    args = _length_correction_args(bundle)
    sections = _apply_sections(base_sections, args)
    if len(sections) > _MAX_OVERLAY_STATIONS:
        return analysis, {**empty, "reason": f"QA 重映射后站位过多（{len(sections)}）", **meta}
    stats = _rescale_sections(sections, qa_s, qa_per)
    wall_changed = _overlay_wall_thickness(sections, _wall_rows_of(payload, overlay))

    last_s = 0.0
    try:
        last_s = float(sections[-1].get("cumulative_length") or 0.0)
    except (TypeError, ValueError, IndexError):
        last_s = 0.0

    derived = dict(analysis)
    derived["sections_full"] = sections
    if last_s > 0:
        derived["center_line_length"] = round(last_s, 6)
    derived["center_line_points"] = [
        section.get("position") for section in sections if section.get("position")
    ]
    quality = dict(analysis.get("analysis_quality") or {})
    info = {
        "applied": True,
        "source": "qa",
        "part": part,
        "tube_id": meta.get("tube_id"),
        "display_name": meta.get("display_name") or part,
        "created_at": meta.get("created_at"),
        "profile_source": bundle.get("profile_source"),
        "profile_choice": bundle.get("profile_choice"),
        "sections_before": len(base_sections),
        "sections_after": len(sections),
        "center_line_length_before_mm": (analysis.get("center_line_length")),
        "center_line_length_after_mm": round(last_s, 6) if last_s > 0 else None,
        "length_correction": args,
        "scaled_stations": stats["scaled_stations"],
        "max_perimeter_change": stats["max_relative_change"],
        "wall_thickness_stations": wall_changed,
        "length_validation_status": (bundle.get("length_validation") or {}).get("status"),
    }
    quality["qa_overlay"] = info
    derived["analysis_quality"] = quality
    _emit(
        log,
        f"[{part}] 硬模成型套用 QA 形线：tube_id={info['tube_id']} "
        f"站位 {info['sections_before']} → {info['sections_after']}，"
        f"缩放 {info['scaled_stations']} 站（最大周长变化 "
        f"{info['max_perimeter_change'] * 100:.3f}%），"
        f"总长 {info['center_line_length_before_mm']} → {info['center_line_length_after_mm']} mm",
    )
    return derived, info


def apply_to_cache(
    part: str,
    cache_path: str,
    *,
    db_path: Optional[str] = None,
    log: Optional[Callable[[str], None]] = None,
) -> tuple[Optional[dict], dict]:
    """读测量缓存 → 套 QA → 返回 analysis dict；没套上时返回 ``(None, info)``。

    c1 路（``routes/c1.py``）原本把 ``measured.json`` 的**路径**交给
    ``load_giant_sections``，绕过了 ``giant_adapter.export_models`` 里的覆盖层，
    于是成型模型仍然是原始实测口径。这里给 c1 一个直接拿 dict 的入口：
    ``load_giant_sections`` 已支持传已解析的 dict，省掉几十 MB 的落盘往返。
    """
    empty = {"applied": False}
    if not enabled():
        return None, {**empty, "reason": f"{ENV_FLAG} 已关闭"}
    path = str(cache_path or "")
    if not path or not os.path.isfile(path):
        return None, {**empty, "reason": f"测量缓存不存在：{path}"}
    import json

    try:
        with open(path, "r", encoding="utf-8") as handle:
            analysis = json.load(handle)
    except Exception as exc:  # 缓存坏了就让 c1 自己按老路径报错，别在这里吞掉原因
        _emit(log, f"[{part}] QA 覆盖层读缓存失败：{type(exc).__name__}: {exc}")
        return None, {**empty, "reason": f"读缓存失败：{type(exc).__name__}"}
    derived, info = apply(part, analysis, db_path=db_path, log=log)
    if not info.get("applied"):
        return None, info
    return derived, info
