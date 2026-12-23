"""Shared helpers extracted verbatim from the legacy PP optimizers.

Only helpers whose bodies are byte-identical across every optimizer that
defines them are centralized here.  Optimizer-specific variants (which
intentionally differ in formulas / signatures) stay in their own modules.
"""

import numpy as np

from core.pp.process_length import require_process_length

# 可搜索扩口小径的路线：扩口率 ≤ 25% 为冷扩口，优化度另加扩口段权重的一半。
COLD_FLARING_RATIO = 0.25
COLD_FLARING_BONUS_FACTOR = 0.5
MAX_FLARING_RATIO = 0.8

# Taper 外延伸率：≤ 25% 满分；25%～30% 按 25%/延伸率 略扣；超过 30% 重罚。
IDEAL_TAPER_RATIO = 0.25
MAX_TAPER_RATIO = 0.30


def flaring_segment_score(flaring_ratio, expansion_weight, max_penalty=3, max_up=1.0):
    """扩口段优化度 = 扩口率得分 + 冷扩优先分。"""
    ratio = float(flaring_ratio)
    weight = float(expansion_weight)
    if ratio <= 0:
        return 0.0
    if ratio > MAX_FLARING_RATIO:
        score = -float(max_penalty)
    else:
        score = min(float(max_up), (MAX_FLARING_RATIO / ratio) * weight)
    if ratio <= COLD_FLARING_RATIO:
        score += weight * COLD_FLARING_BONUS_FACTOR
    return score


def taper_extension_score(
    extension_ratio,
    taper_weight,
    default_weight,
    max_penalty=3,
    max_up=1.0,
):
    """Taper 外延伸率优化度。默认权重下，不超过 25% 为满分。"""
    ratio = float(extension_ratio)
    if ratio > MAX_TAPER_RATIO:
        return -float(max_penalty)
    if ratio <= IDEAL_TAPER_RATIO:
        base = float(max_up)
    else:
        base = float(max_up) * (IDEAL_TAPER_RATIO / ratio)
    weight = float(taper_weight)
    ref = float(default_weight)
    if ref <= 0:
        return base
    return min(float(max_up), base * weight / ref)


class LegacyOptCommonMixin:
    """Helpers shared verbatim by the legacy PP optimizers."""

    def _extract_diameters(self):
        """从分析结果中提取直径信息"""
        # 首先尝试从segments字典中直接获取D1和D3
        if 'D1' in self.segments and 'D3' in self.segments and self.segments['D1'] > 0 and self.segments['D3'] > 0:
            self.D1 = self.segments['D1']
            self.D3 = self.segments['D3']
            return

        # 检查数据框是否存在
        if self.df is None or self.df.empty:
            raise ValueError("无法提取直径：壁厚数据为空。请确保管件分析成功完成。")

        # 检查是否存在外径周长列
        if '外径周长(mm)' not in self.df.columns:
            raise ValueError("无法提取直径：数据中缺少'外径周长(mm)'列。请检查分析过程是否正确计算了外径数据。")

        # 提取周长数据
        perimeters = self.df['外径周长(mm)'].values
        valid_perimeters = perimeters[perimeters > 0]

        # 检查是否有有效的周长数据
        if len(valid_perimeters) == 0:
            raise ValueError("无法提取直径：没有检测到有效的外径周长数据（所有值均为0或负值）。请调整分析参数后重新分析。")

        # 计算最小和最大周长，并转换为直径
        min_perimeter = np.min(valid_perimeters)
        max_perimeter = np.max(valid_perimeters)

        # 周长 = π * 直径，所以直径 = 周长 / π
        self.D3 = round(min_perimeter / np.pi, 2)  # 最小直径
        self.D1 = round(max_perimeter / np.pi, 2)  # 最大直径

        # 检查计算出的直径是否有效
        if self.D1 <= 0 or self.D3 <= 0 or np.isnan(self.D1) or np.isnan(self.D3):
            raise ValueError("无法提取有效的直径值：计算结果无效或为零。请检查外径周长数据是否正确。")

    def _calculate_total_length(self):
        """计算管件总长度：修正后的中心线/图纸长度，不用 actual_z_length。"""
        self.L = require_process_length(self.analysis_results)

    def _calculate_material_length(self, D0, T0) -> float:
        """计算素材长度，考虑加工余量"""
        material_cross_section_area = np.pi * ((D0 / 2) ** 2 - ((D0 / 2) - T0) ** 2)  # mm²
        if material_cross_section_area <= 0:
            raise ValueError(
                f"素材截面积计算结果为零或负值: {material_cross_section_area}，无法计算素材长度。请检查D0={D0}和T0={T0}是否合理。")
        if self.tube_volume <= 0:
            raise ValueError(
                f"成品管件体积数据缺失或为零: {self.tube_volume}，无法计算素材长度。请确保成品管件分析完成且体积计算正确。")
        material_theoretical_length = self.tube_volume / material_cross_section_area * self.material_allowance  # 加工余量
        L0 = material_theoretical_length
        return float(L0)

    def _calculate_Ln_length(self, D0, T0, L0, T2, Dn,T1,L1) -> float:
        """计算pt抽段长度,减去扩口段长度后使用T2估算最大长度"""
        material_cross_section_area = np.pi * ((D0 / 2) ** 2 - ((D0 / 2) - T0) ** 2)  # mm²
        if material_cross_section_area <= 0:
            raise ValueError(
                f"素材截面积计算结果为零或负值: {material_cross_section_area}，无法计算素材长度。请检查D0={D0}和T0={T0}是否合理。")
        Ln_cross_section_area = np.pi * ((Dn / 2) ** 2 - ((Dn / 2) - T2) ** 2) # pt抽段截面积
        flare_length = L1 + self.add3
        V_kuo = flare_length * np.pi * ((Dn / 2) ** 2 - ((Dn / 2) - T1) ** 2) # 扩口段体积
        Ln = round((L0 * material_cross_section_area - V_kuo) / Ln_cross_section_area + flare_length, self.l_precision)
        return float(Ln)

    def _get_solution_description(self, index, fitness):
        """根据方案索引和适应度生成描述"""
        descriptions = [
            "方案一",  # 对应索引0
            "方案二",  # 对应索引1
            "方案三"  # 对应索引2
        ]
        # 确保索引与下拉框匹配
        # 下拉框显示的是方案1，2，3（对应实际索引值1，2，3）
        # 而descriptions数组索引是0，1，2
        actual_index = 0
        if index == 0:
            actual_index = 0  # 最佳方案 - 显示为"方案一"
        elif index == 1:
            actual_index = 0  # 方案1 - 显示为"方案一"
        elif index == 2:
            actual_index = 1  # 方案2 - 显示为"方案二"
        elif index == 3:
            actual_index = 2  # 方案3 - 显示为"方案三"
        else:
            # 防止索引越界，默认使用最后一个描述
            actual_index = min(index - 1, len(descriptions) - 1)
            if actual_index < 0:
                actual_index = 0

        return descriptions[actual_index]
