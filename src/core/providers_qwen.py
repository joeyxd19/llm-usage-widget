# -*- coding: utf-8 -*-
"""阿里云百炼「千问 Token Plan」额度查询（官方 OpenAPI）。

官方文档：
https://docs.agent.bailian.aliyun.com/zh/api/token-plan/get-subscription-stats

GET https://modelstudio.cn-beijing.aliyuncs.com/tokenplan/subscription/stats
公共头 x-acs-action: GetSubscriptionStats、x-acs-version: 2026-02-10，
认证为阿里云 AccessKey 签名（ACS3-HMAC-SHA256），**不支持**
Authorization: Bearer <API Key>。返回订阅周期与按席位类型分组的
TotalSeats / AssignedSeats / SeatCredits / SeatRemainingCredits。

注意：该接口需要 RAM 用户具备 Token Plan 查询权限；未开通 Token Plan
的账号会返回业务错误而不是空列表。
"""

import datetime
import hashlib
import hmac
import json
import os
import time
import urllib.parse
import uuid

from .config import APP_VERSION, data_dir, is_placeholder
from .http_client import http_json

ENDPOINT = "https://modelstudio.cn-beijing.aliyuncs.com"
STATS_PATH = "/tokenplan/subscription/stats"
API_VERSION = "2026-02-10"
ACTION = "GetSubscriptionStats"
EMPTY_SHA256 = ("e3b0c44298fc1c149afbf4c8996fb924"
                "27ae41e4649b934ca495991b7852b855")

# specType → 展示名（官方口径：standard 标准 / pro 高级 / max 尊享）
SEAT_LABELS = {"standard": "标准席位", "pro": "高级席位", "max": "尊享席位"}

# 解析失败时写 error.log 的结构摘要上限（超过则轮转为 .1）
_LOG_MAX = 1024 * 1024


def _encode(value):
    """RFC3986 编码：仅 A-Za-z0-9-_.~ 不编码，空格为 %20。"""
    return urllib.parse.quote(str(value), safe="-_.~")


def build_canonical_request(method, path, query, headers):
    """按阿里云 ACS3 规范拼 CanonicalRequest（用于自测与签名）。

    headers 只应包含参与签名的头（host + 全部 x-acs-*），Authorization
    不参与签名；header 名转小写、值去首尾空白后按名升序。"""
    items = sorted((str(k).lower(), str(v).strip()) for k, v in headers.items())
    canonical_headers = "".join("%s:%s\n" % (k, v) for k, v in items)
    signed_headers = ";".join(k for k, _ in items)
    return "%s\n%s\n%s\n%s\n%s\n%s" % (
        str(method).upper(), path, query, canonical_headers,
        signed_headers, EMPTY_SHA256), signed_headers


def sign_request(method, path, query, headers, access_key_id, access_key_secret):
    """返回 (Authorization, SignedHeaders)，供请求头直接使用。

    Signature = Hex(HMAC-SHA256(SK, "ACS3-HMAC-SHA256\\n" + Hex(SHA256(
    CanonicalRequest))))。"""
    canonical, signed_headers = build_canonical_request(method, path, query,
                                                        headers)
    string_to_sign = "ACS3-HMAC-SHA256\n" + hashlib.sha256(
        canonical.encode("utf-8")).hexdigest()
    signature = hmac.new(access_key_secret.encode("utf-8"),
                         string_to_sign.encode("utf-8"),
                         hashlib.sha256).hexdigest()
    auth = ("ACS3-HMAC-SHA256 Credential=%s,SignedHeaders=%s,Signature=%s"
            % (access_key_id, signed_headers, signature))
    return auth, signed_headers


def _num(v):
    """额度字段可能是 number 或字符串；非法返回 None。"""
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _int(v, default=0):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return default


def _used_pct(credits, remaining):
    """已用百分比（进度条口径）；额度异常时返回 None。"""
    if credits is None or remaining is None or credits <= 0:
        return None
    used = credits - remaining
    return max(0.0, min(100.0, used / credits * 100.0))


def _error_message(body):
    """从阿里云错误响应里取一句可读原因（Code/Message）。"""
    if isinstance(body, dict):
        msg = str(body.get("Message") or body.get("message") or "").strip()
        code = str(body.get("Code") or body.get("code") or "").strip()
        if msg:
            return msg[:100]
        if code:
            return code[:100]
    elif isinstance(body, str) and body.strip():
        return body.strip()[:100]
    return ""


