# -*- coding: utf-8 -*-
"""自动刷新链：定时器 → 工作线程（并行拉取各供应商）→ 信号桥回主线程。

v3.4.7 从 qt/main_widget.py 拆出（纯搬家，行为逐行不变）：本模块只管
「发起一轮刷新并把结果交还主线程」；结果如何落到数据/通知/历史/重绘，
仍由 UsageWidget._apply_refresh 这些原消费方决定。

信号桥与定时器对象都挂在 controller（parent=widget）下，生命周期随窗口，
与拆分前 QTimer(self)/_RefreshBridge 一致。"""

import threading
from concurrent.futures import ThreadPoolExecutor

from PySide6.QtCore import QObject, QTimer, Signal

from core import diag_log as diag
from core.config import load_config

# 延迟导入供应商函数，便于单独替换/测试（沿用 main_widget 原注释语义）
from core.providers_deepseek import fetch_deepseek as _fetch_deepseek  # noqa: E402
from core.providers_qwen import fetch_token_plan as _fetch_qwen  # noqa: E402
from core.providers_volcano import fetch_volcano as _fetch_volcano  # noqa: E402
from core.providers_zhipu import fetch_zhipu as _fetch_zhipu  # noqa: E402


class RefreshBridge(QObject):
    """工作线程 → 主线程的结果桥（跨线程信号自动排队）。"""

    # zhipu, volcano, deepseek, qwen, 配置快照
    done = Signal(object, object, object, object, object)


class RefreshController(QObject):
    """自动刷新链控制器：定时器 + 工作线程 + 结果桥。

    宿主 widget 需提供：updating / status_text / redraw() / _apply_refresh()
    ——与原实现同名同义，controller 只读写这几处。"""

    def __init__(self, widget):
        super().__init__(widget)
        self._w = widget
        self.bridge = RefreshBridge(self)
        self.bridge.done.connect(widget._apply_refresh)
        self.timer = QTimer(self)          # 自动刷新链
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.start)

    def start(self):
        """发起一轮刷新（原 UsageWidget.refresh_async）。"""
        w = self._w
        if w.updating:
            return
        self.timer.stop()
        w.updating = True
        w.status_text = "更新中…"
        w.redraw()
        threading.Thread(target=self._worker, daemon=True).start()

    def schedule_next(self, minutes):
        """排下一轮自动刷新（脏配置兜底解析在调用方完成）。"""
        self.timer.start(minutes * 60 * 1000)

    def stop(self):
        self.timer.stop()

    def _worker(self):
        # 每次刷新前重读磁盘配置：手动编辑 config.json 保存后，
        # 右键「立即刷新」即可生效，无需重启程序。
        # 注意：worker 线程只读快照，不写 self.cfg（UI 线程在用），
        # 合并动作挪到主线程 _apply_refresh 里做
        try:
            snap = load_config()
        except Exception:
            diag.err("refresh", "刷新前重读配置失败，本轮按空配置跑")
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
        self.bridge.done.emit(out.get("zhipu"), out.get("volcano"),
                              out.get("deepseek"), out.get("qwen"), snap)
