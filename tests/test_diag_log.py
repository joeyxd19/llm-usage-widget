# -*- coding: utf-8 -*-
"""core/diag_log.py 单测：路径、格式、滚动、去重、永不抛异常。

纯标准库，无 Qt 依赖；diag_path 打进临时目录，互不污染。"""

import os

import core.diag_log as dl


def _pin_path(monkeypatch, tmp_path):
    p = tmp_path / "diag.log"
    monkeypatch.setattr(dl, "diag_path", lambda: str(p))
    return p


def test_note_writes_one_line(monkeypatch, tmp_path):
    monkeypatch.setattr(dl, "_last_seen", {})
    p = _pin_path(monkeypatch, tmp_path)
    dl.note("refresh", "配置重读失败，用旧快照", ctx="attempt=2")
    text = p.read_text(encoding="utf-8")
    assert text.count("\n") == 1
    assert "INFO refresh | 配置重读失败，用旧快照" in text
    assert "| attempt=2" in text


def test_err_includes_active_exception(monkeypatch, tmp_path):
    monkeypatch.setattr(dl, "_last_seen", {})
    p = _pin_path(monkeypatch, tmp_path)
    try:
        raise ValueError("bad opacity|x")     # 竖线应被清洗
    except ValueError:
        dl.err("theme", "读取透明度失败")
    text = p.read_text(encoding="utf-8")
    assert "ERR theme | 读取透明度失败 | ValueError: bad opacity/x" in text


def test_err_outside_except_still_writes(monkeypatch, tmp_path):
    monkeypatch.setattr(dl, "_last_seen", {})
    p = _pin_path(monkeypatch, tmp_path)
    dl.err("tray", "托盘创建失败")            # 无当前异常：只少异常段
    assert "ERR tray | 托盘创建失败" in p.read_text(encoding="utf-8")


def test_dedup_window_suppresses_and_counts(monkeypatch, tmp_path):
    monkeypatch.setattr(dl, "_last_seen", {})
    p = _pin_path(monkeypatch, tmp_path)
    for _ in range(5):
        dl.err("timer", "置顶失败")
    assert p.read_text(encoding="utf-8").count("\n") == 1   # 2..5 被抑制
    monkeypatch.setattr(dl, "DEDUP_WINDOW_S", 0)            # 窗口过期
    dl.err("timer", "置顶失败")
    text = p.read_text(encoding="utf-8")
    assert text.count("\n") == 2
    assert "已抑制 4 条" in text


def test_rotate_keeps_one_generation(monkeypatch, tmp_path):
    monkeypatch.setattr(dl, "_last_seen", {})
    p = _pin_path(monkeypatch, tmp_path)
    p.write_text("x" * (dl.MAX_BYTES + 10), encoding="utf-8")
    dl.note("mod", "new line after rotate")
    assert p.read_text(encoding="utf-8") == "new line after rotate\n" \
        or p.read_text(encoding="utf-8").endswith("new line after rotate\n")
    assert (tmp_path / "diag.log.1").stat().st_size == dl.MAX_BYTES + 10
    # 只留一代：再滚一次，旧 .1 被替换而不是堆积 .2
    p.write_text("y" * (dl.MAX_BYTES + 1), encoding="utf-8")
    dl.note("mod2", "second rotate")
    assert not (tmp_path / "diag.log.2").exists()
    assert (tmp_path / "diag.log.1").read_text(encoding="utf-8").startswith("y")


def test_never_raises_on_bad_path(monkeypatch):
    monkeypatch.setattr(dl, "_last_seen", {})
    monkeypatch.setattr(dl, "diag_path",
                        lambda: "/nonexistent-dir-42/diag.log")
    dl.note("mod", "still fine")              # 目录不存在：静默跳过
    dl.err("mod", "still fine")


def test_diag_path_follows_data_dir(monkeypatch):
    import core.config as cc
    monkeypatch.setattr(cc, "data_dir", lambda: "/tmp/x-data")
    assert os.path.basename(dl.diag_path()) == "diag.log"
    assert dl.diag_path().startswith("/tmp/x-data")
