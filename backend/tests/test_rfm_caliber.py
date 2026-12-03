# -*- coding: utf-8 -*-
"""RFM 端部口径（c1 / v1）准备的纯逻辑测试。

不依赖 OCP、FreeCAD 或真实管件测量：只校验源件解析、缓存路径分流、
缓存命中快捷路径与非法输入，避免把 RFM 页面接回去时再出现口径错配。
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from api import rfm


def test_design_part_prefers_source_file_name():
    assert rfm._design_part({'source_file_name': '24TK_2052-2.stp'}) == '24TK_2052-2'


def test_design_part_falls_back_to_source_path():
    assert rfm._design_part({'source_file_path': r'C:\parts\24TK_1324-1.stp'}) == '24TK_1324-1'


def test_design_part_requires_a_name():
    with pytest.raises(ValueError):
        rfm._design_part({})


def test_measured_cache_is_per_caliber():
    c1 = rfm._measured_cache('PART', 'c1')
    v1 = rfm._measured_cache('PART', 'v1')
    assert c1 != v1
    assert '_v1' in os.path.basename(v1)
    assert '_v1' not in os.path.basename(c1)


def test_measured_cache_rejects_unknown_caliber():
    with pytest.raises(ValueError):
        rfm._measured_cache('PART', 'v2')


def test_caliber_label_normalises():
    assert rfm._caliber_label('c1') == 'c1'
    assert rfm._caliber_label('V1') == 'v1'
    assert rfm._caliber_label(None) == 'v1'


def test_start_caliber_rejects_non_shaping():
    with pytest.raises(ValueError):
        rfm._start_caliber({'operation': 'belling'}, 'c1')


def test_start_caliber_reuses_existing_cache(tmp_path, monkeypatch):
    cache = tmp_path / 'fake_measured.json'
    cache.write_text('{}', encoding='utf-8')
    monkeypatch.setattr(rfm, '_caliber_source', lambda sess: ('PART', 'x.stp', {}))
    monkeypatch.setattr(rfm, '_measured_cache', lambda part, treatment: str(cache))
    snapshot = dict(rfm._CALIBER_TASKS)
    try:
        result = rfm._start_caliber({'operation': 'shaping'}, 'c1')
    finally:
        rfm._CALIBER_TASKS.clear()
        rfm._CALIBER_TASKS.update(snapshot)
    assert result['status'] == 'cached'
    assert result['cached'] is True
    assert result['end_treatment'] == 'c1'
    assert result['measured_path'] == str(cache)
