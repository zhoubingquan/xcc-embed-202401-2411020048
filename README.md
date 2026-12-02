# xcc-embed-202401-2411020048

> 嵌入式系统课程作业仓库 · 基于 STM32F407ZET6 的四个递进式实验

## 个人信息

- 姓名：周炳权
- 班级：2024级 计算与智能学院
- 学号：2411020048
- 开发平台：STM32F407ZET6 星火开发板 + STM32CubeMX + Keil MDK5（ARMCC V5.06）
- 调试器：CMSIS-DAP（SWD，PA13/PA14）

## 仓库说明

本仓库用于存放嵌入式系统课程全部实验代码，所有实验统一存放在此公开仓库，不新建多个独立仓库。
使用 GitHub Desktop 完成本地 commit + push，保留完整开发提交记录，不使用网页拖拽上传。

实验按编号递进：GPIO 输出 → 矩阵键盘输入 → 定时器 PWM → 串口通信 + 上位机网络链路，
每个实验独立自洽，包含源码、CubeMX 工程、Keil 工程与说明文档。

## 仓库目录

```
xcc-embed-202401-2411020048
├── README.md
├── .gitignore
├── lab01-led/                  # 实验1：LED 流水灯
├── lab02-keyboard/             # 实验2：矩阵键盘寄存器扫描与键值显示
├── lab03-PWM_BreathingLED/     # 实验3：PWM 调光与按键控制呼吸灯
└── lab04-UART_Mobile_Web/      # 实验4：串口上报与手机网页检测
```

每个实验目录内为完整的 CubeMX + Keil 工程，典型结构：

```
labXX-xxx/
├── README.md            # 实验说明、实验现象、验收记录
├── xxx.ioc              # STM32CubeMX 工程（引脚 / 时钟 / 外设配置源头）
├── Core/
│   ├── Inc/             # 头文件与引脚宏定义
│   └── Src/             # 应用代码（写在 USER CODE 区内，重新生成不丢失）
├── MDK-ARM/
│   └── xxx.uvprojx      # Keil 工程
└── docs/                # 原理推导、程序结构、验收步骤（部分实验有）
```

## .gitignore 功能说明

过滤 Keil、STM32CubeMX 编译临时文件、`axf`、`hex` 以及庞大的 HAL 驱动库 `Drivers` 文件夹，
**只保留核心工程源码**。

| 类别 | 排除内容 | 原因 |
| --- | --- | --- |
| Keil 构建产物 | `*.o` `*.d` `*.crf` `*.axf` `*.hex` `*.map` `*.lst` `*.sct` `*.lnp` `*.dep` `*.htm` | 可由源码重新生成 |
| ST HAL 驱动库 | `Drivers/` `Middlewares/` | CubeMX 生成物，约 57 MB，可由 `.ioc` 重建 |
| Python 缓存 | `__pycache__/` `*.pyc`（lab04 上位机） | 运行时生成 |
| 系统 / 编辑器 | `Thumbs.db` `desktop.ini` `.vscode/` 等 | 与工程无关 |

> **例外**：`lab04-UART_Mobile_Web/evidence/` 下的验收日志是实验证据，**有意保留入库**。

## 实验记录

### lab01-led

- **实验名称**：STM32 LED 流水灯
- **功能**：实现 LED 循环流水点亮，8 位 LED 往返扫描
- **开发平台**：STM32F407 + STM32CubeMX + Keil5
- **实验现象**：上电后 PF0–PF7 的 8 颗 LED 由 PF0 向 PF7 依次点亮，到 PF7 后反向折返，
  形成来回流动效果；间隔 200 ms，单程 1.6 s，完整往返 3.2 s。
- **核心实现**：直接写 `GPIOF->ODR = ~led_data` 一次刷新整组 LED（低电平点亮，故取反），
  用 `led_data << 1` / `>> 1` 配合 `direction` 标志在 `0x01` 与 `0x80` 之间折返。

### lab02-keyboard

- **实验名称**：STM32 4×4 矩阵键盘
- **功能**：矩阵按键扫描，按键检测与键值显示
- **开发平台**：STM32F407 + STM32CubeMX + Keil5
- **实验现象**：按下矩阵键盘任意键，PF0–PF7 的 8 颗 LED 以二进制形式点亮对应键值，松开后熄灭。
- **核心实现**：PE0–PE3 逐行拉低（行扫描），PE4–PE6 读取列电平，两次循环定位行列并合成键值；
  末尾 `while(MatrixKey_Scan() != 0xFF);` 等待松手，实现「按一次只报一次」。

### lab03-PWM_BreathingLED

- **实验名称**：PWM 调光与按键控制呼吸灯
- **功能**：TIM10 输出 1 kHz PWM 驱动呼吸灯，三种模式（呼吸 / 常亮四档 / 闪烁）按键切换，
  支持档位调节与暂停；TIM14 输入捕获回测频率与占空比
