# NetEnv_Lab 上位机（PC 网关）

星火 STM32F407ZET6 温湿度实验的电脑端程序：通过 USART1（板载 USB 串口桥，
**115200-8-N-1**）接收开发板上行文本，缓存最新温湿度样本，并在 `8765` 端口
提供深色网页给手机 / 电脑浏览器；网页上的“校时”按钮会把电脑本地日期时间
打包成 7 字节二进制帧发给开发板，**只有收到 `TIME,OK` 才算成功**。

> 协议唯一权威来源：`docs/05-通信协议与联调规格.md`。本程序严格按该文件实现。
> 只用 Python 标准库，**不需要 pyserial / Flask 等第三方包**；网页不引用外网 CDN。

---

## 1. 交付文件

| 文件 | 说明 |
| --- | --- |
| `host/gateway.py` | 主程序：串口读线程、缓存/状态机、校时队列、HTTP 服务、`--simulate`、CLI |
| `host/serial_win.py` | 串口层：优先用 pyserial；没装 pyserial 时用 ctypes 调 Win32 API；端口枚举/自动选择 |
| `host/sim_board.py` | 虚拟开发板：按协议产生 `ACK,BOOT/ENV/ERR`，处理 `0xFF` 探测与 7 字节帧，支持故障注入 |
| `host/web/index.html` | 深色科技风页面（内嵌 CSS/JS，无外网资源）：大字温湿度、SVG 趋势曲线、状态徽标、校时按钮 |
| `host/tests/support.py` | 测试支撑：假串口、HTTP 测试夹具（临时端口，不占 8765） |
| `host/tests/test_protocol.py` | 虚拟板协议状态机测试（0xFF 重同步、闰年、校验、错位恢复） |
| `host/tests/test_gateway.py` | 规格第 7 节 1~6 条自动化测试 |
| `host/tests/test_http.py` | HTTP 接口契约测试 |
| `host/README.md` | 本文件 |
| `host/start_gateway.bat` | 双击启动（默认自动端口 / 自动检测 COM，可在 bat 里改 COM） |

> 未修改任何固件文件（`Core/`、`Drivers/`、`MDK-ARM/`、`NetEnv_Lab.ioc` 均未动）。

---

## 2. 快速开始

### 2.1 电脑端（接真实开发板）

在仓库根目录（`NetEnv_Lab_20261201/`）打开 PowerShell 或 cmd：

```bat
python host\gateway.py
```

程序会：

1. 自动检测串口（优先描述含 CH340 / CP210 / USB-SERIAL / STLink 的端口），打不开时每 2 s 重试；
2. 在 `0.0.0.0:8765` 启动网页；
3. 打印类似下面的访问地址（含本机所有 IPv4）：

```
==================================================================
 NetEnv_Lab 上位机（PC 网关）已启动
 模式      : 真实串口
 串口      : COM5（USB-SERIAL CH340）@ 115200 8N1（已打开）
 HTTP      : http://127.0.0.1:8765/
              http://192.168.1.23:8765/    ← 手机/同一热点用这个
 调试页    : http://127.0.0.1:8766/ （仅本机）
 JSON 状态 : http://127.0.0.1:9000/ （仅本机）
==================================================================
```

电脑浏览器打开 `http://127.0.0.1:8765/`。

指定 COM 口（自动检测不准时）：

```bat
python host\gateway.py --port COM5
python host\gateway.py --port 5          :: 也接受纯数字
python host\gateway.py --port COM5 --http-port 8765 --baud 115200
```

也可以直接双击 `host\start_gateway.bat`（默认自动检测，bat 内有改 COM 口的位置）。

### 2.2 手机端

1. 电脑与手机连接**同一个 Wi-Fi / 热点**（手机在热点里也能用，只要和电脑互通）；
2. 启动网关后，用手机浏览器打开启动横幅里打印的 `http://<电脑IPv4>:8765/`；
3. 若打不开：见第 8 节故障排查（Windows 防火墙、热点隔离、不同网段）。

### 2.3 热点场景

- 电脑开热点、手机连电脑热点：打开 `http://<热点网卡IP>:8765/`；
- 手机开热点、电脑连手机热点：打开 `http://<电脑Wi-Fi IP>:8765/`；
- 页面不依赖外网，热点没有互联网也能正常显示。

