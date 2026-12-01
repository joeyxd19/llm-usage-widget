# -*- coding: utf-8 -*-
"""进度条颜色的可见性保护（纯函数，不依赖 Qt）。

用户可以在设置里给每家供应商挑进度条填充色；极端值（纯白、纯黑、
与卡片背景几乎同色）会让进度条"消失"。绘制前统一过一遍
ensure_contrast：与当前主题卡片底色的对比度不足时，把颜色向黑或白
方向逐步靠拢，直到达到最小对比度。配置里仍保存用户原始颜色，
换主题时重新计算，不改写用户的色值。
"""

MIN_CONTRAST = 1.8   # 图形元素的最低可见度（WCAG 非文本 3:1 会改掉品牌色）


def _rgb(color):
    """#rrggbb → (r, g, b)；非法返回 None。"""
    text = str(color or "").strip()
    if len(text) != 7 or not text.startswith("#"):
        return None
    try:
        value = int(text[1:], 16)
    except ValueError:
        return None
    return (value >> 16) & 0xFF, (value >> 8) & 0xFF, value & 0xFF


def _hex(rgb):
    return "#%02x%02x%02x" % tuple(max(0, min(255, int(round(v))))
                                   for v in rgb)


def _luminance(rgb):
    """WCAG 相对亮度（sRGB 线性化）。"""
    def channel(v):
        c = v / 255.0
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (channel(v) for v in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast_ratio(color, background):
    """两个 #rrggbb 的对比度（1.0 ～ 21.0）；非法输入按 1.0 处理。"""
    a, b = _rgb(color), _rgb(background)
    if a is None or b is None:
        return 1.0
    la, lb = _luminance(a), _luminance(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def ensure_contrast(color, background, min_ratio=MIN_CONTRAST):
    """颜色与背景对比度不足时向黑/白方向微调，返回可见的 #rrggbb。

    - 背景偏亮 → 往黑方向调；背景偏暗 → 往白方向调（纯白/纯黑也不会消失）
    - 已经足够清楚时原样返回，不改用户选的颜色"""
    src = _rgb(color)
    bg = _rgb(background)
    if src is None or bg is None:
        return str(color or "")
    if contrast_ratio(color, background) >= min_ratio:
        return _hex(src)
    target = (0, 0, 0) if _luminance(bg) >= 0.5 else (255, 255, 255)
    current = src
    for step in range(1, 21):
        ratio = step / 20.0
        current = tuple(src[i] + (target[i] - src[i]) * ratio for i in range(3))
        if contrast_ratio(_hex(current), background) >= min_ratio:
            break
    return _hex(current)


def text_on(color):
    """色块上的文字色：黑/白二选一，取对比度更高的。"""
    return ("#17181d" if contrast_ratio(color, "#17181d")
            >= contrast_ratio(color, "#ffffff") else "#ffffff")