- **开发平台**：STM32F407 + STM32CubeMX + Keil5
- **实验现象**：上电后 LED7 呈呼吸效果（约 2 s 一个明暗来回），LED1 每 500 ms 翻转作心跳；
  短按 K1 依次切换 呼吸 → 常亮 25% → 闪烁 1 Hz → 呼吸；按 K2 逐档调速或调亮；
  按 K3 冻结当前亮度。**长按 K1 三秒只切换一次**，松手不再跳模式。
- **实测数据**：`Code=7178 RO-data=442 RW-data=48 ZI-data=1864`，0 Error / 0 Warning；
  烧录 `Erase Done / Programming Done / Verify OK`。
- **详细说明**：见 [`lab03-PWM_BreathingLED/README.md`](lab03-PWM_BreathingLED/README.md)
  —— 含时钟树推导、定时器参数、9 组实验现象记录、示波器与 Watch 数据、常见异常排查。

### lab04-UART_Mobile_Web

- **实验名称**：串口上报与手机网页检测
- **功能**：STM32 采集温湿度经 USART1 上报，电脑 Python 网关转 HTTP，
  手机浏览器实时查看并支持网页校时
- **开发平台**：STM32F407 + STM32CubeMX + Keil5 + Python 3.14（纯标准库）

**数据链路**：

```
DHT11 → STM32F407ZET6 →USART1(115200)→ USB串口桥 → 电脑Python网关 →HTTP:8765→ 手机/电脑浏览器
           │  ▲                                        │  ▲
      LCD/数码管/按键  ←─7字节校时帧(0xFF重同步)─        │  └── TIME,OK / ERR 才判定成功
                       ←───── ENV / ERR / ACK 文本行 ────┘
```

- **实验现象**：
  - 烧录后板子 LED1 常亮、LCD 显示时间日期与温湿度、六位数码管每秒走字
  - 串口每 2 s 一条完整 `ENV,<seq>,<时间>,<T>,<H>`，无断行粘包
  - 电脑 `http://127.0.0.1:8765/` 与手机 `http://<电脑IP>:8765/` 看到同一份实时数据
  - 网页点「校时」→ 返回 202 排队 → 收到 `TIME,OK` 后设备时间跳变，LCD/数码管同步
  - 传感器故障时保留上次读数并标橙、显示 `DHT11: ERR (keep last)`；超 7 s 无有效数据转 STALE
  - 拔插 USB 后自动重连，短暂 STALE 后恢复
- **验收结果**：T1–T10 全部通过，实测证据见 [`lab04-UART_Mobile_Web/evidence/`](lab04-UART_Mobile_Web/evidence/)，
  验收记录见 [`docs/07-验收记录表.md`](lab04-UART_Mobile_Web/docs/07-验收记录表.md)。
- **排错案例**：Keil 命令行下载显示 `Verify OK` 但板子无反应，根因是
  `Flash Download → Reset and Run` 未勾选，按一次 RESET 即恢复——
  「下载成功 ≠ 程序在跑」是本次最有价值的一条经验。

## 使用说明

> ⚠️ **本仓库省略了 `Drivers/` HAL 库**（约 57 MB），clone 后不能直接编译，需补一步：

1. **克隆仓库**
   ```bash
   git clone https://github.com/zhoubingquan/xcc-embed-202401-2411020048.git
   ```

2. **用 CubeMX 重新生成驱动库**
   用 STM32CubeMX 打开对应实验目录下的 `.ioc` 工程文件，
   确认 `Project Manager → Toolchain/IDE = MDK-ARM V5`，点 `GENERATE CODE`，
   即可自动补齐 `Drivers/` 与启动文件。

   > 手写代码全部位于 `/* USER CODE BEGIN … */` 与 `/* USER CODE END … */` 之间，
   > 重新生成不会覆盖。

3. **Keil 编译下载**
   用 Keil5 打开 `MDK-ARM/*.uvprojx` → `F7` 编译 → `F8` 下载到 STM32F407 开发板。
   器件包需安装 `Keil.STM32F4xx_DFP`，调试器选 `CMSIS-DAP`、Port 选 `SW`。

4. **lab04 另需启动上位机**
   ```bat
   python host\gateway.py            :: 自动检测串口
   python host\gateway.py --port COM5
   ```
   启动横幅会打印本机 IP，手机与电脑连同一热点后访问 `http://<电脑IP>:8765/`。

## 许可说明

`Drivers/` 下的 ST HAL 与 CMSIS 代码版权归 STMicroelectronics / ARM 所有，
商用或再分发请遵循 ST 官方许可条款。`Core/`、`host/`、`docs/` 下的内容为本课程实验成果，仅供学习参考。