### 2.4 无硬件演示（`--simulate`）

没有开发板时用虚拟开发板演示 / 自测：

```bat
:: 基本演示（虚拟板每 2 s 发一条 ENV）
python host\gateway.py --simulate

:: 指定端口（避免 8765 被占用）
python host\gateway.py --simulate --http-port 18765

:: 演示“8 秒后过期”：成功发 2 条 ENV 后停止发送
python host\gateway.py --simulate --sim-stop-env-after 2

:: 演示“传感器异常”：成功发 3 条 ENV 后持续发 ERR,SENSOR
python host\gateway.py --simulate --sim-sensor-fail-after 3

:: 演示“校时失败”：虚拟板对合法帧也回 TIME,ERR（不改时钟）
python host\gateway.py --simulate --sim-sync-reject --sim-sync-reject-reason bad_time

:: 演示“串口断开”：运行 5 s 后模拟 USB 拔线（随后后台重连恢复）
python host\gateway.py --simulate --sim-disconnect-after 5
```

> **SIMULATE 明确标注**：启动横幅、页面顶部横幅、`/api/state` 的 `simulate/mode`
> 字段都会标注模拟模式。虚拟板的温湿度是按确定性公式生成的**模拟硬件数据**，
> 仅用于无硬件演示与自动化测试，**不能代替真机验收**。

---

## 3. 命令行参数

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `--port COM5` | 自动检测 | 串口号；省略则自动检测（接受 `COM5` / `com5` / `5`） |
| `--baud 115200` | `115200` | 波特率（数据位/校验/停止位固定 8-N-1、无流控） |
| `--http-port 8765` | `8765` | 网页端口（监听 `0.0.0.0`，手机可访问） |
| `--bind 0.0.0.0` | `0.0.0.0` | 网页监听地址 |
| `--simulate` | 关 | 虚拟开发板模式（无需硬件） |
| `--sim-period 2.0` | `2.0` | 虚拟板 ENV 周期（秒） |
| `--sim-sensor-fail-after N` | 关 | 成功发 N 条 ENV 后改为持续 `ERR,SENSOR` |
| `--sim-stop-env-after N` | 关 | 成功发 N 条 ENV 后停止发送（验证 STALE） |
| `--sim-sync-reject` | 关 | 虚拟板拒绝校时，回 `TIME,ERR` 且不改时钟 |
| `--sim-sync-reject-reason` | `bad_date` | 拒绝原因：`bad_date` / `bad_time` / `bad_checksum` |
| `--sim-disconnect-after SEC` | 关 | 模拟运行 SEC 秒后拔出 USB 串口 |
| `--sim-clock-offset SEC` | `0` | 虚拟板软件时钟相对电脑的初始偏移（用于演示设备时间≠电脑时间） |
| `--stale-after 7.0` | `7.0` | 超过该秒数没有有效 ENV 判定 STALE（规格要求 7，演示可临时调小） |
| `--debug-port 8766` | `8766` | 本机调试页端口（仅绑 127.0.0.1） |
| `--status-port 9000` | `9000` | 本机 JSON 状态端口（仅绑 127.0.0.1） |
| `--no-debug` | 关 | 不启动 8766 / 9000 附加服务 |
| `--verbose` | 关 | 打印每个 HTTP 请求（排查用） |

---

## 4. HTTP 接口

### 4.1 `GET /api/state` → 200 JSON（100% 内存读取，不碰串口）

```json
{
  "server_now": "2026-12-01 14:41:10",
  "mode": "serial",
  "simulate": false,
  "serial": {"open": true, "port": "COM5", "baud": 115200, "last_rx_age_s": 0.6},
  "status": {"code": "OK", "fresh": true, "stale": false, "sensor_ok": true,
             "reason": "", "last_env_age_s": 0.6},
  "sample": {"seq": 42, "device_time": "2026-12-01 14:41:08", "temp": 26.5,
             "humi": 55.0, "recv_time": "14:41:09", "recv_epoch": 1764566469.1},
  "history": [{"seq": 41, "temp": 26.4, "humi": 55.2,
               "device_time": "2026-12-01 14:41:06", "recv_epoch": 1764566467.1}],
  "sync": {"pending": false, "id": 3,
           "last": {"id": 3, "ok": true, "device_time": "2026-12-01 14:41:10",
                    "at": "2026-12-01 14:41:10", "reason": ""}},
  "boot": {"fw": "NetEnv_Lab v1.0", "build": "2026-12-01 14:40:00", "recv_time": "14:40:01"},
  "build": "NetEnv_Lab"
}
```

