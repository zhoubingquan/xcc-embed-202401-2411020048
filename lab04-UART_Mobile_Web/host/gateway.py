#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""NetEnv_Lab 上位机（PC 网关）。

职责
----
1. 串口读线程：按行解析开发板上行 ``ENV / ERR / ACK / TIME``，缓存最新有效样本
   与**电脑接收时间**，历史最多 180 条（只存内存，重启不保留）；
2. 校时写线程：一个队列 + 一个写线程，严格按规格 3.2 执行
   ``0xFF 探测 → ACK,RESYNC → 7 字节帧 → TIME,OK/TIME,ERR``；
3. HTTP 线程：只读内存缓存，提供 ``/`` 页面与 ``/api/state``、``POST /api/sync``；
   绝不在请求处理里打开串口；
4. 断线检测：串口读异常 → 关闭端口 → 状态 DISCONNECTED，HTTP 继续服务，
   后台每 2 s 尝试重连；重连后自动做一次 0xFF 探测。

只用 Python 标准库。串口层见 ``serial_win.py``（pyserial 可选，缺失时用 ctypes
调 Win32 API）；无硬件演示用 ``--simulate``（见 ``sim_board.py``）。
"""

from __future__ import annotations

import argparse
import html as html_module
import json
import math
import queue
import socket
import sys
import threading
import time
import traceback
from collections import deque
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

HOST_DIR = Path(__file__).resolve().parent
if str(HOST_DIR) not in sys.path:  # 允许从测试 / 其它目录导入
    sys.path.insert(0, str(HOST_DIR))

import serial_win  # noqa: E402
import sim_board  # noqa: E402
from serial_win import SerialException  # noqa: E402

APP_BUILD = "NetEnv_Lab"
WEB_DIR = HOST_DIR / "web"
DEFAULT_STALE_AFTER = 7.0  # 规格 4.2：>7 s 无有效 ENV → STALE


# ---------------------------------------------------------------------------
# 工具函数
# ---------------------------------------------------------------------------
def build_sync_frame(
    year: int, month: int, day: int, hour: int, minute: int, second: int
) -> bytes:
    """按规格 3.1 打包 7 字节校时帧 ``[YY][MM][DD][hh][mm][ss][CK]``。

    主机侧也做一次合法性检查（正常不会失败，失败说明系统时间异常）。
    """
    year_byte = int(year) - 2000
    if not 0 <= year_byte <= 99:
        raise ValueError(f"年份 {year} 超出 2000..2099")
    values = [year_byte, int(month), int(day), int(hour), int(minute), int(second)]
    if not 1 <= values[1] <= 12:
        raise ValueError(f"月份非法：{month}")
    import calendar

    days = calendar.monthrange(int(year), int(month))[1]
    if not 1 <= values[2] <= days:
        raise ValueError(f"日期非法：{year}-{month}-{day}")
    if not (0 <= values[3] <= 23 and 0 <= values[4] <= 59 and 0 <= values[5] <= 59):
        raise ValueError("时间字段非法")
    checksum = sum(values) & 0xFF
    return bytes(values + [checksum])


def frame_from_datetime(moment: datetime) -> bytes:
    return build_sync_frame(
        moment.year, moment.month, moment.day, moment.hour, moment.minute, moment.second
    )


def parse_device_time(text: str) -> datetime | None:
    """解析 ``YYYY-MM-DD HH:MM:SS``（开发板软件时钟）。"""
    try:
        return datetime.strptime(text.strip(), "%Y-%m-%d %H:%M:%S")
    except (ValueError, AttributeError):
        return None


def local_ipv4_addresses() -> list[str]:
    """列出本机 IPv4 地址（排除 127.x / 0.0.0.0），用于打印手机可访问 URL。"""
    addresses: set[str] = set()
    try:
        _hostname, _aliases, ips = socket.gethostbyname_ex(socket.gethostname())
        addresses.update(ips)
    except OSError:
        pass
    # UDP connect 不会真的发包，只是让系统选出默认出口地址
    for target in ("8.8.8.8", "1.1.1.1"):
        sock = None
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.settimeout(0.2)
            sock.connect((target, 80))
            addresses.add(sock.getsockname()[0])
        except OSError:
            pass
        finally:
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
    result = []
    for ip in addresses:
        if ip and not ip.startswith("127.") and ip != "0.0.0.0" and ip not in result:
            result.append(ip)
    return sorted(result)


def load_dashboard_html() -> str:
    """从 ``host/web/index.html`` 载入页面（启动时读一次到内存）。"""
    path = WEB_DIR / "index.html"
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise RuntimeError(
            f"找不到网页文件 {path}（{exc}）。请确认 host/web/index.html 存在。"
        ) from exc


# ---------------------------------------------------------------------------
# 网关核心服务
# ---------------------------------------------------------------------------
class GatewayService:
    """串口 + 缓存 + 状态机 + 校时队列。HTTP 层只调用本类的内存方法。"""

    def __init__(
        self,
        *,
        port: str | None = None,
        baud: int = 115200,
        serial_factory=None,
        stale_after: float = DEFAULT_STALE_AFTER,
        history_max: int = 180,
        reconnect_interval: float = 2.0,
        read_timeout: float = 0.2,
        probe_timeout: float = 0.3,
        probe_retries: int = 5,
        sync_timeout: float = 2.0,
        simulate: bool = False,
        log_callback=None,
    ):
        self._configured_port = serial_win.normalize_port_name(port) if port else None
        self._baud = int(baud)
        self._serial_factory = serial_factory
        self._stale_after = float(stale_after)
        self._reconnect_interval = float(reconnect_interval)
        self._read_timeout = float(read_timeout)
        self._probe_timeout = float(probe_timeout)
        self._probe_retries = max(1, int(probe_retries))
        self._sync_timeout = float(sync_timeout)
        self.simulate = bool(simulate)
        self._history_max = max(1, int(history_max))
        self._log_callback = log_callback

        # 状态锁：保护所有缓存 / 状态（RLock，读写都很短）
        self._lock = threading.RLock()
        self._rx_cond = threading.Condition(self._lock)
        # 串口 IO 串行锁：0xFF 探测 + 7 字节帧必须整体串行，避免和重连探测交叉
        self._io_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._threads: list[threading.Thread] = []
        self._running = False

        # 串口状态
        self._serial = None
        self._serial_open = False
        self._serial_port: str | None = None
        self._last_rx_epoch: float | None = None
        self._reader_reset = False

        # 数据缓存
        self._sample: dict | None = None
        self._history: deque[dict] = deque(maxlen=self._history_max)
        self._last_env_epoch: float | None = None
        self._last_err: dict | None = None
        self._last_line: str = ""
        self._boot_info: dict | None = None

        # 校时
        self._sync_queue: queue.Queue = queue.Queue()
        self._sync_seq = 0
        self._sync_pending = False
        self._sync_last: dict | None = None
        self._rx_waiter: dict | None = None

        # 调试日志（8766 调试页用）
        self._logs: deque[str] = deque(maxlen=200)

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------
    def start(self) -> "GatewayService":
        with self._lock:
            if self._running:
                return self
            self._running = True
            self._stop_event.clear()
        specs = (
            (self._reader_loop, "netenv-reader"),
            (self._connector_loop, "netenv-connector"),
            (self._sync_worker, "netenv-sync"),
        )
        for target, name in specs:
            thread = threading.Thread(target=target, name=name, daemon=True)
            thread.start()
            self._threads.append(thread)
        self._log("网关服务已启动")
        return self

    def stop(self) -> None:
        self._stop_event.set()
        with self._lock:
            self._running = False
            serial_port = self._serial
            self._serial = None
            self._serial_open = False
            self._wake_waiter_locked("服务停止")
        self._close_quietly(serial_port)
        try:
            self._sync_queue.put_nowait(None)
        except Exception:  # noqa: BLE001
            pass
        for thread in self._threads:
            if thread.is_alive() and thread is not threading.current_thread():
                thread.join(timeout=3.0)
        self._threads.clear()
        self._log("网关服务已停止")

    def wait_serial_open(self, timeout: float = 2.0) -> bool:
        """等待串口首次打开（仅用于启动时打印友好提示）。"""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self._lock:
                if self._serial_open:
                    return True
            time.sleep(0.02)
        return False

    def serial_summary(self) -> dict:
        """串口概要（启动横幅 / 调试页使用，纯内存读取）。"""
        with self._lock:
            return {
                "open": bool(self._serial_open),
                "port": self._serial_port or self._configured_port,
                "baud": self._baud,
            }

    # ------------------------------------------------------------------
    # 日志
    # ------------------------------------------------------------------
    def _log(self, message: str, debug: bool = False) -> None:
        line = f"{datetime.now().strftime('%H:%M:%S')}  {message}"
        with self._lock:
            self._logs.append(line)
        if self._log_callback is not None and not debug:
            try:
                self._log_callback(line)
            except Exception:  # noqa: BLE001
                pass

    def recent_logs(self) -> list[str]:
        with self._lock:
            return list(self._logs)

    # ------------------------------------------------------------------
    # 读线程
    # ------------------------------------------------------------------
    def _reader_loop(self) -> None:
        buffer = bytearray()
        while not self._stop_event.is_set():
            with self._lock:
                serial_port = self._serial if self._serial_open else None
                reset = self._reader_reset
                self._reader_reset = False
            if reset:
                buffer.clear()
            if serial_port is None:
                buffer.clear()
                self._stop_event.wait(0.1)
                continue
            try:
                chunk = serial_port.read(512)
            except Exception as exc:  # noqa: BLE001 - 读失败即断线
                if self._stop_event.is_set():
                    break
                self._mark_disconnected(exc)
                continue
            if not chunk:
                continue
            # 若在读的过程中被要求重同步（校时前丢弃残留），当前 chunk 也一起丢
            with self._lock:
                reset = self._reader_reset
                self._reader_reset = False
            if reset:
                buffer.clear()
                continue
            buffer.extend(chunk)
            if len(buffer) > 65536:
                del buffer[:-16384]
            while True:
                index = buffer.find(b"\n")
                if index < 0:
                    break
                raw = bytes(buffer[:index])
                del buffer[: index + 1]
                if len(raw) > 8192:
                    continue
                try:
                    line = raw.rstrip(b"\r").decode("utf-8", "replace").strip()
                except Exception:  # noqa: BLE001
                    continue
                if line:
                    try:
                        self._handle_line(line)
                    except Exception:  # noqa: BLE001 - 单行解析失败不能拖垮线程
                        self._log(
                            f"解析行失败：{line[:120]!r} ({traceback.format_exc(limit=1).strip()})",
                            debug=True,
                        )

    def _mark_disconnected(self, exc: Exception) -> None:
        with self._lock:
            if not self._serial_open and self._serial is None:
                return
            serial_port = self._serial
            self._serial = None
            self._serial_open = False
            self._reader_reset = True
            self._wake_waiter_locked(f"串口断开：{exc}")
            already = serial_port is None
        if not already:
            self._log(f"串口断开：{exc}（后台每 {self._reconnect_interval:g} s 重连）")
            self._close_quietly(serial_port)

    @staticmethod
    def _close_quietly(serial_port) -> None:
        if serial_port is None:
            return
        try:
            serial_port.close()
        except Exception:  # noqa: BLE001
            pass

    def _discard_input(self) -> None:
        """丢弃接收缓冲 + 读线程里的半行残留（校时前调用）。"""
        with self._lock:
            serial_port = self._serial if self._serial_open else None
            self._reader_reset = True
        if serial_port is not None:
            try:
                serial_port.reset_input_buffer()
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------------------
    # 连接 / 重连线程
    # ------------------------------------------------------------------
    def _connector_loop(self) -> None:
        while not self._stop_event.is_set():
            with self._lock:
                need_open = not self._serial_open
            if need_open:
                try:
                    serial_port = self._open_serial_once()
                except Exception as exc:  # noqa: BLE001 - 打不开就等 2s 重试
                    self._log(
                        f"打开串口失败：{exc}（后台每 {self._reconnect_interval:g} s 重试）"
                    )
                    self._stop_event.wait(self._reconnect_interval)
                    continue
                if self._stop_event.is_set():
                    self._close_quietly(serial_port)
                    break
                with self._lock:
                    self._serial = serial_port
                    self._serial_open = True
                    self._serial_port = (
                        getattr(serial_port, "port", None)
                        or self._configured_port
                        or "?"
                    )
                    self._reader_reset = True
                self._log(
                    f"串口已打开：{serial_win.describe_port(serial_port)} @ {self._baud} 8N1"
                )
                self._initial_probe()
            self._stop_event.wait(self._reconnect_interval)

    def _open_serial_once(self):
        if self._serial_factory is not None:
            return self._serial_factory()
        return serial_win.open_serial(
            self._configured_port, self._baud, self._read_timeout
        )

    def _initial_probe(self) -> None:
        if not self._io_lock.acquire(timeout=5.0):
            return
        try:
            if self._stop_event.is_set():
                return
            probe_ok, reason = self._probe_resync()
            if probe_ok:
                self._log("0xFF 探测成功，已与开发板重同步（ACK,RESYNC）")
            else:
                self._log(
                    f"0xFF 探测未得到 ACK,RESYNC：{reason}（继续接收数据，校时时会再试）"
                )
        finally:
            self._io_lock.release()

    # ------------------------------------------------------------------
    # 接收行处理
    # ------------------------------------------------------------------
    def _handle_line(self, line: str) -> None:
        now = time.time()
        if line.startswith("ENV,"):
            parsed = self._parse_env_line(line)
            with self._lock:
                self._last_rx_epoch = now
                self._last_line = line
                if parsed is not None:
                    self._apply_env_locked(parsed, now)
            return

        if line.startswith("ERR,SENSOR"):
            err = self._parse_err_line(line, now)
            with self._lock:
                self._last_rx_epoch = now
                self._last_line = line
                self._last_err = err
            return

        if line.startswith("ACK,RESYNC"):
            with self._lock:
                self._last_rx_epoch = now
                self._last_line = line
                self._complete_waiter_locked("resync", line)
            return

        if line.startswith("ACK,BOOT"):
            parts = line.split(",", 3)
            with self._lock:
                self._last_rx_epoch = now
                self._last_line = line
                self._boot_info = {
                    "fw": parts[2].strip() if len(parts) > 2 else "",
                    "build": parts[3].strip() if len(parts) > 3 else "",
                    "recv_time": datetime.fromtimestamp(now).strftime("%H:%M:%S"),
                }
            self._log(f"开发板上电：{line}")
            return

        if line.startswith("TIME,OK") or line.startswith("TIME,ERR"):
            with self._lock:
                self._last_rx_epoch = now
                self._last_line = line
                self._complete_waiter_locked("time", line)
            return

        # 其余行（调试噪声）按规格丢弃
        self._log(f"丢弃无法识别的行：{line[:120]!r}", debug=True)

    @staticmethod
    def _parse_env_line(line: str) -> dict | None:
        parts = line.split(",")
        if len(parts) != 5:
            return None
        _tag, seq_text, time_text, temp_text, humi_text = parts
        try:
            seq = int(seq_text.strip())
            temp = float(temp_text.strip())
            humi = float(humi_text.strip())
        except (TypeError, ValueError):
            return None
        if not (math.isfinite(temp) and math.isfinite(humi)):
            return None
        device_dt = parse_device_time(time_text)
        if device_dt is None:
            return None
        return {
            "seq": seq,
            "device_time": device_dt.strftime("%Y-%m-%d %H:%M:%S"),
            "temp": temp,
            "humi": humi,
        }

    @staticmethod
    def _parse_err_line(line: str, now: float) -> dict:
        parts = line.split(",")
        device_time = parts[2].strip() if len(parts) > 2 else ""
        pin = parts[3].strip() if len(parts) > 3 else ""
        reason = parts[4].strip() if len(parts) > 4 else ""
        return {
            "device_time": device_time,
            "pin": pin,
            "reason": reason,
            "recv_epoch": now,
            "recv_time": datetime.fromtimestamp(now).strftime("%H:%M:%S"),
        }

    def _apply_env_locked(self, parsed: dict, now: float) -> None:
        recv_dt = datetime.fromtimestamp(now)
        self._sample = {
            "seq": parsed["seq"],
            "device_time": parsed["device_time"],
            "temp": parsed["temp"],
            "humi": parsed["humi"],
            "recv_time": recv_dt.strftime("%H:%M:%S"),
            "recv_epoch": round(now, 3),
        }
        self._history.append(
            {
                "seq": parsed["seq"],
                "temp": parsed["temp"],
                "humi": parsed["humi"],
                "device_time": parsed["device_time"],
                "recv_epoch": round(now, 3),
            }
        )
        self._last_env_epoch = now

    # ------------------------------------------------------------------
    # 等待 / 完成应答（读线程 → 校时线程）
    # ------------------------------------------------------------------
    def _arm_waiter_locked(self, kind: str) -> dict:
        waiter = {"kind": kind, "value": None, "error": None}
        self._rx_waiter = waiter
        return waiter

    def _clear_waiter_locked(self, waiter: dict) -> None:
        if self._rx_waiter is waiter:
            self._rx_waiter = None

    def _complete_waiter_locked(self, kind: str, line: str) -> None:
        waiter = self._rx_waiter
        if waiter is None or waiter.get("kind") != kind:
            return
        if waiter.get("value") is None and waiter.get("error") is None:
            waiter["value"] = line
            self._rx_cond.notify_all()

    def _wake_waiter_locked(self, message: str) -> None:
        waiter = self._rx_waiter
        if waiter is not None and waiter.get("value") is None and not waiter.get("error"):
            waiter["error"] = message
            self._rx_cond.notify_all()

    def _wait_waiter(self, waiter: dict, timeout: float) -> dict:
        deadline = time.monotonic() + max(0.0, timeout)
        with self._rx_cond:
            while True:
                if self._rx_waiter is not waiter:
                    return {"value": None, "error": "等待被取消"}
                if waiter.get("value") is not None or waiter.get("error"):
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._rx_cond.wait(remaining)
            result = {"value": waiter.get("value"), "error": waiter.get("error")}
            self._clear_waiter_locked(waiter)
            return result

    # ------------------------------------------------------------------
    # 0xFF 探测 / 校时（调用者都持有 _io_lock）
    # ------------------------------------------------------------------
    def _probe_resync(self) -> tuple[bool, str]:
        for attempt in range(1, self._probe_retries + 1):
            with self._lock:
                if not self._serial_open or self._serial is None:
                    return False, "串口未连接"
                serial_port = self._serial
                waiter = self._arm_waiter_locked("resync")
            try:
                serial_port.write(b"\xff")
            except Exception as exc:  # noqa: BLE001 - 写失败视为断线
                with self._lock:
                    self._clear_waiter_locked(waiter)
                self._mark_disconnected(exc)
                return False, f"发送 0xFF 失败：{exc}"
            result = self._wait_waiter(waiter, self._probe_timeout)
            if result["value"]:
                self._log(f"0xFF 探测成功（第 {attempt} 次）", debug=True)
                return True, ""
            if result["error"]:
                return False, str(result["error"])
            self._log(
                f"0xFF 探测第 {attempt}/{self._probe_retries} 次未收到 ACK,RESYNC，重试",
                debug=True,
            )
        return False, f"{self._probe_retries} 次 0xFF 探测均未收到 ACK,RESYNC"

    def _sync_worker(self) -> None:
        while not self._stop_event.is_set():
            try:
                job = self._sync_queue.get(timeout=0.25)
            except queue.Empty:
                continue
            if job is None:
                break
            try:
                self._run_sync(int(job["id"]))
            except Exception as exc:  # noqa: BLE001 - 校时线程不能死
                self._finish_sync(
                    int(job["id"]),
                    False,
                    "",
                    f"内部错误：{exc}",
                )
            finally:
                with self._lock:
                    if self._sync_queue.empty():
                        self._sync_pending = False
                    self._rx_cond.notify_all()

    def _run_sync(self, sync_id: int) -> None:
        with self._io_lock:
            if self._stop_event.is_set():
                self._finish_sync(sync_id, False, "", "服务正在停止")
                return
            with self._lock:
                if not self._serial_open or self._serial is None:
                    self._finish_sync(sync_id, False, "", "串口未连接")
                    return
            # 1) 清掉接收侧残留，避免旧应答干扰本次结果
            self._discard_input()
            time.sleep(0.02)  # 给读线程一个消费残留的机会
            # 2) 0xFF 探测：300 ms / 最多 5 次
            probe_ok, probe_reason = self._probe_resync()
            if not probe_ok:
                self._finish_sync(
                    sync_id, False, "", f"设备无响应：{probe_reason}"
                )
                return

            # 3) 用**电脑本地时间**打包 7 字节帧并发送
            now = datetime.now()
            try:
                frame = frame_from_datetime(now)
            except ValueError as exc:
                self._finish_sync(sync_id, False, "", f"构建校时帧失败：{exc}")
                return
            with self._lock:
                serial_port = self._serial if self._serial_open else None
                if serial_port is None:
                    self._finish_sync(sync_id, False, "", "串口未连接")
                    return
                waiter = self._arm_waiter_locked("time")
            try:
                serial_port.write(frame)
            except Exception as exc:  # noqa: BLE001
                with self._lock:
                    self._clear_waiter_locked(waiter)
                self._mark_disconnected(exc)
                self._finish_sync(sync_id, False, "", f"发送校时帧失败：{exc}")
                return

            # 4) 等 TIME,OK / TIME,ERR（最长 2 s）——只有 TIME,OK 才算成功
            result = self._wait_waiter(waiter, self._sync_timeout)
            device_time = ""
            reason = ""
            ok = False
            if result["value"] is None:
                reason = str(result["error"] or f"等待 TIME 应答超时（{self._sync_timeout:g} s）")
            else:
                line = str(result["value"])
                parts = line.split(",", 2)
                detail = parts[2].strip() if len(parts) > 2 else ""
                if line.startswith("TIME,OK"):
                    ok = True
                    device_time = detail
                else:
                    reason = f"TIME,ERR:{detail}" if detail else "TIME,ERR"
        self._finish_sync(sync_id, ok, device_time, reason)

    def _finish_sync(self, sync_id: int, ok: bool, device_time: str, reason: str) -> None:
        with self._lock:
            self._sync_last = {
                "id": int(sync_id),
                "ok": bool(ok),
                "device_time": device_time or "",
                "at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "reason": reason or "",
            }
            if self._sync_queue.empty():
                self._sync_pending = False
            self._rx_cond.notify_all()
        if ok:
            self._log(f"校时成功 #{sync_id}（TIME,OK 设备时间 {device_time}）")
        else:
            self._log(f"校时失败 #{sync_id}：{reason}")

    # ------------------------------------------------------------------
    # 对 HTTP 层暴露的只读 / 入队接口（100% 内存操作）
    # ------------------------------------------------------------------
    def _status_locked(self, now: float) -> dict:
        serial_open = self._serial_open
        last_env = self._last_env_epoch
        age = None if last_env is None else max(0.0, now - last_env)
        err = self._last_err
        err_age = None if err is None else max(0.0, now - float(err["recv_epoch"]))
        env_fresh = age is not None and age <= self._stale_after
        err_recent = err_age is not None and err_age <= self._stale_after
        err_newer = err is not None and (last_env is None or err["recv_epoch"] > last_env)
        sensor_ok = not (err_newer and err_recent)

        if not serial_open:
            code = "DISCONNECTED"
            reason = "串口未连接（后台每 2 s 自动重连）"
        elif env_fresh and err_newer:
            assert err is not None
            code = "SENSOR_ERR"
            reason = f"传感器采样失败：{err.get('reason') or 'unknown'}（引脚 {err.get('pin') or '?'}）"
        elif env_fresh:
            code = "OK"
            reason = ""
        elif last_env is None and err is not None and err_recent:
            code = "SENSOR_ERR"
            reason = f"传感器采样失败：{err.get('reason') or 'unknown'}（尚无有效 ENV）"
        elif last_env is None:
            code = "STALE"
            reason = "等待第一条有效 ENV"
        else:
            code = "STALE"
            reason = f"超过 {self._stale_after:g} s 未收到有效 ENV"

        return {
            "code": code,
            "fresh": bool(env_fresh),
            "stale": not env_fresh,
            "sensor_ok": bool(sensor_ok),
            "reason": reason,
            "last_env_age_s": None if age is None else round(age, 2),
        }

    def state_dict(self) -> dict:
        """``GET /api/state`` 的返回内容；只读内存缓存。"""
        with self._lock:
            now_wall = time.time()
            now_dt = datetime.now()
            status = self._status_locked(now_wall)
            sample = dict(self._sample) if self._sample is not None else None
            history = [dict(item) for item in self._history]
            last_rx_age = (
                None
                if self._last_rx_epoch is None
                else round(max(0.0, now_wall - self._last_rx_epoch), 2)
            )
            serial_state = {
                "open": bool(self._serial_open),
                "port": self._serial_port or self._configured_port,
                "baud": self._baud,
                "last_rx_age_s": last_rx_age,
            }
            sync_state = {
                "pending": bool(self._sync_pending or not self._sync_queue.empty()),
                "id": int(self._sync_seq),
                "last": dict(self._sync_last) if self._sync_last is not None else None,
            }
            return {
                "server_now": now_dt.strftime("%Y-%m-%d %H:%M:%S"),
                "mode": "simulate" if self.simulate else "serial",
                "simulate": bool(self.simulate),
                "serial": serial_state,
                "status": status,
                "sample": sample,
                "history": history,
                "sync": sync_state,
                "boot": dict(self._boot_info) if self._boot_info is not None else None,
                "build": APP_BUILD,
            }

    def request_sync(self) -> tuple[int | None, str]:
        """``POST /api/sync``：只入队并返回 id（HTTP 202），不代表校时成功。"""
        with self._lock:
            if not self._serial_open or self._serial is None:
                return None, "serial disconnected"
            self._sync_seq += 1
            sync_id = self._sync_seq
            self._sync_pending = True
            self._sync_queue.put_nowait({"id": sync_id})
        self._log(f"校时请求已排队 #{sync_id}（202 仅表示受理，成功要等 TIME,OK）")
        return sync_id, ""


# ---------------------------------------------------------------------------
# HTTP 层
# ---------------------------------------------------------------------------
class GatewayHTTPHandler(BaseHTTPRequestHandler):
    """主 HTTP 服务：``/``、``/api/state``、``POST /api/sync``。"""

    server_version = "NetEnvLabGateway/1.0"
    sys_version = ""
    protocol_version = "HTTP/1.1"
    timeout = 30

    # -- 工具 ----------------------------------------------------------
    def _send_bytes(self, code: int, body: bytes, content_type: str) -> None:
        try:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            if self.command != "HEAD" and body:
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, OSError):
            self.close_connection = True

    def _send_json(self, code: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self._send_bytes(code, body, "application/json; charset=utf-8")

    def _drain_body(self) -> None:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            length = 0
        if length > 0:
            try:
                self.rfile.read(min(length, 65536))
            except OSError:
                pass

    def _service(self) -> GatewayService:
        return self.server.service  # type: ignore[attr-defined]

    # -- 路由 ----------------------------------------------------------
    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler 约定
        path = urlsplit(self.path).path
        if path in ("/", "/index.html"):
            html_text = self.server.dashboard_html  # type: ignore[attr-defined]
            self._send_bytes(200, html_text.encode("utf-8"), "text/html; charset=utf-8")
            return
        if path == "/api/state":
            self._send_json(200, self._service().state_dict())
            return
        if path == "/favicon.ico":
            self._send_bytes(204, b"", "image/x-icon")
            return
        self._send_json(404, {"error": "not found", "path": path})

    def do_POST(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        self._drain_body()
        if path == "/api/sync":
            sync_id, reason = self._service().request_sync()
            if sync_id is None:
                # 串口未连接：503，这不是成功
                self._send_json(
                    503, {"accepted": False, "reason": reason or "serial disconnected"}
                )
            else:
                self._send_json(202, {"accepted": True, "id": sync_id})
            return
        self._send_json(404, {"error": "not found", "path": path})

    def log_message(self, fmt: str, *args) -> None:  # noqa: A003 - 基类签名
        if getattr(self.server, "verbose", False):
            sys.stderr.write(
                f"[http] {self.address_string()} {fmt % args}\n"
            )


class _LoopbackServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def create_http_server(
    service: GatewayService | None,
    host: str = "0.0.0.0",
    port: int = 8765,
    dashboard_html: str | None = None,
    verbose: bool = False,
) -> ThreadingHTTPServer:
    """创建主 HTTP 服务（不自动 start，调用方决定 serve_forever 线程）。"""
    if dashboard_html is None:
        dashboard_html = load_dashboard_html()
    server = _LoopbackServer((host, int(port)), GatewayHTTPHandler)
    server.service = service  # type: ignore[attr-defined]
    server.dashboard_html = dashboard_html  # type: ignore[attr-defined]
    server.verbose = bool(verbose)  # type: ignore[attr-defined]
    return server


class DebugPageHandler(BaseHTTPRequestHandler):
    """8766 调试页：仅绑 127.0.0.1，展示原始状态与最近日志。"""

    server_version = "NetEnvLabDebug/1.0"
    sys_version = ""
    protocol_version = "HTTP/1.1"
    timeout = 30

    def do_GET(self) -> None:  # noqa: N802
        service = self.server.service  # type: ignore[attr-defined]
        path = urlsplit(self.path).path
        if path in ("/", "/index.html"):
            state_text = json.dumps(service.state_dict(), ensure_ascii=False, indent=2)
            logs = "\n".join(service.recent_logs())
            page = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>NetEnv_Lab 调试页</title>
<style>
body{{background:#0b0f17;color:#c9d6e5;font:13px/1.5 Consolas,monospace;margin:16px}}
h1{{font-size:16px;color:#22d3ee}} h2{{font-size:14px;color:#7dd3fc;margin-top:18px}}
pre{{background:#111827;border:1px solid #1f2a3a;padding:10px;border-radius:6px;overflow:auto}}
</style></head><body>
<h1>NetEnv_Lab 调试页（仅 127.0.0.1）</h1>
<p><a style="color:#22d3ee" href="/">刷新</a> · 主页面 http://电脑IP:8765/ · JSON 状态 http://127.0.0.1:9000/</p>
<h2>/api/state</h2><pre>{html_module.escape(state_text)}</pre>
<h2>最近日志</h2><pre>{html_module.escape(logs)}</pre>
</body></html>"""
            self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")
            return
        if path == "/api/state":
            body = json.dumps(service.state_dict(), ensure_ascii=False).encode("utf-8")
            self._send(200, body, "application/json; charset=utf-8")
            return
        self._send(404, b"not found", "text/plain; charset=utf-8")

    def _send(self, code: int, body: bytes, content_type: str) -> None:
        try:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, OSError):
            self.close_connection = True

    def log_message(self, fmt: str, *args) -> None:  # noqa: A003
        if getattr(self.server, "verbose", False):
            sys.stderr.write(f"[debug] {fmt % args}\n")


