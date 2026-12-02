#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""串口层（纯标准库，Windows 优先）。

设计目标
--------
本实验环境 **没有安装 pyserial（且 pip 装不上）**，所以上位机不能依赖第三方包。
本模块提供与 pyserial 最小兼容的串口对象：

    ser = open_serial(port="COM5", baud=115200, timeout=0.2)
    ser.read(512)             # 最多 0.2 s 内返回已有字节（超时返回 b""）
    ser.readline()            # 读到 \\n 或超时
    ser.write(b"\\xff")        # 写原始字节
    ser.reset_input_buffer()  # 丢弃接收缓冲
    ser.in_waiting / is_open / port / baudrate / close()

实现分两条路径：
1. 若环境里以后装了 pyserial（``import serial`` 成功），优先使用它；
2. 否则用 ctypes 直接调用 Win32 API（CreateFileW / GetCommState /
   SetCommState / SetCommTimeouts / ReadFile / WriteFile / PurgeComm /
   CloseHandle / ClearCommError / CancelIoEx），行为与 pyserial 基本一致。

端口自动检测：
- 读注册表 ``HKLM\\HARDWARE\\DEVICEMAP\\SERIALCOMM`` 得到 COM 口列表；
- 尽力从 ``HKLM\\SYSTEM\\CurrentControlSet\\Enum`` 里拿到端口描述（FriendlyName /
  DeviceDesc），自动选择时优先描述里含 CH340 / CP210 / USB-SERIAL / STLink 的端口；
