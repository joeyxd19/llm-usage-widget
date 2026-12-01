# -*- coding: utf-8 -*-
"""详情面板与贴边把手的布局与绘制。

从 v2 UsageWidget._detail_layout / _redraw_detail / _redraw_handle 移植：
块状布局算法（head/prov/win/stat/err/foot）与全部尺寸公式逐行保留，
tk Canvas 绘制换成 QPainter。布局函数为纯函数（数据/配置作参数），
绘制函数接收 QPainter 与主题/字体。"""

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPainterPath, QPen

from core.burn_predict import fmt_reset_info, predict_text
from core.colors import ensure_contrast
from core.config import (DEFAULT_BAR_COLORS, _to_bool, _to_int,
                         norm_handle_layout, norm_provider_order,
                         zhipu_panel_show)
from core.panel_groups import handle_groups, slot_layout
from core.panel_order import drop_line_y
from core.providers_deepseek import balance_spent, fmt_balance_text
from core.providers_qwen import fmt_pct, plan_text

from .theme import C_ACCENT_D, C_ACCENT_Q, C_ACCENT_V, C_ACCENT_Z


# --------------------------------------------------------------------------
# 数值安全转换与格式化（v2 的 staticmethod 原样剥离）
# --------------------------------------------------------------------------

def safe_pct(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def safe_ratio_pct(used, quota):
    """used/quota → 百分比；任一为非数值或 quota 非正时返回 None。

    接口字段没有类型保证，火山 windows 的 used/quota 若是字符串，
    直接相除会在绘制路径上抛 TypeError（画布已清空 → 白窗）。"""
    try:
        used, quota = float(used), float(quota)
    except (TypeError, ValueError):
        return None
    if quota <= 0:
        return None
    return round(used * 100.0 / quota, 1)


def fmt_num(n):
    try:
        n = float(n)
        if n >= 10000:
            return "%.1fw" % (n / 10000)
        if n == int(n):
            return str(int(n))
        return "%.1f" % n
    except Exception:
        return str(n)


def fmt_tokens(n):
    """token 总量：>=1B → x.xxB，>=1M → x.xxM，>=1K → x.xK，否则整数。"""
    try:
        n = float(n)
        if n >= 1e9:
            return "%.2fB" % (n / 1e9)
        if n >= 1e6:
            return "%.2fM" % (n / 1e6)
        if n >= 1e3:
            return "%.1fK" % (n / 1e3)
        return str(int(n))
    except Exception:
        return str(n)


# --------------------------------------------------------------------------
# 数据聚合
# --------------------------------------------------------------------------

_HANDLE_META = {
    "zhipu": ("智谱", C_ACCENT_Z),
    "volcano": ("火山", C_ACCENT_V),
    "qwen": ("千问", C_ACCENT_Q),
}


def progress_groups(data, cfg):
    """返回 [(供应商名, 品牌色, [(进度名, 百分比), ...]), ...]，只含已启用的。

    数据聚合在 core/panel_groups（纯函数、可离线测试），这里只补展示名
    与品牌色。"""
    return [(_HANDLE_META[key][0], _HANDLE_META[key][1], bars)
            for key, bars in handle_groups(data, cfg)]


def color_for(t, cfg, percent):
    """按预警阈值取进度色。"""
    if percent is None:
        return t["dim"]
    try:
        percent = float(percent)
    except Exception:
        return t["dim"]
    if percent >= float(cfg.get("critical_percent", 95)):
        return t["crit"]
    if percent >= float(cfg.get("warn_percent", 80)):
        return t["warn"]
    return t["ok"]


def tag_bg(t, accent):
    if accent == C_ACCENT_Z:
        return t["tag_z"]
    if accent == C_ACCENT_V:
        return t["tag_v"]
    if accent == C_ACCENT_D:
        return t["tag_d"]
    if accent == C_ACCENT_Q:
        return t["tag_q"]
    return t["track"]


# --------------------------------------------------------------------------
# 详情面板布局（与 v2 _detail_layout 同一尺寸公式）
# --------------------------------------------------------------------------

def layout_blocks(data, errors, cfg, hist, k):
    """构建详情面板内容块，返回 (w, h, blocks, pad)。
    blocks 高度含全部间距，绘制时按顺序消费即可保证与总高一致。"""
    w = int(300 * k)
    pad = int(12 * k)
    label_h = max(16, int(18 * k))
    line_h = max(14, int(15 * k))
    det_h = max(13, int(14 * k))
    bar_h = max(4, int(5 * k))
    win_h = label_h + bar_h + int(3 * k) + line_h + int(9 * k)

    blocks = [{"t": "head", "h": max(20, int(24 * k)) + int(6 * k)}]




    def prov(key, name, accent, level):
        blocks.append({"t": "prov", "key": key, "name": name,
                       "accent": accent, "level": (level or "").upper(),
                       "h": max(20, int(24 * k))})

    enabled = {
        "zhipu": bool(cfg.get("zhipu", {}).get("enabled", True)),
        "volcano": bool(cfg.get("volcano", {}).get("enabled", True)),
        "deepseek": bool(cfg.get("deepseek", {}).get("enabled", False)),
        "qwen": bool(cfg.get("qwen", {}).get("enabled", False)),
    }

    def _add_zhipu():
        zd = data.get("zhipu") or {}
        prov("zhipu", "智谱 Coding Plan", C_ACCENT_Z, zd.get("level"))
        if zd.get("ok"):
            wins = zd.get("windows") or []
            if not wins:   # 旧结构数据兜底
                wins = [("5小时", zd.get("five_hour"), None),
                        ("本周", zd.get("weekly"), None)]
            for nm, pct, rst in wins[:2]:
                pct = safe_pct(pct)   # 接口字段无类型保证
                blk = {"t": "win", "prov": "zhipu",
                       "label": "5 小时窗口" if nm == "5小时" else "本周额度",
                       "pct": pct, "reset": rst, "used": "",
                       "h": win_h}
                pred = predict_text(cfg, hist, "zhipu", nm, pct, rst)
                if pred:
                    blk["pred"], blk["pred_c"] = pred
                    blk["h"] += line_h
                blocks.append(blk)
            show = zhipu_panel_show(cfg)
            mcp = zd.get("mcp")
            if mcp and show["mcp"]:
                blocks.append({
                    "t": "win", "prov": "zhipu", "label": "MCP 每月额度",
                    "pct": safe_pct(mcp.get("percent")),
                    "reset": mcp.get("reset_ms"),
                    "used": "已用 %s / %s" % (
                        fmt_num(mcp.get("used", 0)),
                        fmt_num(mcp.get("total", 0))),
                    "h": win_h + det_h, "details": mcp.get("details") or []})
            # 近 N 天累计 token 用量（独立接口，拿不到数据时整行隐藏）
            for lbl, key in (("近 30 天用量", "thirty_day"),
                             ("近 15 天用量", "fifteen_day"),
                             ("近 7 天用量", "seven_day")):
                td = zd.get(key)
                if td and show.get(key, True):
                    blocks.append({"t": "stat", "label": lbl,
                                   "text": "%s tokens · %s 次" % (
                                       fmt_tokens(td.get("tokens", 0)),
                                       fmt_num(td.get("calls", 0))),
                                   "h": line_h + int(6 * k)})
        else:
            blocks.append({"t": "err", "h": line_h + int(4 * k),
                           "text": "⚠ " + (errors.get("zhipu")
                                            or "暂无数据，右键 → 立即刷新")})

    def _add_volcano():
        vd = data.get("volcano") or {}
        prov("volcano", "火山 Agent Plan", C_ACCENT_V, vd.get("level"))
        if vd.get("ok"):
            for nm, used, quota, reset in (vd.get("windows") or [])[:3]:
                pct = safe_ratio_pct(used, quota)
                blk = {"t": "win", "prov": "volcano",
                       "label": str(nm) + "额度",
                       "pct": pct, "reset": reset,
                       "used": "已用 %s / %s" % (
                           fmt_num(used), fmt_num(quota)),
                       "h": win_h}
                pred = predict_text(cfg, hist, "volcano", nm, pct, reset)
                if pred:
                    blk["pred"], blk["pred_c"] = pred
                    blk["h"] += line_h
                blocks.append(blk)
        else:
            blocks.append({"t": "err", "h": line_h + int(4 * k),
                           "text": "⚠ " + (errors.get("volcano")
                                            or "暂无数据，右键 → 立即刷新")})

    def _add_deepseek():
        dd = data.get("deepseek") or {}
        prov("deepseek", "DeepSeek 平台", C_ACCENT_D, "")
        if dd.get("ok"):
            stat_h = line_h + int(6 * k)
            stale = bool(dd.get("stale"))
            # 多币种逐条列出（不同币种分行，不做合计）；币种只出现在值里，
            # 标签统一为「总余额」，赠金只在大于 0 时补括号说明
            for b in dd.get("balances") or []:
                txt = fmt_balance_text(b.get("total"), b.get("currency"),
                                       b.get("granted"), stale)
                blocks.append({"t": "stat", "strong": True,
                               "label": "总余额",
                               "text": txt, "h": stat_h})
            if (dd.get("balances") or [{}])[0].get("is_available") is False:
                blocks.append({"t": "stat", "strong": True,
                               "label": "账户状态",
                               "text": "暂不可用（可能欠费或未充值）",
                               "h": stat_h})
            # 消耗展示：优先实验性官方用量，失败/关闭则本地余额推算
            usage = dd.get("usage")
            dcfg = cfg.get("deepseek", {})
            if usage:
                cur = usage.get("currency") or "CNY"
                blocks.append({
                    "t": "stat", "strong": True,
                    "label": "近 24 小时消耗（官方·实验）",
                    "text": "%.2f %s" % (usage.get("today_cost", 0.0), cur),
                    "h": stat_h})
                wt = "%.2f %s" % (usage.get("week_cost", 0.0), cur)
                models = usage.get("week_models") or []
                if models:
                    wt += " · " + " ".join(
                        "%s %.2f" % (m, c) for m, c in models[:2])
                blocks.append({
                    "t": "stat", "strong": True,
                    "label": "近 7 天消耗（官方·实验）",
                    "text": wt, "h": stat_h})
            elif dcfg.get("show_spent", True):
                # balance_spent 是全量历史扫描：24h 与 7 天各算一次，
                # 结果存局部变量复用（入账复用 7 天结果），避免重复扫描
                r24 = balance_spent(hist, 24)
                r7 = balance_spent(hist, 24 * 7)
                for label, r in (("近 24 小时消耗（推算）", r24),
                                 ("近 7 天消耗（推算）", r7)):
                    if r:
                        txt = "%.2f %s" % (r["spent"], r["currency"])
                        if r.get("partial"):
                            txt += " · 数据不完整"
                        blocks.append({"t": "stat", "strong": True,
                                       "label": label,
                                       "text": txt, "h": stat_h})
                if r7 and r7.get("credit"):
                    blocks.append({"t": "stat", "strong": True,
                                   "label": "期间入账（推算）",
                                   "text": "+%.2f %s" % (r7["credit"],
                                                         r7["currency"]),
                                   "h": stat_h})
        else:
            blocks.append({"t": "err", "h": line_h + int(4 * k),
                           "text": "⚠ " + (errors.get("deepseek")
                                            or "暂无数据，右键 → 立即刷新")})

    def _add_qwen():
        qd = data.get("qwen") or {}
        prov("qwen", "千问 Token Plan", C_ACCENT_Q, "")
        if qd.get("ok"):
            stale = bool(qd.get("stale"))
            for plan in qd.get("plans") or []:
                # 只展示本月已用百分比与重置日期；重置已写进 used 文案，
                # 这里不再传 reset，避免面板重复拼接倒计时与绝对时间。
                # 进度条与另外三家共用 win 块：同高度/圆角/底槽，填充用
                # 千问品牌橙；用量极小时右侧保留一位小数，避免看着像 0%。
                blocks.append({
                    "t": "win", "label": plan.get("label") or "本月额度",
                    "pct": plan.get("pct"), "reset": None,
                    "pct_text": fmt_pct(plan.get("pct")),
                    "prov": "qwen", "stale": stale,
                    "used": plan_text(plan, stale),
                    "h": win_h})
        else:
            blocks.append({"t": "err", "h": line_h + int(4 * k),
                           "text": "⚠ " + (errors.get("qwen")
                                            or "暂无数据，右键 → 立即刷新")})

    builders = {"zhipu": _add_zhipu, "volcano": _add_volcano,
                "deepseek": _add_deepseek, "qwen": _add_qwen}
    # 按用户拖拽保存的顺序渲染；未启用的供应商不占行，但顺序里保留槽位
    for key in norm_provider_order(cfg.get("provider_order")):
        if enabled[key]:
            builders[key]()

    if not any(enabled.values()):
        blocks.append({"t": "err", "h": line_h + int(6 * k),
                       "text": "所有供应商均已停用（右键 → 设置）"})

    # 供应商分隔线（首个供应商除外，行距计入自身高度）
    seen_prov = False
    for b in blocks:
        if b["t"] == "prov":
            if seen_prov:
                b["sep"] = True
                b["h"] += int(13 * k)
            seen_prov = True
    blocks.append({"t": "foot", "h": int(4 * k) + max(16, int(20 * k))})

    h = pad * 2 + sum(b["h"] for b in blocks)
    return w, h, blocks, pad


# --------------------------------------------------------------------------
# 绘制
# --------------------------------------------------------------------------

def _qcolor(hexcolor):
    try:
        return QColor(hexcolor)
    except Exception:
        return QColor("#888888")


def _draw_text(p, x, cy, text, font, color, align="l"):
    """垂直居中的单行文字（对齐 tk create_text 的 anchor 语义：
    "l" x 取左缘，"r" x 取右缘，"c" x 取中心）。"""
    p.setFont(font)
    p.setPen(_qcolor(color))
    fm = QFontMetrics(font)
    flags = {"l": Qt.AlignLeft, "r": Qt.AlignRight, "c": Qt.AlignHCenter}[align]
    if align == "l":
        rect = QRectF(x, cy - fm.height() / 2.0, 4096, fm.height())
    elif align == "r":
        rect = QRectF(x - fm.horizontalAdvance(text) - 2,
                      cy - fm.height() / 2.0,
                      fm.horizontalAdvance(text) + 2, fm.height())
    else:
        rect = QRectF(x - 100, cy - fm.height() / 2.0, 200, fm.height())
    p.drawText(rect, flags | Qt.AlignVCenter, text)


def _measure(font, text):
    return QFontMetrics(font).horizontalAdvance(text)


def _rrect(p, x0, y0, x1, y1, r, fill=None, outline=None, width=1):
    p.setRenderHint(QPainter.Antialiasing, True)
    pen = QPen(_qcolor(outline)) if outline else QPen(Qt.NoPen)
    pen.setWidthF(width)
    p.setPen(pen if outline else QPen(Qt.NoPen))
    p.setBrush(_qcolor(fill) if fill else Qt.NoBrush)
    p.drawRoundedRect(QRectF(x0, y0, x1 - x0, y1 - y0), r, r)


def paint_detail(p, w, h, blocks, pad, t, cfg, fonts, radius, status_right,
                 updating, last_ok_time, k, app_version, font_family,
                 drag=None):
    """完整详情面板（主窗口 / 贴边悬停展开共用）：
    各窗口额度、重置时间、用量明细。

    drag 为拖动排序状态 {"key": 被拖供应商, "target": 插入下标}：被拖
    标题行加底色，目标位置画一条插入提示线。"""
    p.setRenderHint(QPainter.Antialiasing, True)
    _rrect(p, 2, 2, w - 2, h - 2, radius, fill=t["card"], outline=t["line"])
    bar_h = max(4, int(5 * k))
    line_h = max(14, int(15 * k))
    f_title, f_text, f_small, f_pct = (fonts["title"], fonts["text"],
                                       fonts["small"], fonts["pct"])
    y = float(pad)

    for b in blocks:
        bt = b["t"]
        if bt == "head":
            cy = y + b["h"] / 2.0 - int(3 * k)
            _draw_text(p, pad, cy, "额度详情", f_title, t["text"])
            _draw_text(p, w - pad, cy, status_right, f_small, t["dim"], "r")
            ly = y + b["h"] - int(6 * k)
            p.setPen(QPen(_qcolor(t["line"]), 1))
            p.drawLine(QPointF(pad, ly), QPointF(w - pad, ly))
            y += b["h"]
        elif bt == "prov":
            if b.get("sep"):
                p.setPen(QPen(_qcolor(t["line"]), 1))
                p.drawLine(QPointF(pad, y + int(5 * k)),
                           QPointF(w - pad, y + int(5 * k)))
                y += int(13 * k)
            cy = y + b["h"] / 2.0
            if drag and drag.get("key") == b.get("key"):
                # 被拖起的标题行加一层品牌色底，明确「正拿着这一家」
                _rrect(p, pad - int(5 * k), y + int(2 * k),
                       w - pad + int(5 * k), y + b["h"] - int(2 * k),
                       int(6 * k), fill=tag_bg(t, b["accent"]))
            dot_r = max(2, int(2.5 * k))
            p.setPen(Qt.NoPen)
            p.setBrush(_qcolor(b["accent"]))
            p.drawEllipse(QPointF(pad + dot_r, cy), dot_r, dot_r)
            tx = pad + 2 * dot_r + int(5 * k)
            _draw_text(p, tx, cy, b["name"], f_title, t["text"])
            if b["level"]:
                lx = tx + _measure(f_title, b["name"]) + int(6 * k)
                lw = _measure(f_small, b["level"]) + int(8 * k)
                p.setPen(Qt.NoPen)
                p.setBrush(_qcolor(tag_bg(t, b["accent"])))
                p.drawRect(QRectF(lx, cy - int(8 * k), lw, int(16 * k)))
                _draw_text(p, lx + int(4 * k), cy, b["level"], f_small, t["text"])
            y += b["h"]
        elif bt == "win":
            label_h = max(16, int(18 * k))
            cy = y + label_h / 2.0
            _draw_text(p, pad, cy, b["label"], f_text, t["dim"])
            pct = b["pct"]
            pct_txt = b.get("pct_text") or (
                "%d%%" % round(float(pct)) if pct is not None else "—")
            # 非实时（退避/失败保留旧值）：文字与填充都转灰，绝不归零。
            # 填充色优先用该供应商的自定义色（按当前主题卡片底色做
            # 最小对比度保护，纯白/纯黑也不会消失），未配置则按预警档位。
            stale = bool(b.get("stale"))
            prov_key = b.get("prov") or ""
            raw_c = ((cfg.get("bar_colors") or {}).get(prov_key)
                     or DEFAULT_BAR_COLORS.get(prov_key))
            bar_c = (ensure_contrast(raw_c, t["card"]) if raw_c
                     else color_for(t, cfg, pct))
            _draw_text(p, w - pad, cy, pct_txt, f_pct,
                       t["dim"] if stale else color_for(t, cfg, pct), "r")
            y += label_h
            # 进度条
            _rrect(p, pad, y, w - pad, y + bar_h, bar_h / 2.0,
                   fill=t["track"], outline=t["track"])
            if pct is not None and float(pct) > 0:
                # 用量极小时给一个圆头最小宽度（约等于条高），
                # 否则 0.4% 只有 1px，看上去像没有进度条
                fw = max(float(bar_h),
                         (w - 2 * pad) * min(100.0, float(pct)) / 100.0)
                cc = t["dim"] if stale else bar_c
                _rrect(p, pad, y, pad + fw, y + bar_h, bar_h / 2.0,
                       fill=cc, outline=cc)
            y += bar_h + int(3 * k)
            # 用量 + 重置时间
            cd, abs_s = fmt_reset_info(b["reset"])
            seg = b["used"]
            for extra in (cd, abs_s):
                if extra:
                    seg = (seg + " · " if seg else "") + extra
            _draw_text(p, pad, y + line_h / 2.0, seg or "—", f_small, t["dim"])
            y += line_h
            if b.get("pred"):
                _draw_text(p, pad, y + line_h / 2.0, b["pred"], f_small,
                           t.get(b["pred_c"], t["dim"]))
                y += line_h
            if b.get("details"):
                det_h = max(13, int(14 * k))
                dtxt = " · ".join("%s %s" % (nm, fmt_num(uv))
                                  for nm, uv in b["details"][:4])
                _draw_text(p, pad, y + det_h / 2.0, dtxt, f_small, t["dim"])
                y += det_h
            y += int(9 * k)
        elif bt == "stat":
            # 单行统计（左标签右数值），无进度条、无重置时间。
            # strong：与上方百分比行同一字号/字重（fonts["pct"]，即
            # _pick_fonts 里的 mk(11, True)），供 DeepSeek 余额/消耗等
            # 主数值使用；标签仍用 f_text/dim，与百分比行的标签一致
            cy = y + b["h"] / 2.0
            f_val = f_pct if b.get("strong") else f_text
            c_val = t["text"] if b.get("strong") else t["dim"]
            _draw_text(p, pad, cy, b["label"], f_text,
                       t["text"] if b.get("strong") else t["dim"])
            _draw_text(p, w - pad, cy, b["text"], f_val, c_val, "r")
            y += b["h"]
        elif bt == "err":
            _draw_text(p, pad, y + b["h"] / 2.0, b["text"][:34], f_small,
                       t["warn"])
            y += b["h"]
        elif bt == "foot":
            p.setPen(QPen(_qcolor(t["line"]), 1))
            p.drawLine(QPointF(pad, y + int(2 * k)),
                       QPointF(w - pad, y + int(2 * k)))
            cy = y + int(4 * k) + max(16, int(20 * k)) / 2.0
            # 脏配置容错：手改 config.json 的字符串数字不能让绘制路径抛异常
            rm = _to_int(cfg.get("refresh_minutes", 5), 5, lo=1, hi=1440)
            _draw_text(p, pad, cy,
                       "每 %d 分钟自动刷新 · 右键可立即刷新" % rm,
                       f_small, t["dim"])
            _draw_text(p, w - pad, cy, "v" + app_version, f_small, t["dim"], "r")

    # 拖动排序的插入位置提示线（画在最上层，确保不被后续块遮住）
    if drag:
        ly = drop_line_y(blocks, pad, k, drag.get("key"),
                         drag.get("target", 0))
        if ly is not None:
            pen = QPen(_qcolor(C_ACCENT_Z), max(2.0, 2 * k))
            pen.setCapStyle(Qt.RoundCap)
            p.setPen(pen)
            p.drawLine(QPointF(pad, ly), QPointF(w - pad, ly))


def handle_geometry(win_w, win_h, side, thick, margin):
    """胶囊把手在把手窗内的矩形 (x0, y0, x1, y1)。

    贴边侧与窗口对应边重合（直角贴屏幕边缘），其余三侧留 margin 透明
    余量，作为悬停 1.05 微放大的出血位。"""
    if side == "left":
        return 0.0, float(margin), float(thick), float(win_h) - margin
    if side == "right":
        return (float(win_w) - thick, float(margin),
                float(win_w), float(win_h) - margin)
    if side == "top":
        return float(margin), 0.0, float(win_w) - margin, float(thick)
    return (float(margin), float(win_h) - thick,
            float(win_w) - margin, float(win_h))


def paint_handle(p, win_w, win_h, side, thick, margin, k, t, cfg, data,
                 scale=1.0):
    """贴边收起把手（v2 经典样式）：边缘一条细长全圆角胶囊，内嵌各供应商
    微型进度条（每家最多两条：5 小时 / 本周窗口），底槽 track、填充按
    预警阈值取色（<warn 绿 / >=warn 黄 / >=crit 红，无数据退灰）。

    - 悬停微放大（scale，锚点为贴边面中点，鼓出方向全在出血余量里）；
    - edge_glow 开启时用亮一档的 handle_edge 描边配合呼吸光效，
      关闭时退回普通卡片描边的静态胶囊；
    - 进度条与 v2 _redraw_handle 同一尺寸公式（bar 3.5k、间距 2k）。"""
    p.setRenderHint(QPainter.Antialiasing, True)
    x0, y0, x1, y1 = handle_geometry(win_w, win_h, side, thick, margin)
    vertical = side in ("left", "right")
    if vertical:
        ax, ay = (x0 if side == "left" else x1), (y0 + y1) / 2.0
        axis0, axis_len = y0, y1 - y0
    else:
        ax, ay = (x0 + x1) / 2.0, (y0 if side == "top" else y1)
        axis0, axis_len = x0, x1 - x0

    # 悬停放大的锚点 = 贴边面中点：贴边侧不动，鼓出方向全在出血余量里
    p.save()
    p.translate(ax, ay)
    s = max(0.5, min(2.0, float(scale)))
    p.scale(s, s)
    p.translate(-ax, -ay)

    glow = _to_bool(cfg.get("edge_glow", True), True)
    edge = t.get("handle_edge", t["line"]) if glow else t["line"]
    p.setPen(QPen(_qcolor(edge), 1))
    p.setBrush(_qcolor(t["card"]))
    pill = min(x1 - x0, y1 - y0) / 2.0   # 全圆角胶囊（与 v2 一致）
    path = QPainterPath()
    path.addRoundedRect(QRectF(x0, y0, x1 - x0, y1 - y0), pill, pill)
    p.drawPath(path)

    # ---- 内容：每家供应商一组微型进度条（进度条走像素对齐，关掉抗锯齿更脆） ----
    p.setRenderHint(QPainter.Antialiasing, False)
    p.setPen(Qt.NoPen)
    groups = progress_groups(data, cfg)
    if not groups:
        d = max(4, int(5 * k))   # 没有已启用供应商：居中一个小灰点
        p.setBrush(_qcolor(t["track"]))
        p.drawRect(QRectF((x0 + x1) / 2.0 - d / 2.0,
                          (y0 + y1) / 2.0 - d / 2.0, d, d))
    else:
        n = len(groups)
        bar_len = max(2, int(3.5 * k))     # 微型进度条厚度轴宽
        bar_gap = max(1, int(2 * k))       # 同组两条进度条的间距
        slots_n = 2                        # 每家最多两条（5 小时 / 本周）
        layout = norm_handle_layout(cfg.get("handle_layout"))
        if vertical:
            pad, gap = int(5 * k), int(6 * k)
            seg = (axis_len - 2 * pad - gap * (n - 1)) / float(n)
            total_w = slots_n * bar_len + (slots_n - 1) * bar_gap
            bx = x0 + (thick - total_w) / 2.0   # 沿厚度轴居中
            for gi, (_nm, _acc, bars) in enumerate(groups):
                y0g = axis0 + pad + gi * (seg + gap)
                items = list(bars[:slots_n])
                for si, (off, span) in enumerate(
                        slot_layout(len(items), slots_n, layout)):
                    item = items[si] if si < len(items) else None
                    size = span * bar_len + (span - 1) * bar_gap
                    xx = bx + off * (bar_len + bar_gap)
                    p.setBrush(_qcolor(t["track"]))
                    p.drawRect(QRectF(xx, y0g, size, seg))
                    if item and item[1] is not None:
                        try:
                            pct = max(0.0, min(100.0, float(item[1])))
                        except (TypeError, ValueError):
                            continue
                        ph = seg * pct / 100.0
                        if ph >= 1:
                            p.setBrush(_qcolor(color_for(t, cfg, pct)))
                            p.drawRect(QRectF(xx, y0g + seg - ph, size, ph))
        else:
            pad, gap = int(6 * k), int(6 * k)
            seg = (axis_len - 2 * pad - gap * (n - 1)) / float(n)
            total_h = slots_n * bar_len + (slots_n - 1) * bar_gap
            by = y0 + (thick - total_h) / 2.0
            for gi, (_nm, _acc, bars) in enumerate(groups):
                x0g = axis0 + pad + gi * (seg + gap)
                items = list(bars[:slots_n])
                for si, (off, span) in enumerate(
                        slot_layout(len(items), slots_n, layout)):
                    item = items[si] if si < len(items) else None
                    size = span * bar_len + (span - 1) * bar_gap
                    yy = by + off * (bar_len + bar_gap)
                    p.setBrush(_qcolor(t["track"]))
                    p.drawRect(QRectF(x0g, yy, seg, size))
                    if item and item[1] is not None:
                        try:
                            pct = max(0.0, min(100.0, float(item[1])))
                        except (TypeError, ValueError):
                            continue
                        pw = seg * pct / 100.0
                        if pw >= 1:
                            p.setBrush(_qcolor(color_for(t, cfg, pct)))
                            p.drawRect(QRectF(x0g, yy, pw, size))
    p.restore()
