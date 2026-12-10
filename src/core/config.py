# -*- coding: utf-8 -*-
"""配置读写：默认值 + 磁盘增量合并，键名与 v2 完全一致。

容错原则：config.json 支持用户手动编辑，脏值（字符串数字、None、越界值、
未知键）绝不能让刷新链、UI 等关键路径抛异常。load_config 原样搬运磁盘值
（不越权修正），各使用点用 to_int / min-max 自行收敛；保存走"读盘-合并-写回"
的增量模式，避免运行中的旧内存配置覆盖用户刚手改的密钥。
"""

import json
import os
import shutil
import sys

from . import diag_log
from .secure_store import decrypt_secret, encrypt_secret, is_encrypted

APP_NAME = "额度悬浮窗"
APP_VERSION = "3.4.6"
CONFIG_NAME = "config.json"
HISTORY_NAME = "history.jsonl"   # 本地用量历史（每次刷新一条快照，烧速预测用）
HISTORY_KEEP_DAYS = 14           # 历史保留天数

DEFAULT_CONFIG = {
    "zhipu": {
        "enabled": True,
        "api_key": "在这里填你的智谱API_Key",
        "base_url": "open.bigmodel.cn",
        "show_30d": True,        # 详情面板显示近 30 天 token 用量
        "show_15d": True,        # 详情面板显示近 15 天 token 用量
        "show_7d": True,         # 详情面板显示近 7 天 token 用量
        "show_mcp": False,       # 详情面板显示 MCP 每月额度（默认关闭，设置里可开）
    },
    "volcano": {
        "enabled": True,
        "access_key_id": "在这里填火山AccessKeyID_AKLT开头",
        "secret_access_key": "在这里填火山SecretAccessKey",
        "region": "cn-beijing",
    },
    "deepseek": {
        "enabled": False,         # 默认关闭：需要 DeepSeek 用户在设置中手动启用
        "api_key": "在这里填你的DeepSeekAPI_Key",
        "show_spent": True,       # 详情面板显示推算消耗（官方无用量接口）
        "experimental_usage": False,  # 实验：未文档化用量接口，可能随时变更
    },
    "qwen": {
        "enabled": False,         # 默认关闭：需要 Token Plan 用户手动启用
        "access_key_id": "在这里填阿里云AccessKeyID",
        "access_key_secret": "在这里填阿里云AccessKeySecret",
    },
    "refresh_minutes": 5,
    "opacity": 0.96,
    "ui_scale": 1.0,
    "warn_percent": 80,
    "critical_percent": 95,
    "notify": True,             # 系统通知预警（阈值跨越/临近重置）
    "burn_predict": False,      # 烧速预测（按历史用量外推何时用尽），默认关闭
    "window_x": 120,
    "window_y": 120,
    # system 自动跟随 Windows 深浅色 | dark 深色 | light 浅色
    # （旧版本写入的 "auto"（跟随背景）读取时按 system 处理，不写回配置）
    "theme": "system",
    "edge_dock": False,        # 贴边自动收起（默认关：新用户先看到完整悬浮窗；老配置里的 true 保持 true）
    "edge_glow": True,         # 收起把手光效（1px 亮描边 + 呼吸动画；关了就是纯色静态条）
    "dock_side": "none",       # none/left/right/top/bottom（上次收起的边）
    "dock_len": 150,           # 贴边长条默认长度（px，40~240）
    "dock_hint_shown": False,  # 首次贴边收起的「把手在哪」提示已展示过
    "settings_topmost": False,  # 设置窗口置顶（默认关：普通窗口层级，可被其它窗口遮挡）
    # 收起把手排布：center 单指标居中 | fill 补满空槽 | merge 合并加粗
    "handle_layout": "center",
}

HANDLE_LAYOUTS = ("center", "fill", "merge")

# 供应商键（详情面板顺序、启用状态等都以此为准）
PROVIDERS = ("zhipu", "volcano", "deepseek", "qwen")
DEFAULT_CONFIG["provider_order"] = list(PROVIDERS)