- 拿不到描述时按 COM 号顺序逐个尝试打开，取第一个能打开的口；
- 注册表里一个 COM 都没有时，再列 COM1..COM32 作为兜底；
- 命令行显式 ``--port COM5`` 时完全以用户指定为准（不做猜测）。
"""

from __future__ import annotations

import glob
import os
import re
import sys
import threading
import time
import ctypes
from dataclasses import dataclass

IS_WINDOWS = sys.platform.startswith("win")

# ---------------------------------------------------------------------------
# pyserial（可选）
# ---------------------------------------------------------------------------
try:  # pragma: no cover - 环境里通常没有 pyserial
    import serial as _pyserial
    import serial.tools.list_ports as _pyserial_list_ports

    HAVE_PYSERIAL = True
except Exception:  # noqa: BLE001 - 任何导入失败都回退到 ctypes
    _pyserial = None
    _pyserial_list_ports = None
    HAVE_PYSERIAL = False


if HAVE_PYSERIAL:  # 有 pyserial 时直接复用它自己的异常类型
    SerialException = _pyserial.SerialException
else:

    class SerialException(OSError):
        """串口打开 / 读 / 写失败。上层捕获后进入重连流程。"""


# ---------------------------------------------------------------------------
# 端口信息与枚举
# ---------------------------------------------------------------------------
@dataclass
class SerialPortInfo:
    device: str
    description: str = ""
    hwid: str = ""

    def __str__(self) -> str:  # 方便日志打印
        if self.description:
            return f"{self.device} ({self.description})"
        return self.device


# 描述里出现这些关键字，认为更可能是开发板 USB 串口桥
_USB_SERIAL_KEYWORDS = (
    "ch340",
    "ch341",
    "cp210",
    "usb-serial",
    "usb serial",
    "usb串口",
    "stlink",
    "st-link",
    "ftdi",
    "silicon labs",
    "usb to uart",
)

_DESC_CACHE = {"at": 0.0, "map": {}}
_DESC_CACHE_TTL = 5.0


def normalize_port_name(port: str | None) -> str | None:
    """把 ``COM5`` / ``com5`` / ``5`` 统一成 ``COM5``（非 Windows 原样返回）。"""
    if port is None:
        return None
    text = str(port).strip()
    if not text:
        return None
    if IS_WINDOWS:
        m = re.fullmatch(r"(?:com)?\s*(\d+)", text, re.IGNORECASE)
        if m:
            return f"COM{int(m.group(1))}"
    return text


def _com_sort_key(info: SerialPortInfo):
    m = re.search(r"(\d+)$", info.device)
    return (int(m.group(1)) if m else 10**9, info.device.lower())


def _registry_serialcomm() -> list[SerialPortInfo]:
    """读 HKLM\\HARDWARE\\DEVICEMAP\\SERIALCOMM 得到 COM 口列表。"""
    result: list[SerialPortInfo] = []
    if not IS_WINDOWS:
        return result
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DEVICEMAP\SERIALCOMM"
        ) as key:
            count = winreg.QueryInfoKey(key)[1]
            for index in range(count):
                try:
                    value_name, value_data, _ = winreg.EnumValue(key, index)
                except OSError:
                    break
                if isinstance(value_data, str) and value_data.upper().startswith("COM"):
                    result.append(
                        SerialPortInfo(value_data.upper(), "", str(value_name))
                    )
    except OSError:
        pass
    # 去重
    unique: dict[str, SerialPortInfo] = {}
    for info in result:
        unique.setdefault(info.device.upper(), info)
    return [unique[key] for key in sorted(unique, key=lambda d: _com_sort_key(SerialPortInfo(d)))]


def _registry_descriptions() -> dict[str, str]:
    """从注册表 Enum 树里找 COM 口对应的友好名称（尽力而为，失败返回空）。"""
    now = time.monotonic()
    if now - _DESC_CACHE["at"] < _DESC_CACHE_TTL:
        return _DESC_CACHE["map"]  # type: ignore[return-value]

    descriptions: dict[str, str] = {}
    if IS_WINDOWS:
        try:
            import winreg

            enum_root = r"SYSTEM\CurrentControlSet\Enum"

            def read_description(key) -> str:
                for name in ("FriendlyName", "DeviceDesc"):
                    try:
                        value, _ = winreg.QueryValueEx(key, name)
                    except OSError:
                        continue
                    if isinstance(value, str) and value:
                        # DeviceDesc 可能是 "@usbser.inf,%xxx%;USB-SERIAL CH340 (COM5)"
                        if ";" in value:
                            value = value.rsplit(";", 1)[1]
                        return value.strip()
                return ""

            def walk(path: str, depth: int) -> None:
                if depth > 5 or len(descriptions) > 64:
                    return
                try:
                    key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path)
                except OSError:
                    return
                try:
                    try:
                        params = winreg.OpenKey(key, "Device Parameters")
                    except OSError:
                        params = None
                    if params is not None:
                        try:
                            try:
                                port_name, _ = winreg.QueryValueEx(params, "PortName")
                            except OSError:
                                port_name = None
                            if isinstance(port_name, str) and port_name.upper().startswith(
                                "COM"
                            ):
                                descriptions.setdefault(
                                    port_name.upper(), read_description(key)
                                )
                        finally:
                            params.Close()
                    try:
                        sub_count = winreg.QueryInfoKey(key)[0]
                    except OSError:
                        sub_count = 0
                    for index in range(sub_count):
                        try:
                            sub_name = winreg.EnumKey(key, index)
                        except OSError:
                            break
                        if sub_name in ("Device Parameters", "Properties", "LogConf"):
                            continue
                        walk(path + "\\" + sub_name, depth + 1)
                finally:
                    key.Close()

            for top in ("USB", "FTDIBUS", "ACPI", "ROOT", "SERIALENUM"):
                walk(enum_root + "\\" + top, 0)
        except Exception:  # noqa: BLE001 - 描述只是锦上添花，任何异常都忽略
            descriptions = {}

    _DESC_CACHE["at"] = now
    _DESC_CACHE["map"] = descriptions
    return descriptions


def list_ports() -> list[SerialPortInfo]:
    """列出当前可用串口（优先 pyserial，其次注册表，最后 /dev 通配）。"""
    if HAVE_PYSERIAL:  # pragma: no cover - 环境里通常没有
        try:
            return [
                SerialPortInfo(
                    port.device,
                    port.description or "",
                    getattr(port, "hwid", "") or "",
                )
                for port in _pyserial_list_ports.comports()
            ]
        except Exception:  # noqa: BLE001
            pass

    ports = _registry_serialcomm()
    if IS_WINDOWS and ports:
        descriptions = _registry_descriptions()
        for info in ports:
            info.description = descriptions.get(info.device.upper(), info.description)
    else:  # Linux / macOS 兜底（本实验只在 Windows 上用）
        for pattern in ("/dev/ttyUSB*", "/dev/ttyACM*", "/dev/ttyS*"):
            for device in sorted(glob.glob(pattern)):
                ports.append(SerialPortInfo(device, ""))
    return ports


def _looks_like_usb_serial(info: SerialPortInfo) -> bool:
    text = f"{info.device} {info.description} {info.hwid}".lower()
    return any(keyword in text for keyword in _USB_SERIAL_KEYWORDS)


def port_candidates() -> list[SerialPortInfo]:
    """自动检测时的候选端口顺序。

    先 USB 串口桥（描述匹配 CH340 / CP210 / USB-SERIAL / STLink ...），
    其余按 COM 号顺序；注册表一个口都没有时列 COM1..COM32 兜底。
    """
    ports = sorted(list_ports(), key=_com_sort_key)
    preferred = [info for info in ports if _looks_like_usb_serial(info)]
    rest = [info for info in ports if not _looks_like_usb_serial(info)]
    candidates = preferred + rest
    if not candidates and IS_WINDOWS:
        candidates = [SerialPortInfo(f"COM{i}", "") for i in range(1, 33)]
    return candidates


# ---------------------------------------------------------------------------
# Windows ctypes 实现
# ---------------------------------------------------------------------------
_GENERIC_READ = 0x80000000
_GENERIC_WRITE = 0x40000000
_OPEN_EXISTING = 3
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
_PURGE_RXABORT = 0x0002
_PURGE_RXCLEAR = 0x0008
_PURGE_TXABORT = 0x0001
_PURGE_TXCLEAR = 0x0004
_NOPARITY = 0
_ONESTOPBIT = 0


class LineReaderMixin:
    """给任意提供 ``read(size)`` 的串口对象加上带超时的 ``readline()``。"""

    _line_buffer: bytearray | None = None

    def _ensure_line_buffer(self) -> bytearray:
        if getattr(self, "_line_buffer", None) is None:
            self._line_buffer = bytearray()
        return self._line_buffer

    def readline(self, timeout: float | None = None) -> bytes:  # noqa: D401
        buffer = self._ensure_line_buffer()
        default_timeout = getattr(self, "timeout", None)
        if timeout is None and default_timeout is not None:
            deadline = time.monotonic() + float(default_timeout)
        elif timeout is None:
            deadline = None
        else:
            deadline = time.monotonic() + float(timeout)

        while True:
            index = buffer.find(b"\n")
            if index >= 0:
                line = bytes(buffer[: index + 1])
                del buffer[: index + 1]
                return line
            if deadline is not None and time.monotonic() >= deadline:
                data = bytes(buffer)
                buffer.clear()
                return data
            try:
                chunk = self.read(256)  # type: ignore[attr-defined]
            except Exception:
                raise
            if chunk:
                buffer.extend(chunk)
                continue
            if deadline is None:
                time.sleep(0.005)
            else:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    data = bytes(buffer)
                    buffer.clear()
                    return data
                time.sleep(min(0.005, remaining))


if IS_WINDOWS:
    from ctypes import wintypes

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class _DCB(ctypes.Structure):
        _fields_ = [
            ("DCBlength", wintypes.DWORD),
            ("BaudRate", wintypes.DWORD),
            ("fBinary", wintypes.DWORD, 1),
            ("fParity", wintypes.DWORD, 1),
            ("fOutxCtsFlow", wintypes.DWORD, 1),
            ("fOutxDsrFlow", wintypes.DWORD, 1),
            ("fDtrControl", wintypes.DWORD, 2),
            ("fDsrSensitivity", wintypes.DWORD, 1),
            ("fTXContinueOnXoff", wintypes.DWORD, 1),
            ("fOutX", wintypes.DWORD, 1),
            ("fInX", wintypes.DWORD, 1),
            ("fErrorChar", wintypes.DWORD, 1),
            ("fNull", wintypes.DWORD, 1),
            ("fRtsControl", wintypes.DWORD, 2),
            ("fAbortOnError", wintypes.DWORD, 1),
            ("fDummy2", wintypes.DWORD, 17),
            ("wReserved", wintypes.WORD),
            ("XonLim", wintypes.WORD),
            ("XoffLim", wintypes.WORD),
            ("ByteSize", wintypes.BYTE),
            ("Parity", wintypes.BYTE),
            ("StopBits", wintypes.BYTE),
            ("XonChar", ctypes.c_char),
            ("XoffChar", ctypes.c_char),
            ("ErrorChar", ctypes.c_char),
            ("EofChar", ctypes.c_char),
            ("EvtChar", ctypes.c_char),
            ("wReserved1", wintypes.WORD),
        ]

    class _COMMTIMEOUTS(ctypes.Structure):
        _fields_ = [
            ("ReadIntervalTimeout", wintypes.DWORD),
            ("ReadTotalTimeoutMultiplier", wintypes.DWORD),
            ("ReadTotalTimeoutConstant", wintypes.DWORD),
            ("WriteTotalTimeoutMultiplier", wintypes.DWORD),
            ("WriteTotalTimeoutConstant", wintypes.DWORD),
        ]

    class _COMSTAT(ctypes.Structure):
        _fields_ = [
            ("fCtsHold", wintypes.DWORD, 1),
            ("fDsrHold", wintypes.DWORD, 1),
            ("fRlsdHold", wintypes.DWORD, 1),
            ("fXoffHold", wintypes.DWORD, 1),
            ("fXoffSent", wintypes.DWORD, 1),
            ("fEof", wintypes.DWORD, 1),
            ("fTxim", wintypes.DWORD, 1),
            ("fReserved", wintypes.DWORD, 25),
            ("cbInQue", wintypes.DWORD),
            ("cbOutQue", wintypes.DWORD),
        ]

    _kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    _kernel32.CreateFileW.restype = wintypes.HANDLE
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL
    _kernel32.GetCommState.argtypes = [wintypes.HANDLE, ctypes.POINTER(_DCB)]
    _kernel32.GetCommState.restype = wintypes.BOOL
    _kernel32.SetCommState.argtypes = [wintypes.HANDLE, ctypes.POINTER(_DCB)]
    _kernel32.SetCommState.restype = wintypes.BOOL
    _kernel32.SetCommTimeouts.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(_COMMTIMEOUTS),
    ]
    _kernel32.SetCommTimeouts.restype = wintypes.BOOL
    _kernel32.SetupComm.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD]
    _kernel32.SetupComm.restype = wintypes.BOOL
    _kernel32.PurgeComm.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _kernel32.PurgeComm.restype = wintypes.BOOL
    _kernel32.ReadFile.argtypes = [
        wintypes.HANDLE,
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        wintypes.LPVOID,
    ]
    _kernel32.ReadFile.restype = wintypes.BOOL
    _kernel32.WriteFile.argtypes = [
        wintypes.HANDLE,
        wintypes.LPCVOID,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        wintypes.LPVOID,
    ]
    _kernel32.WriteFile.restype = wintypes.BOOL
    _kernel32.ClearCommError.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(_COMSTAT),
    ]
    _kernel32.ClearCommError.restype = wintypes.BOOL
    try:
        _kernel32.CancelIoEx.argtypes = [wintypes.HANDLE, wintypes.LPVOID]
        _kernel32.CancelIoEx.restype = wintypes.BOOL
    except AttributeError:  # pragma: no cover - 极老系统
        pass

    def _win_error_text(code: int) -> str:
        try:
            return ctypes.FormatError(code).strip() or f"WinError {code}"
        except Exception:  # noqa: BLE001
            return f"WinError {code}"

    class WindowsSerial(LineReaderMixin):
        """用 ctypes 实现的 Win32 串口对象（pyserial 的最小替代品）。"""

        def __init__(self, port: str, baudrate: int = 115200, timeout: float = 0.2):
            if not IS_WINDOWS:  # pragma: no cover
                raise SerialException("WindowsSerial 仅支持 Windows")
            self.port = normalize_port_name(port) or str(port)
            self.baudrate = int(baudrate)
            self.timeout = float(timeout)
            self._handle = None
            self._buf = bytearray()
            self._lock = threading.Lock()
            self._line_buffer = bytearray()
            self._open()

        # -- 属性 ----------------------------------------------------------
        @property
        def is_open(self) -> bool:
            return self._handle is not None

        @property
        def in_waiting(self) -> int:
            handle = self._handle
            if handle is None:
                return 0
            errors = wintypes.DWORD()
            stat = _COMSTAT()
            if not _kernel32.ClearCommError(handle, ctypes.byref(errors), ctypes.byref(stat)):
                return 0
            return int(stat.cbInQue)

        # -- 打开 / 关闭 ---------------------------------------------------
        def _open(self) -> None:
            device_path = "\\\\.\\" + self.port
            handle = _kernel32.CreateFileW(
                device_path,
                _GENERIC_READ | _GENERIC_WRITE,
                0,
                None,
                _OPEN_EXISTING,
                0,
                None,
            )
            if not handle or handle == _INVALID_HANDLE_VALUE:
                code = ctypes.get_last_error()
                hints = {
                    2: "端口不存在（未插线 / 选错 COM / 已被拔出）",
                    3: "找不到设备路径",
                    5: "端口被其他程序占用（请关闭串口助手等工具）",
                    31: "设备无法正常工作",
                }
                raise SerialException(
                    f"打开串口 {self.port} 失败：{hints.get(code, _win_error_text(code))}"
                    f"（WinError {code}）"
                )
            self._handle = handle

            try:
                dcb = _DCB()
                dcb.DCBlength = ctypes.sizeof(_DCB)
                if not _kernel32.GetCommState(handle, ctypes.byref(dcb)):
                    raise SerialException(
                        f"GetCommState 失败（WinError {ctypes.get_last_error()}）"
                    )
                dcb.BaudRate = self.baudrate
                dcb.ByteSize = 8
                dcb.Parity = _NOPARITY
                dcb.StopBits = _ONESTOPBIT
                dcb.fBinary = 1
                dcb.fParity = 0
                dcb.fOutxCtsFlow = 0
                dcb.fOutxDsrFlow = 0
                dcb.fOutX = 0
                dcb.fInX = 0
                dcb.fAbortOnError = 0
                if not _kernel32.SetCommState(handle, ctypes.byref(dcb)):
                    raise SerialException(
                        f"SetCommState 失败（WinError {ctypes.get_last_error()}）"
                    )

                timeouts = _COMMTIMEOUTS()
                # MAXDWORD + 0 + 常数：有数据立即返回，无数据最多等 timeout 毫秒
                timeouts.ReadIntervalTimeout = 0xFFFFFFFF
                timeouts.ReadTotalTimeoutMultiplier = 0
                timeouts.ReadTotalTimeoutConstant = max(1, int(self.timeout * 1000))
                timeouts.WriteTotalTimeoutMultiplier = 0
                timeouts.WriteTotalTimeoutConstant = 1000
                if not _kernel32.SetCommTimeouts(handle, ctypes.byref(timeouts)):
                    raise SerialException(
                        f"SetCommTimeouts 失败（WinError {ctypes.get_last_error()}）"
                    )
                _kernel32.SetupComm(handle, 4096, 4096)  # 失败也不致命
                _kernel32.PurgeComm(
                    handle,
                    _PURGE_RXCLEAR | _PURGE_TXCLEAR | _PURGE_RXABORT | _PURGE_TXABORT,
                )
            except Exception:
                self.close()
                raise

        def close(self) -> None:
            handle = self._handle
            self._handle = None
            if handle is None:
                return
            try:
                _kernel32.CancelIoEx(handle, None)  # 唤醒阻塞中的 ReadFile
            except Exception:  # noqa: BLE001
                pass
            try:
                _kernel32.CloseHandle(handle)
            except Exception:  # noqa: BLE001
                pass
            with self._lock:
                self._buf.clear()

        # -- 读写 ----------------------------------------------------------
        def _read_raw(self, size: int) -> bytes:
            handle = self._handle
            if handle is None:
                raise SerialException("串口未打开或已关闭")
            if size <= 0:
                return b""
            buffer = ctypes.create_string_buffer(size)
            read = wintypes.DWORD(0)
            ok = _kernel32.ReadFile(
                handle, buffer, size, ctypes.byref(read), None
            )
            if not ok:
                code = ctypes.get_last_error()
                # 995=操作被中止 1167=设备未连接 6=句柄无效 22=设备无法识别命令 31=设备故障
                raise SerialException(
                    f"串口读取失败（WinError {code}: {_win_error_text(code)}）"
                )
            if read.value == 0:
                return b""
            return buffer.raw[: read.value]

        def read(self, size: int = 1) -> bytes:
            if not self.is_open:
                raise SerialException("串口未打开或已关闭")
            with self._lock:
                if self._buf:
                    data = bytes(self._buf[:size])
                    del self._buf[:size]
                    return data
            return self._read_raw(size)

        def write(self, data: bytes) -> int:
            handle = self._handle
            if handle is None:
                raise SerialException("串口未打开或已关闭")
            payload = bytes(data)
            if not payload:
                return 0
            view = memoryview(payload)
            written_total = 0
            while written_total < len(payload):
                chunk = view[written_total:]
                buffer = (ctypes.c_char * len(chunk)).from_buffer_copy(chunk)
                written = wintypes.DWORD(0)
                ok = _kernel32.WriteFile(
                    handle, buffer, len(chunk), ctypes.byref(written), None
                )
                if not ok:
                    code = ctypes.get_last_error()
                    raise SerialException(
                        f"串口写入失败（WinError {code}: {_win_error_text(code)}）"
                    )
                if written.value == 0:
                    raise SerialException("串口写入超时（0 字节）")
                written_total += int(written.value)
            return written_total

        # -- 杂项 ----------------------------------------------------------
        def reset_input_buffer(self) -> None:
            handle = self._handle
            if handle is None:
                return
            with self._lock:
                self._buf.clear()
                self._line_buffer.clear()
                _kernel32.PurgeComm(handle, _PURGE_RXCLEAR | _PURGE_RXABORT)

        def flush(self) -> None:  # 兼容少量调用的 API
            return None

        def __repr__(self) -> str:  # pragma: no cover
            return f"<WindowsSerial {self.port} @{self.baudrate} open={self.is_open}>"

else:  # 非 Windows：没有 pyserial 时无法直接操作串口

    class WindowsSerial(LineReaderMixin):  # type: ignore[no-redef]
        def __init__(self, *args, **kwargs):
            raise SerialException(
                "当前系统不是 Windows 且未安装 pyserial，无法打开串口；"
                "无硬件演示请加 --simulate"
            )


# ---------------------------------------------------------------------------
# 对外统一入口
# ---------------------------------------------------------------------------
def _open_one(port: str, baud: int, timeout: float):
    if HAVE_PYSERIAL:  # pragma: no cover - 环境里通常没有
        return _pyserial.Serial(
            port=port,
            baudrate=baud,
            bytesize=8,
            parity="N",
            stopbits=1,
            timeout=timeout,
            write_timeout=1.0,
        )
    return WindowsSerial(port, baud, timeout)


def _describe_open_error(port: str, exc: Exception) -> str:
    return f"{port}: {exc}"


def open_serial(port: str | None = None, baud: int = 115200, timeout: float = 0.2):
    """打开串口。

    - ``port`` 指定时只尝试该端口，失败直接抛 :class:`SerialException`；
    - ``port`` 为 None 时自动检测：优先 USB 串口桥描述匹配的端口，其次逐个尝试，
      全部失败抛 :class:`SerialException`（其中列出候选与错误）。
    """
    if port is not None:
        normalized = normalize_port_name(port)
        return _open_one(normalized, baud, timeout)  # type: ignore[arg-type]

    candidates = port_candidates()
    if not candidates:
        raise SerialException(
            "自动检测串口失败：没有发现任何 COM 口。请插好 USB 串口线，"
            "或用 --port COMx 指定端口。"
        )
    errors: list[str] = []
    for info in candidates:
        try:
            serial_port = _open_one(info.device, baud, timeout)
        except Exception as exc:  # noqa: BLE001 - 逐个候选尝试
            errors.append(_describe_open_error(info.device, exc))
            continue
        try:
            serial_port._detected_description = info.description  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            pass
        return serial_port

    preview = "; ".join(errors[:6])
    if len(errors) > 6:
        preview += f"; ...（共 {len(errors)} 个候选）"
    raise SerialException(
        f"自动检测串口失败：所有候选都打不开。请用 --port COMx 指定端口。候选错误：{preview}"
    )


def describe_port(serial_port) -> str:
    """返回用于日志的端口描述。"""
    name = getattr(serial_port, "port", None) or "?"
    description = getattr(serial_port, "_detected_description", "") or ""
    if description:
        return f"{name}（{description}）"
    return str(name)


if __name__ == "__main__":  # 手动排查：python host/serial_win.py
    print(f"pyserial: {'已安装' if HAVE_PYSERIAL else '未安装（使用 ctypes Win32 回退）'}")
    ports = list_ports()
    print(f"发现 {len(ports)} 个串口：")
    for item in ports:
        print(f"  - {item}")
    print("自动选择顺序：")
    for item in port_candidates()[:10]:
        print(f"  -> {item}")
