"""Compute TP/Taper profile lines from centerline-perimeter data (ported from old program)."""
from __future__ import annotations

import numpy as np
import pandas as pd


def _normalize_centerline_df(centerline_perimeter_data) -> pd.DataFrame:
    if centerline_perimeter_data is None:
        return pd.DataFrame()
    if isinstance(centerline_perimeter_data, list):
        data = pd.DataFrame(centerline_perimeter_data)
    else:
        data = centerline_perimeter_data.copy()

    if data.empty:
        return data

    if '中心线位置(mm)' in data.columns and '中心线长度(mm)' not in data.columns:
        data = data.rename(columns={'中心线位置(mm)': '中心线长度(mm)'})
    if '截面周长(mm)' in data.columns and '外径周长(mm)' not in data.columns:
        data = data.rename(columns={'截面周长(mm)': '外径周长(mm)'})
    return data


def _param_value(tube_params, key: str, default: float = 0.0) -> float:
    if isinstance(tube_params, list):
        for row in tube_params:
            name = row.get('参数') or row.get('Parameter')
            if name == key:
                try:
                    return float(row.get('值') if row.get('值') is not None else row.get('Value') or default)
                except (TypeError, ValueError):
                    return default
    elif isinstance(tube_params, dict):
        try:
            return float(tube_params.get(key) or default)
        except (TypeError, ValueError):
            return default
    return default


def _find_closest_length(perimeter: float, data: pd.DataFrame) -> float:
    distances = np.abs(data['外径周长(mm)'] - perimeter)
    closest_index = int(np.argmin(distances))
    return float(data.iloc[closest_index]['中心线长度(mm)'])


def _detect_tp_segment_from_perimeter(data: pd.DataFrame):
    """
    从 perimeter data 自身检测 TP 段（直径从大到小的过渡区域）。

    TP 管的 perimeter 曲线特征：
      - 大端（大直径）→ 逐渐减小（锥形过渡区）→ 小端（小直径）→ 直管段
    我们通过"直径减小幅度超过 5% 的连续区域"来定位 TP 段。

    Returns:
        dict with keys: start_z, end_z, start_perim, end_perim, or None if not found
    """
    z = data['中心线长度(mm)'].values.astype(float)
    p = data['外径周长(mm)'].values.astype(float)
    diam = p / np.pi

    # 去重 + 排序
    order = np.argsort(z)
    z, diam = z[order], diam[order]
    _, uidx = np.unique(z, return_index=True)
    z, diam = z[np.sort(uidx)], diam[np.sort(uidx)]

    if len(z) < 5:
        return None

    # 计算直径的变化率（相邻点差分 / 局部平均）
    d_diam = np.diff(diam)
    # 平滑一下避免噪声
    d_smooth = np.convolve(d_diam, np.ones(5) / 5, mode='same')

    # TP 段的特征：直径在某个区域持续减小（d_smooth < 0）
    is_decreasing = d_smooth < -0.02  # 每 mm 直径减小 > 0.02mm

    if not np.any(is_decreasing):
        return None

    # 找到最长的连续递减区间
    runs = []
    start = None
    for i, dec in enumerate(is_decreasing):
        if dec and start is None:
            start = i
        elif not dec and start is not None:
            runs.append((start, i))
            start = None
    if start is not None:
        runs.append((start, len(is_decreasing)))

    if not runs:
        return None

    # 选最长的递减区间
    best = max(runs, key=lambda r: r[1] - r[0])
    # 扩展一点点到非递减区域
    seg_start_idx = max(0, best[0] - 1)
    seg_end_idx = min(len(z) - 1, best[1])

    return {
        'start_z': float(z[seg_start_idx]),
        'end_z': float(z[seg_end_idx]),
        'start_diam': float(diam[seg_start_idx]),
        'end_diam': float(diam[seg_end_idx]),
        'start_perim': float(p[np.argsort(data['中心线长度(mm)'].values.astype(float))[seg_start_idx]]
                              if False else z[seg_start_idx] * np.pi / np.pi),  # placeholder, not used
    }


