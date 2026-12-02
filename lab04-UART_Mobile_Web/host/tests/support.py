# -*- coding: utf-8 -*-
"""host/tests 公共支撑：路径引导、假串口、HTTP 测试夹具。"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
HOST_DIR = os.path.dirname(TESTS_DIR)
for path in (HOST_DIR, TESTS_DIR):
    if path not in sys.path:
        sys.path.insert(0, path)

import gateway  # noqa: E402
import serial_win  # noqa: E402
import sim_board  # noqa: E402
from gateway import GatewayService, create_http_server, load_dashboard_html  # noqa: E402


def env_line(seq: int, device_time: str, temp: float, humi: float) -> bytes:
    return f"ENV,{seq},{device_time},{temp:.1f},{humi:.1f}\r\n".encode()


class FakeSerial(serial_win.LineReaderMixin):
    """可编排的假串口：可注入待接收数据，也可模拟“设备拔出”。"""

    def __init__(
        self,
        chunks: list[bytes] | None = None,
        read_delay: float = 0.01,
        raise_after_empty: bool = False,
    ):
        self.port = "FAKE"
        self.baudrate = 115200
        self.timeout = 0.01
        self._chunks = list(chunks or [])
        self._buf = bytearray()
        self._lock = threading.Lock()
        self._open = True
        self.read_delay = read_delay
        self.raise_after_empty = raise_after_empty
        self.written = bytearray()
        self._line_buffer = bytearray()

    @property
    def is_open(self) -> bool:
        with self._lock:
            return self._open

    @property
    def in_waiting(self) -> int:
        with self._lock:
            return len(self._buf)

    def read(self, size: int = 1) -> bytes:
        with self._lock:
            if not self._open:
                raise serial_win.SerialException("FAKE 串口已断开")
            while self._chunks:
                self._buf.extend(self._chunks.pop(0))
            if self._buf:
                data = bytes(self._buf[:size])
                del self._buf[:size]
                return data
            if self.raise_after_empty:
                self._open = False
                raise serial_win.SerialException("FAKE：设备已拔出（模拟）")
        time.sleep(self.read_delay)
        return b""

    def write(self, data: bytes) -> int:
        with self._lock:
            if not self._open:
                raise serial_win.SerialException("FAKE 串口已断开")
            self.written.extend(bytes(data))
            return len(bytes(data))

    def reset_input_buffer(self) -> None:
        with self._lock:
            self._buf.clear()
        self._line_buffer.clear()

    def close(self) -> None:
        with self._lock:
            self._open = False


class Harness:
    """启动 GatewayService + 临时端口上的真实 HTTP 服务，测试结束彻底关闭。"""

    def __init__(self, service: GatewayService, board: sim_board.VirtualBoard | None = None):
        self.service = service
        self.board = board
        self.httpd = None
        self.thread = None
        self._stopped = False

    @classmethod
    def with_fake(cls, fake: FakeSerial, factory=None, **service_kwargs) -> "Harness":
        serial_factory = factory or (lambda: fake)
        service = GatewayService(serial_factory=serial_factory, **service_kwargs)
        return cls(service)

    @classmethod
    def with_board(cls, board: sim_board.VirtualBoard, **service_kwargs) -> "Harness":
        port = sim_board.SimulatedSerialPort(board, timeout=service_kwargs.pop("sim_timeout", 0.02))
        service = GatewayService(
            serial_factory=lambda: port, simulate=True, **service_kwargs
        )
        return cls(service, board=board)

    # ------------------------------------------------------------------
    def start(self) -> "Harness":
        self.httpd = create_http_server(
            self.service,
            host="127.0.0.1",
            port=0,
            dashboard_html=load_dashboard_html(),
        )
        self.thread = threading.Thread(
            target=self.httpd.serve_forever,
            kwargs={"poll_interval": 0.05},
            name="test-netenv-http",
            daemon=True,
        )
        self.thread.start()
        if self.board is not None:
            self.board.start()
        self.service.start()
        return self

    @property
    def port(self) -> int:
        return int(self.httpd.server_address[1])

    def url(self, path: str) -> str:
        return f"http://127.0.0.1:{self.port}{path}"

    # ------------------------------------------------------------------
    def request(self, path: str = "/api/state", method: str = "GET", timeout: float = 6.0):
        data = b"" if method == "POST" else None
        request = urllib.request.Request(self.url(path), data=data, method=method)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            response = opener.open(request, timeout=timeout)
            try:
                return response.status, dict(response.headers), response.read()
            finally:
                response.close()
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, dict(exc.headers), exc.read()
            finally:
                exc.close()

    def get_json(self, path: str = "/api/state") -> dict:
        code, _headers, body = self.request(path)
        if code != 200:
            raise AssertionError(f"GET {path} 返回 {code}")
        return json.loads(body.decode("utf-8"))

    def post_json(self, path: str = "/api/sync") -> tuple[int, dict]:
        code, _headers, body = self.request(path, method="POST")
        try:
            payload = json.loads(body.decode("utf-8")) if body else {}
        except json.JSONDecodeError:
            payload = {}
        return code, payload

    # ------------------------------------------------------------------
    def wait_for(self, predicate, timeout: float = 6.0, interval: float = 0.02, message: str = ""):
        deadline = time.monotonic() + timeout
        last = None
        last_error = None
        while time.monotonic() < deadline:
            try:
                last = self.get_json()
                if predicate(last):
                    return last
            except Exception as exc:  # noqa: BLE001 - 服务尚未就绪时重试
                last_error = exc
            time.sleep(interval)
        detail = json.dumps(last, ensure_ascii=False)[:2000] if last else repr(last_error)
        raise AssertionError(f"等待条件超时（{message}）；最后状态：{detail}")

    def stop(self) -> None:
        if self._stopped:
            return
        self._stopped = True
        if self.httpd is not None:
            try:
                self.httpd.shutdown()
            except Exception:  # noqa: BLE001
                pass
            try:
                self.httpd.server_close()
            except Exception:  # noqa: BLE001
                pass
        if self.thread is not None:
            self.thread.join(timeout=3.0)
        try:
            self.service.stop()
        except Exception:  # noqa: BLE001
            pass
        if self.board is not None:
            try:
                self.board.stop()
            except Exception:  # noqa: BLE001
                pass


def sync_last_id(state: dict) -> int | None:
    last = (state.get("sync") or {}).get("last")
    return None if not last else last.get("id")
