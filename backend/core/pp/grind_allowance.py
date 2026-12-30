"""把生效的壁厚数据叠加预留研磨余量（外径周长保持不变）。

研磨余量只增加壁厚：壁厚 = 原壁厚 + 余量；外径周长不修改。
自动读取形线与人工测量形线保存后的生效数据均统一叠加壁厚，并记录
``grind_allowance_mm`` 防止重新加载后再保存时重复累加。
"""
import math

_THICKNESS_KEYS = ('T1', 'T2', 'T3', 'T4')


def _positive_number(value):
    if value is None or value == '':
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or number <= 0:
        return None
    return number


def apply_grind_allowance(results: dict, allowance_mm) -> None:
    """就地为即将保存并传给后续工艺的壁厚叠加余量（外径周长不变）。"""
    allowance = _positive_number(allowance_mm)
    if allowance is None or not isinstance(results, dict):
        return

    def thicker(value):
        number = _positive_number(value)
        if number is None:
            return value
        return round(number + allowance, 3)

    seen = set()
    for key in ('wall_thickness_data', 'centerline_perimeter_data'):
        rows = results.get(key)
        if not isinstance(rows, list) or id(rows) in seen:
            continue
        seen.add(id(rows))
        for row in rows:
            if not isinstance(row, dict):
                continue
            if '壁厚(mm)' in row:
                row['壁厚(mm)'] = thicker(row.get('壁厚(mm)'))

    manual = results.get('manual_segments')
    if isinstance(manual, dict):
        thicknesses = manual.get('thicknesses')
        if isinstance(thicknesses, list):
            manual['thicknesses'] = [thicker(value) for value in thicknesses]
        for point in manual.get('final_curve') or []:
            if isinstance(point, dict) and 'wall_thickness' in point:
                point['wall_thickness'] = thicker(point.get('wall_thickness'))
        for point in manual.get('perimeter_curve') or []:
            if isinstance(point, dict) and 'wall_thickness' in point:
                point['wall_thickness'] = thicker(point.get('wall_thickness'))

    qa = results.get('qa')
    wall_info = qa.get('wall_thickness') if isinstance(qa, dict) else None
    if isinstance(wall_info, dict):
        for bucket in ('parsed', 'values'):
            data = wall_info.get(bucket)
            if not isinstance(data, dict):
                continue
            for key in _THICKNESS_KEYS:
                if key in data:
                    data[key] = thicker(data.get(key))

    segments = results.get('segments')
    if isinstance(segments, dict):
        for key in _THICKNESS_KEYS:
            if key in segments:
                segments[key] = thicker(segments.get(key))

    prev = _positive_number(results.get('grind_allowance_mm')) or 0.0
    results['grind_allowance_mm'] = round(prev + allowance, 3)