def _pick(mapping, name):
    """按官方字段名取值，容忍首字母小写/全小写的大小写差异。

    官方示例均为 PascalCase（Data / Items / SeatType）；这里只做机械的
    大小写兼容，不改变字段语义。返回 (值, 命中的键名)；未命中为 (None, None)。"""
    if not isinstance(mapping, dict):
        return None, None
    for key in (name, name[:1].lower() + name[1:], name.lower()):
        if key in mapping:
            return mapping[key], key
    return None, None


def _is_false(value):
    """Success 可能是 bool 或字符串（"false"/"0"）。"""
    if value is False:
        return True
    return isinstance(value, str) and value.strip().lower() in ("false", "0")


def _describe(mapping):
    """只描述键名与类型（不写值），用于 error.log 结构诊断。"""
    if not isinstance(mapping, dict):
        return "非对象(%s)" % type(mapping).__name__
    parts = ["%s:%s" % (k, type(v).__name__) for k, v in mapping.items()]
    txt = ", ".join(parts)
    return txt[:300] + ("…" if len(txt) > 300 else "")


def _server_ids(body):
    """Code / Message / RequestId 的一句话摘要（不含任何凭证）。"""
    if not isinstance(body, dict):
        return ""
    parts = []
    for name in ("Code", "Message", "RequestId", "HttpStatusCode"):
        value, _key = _pick(body, name)
        if value is None or value == "":
            continue
        parts.append("%s=%s" % (name, " ".join(str(value).split())[:80]))
    return "；".join(parts)


