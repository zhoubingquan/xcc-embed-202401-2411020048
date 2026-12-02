# NetEnv_Lab —— 星火 STM32F407ZET6 温湿度网关实验

本实验在上一实验（LCD/DHT11/数码管/串口校时）基础上，增加 **USART1 经板载 USB 串口桥上传到电脑**、
**电脑作为串口→网络网关**、**手机浏览器查看真实温湿度** 的完整链路：

```
DHT11 ──► STM32F407ZET6 ──USART1(115200)──► USB串口桥 ──► 电脑Python网关 ──HTTP:8765──► 手机/电脑浏览器
             │   ▲                                          │  ▲
        LCD/数码管/按键    ◄──7字节校时帧(0xFF探测)──        │  └── TIME,OK/ERR（只有它才算成功）
        本地功能永不停止            ▲                        │
                                    └──── ENV/ERR/ACK/TIME 文本行 ────┘
```

- 开发板**不联网**，只负责采集 + 本地显示 + 串口协议；
- 电脑缓存最新样本（2 s 采样、历史最多 180 条、重启不保留、7 s 无有效数据判过期），
  网页每秒读内存缓存，**不会因为网页访问而重新打开串口或重新采样**；
- 网页“校时”把电脑本地日期时间打包成 **7 字节无帧头二进制帧** 发给开发板，
  发送前先用 **0xFF 探测/重同步**；HTTP 202 只表示排队，**收到 `TIME,OK` 才算成功**。

## 1. 快速开始（3 步）

1. **烧录**：Keil MDK5 打开 `MDK-ARM\NetEnv_Lab.uvprojx`（CMSIS-DAP 调试器），F7 编译、F8 下载，
   勾选 Reset and Run。板子应 LED1 常亮、数码管走字、LCD 显示温湿度。
2. **启动上位机**（在工程根目录）：

   ```bat
   python host\gateway.py              :: 自动检测 COM 口
   python host\gateway.py --port COM5  :: 显式指定
   ```

   启动横幅会打印本机 IP；电脑打开 `http://127.0.0.1:8765/`，手机与电脑同一热点后打开
   `http://<电脑IP>:8765/`。
3. **校时**：网页点“校时” → 排队中(202) → 收到 TIME,OK 后显示成功；开发板 LCD/数码管时间同步跳变。

无硬件可先演示：`python host\gateway.py --simulate --http-port 18765`（页面标注 SIMULATE，不能替代真机验收）。

## 2. 目录结构

```
NetEnv_Lab_20261201/
├─ NetEnv_Lab.ioc                  CubeMX 工程（F407ZETx，FSMC/USART1/TIM6/TIM7）
├─ Core/
│  ├─ Inc/  clock.h keys.h tim.h seg.h ui.h app.h dht11.h lcd.h font.h main.h ...
│  └─ Src/  main.c clock.c tim.c keys.c seg.c ui.c app.c dht11.c lcd.c font.c
│           gpio.c usart.c fsmc.c stm32f4xx_it.c stm32f4xx_hal_msp.c
├─ Drivers/                        HAL F4 + CMSIS（含 TIM 驱动）
├─ MDK-ARM/
│  ├─ NetEnv_Lab.uvprojx / .uvoptx Keil 工程（CMSIS-DAP、Reset and Run）
│  └─ NetEnv_Lab/NetEnv_Lab.hex / .axf / .map   构建产物
├─ host/                           Python 上位机（纯标准库，无需第三方包）
│  ├─ gateway.py                   串口解析 + 缓存/状态机 + HTTP 8765 + 校时队列 + --simulate
│  ├─ serial_win.py                pyserial 优先；未安装则 ctypes Win32 串口
│  ├─ sim_board.py                 虚拟开发板（协议状态机 + 故障注入）
│  ├─ web/index.html               深色科技风页面（内嵌 CSS/JS，无外网 CDN）
│  ├─ tests/                       25 个自动化测试
│  ├─ start_gateway.bat            双击启动
│  └─ README.md                    上位机详细说明
├─ tools/
│  ├─ send_time_frame.py           串口校时/验帧/错位测试辅助工具（T5/T6/修订版）
│  └─ gen_font.py                  LCD 字模生成脚本
└─ docs/
   ├─ 01-硬件与接线.md
   ├─ 02-程序结构与关键代码.md
   ├─ 03-编译下载与验收.md
   ├─ 04-常见问题排查.md
   ├─ 05-通信协议与联调规格.md     ← 固件/上位机共同契约（唯一权威）
   └─ 07-验收记录表.md             ← T1~T10 填写模板 + 修订版补充验收
```

## 3. 协议速查（详见 `docs/05-通信协议与联调规格.md`）

| 方向 | 内容 |
| --- | --- |
| 板→电脑 | `ENV,<seq>,<YYYY-MM-DD HH:MM:SS>,<temp>,<humi>` 每 2 s 一条有效采样 |
| 板→电脑 | `ERR,SENSOR,<时间>,<pin>,<no_response\|checksum>` 采样失败（保留上次读数） |
| 板→电脑 | `ACK,BOOT,<fw>,<build>` / `ACK,RESYNC` / `TIME,OK,<时间>` / `TIME,ERR,<reason>` |
| 电脑→板 | 先 1 个 `0xFF`（等 `ACK,RESYNC`），再 7 字节 `[YY][MM][DD][hh][mm][ss][CK]`，CK=(前6字节和)&0xFF |