# 各供应商进度条的默认填充色（品牌色）；用户可在设置里逐家覆盖
DEFAULT_BAR_COLORS = {
    "zhipu": "#7aa2ff",
    "volcano": "#ff7a90",
    "deepseek": "#4d6bfe",
    "qwen": "#ff8a4c",
}
DEFAULT_CONFIG["bar_colors"] = dict(DEFAULT_BAR_COLORS)

SCALE_STEPS = [0.75, 0.9, 1.0, 1.15, 1.3]
SCALE_LABELS = {
    0.75: "75%（紧凑）",
    0.9: "90%",
    1.0: "100%（标准）",
    1.15: "115%",
    1.3: "130%（大）",
}
# 设置窗口分段选择器用的短标签（与 SCALE_STEPS 一一对应）
SCALE_SHORT = {0.75: "75%", 0.9: "90%", 1.0: "100%", 1.15: "115%", 1.3: "130%"}


def _source_dir():
    """源码运行时的数据目录锚点：src/ 目录（与 v2 usage_widget.pyw 一致）。

    本文件位于 src/core/config.py，向上两级即 src/。源码模式下的
    config.json / history.jsonl / error.log 仍与 v2 放在同一位置，
    v3 切换不丢用户数据。"""
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def app_dir():
    """程序所在目录（安装位置由用户在安装时决定）。"""
    if getattr(sys, "frozen", False):  # PyInstaller 打包后
        return os.path.dirname(sys.executable)
    return _source_dir()


DATA_DIR_NAME = "LLM Usage Widget"
_migrated_legacy = False


def data_dir():
    """用户数据目录（config.json / history.jsonl / error.log）。

    打包版固定放在 %APPDATA%\\LLM Usage Widget，与安装位置解耦：
    重装、换目录、升级都不会丢配置。源码运行仍用 src/ 目录，便于调试。
    首次运行时若旧版数据还在程序目录，会自动复制过来。"""
    global _migrated_legacy
    if not getattr(sys, "frozen", False):
        return _source_dir()

    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    target = os.path.join(base, DATA_DIR_NAME)
    try:
        os.makedirs(target, exist_ok=True)
    except Exception:
        return app_dir()

    if not _migrated_legacy:
        _migrated_legacy = True
        _migrate_legacy_data(target)
    return target


def _migrate_legacy_data(target):
    """把旧版放在程序目录里的用户数据搬到新位置（不覆盖已有文件）。"""
    legacy = app_dir()
    if os.path.abspath(target) == os.path.abspath(legacy):
        return
    for name in (CONFIG_NAME, HISTORY_NAME, "error.log"):
        src = os.path.join(legacy, name)
        dst = os.path.join(target, name)
        if os.path.isfile(src) and not os.path.exists(dst):
            try:
                shutil.copy2(src, dst)
            except Exception:
                pass


def config_path():
    return os.path.join(data_dir(), CONFIG_NAME)


def _deep_merge(dst, src):
    """递归合并 src 到 dst（dict 深合并，其余直接覆盖）。"""
    for key, value in src.items():
        if isinstance(value, dict) and isinstance(dst.get(key), dict):
            _deep_merge(dst[key], value)
        else:
            dst[key] = value
    return dst


# 对外统一叫 deep_merge（UI 层合并 patch 也用它）；保留旧名兼容 v2 内部调用习惯
deep_merge = _deep_merge


# 需要加密落盘的密钥字段 (section, key)：加载时解密、保存时加密（v3.2.0 起）
SECRET_FIELDS = (("zhipu", "api_key"), ("volcano", "secret_access_key"),
                 ("deepseek", "api_key"), ("qwen", "access_key_secret"))


def _decode_secrets(cfg):
    """把配置里的密文密钥解密成明文供运行使用（失败收敛为空串）。"""
    for section, key in SECRET_FIELDS:
        sub = cfg.get(section)
        if isinstance(sub, dict) and is_encrypted(sub.get(key)):
            sub[key] = decrypt_secret(sub[key])
    return cfg


