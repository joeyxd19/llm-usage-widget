# -*- coding: utf-8 -*-
"""core/providers_qwen.py 离线契约测试（unittest，可被 pytest 兼容运行）。

链路为实测结论（见模块 docstring）：
ACS3 签名 → GenerateCLIAccessToken → BroadScopeAspnGateway 调
tokenplan/personal/api/v2/usage → 解析 per1MonthPercentage /
per1MonthResetTime；hasQuotaData 由本地推导。

契约锚定：
- 两步请求的 URL / 方法 / 头（ACS3 签名、Bearer cliAccessToken、form 体）
- 网关嵌套层级不固定时的递归查找
- switchUserType 先 0 后 3 的退路与 Team.NotAuthorised 错误分型
- 百分比换算、重置时间、has_quota 推导
- 各类错误路径与 error.log 脱敏
"""

import datetime
import json
import os
import sys
import tempfile
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(_ROOT / "src"))

from core import providers_qwen as qw   # noqa: E402

AK = "LTAI-test-access-key"
SK = "test-access-key-secret"
TOKEN = "cli-token-for-test"

SIGN_HEADERS = {
    "host": "modelstudio.cn-beijing.aliyuncs.com",
    "content-type": "application/json",
    "x-acs-action": "GenerateCLIAccessToken",
    "x-acs-version": "2026-02-10",
    "x-acs-date": "2026-01-01T12:00:00Z",
    "x-acs-content-sha256": qw.EMPTY_SHA256,
    "x-acs-signature-nonce": "nonce-123",
}


def make_cfg(**overrides):
    cfg = {"enabled": True, "access_key_id": AK, "access_key_secret": SK}
    cfg.update(overrides)
    return cfg


def usage_body(pct=0.0040870247, reset=1798646400000):
    """网关成功响应：额度字段嵌在若干层 DataV2 里（与实测一致）。"""
    return {"data": {"success": True, "DataV2": {"data": {"data": {
        "per1MonthPercentage": pct,
        "per1MonthResetTime": reset,
    }}}}}


def token_body():
    return {"cliAccessToken": TOKEN}


class TestSignature(unittest.TestCase):

    def test_canonical_request_matches_official_shape(self):
        cr, signed = qw.build_canonical_request(
            "POST", "/modelstudio/cli/generateAccessToken", "", SIGN_HEADERS)
        self.assertEqual(signed, (
            "content-type;host;x-acs-action;x-acs-content-sha256;"
            "x-acs-date;x-acs-signature-nonce;x-acs-version"))
        self.assertTrue(cr.startswith(
            "POST\n/modelstudio/cli/generateAccessToken\n\n"
            "content-type:application/json\n"
            "host:modelstudio.cn-beijing.aliyuncs.com\n"))
        self.assertTrue(cr.endswith(qw.EMPTY_SHA256))

    def test_authorization_value_stable(self):
        auth, _ = qw.sign_request(
            "POST", "/modelstudio/cli/generateAccessToken", "", SIGN_HEADERS,
            "AKID", "SECRET")
        self.assertTrue(auth.startswith(
            "ACS3-HMAC-SHA256 Credential=AKID,SignedHeaders="))
        self.assertIn("Signature=", auth)

    def test_headers_lowercased_sorted_and_trimmed(self):
        headers = {"X-Acs-Action": " GenerateCLIAccessToken ",
                   "Host": "example.com"}
        cr, signed = qw.build_canonical_request("post", "/x", "", headers)
        self.assertEqual(signed, "host;x-acs-action")
        self.assertTrue(cr.startswith("POST\n/x\n\nhost:example.com\n"
                                      "x-acs-action:GenerateCLIAccessToken\n"))


