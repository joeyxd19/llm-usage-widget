# -*- coding: utf-8 -*-
"""v3 入口：DPI 策略 + 单实例保护 + 异常钩子 + QApplication 装配。

对应 v2 usage_widget.pyw 的 main()/enable_high_dpi()/_excepthook：
- DPI：Qt6 原生按显示器缩放（无需启用属性开关），这里显式声明小数
  缩放策略 PassThrough，150% 之类不再取整跳档；
- 单实例：Windows 互斥体（与 v2 同 key），其他平台用 QLockFile 兜底；
- 异常钩子：无控制台模式下把未捕获异常写入 error.log 便于排查。"""

import datetime
import os
import sys
import tempfile
import traceback

# 允许 `python src/qt/app.py` 直接运行：把 src/ 挂进 sys.path，
# 使 `core` / `qt` 两个包都能导入
_SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from core import diag_log as diag                         # noqa: E402
from core.config import APP_NAME, APP_VERSION, data_dir   # noqa: E402

from qt import win32                                      # noqa: E402

LOCK_NAME = "LLM_Usage_Widget_v3.lock"
ERROR_LOG_MAX_BYTES = 1024 * 1024   # error.log 超过 1MB 轮转为 .1


def _rotate_error_log(path, max_bytes=ERROR_LOG_MAX_BYTES):
    """error.log 超限时轮转：删旧 .1，当前改名 .1。

    异常全静默——日志轮转失败绝不能影响异常钩子本身。"""
    try:
        if os.path.getsize(path) < max_bytes:
            return
        try:
            os.remove(path + ".1")
        except OSError:
            pass
        os.replace(path, path + ".1")
    except Exception:
        pass


def install_excepthook():
    """未捕获异常写入 error.log（无控制台打包版的唯一排查线索）。"""

    def _hook(exc_type, exc, tb):
        try:
            path = os.path.join(data_dir(), "error.log")
            _rotate_error_log(path)
            with open(path, "a", encoding="utf-8") as f:
                f.write("\n[%s]\n" % datetime.datetime.now()
                        .strftime("%Y-%m-%d %H:%M:%S"))
                traceback.print_exception(exc_type, exc, tb, file=f)
        except Exception:
            pass
        # 保留默认控制台输出（有控制台时仍能看到崩溃栈）
        sys.__excepthook__(exc_type, exc, tb)

    sys.excepthook = _hook