def _encode_secrets(cfg, disk=None):
    """把明文密钥加密后落盘（就地修改）。

    - 占位符（"在这里填…"）/ 空值 / 已是密文：保持原样
    - disk 为保存前的磁盘原始值：若其中已有密文且解出来与新明文一致，
      直接沿用旧密文（DPAPI 加密不幂等，避免每次保存都无谓地换密文）
    - 非 Windows 平台 encrypt_secret 原样返回，行为与旧版一致"""
    for section, key in SECRET_FIELDS:
        sub = cfg.get(section)
        if not isinstance(sub, dict):
            continue
        v = sub.get(key)
        if (not isinstance(v, str) or not v or is_placeholder(v)
                or is_encrypted(v)):
            continue
        old = (disk or {}).get(section, {}).get(key) if isinstance(disk, dict) else None
        if is_encrypted(old) and decrypt_secret(old) == v:
            sub[key] = old
            continue
        sub[key] = encrypt_secret(v)
    return cfg


def _load_file_config():
    """只读磁盘文件里的原始配置（不合并默认值），失败返回空 dict。

    文件不存在（首启）不算异常不记日志；损坏/不可读记 diag 日志——
    磁盘配置读不出时密钥会静默丢回占位符，必须留下排查线索。"""
    try:
        with open(config_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            diag_log.err("config", "config.json 顶层不是对象，按空配置处理")
            return {}
        return data
    except FileNotFoundError:
        return {}
    except Exception:
        diag_log.err("config", "config.json 读取/解析失败，按空配置处理")
        return {}


def load_config():
    """默认配置 + 磁盘用户配置，返回运行用完整配置。"""
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))  # deep copy
    user = _load_file_config()
    for section in ("zhipu", "volcano", "deepseek", "qwen"):
        if isinstance(user.get(section), dict):
            cfg[section].update(user[section])
    for key in ("refresh_minutes", "opacity", "ui_scale", "warn_percent",
                "critical_percent", "notify", "burn_predict", "window_x",
                "window_y", "theme", "edge_dock", "edge_glow", "dock_side",
                "dock_len", "dock_hint_shown", "settings_topmost"):
        if key in user:
            cfg[key] = user[key]
    cfg["handle_layout"] = norm_handle_layout(user.get("handle_layout"))
    # 面板顺序容错：老配置没有该键 → 默认顺序；脏值/缺项就地补齐，
    # 未启用的供应商也保留槽位（重新启用时回到原位置，而不是跳到末尾）
    cfg["provider_order"] = norm_provider_order(user.get("provider_order"))
    cfg["bar_colors"] = norm_bar_colors(user.get("bar_colors"))
    return _decode_secrets(cfg)


def _norm_hex_color(value, default):
    """把配置里的颜色收敛成 #rrggbb；非法/空值退回默认色。"""
    text = str(value or "").strip()
    if len(text) == 7 and text.startswith("#"):
        try:
            int(text[1:], 16)
            return text.lower()
        except ValueError:
            pass
    return default


def norm_bar_colors(value):
    """补齐每家供应商的进度条颜色；只接受 #rrggbb，脏值退回品牌默认色。"""
    src = value if isinstance(value, dict) else {}
    return {key: _norm_hex_color(src.get(key), DEFAULT_BAR_COLORS[key])
            for key in PROVIDERS}


def norm_handle_layout(value):
    """收起把手排布：未知/脏值退回 center（默认居中单条）。"""
    text = str(value or "").strip().lower()
    return text if text in HANDLE_LAYOUTS else "center"


def zhipu_panel_show(cfg):
    """智谱详情面板各可选区块的显示开关。

    历史用量三项默认显示（保持旧行为）；MCP 每月额度默认隐藏，
    用户可在设置 → 供应商与账号 → 智谱卡片里开启。
    返回的键与 zhipu 数据里的字段名一致，便于直接按数据键过滤。"""
    zcfg = (cfg or {}).get("zhipu")
    if not isinstance(zcfg, dict):
        zcfg = {}
    return {
        "mcp": _to_bool(zcfg.get("show_mcp"), False),
        "thirty_day": _to_bool(zcfg.get("show_30d"), True),
        "fifteen_day": _to_bool(zcfg.get("show_15d"), True),
        "seven_day": _to_bool(zcfg.get("show_7d"), True),
    }


