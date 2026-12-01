# -*- coding: utf-8 -*-
"""供应商拖动排序：配置顺序与命中几何的离线测试。

Qt 侧只负责把鼠标坐标喂给这里的纯函数，所以排序语义（隐藏槽位、
越界收敛、插入位置）都可以在这里完整覆盖。"""

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(_ROOT / "src"))

from core.config import (  # noqa: E402
    DEFAULT_CONFIG, PROVIDERS, norm_provider_order, reorder_providers)
from core.panel_order import (  # noqa: E402
    drop_index, drop_line_y, provider_at, provider_group_edges,
    provider_header_spans)

PAD = 10
K = 1

# 两个供应商：z 组 [20,70)，v 组 [70,120)；v 标题行带 13px 分隔线
BLOCKS = [
    {"t": "head", "h": 10},
    {"t": "prov", "key": "z", "h": 30},
    {"t": "win", "h": 20},
    {"t": "prov", "key": "v", "h": 30, "sep": True},
    {"t": "win", "h": 20},
    {"t": "foot", "h": 10},
]


class TestNormOrder:

    def test_default_config_has_all_providers(self):
        assert DEFAULT_CONFIG["provider_order"] == list(PROVIDERS)

    def test_missing_value_uses_default_order(self):
        assert norm_provider_order(None) == list(PROVIDERS)
        assert norm_provider_order("oops") == list(PROVIDERS)

    def test_dirty_duplicate_and_unknown_filtered(self):
        assert norm_provider_order(
            ["volcano", "x", "volcano", 3]) == [
                "volcano", "zhipu", "deepseek", "qwen"]

    def test_partial_order_appends_missing_at_end(self):
        # 老配置只记了两家：其余按默认顺序补在末尾（新供应商也走这里）
        assert norm_provider_order(["qwen", "zhipu"]) == [
            "qwen", "zhipu", "volcano", "deepseek"]


class TestReorder:

    def test_move_all_visible(self):
        order = list(PROVIDERS)
        visible = list(PROVIDERS)
        assert reorder_providers(order, visible, "zhipu", 2) == [
            "volcano", "deepseek", "zhipu", "qwen"]

    def test_hidden_providers_keep_their_slots(self):
        """未启用的火山/DeepSeek 保留原槽位，重新启用时回到原位。"""
        order = list(PROVIDERS)          # z v d q
        visible = ["zhipu", "qwen"]
        new = reorder_providers(order, visible, "qwen", 0)
        assert new == ["qwen", "volcano", "deepseek", "zhipu"]

    def test_target_clamped(self):
        order = list(PROVIDERS)
        assert reorder_providers(order, list(PROVIDERS), "zhipu", 99)[-1] == \
            "zhipu"
        assert reorder_providers(order, list(PROVIDERS), "zhipu", -5)[0] == \
            "zhipu"

    def test_unknown_visible_ignored(self):
        order = list(PROVIDERS)
        new = reorder_providers(order, ["zhipu", "ghost"], "zhipu", 0)
        assert new == order


class TestHeaderGeometry:

    def test_header_spans_skip_separator(self):
        assert provider_header_spans(BLOCKS, PAD, K) == [
            ("z", 20.0, 50.0), ("v", 83.0, 100.0)]

    def test_provider_at_only_header_band(self):
        assert provider_at(BLOCKS, PAD, K, 25) == "z"
        assert provider_at(BLOCKS, PAD, K, 60) is None   # 内容区 = 拖窗口
        assert provider_at(BLOCKS, PAD, K, 90) == "v"

    def test_group_edges(self):
        assert provider_group_edges(BLOCKS, PAD, K) == [
            ("z", 20.0, 70.0), ("v", 70.0, 120.0)]


class TestDropTarget:

    def test_drop_index_by_other_group_centers(self):
        assert drop_index(BLOCKS, PAD, K, 30, "z") == 0   # 在 v 中心之上
        assert drop_index(BLOCKS, PAD, K, 100, "z") == 1  # 在 v 中心之下

    def test_drop_index_ignores_dragged_group(self):
        # 拖 z 时只剩 v，指针落在 z 自己身上也按 v 的位置算
        assert drop_index(BLOCKS, PAD, K, 25, "z") == 0

    def test_drop_line_positions(self):
        assert drop_line_y(BLOCKS, PAD, K, "z", 0) == 70.0
        assert drop_line_y(BLOCKS, PAD, K, "z", 1) == 120.0
        assert drop_line_y(BLOCKS, PAD, K, "z", 9) == 120.0

    def test_single_provider_has_no_line(self):
        one = [{"t": "head", "h": 10}, {"t": "prov", "key": "z", "h": 30},
               {"t": "foot", "h": 10}]
        assert drop_line_y(one, PAD, K, "z", 0) is None