def _setup_dpi_policy():
    """Qt6 原生缩放策略：小数缩放系数直接透传，不取整（150%/125% 保真）。"""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QGuiApplication
    try:
        QGuiApplication.setHighDpiScaleFactorRoundingPolicy(
            Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    except Exception:
        diag.err("app", "DPI 小数缩放策略设置失败，按系统默认")


def _already_running_message():
    """第二个实例：给一个提示框后退出（与 v2 文案一致）。"""
    from PySide6.QtWidgets import QApplication, QMessageBox
    app = QApplication.instance()
    owned = False
    if app is None:
        app = QApplication(sys.argv)
        owned = True
    try:
        QMessageBox.information(
            None, APP_NAME,
            "%s已经在运行了。\n请查看屏幕上的悬浮窗。\n\n"
            "如果屏幕上没有悬浮窗，可能是旧版程序还占着单实例：\n"
            "请在任务管理器结束旧的 llm-usage-widget*.exe 后重新启动。"
            % APP_NAME)
    except Exception:
        pass
    if owned:
        app.quit()


def validate_startup_pos():
    """启动防呆：校验 config 记忆的窗口位置是否落在任一屏幕可见区内。

    改分辨率、拔显示器、远程会话等场景下 window_x/window_y 可能跑到
    所有屏幕之外，悬浮窗直接“消失”且用户无从找回——这是“桌面上看不到
    悬浮窗”的主要来源之一。不可见时重置到主屏右下角默认位（留出任务栏）
    并写回配置，返回是否发生重置（供 UsageWidget 弹 toast 提醒）。
    任何一步异常都按“不重置”处理，绝不因防呆本身拦住启动。"""
    from core.config import _to_int, load_config, save_config_patch
    from qt.main_widget import (default_visible_pos, estimate_window_size,
                                pos_on_any_screen)
    try:
        cfg = load_config()
        # 贴边收起时窗口只剩一条把手、大半在屏外，按完整高度校验会误判
        # 越界并把上次展开位置覆盖成默认位；贴边布局本身会按屏幕重新夹位。
        if cfg.get("edge_dock") and str(cfg.get("dock_side") or "none") != "none":
            return False
        try:
            k = min(1.3, max(0.75, float(cfg.get("ui_scale", 1.0))))
        except (TypeError, ValueError):
            k = 1.0
        w, h = estimate_window_size(k)
        x = _to_int(cfg.get("window_x", 120), 120)
        y = _to_int(cfg.get("window_y", 120), 120)
        if pos_on_any_screen(x, y, w, h):
            return False
        nx, ny = default_visible_pos(k)
        save_config_patch({"window_x": nx, "window_y": ny})
        return True
    except Exception:
        return False


def main():
    _setup_dpi_policy()

    from PySide6.QtCore import QLockFile, QTimer
    from PySide6.QtWidgets import QApplication, QSystemTrayIcon

    # 单实例：Windows 互斥体（返回 None 表示已有实例），其他平台 QLockFile
    mutex_ok = win32.acquire_single_instance_mutex()
    if mutex_ok is None:
        _already_running_message()
        return

    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(APP_VERSION)
    # 悬浮窗常驻：关掉设置窗/气泡等最后窗口也不能退出应用，
    # 退出只走右键/托盘菜单的「退出」（widget.quit → QApplication.quit）
    app.setQuitOnLastWindowClosed(False)

    if mutex_ok is True and sys.platform != "win32":
        lock = QLockFile(os.path.join(tempfile.gettempdir(), LOCK_NAME))
        if not lock.tryLock(0):
            _already_running_message()
            return
    else:
        lock = None

    install_excepthook()

    # 防复发：升级/换安装目录后，启动目录里的旧 VBS 可能仍指向旧版 exe。
    # 不新增自启项，只把已有的改写成当前程序；失败绝不影响启动。
    try:
        from core.autostart import repair_autostart
        repair_autostart()
    except Exception:
        diag.err("app", "自启项防复发修复失败（不影响启动）")

    from qt.main_widget import UsageWidget
    from qt.tray import TrayIcon, make_icon

    # 启动防呆：窗口记忆位置丢失时先复位（QApplication 已建，屏幕列表可用）
    pos_reset = validate_startup_pos()
    widget = UsageWidget(pos_reset=pos_reset)
    widget.show()   # Qt 顶级窗口默认隐藏，必须显式显示（v3.1.0 漏了这步，
                    # 悬浮窗直接"消失"——进程在跑但屏幕上什么都看不到）
    tray = TrayIcon(widget)      # noqa: F841 托盘常驻引用（widget._tray 同步持有）
    tray.show()     # QSystemTrayIcon 同样默认隐藏：不 show 托盘里也没图标，
                    # 用户连"找回悬浮窗"的入口都没有
    widget._tray = tray
    if not QSystemTrayIcon.isSystemTrayAvailable():
        # 开机自启时托盘区可能还没就绪，第一次 show 会静默失败（重装图标
        # 不会自动补）。5 秒后补一次；悬浮窗已在，失败不影响主流程。
        def _retry_tray():
            try:
                tray.hide()
                tray.show()
            except Exception:
                diag.err("app", "托盘延迟补显失败")
        QTimer.singleShot(5000, _retry_tray)
    try:
        app.setWindowIcon(make_icon(widget.t))
    except Exception:
        diag.err("app", "窗口图标设置失败")

    rc = app.exec()
    try:
        if lock is not None:
            lock.unlock()
    except Exception:
        pass
    sys.exit(rc)


if __name__ == "__main__":
    main()
