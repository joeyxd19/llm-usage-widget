# -*- coding: utf-8 -*-
"""core/panel_groups.py：贴边收起把手的数据聚合（纯逻辑、无需 Qt）。"""

from core.panel_groups import handle_groups, slot_layout


def test_single_metric_is_centered_without_empty_slot():
    """center（默认）：千问只有月度一条，居中占 0.5 槽，不补空槽。"""
    assert slot_layout(1) == [(0.5, 1)]
    assert slot_layout(2) == [(0.0, 1), (1.0, 1)]
    assert slot_layout(0) == [(0.0, 1), (1.0, 1)]   # 失败时保留空槽


def test_slot_layout_variants():
    """fill 补满空槽；merge 把单条合并成加粗一条。"""
    assert slot_layout(1, layout="fill") == [(0.0, 1), (1.0, 1)]
    assert slot_layout(1, layout="merge") == [(0.0, 2)]
    assert slot_layout(2, layout="merge") == [(0.0, 1), (1.0, 1)]
    assert slot_layout(0, layout="merge") == [(0.0, 1), (1.0, 1)]


def test_qwen_group_uses_monthly_pct():
    data = {"qwen": {"ok": True, "pct": 0.41}}
    cfg = {"qwen": {"enabled": True}}
    groups = handle_groups(data, cfg)
    assert ("qwen", [("本月", 0.41)]) in groups


def test_qwen_disabled_or_failed_keeps_empty_slot():
    cfg = {"qwen": {"enabled": True}}
    assert ("qwen", []) in handle_groups({"qwen": {"ok": False}}, cfg)
    # 未启用则整组不出现
    assert not any(k == "qwen" for k, _ in
                   handle_groups({"qwen": {"ok": True, "pct": 1}},
                                 {"qwen": {"enabled": False}}))


def test_zhipu_and_volcano_shapes_unchanged():
    data = {
        "zhipu": {"ok": True, "five_hour": "12", "weekly": 34},
        "volcano": {"ok": True,
                    "windows": [("5小时", 1, 4, 0), ("本周", "2", "8", 0)]},
    }
    cfg = {"zhipu": {"enabled": True}, "volcano": {"enabled": True}}
    groups = dict(handle_groups(data, cfg))
    assert groups["zhipu"] == [("5小时", 12.0), ("本周", 34.0)]
    assert groups["volcano"] == [("5小时", 25.0), ("本周", 25.0)]


def test_failed_provider_keeps_slot_without_shift():
    cfg = {"zhipu": {}, "volcano": {}, "qwen": {"enabled": True}}
    keys = [k for k, _ in handle_groups({"zhipu": {"ok": False}}, cfg)]
    assert keys == ["zhipu", "volcano", "qwen"]


def test_tolerates_bad_input():
    assert handle_groups(None, None) == [("zhipu", []), ("volcano", [])]
    assert handle_groups({"qwen": {"ok": True, "pct": "abc"}},
                         {"zhipu": {"enabled": False},
                          "volcano": {"enabled": False},
                          "qwen": {"enabled": True}}) == [
        ("qwen", [("本月", None)])]