def _detect_tp_segment_auto(data: pd.DataFrame):
    """
    自动从 perimeter data 检测 TP 段端点。
    Returns (start_z, end_z, start_diam, end_diam) 或 None。
    """
    z = data['中心线长度(mm)'].values.astype(float)
    p = data['外径周长(mm)'].values.astype(float)
    diam = p / np.pi

    order = np.argsort(z)
    z, diam = z[order], diam[order]
    _, uidx = np.unique(z, return_index=True)
    z, diam = z[np.sort(uidx)], diam[np.sort(uidx)]

    if len(z) < 5:
        return None

    # 计算直径差分（平滑）
    d_diam = np.diff(diam)
    d_smooth = np.convolve(d_diam, np.ones(5) / 5, mode='same')
    is_dec = d_smooth < -0.02

    if not np.any(is_dec):
        return None

    # 找最长递减区间
    runs = []
    start = None
    for i, dec in enumerate(is_dec):
        if dec and start is None:
            start = i
        elif not dec and start is not None:
            runs.append((start, i))
            start = None
    if start is not None:
        runs.append((start, len(is_dec)))

    best = max(runs, key=lambda r: r[1] - r[0])
    seg_start_idx = max(0, best[0] - 1)
    seg_end_idx = min(len(z) - 1, best[1])

    return (float(z[seg_start_idx]), float(z[seg_end_idx]),
            float(diam[seg_start_idx]), float(diam[seg_end_idx]))


def compute_tp_profile(centerline_perimeter_data, tube_params):
    """Return TP profile points and endpoint lengths."""
    data = _normalize_centerline_df(centerline_perimeter_data)
    if data.empty or '中心线长度(mm)' not in data.columns or '外径周长(mm)' not in data.columns:
        return {'success': False, 'message': '中心线周长数据无效'}

    try:
        t_d = _param_value(tube_params, 'T_D')
        d = _param_value(tube_params, 'D')
        t_d_perimeter = t_d * np.pi
        d_perimeter = d * np.pi

        # 先尝试从 perimeter data 自动检测 TP 段
        auto_seg = _detect_tp_segment_auto(data)
        tp_segment_source = 'auto'

        # 用 tube_params 去找对应点
        t_d_length = _find_closest_length(t_d_perimeter, data)
        d_length = _find_closest_length(d_perimeter, data)

        # 如果两者太近（< 5mm），说明 tube_params 的 T_D/D 和 perimeter data 不匹配
        # 改用自动检测的 TP 段
        if abs(t_d_length - d_length) < 5.0 and auto_seg is not None:
            tp_segment_source = 'auto'
            t_d_length, d_length = auto_seg[0], auto_seg[1]
            t_d, d = auto_seg[2], auto_seg[3]
            t_d_perimeter = t_d * np.pi
            d_perimeter = d * np.pi
        elif abs(t_d_length - d_length) < 5.0:
            # 无法自动检测，退回到整个数据的合理区间
            tp_segment_source = 'full_range'
            z_vals = data['中心线长度(mm)'].values.astype(float)
            p_vals = data['外径周长(mm)'].values.astype(float)
            # 去掉首尾各 5% 的异常值
            n = len(z_vals)
            trim = max(1, int(n * 0.05))
            order = np.argsort(z_vals)
            z_trim, p_trim = z_vals[order][trim:-trim] if n > 2 * trim else z_vals[order], p_vals[order][trim:-trim] if n > 2 * trim else p_vals[order]
            if len(z_trim) < 2:
                return {'success': False, 'message': '外径周长数据点不足，无法确定TP段'}
            # 取直径变化最大的区域
            diam_trim = p_trim / np.pi
            d_diff = np.abs(np.diff(diam_trim))
            if len(d_diff) > 0 and np.max(d_diff) > 0.1:
                max_idx = int(np.argmax(d_diff))
                t_d_length = float(z_trim[max_idx])
                d_length = float(z_trim[max_idx + 1])
                t_d, d = float(diam_trim[max_idx]), float(diam_trim[max_idx + 1])
                t_d_perimeter, d_perimeter = t_d * np.pi, d * np.pi
            else:
                # 取最大值和最小值位置
                max_p_idx, min_p_idx = int(np.argmax(p_trim)), int(np.argmin(p_trim))
                if max_p_idx < min_p_idx:
                    t_d_length, d_length = float(z_trim[max_p_idx]), float(z_trim[min_p_idx])
                    t_d, d = float(diam_trim[max_p_idx]), float(diam_trim[min_p_idx])
                else:
                    t_d_length, d_length = float(z_trim[min_p_idx]), float(z_trim[max_p_idx])
                    t_d, d = float(diam_trim[min_p_idx]), float(diam_trim[max_p_idx])
                t_d_perimeter, d_perimeter = t_d * np.pi, d * np.pi

        # 收集所有在 [min_perim, max_perim] 区间内的数据点（TP 段轮廓）
        filtered = data[
            (data['外径周长(mm)'] >= min(t_d_perimeter, d_perimeter) - 0.5)
            & (data['外径周长(mm)'] <= max(t_d_perimeter, d_perimeter) + 0.5)
        ].copy()
        filtered.loc[:, '直径(mm)'] = filtered.loc[:, '外径周长(mm)'] / np.pi

        result_data = pd.DataFrame({
            '中心线长度(mm)': [t_d_length, d_length],
            '直径(mm)': [t_d, d],
        }, index=['T_D', 'D'])
        result_data = pd.concat(
            [result_data, filtered[['中心线长度(mm)', '直径(mm)']]],
            ignore_index=True,
        )
        result_data = result_data.sort_values(by='直径(mm)', ascending=True).reset_index(drop=True)

        min_center_length = result_data['中心线长度(mm)'].min()
        result_data['中心线长度(mm)'] = result_data['中心线长度(mm)'] - min_center_length + 9
        result_data['直径(mm)'] = result_data['直径(mm)'][::-1].values
        result_data['中心线长度(mm)'] = result_data['中心线长度(mm)'][::-1].values
        result_data = result_data.rename(columns={'中心线长度(mm)': 'X', '直径(mm)': 'Y'})

        t_l = float(abs(t_d_length - d_length))
        return {
            'success': True,
            'profile_data': result_data.to_dict(orient='records'),
            'T_D_length': t_d_length,
            'D_length': d_length,
            'T_D_diam': t_d,
            'D_diam': d,
            'T_L': t_l,
            'TP_segment_length': t_l,
            'TP_segment_source': tp_segment_source,
        }
    except Exception as exc:
        return {'success': False, 'message': str(exc)}