- `status.code`：`OK` / `STALE` / `SENSOR_ERR` / `DISCONNECTED`（见第 6 节）。
- `sample`：**最后一次有效读数**（过期/断开后仍返回，供页面显示“最后已知数据”）。
- `history`：旧 → 新，最多 180 条；只存内存，重启不保留。
- `mode/simulate/boot` 是契约之外的附加字段，不影响原有字段（兼容扩展）。

### 4.2 `POST /api/sync` → 202

请求体可为空。返回 `{"accepted": true, "id": N}`。
**202 只表示“已排队受理”，不代表校时成功**；页面会继续轮询 `/api/state`，
直到 `sync.pending=false` 且 `sync.last.id == N`：

- `sync.last.ok == true` → 页面显示“成功（收到 TIME,OK）+ 设备时间”；
- `sync.last.ok == false` → 页面显示失败原因（如 `TIME,ERR:bad_date`、超时、设备无响应）。

串口未连接时返回 **503** `{"accepted":false,"reason":"serial disconnected"}`。

### 4.3 `GET /` → 内嵌网页

深色科技风、自适应手机；不引用任何外网资源。

### 4.4 可选本机调试服务（默认开启，仅绑 127.0.0.1）

| 地址 | 用途 |
| --- | --- |
| `http://127.0.0.1:8766/` | 调试页：原始 `/api/state` JSON + 最近 200 条日志（串口打开/断开、探测、校时结果、被丢弃的噪声行），排查联调问题用 |
| `http://127.0.0.1:9000/` | JSON 状态接口：任何路径都返回与 `/api/state` 相同的 JSON，便于脚本/curl 采集 |

端口被占用时会打印“已跳过”提示，不影响 8765 主功能；用 `--no-debug` 可完全关闭。

---

## 5. 页面能看到什么（规格第 6 节）

版式对齐“参考效果”手机截图：深色近黑深蓝单列布局、细边框分隔、等宽/无衬线混排。

- 页头：`ENV / STATION`（左）· `STM32 · DHT11`（右）、`LOCAL ENVIRONMENT TELEMETRY` 小字、
  大标题「感知此刻的环境」、副标题「温度与湿度，来自开发板的实时测量。」、状态点行
  （`实时连接 · 每秒刷新` / `数据已过期` / `传感器异常` / `串口断开` / `服务不可用`）；
- 两个大数值块：**温度（最大字号）** 与 **湿度**，各带最近 60 样本迷你曲线、`MIN x / MAX y`；
- **环境趋势**：温度（青）+ 湿度（蓝）双曲线同图（`180 SAMPLES`、`各曲线独立量程`、
  起止时间横轴刻度）；数据来自内存 history，自动缩放；
- 信息行：**电脑收到数据的时间**、**采集序号 seq**、**传感器状态**、**数据时效**，
  另附**设备时间（板载软件时钟）**、**缓存样本数 /180**（规格要求的字段都保留）；
- 大按钮「使用上位机时间校准开发板」：点击后显示“排队中 → 成功 / 失败”；
  成功文案为「开发板已确认校时成功：YYYY-MM-DD HH:MM:SS」，失败显示原因，
  **仍然只有 TIME,OK 才显示成功**；
- 页面**每秒 `fetch('/api/state')`**；fetch 失败时显示“**服务不可用**”横幅，保留最后一次
  成功数据并标注为旧数据，**绝不伪造新数据**；服务恢复后自动回到正常；
- 手机自适应：`viewport` meta、移动端单列布局、按钮加大易点；
- `--simulate` 时顶部固定显示醒目的 SIMULATE 横幅。

---

## 6. 状态机与时间语义