class TestFetchTokenPlan(unittest.TestCase):

    def setUp(self):
        # 解析失败会写 error.log：指到临时目录，避免污染源码目录
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        patcher = mock.patch.object(qw, "data_dir",
                                    return_value=self._tmp.name)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.log_path = os.path.join(self._tmp.name, "error.log")

    def test_success_monthly_percentage(self):
        with mock.patch.object(qw, "http_json", side_effect=[
                (200, token_body()), (200, usage_body())]) as call:
            r = qw.fetch_token_plan(make_cfg())
        self.assertTrue(r["ok"])
        self.assertEqual(r["error"], "")
        self.assertAlmostEqual(r["pct"], 0.40870247, places=6)
        self.assertEqual(r["reset"], 1798646400000)
        self.assertTrue(r["has_quota"])
        self.assertEqual(r["plans"][0]["label"], "本月额度")
        self.assertEqual(r["plans"][0]["pct"], r["pct"])
        self.assertEqual(len(call.call_args_list), 2)

        token_call, usage_call = call.call_args_list
        self.assertEqual(
            token_call.args[0],
            "https://modelstudio.cn-beijing.aliyuncs.com"
            "/modelstudio/cli/generateAccessToken")
        self.assertEqual(token_call.kwargs["data"], b"")
        tok_headers = token_call.kwargs["headers"]
        self.assertTrue(tok_headers["Authorization"].startswith(
            "ACS3-HMAC-SHA256 Credential=" + AK))
        self.assertEqual(tok_headers["x-acs-action"], "GenerateCLIAccessToken")
        self.assertEqual(tok_headers["x-acs-version"], "2026-02-10")

        url = usage_call.args[0]
        self.assertTrue(url.startswith(
            "https://bailian-cs.console.aliyun.com/cli/api.json?"))
        self.assertIn("action=BroadScopeAspnGateway", url)
        self.assertIn("product=sfm_bailian", url)
        self.assertIn("api=zeldaHttp.apikeyMgr.", url)
        use_headers = usage_call.kwargs["headers"]
        self.assertEqual(use_headers["Authorization"], "Bearer " + TOKEN)
        self.assertEqual(use_headers["Content-Type"],
                         "application/x-www-form-urlencoded")
        form = usage_call.kwargs["data"].decode("utf-8")
        self.assertIn("params=", form)
        self.assertIn("region=cn-beijing", form)
        params = json.loads(urllib.parse.parse_qs(form)["params"][0])
        self.assertEqual(params["Api"], qw.USAGE_API)
        self.assertEqual(
            params["Data"]["cornerstoneParam"]["switchUserType"], 0)

    def test_usage_nested_in_list_found(self):
        body = {"data": {"success": True, "list": [
            {"x": 1}, {"per1MonthPercentage": "0.25"}]}}
        with mock.patch.object(qw, "http_json", side_effect=[
                (200, token_body()), (200, body)]):
            r = qw.fetch_token_plan(make_cfg())
        self.assertTrue(r["ok"])
        self.assertAlmostEqual(r["pct"], 25.0)

    def test_has_quota_false_when_no_percent_field(self):
        body = {"data": {"success": True, "per1MonthResetTime": 1798646400000}}
        with mock.patch.object(qw, "http_json", side_effect=[
                (200, token_body()), (200, body)]):
            r = qw.fetch_token_plan(make_cfg())
        self.assertFalse(r["ok"])
        self.assertIn("响应结构异常", r["error"])

    def test_team_not_authorised_message(self):
        body = {"data": {"success": False,
                         "errorCode": "BailianGateway.Team.NotAuthorised",
                         "errorMsg": "not authorised"}}
        with mock.patch.object(qw, "http_json", side_effect=[
                (200, token_body()), (200, body), (200, body)]):
            r = qw.fetch_token_plan(make_cfg())
        self.assertFalse(r["ok"])
        self.assertEqual(r["error"],
                         "当前凭证不是订阅所属主账号，子账号无法读取")
        self.assertNotIn("响应结构异常", r["error"])

    def test_switch_user_type_fallback_to_3(self):
        """switchUserType=0 被拒时按顺序退回 3，拿到数据即成功。"""
        denied = {"data": {"success": False,
                           "errorCode": "BailianGateway.Team.NotAuthorised"}}
        with mock.patch.object(qw, "http_json", side_effect=[
                (200, token_body()), (200, denied), (200, usage_body())]) as c:
            r = qw.fetch_token_plan(make_cfg())
        self.assertTrue(r["ok"])
        self.assertEqual(c.call_count, 3)
        form = c.call_args_list[2].kwargs["data"].decode("utf-8")
        params = json.loads(urllib.parse.parse_qs(form)["params"][0])
        self.assertEqual(
            params["Data"]["cornerstoneParam"]["switchUserType"], 3)

    def test_other_gateway_error_reports_code(self):
        body = {"data": {"success": False, "errorCode": "Something.Bad",
                         "errorMsg": "boom"}}
        # 业务错误会按 switchUserType 顺序各试一次（0 → 3）
        with mock.patch.object(qw, "http_json", side_effect=[
                (200, token_body()), (200, body), (200, body)]):
            r = qw.fetch_token_plan(make_cfg())
        self.assertFalse(r["ok"])
        self.assertIn("Something.Bad", r["error"])
        self.assertIn("boom", r["error"])

    def test_missing_keys_does_not_request(self):
        with mock.patch.object(qw, "http_json") as call:
            r = qw.fetch_token_plan(make_cfg(access_key_id="",
                                             access_key_secret=""))
        self.assertFalse(r["ok"])
        self.assertIn("未配置 AccessKey", r["error"])
        call.assert_not_called()

    def test_placeholder_not_requested(self):
        with mock.patch.object(qw, "http_json") as call:
            r = qw.fetch_token_plan(
                make_cfg(access_key_id="在这里填阿里云AccessKeyID"))
        self.assertFalse(r["ok"])
        call.assert_not_called()

    def test_token_no_permission(self):
        with mock.patch.object(qw, "http_json", return_value=(
                403, {"Code": "NoPermission",
                      "Message": "no permission"})):
            r = qw.fetch_token_plan(make_cfg())
        self.assertFalse(r["ok"])
        self.assertIn("GenerateCLIAccessToken", r["error"])

    def test_invalid_access_key_returns_404_with_code(self):
        """实测阿里云对无效 AK 返回 404 + InvalidAccessKeyId.NotFound。"""
        with mock.patch.object(qw, "http_json", return_value=(404, {
                "Code": "InvalidAccessKeyId.NotFound",
                "Message": "Specified access key is not found."})):
            r = qw.fetch_token_plan(make_cfg())
        self.assertFalse(r["ok"])
        self.assertEqual(r["error"], "AccessKey ID 无效")

    def test_signature_mismatch_code(self):
        with mock.patch.object(qw, "http_json", return_value=(400, {
                "Code": "SignatureDoesNotMatch"})):
            r = qw.fetch_token_plan(make_cfg())
        self.assertEqual(r["error"], "AccessKey Secret 错误（签名不匹配）")

    def test_missing_cli_token_logs_shape(self):
        with mock.patch.object(qw, "http_json", return_value=(
                200, {"Code": "200", "Message": "ok"})):
            r = qw.fetch_token_plan(make_cfg())
        self.assertIn("缺少 cliAccessToken", r["error"])
        with open(self.log_path, encoding="utf-8") as f:
            log = f.read()
        self.assertIn("顶层键", log)

    def test_no_percent_field_logs_shape(self):
        with mock.patch.object(qw, "http_json", side_effect=[
                (200, token_body()),
                (200, {"data": {"success": True, "foo": 1}})]):
            r = qw.fetch_token_plan(make_cfg())
        self.assertIn("响应结构异常", r["error"])
        self.assertIn("未找到 per*Percentage 字段", r["error"])
        with open(self.log_path, encoding="utf-8") as f:
            log = f.read()
        self.assertIn("data 键名", log)

    def test_network_error(self):
        with mock.patch.object(qw, "http_json",
                               return_value=(0, "网络错误: 连接超时")):
            r = qw.fetch_token_plan(make_cfg())
        self.assertFalse(r["ok"])
        self.assertIn("连接超时", r["error"])

    def test_log_never_contains_credentials(self):
        with mock.patch.object(qw, "http_json", side_effect=[
                (200, token_body()),
                (200, {"data": {"success": True}})]):
            qw.fetch_token_plan(make_cfg())
        with open(self.log_path, encoding="utf-8") as f:
            log = f.read()
        self.assertNotIn(AK, log)
        self.assertNotIn(SK, log)
        self.assertNotIn(TOKEN, log)
        self.assertNotIn("Authorization", log)

    def test_pct_clamped(self):
        with mock.patch.object(qw, "http_json", side_effect=[
                (200, token_body()), (200, usage_body(pct=1.5))]):
            r = qw.fetch_token_plan(make_cfg())
        self.assertEqual(r["pct"], 100.0)


class TestPlanText(unittest.TestCase):

    def _reset_text(self, ts):
        dt = datetime.datetime.fromtimestamp(ts / 1000.0)
        return "%d 月 %d 日重置" % (dt.month, dt.day)

    def test_full_text(self):
        ts = 1798646400000
        self.assertEqual(
            qw.plan_text({"pct": 0.4087, "reset": ts}),
            "本月已用 0.41%，" + self._reset_text(ts))

    def test_stale_suffix(self):
        txt = qw.plan_text({"pct": 12.5, "reset": None}, stale=True)
        self.assertEqual(txt, "本月已用 12.5% · 非实时")

    def test_missing_pct(self):
        self.assertEqual(qw.plan_text({"pct": None}),
                         "本月已用 —")

    def test_percent_formatting(self):
        self.assertEqual(qw.fmt_pct(100.0), "100%")
        self.assertEqual(qw.fmt_pct(0.4087), "0.41%")
        self.assertEqual(qw.fmt_pct(12.50), "12.5%")
        self.assertEqual(qw.fmt_pct(0.004), "<0.01%")


if __name__ == "__main__":
    unittest.main()
