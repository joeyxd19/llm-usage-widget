# -*- coding: utf-8 -*-
"""设置窗口（PySide6）：左侧导航 + 右侧卡片内容 + 底部操作栏。

设计结构沿用 v2.8.7 的设置界面（五页：供应商与账号 / 刷新与预测 /
外观与主题 / 通知与预警 / 高级），_save 输出与 v2 完全相同的 patch，
配置键一个不丢。控件从 tk 手绘换成 Qt 官方 API + QSS：
- 开关 → QAbstractButton 子类手绘胶囊滑块（Switch）
- 步进器 → QSpinBox（范围夹取与 v2 的 min/max 一致）
- 分段选择器 → 一组互斥 QPushButton（pill 属性驱动 QSS）
- 卡片滚动 → QScrollArea（Qt 原生 wordWrap，窄窗不再需要手动适配换行）"""

import json

from PySide6.QtCore import QSize, Qt, QRectF
from PySide6.QtGui import QColor, QFont, QFontDatabase, QPainter, QPen
from PySide6.QtWidgets import (QAbstractButton, QButtonGroup, QCheckBox,
                               QColorDialog, QDialog, QFrame, QHBoxLayout,
                               QLabel, QLineEdit, QPushButton, QScrollArea,
                               QSpinBox, QStackedWidget, QToolButton,
                               QVBoxLayout, QWidget)

from core import diag_log as diag
from core.colors import text_on
from core.config import (APP_NAME, APP_VERSION, DEFAULT_BAR_COLORS,
                         SCALE_SHORT, SCALE_STEPS, _to_bool, _to_int,
                         config_path, data_dir, norm_bar_colors,
                         norm_handle_layout)

from .theme import (C_ACCENT_D, C_ACCENT_Q, C_ACCENT_V, C_ACCENT_Z, C_GREEN,
                    C_RED, C_YELLOW, THEME_LABELS, norm_theme_mode)

# 五个功能页（顺序即导航顺序）：key -> (标题, 副标题, 主题色点)
SET_PAGES = [
    ("providers",  "供应商与账号",
     "填写智谱 / 火山 / DeepSeek / 千问的访问密钥，不用的供应商直接关闭",
     C_ACCENT_Z),
    ("refresh",    "刷新与预测",
     "数据拉取节奏、烧速预测与网络请求", "#45c1a5"),
    ("appearance", "外观与主题",
     "主题、缩放、透明度与贴边收起", "#a88fff"),
    ("notify",     "通知与预警",
     "阈值预警与系统通知", "#f0b34e"),
    ("advanced",   "高级",
     "开机自启、检查更新与数据文件", "#9aa3ad"),
]

# 设置窗口皮肤（色值与 v2.8.7 CTK_SKINS 完全一致）
SKINS = {
    "dark": {
        "bg": "#0f1115", "nav": "#12151a", "nav_hi": "#1a1e26",
        "nav_act": "#25314e", "card": "#171a20", "card_line": "#242833",
        "line": "#22262e", "text": "#eceff4", "dim": "#9aa3b2",
        # hint 提亮：原 #6b7382 在 #171a20 上仅约 3.5:1，12px 小字发灰
        "hint": "#878fa0", "input": "#10131a", "input_line": "#2a2f3a",
        "accent": "#6d8dff", "accent_hi": "#86a1ff",
        "accent_press": "#5b7bf0", "accent_muted": "#333c52",
        "on_accent": "#0b1226", "knob": "#f2f4f8", "thumb": "#2c313c",
        # 按钮三态底色（独立于输入框，避免按钮与输入框糊成一片）
        "btn": "#1b1f27", "btn_hi": "#232833", "btn_press": "#14171d",
        "btn_line": "#2c323d", "btn_line_hi": "#3a4150",
    },
    "light": {
        "bg": "#f4f5f8", "nav": "#eceef2", "nav_hi": "#e0e3ea",
        "nav_act": "#dfe6fb", "card": "#ffffff", "card_line": "#e3e6ec",
        "line": "#e7e9ee", "text": "#1b1e24", "dim": "#555d6b",
        # hint 加深：#7d8492 在白底约 3.9:1，压到 4.8:1
        "hint": "#6b7280", "input": "#f9fafc", "input_line": "#d5d9e0",
        "accent": "#4059d8", "accent_hi": "#3549c0",
        "accent_press": "#2c3da8", "accent_muted": "#bcc6e6",
        "on_accent": "#ffffff", "knob": "#ffffff", "thumb": "#c9cdd6",
        "btn": "#ffffff", "btn_hi": "#f1f3f8", "btn_press": "#e6e9f1",
        "btn_line": "#d5d9e0", "btn_line_hi": "#c2c8d4",
    },
}

_MONO_CANDIDATES = ["Consolas", "Cascadia Mono", "DejaVu Sans Mono",
                    "Courier New"]