class StatusJSONHandler(BaseHTTPRequestHandler):
    """9000 JSON 状态接口：仅绑 127.0.0.1，任何路径都返回 /api/state。"""

    server_version = "NetEnvLabStatus/1.0"
    sys_version = ""
    protocol_version = "HTTP/1.1"
    timeout = 30

    def do_GET(self) -> None:  # noqa: N802
        body = json.dumps(
            self.server.service.state_dict(),  # type: ignore[attr-defined]
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, OSError):
            self.close_connection = True

    def log_message(self, fmt: str, *args) -> None:  # noqa: A003
        if getattr(self.server, "verbose", False):
            sys.stderr.write(f"[status] {fmt % args}\n")


def start_loopback_server(handler, service: GatewayService, port: int, verbose: bool = False):
    """在 127.0.0.1:port 启动附加服务，返回 (server, thread)；端口占用抛 OSError。"""
    server = _LoopbackServer(("127.0.0.1", int(port)), handler)
    server.service = service  # type: ignore[attr-defined]
    server.verbose = bool(verbose)  # type: ignore[attr-defined]
    thread = threading.Thread(
        target=server.serve_forever,
        kwargs={"poll_interval": 0.2},
        name=f"netenv-{handler.__name__}",
        daemon=True,
    )
    thread.start()
    return server, thread


