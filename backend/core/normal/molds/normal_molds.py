"""
Normal Module - Mold classes for DC0124, DC0121, DC0125 machines.
"""
from datetime import date
from .base_mold import BaseMoldClass

# Size lookup table shared by ADIE and DIEO
D_TO_D2_TABLE = {
    (12, 15): 25, (15, 20): 30, (20, 25): 35, (25, 30): 50,
    (30, 38): 60, (38, 45): 70, (45, 52): 80, (52, 60): 90,
    (60, 69): 100, (69, 75): 110, (75, 85): 120, (85, 95): 130,
    (95, 105): 140, (105, 115): 150,
}


def lookup_d2(d_value):
    """Lookup d2 value from D size table."""
    d = float(d_value)
    for (low, high), d2 in D_TO_D2_TABLE.items():
        if low <= d < high:
            return d2
    return 0


class ADIE(BaseMoldClass):
    """缩管模 - Shrink Tube Mold (shared by all machines)."""

    def __init__(self):
        super().__init__()
        self.English_name = 'ShrinkTubeMold'
        self.Chinese_name = '缩管模'

    def set_params(self, tube_df_params, external_params, normal_add=False):
        L, D, Lx, Mx, Tx = self._get_params_from_tube(tube_df_params)
        offset = 0.3 if normal_add else 0

        self.parameters['模具名称'] = self.Chinese_name
        self.machine_type = external_params['图号'].split('-')[0]
        self.parameters['图号'] = external_params['图号']
        self.parameters['%%CD'] = str(round(D + offset, 2))
        self.parameters['%%Cd'] = str(round(D + 5.55 + offset, 2))
        self.parameters['%%Cd1'] = str(round(D + 11.25 + offset, 2))
        self.parameters['%%Cd2'] = lookup_d2(D + offset)
        self.parameters['件数'] = external_params['件数']
        self.parameters['成品直径'] = '实抽' + str(D)
        self.parameters['车种规格'] = external_params['车种规格']
        self.parameters['设计者'] = external_params['设计者']
        self.parameters['日期'] = str(date.today())
        self.change = True


class DIEO(BaseMoldClass):
    """成型模 - Forming Mold (shared by all machines)."""

    def __init__(self):
        super().__init__()
        self.English_name = 'FormingMold'
        self.Chinese_name = '成型模'

    def set_params(self, tube_df_params, external_params, normal_add=False):
        L, D, Lx, Mx, Tx = self._get_params_from_tube(tube_df_params)
        # Forming mold never adds 0.3
        self.parameters['模具名称'] = self.Chinese_name
        self.machine_type = external_params['图号'].split('-')[0]
        self.parameters['图号'] = external_params['图号']
        self.parameters['%%CD'] = str(round(D, 2))
        self.parameters['%%Cd'] = str(round(D + 5.55, 2))
        self.parameters['%%Cd1'] = str(round(D + 11.25, 2))
        self.parameters['%%Cd2'] = lookup_d2(D)
        self.parameters['件数'] = external_params['件数']
        self.parameters['成品直径'] = '实抽' + str(D)
        self.parameters['车种规格'] = external_params['车种规格']
        self.parameters['设计者'] = external_params['设计者']
        self.parameters['日期'] = str(date.today())
        self.change = True


class ADBT(BaseMoldClass):
    """抽管芯轴 - Shrink Tube Mandrel (shared by all machines)."""

    def __init__(self):
        super().__init__()
        self.English_name = 'ShrinkTubeMandrel'
        self.Chinese_name = '抽管芯轴'

    def set_params(self, tube_df_params, external_params, normal_add=False):
        L, D, Lx, Mx, Tx = self._get_params_from_tube(tube_df_params)
        T_max = max(Tx.values()) if Tx else 0
        offset = 0.3 if normal_add else 0

        self.parameters['模具名称'] = self.Chinese_name
        self.machine_type = external_params['图号'].split('-')[0]
        self.parameters['图号'] = external_params['图号']
        # Mandrel diameter = D - 2*T + offset
        self.parameters['%%CD'] = str(round(D - 2 * T_max + offset, 2))
        self.parameters['件数'] = external_params['件数']
        self.parameters['车种规格'] = external_params['车种规格']
        self.parameters['设计者'] = external_params['设计者']
        self.parameters['日期'] = str(date.today())
        self.change = True


