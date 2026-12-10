# -*- coding: utf-8 -*-
"""悬浮窗主窗口（PySide6）。

从 v2 UsageWidget 移植：
- 无边框 + 常驻置顶（FramelessWindowHint + WindowStaysOnTopHint + 置顶守护）
- WA_TranslucentBackground 实现真圆角（替代 v2 的透明色 chroma key）
- 贴边收起/悬停展开：QPropertyAnimation（位移 + 透明度并行）
- 收起态为细长胶囊把手，内嵌各供应商微型进度条（v2 经典样式）：
  悬停 200ms 防误触展开、微放大（Property 动画）、可拖去四边换边
- 拖动、边缘检测、位置记忆与越界复位、深浅主题（自动=跟随系统深浅色）
- 刷新链：工作线程并行拉取两家供应商，信号回主线程应用
- 阈值/烧速系统通知（core.notify）、本地历史（core.burn_predict）

尺寸公式与 v2 一致，坐标一律用 Qt 逻辑像素（DPI 原生缩放，
用户缩放 ui_scale 直接作为像素系数 k，不再乘 DPI/96）。"""

import datetime
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from PySide6.QtCore import QObject, QPoint, QPropertyAnimation, QTimer, Qt, Signal
from PySide6.QtCore import Property, QEasingCurve, QParallelAnimationGroup
from PySide6.QtGui import QCursor, QFont, QFontDatabase, QPainter, QActionGroup
from PySide6.QtWidgets import QMenu, QMessageBox, QWidget

from core import diag_log as diag
from core import notify as core_notify
from core.burn_predict import (HIST_KEY_MAP, append_history, load_history,
                               norm_epoch)
from core.config import APP_NAME, APP_VERSION, _to_bool, _to_int, deep_merge, \
    is_placeholder, load_config, norm_provider_order, reorder_providers, \
    save_config_patch
from core.refresh_status import FAIL_REMIND_STREAK, FailStreak, stale_suffix

from core import panel_order as po

from . import detail_panel as dp
from . import win32
from .theme import FONT_FAMILY_CANDIDATES, THEME_LABELS, THEMES, norm_theme_mode


def _f(v, default):
    """宽松转 float（脏配置容错）。"""
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


# 收起把手胶囊的悬停动效参数（规范：默认 85%、悬停 100% + 微放大 1.05）
DOCK_ALPHA = 0.85
HOVER_DELAY_MS = 200     # 悬停防误触延迟：到点才展开完整面板
HOVER_SCALE = 1.05
FX_MS = 160              # 悬停进/出动效时长（透明度/缩放）


class _HandleFx(QObject):
    """收起把手悬停动效的动画载体（PySide6 Property）。

    QPropertyAnimation 只认 Qt 元对象属性，QWidget.setProperty 的动态
    属性对动画系统不可见，所以把微放大 scale 放在这个独立 QObject 上，
    值变化发 changed 信号让把手重绘。"""
    changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._scale = 1.0

    def _get_scale(self):
        return self._scale

    def _set_scale(self, v):
        try:
            v = max(0.5, min(2.0, float(v)))
        except (TypeError, ValueError):
            return
        if abs(v - self._scale) > 1e-4:
            self._scale = v
            self.changed.emit()

    scale = Property(float, _get_scale, _set_scale, notify=changed)

    def set_values(self, scale):
        """无动画兜底：直接落到目标值。"""
        self._set_scale(scale)


# ---------------- 屏幕可见性判定（启动防呆 / 托盘一键找回共用） ----------------

def estimate_window_size(k=1.0):
    """详情面板外接矩形的保守估算，免实例化窗口就能做可见性判断。
    宽按 300k 收口；高度随数据行数浮动（MCP/近N天行都可能展开），
    取明显偏大的 560k——宁可误判“不可见”多复位一次，不放跑真丢窗。"""
    return int(300 * k) + 8, int(560 * k)


def pos_on_any_screen(x, y, w, h, min_visible=60):
    """窗口矩形是否至少 min_visible×min_visible 落在任一屏幕可用区内。

    用 availableGeometry（去掉任务栏等系统占位）而非 geometry，
    避免复位后的“可见位置”其实被任务栏盖住。无 QApplication
    （纯逻辑单测）时视为可见，不做拦截；Qt 异常同样放行不拦截。"""
    try:
        from PySide6.QtGui import QGuiApplication
        app = QGuiApplication.instance()
        if app is None:
            return True
        for scr in (app.screens() or []):
            ag = scr.availableGeometry()
            ix = min(x + w, ag.x() + ag.width()) - max(x, ag.x())
            iy = min(y + h, ag.y() + ag.height()) - max(y, ag.y())
            if ix >= min_visible and iy >= min_visible:
                return True
    except Exception:
        diag.err("main_widget", "屏幕可见性判定异常，按可见放行")
        return True
    return False


def default_visible_pos(k=1.0):
    """主屏可用区右下角默认位置（留出任务栏与约 16k px 边距）。"""
    try:
        from PySide6.QtGui import QGuiApplication
        scr = QGuiApplication.primaryScreen()
        if scr is not None:
            ag = scr.availableGeometry()
            w, h = estimate_window_size(k)
            x = ag.x() + ag.width() - w - int(16 * k)
            y = ag.y() + ag.height() - h - int(16 * k)
            return max(ag.x(), x), max(ag.y(), y)
    except Exception:
        diag.err("main_widget", "取主屏可用区失败，落回默认位置 120,120")
        pass
    return 120, 120


class _RefreshBridge(QObject):
    """工作线程 → 主线程的结果桥（跨线程信号自动排队）。"""

    # zhipu, volcano, deepseek, qwen, 配置快照
    done = Signal(object, object, object, object, object)