# ---------------------------------------------------------------------------
# 命令行
# ---------------------------------------------------------------------------
def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="NetEnv_Lab 上位机（PC 网关）：串口解析 + HTTP 温湿度页面 + 校时",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--port", default=None, help="串口号，如 COM5；省略则自动检测")
    parser.add_argument("--baud", type=int, default=115200, help="波特率")
    parser.add_argument("--http-port", type=int, default=8765, help="网页端口")
    parser.add_argument(
        "--bind", default="0.0.0.0", help="网页监听地址（0.0.0.0 = 手机可访问）"
    )
    parser.add_argument(
        "--simulate",
        action="store_true",
        help="虚拟开发板模式（无硬件演示 / 测试，页面会标注 SIMULATE）",
    )
    parser.add_argument(
        "--sim-period", type=float, default=2.0, help="模拟板 ENV 周期（秒）"
    )
    parser.add_argument(
        "--sim-sensor-fail-after",
        type=int,
        default=None,
        metavar="N",
        help="模拟板成功发出 N 条 ENV 后改为持续 ERR,SENSOR",
    )
    parser.add_argument(
        "--sim-stop-env-after",
        type=int,
        default=None,
        metavar="N",
        help="模拟板成功发出 N 条 ENV 后停止发送（用于验证 8 s 后 STALE）",
    )
    parser.add_argument(
        "--sim-sync-reject",
        action="store_true",
        help="模拟板拒绝校时（回 TIME,ERR 且不改时钟）",
    )
    parser.add_argument(
        "--sim-sync-reject-reason",
        default="bad_date",
        choices=["bad_date", "bad_time", "bad_checksum"],
        help="模拟板拒绝校时返回的 reason",
    )
    parser.add_argument(
        "--sim-disconnect-after",
        type=float,
        default=None,
        metavar="SEC",
        help="模拟板运行 SEC 秒后模拟 USB 串口拔出（验证 DISCONNECTED）",
    )
    parser.add_argument(
        "--sim-clock-offset",
        type=float,
        default=0.0,
        help="模拟板软件时钟相对电脑的初始偏移（秒）",
    )
    parser.add_argument(
        "--stale-after",
        type=float,
        default=DEFAULT_STALE_AFTER,
        help="超过该秒数没有有效 ENV 判定为过期（规格要求 7）",
    )
    parser.add_argument("--debug-port", type=int, default=8766, help="本机调试页端口")
    parser.add_argument(
        "--status-port", type=int, default=9000, help="本机 JSON 状态端口"
    )
    parser.add_argument(
        "--no-debug", action="store_true", help="不启动 8766 / 9000 附加服务"
    )
    parser.add_argument("--verbose", action="store_true", help="打印每个 HTTP 请求")
    return parser


