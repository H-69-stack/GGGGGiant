"""
TP Module - Mold classes for DC0128 machine.
"""
from datetime import date
from core.normal.molds.base_mold import BaseMoldClass


class DC0128_AD01(BaseMoldClass):
    """DC0128 裁剪夹模1 - Cutting Clip Mold 1."""

    def __init__(self):
        super().__init__()
        self.English_name = 'CuttingClipMold1'
        self.Chinese_name = '裁剪夹模1'

    def set_params(self, tube_df_params, external_params, normal_add=False):
        L, D, Lx, Mx, Tx = self._get_params_from_tube(tube_df_params)
        self.parameters['模具名称'] = self.Chinese_name
        self.machine_type = 'DC0128'
        self.parameters['图号'] = external_params['图号']
        self.parameters['%%CD'] = str(round(D, 2))
        self.parameters['件数'] = external_params.get('件数', 1)
        self.parameters['车种规格'] = external_params['车种规格']
        self.parameters['设计者'] = external_params['设计者']
        self.parameters['日期'] = str(date.today())
        self.change = True


class DC0128_AD01_(BaseMoldClass):
    """DC0128 裁剪夹模2 - Cutting Clip Mold 2."""

    def __init__(self):
        super().__init__()
        self.English_name = 'CuttingClipMold2'
        self.Chinese_name = '裁剪夹模2'

    def set_params(self, tube_df_params, external_params, normal_add=False):
        L, D, Lx, Mx, Tx = self._get_params_from_tube(tube_df_params)
        T_D = float(Tx.get('T_D', D)) if 'T_D' in Tx else D
        self.parameters['模具名称'] = self.Chinese_name
        self.machine_type = 'DC0128'
        self.parameters['图号'] = external_params['图号']
        self.parameters['%%CD'] = str(round(T_D, 2))
        self.parameters['件数'] = external_params.get('件数', 1)
        self.parameters['车种规格'] = external_params['车种规格']
        self.parameters['设计者'] = external_params['设计者']
        self.parameters['日期'] = str(date.today())
        self.change = True


class DC0128_ADIE(BaseMoldClass):
    """DC0128 抽套模 - Draw Mold."""

    def __init__(self):
        super().__init__()
        self.English_name = 'DrawMold'
        self.Chinese_name = '抽套模'

    def set_params(self, tube_df_params, external_params, normal_add=False):
        L, D, Lx, Mx, Tx = self._get_params_from_tube(tube_df_params)
        self.parameters['模具名称'] = self.Chinese_name
        self.machine_type = 'DC0128'
        self.parameters['图号'] = external_params['图号']
        self.parameters['%%CD'] = str(round(D, 2))
        self.parameters['%%Cd'] = str(round(D + 5.55, 2))
        self.parameters['%%Cd1'] = str(round(D + 11.25, 2))
        self.parameters['件数'] = external_params.get('件数', 1)
        self.parameters['车种规格'] = external_params['车种规格']
        self.parameters['设计者'] = external_params['设计者']
        self.parameters['日期'] = str(date.today())
        self.change = True


class DC0128_ADIE_(BaseMoldClass):
    """DC0128 成型抽套模 - Forming Mold."""

    def __init__(self):
        super().__init__()
        self.English_name = 'FormingMold'
        self.Chinese_name = '成型抽套模'

    def set_params(self, tube_df_params, external_params, normal_add=False):
        L, D, Lx, Mx, Tx = self._get_params_from_tube(tube_df_params)
        self.parameters['模具名称'] = self.Chinese_name
        self.machine_type = 'DC0128'
        self.parameters['图号'] = external_params['图号']
        # Forming uses D+1mm for the profile line
        self.parameters['%%CD'] = str(round(D + 1, 2))
        self.parameters['%%Cd'] = str(round(D + 1 + 5.55, 2))
        self.parameters['%%Cd1'] = str(round(D + 1 + 11.25, 2))
        self.parameters['件数'] = external_params.get('件数', 1)
        self.parameters['车种规格'] = external_params['车种规格']
        self.parameters['设计者'] = external_params['设计者']
        self.parameters['日期'] = str(date.today())
        self.change = True


class DC0128_ADBT(BaseMoldClass):
    """DC0128 抽管芯轴 - Shrink Tube Mandrel."""

    def __init__(self, interference_length=0):
        super().__init__()
        self.English_name = 'ShrinkTubeMandrel'
        self.Chinese_name = '抽管芯轴'
        self.interference_length = interference_length

    def set_params(self, tube_df_params, external_params, normal_add=False):
        L, D, Lx, Mx, Tx = self._get_params_from_tube(tube_df_params)
        T_max = max(Tx.values()) if Tx else 0
        self.parameters['模具名称'] = self.Chinese_name
        self.machine_type = 'DC0128'
        self.parameters['图号'] = external_params['图号']
        self.parameters['%%CD'] = str(round(D - 2 * T_max, 2))
        self.parameters['干涉长度'] = str(self.interference_length)
        self.parameters['件数'] = external_params.get('件数', 1)
        self.parameters['车种规格'] = external_params['车种规格']
        self.parameters['设计者'] = external_params['设计者']
        self.parameters['日期'] = str(date.today())
        self.change = True


class DC0128_ADBT_(BaseMoldClass):
    """DC0128 成型抽管芯轴 - Forming Mandrel."""

    def __init__(self):
        super().__init__()
        self.English_name = 'FormingMandrel'
        self.Chinese_name = '成型抽管芯轴'

    def set_params(self, tube_df_params, external_params, normal_add=False):
        L, D, Lx, Mx, Tx = self._get_params_from_tube(tube_df_params)
        T_max = max(Tx.values()) if Tx else 0
        self.parameters['模具名称'] = self.Chinese_name
        self.machine_type = 'DC0128'
        self.parameters['图号'] = external_params['图号']
        # Forming mandrel uses D+1mm profile
        self.parameters['%%CD'] = str(round(D + 1 - 2 * T_max, 2))
        self.parameters['件数'] = external_params.get('件数', 1)
        self.parameters['车种规格'] = external_params['车种规格']
        self.parameters['设计者'] = external_params['设计者']
        self.parameters['日期'] = str(date.today())
        self.change = True


class DC0128_AD04(BaseMoldClass):
    """DC0128 抽管退料模 - Unloading Mold."""

    def __init__(self):
        super().__init__()
        self.English_name = 'UnloadingMold'
        self.Chinese_name = '抽管退料模'

    def set_params(self, tube_df_params, external_params, normal_add=False):
        L, D, Lx, Mx, Tx = self._get_params_from_tube(tube_df_params)
        self.parameters['模具名称'] = self.Chinese_name
        self.machine_type = 'DC0128'
        self.parameters['图号'] = external_params['图号']
        self.parameters['%%CD'] = str(round(D, 2))
        self.parameters['件数'] = external_params.get('件数', 1)
        self.parameters['车种规格'] = external_params['车种规格']
        self.parameters['设计者'] = external_params['设计者']
        self.parameters['日期'] = str(date.today())
        self.change = True
