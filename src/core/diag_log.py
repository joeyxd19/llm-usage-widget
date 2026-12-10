# -*- coding: utf-8 -*-
"""统一诊断日志：把静默 except 吞掉的错误记下来，便于排查无控制台的打包版。

设计原则：
- 只加日志，不改行为——本模块任何公开函数绝不向调用方抛异常；写日志
  失败一律静默跳过，绝不影响原有容错语义（调用点该 pass 还是 pass）；
- 标准库手写滚动，无第三方依赖：diag.log 超过单文件上限（200KB）轮转
  为 diag.log.1，只保留一代；
- 路径与 config.json 同目录（data_dir()），非 Windows 同样可用；
- 同事件 60 秒去重：定时器循环里的高频 except 不刷爆日志，超限时把
  被抑制的条数一并写出；
- 一行一条：[时间] LEVEL 模块 | 消息 | 异常 | 上下文（异常/上下文里的
  竖线转 /，消息本身是代码里的固定文案）；
- 延迟导入 core.config，与 config.py 互不依赖成环。
"""

import datetime
import os
import sys
import tempfile
import threading
import time

DIAG_NAME = "diag.log"
MAX_BYTES = 200 * 1024        # 单文件上限 200KB，超限轮转为 .1（只留一代）
DEDUP_WINDOW_S = 60           # 同事件去重窗口（秒）
_MAX_ERR_LEN = 200            # 异常文本截断长度，防超长 URL/响应体

_lock = threading.RLock()
_last_seen = {}               # (module, message) -> [monotonic, 抑制计数]


def diag_path():
    """diag.log 路径：config.json 同目录；取不到时退回系统临时目录。"""
    try:
        from core.config import data_dir
        return os.path.join(data_dir(), DIAG_NAME)
    except Exception:
        return os.path.join(tempfile.gettempdir(), "llm-usage-widget-" + DIAG_NAME)


def _clean(text):
    """压掉换行，保证一行一条事件。"""
    return str(text).replace("\n", " ").replace("\r", " ")


def _flat(text):
    """不可信数据（异常文本、上下文）专用：换行 + 竖线都收敛。"""
    return _clean(text).replace("|", "/")


def _rotate(path):
    """超限轮转：删旧 .1，当前改名 .1。任何失败静默（不影响写日志本身）。"""
    try:
        if os.path.getsize(path) < MAX_BYTES:
            return
        try:
            os.remove(path + ".1")
        except OSError:
            pass
        os.replace(path, path + ".1")
    except Exception:
        pass


def _should_log(module, message):
    """60 秒窗口去重。返回 (是否写出, 本窗口内已抑制条数)。"""
    now = time.monotonic()
    key = (module, message)
    with _lock:
        rec = _last_seen.get(key)
        if rec is not None and now - rec[0] < DEDUP_WINDOW_S:
            rec[1] += 1
            return False, 0
        suppressed = rec[1] if rec is not None else 0
        if len(_last_seen) > 256:      # 极端脏键防膨胀，直接清空重来
            _last_seen.clear()
        _last_seen[key] = [now, 0]
        return True, suppressed


def _write(line):
    try:
        path = diag_path()
        with _lock:
            _rotate(path)
            with open(path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
    except Exception:
        pass


def _emit(level, module, message, ctx=None):
    try:
        ok, suppressed = _should_log(module, message)
        if not ok:
            return
        ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        line = "[%s] %s %s | %s" % (ts, level, _clean(module), _clean(message))
        if suppressed:
            line += " | 同事件 %d 秒内已抑制 %d 条" % (DEDUP_WINDOW_S, suppressed)
        if ctx:
            line += " | %s" % _flat(ctx)
        _write(line)
    except Exception:
        pass


def note(module, message, ctx=None):
    """普通诊断信息（非错误）：启动参数、兜底分支命中之类。绝不抛异常。"""
    _emit("INFO", module, message, ctx)


def err(module, message, ctx=None):
    """记录当前正在处理的异常（sys.exc_info）：模块名+消息+异常+上下文。

    放在 except 块里替代裸 pass；不在 except 上下文时也能用（只少异常段）。
    绝不抛异常——调用点原有容错语义完全不变。"""
    try:
        etype, e, _tb = sys.exc_info()
        if etype is not None:
            message = "%s | %s: %s" % (
                message, etype.__name__, _flat(str(e))[:_MAX_ERR_LEN])
    except Exception:
        pass
    _emit("ERR", module, message, ctx)