# === DC0124 Specific Molds ===

class DC0124_AD03(BaseMoldClass):
    """DC0124 裁剪夹模 - Cutting Clip Mold."""

    def __init__(self):
        super().__init__()
        self.English_name = 'CuttingClipMold'
        self.Chinese_name = '裁剪夹模'

    def set_params(self, tube_df_params, external_params, normal_add=False):
        L, D, Lx, Mx, Tx = self._get_params_from_tube(tube_df_params)
        self.parameters['模具名称'] = self.Chinese_name
        self.machine_type = external_params['图号'].split('-')[0]
        self.parameters['图号'] = external_params['图号']
        self.parameters['%%CD'] = str(D)
        self.parameters['件数'] = external_params['件数']
        self.parameters['车种规格'] = external_params['车种规格']
        self.parameters['设计者'] = external_params['设计者']
        self.parameters['日期'] = str(date.today())
        self.change = True


class DC0124_AD03_(BaseMoldClass):
    """DC0124 裁剪夹模_ - Extra cutting clip (different thickness)."""

    def __init__(self):
        super().__init__()
        self.English_name = 'CuttingClipMold_'
        self.Chinese_name = '裁剪夹模_'

    def set_params(self, tube_df_params, external_params, normal_add=False):
        L, D, Lx, Mx, Tx = self._get_params_from_tube(tube_df_params)
        t_values = sorted(Tx.values())
        diff = abs(t_values[-1] - t_values[-2]) if len(t_values) >= 2 else 0
        self.parameters['模具名称'] = self.Chinese_name
        self.machine_type = external_params['图号'].split('-')[0]
        self.parameters['图号'] = external_params['图号']
        self.parameters['%%CD'] = str(D + diff)
        self.parameters['件数'] = external_params['件数']
        self.parameters['车种规格'] = external_params['车种规格']
        self.parameters['设计者'] = external_params['设计者']
        self.parameters['日期'] = str(date.today())
        self.change = True


class DC0124_AD01(BaseMoldClass):
    """DC0124 抽管退料模 - Shrink Tube Unloading Mold."""

    def __init__(self):
        super().__init__()
        self.English_name = 'ShrinkTubeUnloadingMold'
        self.Chinese_name = '抽管退料模'

    def set_params(self, tube_df_params, external_params, normal_add=False):
        L, D, Lx, Mx, Tx = self._get_params_from_tube(tube_df_params)
        offset = 0.3 if normal_add else 0
        self.parameters['模具名称'] = self.Chinese_name
        self.machine_type = external_params['图号'].split('-')[0]
        self.parameters['图号'] = external_params['图号']
        self.parameters['%%CD'] = str(round(D + offset, 2))
        self.parameters['件数'] = external_params['件数']
        self.parameters['车种规格'] = external_params['车种规格']
        self.parameters['设计者'] = external_params['设计者']
        self.parameters['日期'] = str(date.today())
        self.change = True


class DC0124_AD02(BaseMoldClass):
    """DC0124 成型退料模 - Forming Unloading Mold."""

    def __init__(self):
        super().__init__()
        self.English_name = 'FormingUnloadingMold'
        self.Chinese_name = '成型退料模'

    def set_params(self, tube_df_params, external_params, normal_add=False):
        L, D, Lx, Mx, Tx = self._get_params_from_tube(tube_df_params)
        self.parameters['模具名称'] = self.Chinese_name
        self.machine_type = external_params['图号'].split('-')[0]
        self.parameters['图号'] = external_params['图号']
        self.parameters['%%CD'] = str(round(D, 2))
        self.parameters['件数'] = external_params['件数']
        self.parameters['车种规格'] = external_params['车种规格']
        self.parameters['设计者'] = external_params['设计者']
        self.parameters['日期'] = str(date.today())
        self.change = True