def norm_provider_order(value):
    """把配置里的供应商顺序收敛成「全部供应商各一次」的列表。

    - 只保留已知供应商键，去重并保持给定次序；
    - 缺失的（老配置/新增供应商）按 DEFAULT 顺序补在末尾。"""
    order = []
    if isinstance(value, (list, tuple)):
        for key in value:
            name = str(key or "").strip().lower()
            if name in PROVIDERS and name not in order:
                order.append(name)
    for name in PROVIDERS:
        if name not in order:
            order.append(name)
    return order


def reorder_providers(order, visible, key, target):
    """拖动排序：只调整可见供应商的相对次序，未启用/隐藏项保留原槽位。

    order 为完整顺序（含未启用项）；visible 为当前面板上实际渲染的
    供应商顺序；key 被拖到 visible 中的 target 位置（0..len-1）。"""
    full = norm_provider_order(order)
    shown = []
    for name in visible or []:
        name = str(name or "").strip().lower()
        if name in full and name not in shown:
            shown.append(name)
    if key not in shown:
        return full
    shown.remove(key)
    idx = max(0, min(len(shown), int(target)))
    shown.insert(idx, key)
    slots = [i for i, k in enumerate(full) if k in shown]
    result = list(full)
    for slot, name in zip(slots, shown):
        result[slot] = name
    return result


def save_config_patch(patch):
    """
    增量保存：先读磁盘最新内容（用户可能刚手动编辑过），合并 patch 后写回。
    从根本上避免"运行中的旧内存配置覆盖用户刚填的密钥"。
    密钥字段在写盘前加密（明文自动迁移为 DPAPI 密文；占位符保持原样）。

    原子写入（v3.4.7 起）：先写同目录临时文件并 fsync，再 os.replace 一步
    替换目标；替换前把旧文件备份为 config.json.bak（单代）。进程在写入中途
    崩溃只会留下 .tmp 残片，config.json 保持上一个完整版本——DPAPI 密文
    绑机不可恢复，截断即丢密钥。读取路径不关心 .tmp/.bak，残留不影响加载。
    """
    base = _load_file_config()
    if not base:
        base = json.loads(json.dumps(DEFAULT_CONFIG))
    disk_raw = json.loads(json.dumps(base))   # 保存前的磁盘值（密钥仍是密文）
    _deep_merge(base, patch)
    _encode_secrets(base, disk_raw)
    path = config_path()
    tmp = path + ".tmp"
    try:
        text = json.dumps(base, ensure_ascii=False, indent=2)
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        # 覆盖前备份旧文件（单代）；备份失败不阻塞保存
        try:
            if os.path.isfile(path):
                shutil.copyfile(path, path + ".bak")
        except Exception:
            pass
        os.replace(tmp, path)
        return True
    except Exception:
        diag_log.err("config", "config.json 保存失败（保留旧文件）",
                     ctx=path)
        return False
    finally:
        # 成功时 .tmp 已被 replace 消耗；失败时清掉半成品，避免目录堆积
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass


def is_placeholder(value):
    return (not value) or ("这里填" in str(value)) or str(value).strip() == ""


def _to_int(value, default, lo=None, hi=None):
    """宽松地把配置值取整，失败或越界时收敛到默认值。

    config.json 支持手动编辑，脏值（如 "abc"）不能让它炸掉刷新链等
    关键路径；lo/hi 给定时把结果夹在该区间内。"""
    try:
        v = int(float(value))
    except (TypeError, ValueError):
        return default
    if lo is not None:
        v = max(lo, v)
    if hi is not None:
        v = min(hi, v)
    return v


# 对外统一叫 to_int；保留旧名兼容 v2 内部调用习惯
to_int = _to_int


def _to_bool(value, default=False):
    """宽松地把配置值转成 bool，识别不了的收敛到 default。

    config.json 支持手动编辑，"false"、"0" 这类字符串若用裸 bool()
    会被当成开启（非空字符串即真），呼吸光效这类开关会关不掉。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        v = value.strip().lower()
        if v in ("1", "true", "yes", "on"):
            return True
        if v in ("0", "false", "no", "off", ""):
            return False
    return default


# 对外统一叫 to_bool
to_bool = _to_bool
