# -*- coding: utf-8 -*-
"""详情面板拖动排序的几何计算（纯函数，不依赖 Qt，便于离线测试）。

layout_blocks 产出的 blocks 已含每个块的最终高度；这里按纵向堆叠
算出供应商标题行/分组的绝对区间，供命中测试与插入提示线使用。
"""


def provider_header_spans(blocks, pad, k):
    """可见供应商标题行的绝对区间 [(key, y0, y1)]。

    标题行不含上方的供应商分隔线；只有按在标题行上才发起拖动，
    按在卡片内容区仍然拖动整个窗口。"""
    spans = []
    y = float(pad)
    for b in blocks:
        if b["t"] == "prov":
            top = y + (int(13 * k) if b.get("sep") else 0)
            spans.append((b.get("key"), top, y + b["h"]))
        y += b["h"]
    return spans


def provider_at(blocks, pad, k, y):
    """y 命中的供应商 key；没命中标题行返回 None。"""
    for key, y0, y1 in provider_header_spans(blocks, pad, k):
        if y0 <= y <= y1:
            return key
    return None


def provider_group_edges(blocks, pad, k):
    """完整供应商分组的绝对边界 [(key, y0, y1)]（标题 + 内容 + 分隔线）。

    最后一组的结束边界取 footer 的起始位置，插入线不会画到版本号下方。"""
    spans = []
    y = float(pad)
    current = None
    for b in blocks:
        if b["t"] == "prov":
            if current is not None:
                current[2] = y
            current = [b.get("key"), y, y]
            spans.append(current)
        elif b["t"] == "foot" and current is not None:
            current[2] = y
            current = None
        y += b["h"]
    if current is not None:
        current[2] = y
    return [tuple(s) for s in spans]


def drop_index(blocks, pad, k, y, key):
    """拖动 key 时指针 y 对应的插入下标（在去掉 key 的可见列表中的位置）。"""
    others = [s for s in provider_group_edges(blocks, pad, k) if s[0] != key]
    idx = 0
    for _name, y0, y1 in others:
        if y > (y0 + y1) / 2.0:
            idx += 1
    return idx


def drop_line_y(blocks, pad, k, key, target):
    """插入位置提示线的 y 坐标；只有一个可见供应商时返回 None。"""
    others = [s for s in provider_group_edges(blocks, pad, k) if s[0] != key]
    if not others:
        return None
    if target <= 0:
        return others[0][1]
    if target >= len(others):
        return others[-1][2]
    return others[target][1]
