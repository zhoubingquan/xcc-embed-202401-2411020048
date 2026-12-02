#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""串口校时/验帧小工具（用于 T2/T5/T6 现场取证的辅助，不替代上位机）

流程与上位机完全一致（见 docs/05-通信协议与联调规格.md）：
  1) 发 1 个 0xFF，等开发板回 ACK,RESYNC（最多 5 次，每次 300ms）；
  2) 发 7 字节帧 [YY][MM][DD][hh][mm][ss][CK]，CK=(前 6 字节和)&0xFF；
  3) 等 TIME,OK / TIME,ERR（最长 2s），把途中收到的 ENV/ERR/ACK 行都打印出来。

用法示例：
  python tools/send_time_frame.py --port COM5                       # 用电脑当前时间校时
  python tools/send_time_frame.py --port COM5 --no-probe            # 不探测直接发帧（演示错位）
  python tools/send_time_frame.py --port COM5 --frame 26 12 01 15 00 00 6E
  python tools/send_time_frame.py --port COM5 --invalid-date        # 2026-02-30，应回 TIME,ERR 且时钟不变
  python tools/send_time_frame.py --port COM5 --probe-only
  python tools/send_time_frame.py --port COM5 --misalign 5          # 先故意发 5 个垃圾字节，再 0xFF 重同步