| status.code | 判定条件 | 页面表现 |
| --- | --- | --- |
| `DISCONNECTED` | 串口没打开（打开失败 / 读异常 / 拔出） | 红色徽标；网页仍可访问；后台每 2 s 重连 |
| `OK` | 串口正常且距最后一条有效 `ENV` 的**电脑接收时间** ≤ 7 s，且最近事件不是 `ERR,SENSOR` | 绿色徽标 |
| `SENSOR_ERR` | 串口正常，最近事件是 `ERR,SENSOR`，且最后有效 ENV 仍未过期（>7 s 后转为 STALE） | 橙色徽标 + 失败原因；保留上次读数 |
| `STALE` | 串口正常但 >7 s 没有有效 `ENV`（或还没收到过 ENV） | 黄色徽标；显示最后已知数据 |

- `ERR,SENSOR` **不刷新**最后有效时间，因此传感器持续失败 7 s 后同样变 STALE；
- 所有时间使用**电脑本地时间**（本实验环境为 Asia/Shanghai）；页面上“更新时间（电脑收到）”
  与“设备时间（板载软件时钟）”分开显示；
- `seq` 取自 `ENV` 行；开发板掉电复位归零不影响上位机（不做单调性假设）。

### 校时流程（严格按规格 3.2）

```
POST /api/sync（仅入队，HTTP 202，不代表成功）
  └─ 写线程取任务（同一时刻只有一个校时在跑）
       1. 丢弃接收侧残留，避免旧应答干扰
       2. 发送 1 个 0xFF，等待 ACK,RESYNC（每条最长 300 ms）
          收不到就重发，最多 5 次；5 次都失败 → 本次失败（“设备无响应”）
       3. 收到 ACK,RESYNC 后，用电脑本地时间打包 7 字节：
          [YY][MM][DD][hh][mm][ss][CK]，CK = 前 6 字节和 & 0xFF
       4. 发送 7 字节帧，等 TIME,OK / TIME,ERR（最长 2 s）
       5. 只有 TIME,OK → ok=true；TIME,ERR / 超时 / 写失败 → ok=false
```

线程模型：**串口读线程**按行解析入内存缓存；**校时写线程**用队列串行执行
（不与读线程抢锁太久）；**HTTP 线程只读缓存**，绝不在请求处理里打开串口；
**连接线程**每 2 s 尝试重连，串口刚打开 / 重连成功后自动做一次 0xFF 探测。

---

## 7. 串口层与 pyserial 说明

- 文件：`host/serial_win.py`。
- **优先** `import serial`：若以后电脑上装了 pyserial（`pip install pyserial` 成功），
  程序会自动改用它，无需改代码；端口描述也来自 pyserial。
- **否则**（当前实验环境就是这样，pip 镜像 403）：用 `ctypes` 直接调用
  `CreateFileW / GetCommState / SetCommState / SetCommTimeouts / ReadFile / WriteFile /
  PurgeComm / ClearCommError / CancelIoEx / CloseHandle`，实现了上位机用到的
  `read(n)`、`readline(timeout)`、`write(bytes)`、`reset_input_buffer()`、`close()`、
  `is_open`、`port`、`in_waiting` 等接口，行为与 pyserial 基本一致。
- 端口枚举：注册表 `HKLM\HARDWARE\DEVICEMAP\SERIALCOMM`；尽力从
  `HKLM\SYSTEM\CurrentControlSet\Enum` 读端口描述。自动选择顺序：
  1. 描述含 **CH340 / CH341 / CP210 / USB-SERIAL / STLink / FTDI / Silicon Labs** 的端口；
  2. 其余端口；一个 COM 都读不到时再按 **COM1..COM32** 逐个尝试；
  3. 显式 `--port` 时完全以用户指定为准，不做猜测。
- 串口打开失败 / 读异常 / 拔线 → 抛异常，上层捕获后关闭、状态 DISCONNECTED、
  每 2 s 重连；**网页服务不会崩**。
- 单独排查串口：

```bat
python host\serial_win.py
```

会打印是否装了 pyserial、枚举到的串口和自动选择顺序。

---

## 8. 故障排查

