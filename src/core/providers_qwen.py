# -*- coding: utf-8 -*-
"""阿里云百炼「千问 Token Plan」个人额度查询（控制台网关通道）。

链路（均为实测结论，非官方文档口径）：
1. ACS3-HMAC-SHA256 签名调用
   POST https://modelstudio.cn-beijing.aliyuncs.com/modelstudio/cli/generateAccessToken
   （action GenerateCLIAccessToken、version 2026-02-10、空 body），
   响应顶层取 `cliAccessToken`；
2. 以 `Authorization: Bearer <cliAccessToken>` 调用控制台网关
   https://bailian-cs.console.aliyun.com/cli/api.json?action=BroadScopeAspnGateway
   &product=sfm_bailian&api=zeldaHttp.apikeyMgr./tokenplan/personal/api/v2/usage，
   form 为 params=<JSON>&region=cn-beijing；
3. 网关响应里取 per1MonthPercentage（已用比例 0..1）与
   per1MonthResetTime（epoch 毫秒）。

`switchUserType` 官方 CLI 源码固定写 3（控制台登录态）；AK/SK 换 token
的身份上下文不同，实测个人主账号取 0 才能通过，3 会被
`BailianGateway.Team.NotAuthorised` 拒绝。0 没有任何官方定义或文档依据，
是本项目实测值；这里先发 0，失败再退回 3（留给控制台登录态场景）。
子账号凭证会被 Team 鉴权拒绝：错误文案直说「当前凭证不是订阅所属主账号」。

`hasQuotaData` 服务端不返回，本地按「存在任意 per*Percentage」推导。
"""

import datetime
import hashlib
import hmac
import json
import os
import re
import time
import urllib.parse
import uuid

from .config import APP_VERSION, data_dir, is_placeholder
from .http_client import http_json

MODELSTUDIO_ENDPOINT = "https://modelstudio.cn-beijing.aliyuncs.com"
TOKEN_PATH = "/modelstudio/cli/generateAccessToken"
TOKEN_ACTION = "GenerateCLIAccessToken"
API_VERSION = "2026-02-10"

GATEWAY_ENDPOINT = "https://bailian-cs.console.aliyun.com/cli/api.json"
GATEWAY_ACTION = "BroadScopeAspnGateway"
GATEWAY_PRODUCT = "sfm_bailian"
REGION = "cn-beijing"
USAGE_API = "zeldaHttp.apikeyMgr./tokenplan/personal/api/v2/usage"
# 个人身份实测值；官方 CLI 只用 3（见模块 docstring）
SWITCH_USER_TYPE = (0, 3)

EMPTY_SHA256 = ("e3b0c44298fc1c149afbf4c8996fb924"
                "27ae41e4649b934ca495991b7852b855")

# 网关响应里的额度窗口字段：per<N><Hour|Day|Week|Month>Percentage
_PERCENT_RE = re.compile(r"^per\d+(Hour|Day|Week|Month)Percentage$")

# 解析失败时写 error.log 的结构摘要上限（超过则轮转为 .1）
_LOG_MAX = 1024 * 1024


def _encode(value):
    """RFC3986 编码：仅 A-Za-z0-9-_.~ 不编码，空格为 %20。"""
    return urllib.parse.quote(str(value), safe="-_.~")


def build_canonical_request(method, path, query, headers):
    """按阿里云 ACS3 规范拼 CanonicalRequest（用于自测与签名）。

    headers 只应包含参与签名的头（host + 全部 x-acs-* + content-type），
    Authorization 不参与签名；header 名转小写、值去首尾空白后按名升序。"""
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


def _pick(mapping, name):
    """按字段名取值，容忍首字母小写/全小写的大小写差异。

    网关返回既有 PascalCase 也有 camelCase；这里只做机械的大小写兼容，
    不改变字段语义。返回 (值, 命中的键名)；未命中为 (None, None)。"""
    if not isinstance(mapping, dict):
        return None, None
    for key in (name, name[:1].lower() + name[1:], name.lower()):
        if key in mapping:
            return mapping[key], key
    return None, None


def _error_message(body):
    """从错误响应里取一句可读原因（Code/Message 或 errorCode/errorMsg）。"""
    if isinstance(body, dict):
        for key in ("Message", "message", "errorMsg", "ErrorMessage"):
            msg = str(body.get(key) or "").strip()
            if msg:
                return msg[:100]
        for key in ("Code", "code", "errorCode", "ErrorCode"):
            code = str(body.get(key) or "").strip()
            if code:
                return code[:100]
    elif isinstance(body, str) and body.strip():
        return body.strip()[:100]
    return ""


def _is_false(value):
    """success 可能是 bool 或字符串（"false"/"0"）。"""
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
    """Code / Message / RequestId / errorCode 的一句话摘要（不含任何凭证）。"""
    if not isinstance(body, dict):
        return ""
    parts = []
    for name in ("Code", "Message", "RequestId", "HttpStatusCode",
                 "errorCode", "errorMsg"):
        value, _key = _pick(body, name)
        if value is None or value == "":
            continue
        parts.append("%s=%s" % (name, " ".join(str(value).split())[:80]))
    return "；".join(parts)


