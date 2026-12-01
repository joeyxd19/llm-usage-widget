# -*- coding: utf-8 -*-
"""core/providers_qwen.py 离线契约测试（unittest，可被 pytest 兼容运行）。

接口口径来自官方文档：
https://docs.agent.bailian.aliyun.com/zh/api/token-plan/get-subscription-stats
（GET /tokenplan/subscription/stats，AccessKey ACS3-HMAC-SHA256 签名）。

契约锚定：
- CanonicalRequest 的字段顺序、空 body 哈希、SignedHeaders 排序
- 官方返回结构解析（SeatCredits / SeatRemainingCredits / 席位 / 刷新时间）
- 额度为 0、字段缺失、Success=false、401/403、非 dict、空 Items 等错误路径
- 未配置 AccessKey 时不发请求
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(_ROOT / "src"))

from core import providers_qwen as qw   # noqa: E402

AK = "LTAI-test-access-key"
SK = "test-access-key-secret"


def make_cfg(**overrides):
    cfg = {"enabled": True, "access_key_id": AK, "access_key_secret": SK}
    cfg.update(overrides)
    return cfg


SAMPLE = {
    "Success": True,
    "Data": {
        "SubscriptionStartTime": 1788328800000,
        "SubscriptionEndTime": 1790920800000,
        "Items": [{
            "SeatType": "standard",
            "SeatRefreshTime": 1790920800000,
            "TotalSeats": 2,
            "AssignedSeats": 1,
            "SeatCredits": 100,
            "SeatRemainingCredits": 40,
        }],
    },
}

SIGN_HEADERS = {
    "host": "modelstudio.cn-beijing.aliyuncs.com",
    "x-acs-action": "GetSubscriptionStats",
    "x-acs-version": "2026-02-10",
    "x-acs-date": "2026-01-01T12:00:00Z",
    "x-acs-content-sha256": qw.EMPTY_SHA256,
    "x-acs-signature-nonce": "nonce-123",
}


class TestSignature(unittest.TestCase):

    def test_canonical_request_matches_official_shape(self):
        cr, signed = qw.build_canonical_request(
            "GET", "/tokenplan/subscription/stats", "", SIGN_HEADERS)
        self.assertEqual(
            signed,
            "host;x-acs-action;x-acs-content-sha256;x-acs-date;"
            "x-acs-signature-nonce;x-acs-version")
        self.assertEqual(cr, (
            "GET\n"
            "/tokenplan/subscription/stats\n"
            "\n"
            "host:modelstudio.cn-beijing.aliyuncs.com\n"
            "x-acs-action:GetSubscriptionStats\n"
            "x-acs-content-sha256:" + qw.EMPTY_SHA256 + "\n"
            "x-acs-date:2026-01-01T12:00:00Z\n"
            "x-acs-signature-nonce:nonce-123\n"
            "x-acs-version:2026-02-10\n"
            "\n"
            "host;x-acs-action;x-acs-content-sha256;x-acs-date;"
            "x-acs-signature-nonce;x-acs-version\n"
            + qw.EMPTY_SHA256))

    def test_authorization_value_stable(self):
        auth, _ = qw.sign_request(
            "GET", "/tokenplan/subscription/stats", "", SIGN_HEADERS, "AKID",
            "SECRET")
        self.assertEqual(auth, (
            "ACS3-HMAC-SHA256 Credential=AKID,"
            "SignedHeaders=host;x-acs-action;x-acs-content-sha256;"
            "x-acs-date;x-acs-signature-nonce;x-acs-version,"
            "Signature=66247c73a8ed52e32df17a402786975c7e8cc6d2f331908bfb91e"
            "573ac30fcc5"))

    def test_headers_lowercased_sorted_and_trimmed(self):
        headers = {"X-Acs-Action": " GetSubscriptionStats ",
                   "Host": "example.com"}
        cr, signed = qw.build_canonical_request("get", "/x", "", headers)
        self.assertEqual(signed, "host;x-acs-action")
        self.assertTrue(cr.startswith("GET\n/x\n\nhost:example.com\n"
                                      "x-acs-action:GetSubscriptionStats\n"))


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

    def test_success_single_seat(self):
        with mock.patch.object(qw, "http_json",
                               return_value=(200, SAMPLE)) as call:
            r = qw.fetch_token_plan(make_cfg())
        self.assertTrue(r["ok"])
        self.assertEqual(r["error"], "")
        self.assertEqual(len(r["plans"]), 1)
        p = r["plans"][0]
        self.assertEqual(p["seat_type"], "standard")
        self.assertEqual(p["label"], "标准席位")
        self.assertEqual(p["total_seats"], 2)
        self.assertEqual(p["assigned_seats"], 1)
        self.assertEqual(p["credits"], 100.0)
        self.assertEqual(p["remaining"], 40.0)
        self.assertEqual(p["pct"], 60.0)
        self.assertEqual(p["reset"], 1790920800000)
        # 请求确实带上了签名与公共头
        headers = call.call_args.kwargs["headers"]
        self.assertTrue(headers["Authorization"].startswith(
            "ACS3-HMAC-SHA256 Credential=" + AK))
        self.assertEqual(headers["x-acs-action"], "GetSubscriptionStats")
        self.assertEqual(headers["x-acs-version"], "2026-02-10")

    def test_multiple_seat_types(self):
        body = {"Success": True, "Data": {"Items": [
            {"SeatType": "standard", "SeatCredits": 100,
             "SeatRemainingCredits": 0, "SeatRefreshTime": 1},
            {"SeatType": "pro", "SeatCredits": 250000,
             "SeatRemainingCredits": 200000, "TotalSeats": 1,
             "AssignedSeats": 1},
        ]}}
        with mock.patch.object(qw, "http_json", return_value=(200, body)):
            r = qw.fetch_token_plan(make_cfg())
        self.assertTrue(r["ok"])
        self.assertEqual([p["label"] for p in r["plans"]],
                         ["标准席位", "高级席位"])
        self.assertEqual(r["plans"][0]["pct"], 100.0)
        self.assertEqual(r["plans"][1]["pct"], 20.0)

    def test_zero_credits_has_no_percent(self):
        body = {"Success": True, "Data": {"Items": [
            {"SeatType": "standard", "SeatCredits": 0,
             "SeatRemainingCredits": 0}]}}
        with mock.patch.object(qw, "http_json", return_value=(200, body)):
            r = qw.fetch_token_plan(make_cfg())
        self.assertTrue(r["ok"])
        self.assertIsNone(r["plans"][0]["pct"])

    def test_numeric_strings_accepted(self):
        body = {"Success": True, "Data": {"Items": [
            {"SeatType": "max", "SeatCredits": "250000",
             "SeatRemainingCredits": "125000.5"}]}}
        with mock.patch.object(qw, "http_json", return_value=(200, body)):
            r = qw.fetch_token_plan(make_cfg())
        self.assertEqual(r["plans"][0]["credits"], 250000.0)
        self.assertAlmostEqual(r["plans"][0]["pct"], 50.0, places=3)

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

    def test_http_401(self):
        with mock.patch.object(qw, "http_json",
                               return_value=(401, {"Code": "InvalidAccessKeyId"})):
            r = qw.fetch_token_plan(make_cfg())
        self.assertFalse(r["ok"])
        self.assertIn("AccessKey 无效", r["error"])

    def test_http_403(self):
        with mock.patch.object(qw, "http_json", return_value=(403, {})):
            r = qw.fetch_token_plan(make_cfg())
        self.assertIn("无 Token Plan 查询权限", r["error"])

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

    def test_success_false_uses_message(self):
        with mock.patch.object(qw, "http_json", return_value=(200, {
                "Success": False, "Code": "NoSubscription",
                "Message": "账号未开通 Token Plan"})):
            r = qw.fetch_token_plan(make_cfg())
        self.assertFalse(r["ok"])
        self.assertEqual(r["error"], "账号未开通 Token Plan")

    def test_camel_case_keys_accepted(self):
        """字段大小写与官方 PascalCase 不一致时机械兼容（只改大小写）。"""
        body = {"success": True, "data": {"items": [{
            "seatType": "standard", "seatCredits": 100,
            "seatRemainingCredits": 40, "seatRefreshTime": 1790920800000,
            "totalSeats": 2, "assignedSeats": 1}]}}
        with mock.patch.object(qw, "http_json", return_value=(200, body)):
            r = qw.fetch_token_plan(make_cfg())
        self.assertTrue(r["ok"])
        p = r["plans"][0]
        self.assertEqual(p["remaining"], 40.0)
        self.assertEqual(p["pct"], 60.0)
        self.assertEqual(p["reset"], 1790920800000)

    def test_bom_json_string_recovered(self):
        with mock.patch.object(qw, "http_json", return_value=(
                200, "\ufeff" + json.dumps(SAMPLE))):
            r = qw.fetch_token_plan(make_cfg())
        self.assertTrue(r["ok"])

    def test_non_dict_body_logs_shape(self):
        with mock.patch.object(qw, "http_json",
                               return_value=(200, "<html>oops</html>")):
            r = qw.fetch_token_plan(make_cfg())
        self.assertIn("响应结构异常", r["error"])
        self.assertIn("响应不是 JSON 对象", r["error"])
        with open(self.log_path, encoding="utf-8") as f:
            log = f.read()
        self.assertIn("顶层类型：str", log)
        # 不记录正文内容，只记长度
        self.assertIn("响应长度", log)
        self.assertNotIn("oops", log)

    def test_missing_data_reports_ids_and_logs(self):
        body = {"Success": True, "Code": "200", "Message": "successful",
                "RequestId": "REQ-123"}
        with mock.patch.object(qw, "http_json", return_value=(200, body)):
            r = qw.fetch_token_plan(make_cfg())
        self.assertIn("响应结构异常", r["error"])
        self.assertIn("缺少 Data", r["error"])
        self.assertIn("RequestId=REQ-123", r["error"])
        with open(self.log_path, encoding="utf-8") as f:
            log = f.read()
        self.assertIn("顶层键", log)
        self.assertIn("Data 键名：缺失", log)
        self.assertIn("RequestId=REQ-123", log)

    def test_data_null(self):
        body = {"Success": True, "Code": "200", "RequestId": "REQ-9",
                "Data": None}
        with mock.patch.object(qw, "http_json", return_value=(200, body)):
            r = qw.fetch_token_plan(make_cfg())
        self.assertIn("Data 为 null", r["error"])
        self.assertIn("RequestId=REQ-9", r["error"])
        with open(self.log_path, encoding="utf-8") as f:
            log = f.read()
        self.assertIn("类型：NoneType", log)

    def test_items_null(self):
        body = {"Success": True, "Data": {"Items": None}}
        with mock.patch.object(qw, "http_json", return_value=(200, body)):
            r = qw.fetch_token_plan(make_cfg())
        self.assertIn("Items 为 null", r["error"])
        with open(self.log_path, encoding="utf-8") as f:
            self.assertIn("Items 键名：Items；类型：NoneType", f.read())

    def test_log_never_contains_credentials(self):
        body = {"Success": True, "Data": {}}
        with mock.patch.object(qw, "http_json", return_value=(200, body)):
            qw.fetch_token_plan(make_cfg())
        with open(self.log_path, encoding="utf-8") as f:
            log = f.read()
        self.assertNotIn(AK, log)
        self.assertNotIn(SK, log)
        self.assertNotIn("Authorization", log)

    def test_empty_items(self):
        with mock.patch.object(qw, "http_json", return_value=(
                200, {"Success": True, "Data": {"Items": []}})):
            r = qw.fetch_token_plan(make_cfg())
        self.assertFalse(r["ok"])
        self.assertIn("未找到 Token Plan 订阅", r["error"])

    def test_network_error(self):
        with mock.patch.object(qw, "http_json",
                               return_value=(0, "网络错误: 连接超时")):
            r = qw.fetch_token_plan(make_cfg())
        self.assertFalse(r["ok"])
        self.assertIn("连接超时", r["error"])


class TestCreditsText(unittest.TestCase):

    def test_full_text(self):
        self.assertEqual(qw.credits_text({
            "remaining": 40.0, "credits": 100.0,
            "assigned_seats": 1, "total_seats": 2}),
            "剩余 40 / 100 Credits · 席位 1/2")

    def test_stale_and_unknown(self):
        self.assertEqual(qw.credits_text({"remaining": None,
                                          "credits": 100.0}, stale=True),
                         "剩余 — / 100 Credits · 非实时")


if __name__ == "__main__":
    unittest.main()