class DC0124_SS01(BaseMoldClass):
    """DC0124 成型芯轴 - Forming Mandrel."""

    def __init__(self):
        super().__init__()
        self.English_name = 'FormingMandrel'
        self.Chinese_name = '成型芯轴'

    def set_params(self, tube_df_params, external_params, normal_add=False):
        L, D, Lx, Mx, Tx = self._get_params_from_tube(tube_df_params)
        T_max = max(Tx.values()) if Tx else 0
        self.parameters['模具名称'] = self.Chinese_name
        self.machine_type = external_params['图号'].split('-')[0]
        self.parameters['图号'] = external_params['图号']
        self.parameters['%%CD'] = str(round(D - 2 * T_max, 2))
        self.parameters['件数'] = external_params['件数']
        self.parameters['车种规格'] = external_params['车种规格']
        self.parameters['设计者'] = external_params['设计者']
        self.parameters['日期'] = str(date.today())
        self.change = True


# === DC0121 Specific Molds ===

class DC0121_AD03(BaseMoldClass):
    """DC0121 裁剪夹模1."""

    def __init__(self):
        super().__init__()
        self.English_name = 'CuttingClipMold1'
        self.Chinese_name = '裁剪夹模1'

    def set_params(self, tube_df_params, external_params, normal_add=False):
        L, D, Lx, Mx, Tx = self._get_params_from_tube(tube_df_params)
        self.parameters['模具名称'] = self.Chinese_name
        self.machine_type = external_params['图号'].split('-')[0]
        self.parameters['图号'] = external_params['图号']
        self.parameters['%%CD'] = str(D)
        self.parameters['A'] = '70'
        self.parameters['件数'] = external_params['件数']
        self.parameters['车种规格'] = external_params['车种规格']
        self.parameters['设计者'] = external_params['设计者']
        self.parameters['日期'] = str(date.today())
        self.change = True


class DC0121_AD04(BaseMoldClass):
    """DC0121 裁剪夹模2."""

    def __init__(self):
        super().__init__()
        self.English_name = 'CuttingClipMold2'
        self.Chinese_name = '裁剪夹模2'

    def set_params(self, tube_df_params, external_params, normal_add=False):
        L, D, Lx, Mx, Tx = self._get_params_from_tube(tube_df_params)
        self.parameters['模具名称'] = self.Chinese_name
        self.machine_type = external_params['图号'].split('-')[0]
        self.parameters['图号'] = external_params['图号']
        self.parameters['%%CD'] = str(D)
        self.parameters['A'] = '70'
        self.parameters['件数'] = external_params['件数']
        self.parameters['车种规格'] = external_params['车种规格']
        self.parameters['设计者'] = external_params['设计者']
        self.parameters['日期'] = str(date.today())
        self.change = True


class DC0121_AD01(BaseMoldClass):
    """DC0121 抽管退料模."""

    def __init__(self):
        super().__init__()
        self.English_name = 'ShrinkTubeUnloadingMold'
        self.Chinese_name = '抽管退料模'

    def set_params(self, tube_df_params, external_params, normal_add=False):
        L, D, Lx, Mx, Tx = self._get_params_from_tube(tube_df_params)
        offset = 0.3 if normal_add else 0
        self.parameters['模具名称'] = self.Chinese_name
        self.machine_type = external_params['图号'].split('-')[0]
        self.parameters['图号'] = external_params['图号']
        self.parameters['%%CD'] = str(round(D + offset, 2))
        self.parameters['件数'] = external_params['件数']
        self.parameters['车种规格'] = external_params['车种规格']
        self.parameters['设计者'] = external_params['设计者']
        self.parameters['日期'] = str(date.today())
        self.change = True


class DC0121_AD02(BaseMoldClass):
    """DC0121 成型退料模."""

    def __init__(self):
        super().__init__()
        self.English_name = 'FormingUnloadingMold'
        self.Chinese_name = '成型退料模'

    def set_params(self, tube_df_params, external_params, normal_add=False):
        L, D, Lx, Mx, Tx = self._get_params_from_tube(tube_df_params)
        self.parameters['模具名称'] = self.Chinese_name
        self.machine_type = external_params['图号'].split('-')[0]
        self.parameters['图号'] = external_params['图号']
        self.parameters['%%CD'] = str(round(D, 2))
        self.parameters['件数'] = external_params['件数']
        self.parameters['车种规格'] = external_params['车种规格']
        self.parameters['设计者'] = external_params['设计者']
        self.parameters['日期'] = str(date.today())
        self.change = True