| 现象 | 原因 / 处理 |
| --- | --- |
| `无法监听 0.0.0.0:8765` | 端口被占用（可能上次没退干净 / 被其他程序占）。换 `--http-port 18765`，或关掉占用进程 |
| 启动后一直 `DISCONNECTED` | 没插 USB 串口线 / 选错 COM / 串口被串口助手等程序占用。先关掉占用工具，或 `--port COMx` 指定 |
| 自动检测选错口 | 用 `--port COMx` 明确指定；`python host\serial_win.py` 看枚举与描述 |
| 一直 `STALE`（没有 ENV） | 固件上行协议未实现/字段不符 / 波特率不是 115200 / TX/RX 接反 / 开发板没在发。用 8766 调试页看是否收到无法识别的行 |
| 一直 `SENSOR_ERR` | 开发板 DHT11 没读到（引脚/上拉/接线），看 `ERR,SENSOR` 的 `pin`、`reason` |
| 校时总是失败 | ① 同一 COM 被别的程序占用（串口同一时间只能被一个程序打开）；② 固件没实现 `ACK,RESYNC` / 7 字节帧 / `TIME,OK`；③ 看 8766 调试页的探测与校时日志 |
| 页面提示“服务不可用” | 网关进程已停止或手机与电脑网络中断；恢复后页面自动回到正常 |
| 手机打不开页面 | ① 手机和电脑不在同一网段/热点；② Windows 防火墙拦截：首次运行 Python 弹窗点“允许访问”（专用网络）；③ 用启动横幅打印的 IPv4 地址而不是 127.0.0.1；④ 手机热点可能开了“客户端隔离” |
| 中文显示乱码（cmd） | `start_gateway.bat` 已 `chcp 65001`；直接用 PowerShell 也正常。乱码不影响功能 |
| 想快速看 STALE 效果 | `python host\gateway.py --simulate --sim-stop-env-after 2`，约 7 s 后变黄 |

日志：控制台只打印关键事件；8766 调试页保留最近 200 条日志（含被丢弃的噪声行），联调时优先看它。

---

## 9. 自动化测试

无需硬件、无需 8765 端口，测试使用 127.0.0.1 的临时端口；结束会关闭服务器和线程。

```bat
python -m unittest discover -s host/tests -v
```

覆盖规格第 7 节 6 条：

1. 正常 `ENV` → `/api/state` 有数据、`status=OK`；
2. 停止 `ENV` 8 s → `STALE`，`sample` 仍保留旧值；HTTP 仍 200；
3. 串口断开 → `DISCONNECTED`，`/api/state` 仍 200，最后样本保留，`POST /api/sync` 返回 503；
4. `POST /api/sync` 返回 202，随后模拟板 `TIME,OK` → `sync.last.ok=true`；
   模拟板 `TIME,ERR` → `ok=false`（且失败不能算成功）；
5. 0xFF 探测重试（应答被丢弃时重试到收到 `ACK,RESYNC`）+ 1~6 字节错位注入后重同步成功；
6. `history` 上限 180、重启（新实例）后 history 为空。

另有协议状态机测试（7 字节帧字段/闰年/校验、0xFF 空闲应答、组帧中途静默清空、
`TIME,ERR` 不改时钟）、HTTP 契约测试（JSON 字段、503、页面无外网依赖、404）。

本次实测：**25 个测试全部通过（约 11 s）**。

---

## 10. 与规格的偏差 / 说明

1. **附加 JSON 字段**：根级多了 `mode`、`simulate`、`boot`（只增不改，原有契约字段完全按规格）。
2. **`--stale-after`** 可配置（默认 7.0，符合规格）；仅用于演示时快速观察 STALE，正常使用不要改。
3. **`sync.last.reason`** 失败时为人类可读字符串，如 `TIME,ERR:bad_date`、`等待 TIME 应答超时（2 s）`、
   `设备无响应：5 次 0xFF 探测均未收到 ACK,RESYNC`；成功时为空字符串。
4. **8766 / 9000 可选服务默认开启**（规格列为可选扩展）；只绑 `127.0.0.1`，端口占用时自动跳过。
5. HTTP 响应用 `Connection: close`（不开 keep-alive），功能与契约一致，仅连接复用策略不同。
6. `--simulate` 是**模拟硬件**演示，不能代替真机验收；页面/接口均明确标注 SIMULATE。
7. 网页是本地文件（`host/web/index.html`）在启动时读入内存，不在 HTTP 请求里做磁盘 IO。

