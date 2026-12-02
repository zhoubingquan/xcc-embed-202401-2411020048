# -*- coding: utf-8 -*-
"""虚拟开发板协议状态机测试（对应规格 7.5 的 0xFF 重同步 / 7 字节帧部分）。"""

from __future__ import annotations

import os
import re
import sys
import time
import unittest
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import gateway, sim_board  # noqa: E402


class SyncFrameTests(unittest.TestCase):
    def test_frame_layout_and_checksum(self):
        moment = datetime(2026, 12, 1, 14, 41, 10)
        frame = gateway.frame_from_datetime(moment)
        self.assertEqual(len(frame), 7)
        self.assertEqual(list(frame[:6]), [26, 12, 1, 14, 41, 10])
        self.assertEqual(frame[6], sum(frame[:6]) & 0xFF)
        self.assertIsNone(sim_board.validate_sync_frame(frame))

    def test_invalid_field_reasons(self):
        self.assertEqual(
            sim_board.validate_sync_frame(sim_board.make_sync_frame(2026, 13, 1, 10, 0, 0)),
            "bad_date",
        )
        self.assertEqual(
            sim_board.validate_sync_frame(sim_board.make_sync_frame(2026, 2, 29, 10, 0, 0)),
            "bad_date",
        )
        self.assertEqual(
            sim_board.validate_sync_frame(sim_board.make_sync_frame(2026, 1, 1, 24, 0, 0)),
            "bad_time",
        )
        self.assertEqual(
            sim_board.validate_sync_frame(bytes([26, 1, 1, 23, 0, 0, 0])), "bad_checksum"
        )
        self.assertEqual(sim_board.validate_sync_frame(b"\x01\x02"), "bad_length")


