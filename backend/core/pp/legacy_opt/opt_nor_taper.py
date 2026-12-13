# 普通抽+Taper,普通抽将外径抽到D1,Taper将外径抽到D3
# 2026-07-13 优化普通抽段截面积变化率计算,增加T0搜索范围,增加T0搜索步长为0.1
import numpy as np
from typing import Dict, Any
from core.pp.mandrel_d0 import MANDREL_INFEASIBLE_PENALTY, assign_draw_blank_d0
from .common import LegacyOptCommonMixin


# 不用遗传算法，直接暴力求解D0

class OPT_Nor_Taper(LegacyOptCommonMixin):
    """【锥度管】管件成型工艺参数优化器，求解最优工艺参数"""

    def __init__(self, analysis_results: Dict[str, Any], d_precision=0, t_precision=1, l_precision=0, add3=0, L4=0,
                 weights=None, material_allowance=1.3):
        self.weights = dict(weights) if isinstance(weights, dict) else {}
        self.material_allowance = float(material_allowance)
        """
        初始化工艺参数优化器
        参数:
            analysis_results: 管件分析结果字典，包含壁厚数据、分段信息等
        """
        self.analysis_results = analysis_results
        self.df = analysis_results['wall_thickness_data']
        self.segments = analysis_results['segments']

        # 检查df是否包含必要的列
        required_columns = ['中心线长度(mm)', '壁厚(mm)', '外径周长(mm)']
        for col in required_columns:
            if col not in self.df.columns:
                raise ValueError(f"传入的壁厚数据缺少必要的列：{col}")

        # 确保数据按中心线长度排序
        self.df = self.df.sort_values(by='中心线长度(mm)').reset_index(drop=True)

        # 从外径周长计算外径
        self.dD = self.df['外径周长(mm)'] / np.pi

        # 提取已知参数
        self.D1 = 0  # 最大直径(扩口大径)
        self.D3 = 0  # 最小直径
        self.L4 = L4  # 直线段长度
        self.L = 0  # 成品管件总长度
        self.wall = [self.segments.get('T1', 0), self.segments.get('T2', 0), self.segments.get('T3', 0),
                     self.segments.get('T4', 0)]
        self.T0 = 0

        # 检查是否有有效的壁厚数据
        valid_wall_values = [x for x in self.wall if x > 0]
        if not valid_wall_values:
            raise ValueError("所有壁厚值都无效（≤0），无法进行工艺优化。请检查输入的壁厚数据。")

        self.T1 = max(self.wall)  # 最大壁厚
        self.T2 = min(valid_wall_values)  # 最小壁厚
        self.T3 = 0  # 中间壁厚
        for i in self.wall:
            if i < self.T1 and i > self.T2:
                self.T3 = i
            elif self.T1 == self.T2:
                self.T3 = self.T1
        if not self.T3:
            self.T3 = self.T2

        self.d_precision = d_precision
        self.t_precision = t_precision
        self.l_precision = l_precision
        self.add3 = add3

        # 获取管件体积
        self.tube_volume = analysis_results.get('volume', 0)  # 获取成品管件实际体积 (mm³)

        # 从数据中提取直径信息
        self._extract_diameters()

        # 计算总长度
        self._calculate_total_length()

        # 优化求解结果
        self.best_solution = None
        self.optimization_results = None

        # 初始化截面积变化率相关属性
        self.area_change_radio1 = 0.0  # 截面积变化率
        self.area_change_radio2 = 0.0  # 截面积变化率
        self.area_change_radio3 = 0.0  # 截面积变化率
        self.outer_extension_ratio = 0.0  # 外延伸率

    def _calculate_Ln_length(self, D0, T0, L0, T2, Dn, T1,L1) -> float:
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

    def _calculate_fitness(self, individual: Dict[str, float]) -> float:
        """计算个体适应度（工艺优化度TP）"""
        D0 = round(individual['D0'], self.d_precision)
        T0 = round(individual['T0'], self.t_precision)
        self.T0 = T0
        self.Dn = self.D1
        Dn = self.Dn

        def lengths_for_blank(blank_d0):
            if blank_d0 >= self.D1:
                self.L1 = 0
            else:
                self.L1 = 0
                for index, length in enumerate(self.df['中心线长度(mm)']):
                    if index < 5:
                        continue
                    if blank_d0 >= self.dD[index]:
                        self.L1 = length
                        break
            self.L3 = max(0, self.L - self.L1)
            return self.L1, self.L3

        # 方案保存时 D2 记为 D1，壁厚缩放与该直径一致。L3 随 D0 变，迭代到稳定。
        mandrel_ok = False
        length_tol = 0.5 * (10 ** (-max(int(self.d_precision), 0)))
        for _ in range(4):
            L1, L3 = lengths_for_blank(D0)
            adjusted_d0 = assign_draw_blank_d0(
                self, individual, '普通抽+Taper', Dn, T0,
                d2=self.D1, l1=L1, l3=L3, max_d0=150, provisional_d0=D0,
            )
            if adjusted_d0 is None:
                mandrel_ok = False
                break
            mandrel_ok = True
            if abs(adjusted_d0 - D0) <= length_tol:
                D0 = adjusted_d0
                break
            D0 = adjusted_d0
        else:
            L1, L3 = lengths_for_blank(D0)
        if not mandrel_ok and D0 <= 2 * T0:
            D0 = round(2 * T0 + 1, self.d_precision)
            L1, L3 = lengths_for_blank(D0)

        # 计算L0（素材长度）
        L0 = round(self._calculate_material_length(D0, T0), self.l_precision)
        self.L0 = L0
        Ln = self._calculate_Ln_length(D0, T0, L0, self.T2, Dn, self.T1, L1)
        self.Ln = Ln

        # 适应度分数初始化为0
        fitness = 0
        max_up = 1
        max_penalty = 3  # 最大惩罚系数

        # 检查工艺流程是否合理 - 正确的工艺顺序：素材 -> TP抽/普通抽 -> 直线段 -> TAPER(管端)，最后做扩口

        # 各子项的权重 - 总和为1，理论上最低适应度为 1，最高为3
        pt_extract_weight = float(self.weights.get('pt_extract', 1/2))  # 普通抽段权重
        taper_weight = float(self.weights.get('taper', 1/2)) #taper权重




        # # 2. 计算普通抽优化系数
        # # 使用普通抽 (无锥度)
        if Ln > 0 and D0 > self.D3:
            area_0 = np.pi * ((D0 / 2) ** 2 - ((D0 / 2) - T0) ** 2)  # 素材初始截面积
            # 获取该位置的壁厚值
            area_1 = np.pi * ((Dn / 2) ** 2 - ((Dn / 2) - self.T1) ** 2)  # pt抽段截面积
            area_2 = np.pi * ((Dn / 2) ** 2 - ((Dn / 2) - self.T2) ** 2)  # pt抽段截面积
            area_3 = np.pi * ((Dn / 2) ** 2 - ((Dn / 2) - self.T3) ** 2)  # pt抽段截面积
            self.area_change_ratio1 = (area_0 - area_1) / area_0
            self.area_change_ratio2 = (area_0 - area_2) / area_0
            self.area_change_ratio3 = (area_0 - area_3) / area_0
            # 判断截面积变化率是否满足约束
            fitness_pt1 = 0
            fitness_pt2 = 0
            fitness_pt3 = 0
            min_boundary = 0.2
            max_boundary = 0.5  # 最大边界值50%
            if min_boundary <= self.area_change_ratio1 <= max_boundary:
                # PT抽优化系数TPCYHXS = (50%/截面积变化率) * 权重
                TPCYHXS = min(max_up, (max_boundary / self.area_change_ratio1) * pt_extract_weight)
                fitness_pt1 += TPCYHXS
            elif self.area_change_ratio1 < min_boundary:
                penalty_factor = (min_boundary - self.area_change_ratio1) / min_boundary  # 归一化惩罚因子
                penalty = 5 * penalty_factor
                fitness_pt1 += - penalty
            elif self.area_change_ratio1 > max_boundary:
                penalty_factor = (self.area_change_ratio1 - max_boundary) / max_boundary  # 归一化惩罚因子
                penalty = 5 * penalty_factor
                fitness_pt1 += - penalty

            if min_boundary <= self.area_change_ratio2 <= max_boundary:
                TPCYHXS = min(max_up, (max_boundary / self.area_change_ratio2) * pt_extract_weight)
                fitness_pt2 += TPCYHXS
            elif self.area_change_ratio2 < min_boundary:
                penalty_factor = (min_boundary - self.area_change_ratio2) / min_boundary  # 归一化惩罚因子
                penalty = 5 * penalty_factor
                fitness_pt2 += - penalty
            elif self.area_change_ratio2 > max_boundary:
                penalty_factor = (self.area_change_ratio2 - max_boundary) / max_boundary  # 归一化惩罚因子
                penalty = 5 * penalty_factor
                fitness_pt2 += - penalty

            if min_boundary <= self.area_change_ratio3 <= max_boundary:
                TPCYHXS = min(max_up, (max_boundary / self.area_change_ratio3) * pt_extract_weight)
                fitness_pt3 += TPCYHXS
            elif self.area_change_ratio3 < min_boundary:
                penalty_factor = (min_boundary - self.area_change_ratio3) / min_boundary  # 归一化惩罚因子
                penalty = 5 * penalty_factor
                fitness_pt3 += - penalty
            elif self.area_change_ratio3 > max_boundary:
                penalty_factor = (self.area_change_ratio3 - max_boundary) / max_boundary  # 归一化惩罚因子
                penalty = 5 * penalty_factor
                fitness_pt3 += - penalty

            fitness += (fitness_pt1/3 + fitness_pt2/3 + fitness_pt3/3)

        # 3. 计算taper阶段的优化系数
        if L3 > 0 and Dn > self.D3:
            # 计算外延伸率 - 外径变化率
            outer_extension_ratio = (Dn - self.D3) / Dn
            self.outer_extension_ratio = outer_extension_ratio

            max_boundary = 0.3  # 30%的边界值

            if  outer_extension_ratio > max_boundary:
                TPYHXS = -max_penalty
                #print('不满足延伸率约束')
            else:
                TPYHXS = min(max_up, max_boundary/outer_extension_ratio*taper_weight)

            fitness += TPYHXS
        else:
            # 无TAPER或不合理TAPER
            fitness += 0

        # 惩罚项：工艺参数超出合理范围
        penalty = 0

        # 4. D0 < D1, D0 > D3，降低惩罚力度
        if D0 <= self.D3:
            fitness -= max_penalty
        # 5. MAX(T1,T2,T3) <= T0 <= 2*MIN(T1,T2,T3)，降低惩罚力度
        if T0 < round(self.T1, 1) or T0 > 2 * self.T2:
            fitness -= max_penalty
        # 6. 扩口段壁厚均匀为T1
        TL1 = self.segments.get('TL1', 0)
        if L1 > TL1:
            fitness -= max_penalty
        #Taper长度约束
        if L3 >700:
            fitness -= max_penalty          
        if not mandrel_ok:
            fitness -= MANDREL_INFEASIBLE_PENALTY

        return fitness

    def _calculate_fitness_change(self, individual: Dict[str, float]) -> float:
        """计算个体适应度变化（用于人工更改参数后适应度计算）"""
        return self._calculate_fitness(individual), self.T0,self.L3, self.Ln, self.L0, self.area_change_ratio1, self.area_change_ratio2, self.area_change_ratio3,self.outer_extension_ratio

    def brute_force_optimize(self):
        """
        返回适应度由高到低的三个方案
        """
        if self.D1 <= self.D3:
            raise ValueError("无效的直径范围：D1必须大于D3")

        # 确定D0的搜索范围，取整数
        min_D0 = int(self.D1) + 1
        max_D0 = 150
        min_T0 = round(self.T1, 1) + 0.1
        max_T0 = 5.0
        # 确保搜索范围有效
        if min_D0 >= max_D0:
            raise ValueError("搜索范围太小：无法找到合适的D0值")

        # 存储所有方案
        all_solutions = []

        # D0 由芯轴间隙按每个 T0 确定，不再把 D0 当作搜索变量
        for T0 in np.arange(min_T0, max_T0 + 0.05, 0.1):
            T0 = round(float(T0), 1)
            individual = {'D0': min_D0, 'T0': T0}
            fitness = self._calculate_fitness(individual)
            all_solutions.append((individual['D0'], T0, fitness))

        # 按适应度从高到低排序
        all_solutions.sort(key=lambda x: x[2], reverse=True)

        # 提取前三个最佳方案
        top_solutions = all_solutions[:3]

        # 构建最终结果
        results = []
        for i, (D0, T0, fitness) in enumerate(top_solutions):
            # 使用当前D0重新计算所有参数
            individual = {'D0': D0, 'T0': T0}
            fitness, T0, L3, Ln, L0, area_change_ratio1, area_change_ratio2, area_change_ratio3,outer_extension_ratio = self._calculate_fitness_change(individual)

            # 构建方案
            solution = {
                # 方案名称
                'name': f"方案{i + 1}",
                'description': self._get_solution_description(i + 1, fitness),

                # 素材参数 - 使用传入的精度参数
                'D0': round(individual['D0'], self.d_precision),  # 素材外径
                'T0': round(T0, self.t_precision),  # 素材壁厚
                'L0': round(L0, self.l_precision),  # 素材长度

                # 工艺参数 - 固定为小数点后两位精度
                'Dn': round(self.Dn, 2),  # 抽管外径(已知)
                'D1': round(self.D1, 2),  # 扩口大径(已知)
                'D2': round(self.D1, 2),
                'D3': round(self.D3, 2),  # 直管外径径(已知)

                'L1': 0,  # 扩口段长度
                'L2': 0,
                'L3': round(L3, 2),  #taper长度
                'L4': round(self.L4, 2),  # 直线段长度
                'Ln': round(Ln, 2),  # 普通抽段长度

                'T1': round(self.T1, 2),  # 最大壁厚(已知)
                'T2': round(self.T2, 2),
                'T3': round(self.T3, 2),

                # 优化度
                'fitness': round(fitness, 4),  # 优化度分数

                # 截面积变化率
                'area_change_rate': {
                    'area_change1': round(area_change_ratio1 * 100, 2),
                    'area_change2': round(area_change_ratio2 * 100, 2),
                    'area_change3': round(area_change_ratio3 * 100, 2),
                },
                'extension_ratio':{
                    'outer':round(outer_extension_ratio * 100,2)
                },
            }

            results.append(solution)

        # 如果没有找到有效方案，添加一个默认方案
        if not results:
            default_solution = {
                'name': "默认方案",
                'description': "未找到有效方案，请调整参数范围",
                'D0': round((self.D1 + self.D3) / 2, self.d_precision),
                'T0': round(self.T1, self.t_precision),
                'L0': 0,
                'Dn': 0,
                'D1': round(self.D1, 2),
                'D2': round(self.D1, 2),
                'D3': round(self.D3, 2),
                'L1': 0,
                'L2': 0,
                'L3': 0,
                'L4': 0,
                'Ln':0,
                'T1': round(self.T1, 2),
                'T2': round(self.T2, 2),
                'T3': round(self.T3, 2),
                'fitness': 0,
                'area_change_rate': {'area_change1': 0, 'area_change2': 0, 'area_change3': 0},
                'extension_ratio':{'outer':0}
            }
            results.append(default_solution)

        return results