def _log_parse_failure(code, body, reason):
    """把脱敏后的响应结构写进 error.log：只记键名/类型/长度。

    绝不写入 AccessKey、Secret、Authorization 或任何请求头；响应正文
    只记类型与长度，不记内容。"""
    try:
        path = os.path.join(data_dir(), "error.log")
        try:
            if os.path.getsize(path) > _LOG_MAX:
                os.replace(path, path + ".1")
        except OSError:
            pass
        lines = ["[%s] qwen Token Plan 解析失败：%s（HTTP %s）"
                 % (time.strftime("%Y-%m-%d %H:%M:%S"), reason, code)]
        lines.append("  顶层类型：%s；顶层键：%s"
                     % (type(body).__name__, _describe(body)))
        if isinstance(body, dict):
            ids = _server_ids(body)
            if ids:
                lines.append("  服务端标识：%s" % ids)
            data, data_key = _pick(body, "Data")
            lines.append("  Data 键名：%s；类型：%s"
                         % (data_key or "缺失", type(data).__name__))
            if isinstance(data, dict):
                lines.append("  Data 下键：%s" % _describe(data))
                items, items_key = _pick(data, "Items")
                lines.append("  Items 键名：%s；类型：%s"
                             % (items_key or "缺失", type(items).__name__))
                if isinstance(items, list):
                    lines.append("  Items 长度：%d" % len(items))
                    if items and isinstance(items[0], dict):
                        lines.append("  item[0] 键：%s" % _describe(items[0]))
        else:
            lines.append("  响应长度：%d" % len(str(body)))
        with open(path, "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    except Exception:
        pass


def _structure_error(reason, code, body):
    """记录结构诊断，并返回带 Code/Message/RequestId 的可读错误。"""
    _log_parse_failure(code, body, reason)
    ids = _server_ids(body)
    txt = "响应结构异常（%s%s）" % (reason, "；" + ids if ids else "")
    return txt[:120]


def fetch_token_plan(qcfg, now=None):
    """查询 Token Plan 席位与剩余 Credits（cfg dict 进、result dict 出）。

    结果形状与其他 provider 对齐：ok/error/windows；另带 plans：
    [{"seat_type", "label", "total_seats", "assigned_seats",
      "credits", "remaining", "pct", "reset"}]，reset 为毫秒时间戳。"""
    result = {"ok": False, "level": "", "windows": [], "plans": [],
              "error": ""}
    ak = str(qcfg.get("access_key_id") or "").strip()
    sk = str(qcfg.get("access_key_secret") or "").strip()
    if is_placeholder(ak) or is_placeholder(sk):
        result["error"] = "未配置 AccessKey ID / Secret"
        return result

    now = now or datetime.datetime.now(datetime.timezone.utc)
    headers = {
        "host": ENDPOINT.split("://", 1)[1],
        "x-acs-action": ACTION,
        "x-acs-version": API_VERSION,
        "x-acs-date": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "x-acs-content-sha256": EMPTY_SHA256,
        "x-acs-signature-nonce": uuid.uuid4().hex,
        "User-Agent": "usage-widget/" + APP_VERSION,
    }
    # User-Agent 不参与 ACS3 签名，但需要随请求发出
    sign_headers = {k: v for k, v in headers.items() if k != "User-Agent"}
    auth, _signed = sign_request("GET", STATS_PATH, "", sign_headers, ak, sk)
    headers["Authorization"] = auth

    code, body = http_json(ENDPOINT + STATS_PATH, headers=headers)
    if code == 0:
        result["error"] = str(body)
        return result
    if code == 401:
        result["error"] = "AccessKey 无效或已过期"
        return result
    if code == 403:
        result["error"] = "AccessKey 无 Token Plan 查询权限"
        return result
    if code != 200:
        # 阿里云网关对无效 AK 返回 404 + Code（实测 InvalidAccessKeyId.NotFound），
        # 按 Code 给出可读原因，不要把它当成「接口不存在」
        err_code = ""
        if isinstance(body, dict):
            err_code = str(body.get("Code") or "").lower()
        if "invalidaccesskeyid" in err_code:
            result["error"] = "AccessKey ID 无效"
            return result
        if "signaturedoesnotmatch" in err_code:
            result["error"] = "AccessKey Secret 错误（签名不匹配）"
            return result
        if "forbidden" in err_code or "nopermission" in err_code:
            result["error"] = "AccessKey 无 Token Plan 查询权限"
            return result
        msg = _error_message(body)
        result["error"] = "HTTP %s %s" % (code, msg or "查询失败")
        return result

    # 传输层兜底：个别网关会在 JSON 前带 BOM 或返回二次编码的字符串，
    # 先尝试还原为对象；仍不是对象时按结构异常处理并记录结构。
    if isinstance(body, str):
        try:
            body = json.loads(body.lstrip("\ufeff").strip())
        except Exception:
            pass
    if not isinstance(body, dict):
        result["error"] = _structure_error("响应不是 JSON 对象", code, body)
        return result
    success, _key = _pick(body, "Success")
    if _is_false(success):
        msg = _error_message(body)
        result["error"] = msg or "账号未开通 Token Plan"
        return result
    data, data_key = _pick(body, "Data")
    if isinstance(data, str):
        try:
            data = json.loads(data.lstrip("\ufeff").strip())
        except Exception:
            pass
    if not isinstance(data, dict):
        if data is None and data_key:
            reason = "Data 为 null"
        elif not data_key:
            reason = "缺少 Data"
        else:
            reason = "Data 类型为 %s" % type(data).__name__
        result["error"] = _structure_error(reason, code, body)
        return result
    items, items_key = _pick(data, "Items")
    if items is None:
        result["error"] = _structure_error(
            "Items 为 null" if items_key else "缺少 Items", code, body)
        return result
    if not isinstance(items, list):
        result["error"] = _structure_error(
            "Items 类型为 %s" % type(items).__name__, code, body)
        return result

    for item in items:
        if not isinstance(item, dict):
            continue
        credits = _num(_pick(item, "SeatCredits")[0])
        remaining = _num(_pick(item, "SeatRemainingCredits")[0])
        if credits is None and remaining is None:
            continue
        seat_type = str(_pick(item, "SeatType")[0] or "").strip()
        result["plans"].append({
            "seat_type": seat_type,
            "label": SEAT_LABELS.get(seat_type, seat_type or "Token Plan"),
            "total_seats": _int(_pick(item, "TotalSeats")[0]),
            "assigned_seats": _int(_pick(item, "AssignedSeats")[0]),
            "credits": credits,
            "remaining": remaining,
            "pct": _used_pct(credits, remaining),
            "reset": _int(_pick(item, "SeatRefreshTime")[0]) or None,
        })
    if not result["plans"]:
        _log_parse_failure(code, body, "Items 中没有可用的 Credits 字段")
        ids = _server_ids(body)
        result["error"] = ("未找到 Token Plan 订阅（账号可能未开通）"
                           + ("；" + ids if ids else ""))[:120]
        return result
    result["ok"] = True
    return result


def credits_text(plan, stale=False):
    """席位额度的一行说明：剩余 a / b Credits（· 席位 x/y）（· 非实时）。"""
    remaining = plan.get("remaining")
    credits = plan.get("credits")

    def fmt(v):
        return "—" if v is None else ("%.2f" % v).rstrip("0").rstrip(".")

    txt = "剩余 %s / %s Credits" % (fmt(remaining), fmt(credits))
    total = plan.get("total_seats")
    if total:
        txt += " · 席位 %d/%d" % (plan.get("assigned_seats") or 0, total)
    if stale:
        txt += " · 非实时"
    return txt