class VirtualBoardProtocolTests(unittest.TestCase):
    def make_board(self, **kwargs) -> sim_board.VirtualBoard:
        board = sim_board.VirtualBoard(emit_boot=False, **kwargs)
        self.addCleanup(board.stop)
        return board

    def test_valid_frame_returns_time_ok_and_sets_clock(self):
        board = self.make_board()
        frame = gateway.frame_from_datetime(datetime(2026, 12, 1, 14, 41, 10))
        board.handle_bytes(frame)
        self.assertEqual(board.pop_output_lines(), ["TIME,OK,2026-12-01 14:41:10"])
        self.assertEqual(board.sync_ok_count, 1)
        self.assertEqual(
            board.device_time().strftime("%Y-%m-%d %H:%M:%S"), "2026-12-01 14:41:10"
        )

    def test_leap_year_2028_ok_but_2026_rejected(self):
        board = self.make_board()
        board.handle_bytes(sim_board.make_sync_frame(2028, 2, 29, 12, 0, 0))
        self.assertEqual(board.pop_output_lines(), ["TIME,OK,2028-02-29 12:00:00"])
        board.handle_bytes(sim_board.make_sync_frame(2026, 2, 29, 12, 0, 0))
        self.assertEqual(board.pop_output_lines(), ["TIME,ERR,bad_date"])

    def test_invalid_month_hour_checksum(self):
        board = self.make_board()
        board.handle_bytes(sim_board.make_sync_frame(2026, 13, 1, 10, 0, 0))
        self.assertEqual(board.pop_output_lines(), ["TIME,ERR,bad_date"])
        board.handle_bytes(sim_board.make_sync_frame(2026, 1, 1, 24, 0, 0))
        self.assertEqual(board.pop_output_lines(), ["TIME,ERR,bad_time"])
        bad = bytearray(gateway.frame_from_datetime(datetime(2026, 1, 1, 10, 0, 0)))
        bad[-1] ^= 0xFF
        board.handle_bytes(bytes(bad))
        self.assertEqual(board.pop_output_lines(), ["TIME,ERR,bad_checksum"])

    def test_probe_idle_returns_resync(self):
        board = self.make_board()
        board.handle_bytes(b"\xff")
        self.assertEqual(board.pop_output_lines(), ["ACK,RESYNC"])
        self.assertEqual(board.probe_count, 1)
        self.assertEqual(board.resync_replies, 1)

    def test_probe_midframe_clears_silently_then_recovers(self):
        board = self.make_board()
        board.handle_bytes(b"\x01\x02\x03")  # 模拟被打断的半帧
        board.handle_bytes(b"\xff")  # 组帧中途收到 0xFF：静默清空
        self.assertEqual(board.pop_output_lines(), [])
        self.assertEqual(board.resync_replies, 0)
        # 清空后重新收到完整帧，应能正常校时（重同步成功）
        board.handle_bytes(gateway.frame_from_datetime(datetime(2026, 12, 1, 9, 8, 7)))
        self.assertEqual(board.pop_output_lines(), ["TIME,OK,2026-12-01 09:08:07"])

    def test_misalignment_1_to_6_bytes_recovery(self):
        board = self.make_board()
        moment = datetime(2026, 12, 1, 14, 41, 10)
        for injected in range(1, 7):
            board.handle_bytes(bytes([0x01] * injected))  # 1~6 字节错位
            board.handle_bytes(b"\xff")  # 探测清空（静默，不回复）
            self.assertEqual(
                board.pop_output_lines(), [], f"错位 {injected} 字节时探测应静默"
            )
            board.handle_bytes(gateway.frame_from_datetime(moment))
            self.assertEqual(
                board.pop_output_lines(),
                ["TIME,OK,2026-12-01 14:41:10"],
                f"错位 {injected} 字节后应能重新同步并校时成功",
            )

    def test_probe_retry_when_resync_reply_dropped(self):
        board = self.make_board()
        board.set_drop_resync_replies(2)  # 前两次 0xFF 不应答，迫使上位机重试
        board.handle_bytes(b"\xff")
        board.handle_bytes(b"\xff")
        self.assertEqual(board.pop_output_lines(), [])
        board.handle_bytes(b"\xff")
        self.assertEqual(board.pop_output_lines(), ["ACK,RESYNC"])
        self.assertEqual(board.probe_count, 3)
        self.assertEqual(board.resync_replies, 1)

    def test_short_frame_waits_and_probe_clears(self):
        board = self.make_board()
        board.handle_bytes(b"\x01\x02\x03\x04\x05\x06")  # 只有 6 字节，板子继续等
        self.assertEqual(board.pop_output_lines(), [])
        board.handle_bytes(b"\xff")  # 探测清空（半帧 → 静默）
        self.assertEqual(board.pop_output_lines(), [])
        board.handle_bytes(gateway.frame_from_datetime(datetime(2026, 6, 1, 1, 2, 3)))
        self.assertEqual(board.pop_output_lines(), ["TIME,OK,2026-06-01 01:02:03"])

    def test_sync_reject_keeps_clock(self):
        board = self.make_board()
        board.set_sync_reject(True, "bad_time")
        board.handle_bytes(gateway.frame_from_datetime(datetime(2026, 12, 1, 14, 41, 10)))
        self.assertEqual(board.pop_output_lines(), ["TIME,ERR,bad_time"])
        self.assertEqual(board.sync_ok_count, 0)
        self.assertEqual(board.sync_err_count, 1)
        # 被拒绝时不能写入时钟（虚拟时钟不会正好落在目标时间上）
        self.assertNotEqual(
            board.device_time().strftime("%Y-%m-%d %H:%M:%S"), "2026-12-01 14:41:10"
        )

    def test_env_lines_and_boot_marker(self):
        board = sim_board.VirtualBoard(period=0.05, emit_boot=True)
        self.addCleanup(board.stop)
        board.start()
        deadline = time.monotonic() + 3.0
        lines: list[str] = []
        while time.monotonic() < deadline and len(lines) < 2:
            lines.extend(board.pop_output_lines())
            time.sleep(0.02)
        self.assertTrue(lines, "虚拟板应产生 ENV 行")
        self.assertTrue(lines[0].startswith("ACK,BOOT,"), lines[0])
        self.assertIn("SIMULATE", lines[0])
        env_lines = [line for line in lines if line.startswith("ENV,")]
        self.assertTrue(env_lines)
        pattern = re.compile(
            r"^ENV,(?P<seq>\d+),(?P<time>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),"
            r"(?P<temp>-?\d+\.\d),(?P<humi>\d+\.\d)$"
        )
        match = pattern.match(env_lines[0])
        self.assertIsNotNone(match, env_lines[0])
        self.assertEqual(int(match.group("seq")), 1)
        self.assertGreaterEqual(float(match.group("temp")), 0.0)
        self.assertLessEqual(float(match.group("temp")), 50.0)
        self.assertGreaterEqual(float(match.group("humi")), 20.0)
        self.assertLessEqual(float(match.group("humi")), 90.0)


if __name__ == "__main__":
    unittest.main()