关键设计：**7 字节下行无帧头**，用字段范围 + 校验和判合法；**0xFF 在任何字段位置都不合法**，
所以可无歧义地做重同步探测（`0x00` 是合法数据，不能用）；**不能沿用旧版二进制 ACK**，
文本行有 `\r\n` 边界，与二进制帧/文本行共用串口也不会互相吞字节。

## 4. 设计要点

| 需求 | 实现 |
| --- | --- |
| LCD 日期时间、DHT11 采集、TIM6 软件计时、TIM7 数码管扫描与按键调时 | `clock.c`（TIM6 1Hz 秒中断）、`tim.c`（TIM7 1kHz，`SEG_ScanISR`+`KEYS_Scan1ms`）、`keys.c`（K1 时+1/K2 分+1/K3 秒清零） |
| USART1 上传、网络异常不影响本地 | 串口阻塞发送带超时；本地显示/采集/按键在主循环独立运行 |
| 上位机缓存 + 网页每秒读缓存 | `gateway.py` 读线程入内存；HTTP 只读缓存 |
| 7 s 过期、历史 180、重启不保留 | `gateway.py` 状态机（STALE >7 s；deque(maxlen=180)；不落盘） |
| 校时确认 | 0xFF 探测 5 次 → 7 字节帧 → 等 `TIME,OK/ERR` 2 s；202 只表示排队 |
| 断线/服务不可用 | 串口异常→DISCONNECTED 并每 2 s 重连；网页 fetch 失败显示“服务不可用”；不伪造成功 |

软件时钟边界：**不使用 RTC**，复位回编译时刻初值、断电不保持；跨日/跨月/闰年已正确处理。

## 5. 自测

```bat
python -m unittest discover -s host\tests -v      :: 25 个用例（协议/缓存/过期/断线/校时/错位重同步/HTTP）
python tools\send_time_frame.py --help             :: 现场校时/验帧工具
```

Keil 命令行构建（退出码 0 = 无错无警告）：

```bat
"D:\Keil\KEIL_MDK\UV4\UV4.exe" -b "MDK-ARM\NetEnv_Lab.uvprojx" -j0 -o build_uv4.log
```

## 6. 环境与依赖

- 开发板：星火 STM32F407ZET6（板载 DHT11、LCD、六位数码管、按键、USB 串口桥、CMSIS-DAP）
- 固件：Keil MDK V5 + ARMCC V5.06（AC5），C99，标准 C 库；`STM32Cube FW_F4 V1.28.3`
- 上位机：Python 3.9+（本机 3.14.7），**无需 pyserial/Flask**（未装 pyserial 时自动用 ctypes 调 Win32 串口；
  装了 pyserial 则优先使用）；Windows 10/11
- 网络：电脑与手机同一 Wi-Fi/热点；Windows 防火墙放行 Python；端口 8765（可改）

## 7. 已知边界与说明

1. 开发板不联网、无 ESP 模块；9000/8766 是上位机的**本机回环**扩展接口（JSON 状态/调试页），
   真正给手机用的是 8765。
2. 校时帧无帧头是实验给定的协议边界；0xFF 探测是修订版要求的恢复手段。
3. 传感器故障（T7）若没有真实故障条件，允许在测试副本中注入并记录“未实测真实故障”，
   不得用模拟结果冒充真实硬件结果（详见 `docs/07-验收记录表.md`）。
4. `NetEnv_Lab.ioc` 已加入 TIM6/TIM7；本工程代码为手工整合，**不要用 CubeMX 重新生成覆盖**（见 docs/04）。

## 8. 文档与验收

- 协议契约：`docs/05-通信协议与联调规格.md`
- 操作步骤/验收：`docs/03-编译下载与验收.md`
- 逐项记录模板（已填真机实测结果）：`docs/07-验收记录表.md`
- 实验报告（可直接编辑提交）：`docs/08-实验报告.docx`
- 上位机说明：`host/README.md`
- 实测证据：`evidence/`（T1~T10 与修订版的串口/HTTP 状态日志）

## 9. 真机实测结论（2026-12-01）

- 环境：COM3（115200-8-N-1）；手机开热点、电脑连热点，电脑 IP 192.168.225.240；
  固件 NetEnv_Lab v1.0（构建 `Dec  1 2026 15:11:56`）；Keil 构建 0 Error 0 Warning。
- T1~T10 全部通过：LED1/LCD/数码管运行、ENV 每 2 s 一条、电脑与手机页面数据一致、
  校时 202→TIME,OK 且 LCD 时间跳变、非法日期被拒且时钟不变、T7 传感器异常保留旧值并标错、
  7.23 s 后标记过期、拔插 USB 后断开→自动重连恢复、停服务提示“服务不可用”并可恢复。
- 修订版：8765/8766/9000 端口用途、回环 vs 局域网、接收时间 vs 设备时间、1~6 字节错位
  重同步（6/6 通过，0xFF 探测机制）均已实测并记录。
- 注意：命令行下载后未勾选 Reset and Run 时需按一次 RESET（见 docs/03、docs/07 排错案例）；
  网页/手机截图请自行补充到报告与提交材料中。

