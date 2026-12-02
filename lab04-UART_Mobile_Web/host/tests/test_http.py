# -*- coding: utf-8 -*-
"""HTTP 接口契约测试（规格第 5 节）。"""

from __future__ import annotations

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import FakeSerial, Harness, env_line, gateway, serial_win  # noqa: E402


class HTTPContractTests(unittest.TestCase):
    def test_state_json_contract(self):
        fake = FakeSerial(chunks=[env_line(3, "2026-12-01 14:41:08", 26.5, 55.0)])
        harness = Harness.with_fake(fake, read_timeout=0.02)
        self.addCleanup(harness.stop)
        harness.start()

        state = harness.wait_for(lambda s: s["sample"] is not None)
        for key in ("server_now", "serial", "status", "sample", "history", "sync", "build"):
            self.assertIn(key, state, f"/api/state 缺少字段 {key}")
        for key in ("open", "port", "baud", "last_rx_age_s"):
            self.assertIn(key, state["serial"])
        for key in ("code", "fresh", "stale", "sensor_ok", "reason", "last_env_age_s"):
            self.assertIn(key, state["status"])
        for key in ("seq", "device_time", "temp", "humi", "recv_time", "recv_epoch"):
            self.assertIn(key, state["sample"])
        for key in ("pending", "id", "last"):
            self.assertIn(key, state["sync"])
        if state["history"]:
            for key in ("seq", "temp", "humi", "device_time", "recv_epoch"):
                self.assertIn(key, state["history"][0])
        # JSON 可被标准解析器解析，且数字是数字
        json.loads(json.dumps(state))
        self.assertIsInstance(state["serial"]["baud"], int)
        self.assertIsInstance(state["status"]["fresh"], bool)
        self.assertIsNotNone(state["server_now"])

    def test_post_sync_503_when_serial_disconnected(self):
        def factory():
            raise serial_win.SerialException("FAKE：没有设备")

        service = gateway.GatewayService(
            serial_factory=factory, reconnect_interval=5.0
        )
        harness = Harness(service)
        self.addCleanup(harness.stop)
        harness.start()

        state = harness.get_json()
        self.assertFalse(state["serial"]["open"])
        self.assertEqual(state["status"]["code"], "DISCONNECTED")

        code, payload = harness.post_json("/api/sync")
        self.assertEqual(code, 503, "串口未连接时 POST /api/sync 必须 503")
        self.assertFalse(payload.get("accepted"))
        self.assertEqual(payload.get("reason"), "serial disconnected")

    def test_root_page_self_contained(self):
        fake = FakeSerial(chunks=[env_line(1, "2026-12-01 14:40:02", 26.5, 55.0)])
        harness = Harness.with_fake(fake, read_timeout=0.02)
        self.addCleanup(harness.stop)
        harness.start()
        harness.wait_for(lambda s: s["sample"] is not None)

        code, headers, body = harness.request("/")
        self.assertEqual(code, 200)
        self.assertIn("text/html", headers.get("Content-Type", ""))
        page = body.decode("utf-8")

        # 参考效果图版式与文案（深色单列、ENV/STATION 页头、大字温湿度、双曲线、信息行、大按钮）
        for keyword in (
            "background",
            "#05070d",
            "viewport",
            "ENV / STATION",
            "STM32 · DHT11",
            "LOCAL ENVIRONMENT TELEMETRY",
            "感知此刻的环境",
            "温度与湿度，来自开发板的实时测量。",
            "实时连接 · 每秒刷新",
            "环境温度",
            "TEMPERATURE",
            "相对湿度",
            "HUMIDITY",
            "环境趋势",
            "180 SAMPLES",
            "温度 °C",
            "湿度 %RH",
            "各曲线独立量程",
            "电脑收到数据的时间",
            "采集序号",
            "传感器状态",
            "数据时效",
            "使用上位机时间校准开发板",
            "SERIAL TO WEB · LOCAL NETWORK · 115200 BPS",
            "服务不可用",
            "校时",
            "SIMULATE",
            "badge",
            "svg",
            "180",
        ):
            self.assertIn(keyword, page, f"页面缺少关键字：{keyword}")

        # 页面元素 id 契约（JS 依赖，改版后仍必须存在）
        for element_id in (
            "offlineBanner",
            "offlineSince",
            "simBanner",
            "statusBadge",
            "statusText",
            "statusReason",
            "tempValue",
            "tempMin",
            "tempMax",
            "tempSpark",
            "humiValue",
            "humiMin",
            "humiMax",
            "humiSpark",
            "trendChart",
            "recvTime",
            "seqValue",
            "sensorState",
            "dataAge",
            "deviceTime",
            "sampleCount",
            "syncBtn",
            "syncMsg",
        ):
            self.assertIn(f'id="{element_id}"', page, f"页面缺少元素 id：{element_id}")

        # 不引用外网 CDN / 外部资源（手机在热点里也能打开）
        lowered = page.lower()
        self.assertNotIn("cdn.", lowered)
        self.assertNotIn("https://", lowered)
        self.assertNotIn("<script src=", lowered)

    def test_unknown_route_404_and_favicon(self):
        fake = FakeSerial()
        harness = Harness.with_fake(fake, read_timeout=0.02, reconnect_interval=5.0)
        self.addCleanup(harness.stop)
        harness.start()

        code, _headers, _body = harness.request("/no-such-page")
        self.assertEqual(code, 404)
        code, _headers, _body = harness.request("/favicon.ico")
        self.assertEqual(code, 204)

    def test_state_is_memory_only_and_stable_across_requests(self):
        fake = FakeSerial(chunks=[env_line(5, "2026-12-01 14:40:02", 26.5, 55.0)])
        harness = Harness.with_fake(fake, read_timeout=0.02)
        self.addCleanup(harness.stop)
        harness.start()
        harness.wait_for(lambda s: s["sample"] is not None)

        written_before = bytes(fake.written)
        first = harness.get_json()
        second = harness.get_json()
        self.assertEqual(first["sample"]["seq"], second["sample"]["seq"])
        self.assertEqual(first["sample"]["temp"], second["sample"]["temp"])
        self.assertEqual(first["history"], second["history"])
        # HTTP 请求只能读内存缓存：不应新增任何串口写入（0xFF 只来自连接/校时逻辑）
        self.assertEqual(bytes(fake.written), written_before)


if __name__ == "__main__":
    unittest.main()