def compute_taper_profile(centerline_perimeter_data, tube_params):
    """Return Taper line_data (X/Y) and endpoint lengths."""
    data = _normalize_centerline_df(centerline_perimeter_data)
    if data.empty or '中心线长度(mm)' not in data.columns or '外径周长(mm)' not in data.columns:
        return {'success': False, 'message': '中心线周长数据无效'}

    try:
        b_d = _param_value(tube_params, 'B_D')
        m_d = _param_value(tube_params, 'm_D')
        b_d_perimeter = b_d * np.pi
        m_d_perimeter = m_d * np.pi

        b_d_length = _find_closest_length(b_d_perimeter, data)
        m_d_length = _find_closest_length(m_d_perimeter, data)

        filtered = data[
            (data['外径周长(mm)'] >= min(b_d_perimeter, m_d_perimeter))
            & (data['外径周长(mm)'] <= max(b_d_perimeter, m_d_perimeter))
        ].copy()
        filtered.loc[:, '直径(mm)'] = filtered.loc[:, '外径周长(mm)'] / np.pi

        taper_result = filtered[['中心线长度(mm)', '直径(mm)']].copy()
        taper_result = taper_result.sort_values(by='中心线长度(mm)').reset_index(drop=True)
        min_length = taper_result['中心线长度(mm)'].min()
        taper_result['中心线长度(mm)'] = taper_result['中心线长度(mm)'] - min_length
        taper_result = taper_result.drop_duplicates(subset=['直径(mm)'], keep='first')
        taper_result = taper_result.rename(columns={'中心线长度(mm)': 'X', '直径(mm)': 'Y'})
        taper_result = taper_result.round({'X': 2, 'Y': 3}).sort_values(by='X').reset_index(drop=True)

        return {
            'success': True,
            'line_data': taper_result.to_dict(orient='records'),
            'm_D_length': m_d_length,
            'B_D_length': b_d_length,
        }
    except Exception as exc:
        return {'success': False, 'message': str(exc)}
