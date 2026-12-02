# -*- coding: utf-8 -*-
"""上位机核心行为测试（规格第 7 节 1~6 条）。

每个用例都启动真实 HTTP 服务（127.0.0.1 + 临时端口，不占用 8765），
通过 HTTP 接口验证；结束时关闭服务器与全部线程，不残留进程。
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
import unittest
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import (  # noqa: E402
    FakeSerial,
    Harness,
    env_line,
    gateway,
    serial_win,
    sim_board,
)


class NormalAndStaleTests(unittest.TestCase):
    def test_normal_env_state_ok(self):
        """1. 正常 ENV → /api/state 有数据、status=OK。"""
        fake = FakeSerial(
            chunks=[
                env_line(1, "2026-12-01 14:40:02", 26.5, 55.0)
                + env_line(2, "2026-12-01 14:40:04", 26.4, 55.2)
            ]
        )
        harness = Harness.with_fake(fake, read_timeout=0.02)
        self.addCleanup(harness.stop)
        harness.start()

        state = harness.wait_for(
            lambda s: s["status"]["code"] == "OK" and s["sample"] is not None,
            message="等待 status=OK",
        )
        self.assertEqual(state["status"]["code"], "OK")
        self.assertTrue(state["status"]["fresh"])
        self.assertFalse(state["status"]["stale"])
        self.assertTrue(state["status"]["sensor_ok"])
        self.assertEqual(state["status"]["reason"], "")
        self.assertEqual(state["sample"]["seq"], 2)
        self.assertAlmostEqual(state["sample"]["temp"], 26.4, places=3)
        self.assertAlmostEqual(state["sample"]["humi"], 55.2, places=3)
        self.assertEqual(state["sample"]["device_time"], "2026-12-01 14:40:04")
        self.assertIsNotNone(re.match(r"^\d{2}:\d{2}:\d{2}$", state["sample"]["recv_time"]))
        self.assertEqual(len(state["history"]), 2)
        self.assertEqual(state["history"][-1]["seq"], 2)
        self.assertTrue(state["serial"]["open"])
        self.assertEqual(state["serial"]["port"], "FAKE")
        self.assertEqual(state["serial"]["baud"], 115200)
        self.assertIsNotNone(state["server_now"])

        code, headers, body = harness.request("/")
        self.assertEqual(code, 200)
        self.assertIn("text/html", headers.get("Content-Type", ""))
        page = body.decode("utf-8")
        for keyword in (
            "NetEnv",
            "感知此刻的环境",
            "环境趋势",
            "服务不可用",
            "校时",
            "viewport",
            "SIMULATE",
            "svg",
        ):
            self.assertIn(keyword, page, f"页面缺少关键字：{keyword}")

    def test_stale_after_8s_keeps_old_sample(self):
        """2. 停止 ENV 8 s → STALE，sample 仍保留旧值，HTTP 仍 200。"""
        fake = FakeSerial(chunks=[env_line(7, "2026-12-01 14:40:02", 26.5, 55.0)])
        harness = Harness.with_fake(fake, read_timeout=0.02)
        self.addCleanup(harness.stop)
        harness.start()

        first = harness.wait_for(
            lambda s: s["status"]["code"] == "OK", message="等待首次 OK"
        )
        self.assertEqual(first["sample"]["seq"], 7)

        # 默认 7 s 阈值：等待状态自然变 STALE（不在测试里改阈值，验证真实行为）
        stale = harness.wait_for(
            lambda s: s["status"]["code"] == "STALE",
            timeout=12.0,
            message="等待 7 s 过期",
        )
        self.assertEqual(stale["status"]["code"], "STALE")
        self.assertFalse(stale["status"]["fresh"])
        self.assertTrue(stale["status"]["stale"])
        self.assertGreaterEqual(stale["status"]["last_env_age_s"], 7.0)
        # 最后一次有效读数仍然保留
        self.assertEqual(stale["sample"]["seq"], 7)
        self.assertAlmostEqual(stale["sample"]["temp"], 26.5, places=3)
        self.assertAlmostEqual(stale["sample"]["humi"], 55.0, places=3)
        self.assertEqual(stale["sample"]["device_time"], "2026-12-01 14:40:02")
        code, _headers, _body = harness.request("/api/state")
        self.assertEqual(code, 200)


class DisconnectTests(unittest.TestCase):
    def test_disconnect_then_http_still_200(self):
        """3. 串口断开 → DISCONNECTED，网页接口仍 200 且保留最后样本。"""
        fake = FakeSerial(chunks=[env_line(1, "2026-12-01 14:40:02", 26.5, 55.0)])
        calls = {"n": 0}

        def factory():
            calls["n"] += 1
            if calls["n"] == 1:
                return fake
            raise serial_win.SerialException("FAKE：设备未插（等待重连）")

        harness = Harness.with_fake(
            fake, factory=factory, read_timeout=0.02, reconnect_interval=0.1
        )
        self.addCleanup(harness.stop)
        harness.start()

        harness.wait_for(lambda s: s["sample"] is not None, message="等待首个样本")
        fake.raise_after_empty = True  # 下一次空读抛异常 → 模拟拔出

        state = harness.wait_for(
            lambda s: s["status"]["code"] == "DISCONNECTED" and not s["serial"]["open"],
            timeout=6.0,
            message="等待 DISCONNECTED",
        )
        self.assertEqual(state["status"]["code"], "DISCONNECTED")
        self.assertFalse(state["serial"]["open"])
        self.assertTrue(state["status"]["reason"])
        self.assertEqual(state["sample"]["seq"], 1)
        self.assertAlmostEqual(state["sample"]["temp"], 26.5, places=3)
        self.assertEqual(state["history"][0]["seq"], 1)

        code, _headers, body = harness.request("/api/state")
        self.assertEqual(code, 200)
        payload = json.loads(body.decode("utf-8"))
        self.assertEqual(payload["status"]["code"], "DISCONNECTED")
        # 断开后 POST /api/sync 必须是 503，不能是 202
        code, payload = harness.post_json("/api/sync")
        self.assertEqual(code, 503)
        self.assertFalse(payload.get("accepted"))


class SyncTests(unittest.TestCase):
    def test_sync_returns_202_then_time_ok_and_time_err(self):
        """4. POST /api/sync 返回 202；模拟板 TIME,OK → ok=true；TIME,ERR → ok=false。"""
        board = sim_board.VirtualBoard(period=0.15)
        harness = Harness.with_board(board, read_timeout=0.02)
        self.addCleanup(harness.stop)
        harness.start()

        harness.wait_for(
            lambda s: s["status"]["code"] == "OK", message="等待虚拟板 ENV"
        )

        code, payload = harness.post_json("/api/sync")
        self.assertEqual(code, 202, "HTTP 202 只表示排队受理")
        self.assertTrue(payload.get("accepted"))
        sync_id = payload.get("id")
        self.assertIsInstance(sync_id, int)

        state = harness.wait_for(
            lambda s: (s["sync"]["last"] or {}).get("id") == sync_id
            and not s["sync"]["pending"],
            timeout=10.0,
            message="等待 TIME,OK 结果",
        )
        last = state["sync"]["last"]
        self.assertTrue(last["ok"], f"模拟板应答 TIME,OK 时失败：{last}")
        self.assertEqual(last["reason"], "")
        self.assertIsNotNone(
            re.match(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$", last["device_time"])
        )
        self.assertEqual(board.sync_ok_count, 1)

        # 模拟板改为拒绝校时（TIME,ERR）：页面必须显示失败
        board.set_sync_reject(True, "bad_time")
        code, payload = harness.post_json("/api/sync")
        self.assertEqual(code, 202)
        reject_id = payload["id"]
        state = harness.wait_for(
            lambda s: (s["sync"]["last"] or {}).get("id") == reject_id
            and not s["sync"]["pending"],
            timeout=10.0,
            message="等待 TIME,ERR 结果",
        )
        last = state["sync"]["last"]
        self.assertFalse(last["ok"])
        self.assertIn("TIME,ERR", last["reason"])
        self.assertIn("bad_time", last["reason"])
        self.assertEqual(board.sync_ok_count, 1, "拒绝时不能再计入成功")
        self.assertEqual(board.sync_err_count, 1)

    def test_sync_no_response_is_failure_not_success(self):
        """任何一步超时都必须显示失败，绝不能把 202 当成成功。"""
        fake = FakeSerial()  # 永不回 ACK,RESYNC / TIME
        service = gateway.GatewayService(
            serial_factory=lambda: fake,
            read_timeout=0.01,
            probe_timeout=0.03,
            probe_retries=2,
            sync_timeout=0.1,
            reconnect_interval=0.2,
        )
        harness = Harness(service)
        self.addCleanup(harness.stop)
        harness.start()

        harness.wait_for(lambda s: s["serial"]["open"], message="等待串口打开")
        code, payload = harness.post_json("/api/sync")
        self.assertEqual(code, 202)
        self.assertTrue(payload.get("accepted"))
        sync_id = payload["id"]

        state = harness.wait_for(
            lambda s: (s["sync"]["last"] or {}).get("id") == sync_id
            and not s["sync"]["pending"],
            timeout=6.0,
            message="等待校时失败结果",
        )
        last = state["sync"]["last"]
        self.assertFalse(last["ok"], "没有 ACK,RESYNC 时必须判失败")
        self.assertTrue(last["reason"], "失败必须带原因")
        self.assertTrue(
            ("ACK,RESYNC" in last["reason"])
            or ("无响应" in last["reason"])
            or ("探测" in last["reason"]),
            last["reason"],
        )

    def test_probe_retry_and_misalignment_recovery(self):
        """5. 0xFF 探测重试 + 1~6 字节错位后都能重新同步并校时成功。"""
        board = sim_board.VirtualBoard(period=0.2)
        port = sim_board.SimulatedSerialPort(board, timeout=0.02)
        service = gateway.GatewayService(
            serial_factory=lambda: port,
            simulate=True,
            read_timeout=0.02,
            probe_timeout=0.08,
            probe_retries=5,
            sync_timeout=1.0,
            reconnect_interval=0.2,
        )
        harness = Harness(service, board=board)
        self.addCleanup(harness.stop)
        harness.start()
        harness.wait_for(lambda s: s["status"]["code"] == "OK", message="等待 ENV")

        for injected in range(1, 7):
            # 直接向开发板 RX 注入 1~6 字节“被打断的半帧”
            port.write(bytes([0x01] * injected))
            probes_before = board.probe_count
            code, payload = harness.post_json("/api/sync")
            self.assertEqual(code, 202)
            sync_id = payload["id"]
            state = harness.wait_for(
                lambda s, want=sync_id: (s["sync"]["last"] or {}).get("id") == want
                and not s["sync"]["pending"],
                timeout=8.0,
                message=f"注入 {injected} 字节错位后等待校时结果",
            )
            self.assertTrue(
                state["sync"]["last"]["ok"],
                f"注入 {injected} 字节错位后应重同步成功：{state['sync']['last']}",
            )
            # 至少：第一次探测被半帧静默吞掉 + 第二次探测成功
            self.assertGreaterEqual(
                board.probe_count - probes_before,
                2,
                f"注入 {injected} 字节时没有触发探测重试",
            )

        # 明确验证“应答被丢弃 → 重试探测”：丢弃前 2 次 ACK,RESYNC
        board.set_drop_resync_replies(2)
        probes_before = board.probe_count
        code, payload = harness.post_json("/api/sync")
        self.assertEqual(code, 202)
        state = harness.wait_for(
            lambda s: (s["sync"]["last"] or {}).get("id") == payload["id"]
            and not s["sync"]["pending"],
            timeout=8.0,
            message="等待探测重试后的校时结果",
        )
        self.assertTrue(state["sync"]["last"]["ok"])
        self.assertGreaterEqual(
            board.probe_count - probes_before, 3, "0xFF 探测应重试到收到 ACK,RESYNC"
        )


class HistoryAndRestartTests(unittest.TestCase):
    def test_history_cap_180_and_no_persistence_after_restart(self):
        """6. history 上限 180；新建服务（模拟重启）后 history 为空。"""
        lines = b"".join(
            env_line(i, f"2026-12-01 14:40:{i % 60:02d}", 26.0, 55.0)
            for i in range(1, 201)
        )
        fake = FakeSerial(chunks=[lines])
        first = Harness.with_fake(fake, read_timeout=0.02)
        self.addCleanup(first.stop)
        first.start()

        state = first.wait_for(
            lambda s: s["sample"] is not None and s["sample"]["seq"] == 200,
            timeout=10.0,
            message="等待 200 条 ENV 解析完",
        )
        self.assertEqual(len(state["history"]), 180, "history 必须是最近 180 条")
        self.assertEqual(state["history"][0]["seq"], 21)
        self.assertEqual(state["history"][-1]["seq"], 200)
        self.assertEqual(state["sample"]["seq"], 200)

        # 模拟进程重启：关闭旧服务，新服务用全新的空串口，不落盘 → history 为空
        first.stop()
        second = Harness.with_fake(FakeSerial(), read_timeout=0.02, reconnect_interval=0.1)
        self.addCleanup(second.stop)
        second.start()
        second.wait_for(lambda s: s["serial"]["open"], message="等待新服务串口打开")
        fresh = second.get_json()
        self.assertEqual(fresh["history"], [])
        self.assertIsNone(fresh["sample"])
        self.assertEqual(fresh["status"]["code"], "STALE")


class SensorErrTests(unittest.TestCase):
    def test_sensor_err_status_keeps_last_sample(self):
        """ERR,SENSOR 不刷新最后有效时间：最近一次是错误时显示 SENSOR_ERR。"""
        board = sim_board.VirtualBoard(period=0.12, sensor_fail_after=1)
        harness = Harness.with_board(board, read_timeout=0.02)
        self.addCleanup(harness.stop)
        harness.start()

        state = harness.wait_for(
            lambda s: s["status"]["code"] == "SENSOR_ERR",
            timeout=8.0,
            message="等待 ERR,SENSOR",
        )
        self.assertFalse(state["status"]["sensor_ok"])
        self.assertTrue(state["status"]["reason"])
        self.assertIsNotNone(state["sample"], "传感器异常时仍保留最后一次有效读数")
        self.assertEqual(state["sample"]["seq"], 1)
        self.assertGreaterEqual(state["sample"]["temp"], 0.0)
        self.assertLessEqual(state["sample"]["temp"], 50.0)
        self.assertGreaterEqual(state["sample"]["humi"], 20.0)
        self.assertLessEqual(state["sample"]["humi"], 90.0)


if __name__ == "__main__":
    unittest.main()