---

## 11. 给固件侧的接口提醒（联调前请确认）

1. **上行必须是带前缀的整行文本**，`\r\n` 结尾（`\n` 也能识别），UTF-8/ASCII：
   - `ENV,<seq>,<YYYY-MM-DD HH:MM:SS>,<temp>,<humi>` —— 逗号分隔**恰好 5 段**，
     温度/湿度为十进制一位小数（温度可负）；时间格式严格为 `YYYY-MM-DD HH:MM:SS`；
   - `ERR,SENSOR,<YYYY-MM-DD HH:MM:SS>,<pin>,<reason>`，`reason` 用 `no_response` / `checksum`；
   - `ACK,RESYNC`（探测应答，**必须逐字节就是这两段**）；
   - `TIME,OK,<YYYY-MM-DD HH:MM:SS>` / `TIME,ERR,<reason>`；
   - `ACK,BOOT,<fw>,<build>` 可选（上位机只记录用于调试，不参与状态判定）。
2. **不要回显二进制下行字节**：上位机按行解析，若开发板把收到的 `0xFF`/7 字节原样回发，
   会产生无法识别的“噪声行”（会被丢弃，但可能干扰半行缓冲）。正常只发上述文本行即可。
3. 下行校时帧：上位机先发**单个 `0xFF`**，只有收到 `ACK,RESYNC` 后才发
   `[YY][MM][DD][hh][mm][ss][CK]`（无帧头，`CK=前6字节和&0xFF`）。请按规格 3.2 实现：
   空闲收 `0xFF` → 回 `ACK,RESYNC` 并清空接收缓冲；组帧中途收 `0xFF` → 静默清空、不回复；
   收满 7 字节 → 校验（字段范围 + 闰年 + CK），合法才写时钟并回 `TIME,OK,<新时间>`，
   非法回 `TIME,ERR,<bad_length|bad_date|bad_time|bad_checksum>` 且**不改时钟**。
4. 上行采样周期 2 s（DHT11 两次读取间隔 ≥1 s），正常时每秒只有 0.5 行，带宽充裕；
   不要输出无前缀的杂行（调试输出请带明确前缀或关闭）。
5. `seq` 从 1 递增、掉电/复位归零都可以；**设备时间**请用开发板软件时钟（TIM6/RTC），
   上位机页面的“设备时间”直接取自 `ENV` 行，不与电脑时间混用。
6. 开发板不发也不等网络/电脑，本地 LCD/数码管/按键/采集必须继续工作（上位机断开只是停止显示）。
7. 校时成功后请立即回 `TIME,OK,<新时间>`，并让后续 `ENV` 行使用新的软件时钟时间，
   这样页面上“设备时间”会在下一次采样后与电脑时间对齐。

---

## 12. 设计要点（实现参考）

```text
                ┌─────────────────────────────┐
  USB 串口 ────►│ reader 线程：按行解析        │──► 内存缓存（sample / deque 180 / 状态）
                │  ENV / ERR / ACK / TIME      │        ▲
                └─────────────────────────────┘        │ RLock（短临界区）
                ┌─────────────────────────────┐        │
  0xFF + 7 字节 │ connector：每 2 s 重连 + 探测│        │
  ◄──────────── │ sync 线程：队列 + 0xFF 探测  │────────┘
                └─────────────────────────────┘
                ┌─────────────────────────────┐
 手机/电脑 ────►│ HTTP 线程：只读缓存 / 入队   │  （请求处理中绝不打开串口）
                │ GET /  /api/state           │
                │ POST /api/sync → 202/503    │
                └─────────────────────────────┘
```

- 读线程独占串口读；写线程通过 `_io_lock` 串行执行「探测 + 7 字节帧」，两者不抢同一把锁很久；
- HTTP 层只调用 `state_dict()` / `request_sync()`（纯内存/入队）；
- 读异常会唤醒等待中的校时任务并立即置 DISCONNECTED；重连成功自动重新探测；
- 历史用 `collections.deque(maxlen=180)`，进程退出即丢弃，不写任何缓存文件。
