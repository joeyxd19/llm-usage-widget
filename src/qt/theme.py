# -*- coding: utf-8 -*-
"""悬浮窗与详情面板配色（色值与 v2 完全一致）。"""

C_BG        = "#17181d"   # 窗体背景（v2 透明色；v3 用 WA_TranslucentBackground 实现圆角）
C_CARD      = "#232429"   # 卡片
C_CARD_LINE = "#2e3038"
C_TEXT      = "#e8eaed"
C_TEXT_DIM  = "#9aa0a6"
C_TRACK     = "#3a3d46"   # 进度条底槽
C_GREEN     = "#4ade80"
C_YELLOW    = "#fbbf24"
C_RED       = "#f87171"
C_ACCENT_Z  = "#7aa2ff"   # 智谱品牌蓝
C_ACCENT_V  = "#ff7a90"   # 火山品牌红粉
C_ACCENT_D  = "#4d6bfe"   # DeepSeek 品牌蓝
C_ACCENT_Q  = "#ff8a4c"   # 千问 Token Plan 橙

# 深浅两套主题（键值与 v2 相同）
THEMES = {
    "dark": {
        "card": C_CARD, "line": C_CARD_LINE, "text": C_TEXT,
        "dim": C_TEXT_DIM, "track": C_TRACK,
        "ok": C_GREEN, "warn": C_YELLOW, "crit": C_RED,
        "tag_z": "#2a3550", "tag_v": "#45242e", "tag_d": "#232c54",
        "tag_q": "#4a2f1e",
        # 贴边把手专用 1px 描边：比卡片描边亮一档，收起后也能和桌面区分
        "handle_edge": "#7e89a8",
    },
    "light": {
        "card": "#ffffff", "line": "#d8dce2", "text": "#202124",
        "dim": "#5f6368", "track": "#e6e8ec",
        "ok": "#16a34a", "warn": "#d97706", "crit": "#dc2626",
        "tag_z": "#e8eeff", "tag_v": "#ffe9ee", "tag_d": "#e7ebff",
        "tag_q": "#fff0e4",
        "handle_edge": "#96a0b5",
    },
}

FONT_FAMILY_CANDIDATES = ["Microsoft YaHei UI", "Microsoft YaHei",
                          "PingFang SC", "Noto Sans CJK SC", "WenQuanYi Micro Hei"]

# 主题档位（配置 theme 字段的取值）：
#   dark / light  固定深色、浅色
#   system        自动跟随系统（Windows「应用模式」的深浅色设置）
# "auto" 是旧版本「跟随悬浮窗背后背景明暗」的取值：新版本读取时按 system
# 处理，但不写回配置文件，保证老用户已存的主题值不被改写。
THEME_MODES = ("dark", "light", "system")
THEME_LABELS = (("dark", "深色"), ("light", "浅色"),
                ("system", "自动（跟随系统）"))
DEFAULT_THEME = "dark"   # 注册表读不到/值异常时回退的默认主题


def norm_theme_mode(value):
    """把配置里的主题值收敛到 dark / light / system。

    未知值（含用户手动改坏的值）回退 DEFAULT_THEME；任何输入都不抛异常。"""
    v = str(value or "").strip().lower()
    if v in ("dark", "light"):
        return v
    if v in ("system", "auto"):
        return "system"
    return DEFAULT_THEME
