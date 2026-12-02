#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""虚拟开发板（仅 ``--simulate`` 无硬件演示 / 自动化测试使用）。

它严格按 ``docs/05-通信协议与联调规格.md`` 实现开发板一侧的行为，用来在没有
真实硬件时验证上位机：

- 上电发 ``ACK,BOOT,...``，之后每 ``period`` 秒发一条完整 ``ENV``；
- 校时帧处理：校验字段范围、闰年日期、``CK = 前 6 字节和 & 0xFF``；
  合法 → 写入虚拟软件时钟并回 ``TIME,OK,<新时间>``；
  非法 → 不改时钟，回 ``TIME,ERR,<bad_length|bad_date|bad_time|bad_checksum>``；
- ``0xFF`` 探测：空闲时回 ``ACK,RESYNC``；组帧中途收到 0xFF 则静默清空缓冲，
  上位机重试探测即可（与规格 3.2 完全一致）；
- 故障注入：传感器持续失败（``ERR,SENSOR``）、停止发 ``ENV``、拒绝校时、
  丢弃前 N 次 0xFF 应答等，用于验证过期 / 重试 / 失败路径。

重要：这里的温湿度是按确定性公式生成的**模拟硬件数据**，只用于无硬件演示，
不能替代真机验收。上位机页面会明确标注 SIMULATE。
"""

from __future__ import annotations

import calendar
import math
import threading
import time
from collections import deque
from datetime import datetime, timedelta

from serial_win import LineReaderMixin, SerialException

# 模拟板发送的 BOOT 固件名（带 SIMULATE 标记，便于一眼区分真机）
SIM_FIRMWARE = "NetEnv_Lab v1.0-SIMULATE"


def validate_sync_frame(frame: bytes) -> str | None:
    """校验 7 字节校时帧，合法返回 None，非法返回规格里的 reason 字符串。"""
    if len(frame) != 7:
        return "bad_length"
    year_byte, month, day, hour, minute, second, checksum = frame
    if checksum != (sum(frame[:6]) & 0xFF):
        return "bad_checksum"
    if not 1 <= month <= 12:
        return "bad_date"
    full_year = 2000 + year_byte
    days_in_month = calendar.monthrange(full_year, month)[1]
    if not 1 <= day <= days_in_month:
        return "bad_date"
    if not (0 <= hour <= 23 and 0 <= minute <= 59 and 0 <= second <= 59):
        return "bad_time"
    return None


def make_sync_frame(full_year: int, month: int, day: int, hour: int, minute: int, second: int) -> bytes:
    """按规格 3.1 打包 7 字节帧（供测试 / 手工验证使用）。"""
    values = [full_year - 2000, month, day, hour, minute, second]
    checksum = sum(values) & 0xFF
    return bytes(values + [checksum])


class VirtualBoard:
    """虚拟开发板：串口文本上行 + 校时二进制下行状态机。"""

    def __init__(
        self,
        *,
        period: float = 2.0,
        sensor_fail_after: int | None = None,
        stop_env_after: int | None = None,
        sync_reject: bool = False,
        sync_reject_reason: str = "bad_date",
        clock_offset_s: float = 0.0,
        emit_boot: bool = True,
    ):
        self.period = max(0.05, float(period))
        self.sensor_fail_after = sensor_fail_after
        self.stop_env_after = stop_env_after
        self.sync_reject = bool(sync_reject)
        self.sync_reject_reason = sync_reject_reason or "bad_date"
        self.emit_boot = bool(emit_boot)

        # 虚拟软件时钟：基准本地时间 + 单调时钟推进；校时成功时重设基准
        self._clock_dt = datetime.now().replace(microsecond=0) + timedelta(
            seconds=float(clock_offset_s)
        )
        self._clock_mono = time.monotonic()

        self._lock = threading.RLock()
        self._out_cv = threading.Condition(self._lock)
        self._out = bytearray()
        self._rx = bytearray()
        self._seq = 0
        self._fail_reason_index = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

        # 调试 / 测试可观测计数器
        self.probe_count = 0
        self.resync_replies = 0
        self.drop_resync_replies = 0
        self.frames_received = 0
        self.sync_ok_count = 0
        self.sync_err_count = 0
        self.last_time_ok = ""
        self.last_time_err = ""
        self.tx_lines: deque[str] = deque(maxlen=1000)

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------
    def start(self) -> "VirtualBoard":
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return self
            self._stop.clear()
            if self.emit_boot:
                self._emit(f"ACK,BOOT,{SIM_FIRMWARE},{self._format(self._now())}")
            self._thread = threading.Thread(
                target=self._run, name="netenv-sim-board", daemon=True
            )
            self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=2.0)
        self._thread = None

    # ------------------------------------------------------------------
    # 供 SimulatedSerialPort 使用：读 / 写
    # ------------------------------------------------------------------
    def handle_bytes(self, data: bytes) -> None:
        """上位机写入的字节（可能是 0xFF 探测，也可能是 7 字节校时帧）。"""
        with self._lock:
            for byte in bytes(data):
                self._feed_byte(byte)

    def read_bytes(self, size: int, timeout: float) -> bytes:
        deadline = time.monotonic() + max(0.0, timeout)
        with self._out_cv:
            while not self._out:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return b""
                self._out_cv.wait(min(remaining, 0.05))
            data = bytes(self._out[:size])
            del self._out[:size]
            return data

    def in_waiting(self) -> int:
        with self._lock:
            return len(self._out)

    def clear_output(self) -> None:
        with self._lock:
            self._out.clear()

    def pop_output_lines(self) -> list[str]:
        """测试用：取走当前全部完整行（只在没有真实端口读的情况下使用）。"""
        with self._lock:
            data = bytes(self._out)
            self._out.clear()
        lines = []
        for raw in data.split(b"\n"):
            text = raw.rstrip(b"\r").decode("utf-8", "replace").strip()
            if text:
                lines.append(text)
        return lines

    # ------------------------------------------------------------------
    # 协议状态机
    # ------------------------------------------------------------------
    def _feed_byte(self, byte: int) -> None:
        if byte == 0xFF:
            self.probe_count += 1
            if self._rx:
                # 组帧中途收到 0xFF：静默清空缓冲（规格 3.2）
                self._rx.clear()
                return
            if self.drop_resync_replies > 0:
                self.drop_resync_replies -= 1
                return
            self.resync_replies += 1
            self._emit("ACK,RESYNC")
            return

        self._rx.append(byte)
        if len(self._rx) >= 7:
            frame = bytes(self._rx[:7])
            del self._rx[:7]
            self._handle_frame(frame)

    def _handle_frame(self, frame: bytes) -> None:
        self.frames_received += 1
        if self.sync_reject:
            self.sync_err_count += 1
            self.last_time_err = self.sync_reject_reason
            self._emit(f"TIME,ERR,{self.sync_reject_reason}")
            return

        reason = validate_sync_frame(frame)
        if reason is not None:
            self.sync_err_count += 1
            self.last_time_err = reason
            self._emit(f"TIME,ERR,{reason}")
            return

        year_byte, month, day, hour, minute, second, _ = frame
        new_time = datetime(
            2000 + year_byte, month, day, hour, minute, second
        )
        self._clock_dt = new_time
        self._clock_mono = time.monotonic()
        self.sync_ok_count += 1
        self.last_time_ok = self._format(new_time)
        self._emit(f"TIME,OK,{self.last_time_ok}")

    # ------------------------------------------------------------------
    # 周期采样
    # ------------------------------------------------------------------
    def _run(self) -> None:
        next_at = time.monotonic()  # 上电立即采一次
        while not self._stop.is_set():
            now = time.monotonic()
            if now >= next_at:
                try:
                    self._emit_sample()
                except Exception:  # noqa: BLE001 - 虚拟板不允许拖垮线程
                    pass
                next_at += self.period
                if next_at < now:  # 落后太多就不要补发
                    next_at = now + self.period
            self._stop.wait(min(0.05, max(0.0, next_at - time.monotonic())))

    def _emit_sample(self) -> None:
        with self._lock:
            if (
                self.stop_env_after is not None
                and self._seq >= int(self.stop_env_after)
            ):
                return  # 停止发 ENV：验证上位机 STALE
            if (
                self.sensor_fail_after is not None
                and self._seq >= int(self.sensor_fail_after)
            ):
                reasons = ("no_response", "checksum")
                reason = reasons[self._fail_reason_index % len(reasons)]
                self._fail_reason_index += 1
                self._emit(
                    f"ERR,SENSOR,{self._format(self._now())},PC13,{reason}"
                )
                return

            self._seq += 1
            temp, humi = self._fake_reading(self._seq)
            self._emit(
                f"ENV,{self._seq},{self._format(self._now())},"
                f"{temp:.1f},{humi:.1f}"
            )

    @staticmethod
    def _fake_reading(seq: int) -> tuple[float, float]:
        """确定性模拟读数（无随机数；仅用于无硬件演示，页面会标注 SIMULATE）。"""
        temperature = 26.5 + 0.9 * math.sin(seq * 0.45)
        humidity = 55.0 + 3.0 * math.sin(seq * 0.22 + 0.8)
        temperature = min(50.0, max(0.0, temperature))
        humidity = min(90.0, max(20.0, humidity))
        return round(temperature, 1), round(humidity, 1)

    # ------------------------------------------------------------------
    # 工具
    # ------------------------------------------------------------------
    def _now(self) -> datetime:
        elapsed = time.monotonic() - self._clock_mono
        return (self._clock_dt + timedelta(seconds=elapsed)).replace(microsecond=0)

    @staticmethod
    def _format(moment: datetime) -> str:
        return moment.strftime("%Y-%m-%d %H:%M:%S")

    def _emit(self, line: str) -> None:
        with self._out_cv:
            self.tx_lines.append(line)
            self._out.extend(line.encode("ascii", "replace") + b"\r\n")
            # 没人读（模拟断线）时限制缓冲，避免无限增长
            if len(self._out) > 16384:
                keep = bytes(self._out[-8192:])
                index = keep.find(b"\n")
                if index >= 0:
                    keep = keep[index + 1 :]
                self._out = bytearray(keep)
            self._out_cv.notify_all()

    # -- 测试辅助 ------------------------------------------------------
    def set_sync_reject(self, reject: bool, reason: str = "bad_date") -> None:
        with self._lock:
            self.sync_reject = bool(reject)
            self.sync_reject_reason = reason or "bad_date"

    def set_drop_resync_replies(self, count: int) -> None:
        with self._lock:
            self.drop_resync_replies = max(0, int(count))

    def device_time(self) -> datetime:
        with self._lock:
            return self._now()

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "seq": self._seq,
                "device_time": self._format(self._now()),
                "probe_count": self.probe_count,
                "resync_replies": self.resync_replies,
                "frames_received": self.frames_received,
                "sync_ok_count": self.sync_ok_count,
                "sync_err_count": self.sync_err_count,
            }


class SimulatedSerialPort(LineReaderMixin):
    """和正版串口对象接口兼容的“虚拟串口”，把读写转发给 VirtualBoard。"""

    def __init__(self, board: VirtualBoard, timeout: float = 0.2, port_name: str = "SIMULATE"):
        self.board = board
        self.port = port_name
        self.baudrate = 115200
        self.timeout = float(timeout)
        self._open = True
        self._disconnect_reason = ""
        self._lock = threading.Lock()
        self._line_buffer = bytearray()

    # -- 兼容属性 ------------------------------------------------------
    @property
    def is_open(self) -> bool:
        with self._lock:
            return self._open

    @property
    def in_waiting(self) -> int:
        if not self.is_open:
            return 0
        return self.board.in_waiting()

    # -- 读写 ----------------------------------------------------------
    def read(self, size: int = 1) -> bytes:
        if not self.is_open:
            raise SerialException(
                f"SIMULATE 串口已断开：{self._disconnect_reason or 'port closed'}"
            )
        data = self.board.read_bytes(size, self.timeout)
        if not self.is_open:
            raise SerialException(
                f"SIMULATE 串口已断开：{self._disconnect_reason or 'port closed'}"
            )
        return data

    def write(self, data: bytes) -> int:
        if not self.is_open:
            raise SerialException(
                f"SIMULATE 串口已断开：{self._disconnect_reason or 'port closed'}"
            )
        payload = bytes(data)
        self.board.handle_bytes(payload)
        return len(payload)

    def reset_input_buffer(self) -> None:
        self.board.clear_output()
        with self._lock:
            self._line_buffer.clear()

    def flush(self) -> None:
        return None

    def close(self) -> None:
        with self._lock:
            self._open = False

    def simulate_disconnect(self, reason: str = "SIMULATE：USB 串口被拔出") -> None:
        """模拟设备拔出：之后 read / write 抛异常，上层应进入 DISCONNECTED。"""
        with self._lock:
            self._open = False
            self._disconnect_reason = reason

    def __repr__(self) -> str:  # pragma: no cover
        return f"<SimulatedSerialPort open={self.is_open}>"