def create_service(args: argparse.Namespace, log_callback=None) -> GatewayService:
    """按命令行参数创建服务（simulate 时附带虚拟开发板与故障注入）。"""
    if not args.simulate:
        return GatewayService(
            port=args.port,
            baud=args.baud,
            stale_after=args.stale_after,
            simulate=False,
            log_callback=log_callback,
        )

    board = sim_board.VirtualBoard(
        period=args.sim_period,
        sensor_fail_after=args.sim_sensor_fail_after,
        stop_env_after=args.sim_stop_env_after,
        sync_reject=args.sim_sync_reject,
        sync_reject_reason=args.sim_sync_reject_reason,
        clock_offset_s=args.sim_clock_offset,
    )
    board.start()
    holder: dict[str, object] = {"port": None}

    def sim_factory():
        port = sim_board.SimulatedSerialPort(board, timeout=0.2)
        holder["port"] = port
        return port

    service = GatewayService(
        baud=args.baud,
        serial_factory=sim_factory,
        stale_after=args.stale_after,
        simulate=True,
        log_callback=log_callback,
    )
    service._sim_board = board  # type: ignore[attr-defined]  # 供 main 清理
    service._sim_holder = holder  # type: ignore[attr-defined]

    if args.sim_disconnect_after and float(args.sim_disconnect_after) > 0:

        def do_disconnect():
            port = holder.get("port")
            if port is not None:
                try:
                    port.simulate_disconnect("SIMULATE：USB 串口被拔出")
                except Exception:  # noqa: BLE001
                    pass
                if log_callback is not None:
                    log_callback(
                        f"{datetime.now().strftime('%H:%M:%S')}  [SIMULATE] "
                        f"已模拟串口拔出（{args.sim_disconnect_after:g} s）"
                    )

        timer = threading.Timer(float(args.sim_disconnect_after), do_disconnect)
        timer.daemon = True
        timer.start()
        service._sim_timer = timer  # type: ignore[attr-defined]
    return service