def _log_parse_failure(code, body, reason):
    """把脱敏后的响应结构写进 error.log：只记键名/类型/长度。

    绝不写入 AccessKey、Secret、cliAccessToken、Authorization 或任何
    请求头；响应正文只记类型与长度，不记内容。"""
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
            data, data_key = _pick(body, "data")
            lines.append("  data 键名：%s；类型：%s"
                         % (data_key or "缺失", type(data).__name__))
            if isinstance(data, dict):
                lines.append("  data 下键：%s" % _describe(data))
        else:
            lines.append("  响应长度：%d" % len(str(body)))
        with open(path, "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    except Exception:
        pass


def _structure_error(reason, code, body):
    """记录结构诊断，并返回带服务端标识的可读错误。"""
    _log_parse_failure(code, body, reason)
    ids = _server_ids(body)
    txt = "响应结构异常（%s%s）" % (reason, "；" + ids if ids else "")
    return txt[:120]


def _ak_errors(code, body):
    """AK/SK 换取 token 阶段的常见错误 → 可读文案；无命中返回 ""。"""
    err_code = ""
    if isinstance(body, dict):
        err_code = str(body.get("Code") or body.get("code") or "").lower()
    if code == 401:
        return "AccessKey 无效或已过期"
    if "invalidaccesskeyid" in err_code:
        return "AccessKey ID 无效"
    if "signaturedoesnotmatch" in err_code:
        return "AccessKey Secret 错误（签名不匹配）"
    if code == 403 or "nopermission" in err_code or "forbidden" in err_code:
        return ("当前 AccessKey 无 GenerateCLIAccessToken 权限"
                "（需要 modelstudio:GenerateCLIAccessToken）")
    return ""


def mint_cli_token(ak, sk, now):
    """ACS3 签名换取 cliAccessToken。返回 (token, error)。"""
    headers = {
        "host": MODELSTUDIO_ENDPOINT.split("://", 1)[1],
        "content-type": "application/json",
        "x-acs-action": TOKEN_ACTION,
        "x-acs-version": API_VERSION,
        "x-acs-date": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "x-acs-content-sha256": EMPTY_SHA256,
        "x-acs-signature-nonce": uuid.uuid4().hex,
        "User-Agent": "usage-widget/" + APP_VERSION,
    }
    # User-Agent 不参与 ACS3 签名，但需要随请求发出
    sign_headers = {k: v for k, v in headers.items() if k != "User-Agent"}
    auth, _signed = sign_request("POST", TOKEN_PATH, "", sign_headers, ak, sk)
    headers["Authorization"] = auth
    headers["Accept"] = "application/json"

    code, body = http_json(MODELSTUDIO_ENDPOINT + TOKEN_PATH,
                          headers=headers, data=b"")
    if code == 0:
        return "", str(body)
    msg = _ak_errors(code, body)
    if msg:
        return "", msg
    if code != 200:
        return "", "HTTP %s %s" % (code, _error_message(body) or "换取 token 失败")
    if not isinstance(body, dict):
        return "", _structure_error("换取 token 的响应不是 JSON 对象", code, body)
    token = str(body.get("cliAccessToken") or "").strip()
    if not token:
        return "", _structure_error("响应中缺少 cliAccessToken", code, body)
    return token, ""


def _gateway_call(token, switch_user_type):
    """调用控制台网关的个人 usage API，返回 (code, body)。"""
    params = json.dumps({
        "Api": USAGE_API,
        "V": "1.0",
        "Data": {"cornerstoneParam": {
            "protocol": "V2",
            "console": "ONE_CONSOLE",
            "productCode": "p_efm",
            # 0 是实测值（官方 CLI 只有 3）；见模块 docstring
            "switchUserType": switch_user_type,
            "consoleSite": "BAILIAN_ALIYUN",
        }},
    }, ensure_ascii=False, separators=(",", ":"))
    form = urllib.parse.urlencode({"params": params, "region": REGION})
    url = "%s?action=%s&product=%s&api=%s" % (
        GATEWAY_ENDPOINT, GATEWAY_ACTION, GATEWAY_PRODUCT,
        _encode(USAGE_API))
    headers = {
        "Accept": "*/*",
        "Content-Type": "application/x-www-form-urlencoded",
        "Authorization": "Bearer " + token,
    }
    return http_json(url, headers=headers, data=form.encode("utf-8"))


def _find_usage(node, depth=0):
    """递归找第一个带 per*Percentage 的对象（网关层级无文档保证）。"""
    if depth > 8:
        return None
    if isinstance(node, dict):
        if any(_PERCENT_RE.match(str(k)) for k in node):
            return node
        for value in node.values():
            found = _find_usage(value, depth + 1)
            if found is not None:
                return found
    elif isinstance(node, list):
        for value in node:
            found = _find_usage(value, depth + 1)
            if found is not None:
                return found
    return None


def _gateway_error(body, code):
    """网关失败响应 → 可读错误；不是失败返回 ""。

    `data.success=false` 时按 errorCode 分型；Team.NotAuthorised 是子账号
    被团队鉴权拒绝，直接说明「不是订阅所属主账号」。"""
    data, _key = _pick(body, "data")
    if not isinstance(data, dict):
        return ""
    success, _sk = _pick(data, "success")
    if not _is_false(success):
        return ""
    err_code, _ek = _pick(data, "errorCode")
    err_code = str(err_code or "").strip()
    err_msg, _mk = _pick(data, "errorMsg")
    err_msg = str(err_msg or "").strip()
    if "team.notauthorised" in err_code.lower():
        return "当前凭证不是订阅所属主账号，子账号无法读取"
    detail = err_code or err_msg or "网关拒绝请求"
    if err_code and err_msg:
        detail = "%s（%s）" % (err_code, err_msg)
    return ("网关返回错误：%s" % detail)[:120]


def fetch_token_plan(qcfg, now=None):
    """查询个人 Token Plan 本月已用比例（cfg dict 进、result dict 出）。

    结果形状与其他 provider 对齐：ok/error/windows；另带 plans：
    [{"seat_type", "label", "pct", "reset"}]，pct 为 0..100 的已用百分比，
    reset 为毫秒时间戳；同时把 pct/reset/has_quota 平铺在顶层。"""
    result = {"ok": False, "level": "", "windows": [], "plans": [],
              "pct": None, "reset": None, "has_quota": False, "error": ""}
    ak = str(qcfg.get("access_key_id") or "").strip()
    sk = str(qcfg.get("access_key_secret") or "").strip()
    if is_placeholder(ak) or is_placeholder(sk):
        result["error"] = "未配置 AccessKey ID / Secret"
        return result

    now = now or datetime.datetime.now(datetime.timezone.utc)
    token, err = mint_cli_token(ak, sk, now)
    if err:
        result["error"] = err
        return result

    body = None
    code = 0
    entry = None
    gateway_error = ""
    for user_type in SWITCH_USER_TYPE:
        code, body = _gateway_call(token, user_type)
        if code == 0:
            result["error"] = str(body)
            return result
        entry = _find_usage(body)
        if entry is not None:
            break
        gateway_error = _gateway_error(body, code) or gateway_error
        # 只有网关业务拒绝才值得换 switchUserType；HTTP/结构错误直接停
        if not gateway_error:
            break

    if entry is None:
        if gateway_error:
            result["error"] = gateway_error
            return result
        if code != 200:
            result["error"] = "HTTP %s %s" % (
                code, _error_message(body) or "查询失败")
            return result
        result["error"] = _structure_error(
            "未找到 per*Percentage 字段", code, body)
        return result

    pct_raw = _num(_pick(entry, "per1MonthPercentage")[0])
    reset = _int(_pick(entry, "per1MonthResetTime")[0])
    has_quota = any(_PERCENT_RE.match(str(k)) and _num(v) is not None
                    for k, v in entry.items())
    if pct_raw is None:
        # 月度字段缺失但存在其他窗口时，退回第一个可用百分比
        for key in sorted(entry):
            if _PERCENT_RE.match(str(key)):
                pct_raw = _num(entry.get(key))
                if pct_raw is not None:
                    break
    if pct_raw is None:
        result["error"] = _structure_error(
            "缺少 per1MonthPercentage", code, body)
        return result

    pct = max(0.0, min(100.0, pct_raw * 100.0))
    result["pct"] = pct
    result["reset"] = reset or None
    result["has_quota"] = has_quota
    result["plans"] = [{
        "seat_type": "personal",
        "label": "本月额度",
        "pct": pct,
        "reset": reset or None,
    }]
    result["ok"] = True
    return result


def fmt_pct(pct):
    """百分比文案：0.41% / 12.5% / 100%（最多两位小数，去尾零）。

    大于 0 但不足 0.01% 时显示「<0.01%」，避免真实用量被四舍五入成 0%。"""
    if pct is None:
        return "—"
    value = float(pct)
    if 0 < value < 0.01:
        return "<0.01%"
    txt = ("%.2f" % value).rstrip("0").rstrip(".")
    return txt + "%"


def plan_text(plan, stale=False):
    """本月额度的一行说明：本月已用 0.41%，12 月 31 日重置（· 非实时）。

    只显示百分比与重置日期，不显示 credits 绝对值（用户明确不需要）。"""
    txt = "本月已用 %s" % fmt_pct(plan.get("pct"))
    reset = plan.get("reset")
    if reset:
        try:
            dt = datetime.datetime.fromtimestamp(float(reset) / 1000.0)
            txt += "，%d 月 %d 日重置" % (dt.month, dt.day)
        except (OSError, OverflowError, ValueError, TypeError):
            pass
    if stale:
        txt += " · 非实时"
    return txt