class UsageWidget(QWidget):

    def __init__(self, pos_reset=False):
        super().__init__(None)
        # 启动防呆：app.py 校验记忆位置不可见并已重置时为 True，
        # 窗口就绪后 toast 告知用户（配置里的新位置已由 app.py 落盘）
        self._pos_reset = bool(pos_reset)
        self.cfg = load_config()
        self.data = {"zhipu": None, "volcano": None, "deepseek": None,
                     "qwen": None}
        self.errors = {"zhipu": "", "volcano": "", "deepseek": "", "qwen": ""}
        self.last_ok_time = None
        self._fail_streak = FailStreak()   # 连续失败计数（第 3 轮提醒一次）
        self.updating = False
        self.status_text = ""
        self._placed = False
        self._drag_offset = None
        self._moved = False
        self._prov_drag = None   # 详情面板内拖动供应商排序的状态
        # ---- 历史与通知 ----
        # 烧速预测与 DeepSeek 消耗推算共用本地历史快照
        self._hist = (load_history(8 * 86400)
                      if (self.cfg.get("burn_predict", False)
                          or self.cfg.get("deepseek", {}).get("enabled", False))
                      else [])
        self._notify_state = {}                # "prov:窗口" → 预警去重状态
        self._hwnd_cache = 0

        # ---- 贴边收起状态 ----
        self.dock_state = "none"   # none / docked / expanded / expanding
        self.dock_side = str(self.cfg.get("dock_side", "none") or "none")
        self._animating = False
        self._anim_group = None
        self._breath_anim = None   # 收起把手的呼吸光效（循环透明度动画）
        self._suppress_collapse = False
        # ---- 收起把手胶囊悬停动效（Property 动画载体 + 防误触计时）----
        self._handle_hover = False
        self._fx = _HandleFx(self)
        self._fx.changed.connect(self._on_fx_changed)
        self._fx_anim = None    # 悬停微放大动画
        self._alpha_anim = None # 悬停透明度过渡动画
        # ---- 详情面板倒计时刷新 ----
        self._detail_tick = None
        # ---- 置顶守护 ----
        self._topmost_timer = QTimer(self)
        self._topmost_timer.timeout.connect(self._topmost_tick)
        self._topmost_paused = False   # 右键菜单显示期间暂停置顶
        self._topmost_hwnd = 0
        # ---- 定时器 ----
        self._collapse_timer = QTimer(self)     # 展开态 → 自动收回
        self._collapse_timer.setSingleShot(True)
        self._collapse_timer.timeout.connect(self._collapse_to_dock)
        self._hover_timer = QTimer(self)        # 把手悬停防误触延迟展开
        self._hover_timer.setSingleShot(True)
        self._hover_timer.timeout.connect(self._hover_expand)
        self._recheck_timer = QTimer(self)      # Leave 误报复核
        self._recheck_timer.setSingleShot(True)
        self._recheck_timer.timeout.connect(self._recheck_pointer)
        self._drag_timer = QTimer(self)         # 拖动节流（约 10ms 应用一次）
        self._drag_timer.setSingleShot(True)
        self._drag_timer.timeout.connect(self._apply_drag_move)
        self._detail_timer = QTimer(self)       # 面板停留期间倒计时刷新
        self._detail_timer.setSingleShot(True)
        self._detail_timer.timeout.connect(self._detail_tick_cb)
        self._refresh_timer = QTimer(self)      # 自动刷新链
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.timeout.connect(self.refresh_async)
        self._screen_recover_timer = QTimer(self)   # 显示器拔插后的复位抖动缓冲
        self._screen_recover_timer.setSingleShot(True)
        self._screen_recover_timer.timeout.connect(self._recover_window_pos)
        # 跟随系统主题：定时比对注册表，Windows 切换深浅色时热切换（无需重启）
        self._sys_theme_timer = QTimer(self)
        self._sys_theme_timer.setInterval(3000)
        self._sys_theme_timer.timeout.connect(self._poll_system_theme)
        self._sys_theme_timer.start()
        # ---- 配色主题 ----
        self.theme_eff = "dark"
        self.t = dict(THEMES["dark"])
        self.cur_w = 0
        self.cur_h = 0
        self._settings_open = None
        # 正在显示的提示窗（toast / 新版本气泡 / 对话框）：置顶守护据此
        # 暂时让位，否则悬浮窗每 1.5 秒重新置顶会把提示压到下面
        self._feedback = []

        # 启动时恢复上次的贴边收起状态
        if (self.cfg.get("edge_dock", False)
                and self.dock_side in ("left", "right", "top", "bottom")):
            self.dock_state = "docked"

        self._metrics()
        self._pick_fonts()
        self._bridge = _RefreshBridge()
        self._bridge.done.connect(self._apply_refresh)
        self._setup_updater()
        self._build_window()
        self._build_menu()
        self._apply_theme(force=True)
        self.redraw()
        if self._needs_setup():
            self.status_text = "未配置，右键打开设置"
            self.redraw()
            QTimer.singleShot(500, self.open_settings)
        QTimer.singleShot(300, self.refresh_async)
        QTimer.singleShot(30000, self._silent_update_check)
        self._start_topmost_guard()
        self._watch_screens()
        if self.dock_state == "docked":
            self._start_breathing()   # 启动即收起：把手呼吸光效立即可见
        if self._pos_reset:
            # 等首轮布局/可能的设置窗都落定后再提示，避免气泡被盖住
            QTimer.singleShot(1200, lambda: self._toast("窗口位置已重置"))

    # ---------------- 尺寸与字体 ----------------

    def _metrics(self):
        us = _f(self.cfg.get("ui_scale", 1.0), 1.0)
        us = min(1.3, max(0.75, us))
        self.uscale = us
        # Qt 逻辑像素已按系统 DPI 原生缩放，这里只乘用户缩放
        self.k = us
        self.bar_h = max(4, int(5 * self.k))
        self.radius = max(7, int(10 * self.k))

    def _pick_fonts(self):
        try:
            families = set(QFontDatabase.families())
        except Exception:
            diag.err("main_widget", "字体列表读取失败，走默认族")
            families = set()
        fam = None
        for f in FONT_FAMILY_CANDIDATES:
            if f in families:
                fam = f
                break
        if not fam:
            fam = QFont().defaultFamily()
        self.font_family = fam
        us = self.uscale

        def snap4(px):
            """逻辑字号对齐到 4 的倍数（仅在偏差 ≤1px 时）。

            setPixelSize 是逻辑像素，光栅化时乘 devicePixelRatio；Windows
            缩放恒为 25% 的整数倍（DPR = k/4），所以 4 的倍数字号在
            100/125/150/175/200% 下设备像素全是整数，字体引擎才会走整像素
            网格 + hinting。用户缩放 ui_scale 非 1.0 时可能偏差更大，
            那就保持原值，不为了对齐去改设计字号，只靠下面的 hinting 兜底。"""
            px = max(6, int(round(px)))
            near = int(round(px / 4.0)) * 4
            return near if near >= 6 and abs(near - px) <= 1 else px

        def mk(size, bold=False):
            f = QFont(fam)
            f.setPixelSize(snap4(size * us))
            f.setBold(bold)
            f.setHintingPreference(QFont.PreferFullHinting)
            return f

        # 基准字号全部取 4 的倍数（原 9/9/7/11 在 125% 下落到
        # 11.25/11.25/8.75/13.75，全部非整数 → 发虚）：
        #   8  →  8 / 10 / 12 / 14 / 16
        #   12 → 12 / 15 / 18 / 21 / 24
        self.fonts = {
            "title": mk(8, True),
            "text": mk(8),
            "small": mk(8),
            "pct": mk(12, True),
        }

    # ---------------- 窗口 ----------------

    def _build_window(self):
        self.setWindowTitle(APP_NAME)
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
                            | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground, True)  # 真圆角
        self._restore_alpha()
        self.setMouseTracking(True)   # 悬停供应商标题时切换抓手光标

    def _screen(self):
        try:
            scr = self.screen()
            if scr is not None:
                return scr
        except Exception:
            diag.err("main_widget", "窗口 QScreen 获取失败，用主屏兜底")
            pass
        from PySide6.QtGui import QGuiApplication
        return QGuiApplication.primaryScreen()

    def _screen_size(self):
        g = self._screen().geometry()
        return g.width(), g.height()

    def _restore_alpha(self):
        """按状态恢复窗口透明度：收起把手 85%（悬停 100%），其余为用户设置值。"""
        if self.dock_state == "docked":
            self.setWindowOpacity(1.0 if self._handle_hover else DOCK_ALPHA)
            return
        self.setWindowOpacity(min(1.0, max(0.3, _f(self.cfg.get("opacity", 0.96), 0.96))))

    def redraw(self):
        """总入口：贴边收起时画把手，其余状态都是完整详情面板。"""
        if self.dock_state == "docked":
            self._layout_handle_window()
        else:
            self._layout_detail_window()
        self.update()

    def _detail_layout(self):
        return dp.layout_blocks(self.data, self.errors, self.cfg,
                                self._hist, self.k)

    def _compute_layout_size(self):
        return self._detail_layout()[:2]

    def _status_right(self):
        if self.updating:
            return "刷新中…"
        if self.last_ok_time:
            return "更新于 " + self.last_ok_time.strftime("%H:%M:%S")
        return "尚未更新"

    def _layout_detail_window(self):
        w, h, blocks, pad = self._detail_layout()
        self.cur_w, self.cur_h = w, h
        self.resize(w, h)
        if self._prov_drag is None:
            self.setCursor(Qt.ArrowCursor)
        if not self._placed:
            x, y0 = self._clamp_start_pos()
            self.move(x, y0)
            self._placed = True

    def paintEvent(self, _ev):
        p = QPainter(self)
        if self.dock_state == "docked":
            self._paint_dock_handle(p)
        else:
            w, h, blocks, pad = self._detail_layout()
            dp.paint_detail(p, w, h, blocks, pad, self.t, self.cfg,
                            self.fonts, self.radius, self._status_right(),
                            self.updating, self.last_ok_time, self.k,
                            APP_VERSION, self.font_family, drag=self._prov_drag)

    def _paint_dock_handle(self, p):
        """收起把手（v2 经典样式）：细长胶囊内嵌各供应商微型进度条，
        随悬停微放大重绘。"""
        side = (self.dock_side
                if self.dock_side in ("left", "right", "top", "bottom")
                else "left")   # 脏配置兜底
        hw, hl = self._handle_size()   # 注意：这是 (宽, 高)，随边向换轴
        thick = hw if side in ("left", "right") else hl
        dp.paint_handle(
            p, self.width(), self.height(), side, thick, self._handle_margin(),
            self.k, self.t, self.cfg, self.data, scale=self._fx.scale)

    # ---------------- 右键菜单 ----------------

    def _build_menu(self):
        try:
            self.menu.close()
            self.menu.deleteLater()
        except Exception:
            diag.err("main_widget", "旧右键菜单销毁失败（重建继续）")
            pass
        t = self.t
        self.menu = QMenu(self)
        # 悬浮窗常驻置顶：菜单弹窗也带上置顶标记，避免被压在下面
        self.menu.setWindowFlags(self.menu.windowFlags() | Qt.WindowStaysOnTopHint)
        # 菜单配色跟随悬浮窗主题（QSS 作用于菜单及其子菜单）
        self.menu.setStyleSheet(
            "QMenu { background: %(card)s; color: %(text)s;"
            " border: 1px solid %(line)s; border-radius: 8px; padding: 4px; }"
            "QMenu::item { padding: 5px 22px 5px 12px; border-radius: 5px; }"
            "QMenu::item:selected { background: %(hover)s; }"
            "QMenu::separator { height: 1px; background: %(line)s;"
            " margin: 4px 8px; }"
            % {"card": t["card"], "text": t["text"], "line": t["line"],
               "hover": t["tag_z"]})

        act = self.menu.addAction("立即刷新", self.refresh_async)
        act.setEnabled(not self.updating)
        self.menu.addAction("设置…", self.open_settings)
        if self.updater and self.updater.pkg:
            self.menu.addAction("检查更新…", self._manual_update_check)
        self.menu.addSeparator()

        # 配色主题（互斥三选；自动档跟随 Windows 深浅色）
        theme_menu = self.menu.addMenu("配色主题")
        group = QActionGroup(theme_menu)
        group.setExclusive(True)
        self._theme_actions = {}
        cur_mode = norm_theme_mode(self.cfg.get("theme", "system"))
        for mode, label in THEME_LABELS:
            a = theme_menu.addAction(label)
            a.setCheckable(True)
            a.setChecked(cur_mode == mode)
            a.triggered.connect(lambda _c=False, m=mode: self._set_theme(m))
            group.addAction(a)
            self._theme_actions[mode] = a

        dock_act = self.menu.addAction("贴边自动收起", lambda: None)
        dock_act.setCheckable(True)
        dock_act.setChecked(bool(self.cfg.get("edge_dock", False)))
        dock_act.triggered.connect(
            lambda checked: self._toggle_edge_dock(checked))
        self._dock_action = dock_act
        self.menu.addSeparator()

        auto_menu = self.menu.addMenu("开机自启")
        auto_menu.addAction("设置开机自启", self.enable_autostart)
        auto_menu.addAction("取消开机自启", self.disable_autostart)

        self.menu.addSeparator()
        self.menu.addAction("退出", self.quit)

    def _popup_menu(self, global_pos):
        self._topmost_paused = True
        if not self._topmost_hwnd:
            self._topmost_hwnd = self._native_hwnd()
        win32.release_topmost(self._topmost_hwnd)
        try:
            self.menu.exec(global_pos)
        finally:
            self._topmost_paused = False
            win32.assert_topmost(self._topmost_hwnd)
            self._suppress_collapse = False
            # 菜单关闭后，若指针已不在窗口上则启动收回计时
            if (self.dock_state == "expanded" and not self._animating
                    and not self._pointer_in_window(QCursor.pos())):
                self._collapse_timer.start(300)

    def _native_hwnd(self):
        try:
            return int(self.winId())
        except Exception:
            diag.err("main_widget", "winId 获取失败，hwnd 记 0")
            return 0

    def contextMenuEvent(self, _ev):
        self._cancel_collapse_timer()
        self._hover_timer.stop()   # 右键弹菜单：本次悬停展开作废
        # 右键菜单打开期间不要自动收回（指针移到菜单上会触发 Leave）
        self._suppress_collapse = True
        self._popup_menu(QCursor.pos())

    def _toggle_edge_dock(self, checked):
        """开/关贴边自动收起。关闭时若正处于收起状态则恢复普通窗口。"""
        val = bool(checked)
        self.cfg["edge_dock"] = val
        save_config_patch({"edge_dock": val})
        if not val and self.dock_state == "docked":
            self._snap_to_expanded()  # 直接恢复普通窗口（不会再自动收回）

    def _set_theme(self, mode):
        """右键菜单切换配色主题，立即生效并保存。

        旧配置里的 "auto" 在这里会归一化成 "system"（自动跟随系统）。"""
        mode = norm_theme_mode(mode)
        self.cfg["theme"] = mode
        save_config_patch({"theme": mode})
        for m, act in getattr(self, "_theme_actions", {}).items():
            act.setChecked(m == mode)
        self._apply_theme(force=True)
        self.redraw()

    # ---------------- 拖动 ----------------

    def _detail_spans(self):
        _w, _h, blocks, pad = self._detail_layout()
        return blocks, pad

    def _begin_provider_drag(self, y):
        """按在供应商标题行上 → 开始面板内排序（不移动窗口）。"""
        blocks, pad = self._detail_spans()
        spans = po.provider_header_spans(blocks, pad, self.k)
        if len(spans) < 2:        # 只有一家时排序没有意义
            return False
        key = po.provider_at(blocks, pad, self.k, y)
        if key is None:
            return False
        keys = [s[0] for s in spans]
        self._prov_drag = {"key": key, "target": keys.index(key)}
        self.setCursor(Qt.ClosedHandCursor)
        return True

    def _update_hover_cursor(self, y):
        """悬停在供应商标题行时显示抓手，其余区域保持箭头。"""
        if self.dock_state == "docked":
            return
        blocks, pad = self._detail_spans()
        over = (len(po.provider_header_spans(blocks, pad, self.k)) >= 2
                and po.provider_at(blocks, pad, self.k, y) is not None)
        self.setCursor(Qt.OpenHandCursor if over else Qt.ArrowCursor)

    def _commit_provider_drag(self):
        """松手即生效：把新顺序写回配置并重绘（失败/未启用的槽位不动）。"""
        drag = self._prov_drag
        self._prov_drag = None
        self.setCursor(Qt.ArrowCursor)
        blocks, pad = self._detail_spans()
        visible = [s[0] for s in po.provider_header_spans(blocks, pad, self.k)]
        order = norm_provider_order(self.cfg.get("provider_order"))
        new_order = reorder_providers(order, visible, drag["key"],
                                      drag["target"])
        if new_order != order:
            self.cfg["provider_order"] = new_order
            save_config_patch({"provider_order": new_order})
        self.redraw()

    def mousePressEvent(self, e):
        if e.button() != Qt.LeftButton:
            return
        self._cancel_collapse_timer()
        self._cancel_detail_tick()
        # 从收起把手态开始拖动：先瞬间恢复成正常窗口（贴边展开位）。
        # 展开态不在此转自由窗口 —— 纯点击（未移动）时必须保持
        # dock_state == "expanded"，否则 Leave 后不会自动收回（卡住）
        snap_pos = None
        if self.dock_state == "docked":
            snap_pos = self._snap_to_expanded()
        elif self._begin_provider_drag(e.position().y()):
            return
        gp = e.globalPosition().toPoint()
        if snap_pos is not None:
            wx, wy = snap_pos
        else:
            wx, wy = self.x(), self.y()
        self._drag_offset = (gp.x() - wx, gp.y() - wy)
        self._drag_origin = (wx, wy)
        self._moved = False
        self._drag_pending = None

    def mouseMoveEvent(self, e):
        # ---- 详情面板内拖动供应商排序 ----
        if self._prov_drag is not None and (e.buttons() & Qt.LeftButton):
            blocks, pad = self._detail_spans()
            target = po.drop_index(blocks, pad, self.k,
                                   e.position().y(), self._prov_drag["key"])
            if target != self._prov_drag["target"]:
                self._prov_drag["target"] = target
                self.redraw()   # 只重画插入提示线
            return
        if not self._drag_offset:
            self._update_hover_cursor(e.position().y())
            return
        if not (e.buttons() & Qt.LeftButton):
            return
        gp = e.globalPosition().toPoint()
        x = gp.x() - self._drag_offset[0]
        y = gp.y() - self._drag_offset[1]
        ox, oy = self._drag_origin
        if abs(x - ox) + abs(y - oy) > 3:
            self._moved = True
        # 节流：合并高频鼠标事件，约每 10ms 应用一次
        self._drag_pending = (x, y)
        if not self._drag_timer.isActive():
            self._drag_timer.start(10)

    def _apply_drag_move(self):
        if self._drag_pending and self._drag_offset:
            x, y = self._drag_pending
            self._drag_pending = None
            self.move(x, y)

    def mouseReleaseEvent(self, e):
        if e.button() != Qt.LeftButton:
            return
        if self._prov_drag is not None:
            self._commit_provider_drag()
            return
        frm = None
        if self._drag_pending:
            frm = self._drag_pending
            self._drag_pending = None
            self.move(*frm)
        self._drag_offset = None
        self._drag_timer.stop()
        if not self._moved:
            return
        # 拖动结束时检测是否贴近屏幕边缘 → 自动收起
        side = self._detect_edge() if self.cfg.get("edge_dock", False) else None
        if side:
            self._dock_to(side, frm=frm)
            return
        if self.dock_state == "expanded":
            # 从贴边展开态被拖走：转为自由窗口，停用自动收回
            self.dock_state = "none"
            self._placed = True
            self._cancel_detail_tick()
        if self.dock_side != "none":
            self.dock_side = "none"
            save_config_patch({"dock_side": "none"})
        self._save_window_pos()
        if self._apply_theme():   # 拖到了明暗不同的背景上，自动换主题
            self.redraw()

    def _save_window_pos(self):
        # 贴边收起时窗口只是一条把手，保存它的坐标会让下次启动按
        # 完整窗口高度校验时判成越界、把展开位置覆盖掉。
        if self.dock_state in ("docked", "expanding"):
            return
        save_config_patch({"window_x": self.x(), "window_y": self.y()})

    def _detect_edge(self, threshold=26):
        """返回当前窗口离哪条屏幕边最近（在阈值内），否则 None。"""
        x, y = self.x(), self.y()
        w, h = self.width(), self.height()
        sw, sh = self._screen_size()
        dists = {"left": x, "top": y,
                 "right": sw - (x + w), "bottom": sh - (y + h)}
        side = min(dists, key=dists.get)
        return side if dists[side] <= threshold else None

    # ---------------- 配色主题 ----------------

    def _apply_theme(self, force=False):
        """按配置刷新主题；返回主题是否发生变化。

        dark / light 固定；system 跟随 Windows「应用模式」的深浅色，
        注册表读不到或值异常时回退现有默认主题（深色）。"""
        mode = norm_theme_mode(self.cfg.get("theme", "system"))
        eff = mode
        if mode == "system":
            light = win32.apps_use_light_theme()
            eff = "light" if light else "dark"
        changed = (eff != self.theme_eff) or force
        self.theme_eff = eff
        self.t = THEMES[eff]
        return changed

    def _poll_system_theme(self):
        """跟随系统档：定时比对注册表，系统切深浅色时热切换（无需重启）。

        深色/浅色档直接返回，不做任何注册表访问；切档后主题有变化才重绘，
        并立刻同步托盘图标与菜单。"""
        if norm_theme_mode(self.cfg.get("theme", "system")) != "system":
            return
        if not self._apply_theme():
            return
        self.redraw()
        tray = getattr(self, "_tray", None)
        try:
            if tray is not None:
                tray._sync_status()
        except Exception:
            diag.err("main_widget", "主题热切换后托盘同步失败")
            pass

    # ---------------- 贴边自动收起 ----------------

    def _cancel_collapse_timer(self):
        self._collapse_timer.stop()
        self._recheck_timer.stop()

    def _cancel_detail_tick(self):
        self._detail_timer.stop()

    # ---------------- 收起把手可见性（描边 + 呼吸光效 + 首次提示） ----------------

    DOCK_SIDE_NAME = {"left": "左缘", "right": "右缘",
                      "top": "顶缘", "bottom": "底缘"}

    def _start_breathing(self):
        """收起把手呼吸光效：窗口透明度 0.85~1.0 缓入缓出无限循环。

        只在 docked 态且 edge_glow 开启时运行（设置里关了就是 85% 静态
        胶囊）；悬停动效接管透明度期间不启动。任何位移/展开动画开始前
        必须先 _stop_breathing，避免两个动画同时驱动 windowOpacity 打架。"""
        if self._breath_anim is not None:
            return
        if self._handle_hover:
            return
        if not _to_bool(self.cfg.get("edge_glow", True), True):
            return
        try:
            anim = QPropertyAnimation(self, b"windowOpacity", self)
            anim.setStartValue(DOCK_ALPHA)
            anim.setKeyValueAt(0.5, 1.0)
            anim.setEndValue(DOCK_ALPHA)
            anim.setDuration(2400)
            anim.setLoopCount(-1)
            anim.setEasingCurve(QEasingCurve.InOutQuad)
            anim.start()
            self._breath_anim = anim
        except Exception:
            diag.err("main_widget", "呼吸光效动画创建失败，静态把手兜底")
            self._breath_anim = None

    def _sync_breathing(self):
        """按当前配置启/停呼吸光效（设置窗保存 / 手改 config.json 后刷新）。"""
        if self.dock_state == "docked" and _to_bool(self.cfg.get("edge_glow", True), True):
            self._start_breathing()
        else:
            self._stop_breathing()

    def _stop_breathing(self, restore=True):
        """停呼吸光效；restore=False 表示透明度交给调用方接管（悬停动效）。"""
        if self._breath_anim is not None:
            try:
                self._breath_anim.stop()
                self._breath_anim.deleteLater()
            except Exception:
                diag.err("main_widget", "呼吸动画销毁失败")
                pass
            self._breath_anim = None
        if restore:
            self._restore_alpha()

    # ---------------- 把手悬停动效（提亮 + 微放大） ----------------

    def _on_fx_changed(self):
        if self.dock_state == "docked":
            self.update()

    def _handle_set_hover(self, on):
        """把手悬停态切换：透明度 85%↔100% + 微放大 1.05。"""
        on = bool(on)
        if self._handle_hover == on:
            return
        self._handle_hover = on
        self._stop_breathing(restore=False)   # 呼吸光效与悬停动效都动透明度
        self._animate_dock_alpha(1.0 if on else DOCK_ALPHA,
                                 done=None if on else self._resume_breath_after_hover)
        self._start_fx_anim(on)

    def _resume_breath_after_hover(self):
        """悬停结束、透明度回到 85% 后恢复呼吸光效（edge_glow 开启时）。"""
        if (self.dock_state == "docked" and not self._handle_hover
                and _to_bool(self.cfg.get("edge_glow", True), True)):
            self._start_breathing()

    def _animate_dock_alpha(self, target, done=None):
        """把手透明度过渡（QPropertyAnimation 驱动 windowOpacity）。"""
        if self._alpha_anim is not None:
            try:
                self._alpha_anim.stop()
                self._alpha_anim.deleteLater()
            except Exception:
                diag.err("main_widget", "透明度动画销毁失败")
                pass
            self._alpha_anim = None
        target = min(1.0, max(0.3, float(target)))
        try:
            anim = QPropertyAnimation(self, b"windowOpacity", self)
            anim.setDuration(FX_MS)
            anim.setStartValue(self.windowOpacity())
            anim.setEndValue(target)
            anim.setEasingCurve(QEasingCurve.OutCubic)
            if done is not None:
                anim.finished.connect(done)
            anim.start()
            self._alpha_anim = anim
        except Exception:
            diag.err("main_widget", "透明度动画创建失败，直接落目标值")
            self.setWindowOpacity(target)
            if done is not None:
                done()

    def _start_fx_anim(self, on):
        """悬停进/出动效：scale 1.0↔1.05（缓出）。"""
        if self._fx_anim is not None:
            try:
                self._fx_anim.stop()
                self._fx_anim.deleteLater()
            except Exception:
                diag.err("main_widget", "悬停缩放动画销毁失败")
                pass
            self._fx_anim = None
        try:
            anim = QPropertyAnimation(self._fx, b"scale")
            anim.setDuration(FX_MS)
            anim.setStartValue(self._fx.scale)
            anim.setEndValue(HOVER_SCALE if on else 1.0)
            anim.setEasingCurve(QEasingCurve.OutCubic)
            anim.start()
            self._fx_anim = anim
        except Exception:
            # 动效失败不影响功能：直接落到目标值
            diag.err("main_widget", "悬停缩放动画创建失败，直接落目标值")
            self._fx.set_values(HOVER_SCALE if on else 1.0)

    def _handle_fx_reset(self):
        """离开收起态：悬停标志/动效动画/属性值全部复位。"""
        self._handle_hover = False
        self._hover_timer.stop()
        for attr in ("_fx_anim", "_alpha_anim"):
            anim = getattr(self, attr, None)
            if anim is not None:
                try:
                    anim.stop()
                    anim.deleteLater()
                except Exception:
                    diag.err("main_widget", "把手动效动画销毁失败: %s" % attr)
                    pass
                setattr(self, attr, None)
        self._fx.set_values(1.0)

    def _hover_expand(self):
        """悬停防误触计时到点：指针仍在把手上才展开完整面板。"""
        self._hover_timer.stop()
        if (self.dock_state == "docked" and not self._animating
                and self._pointer_in_window(QCursor.pos())):
            self._expand_from_dock()

    def _maybe_dock_hint(self):
        """首次收起后提示把手位置（toast，只提示一次并落盘记忆）。"""
        if self.cfg.get("dock_hint_shown"):
            return
        name = self.DOCK_SIDE_NAME.get(self.dock_side, "边缘")
        self._toast("已收起到屏幕%s，悬停或点击展开" % name)
        self.cfg["dock_hint_shown"] = True
        save_config_patch({"dock_hint_shown": True})

    def _stop_anim(self):
        """打断进行中的位移动画（如有），透明度恢复到用户设置值。"""
        if self._anim_group is not None:
            self._anim_group.stop()
            self._anim_group.deleteLater()
            self._anim_group = None
            self._animating = False
            self._restore_alpha()   # 上一次被打断：先把透明度恢复到位

    def _animate_move(self, tx, ty, done=None, frm=None, fade=True):
        """QPropertyAnimation 缓出移动到 (tx, ty)，结束回调 done。
        frm 可显式指定起点；fade=True 时并行做透明度淡入淡出。"""
        self._stop_breathing()   # 呼吸光效也在动 windowOpacity，先停掉
        self._stop_anim()
        if frm is not None:
            sx, sy = frm
        else:
            sx, sy = self.x(), self.y()
        dx, dy = tx - sx, ty - sy
        if abs(dx) < 1 and abs(dy) < 1:
            if done:
                done()
            return
        dist = max(abs(dx), abs(dy))
        # 时长随距离自适应（与 v2 帧数公式一致：每 18px 约 9ms，54~144ms）
        duration = int(max(6, min(16, int(round(dist / 18.0)))) * 9)
        target_alpha = min(1.0, max(0.3, _f(self.cfg.get("opacity", 0.96), 0.96)))

        group = QParallelAnimationGroup(self)
        pos_anim = QPropertyAnimation(self, b"pos")
        pos_anim.setDuration(duration)
        pos_anim.setStartValue(QPoint(sx, sy))
        pos_anim.setEndValue(QPoint(tx, ty))
        pos_anim.setEasingCurve(QEasingCurve.OutCubic)
        group.addAnimation(pos_anim)
        if fade:
            op_anim = QPropertyAnimation(self, b"windowOpacity")
            op_anim.setDuration(duration)
            op_anim.setStartValue(max(0.0, target_alpha * 0.35))
            op_anim.setEndValue(target_alpha)
            group.addAnimation(op_anim)
        self._anim_group = group
        self._animating = True

        def _finished():
            self._anim_group = None
            self._animating = False
            group.deleteLater()
            self._restore_alpha()
            if done:
                done()

        group.finished.connect(_finished)
        group.start()

    def _snap_to_expanded(self):
        """从贴边状态瞬间恢复为正常窗口（贴边展开位），返回新位置 (x, y)。"""
        self._handle_fx_reset()
        self._stop_breathing()
        self._cancel_collapse_timer()
        self._cancel_detail_tick()
        side = self.dock_side
        w, h = self._compute_layout_size()
        sw, sh = self._screen_size()
        x, y = self.x(), self.y()
        # 与悬停展开同一位置规则：沿把手中心恢复为面板
        cx = x + self.width() // 2
        cy = y + self.height() // 2
        if side == "left":
            x, y = 0, min(max(0, cy - h // 2), max(0, sh - h))
        elif side == "right":
            x, y = sw - w, min(max(0, cy - h // 2), max(0, sh - h))
        elif side == "top":
            x, y = min(max(0, cx - w // 2), max(0, sw - w)), 0
        elif side == "bottom":
            x, y = min(max(0, cx - w // 2), max(0, sw - w)), sh - h
        self.dock_state = "none"
        self._restore_alpha()   # 已脱离收起态：回到用户设置透明度
        self._placed = True
        self.resize(w, h)
        self.move(x, y)
        self.redraw()
        return x, y

    def restore_visible(self):
        """托盘「显示悬浮窗」一键找回（“桌面上看不到悬浮窗”的兜底出口）：
        取消贴边收起 + 位置不在可见区时拉回主屏右下角 + 前置激活。
        返回是否发生了位置复位。"""
        self._stop_anim()
        self._handle_fx_reset()
        self._stop_breathing()
        self._cancel_collapse_timer()
        self._cancel_detail_tick()
        if self.dock_state != "none":
            self._snap_to_expanded()   # 收起/展开/动画中 → 普通完整窗口
        # 清掉贴边记忆：找回后重启仍是完整窗口，不再“自动消失”回收起态
        if self.dock_side != "none":
            self.dock_side = "none"
            save_config_patch({"dock_side": "none"})
        moved = self._ensure_on_screen()
        self._save_window_pos()
        self.show()
        try:
            if not self._topmost_hwnd:
                self._topmost_hwnd = self._native_hwnd()
            win32.assert_topmost(self._topmost_hwnd)
        except Exception:
            diag.err("main_widget", "找回窗口时重新置顶失败")
            pass
        self.raise_()
        self.activateWindow()
        return moved

    def _ensure_on_screen(self):
        """当前窗口矩形不在任一屏幕可见区时拉回主屏右下角，返回是否移动。"""
        w = max(self.width(), 80)
        h = max(self.height(), 80)
        if not pos_on_any_screen(self.x(), self.y(), w, h):
            x, y = default_visible_pos(self.k)
            self.move(x, y)
            return True
        return False

    def _handle_size(self):
        """贴边把手胶囊的 (厚, 长)：厚度固定档，长度随「把手长度」设置。
        把手绘制与入坞/收回定位共用。"""
        k = self.k
        side = self.dock_side
        sw, sh = self._screen_size()
        thick = max(7, int(12 * k))   # 露出厚度（与 v2 把手一致）
        # 长度：设置「把手长度」可调（逻辑像素，随缩放走），默认 150，限 40~240
        dock_len = _f(self.cfg.get("dock_len", 150), 150.0)
        grip = int(min(240.0, max(40.0, dock_len)) * k)
        if side in ("left", "right"):
            return thick, max(thick * 4, min(grip, sh - 4))
        return max(thick * 4, min(grip, sw - 4)), thick

    def _handle_margin(self):
        """把手窗外圈透明余量：悬停 1.05 微放大时胶囊鼓出的出血位。"""
        return max(8, int(9 * self.k))

    def _handle_window_size(self):
        """把手态窗口尺寸 = 胶囊 + 三侧出血余量（贴边侧为 0）。"""
        hw, hl = self._handle_size()
        m = self._handle_margin()
        if self.dock_side in ("left", "right"):
            return hw + m, hl + 2 * m
        return hw + 2 * m, hl + m

    def _layout_handle_window(self):
        """把手态窗口尺寸与贴边位置：胶囊贴边侧与屏幕边缘重合，
        保持原位并夹在屏幕内。"""
        ww, wh = self._handle_window_size()
        side = self.dock_side
        sw, sh = self._screen_size()
        if not self._placed:
            x = int(_to_int(self.cfg.get("window_x", 60), 60))
            y = int(_to_int(self.cfg.get("window_y", 60), 60))
            self._placed = True
        else:
            x, y = self.x(), self.y()
        if side == "left":
            x, y = 0, min(max(0, y), max(0, sh - wh))
        elif side == "right":
            x, y = sw - ww, min(max(0, y), max(0, sh - wh))
        elif side == "top":
            x, y = min(max(0, x), max(0, sw - ww)), 0
        else:
            x, y = min(max(0, x), max(0, sw - ww)), sh - wh
        self.resize(ww, wh)
        self.move(x, y)
        self.setCursor(Qt.PointingHandCursor)   # 把手 = 可点击展开

    def _dock_to(self, side, frm=None):
        """滑入收起到指定边，之后由胶囊把手持续显示额度状态。"""
        self._cancel_collapse_timer()
        self._handle_fx_reset()
        self.dock_side = side
        self._animating = True
        save_config_patch({"dock_side": side})
        w, h = self.cur_w, self.cur_h
        if frm is None:
            frm = (self.x(), self.y())
        x, y = frm
        sw, sh = self._screen_size()
        hw, hl = self._handle_size()
        ww, wh = self._handle_window_size()
        m = self._handle_margin()
        # 只沿贴边方向直线滑出（另一坐标不动），滑到屏幕外后再对齐到
        # 把手原位（面板中心处）重绘；全程直线，无斜向漂移
        if side == "left":
            tx, ty = -w + 1, y
            hy = min(max(0, y + h // 2 - hl // 2), max(0, sh - hl))
        elif side == "right":
            tx, ty = sw - 1, y
            hy = min(max(0, y + h // 2 - hl // 2), max(0, sh - hl))
        elif side == "top":
            tx, ty = x, -h + 1
            hx = min(max(0, x + w // 2 - hw // 2), max(0, sw - hw))
        else:
            tx, ty = x, sh - 1
            hx = min(max(0, x + w // 2 - hw // 2), max(0, sw - hw))

        def done():
            self.dock_state = "docked"
            # 窗口已在屏幕外（仅剩 1px 透明边），先把窗口调到胶囊目标位
            # 减去出血余量的位置（发生在屏幕外看不见），再重绘成把手
            if side == "left":
                self._handle_home = (0, hy - m)
                self.move(-w + 1, hy - m)
            elif side == "right":
                self._handle_home = (sw - ww, hy - m)
                self.move(sw - 1, hy - m)
            elif side == "top":
                self._handle_home = (hx - m, 0)
                self.move(hx - m, -h + 1)
            else:
                self._handle_home = (hx - m, sh - wh)
                self.move(hx - m, sh - 1)
            self._apply_theme()
            self.redraw()          # 重绘为胶囊把手
            self._save_window_pos()
            self._start_breathing()   # 呼吸光效（edge_glow 开启时）
            self._restore_alpha()     # 光效关闭时落回收起态静态 85%
            self._maybe_dock_hint()   # 首次收起：提示把手在哪

        self._animate_move(tx, ty, done, frm=frm, fade=True)

    def _expand_from_dock(self):
        """从收起状态滑出展开（悬停到点 / 点击把手触发），显示完整详情面板。"""
        if self._animating or self.dock_state != "docked":
            return
        self._handle_fx_reset()   # 把手悬停动效随收起态一起退场
        self._cancel_collapse_timer()
        side = self.dock_side
        w, h = self._compute_layout_size()   # 详情面板尺寸
        sw, sh = self._screen_size()
        x, y = self.x(), self.y()
        # 面板沿把手中心展开（左右贴边垂直居中、上下贴边水平居中），
        # 指针始终落在展开后的面板内，不会触发误收回
        cx = x + self.width() // 2
        cy = y + self.height() // 2
        if side == "left":
            y = min(max(0, cy - h // 2), max(0, sh - h))
            off, on = (-w + 1, y), (0, y)
        elif side == "right":
            y = min(max(0, cy - h // 2), max(0, sh - h))
            off, on = (sw - 1, y), (sw - w, y)
        elif side == "top":
            x = min(max(0, cx - w // 2), max(0, sw - w))
            off, on = (x, -h + 1), (x, 0)
        else:
            x = min(max(0, cx - w // 2), max(0, sw - w))
            off, on = (x, sh - 1), (x, sh - h)
        self._animating = True
        # 先在屏幕外恢复成详情面板尺寸与内容，再滑入（切换发生在屏幕外，无闪烁）
        self.resize(w, h)
        self.move(off[0], off[1])
        self.dock_state = "expanding"
        self.redraw()

        def done():
            self._animating = False
            self.dock_state = "expanded"

        self._animate_move(on[0], on[1], done, frm=off, fade=True)
        self._start_detail_tick()
        # 数据超过 2 分钟未刷新：展开时顺带拉取一次最新额度
        if (self.last_ok_time is None or
                (datetime.datetime.now() - self.last_ok_time).total_seconds() > 120):
            self.refresh_async()

    def _collapse_to_dock(self):
        """贴边展开状态下鼠标离开后，直线滑回收起。"""
        self._collapse_timer.stop()
        self._cancel_detail_tick()
        if self._animating or self.dock_state != "expanded":
            return
        if not self.cfg.get("edge_dock", False):
            self.dock_state = "none"
            return
        if self._suppress_collapse:
            return
        side = self.dock_side
        w, h = self.cur_w, self.cur_h
        x, y = self.x(), self.y()
        sw, sh = self._screen_size()
        hw, hl = self._handle_size()
        ww, wh = self._handle_window_size()
        m = self._handle_margin()
        # 把手原位：优先用展开时记下的位置（展开被屏幕夹取时也能原位收回），
        # 没有记录再按面板中心推算（胶囊位换算到窗口位要减去出血余量）
        home = getattr(self, "_handle_home", None)
        if home is None:
            home = (x + w // 2 - hw // 2 - m, y + h // 2 - hl // 2 - m)
        # 只沿贴边方向直线滑出（另一坐标不动），与展开动画对称；
        # 对齐到把手原位的一步放在屏幕外做，看不见
        if side == "left":
            slide = (-w + 1, y)
            hy = min(max(0, home[1]), max(0, sh - wh))
        elif side == "right":
            slide = (sw - 1, y)
            hy = min(max(0, home[1]), max(0, sh - wh))
        elif side == "top":
            slide = (x, -h + 1)
            hx = min(max(0, home[0]), max(0, sw - ww))
        else:
            slide = (x, sh - 1)
            hx = min(max(0, home[0]), max(0, sw - ww))
        self._animating = True

        def done():
            self._animating = False
            self.dock_state = "docked"
            # 窗口已在屏幕外（仅剩 1px 透明边），先把把手方向坐标调回原位，
            # 再重绘成把手 —— 收回全程直线滑出
            if side in ("left", "right"):
                self.move(slide[0], hy)
            else:
                self.move(hx, slide[1])
            self._apply_theme()
            self.redraw()
            self._start_breathing()   # 呼吸光效（edge_glow 开启时）
            self._restore_alpha()     # 光效关闭时落回收起态静态 85%
            self._maybe_dock_hint()   # 首次收起：提示把手在哪

        self._animate_move(slide[0], slide[1], done, fade=True)

    def enterEvent(self, _ev):
        self._suppress_collapse = False
        if self.dock_state == "docked" and not self._animating:
            if self.cfg.get("edge_dock", False):
                # 先给悬停反馈（提亮 + 微放大 + 箭头转向），200ms 后才展开：
                # 路过把手的鼠标不会立刻把面板甩出来；点击把手仍立即展开
                self._handle_set_hover(True)
                self._hover_timer.start(HOVER_DELAY_MS)
            else:
                self._handle_fx_reset()
                self._snap_to_expanded()   # 开关已关（手改配置等）：恢复普通窗口
        super().enterEvent(_ev)

    def _pointer_in_window(self, gp, tol=2):
        """指针全局坐标是否仍在窗口范围内（含贴屏幕边缘时的 ±tol 容差）。"""
        wx, wy = self.x(), self.y()
        ww, wh = self.width(), self.height()
        return (wx - tol <= gp.x() <= wx + ww + tol - 1 and
                wy - tol <= gp.y() <= wy + wh + tol - 1)

    def _recheck_pointer(self):
        """Leave 误报后的兜底轮询：指针真离开了就收回，防卡在展开态。"""
        if self.dock_state != "expanded" or self._animating:
            return
        inside = self._pointer_in_window(QCursor.pos())
        if inside or self._suppress_collapse:
            # 仍贴在窗口上（或菜单打开期间）：继续盯
            self._recheck_timer.start(300)
        else:
            self._collapse_to_dock()

    def leaveEvent(self, _ev):
        # 拖动进行中（按下左键有隐式抓取，快速拖动会触发 Leave）不收回
        if self._drag_offset is not None or self._prov_drag is not None:
            return
        self._hover_timer.stop()   # 没到 200ms 就离开：取消这次展开
        if self.dock_state == "docked" and not self._animating:
            self._handle_set_hover(False)   # 悬停反馈回落
        if self.dock_state == "expanded" and not self._animating:
            if self.cfg.get("edge_dock", False):
                # 面板边线与屏幕边缘重合时，指针顶到屏幕最边缘会被系统
                # 判成出界而误报 Leave；按指针实际位置复核
                if self._pointer_in_window(QCursor.pos()):
                    self._cancel_collapse_timer()
                    self._recheck_timer.start(300)
                    return
                self._cancel_collapse_timer()
                self._collapse_to_dock()   # 鼠标移开立即收回，不做延时
            else:
                self._snap_to_expanded()   # 开关已关：直接恢复普通窗口
        super().leaveEvent(_ev)

    def _clamp_start_pos(self):
        """窗口记忆位置跑出屏幕（改分辨率/换显示器）时复位。"""
        x = int(_to_int(self.cfg.get("window_x", 120), 120))
        y = int(_to_int(self.cfg.get("window_y", 120), 120))
        try:
            sw, sh = self._screen_size()
            w = int(300 * self.k)   # 详情面板宽度
            if x > sw - 60 or y > sh - 60 or x < 40 - w or y < 0:
                return 120, 120
        except Exception:
            diag.err("main_widget", "启动位置越界校验失败，按记忆位置放行")
            pass
        return x, y

    # ---------------- 详情面板倒计时 ----------------

    def _start_detail_tick(self):
        """详情面板停留期间每 30 秒刷新倒计时文字。"""
        self._cancel_detail_tick()
        self._detail_timer.start(30000)

    def _detail_tick_cb(self):
        if self.dock_state in ("expanding", "expanded") and not self._animating:
            self.redraw()
            self._detail_timer.start(30000)

    # ---------------- 置顶守护 ----------------

    def _start_topmost_guard(self):
        """启动置顶守护：定时用 SetWindowPos 重新断言 HWND_TOPMOST。"""
        self._cancel_topmost_guard()
        self._topmost_timer.start(700)

    def _feedback_active(self):
        """是否有仍在显示的提示窗（toast / 新版本气泡 / 对话框）。

        SetWindowPos(HWND_TOPMOST) 会把悬浮窗放到置顶层的**最上面**，
        同层级的提示窗会被它盖住；所以提示显示期间先不重新置顶。"""
        alive = []
        for w in self._feedback:
            try:
                if w is not None and w.isVisible():
                    alive.append(w)
            except RuntimeError:   # 底层 C++ 对象已销毁
                pass
        self._feedback = alive
        return bool(alive)

    def _topmost_tick(self):
        if self._topmost_paused or self._feedback_active():
            # 右键菜单/提示窗显示中：此时把悬浮窗钉回最上层会重新盖住
            # 菜单或提示，先让位
            self._topmost_timer.start(400)
            return
        if not self._topmost_hwnd:
            self._topmost_hwnd = self._native_hwnd()
        win32.assert_topmost(self._topmost_hwnd)
        # 设置窗是悬浮窗的子窗；仅当用户开启「设置窗口置顶」时才把它也钉回
        # 最上层，避免它被刚置顶的悬浮窗盖住（默认关闭：普通窗口层级）
        dlg = self._settings_open
        try:
            if (dlg is not None and dlg.isVisible()
                    and _to_bool(self.cfg.get("settings_topmost"), False)):
                win32.assert_topmost(dlg._native_hwnd()
                                     if hasattr(dlg, "_native_hwnd")
                                     else int(dlg.winId()))
        except Exception:
            diag.err("main_widget", "设置窗重新置顶失败")
            pass
        self._topmost_timer.start(1500)

    # ---------------- 显示器拔插监听 ----------------

    def _watch_screens(self):
        """监听显示器拔插：屏幕列表变化后把窗口复位回可见区。

        运行中拔掉副屏（或改分辨率）后，窗口可能留在已消失的屏幕坐标
        上——「桌面上看不到悬浮窗」的另一来源（启动时由 app.py 的
        validate_startup_pos 防呆，这里补上运行期间的动态复位）。"""
        try:
            from PySide6.QtGui import QGuiApplication
            app = QGuiApplication.instance()
            if app is None:
                return
            app.screenAdded.connect(self._on_screen_changed)
            app.screenRemoved.connect(self._on_screen_changed)
        except Exception:
            diag.err("main_widget", "显示器拔插监听挂接失败")
            pass

    def _on_screen_changed(self, _screen):
        # 抖动缓冲：拔插/分辨率切换常成对触发多条信号，QScreen 列表
        # 短暂抖动，延后半秒只按最终状态判定一次
        try:
            self._screen_recover_timer.start(500)
        except Exception:
            diag.err("main_widget", "屏幕变化复位计时启动失败")
            pass

    def _recover_window_pos(self):
        """窗口若已不在任何屏幕可见区内，复位到主屏默认位置。"""
        try:
            if self.dock_state != "none":
                return   # 贴边收起时窗口大半在屏外是常态，交给贴边逻辑
            if not self.isVisible():
                return
            if pos_on_any_screen(self.x(), self.y(),
                                 self.width(), self.height()):
                return
            nx, ny = default_visible_pos(self.k)
            self.move(nx, ny)
            self._save_window_pos()
            self._toast("显示器变化，窗口已移回屏幕内")
        except Exception:
            diag.err("main_widget", "显示器变化后窗口复位失败")
            pass

    def _cancel_topmost_guard(self):
        self._topmost_timer.stop()

    # ---------------- 设置 ----------------

    def _needs_setup(self):
        z = self.cfg.get("zhipu", {})
        v = self.cfg.get("volcano", {})
        d = self.cfg.get("deepseek", {})
        q = self.cfg.get("qwen", {})
        return (is_placeholder(z.get("api_key"))
                and is_placeholder(v.get("access_key_id"))
                and is_placeholder(d.get("api_key"))
                and is_placeholder(q.get("access_key_id")))

    def open_settings(self):
        from .settings_dialog import SettingsDialog
        try:
            if self._settings_open is not None:
                self._settings_open.showNormal()
                self._settings_open.raise_()
                self._settings_open.activateWindow()
                return
        except RuntimeError:
            self._settings_open = None   # 底层 C++ 对象已销毁
        self._settings_open = SettingsDialog(
            self, self.cfg, self.apply_settings,
            (self.enable_autostart, self.disable_autostart),
            skin=self.theme_eff,
            on_update=self._manual_update_check,
            on_close=lambda: setattr(self, "_settings_open", None),
            on_preview=self.preview_settings)
        self._settings_open.show()

    def preview_settings(self, patch):
        """设置窗里的即时生效项（如进度条颜色）：落盘+合并内存+重绘。

        不走 apply_settings 的全量流程，避免选个颜色就触发一次网络刷新。"""
        save_config_patch(patch)
        deep_merge(self.cfg, patch)
        self.redraw()

    def apply_settings(self, patch):
        save_config_patch(patch)             # 增量写盘
        deep_merge(self.cfg, patch)          # 同步内存
        if (self.cfg.get("burn_predict", False)
                or self.cfg.get("deepseek", {}).get("enabled", False)) \
                and not self._hist:
            self._hist = load_history(8 * 86400)   # 刚打开烧速预测/DeepSeek：补读历史
        self._restore_alpha()
        self._metrics()
        self._pick_fonts()
        self._build_menu()
        if self._apply_theme():              # 配色主题可能被修改
            self.redraw()                    # 立即按新主题重绘
        self._placed = True                  # 保持当前位置，不跳回
        if not self.cfg.get("edge_dock", False) and self.dock_state == "docked":
            self._snap_to_expanded()       # 贴边开关被关闭：恢复普通窗口
        else:
            self._sync_breathing()         # 光效开关即时生效（收起态）
            self.redraw()
        self.refresh_async()

    # ---------------- 开机自启 ----------------

    def enable_autostart(self):
        from core import autostart
        ok, msg = autostart.enable_autostart()
        self._toast(msg)

    def disable_autostart(self):
        from core import autostart
        ok, msg = autostart.disable_autostart()
        self._toast(msg)

    # ---------------- 更新 ----------------

    def _setup_updater(self):
        from core.updater import Updater
        from .update_ui import UpdateBubble, UpdateProgressDialog, UpdaterBridge

        self._update_bridge = UpdaterBridge()
        self.updater = Updater(
            APP_VERSION,
            on_prompt=self._update_bridge.prompt.emit,
            on_message=lambda t, m: self._update_bridge.message.emit(t, m),
            on_error=lambda t, m: self._update_bridge.error.emit(t, m),
            on_progress=self._update_bridge._on_progress,
            on_quit=self._update_bridge.quitApp.emit)
        self._update_bridge.prompt.connect(self._show_update_bubble)
        self._update_bridge.message.connect(self._update_message)
        self._update_bridge.error.connect(self._update_error)
        self._update_bridge.quitApp.connect(self.quit)
        self._progress_dlg = UpdateProgressDialog(self, self.updater)
        self._update_bridge.progressStarted.connect(
            self._progress_dlg.show_for)
        self._update_bridge.progressPct.connect(self._progress_dlg.set_progress)

    def _manual_update_check(self):
        """右键菜单「检查更新」：先给即时反馈，不允许点了毫无动静。"""
        if not self.updater:
            self._toast("当前运行方式不支持自动更新")
            return
        if self.updater.busy:
            self._toast("正在检查更新，请稍候…")
            return
        if not self.updater.pkg:
            self._toast("当前运行方式不支持自动更新")
            return
        self._toast("正在检查更新…")
        try:
            self.updater.check()
        except Exception as exc:
            self._update_error("检查更新失败", "无法启动检查：%s" % exc)

    def _silent_update_check(self):
        """后台静默检查更新。仅在打包版且未处于初始设置状态时执行。"""
        try:
            if not self.updater or self._needs_setup():
                return
            self.updater.check(silent=True)
        except Exception:
            diag.err("main_widget", "静默检查更新启动失败")
            pass

    def _update_message(self, title, text):
        """检查更新的结果提示：用对话框，不用两秒就消失的 toast。

        悬浮窗常驻置顶并可能贴在屏幕底边，toast 会被压住或落在任务栏
        后面，用户看到的就是「点了没反应」——手动检查的每个出口都必须
        有停得住、看得见的反馈。"""
        self._show_box(QMessageBox.Icon.Information, title, text)

    def _update_error(self, title, msg):
        self._show_box(
            QMessageBox.Icon.Warning, title,
            "%s\n\n也可以到 Releases 页面手动下载安装包：\n"
            "https://github.com/joeyxd19/llm-usage-widget/releases" % msg)

    def _show_box(self, icon, title, text, buttons=QMessageBox.Ok):
        """弹一个模态对话框（无父窗口→居中于屏幕，并置于最上层）。"""
        box = QMessageBox(icon, title, text, buttons, None)
        box.setWindowFlag(Qt.WindowStaysOnTopHint, True)
        self._feedback.append(box)
        try:
            return box.exec()
        finally:
            try:
                self._feedback.remove(box)
            except ValueError:
                pass

    def _show_update_bubble(self, info):
        """发现新版：手动检查用对话框（一定看得见），后台静默检查用气泡。"""
        if info.get("silent"):
            self._show_bubble(info)
            return
        notes = (info.get("body") or "").strip()
        text = ("当前版本 v%s → 新版本 %s\n\n更新包：%s\n\n更新说明：\n%s\n\n"
                "是否现在下载并安装？" % (info.get("current", ""),
                                          info.get("tag", ""),
                                          info.get("size_text", ""),
                                          notes or "暂无更新说明。"))
        try:
            ans = self._show_box(QMessageBox.Icon.Information,
                                 "发现新版本 %s" % info.get("tag", ""),
                                 text, QMessageBox.Yes | QMessageBox.No)
        except Exception:
            diag.err("main_widget", "更新对话框弹出失败，退回气泡")
            self._show_bubble(info)
            return
        if ans == QMessageBox.Yes:
            info["download"]()
        else:
            info["dismiss"]()

    def _show_bubble(self, info):
        """右下角气泡（后台静默检查发现新版时用，不打断用户）。"""
        try:
            from .update_ui import UpdateBubble
            bubble = UpdateBubble(info, self.t, self.font_family,
                                  self.uscale)
            bubble.show_at_bottom_right()
            self._feedback.append(bubble)
        except Exception:
            # 气泡兜底：至少用原生对话框把更新信息给出去，不能静默失败
            diag.err("main_widget", "更新气泡创建失败，退回对话框")
            try:
                if self._show_box(
                        QMessageBox.Icon.Information, "发现新版本",
                        "发现新版本 %s，是否现在下载并安装？" % info.get("tag"),
                        QMessageBox.Yes | QMessageBox.No) == QMessageBox.Yes:
                    info["download"]()
                else:
                    info["dismiss"]()
            except Exception:
                diag.err("main_widget", "更新兜底对话框也失败，仅留 error.log")
                pass

    # ---------------- 退出 ----------------

    def quit(self):
        self._cancel_collapse_timer()
        self._cancel_detail_tick()
        self._cancel_topmost_guard()
        self._handle_fx_reset()
        self._stop_breathing()
        self._stop_anim()
        self._refresh_timer.stop()
        self._drag_timer.stop()
        try:
            if self._hwnd_cache:
                core_notify._tray_icon_remove(self._hwnd_cache)
        except Exception:
            diag.err("main_widget", "退出时移除通知托盘图标失败")
            pass
        try:
            tray = getattr(self, "_tray", None)
            if tray is not None:
                tray.hide()
        except Exception:
            diag.err("main_widget", "退出时隐藏托盘失败")
            pass
        self._save_window_pos()
        self._quitting = True
        from PySide6.QtWidgets import QApplication
        QApplication.quit()

    # ---------------- 数据刷新 ----------------

    def refresh_async(self):
        if self.updating:
            return
        self._refresh_timer.stop()
        self.updating = True
        self.status_text = "更新中…"
        self.redraw()
        threading.Thread(target=self._refresh_worker, daemon=True).start()

    def _refresh_worker(self):
        # 每次刷新前重读磁盘配置：手动编辑 config.json 保存后，
        # 右键「立即刷新」即可生效，无需重启程序。
        # 注意：worker 线程只读快照，不写 self.cfg（UI 线程在用），
        # 合并动作挪到主线程 _apply_refresh 里做
        try:
            snap = load_config()
        except Exception:
            diag.err("main_widget", "刷新前重读配置失败，本轮按空配置跑")
            snap = {}
        zcfg = dict(snap.get("zhipu", {}) or {})
        vcfg = dict(snap.get("volcano", {}) or {})
        dcfg = dict(snap.get("deepseek", {}) or {})
        qcfg = dict(snap.get("qwen", {}) or {})

        def _safe(name, fn, arg):
            def run():
                try:
                    return fn(arg)
                except Exception as e:
                    diag.err("refresh", "%s 拉取异常" % name,
                             ctx=str(e)[:200])
                    return {"ok": False, "error": str(e)[:80]}
            return run

        tasks = {}
        if zcfg.get("enabled", True):
            tasks["zhipu"] = _safe("zhipu", _fetch_zhipu, zcfg)
        if vcfg.get("enabled", True):
            tasks["volcano"] = _safe("volcano", _fetch_volcano, vcfg)
        if dcfg.get("enabled", False):
            tasks["deepseek"] = _safe("deepseek", _fetch_deepseek, dcfg)
        if qcfg.get("enabled", False):
            tasks["qwen"] = _safe("qwen", _fetch_qwen, qcfg)
        out = {}
        if tasks:
            # 各供应商并行请求，刷新等待时间减半
            with ThreadPoolExecutor(max_workers=len(tasks)) as pool:
                futs = {name: pool.submit(fn) for name, fn in tasks.items()}
                for name, fut in futs.items():
                    out[name] = fut.result()
        self._bridge.done.emit(out.get("zhipu"), out.get("volcano"),
                               out.get("deepseek"), out.get("qwen"), snap)

    def _apply_refresh(self, zr, vr, dr, qr, snap=None):
        # 无论本轮处理是否异常，finally 里都要排下一轮刷新，
        # 否则任何一次绘制/通知抛异常都会让自动刷新链永久断裂
        try:
            if snap:
                deep_merge(self.cfg, snap)  # 主线程合并磁盘配置
            self.updating = False
            self._apply_visual_changes()
            self._apply_theme()      # 定时重估背景明暗（壁纸轮换等场景）
            now = datetime.datetime.now()
            any_ok = False
            if zr is not None:
                self.errors["zhipu"] = "" if zr.get("ok") else zr.get("error", "失败")
                if zr.get("ok"):
                    self.data["zhipu"] = zr
                    any_ok = True
            if vr is not None:
                self.errors["volcano"] = "" if vr.get("ok") else vr.get("error", "失败")
                if vr.get("ok"):
                    self.data["volcano"] = vr
                    any_ok = True
            if dr is not None:
                self.errors["deepseek"] = "" if dr.get("ok") else dr.get("error", "失败")
                if dr.get("ok"):
                    self.data["deepseek"] = dr
                    any_ok = True
                elif isinstance(self.data.get("deepseek"), dict):
                    # 本轮失败时保留上轮余额（避免闪空），但必须标记非实时，
                    # 否则界面上的旧数字与官网对不上且看不出是缓存值
                    self.data["deepseek"]["stale"] = True
            if qr is not None:
                self.errors["qwen"] = "" if qr.get("ok") else qr.get("error", "失败")
                if qr.get("ok"):
                    self.data["qwen"] = qr
                    any_ok = True
                elif isinstance(self.data.get("qwen"), dict):
                    self.data["qwen"]["stale"] = True
            if any_ok:
                self._fail_streak.record(True)   # 成功即重置连续失败计数
                self.last_ok_time = now
                self.status_text = "更新于 %s" % now.strftime("%H:%M")
                self._record_history()
                self._check_notifications()
            else:
                err = (self.errors.get("zhipu")
                       or self.errors.get("volcano")
                       or self.errors.get("deepseek")
                       or self.errors.get("qwen") or "失败")
                # 失败可见化：旧值已非实时，在错误行拼上距上次成功的时长；
                # 连续第 3 轮失败 toast 提醒一次（成功后计数清零，不会刷屏）
                stale = stale_suffix(self.last_ok_time, now)
                if stale:
                    for name, r in (("zhipu", zr), ("volcano", vr),
                                    ("deepseek", dr), ("qwen", qr)):
                        if r is not None and not r.get("ok") \
                                and self.errors.get(name):
                            self.errors[name] += stale
                self.status_text = "更新失败：%s" % err[:22]
                if self._fail_streak.record(any_ok):
                    self._toast("已连续 %d 轮刷新失败：%s"
                                % (FAIL_REMIND_STREAK, err[:30]))
            if self.isVisible():
                self.redraw()
        finally:
            # 手改 config.json 的脏值也不能断掉自动刷新链，故兜底解析
            minutes = _to_int(self.cfg.get("refresh_minutes", 5), 5, lo=1, hi=1440)
            self._refresh_timer.start(minutes * 60 * 1000)

    def _apply_visual_changes(self):
        """配置被外部修改（手改 config.json 后刷新）时同步视觉参数。"""
        try:
            if abs(_f(self.cfg.get("ui_scale", 1.0), 1.0) - self.uscale) > 1e-6:
                self._metrics()
                self._pick_fonts()
                self._build_menu()
            self._restore_alpha()
            self._sync_breathing()   # 手改 edge_glow 后右键刷新即可生效
        except Exception:
            diag.err("main_widget", "外部配置变更同步视觉参数失败")
            pass

    # ---------------- 历史记录 / 通知 ----------------

    def _usage_snapshot(self):
        """当前各窗口快照 [(供应商, 窗口名, 百分比, 重置时间戳), ...]。"""
        out = []
        zd = self.data.get("zhipu")
        if zd and zd.get("ok"):
            for nm, pct, rst in (zd.get("windows") or [])[:2]:
                out.append(("zhipu", nm, dp.safe_pct(pct), rst))
            mcp = zd.get("mcp")
            if mcp and mcp.get("percent") is not None:
                out.append(("zhipu", "MCP", dp.safe_pct(mcp["percent"]),
                            mcp.get("reset_ms")))
        vd = self.data.get("volcano")
        if vd and vd.get("ok"):
            for nm, used, quota, rst in (vd.get("windows") or [])[:3]:
                out.append(("volcano", nm, dp.safe_ratio_pct(used, quota), rst))
        return out

    def _record_history(self):
        """把本次窗口百分比与 DeepSeek 余额写入本地历史，并刷新内存快照。

        窗口百分比仅烧速预测开启时记录；DeepSeek 余额（dsb/dsc）只要
        DeepSeek 已启用就记录——官方无用量接口，消耗靠余额时间序列推算。
        同时记录 Key 指纹（dsf，sha256 前 8 位，不可反推原 Key），
        balance_spent 据此分段账本：换 Key/换账户后的余额差额不记账。
        """
        rec = {"ts": time.time()}
        if self.cfg.get("burn_predict", False):
            for prov, nm, pct, _rst in self._usage_snapshot():
                key = HIST_KEY_MAP.get((prov, nm))
                if key and pct is not None:
                    rec[key] = round(min(100.0, max(0.0, pct)), 1)
        ds = self.data.get("deepseek")
        if ds and ds.get("ok") and not ds.get("stale"):
            b = ds.get("balance")
            if isinstance(b, dict) and isinstance(b.get("total"), (int, float)):
                rec["dsb"] = b["total"]
                rec["dsc"] = b.get("currency") or "CNY"
                rec["dsf"] = key_fingerprint(
                    (self.cfg.get("deepseek", {}) or {}).get("api_key"))
        if len(rec) > 1:
            append_history(rec)
            self._hist = load_history(8 * 86400)

    def _check_notifications(self):
        """阈值跨越 / 预测耗尽 / 临近重置的系统通知（逻辑在 core.notify）。"""
        if not self._hwnd_cache:
            self._hwnd_cache = self._native_hwnd()

        def _notify(title, text, warn=False):
            if self._hwnd_cache:
                core_notify.windows_notify(self._hwnd_cache, title, text,
                                           warn=warn)

        core_notify.check_notifications(self._usage_snapshot(), self._hist,
                                        self.cfg, self._notify_state, _notify)

    # ---------------- Toast ----------------

    def _toast(self, msg):
        """悬浮窗下方弹出小气泡，短暂停留后淡出。"""
        from .toast import show_toast
        t = show_toast(self, msg, self.t, max(9, int(round(9 * self.uscale))))
        if t is not None:
            # 让置顶守护在气泡存活期间让位，否则会被悬浮窗盖住
            self._feedback.append(t)


# 延迟导入供应商函数，便于单独替换/测试
from core.providers_deepseek import fetch_deepseek as _fetch_deepseek  # noqa: E402
from core.providers_deepseek import key_fingerprint  # noqa: E402
from core.providers_qwen import fetch_token_plan as _fetch_qwen  # noqa: E402
from core.providers_volcano import fetch_volcano as _fetch_volcano  # noqa: E402
from core.providers_zhipu import fetch_zhipu as _fetch_zhipu  # noqa: E402