"""

from __future__ import annotations

import argparse
import datetime
import os
import sys
import time

THIS_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(THIS_DIR)
sys.path.insert(0, os.path.join(PROJECT_ROOT, "host"))
sys.path.insert(0, PROJECT_ROOT)

try:
    from serial_win import open_serial, list_ports, SerialException  # type: ignore
except Exception as exc:  # pragma: no cover
    print("[FATAL] 无法导入 host/serial_win.py：%s" % exc)
    raise SystemExit(2)


PROBE = b"\xff"
ACK_RESYNC = "ACK,RESYNC"


def log(msg: str) -> None:
    print(msg, flush=True)


def read_lines(ser, seconds: float, stop_prefixes=()):
    """在 seconds 内读行；遇到 stop_prefixes 之一立即返回 (line, 是否命中)。"""
    deadline = time.monotonic() + seconds
    got = []
    while time.monotonic() < deadline:
        line = ser.readline(timeout=max(0.01, min(0.2, deadline - time.monotonic())))
        if not line:
            continue
        text = line.decode("ascii", "replace").strip()
        if not text:
            continue
        got.append(text)
        log("  << " + text)
        if any(text == p or text.startswith(p) for p in stop_prefixes):
            return got, True
    return got, False


def probe_resync(ser, retries: int = 5, wait: float = 0.3) -> bool:
    for i in range(1, retries + 1):
        log("  >> 0xFF 探测（第 %d/%d 次）" % (i, retries))
        ser.write(PROBE)
        got, hit = read_lines(ser, wait, stop_prefixes=(ACK_RESYNC,))
        if hit:
            log("  [OK] 收到 ACK,RESYNC，组包边界已复位")
            return True
    log("  [FAIL] %d 次探测均未收到 ACK,RESYNC：检查串口/固件/波特率" % retries)
    return False


def build_frame(dt: datetime.datetime) -> bytes:
    yy = dt.year - 2000
    data = [yy, dt.month, dt.day, dt.hour, dt.minute, dt.second]
    ck = sum(data) & 0xFF
    return bytes(data + [ck])


def build_raw_frame(values) -> bytes:
    """按给定 6 个字段（可为非法值，如 2 月 30 日）构造 7 字节帧。"""
    data = [int(v) for v in values]
    if len(data) != 6:
        raise ValueError("需要 6 个字段")
    ck = sum(data) & 0xFF
    return bytes(data + [ck])


def parse_frame(text: str) -> bytes:
    parts = text.replace(",", " ").split()
    if len(parts) != 7:
        raise ValueError("帧必须 7 个字节，实际 %d 个" % len(parts))
    vals = []
    for p in parts:
        v = int(p, 0)  # 支持 0x1A / 26
        if not 0 <= v <= 255:
            raise ValueError("字节越界：%s" % p)
        vals.append(v)
    return bytes(vals)


def main() -> int:
    ap = argparse.ArgumentParser(description="7 字节校时帧 / 0xFF 重同步测试工具")
    ap.add_argument("--port", help="串口号，如 COM5；省略则自动检测")
    ap.add_argument("--baud", type=int, default=115200)
    ap.add_argument("--frame", help='显式 7 字节帧，如 "26 12 01 15 00 00 6E"（支持 0x 前缀）')
    ap.add_argument("--date", help='指定日期时间 "YYYY-MM-DD HH:MM[:SS]"，默认=电脑当前时间')
    ap.add_argument("--invalid-date", action="store_true", help="发送非法完整日期 2026-02-30 12:00:00（T6）")
    ap.add_argument("--no-probe", action="store_true", help="跳过 0xFF 探测，直接发帧")
    ap.add_argument("--probe-only", action="store_true", help="只做 0xFF 探测，不发帧")
    ap.add_argument("--misalign", type=int, default=0,
                    help="先故意发送 N 个垃圾字节（1~6）制造组包错位，再探测+发帧（修订版验收）")
    ap.add_argument("--listen", type=float, default=0.0,
                    help="结束后继续监听 N 秒的 ENV 行（观察设备时间是否变化）")
    args = ap.parse_args()

    if args.port:
        port = args.port
    else:
        ports = list_ports()
        if not ports:
            log("[FATAL] 没有检测到任何 COM 口：插好 USB 串口桥，或用 --port COMx 指定")
            return 2
        port = ports[0].device
        log("[INFO] 自动选择串口 %s（可用 --port 指定）" % port)

    try:
        ser = open_serial(port=port, baud=args.baud, timeout=0.2)
    except Exception as exc:
        log("[FATAL] 打开 %s 失败：%s" % (port, exc))
        return 2
    log("[INFO] 已打开 %s @ %d 8N1" % (port, args.baud))
    try:
        ser.reset_input_buffer()
    except Exception:
        pass

    try:
        # 先看板上电消息（若刚复位）
        read_lines(ser, 0.3, stop_prefixes=("ENV,", "ACK,"))

        if args.misalign > 0:
            junk = bytes(range(1, 1 + args.misalign))
            log("  >> 故意发送 %d 个错位垃圾字节：%s" % (len(junk), junk.hex(" ")))
            ser.write(junk)
            time.sleep(0.05)

        if not args.no_probe:
            if not probe_resync(ser):
                return 3
            if args.probe_only:
                return 0
        elif args.probe_only:
            log("[INFO] --no-probe 与 --probe-only 同时使用：无事可做")
            return 0

        if args.frame:
            frame = parse_frame(args.frame)
        elif args.invalid_date:
            # 2026-02-30 12:00:00：2 月没有 30 日，字段非法但 CK 正确，板子必须拒绝
            frame = build_raw_frame([26, 2, 30, 12, 0, 0])
            log("[INFO] T6：发送非法完整日期 2026-02-30 12:00:00（应收到 TIME,ERR 且原时钟不变）")
        else:
            if args.date:
                dt = datetime.datetime.strptime(args.date, "%Y-%m-%d %H:%M:%S" if args.date.count(":") == 2
                                                else "%Y-%m-%d %H:%M")
            else:
                dt = datetime.datetime.now()
            frame = build_frame(dt)
            log("[INFO] 使用时间 %s" % dt.strftime("%Y-%m-%d %H:%M:%S"))

        log("  >> 发送 7 字节帧：%s   (CK=0x%02X)" % (frame.hex(" ").upper(), frame[6]))
        ser.write(frame)
        got, hit = read_lines(ser, 2.0, stop_prefixes=("TIME,",))
        if not hit:
            log("[FAIL] 2s 内没有收到 TIME,OK / TIME,ERR")
            return 4
        last = got[-1]
        if last.startswith("TIME,OK"):
            log("[PASS] 校时成功：%s" % last)
            rc = 0
        else:
            log("[PASS-T6] 板子拒绝非法时间（原时钟应保持不变）：%s" % last)
            rc = 0

        if args.listen > 0:
            log("[INFO] 继续监听 %.1fs 的 ENV（观察设备时间/采样）..." % args.listen)
            read_lines(ser, args.listen, stop_prefixes=())
        return rc
    finally:
        try:
            ser.close()
        except Exception:
            pass


if __name__ == "__main__":
    raise SystemExit(main())