def cleanup_service(service: GatewayService) -> None:
    """停止 HTTP 之后清理服务与虚拟板（避免残留线程）。"""
    try:
        service.stop()
    finally:
        board = getattr(service, "_sim_board", None)
        if board is not None:
            try:
                board.stop()
            except Exception:  # noqa: BLE001
                pass
        timer = getattr(service, "_sim_timer", None)
        if timer is not None:
            try:
                timer.cancel()
            except Exception:  # noqa: BLE001
                pass


def _print_urls(http_port: int, args: argparse.Namespace, serial_line: str) -> None:
    addresses = local_ipv4_addresses()
    mode = "SIMULATE（虚拟开发板，无真实硬件）" if args.simulate else "真实串口"
    line = "=" * 66
    print(line)
    print(" NetEnv_Lab 上位机（PC 网关）已启动")
    print(f" 模式      : {mode}")
    print(f" 串口      : {serial_line}")
    print(f" HTTP      : http://127.0.0.1:{http_port}/")
    for ip in addresses:
        print(f"              http://{ip}:{http_port}/    ← 手机/同一热点用这个")
    if not addresses:
        print("              未检测到局域网 IPv4 地址：请确认电脑已连 Wi-Fi 或已开热点")
    if not args.no_debug:
        debug_actual = getattr(args, "_debug_actual", None)
        status_actual = getattr(args, "_status_actual", None)
        if debug_actual:
            print(f" 调试页    : http://127.0.0.1:{debug_actual}/ （仅本机）")
        if status_actual:
            print(f" JSON 状态 : http://127.0.0.1:{status_actual}/ （仅本机）")
    print(f" 过期阈值  : {args.stale_after:g} s 无有效 ENV → STALE")
    print(" 提示      : Ctrl+C 停止；页面每秒 fetch /api/state")
    print(line)