class DC0121_SS01(BaseMoldClass):
    """DC0121 成型芯轴."""

    def __init__(self):
        super().__init__()
        self.English_name = 'FormingMandrel'
        self.Chinese_name = '成型芯轴'

    def set_params(self, tube_df_params, external_params, normal_add=False):
        L, D, Lx, Mx, Tx = self._get_params_from_tube(tube_df_params)
        T_max = max(Tx.values()) if Tx else 0
        self.parameters['模具名称'] = self.Chinese_name
        self.machine_type = external_params['图号'].split('-')[0]
        self.parameters['图号'] = external_params['图号']
        self.parameters['%%CD'] = str(round(D - 2 * T_max, 2))
        self.parameters['件数'] = external_params['件数']
        self.parameters['车种规格'] = external_params['车种规格']
        self.parameters['设计者'] = external_params['设计者']
        self.parameters['日期'] = str(date.today())
        self.change = True


# === DC0125 Specific Molds ===

class DC0125_AD07(BaseMoldClass):
    """DC0125 裁剪夹模."""

    def __init__(self):
        super().__init__()
        self.English_name = 'CuttingClipMold'
        self.Chinese_name = '裁剪夹模'

    def set_params(self, tube_df_params, external_params, normal_add=False):
        L, D, Lx, Mx, Tx = self._get_params_from_tube(tube_df_params)
        self.parameters['模具名称'] = self.Chinese_name
        self.machine_type = external_params['图号'].split('-')[0]
        self.parameters['图号'] = external_params['图号']
        self.parameters['%%CD'] = str(D)
        self.parameters['件数'] = external_params['件数']
        self.parameters['车种规格'] = external_params['车种规格']
        self.parameters['设计者'] = external_params['设计者']
        self.parameters['日期'] = str(date.today())
        self.change = True


class DC0125_AD06_F(BaseMoldClass):
    """DC0125 成型退料模."""

    def __init__(self):
        super().__init__()
        self.English_name = 'FormingUnloadingMold'
        self.Chinese_name = '成型退料模'

    def set_params(self, tube_df_params, external_params, normal_add=False):
        L, D, Lx, Mx, Tx = self._get_params_from_tube(tube_df_params)
        self.parameters['模具名称'] = self.Chinese_name
        self.machine_type = external_params['图号'].split('-')[0]
        self.parameters['图号'] = external_params['图号']
        self.parameters['%%CD'] = str(round(D, 2))
        self.parameters['件数'] = external_params['件数']
        self.parameters['车种规格'] = external_params['车种规格']
        self.parameters['设计者'] = external_params['设计者']
        self.parameters['日期'] = str(date.today())
        self.change = True


class DC0125_AD06_S(BaseMoldClass):
    """DC0125 抽管退料模."""

    def __init__(self):
        super().__init__()
        self.English_name = 'ShrinkTubeUnloadingMold'
        self.Chinese_name = '抽管退料模'

    def set_params(self, tube_df_params, external_params, normal_add=False):
        L, D, Lx, Mx, Tx = self._get_params_from_tube(tube_df_params)
        offset = 0.3 if normal_add else 0
        self.parameters['模具名称'] = self.Chinese_name
        self.machine_type = external_params['图号'].split('-')[0]
        self.parameters['图号'] = external_params['图号']
        self.parameters['%%CD'] = str(round(D + offset, 2))
        self.parameters['件数'] = external_params['件数']
        self.parameters['车种规格'] = external_params['车种规格']
        self.parameters['设计者'] = external_params['设计者']
        self.parameters['日期'] = str(date.today())
        self.change = True


class DC0125_SS01(BaseMoldClass):
    """DC0125 成型芯轴."""

    def __init__(self):
        super().__init__()
        self.English_name = 'FormingMandrel'
        self.Chinese_name = '成型芯轴'

    def set_params(self, tube_df_params, external_params, normal_add=False):
        L, D, Lx, Mx, Tx = self._get_params_from_tube(tube_df_params)
        T_max = max(Tx.values()) if Tx else 0
        self.parameters['模具名称'] = self.Chinese_name
        self.machine_type = external_params['图号'].split('-')[0]
        self.parameters['图号'] = external_params['图号']
        self.parameters['%%CD'] = str(round(D - 2 * T_max, 2))
        self.parameters['件数'] = external_params['件数']
        self.parameters['车种规格'] = external_params['车种规格']
        self.parameters['设计者'] = external_params['设计者']
        self.parameters['日期'] = str(date.today())
        self.change = True
