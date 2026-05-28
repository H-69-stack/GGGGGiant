"""
Taper Module - Mold classes for EC0120/EC0121 machines.
"""
from datetime import date
from core.normal.molds.base_mold import BaseMoldClass


class EC0120_B000(BaseMoldClass):
    """EC0120 Taper模两瓣 - Two-piece Taper Mold."""

    def __init__(self, tp_length=0, line_data=None):
        super().__init__()
        self.English_name = 'TaperMold2'
        self.Chinese_name = 'Taper模两瓣'
        self.tp_length = tp_length
        self.line_data = line_data or []

    def set_params(self, tube_df_params, external_params, normal_add=False):
        L, D, Lx, Mx, Tx = self._get_params_from_tube(tube_df_params)
        self.parameters['模具名称'] = self.Chinese_name
        self.machine_type = 'EC0120'
        self.parameters['图号'] = external_params['图号']
        self.parameters['%%CD'] = str(round(D, 2))
        self.parameters['TP长度'] = str(self.tp_length)
        self.parameters['件数'] = external_params.get('件数', 1)
        self.parameters['车种规格'] = external_params['车种规格']
        self.parameters['设计者'] = external_params['设计者']
        self.parameters['日期'] = str(date.today())
        self.change = True


class EC0121_B000(BaseMoldClass):
    """EC0121 Taper模四瓣 - Four-piece Taper Mold."""

    def __init__(self, tp_length=0, line_data=None):
        super().__init__()
        self.English_name = 'TaperMold4'
        self.Chinese_name = 'Taper模四瓣'
        self.tp_length = tp_length
        self.line_data = line_data or []

    def set_params(self, tube_df_params, external_params, normal_add=False):
        L, D, Lx, Mx, Tx = self._get_params_from_tube(tube_df_params)
        self.parameters['模具名称'] = self.Chinese_name
        self.machine_type = 'EC0121'
        self.parameters['图号'] = external_params['图号']
        self.parameters['%%CD'] = str(round(D, 2))
        self.parameters['TP长度'] = str(self.tp_length)
        self.parameters['件数'] = external_params.get('件数', 1)
        self.parameters['车种规格'] = external_params['车种规格']
        self.parameters['设计者'] = external_params['设计者']
        self.parameters['日期'] = str(date.today())
        self.change = True


class C000(BaseMoldClass):
    """定位杆 - Position Rod."""

    def __init__(self):
        super().__init__()
        self.English_name = 'PositionRod'
        self.Chinese_name = '定位杆'

    def set_params(self, tube_df_params, external_params, normal_add=False):
        L, D, Lx, Mx, Tx = self._get_params_from_tube(tube_df_params)
        T_max = max(Tx.values()) if Tx else 0
        self.parameters['模具名称'] = self.Chinese_name
        self.machine_type = external_params['图号'].split('-')[0]
        self.parameters['图号'] = external_params['图号']
        self.parameters['%%CD'] = str(round(D - 2 * T_max - 0.2, 2))
        self.parameters['件数'] = external_params.get('件数', 1)
        self.parameters['车种规格'] = external_params['车种规格']
        self.parameters['设计者'] = external_params['设计者']
        self.parameters['日期'] = str(date.today())
        self.change = True


class J000(BaseMoldClass):
    """夹模 - Clamp Mold."""

    def __init__(self, machine_type='EC0120'):
        super().__init__()
        self.English_name = 'ClampMold'
        self.Chinese_name = '夹模'
        self._machine_type = machine_type

    def set_params(self, tube_df_params, external_params, normal_add=False):
        L, D, Lx, Mx, Tx = self._get_params_from_tube(tube_df_params)
        self.parameters['模具名称'] = self.Chinese_name
        self.machine_type = self._machine_type
        self.parameters['图号'] = external_params['图号']
        self.parameters['%%CD'] = str(round(D, 2))
        self.parameters['件数'] = external_params.get('件数', 1)
        self.parameters['车种规格'] = external_params['车种规格']
        self.parameters['设计者'] = external_params['设计者']
        self.parameters['日期'] = str(date.today())
        self.change = True


class E000(BaseMoldClass):
    """后定位模 - Back Position Mold."""

    def __init__(self):
        super().__init__()
        self.English_name = 'BackPositionMold'
        self.Chinese_name = '后定位模'

    def set_params(self, tube_df_params, external_params, normal_add=False):
        L, D, Lx, Mx, Tx = self._get_params_from_tube(tube_df_params)
        self.parameters['模具名称'] = self.Chinese_name
        self.machine_type = external_params['图号'].split('-')[0]
        self.parameters['图号'] = external_params['图号']
        self.parameters['%%CD'] = str(round(D, 2))
        self.parameters['件数'] = external_params.get('件数', 1)
        self.parameters['车种规格'] = external_params['车种规格']
        self.parameters['设计者'] = external_params['设计者']
        self.parameters['日期'] = str(date.today())
        self.change = True


class I000(BaseMoldClass):
    """内定位模 - Inner Position Mold."""

    def __init__(self):
        super().__init__()
        self.English_name = 'InnerPositionMold'
        self.Chinese_name = '内定位模'

    def set_params(self, tube_df_params, external_params, normal_add=False):
        L, D, Lx, Mx, Tx = self._get_params_from_tube(tube_df_params)
        T_max = max(Tx.values()) if Tx else 0
        self.parameters['模具名称'] = self.Chinese_name
        self.machine_type = external_params['图号'].split('-')[0]
        self.parameters['图号'] = external_params['图号']
        self.parameters['%%CD'] = str(round(D - 2 * T_max, 2))
        self.parameters['件数'] = external_params.get('件数', 1)
        self.parameters['车种规格'] = external_params['车种规格']
        self.parameters['设计者'] = external_params['设计者']
        self.parameters['日期'] = str(date.today())
        self.change = True


class H000(BaseMoldClass):
    """拉杆模 - Pull Rod Mold."""

    def __init__(self):
        super().__init__()
        self.English_name = 'PullRodMold'
        self.Chinese_name = '拉杆模'

    def set_params(self, tube_df_params, external_params, normal_add=False):
        L, D, Lx, Mx, Tx = self._get_params_from_tube(tube_df_params)
        T_max = max(Tx.values()) if Tx else 0
        self.parameters['模具名称'] = self.Chinese_name
        self.machine_type = external_params['图号'].split('-')[0]
        self.parameters['图号'] = external_params['图号']
        self.parameters['%%CD'] = str(round(D - 2 * T_max - 1, 2))
        self.parameters['件数'] = external_params.get('件数', 1)
        self.parameters['车种规格'] = external_params['车种规格']
        self.parameters['设计者'] = external_params['设计者']
        self.parameters['日期'] = str(date.today())
        self.change = True