def main(argv=None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    def log(message: str) -> None:
        print(message, flush=True)

    # 先绑定主 HTTP 端口，端口被占用时尽早给出明确错误
    try:
        dashboard_html = load_dashboard_html()
    except RuntimeError as exc:
        print(f"[错误] {exc}", file=sys.stderr)
        return 2
    try:
        http_server = create_http_server(
            None, args.bind, args.http_port, dashboard_html, verbose=args.verbose
        )
    except OSError as exc:
        print(
            f"[错误] 无法监听 {args.bind}:{args.http_port}（{exc}）。"
            f"请换一个 --http-port，或关闭占用该端口的程序。",
            file=sys.stderr,
        )
        return 2
    actual_port = http_server.server_address[1]

    service = create_service(args, log_callback=log)
    http_server.service = service  # type: ignore[attr-defined]
    service.start()

    serial_open = service.wait_serial_open(2.0)
    serial_port_name = service.serial_summary()["port"]
    if serial_open:
        serial_line = f"{serial_port_name or '自动检测'} @ {args.baud} 8N1（已打开）"
    elif args.simulate:
        serial_line = "SIMULATE 虚拟串口（连接中…）"
    else:
        serial_line = f"{serial_port_name or '自动检测'} @ {args.baud} 8N1（暂未连上，后台重试）"

    debug_servers: list[tuple[ThreadingHTTPServer, threading.Thread]] = []
    setattr(args, "_debug_actual", None)
    setattr(args, "_status_actual", None)
    if not args.no_debug:
        for handler, port, attr in (
            (DebugPageHandler, args.debug_port, "_debug_actual"),
            (StatusJSONHandler, args.status_port, "_status_actual"),
        ):
            try:
                server, thread = start_loopback_server(
                    handler, service, port, verbose=args.verbose
                )
            except OSError as exc:
                print(
                    f"[提示] 本机附加服务端口 {port} 启动失败（{exc}），已跳过；"
                    f"不影响 8765 主功能。",
                    file=sys.stderr,
                )
                continue
            debug_servers.append((server, thread))
            setattr(args, attr, server.server_address[1])

    _print_urls(actual_port, args, serial_line)

    try:
        http_server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        print("\n收到 Ctrl+C，正在停止…", flush=True)
    finally:
        try:
            http_server.shutdown()
        except Exception:  # noqa: BLE001
            pass
        try:
            http_server.server_close()
        except Exception:  # noqa: BLE001
            pass
        for server, thread in debug_servers:
            try:
                server.shutdown()
                server.server_close()
            except Exception:  # noqa: BLE001
                pass
            if thread.is_alive():
                thread.join(timeout=1.0)
        cleanup_service(service)
        print("已停止。", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
