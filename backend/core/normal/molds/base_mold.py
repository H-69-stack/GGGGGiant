"""
Base Mold Class - shared by all mold types in the Normal module.
Reconstructed from interface patterns in CuttingClipMold, FormingMold, ShrinkTubeMold.
"""
import os
import pandas as pd

try:
    import ezdxf
except ImportError:
    ezdxf = None


class BaseMoldClass:
    """Base class for all mold parameter models."""

    def __init__(self):
        self.English_name = ''
        self.Chinese_name = ''
        self.parameters = {}
        self.change = False
        self.machine_type = ''

    def _get_params_from_tube(self, tube_df_params):
        """Extract tube parameters from DataFrame."""
        params = tube_df_params.to_dict(orient='list')
        if 'Parameter' in params:
            params = dict(zip(params['Parameter'], params['Value']))
        elif '参数' in params:
            params = dict(zip(params['参数'], params['值']))

        D = float(params.get('D', 0))
        L = float(params.get('L', 0))

        Tx = {}
        Mx = {}
        Lx = {}
        for item in params:
            val = params[item]
            try:
                val = float(val)
            except (ValueError, TypeError):
                continue
            if item.startswith('T') and item != 'T':
                Tx[item] = val
            elif item.startswith('M'):
                Mx[item] = val
            elif item.startswith('L') and item != 'L':
                Lx[item] = val

        return L, D, Lx, Mx, Tx

    def set_params(self, tube_df_params, external_params, normal_add=False):
        """Override in subclass to calculate mold parameters."""
        raise NotImplementedError

    def _modify_parameters(self, key, value):
        """Modify a single parameter."""
        if key in self.parameters:
            self.parameters[key] = value

    def get_params(self):
        """Return parameters as DataFrame."""
        return pd.DataFrame({
            'Parameter': list(self.parameters.keys()),
            'Value': list(self.parameters.values())
        })

    def modify_dxf(self):
        """Modify DXF template with current parameters."""
        if ezdxf is None:
            return
        # Subclasses override to modify specific DXF templates

    def save_dxf(self, output_path, filename):
        """Save modified DXF to output path."""
        # Subclasses override with specific DXF save logic
        pass