_QSS = """
QDialog { background: %(bg)s; }
QScrollArea { background: %(bg)s; border: none; }
QLabel { background: transparent; }
QFrame#card { background: %(card)s; border: 1px solid %(card_line)s;
              border-radius: 12px; }
QFrame#navBar { background: %(nav)s; }
QFrame#footer { background: %(bg)s; }
QLineEdit, QSpinBox {
    background: %(input)s; color: %(text)s;
    border: 1px solid %(input_line)s; border-radius: 8px;
    padding: 7px 10px; min-height: 18px; }
QLineEdit:focus, QSpinBox:focus { border-color: %(accent)s; }
QSpinBox::up-button, QSpinBox::down-button {
    width: 15px; border: none; background: transparent; }
QSpinBox::up-button:hover, QSpinBox::down-button:hover {
    background: %(btn_hi)s; border-radius: 4px; }
QSpinBox::up-arrow {
    border-left: 4px solid transparent; border-right: 4px solid transparent;
    border-bottom: 5px solid %(dim)s; width: 0; height: 0; }
QSpinBox::down-arrow {
    border-left: 4px solid transparent; border-right: 4px solid transparent;
    border-top: 5px solid %(dim)s; width: 0; height: 0; }
/* 次要操作：中性填充 + 细描边，与卡片描边同色系；
   min-width 统一 76px、min-height 按 12px 字号 + 上下 padding 给足余量，
   避免深浅主题下按钮随文字长短高低不齐 */
QPushButton {
    background: %(btn)s; color: %(text)s;
    border: 1px solid %(btn_line)s; border-radius: 8px;
    padding: 7px 16px; min-width: 76px; min-height: 20px; }
QPushButton:hover {
    background: %(btn_hi)s; border-color: %(btn_line_hi)s; }
QPushButton:pressed { background: %(btn_press)s; }
QPushButton:focus { border-color: %(accent)s; }
QPushButton:disabled {
    background: %(btn)s; color: %(hint)s; border-color: %(btn_line)s; }
/* 主操作：品牌色实心，唯一使用 accent 背景的按钮层级 */
QPushButton[primary="true"] {
    background: %(accent)s; color: %(on_accent)s;
    border-color: %(accent)s; font-weight: 600; }
QPushButton[primary="true"]:hover {
    background: %(accent_hi)s; border-color: %(accent_hi)s; }
QPushButton[primary="true"]:pressed {
    background: %(accent_press)s; border-color: %(accent_press)s; }
QPushButton[primary="true"]:focus { border-color: %(text)s; }
QPushButton[primary="true"]:disabled {
    background: %(accent_muted)s; color: %(hint)s;
    border-color: %(accent_muted)s; }
/* 分段选择器：覆写全局 min-width，否则窄屏 pills 会被撑成等宽方块 */
QPushButton[pill="true"] {
    background: %(input)s; color: %(dim)s;
    border: 1px solid %(input_line)s; border-radius: 7px;
    padding: 5px 12px; min-width: 0; min-height: 0; font-weight: normal; }
QPushButton[pill="true"]:hover {
    background: %(btn_hi)s; color: %(text)s; border-color: %(btn_line_hi)s; }
QPushButton[pill="true"]:pressed { background: %(btn_press)s; }
QPushButton[pill="true"]:focus { border-color: %(accent)s; }
QPushButton[pill="true"]:disabled { color: %(hint)s; }
QPushButton[pill="true"]:checked {
    background: %(accent)s; color: %(on_accent)s;
    border-color: %(accent)s; font-weight: 600; }
QPushButton[pill="true"]:checked:hover { color: %(on_accent)s; }
QToolTip {
    background: %(card)s; color: %(text)s;
    border: 1px solid %(card_line)s; padding: 4px 8px; }
QCheckBox { color: %(dim)s; spacing: 7px; background: transparent; }
QCheckBox:hover { color: %(text)s; }
QCheckBox::indicator {
    width: 15px; height: 15px; border: 1px solid %(input_line)s;
    border-radius: 4px; background: %(input)s; }
QCheckBox::indicator:hover { border-color: %(accent)s; }
QCheckBox::indicator:checked {
    background: %(accent)s; border-color: %(accent)s; }
QScrollBar:vertical { background: transparent; width: 8px; margin: 0; }
QScrollBar::handle:vertical {
    background: %(thumb)s; border-radius: 4px; min-height: 40px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
    background: transparent; }
QToolButton { background: transparent; color: %(dim)s; border: none;
              padding: 6px 10px; border-radius: 6px; }
QToolButton:hover { background: %(nav_hi)s; color: %(text)s; }
"""


# --------------------------------------------------------------------------
# 手绘开关（替代 tk 版的 Canvas 胶囊滑块）
# --------------------------------------------------------------------------

class Switch(QAbstractButton):
    """胶囊轨道 + 圆形滑块的开关联件（setCheckable，状态即 checked）。"""

    def __init__(self, skin, parent=None):
        super().__init__(parent)
        self._skin = skin
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)

    def sizeHint(self):
        return QSize(42, 22)

    def paintEvent(self, _ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        r = self.rect().height() / 2.0 - 2
        track = QColor(self._skin["accent"] if self.isChecked()
                       else self._skin["input_line"])
        p.setPen(Qt.NoPen)
        p.setBrush(track)
        p.drawRoundedRect(QRectF(2, 2, self.width() - 4, self.height() - 4),
                          r, r)
        d = self.rect().height() - 6
        x = (self.width() - d - 5) if self.isChecked() else 5
        p.setBrush(QColor(self._skin["knob"]))
        p.drawEllipse(QRectF(x, 3, d, d))


# --------------------------------------------------------------------------
# 导航按钮（彩色圆点 + 文字，选中态高亮）
# --------------------------------------------------------------------------

class NavButton(QFrame):
    def __init__(self, skin, key, label, hue, on_pick, parent=None, font=None):
        super().__init__(parent)
        self._skin = skin
        self._key = key
        self._on_pick = on_pick
        self._hover = False
        self._active = False
        # 选择器必须带 objectName：QFrame 类型选择器会连带命中子 QLabel
        # （QLabel 继承 QFrame），在导航文字背后画出直角色块
        self.setObjectName("navItem")
        self.setCursor(Qt.PointingHandCursor)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 9, 12, 9)
        lay.setSpacing(9)
        dot = QLabel(self)
        dot.setFixedSize(9, 9)
        dot.setStyleSheet("background: %s; border-radius: 4px;" % hue)
        lay.addWidget(dot)
        self._label = QLabel(label, self)
        # v3.3.2 之前这里漏了 setFont，导航文字一直退回系统默认 Segoe UI 9pt，
        # 与右侧卡片文字字体/字号不一致——这是"字体看着怪"的直接来源之一
        if font is not None:
            self._label.setFont(font)
        lay.addWidget(self._label, 1)
        self._sync()

    def setActive(self, on):
        self._active = bool(on)
        self._sync()

    def _sync(self):
        s = self._skin
        if self._active:
            self.setStyleSheet("QFrame#navItem { background: %s;"
                               " border-radius: 8px; }" % s["nav_act"])
            self._label.setStyleSheet("color: %s; background: transparent;"
                                      % s["text"])
        elif self._hover:
            self.setStyleSheet("QFrame#navItem { background: %s;"
                               " border-radius: 8px; }" % s["nav_hi"])
            self._label.setStyleSheet("color: %s; background: transparent;"
                                      % s["text"])
        else:
            self.setStyleSheet("QFrame#navItem { background: transparent; }")
            self._label.setStyleSheet("color: %s; background: transparent;"
                                      % s["dim"])

    def enterEvent(self, ev):
        self._hover = True
        self._sync()
        super().enterEvent(ev)

    def leaveEvent(self, ev):
        self._hover = False
        self._sync()
        super().leaveEvent(ev)

    def mousePressEvent(self, ev):
        if ev.button() == Qt.LeftButton:
            self._on_pick(self._key)
        super().mousePressEvent(ev)


# --------------------------------------------------------------------------
# 设置窗口
# --------------------------------------------------------------------------

