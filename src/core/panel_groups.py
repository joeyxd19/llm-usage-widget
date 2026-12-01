# -*- coding: utf-8 -*-
"""贴边收起把手的数据聚合（纯函数，不依赖 Qt，便于离线测试）。

把手只画已启用供应商的微型进度条，每家最多两条。这里只负责把各
provider 的结果归一成 [(key, [(标签, 百分比), ...]), ...]；颜色与
绘制留给 qt 层，避免核心逻辑依赖 Qt。
"""


def _enabled(cfg, key, default):
    sub = (cfg or {}).get(key)
    if not isinstance(sub, dict):
        return default
    return bool(sub.get("enabled", default))


def _pct(value):
    """百分比字段可能是 number 或字符串；非法返回 None。"""
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _ratio_pct(used, quota):
    """used/quota → 百分比；任一非数值或 quota 非正时返回 None。"""
    try:
        used, quota = float(used), float(quota)
    except (TypeError, ValueError):
        return None
    if quota <= 0:
        return None
    return used * 100.0 / quota


def slot_layout(count, slots=2, layout="center"):
    """固定槽位里怎么摆：返回 [(起始槽偏移, 占几个槽), ...]。

    - center（默认）：单指标居中占一条，不补空槽；两条正常并排
    - fill：始终画满 slots 条，缺的补空底槽（旧版样式）
    - merge：单指标时合并成一条加粗条，占满整个厚度
    读取失败（count=0）在 center/merge 下也画满空槽，位置不跳动。"""
    count = max(0, min(int(count), slots))
    if layout == "merge" and count == 1:
        return [(0.0, slots)]
    if layout == "fill" or count == 0:
        return [(float(i), 1) for i in range(slots)]
    return [((slots - count) / 2.0 + i, 1) for i in range(count)]


def handle_groups(data, cfg):
    """返回 [(provider_key, [(标签, 已用百分比), ...]), ...]，只含已启用。

    读取失败的供应商返回空列表（把手保留一个空槽，不跳位）；
    DeepSeek 只有余额没有百分比，不参与把手显示。
    """
    data = data if isinstance(data, dict) else {}
    groups = []

    if _enabled(cfg, "zhipu", True):
        zd = data.get("zhipu") or {}
        bars = []
        if zd.get("ok"):
            bars = [("5小时", _pct(zd.get("five_hour"))),
                    ("本周", _pct(zd.get("weekly")))]
        groups.append(("zhipu", bars))

    if _enabled(cfg, "volcano", True):
        vd = data.get("volcano") or {}
        bars = []
        if vd.get("ok"):
            bars = [(str(nm), _ratio_pct(used, quota))
                    for nm, used, quota, _reset
                    in (vd.get("windows") or [])[:2]]
        groups.append(("volcano", bars))

    # 千问是月度单条（per1MonthPercentage 已归一成 0..100 的 pct）
    if _enabled(cfg, "qwen", False):
        qd = data.get("qwen") or {}
        bars = [("本月", _pct(qd.get("pct")))] if qd.get("ok") else []
        groups.append(("qwen", bars))

    return groups
