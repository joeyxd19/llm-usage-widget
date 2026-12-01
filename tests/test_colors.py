# -*- coding: utf-8 -*-
"""进度条自定义颜色：配置收敛与对比度保护（纯函数，不依赖 Qt）。"""

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(_ROOT / "src"))

from core.colors import (  # noqa: E402
    MIN_CONTRAST, contrast_ratio, ensure_contrast, text_on)
from core.config import (  # noqa: E402
    DEFAULT_BAR_COLORS, DEFAULT_CONFIG, PROVIDERS, norm_bar_colors)

DARK_CARD = "#232429"
LIGHT_CARD = "#ffffff"


class TestNormBarColors:

    def test_defaults_cover_every_provider(self):
        assert DEFAULT_CONFIG["bar_colors"] == DEFAULT_BAR_COLORS
        assert set(DEFAULT_BAR_COLORS) == set(PROVIDERS)

    def test_missing_value_uses_brand_defaults(self):
        assert norm_bar_colors(None) == DEFAULT_BAR_COLORS
        assert norm_bar_colors("oops") == DEFAULT_BAR_COLORS

    def test_partial_value_merges_with_defaults(self):
        got = norm_bar_colors({"qwen": "#123456"})
        assert got["qwen"] == "#123456"
        assert got["zhipu"] == DEFAULT_BAR_COLORS["zhipu"]

    def test_invalid_and_uppercase_values_normalized(self):
        got = norm_bar_colors({"zhipu": "#ABCDEF", "volcano": "red",
                               "deepseek": "#12", "qwen": None})
        assert got["zhipu"] == "#abcdef"
        assert got["volcano"] == DEFAULT_BAR_COLORS["volcano"]
        assert got["deepseek"] == DEFAULT_BAR_COLORS["deepseek"]
        assert got["qwen"] == DEFAULT_BAR_COLORS["qwen"]


class TestContrast:

    def test_same_color_ratio_is_one(self):
        assert contrast_ratio("#ffffff", "#ffffff") == 1.0

    def test_invalid_color_is_safe(self):
        assert contrast_ratio("nope", "#ffffff") == 1.0
        assert ensure_contrast("nope", "#ffffff") == "nope"

    def test_brand_color_kept_when_visible(self):
        assert ensure_contrast("#7aa2ff", DARK_CARD) == "#7aa2ff"

    def test_white_on_white_is_darkened(self):
        out = ensure_contrast("#ffffff", LIGHT_CARD)
        assert out != "#ffffff"
        assert contrast_ratio(out, LIGHT_CARD) >= MIN_CONTRAST

    def test_black_on_dark_is_lightened(self):
        out = ensure_contrast("#000000", DARK_CARD)
        assert out != "#000000"
        assert contrast_ratio(out, DARK_CARD) >= MIN_CONTRAST

    def test_extreme_values_still_visible_in_both_themes(self):
        for color in ("#ffffff", "#000000"):
            for bg in (DARK_CARD, LIGHT_CARD):
                assert contrast_ratio(ensure_contrast(color, bg), bg) \
                    >= MIN_CONTRAST

    def test_text_on_picks_readable_side(self):
        assert text_on("#ffffff") == "#17181d"
        assert text_on("#000000") == "#ffffff"