class SettingsDialog(QDialog):
    """设置窗口。参数与 v2 相同：

    cfg        运行配置（读初值）
    on_apply   保存回调 patch -> UI 层落盘并热生效
    on_autostart  (enable_cb, disable_cb)
    skin       "dark" / "light"（跟随悬浮窗当前生效主题）
    on_update  「检查更新」回调
    on_close   窗口关闭回调（调用方清引用）"""

    def __init__(self, parent, cfg, on_apply, on_autostart, skin="dark",
                 on_update=None, on_close=None, on_preview=None):
        super().__init__(parent)
        self.on_apply = on_apply
        self.on_autostart = on_autostart
        self.on_update = on_update
        self.on_close = on_close
        self.on_preview = on_preview   # 颜色等即时生效项（不触发刷新）
        self._closed = False
        self._skin = dict(SKINS["light" if skin == "light" else "dark"])
        self.setWindowTitle("设置 - " + APP_NAME)
        self.setWindowModality(Qt.ApplicationModal)
        self.setStyleSheet(_QSS % self._skin)

        self._fonts(skin)
        self._build_vars(cfg)
        self.setWindowFlag(Qt.WindowStaysOnTopHint, self.s_top0)
        self._build_ui()

        # 尺寸：舒适默认尺寸，内容超出时窗口内滚动（与 v2 同一公式）
        scr = self.screen()
        try:
            g = scr.geometry()
        except Exception:
            diag.err("settings", "设置窗定位取屏失败，用主屏兜底")
            from PySide6.QtGui import QGuiApplication
            g = QGuiApplication.primaryScreen().geometry()
        w = min(940, int(g.width() * 0.94))
        h = min(720, int(g.height() * 0.9))
        self.resize(w, h)
        self.setMinimumSize(min(780, w), min(560, h))
        self.move(g.left() + max(0, (g.width() - w) // 2),
                  g.top() + max(0, (g.height() - h) // 2))

        # 原生标题栏跟随深/浅色（Win10 1809+；其他平台 no-op）
        from . import win32
        win32.apply_immersive_titlebar(self._native_hwnd(),
                                       dark=(skin != "light"))

    # ---------------- 字体 ----------------

    def _fonts(self, skin):
        try:
            families = set(QFontDatabase.families())
        except Exception:
            diag.err("settings", "字体列表读取失败，走默认族")
            families = set()
        cjk = None
        for f in ("Microsoft YaHei UI", "Microsoft YaHei", "PingFang SC",
                  "Noto Sans CJK SC", "WenQuanYi Micro Hei"):
            if f in families:
                cjk = f
                break
        if not cjk:
            cjk = QFont().defaultFamily()
        mono = None
        for f in _MONO_CANDIDATES:
            if f in families:
                mono = f
                break
        if not mono:
            mono = cjk
        self.f_cjk = cjk

        def mk(px, bold=False, use_mono=False):
            f = QFont(mono if use_mono else cjk)
            # setPixelSize 是逻辑像素，光栅化时再乘 devicePixelRatio。
            # Windows 缩放恒为 25% 的整数倍（DPR = k/4），因此字号取 4 的
            # 倍数时，100/125/150/175/200%（乃至 225/250/300%）下设备像素
            # 全是整数，字体引擎才会走整像素网格 + hinting，不再发灰发虚。
            f.setPixelSize(px)
            f.setBold(bold)
            # 兜底非标准倍率（如 110%）：整数像素时无副作用，分数像素时
            # 至少保住竖直方向的整像素对齐
            f.setHintingPreference(QFont.PreferFullHinting)
            return f

        # 20 → 20/25/30/35/40/45/50/60
        self.f_title = mk(20, True)
        # 16 → 16/20/24/28/32/36/40/48（原 13 → 125% 落到 16.25，发虚根因）
        self.f_card = mk(16, True)
        self.f_brand = mk(16, True)
        # 12 → 12/15/18/21/24/27/30/36（原 13，同上）
        self.f_label = mk(12)
        self.f_hint = mk(12)
        self.f_nav = mk(12)
        self.f_mono = mk(12, use_mono=True)
        # 对话框级兜底：任何没显式 setFont 的子控件都不再退回系统 Segoe UI
        self.setFont(self.f_label)

    # ---------------- 表单值 ----------------

    def _build_vars(self, cfg):
        """把 cfg 初值读进控件（_save 再据此拼出与 v2 相同的 patch）。"""
        zcfg = cfg.get("zhipu", {})
        vcfg = cfg.get("volcano", {})
        self.z_en = bool(zcfg.get("enabled", True))
        self.z_key0 = str(zcfg.get("api_key", ""))
        self.z_base0 = str(zcfg.get("base_url", "open.bigmodel.cn"))
        self.z_30d = bool(zcfg.get("show_30d", True))
        self.z_15d = bool(zcfg.get("show_15d", True))
        self.z_7d = bool(zcfg.get("show_7d", True))
        self.z_mcp = bool(zcfg.get("show_mcp", False))
        self.v_en = bool(vcfg.get("enabled", True))
        self.v_ak0 = str(vcfg.get("access_key_id", ""))
        self.v_sk0 = str(vcfg.get("secret_access_key", ""))
        self.v_region0 = str(vcfg.get("region", "cn-beijing"))
        dcfg = cfg.get("deepseek", {})
        self.d_en = bool(dcfg.get("enabled", False))
        self.d_key0 = str(dcfg.get("api_key", ""))
        self.d_exp0 = _to_bool(dcfg.get("experimental_usage", False), False)
        qcfg = cfg.get("qwen", {})
        self.q_en = bool(qcfg.get("enabled", False))
        self.q_ak0 = str(qcfg.get("access_key_id", ""))
        self.q_sk0 = str(qcfg.get("access_key_secret", ""))
        self.bar_colors = norm_bar_colors(cfg.get("bar_colors"))
        self.theme0 = norm_theme_mode(cfg.get("theme", "system"))
        try:
            scale_now = float(cfg.get("ui_scale", 1.0))
        except (TypeError, ValueError):
            scale_now = 1.0
        self.scale0 = min(SCALE_STEPS, key=lambda s: abs(s - scale_now))
        try:
            opacity = int(round(float(cfg.get("opacity", 0.96)) * 100))
        except (TypeError, ValueError):
            opacity = 96
        self.opacity0 = min(100, max(60, opacity))
        self.edge0 = bool(cfg.get("edge_dock", False))
        self.edge_glow0 = _to_bool(cfg.get("edge_glow", True), True)
        self.handle_layout0 = norm_handle_layout(cfg.get("handle_layout"))
        self.dock_len0 = _to_int(cfg.get("dock_len", 150), 150, 40, 240)
        self.refresh0 = _to_int(cfg.get("refresh_minutes", 5), 5, 1, 120)
        self.warn0 = _to_int(cfg.get("warn_percent", 80), 80, 10, 98)
        self.crit0 = _to_int(cfg.get("critical_percent", 95), 95, 11, 99)
        self.notify0 = bool(cfg.get("notify", True))
        self.burn0 = bool(cfg.get("burn_predict", False))
        self.s_top0 = _to_bool(cfg.get("settings_topmost", False), False)

    # ---------------- UI 装配 ----------------

    def _build_ui(self):
        s = self._skin
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        root.addLayout(body, 1)

        # ---- 左侧导航 ----
        side = QFrame(self)
        side.setObjectName("navBar")
        side.setFixedWidth(186)
        side_lay = QVBoxLayout(side)
        side_lay.setContentsMargins(10, 20, 10, 16)
        side_lay.setSpacing(2)
        brand = QLabel(APP_NAME, side)
        brand.setFont(self.f_brand)
        brand.setStyleSheet("color: %s;" % s["text"])
        side_lay.addWidget(brand)
        ver = QLabel("v" + APP_VERSION, side)
        ver.setFont(self.f_hint)
        ver.setStyleSheet("color: %s;" % s["hint"])
        side_lay.addWidget(ver)
        side_lay.addSpacing(16)
        self._nav = {}
        for key, label, _sub, hue in SET_PAGES:
            btn = NavButton(s, key, label, hue, self._show_page, side,
                            font=self.f_nav)
            side_lay.addWidget(btn)
            self._nav[key] = btn
        side_lay.addStretch(1)
        body.addWidget(side)

        # ---- 右侧滚动内容 ----
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._pages_widget = QStackedWidget(scroll)
        scroll.setWidget(self._pages_widget)
        body.addWidget(scroll, 1)
        self._scroll = scroll
        self._pages = {}
        self._active_page = ""

        # ---- 底部操作栏 ----
        footer = QFrame(self)
        footer.setObjectName("footer")
        fl = QVBoxLayout(footer)
        fl.setContentsMargins(0, 0, 0, 0)
        fl.setSpacing(0)
        line = QFrame(footer)
        line.setFixedHeight(1)
        line.setStyleSheet("background: %s;" % s["line"])
        fl.addWidget(line)
        bar = QHBoxLayout()
        bar.setContentsMargins(20, 12, 30, 12)
        hint = QLabel("ESC 关闭 · 保存后立即生效", footer)
        hint.setFont(self.f_hint)
        hint.setStyleSheet("color: %s;" % s["hint"])
        bar.addWidget(hint)
        bar.addStretch(1)
        btn_cancel = QPushButton("取消", footer)
        btn_cancel.setFont(self.f_label)
        btn_cancel.setCursor(Qt.PointingHandCursor)
        btn_cancel.clicked.connect(self._close)
        bar.addWidget(btn_cancel)
        bar.addSpacing(10)
        btn_save = QPushButton("保存并应用", footer)
        btn_save.setProperty("primary", True)
        btn_save.setFont(self.f_label)
        btn_save.setCursor(Qt.PointingHandCursor)
        btn_save.clicked.connect(self._save)
        bar.addWidget(btn_save)
        fl.addLayout(bar)
        footer.setFixedHeight(64)
        root.addWidget(footer)

        self._show_page("providers")

    def _show_page(self, key):
        """切换功能页：页面懒构建（首次进入才创建，打开窗口更快）。"""
        if key not in self._pages:
            self._pages[key] = self._make_page(key)
            self._pages_widget.addWidget(self._pages[key])
        self._pages_widget.setCurrentWidget(self._pages[key])
        self._active_page = key
        for k, btn in self._nav.items():
            btn.setActive(k == key)
        try:
            self._scroll.verticalScrollBar().setValue(0)
        except Exception:
            pass

    def _make_page(self, key):
        page = QWidget(self)
        lay = QVBoxLayout(page)
        lay.setContentsMargins(32, 24, 36, 16)
        lay.setSpacing(0)
        self._page_head(lay, key)
        builders = {
            "providers": self._page_providers,
            "refresh": self._page_refresh,
            "appearance": self._page_appearance,
            "notify": self._page_notify,
            "advanced": self._page_advanced,
        }
        builders.get(key, self._page_providers)(lay)
        lay.addSpacing(16)
        lay.addStretch(1)
        return page

    def _page_head(self, lay, key):
        _key, label, sub, hue = next(p for p in SET_PAGES if p[0] == key)
        s = self._skin
        head = QWidget(self)
        hl = QVBoxLayout(head)
        hl.setContentsMargins(0, 2, 0, 14)
        hl.setSpacing(5)
        row = QHBoxLayout()
        row.setSpacing(10)
        dot = QLabel(head)
        dot.setFixedSize(10, 10)
        dot.setStyleSheet("background: %s; border-radius: 5px;" % hue)
        row.addWidget(dot, 0, Qt.AlignVCenter)
        title = QLabel(label, head)
        title.setFont(self.f_title)
        title.setStyleSheet("color: %s;" % s["text"])
        row.addWidget(title, 0, Qt.AlignVCenter)
        row.addStretch(1)
        hl.addLayout(row)
        sub_lab = QLabel(sub, head)
        sub_lab.setFont(self.f_hint)
        sub_lab.setStyleSheet("color: %s;" % s["hint"])
        sub_lab.setWordWrap(True)
        sub_lab.setContentsMargins(20, 0, 0, 0)
        hl.addWidget(sub_lab)
        lay.addWidget(head)

    # ---------------- 卡片与行 ----------------

    def _card(self, lay, title, dot=None, switch=None, desc=None):
        """一张设置卡片：圆角面板 + 彩色圆点标题 + 右上角可选开关。"""
        s = self._skin
        card = QFrame(self)
        card.setObjectName("card")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(0)
        head = QHBoxLayout()
        head.setContentsMargins(20, 14, 20, 10)
        head.setSpacing(9)
        if dot:
            d = QLabel(card)
            d.setFixedSize(9, 9)
            d.setStyleSheet("background: %s; border-radius: 4px;" % dot)
            head.addWidget(d, 0, Qt.AlignVCenter)
        tlab = QLabel(title, card)
        tlab.setFont(self.f_card)
        tlab.setStyleSheet("color: %s;" % s["text"])
        head.addWidget(tlab, 0, Qt.AlignVCenter)
        head.addStretch(1)
        if switch is not None:
            head.addWidget(switch, 0, Qt.AlignVCenter)
        cl.addLayout(head)
        if desc:
            dlab = QLabel(desc, card)
            dlab.setFont(self.f_hint)
            dlab.setStyleSheet("color: %s;" % s["hint"])
            dlab.setWordWrap(True)
            dlab.setContentsMargins(20, 0, 20, 10)
            cl.addWidget(dlab)
        lay.addWidget(card)
        lay.addSpacing(14)
        return card

    def _divider(self, card):
        line = QFrame(card)
        line.setFixedHeight(1)
        line.setStyleSheet("background: %s;" % self._skin["line"])
        wrap = QHBoxLayout()
        wrap.setContentsMargins(20, 0, 20, 0)
        wrap.addWidget(line)
        card.layout().addLayout(wrap)

    def _row(self, card, title, desc=None):
        """设置行：标题(+说明)在左，返回右侧控件容器。"""
        self._divider(card)
        row = QHBoxLayout()
        row.setContentsMargins(20, 10, 20, 10)
        row.setSpacing(12)
        left = QVBoxLayout()
        left.setSpacing(3)
        tlab = QLabel(title, card)
        tlab.setFont(self.f_label)
        tlab.setStyleSheet("color: %s;" % self._skin["text"])
        tlab.setWordWrap(True)
        left.addWidget(tlab)
        if desc:
            dlab = QLabel(desc, card)
            dlab.setFont(self.f_hint)
            dlab.setStyleSheet("color: %s;" % self._skin["hint"])
            dlab.setWordWrap(True)
            left.addWidget(dlab)
        row.addLayout(left, 1)
        right = QWidget(card)
        rl = QHBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(8)
        row.addWidget(right, 0, Qt.AlignVCenter)
        card.layout().addLayout(row)
        return rl   # 调用方直接往右侧布局里加控件

    def _field(self, card, label, text, hint=None, secret=False, mono=True):
        """表单字段行：左标签、右圆角输入框，说明挂在输入框下方。

        mono 只留给 Key / SecretAccessKey 这类逐个字符核对的字段；
        接口地址、地域等普通文本走正文字体（等宽字在中文界面里偏窄偏密，
        混排时比其他行"看着怪"）。"""
        s = self._skin
        self._divider(card)
        wrap = QVBoxLayout()
        wrap.setContentsMargins(20, 10, 20, 12)
        wrap.setSpacing(4)
        row = QHBoxLayout()
        row.setSpacing(12)
        lab = QLabel(label, card)
        lab.setFont(self.f_hint)
        lab.setStyleSheet("color: %s;" % s["dim"])
        lab.setFixedWidth(110)
        row.addWidget(lab, 0, Qt.AlignVCenter)
        entry = QLineEdit(str(text), card)
        entry.setFont(self.f_mono if mono else self.f_label)
        if secret:
            entry.setEchoMode(QLineEdit.Password)
            toggle = QToolButton(card)
            toggle.setText("显示")
            toggle.setFont(self.f_hint)
            toggle.setCursor(Qt.PointingHandCursor)

            def _toggle(_c=False, e=entry, b=toggle):
                if e.echoMode() == QLineEdit.Password:
                    e.setEchoMode(QLineEdit.Normal)
                    b.setText("隐藏")
                else:
                    e.setEchoMode(QLineEdit.Password)
                    b.setText("显示")

            toggle.clicked.connect(_toggle)
            row.addWidget(entry, 1)
            row.addWidget(toggle, 0, Qt.AlignVCenter)
        else:
            row.addWidget(entry, 1)
        wrap.addLayout(row)
        if hint:
            hlab = QLabel(hint, card)
            hlab.setFont(self.f_hint)
            hlab.setStyleSheet("color: %s;" % s["hint"])
            hlab.setWordWrap(True)
            hlab.setContentsMargins(122, 0, 0, 0)
            wrap.addWidget(hlab)
        card.layout().addLayout(wrap)
        return entry

    def _color_picker(self, card, key):
        """进度条颜色行：色块按钮（点击选色） + 恢复默认。

        选完立即回调 on_preview 落盘并重绘详情面板，不用重启；
        与卡片底色太接近时绘制阶段会自动提亮/压暗，不会消失。"""
        right = self._row(card, "进度条颜色",
                          "点击色块选颜色，立即生效；与背景太接近会自动校正")
        btn = QPushButton(card)
        btn.setCursor(Qt.PointingHandCursor)
        btn.setFixedSize(96, 26)
        self._paint_swatch(btn, self.bar_colors[key])
        btn.clicked.connect(
            lambda _c=False, k=key, b=btn: self._pick_color(k, b))
        right.addWidget(btn)
        reset = QPushButton("默认", card)
        reset.setCursor(Qt.PointingHandCursor)
        reset.clicked.connect(
            lambda _c=False, k=key, b=btn: self._set_color(
                k, b, DEFAULT_BAR_COLORS[k]))
        right.addWidget(reset)
        right.addStretch(1)

    def _paint_swatch(self, btn, color):
        btn.setText(str(color).upper())
        btn.setStyleSheet(
            "QPushButton { background: %s; color: %s;"
            " border: 1px solid %s; border-radius: 6px; font-weight: 600; }"
            % (color, text_on(color), self._skin["card_line"]))

    def _pick_color(self, key, btn):
        color = QColorDialog.getColor(
            QColor(self.bar_colors.get(key) or DEFAULT_BAR_COLORS[key]),
            self, "选择进度条颜色")
        if color.isValid():
            self._set_color(key, btn, color.name().lower())

    def _set_color(self, key, btn, color):
        self.bar_colors[key] = color
        self._paint_swatch(btn, color)
        if self.on_preview:
            self.on_preview({"bar_colors": {key: color}})

    def _checks(self, card, items, title=None):
        """复选框行（智谱近 N 天用量开关）。"""
        self._divider(card)
        row = QHBoxLayout()
        row.setContentsMargins(20, 8, 20, 12)
        row.setSpacing(16)
        if title:
            tlab = QLabel(title, card)
            tlab.setFont(self.f_label)
            tlab.setStyleSheet("color: %s;" % self._skin["text"])
            row.addWidget(tlab)
            row.addSpacing(4)
        for text, cb in items:
            cb.setFont(self.f_hint)
            row.addWidget(cb)
        row.addStretch(1)
        card.layout().addLayout(row)

    def _info(self, card, title, value):
        """只读信息行：左标题，右说明。"""
        self._divider(card)
        row = QHBoxLayout()
        row.setContentsMargins(20, 9, 20, 9)
        row.setSpacing(12)
        tlab = QLabel(title, card)
        tlab.setFont(self.f_label)
        tlab.setStyleSheet("color: %s;" % self._skin["text"])
        row.addWidget(tlab)
        vlab = QLabel(str(value), card)
        vlab.setFont(self.f_hint)
        vlab.setStyleSheet("color: %s;" % self._skin["dim"])
        vlab.setWordWrap(True)
        row.addWidget(vlab, 1)
        card.layout().addLayout(row)

    def _buttons_row(self, card, specs):
        """按钮行：specs = [(文字, 回调, 是否主按钮), ...]，回调为 None 则跳过。"""
        self._divider(card)
        row = QHBoxLayout()
        row.setContentsMargins(20, 10, 20, 14)
        row.setSpacing(10)
        for text, cmd, primary in specs:
            if cmd is None:
                continue
            btn = QPushButton(text, card)
            btn.setFont(self.f_label)
            btn.setCursor(Qt.PointingHandCursor)
            if primary:
                btn.setProperty("primary", True)
            btn.clicked.connect(cmd)
            row.addWidget(btn)
        row.addStretch(1)
        card.layout().addLayout(row)

    # ---------------- 控件：步进器 / 分段选择器 ----------------

    def _stepper(self, lo, hi, step, unit="", value=0):
        sp = QSpinBox()
        sp.setFont(self.f_label)
        sp.setRange(lo, hi)
        sp.setSingleStep(step)
        sp.setValue(int(value))
        if unit:
            sp.setSuffix(" " + unit)
        sp.setFixedWidth(110)
        sp.setAlignment(Qt.AlignCenter)
        return sp

    def _pill_select(self, options, current):
        """分段选择器：一组互斥按钮，返回 QButtonGroup（取值用 _pill_value）。"""
        group = QButtonGroup(self)
        group.setExclusive(True)
        for i, (text, value) in enumerate(options):
            btn = QPushButton(text)
            btn.setProperty("pill", True)
            btn.setCheckable(True)
            btn.setProperty("value", value)
            btn.setFont(self.f_hint)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setChecked(str(value) == str(current))
            group.addButton(btn, i)
        wrap = QWidget()
        lay = QHBoxLayout(wrap)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        for btn in group.buttons():
            lay.addWidget(btn)
        return wrap, group

    @staticmethod
    def _pill_value(group):
        btn = group.checkedButton()
        if btn is None:
            return None
        v = btn.property("value")
        try:   # QVariant → Python 原生类型
            return v if isinstance(v, (str, int, float)) else str(v)
        except Exception:
            return str(v)

    # ---------------- 五个功能页（内容与 v2.8.7 一致） ----------------

    def _page_providers(self, lay):
        s = self._skin
        self.z_en_sw = Switch(s)
        self.z_en_sw.setChecked(self.z_en)
        card = self._card(lay, "智谱 GLM Coding Plan", C_ACCENT_Z,
                          switch=self.z_en_sw,
                          desc="GLM Coding Plan 套餐额度，含 5 小时 / 本周 / MCP 每月窗口")
        self.z_key_edit = self._field(card, "API Key", self.z_key0, secret=True,
                                      hint="智谱开放平台 → API Keys 页面获取")
        self.z_base_edit = self._field(card, "接口地址", self.z_base0, mono=False,
                                       hint="国际版（z.ai）填 api.z.ai，一般不用改")
        self.z_30d_cb = QCheckBox("近 30 天")
        self.z_30d_cb.setChecked(self.z_30d)
        self.z_15d_cb = QCheckBox("近 15 天")
        self.z_15d_cb.setChecked(self.z_15d)
        self.z_7d_cb = QCheckBox("近 7 天")
        self.z_7d_cb.setChecked(self.z_7d)
        self._checks(card, (("近 30 天", self.z_30d_cb),
                            ("近 15 天", self.z_15d_cb),
                            ("近 7 天", self.z_7d_cb)),
                     title="详情面板历史用量")
        self.z_mcp_cb = QCheckBox("MCP 每月额度")
        self.z_mcp_cb.setChecked(self.z_mcp)
        self._checks(card, (("MCP 每月额度", self.z_mcp_cb),),
                     title="详情面板其他区块")
        self._color_picker(card, "zhipu")

        self.v_en_sw = Switch(s)
        self.v_en_sw.setChecked(self.v_en)
        card = self._card(lay, "火山引擎 Agent Plan", C_ACCENT_V,
                          switch=self.v_en_sw,
                          desc="账号级访问密钥（AK/SK），含 5 小时 / 本周 / 本月窗口")
        self.v_ak_edit = self._field(card, "AccessKey ID", self.v_ak0,
                                     hint="控制台 → 右上角头像 → API 访问密钥（AKLT 开头）")
        self.v_sk_edit = self._field(card, "SecretAccessKey", self.v_sk0,
                                     secret=True,
                                     hint="账号级密钥，不是方舟里的模型 API Key")
        self.v_region_edit = self._field(card, "地域", self.v_region0,
                                         mono=False,
                                         hint="一般保持 cn-beijing")
        self._color_picker(card, "volcano")

        self.d_en_sw = Switch(s)
        self.d_en_sw.setChecked(self.d_en)
        card = self._card(lay, "DeepSeek 开放平台", C_ACCENT_D,
                          switch=self.d_en_sw,
                          desc="账户余额与消耗情况（官方无用量接口，消耗由"
                               "本地余额变化推算）")
        self.d_key_edit = self._field(
            card, "API Key", self.d_key0, secret=True,
            hint="DeepSeek 开放平台 → 左侧「API keys」页面创建（sk- 开头）")
        self.d_exp_sw = Switch(s)
        self.d_exp_sw.setChecked(self.d_exp0)
        right = self._row(
            card, "实验：官方用量接口",
            "调用未在官方文档公开的 /v1/usage 获取按模型消耗，未文档化，"
            "可能随时变更或对部分账户不可用（失败自动回退推算）")
        right.addWidget(self.d_exp_sw)
        right.addStretch(1)
        self._color_picker(card, "deepseek")

        self.q_en_sw = Switch(s)
        self.q_en_sw.setChecked(self.q_en)
        card = self._card(
            lay, "千问 Token Plan（阿里云百炼）", C_ACCENT_Q,
            switch=self.q_en_sw,
            desc="查询 Token Plan 本月已用百分比；需阿里云 AccessKey 签名，"
                 "且必须是订阅所属主账号（子账号读不到），默认关闭")
        self.q_ak_edit = self._field(
            card, "AccessKey ID", self.q_ak0,
            hint="RAM 控制台 → 访问密钥；需具备 Token Plan 查询权限")
        self.q_sk_edit = self._field(
            card, "AccessKey Secret", self.q_sk0, secret=True,
            hint="账号级 AccessKey Secret，不是百炼的模型 API Key")
        self._color_picker(card, "qwen")

        note = QLabel("密钥只保存在本机 config.json（Windows 下经 DPAPI 加密），"
                      "不经过任何第三方服务器；"
                      "不需要的供应商可在卡片右上角关闭，悬浮窗即隐藏该卡片。",
                      self)
        note.setFont(self.f_hint)
        note.setStyleSheet("color: %s;" % s["hint"])
        note.setWordWrap(True)
        lay.addSpacing(2)
        lay.addWidget(note)
        lay.addSpacing(10)

    def _page_refresh(self, lay):
        s = self._skin
        card = self._card(lay, "数据刷新", "#45c1a5",
                          desc="两家供应商每次并行拉取，互不等待")
        right = self._row(card, "自动刷新间隔",
                          "手动编辑 config.json 后，右键「立即刷新」马上生效")
        self.refresh_spin = self._stepper(1, 120, 1, "分钟", self.refresh0)
        right.addWidget(self.refresh_spin)
        right.addStretch(1)

        self.burn_switch = Switch(s)
        self.burn_switch.setChecked(self.burn0)
        card = self._card(lay, "烧速预测", "#45c1a5", switch=self.burn_switch,
                          desc="按近期用量外推 5 小时 / 本周窗口何时用尽，"
                               "提前预警「撑不到重置」，默认关闭")
        self._info(card, "数据来源",
                   "本地 history.jsonl，每次刷新追加一条快照，保留 14 天")
        self._info(card, "显示条件",
                   "至少 4 个样本、跨度约 20 分钟以上；数据不足时保持安静")

        card = self._card(lay, "网络请求", "#45c1a5")
        self._info(card, "超时与重试",
                   "单次超时 20 秒；直连与系统代理两路都失败后自动重试一轮")
        self._info(card, "密钥传输",
                   "请求直接发往供应商官方 API，密钥不经过任何第三方")

    def _page_appearance(self, lay):
        card = self._card(lay, "配色主题", "#a88fff")
        right = self._row(card, "配色主题",
                          "深色 / 浅色固定；自动跟随 Windows 的浅色/深色设置，"
                          "系统切换时界面立即跟着变，设置窗口跟随当前生效的主题")
        # _pill_select 的 options 是 (按钮文案, 取值)，THEME_LABELS 是 (取值, 文案)
        self._theme_wrap, self._theme_group = self._pill_select(
            tuple((label, mode) for mode, label in THEME_LABELS), self.theme0)
        right.addWidget(self._theme_wrap)
        right.addStretch(1)

        card = self._card(lay, "界面尺寸", "#a88fff")
        right = self._row(card, "界面缩放",
                          "觉得悬浮窗太大或太小就调这里，保存后立即生效")
        self._scale_wrap, self._scale_group = self._pill_select(
            tuple((SCALE_SHORT[s], str(s)) for s in SCALE_STEPS), self.scale0)
        right.addWidget(self._scale_wrap)
        right.addStretch(1)
        right = self._row(card, "窗口透明度", "60% ～ 100%，建议 80% 以上")
        self.opacity_spin = self._stepper(60, 100, 1, "%", self.opacity0)
        right.addWidget(self.opacity_spin)
        right.addStretch(1)

        card = self._card(lay, "贴边收起", "#a88fff")
        right = self._row(card, "贴边收起",
                          "拖到屏幕边缘自动收起为胶囊把手，悬停片刻或点击展开；"
                          "抓住把手还能拖去别的边")
        self.edge_switch = Switch(self._skin)
        self.edge_switch.setChecked(self.edge0)
        right.addWidget(self.edge_switch)
        right.addStretch(1)
        right = self._row(card, "收起把手光效",
                          "把手带亮边与呼吸光效，收起后也一眼能找到；"
                          "关闭后为静态纯色")
        self.edge_glow_switch = Switch(self._skin)
        self.edge_glow_switch.setChecked(self.edge_glow0)
        right.addWidget(self.edge_glow_switch)
        right.addStretch(1)
        right = self._row(card, "把手长度", "收起后胶囊把手的长度（40 ～ 240px）")
        self.dock_len_spin = self._stepper(40, 240, 10, "px", self.dock_len0)
        right.addWidget(self.dock_len_spin)
        right.addStretch(1)
        right = self._row(
            card, "把手排布",
            "千问只有月度一条：居中单条最干净；补满空槽保留两条灰底；"
            "合并加粗把两条并成一条")
        self._hl_wrap, self._hl_group = self._pill_select(
            (("居中单条", "center"), ("补满空槽", "fill"),
             ("合并加粗", "merge")), self.handle_layout0)
        right.addWidget(self._hl_wrap)
        right.addStretch(1)

        card = self._card(lay, "设置窗口", "#a88fff")
        right = self._row(card, "设置窗口置顶",
                          "打开后设置窗口始终浮在其它窗口之上；"
                          "默认关闭，可被别的窗口正常遮挡")
        self.s_top_switch = Switch(self._skin)
        self.s_top_switch.setChecked(self.s_top0)
        right.addWidget(self.s_top_switch)
        right.addStretch(1)

    def _page_notify(self, lay):
        card = self._card(lay, "预警阈值", "#f0b34e",
                          desc="进度条、百分比与详情面板按当前档位变色")
        right = self._row(card, "黄色提醒阈值", "用量超过黄档时变黄")
        self.warn_spin = self._stepper(10, 98, 1, "%", self.warn0)
        right.addWidget(self.warn_spin)
        right.addStretch(1)
        right = self._row(card, "红色临界阈值",
                          "超过红档变红；保存时自动保证黄档低于红档")
        self.crit_spin = self._stepper(11, 99, 1, "%", self.crit0)
        right.addWidget(self.crit_spin)
        right.addStretch(1)
        right = self._row(card, "颜色示意")
        for color, label in ((C_GREEN, "正常"), (C_YELLOW, "偏高"),
                             (C_RED, "临界")):
            pill = QLabel(" " + label + " ")
            pill.setFont(self.f_hint)
            pill.setStyleSheet(
                "background: %s; color: #171a20; border-radius: 6px;"
                " padding: 3px 8px;" % color)
            right.addWidget(pill, 0, Qt.AlignVCenter)
        right.addStretch(1)

        self.notify_switch = Switch(self._skin)
        self.notify_switch.setChecked(self.notify0)
        card = self._card(lay, "系统通知", "#f0b34e", switch=self.notify_switch,
                          desc="跨阈值或临近重置时弹 Windows 通知，每个窗口期只提醒一次")
        self._info(card, "提醒时机",
                   "跨黄/红阈值 · 临近重置（约 20 分钟内且用量偏高）· 烧速撑不到重置")

    def _page_advanced(self, lay):
        card = self._card(lay, "开机自启", "#9aa3ad",
                          desc="登录 Windows 后自动启动悬浮窗，右键菜单里也可以设置")
        self._buttons_row(card, (("设置自启", self.on_autostart[0], False),
                                 ("取消自启", self.on_autostart[1], False)))

        card = self._card(lay, "应用", "#9aa3ad")
        self._info(card, "当前版本", "v" + APP_VERSION + "（支持应用内增量更新）")
        if self.on_update:
            self._buttons_row(card, (("检查更新", self.on_update, True),))

        card = self._card(lay, "数据文件", "#9aa3ad",
                          desc="配置与用量历史都是本机文件，升级、重装都不会丢失")
        self._info(card, "配置文件", config_path())
        self._buttons_row(card, (("打开配置文件夹", self._open_config_dir, False),
                                 ("导出配置", self._export_config, False),
                                 ("导入配置", self._import_config, False)))

    # ---------------- 交互 ----------------

    def _open_config_dir(self):
        from PySide6.QtGui import QDesktopServices
        from PySide6.QtCore import QUrl
        try:
            QDesktopServices.openUrl(QUrl.fromLocalFile(data_dir()))
        except Exception:
            diag.err("settings", "打开配置目录失败", ctx=data_dir())

    def _export_config(self):
        """把 config.json 原样复制到用户选的位置。

        文件里含访问密钥（v3.2.0 起为 DPAPI 密文），提示妥善保管；
        密文只有本机用户能解开，跨机器导入时对方需要重新填密钥。"""
        import shutil
        from PySide6.QtWidgets import QFileDialog, QMessageBox
        try:
            path, _ = QFileDialog.getSaveFileName(
                self, "导出配置", "llm-usage-widget-config.json",
                "配置文件 (*.json)")
            if not path:
                return
            shutil.copyfile(config_path(), path)
            QMessageBox.information(
                self, "导出配置",
                "已导出到：\n%s\n\n注意：文件里包含访问密钥（已按本机加密），"
                "请妥善保管，不要发给他人。" % path)
        except Exception as e:
            QMessageBox.warning(self, "导出配置", "导出失败：%s" % e)

    def _import_config(self):
        """导入备份的 config.json：与现有配置深合并后落盘。

        密钥在本机是 DPAPI 加密存的（v3.2.0 起），其他电脑导出的密文
        在本机解不开——导入前先探测，解不开的密钥置空并提示重新填写。
        导入成功后关闭设置窗（窗内表单还是导入前的旧值，留着继续点
        「保存并应用」会把导入结果覆盖回去），部分项重启后生效。"""
        from PySide6.QtWidgets import QFileDialog, QMessageBox
        from core.config import (SECRET_FIELDS, deep_merge, load_config,
                                 save_config_patch)
        from core.secure_store import decrypt_secret, is_encrypted
        try:
            path, _ = QFileDialog.getOpenFileName(
                self, "导入配置", "", "配置文件 (*.json);;所有文件 (*)")
            if not path:
                return
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                raise ValueError("文件内容不是有效的配置（需为 JSON 对象）")
            stale = []
            for section, key in SECRET_FIELDS:
                sub = data.get(section)
                v = sub.get(key) if isinstance(sub, dict) else None
                if isinstance(v, str) and is_encrypted(v) \
                        and not decrypt_secret(v):
                    stale.append((section, key))
            merged = deep_merge(load_config(), data)
            for section, key in stale:
                # 解不开的密文落盘没意义（运行时解密会得到空串），置空
                # 让供应商页显示「未配置」
                if isinstance(merged.get(section), dict):
                    merged[section][key] = ""
            save_config_patch(merged)
            msg = "已导入并应用。\n\n部分设置（开机自启、主题等）重启应用后生效。"
            if stale:
                msg += ("\n\n注意：导入文件中的 %s 密钥来自其他电脑，本机无法"
                        "解密，已置空，请到「供应商与账号」页重新填写。"
                        % "、".join({"zhipu": "智谱",
                                     "volcano": "火山引擎",
                                     "deepseek": "DeepSeek",
                                     "qwen": "千问 Token Plan"}.get(s, s)
                                    for s, _k in stale))
            QMessageBox.information(self, "导入配置", msg)
            self._close()
        except Exception as e:
            QMessageBox.warning(self, "导入配置", "导入失败：%s" % e)

    def _native_hwnd(self):
        """悬浮窗的置顶守护把本窗口也重新钉住时要用原生句柄。"""
        try:
            return int(self.winId())
        except Exception:
            return 0

    def reject(self):
        self._close()

    def closeEvent(self, ev):
        ev.accept()
        self._close()

    def _close(self):
        if self._closed:
            return
        self._closed = True
        cb, self.on_close = self.on_close, None
        if cb:
            try:
                cb()
            except Exception:
                diag.err("settings", "关闭回调执行失败")
        self.hide()
        self.deleteLater()

    def _save(self):
        """汇总表单为配置 patch（脏值收敛规则与 v2 _save 逐条一致）。"""
        # 页面是懒构建的（首次进入才创建）：没点开过的页里控件还不存在，
        # 直接读 _scale_group / warn_spin 等会 AttributeError，在 Qt 槽里
        # 被静默吞掉，表现为「点保存毫无反应、什么都没保存」。
        # 保存前先把全部页面补建齐（只发生一次，开销很小）。
        for key, _label, _sub, _hue in SET_PAGES:
            if key not in self._pages:
                self._pages[key] = self._make_page(key)
                self._pages_widget.addWidget(self._pages[key])
        scale = self._pill_value(self._scale_group)
        try:
            scale = float(scale)
        except (TypeError, ValueError):
            scale = 1.0
        if scale not in SCALE_STEPS:      # 脏值收敛到最近的合法档位
            scale = min(SCALE_STEPS, key=lambda s: abs(s - scale))
        theme = norm_theme_mode(self._pill_value(self._theme_group) or self.theme0)
        warn = int(self.warn_spin.value())
        crit = int(self.crit_spin.value())
        if warn >= crit:  # 保证黄 < 红
            warn, crit = crit - 1, crit
        # ---- DeepSeek API Key 校验（占位符/空值/误粘贴换行给中文提示）----
        d_key_raw = self.d_key_edit.text()
        d_key = d_key_raw.strip()
        if self.d_en_sw.isChecked():
            from PySide6.QtWidgets import QMessageBox
            if "\n" in d_key_raw or "\r" in d_key_raw:
                QMessageBox.warning(
                    self, "DeepSeek API Key",
                    "API Key 中包含换行，可能是误粘贴了多行内容，"
                    "请重新粘贴后再保存。")
                return
            if not d_key or "这里填" in d_key:
                ret = QMessageBox.question(
                    self, "DeepSeek 未配置",
                    "已启用 DeepSeek 但未填写 API Key，保存后余额卡片将一直"
                    "提示「未配置 API Key」。\n\n仍要保存吗？",
                    QMessageBox.Yes | QMessageBox.No)
                if ret != QMessageBox.Yes:
                    return
        # ---- 千问 Token Plan：启用了但 AccessKey 不完整时提醒（仍允许保存）----
        q_ak = self.q_ak_edit.text().strip()
        q_sk = self.q_sk_edit.text().strip()
        if self.q_en_sw.isChecked() and (
                not q_ak or "这里填" in q_ak
                or not q_sk or "这里填" in q_sk):
            from PySide6.QtWidgets import QMessageBox
            ret = QMessageBox.question(
                self, "千问 Token Plan 未配置",
                "已启用千问 Token Plan 但 AccessKey ID / Secret 未填写完整，"
                "保存后该卡片会一直提示「未配置 AccessKey」。\n\n仍要保存吗？",
                QMessageBox.Yes | QMessageBox.No)
            if ret != QMessageBox.Yes:
                return
        patch = {
            "zhipu": {
                "enabled": bool(self.z_en_sw.isChecked()),
                "api_key": self.z_key_edit.text().strip(),
                "base_url": self.z_base_edit.text().strip() or "open.bigmodel.cn",
                "show_30d": bool(self.z_30d_cb.isChecked()),
                "show_15d": bool(self.z_15d_cb.isChecked()),
                "show_7d": bool(self.z_7d_cb.isChecked()),
                "show_mcp": bool(self.z_mcp_cb.isChecked()),
            },
            "volcano": {
                "enabled": bool(self.v_en_sw.isChecked()),
                "access_key_id": self.v_ak_edit.text().strip(),
                "secret_access_key": self.v_sk_edit.text().strip(),
                "region": self.v_region_edit.text().strip() or "cn-beijing",
            },
            "deepseek": {
                "enabled": bool(self.d_en_sw.isChecked()),
                "api_key": d_key,
                "experimental_usage": bool(self.d_exp_sw.isChecked()),
            },
            "qwen": {
                "enabled": bool(self.q_en_sw.isChecked()),
                "access_key_id": q_ak,
                "access_key_secret": q_sk,
            },
            "bar_colors": norm_bar_colors(self.bar_colors),
            "theme": theme,
            "settings_topmost": bool(self.s_top_switch.isChecked()),
            "edge_dock": bool(self.edge_switch.isChecked()),
            "edge_glow": bool(self.edge_glow_switch.isChecked()),
            "handle_layout": norm_handle_layout(
                self._pill_value(self._hl_group)),
            "dock_len": int(self.dock_len_spin.value()),
            "ui_scale": scale,
            "opacity": min(1.0, max(0.6, int(self.opacity_spin.value()) / 100.0)),
            "refresh_minutes": int(self.refresh_spin.value()),
            "warn_percent": warn,
            "critical_percent": crit,
            "notify": bool(self.notify_switch.isChecked()),
            "burn_predict": bool(self.burn_switch.isChecked()),
        }
        self._close()
        self.on_apply(patch)
